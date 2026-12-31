"""v0.3.1 per-session cwd: the ONE directory fact
on the wire, plus everything that must STAY out.

Contract points under test (LINK-CONTRACT-0.2.md §0/§4):
- per agent: optional `cwd` + `cwd_source` ("session" | "pane"), always
  together or both absent; only for sessions already in the snapshot;
- source precedence: the agent transcript's own recorded cwd ("session";
  telemetry already reads that file under the usual safety gate) beats the
  Herdr-reported pane cwd ("pane"); foreground_cwd is never used;
- sanitisation (wire_cwd): absolute only, no control chars / NUL / newline,
  lexical normpath only (no stat, no symlink follow, no env expansion),
  UTF-8 <= 512 bytes else OMITTED (never truncated), surrogate-free;
- capability token `session_cwd` present iff at least one session carries a
  cwd (present-but-empty registers nothing, §4);
- the 64 KB cap sheds cwd after the optional sections and BEFORE telemetry
  keys and titles (§11 titles last);
- everything else stays banned: terminal titles, agent_session, secret-shaped
  values, transcript content, child cwd, panes/workspaces without agents.
"""
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(REPO, "bin", "remote-agents")
TELE = os.path.join(REPO, "bin", "tendril_telemetry.py")

NOW = 1760000000


def _load(name, path):
    loader = SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


tt = _load("tendril_telemetry_cwd_test", TELE)
ra = _load("remote_agents_cwd_test", CLI)


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + ".000Z"


def dumps(obj):
    return json.dumps(obj, separators=(",", ":"))


# ---------- 1. wire_cwd sanitiser (rule d + e) ----------
class WireCwdRule(unittest.TestCase):

    def test_accepts_absolute_and_only_cosmetic_rewrites(self):
        self.assertEqual(tt.wire_cwd("/home/u/proj"), "/home/u/proj")
        self.assertEqual(tt.wire_cwd("/home/u/proj/"), "/home/u/proj")
        self.assertEqual(tt.wire_cwd("/a//b//c"), "/a/b/c")   # slash collapse
        self.assertEqual(tt.wire_cwd("/"), "/")
        self.assertEqual(tt.wire_cwd("/..."), "/...")   # a real dirname

    def test_dot_components_rejected_not_rewritten(self):
        # os.path.normpath collapsing /a/../b -> /b can name a DIFFERENT
        # directory than the harness recorded (symlinks): reject instead.
        for bad in ("/a/./b", "/a/../b", "/a/b/..", "/.", "/..",
                    "/x/../y", "/home/u/./proj"):
            self.assertIsNone(tt.wire_cwd(bad), repr(bad))

    def test_unicode_preserved(self):
        self.assertEqual(tt.wire_cwd("/home/u/Projets/café-✓/"),
                         "/home/u/Projets/café-✓")
        self.assertEqual(tt.wire_cwd("/home/项目/テスト"), "/home/项目/テスト")
        self.assertEqual(tt.wire_cwd("/home/my dir"), "/home/my dir")
        # combining marks pass through UNRECOMBINED (no NFC: recomposing
        # would not match what the harness recorded byte-for-byte)
        self.assertEqual(tt.wire_cwd("/home/u/cafe\u0301"),
                         "/home/u/cafe\u0301")

    def test_relative_empty_and_non_string_rejected(self):
        for bad in ("rel/path", "", None, 42, "./x", "~/x", "x"):
            self.assertIsNone(tt.wire_cwd(bad), repr(bad))

    def test_ascii_controls_rejected(self):
        for bad in ("/nl\nline", "/nul\x00p", "/ctl\x07bell", "/cr\rx",
                    "/del\x7fx", "/esc\x1bx"):
            self.assertIsNone(tt.wire_cwd(bad), repr(bad))

    def test_display_spoofing_categories_rejected(self):
        # every rejected unicodedata category, one representative each
        rejected = {
            "Cc (C1 NEL)":      "/home/u/a\u0085b",
            "Cc (C1 CSI)":      "/home/u/a\u009bb",
            "Cf (RTL override)": "/home/u/a\u202egnp.exe",   # the spoof
            "Cf (LRI isolate)":  "/home/u/a\u2066b",
            "Cf (zero-width)":   "/home/u/a\u200bb",
            "Cf (BOM)":          "/home/u/a\ufeffb",
            "Zl (line sep)":     "/home/u/a\u2028b",
            "Zp (para sep)":     "/home/u/a\u2029b",
            "Co (private use)":  "/home/u/a\ue000b",
            "Cs (surrogate)":    "/home/u/a\ud800b",
            "Cn (unassigned)":   "/home/u/a\u0378b",
        }
        for label, bad in rejected.items():
            self.assertIsNone(tt.wire_cwd(bad), label)

    def test_surrogate_escape_rejected(self):     # non-UTF-8 via \udXXX
        self.assertIsNone(tt.wire_cwd("/home/u/\udcffx"))

    def test_overlong_omitted_never_truncated(self):
        ok = "/" + "a" * 511                      # exactly 512 bytes
        self.assertEqual(tt.wire_cwd(ok), ok)
        self.assertIsNone(tt.wire_cwd("/" + "a" * 512))   # 513 bytes
        # a path that only overshoots AFTER collapsing is omitted too
        self.assertIsNone(tt.wire_cwd("//" + "a" * 300 + "//" + "b" * 300))


# ---------- 2. transcript extraction (session source) ----------
class TranscriptCwd(unittest.TestCase):
    """cwd mined from the transcript telemetry already reads."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tendril-cwd-home-")
        self.cache = os.path.join(self.home, ".cache", "telemetry-v2.json")
        self.addCleanup(shutil.rmtree, self.home, True)

    def write_jsonl(self, path, lines, binary=False):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if binary:
            with open(path, "wb") as f:
                for x in lines:
                    f.write(x + b"\n")
        else:
            with open(path, "w") as f:
                f.write("".join(dumps(x) + "\n" for x in lines))
        return path

    def pi_agent(self, path):
        return {"agent": "pi", "agent_status": "working",
                "agent_session": {"agent": "pi", "kind": "path",
                                  "source": "herdr:pi", "value": path}}

    def run_tele(self, agents, now=NOW):
        return tt.for_agents(agents, home=self.home,
                             cache_path=self.cache, now=now)

    def test_pi_header_cwd_is_the_session_source(self):
        p = self.write_jsonl(os.path.join(
            self.home, ".pi", "agent", "sessions", "proj", "p.jsonl"), [
            {"type": "session", "version": 9, "id": "s1",
             "timestamp": iso(NOW - 60), "cwd": "/home/u/Projets/café-✓"},
            {"type": "message",
             "message": {"role": "user", "timestamp": iso(NOW - 60),
                         "content": [{"type": "text", "text": "hi"}]}},
        ])
        res = self.run_tele([self.pi_agent(p)])[0]
        self.assertEqual(res["cwd"], "/home/u/Projets/café-✓")

    def test_pi_header_without_cwd_emits_nothing(self):
        p = self.write_jsonl(os.path.join(
            self.home, ".pi", "agent", "sessions", "proj", "p2.jsonl"), [
            {"type": "session", "version": 9, "id": "s2",
             "timestamp": iso(NOW - 60)},
            {"type": "message",
             "message": {"role": "user", "timestamp": iso(NOW - 60),
                         "content": [{"type": "text", "text": "hi"}]}},
        ])
        res = self.run_tele([self.pi_agent(p)])[0]
        self.assertNotIn("cwd", res)

    def test_pi_header_hostile_cwd_is_dropped(self):
        for hostile in ("/x\ny", "relative", "/a\x00b", "/\udcffbad",
                        "/" + "a" * 600):
            p = self.write_jsonl(os.path.join(
                self.home, ".pi", "agent", "sessions", "proj",
                "ph%d.jsonl" % abs(hash(hostile))), [
                {"type": "session", "version": 9, "id": "s3",
                 "timestamp": iso(NOW - 60), "cwd": hostile},
                {"type": "message",
                 "message": {"role": "user", "timestamp": iso(NOW - 60),
                             "content": [{"type": "text", "text": "hi"}]}},
            ])
            res = self.run_tele([self.pi_agent(p)])[0]
            self.assertNotIn("cwd", res, repr(hostile))

    def test_pi_header_invalid_utf8_yields_nothing(self):
        p = self.write_jsonl(os.path.join(
            self.home, ".pi", "agent", "sessions", "proj", "pu.jsonl"),
            [b'{"type":"session","id":"s4","timestamp":"2026-11-07T00:00:00.000Z",'
             b'"cwd":"/bad/\xff\xfeutf"}',
             dumps({"type": "message",
                    "message": {"role": "user", "timestamp": iso(NOW - 60),
                                "content": [{"type": "text", "text": "hi"}]}})
             .encode()], binary=True)
        res = self.run_tele([self.pi_agent(p)])[0]
        self.assertNotIn("cwd", res)

    def test_claude_first_recorded_cwd_wins(self):
        d = os.path.join(self.home, ".claude", "projects", "-home-u-proj")
        p = self.write_jsonl(os.path.join(d, "11111111-2222-4333-8444-"
                                             "555555555555.jsonl"), [
            {"parentUuid": None, "type": "user", "timestamp": iso(NOW - 90),
             "cwd": "/home/u/claude-project",
             "message": {"role": "user", "content": "go"}},
            {"parentUuid": "x", "type": "user", "timestamp": iso(NOW - 80),
             "cwd": "/home/u/changed-later",
             "message": {"role": "user", "content": "more"}},
        ])
        res = self.run_tele([{"agent": "claude", "agent_status": "working",
                              "agent_session": {
                                  "agent": "claude", "kind": "id",
                                  "source": "herdr:claude",
                                  "value": "11111111-2222-4333-8444-"
                                           "555555555555"}}])[0]
        self.assertEqual(res["cwd"], "/home/u/claude-project")

    def test_cwd_survives_a_warm_cache(self):
        p = self.write_jsonl(os.path.join(
            self.home, ".pi", "agent", "sessions", "proj", "w.jsonl"), [
            {"type": "session", "version": 9, "id": "s5",
             "timestamp": iso(NOW - 60), "cwd": "/home/u/warm"},
            {"type": "message",
             "message": {"role": "user", "timestamp": iso(NOW - 60),
                         "content": [{"type": "text", "text": "hi"}]}},
        ])
        ag = self.pi_agent(p)
        self.run_tele([ag])
        res = self.run_tele([ag], now=NOW + 30)[0]
        self.assertEqual(res["cwd"], "/home/u/warm")


# ---------- 2b. pre-upgrade caches (persisted, offset past the header) -----
class PreUpgradeCache(TranscriptCwd):
    """The cache persists on disk across process runs (CACHE_FILE). Entries
    written by the DEPLOYED pre-cwd code lack the `cwd` key and their scan
    offset is already past the pi header / first claude lines — a plain
    scan would never populate cwd. The bounded one-time head read must
    recover it without moving the offset or touching accumulators."""

    def pi_transcript(self):
        p = self.write_jsonl(os.path.join(
            self.home, ".pi", "agent", "sessions", "proj", "old.jsonl"), [
            {"type": "session", "version": 9, "id": "s-old",
             "timestamp": iso(NOW - 120), "cwd": "/home/u/old-project"},
            {"type": "message",
             "message": {"role": "user", "timestamp": iso(NOW - 120),
                         "content": [{"type": "text", "text": "hi"}]}},
            {"type": "message",
             "message": {"role": "assistant", "timestamp": iso(NOW - 60),
                         "content": [{"type": "text", "text": "ho"}],
                         "usage": {"output": 5, "input": 1,
                                   "cacheRead": 0, "cacheWrite": 0,
                                   "cost": {"total": 0.01}}}},
        ])
        return p

    def old_entry(self, path):
        st = os.stat(path)
        return {"size": st.st_size, "mtime": st.st_mtime,
                "offset": st.st_size,        # scan already past the header
                "trail": "PR", "open_calls": {}, "output_tokens": 5}

    def seed(self, path, entry):
        os.makedirs(os.path.dirname(self.cache), exist_ok=True)
        with open(self.cache, "w") as f:
            json.dump({os.path.realpath(path): entry}, f)

    def test_old_cache_entry_backfills_cwd_without_disturbing_state(self):
        p = self.pi_transcript()
        self.seed(p, self.old_entry(p))
        res = self.run_tele([self.pi_agent(p)])[0]
        self.assertEqual(res["cwd"], "/home/u/old-project")
        # accumulators untouched: the backfill never runs the line handlers
        self.assertEqual(res["trail"], "PR")
        self.assertEqual(res["output_tokens"], 5)
        with open(self.cache) as f:
            e = json.load(f)[os.path.realpath(p)]
        self.assertEqual(e["offset"], os.stat(p).st_size)  # not reset
        self.assertEqual(e["cwd"], "/home/u/old-project")

    def test_old_claude_entry_mines_first_lines(self):
        d = os.path.join(self.home, ".claude", "projects", "-home-u-old")
        p = self.write_jsonl(os.path.join(
            d, "11111111-2222-4333-8444-555555555555.jsonl"), [
            {"type": "queue-operation", "operation": "enqueue",
             "timestamp": iso(NOW - 130)},                   # no cwd
            {"parentUuid": None, "type": "user",
             "timestamp": iso(NOW - 120), "cwd": "/home/u/old-claude",
             "message": {"role": "user", "content": "go"}},
        ])
        self.seed(p, self.old_entry(p))
        res = self.run_tele([{"agent": "claude", "agent_status": "working",
                              "agent_session": {"agent": "claude",
                                                "kind": "id",
                                                "source": "herdr:claude",
                                                "value": "11111111-2222-"
                                                         "4333-8444-"
                                                         "555555555555"}}])[0]
        self.assertEqual(res["cwd"], "/home/u/old-claude")

    def headerless_transcript(self):
        # cwd NOT on line 1: cap/caching behaviour must be provable
        return self.write_jsonl(os.path.join(
            self.home, ".pi", "agent", "sessions", "proj", "late.jsonl"), [
            {"type": "message",
             "message": {"role": "user", "timestamp": iso(NOW - 10),
                         "content": [{"type": "text", "text": "a"}]}},
            {"type": "session", "version": 9, "id": "s-late",
             "timestamp": iso(NOW - 9), "cwd": "/home/u/late"},
        ])

    def test_backfill_is_one_time_even_when_nothing_found(self):
        p = self.headerless_transcript()
        self.seed(p, self.old_entry(p))
        with mock.patch.object(tt, "_CWD_BACKFILL_LINES", 1), \
                mock.patch.object(tt, "_backfill_cwd",
                                  wraps=tt._backfill_cwd) as spy:
            res = self.run_tele([self.pi_agent(p)])[0]
            self.assertNotIn("cwd", res)     # cwd is on line 2, cap is 1
            self.assertEqual(spy.call_count, 1)
            res2 = self.run_tele([self.pi_agent(p)], now=NOW + 30)[0]
            self.assertNotIn("cwd", res2)
            self.assertEqual(spy.call_count, 1)   # marker stored: no re-read

    def test_backfill_reads_only_the_head(self):
        p = self.headerless_transcript()
        with mock.patch.object(tt, "_CWD_BACKFILL_LINES", 1):
            self.assertIsNone(tt._backfill_cwd(p))   # cwd is on line 2
        self.assertEqual(tt._backfill_cwd(p), "/home/u/late")  # default cap
        self.assertIsNone(tt._backfill_cwd("/nonexistent/nope.jsonl"))

    def test_new_format_entries_never_backfill(self):
        p = self.pi_transcript()
        self.seed(p, dict(self.old_entry(p), cwd=None))   # new-format marker
        with mock.patch.object(tt, "_backfill_cwd") as spy:
            res = self.run_tele([self.pi_agent(p)])[0]
            spy.assert_not_called()
        self.assertNotIn("cwd", res)


# ---------- 3. snapshot end-to-end (sources, precedence, hostile) ----------
class SnapshotCwdBase(unittest.TestCase):

    def setUp(self):
        self.out = io.StringIO()
        self.err = io.StringIO()

    def doc_for(self, envelope, pi_path=None):
        """(doc, code) from _snapshot_doc with a faked herdr payload; when
        pi_path is given, telemetry reads it under a fake $HOME."""
        def fake_run(args, timeout=6):
            if args[1:] == ["api", "snapshot"]:
                return 0, json.dumps(envelope), ""
            return 0, "status: running\n", ""
        ctx = [mock.patch.object(ra, "HERDR", "herdr"),
               mock.patch.object(ra, "HOST_LABEL", "testhost"),
               mock.patch.object(ra, "run", fake_run),
               mock.patch.dict(sys.modules, {"tendril_capacity": None,
                                             "tendril_schedule": None,
                                             "tendril_health": None,
                                             "tendril_titles": None})]
        if pi_path is not None:
            ctx.append(mock.patch.object(ra.tendril_telemetry, "HOME",
                                         self.home))
            ctx.append(mock.patch.object(ra.tendril_telemetry, "CACHE_FILE",
                                         self.cache))
        for c in ctx:
            c.start()
        try:
            with mock.patch.object(ra.time, "time", return_value=float(NOW)):
                return ra._snapshot_doc()
        finally:
            for c in reversed(ctx):
                c.stop()


class SnapshotCwd(SnapshotCwdBase):

    def setUp(self):
        super().setUp()
        self.home = tempfile.mkdtemp(prefix="tendril-cwd-e2e-")
        self.cache = os.path.join(self.home, ".cache", "telemetry-v2.json")
        self.addCleanup(shutil.rmtree, self.home, True)

    @staticmethod
    def agent(pid, ws, cwd=None, harness="pi", session=None):
        a = {"pane_id": pid, "workspace_id": ws, "tab_id": ws + ":t1",
             "agent": harness, "agent_status": "idle", "focused": False}
        if cwd is not None:
            a["cwd"] = cwd
        if session is not None:
            a["agent_session"] = session
        return a

    def envelope(self, workspaces, panes, agents):
        return {"result": {"snapshot": {
            "workspaces": workspaces, "panes": panes, "agents": agents,
            "focused_pane_id": agents[0]["pane_id"] if agents else None,
            "focused_tab_id": agents[0]["tab_id"] if agents else None,
        }}}

    # (a) ONE workspace, panes with different cwds: each session carries
    # its OWN directory — never the workspace's single path.
    def test_one_workspace_panes_with_different_cwds(self):
        env = self.envelope(
            [{"workspace_id": "w1", "label": "mix", "number": 1,
              "focused": True, "active_tab_id": "w1:t1"}],
            [{"pane_id": "w1:p1", "tab_id": "w1:t1", "cwd": "/one/first",
              "foreground_cwd": "/one/first/foreground"},
             {"pane_id": "w1:p2", "tab_id": "w1:t2", "cwd": "/one/second"}],
            [self.agent("w1:p1", "w1", cwd="/one/first"),
             self.agent("w1:p2", "w1", cwd="/one/second"),
             # no cwd on the agent row: falls back to the hosting pane row
             self.agent("w1:p3", "w1")])
        env["result"]["snapshot"]["panes"].append(
            {"pane_id": "w1:p3", "tab_id": "w1:t3", "cwd": "/one/third"})
        doc, code = self.doc_for(env)
        self.assertEqual(code, 0)
        ags = doc["workspaces"][0]["agents"]
        self.assertEqual(ags[0]["cwd"], "/one/first")
        self.assertEqual(ags[0]["cwd_source"], "pane")
        self.assertEqual(ags[1]["cwd"], "/one/second")
        self.assertEqual(ags[1]["cwd_source"], "pane")
        self.assertEqual(ags[2]["cwd"], "/one/third")
        self.assertEqual(ags[2]["cwd_source"], "pane")
        # foreground_cwd is never the source
        self.assertNotIn("/one/first/foreground", json.dumps(doc))
        self.assertIn("session_cwd", doc["capabilities"])

    # (b) multiple workspaces: independent per-session values
    def test_multiple_workspaces(self):
        env = self.envelope(
            [{"workspace_id": "w1", "label": "a", "number": 1,
              "focused": True, "active_tab_id": "w1:t1"},
             {"workspace_id": "w2", "label": "b", "number": 2,
              "focused": False, "active_tab_id": "w2:t1"}],
            [],
            [self.agent("w1:p1", "w1", cwd="/ws/one"),
             self.agent("w2:p1", "w2", cwd="/ws/two")])
        doc, code = self.doc_for(env)
        self.assertEqual(code, 0)
        by_ws = {w["id"]: w["agents"] for w in doc["workspaces"]}
        self.assertEqual(by_ws["w1"][0]["cwd"], "/ws/one")
        self.assertEqual(by_ws["w2"][0]["cwd"], "/ws/two")

    # (c) missing/unknown cwd: the pair is omitted, the row is healthy
    def test_missing_cwd_omits_the_pair_and_the_token(self):
        env = self.envelope(
            [{"workspace_id": "w1", "label": "x", "number": 1,
              "focused": True, "active_tab_id": "w1:t1"}],
            [],
            [self.agent("w1:p1", "w1")])
        doc, code = self.doc_for(env)
        self.assertEqual(code, 0)
        a = doc["workspaces"][0]["agents"][0]
        self.assertNotIn("cwd", a)
        self.assertNotIn("cwd_source", a)
        self.assertNotIn("session_cwd", doc["capabilities"])
        self.assertIn("subagents", doc["capabilities"])

    # (d) hostile Herdr values: the pair is omitted, nothing else suffers
    def test_hostile_herdr_values_are_omitted(self):
        hostile = ["/new\nline", "/nul\x00p", "/ctl\x07bell", "relative/x",
                   "", "/" + "a" * 600, "/sur\udcffrogate"]
        agents = [self.agent("w1:p%d" % i, "w1", cwd=h)
                  for i, h in enumerate(hostile, 1)]
        env = self.envelope(
            [{"workspace_id": "w1", "label": "h", "number": 1,
              "focused": True, "active_tab_id": "w1:t1"}], [], agents)
        doc, code = self.doc_for(env)
        self.assertEqual(code, 0)
        for a in doc["workspaces"][0]["agents"]:
            self.assertNotIn("cwd", a)
            self.assertNotIn("cwd_source", a)
        self.assertNotIn("session_cwd", doc["capabilities"])
        # the rows themselves survive, projected as usual
        self.assertEqual(len(doc["workspaces"][0]["agents"]), len(hostile))

    # (e) unicode paths survive the whole pipeline (pane source)
    def test_unicode_path_preserved(self):
        env = self.envelope(
            [{"workspace_id": "w1", "label": "u", "number": 1,
              "focused": True, "active_tab_id": "w1:t1"}], [],
            [self.agent("w1:p1", "w1", cwd="/home/u/Projets/café-✓")])
        doc, _ = self.doc_for(env)
        self.assertEqual(doc["workspaces"][0]["agents"][0]["cwd"],
                         "/home/u/Projets/café-✓")

    # (h) precedence: transcript cwd ("session") beats the Herdr pane cwd,
    # with distinct values so a wrong fallback cannot pass.
    def test_transcript_cwd_beats_herdr_pane_cwd(self):
        pi_path = os.path.join(self.home, ".pi", "agent", "sessions",
                               "proj", "p.jsonl")
        os.makedirs(os.path.dirname(pi_path))
        with open(pi_path, "w") as f:
            f.write("".join(dumps(x) + "\n" for x in [
                {"type": "session", "version": 9, "id": "s1",
                 "timestamp": iso(NOW - 60), "cwd": "/home/u/pi-project"},
                {"type": "message",
                 "message": {"role": "user", "timestamp": iso(NOW - 60),
                             "content": [{"type": "text", "text": "hi"}]}},
            ]))
        env = self.envelope(
            [{"workspace_id": "w1", "label": "p", "number": 1,
              "focused": True, "active_tab_id": "w1:t1"}],
            [{"pane_id": "w1:p1", "tab_id": "w1:t1",
              "cwd": "/home/u/pane-project"}],
            [self.agent("w1:p1", "w1", cwd="/home/u/row-project",
                        session={"agent": "pi", "kind": "path",
                                 "source": "herdr:pi", "value": pi_path}),
             self.agent("w1:p2", "w1", cwd="/home/u/pane-project")])
        doc, code = self.doc_for(env, pi_path=pi_path)
        self.assertEqual(code, 0)
        ags = doc["workspaces"][0]["agents"]
        self.assertEqual(ags[0]["cwd"], "/home/u/pi-project")
        self.assertEqual(ags[0]["cwd_source"], "session")
        self.assertEqual(ags[1]["cwd"], "/home/u/pane-project")
        self.assertEqual(ags[1]["cwd_source"], "pane")

    # (g) the capability token: present iff at least one cwd survived
    def test_capability_token_follows_presence(self):
        env = self.envelope(
            [{"workspace_id": "w1", "label": "t", "number": 1,
              "focused": True, "active_tab_id": "w1:t1"}], [],
            [self.agent("w1:p1", "w1", cwd="/ok"),
             self.agent("w1:p2", "w1", cwd="/bad\npath")])
        doc, _ = self.doc_for(env)
        self.assertIn("session_cwd", doc["capabilities"])
        self.assertEqual(doc["capabilities"][:3], ["subagents", "etag",
                                                   "session_cwd"])


# ---------- 4. the 64 KB cap sheds cwd before telemetry keys / titles ----------
class CapShedding(unittest.TestCase):

    def doc_with(self, n_agents, cwd="/home/u/" + "p" * 300):
        agents = []
        for i in range(n_agents):
            agents.append({"pane_id": "w1:p%d" % i, "tab_id": "w1:t1",
                           "agent": "pi", "status": "working",
                           "focused": False, "harness": "pi",
                           "prompt_ready": False,
                           "cwd": cwd, "cwd_source": "pane",
                           "title": "T%d" % i, "title_source": "workspace",
                           "phase": "thinking", "trail": "PR",
                           "events": [{"kind": "prompt", "at": NOW}]})
        return {"version": 3, "host": "h", "generated_at": NOW,
                "focused_workspace": None, "focused_pane": None,
                "workspaces": [{"id": "w1", "label": "l", "number": 1,
                                "focused": True, "agents": agents}],
                "capabilities": ["subagents", "etag", "session_cwd"]}

    def test_shedding_order_cwd_then_telemetry_then_titles(self):
        doc = self.doc_with(4)
        ra._SNAPSHOT_MAX_BYTES = 1500
        try:
            ra._enforce_doc_cap(doc)
            a = doc["workspaces"][0]["agents"][0]
            # cwd went first; telemetry keys and titles still there
            self.assertNotIn("cwd", a)
            self.assertNotIn("cwd_source", a)
            self.assertIn("phase", a)
            self.assertIn("title", a)
        finally:
            ra._SNAPSHOT_MAX_BYTES = 64 * 1024

    def test_titles_still_shed_after_cwd(self):
        # one agent, cap just under the with-cwd size: the cwd pair sheds,
        # the row keeps its title (titles are the LAST thing to go, §11)
        doc = self.doc_with(1)
        with_cwd = ra._doc_bytes(doc)
        ra._SNAPSHOT_MAX_BYTES = with_cwd - 50
        try:
            ra._enforce_doc_cap(doc)
            a = doc["workspaces"][0]["agents"][0]
            self.assertNotIn("cwd", a)
            self.assertNotIn("cwd_source", a)
            self.assertIn("title", a)
            self.assertIn("phase", a)
            self.assertLessEqual(ra._doc_bytes(doc), with_cwd - 50)
            # with the only cwd gone, the stale token goes too (§4 presence)
            self.assertNotIn("session_cwd", doc["capabilities"])
        finally:
            ra._SNAPSHOT_MAX_BYTES = 64 * 1024

    def test_full_cap_with_many_long_paths(self):
        # (f) many sessions x ~340-byte paths push the doc over 64 KB; the
        # enforced document must fit the cap with cwd shedding, never
        # touching titles.
        doc = self.doc_with(130)
        self.assertGreater(ra._doc_bytes(doc), ra._SNAPSHOT_MAX_BYTES)
        ra._enforce_doc_cap(doc)
        self.assertLessEqual(ra._doc_bytes(doc), ra._SNAPSHOT_MAX_BYTES)
        a = doc["workspaces"][0]["agents"][0]
        self.assertNotIn("cwd", a)
        self.assertIn("title", a)
        self.assertIn("phase", a)
        # the token matches the surviving cwds: some cwd remain here (the
        # shed stops as soon as the doc fits), so the token stays honest
        self.assertEqual("session_cwd" in doc["capabilities"],
                         any("cwd" in x for x in
                             doc["workspaces"][0]["agents"]))


if __name__ == "__main__":
    unittest.main()
