// tendril-auto-name — automatic session naming for Pi.
//
// Vendored from pi-auto-session-name@0.1.1 (MIT, © Pat Woz), file
// src/index.ts. Upstream behavior preserved: RequestGate single-flight
// with excerpt fingerprint + cooldown, bounded conversation excerpt,
// manual-name protection (a set session name is never replaced except by
// an explicit, confirmed /auto-name), abort on a new name or shutdown,
// and the /auto-name command. See ATTRIBUTION.md for the full diff.
//
// TENDRIL adaptations (the only changes):
//   ADAPTATION 1 (provenance): after a successful automatic naming this
//   extension ALSO appends the same custom entry TENDRIL's courier
//   writes — {"customType":"tendril-title","data":{"source":"llm",
//   "name":...}} — because Pi's session_info entry cannot say who wrote
//   a name. The TENDRIL host reader (bin/tendril_titles.py
//   pi_native_info) uses it to classify the name as GENERATED: it then
//   ranks below every human act (manual/native/scheduler) and above the
//   deterministic deriver. Manual and native names are never marked llm
//   — this extension only ever names from the model, and only marks
//   names it set itself.
//   ADAPTATION 2 (opt-in default-off): automatic naming runs only when
//   the global config (~/.pi/agent/extensions/auto-session-name.json)
//   has automatic:true — written by `tendril naming enable` on the host
//   after an explicit model-registry check. DEFAULT_CONFIG.automatic is
//   false in our vendored config.ts. /auto-name stays a manual command.
//   ADAPTATION 3 (as soon as there is a task, v0.3.5): upstream names on
//   agent_settled, when the whole first turn is over; that can be hours.
//   The first prompt with something in it starts the request, beside the
//   turn and never in its way. A greeting does not: there is nothing to
//   name yet. agent_settled still names what was resumed or came late.
//   A subagent's session is never named here: its role is its name.
//   ADAPTATION 4 (failure, v0.3.5): see recovery.ts.
//   ADAPTATION 5 (length, v0.3.5): 2 to 5 words, 40 characters, whatever
//   an older config file says.
// Naming still happens inside the Pi process, using Pi's own provider
// credentials; no keys are stored or handled here.
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { loadConfig, modelLabel, type AutoSessionNameConfig } from "./config.ts";
import { clearHold, isLimit, limitEnds, readHold, RETRY_MS, writeHold } from "./recovery.ts";
import {
  buildConversationExcerpt,
  buildTitlePrompt,
  excerptFingerprint,
  findTicketId,
  hasEvidence,
  normalizeTitle,
  prefixTitleWithTicket,
  type ConversationExcerpt,
} from "./title.ts";

// TENDRIL ADAPTATION 1: same marker customType + shape the TENDRIL
// courier (pi/tendril-session-title.ts) writes for host-queued names.
const TITLE_MARKER = "tendril-title";
const TITLE_CHARS = 40;

function isChildSession(ctx: ExtensionContext): boolean {
  try {
    const manager = ctx.sessionManager as unknown as {
      getHeader?: () => { parentSession?: unknown } | null;
      getSessionFile?: () => string | undefined;
    };
    if (typeof manager.getHeader?.()?.parentSession === "string") return true;
    const file = manager.getSessionFile?.() ?? "";
    return file.includes("/forks/") || /\/run-[^/]*\/session\.jsonl$/.test(file);
  } catch {
    return false;
  }
}

type PiAiCompat = typeof import("@earendil-works/pi-ai/compat");
let completeSimplePromise: Promise<PiAiCompat> | undefined;

function responseText(content: ReadonlyArray<unknown>): string {
  for (const item of content) {
    if (typeof item !== "object" || item === null || !("type" in item) || !("text" in item)) continue;
    if (item.type === "text" && typeof item.text === "string") return item.text;
  }
  return "";
}

// TENDRIL ADAPTATION 1: record WHERE a name came from. Pi stores
// setSessionName() exactly like a user's /name, so the marker entry is
// the only provenance the host can read back. Best-effort and guarded:
// a missing appendEntry API or a write failure must never disturb the
// naming flow (the name itself is already applied).
function recordProvenance(pi: ExtensionAPI, title: string): void {
  try {
    const anyPi = pi as unknown as { appendEntry?: (type: string, data: unknown) => unknown };
    if (typeof anyPi.appendEntry === "function") {
      anyPi.appendEntry(TITLE_MARKER, { source: "llm", name: title });
    }
  } catch {
    // provenance is best-effort; never fail a naming run over it
  }
}

export class RequestGate {
  private active: AbortController | undefined;
  private lastAutomaticFingerprint: number | undefined;
  private lastAutomaticAttemptAt = 0;

  begin(fingerprint: number, force: boolean, now: number, cooldownMs: number): AbortController | undefined {
    if (this.active) return undefined;
    if (
      !force &&
      this.lastAutomaticFingerprint === fingerprint &&
      now - this.lastAutomaticAttemptAt < cooldownMs
    ) {
      return undefined;
    }

    if (!force) {
      this.lastAutomaticFingerprint = fingerprint;
      this.lastAutomaticAttemptAt = now;
    }
    this.active = new AbortController();
    return this.active;
  }

  finish(controller: AbortController): void {
    if (this.active === controller) this.active = undefined;
  }

  shutdown(): void {
    this.active?.abort();
    this.active = undefined;
    this.lastAutomaticFingerprint = undefined;
    this.lastAutomaticAttemptAt = 0;
  }
}

async function generateTitle(
  ctx: ExtensionContext,
  config: AutoSessionNameConfig,
  excerpt: ConversationExcerpt,
  signal: AbortSignal,
): Promise<string> {
  const model = ctx.modelRegistry.find(config.provider, config.model);
  if (!model) throw new Error(`Model ${modelLabel(config)} not found`);

  const auth = await ctx.modelRegistry.getApiKeyAndHeaders(model);
  if (!auth.ok) throw new Error(auth.error);

  const { completeSimple } = await (completeSimplePromise ??= import("@earendil-works/pi-ai/compat"));
  const response = await completeSimple(
    model,
    {
      messages: [
        {
          role: "user",
          content: [{ type: "text", text: buildTitlePrompt(excerpt.text) }],
          timestamp: Date.now(),
        },
      ],
    },
    {
      apiKey: auth.apiKey,
      headers: auth.headers,
      env: auth.env,
      reasoning: config.reasoning,
      temperature: config.temperature,
      maxTokens: config.maxTokens,
      timeoutMs: config.timeoutMs,
      maxRetries: config.maxRetries,
      maxRetryDelayMs: config.maxRetryDelayMs,
      cacheRetention: config.cacheRetention,
      signal,
    },
  );

  if (response.stopReason === "error") {
    throw new Error(response.errorMessage ?? "Naming model request failed");
  }
  if (response.stopReason === "aborted") throw new Error("Naming model request was aborted");

  const title = normalizeTitle(responseText(response.content), config.maxTitleChars);
  if (!title) throw new Error("Naming model returned no usable title");
  if (!config.ticketPrefix) return title;
  return prefixTitleWithTicket(title, findTicketId(excerpt.text), config.maxTitleChars);
}

export default function autoSessionName(pi: ExtensionAPI) {
  const gate = new RequestGate();
  let config: AutoSessionNameConfig | undefined;
  let warned = false;
  let failures = 0;
  let notBefore = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let prompt = "";

  const forget = (): void => {
    if (timer) clearTimeout(timer);
    timer = undefined;
    failures = 0;
    notBefore = 0;
  };

  const later = (ctx: ExtensionContext, at: number): void => {
    if (timer) clearTimeout(timer);
    notBefore = at;
    timer = setTimeout(() => {
      timer = undefined;
      void run(ctx, false).catch(() => undefined);
    }, Math.max(1_000, at - Date.now()));
    (timer as { unref?: () => void }).unref?.();
  };

  pi.on("session_start", async (_event, ctx) => {
    const loaded = await loadConfig({ cwd: ctx.cwd, projectTrusted: ctx.isProjectTrusted() });
    config = { ...loaded.config, maxTitleChars: Math.min(loaded.config.maxTitleChars, TITLE_CHARS) };
    warned = false;
    prompt = "";
    forget();
    for (const warning of loaded.warnings) console.warn(`[tendril-auto-name] ${warning}`);
    // one that was resumed without a name has its evidence already
    void run(ctx, false).catch(() => undefined);
  });

  const run = async (ctx: ExtensionContext, force: boolean): Promise<void> => {
    const currentConfig = config;
    if (!currentConfig) return;
    if (!force && (!currentConfig.automatic || pi.getSessionName() || isChildSession(ctx))) return;

    const now = Date.now();
    if (!force) {
      if (now < notBefore) return;
      const hold = readHold(currentConfig.provider, currentConfig.model, now);
      if (hold) {
        // every session comes back after the limit, not all in the same second
        later(ctx, hold.until + Math.floor(Math.random() * 60_000));
        return;
      }
    }

    const excerpt = buildConversationExcerpt(ctx.sessionManager, currentConfig);
    // the prompt that is just being sent may not stand in the session yet
    if (prompt && !excerpt.hasUserMessage) {
      excerpt.text = `User: ${prompt.slice(0, currentConfig.maxMessageChars)}${excerpt.text ? `\n${excerpt.text}` : ""}`;
      excerpt.hasUserMessage = true;
      excerpt.userText = prompt;
    }
    if (!excerpt.hasUserMessage || !excerpt.text) return;
    if (!force && !hasEvidence(excerpt.userText)) return;

    const controller = gate.begin(excerptFingerprint(excerpt), force || failures > 0, now, currentConfig.cooldownMs);
    if (!controller) return;

    try {
      const title = await generateTitle(ctx, currentConfig, excerpt, controller.signal);
      if (controller.signal.aborted || (!force && pi.getSessionName())) return;

      pi.setSessionName(title);
      // TENDRIL ADAPTATION 1: provenance for the name we just set —
      // both the automatic path and an explicit /auto-name regen are
      // model-generated, so both are marked source "llm".
      recordProvenance(pi, title);
      warned = false;
      forget();
      clearHold();
      if (ctx.hasUI) ctx.ui.notify(`Session named: ${title}`, "info");
    } catch (error: unknown) {
      if (controller.signal.aborted) return;
      const message = error instanceof Error ? error.message : "Unknown error";
      const at = Date.now();
      let next: number | undefined;
      if (isLimit(message)) {
        const until = limitEnds(message, at);
        writeHold({ provider: currentConfig.provider, model: currentConfig.model, until, reason: message });
        next = until;
      } else if (failures < RETRY_MS.length) {
        next = at + (RETRY_MS[failures] ?? 0);
      }
      failures += 1;
      if (!force && next !== undefined && failures <= RETRY_MS.length) later(ctx, next);
      else notBefore = at + currentConfig.cooldownMs;
      if (!warned && ctx.hasUI) {
        const again = next === undefined ? "" : ` Next try ${new Date(next).toLocaleString()}.`;
        ctx.ui.notify(`Automatic session naming failed: ${message}.${force ? "" : again}`, "warning");
        warned = true;
      }
    } finally {
      gate.finish(controller);
    }
  };

  pi.on("before_agent_start", (event, ctx) => {
    const text = (event as { prompt?: unknown }).prompt;
    if (typeof text === "string" && !hasEvidence(prompt)) prompt = text;
    // beside the turn: not awaited, and nothing of it is returned
    void run(ctx, false).catch(() => undefined);
    return undefined;
  });

  pi.on("agent_settled", async (_event, ctx) => {
    await run(ctx, false);
  });

  pi.on("session_info_changed", (event) => {
    if (event.name) {
      gate.shutdown();
      forget();
    }
  });

  pi.on("session_shutdown", () => {
    gate.shutdown();
    forget();
  });

  pi.registerCommand("auto-name", {
    description: "Generate or replace the session name",
    handler: async (_args, ctx) => {
      const currentConfig = config;
      if (!currentConfig) {
        if (ctx.hasUI) ctx.ui.notify("Automatic session naming is not initialized", "warning");
        return;
      }
      if (pi.getSessionName() && ctx.hasUI) {
        const confirmed = await ctx.ui.confirm(
          "Replace session name?",
          `Generate a new name with ${modelLabel(currentConfig)}?`,
        );
        if (!confirmed) return;
      }
      await run(ctx, true);
    },
  });
}
