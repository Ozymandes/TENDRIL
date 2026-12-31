# tendril-auto-name — vendored from pi-auto-session-name@0.1.1

- Upstream: `pi-auto-session-name` version **0.1.1** by Pat Woz (patlux),
  https://github.com/patlux/pi-auto-session-name — MIT License (see
  `LICENSE`, preserved verbatim; upstream `package.json` declares
  `"license": "MIT"`).
- Provenance: installed from the published npm tarball
  `pi-auto-session-name-0.1.1.tgz`, sha256
  `f7cccb573f28377938fa8f8a24ce1397f604b1e26b9bf7c8bb01c7b1c33a15ab`
  (pristine copy + extracted sources kept under `upstream/`).
- Our pin: version `0.1.1-tendril.2` (see `VERSION`).

## What we changed (the full adaptation diff)

Layout: upstream `src/index.ts` → `index.ts`, `src/config.ts` →
`config.ts`, `src/title.ts` → `title.ts` (byte-identical, sha256
`b512841f3d3446acfd321935c3f576fbf7c0d5640fecfbaffeac7010deefa0f9`),
because Pi's loader auto-discovers `~/.pi/agent/extensions/<dir>/index.ts`
(docs/extensions.md §Extension Locations) with sibling helper modules.

1. **Provenance marker** (`index.ts`): after a successful automatic
   naming, append the TENDRIL provenance custom entry the courier also
   writes — `pi.appendEntry("tendril-title", {source:"llm", name})` —
   so the host reader classifies the name as generated (ranks below
   manual/native/scheduler, above the deterministic deriver). Guarded,
   best-effort; covers the automatic path and the explicit /auto-name
   regen. Manual/native names are never marked `llm`.
2. **Opt-in, default off** (`config.ts`): `DEFAULT_CONFIG.automatic` is
   `false` (upstream: `true`). Automatic naming runs only after
   `tendril naming enable` writes the global config with
   `automatic: true`. `/auto-name` stays a manual command (upstream
   behavior). `config.example.json` (the bundled template) ships
   `automatic: false`, provider `zai` / model `glm-5.3-flash` as the
   inexpensive default candidate, and `maxTitleChars: 48` to match the
   TENDRIL wire cap.
3. **Warning tag** (`index.ts`): config warnings print with the
   `[tendril-auto-name]` prefix instead of `[auto-session-name]`.

Everything else is upstream verbatim: RequestGate single-flight +
excerpt fingerprint + cooldown, the bounded excerpt builder (≤6
messages / ≤3000 chars each / ≤12000 total, compaction summaries
included), the title prompt and `normalizeTitle`, ticket-prefixing,
manual-name protection (set-name skip, `session_info_changed` abort,
confirmed regeneration), and the `/auto-name` command.

## Added (not upstream)

- `detect.ts` + `third-party-naming-packages.json`: pure duplicate-
  naming-extension detector shared with the host installer
  (`bin/tendril_naming.py` implements the same rule over the same list).
- `test/`: the hermetic node harness (fake pi-ai compat boundary; no
  network). NOT installed into `~/.pi/agent/extensions/` — the installer
  copies only `index.ts`, `config.ts`, `title.ts`, `LICENSE`,
  `ATTRIBUTION.md`.
- `package.json`: provenance manifest mirroring upstream's metadata with
  our name/version; NOT installed (the installed directory intentionally
  uses only the documented `index.ts` discovery form, so no manifest/
  entry double-discovery question can arise).

## v0.3.5 (`0.1.1-tendril.2`)

Adaptations 3 to 5, marked in `index.ts` and `title.ts`, and one new file, `recovery.ts`: the first prompt that holds a
task starts the request instead of the end of the turn; a failure is retried 30 s, 2 min, 10 min, 30 min and 2 h later;
a rate limit is held once for the whole host (`~/.local/state/tendril/naming-hold.json`) until the provider says it
ends; names are 2 to 5 words and at most 40 characters; subagents are not named.
