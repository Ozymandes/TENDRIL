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
// Naming still happens inside the Pi process on agent_settled, using
// Pi's own provider credentials; no keys are stored or handled here.
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { loadConfig, modelLabel, type AutoSessionNameConfig } from "./config.ts";
import {
  buildConversationExcerpt,
  buildTitlePrompt,
  excerptFingerprint,
  findTicketId,
  normalizeTitle,
  prefixTitleWithTicket,
  type ConversationExcerpt,
} from "./title.ts";

// TENDRIL ADAPTATION 1: same marker customType + shape the TENDRIL
// courier (pi/tendril-session-title.ts) writes for host-queued names.
const TITLE_MARKER = "tendril-title";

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

  pi.on("session_start", async (_event, ctx) => {
    const loaded = await loadConfig({ cwd: ctx.cwd, projectTrusted: ctx.isProjectTrusted() });
    config = loaded.config;
    warned = false;
    for (const warning of loaded.warnings) console.warn(`[tendril-auto-name] ${warning}`);
  });

  const run = async (ctx: ExtensionContext, force: boolean): Promise<void> => {
    const currentConfig = config;
    if (!currentConfig) return;
    if (!force && (!currentConfig.automatic || pi.getSessionName())) return;

    const excerpt = buildConversationExcerpt(ctx.sessionManager, currentConfig);
    if (!excerpt.hasUserMessage || !excerpt.hasAssistantMessage || !excerpt.text) return;

    const controller = gate.begin(excerptFingerprint(excerpt), force, Date.now(), currentConfig.cooldownMs);
    if (!controller) return;

    try {
      const title = await generateTitle(ctx, currentConfig, excerpt, controller.signal);
      if (!force && pi.getSessionName()) return;

      pi.setSessionName(title);
      // TENDRIL ADAPTATION 1: provenance for the name we just set —
      // both the automatic path and an explicit /auto-name regen are
      // model-generated, so both are marked source "llm".
      recordProvenance(pi, title);
      warned = false;
      if (ctx.hasUI) ctx.ui.notify(`Session named: ${title}`, "info");
    } catch (error: unknown) {
      if (!controller.signal.aborted && !warned && ctx.hasUI) {
        const message = error instanceof Error ? error.message : "Unknown error";
        ctx.ui.notify(`Automatic session naming failed: ${message}`, "warning");
        warned = true;
      }
    } finally {
      gate.finish(controller);
    }
  };

  pi.on("agent_settled", async (_event, ctx) => {
    await run(ctx, false);
  });

  pi.on("session_info_changed", (event) => {
    if (event.name) gate.shutdown();
  });

  pi.on("session_shutdown", () => {
    gate.shutdown();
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
