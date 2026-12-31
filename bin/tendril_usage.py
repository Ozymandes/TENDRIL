#!/usr/bin/env python3
"""tendril_usage — token-usage ATTRIBUTION section for the TENDRIL Link
snapshot (v0.3.1, `usage`, capability `usage_attribution`).

A READ-ONLY projection over tendril_capacity's per-file transcript cache:
no extra log scanning happens here — the budgeted incremental scanner in
tendril_capacity is the ONLY reader of ~/.pi/agent/sessions,
~/.claude/projects and ~/.codex/sessions. This module

1. joins currently-listed Herdr panes to session files (same safety gates
   as tendril_telemetry: realpath, under-home, regular file; claude ids
   must look like uuids before globbing) and stamps pane_id + workspace
   onto the cache entries — a FORWARD ledger: a session's workspace is
   recorded only from its first sighting onward, history is never
   back-filled;
2. projects the per-file accumulators (30-day window) into the closed
   `usage` contract: days, projects, sessions, by_workspace — bounded
   (top 40 sessions / 24 projects / 6 models per row) with explicit
   remainder rows so every aggregation reconciles on the phone;
   privacy-respecting (labels only, full paths only where the phone can
   already see them, session keys are hash16 of the provider-native id —
   never raw ids, never titles/prompts/env/file names).

Reconciliation invariant:
over the same 30-day window, per token component (in/out/cw/cr),

    sum(days[].by_model rows)                       == section.tokens
    sum(sessions[].tokens) + sessions_other.tokens  == section.tokens
    sum(projects[].tokens) + projects_other.tokens
        + unattributed.tokens                       == section.tokens

Every child's `tokens` is its OWN spend; a parent's `children_tokens`
rollup is display sugar — a UI must never add it into totals (children
are session rows themselves and are counted exactly once there).

The aggregated export is cached in the capacity cache (0600, atomic) and
rebuilt only when the per-file cache content, the live-pane set or the
local date changed — steady-state cost is one fingerprint pass over the
in-memory entries, no transcript I/O.

Stdlib only; every failure degrades to "no usage section" — never an
error, never a wrong number.
"""
import glob
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
from importlib.machinery import SourceFileLoader

tc = None                                # tendril_capacity, loaded lazily


def _cap():
    """The sibling capacity module (same dir on the installed host; tests
    may preload it into sys.modules). None → the caller omits the
    section; a broken sibling never breaks the snapshot."""
    global tc
    if tc is not None:
        return tc
    try:
        import tendril_capacity as m
        tc = m
        return m
    except Exception:
        pass
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        loader = SourceFileLoader(
            "tendril_capacity", os.path.join(here, "tendril_capacity.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        m = importlib.util.module_from_spec(spec)
        sys.modules["tendril_capacity"] = m
        loader.exec_module(m)
        tc = m
        return m
    except Exception:
        return None


# ---------- tunables ----------
USAGE_V = 1
WINDOW_DAYS = 30                         # export window (host-local days)
TOP_SESSIONS = 40                        # listed sessions (live always in)
TOP_PROJECTS = 24                        # listed projects
TOP_MODELS = 6                           # real (provider, model) rows per
                                         # list; the rest folds into
                                         # per-provider {"model": "other"}
TOP_SESSION_DAYS = 10                    # per-session day drill-down
MAX_WORKSPACES = 32                      # by_workspace rows
MAX_PROVIDERS = 8                        # by_provider rows in remainders
LABEL_CAP = 48                           # project label characters

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

SOURCE_LABEL = "local Pi / Claude Code / Codex logs"
HARNESS_OF_KIND = {"claude": "claude_code", "codex": "codex", "pi": "pi"}
PROVIDER_OF_KIND = {"claude": "claude", "codex": "codex"}


# ---------- tiny comp arithmetic (in/out/cw/cr; headline = in+out+cw) ---
def _zero():
    return {"in": 0, "out": 0, "cw": 0, "cr": 0}


def _add(dst, src):
    for k in ("in", "out", "cw", "cr"):
        dst[k] += int(src.get(k) or 0)


def _sub(dst, src):
    for k in ("in", "out", "cw", "cr"):
        dst[k] -= int(src.get(k) or 0)


def _head(c):
    """Billable headline: input + output + cache_write — cache reads are
    never folded in (the 67M-tokens-a-day smoke bug)."""
    return int(c.get("in") or 0) + int(c.get("out") or 0) \
        + int(c.get("cw") or 0)


def _any(c):
    return bool(c) and any(int(c.get(k) or 0) for k in ("in", "out", "cw",
                                                        "cr"))


def _wire_comp(c):
    return {"in": int(c.get("in") or 0), "out": int(c.get("out") or 0),
            "cw": int(c.get("cw") or 0), "cr": int(c.get("cr") or 0)}


def _comp_of(bucket):
    """A fully-split comp from a cache bucket. Headline-only buckets
    (pre-v4 shape) are SKIPPED, never guessed into components — the
    ACC_VERSION bump guarantees fresh caches hold splits; this only
    guards a corrupted cache, and keeps the reconciliation identities
    exact (a guessed split would break them)."""
    if not isinstance(bucket, dict):
        return None
    if not ("in" in bucket or "out" in bucket or "cw" in bucket
            or "cr" in bucket):
        return None
    return {"in": int(bucket.get("in") or 0),
            "out": int(bucket.get("out") or 0),
            "cw": int(bucket.get("cw") or 0),
            "cr": int(bucket.get("cr") or 0)}


# ---------- sanitizers ----------
def _hash16(s):
    if not isinstance(s, str) or not s:
        return None
    return hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()[:16]


def _sanitize_label(s, cap=LABEL_CAP):
    """Strip control chars, cap length. Labels are display hints, never
    identity: identity is the hash16 key over the full normalised cwd."""
    if not isinstance(s, str):
        return None
    s = re.sub(r"[\x00-\x1f\x7f]", "", s).strip()
    return s[:cap] if s else None


def _norm_cwd(cwd):
    if not isinstance(cwd, str) or not cwd:
        return None
    try:
        return os.path.normpath(cwd)
    except Exception:
        return None


# ---------- live pane join (same gates as tendril_telemetry) ----------
def _live_specs(snap, home):
    """[(realpath, kind, pane_id, workspace_id)] for panes whose
    agent_session resolves to a transcript under home. Privacy +
    integrity gates before anything is touched: claude session ids must
    be uuid-shaped BEFORE globbing; pi paths must end .jsonl; everything
    realpath'd under home and required to be a regular file."""
    out = []
    if not isinstance(snap, dict):
        return out
    seen = set()
    home = os.path.realpath(home)
    for a in snap.get("agents") or []:
        if not isinstance(a, dict):
            continue
        sess = a.get("agent_session")
        if not isinstance(sess, dict):
            continue
        kind, value = sess.get("kind"), sess.get("value")
        harness = str(a.get("agent") or "").strip().lower()
        rp = fkind = None
        if harness == "pi" and kind == "path" \
                and isinstance(value, str) and value.endswith(".jsonl"):
            rp = os.path.realpath(value)     # also collapses .. traversal
            fkind = "pi"
        elif harness == "claude" and kind == "id" \
                and isinstance(value, str) and _UUID_RE.match(value):
            pattern = os.path.join(home, ".claude", "projects", "*",
                                   value + ".jsonl")
            try:
                hits = sorted(glob.glob(pattern))
            except Exception:
                hits = []
            rp = os.path.realpath(hits[0]) if hits else None
            fkind = "claude"
        elif harness == "codex" and kind == "id" \
                and isinstance(value, str) and _UUID_RE.match(value):
            # its own rollout file carries the id in its name: without this
            # a running Codex session never met its own record
            hits = sorted(glob.glob(os.path.join(
                glob.escape(home), ".codex", "sessions", "*", "*", "*",
                "rollout-*-" + value + ".jsonl")))
            rp = os.path.realpath(hits[0]) if hits else None
            fkind = "codex"
        if not rp or fkind is None or rp in seen:
            continue
        if not rp.startswith(home.rstrip(os.sep) + os.sep):
            continue                          # escape attempt: drop
        if not os.path.isfile(rp):
            continue
        seen.add(rp)
        pane = a.get("pane_id")
        wid = a.get("workspace_id")
        out.append((rp, fkind,
                    pane if isinstance(pane, str) and pane else None,
                    wid if isinstance(wid, str) and wid else None))
    return out


# ---------- per-entry window extraction ----------
def _entry_providers(e):
    """{provider_id: agg} for one cache entry. Pi entries keep per-provider
    sub-accumulators; claude/codex entries are their provider."""
    kind = e.get("kind")
    if kind == "pi":
        out = {}
        for pid, agg in (e.get("prov") or {}).items():
            if not isinstance(agg, dict):
                continue
            pid2 = tc._capacity_pid(pid) if tc is not None else pid
            if pid2:
                out[pid2] = agg
        return out
    if kind in PROVIDER_OF_KIND:
        return {PROVIDER_OF_KIND[kind]: e}
    return {}


def _entry_window(e, dset):
    """(wt, wm, wday, wmd): window comps for one entry —
    wt   {provider: comp}                    totals (the attribution base)
    wm   {(provider, model): comp}           model-attributed mass
    wday {date: {provider: comp}}            per-day totals
    wmd  {(provider, model): {date: comp}}   per-day per-model mass
    Headline-only buckets are skipped (never guessed), so wt, wm, wday
    and wmd are exact over the same bucket set."""
    wt, wm, wday, wmd = {}, {}, {}, {}
    for pid, agg in _entry_providers(e).items():
        for d, b in (agg.get("days") or {}).items():
            if d not in dset:
                continue
            c = _comp_of(b)
            if c is None:
                continue
            _add(wt.setdefault(pid, _zero()), c)
            g = wday.setdefault(d, {})
            _add(g.setdefault(pid, _zero()), c)
        for model, per in (agg.get("mday") or {}).items():
            if not isinstance(per, dict) or not model:
                continue
            for d, b in per.items():
                if d not in dset:
                    continue
                c = _comp_of(b)
                if c is None:
                    continue
                key = (pid, str(model))
                _add(wm.setdefault(key, _zero()), c)
                _add(wmd.setdefault(key, {}).setdefault(d, _zero()), c)
    return wt, wm, wday, wmd


def _family_map(entries):
    """{child_rp: parent_rp} from the pi path layout only: everything
    under <slug>/<stem>/ belongs to the session file <slug>/<stem>.jsonl
    (forks/, run dirs). Claude sidechains are outside the scan glob;
    codex has no children on disk."""
    fam = {}
    for rp, e in entries.items():
        if not isinstance(e, dict) or e.get("kind") != "pi":
            continue
        d = os.path.dirname(rp)
        for _ in range(4):
            parent = d + ".jsonl"
            if parent != rp:
                pe = entries.get(parent)
                if isinstance(pe, dict) and pe.get("kind") == "pi":
                    fam[rp] = parent
                    break
            nd = os.path.dirname(d)
            if nd == d:
                break
            d = nd
    return fam


# ---------- model folding (the reconciliation core) ----------
def _folded_model_rows(wt, wm):
    """Wire rows covering EXACTLY the window mass in `wt`: the top
    TOP_MODELS real (provider, model) rows by headline; every remaining
    model AND any model-less residue folds into per-provider
    {"provider", "model": "other"} rows. Component sums of the returned
    rows == component sums of wt (per provider too) — the invariant the
    phone reconciles against. Model ids are passed through verbatim
    (no remapping, no family folding), matching the capacity contract."""
    real = []
    for (pid, model), c in wm.items():
        if _head(c) > 0:
            real.append((pid, model, c))
    real.sort(key=lambda t: (-_head(t[2]), t[0], t[1]))
    rows = [{"provider": pid, "model": model, **_wire_comp(c)}
            for pid, model, c in real[:TOP_MODELS]]
    covered, rest = {}, {}
    for pid, model, c in real[:TOP_MODELS]:
        _add(covered.setdefault(pid, _zero()), c)
    for pid, model, c in real[TOP_MODELS:]:
        _add(rest.setdefault(pid, _zero()), c)
    for pid, tot in wt.items():           # model-less residue per provider
        res = _zero()
        _add(res, tot)
        _sub(res, covered.get(pid) or _zero())
        _sub(res, rest.get(pid) or _zero())
        if _any(res):
            _add(rest.setdefault(pid, _zero()), res)
    for pid in sorted(rest):
        if _any(rest[pid]):
            rows.append({"provider": pid, "model": "other",
                         **_wire_comp(rest[pid])})
    return rows


def _by_provider_rows(groups):
    """[{provider, in, out, cw, cr}] for remainder buckets, capped."""
    rows = []
    for pid in sorted(groups, key=lambda p: (-_head(groups[p]), p)):
        rows.append({"provider": pid, **_wire_comp(groups[pid])})
        if len(rows) >= MAX_PROVIDERS:
            break
    return rows


# ---------- builders ----------
def _session_row(e, wt, wm, pane, wid):
    row = {"key": e.get("session_key"),
           "harness": HARNESS_OF_KIND.get(e.get("kind")) or "unknown",
           "provider": _dominant_provider(wt),
           "tokens": _wire_comp(total_of(wt)),
           "by_model": _folded_model_rows(wt, wm)}
    if pane:
        row["pane_id"] = pane
    if wid:
        row["workspace_id"] = wid
    if e.get("first_ts"):
        row["started_at"] = int(e["first_ts"])
    if e.get("last_ts"):
        row["last_at"] = int(e["last_ts"])
    return row


def _dominant_provider(wt):
    best, best_head = None, -1
    for pid, c in wt.items():
        h = _head(c)
        if h > best_head:
            best, best_head = pid, h
    return best


def _build(entries, live, now):
    """The usage section (dict) or None when there is nothing to say.
    One pass over the in-memory cache entries; no transcript I/O."""
    if _cap() is None:
        return None
    dates_desc = [tc._local_date(now - i * 86400)
                  for i in range(WINDOW_DAYS)]
    dset = set(dates_desc)
    live_by_rp = {}
    for rp, _k, pane, wid in live:
        live_by_rp.setdefault(rp, (pane, wid))
    fam = _family_map(entries)

    total = _zero()
    per_entry = {}                          # rp -> (wt, wm, wday)
    per_day = {}                            # date -> {(pid, model|None): c}
    children = {}                           # parent_rp -> comp
    proj_acc = {}                           # cwd -> accumulation
    unattr = _zero()
    unattr_by_prov = {}
    reasons = {"no_cwd": 0, "no_session_id": 0, "unknown": 0,
               "dedup_capped": 0}   # closed vocabulary (docs §unattributed)
    sess_rows = []                          # candidates WITH a key
    keyless_n = 0                           # entries without a key
    live_cwds = set()
    by_ws = {}
    ws_since = None

    for rp, e in entries.items():
        if not isinstance(e, dict):
            continue
        wt, wm, wday, wmd = _entry_window(e, dset)
        is_live = rp in live_by_rp
        if not wt and not is_live:
            continue                        # no window spend, not live
        per_entry[rp] = (wt, wm, wday)
        cwd = _norm_cwd(e.get("cwd"))
        if is_live and cwd:
            live_cwds.add(cwd)              # phone can already see it
        for pid, c in wt.items():
            _add(total, c)
        for d, per in wday.items():         # per-day totals (model slot None)
            g = per_day.setdefault(d, {})
            for pid, c in per.items():
                _add(g.setdefault((pid, None), _zero()), c)
        for (pid, model), per in wmd.items():   # per-day per-model mass
            for d, dc in per.items():
                gg = per_day.setdefault(d, {})
                _add(gg.setdefault((pid, model), _zero()), dc)
        # parent rollup: my own spend lands on my parent's children map
        parent_rp = fam.get(rp)
        if parent_rp is not None and parent_rp != rp:
            cc = children.setdefault(parent_rp, _zero())
            for pid, c in wt.items():
                _add(cc, c)
        # projects / unattributed classification
        if cwd is not None:
            pa = proj_acc.setdefault(cwd, {"tokens": _zero(),
                                           "by_prov": {}, "wm": {},
                                           "sessions": 0, "last_at": 0})
            pa["sessions"] += 1
            for pid, c in wt.items():
                _add(pa["tokens"], c)
                _add(pa["by_prov"].setdefault(pid, _zero()), c)
            for km, c in wm.items():
                _add(pa["wm"].setdefault(km, _zero()), c)
            last = e.get("last_ts") or 0
            if last > pa["last_at"]:
                pa["last_at"] = last
        else:
            for pid, c in wt.items():
                _add(unattr, c)
                _add(unattr_by_prov.setdefault(pid, _zero()), c)
        # reason counts (closed vocabulary, one per entry, first-missing)
        key = e.get("session_key")
        if key is None and cwd is None:
            reasons["unknown"] += 1
        elif key is None:
            reasons["no_session_id"] += 1
        elif cwd is None:
            reasons["no_cwd"] += 1
        if e.get("dedup_capped"):
            # separate axis: the fork-replay lineage walked past its depth
            # cap — replay from deeper ancestors may double count and the
            # export says so instead of staying silent (docs §lineage)
            reasons["dedup_capped"] += 1
        # workspace ledger (current stamp wins; since = first sighting)
        ws = e.get("ws")
        if ws and wt:
            b = by_ws.setdefault(ws, {"tokens": _zero(), "since": None})
            for pid, c in wt.items():
                _add(b["tokens"], c)
            stamp = (e.get("ws_ledger") or {}).get(ws)
            if isinstance(stamp, (int, float)):
                b["since"] = int(stamp) if b["since"] is None \
                    else min(b["since"], int(stamp))
        for stamp in (e.get("ws_ledger") or {}).values():
            if isinstance(stamp, (int, float)) \
                    and (ws_since is None or int(stamp) < ws_since):
                ws_since = int(stamp)
        # session candidate row (decorated further once projects are known)
        if key is None:
            keyless_n += 1
            continue                        # no key: never a session row
        row = _session_row(e, wt, wm,
                           live_by_rp.get(rp, (None, None))[0],
                           live_by_rp.get(rp, (None, None))[1])
        # per-session day drill-down (bounded): top days + days_other
        dd = [(d, _merge(per)) for d, per in wday.items()]
        dd.sort(key=lambda t: (-_head(t[1]), t[0]))
        top = dd[:TOP_SESSION_DAYS]
        other = _zero()
        for _d, c in dd[TOP_SESSION_DAYS:]:
            _add(other, c)
        if top:
            row["days"] = [{"d": d, **_wire_comp(c)} for d, c in top]
            if _any(other):
                row["days_other"] = _wire_comp(other)
        row["_rp"] = rp
        row["_rank"] = _head(total_of(wt))
        row["_cwd"] = cwd
        sess_rows.append(row)
    return _finish(per_entry, sess_rows, keyless_n, total,
                   per_day, proj_acc, unattr, unattr_by_prov, reasons,
                   by_ws, ws_since, live_by_rp, live_cwds, dates_desc,
                   now, children)


def _merge(per):
    c = _zero()
    for pc in per.values():
        _add(c, pc)
    return c


def total_of(wt):
    t = _zero()
    for c in wt.values():
        _add(t, c)
    return t


def _finish(per_entry, sess_rows, keyless_n, total, per_day,
            proj_acc, unattr, unattr_by_prov, reasons, by_ws, ws_since,
            live_by_rp, live_cwds, dates_desc, now, children):
    # ---- projects: rows for every cwd, top N listed, remainder row ----
    proj_rows_all = []
    proj_key_of = {}
    for cwd, pa in proj_acc.items():
        pkey = _hash16(cwd)
        proj_key_of[cwd] = pkey
        row = {"key": pkey, "tokens": _wire_comp(pa["tokens"]),
               "by_model": _folded_model_rows(pa["by_prov"], pa["wm"]),
               "sessions": pa["sessions"]}
        label = _sanitize_label(os.path.basename(cwd) or cwd)
        if label:
            row["label"] = label
        if cwd in live_cwds:
            row["path"] = cwd               # only when a live pane has it
        if pa["last_at"]:
            row["last_at"] = int(pa["last_at"])
        row["_rank"] = _head(pa["tokens"])
        row["_cwd"] = cwd
        row["_label"] = label or ""
        proj_rows_all.append(row)
    proj_rows_all.sort(key=lambda r: (-r["_rank"], r["key"]))
    listed_proj = proj_rows_all[:TOP_PROJECTS]
    # label collisions among LISTED projects: flag + parent-folder hint
    label_groups = {}
    for r in listed_proj:
        label_groups.setdefault(r["_label"], []).append(r)
    for label, group in label_groups.items():
        if label and len(group) > 1:
            for r in group:
                r["label_collides"] = True
                parent = _sanitize_label(
                    os.path.basename(os.path.dirname(r["_cwd"])))
                if parent:
                    r["parent"] = parent
    # project remainder + its per-provider split
    projects_other = _zero()
    projects_other_n = 0
    projects_other_by_prov = {}
    listed_cwds = {r["_cwd"] for r in listed_proj}
    for cwd, pa in proj_acc.items():
        if cwd in listed_cwds:
            continue
        _add(projects_other, pa["tokens"])
        projects_other_n += pa["sessions"]
        for pid, c in pa["by_prov"].items():
            _add(projects_other_by_prov.setdefault(pid, _zero()), c)
    # ---- sessions: top N by headline, live always in, remainder row ----
    sess_rows.sort(key=lambda r: (-r["_rank"], r.get("key") or ""))
    selected = sess_rows[:TOP_SESSIONS]
    listed_rps = {r["_rp"] for r in selected}
    for r in sess_rows[TOP_SESSIONS:]:
        if r["_rp"] in live_by_rp and r["_rp"] not in listed_rps:
            selected.append(r)
            listed_rps.add(r["_rp"])
    selected.sort(key=lambda r: (-r["_rank"], r.get("key") or ""))
    # sessions remainder: the window mass minus the LISTED rows — computed
    # from the same per-entry window data, so it always reconciles
    seen = _zero()
    for rp in listed_rps:
        pe = per_entry.get(rp)
        if pe:
            for pid, c in pe[0].items():
                _add(seen, c)
    sessions_other = _zero()
    _add(sessions_other, total)
    _sub(sessions_other, seen)
    sessions_other_by_prov = {}
    for rp, (wt, _wm, _wday) in per_entry.items():
        if rp in listed_rps:
            continue
        for pid, c in wt.items():
            _add(sessions_other_by_prov.setdefault(pid, _zero()), c)
    other_n = keyless_n + max(0, len(sess_rows) - len(listed_rps))
    # ---- children rollups (map complete only after the full pass) ----
    # Display sugar: the child's own spend is counted ONCE as the child
    # session row; a UI must never add children_tokens into totals.
    for r in selected:
        cc = children.get(r["_rp"])
        if cc is not None and _head(cc) > 0:
            r["children_tokens"] = _wire_comp(cc)
    # ---- decorate session rows with their project key ----
    for r in selected:
        cwd = r.get("_cwd")
        if cwd is not None and cwd in proj_key_of:
            r["project_key"] = proj_key_of[cwd]
    # ---- days: ≤30, oldest first, complete per-provider fold ----
    days_out = []
    for d in reversed(dates_desc):
        g = per_day.get(d)
        if not g:
            continue
        wt_d, wm_d = {}, {}
        for (pid, model), c in g.items():
            if model is None:
                _add(wt_d.setdefault(pid, _zero()), c)
            else:
                _add(wm_d.setdefault((pid, model), _zero()), c)
        rows = _folded_model_rows(wt_d, wm_d)
        if rows:
            days_out.append({"d": d, "by_model": rows})
    # ---- assemble (omit empty keys; omit the section when empty) ----
    if not _any(total) and not selected:
        return None
    section = {"v": 1, "window_days": WINDOW_DAYS,
               "generated_at": int(now), "tokens": _wire_comp(total)}
    if days_out:
        section["days"] = days_out
    out_sessions = []
    for r in selected:
        out_sessions.append({k: v for k, v in r.items()
                             if not k.startswith("_")})
    if out_sessions:
        section["sessions"] = out_sessions
        if _any(sessions_other):
            so = {"tokens": _wire_comp(sessions_other),
                  "sessions": other_n}
            bp = _by_provider_rows(sessions_other_by_prov)
            if bp:
                so["by_provider"] = bp
            section["sessions_other"] = so
    out_proj = []
    for r in listed_proj:
        out_proj.append({k: v for k, v in r.items()
                         if not k.startswith("_")})
    if out_proj:
        section["projects"] = out_proj
        if _any(projects_other) or projects_other_n:
            po = {"tokens": _wire_comp(projects_other),
                  "sessions": projects_other_n}
            bp = _by_provider_rows(projects_other_by_prov)
            if bp:
                po["by_provider"] = bp
            section["projects_other"] = po
    if _any(unattr):
        ua = {"tokens": _wire_comp(unattr)}
        bp = _by_provider_rows(unattr_by_prov)
        if bp:
            ua["by_provider"] = bp
        ua["reasons"] = {k: v for k, v in reasons.items() if v}
        section["unattributed"] = ua
    elif any(reasons.values()):
        section["unattributed"] = {"reasons": {k: v for k, v in
                                               reasons.items() if v}}
    if by_ws:
        ws_rows = []
        for ws in sorted(by_ws,
                         key=lambda w: (-_head(by_ws[w]["tokens"]), w)):
            b = by_ws[ws]
            row = {"workspace_id": ws, "tokens": _wire_comp(b["tokens"])}
            if b["since"] is not None:
                row["since"] = b["since"]
            ws_rows.append(row)
            if len(ws_rows) >= MAX_WORKSPACES:
                break
        section["by_workspace"] = ws_rows
    flags = {"claude_sidechains_excluded": True}
    if ws_since is not None:
        flags["workspace_since"] = int(ws_since)
    section["flags"] = flags
    section["source"] = SOURCE_LABEL
    # v0.3.3: finer history exists behind `usage --series <window>`
    section["series"] = {w: per * tc.SLOT_S // 60
                         for w, (_n, per) in SERIES.items()}
    return section


# ---------- sub-daily series (v0.3.3) ----------
SERIES = {"24h": (96, 1), "7d": (168, 4)}    # buckets, 15-min slots per bucket
SERIES_SESSIONS = 48                     # largest first, whoever ran them
SERIES_EACH = 8                          # and at least so many of every provider
SERIES_LISTED = 64                       # phones before 0.3.5 read this many


def _series(entries, window, now, since, stamp=None, behind=False,
            titles=None):
    """The consumption series for one window, from recorded usage only.

    rows[]: one per (provider, model) — `model` absent when the source did
    not name it — with `b`: [[bucket, in, out, cw, cr], …], only buckets
    with recorded spend. `complete_since` is the first moment every source
    on this host is covered from; earlier buckets are unknown, not zero,
    and carry no rows. A bucket is `slot_min` wide and starts at
    `from + bucket * slot_min * 60`; the last one is still filling."""
    count, per = SERIES[window]
    step = per * tc.SLOT_S
    end = (int(now) // step + 1) * step
    start = end - count * step
    known = start
    if since > start:
        known = ((int(since) + step - 1) // step) * step
    if behind:
        known = end                          # partial totals are not totals
    rows, sess = {}, {}
    for rp, e in entries.items():
        if not isinstance(e, dict):
            continue
        for pid, agg in _entry_providers(e).items():
            for model, slots in (agg.get("slots") or {}).items():
                if not isinstance(slots, dict):
                    continue
                for k, v in slots.items():
                    at = int(k) * tc.SLOT_S
                    if not known <= at < end:
                        continue
                    b = rows.setdefault((pid, model), {}).setdefault(
                        (at - start) // step, [0, 0, 0, 0])
                    s = sess.setdefault(rp, {}).setdefault(
                        (pid, model), [0, 0, 0, 0])
                    for i in range(4):
                        b[i] += v[i]
                        s[i] += v[i]

    def named(pid, model):
        return {"provider": pid, **({"model": model} if model else {})}

    out = {"v": 1, "window": window, "generated_at": int(now),
           "from": start, "slot_min": step // 60, "buckets": count,
           "complete_since": known, "source": SOURCE_LABEL,
           "rows": [dict(named(p, m), b=[[i] + b[i] for i in sorted(b)])
                    for (p, m), b in sorted(
                        rows.items(), key=lambda kv: (
                            -sum(sum(v[:3]) for v in kv[1].values()),
                            kv[0]))]}
    if behind:
        out["catching_up"] = True            # still reading its own logs
    listed = []
    for rp, by in sess.items():
        e = entries[rp]
        row = {"harness": HARNESS_OF_KIND.get(e.get("kind"), "unknown"),
               "by_model": [dict(named(p, m), t=v)
                            for (p, m), v in sorted(
                                by.items(), key=lambda kv: (
                                    -sum(kv[1][:3]), kv[0]))]}
        if e.get("session_key"):
            row["key"] = e["session_key"]
        cwd = _norm_cwd(e.get("cwd"))
        label = _sanitize_label(os.path.basename(cwd)) if cwd else None
        if label:
            row["project"] = label
        for k_in, k_out in (("pane_id", "pane_id"), ("ws", "workspace_id")):
            if stamp and rp in stamp and e.get(k_in):
                row[k_out] = e[k_in]
        if titles and rp in titles:
            row["title"] = titles[rp]
        listed.append((sum(sum(v[:3]) for v in by.values()), row, by))
    listed.sort(key=lambda t: (-t[0], t[1].get("key") or ""))
    # the largest overall, then the largest of whoever is not among them: a
    # small provider's sessions used to fall off this list whole, and its own
    # page called every token of them unattributed
    picked, each = set(range(min(SERIES_SESSIONS, len(listed)))), {}
    for i, (_n, _r, by) in enumerate(listed):
        for pid in {p for p, _m in by}:
            each[pid] = each.get(pid, 0) + 1
            if each[pid] <= SERIES_EACH and len(picked) < SERIES_LISTED:
                picked.add(i)
    out["sessions"] = [listed[i][1] for i in sorted(picked)]
    rest = [t for i, t in enumerate(listed) if i not in picked]
    if rest:
        more = {}
        for _n, _r, by in rest:
            for km, v in by.items():
                m = more.setdefault(km, [0, [0, 0, 0, 0]])
                m[0] += 1
                for i in range(4):
                    m[1][i] += v[i]
        out["sessions_more"] = {
            "count": len(rest), "tokens": sum(t[0] for t in rest),
            # whose they are, so that a filter can count them
            "by_model": [dict(named(p, m), count=c, t=v)
                         for (p, m), (c, v) in sorted(
                             more.items(), key=lambda kv: (
                                 -sum(kv[1][1][:3]), kv[0][0], kv[0][1] or ""))]}
    return out


def _titles_for(entries, home=None):
    """{transcript path: title} from what the host holds for its sessions
    (tendril_titles): named rows, running or not. Best-effort."""
    try:
        import tendril_titles as tt
        known = tt.known_titles(home)
    except Exception:
        return {}
    out = {}
    for rp, e in entries.items():
        if not isinstance(e, dict):
            continue
        key = rp
        if e.get("kind") in ("claude", "codex"):
            key = os.path.basename(rp)[:-len(".jsonl")][-36:]
        if key in known:
            out[rp] = known[key]
    return out


def series(window, snap=None, now=None, home=None, cache_path=None):
    """`usage --series 24h|7d`: read-only over the scanner's cache, after
    one bounded incremental scan. None when the cache cannot be read."""
    cap = _cap()
    if cap is None or window not in SERIES:
        return None
    now = time.time() if now is None else now
    home = home or cap.HOME
    cache_path = cache_path or cap.CACHE_FILE
    cap.collect(budget_s=8.0, now=now, home=home, cache_path=cache_path)
    cache = cap._load_cache(cache_path)
    live = _live_specs(snap, home) if snap else []
    since = cache.get("slots_since")
    if not isinstance(since, (int, float)):
        since = now
    entries = cache.get("files") or {}
    if live:
        cap.stamp_live_sessions(cache, live, now)
    return _series(entries, window, now, since,
                   {rp for rp, _k, _p, _w in live},
                   behind=bool(cache.get("scan_behind")),
                   titles=_titles_for(entries, home))


# ---------- fingerprint + persistence ----------
def _fingerprint(entries, live, now, date):
    """Cheap change detector over the projection INPUTS (not the
    transcripts): offsets/sizes/keys/cwd/stamps of the cache entries plus
    this call's live-pane set and the local date. A change rebuilds the
    export; an unchanged fingerprint serves the cached section."""
    parts = [3, WINDOW_DAYS, TOP_SESSIONS, TOP_PROJECTS, TOP_MODELS, date]
    for rp, e in sorted(entries.items()):
        if not isinstance(e, dict):
            continue
        ledger = e.get("ws_ledger")
        parts.append([rp, e.get("size"), e.get("offset"),
                      e.get("last_ts"), e.get("session_key"), e.get("cwd"),
                      e.get("ws"),
                      sorted(ledger.items()) if isinstance(ledger, dict)
                      else None])
    parts.append([[rp, pane, wid] for rp, _k, pane, wid in live])
    blob = json.dumps(parts, separators=(",", ":"), sort_keys=True,
                      default=str)
    return hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()[:16]


def _named(section, entries, home):
    """The section with each listed session's title. A copy: titles change
    without the record changing, so they are never part of what is cached."""
    if not isinstance(section, dict) or not section.get("sessions"):
        return section
    by_key = {entries[rp].get("session_key"): t
              for rp, t in _titles_for(entries, home).items()}
    return dict(section, sessions=[
        dict(r, title=by_key[r["key"]]) if r.get("key") in by_key else r
        for r in section["sessions"]])


def snapshot_section(snap=None, now=None, home=None, cache_path=None,
                     budget_s=1.0):
    """(section | None, "usage_attribution") for the snapshot assembler.
    Never raises, never touches the network (budget stays below the
    network gate), never rescans transcripts (the capacity module's
    budgeted incremental scanner already did — this only stamps live
    panes and projects the cache). None when there is nothing to say."""
    try:
        cap = _cap()
        if cap is None:
            return None, "usage_attribution"
        now = time.time() if now is None else now
        home = home or cap.HOME
        cache_path = cache_path or cap.CACHE_FILE
        # the transcript cache must be current; serves its cached section
        # when fresh (60 s) — and the budget stays below the network gate
        cap.snapshot_section(budget_s=min(float(budget_s), 1.0), now=now,
                             home=home, cache_path=cache_path)
        cache = cap._load_cache(cache_path)
        entries = cache.get("files") or {}
        live = _live_specs(snap, home)
        if live:
            cap.stamp_live_sessions(cache, live, now)
        date = cap._local_date(now)
        fp = _fingerprint(entries, live, now, date)
        prev = cache.get("usage")
        if isinstance(prev, dict) and prev.get("fp") == fp \
                and isinstance(prev.get("section"), dict):
            section = prev["section"]
        else:
            section = _build(entries, live, now)
            cache["usage"] = {"fp": fp, "date": date, "section": section}
            cap._save_cache(cache, cache_path)   # atomic, 0600 — same file
        return (_named(section, entries, home) or None), "usage_attribution"
    except Exception:
        return None, "usage_attribution"
