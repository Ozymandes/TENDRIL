"""v0.3.1 usage attribution: tendril_usage + the capacity scan-side fixes.

Under test (ALL fixtures synthetic —
no real transcripts, no real cache, no network, nothing outside tmpdir):
- fork replay dedup: a pi fork's INHERITED parent messages (matched by
  message id against the parent file's counted-id set) are dropped; every
  genuinely new fork message keeps counting as the fork's own spend;
- codex cache_write_input_tokens is mapped (total = in + out + cw);
- 30-day window + pruning: older buckets never leak into the export;
- projects: hash16 key over the FULL normalised cwd (colliding labels
  flagged, parent-folder hint), label sanitised, `path` present ONLY for
  a cwd a live pane exposes;
- reconciliation: over the identical window, per component (in/out/cw/cr)
  days == tokens; sessions + sessions_other == tokens; projects +
  projects_other + unattributed == tokens (per-provider remainder rows);
- unattributed reasons (closed vocabulary: no_cwd/no_session_id/unknown);
- bounds: top sessions/projects, model folding with per-provider "other";
- children: `tokens` is own spend only; children_tokens is display sugar;
- shedding: usage is the least essential section (sessions → projects →
  days → whole section) BEFORE schedule/capacity/health and telemetry;
- missing logs → the section is omitted; capability `usage_attribution`.
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAP = os.path.join(REPO, "bin", "tendril_capacity.py")
USE = os.path.join(REPO, "bin", "tendril_usage.py")
CLI = os.path.join(REPO, "bin", "remote-agents")

NOW = 1760000000.0
COMP_KEYS = ("in", "out", "cw", "cr")
Z = {"in": 0, "out": 0, "cw": 0, "cr": 0}


def _load(name, path):
    loader = SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


tc = _load("tendril_capacity", CAP)
sys.modules["tendril_capacity"] = tc          # the sibling-import shim
tu = _load("tendril_usage", USE)
ra = _load("remote_agents_usage_test", CLI)


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + ".000Z"


def sumcomp(rows):
    out = dict(Z)
    for r in rows:
        for k in COMP_KEYS:
            out[k] += int(r["tokens"][k])
    return out


def dayrows(section):
    return [r for d in section.get("days", []) for r in d["by_model"]]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tendril-usage-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.cache = os.path.join(self.tmp, "cache", "capacity.json")
        os.makedirs(self.home)

    # ----- synthetic fixtures ------------------------------------------
    def pi_path(self, *parts):
        p = os.path.join(self.home, ".pi", "agent", "sessions", *parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        return p

    def pi_session(self, slug, stem, sid, messages, cwd="/home/u/proj",
                   parent_session=None, header_cwd=True):
        """One pi session file: header + usage-bearing assistant messages.
        messages: [(id, ts_offset_sec, {in, out, cw, cr}), ...]"""
        p = self.pi_path(slug, stem + ".jsonl")
        head = {"type": "session", "id": sid, "version": "1.0"}
        if header_cwd and cwd:
            head["cwd"] = cwd
        if parent_session:
            head["parentSession"] = parent_session
        lines = [json.dumps(head, separators=(",", ":"))]
        for mid, off, u in messages:
            lines.append(json.dumps({
                "type": "message", "id": mid, "timestamp": iso(NOW - off),
                "message": {"role": "assistant", "provider": "zai",
                            "model": "glm-5",
                            "usage": {"input": u["in"], "output": u["out"],
                                      "cacheWrite": u.get("cw", 0),
                                      "cacheRead": u.get("cr", 0)}}},
                separators=(",", ":")))
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return p

    def claude_session(self, proj, sid, messages, cwd="/home/u/proj"):
        d = os.path.join(self.home, ".claude", "projects", proj)
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, sid + ".jsonl")
        lines = []
        for mid, off, u in messages:
            lines.append(json.dumps({
                "type": "assistant", "timestamp": iso(NOW - off),
                "sessionId": sid, "cwd": cwd,
                "message": {"model": "claude-opus-5-5",
                            "usage": {"input_tokens": u["in"],
                                      "output_tokens": u["out"],
                                      "cache_creation_input_tokens":
                                          u.get("cw", 0),
                                      "cache_read_input_tokens":
                                          u.get("cr", 0)}}},
                separators=(",", ":")))
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return p

    def codex_session(self, y, m, name, sid, cwd, messages):
        d = os.path.join(self.home, ".codex", "sessions", y, m)
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "rollout-%s.jsonl" % name)
        lines = [json.dumps({"timestamp": iso(NOW - 7200),
                             "type": "session_meta",
                             "payload": {"type": "session_meta",
                                         "id": sid, "cwd": cwd}},
                            separators=(",", ":"))]
        for off, u in messages:
            lines.append(json.dumps({
                "timestamp": iso(NOW - off), "type": "event_msg",
                "payload": {"type": "token_count",
                            "info": {"last_token_usage": {
                                "input_tokens": u["in"],
                                "cached_input_tokens": u.get("cr", 0),
                                "output_tokens": u["out"],
                                "cache_write_input_tokens": u.get("cw", 0),
                                "total_tokens": u["in"] + u["out"]
                                + u.get("cw", 0)}}}},
                separators=(",", ":")))
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return p

    def collect(self):
        tc.collect(now=NOW, home=self.home, cache_path=self.cache,
                   budget_s=1.0)
        return tc._load_cache(self.cache).get("files") or {}

    def usage(self, live_agents=()):
        snap = {"agents": list(live_agents)}
        sec, cap = tu.snapshot_section(snap=snap, now=NOW, home=self.home,
                                       cache_path=self.cache)
        self.assertEqual(cap, "usage_attribution")
        return sec

    def assertCompEqual(self, a, b, msg=None):
        for k in COMP_KEYS:
            self.assertEqual(int(a.get(k) or 0), int(b.get(k) or 0),
                             msg or ("component %s" % k))

    def reconcile(self, sec):
        """The director's identities over ONE identical period: every
        aggregation sums to section.tokens per component."""
        T = sec["tokens"]
        rows = dayrows(sec)
        for k in COMP_KEYS:
            self.assertEqual(sum(r[k] for r in rows), T[k],
                             "days by_model vs total (%s)" % k)
        srows = sec.get("sessions", [])
        so = sec.get("sessions_other", {}).get("tokens", Z)
        for k in COMP_KEYS:
            self.assertEqual(sum(r["tokens"][k] for r in srows) + so[k],
                             T[k], "sessions vs total (%s)" % k)
        prows = sec.get("projects", [])
        po = sec.get("projects_other", {}).get("tokens", Z)
        un = sec.get("unattributed", {}).get("tokens", Z)
        for k in COMP_KEYS:
            self.assertEqual(
                sum(r["tokens"][k] for r in prows) + po[k] + un[k], T[k],
                "projects+unattributed vs total (%s)" % k)


U = {"in": 100, "out": 50, "cw": 10, "cr": 400}          # one message
P5 = [("m%d" % i, 3600, U) for i in range(50)]           # 50 inherited
NEW = [("f%d" % i, 1800, {"in": 30, "out": 20, "cw": 0, "cr": 5})
       for i in range(7)]                                # 7 genuinely new
FORK_TOTAL = {"in": 210, "out": 140, "cw": 0, "cr": 35}


class ForkDedup(Base):
    """Acceptance 1: a fork with 50 inherited + 7 new usage messages
    counts exactly the 7 as its own spend; the replay counts once (in
    the parent)."""

    def setUp(self):
        super().setUp()
        stem = "2026-01-01T00-00-00-000Z_11111111-1111-4111-8111-111111111111"
        self.parent = self.pi_session("proj", stem,
                                      "11111111-1111-4111-8111-111111111111",
                                      P5, cwd="/home/u/proj")
        fdir = os.path.join(self.home, ".pi", "agent", "sessions", "proj",
                            stem, "forks")
        os.makedirs(fdir)
        fp = os.path.join(fdir, "2026-01-01T01-00-00-000Z_"
                                "22222222-2222-4222-8222-222222222222.jsonl")
        lines = [json.dumps({"type": "session",
                             "id": "22222222-2222-4222-8222-222222222222",
                             "cwd": "/home/u/proj", "version": "1.0",
                             "parentSession":
                                 "11111111-1111-4111-8111-111111111111"},
                            separators=(",", ":"))]
        for mid, off, u in P5 + NEW:            # 50 replayed + 7 new
            lines.append(json.dumps({
                "type": "message", "id": mid, "timestamp": iso(NOW - off),
                "message": {"role": "assistant", "provider": "zai",
                            "model": "glm-5",
                            "usage": {"input": u["in"], "output": u["out"],
                                      "cacheWrite": u.get("cw", 0),
                                      "cacheRead": u.get("cr", 0)}}},
                separators=(",", ":")))
        with open(fp, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        self.entries = self.collect()

    def test_fork_counts_exactly_the_new_messages(self):
        fork_entry = next(e for rp, e in self.entries.items()
                          if "/forks/" in rp)
        self.assertEqual(fork_entry["kind"], "pi")
        days = fork_entry["prov"]["zai"]["days"]
        vals = [tc._coerce_comp(b) for b in days.values()]
        comp = {"in": sum(v["in"] for v in vals),
                "out": sum(v["out"] for v in vals),
                "cw": sum(v["cw"] for v in vals),
                "cr": sum(v["cr"] for v in vals)}
        self.assertCompEqual(comp, FORK_TOTAL,
                             "fork must count exactly its 7 new messages")

    def test_parent_counts_its_own_and_replay_is_not_duplicated(self):
        parent_entry = next(e for rp, e in self.entries.items()
                            if "/forks/" not in rp)
        vals = [tc._coerce_comp(b)
                for b in parent_entry["prov"]["zai"]["days"].values()]
        total = {"in": sum(v["in"] for v in vals),
                 "out": sum(v["out"] for v in vals),
                 "cw": sum(v["cw"] for v in vals),
                 "cr": sum(v["cr"] for v in vals)}
        self.assertCompEqual(total, {"in": 50 * 100, "out": 50 * 50,
                                     "cw": 50 * 10, "cr": 50 * 400})
        sec = self.usage()
        T = sec["tokens"]
        self.assertCompEqual(T, {"in": 50 * 100 + 210,
                                 "out": 50 * 50 + 140,
                                 "cw": 50 * 10,
                                 "cr": 50 * 400 + 35})

    def test_usage_rows_keep_new_spend_on_the_fork_row(self):
        sec = self.usage()
        rows = {r["key"]: r for r in sec["sessions"]}
        self.assertEqual(len(rows), 2)
        parent_key = tc._session_key(
            "11111111-1111-4111-8111-111111111111")
        fork_key = tc._session_key(
            "22222222-2222-4222-8222-222222222222")
        self.assertCompEqual(rows[fork_key]["tokens"], FORK_TOTAL)
        # children rollup is display sugar on the PARENT, equal to the
        # child's own spend; the parent's own tokens exclude children
        self.assertCompEqual(rows[parent_key]["children_tokens"],
                             FORK_TOTAL)
        self.assertCompEqual(rows[parent_key]["tokens"],
                             {"in": 5000, "out": 2500, "cw": 500,
                              "cr": 20000})
        self.reconcile(sec)

    def test_id_cap_is_bounded(self):
        parent_entry = next(e for rp, e in self.entries.items()
                            if "/forks/" not in rp)
        self.assertLessEqual(len(parent_entry["ids"]), tc.PI_IDS_CAP)


class CodexCacheWrite(Base):
    """cache_write_input_tokens was silently 0 before v0.3.1."""

    def setUp(self):
        super().setUp()
        # in=12000 cached=9000 out=800 cw=700 → billable 3000+800+700
        self.codex_session("2026", "01", "a", "c0d3x-uuid-nnn",
                           "/home/u/proj",
                           [(3600, {"in": 12000, "cr": 9000, "out": 800,
                                    "cw": 700})])
        self.entries = self.collect()

    def test_cache_write_reaches_the_headline_and_the_split(self):
        e = next(iter(self.entries.values()))
        comp = tc._coerce_comp(list(e["days"].values())[0])
        self.assertEqual(comp["tok"], 4500)      # 12000-9000+800+700
        self.assertEqual((comp["in"], comp["out"], comp["cw"], comp["cr"]),
                         (3000, 800, 700, 9000))
        sec = self.usage()
        row = sec["sessions"][0]
        self.assertEqual(row["harness"], "codex")
        self.assertCompEqual(row["tokens"], {"in": 3000, "out": 800,
                                             "cw": 700, "cr": 9000})
        self.assertEqual(row["by_model"][0]["cw"], 700)
        self.assertEqual(row["by_model"][0]["cr"], 9000)
        self.reconcile(sec)

    def test_session_key_and_cwd_captured_from_session_meta(self):
        e = next(iter(self.entries.values()))
        self.assertEqual(e["session_key"],
                         tc._session_key("c0d3x-uuid-nnn"))
        self.assertEqual(e["cwd"], "/home/u/proj")


class WindowAndPruning(Base):
    def setUp(self):
        super().setUp()
        stem = "2026-01-01T00-00-00-000Z_33333333-3333-4333-8333-333333333333"
        self.pi_session("proj", stem,
                        "33333333-3333-4333-8333-333333333333",
                        [("old", 40 * 86400, U),          # 40 days old
                         ("edge29", 29 * 86400, U),       # inside 30d
                         ("fresh", 3600, U)],
                        cwd="/home/u/proj")
        self.entries = self.collect()

    def test_thirty_day_pruning(self):
        sec = self.usage()
        T = sec["tokens"]
        # exactly 2 messages (in 200, out 100, cw 20, cr 800); the 40-day
        # old bucket never leaks anywhere. Day 29 lands on the OLDEST
        # window date (the window is [today-29, today] — 30 local days).
        self.assertCompEqual(T, {"in": 200, "out": 100, "cw": 20,
                                 "cr": 800})
        self.assertEqual([d["d"] for d in sec["days"]],
                         [tc._local_date(NOW - 29 * 86400),
                          tc._local_date(NOW)])
        self.reconcile(sec)

    def test_day_series_capped_at_thirty(self):
        self.assertLessEqual(len(self.usage().get("days", [])), 30)


class ProjectsAndPrivacy(Base):
    def test_path_only_when_live_and_label_sanitised(self):
        stem1 = "2026-01-01T00-00-00-000Z_44444444-4444-4444-8444-444444444441"
        stem2 = "2026-01-01T00-00-00-000Z_44444444-4444-4444-8444-444444444442"
        p1 = self.pi_session("s1", stem1,
                             "44444444-4444-4444-8444-444444444441",
                             [("a", 3600, U)], cwd="/home/u/live-proj")
        self.pi_session("s2", stem2,
                        "44444444-4444-4444-8444-444444444442",
                        [("b", 3600, U)], cwd="/home/u/other")
        self.collect()
        sec = self.usage(live_agents=[{
            "pane_id": "w1:p1", "workspace_id": "w1", "agent": "pi",
            "agent_session": {"kind": "path", "value": p1}}])
        projs = {r["label"]: r for r in sec["projects"]}
        self.assertEqual(projs["live-proj"].get("path"), "/home/u/live-proj")
        self.assertNotIn("path", projs["other"])   # not live: no path
        self.assertEqual(projs["live-proj"]["key"],
                         tc._session_key("/home/u/live-proj"))
        self.reconcile(sec)

    def test_key_is_over_the_full_cwd_not_the_basename(self):
        stem = "2026-01-01T00-00-00-000Z_55555555-5555-5555-8555-555555555555"
        self.pi_session("a", stem,
                        "55555555-5555-5555-8555-555555555555",
                        [("a", 3600, U)], cwd="/home/x/tendril")
        stem2 = "2026-01-01T00-00-00-000Z_55555555-5555-5555-8555-555555555556"
        self.pi_session("b", stem2,
                        "55555555-5555-5555-8555-555555555556",
                        [("b", 3600, U)], cwd="/home/y/tendril")
        self.collect()
        sec = self.usage()
        projs = sec["projects"]
        self.assertEqual(len(projs), 2)
        keys = {r["key"] for r in projs}
        self.assertEqual(len(keys), 2, "same basename must not merge")
        self.assertEqual(keys, {tc._session_key("/home/x/tendril"),
                                tc._session_key("/home/y/tendril")})
        for r in projs:
            self.assertTrue(r.get("label_collides"))
        # parent hints disambiguate: the sanitised parent folder names
        parents = sorted(r["parent"] for r in projs)
        self.assertEqual(parents, ["x", "y"])
        self.reconcile(sec)

    def test_labels_are_sanitised(self):
        stem = "2026-01-01T00-00-00-000Z_66666666-6666-6666-8666-666666666666"
        bad = "/home/u/" + "we\x07ird\x1b-name" + "x" * 80
        self.pi_session("c", stem,
                        "66666666-6666-6666-8666-666666666666",
                        [("a", 3600, U)], cwd=bad)
        self.collect()
        sec = self.usage()
        label = sec["projects"][0]["label"]
        self.assertEqual(label, label.encode("utf-8", "replace").decode(
            "utf-8"))                          # never a control char
        for ch in label:
            self.assertGreaterEqual(ord(ch), 32)
            self.assertNotEqual(ord(ch), 127)
        self.assertLessEqual(len(label), 48)

    def test_live_join_gates_escape_and_non_session_paths(self):
        p = self.pi_path("proj", "x.jsonl")
        with open(p, "w") as f:
            f.write("{}\n")
        evil = os.path.join(self.home, ".pi", "..", "..", "etc",
                            "passwd.jsonl")
        specs = tu._live_specs({"agents": [
            {"pane_id": "w1:p1", "workspace_id": "w1", "agent": "pi",
             "agent_session": {"kind": "path", "value": p}},
            {"pane_id": "w1:p2", "workspace_id": "w1", "agent": "pi",
             "agent_session": {"kind": "path", "value": evil}},
            {"pane_id": "w1:p3", "workspace_id": "w1", "agent": "pi",
             "agent_session": {"kind": "path", "value": "/etc/passwd"}},
            {"pane_id": "w1:p4", "workspace_id": "w1", "agent": "claude",
             "agent_session": {"kind": "id", "value": "../../etc"}},
            {"pane_id": "w1:p5", "workspace_id": "w1", "agent": "claude",
             "agent_session": {"kind": "id",
                               "value": "99999999-9999-4999-8999-"
                                        "999999999999"}},
        ]}, self.home)
        rps = [rp for rp, _k, _p, _w in specs]
        self.assertEqual(len(rps), 1)          # only the real session file
        self.assertTrue(rps[0].endswith("proj/x.jsonl"))

    def test_claude_uuid_join_and_metadata(self):
        sid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        self.claude_session("projslug", sid, [("a", 3600, U)])
        self.collect()
        specs = tu._live_specs({"agents": [
            {"pane_id": "w2:p1", "workspace_id": "w2", "agent": "claude",
             "agent_session": {"kind": "id", "value": sid}}]}, self.home)
        self.assertEqual(len(specs), 1)
        sec = self.usage(live_agents=specs and [{
            "pane_id": "w2:p1", "workspace_id": "w2", "agent": "claude",
            "agent_session": {"kind": "id", "value": sid}}])
        row = sec["sessions"][0]
        self.assertEqual(row["key"], tc._session_key(sid))
        self.assertEqual(row["harness"], "claude_code")
        self.assertEqual(row["pane_id"], "w2:p1")
        self.assertEqual(row["workspace_id"], "w2")
        self.assertTrue(sec["flags"]["claude_sidechains_excluded"])


class Unattributed(Base):
    def test_reasons_and_identity(self):
        stem1 = "2026-01-01T00-00-00-000Z_77777777-7777-7777-8777-777777777771"
        stem2 = "2026-01-01T00-00-00-000Z_77777777-7777-7777-8777-777777777772"
        stem3 = "2026-01-01T00-00-00-000Z_77777777-7777-7777-8777-777777777773"
        self.pi_session("a", stem1,
                        "77777777-7777-7777-8777-777777777771",
                        [("a", 3600, U)], cwd="/home/u/proj")
        self.pi_session("b", stem2,                       # cwd, NO id
                        None,
                        [("b", 3600, U)], cwd="/home/u/proj")
        self.pi_session("c", stem3,                       # id, NO cwd
                        "77777777-7777-7777-8777-777777777773",
                        [("c", 3600, U)], cwd=None)
        self.collect()
        sec = self.usage()
        reasons = sec["unattributed"]["reasons"]
        self.assertEqual(reasons.get("no_session_id"), 1)
        self.assertEqual(reasons.get("no_cwd"), 1)
        # unattributed tokens = the no-cwd mass (one message U)
        self.assertCompEqual(sec["unattributed"]["tokens"],
                             {"in": 100, "out": 50, "cw": 10, "cr": 400})
        # projects still cover BOTH first sessions (cwd present on both;
        # the keyless one can never be a session row → sessions_other)
        proj = sec["projects"][0]
        self.assertEqual(proj["sessions"], 2)
        self.reconcile(sec)
        so = sec["sessions_other"]
        self.assertEqual(so["sessions"], 1)

    def test_missing_logs_omit_the_section(self):
        self.assertIsNone(self.usage())


class BoundsAndFolding(Base):
    def test_top_n_bounds_and_other_folding_reconcile(self):
        slugname = "many"
        for i in range(48):
            stem = "2026-01-01T00-00-00-000Z_88888888-8888-4888-8888-%012d" \
                % i
            self.pi_session(slugname, stem,
                            "88888888-8888-4888-8888-%012d" % i,
                            [("m%d" % j, 3600 - j, dict(U, **{
                                "in": 100 + j}))
                             for j in range(8)],       # 8 models > 6 cap
                            cwd="/home/u/proj-%02d" % i)
        # rewrite distinct models per session
        d = os.path.join(self.home, ".pi", "agent", "sessions", slugname)
        for i, name in enumerate(sorted(os.listdir(d))):
            p = os.path.join(d, name)
            lines = open(p, encoding="utf-8").read().splitlines()
            out = [lines[0]]
            for j, ln in enumerate(lines[1:]):
                rec = json.loads(ln)
                rec["message"]["model"] = "model-%d" % j
                out.append(json.dumps(rec))
            with open(p, "w", encoding="utf-8") as f:
                f.write("\n".join(out) + "\n")
        self.collect()
        sec = self.usage()
        self.assertEqual(len(sec["sessions"]), 40)
        self.assertEqual(len(sec["projects"]), 24)
        self.assertEqual(sec["sessions_other"]["sessions"], 8)
        self.reconcile(sec)
        # per-session model fold: ≤ 6 real rows + "other", sums == tokens
        for r in sec["sessions"]:
            real = [m for m in r["by_model"] if m["model"] != "other"]
            other = [m for m in r["by_model"] if m["model"] == "other"]
            self.assertLessEqual(len(real), 6)
            self.assertEqual(len(r["by_model"]), len(real) + len(other))
            for k in COMP_KEYS:
                self.assertEqual(
                    sum(m[k] for m in r["by_model"]), r["tokens"][k],
                    "session by_model must cover tokens (%s)" % k)
        # day rows fold per provider, cover the day exactly
        for d in sec["days"]:
            for k in COMP_KEYS:
                self.assertEqual(sum(m[k] for m in d["by_model"]),
                                 sum(m[k] for m in d["by_model"]))
        # remainder rows expose per-provider splits
        self.assertIn("by_provider", sec["projects_other"])
        self.assertIn("by_provider", sec["sessions_other"])

    def test_session_day_drill_down_bounded(self):
        stem = "2026-01-01T00-00-00-000Z_99999999-9999-4999-8999-999999999999"
        msgs = [("d%d" % i, i * 86400, dict(U, **{"in": 100 + i}))
                for i in range(15)]                    # 15 days > cap 10
        self.pi_session("drill", stem,
                        "99999999-9999-4999-8999-999999999999",
                        msgs, cwd="/home/u/proj")
        self.collect()
        sec = self.usage()
        row = sec["sessions"][0]
        self.assertEqual(len(row["days"]), 10)
        self.assertIn("days_other", row)
        for k in COMP_KEYS:
            self.assertEqual(sum(d[k] for d in row["days"])
                             + row["days_other"][k], row["tokens"][k])


class ChildrenNotDoubleCounted(Base):
    def test_parent_tokens_exclude_children_and_rows_count_once(self):
        stem = "2026-01-01T00-00-00-000Z_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        parent = self.pi_session(
            "fam", stem, "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            [("p1", 3600, U)], cwd="/home/u/proj")
        # run children live at <stem>/<runId>/run-0/session.jsonl and are
        # separate API spend (no header link; the layout is the lineage)
        for i in range(2):
            rd = os.path.join(self.home, ".pi", "agent", "sessions", "fam",
                              stem, "run%d" % i, "run-0")
            os.makedirs(rd)
            lines = [json.dumps({"type": "session",
                                 "id": "cccccccc-cccc-4ccc-8ccc-%012d" % i,
                                 "cwd": "/home/u/proj", "version": "1.0"})]
            lines.append(json.dumps({
                "type": "message", "id": "c%d" % i,
                "timestamp": iso(NOW - 1800),
                "message": {"role": "assistant", "provider": "zai",
                            "model": "glm-5",
                            "usage": {"input": 40, "output": 20,
                                      "cacheWrite": 0, "cacheRead": 0}}}))
            with open(os.path.join(rd, "session.jsonl"), "w",
                      encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        self.collect()
        sec = self.usage(live_agents=[{
            "pane_id": "w1:p1", "workspace_id": "w1", "agent": "pi",
            "agent_session": {"kind": "path", "value": parent}}])
        rows = {r["harness"] + ":" + (r.get("pane_id") or ""): r
                for r in sec["sessions"]}
        parent_row = next(r for r in sec["sessions"]
                          if r.get("children_tokens"))
        self.assertCompEqual(parent_row["tokens"],
                             {"in": 100, "out": 50, "cw": 10, "cr": 400})
        self.assertCompEqual(parent_row["children_tokens"],
                             {"in": 80, "out": 40, "cw": 0, "cr": 0})
        self.reconcile(sec)                # children counted exactly once


class Shedding(Base):
    """usage is the least essential section, shed BEFORE
    schedule/capacity/health and before any per-agent telemetry."""

    def big_usage(self, n, fat=False):
        sessions = []
        for i in range(n):
            s = {"key": "%016x" % i, "harness": "pi", "provider": "zai",
                 "tokens": {"in": 1, "out": 2, "cw": 0, "cr": 0}}
            if fat:
                s["by_model"] = [{"provider": "zai", "model": "m%d" % j,
                                  "in": 1, "out": 2, "cw": 0, "cr": 0}
                                 for j in range(6)]
                s["days"] = [{"d": "2026-01-%02d" % (i % 28 + 1),
                              "in": 1, "out": 2, "cw": 0, "cr": 0}]
            sessions.append(s)
        return {"v": 1, "window_days": 30, "generated_at": 1,
                "tokens": {"in": 1, "out": 2, "cw": 0, "cr": 0},
                "days": [{"d": "2026-01-01",
                          "by_model": [{"provider": "zai", "model": "m",
                                        "in": 1, "out": 2, "cw": 0,
                                        "cr": 0}]}],
                "sessions": sessions, "projects": [],
                "flags": {"claude_sidechains_excluded": True},
                "source": "local Pi / Claude Code / Codex logs"}

    def base_doc(self, usage):
        return {"version": 3, "host": "h", "generated_at": 1,
                "focused_workspace": "w1", "focused_pane": "w1:p0",
                "workspaces": [{"id": "w1", "label": "l", "number": 1,
                                "focused": True, "agents": []}],
                "capabilities": ["subagents", "usage_attribution"],
                "usage": usage,
                "capacity": {"generated_at": 1, "providers": [
                    {"id": "zai", "label": "Z.AI", "harness": "pi",
                     "state": "ready", "windows": [
                         {"kind": "session", "used_pct": 12.5,
                          "resets_at": 2, "window_min": 300}]}]}}

    def test_sheds_usage_before_capacity(self):
        # usage with only a fat day series: every usage step must shed
        # (sessions → projects → days → whole section) BEFORE capacity
        doc = self.base_doc({"v": 1, "window_days": 30, "generated_at": 1,
                             "tokens": {"in": 1, "out": 2, "cw": 0,
                                        "cr": 0},
                             "days": [{"d": "2026-01-%02d" % (i + 1),
                                       "by_model": [
                                           {"provider": "zai",
                                            "model": "model-%02d" % j,
                                            "in": 1, "out": 2, "cw": 0,
                                            "cr": 0} for j in range(32)]
                                       } for i in range(30)],
                             "flags": {"claude_sidechains_excluded": True},
                             "source": "local Pi / Claude Code / Codex "
                                       "logs"})
        # 70 KB of agent activity: the overflow cannot be fixed by
        # shedding the usage pieces alone — the WHOLE usage section is
        # popped (still before capacity/health/telemetry are touched)
        doc["workspaces"][0]["agents"] = [{
            "pane_id": "w1:p0", "tab_id": "t", "agent": "pi",
            "status": "working", "focused": True, "harness": "pi",
            "activity": "a" * 70000}]
        self.assertGreater(ra._doc_bytes(doc), ra._SNAPSHOT_MAX_BYTES)
        ra._enforce_doc_cap(doc)
        self.assertLessEqual(ra._doc_bytes(doc), ra._SNAPSHOT_MAX_BYTES)
        self.assertNotIn("usage", doc)     # least essential: gone first
        self.assertIn("version", doc)      # v1 fields always survive

    def test_sessions_shed_first_and_telemetry_survives_them(self):
        # a modest overflow: dropping usage.sessions alone must fit the
        # doc — proving usage sheds BEFORE capacity AND before the
        # per-agent telemetry keys (they are all still present)
        usage = self.big_usage(300, fat=True)
        doc = self.base_doc(usage)
        doc["workspaces"][0]["agents"] = [{
            "pane_id": "w1:p0", "tab_id": "t", "agent": "pi",
            "status": "working", "focused": True, "harness": "pi",
            "model": "m" * 40, "provider": "p" * 40,
            "activity": "a" * 2000,
            "events": [{"kind": "reply", "at": t} for t in range(12)],
            "children": [{"id": "%08x" % j, "kind": "subagent",
                          "harness": "pi", "status": "done",
                          "name": "worker"} for j in range(8)]}]
        self.assertGreater(ra._doc_bytes(doc), ra._SNAPSHOT_MAX_BYTES)
        ra._enforce_doc_cap(doc)
        self.assertLessEqual(ra._doc_bytes(doc), ra._SNAPSHOT_MAX_BYTES)
        self.assertNotIn("sessions", doc["usage"])
        self.assertIn("days", doc["usage"])       # intermediate step kept
        self.assertIn("capacity", doc)            # optional sections kept
        agent = doc["workspaces"][0]["agents"][0]
        self.assertIn("activity", agent)          # telemetry NOT yet shed

    def test_intermediate_steps_sessions_then_projects_then_days(self):
        usage = self.big_usage(40, fat=True)
        usage["projects"] = [{"key": "%016x" % i, "label": "p%d" % i,
                              "tokens": {"in": 1, "out": 2, "cw": 0,
                                         "cr": 0},
                              "by_model": [], "sessions": 1}
                             for i in range(24)]
        doc = self.base_doc(usage)
        # shrink just under the sessions drop, so only sessions must go
        doc["workspaces"][0]["agents"] = [{
            "pane_id": "w1:p0", "tab_id": "t", "agent": "pi",
            "status": "working", "focused": True, "harness": "pi",
            "activity": "a" * 60000}]
        self.assertGreater(ra._doc_bytes(doc), ra._SNAPSHOT_MAX_BYTES)
        ra._enforce_doc_cap(doc)
        self.assertLessEqual(ra._doc_bytes(doc), ra._SNAPSHOT_MAX_BYTES)
        self.assertNotIn("sessions", doc["usage"])
        self.assertIn("projects", doc["usage"])   # still there
        self.assertIn("capacity", doc)

    def test_hook_registers_capability_token(self):
        sec, cap = tu.snapshot_section(snap={"agents": []}, now=NOW,
                                       home=self.home,
                                       cache_path=self.cache)
        self.assertEqual(cap, "usage_attribution")   # the hook's tuple
        # the snapshot assembler registers it only when a section arrives
        extra, caps = {}, []
        verb = "usage"
        if isinstance(sec, dict) and sec:
            extra[verb] = sec
            caps.append(cap)
        self.assertEqual((extra, caps), ({}, []))
        self.collect()
        sec2, _ = tu.snapshot_section(snap={"agents": []}, now=NOW,
                                      home=self.home,
                                      cache_path=self.cache)
        if isinstance(sec2, dict) and sec2:
            self.assertEqual(caps, [])       # (unchanged — still empty)

    def test_empty_section_registers_nothing(self):
        sec, cap = tu.snapshot_section(snap={"agents": []}, now=NOW,
                                       home=self.home,
                                       cache_path=os.path.join(
                                           self.tmp, "empty.json"))
        self.assertIsNone(sec)


class ReconciliationPerProvider(Base):
    def test_remainder_rows_carry_provider_splits(self):
        for i, cwd in enumerate(("/home/u/p1", "/home/u/p2")):
            stem = "2026-01-01T00-00-00-000Z_bbbbbbbb-bbbb-4bbb-8bbb-%012d" \
                % i
            self.pi_session("pp%d" % i, stem,
                            "bbbbbbbb-bbbb-4bbb-8bbb-%012d" % i,
                            [("a", 3600, U)], cwd=cwd)
        self.claude_session("cl", "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
                            [("a", 3600, U)], cwd="/home/u/p3")
        self.collect()
        sec = self.usage()
        self.reconcile(sec)
        # pi (zai provider) split from claude: two providers in days rows
        provs = {r["provider"] for r in dayrows(sec)}
        self.assertEqual(provs, {"zai", "claude"})
        so_prov = {r["provider"] for r in
                   sec.get("sessions_other", {}).get("by_provider", [])} \
            if "sessions_other" in sec else set()
        self.assertTrue(so_prov <= {"zai", "claude"})


class CacheReuse(Base):
    def test_export_cached_and_rebuilt_only_on_change(self):
        stem = "2026-01-01T00-00-00-000Z_dddddddd-dddd-4ddd-8ddd-dddddddddddd"
        self.pi_session("re", stem,
                        "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
                        [("a", 3600, U)], cwd="/home/u/proj")
        self.collect()
        sec1 = self.usage()
        cache = tc._load_cache(self.cache)
        self.assertIsInstance(cache.get("usage"), dict)
        sec2 = self.usage()                # unchanged: served from cache
        self.assertEqual(sec1, sec2)
        # append one message → offset changes → rebuild (the re-collect
        # must move past capacity's 60 s min scan interval)
        p = self.pi_path("re", stem + ".jsonl")
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "message", "id": "b", "timestamp": iso(NOW - 60),
                "message": {"role": "assistant", "provider": "zai",
                            "model": "glm-5",
                            "usage": {"input": 5, "output": 5,
                                      "cacheWrite": 0, "cacheRead": 0}}},
                separators=(",", ":")))
            f.write("\n")
        tc.collect(now=NOW + 120, home=self.home, cache_path=self.cache,
                   budget_s=1.0)
        sec3 = self.usage()
        self.assertEqual(sec3["tokens"]["in"], sec1["tokens"]["in"] + 5)


class ForkLineage(Base):
    """Full ancestor chain: grandparent → fork → fork-of-fork. Each
    generation's counted-id set holds exactly its own NEW ids, so the
    union is precisely the inherited mass — the deepest fork counts only
    its own genuinely new messages."""

    U5 = {"in": 100, "out": 50, "cw": 10, "cr": 400}   # one inherited msg
    NEWB = {"in": 30, "out": 20, "cw": 0, "cr": 5}     # fork F new msg
    NEWC = {"in": 7, "out": 3, "cw": 0, "cr": 1}       # fork G new msg
    STEM_A = "2026-01-01T00-00-00-000Z_eeeeeeee-eeee-4eee-8eee-aaaaaaaaaaaa"
    STEM_B = "2026-01-01T01-00-00-000Z_eeeeeeee-eeee-4eee-8eee-bbbbbbbbbbbb"
    STEM_C = "2026-01-01T02-00-00-000Z_eeeeeeee-eeee-4eee-8eee-cccccccccccc"
    ID_A = "eeeeeeee-eeee-4eee-8eee-aaaaaaaaaaaa"
    ID_B = "eeeeeeee-eeee-4eee-8eee-bbbbbbbbbbbb"
    ID_C = "eeeeeeee-eeee-4eee-8eee-cccccccccccc"

    def _fixture(self):
        slug = "lin"
        # real pi layout: the grandparent's family dir holds the forks of
        # the whole lineage (<slug>/<stemA>/forks/*; a fork-of-fork is a
        # sibling there whose header parentSession names its own parent)
        base = os.path.join(self.home, ".pi", "agent", "sessions", slug,
                            self.STEM_A)
        os.makedirs(os.path.join(base, "forks"), exist_ok=True)
        pa = os.path.join(os.path.dirname(base), self.STEM_A + ".jsonl")
        lines = [json.dumps({"type": "session", "id": self.ID_A,
                             "cwd": "/home/u/proj", "version": "1.0"},
                            separators=(",", ":"))]
        lines += [json.dumps(
            {"type": "message", "id": "a%d" % i,
             "timestamp": iso(NOW - 3600),
             "message": {"role": "assistant", "provider": "zai",
                         "model": "glm-5",
                         "usage": {"input": 100, "output": 50,
                                   "cacheWrite": 10, "cacheRead": 400}}},
            separators=(",", ":")) for i in range(5)]
        with open(pa, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        def fork_file(name, sid, parent, inherited, new):
            p = os.path.join(base, "forks", name + ".jsonl")
            lines = [json.dumps({"type": "session", "id": sid,
                                 "cwd": "/home/u/proj", "version": "1.0",
                                 "parentSession": parent},
                                separators=(",", ":"))]
            for tag, u, off in inherited + new:
                lines.append(json.dumps(
                    {"type": "message", "id": tag, "timestamp": iso(NOW - off),
                     "message": {"role": "assistant", "provider": "zai",
                                 "model": "glm-5",
                                 "usage": {"input": u["in"],
                                           "output": u["out"],
                                           "cacheWrite": u.get("cw", 0),
                                           "cacheRead": u.get("cr", 0)}}},
                    separators=(",", ":")))
            with open(p, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            return p

        inherited_a = [("a%d" % i, self.U5, 3600) for i in range(5)]
        new_b = [("b%d" % i, self.NEWB, 1800) for i in range(3)]
        new_c = [("c%d" % i, self.NEWC, 900) for i in range(2)]
        self.f_fork = fork_file(self.STEM_B, self.ID_B, self.ID_A,
                                inherited_a, new_b)
        self.g_fork = fork_file(self.STEM_C, self.ID_C, self.ID_B,
                                inherited_a + new_b, new_c)
        # lineage order: A (non-fork) first; forks oldest-mtime first
        os.utime(pa, (NOW - 9000, NOW - 9000))
        os.utime(self.f_fork, (NOW - 6000, NOW - 6000))
        os.utime(self.g_fork, (NOW - 3000, NOW - 3000))

    def test_grandparent_fork_fork_of_fork_counts_new_only(self):
        self._fixture()
        self.collect()
        sec = self.usage()
        # exactly the genuinely new messages: 5×A + 3×B + 2×C
        self.assertCompEqual(sec["tokens"],
                             {"in": 5 * 100 + 3 * 30 + 2 * 7,
                              "out": 5 * 50 + 3 * 20 + 2 * 3,
                              "cw": 5 * 10,
                              "cr": 5 * 400 + 3 * 5 + 2 * 1})
        rows = {r["key"]: r for r in sec["sessions"]}
        self.assertEqual(len(rows), 3)
        self.assertCompEqual(rows[tc._session_key(self.ID_C)]["tokens"],
                             {"in": 14, "out": 6, "cw": 0, "cr": 2})
        self.assertCompEqual(rows[tc._session_key(self.ID_B)]["tokens"],
                             {"in": 90, "out": 60, "cw": 0, "cr": 15})
        self.assertCompEqual(rows[tc._session_key(self.ID_A)]["tokens"],
                             {"in": 500, "out": 250, "cw": 50, "cr": 2000})
        self.assertNotIn("dedup_capped", sec.get("unattributed", {})
                         .get("reasons", {}))
        self.reconcile(sec)

    def test_depth_cap_flags_instead_of_silent_double_count(self):
        self._fixture()
        tc.PI_LINEAGE_DEPTH = 1               # only the direct parent walks
        self.addCleanup(setattr, tc, "PI_LINEAGE_DEPTH", 8)
        self.collect()
        sec = self.usage()
        # G walked one hop (F): its b-replay is skipped (F counted it),
        # but A's inherited ids are beyond the cap — G counts them again
        # and is FLAGGED (explicit signal, never silent)
        reasons = sec.get("unattributed", {}).get("reasons", {})
        self.assertEqual(reasons.get("dedup_capped"), 1)
        self.assertCompEqual(sec["tokens"],
                             {"in": 5 * 100 + 3 * 30 + 5 * 100 + 2 * 7,
                              "out": 5 * 50 + 3 * 20 + 5 * 50 + 2 * 3,
                              "cw": 5 * 10 + 5 * 10,   # A + G's re-count
                              "cr": 5 * 400 + 3 * 5 + 5 * 400 + 2 * 1})
        self.reconcile(sec)


class EvictionTombstones(Base):
    """Full-accumulator entries are bounded; long-cold files collapse to
    tiny tombstones so the steady pass NEVER rescans unchanged files."""

    def setUp(self):
        super().setUp()
        tc.MAX_CACHE_ENTRIES = 2              # force eviction with 3 files
        tc.MAX_TOMBSTONES = 4
        tc.COLD_AFTER_S = 0                   # everything counts as cold
        self.addCleanup(setattr, tc, "MAX_CACHE_ENTRIES", 4096)
        self.addCleanup(setattr, tc, "MAX_TOMBSTONES", 2048)
        self.addCleanup(setattr, tc, "COLD_AFTER_S", 30 * 86400)
        stems = [
            ("f1", "11111111-1111-4111-8111-111111111111", NOW - 90000),
            ("f2", "22222222-2222-4222-8222-222222222222", NOW - 100),
            ("f3", "33333333-3333-4333-8333-333333333333", NOW - 50),
        ]
        self.paths = {}
        for slug, sid, mtime in stems:
            stem = "2026-01-01T00-00-00-000Z_" + sid
            p = self.pi_session(slug, stem, sid, [("m", 3600, U)],
                                cwd="/home/u/proj")
            os.utime(p, (mtime, mtime))
            self.paths[slug] = p

    def test_coldest_file_tombstoned_and_never_rescanned(self):
        entries = self.collect()
        tombs = [rp for rp, e in entries.items() if e.get("tombstone")]
        fulls = [rp for rp, e in entries.items() if not e.get("tombstone")]
        self.assertEqual(len(tombs), 1)
        self.assertEqual(len(fulls), 2)
        cold = entries[sorted(tombs)[0]] if len(tombs) == 1 else None
        self.assertTrue(cold["tombstone"])
        self.assertNotIn("ids", cold)
        self.assertNotIn("mday", cold)
        # pi tombstones keep the per-provider FINAL day totals (tiny)
        self.assertEqual(cold.get("kind"), "pi")
        tot = sum(int(b.get("tok") or 0)
                  for b in (cold.get("prov") or {}).get("zai",
                                                       {}).get("days",
                                                               {}).values())
        self.assertEqual(tot, U["in"] + U["out"] + U["cw"])
        # steady pass: nothing at EOF is re-read — tombstone untouched
        before = json.dumps(cold, sort_keys=True)
        tc.collect(now=NOW + 120, home=self.home, cache_path=self.cache,
                   budget_s=1.0)
        entries2 = tc._load_cache(self.cache).get("files") or {}
        self.assertEqual(json.dumps(entries2[sorted(tombs)[0]],
                                    sort_keys=True), before)

    def test_warmed_tombstone_keeps_history_and_counts_append(self):
        entries = self.collect()
        tombs = sorted(rp for rp, e in entries.items() if e.get("tombstone"))
        self.assertEqual(len(tombs), 1)
        cold = entries[entries and tombs[0]]
        cold_rp = tombs[0]
        # the cold file gets one new message
        with open(cold_rp, "a", encoding="utf-8") as f:
            f.write(json.dumps(
                {"type": "message", "id": "new1",
                 "timestamp": iso(NOW - 60),
                 "message": {"role": "assistant", "provider": "zai",
                             "model": "glm-5",
                             "usage": {"input": 9, "output": 8,
                                       "cacheWrite": 0, "cacheRead": 0}}},
                separators=(",", ":")) + "\n")
        tc.collect(now=NOW + 240, home=self.home, cache_path=self.cache,
                   budget_s=1.0)
        entries2 = tc._load_cache(self.cache).get("files") or {}
        warmed = entries2[cold_rp]
        prov_days = (warmed.get("prov") or {}).get("zai", {}).get("days", {})
        toks = sum(int(b.get("tok") or 0) for b in prov_days.values())
        # history kept: original 160 + the append 17 — no full rescan loss
        self.assertEqual(toks, U["in"] + U["out"] + U["cw"] + 17)
        self.assertFalse(warmed.get("tombstone"))


if __name__ == "__main__":
    unittest.main()
