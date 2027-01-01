// tendril-auto-name — ADAPTATION 4 (v0.3.5): when a naming request fails.
//
// Upstream tried again only when the session settled again, so one 429 left
// an idle session unnamed for good; and with many sessions every one of them
// ran into the same limit. Now a failure is retried a few times, further
// apart each time, and a limit is held ONCE for all sessions of this host in
// a small state file: nobody asks before it is over. No secrets, no session
// content: provider, model, a time and the provider's own reason.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

/** Waits after the 1st, 2nd, … failure. After the last one the session asks again only when it works again. */
export const RETRY_MS: readonly number[] = [30_000, 120_000, 600_000, 1_800_000, 7_200_000];
const HOLD_DEFAULT_MS = 15 * 60_000;
const HOLD_MAX_MS = 8 * 86_400_000;

export interface Hold {
  provider: string;
  model: string;
  until: number;
  reason: string;
}

export function holdPath(): string {
  const dir = process.env.TENDRIL_STATE_DIR || path.join(os.homedir(), ".local", "state", "tendril");
  return path.join(dir, "naming-hold.json");
}

export function readHold(provider: string, model: string, now: number): Hold | undefined {
  try {
    const d = JSON.parse(fs.readFileSync(holdPath(), "utf8")) as Hold;
    if (d && d.provider === provider && d.model === model && typeof d.until === "number" && d.until > now) return d;
  } catch {
    // none
  }
  return undefined;
}

export function isLimit(message: string): boolean {
  return /\b429\b|rate.?limit|usage limit|quota|too many requests|limit (?:reached|exceeded)|insufficient (?:balance|credit)/i.test(message);
}

/** When the provider says the limit ends: a date, or a number of seconds; else a quarter of an hour. */
export function limitEnds(message: string, now: number): number {
  let at = now + HOLD_DEFAULT_MS;
  const date = /(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?/.exec(message);
  const wait = /(?:retry|try again|reset)[^0-9]{0,24}(\d+(?:\.\d+)?)\s*(ms|s\b|sec|m\b|min|h\b|hour)?/i.exec(message);
  if (date) {
    const t = Date.parse(`${date[1]}T${date[2]}${date[3] ?? ""}`);
    if (Number.isFinite(t) && t > now) at = t;
  } else if (wait) {
    const unit = (wait[2] ?? "s").toLowerCase();
    const scale = unit === "ms" ? 1 : unit.startsWith("m") ? 60_000 : unit.startsWith("h") ? 3_600_000 : 1_000;
    at = now + Number(wait[1]) * scale;
  }
  return Math.min(Math.max(at, now + 60_000), now + HOLD_MAX_MS);
}

export function writeHold(hold: Hold): void {
  try {
    const file = holdPath();
    fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
    const tmp = `${file}.tmp.${process.pid}`;
    fs.writeFileSync(tmp, JSON.stringify({ ...hold, reason: hold.reason.slice(0, 200) }), { mode: 0o600 });
    fs.renameSync(tmp, file);
  } catch {
    // each session then waits on its own
  }
}

export function clearHold(): void {
  try {
    fs.unlinkSync(holdPath());
  } catch {
    // none
  }
}
