#!/usr/bin/env python3
"""tendril_capacity — provider capacity section for the TENDRIL Link snapshot.

Derives, READ-ONLY, per-provider rate-limit state and token usage from the
harnesses' own local transcripts (Claude Code JSONL, Codex rollouts, pi
sessions) plus — only when the operator opts in — three network usage
endpoints. Output shape is contract §1 `capacity.providers[]`; state
thresholds are exactly: ready < 70 · pressure 70–89 · critical 90–97 ·
exhausted ≥ 98 or an active 429 with resets_at in the future · unknown when
no trusted window sample is within the adapter's staleness bound (local
transcripts 6 h, network 30 min).

Token accounting — billable-equivalent tokens per provider; CACHE READS
ARE NEVER COUNTED INTO THE HEADLINE (counting them inflates a heavy day
by orders of magnitude — the 67M-tokens-a-day smoke bug). Every
measurement keeps its components {input, output, cache_write,
cache_read}; the headline `tokens` = input + output + cache_write and
cache_read is EMITTED SEPARATELY (labelled on the wire) so a UI can
show it — never folded into the headline silently:
- claude (JSONL message.usage): input_tokens + output_tokens +
  cache_creation_input_tokens; cache_read_input_tokens → cache_read;
- codex (rollout token_count): input_tokens − cached_input_tokens +
  output_tokens + cache_write_input_tokens (v0.3.1: cache writes are
  mapped; measured rollouts satisfy total = in + out + cache_write, so
  the write is separate from input — before this fix it silently read
  0); cached_input_tokens → cache_read (cumulative totals are
  differenced field-wise);
- pi (message.usage): input + output + cacheWrite; cacheRead →
  cache_read; reasoning is part of output where reported separately,
  never added.
A usage object that lacks the fields its definition needs is skipped,
never approximated.

Session attribution (v0.3.1): each per-file entry also carries a stable
session key (sha256 over the provider-native session id, first 16 hex —
the raw id never persists), the session cwd (host-side only, never the
wire's business unless a pane is live), first/last activity stamps and
the live-pane stamp (pane_id + workspace id + a forward workspace
ledger, recorded only when a pane with that session is listed — history
is never back-filled). Pi fork files replay their parent's transcript
WITH usage attached: usage-bearing assistant messages carry a stable
`id`, and a fork skips every id already counted in its parent file
(bounded rolling set, PI_IDS_CAP newest ids), so replay is counted
exactly once while the fork's genuinely new messages stay its own
spend. Pi run-* children are separate API spend (no id overlap) and are
summed as-is. Claude Code sidechain transcripts (<sessionId>/subagents/)
are outside the scan glob and stay EXCLUDED (labelled, not hidden).

Fork lineage (v0.3.1 r2): dedup walks the WHOLE ancestor chain
(grandparent → fork → fork-of-fork …, depth ≤ PI_LINEAGE_DEPTH = 8),
following header parentSession ids; each generation records exactly its
own NEW ids, so the union of the chain's sets is precisely the inherited
mass and the deepest fork counts only its genuinely new messages. Past
the depth cap the entry is flagged `dedup_capped` and the usage export
reports it in `unattributed.reasons` — an explicit signal, never a
silent double count. Cold-evicted ancestors drop their id sets (see
tombstones): such a link degrades to counted-once-per-file behaviour
(documented).

By-model fidelity (§12): `by_model` covers EXACTLY the same 7 host-local
days as `tokens_by_day` (`by_model_window_days: 7`) — models a harness
recorded only outside the window (stale weeks) are excluded, and models
with zero tokens in the window are excluded. `today_by_model` covers
today only. Each day of `tokens_by_day` carries its OWN split,
`by_model: [{model, tokens}]` (headline semantics, uncapped, largest
first — the rows sum to that day's `tokens`; a day with tokens but no
per-model attribution omits the key rather than inventing a split, so a
UI never colours a day from the week's shares). Model ids pass through verbatim (sanitized for the wire
only — no remapping, no family folding). When the labelled source
cannot attribute tokens per model at all, `by_model` is null +
`by_model_unavailable_reason`. Every list carries its provenance:
`days_source` / `by_model_source` = the contributing local transcript
sources ("local_transcripts:claude_code", "local_transcripts:pi",
"local_transcripts:codex"), and — only when one provider's tokens come
from MULTIPLE harness logs — `by_harness` {harness: 7-day headline
tokens} so a UI can say "Claude Code 6.1M · Pi via claude-bridge 3.3M".
Provider-usage-API windows keep their own `source` (provider_api ids)
and are NEVER summed into transcript token counts. Per-model day
buckets in the cache are pruned past 35 days: bounded growth.

Privacy contract (structural, like tendril_telemetry):
- transcript CONTENT is never retained: no prompts, no commands, no paths in
  output — only token counts, model ids, day dates and window numbers;
- network adapters read ONLY the one credential subtree they need, keep it in
  memory for the single GET, and never write it anywhere; failures are stored
  as a classification word ("auth"/"rate"/"http"/"net"/"shape"/
  "nocred"), never as an
  exception text, and no response body is ever read on error;
- nothing secret is ever cached: the cache holds paths, numbers, dates and
  model names — nothing else.

Never fabricate: a field that cannot be derived reliably is omitted (the key
is absent). Provider presence is independent from metrics: an active,
configured or recently observed identity may appear with models/harnesses and
UNKNOWN state even when no quota percentage exists. Identity-only sightings
expire after 24 h; current 7-day usage or configured adapters retain their
provider independently.

Performance: transcripts are scanned INCREMENTALLY — a cache
(~/.cache/tendril/capacity.json, 0600, atomic) stores per-file accumulators
and a byte offset, so each call reads only appended bytes. A wall-clock
budget covers all files per call; files past it advance on the next call.
The last assembled section is cached too, so `snapshot_section()` serves it
instantly while refresh work continues in the background of later calls.
Full accumulator entries are bounded (MAX_CACHE_ENTRIES = 4096 ≥ the
discovery cap): a host with more transcript files than that collapses its
long-cold files (> 30 days untouched, COLD_AFTER_S) to tiny tombstones
{size, mtime, final per-day totals} so a steady pass does ZERO reads for
them; a warm-up resumes from the same offsets (per-model attribution of
the cold history is not rebuilt).

Network adapters (`claude_oauth`, `codex_wham`, `zai_quota`) are default OFF;
`tendril capacity enable <id>` opts in (~/.config/tendril/capacity.json).
GET only, Bearer only, 10 s timeout, single attempt, response schema-
projected to numbers before storage, min interval 300 s, 2× backoff on
failures, never retried after 401 until the credential file or the enabled
config changes. The scheduler tick keeps the enabled adapters fresh via
`background_refresh()` (bounded, non-blocking lock) — `capacity --refresh`
stays the manual backstop.

Stdlib only; every failure mode degrades to "no data" — never an error.
"""
import contextlib
import fcntl
import glob
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# ---------- tunables (module-level so tests can patch) ----------
HOME = os.path.realpath(os.path.expanduser("~"))
CACHE_DIR = os.path.expanduser("~/.cache/tendril")
CACHE_FILE = os.path.join(CACHE_DIR, "capacity.json")
CONFIG_DIR = os.path.expanduser("~/.config/tendril")
CONFIG_FILE = os.path.join(CONFIG_DIR, "capacity.json")
BUDGET_S = 1.0              # snapshot_section default wall-clock budget
REFRESH_BUDGET_S = 30.0     # CLI --refresh: generous, cold backfills fit
BG_BUDGET_S = 12.0          # scheduler-tick background refresh: covers a
#                            single worst-case 10 s fetch (≤ 12 s wall),
#                            never delays a launch (the tick calls it after)
CATCHUP_GRACE_S = 8.5       # extra allowance for one cold full backfill
LOCAL_MIN_S = 60            # min interval between local transcript scans
NET_MIN_S = 300             # min interval between network checks
NET_BUDGET_MIN_S = 11.0     # budget must cover a 10 s fetch to allow network
NET_TIMEOUT_S = 10          # per-request hard timeout
BACKOFF_BASE_S = NET_MIN_S  # first failure waits one min interval
BACKOFF_CAP_S = 6 * 3600    # ... doubling, capped
LOCAL_STALE_S = 6 * 3600    # local window sample older than this: unknown
NET_STALE_S = 1800          # network window sample older than this: unknown
MAX_CACHE_ENTRIES = 4096
MAX_TOMBSTONES = 2048            # cold files kept as tiny summaries: no
#                                rescans of unchanged files, ever (a
#                                warm-up resumes from the same offsets)
COLD_AFTER_S = 30 * 86400        # files untouched this long sit outside
#                                the usage window; their full accumulators
#                                (per-model buckets, id sets) collapse to
#                                a tombstone {size, mtime, final totals}
MAX_FILES = 4096
HUGE_LINE = 256 * 1024      # above this: regex windows instead of json.loads
HEAD_BYTES = 512
WINDOW_BYTES = 4096
MAX_READ_BODY = 1024 * 1024
MAX_CRED_BYTES = 256 * 1024

PRESSURE_PCT, CRITICAL_PCT, EXHAUSTED_PCT = 70.0, 90.0, 98.0

# bumped whenever token accounting or window semantics change (the cache
# holds per-file accumulators; a definition change must not be mixed with
# numbers accumulated under the old definition)
ACC_VERSION = 6               # 6: codex cache_write_input_tokens mapped
#                             into the headline (was silently 0) and pi
#                             fork replay deduped by message id — old
#                             caches rebuild so no double count survives.
PI_IDS_CAP = 8192             # bounded rolling set of counted pi message
#                             ids per session file (fork-replay dedup);
#                             a fork replaying usage beyond a parent's
#                             newest PI_IDS_CAP counted ids may still
#                             double count that old tail — documented,
#                             bounded degradation.
PI_LINEAGE_DEPTH = 8          # dedup walks the WHOLE ancestor chain
#                             (grandparent → fork → fork-of-fork …) up to
#                             this many generations, unioning each
#                             ancestor's counted-id set — every generation
#                             records exactly its own NEW ids, so the
#                             union is precisely the inherited mass. Past
#                             the depth cap the entry is flagged
#                             dedup_capped and the export says so (an
#                             explicit signal, never a silent double
#                             count).
MDAY_KEEP_DAYS = 35           # per-model day buckets kept in the cache
#                             (7 emitted; 35 bounds growth across idle
#                             months while leaving prune headroom)

# Provider identity and capacity acquisition are deliberately separate.
# Discovery answers "which upstream providers are present/in use?" from
# session metadata, transcripts, configured adapters and active Herdr hints.
# Adapters answer the narrower question "which authoritative measurements can
# this provider expose?". Adding a provider is one registry row; an adapter is
# optional. Unknown identities remain visible through the generic projection.
PROVIDER_REGISTRY = {
    "claude": {
        "label": "Claude",
        "aliases": ("anthropic", "claude", "claude-bridge"),
        "adapter": "claude_oauth",
        "default_harness": "claude",
    },
    "codex": {
        "label": "OpenAI / Codex",
        "aliases": ("openai", "openai-codex", "codex"),
        "adapter": "codex_wham",
        "default_harness": "codex",
    },
    "zai": {
        "label": "Z.AI",
        "aliases": ("zai", "z.ai"),
        "adapter": "zai_quota",
        "default_harness": "pi",
    },
}
_PROVIDER_ALIAS = {
    alias: pid
    for pid, spec in PROVIDER_REGISTRY.items()
    for alias in spec["aliases"]
}
FIXED_PROVIDERS = {
    pid: spec["label"] for pid, spec in PROVIDER_REGISTRY.items()
}
DISCOVERY_RETENTION_S = 24 * 3600
MAX_DISCOVERED_PROVIDERS = 64

# Opt-in usage adapters. Registry rows own provider association and credential
# location; fetch/parsing stays adapter-specific. Default OFF; enabled via
# CONFIG_FILE. A provider can exist without any adapter.
CLAUDE_OAUTH_URL = "https://api.anthropic.com/api/oauth/usage"
CODEX_WHAM_URL = "https://chatgpt.com/backend-api/wham/usage"
ZAI_QUOTA_URL = "https://api.z.ai/api/monitor/usage/quota/limit"
ADAPTER_REGISTRY = {
    "claude_oauth": {
        "provider": "claude", "endpoint": CLAUDE_OAUTH_URL,
        "cred": ".claude/.credentials.json",
        "path": ("claudeAiOauth", "accessToken"),
        "plan": ("claudeAiOauth", "subscriptionType"),
        "headers": {"anthropic-beta": "oauth-2025-04-20"},
    },
    "codex_wham": {
        "provider": "codex", "endpoint": CODEX_WHAM_URL,
        "cred": ".codex/auth.json",
        "path": ("tokens", "access_token"),
        "headers": {},
    },
    "zai_quota": {
        "provider": "zai", "endpoint": ZAI_QUOTA_URL,
        "cred": ".pi/agent/auth.json",
        "path": ("zai", "key"),
        "headers": {},
    },
}
NET_IDS = tuple(ADAPTER_REGISTRY)
_NET_SPECS = ADAPTER_REGISTRY       # compatibility for focused tests


def _time():
    return time.time()


def _mono():
    return time.monotonic()


def _num(v):
    """int/float (bool excluded) else None."""
    return v if type(v) in (int, float) else None


def _iso_to_epoch(s):
    """ISO-8601 → epoch seconds; naive strings are treated as UTC. Accepts
    the bytes that the bounded regex windows return."""
    if isinstance(s, (bytes, bytearray)):
        s = bytes(s).decode("ascii", "replace")
    if not isinstance(s, str) or not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        t = datetime.fromisoformat(s)
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return t.timestamp()
    except ValueError:
        return None


def _any_ts(v):
    """Epoch seconds from an epoch-s / epoch-ms / ISO-8601 value."""
    n = _num(v)
    if n is not None:
        n = float(n)
        if n >= 1e12:
            n /= 1000.0                       # milliseconds
        return n if 1e8 < n < 4e9 else None
    return _iso_to_epoch(v)


def _resets_at(v, base):
    """resets_at as epoch seconds: epoch s/ms, ISO-8601, or seconds-from-now."""
    n = _num(v)
    if n is None:
        return _iso_to_epoch(v) if isinstance(v, str) else None
    n = float(n)
    if n >= 1e12:
        n /= 1000.0
    if 1e8 < n < 4e9:
        return int(n)
    if 0 <= n <= 60 * 86400:
        return int(base + n)                  # resets_in_seconds form
    return None


def _pct(v):
    """Utilization number → percent (reference semantics: a float in (0,1]
    that is not integral is a fraction; integers stay as-is)."""
    n = _num(v)
    if n is None or not (n >= 0) or n > 100:
        return None
    if n <= 1:
        return float(n) if float(n).is_integer() else round(n * 100.0, 1)
    return round(float(n), 1)


def _local_date(ts):
    """Host local date (contract: tokens_by_day uses host local dates)."""
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _sanitize_id(name):
    """Provider id for the wire: [a-z0-9._-], ≤ 32, never empty."""
    if not isinstance(name, str):
        return None
    out = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-")[:32]
    return out.strip("._-") or None


def _sanitize_token(name, cap=120):
    """Short wire-safe token (model ids, plan names)."""
    if not isinstance(name, str):
        return None
    out = re.sub(r"[^A-Za-z0-9._-]+", "-", name)[:cap].strip("-.")
    return out or None


def canonical_provider_id(raw):
    """Registry canonical id for an observed provider identity. Known
    aliases fold into one upstream provider; a previously unseen safe token
    stays itself so discovery never depends on a hard-coded provider list."""
    pid = _sanitize_id(raw)
    if pid is None:
        return None
    return _PROVIDER_ALIAS.get(pid, pid)


def provider_label(pid):
    """Stable display label for known providers; a safe generic identity for
    future providers. Never title-cases dotted ids into a false brand claim."""
    spec = PROVIDER_REGISTRY.get(pid)
    if spec:
        return spec["label"]
    return pid.replace("-", " ").replace("_", " ").strip().title()[:32] or pid


def _record_discovery(cache, hints, now):
    """Merge sanitized provider sightings into the bounded presence cache.

    `hints` is metadata only: {provider, model?, harness?, source?, seen_at?}.
    No prompt/session content or credential values are accepted or retained.
    One malformed hint drops alone.
    """
    if not isinstance(hints, (list, tuple)):
        return False
    presence = cache.setdefault("presence", {})
    before = json.dumps(presence, sort_keys=True, separators=(",", ":"))
    for hint in hints:
        if not isinstance(hint, dict):
            continue
        pid = canonical_provider_id(hint.get("provider"))
        if pid is None:
            continue
        seen = _any_ts(hint.get("seen_at")) or now
        if seen > now + 300 or now - seen > DISCOVERY_RETENTION_S:
            continue
        rec = presence.get(pid)
        if not isinstance(rec, dict):
            rec = {"last_seen_at": 0, "models": [], "harnesses": [],
                   "sources": []}
        previous_seen = rec.get("last_seen_at") or 0
        # Presence freshness is minute-granular like transcript scans. This
        # keeps the snapshot etag stable during 2 s foreground polling while
        # still bounding disappeared identity retention honestly.
        if previous_seen == 0 or seen - previous_seen >= LOCAL_MIN_S:
            rec["last_seen_at"] = max(previous_seen, int(seen))
        model = _sanitize_token(hint.get("model"))
        harness = _sanitize_id(hint.get("harness"))
        source = _sanitize_id(hint.get("source")) or "session_metadata"
        if model and model not in rec["models"]:
            rec["models"] = (rec["models"] + [model])[-8:]
        if harness and harness not in rec["harnesses"]:
            rec["harnesses"] = (rec["harnesses"] + [harness])[-8:]
        if source not in rec["sources"]:
            rec["sources"] = (rec["sources"] + [source])[-8:]
        presence[pid] = rec
    # A partial provider is useful only for a bounded period after the last
    # active/session sighting. Current usage/adapters retain providers through
    # their own authoritative data independently of this cache.
    for pid in list(presence):
        rec = presence.get(pid)
        if not isinstance(rec, dict) or now - (rec.get("last_seen_at") or 0) > DISCOVERY_RETENTION_S:
            presence.pop(pid, None)
    while len(presence) > MAX_DISCOVERED_PROVIDERS:
        oldest = min(presence, key=lambda p: presence[p].get("last_seen_at") or 0)
        presence.pop(oldest, None)
    after = json.dumps(presence, sort_keys=True, separators=(",", ":"))
    return before != after


def _configured_discovery(home, now):
    """Provider identities implied by configured adapter credentials. Only
    file presence is inspected here; credential contents remain adapter-only."""
    out = []
    for aid, spec in ADAPTER_REGISTRY.items():
        path = os.path.join(home, spec["cred"])
        try:
            st = os.stat(path)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode):
            out.append({"provider": spec["provider"],
                        "harness": PROVIDER_REGISTRY[spec["provider"]]["default_harness"],
                        "source": "configured_adapter", "seen_at": now})
    return out


# ---------- per-day accumulators ----------
def _comp(inp=0, out=0, cw=0, cr=0):
    """One token measurement split into components. `tok` — the billable
    headline — is input + output + cache_write and NEVER counts cache
    reads (module docstring); `cr` rides alongside and is emitted
    separately (labelled), never folded into the headline."""
    return {"tok": int(inp) + int(out) + int(cw), "in": int(inp),
            "out": int(out), "cw": int(cw), "cr": int(cr)}


def _comp_add(dst, src):
    """Accumulate only the keys src actually carries: a full v4 record
    keeps tok == in+out+cw exact; a headline-only record (pre-v4 shape)
    never grows zero-valued component keys that would fake a split."""
    for k in ("tok", "in", "out", "cw", "cr"):
        if k in src:
            dst[k] = dst.get(k, 0) + int(src[k] or 0)


def _coerce_comp(v):
    """A component record from the cache; a bare int (pre-v4 shape) is a
    headline total with no recorded split — taken as-is, never guessed."""
    if isinstance(v, dict):
        return v
    if isinstance(v, int) and not isinstance(v, bool):
        return {"tok": v}
    return None


def _day_add(days, ts, comp, cost=None):
    """Bucket tokens (and pi cost) under the host-local date of ts."""
    if ts is None or not comp or not comp.get("tok"):
        return
    date = _local_date(ts)
    b = days.setdefault(date, {"tok": 0})
    _comp_add(b, comp)
    if cost is not None:
        b["cost"] = b.get("cost", 0.0) + float(cost)


def _model_add(mday, model, ts, comp):
    if not model or ts is None or not comp or not comp.get("tok"):
        return
    per = mday.setdefault(model, {})
    date = _local_date(ts)
    b = per.get(date)
    if not isinstance(b, dict):
        b = per[date] = {}
    _comp_add(b, comp)
    if len(per) > MDAY_KEEP_DAYS + 2:         # bounded even if never pruned
        for old in sorted(per)[:-MDAY_KEEP_DAYS]:
            per.pop(old, None)


# v0.3.3 sub-daily consumption: every usage record carries its own time, so
# spend is also kept in 15-minute slots of absolute time (every UTC offset
# in use is a multiple of 15 min, so slots line up with any local clock).
# A record counts in the slot its call FINISHED in — that is what the
# transcripts stamp. Recent only: the daily buckets stay the long record.
SLOT_S = 900
SLOT_KEEP_S = 8 * 86400


def _slot_add(agg, model, ts, comp):
    """Same guard as _day_add, so slots and days always cover the same
    records. An unnamed model is kept under "" — never guessed."""
    if ts is None or not comp or not comp.get("tok") or "in" not in comp:
        return
    per = agg.setdefault("slots", {}).setdefault(
        str(model)[:120] if model else "", {})
    k = str(int(ts) // SLOT_S)
    b = per.setdefault(k, [0, 0, 0, 0])
    for i, c in enumerate(("in", "out", "cw", "cr")):
        b[i] += int(comp.get(c) or 0)


def _prune_slots(agg, now):
    slots = agg.get("slots")
    if not isinstance(slots, dict):
        return
    first = (int(now) - SLOT_KEEP_S) // SLOT_S
    for model in list(slots):
        per = slots[model]
        if isinstance(per, dict):
            for k in [k for k in per if not k.isdigit() or int(k) < first]:
                per.pop(k)
        if not per:
            slots.pop(model)
    if not slots:
        agg.pop("slots")


def _prune_days(days, today):
    for date in [d for d in days if d > today]:
        days.pop(date, None)


def _prune_mday(mday, cutoff):
    """Drop per-model day buckets older than the cutoff date: by_model
    speaks for 7 days, 35 kept bounds cache growth across idle months."""
    for model in [m for m in list(mday) if isinstance(mday.get(m), dict)]:
        per = mday[model]
        for date in [d for d in per if d < cutoff]:
            per.pop(date, None)
        if not per:
            mday.pop(model, None)


def _prune_cache_mdays(cache, now):
    """Bound EVERY per-model day map in the cache (all pi providers too):
    a model seen once must not sit in the cache forever. Runs each
    collect; the 7-day by_model window only ever reads newer buckets."""
    cutoff = _local_date(now - MDAY_KEEP_DAYS * 86400)
    for e in (cache.get("files") or {}).values():
        if not isinstance(e, dict):
            continue
        _prune_slots(e, now)
        if isinstance(e.get("mday"), dict):
            _prune_mday(e["mday"], cutoff)
        provs = e.get("prov")
        if isinstance(provs, dict):
            for agg in provs.values():
                if isinstance(agg, dict):
                    _prune_slots(agg, now)
                if isinstance(agg, dict) \
                        and isinstance(agg.get("mday"), dict):
                    _prune_mday(agg["mday"], cutoff)


# ---------- claude transcript (projects/*/<uuid>.jsonl) ----------
_RE_CL_IN = re.compile(rb'"input_tokens":(\d+)')
_RE_CL_OUT = re.compile(rb'"output_tokens":(\d+)')
_RE_CL_CW = re.compile(rb'"cache_creation_input_tokens":(\d+)')
_RE_CL_CR = re.compile(rb'"cache_read_input_tokens":(\d+)')
_RE_CL_MODEL = re.compile(rb'"model":"([^"\\]{1,120})"')
_RE_CL_RESETSAT = re.compile(rb'"resetsAt":(\d{9,13})')
_RE_CL_RLTYPE = re.compile(rb'"rateLimitType":"([a-z0-9_]{1,40})"')
_RE_CL_STATUS = re.compile(rb'"apiErrorStatus":(\d{3})')

_RL_KIND = {"five_hour": "session", "seven_day": "weekly",
            "seven_day_opus": "weekly", "seven_day_opus_1x": "weekly"}


def _cl_usage_numbers(u):
    """claude token components: billable = input + output + cache_creation
    — cache reads are EXCLUDED from the headline and counted separately
    (module docstring). None when the billable fields are all absent."""
    vals = [_num(u.get("input_tokens")), _num(u.get("output_tokens")),
            _num(u.get("cache_creation_input_tokens"))]
    if all(v is None for v in vals):
        return None
    return _comp(int(vals[0] or 0), int(vals[1] or 0), int(vals[2] or 0),
                 int(_num(u.get("cache_read_input_tokens")) or 0))


def _cl_note_429(d, entry, ts, now):
    """apiErrorStatus 429 (or a rate_limit error) + quotaLimits → the
    active-rate-limit record. Type-agnostic: error events need not be
    assistant lines. quotaLimits sits under message or at top level.
    Keep the newest one only."""
    err = d.get("error")
    status = _num(d.get("apiErrorStatus"))
    if status != 429 and not (err == "rate_limit"
                              or (isinstance(err, str)
                                  and "rate_limit" in err)):
        return
    if ts is None:
        ts = _iso_to_epoch(d.get("timestamp"))
    q = d.get("quotaLimits")
    if not isinstance(q, dict):
        m = d.get("message")
        q = m.get("quotaLimits") if isinstance(m, dict) else None
    if not isinstance(q, dict):
        return
    resets = _any_ts(q.get("resetsAt"))
    if resets is None:
        return
    kind = _RL_KIND.get(q.get("rateLimitType"))
    seen = ts if ts is not None else now
    cur = entry.get("r429")
    if cur is None or (seen or 0) >= (cur.get("observed_at") or 0):
        entry["r429"] = {"resets_at": int(resets), "kind": kind,
                         "observed_at": seen}


def _cl_obj(d, entry, now, path=None, parent_ids=None):
    if d.get("type") != "assistant":
        return
    if entry.get("cwd") is None:
        cwd = d.get("cwd")
        if isinstance(cwd, str) and cwd:
            entry["cwd"] = cwd[:512]        # host-side only; never the wire
    ts = _iso_to_epoch(d.get("timestamp"))
    m = d.get("message")
    if not isinstance(m, dict):
        m = {}
    u = m.get("usage")
    if isinstance(u, dict):
        comp = _cl_usage_numbers(u)
        if comp and comp.get("tok"):
            _note_ts(entry, ts)
            _day_add(entry["days"], ts, comp)
            _model_add(entry["mday"], m.get("model"), ts, comp)
            _slot_add(entry, m.get("model"), ts, comp)


def _cl_huge(raw, entry, now):
    """Over-long (image-bearing) line: bounded regex windows only."""
    ts = _iso_to_epoch(_rx_win(raw, _RE_ISO_TS, HEAD_BYTES))
    if b'"usage"' in raw:
        win = _at_win(raw, b'"usage"')
        m_in, m_out, m_cw = (_RE_CL_IN.search(win), _RE_CL_OUT.search(win),
                             _RE_CL_CW.search(win))
        m_cr = _RE_CL_CR.search(win)
        comp = _comp(int(m_in.group(1)) if m_in else 0,
                     int(m_out.group(1)) if m_out else 0,
                     int(m_cw.group(1)) if m_cw else 0,
                     int(m_cr.group(1)) if m_cr else 0)
        if comp["tok"]:                    # cache reads excluded
            _note_ts(entry, ts)
            _day_add(entry["days"], ts, comp)
            mm = _RE_CL_MODEL.search(raw[:HEAD_BYTES])
            model = mm.group(1).decode("utf-8", "replace") if mm else None
            _model_add(entry["mday"], model, ts, comp)
            _slot_add(entry, model, ts, comp)
    if b'"quotaLimits"' in raw:
        win = _at_win(raw, b'"quotaLimits"')
        resets = _RE_CL_RESETSAT.search(win)
        status = _RE_CL_STATUS.search(raw[:HEAD_BYTES]) \
            or _RE_CL_STATUS.search(raw[-HEAD_BYTES:])
        rltype = _RE_CL_RLTYPE.search(win)
        if resets and status and int(status.group(1)) == 429:
            r = _any_ts(int(resets.group(1)))     # s or ms → epoch seconds
            if r is not None:
                seen = ts if ts is not None else now
                cur = entry.get("r429")
                if cur is None or (seen or 0) >= (cur.get("observed_at") or 0):
                    entry["r429"] = {
                        "resets_at": int(r),
                        "kind": _RL_KIND.get(
                            rltype.group(1).decode("utf-8", "replace")
                        ) if rltype else None,
                        "observed_at": seen}


def _cl_line(raw, entry, now, path=None, parent_ids=None):
    if len(raw) > HUGE_LINE:
        _cl_huge(raw, entry, now)
        return
    if not (b'"type":"assistant"' in raw or b'"type": "assistant"' in raw
            or b'"quotaLimits"' in raw or b'"apiErrorStatus"' in raw):
        return
    try:
        d = json.loads(raw)
    except Exception:
        return
    if isinstance(d, dict):
        _cl_obj(d, entry, now)            # tokens: assistant lines only
        _cl_note_429(d, entry, None, now)  # 429: any line shape


# ---------- codex rollout (sessions/YYYY/MM/DD/rollout-*.jsonl) ----------
_RE_CX_IN = re.compile(rb'"input_tokens":(\d{1,12})')
_RE_CX_CACHED = re.compile(rb'"cached_input_tokens":(\d{1,12})')
_RE_CX_CW = re.compile(rb'"cache_write_input_tokens":(\d{1,12})')
_RE_CX_OUT = re.compile(rb'"output_tokens":(\d{1,12})')
_RE_CX_USED = re.compile(rb'"used_percent":(\d{1,3}(?:\.\d+)?)')
_RE_CX_RESET = re.compile(rb'"resets_at":("?[^,"}]{1,40}"?)')
_RE_CX_RESET_IN = re.compile(rb'"resets_in_seconds":(\d{1,9})')
_RE_CX_WMIN = re.compile(rb'"window_minutes":(\d{1,6})')
_RE_CX_PLAN = re.compile(rb'"plan_type":"([A-Za-z0-9._-]{1,32})"')


def _cx_turn(u):
    """codex token components for one API call: billable = input − cached
    + output + cache_write (measured rollouts satisfy total = in + out +
    cache_write, so the write is separate from input; v0.3.1 maps it —
    it silently read 0 before). Cached input is a cache READ — separate,
    never in the headline, module docstring. None without input/output
    fields."""
    i = _num(u.get("input_tokens"))
    c = _num(u.get("cached_input_tokens"))
    o = _num(u.get("output_tokens"))
    w = _num(u.get("cache_write_input_tokens"))
    if i is None and o is None:
        return None
    cached = int(c or 0)
    return _comp(max(0, int(i or 0) - cached), int(o or 0),
                 max(0, int(w or 0)), cached)


def _cx_window(rec, now, ts, entry):
    """rate_limits.primary/secondary → trusted window sample (newest wins)."""
    if not isinstance(rec, dict):
        return
    out = {}
    for slot, kind in (("primary", "session"), ("secondary", "weekly")):
        w = rec.get(slot)
        if not isinstance(w, dict):
            continue                          # null secondary is normal
        used = _pct(w.get("used_percent"))
        if used is None:
            used = _pct(w.get("utilization"))
        resets = _resets_at(w.get("resets_at"), ts if ts is not None else now)
        if resets is None:
            rin = _num(w.get("resets_in_seconds"))
            if rin is not None and 0 <= rin <= 60 * 86400:
                resets = int((ts if ts is not None else now) + rin)
        wmin = _num(w.get("window_minutes"))
        entry_w = {"kind": kind}
        if used is not None:
            entry_w["used_pct"] = used
        if resets is not None:
            entry_w["resets_at"] = int(resets)
        if wmin is not None and 0 < wmin <= 60 * 24 * 31:
            entry_w["window_min"] = int(wmin)
        out[kind] = entry_w
    if not out:
        return
    seen = ts if ts is not None else now
    cur = entry.get("limit") if isinstance(entry.get("limit"), dict) else None
    if cur is None or seen >= (cur.get("observed_at") or 0):
        plan = _sanitize_token(rec.get("plan_type"), 16)
        if plan:
            plan = plan.lower()
        entry["limit"] = {"windows": out, "observed_at": seen, "plan": plan}


def _cx_meta(raw, entry):
    """Codex session_meta: the native session id (hashed immediately) and
    the cwd (host-side only). Present in the first lines of every rollout."""
    try:
        d = json.loads(raw)
    except Exception:
        return
    p = d.get("payload")
    if not isinstance(p, dict) or p.get("type") != "session_meta":
        return
    if entry.get("session_key") is None:
        sid = p.get("id") or p.get("session_id")
        if isinstance(sid, str) and sid:
            entry["session_key"] = _session_key(sid)
    if entry.get("cwd") is None:
        cwd = p.get("cwd")
        if isinstance(cwd, str) and cwd:
            entry["cwd"] = cwd[:512]


def _cx_turn_context(raw, entry):
    """The model of the calls that follow (codex names it once per turn)."""
    try:
        p = json.loads(raw).get("payload")
    except Exception:
        return
    model = p.get("model") if isinstance(p, dict) else None
    if isinstance(model, str) and model:
        entry["cx_model"] = model[:120]


def _cx_obj(d, entry, now, path=None, parent_ids=None):
    if d.get("type") != "event_msg":
        return
    p = d.get("payload")
    if not isinstance(p, dict) or p.get("type") != "token_count":
        return
    ts = _iso_to_epoch(d.get("timestamp"))
    info = p.get("info")
    if isinstance(info, dict):
        comp = None
        last = info.get("last_token_usage")
        total = info.get("total_token_usage")
        if isinstance(last, dict):
            comp = _cx_turn(last)         # this event's call: bucket directly
        elif isinstance(total, dict):
            cur = {"in": int(_num(total.get("input_tokens")) or 0),
                   "cached": int(_num(total.get("cached_input_tokens")) or 0),
                   "out": int(_num(total.get("output_tokens")) or 0),
                   "cw": int(_num(total.get("cache_write_input_tokens")) or 0)}
            prev = entry.get("prev") if isinstance(entry.get("prev"), dict) \
                else None
            if prev is not None:          # field-wise delta of the totals
                d_in = cur["in"] - prev["in"]
                d_c = cur["cached"] - prev["cached"]
                d_out = cur["out"] - prev["out"]
                d_cw = cur["cw"] - prev["cw"]
                if 0 <= d_in < 10 ** 9 and 0 <= d_c <= d_in \
                        and 0 <= d_out < 10 ** 9 and 0 <= d_cw < 10 ** 9:
                    comp = _comp(max(0, d_in - d_c), d_out, d_cw, d_c)
            entry["prev"] = cur           # first sight only seeds the delta
        if comp and comp.get("tok"):
            _note_ts(entry, ts)
            _day_add(entry["days"], ts, comp)
            _model_add(entry["mday"], entry.get("cx_model"), ts, comp)
            _slot_add(entry, entry.get("cx_model"), ts, comp)
    _cx_window(p.get("rate_limits"), now, ts, entry)


def _cx_huge(raw, entry, now):
    ts = _iso_to_epoch(_rx_win(raw, _RE_ISO_TS, HEAD_BYTES))
    if b'"last_token_usage"' in raw:
        win = _at_win(raw, b'"last_token_usage"')
        mi, mc, mo = (_RE_CX_IN.search(win), _RE_CX_CACHED.search(win),
                      _RE_CX_OUT.search(win))
        mw = _RE_CX_CW.search(win)
        if mi is not None or mo is not None:
            cached = int(mc.group(1)) if mc else 0
            comp = _comp(max(0, int(mi.group(1) if mi else 0) - cached),
                         int(mo.group(1)) if mo else 0,
                         int(mw.group(1)) if mw else 0, cached)
            if comp["tok"]:
                _note_ts(entry, ts)
                _day_add(entry["days"], ts, comp)
                _model_add(entry["mday"], entry.get("cx_model"), ts, comp)
                _slot_add(entry, entry.get("cx_model"), ts, comp)
    if b'"rate_limits"' in raw:
        at = raw.find(b'"rate_limits"')
        win = raw[at:at + 2 * WINDOW_BYTES]
        used = _RE_CX_USED.search(win)
        reset = _RE_CX_RESET.search(win) or _RE_CX_RESET_IN.search(win)
        wmin = _RE_CX_WMIN.search(win)
        if used:
            seen = ts if ts is not None else now
            resets = None
            if reset:
                val = reset.group(1).strip(b'"')
                if b"resets_in_seconds" in reset.re.pattern.encode():
                    resets = int((seen or now) + int(val)) if val.isdigit() \
                        else None
                else:
                    resets = _resets_at(
                        val.decode("utf-8", "replace"), seen or now)
            w = {"kind": "session", "used_pct": float(used.group(1))}
            if resets:
                w["resets_at"] = int(resets)
            if wmin:
                w["window_min"] = int(wmin.group(1))
            cur = entry.get("limit") \
                if isinstance(entry.get("limit"), dict) else None
            if cur is None or seen >= (cur.get("observed_at") or 0):
                pm = _RE_CX_PLAN.search(win)
                plan = pm.group(1).decode("utf-8", "replace").lower() if pm \
                    else None
                entry["limit"] = {"windows": {"session": w},
                                  "observed_at": seen, "plan": plan}


def _cx_line(raw, entry, now, path=None, parent_ids=None):
    if len(raw) > HUGE_LINE:
        _cx_huge(raw, entry, now)
        return
    if b'"session_meta"' in raw and (entry.get("cwd") is None
                                     or entry.get("session_key") is None):
        _cx_meta(raw, entry)
    if b'"turn_context"' in raw[:400]:
        _cx_turn_context(raw, entry)
        return
    if b'"token_count"' in raw:
        try:
            d = json.loads(raw)
        except Exception:
            return
        if isinstance(d, dict):
            _cx_obj(d, entry, now)


# ---------- pi session (sessions/**/*.jsonl) ----------
_RE_PI_IN = re.compile(rb'"input":(\d+)')
_RE_PI_OUT = re.compile(rb'"output":(\d+)')
_RE_PI_CW = re.compile(rb'"cacheWrite":(\d+)')
_RE_PI_CR = re.compile(rb'"cacheRead":(\d+)')
_RE_PI_PROV = re.compile(rb'"provider":"([^"\\]{1,64})"')
_RE_PI_MODEL = re.compile(rb'"model":"([^"\\]{1,120})"')
_RE_PI_MS_TS = re.compile(rb'"timestamp":(\d{10,16})')
_RE_ISO_TS = re.compile(rb'"timestamp":"([0-9T:.+\-Z]{10,40})"')


_NON_PROVIDER_ROUTES = {"optollm"}


def _session_key(native):
    """Stable wire-safe session key: sha256 over the provider-native
    session id, first 16 hex. The raw id never reaches the cache or the
    wire (privacy contract)."""
    if not isinstance(native, str) or not native:
        return None
    return hashlib.sha256(native.encode("utf-8", "replace")).hexdigest()[:16]


def _note_ts(entry, ts):
    """Track first + last activity (epoch seconds) for a session entry."""
    if not ts:
        return
    if ts > (entry.get("last_ts") or 0):
        entry["last_ts"] = ts
    first = entry.get("first_ts") or 0
    if not first or ts < first:
        entry["first_ts"] = ts


def _pi_note_id(entry, mid):
    """Record a counted usage-bearing message id (fork-replay dedup).
    Bounded: when the set passes PI_IDS_CAP the OLDEST ids are dropped
    (insertion order = scan order), so the newest PI_IDS_CAP counted ids
    always stay dedup-able. Only the hash-free in-memory set of the raw
    ids' HASHES would be wrong here — these are the raw ids; they are
    message ids (not secrets) and they never leave the cache: the wire
    export carries only token aggregates."""
    ids = entry.get("ids")
    if not isinstance(ids, dict):
        ids = entry["ids"] = {}
    ids[mid] = None
    if len(ids) > PI_IDS_CAP:
        for k in list(ids)[:len(ids) - PI_IDS_CAP]:
            ids.pop(k, None)


def _pi_replayed(entry, mid, parent_ids):
    """True when this exact usage-bearing message was already counted in
    ANY ancestor file of a fork (full lineage, oldest first): skip it so a
    fork counts only its genuinely new spend. `parent_ids` is the ordered
    list of the ancestors' counted-id sets; the entry's own set guards
    against in-file re-counts."""
    if parent_ids:
        for ids in parent_ids:
            if mid in ids:
                return True
    ids = entry.get("ids")
    return isinstance(ids, dict) and mid in ids


def _pi_peek_header(path, entry):
    """Read ONLY the first line of a not-yet-scanned pi file to learn its
    session id and parentSession (fork lineage) before scheduling: the
    scan itself parses the same header later. Once per file, ever — the
    result persists on the entry; files without a header set peeked so
    they are not re-read every call."""
    entry["peeked"] = True
    try:
        with open(path, "rb") as f:
            raw = f.readline(HUGE_LINE)
    except OSError:
        return
    if raw:
        _pi_header(raw, entry)


def _pi_lineage_sets(entries, rp, by_key, depth=None, entry=None):
    """(sets, capped): the ancestor chain's counted-id sets, oldest
    first. Hops follow header parentSession ids (each generation records
    exactly its own NEW ids, so the union is exactly the inherited mass);
    the first hop falls back to the structural <stem>/forks/ → <stem>.jsonl
    parent when a header parent is unknown. `capped` means the chain
    continues beyond PI_LINEAGE_DEPTH — replay from those deeper
    generations may double count, and the caller flags the entry
    (dedup_capped) rather than staying silent. `by_key` maps session_key
    → realpath, built once per scan pass by the caller (updated as
    entries land). `entry` is the file being scheduled (it is not in
    `entries` yet — its header-derived parent_key comes from the peek)."""
    if depth is None:
        depth = PI_LINEAGE_DEPTH
    sets = []
    cur = rp
    hops = 0
    capped = False
    while hops < depth:
        cur_e = entry if (cur == rp and entry is not None) \
            else entries.get(cur)
        nxt = None
        if isinstance(cur_e, dict) and cur_e.get("parent_key"):
            nxt = by_key.get(cur_e["parent_key"])
        if nxt is None and hops == 0:
            nxt = _pi_family_parent(cur)   # structural first hop
        if not nxt or nxt == cur or nxt not in entries:
            break
        pe = entries[nxt]
        ids = pe.get("ids")
        if isinstance(ids, dict) and ids:
            sets.append(ids)
        hops += 1
        if hops >= depth:
            has_further = (isinstance(pe, dict)
                           and (pe.get("parent_key")
                                or _pi_family_parent(nxt)))
            if has_further and nxt in entries:
                capped = True
        cur = nxt
    return sets, capped


def _pi_family_parent(path):
    """Realpath of a fork's parent session file, from the pi layout only:
    forks live at <slug>/<stem>/forks/<name>.jsonl, so the parent file is
    <slug>/<stem>.jsonl (the session the fork replayed). Run-* children
    (<slug>/<stem>/<runId>/run-*/session.jsonl) are separate API spend —
    no dedup parent for them (None)."""
    if not path:
        return None
    parts = path.rsplit(os.sep, 2)
    if len(parts) < 3 or parts[-2] != "forks":
        return None
    return parts[-3] + ".jsonl"


def _pi_header(raw, entry):
    """Pi session header ({type:"session"}): the native session id is
    hashed immediately and the cwd captured (host-side only). One line,
    parsed once per entry."""
    try:
        d = json.loads(raw)
    except Exception:
        return
    if not isinstance(d, dict) or d.get("type") != "session":
        return
    if entry.get("session_key") is None:
        entry["session_key"] = _session_key(d.get("id"))
    if entry.get("parent_key") is None:
        entry["parent_key"] = _session_key(d.get("parentSession"))
    cwd = d.get("cwd")
    if entry.get("cwd") is None and isinstance(cwd, str) and cwd:
        entry["cwd"] = cwd[:512]


_RE_PI_ID = re.compile(rb'"id":"([^"\\]{1,80})"')


def _capacity_pid(pid):
    """Canonical provider id for a harness token. Routes without an
    observable upstream are omitted; known aliases use the registry; future
    identities pass through generically."""
    if pid in _NON_PROVIDER_ROUTES:
        return None
    return canonical_provider_id(pid)


def _pi_prov_new(entry, pid):
    prov = entry["prov"]
    agg = prov.get(pid)
    if not isinstance(agg, dict) or not isinstance(agg.get("days"), dict):
        agg = {"days": {}, "mday": {}, "cost_known": False}
        prov[pid] = agg
    if not isinstance(agg.get("mday"), dict):
        agg["mday"] = {}          # tombstone warm-up: keep the day totals
    return agg


def _pi_line(raw, entry, now, path=None, parent_ids=None):
    if len(raw) > HUGE_LINE:
        ts_ms = _RE_PI_MS_TS.search(raw[:HEAD_BYTES])
        ts = float(ts_ms.group(1)) / 1000.0 if ts_ms else None
        if b'"usage"' in raw:
            mid = None
            mm_id = _RE_PI_ID.search(raw[:HEAD_BYTES])
            if mm_id:
                mid = mm_id.group(1).decode("utf-8", "replace")
            replayed = mid is not None and _pi_replayed(entry, mid,
                                                        parent_ids)
            if not replayed:
                at = raw.find(b'"usage"')
                win = raw[at:at + WINDOW_BYTES]
                nums = [_RE_PI_IN.search(win), _RE_PI_OUT.search(win),
                        _RE_PI_CW.search(win)]   # input + output + cacheWrite
                if any(nums):
                    m_cr = _RE_PI_CR.search(win)
                    comp = _comp(int(nums[0].group(1)) if nums[0] else 0,
                                 int(nums[1].group(1)) if nums[1] else 0,
                                 int(nums[2].group(1)) if nums[2] else 0,
                                 int(m_cr.group(1)) if m_cr else 0)
                    if comp["tok"]:          # cache reads excluded
                        pm = _RE_PI_PROV.search(raw[:HEAD_BYTES])
                        mm = _RE_PI_MODEL.search(raw[:HEAD_BYTES])
                        pid = _capacity_pid(_sanitize_id(
                            pm.group(1).decode("utf-8", "replace"))) if pm else None
                        if pid:
                            agg = _pi_prov_new(entry, pid)
                            _note_ts(entry, ts)
                            _day_add(agg["days"], ts, comp)
                            model = mm.group(1).decode(
                                "utf-8", "replace") if mm else None
                            _model_add(agg["mday"], model, ts, comp)
                            _slot_add(agg, model, ts, comp)
                            if mid is not None:
                                _pi_note_id(entry, mid)  # COUNTED ids only
        return
    if (b'"type":"session"' in raw or b'"type": "session"' in raw) \
            and (entry.get("cwd") is None
                 or entry.get("session_key") is None):
        _pi_header(raw, entry)
    if b'"usage"' not in raw:
        return
    try:
        d = json.loads(raw)
    except Exception:
        return
    if not isinstance(d, dict) or d.get("type") != "message":
        return
    m = d.get("message")
    if not isinstance(m, dict) or m.get("role") != "assistant":
        return
    u = m.get("usage")
    if not isinstance(u, dict):
        return
    pid = _sanitize_id(m.get("provider")) if isinstance(m.get("provider"),
                                                        str) else None
    if pid is None:
        return
    pid = _capacity_pid(pid)
    if pid is None:
        return                              # route without a provider: skip
    ts = _any_ts(m.get("timestamp")) or _any_ts(d.get("timestamp"))
    parts = [_num(u.get("input")), _num(u.get("output")),
             _num(u.get("cacheWrite"))]     # input + output + cacheWrite
    if all(v is None for v in parts):
        return                              # not derivable: skip, never guess
    comp = _comp(int(parts[0] or 0), int(parts[1] or 0), int(parts[2] or 0),
                 int(_num(u.get("cacheRead")) or 0))   # reads separate
    if not comp["tok"]:
        return
    mid = d.get("id")
    mid = mid if isinstance(mid, str) and mid else None
    if mid is not None and _pi_replayed(entry, mid, parent_ids):
        return                    # fork replay: the parent counted it
    c = u.get("cost")
    cost = _num(c.get("total")) if isinstance(c, dict) else None
    agg = _pi_prov_new(entry, pid)
    if cost is not None:
        agg["cost_known"] = True
    _note_ts(entry, ts)
    _day_add(agg["days"], ts, comp, cost)
    _model_add(agg["mday"], m.get("model"), ts, comp)
    _slot_add(agg, m.get("model"), ts, comp)
    if mid is not None:
        _pi_note_id(entry, mid)


def _rx_win(raw, rx, cap):
    m = rx.search(raw[:cap])
    return m.group(1) if m else None


def _at_win(raw, marker):
    at = raw.find(marker)
    return raw[at:at + WINDOW_BYTES]


_HANDLERS = {"claude": _cl_line, "codex": _cx_line, "pi": _pi_line}


# ---------- incremental scan driver ----------
def _fresh_entry(kind):
    base = {"kind": kind, "size": 0, "mtime": 0.0, "offset": 0,
            "last_ts": 0, "days": {}, "mday": {},
            # session attribution (v0.3.1): stable key (hash16 of the
            # provider-native id — the raw id is never stored), cwd
            # (host-side only), first activity, live-pane stamp + forward
            # workspace ledger (stamped by tendril_usage; never back-filled)
            "session_key": None, "cwd": None, "first_ts": 0,
            "pane_id": None, "ws": None, "ws_ledger": {},
            "parent_key": None, "dedup_capped": False}
    if kind == "claude":
        base["r429"] = None
    elif kind == "codex":
        base["limit"] = None
        base["prev"] = None
    elif kind == "pi":
        base["prov"] = {}
        base["ids"] = {}                  # counted message ids (dedup)
    return base


def _valid_entry(entry, kind):
    if not isinstance(entry, dict) or entry.get("kind") != kind:
        return False
    if not isinstance(entry.get("offset"), int) \
            or not isinstance(entry.get("days"), dict):
        return False
    if kind == "pi" and not isinstance(entry.get("prov"), dict):
        return False
    return True


def _scan(path, entry, kind, deadline, hard_deadline, now,
          parent_ids=None):
    """Read only bytes past entry["offset"]; update accumulators in place.
    Truncation/rotation resets the entry. A partial final line is left for
    the next call; progress is persisted even when the budget ends mid-file.
    parent_ids: the parent file's counted-id set for a pi fork (replay
    dedup) — None for every other file."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    size, mtime = st.st_size, st.st_mtime
    if size < entry.get("size", 0) or entry["offset"] > size:
        entry.clear()
        entry.update(_fresh_entry(kind))
    if entry.get("tombstone") and entry.get("offset", 0) < size:
        entry.pop("tombstone")                 # warm-up: a full entry again
        entry.setdefault("mday", {})           # (tombstones drop it)
    if entry.get("session_key") is None and kind == "claude":
        stem = os.path.basename(path)      # claude: the file name IS the id
        if stem.endswith(".jsonl"):
            entry["session_key"] = _session_key(stem[:-len(".jsonl")])
    offset = entry["offset"]
    entry["size"], entry["mtime"] = size, mtime
    if offset == size:
        return False
    handle = _HANDLERS.get(kind)
    if handle is None:
        return False
    limit = hard_deadline if offset == 0 else deadline
    pos = offset
    seen = 0
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            for raw in f:
                if not raw.endswith(b"\n"):
                    break                    # writer mid-line: come back later
                seen += 1
                try:
                    handle(raw, entry, now, path, parent_ids)
                except Exception:
                    pass                     # one bad line never kills a scan
                pos += len(raw)
                if (seen & 0xFF) == 0 and _mono() > limit:
                    break                    # budget out; offset keeps progress
                    # (checked every 256 lines: one big JSONL line can cost
                    # ~1 ms, so a sparser stride overshoots the budget)
    except OSError:
        return False
    entry["offset"] = pos
    return True


def _discover(home):
    """(realpath, kind) for every transcript worth scanning, hottest first.
    Pi fork files sort AFTER every non-fork file and — among themselves —
    OLDEST first: a fork's ancestors must be scanned before it so the
    full-lineage dedup can consult their counted-id sets (forks are cold
    files; the budget's tail-cut sheds them first)."""
    pats = (
        (os.path.join(home, ".claude", "projects", "*", "*.jsonl"), "claude"),
        (os.path.join(home, ".codex", "sessions", "**", "rollout-*.jsonl"),
         "codex"),
        (os.path.join(home, ".pi", "agent", "sessions", "**", "*.jsonl"),
         "pi"),
    )
    out = []
    for pat, kind in pats:
        try:
            hits = glob.glob(pat, recursive=True)
        except Exception:
            hits = []
        for p in hits:
            rp = os.path.realpath(p)
            try:
                st = os.stat(rp)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                out.append((st.st_mtime, rp, kind))

    def forked(t):
        return t[2] == "pi" and _pi_family_parent(t[1]) is not None

    out.sort(key=lambda t: (forked(t),
                            t[0] if forked(t) else -t[0], t[1]))
    seen = set()
    files = []
    for mtime, rp, kind in out:
        if rp in seen:
            continue
        seen.add(rp)
        files.append((rp, kind))
        if len(files) >= MAX_FILES:
            break
    return files


def _tombstone_of(entry):
    """Collapse a fully-scanned, long-cold file's accumulator to a tiny
    summary: {size, mtime, final per-day totals (+ pi per-provider days,
    session/parent keys)}. The offset stays at EOF, so a steady pass does
    ZERO reads for it; per-model buckets and message-id sets — the heavy
    parts — are dropped (cold files sit outside the export window, so no
    projection ever misses them; a warm-up keeps its day totals and
    resumes incrementally, losing only the dropped per-model attribution
    of its old history)."""
    t = {"kind": entry.get("kind"), "size": entry.get("size", 0),
         "mtime": entry.get("mtime", 0.0),
         "offset": min(entry.get("offset", 0), entry.get("size", 0)),
         "last_ts": entry.get("last_ts", 0),
         "first_ts": entry.get("first_ts", 0),
         "session_key": entry.get("session_key"),
         "parent_key": entry.get("parent_key"),
         "tombstone": True, "days": {}}
    days = entry.get("days")
    if isinstance(days, dict):
        t["days"] = days
    if entry.get("kind") == "pi":
        prov = entry.get("prov")
        if isinstance(prov, dict):
            t["prov"] = {pid: {"days": agg.get("days") or {},
                               "cost_known": False}
                         for pid, agg in prov.items()
                         if isinstance(agg, dict)}
        t["days"] = {}
    return t


def _evict_full(entries, now):
    """Bound the FULL accumulator entries. Coldest-first (mtime before
    COLD_AFTER_S): cold files become tombstones — no rescan churn. When
    they run out, fall back to the legacy oldest-inserted pop (hot files
    keep their entries first)."""
    fulls = sorted((e.get("mtime") or 0.0, rp)
                   for rp, e in entries.items()
                   if isinstance(e, dict) and not e.get("tombstone"))
    over = len(fulls) - MAX_CACHE_ENTRIES
    if over <= 0:
        return
    horizon = now - COLD_AFTER_S
    victims = [rp for m, rp in fulls if 0 < m < horizon][:over]
    for rp in victims:
        entries[rp] = _tombstone_of(entries[rp])
    over -= len(victims)
    if over > 0:                              # legacy fallback: hot overflow
        chosen = set(victims)
        for _m, rp in fulls:
            if over <= 0:
                break
            if rp not in chosen:
                entries.pop(rp, None)
                chosen.add(rp)
                over -= 1


def _unread(path, entry):
    try:
        return os.stat(path).st_size > (entry.get("offset") or 0)
    except OSError:
        return False


def _scan_all(cache, deadline, hard_deadline, now, home):
    touched = False
    behind = False                         # some bytes are still unread
    entries = cache.setdefault("files", {})
    by_key = None                          # session_key → rp, built lazily
    for rp, kind in _discover(home):
        entry = entries.get(rp)
        if not _valid_entry(entry, kind):
            entry = _fresh_entry(kind)
        if _mono() > deadline:
            entries[rp] = entry               # keep its accumulators anyway
            behind = behind or _unread(rp, entry)
            continue
        parent_ids = None
        if kind == "pi" and _pi_family_parent(rp):
            # fork replay dedup (v0.3.1): learn parentSession first, then
            # walk the WHOLE ancestor chain (bounded depth; capped chains
            # flag the entry instead of silently double counting)
            if entry.get("parent_key") is None \
                    and not entry.get("peeked"):
                _pi_peek_header(rp, entry)
            if by_key is None:
                by_key = {e.get("session_key"): p
                          for p, e in entries.items()
                          if isinstance(e, dict) and e.get("session_key")}
            sets, capped = _pi_lineage_sets(entries, rp, by_key, entry=entry)
            if sets:
                parent_ids = sets
            entry["dedup_capped"] = bool(capped)   # re-set AND re-cleared
            # every pass: a chain that resolves must not stay flagged
        try:
            _scan(rp, entry, kind, deadline, hard_deadline, now,
                  parent_ids=parent_ids)
        except Exception:
            continue
        entries[rp] = entry
        if _mono() > deadline and _unread(rp, entry):
            behind = True
        if by_key is not None and entry.get("session_key"):
            by_key[entry["session_key"]] = rp   # keep the index current
        touched = True
    cache["scan_behind"] = behind
    _evict_full(entries, now)
    if len(entries) > MAX_CACHE_ENTRIES + MAX_TOMBSTONES:
        tombs = sorted((e.get("mtime") or 0.0, rp)
                       for rp, e in entries.items()
                       if isinstance(e, dict) and e.get("tombstone"))
        for _m, rp in tombs[:len(entries) - MAX_CACHE_ENTRIES
                            - MAX_TOMBSTONES]:
            entries.pop(rp, None)             # a warm-up then costs one scan
    return touched


def stamp_live_sessions(cache, live, now):
    """Attach live-pane identity to per-file entries (v0.3.1, used by
    tendril_usage). `live` is a list of (realpath, kind, pane_id,
    workspace_id) resolved by the caller from the CURRENT Herdr snapshot
    with the same safety gates as telemetry. Records the pane id and the
    workspace stamp going FORWARD: ws_ledger[workspace_id] = first time
    this session was seen in that workspace — a ledger that never
    back-fills history (a session's earlier workspaces stay unknown).
    Returns True when anything changed (callers persist only on change).
    Unknown files get a minimal valid entry so the stamp survives until a
    scan replaces it (a truncation is a NEW session — stamps reset)."""
    changed = False
    entries = cache.setdefault("files", {})
    for rp, kind, pane, wid in live:
        if kind not in _HANDLERS:
            continue
        e = entries.get(rp)
        if not _valid_entry(e, kind):
            e = _fresh_entry(kind)
            entries[rp] = e
            changed = True
        if e.get("pane_id") != pane:
            e["pane_id"] = pane
            changed = True
        if wid:
            if e.get("ws") != wid:
                e["ws"] = wid
                changed = True
            ledger = e.get("ws_ledger")
            if not isinstance(ledger, dict):
                ledger = {}
            if wid not in ledger:
                if len(ledger) < 64:          # bounded per session
                    ledger[wid] = int(now)
                    e["ws_ledger"] = ledger
                    changed = True
    return changed


# ---------- network adapters (opt-in; tolerant parse; never raises) ----------
def _read_credential(home, spec):
    """The ONE subtree needed: (token, plan). Everything else in the file is
    dropped immediately; nothing is ever logged or cached."""
    path = os.path.join(home, spec["cred"])
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_CRED_BYTES)
    except OSError:
        return None, None, None
    try:
        d = json.loads(raw)
    except Exception:
        return None, None, None
    mtime = None
    try:
        mtime = os.stat(path).st_mtime
    except OSError:
        pass
    node = d
    for key in spec["path"]:
        node = node.get(key) if isinstance(node, dict) else None
        if node is None:
            break
    token = node if isinstance(node, str) and 8 <= len(node) <= 8192 else None
    plan = None
    if spec.get("plan"):
        p = d
        for key in spec["plan"]:
            p = p.get(key) if isinstance(p, dict) else None
            if p is None:
                break
        if isinstance(p, str) and 0 < len(p) <= 32:
            plan = re.sub(r"[^a-z0-9._-]+", "", p.lower())[:16] or None
    return token, plan, mtime


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: urllib would re-send the Authorization
    header to the redirect target. Returning None makes the opener raise
    HTTPError for the 3xx itself — no second request is ever made."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _http_get_json(url, token, extra_headers, timeout=NET_TIMEOUT_S):
    """One GET, Bearer only. Returns (kind, data): kind is "ok", "auth"
    (401), "rate" (429), "http", "net" or "shape". NEVER raises; error
    bodies are never read and never stored — no secret can leak.
    Redirects are refused ("net"): the opener never re-issues the request,
    so the Bearer header can never reach a redirect target."""
    headers = {"Authorization": "Bearer " + token,
               "User-Agent": "tendril-capacity/0.2"}
    headers.update(extra_headers or {})
    req = urllib.request.Request(url, method="GET", headers=headers)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            if resp.geturl() != url:            # rewritten underneath us
                return "net", None
            body = resp.read(MAX_READ_BODY)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return "auth", None
        if e.code == 429:
            return "rate", None
        if e.code in (301, 302, 303, 307, 308):
            return "net", None                  # redirect refused
        return "http", None
    except Exception:
        return "net", None
    try:
        data = json.loads(body)
    except Exception:
        return "shape", None
    return "ok", data


def _pct_reported(v):
    """A provider-REPORTED percentage, taken as a percentage. v0.3.3 EAGLE:
    every wired adapter reports 0..100 (Codex/Z.AI integers verified live,
    Claude `utilization` 35.0/3.0) - the fraction heuristic in _pct turned a
    real 0.8 % into a displayed 80 %, so reported percentages never use it."""
    n = _num(v)
    if n is None or not (n >= 0) or n > 100:
        return None
    return round(float(n), 1)


def _limit_from_dict(d, now):
    """One limit object -> {used_pct, resets_at} (tolerant key names).
    Reset sources, first present wins: resets_at, reset_at (Codex), then
    nextResetTime (Z.AI, epoch ms) - all through the same validated
    epoch/ISO/seconds-from-now reader."""
    if not isinstance(d, dict):
        return None
    used = None
    for key in ("utilization", "used_percent", "percentage"):
        used = _pct_reported(d.get(key))
        if used is not None:
            break
    if used is None:
        cur, rem = _num(d.get("currentValue")), _num(d.get("remaining"))
        if cur is not None and rem is not None and cur + rem > 0:
            used = round(cur / (cur + rem) * 100.0, 1)
    resets = None
    for key in ("resets_at", "reset_at", "nextResetTime"):
        if d.get(key) is not None:
            resets = _resets_at(d.get(key), now)
            if resets is not None:
                break
    if used is None and resets is None:
        return None
    out = {}
    if used is not None:
        out["used_pct"] = used
    if resets is not None:
        out["resets_at"] = int(resets)
    return out


_SESSION_TYPES = ("SESSION_LIMIT", "REQUEST_LIMIT", "RPM_LIMIT", "RPD_LIMIT")
_WEEKLY_TYPES = ("WEEK_LIMIT", "WEEKLY_LIMIT", "TPM_LIMIT")
_DAILY_TYPES = ("DAILY_LIMIT", "DAY_LIMIT")


def _parse_claude_oauth(data, now):
    """five_hour/seven_day utilization; resets_at ISO or epoch (shape partly
    unverified upstream — every field individually validated)."""
    windows = []
    for key, kind, wmin in (("five_hour", "session", 300),
                            ("seven_day", "weekly", 10080)):
        node = data.get(key) if isinstance(data, dict) else None
        if not isinstance(node, dict):
            continue
        w = _limit_from_dict(node, now)
        if w is None:
            continue
        w["kind"] = kind
        w.setdefault("window_min", wmin)
        windows.append(w)
    return windows


def _parse_codex_wham(data, now):
    rl = data.get("rate_limit") if isinstance(data, dict) else None
    if not isinstance(rl, dict):
        return []
    windows = []
    for key, kind in (("primary_window", "session"),
                      ("secondary_window", "weekly")):
        node = rl.get(key)
        if not isinstance(node, dict):
            continue
        w = _limit_from_dict(node, now)
        if w is None:
            continue
        rin = _num(node.get("reset_after_seconds"))
        if "resets_at" not in w and rin is not None \
                and 0 <= rin <= 60 * 86400:
            w["resets_at"] = int(now + rin)
        span = _num(node.get("limit_window_seconds"))
        if span is not None and 60 <= span <= 60 * 86400:
            w["window_min"] = int(span // 60)
            # v0.3.3 EAGLE: an UNSTARTED window (nothing used, the reset a
            # full window away) has no countdown - its "reset" re-arms on
            # every probe. Say so instead of showing a fake 5h00 / 7d.
            if w.get("used_pct") == 0 and rin is not None \
                    and abs(rin - span) <= 60:
                w.pop("resets_at", None)
                w["started"] = False
        w["kind"] = kind
        windows.append(w)
    return windows


# Z.AI quota units, VERIFIED against the live payload only (3 = hours,
# 5 = months). Anything else reads as an unknown period - never guessed.
_ZAI_UNIT_MIN = {3: 60, 5: 43200}


def _zai_period_min(unit, number):
    u, n = _num(unit), _num(number)
    if u is None or n is None or n <= 0 or int(u) not in _ZAI_UNIT_MIN:
        return None
    return int(_ZAI_UNIT_MIN[int(u)] * n)


def _kind_for_period(minutes):
    """A period in minutes -> the wire window kind it IS (None = no honest
    kind). <= 1 day of rolling window is the short/session window."""
    if minutes is None:
        return None
    if minutes <= 1440 and minutes != 1440:
        return "session"
    if minutes == 1440:
        return "daily"
    if minutes == 10080:
        return "weekly"
    if 40320 <= minutes <= 44640:
        return "monthly"
    return None


def _parse_zai_quota(data, now):
    """limits[] by type (bucket string forms included), or direct
    session/weekly fields — mirrors the reference usage extension."""
    limits = None
    if isinstance(data, dict):
        for cand in (data.get("data"), data.get("quota")):
            if isinstance(cand, dict) and isinstance(cand.get("limits"), list):
                limits = cand["limits"]
                break
        if limits is None and isinstance(data.get("limits"), list):
            limits = data["limits"]
    windows = []
    if isinstance(limits, list):
        by_kind = {}

        def bucket_type(t):
            t = str(t or "").upper()
            if t in _SESSION_TYPES:
                return "session"
            if t in _WEEKLY_TYPES:
                return "weekly"
            if t in _DAILY_TYPES:
                return "daily"
            return None

        for item in limits:
            if not isinstance(item, dict):
                continue
            # v0.3.3 EAGLE: the PERIOD is the limit's own unit/number, never
            # a guess from its type name. Live payload (2026-11-12):
            # TOKENS_LIMIT unit 3 x 5 = the 5-hour prompt window (it was
            # shown as "weekly"); TIME_LIMIT unit 5 x 1 = the MONTHLY
            # tool-call allowance (it was shown as "session").
            period = _zai_period_min(item.get("unit"), item.get("number"))
            ztype = str(item.get("type") or "").upper()
            if ztype in ("TOKENS_LIMIT", "TOKEN_LIMIT", "TIME_LIMIT") \
                    or period is not None:
                kind = _kind_for_period(period)
                if kind is None:
                    continue                   # unverified unit: honest absence
            else:
                kind = bucket_type(ztype)
            if kind is None:
                continue
            w = _limit_from_dict(item, now)
            alt = _limit_from_dict({"currentValue": item.get("used"),
                                    "remaining": item.get("remaining")},
                                   now)
            if alt:                            # merge the used/remaining form
                w = dict(w or {})
                if "used_pct" not in w:
                    w.update(alt)
            if not w:
                continue
            w["kind"] = kind
            if period is not None:
                w["window_min"] = period
            if ztype == "TIME_LIMIT":
                w["measure"] = "tool_calls"    # calls, not tokens
                cap = _num(item.get("usage"))
                cur = _num(item.get("currentValue"))
                if cap is not None and cur is not None and cap > 0:
                    w["used"], w["limit"] = int(cur), int(cap)
            by_kind.setdefault(kind, w)
        windows = list(by_kind.values())
    if windows:
        return windows
    # direct-shape fallbacks (session/weekly candidates)
    session = weekly = None
    for cand in (data if isinstance(data, dict) else {},
                 data.get("data") if isinstance(data, dict) else None):
        if not isinstance(cand, dict):
            continue
        for key in ("session", "sessionPercent", "session_percent"):
            node = cand.get(key)
            if isinstance(node, dict):
                session = session or _limit_from_dict(node, now)
            else:
                w = _pct(node)
                session = session or ({"used_pct": w} if w is not None
                                      else None)
        fh = cand.get("five_hour")
        if isinstance(fh, dict):
            session = session or _limit_from_dict(fh, now)
        for key in ("weekly", "weeklyPercent", "weekly_percent"):
            node = cand.get(key)
            if isinstance(node, dict):
                weekly = weekly or _limit_from_dict(node, now)
            else:
                w = _pct(node)
                weekly = weekly or ({"used_pct": w} if w is not None
                                    else None)
        sd = cand.get("seven_day")
        if isinstance(sd, dict):
            weekly = weekly or _limit_from_dict(sd, now)
    for w, kind in ((session, "session"), (weekly, "weekly")):
        if w:
            w["kind"] = kind
            windows.append(w)
    return windows


_PARSERS = {"claude_oauth": _parse_claude_oauth,
            "codex_wham": _parse_codex_wham,
            "zai_quota": _parse_zai_quota}


def _fresh_net_state():
    return {"windows": [], "observed_at": 0, "fail": None,
            "next_ok_at": 0, "backoff": BACKOFF_BASE_S, "cred_mtime": None}


def _valid_net(st):
    return isinstance(st, dict) and isinstance(st.get("windows"), list) \
        and (st.get("next_ok_at") is None
             or isinstance(st.get("next_ok_at"), (int, float))) \
        and isinstance(st.get("backoff"), (int, float))


def _net_phase(cache, now, allow_network, home, net_deadline=None):
    """Attempt each enabled, due adapter at most once. Every adapter owns a
    failure boundary: a bug or malformed response in one provider can never
    stop later providers from refreshing or remove them from Capacity."""
    if not allow_network:
        return
    enabled = set(enabled_ids(home))
    states = cache.setdefault("net", {})
    for aid in NET_IDS:
        if aid not in enabled:
            continue
        if net_deadline is not None \
                and _mono() + NET_TIMEOUT_S > net_deadline:
            break
        try:
            _run_net_adapter(states, aid, now, home)
        except Exception:
            # Store only a classification word — never exception text.
            st = states.get(aid)
            if not _valid_net(st):
                st = _fresh_net_state()
            _net_fail(st, now, "net")
            states[aid] = st


def _run_net_adapter(states, aid, now, home):
    """One adapter transaction. Called behind _net_phase's isolation wall."""
    st = states.get(aid)
    if not _valid_net(st):
        st = _fresh_net_state()
    spec = ADAPTER_REGISTRY[aid]
    token, plan, mtime = _read_credential(home, spec)
    if token is None:
        st["fail"], st["windows"], st["observed_at"] = "nocred", [], 0
        states[aid] = st
        return
    if st.get("fail") == "auth" \
            and st.get("cred_mtime") is not None \
            and mtime is not None and mtime == st.get("cred_mtime"):
        states[aid] = st
        return
    nxt = st.get("next_ok_at")
    if nxt is not None and now < nxt:
        states[aid] = st
        return
    if st.get("observed_at") and now - st["observed_at"] < NET_MIN_S:
        states[aid] = st
        return
    st["cred_mtime"] = mtime
    kind, data = _http_get_json(spec["endpoint"], token, spec["headers"])
    if kind == "ok":
        try:
            windows = _PARSERS[aid](data, now) or []
        except Exception:
            windows = []
        if windows:
            st["windows"] = windows
            st["observed_at"] = now
            st["fail"] = None
            st["backoff"] = BACKOFF_BASE_S
            st["next_ok_at"] = 0
            if plan:
                st["plan"] = plan
        else:
            _net_fail(st, now, "shape")
    else:
        _net_fail(st, now, kind)
    states[aid] = st


def _net_fail(st, now, kind):
    """Record a failure: 401 never retries until the credential file or the
    enabled config changes (next_ok_at None); everything else doubles the
    stored backoff, capped."""
    st["fail"] = kind
    if kind == "auth":
        st["next_ok_at"] = None               # None = wait for a config change
    else:
        st["backoff"] = min(max(BACKOFF_BASE_S,
                                (st.get("backoff") or BACKOFF_BASE_S) * 2),
                            BACKOFF_CAP_S)
        st["next_ok_at"] = now + st["backoff"]


def _endpoint(aid):
    return ADAPTER_REGISTRY[aid]["endpoint"]


# ---------- enabled-adapters config ----------
def enabled_ids(home=None):
    """Validated list from CONFIG_FILE; garbage is dropped, never raised."""
    path = CONFIG_FILE if home is None else os.path.join(
        home, ".config", "tendril", "capacity.json")
    try:
        with open(path, "rb") as f:
            d = json.loads(f.read(65536))
    except Exception:
        return []
    out = []
    if isinstance(d, dict):
        for v in d.get("enabled", []):
            if v in NET_IDS and v not in out:
                out.append(v)
    return out


def set_enabled(adapter_id, on, home=None):
    """`tendril capacity enable|disable <adapter>` — validated, atomic 0600.
    Enabling also clears a recorded 401 so the next check can retry."""
    if adapter_id not in NET_IDS:
        return False
    path = CONFIG_FILE if home is None else os.path.join(
        home, ".config", "tendril", "capacity.json")
    cur = set(enabled_ids(home))
    if on:
        cur.add(adapter_id)
    else:
        cur.discard(adapter_id)
    ordered = [a for a in NET_IDS if a in cur]
    d = os.path.dirname(path)
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        body = json.dumps({"enabled": ordered},
                          separators=(",", ":")).encode("utf-8")
        _atomic_write(path, body)
    except OSError:
        return False
    if on:
        try:
            cache = _load_cache(CACHE_FILE if home is None else
                                os.path.join(home, ".cache", "tendril",
                                             "capacity.json"))
            st = cache.get("net", {}).get(adapter_id)
            if _valid_net(st) and st.get("fail") == "auth":
                st["fail"] = None
                st["cred_mtime"] = None
                _save_cache(cache, CACHE_FILE if home is None else
                            os.path.join(home, ".cache", "tendril",
                                         "capacity.json"))
        except Exception:
            pass
    return True


def adapter_reported(adapter_id, home=None):
    """True when the adapter holds at least one network sample in the cache
    (fresh or stale) — "did a fetch ever land". Never raises; unknown ids
    and unreadable caches are False. `capacity enable` uses this to print
    one honest line when the first sample did not arrive immediately."""
    try:
        if adapter_id not in NET_IDS:
            return False
        path = CACHE_FILE if home is None else os.path.join(
            home, ".cache", "tendril", "capacity.json")
        st = (_load_cache(path).get("net") or {}).get(adapter_id)
        return bool(_valid_net(st) and st.get("observed_at"))
    except Exception:
        return False


# ---------- assembly ----------
def _window_trusted(w, now):
    if not isinstance(w, dict) or not isinstance(w.get("observed_at"),
                                                (int, float)):
        return False
    bound = NET_STALE_S if w.get("net") else LOCAL_STALE_S
    if now - w["observed_at"] > bound:
        return False
    # v0.3.3 EAGLE: a window whose reset has PASSED no longer describes the
    # account (the old used_pct belongs to the previous window) - it reads
    # as unknown until the next probe, never as a countdown past zero.
    r = _num(w.get("resets_at"))
    if r is not None and r <= now:
        return False
    return True


# harness identity + provenance tag for each transcript kind (§12): the
# wire labels every token list with where it came from
_HARNESS_OF_KIND = {"claude": "claude_code", "codex": "codex", "pi": "pi"}
_SOURCE_OF_HARNESS = {"claude_code": "local_transcripts:claude_code",
                      "codex": "local_transcripts:codex",
                      "pi": "local_transcripts:pi"}


def _group_new(pid, harness):
    return {"harness": harness, "days": {}, "mday": {}, "cost_known": False,
            "windows": [], "plan": None, "last_ts": 0,
            "hdays": {},                    # harness → {date: {tok}} (§12)
            "srcs": [],                     # contributing transcript sources
            "models_seen": False,
            "models": [], "harnesses": [], "discovered_from": [],
            "last_seen_at": 0}


def _merge_group_days(group, agg, harness=None, src=None):
    """Merge one file's accumulators into the provider group. The harness
    attribution (hdays) and source tag ride along so the wire can label
    provenance per list and split multi-harness providers (§12)."""
    if harness:
        hd = group["hdays"].setdefault(harness, {})
        for date, b in (agg.get("days") or {}).items():
            if not isinstance(b, dict):
                continue
            g = hd.setdefault(date, {"tok": 0})
            g["tok"] += int(b.get("tok") or 0)
    for date, b in (agg.get("days") or {}).items():
        if not isinstance(b, dict):
            continue
        g = group["days"].setdefault(date, {"tok": 0})
        _comp_add(g, _coerce_comp(b) or {})
        if "cost" in b:
            g["cost"] = g.get("cost", 0.0) + float(b["cost"])
            group["cost_known"] = True
    for model, per in (agg.get("mday") or {}).items():
        group["models_seen"] = True
        gm = group["mday"].setdefault(model, {})
        for date, v in (per or {}).items():
            comp = _coerce_comp(v)
            if comp is None:
                continue
            gb = gm.get(date)
            if not isinstance(gb, dict):
                gb = gm[date] = {}
            _comp_add(gb, comp)
    if harness and harness not in group["harnesses"]:
        group["harnesses"].append(harness)
    if src and src not in group["srcs"]:
        group["srcs"].append(src)


def _merge_presence(group, rec):
    """Identity-only metadata, independent of metrics."""
    group["last_seen_at"] = max(group.get("last_seen_at") or 0,
                                rec.get("last_seen_at") or 0)
    for field in ("models", "harnesses"):
        for value in rec.get(field) or []:
            if value not in group[field]:
                group[field].append(value)
    for source in rec.get("sources") or []:
        if source not in group["discovered_from"]:
            group["discovered_from"].append(source)


def _state_for(windows, r429, now):
    """Contract thresholds on the worst trusted window; an active 429 with a
    future resets_at exhausts outright. Returns (state, source_driver)."""
    # a tool-call allowance (Z.AI's monthly web-search/reader quota) never
    # limits the agent's prompts - it must not drive the provider state
    trusted = [w for w in windows if _window_trusted(w, now)
               and w.get("measure") != "tool_calls"]
    worst = None
    for w in trusted:
        if w.get("used_pct") is not None \
                and (worst is None
                     or w["used_pct"] > worst["used_pct"]):
            worst = w
    exhausted_429 = r429 is not None \
        and (now - (r429.get("observed_at") or 0)) <= LOCAL_STALE_S \
        and (r429.get("resets_at") or 0) > now
    if worst is not None and worst["used_pct"] >= EXHAUSTED_PCT:
        return "exhausted", worst
    if exhausted_429:
        return "exhausted", "r429"
    if worst is None:
        return "unknown", None
    if worst["used_pct"] >= CRITICAL_PCT:
        return "critical", worst
    if worst["used_pct"] >= PRESSURE_PCT:
        return "pressure", worst
    return "ready", worst


def _model_window_row(model, per, dates):
    """One by_model wire row over the window `dates`: the headline `tokens`
    = input + output + cache_write (never cache reads, module docstring);
    cache_read rides alongside, labelled, so a UI can show it. Rows with
    zero headline tokens in the window are excluded (None)."""
    tin = tout = tcw = tcr = 0
    for d, c in (per or {}).items():
        if d not in dates or not isinstance(c, dict):
            continue
        if not ("in" in c or "out" in c or "cw" in c or "cr" in c):
            tin += int(c.get("tok") or 0)   # pre-v4 shape: headline only
            continue
        tin += int(c.get("in") or 0)
        tout += int(c.get("out") or 0)
        tcw += int(c.get("cw") or 0)
        tcr += int(c.get("cr") or 0)
    tok = tin + tout + tcw
    if tok <= 0:
        return None
    return {"model": _sanitize_token(model) or model, "tokens": int(tok),
            "input": tin, "output": tout, "cache_write": tcw,
            "cache_read": tcr}


def _model_day_rows(mday, date):
    """One day's `by_model` wire rows (§12 data honesty): headline tokens
    per model for EXACTLY that local date, largest first, UNCAPPED so the
    rows sum to the day's `tokens` — a UI may colour the day per model and
    trust the sum. Empty when no source recorded anything for the day:
    the key is omitted, never an empty list dressed as a split."""
    rows = []
    for model, per in (mday or {}).items():
        row = _model_window_row(model, per, (date,))
        if row:
            rows.append({"model": row["model"], "tokens": row["tokens"]})
    rows.sort(key=lambda r: -r["tokens"])
    return rows


def _assemble(cache, now, enabled=None):
    today = _local_date(now)
    groups = {}
    entries = cache.get("files") or {}
    # Discovery is a first-class input, not an accidental side effect of a
    # successful quota fetch. Recently active/configured providers seed a
    # generic group even when they have no capacity adapter or no usage yet.
    for pid, seen in (cache.get("presence") or {}).items():
        pid = canonical_provider_id(pid)
        if pid is None or not isinstance(seen, dict):
            continue
        if now - (seen.get("last_seen_at") or 0) > DISCOVERY_RETENTION_S:
            continue
        spec = PROVIDER_REGISTRY.get(pid) or {}
        harnesses = seen.get("harnesses") or []
        harness = harnesses[0] if harnesses else spec.get("default_harness")
        g = groups.setdefault(pid, _group_new(pid, harness))
        _merge_presence(g, seen)
    # fixed-kind files (claude/codex rollouts) seed their groups first so
    # the harness of a shared provider id (pi usage folded into it) is
    # deterministic — and so the "claude" group exists even when the
    # ONLY claude data is pi-via-bridge usage.
    for rp, e in sorted(entries.items(),
                        key=lambda kv: kv[1].get("kind") == "pi"
                        if isinstance(kv[1], dict) else False):
        if not isinstance(e, dict):
            continue
        kind = e.get("kind")
        if kind == "pi":
            provs = e.get("prov")
            if not isinstance(provs, dict):
                continue
            for raw_pid, agg in provs.items():
                if not isinstance(agg, dict):
                    continue
                pid = _capacity_pid(raw_pid)
                if pid is None:
                    continue                  # route without a provider
                g = groups.setdefault(pid, _group_new(pid, "pi"))
                _merge_group_days(g, agg, "pi", _SOURCE_OF_HARNESS["pi"])
                g["last_ts"] = max(g["last_ts"], e.get("last_ts") or 0)
        elif kind in ("claude", "codex"):
            pid = kind
            harness = "claude" if kind == "claude" else "codex"
            g = groups.setdefault(pid, _group_new(pid, harness))
            _merge_group_days(g, e, _HARNESS_OF_KIND[kind],
                              _SOURCE_OF_HARNESS[_HARNESS_OF_KIND[kind]])
            g["last_ts"] = max(g["last_ts"], e.get("last_ts") or 0)
            if kind == "codex" and isinstance(e.get("limit"), dict):
                lim = e["limit"]
                for w in (lim.get("windows") or {}).values():
                    if isinstance(w, dict):
                        g["windows"].append(dict(
                            w, observed_at=lim.get("observed_at"),
                            net=False, source="codex_rollout"))
                if lim.get("plan"):
                    g["plan"] = lim.get("plan")
            if kind == "claude" and isinstance(e.get("r429"), dict):
                g["r429"] = dict(e["r429"])
                g.setdefault("r429s", []).append(dict(e["r429"]))
    # newest 429 across files wins (active-rate-limit is provider-wide)
    r429_by_group = {}
    for rp, e in entries.items():
        if isinstance(e, dict) and e.get("kind") == "claude" \
                and isinstance(e.get("r429"), dict):
            cur = r429_by_group.get("claude")
            if cur is None or (e["r429"].get("observed_at") or 0) >= \
                    (cur.get("observed_at") or 0):
                r429_by_group["claude"] = e["r429"]
    # network windows + plans
    net = cache.get("net") or {}
    enabled_set = set(enabled or [])
    for aid, spec in ADAPTER_REGISTRY.items():
        pid = spec["provider"]
        st = net.get(aid)
        # Enabled/configured adapters establish provider presence even before
        # the first usable sample. A failed adapter never erases identity.
        if aid in enabled_set or _valid_net(st):
            pdef = PROVIDER_REGISTRY.get(pid) or {}
            g = groups.setdefault(pid, _group_new(
                pid, pdef.get("default_harness")))
            if "configured_adapter" not in g["discovered_from"]:
                g["discovered_from"].append("configured_adapter")
        else:
            continue
        if not _valid_net(st) or not st.get("observed_at"):
            continue
        for w in st.get("windows") or []:
            if isinstance(w, dict):
                g["windows"].append(dict(
                    w, observed_at=st.get("observed_at"), net=True,
                    source=aid))
        if st.get("plan") and not g["plan"]:
            g["plan"] = st.get("plan")
    # project to wire records
    providers = []
    for pid in sorted(groups, key=lambda p: (p not in FIXED_PROVIDERS, p)):
        g = groups[pid]
        _prune_days(g["days"], today)
        r429 = r429_by_group.get(pid) if pid == "claude" else None
        state, driver = _state_for(g["windows"], r429, now)
        aid = (PROVIDER_REGISTRY.get(pid) or {}).get("adapter")
        net_state = net.get(aid) if aid else None
        day_keys = [_local_date(now - i * 86400) for i in range(7)]
        has_tokens = any(g["days"].get(d, {}).get("tok") for d in day_keys)
        has_windows = bool([w for w in g["windows"]
                            if _window_trusted(w, now)])
        discovered = bool(g.get("last_seen_at") or g.get("discovered_from"))
        if not has_tokens and not has_windows and state == "unknown" \
                and not r429 and not discovered:
            continue                          # nothing truthful to say about it
        reason, enable = _unknown_reason(pid, net, enabled, now)
        # A provider whose expected adapter is stale or actively broken is
        # unavailable, not mysteriously unknown. Identity-only and unsupported
        # providers remain UNKNOWN — no pressure classification is invented.
        if state == "unknown" and reason in ("auth_error", "network_error", "stale"):
            state = "unavailable"
        rec = {"id": pid, "label": provider_label(pid),
               "harness": g["harness"], "state": state}
        models = list(dict.fromkeys(g.get("models") or []))[:8]
        harnesses = list(dict.fromkeys(g.get("harnesses") or []))[:8]
        if models:
            rec["models"] = models
        if harnesses:
            rec["harnesses"] = harnesses
        if g.get("discovered_from"):
            rec["discovered_from"] = list(dict.fromkeys(g["discovered_from"]))[:8]
        if g.get("last_seen_at"):
            rec["last_seen_at"] = int(g["last_seen_at"])
        # windows: trusted ones, plus the active-429 window (no used_pct —
        # never fabricated) when it exhausts the provider
        out_windows = []
        for w in sorted(g["windows"],
                        key=lambda w: ({"session": 0, "weekly": 1,
                                        "daily": 2, "monthly": 3}.get(w.get("kind"), 4),)):
            if not _window_trusted(w, now):
                continue
            # "monthly" is additive (v0.3.3): pre-0.3.3 phones drop an
            # unknown kind alone (TopologyParser.window), never the record
            wr = {"kind": w.get("kind") if w.get("kind") in
                  ("session", "weekly", "daily", "monthly") else None}
            if wr["kind"] is None:
                continue
            if w.get("used_pct") is not None:
                wr["used_pct"] = w["used_pct"]
            if _num(w.get("resets_at")):
                wr["resets_at"] = int(w["resets_at"])
            if _num(w.get("window_min")):
                wr["window_min"] = int(w["window_min"])
            if w.get("started") is False:
                wr["started"] = False          # unstarted: no countdown exists
            if w.get("measure") == "tool_calls":
                wr["measure"] = "tool_calls"
                if _num(w.get("used")) is not None and _num(w.get("limit")):
                    wr["used"], wr["limit"] = int(w["used"]), int(w["limit"])
            out_windows.append(wr)
        if state == "exhausted" and driver == "r429" and r429:
            wr = {"kind": r429.get("kind") or "session"}
            wr["resets_at"] = int(r429["resets_at"])
            out_windows.append(wr)
        if out_windows:
            rec["windows"] = out_windows[:4]
        observed = g["last_ts"]
        if driver is not None and driver != "r429":
            observed = max(observed or 0, driver.get("observed_at") or 0)
        elif driver == "r429" and r429:
            observed = max(observed or 0, r429.get("observed_at") or 0)
        elif has_windows:
            observed = max([observed or 0] +
                           [w.get("observed_at") or 0
                            for w in g["windows"]
                            if _window_trusted(w, now)])
        observed = max(observed or 0, (net_state or {}).get("observed_at") or 0)
        if not (out_windows and observed):
            # a provider merely being configured or in use now (last_seen_at)
            # must never re-date a quota reading taken earlier
            observed = max(observed, g.get("last_seen_at") or 0)
        if observed:
            rec["observed_at"] = int(observed)
        local_source = {"claude": "claude_local",
                        "codex": "codex_rollout"}.get(pid, "pi_local")
        if driver == "r429":
            rec["source"] = "claude_local"
        elif isinstance(driver, dict):
            rec["source"] = driver.get("source")
        elif has_tokens:
            rec["source"] = local_source
        elif aid and _valid_net(net_state):
            rec["source"] = aid
        elif g.get("discovered_from"):
            rec["source"] = g["discovered_from"][-1]
        if has_tokens:
            days = []
            for d in day_keys:                # all 7 days: stable chart
                b = g["days"].get(d) or {}
                day = {"date": d, "tokens": int(b.get("tok") or 0),
                       "input": int(b.get("in") or 0),
                       "output": int(b.get("out") or 0),
                       "cache_write": int(b.get("cw") or 0),
                       "cache_read": int(b.get("cr") or 0)}
                # §12: the day's OWN model split, from the same per-model
                # day buckets as by_model — never the week's shares. A day
                # without attribution carries no key: the UI falls back
                # to one ink rather than inventing a per-day split.
                day_rows = _model_day_rows(g["mday"], d)
                if day_rows:
                    day["by_model"] = day_rows
                days.append(day)
            days.reverse()                    # oldest first
            rec["tokens_by_day"] = days
            rec["tokens_today"] = days[-1]["tokens"]
            # provenance per list (§12): the transcript sources that
            # actually recorded this provider's usage
            srcs = list(g["srcs"]) or ["local_transcripts:pi"]
            rec["days_source"] = srcs
            rec["by_model_source"] = srcs
            rec["by_model_window_days"] = 7   # by_model == the same window
            if len(g["hdays"]) > 1:           # multi-harness only (§12)
                win = set(day_keys)
                by_harness = {}
                for h, hd in g["hdays"].items():
                    t = sum(int(b.get("tok") or 0)
                            for d, b in hd.items() if d in win)
                    if t > 0:
                        by_harness[h] = t
                if len(by_harness) > 1:
                    rec["by_harness"] = by_harness
        win_dates = set(day_keys)
        models = []
        for model, per in g["mday"].items():
            row = _model_window_row(model, per, win_dates)
            if row:
                models.append(row)
        models.sort(key=lambda m: -m["tokens"])
        if models:
            rec["by_model"] = models[:5]
            # Current model identity is the union of active/session discovery
            # and models with usage inside this exact 7-day window — never
            # stale 35-day cache names.
            names = list(rec.get("models") or [])
            for row in models:
                if row["model"] not in names:
                    names.append(row["model"])
            rec["models"] = names[:8]
        elif has_tokens:
            # §12: the labelled sources recorded no per-model attribution
            # in the window — a sentence, never a fabricated list
            rec["by_model"] = None
            rec["by_model_unavailable_reason"] = "no_model_attribution"
        today_rows = []
        for model, per in g["mday"].items():
            row = _model_window_row(model, per, (today,))
            if row:
                today_rows.append(row)
        if today_rows:
            today_rows.sort(key=lambda m: -m["tokens"])
            rec["today_by_model"] = today_rows[:5]
        if g["cost_known"]:
            cost = float(g["days"].get(today, {}).get("cost", 0.0))
            # §7.1 billing: a zero total is a provider-managed (or unknown)
            # route, never a metered charge — omit instead of emitting 0.0.
            if cost > 0:
                rec["cost_today_usd"] = round(cost, 4)
        if g["plan"]:
            rec["plan"] = g["plan"]
        if state in ("unknown", "unavailable"):
            # Say why classification is absent; only a real registered
            # adapter may produce an enable command.
            rec["reason"] = reason
            if enable:
                rec["enable"] = enable
        providers.append(rec)
    return {"generated_at": int(now), "providers": providers}


_ADAPTER_OF = {
    pid: spec.get("adapter") for pid, spec in PROVIDER_REGISTRY.items()
    if spec.get("adapter")
}


def _unknown_reason(pid, net, enabled, now=None):
    """(reason, enable|None) when pressure cannot be classified. Stale and
    broken adapter results are explicitly unavailable; a provider with no
    adapter remains visible as unsupported/partial without invented limits."""
    aid = _ADAPTER_OF.get(pid)
    if aid is None:
        return "feature_missing", None
    if aid not in (enabled or []):
        return "adapter_disabled", aid
    st = (net or {}).get(aid) or {}
    fail = st.get("fail")
    if fail == "auth":
        return "auth_error", None
    if fail in ("net", "http", "rate", "shape"):
        # v0.2.5: a CONNECTION-level failure ("net") is this host's
        # transport speaking, never the provider. While fresh it is a
        # real answer ("unreachable right now"); past the minimum
        # re-check interval it is an aged observation and must not read
        # as a definitive outage. Physical device, v0.2.4: one
        # connectivity blip left every adapter fail=net in exponential
        # backoff for the better part of an hour while the host's egress
        # had already recovered - Capacity kept saying "the host cannot
        # reach the provider" about providers a direct request reached
        # in under a second. Say `stale` instead (the phone renders it
        # as Stale - honest, non-definitive); the next due probe
        # replaces it with the real state. http/rate/shape stay
        # definitive: the provider itself answered.
        if fail == "net":
            _obs = st.get("observed_at")
            _now = _time() if now is None else now
            if _obs and _now - _obs > NET_MIN_S:
                return "stale", None
        return "network_error", None
    observed = st.get("observed_at")
    now = _time() if now is None else now
    if observed and not any(_window_trusted(dict(w, observed_at=observed,
                                                  net=True), now)
                            for w in st.get("windows") or []):
        return "stale", None
    return "no_data", None


# ---------- cache ----------
def _load_cache(path):
    try:
        with open(path, "rb") as f:
            d = json.loads(f.read(8 * 1024 * 1024))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _atomic_write(path, body):
    """Atomic persist (mirrors tendril_schedule.save_store): a unique
    mkstemp name in the target dir → write+fsync → chmod 0600 →
    os.replace → dir fsync. A fixed tmp name would let two concurrent
    writers interleave into the same file and corrupt it."""
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".capacity-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(d)


def _save_cache(cache, path=None):
    path = path or CACHE_FILE
    try:
        d = os.path.dirname(path)
        os.makedirs(d, mode=0o700, exist_ok=True)
        _atomic_write(path, json.dumps(cache,
                                       separators=(",", ":")).encode("utf-8"))
    except OSError:
        pass


# ---------- public API ----------
def collect(refresh=False, budget_s=None, now=None, home=None,
            cache_path=None, discovered=None):
    """Build the capacity section. Local transcripts are rescanned when the
    60 s min interval has passed (or refresh=True); enabled network adapters
    are checked only when the budget can cover a 10 s fetch (CLI --refresh,
    scheduler ticks) and only when due (300 s min interval / backoff).
    Never raises."""
    home = home or HOME
    cache_path = cache_path or CACHE_FILE
    now = _time() if now is None else now
    budget_s = REFRESH_BUDGET_S if refresh and budget_s is None \
        else (budget_s if budget_s is not None else BUDGET_S)
    deadline = _mono() + max(0.0, budget_s)
    hard = deadline + (CATCHUP_GRACE_S if refresh else 0.0)
    # the catch-up grace exists for CLI --refresh only: snapshot_section
    # never overruns its budget (contract: < 1.5 s on the snapshot path)
    allow_network = budget_s >= NET_BUDGET_MIN_S
    cache = _load_cache(cache_path)
    if cache.get("acc_ver") != ACC_VERSION:
        cache = {"acc_ver": ACC_VERSION}   # definition changed: start clean
        cache["scanned_at"] = 0
    if "slots_since" not in cache:
        # files already scanned past by an older version have no slots for
        # that history: sub-daily data is complete only from here on (the
        # daily buckets keep theirs — nothing is rescanned or lost)
        cache["slots_since"] = int(now) if cache.get("files") else 0
    _record_discovery(cache, _configured_discovery(home, now), now)
    _record_discovery(cache, discovered or [], now)
    scanned_at = _num(cache.get("scanned_at")) or 0
    if refresh or now - scanned_at >= LOCAL_MIN_S:
        _scan_all(cache, deadline, hard, now, home)
        cache["scanned_at"] = now
    _prune_cache_mdays(cache, now)        # bounded per-model cache growth
    # The network phase rides its own gates — the budget (≥ NET_BUDGET_MIN_S)
    # plus each adapter's 300 s min interval / backoff / never-retry-401 —
    # NOT the local scan cadence: the background tick refresh runs every
    # 30 s while snapshots keep scanned_at fresh, and a due adapter must
    # still be reachable here or enabled adapters decay to unknown/no_data
    # (NET_STALE_S) with nobody around to run --refresh. With a small
    # budget this returns before touching anything (allow_network False).
    try:
        _net_phase(cache, now, allow_network, home,
                   net_deadline=hard if refresh else deadline)
    except Exception:
        pass
    section = _assemble(cache, now, enabled=enabled_ids(home))
    cache["section"] = section
    cache["built_at"] = now
    _save_cache(cache, cache_path)
    return section


def snapshot_section(budget_s=BUDGET_S, now=None, home=None,
                     cache_path=None, discovered=None):
    """(section|None, "capacity") for the snapshot assembler. Serves the
    cached section when fresh; otherwise refreshes within the budget (files
    past the deadline advance on later calls). Never raises."""
    try:
        now = _time() if now is None else now
        cache = _load_cache(cache_path or CACHE_FILE)
        built_at = _num(cache.get("built_at")) or 0
        if cache.get("section") and cache.get("acc_ver") == ACC_VERSION \
                and now - built_at < LOCAL_MIN_S:
            changed = _record_discovery(
                cache, _configured_discovery(home or HOME, now), now)
            changed = _record_discovery(cache, discovered or [], now) or changed
            if not changed:
                return cache["section"], "capacity"
            section = _assemble(cache, now, enabled=enabled_ids(home))
            cache["section"], cache["built_at"] = section, now
            _save_cache(cache, cache_path or CACHE_FILE)
            return section, "capacity"
        return collect(budget_s=budget_s, now=now, home=home,
                       cache_path=cache_path, discovered=discovered), "capacity"
    except Exception:
        return None, "capacity"


def refresh_section(now=None, home=None, cache_path=None, lock_path=None):
    """The explicit refresh (`capacity --refresh`): one bounded collect()
    under the SAME lock background_refresh() takes, so a user's refresh and
    a tick/kick can never fetch the same provider twice. A busy lock serves
    the cached section with its own timestamps instead of waiting. An
    unusable lock file never blocks a user's explicit refresh."""
    path = cache_path or (CACHE_FILE if home is None else
                          os.path.join(home, ".cache", "tendril",
                                       "capacity.json"))
    home = home or HOME
    lpath = lock_path or os.path.join(os.path.dirname(path),
                                      "capacity-refresh.lock")
    fd = None
    try:
        os.makedirs(os.path.dirname(lpath), mode=0o700, exist_ok=True)
        fd = os.open(lpath, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        fd = None
    try:
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, OSError):
                return snapshot_section(now=now, home=home,
                                        cache_path=path)[0]
        return collect(refresh=True, budget_s=REFRESH_BUDGET_S, now=now,
                       home=home, cache_path=path)
    finally:
        if fd is not None:
            os.close(fd)                 # closing releases the flock


def health_section(now=None, home=None, cache_path=None):
    """Read-only capacity summary for the health module (contract 0.2
    §7.4): {"state": "available|adapters_disabled|error|absent",
    "enabled": [<network adapter ids>]}. Signature (h1 calls this):
    health_section(now=None, home=None, cache_path=None) → dict; NEVER
    raises, NEVER scans transcripts, NEVER touches the network, NEVER
    writes: it serves the cached section only, so a bounded health probe
    stays bounded. States: absent = no cached section (capacity has not
    reported yet); adapters_disabled = a section exists but every
    provider is unknown while no network adapter is enabled (the phone's
    'enable secure host reporting' state); available = usable data (or
    at least one adapter enabled); error = the cache could not be read."""
    try:
        enabled = enabled_ids(home)
        path = cache_path or (CACHE_FILE if home is None else
                              os.path.join(home, ".cache", "tendril",
                                           "capacity.json"))
        cache = _load_cache(path)
        section = cache.get("section") \
            if cache.get("acc_ver") == ACC_VERSION else None
        providers = section.get("providers") \
            if isinstance(section, dict) else None
        if not isinstance(providers, list) or not providers:
            return {"state": "absent", "enabled": enabled}
        if not enabled and all(
                isinstance(p, dict) and p.get("state") == "unknown"
                for p in providers):
            return {"state": "adapters_disabled", "enabled": enabled}
        return {"state": "available", "enabled": enabled}
    except Exception:
        return {"state": "error", "enabled": []}


@contextlib.contextmanager
def _network_turn(path):
    """Yields True when this process may touch the providers now: the one
    refresh lock is free (then held for the block) or cannot exist at all.
    False = another refresh is out; read the cache instead."""
    fd = None
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(os.path.dirname(path),
                                  "capacity-refresh.lock"),
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        fd = None
    try:
        free = True
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, OSError):
                free = False
        yield free
    finally:
        if fd is not None:
            os.close(fd)                      # closing releases the flock


def provider_state(provider_id, budget_s=NET_BUDGET_MIN_S, now=None,
                   home=None, cache_path=None):
    """Fresh-enough record for the scheduler (hook for tendril_schedule):
    {"id","state","windows","resets_at","observed_at","source"} or None
    when the provider has no data. `resets_at` is the reset of the
    state-driving window — for an active-429 exhaustion that is the 429's
    own reset (its window carries no used_pct). May block up to budget_s
    (default 11 s: local rescan plus, when due, one network check). Never
    raises."""
    try:
        pid = _sanitize_id(provider_id)
        if not pid:
            return None
        with _network_turn(cache_path or CACHE_FILE) as mine:
            section = collect(
                budget_s=budget_s if mine else min(budget_s, 1.0),
                now=now, home=home, cache_path=cache_path)
        for rec in section.get("providers", []):
            if rec.get("id") != pid:
                continue
            out = {"id": pid, "state": rec.get("state", "unknown"),
                   "windows": rec.get("windows", []),
                   "observed_at": rec.get("observed_at"),
                   "source": rec.get("source")}
            worst, four29 = None, None
            for w in rec.get("windows", []):
                if w.get("resets_at") is None:
                    continue
                if w.get("used_pct") is None:
                    # the active-429 window (used_pct is never fabricated):
                    # it drives the state whenever it exhausts
                    if (w.get("resets_at") or 0) > (now or _time()):
                        four29 = four29 or w
                    continue
                if worst is None or w["used_pct"] >= worst["used_pct"]:
                    worst = w
            if out.get("state") == "exhausted" and four29 is not None:
                worst = four29
            out["resets_at"] = worst["resets_at"] if worst else None
            return out
        return None
    except Exception:
        return None


KICK_MIN_INTERVAL_S = 120     # at most one detached refresh spawn per 2 min
KICK_STALE_AFTER_S = 600      # network observations older than this get a kick


def _network_stale(home, now):
    """True when an enabled network adapter has no observation younger than
    KICK_STALE_AFTER_S (or none at all) - read from the cache, no network."""
    try:
        with open(os.path.join(home, ".cache", "tendril", "capacity.json"),
                  encoding="utf-8") as f:
            cache = json.load(f) or {}
    except (OSError, ValueError):
        return True
    net = (cache.get("net") or {}) if isinstance(cache, dict) else {}
    for aid in enabled_ids(home):
        st = net.get(aid) if isinstance(net, dict) else None
        seen = _num((st or {}).get("observed_at"))
        if seen is None or now - seen > KICK_STALE_AFTER_S:
            return True
    return False


def kick_refresh(now=None, home=None, spawn=None):
    """v0.3.3 EAGLE D3: the snapshot path (the phone's poll) may not touch
    the network inside its 1 s budget, and the only designed refresher
    rides tendril-schedule.timer, which the operator keeps OFF - so live
    windows went stale and stayed stale. When the cached network
    observations are stale, start ONE detached background_refresh() and
    return at once. Throttled by a 0600 stamp (KICK_MIN_INTERVAL_S); the
    refresh itself keeps every existing rule (flock single-flight, 300 s
    per-adapter interval, backoff, 401 retried only after the credential
    file changes). Never raises, never blocks; True = a refresh was spawned."""
    if home is None:
        home = HOME
    now = time.time() if now is None else now
    try:
        if not enabled_ids(home) or not _network_stale(home, now):
            return False
        stamp = os.path.join(home, ".cache", "tendril", "capacity-kick.stamp")
        os.makedirs(os.path.dirname(stamp), mode=0o700, exist_ok=True)
        try:
            if now - os.stat(stamp).st_mtime < KICK_MIN_INTERVAL_S:
                return False
        except FileNotFoundError:
            pass
        fd = os.open(stamp, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        os.utime(stamp, (now, now))
        if spawn is not None:
            spawn()
            return True
        import subprocess
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--background-refresh"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
        return True
    except Exception:
        return False


def background_refresh(now=None, home=None, lock_path=None):
    """Scheduler-tick hook (contract §2): keep the enabled network adapters
    inside their 30 min staleness bound without anybody running
    `capacity --refresh`. Runs on the tick's EXISTING timer, after the
    scheduling work: returns immediately when no adapter is enabled;
    otherwise one bounded collect() whose budget covers a single worst-case
    10 s fetch (BG_BUDGET_S) — the per-adapter 300 s min interval, 2×
    backoff and never-retry-401 rules still decide whether the network is
    actually hit. Overlapping ticks never double-fetch: a non-blocking
    flock makes a busy lock a skip, never a wait. Cache writes keep the
    existing atomic/0600 discipline; the lock file is 0600, O_NOFOLLOW.
    NEVER raises; returns True only when a refresh attempt ran."""
    if home is None:
        home = HOME
    if not enabled_ids(home):
        return False                         # nothing opted in: no work
    path = os.path.join(home, ".cache", "tendril", "capacity.json")
    lpath = lock_path or os.path.join(os.path.dirname(path),
                                      "capacity-refresh.lock")
    fd = None
    try:
        os.makedirs(os.path.dirname(lpath), mode=0o700, exist_ok=True)
        fd = os.open(lpath, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        return False                         # unwritable cache dir: skip
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            return False                     # another refresh in flight
        try:
            collect(budget_s=BG_BUDGET_S, now=now, home=home,
                    cache_path=path)
        except Exception:
            pass                             # a refresh never fails its caller
        return True
    finally:
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)


# ---------- human status (no secrets exist in these records) ----------
def _human_tokens(n):
    n = float(n)
    if n >= 1e9:
        return "%.2fG" % (n / 1e9)
    if n >= 1e6:
        return "%.2fM" % (n / 1e6)
    if n >= 1e3:
        return "%.1fK" % (n / 1e3)
    return "%d" % int(n)


def _human_age(seconds):
    if seconds < 0:
        seconds = 0
    if seconds < 90:
        return "%ds" % int(seconds)
    if seconds < 5400:
        return "%dm" % int(seconds / 60)
    if seconds < 129600:
        return "%.1fh" % (seconds / 3600.0)
    return "%.1fd" % (seconds / 86400.0)


def status_text(section, now=None, enabled=None):
    """Human table for `tendril capacity status`. Derived only from the
    projected section — it cannot contain secrets."""
    now = _time() if now is None else now
    providers = (section or {}).get("providers") or []
    if not providers:
        return "no provider usage found on this host"
    gen = _num((section or {}).get("generated_at")) or now
    lines = ["provider   state       windows                      "
             "today      plan",
             "-" * 74]
    for p in providers:
        wins = []
        for w in p.get("windows", []):
            bit = w.get("kind", "?")
            if w.get("used_pct") is not None:
                bit += " %.0f%%" % w["used_pct"]
            elif w.get("resets_at") and w["resets_at"] > now:
                bit += " reset " + _human_age(w["resets_at"] - now)
            wins.append(bit)
        today = _human_tokens(p["tokens_today"]) \
            if isinstance(p.get("tokens_today"), int) else "-"
        age = _human_age(now - p["observed_at"]) \
            if p.get("observed_at") else "?"
        lines.append("%-10s %-11s %-28s %-10s %-8s  (seen %s ago)" % (
            p.get("id", "?"), p.get("state", "?"),
            " · ".join(wins) or "-", today, p.get("plan") or "-", age))
    lines.append("observed snapshot %s ago; network adapters: %s" % (
        _human_age(now - gen),
        ", ".join(enabled_ids() if enabled is None else enabled)
        or "none enabled (tendril capacity enable <id>)"))
    return "\n".join(lines)


if __name__ == "__main__":
    # the ONE CLI form: the detached refresh kick_refresh() spawns
    if sys.argv[1:] == ["--background-refresh"]:
        background_refresh()
        sys.exit(0)
    sys.exit(2)
