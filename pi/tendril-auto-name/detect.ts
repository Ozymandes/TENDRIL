// tendril-auto-name — third-party naming-package collision detector.
//
// Pure function, no filesystem access: the caller hands in the parsed
// ~/.pi/agent/settings.json package list and the ~/.pi/agent/extensions
// directory listing, and gets back every entry that collides with a known
// third-party automatic session-naming package (two naming extensions
// fighting over setSessionName would rename sessions behind each other's
// backs — the installer refuses to add tendril-auto-name on top of one).
//
// The known-package list lives beside this file
// (third-party-naming-packages.json) and is shared verbatim with the
// host installer's Python implementation (bin/tendril_naming.py), so the
// two can never drift. Unit-tested from tests/test_naming.py (Python
// twin) and tests/test_naming_eval.py / detect-test.mjs (this file, via
// node, skipped when node is unavailable).
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

export interface NamingCollision {
  // where the collision was found: a settings.json packages entry or an
  // extensions-directory entry
  kind: "settings-package" | "extension-dir";
  // the raw entry as the caller supplied it
  entry: string;
  // which known package it matches
  match: string;
}

interface SettingsPackagesInput {
  // settings.json "packages": e.g. ["npm:pi-zai-mcp",
  // "git:github.com/edxeth/pi-auto-session-titles@v1"]
  packages: unknown;
  // extensions dir listing: file/dir basenames, e.g.
  // ["tendril-session-title.ts", "pi-sessions", "herdr-agent-state.ts"]
  extensionEntries: unknown;
}

function loadKnownPackages(): string[] {
  try {
    const parsed: unknown = JSON.parse(
      readFileSync(fileURLToPath(new URL("./third-party-naming-packages.json", import.meta.url)), "utf8"),
    );
    if (Array.isArray(parsed)) return parsed.filter((x): x is string => typeof x === "string");
  } catch {
    // fall through to the embedded list
  }
  return [
    "pi-auto-session-name",
    "@therynamo/pi-auto-session-name",
    "@tinysquid/pi-auto-session-name",
    "pi-session-auto-rename",
    "edxeth/pi-auto-session-titles",
    "@pixu1980/pi-sessions",
    "pi-sessions-turbo",
  ];
}

// "npm:@scope/name@1.2.3" → "@scope/name"; "npm:name" → "name";
// "git:github.com/owner/repo@v1" → "owner/repo"; "git:owner/repo" →
// "owner/repo". Bare entries pass through. A trailing @version is
// stripped: any "@" AFTER the first character starts a version (a
// leading "@" is a scope marker — "@scope/name" keeps its @).
export function normalizePackageEntry(entry: string): string {
  let s = String(entry ?? "").trim();
  if (s.startsWith("npm:")) s = s.slice(4);
  else if (s.startsWith("git:")) {
    s = s.slice(4);
    // git URLs carry a host part; keep the last two path segments
    // (owner/repo) as the package identity
    const noScheme = s.replace(/^[a-z]+:\/\//i, "");
    const segments = noScheme.split("/").filter(Boolean);
    if (segments.length >= 2) s = `${segments.at(-2)}/${segments.at(-1)}`;
  }
  const at = s.lastIndexOf("@");
  if (at > 0) s = s.slice(0, at);
  return s.toLowerCase();
}

function entryMatchesKnown(normalized: string, known: string): boolean {
  const k = known.toLowerCase();
  if (normalized === k) return true;
  // "owner/repo" entries also match a bare package named repo
  if (normalized.includes("/")) {
    const bare = normalized.split("/").pop() ?? "";
    if (bare && bare === k) return true;
  }
  // a bare known name with no slash matches a normalized owner/repo tail
  if (!k.includes("/") && normalized.endsWith("/" + k)) return true;
  return false;
}

// The detector. `packages` entries and `extensionEntries` basenames are
// matched against the known list; extension entries match with or
// without their .ts/.js suffix, and a directory's own name is matched
// as-is (its package.json, if any, is the caller's to inspect).
export function detectNamingPackageCollisions(input: SettingsPackagesInput): NamingCollision[] {
  const known = loadKnownPackages();
  const out: NamingCollision[] = [];
  const seen = new Set<string>();
  if (Array.isArray(input.packages)) {
    for (const raw of input.packages) {
      if (typeof raw !== "string" || !raw.trim()) continue;
      const normalized = normalizePackageEntry(raw);
      for (const k of known) {
        if (entryMatchesKnown(normalized, k)) {
          const key = `settings-package\x00${raw}`;
          if (!seen.has(key)) {
            seen.add(key);
            out.push({ kind: "settings-package", entry: raw, match: k });
          }
          break;
        }
      }
    }
  }
  if (Array.isArray(input.extensionEntries)) {
    for (const raw of input.extensionEntries) {
      if (typeof raw !== "string" || !raw.trim()) continue;
      const base = raw.trim().replace(/\.(ts|js|mjs)$/i, "").toLowerCase();
      for (const k of known) {
        const kBase = k.toLowerCase();
        const kTail = kBase.includes("/") ? kBase.split("/").pop()! : kBase;
        if (base === kBase || base === kTail) {
          const key = `extension-dir\x00${raw}`;
          if (!seen.has(key)) {
            seen.add(key);
            out.push({ kind: "extension-dir", entry: raw, match: k });
          }
          break;
        }
      }
    }
  }
  return out;
}
