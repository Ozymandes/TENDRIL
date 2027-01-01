"""Session titles (DESIGN-FINAL-POLISH §11): bin/tendril_titles.py +
the `remote-agents rename-session` / `titles backfill` verbs + the
snapshot's additive `title`/`title_source` wire fields.

Under test here:
- the deterministic deriver (levels 4-5) against the SHARED fixture
  bin/title-vectors.json — the same vectors the TypeScript extension
  (pi/tendril-session-title.ts) must pass (node parity test below);
- wire sanitization (<= 48, control chars stripped, never empty);
- the FULL precedence chain (manual > native > scheduler > instruction >
  summary > workspace > omit), including: a scheduler routing token
  (`tendril-<id8>`) never passing as a native title, a Herdr agent name's
  `-<hash>` suffix stripped, and the session_info native name read from a
  real JSONL transcript;
- STABILITY: once resolved at levels 3-5 a title is persisted and never
  recomputed (a changed transcript does not move it; only manual does);
- the PANE-REUSE guard: cache entries pin the session's own start — a
  reused pane (new transcript in the same pane id) never inherits;
- CLAUDE CODE panes (agent_session {kind:"id", value:<uuid>}): the
  transcript is located under ~/.claude/projects/<project>/<uuid>.jsonl and
  resolved through the same precedence — a native summary / custom-title
  entry wins (sanitized, latest-in-file), else the first meaningful user
  message derives (isMeta, isSidechain, command-wrapper and tool_result-only
  entries are skipped), else the salient-term summary, else the workspace
  fallback; backfill covers Claude transcripts too (cache-only);
- rename validation (bad pane, blind pane, long title, control chars,
  --clear) and the pending-native queue (TTL, pane filter, consumption);
- backfill: one-shot idempotence, --dry-run writes nothing, named and
  child sessions are skipped, existing JSONL is never appended to;
- snapshot wiring: annotate_document fills agents and children, respects
  the workspace fallback, and _enforce_doc_cap strips titles LAST.

HOME/state is a tempdir; every transcript is written by the tests. No real
herdr, no network, no LLM.
"""
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(REPO, "bin")
CLI = os.path.join(BIN, "remote-agents")
VECTORS = os.path.join(BIN, "title-vectors.json")
EXT = os.path.join(REPO, "pi", "tendril-session-title.ts")


def load_mod(name, path):
    loader = SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


tt = load_mod("tendril_titles_under_test", os.path.join(BIN, "tendril_titles.py"))
ra = load_mod("remote_agents_under_test", CLI)


def _pi_session(ts_epoch, instr, name=None, parent=None, session_id=None):
    """One minimal Pi transcript: header + (session_info?) + user message."""
    hdr_id = session_id or "01a1test00000000000000000000000aa"
    lines = [json.dumps({
        "type": "session", "version": 3, "id": hdr_id,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z",
                                   time.gmtime(ts_epoch)),
        "cwd": "/home/x", **({"parentSession": parent} if parent else {}),
    })]
    if name:
        lines.append(json.dumps({
            "type": "session_info", "id": "si1",
            "parentId": None,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z",
                                       time.gmtime(ts_epoch + 1)),
            "name": name,
        }))
    lines.append(json.dumps({
        "type": "message", "id": "m1", "parentId": None,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z",
                                   time.gmtime(ts_epoch + 2)),
        "message": {"role": "user", "content": [
            {"type": "text", "text": instr}]},
    }))
    return "\n".join(lines) + "\n"


def _cl_session(ts_epoch, instr):
    """One minimal Claude transcript: a type:user row."""
    return json.dumps({
        "type": "user", "timestamp": time.strftime(
            "%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts_epoch)),
        "message": {"role": "user", "content": instr},
    }) + "\n"


def _cl_ts(ts_epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts_epoch))


def _cl_user(ts_epoch, content, uuid="cu", meta=False, side=False):
    """One Claude Code user entry (string or block content)."""
    return {"parentUuid": None, "isSidechain": side, "type": "user",
            "message": {"role": "user", "content": content},
            "uuid": uuid, "timestamp": _cl_ts(ts_epoch), "isMeta": meta,
            "userType": "external", "cwd": "/home/x", "version": "1.0.0"}


class TitlesTestBase(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="titles-home-")
        self.state = os.path.join(self.home, ".local", "state", "tendril")
        os.makedirs(self.state, mode=0o700, exist_ok=True)
        self.cache = os.path.join(self.state, "session-titles.json")
        self.pending = os.path.join(self.state, "pending-titles.json")
        self._orig = (tt.HOME, tt.STATE_DIR, tt.CACHE_FILE, tt.PENDING_FILE,
                      tt.PI_SESSIONS_DIR)
        tt.HOME = self.home
        tt.STATE_DIR = self.state
        tt.CACHE_FILE = self.cache
        tt.PENDING_FILE = self.pending
        tt.PI_SESSIONS_DIR = os.path.join(self.home, ".pi", "agent", "sessions")
        tt._MEMO.clear()
        tt._child_reads[0] = 0

    def tearDown(self):
        (tt.HOME, tt.STATE_DIR, tt.CACHE_FILE, tt.PENDING_FILE,
         tt.PI_SESSIONS_DIR) = self._orig
        tt._MEMO.clear()
        shutil.rmtree(self.home, ignore_errors=True)

    def write_pi(self, rel, body, mtime=None):
        path = os.path.join(tt.PI_SESSIONS_DIR, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def write_claude(self, uuid, entries, proj="proj-x", mtime=None):
        """One synthetic Claude Code transcript under the temp HOME."""
        path = os.path.join(self.home, ".claude", "projects", proj,
                            uuid + ".jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path


class DeriverVectors(TitlesTestBase):
    """The shared contract: bin/title-vectors.json drives BOTH derivers."""

    def test_shared_vectors_python(self):
        with open(VECTORS, encoding="utf-8") as f:
            fx = json.load(f)
        self.assertGreaterEqual(len(fx["derive"]), 30, "spec: >= 30 vectors")
        for v in fx["derive"]:
            self.assertEqual(tt.derive_title(v["input"]), v["expect"],
                             "vector %s" % v["id"])
        for v in fx["summary"]:
            self.assertEqual(tt.derive_summary(v["input"]), v["expect"],
                             "summary vector %s" % v["id"])

    def test_extension_never_invents_a_name_via_node(self):
        """The Pi extension delivers only host-queued names (manual rename,
        scheduled title) with a provenance entry — it never derives one."""
        if shutil.which("node") is None:
            self.skipTest("node not available")
        r = subprocess.run(["node", os.path.join(REPO, "pi",
                                                 "extension-test.mjs")],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0,
                         "extension contract failed:\n%s%s"
                         % (r.stdout, r.stderr))
        self.assertIn("never invents a name", r.stdout)

    def test_secrets_never_survive(self):
        for blob in ("sk-live-9f4Kj2mN8pQ1zX7wL5rT3vB8yCd0AaE6",
                     "ghp_9f4Kj2mN8pQ1zX7wL5rT3vB8yCd0AaE6",
                     "9f4Kj2mN8pQ1zX7wL5rT3vB8yCd0AaE6",):
            for wrap in ("use %s", "%s", "run with %s now please"):
                title = tt.derive_title(wrap % blob)
                self.assertTrue(title is None or blob not in title,
                                "secret leaked: %s" % blob)
            # credential-shaped long tokens are noise, never title words:
            self.assertIsNone(tt.derive_title(blob))

    def test_cap_and_word_boundary(self):
        t = tt.derive_title("fix the alpha beta gamma delta epsilon zeta eta "
                            "theta iota kappa lambda mu nu xi")
        self.assertIsNotNone(t)
        self.assertLessEqual(len(t), tt.DERIVE_CAP)
        self.assertFalse(t.endswith(" "))      # never a partial word + space


class Sanitize(unittest.TestCase):
    def test_control_chars_stripped_and_capped(self):
        self.assertEqual(tt.sanitize_title("  a\x01b\u202ec "), "abc")
        self.assertEqual(tt.sanitize_title("hello  world"), "hello world")
        self.assertEqual(tt.sanitize_title("x" * 99), "x" * 48)
        self.assertIsNone(tt.sanitize_title("   "))
        self.assertIsNone(tt.sanitize_title(None))
        self.assertIsNone(tt.sanitize_title(42))


class Precedence(TitlesTestBase):
    def _agent(self, path=None, harness="pi", name=None, pane="w9:pA"):
        a = {"pane_id": pane, "agent": harness, "agent_status": "idle",
             "name": name}
        if path:
            a["agent_session"] = {"agent": harness, "kind": "path",
                                  "source": "herdr:pi", "value": path}
        return a

    def test_native_session_info_wins_over_derived(self):
        path = self.write_pi("w/--home-x--/a.jsonl", _pi_session(
            1_800_000_000, "Rewrite the pairing bloom timings",
            name="Pairing bloom polish"))
        title, source = tt.resolve_agent(self._agent(path), "tendril", [],
                                         titles={}, home=self.home)
        self.assertEqual((title, source), ("Pairing bloom polish", "native"))

    def test_scheduler_token_never_native_but_level3_wins(self):
        path = self.write_pi("w/--home-x--/b.jsonl", _pi_session(
            1_800_000_000, "Audit the capacity adapter math"))
        agent = self._agent(path, name="tendril-4be22c0a")
        tasks = [{"pane_id": "w9:pA", "title": "Capacity adapter audit",
                  "state": "RUNNING", "started_at": 1_800_000_500}]
        title, source = tt.resolve_agent(agent, "tendril", tasks,
                                         titles={}, home=self.home)
        self.assertEqual((title, source),
                         ("Capacity adapter audit", "scheduler"))

    def test_scheduler_token_without_task_falls_to_instruction(self):
        path = self.write_pi("w/--home-x--/c.jsonl", _pi_session(
            1_800_000_000, "Audit the capacity adapter math"))
        title, source = tt.resolve_agent(
            self._agent(path, name="tendril-4be22c0a"), "tendril", [],
            titles={}, home=self.home)
        self.assertEqual((title, source),
                         ("Audit the capacity adapter math", "instruction"))

    def test_herdr_name_hash_stripped_is_herdr(self):
        path = self.write_pi("w/--home-x--/d.jsonl", _pi_session(
            1_800_000_000, "Fix the pairing bloom"))
        title, source = tt.resolve_agent(
            self._agent(path, name="focus-runner-9a1b2c"), "tendril", [],
            titles={}, home=self.home)
        self.assertEqual((title, source), ("Focus runner", "herdr"))

    def test_role_id_native_never_shown_raw(self):
        """A machine-assigned `<role>#<id8>` session name is a ROLE, never a
        title: humanized, plus the short task label from the session's own
        first instruction (review round 2)."""
        path = self.write_pi("w/--home-x--/role.jsonl", _pi_session(
            1_800_000_000, "Audit the capacity adapter math"))
        title, source = tt.resolve_agent(self._agent(path), "tendril", [],
                                         titles={}, home=self.home)
        # the transcript carries a session_info name backend-scout#2cbfa86a
        # in this variant:
        path2 = self.write_pi("w/--home-x--/role2.jsonl", _pi_session(
            1_800_000_000, "Audit the capacity adapter math",
            name="backend-scout#2cbfa86a"))
        title2, source2 = tt.resolve_agent(self._agent(path2), "tendril", [],
                                           titles={}, home=self.home)
        self.assertEqual(title2, "Backend scout · Audit the capacity adapt")
        self.assertEqual(source2, "instruction")
        self.assertTrue(title is not None and "#" not in title)

    def test_role_only_native_gets_short_label(self):
        """Bare harness role names ("Explore", "Plan", "General purpose") are
        a ROLE, never a title: humanized, plus the first instruction's short
        label when one derives, ≤ 32 chars total (round 3, category 4)."""
        for role in ("Explore", "Plan", "General purpose",
                     "general-purpose"):
            path = self.write_pi(
                "w/--home-x--/roleonly-%s.jsonl" % role.replace(" ", "-"),
                _pi_session(1_800_000_000, "Audit the capacity adapter math",
                            name=role))
            title, source = tt.resolve_agent(self._agent(path), "tendril",
                                             [], titles={}, home=self.home)
            humanized = tt.humanize_role(role)
            self.assertTrue(title.startswith(humanized + " ·"),
                            "%s: %s" % (role, title))
            self.assertLessEqual(len(title), 32)
            self.assertEqual(source, "instruction")
        # no derivable label: the bare humanized role stays
        path = self.write_pi("w/--home-x--/roleonly-bare.jsonl", _pi_session(
            1_800_000_000, "ok", name="Explore"))
        title, source = tt.resolve_agent(self._agent(path), "tendril", [],
                                         titles={}, home=self.home)
        self.assertEqual((title, source), ("Explore", "native"))

    def test_negative_instruction_never_title(self):
        """Negative instructions state a constraint, never a topic: the
        clause is skipped for the next qualifying one, else None (round 3,
        category 1)."""
        self.assertIsNone(tt.derive_title("Do not touch the Tendril"))
        self.assertIsNone(tt.derive_title("Do not restart the audit"))
        self.assertEqual(
            tt.derive_title("Do not touch remote-agents. Rewrite the pane "
                            "registry locks"),
            "Rewrite the pane registry locks")

    def test_manual_beats_everything(self):
        path = self.write_pi("w/--home-x--/e.jsonl", _pi_session(
            1_800_000_000, "Rewrite the pairing bloom timings",
            name="Native name"))
        # the cache is keyed by the transcript's realpath (session_key)
        titles = {os.path.realpath(path): {"title": "Mine", "source": "manual",
                                           "at": 1_800_000_500,
                                           "session_start": 1_800_000_000}}
        title, source = tt.resolve_agent(self._agent(path), "tendril", [],
                                         titles=titles, home=self.home)
        self.assertEqual((title, source), ("Mine", "manual"))

    def test_no_summary_guess_when_instruction_rejects(self):
        path = self.write_pi("w/--home-x--/f.jsonl", "\n".join([
            json.dumps({"type": "session", "version": 3, "id": "x1",
                        "timestamp": "2026-10-01T00:00:00.000Z",
                        "cwd": "/home/x"}),
            json.dumps({"type": "message", "id": "m1", "parentId": None,
                        "timestamp": "2026-10-01T00:00:01.000Z",
                        "message": {"role": "user", "content": "ok"}},
                       ),
            json.dumps({"type": "message", "id": "m2", "parentId": "m1",
                        "timestamp": "2026-10-01T00:01:01.000Z",
                        "message": {"role": "user", "content":
                                    "the CA field density drops near meters"}},
                       ),
        ]) + "\n")
        title, source = tt.resolve_agent(self._agent(path), "tendril", [],
                                         titles={}, home=self.home)
        # repointed (v0.3.5): this pinned a session called "tendril · Pi" for
        # good because its first word was "ok". Its second turn is its task,
        # and names it; two loose words from anywhere still never do.
        self.assertEqual((title, source), ("CA field density drops", "instruction"))

    def test_workspace_fallback_and_omit(self):
        agent = self._agent(None, harness="pi")
        title, source = tt.resolve_agent(agent, "tendril", [],
                                         titles={}, home=self.home)
        self.assertEqual((title, source), ("tendril · Pi", "workspace"))
        title, source = tt.resolve_agent(agent, "", [], titles={},
                                         home=self.home)
        self.assertEqual((title, source), (None, None))


class Stability(TitlesTestBase):
    def test_instruction_title_persisted_and_never_recomputed(self):
        path = self.write_pi("w/--home-x--/s.jsonl", _pi_session(
            1_800_000_000, "Stabilize the tendril attach handshake"))
        agent = {"pane_id": "w2:p1", "agent": "pi", "agent_status": "idle",
                 "agent_session": {"agent": "pi", "kind": "path",
                                   "source": "herdr:pi", "value": path}}
        titles = {}
        t1, s1 = tt.resolve_agent(agent, "ws", [], titles=titles,
                                  home=self.home)
        self.assertEqual(s1, "instruction")
        self.assertTrue(titles)                      # persisted in memory
        tt._save_cache(titles, self.cache)           # and on disk
        # the transcript grows a DIFFERENT first-looking instruction later:
        # the cached title must not move
        with open(path, "a", encoding="utf-8") as f:
            f.write(_pi_session(1_800_000_000, "totally other words now")
                    .split("\n", 2)[2] + "\n")
        titles2 = tt.load_cache(self.cache)
        t2, s2 = tt.resolve_agent(agent, "ws", [], titles=titles2,
                                  home=self.home)
        self.assertEqual((t2, s2), (t1, "instruction"))

    def test_manual_replaces_persisted_title(self):
        path = self.write_pi("w/--home-x--/s2.jsonl", _pi_session(
            1_800_000_000, "Stabilize the tendril attach handshake"))
        agent = {"pane_id": "w2:p1", "agent": "pi", "agent_status": "idle",
                 "agent_session": {"agent": "pi", "kind": "path",
                                   "source": "herdr:pi", "value": path}}
        titles = {}
        tt.resolve_agent(agent, "ws", [], titles=titles, home=self.home)
        ok, phrase = tt.rename_session("w2:p1", "Chosen label",
                                       agent=agent, home=self.home)
        self.assertTrue(ok)
        titles = tt.load_cache(self.cache)
        t, s = tt.resolve_agent(agent, "ws", [], titles=titles,
                                home=self.home)
        self.assertEqual((t, s), ("Chosen label", "manual"))


class PaneReuseGuard(TitlesTestBase):
    def test_reused_pane_never_inherits(self):
        old_start = 1_800_000_000
        old = self.write_pi("w/--home-x--/old.jsonl",
                            _pi_session(old_start, "Old session subject line"))
        agent = {"pane_id": "w3:p1", "agent": "pi", "agent_status": "idle",
                 "agent_session": {"agent": "pi", "kind": "path",
                                   "source": "herdr:pi", "value": old}}
        titles = {}
        t_old, _ = tt.resolve_agent(agent, "ws", [], titles=titles,
                                    home=self.home)
        tt._save_cache(titles, self.cache)
        # the pane is reused: a NEW transcript (different start) replaces it
        new_start = old_start + 9_000
        new = self.write_pi("w/--home-x--/old.jsonl", _pi_session(
            new_start, "Brand new era of work"), mtime=time.time())
        tt._MEMO.clear()
        titles = tt.load_cache(self.cache)
        agent["agent_session"]["value"] = new
        t_new, s_new = tt.resolve_agent(agent, "ws", [], titles=titles,
                                        home=self.home)
        self.assertNotEqual(t_new, t_old)
        self.assertEqual(s_new, "instruction")

    def test_cache_file_mode_is_0600(self):
        path = self.write_pi("w/--home-x--/perm.jsonl", _pi_session(
            1_800_000_000, "Check the cache file permissions please"))
        agent = {"pane_id": "w4:p1", "agent": "pi", "agent_status": "idle",
                 "agent_session": {"agent": "pi", "kind": "path",
                                   "source": "herdr:pi", "value": path}}
        tt.annotate_document(
            {"workspaces": [{"agents": [dict(agent)]}],
             "schedule": None},
            [{"label": "ws", "agents": [agent]}],
            home=self.home, cache_path=self.cache)
        self.assertEqual(stat.S_IMODE(os.stat(self.cache).st_mode), 0o600)


class ClaudeTitles(TitlesTestBase):
    """Claude Code panes: agent_session {kind:"id", value:<uuid>} — the
    transcript under ~/.claude/projects resolves through the SAME §11
    precedence as a Pi path (spec §11: the precedence applies to every
    harness)."""

    U1 = "11111111-2222-3333-4444-555566667777"
    U2 = "22222222-3333-4444-5555-666677778888"
    U3 = "33333333-4444-5555-6666-777788889999"
    INSTR = "Audit the capacity adapter math"
    T_INSTR = "Audit the capacity adapter math"

    def _agent(self, uuid, pane="w9:pA"):
        return {"pane_id": pane, "agent": "claude", "agent_status": "idle",
                "agent_session": {"agent": "claude", "kind": "id",
                                  "source": "herdr:claude",
                                  "value": uuid}}

    def _user(self, ts, content, uuid="cu", **kw):
        return _cl_user(ts, content, uuid=uuid, **kw)

    def test_native_summary_entry_wins(self):
        self.write_claude(self.U1, [
            self._user(1_800_000_000, self.INSTR, uuid="c1"),
            {"type": "summary", "summary": "Capacity audit session",
             "leafUuid": "leaf-1"},
        ])
        title, source = tt.resolve_agent(self._agent(self.U1), "tendril",
                                         [], titles={}, home=self.home)
        self.assertEqual((title, source), ("Capacity audit session", "native"))

    def test_native_custom_title_latest_in_file_wins(self):
        self.write_claude(self.U1, [
            self._user(1_800_000_000, self.INSTR, uuid="c1"),
            {"type": "ai-title", "aiTitle": "First attempt",
             "sessionId": self.U1},
            {"type": "ai-title", "aiTitle": "Second attempt",
             "sessionId": self.U1},
        ])
        title, source = tt.resolve_agent(self._agent(self.U1), "tendril",
                                         [], titles={}, home=self.home)
        self.assertEqual((title, source), ("Second attempt", "native"))

    def test_native_title_is_sanitized(self):
        self.write_claude(self.U1, [
            self._user(1_800_000_000, self.INSTR, uuid="c1"),
            {"type": "ai-title", "aiTitle": "  bad\x01title\u202e ",
             "sessionId": self.U1},
        ])
        title, source = tt.resolve_agent(self._agent(self.U1), "tendril",
                                         [], titles={}, home=self.home)
        self.assertEqual((title, source), ("badtitle", "native"))

    def test_first_user_message_derives_string_content(self):
        self.write_claude(self.U1, [
            self._user(1_800_000_000, self.INSTR, uuid="c1"),
        ])
        title, source = tt.resolve_agent(self._agent(self.U1), "tendril",
                                         [], titles={}, home=self.home)
        self.assertEqual((title, source), (self.T_INSTR, "instruction"))

    def test_first_user_message_derives_text_block_content(self):
        self.write_claude(self.U1, [
            self._user(1_800_000_000,
                       [{"type": "text", "text": self.INSTR}], uuid="c1"),
        ])
        title, source = tt.resolve_agent(self._agent(self.U1), "tendril",
                                         [], titles={}, home=self.home)
        self.assertEqual((title, source), (self.T_INSTR, "instruction"))

    def test_meta_command_sidechain_toolresult_skipped(self):
        """Only the first MEANINGFUL user message can name the session:
        meta rows, slash-command wrappers, sidechains and tool_result-only
        bodies never become the title."""
        self.write_claude(self.U1, [
            self._user(1_800_000_000, "Earlier unrelated meta content",
                       uuid="c-meta", meta=True),
            self._user(1_800_000_010,
                       "<command-name>/clear</command-name>\n"
                       "<local-command-stdout>cleared</local-command-stdout>",
                       uuid="c-cmd"),
            self._user(1_800_000_020, "Sidechain diversion content here",
                       uuid="c-side", side=True),
            self._user(1_800_000_030,
                       [{"type": "tool_result", "tool_use_id": "t1",
                         "content": "42"}], uuid="c-tool"),
            self._user(1_800_000_040,
                       [{"type": "text", "text": self.INSTR}],
                       uuid="c-real"),
        ])
        title, source = tt.resolve_agent(self._agent(self.U1), "tendril",
                                         [], titles={}, home=self.home)
        self.assertEqual((title, source), (self.T_INSTR, "instruction"))

    def test_uuid_lookup_across_project_dirs(self):
        """The project dir encodes the pane's cwd, unknown here: the
        transcript must be found in WHICHEVER project dir holds it."""
        self.write_claude(self.U1, [
            self._user(1_800_000_000, self.INSTR, uuid="c1"),
        ], proj="-home-seeno-Projects-somewhere-else")
        # an unrelated project dir exists too
        self.write_claude(self.U3, [], proj="-home-seeno-other")
        title, source = tt.resolve_agent(self._agent(self.U1), "tendril",
                                         [], titles={}, home=self.home)
        self.assertEqual((title, source), (self.T_INSTR, "instruction"))

    def test_missing_transcript_falls_to_workspace(self):
        title, source = tt.resolve_agent(self._agent(self.U2), "tendril",
                                         [], titles={}, home=self.home)
        self.assertEqual((title, source), ("tendril · Claude", "workspace"))

    def test_no_summary_guess_when_instruction_rejects(self):
        """v2: two salient words from later turns are not evidence of what
        a session is about. Repointed (v0.3.5): a later turn that IS an
        instruction is; "ok" before it no longer leaves the session unnamed."""
        self.write_claude(self.U1, [
            self._user(1_800_000_000, "ok", uuid="c1"),
            self._user(1_800_000_100,
                       "the CA field density drops near meters", uuid="c2"),
        ])
        title, source = tt.resolve_agent(self._agent(self.U1), "tendril",
                                         [], titles={}, home=self.home)
        self.assertEqual((title, source), ("CA field density drops", "instruction"))

    def test_pane_reuse_guard_and_start_pin(self):
        old_start = 1_800_000_000
        self.write_claude(self.U1, [
            self._user(old_start, "Old session subject line", uuid="c1"),
        ])
        agent = self._agent(self.U1, pane="w9:pA")
        titles = {}
        t_old, s_old = tt.resolve_agent(agent, "Leviathan", [],
                                        titles=titles, home=self.home)
        self.assertEqual(s_old, "instruction")
        tt._save_cache(titles, self.cache)
        # the pane is REUSED: a new Claude session (new UUID) replaces it
        new_start = old_start + 9_000
        self.write_claude(self.U2, [
            self._user(new_start, "Brand new era of work", uuid="c1"),
        ])
        titles = tt.load_cache(self.cache)
        entry = titles[self.U1]
        self.assertEqual(entry.get("session_start"), old_start)
        t_new, s_new = tt.resolve_agent(
            self._agent(self.U2, pane="w9:pA"),
            "Leviathan", [], titles=titles, home=self.home)
        self.assertNotEqual(t_new, t_old)
        self.assertEqual(s_new, "instruction")
        # the OLD session's title never moves, even as its transcript grows
        path = os.path.join(self.home, ".claude", "projects", "proj-x",
                            self.U1 + ".jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(self._user(
                old_start + 5_000, "Totally other words now",
                uuid="c-late")) + "\n")
        tt._MEMO.clear()
        titles = tt.load_cache(self.cache)
        t_again, s_again = tt.resolve_agent(self._agent(self.U1),
                                            "Leviathan", [], titles=titles,
                                            home=self.home)
        self.assertEqual((t_again, s_again), (t_old, "instruction"))

    def test_manual_override_beats_claude_levels(self):
        self.write_claude(self.U1, [
            self._user(1_800_000_000, self.INSTR, uuid="c1"),
            {"type": "ai-title", "aiTitle": "Machine title",
             "sessionId": self.U1},
        ])
        agent = self._agent(self.U1)
        ok, phrase = tt.rename_session("w9:pA", "Chosen by me", agent=agent,
                                       home=self.home)
        self.assertTrue(ok)
        titles = tt.load_cache(self.cache)
        self.assertIn(self.U1, titles)          # keyed by the session UUID
        title, source = tt.resolve_agent(agent, "tendril", [],
                                         titles=titles, home=self.home)
        self.assertEqual((title, source), ("Chosen by me", "manual"))

    def test_annotate_document_wires_claude_row(self):
        self.write_claude(self.U1, [
            self._user(1_800_000_000, self.INSTR, uuid="c1"),
        ])
        raw = self._agent(self.U1, pane="w9:pB")
        doc = {"workspaces": [{"label": "Leviathan", "agents": [
                {"pane_id": "w9:pB", "agent": "claude"}]}],
               "schedule": None}
        tt.annotate_document(doc, [{"label": "Leviathan", "agents": [raw]}],
                             home=self.home, cache_path=self.cache)
        a = doc["workspaces"][0]["agents"][0]
        self.assertEqual((a["title"], a["title_source"]),
                         (self.T_INSTR, "instruction"))
        self.assertLessEqual(len(a["title"]), 48)
        self.assertIn(self.U1, tt.load_cache(self.cache))


class ClaudeBackfill(TitlesTestBase):
    U1 = "aaaa1111-2222-3333-4444-555566667777"
    U2 = "bbbb2222-3333-4444-5555-666677778888"
    U3 = "cccc3333-4444-5555-6666-777788889999"

    def _write(self):
        p1 = None
        return (
            self.write_claude(self.U1, [
                _cl_user(1_800_000_000, "Filler instruction words here",
                         uuid="c1"),
                {"type": "ai-title", "aiTitle": "Native already",
                 "sessionId": self.U1},
            ]),
            self.write_claude(self.U2, [
                _cl_user(1_800_010_000, "Backfill the old sessions tonight",
                         uuid="c1"),
            ]),
            self.write_claude(self.U3, [
                _cl_user(1_800_020_000, "ok", uuid="c1"),
            ]),
        )

    def test_backfill_caches_claude_transcripts_only(self):
        paths = self._write()
        sizes = [os.path.getsize(p) for p in paths]
        rep1 = tt.backfill(dry_run=False, home=self.home,
                           cache_path=self.cache)
        self.assertEqual(rep1["claude"]["scanned"], 3)
        self.assertEqual(rep1["claude"]["skipped"]["native"], 1)
        self.assertEqual(rep1["claude"]["derived"]["instruction"], 1)
        self.assertEqual(rep1["claude"]["skipped"]["underived"], 1)
        titles = tt.load_cache(self.cache)
        self.assertIn(self.U2, titles)              # keyed by the UUID
        self.assertNotIn(self.U1, titles)
        self.assertNotIn(self.U3, titles)
        self.assertEqual(titles[self.U2]["source"], "instruction")
        # transcripts are NEVER touched
        self.assertEqual(sizes, [os.path.getsize(p) for p in paths])
        # idempotent: the second run re-derives nothing
        rep2 = tt.backfill(dry_run=False, home=self.home,
                           cache_path=self.cache)
        self.assertEqual(rep2["claude"]["derived"],
                         {"instruction": 0, "summary": 0})
        self.assertEqual(rep2["claude"]["skipped"]["cached"], 1)

    def test_backfill_dry_run_writes_nothing(self):
        self._write()
        rep = tt.backfill(dry_run=True, home=self.home,
                          cache_path=self.cache)
        self.assertTrue(rep["dry_run"])
        self.assertEqual(rep["claude"]["derived"]["instruction"], 1)
        self.assertFalse(os.path.exists(self.cache))


class Rename(TitlesTestBase):
    def _agent(self, path):
        return {"pane_id": "w5:p1", "agent": "pi", "agent_status": "idle",
                "agent_session": {"agent": "pi", "kind": "path",
                                  "source": "herdr:pi", "value": path}}

    def test_validation(self):
        path = self.write_pi("w/--home-x--/r.jsonl", _pi_session(
            1_800_000_000, "Some anchor instruction for the pane"))
        agent = self._agent(path)
        # bad pane
        ok, why = tt.rename_session("w5", "x", agent=agent, home=self.home)
        self.assertFalse(ok)
        # blind pane (no live row)
        ok, why = tt.rename_session("w5:p1", "x", agent=None, home=self.home)
        self.assertFalse(ok)
        # empty after sanitize
        ok, why = tt.rename_session("w5:p1", "\x01\x02", agent=agent,
                                    home=self.home)
        self.assertFalse(ok)
        # control chars stripped + cap at 48
        ok, phrase = tt.rename_session("w5:p1", "  fix\x01 the\x1b " + "y" * 60,
                                       agent=agent, home=self.home)
        self.assertTrue(ok)
        self.assertEqual(len(phrase), 48)

    def test_clear_removes_only_manual(self):
        path = self.write_pi("w/--home-x--/r2.jsonl", _pi_session(
            1_800_000_000, "Another anchor instruction for clearing"))
        agent = self._agent(path)
        tt.rename_session("w5:p1", "Temp", agent=agent, home=self.home)
        ok, _ = tt.rename_session("w5:p1", None, agent=agent, home=self.home)
        self.assertTrue(ok)
        titles = tt.load_cache(self.cache)
        # a tombstone, never a manual entry: the reset outlives the name
        # that was also delivered into the harness itself
        key = os.path.realpath(path)        # the cache keys realpaths (macOS /var)
        self.assertNotEqual(titles[key].get("source"), "manual")
        self.assertEqual(titles[key].get("cleared"), "Temp")
        # falls back through the chain again
        t, s = tt.resolve_agent(agent, "ws", [], titles=titles,
                                home=self.home)
        self.assertEqual(s, "instruction")

    def test_pending_native_enqueued_for_live_pi(self):
        path = self.write_pi("w/--home-x--/r3.jsonl", _pi_session(
            1_800_000_000, "Anchor instruction three"))
        agent = self._agent(path)
        tt.rename_session("w5:p1", "Live rename", agent=agent, home=self.home)
        got = tt.consume_native("w5:p1")
        self.assertEqual(got, "Live rename")
        self.assertIsNone(tt.consume_native("w5:p1"))   # consumed once


class PendingNative(TitlesTestBase):
    def test_pane_filter_and_ttl(self):
        self.assertTrue(tt.enqueue_native("w6:p1", "Scheduled title"))
        self.assertTrue(tt.enqueue_native("w6:p2", "Other pane"))
        self.assertIsNone(tt.consume_native("w6:p3"))
        self.assertEqual(tt.consume_native("w6:p2"), "Other pane")
        self.assertEqual(tt.consume_native("w6:p1"), "Scheduled title")
        # expired entries are never delivered
        doc = {"schema_version": 1, "entries": [
            {"pane_id": "w6:p4", "title": "Old", "kind": "manual",
             "ts": int(time.time()) - tt.PENDING_TTL_S - 5}]}
        tt._save_json(self.pending, doc)
        self.assertIsNone(tt.consume_native("w6:p4"))

    def test_refuses_bad_input(self):
        self.assertFalse(tt.enqueue_native("w6", "x"))
        self.assertFalse(tt.enqueue_native("w6:p1", ""))
        self.assertFalse(tt.enqueue_native("w6:p1", None))


class Backfill(TitlesTestBase):
    def test_one_shot_idempotent_and_never_appends(self):
        root = "2026-10-01T00-00-00-000Z_aaaa1111-2222-3333-4444-555566667777"
        path = self.write_pi(
            "%s/%s.jsonl" % ("--home-x--", root[:40]),
            _pi_session(1_800_000_000, "Backfill the old sessions tonight"))
        self.assertTrue(os.path.exists(path))
        before_size = os.path.getsize(path)
        named = self.write_pi(
            "--home-x--/2026-10-01T01-00-00-000Z_bbbb2222-3333-4444-5555-666677778888aaa.jsonl",
            _pi_session(1_800_010_000, "Already has a native name",
                        name="Named already"))
        child = self.write_pi(
            "--home-x--/cccc3333-4444-5555-6666-7777888899990000/run-0/session.jsonl",
            _pi_session(1_800_020_000, "Child sessions are skipped",
                        parent="/tmp/parent.jsonl"))
        rep1 = tt.backfill(dry_run=False, home=self.home,
                           cache_path=self.cache)
        self.assertEqual(rep1["derived"]["instruction"], 1)
        self.assertEqual(rep1["skipped"]["named"], 1)
        # child sessions live two levels deep (run dirs) — never scanned,
        # never cached
        self.assertEqual(rep1["skipped"]["child"], 0)
        self.assertNotIn(child, tt.load_cache(self.cache))
        titles = tt.load_cache(self.cache)
        self.assertIn(path, titles)
        self.assertNotIn(named, titles)
        # existing transcripts are NEVER appended to
        self.assertEqual(os.path.getsize(path), before_size)
        rep2 = tt.backfill(dry_run=False, home=self.home,
                           cache_path=self.cache)
        self.assertEqual(rep2["derived"]["instruction"], 0)
        self.assertEqual(rep2["derived"]["summary"], 0)
        self.assertEqual(rep2["skipped"]["cached"], 1)

    def test_dry_run_writes_nothing(self):
        self.write_pi(
            "--home-x--/2026-10-01T02-00-00-000Z_dddd4444-5555-6666-7777-888899990000.jsonl",
            _pi_session(1_800_030_000, "Dry run derives but never writes"))
        rep = tt.backfill(dry_run=True, home=self.home,
                          cache_path=self.cache)
        self.assertTrue(rep["dry_run"])
        self.assertEqual(rep["derived"]["instruction"], 1)
        self.assertFalse(os.path.exists(self.cache))


class SnapshotWiring(TitlesTestBase):
    def test_annotate_document_full_chain(self):
        path = self.write_pi("w/--home-x--/snap.jsonl", _pi_session(
            1_800_000_000, "Annotate the snapshot document correctly"))
        raw = {"pane_id": "w7:p1", "agent": "pi", "agent_status": "working",
               "agent_session": {"agent": "pi", "kind": "path",
                                 "source": "herdr:pi", "value": path}}
        doc = {
            "workspaces": [{"label": "tendril", "agents": [
                {"pane_id": "w7:p1", "agent": "pi"}]}],
            "schedule": {"tasks": []},
        }
        tt.annotate_document(doc, [{"label": "tendril", "agents": [raw]}],
                             home=self.home, cache_path=self.cache)
        a = doc["workspaces"][0]["agents"][0]
        self.assertEqual(a["title"], "Annotate the snapshot document")
        self.assertEqual(a["title_source"], "instruction")
        self.assertLessEqual(len(a["title"]), 48)

    def test_annotate_uses_scheduler_section(self):
        path = self.write_pi("w/--home-x--/snap2.jsonl", _pi_session(
            1_800_000_000, "Whatever this session started with earlier"))
        raw = {"pane_id": "w7:p2", "agent": "pi", "agent_status": "working",
               "name": "tendril-4be22c0a",
               "agent_session": {"agent": "pi", "kind": "path",
                                 "source": "herdr:pi", "value": path}}
        doc = {
            "workspaces": [{"label": "tendril", "agents": [
                {"pane_id": "w7:p2", "agent": "pi"}]}],
            "schedule": {"tasks": [{"pane_id": "w7:p2",
                                    "title": "Scheduler certification",
                                    "state": "RUNNING",
                                    "started_at": 1_800_000_500}]},
        }
        tt.annotate_document(doc, [{"label": "tendril", "agents": [raw]}],
                             home=self.home, cache_path=self.cache)
        a = doc["workspaces"][0]["agents"][0]
        self.assertEqual((a["title"], a["title_source"]),
                         ("Scheduler certification", "scheduler"))

    def test_child_titles(self):
        parent_stem = "eeee5555-6666-7777-8888-99990000aaaa1111"
        child = self.write_pi(
            "--home-x--/%s/ffff6666-7777-8888-9999-00001111aaaa2222/run-0/session.jsonl"
            % parent_stem,
            _pi_session(1_800_040_000, "Research the wire format questions"))
        title, source = tt.child_title(child, "researcher_ffff6666",
                                       home=self.home)
        self.assertEqual(title, "Researcher · Research the wire format")
        self.assertEqual(source, "instruction")
        # role-only children keep the humanized role, never "subagent"
        title, source = tt.child_title(None, "worker_ffff6666", home=self.home)
        self.assertEqual((title, source), ("Worker", "native"))

    def test_doc_cap_strips_titles_last(self):
        doc = {"workspaces": [{"agents": [
            {"pane_id": "w8:p1", "agent": "pi", "model": "m",
             "title": "T", "title_source": "instruction"}]}]}
        # shrink the cap until SOMETHING must go; titles go last
        for cap in (10_000, 1_000, 200, 120):
            ra._SNAPSHOT_MAX_BYTES = cap
            probe = json.loads(json.dumps(doc))
            ra._enforce_doc_cap(probe)
            a = probe["workspaces"][0]["agents"][0]
            self.assertIn("title", a)
        for cap in (60,):
            ra._SNAPSHOT_MAX_BYTES = cap
            probe = json.loads(json.dumps(doc))
            ra._enforce_doc_cap(probe)
            a = probe["workspaces"][0]["agents"][0]
            self.assertNotIn("title", a)
            self.assertNotIn("model", a)
        ra._SNAPSHOT_MAX_BYTES = 64 * 1024


class CliVerbs(TitlesTestBase):
    def test_backfill_cli_dry_run(self):
        self.write_pi(
            "--home-x--/2026-10-01T03-00-00-000Z_aaaabbbb-cccc-dddd-eeee-ffff00001111.jsonl",
            _pi_session(1_800_050_000, "Cli backfill dry run validation"))
        r = subprocess.run([sys.executable, CLI, "titles", "backfill",
                            "--dry-run"], capture_output=True, text=True,
                           timeout=60,
                           env={**os.environ, "HOME": self.home})
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertTrue(doc["dry_run"])
        self.assertEqual(doc["derived"]["instruction"], 1)
        self.assertFalse(os.path.exists(self.cache))

    def test_rename_cli_validates(self):
        # no herdr on PATH inside the test env: snapshot() fails → the verb
        # refuses with the designed phrase instead of writing blind
        r = subprocess.run([sys.executable, CLI, "rename-session",
                            "w9:pZ", "Nope"], capture_output=True, text=True,
                           timeout=60,
                           env={**os.environ, "HOME": self.home})
        self.assertIn(r.returncode, (1, 2))
        line = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
        if line:
            doc = json.loads(line)
            self.assertFalse(doc["ok"])

    def test_rename_cli_rejects_bad_pane(self):
        r = subprocess.run([sys.executable, CLI, "rename-session",
                            "w9", "x"], capture_output=True, text=True,
                           timeout=60,
                           env={**os.environ, "HOME": self.home})
        self.assertEqual(r.returncode, 2)
        doc = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(doc["error"], "bad pane id")


def _pi_tx(ts, instr, names=(), markers=(), assistant_first=False):
    """A Pi transcript with any number of session_info names (each
    (name, offset_s)) and tendril-title markers ((source, name, offset_s)),
    in timestamp order, plus the first user message at ts+2."""
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))
    rows = [(0, {"type": "session", "version": 3, "id": "hdr",
                 "timestamp": iso(ts), "cwd": "/home/x"})]
    rows.append((2, {"type": "message", "id": "m1", "parentId": None,
                     "timestamp": iso(ts + 2), "message": {
                         "role": "user",
                         "content": [{"type": "text", "text": instr}]}}))
    for i, (name, off) in enumerate(names):
        rows.append((off, {"type": "session_info", "id": "si%d" % i,
                           "parentId": None, "timestamp": iso(ts + off),
                           "name": name}))
    for i, (src, name, off) in enumerate(markers):
        rows.append((off, {"type": "custom", "id": "mk%d" % i,
                           "parentId": None, "timestamp": iso(ts + off),
                           "customType": "tendril-title",
                           "data": {"source": src, "name": name}}))
    rows.sort(key=lambda r: r[0])
    return "\n".join(json.dumps(r[1]) for r in rows) + "\n"


class SessionIdentity(TitlesTestBase):
    """0.2.6: guesses are never names; human names are never overwritten.
    Fixtures mirror real production sessions (Evidence A: two Live cards
    titled "Is the absolute path")."""

    T0 = 1_800_000_000
    PATH_FIRST = ("/home/seeno/Projects/tendril is the absolute path, use it "
                  "for every command in this session")

    def _agent(self, path, pane="w9:pA", **extra):
        a = {"pane_id": pane, "agent": "pi", "agent_status": "idle",
             "agent_session": {"agent": "pi", "kind": "path",
                               "source": "herdr:pi", "value": path}}
        a.update(extra)
        return a

    def resolve(self, agent, titles=None, ws="tendril", tasks=()):
        return tt.resolve_agent(agent, ws, list(tasks),
                                titles={} if titles is None else titles,
                                home=self.home)

    # ---- Evidence A: the root cause -------------------------------------

    def test_path_first_prompt_never_derives_a_fragment(self):
        self.assertIsNone(tt.derive_title(self.PATH_FIRST))
        for q in ("Is the absolute path correct?",
                  "Is the absolute path /home/x/y right here?",
                  "Can you check why the build fails",
                  "What does the updater do when offline",
                  "Where is the actual project manifest?"):
            self.assertIsNone(tt.derive_title(q), q)

    def test_legacy_extension_name_is_not_native(self):
        """The pre-0.2.6 extension stored "Is the absolute path" with
        setSessionName(): identical to a /name on disk, but it is a guess."""
        path = self.write_pi("w/--h--/abs.jsonl", _pi_tx(
            self.T0, self.PATH_FIRST, names=[("Is the absolute path", 1)]))
        self.assertEqual(self.resolve(self._agent(path)),
                         ("tendril · Pi", "workspace"))

    def test_two_sessions_same_prompt_no_longer_share_a_fake_name(self):
        a = self.write_pi("w/--h--/a1.jsonl", _pi_tx(
            self.T0, self.PATH_FIRST, names=[("Is the absolute path", 1)]))
        b = self.write_pi("w/--h--/a2.jsonl", _pi_tx(
            self.T0 + 60, self.PATH_FIRST,
            names=[("Is the absolute path", 1)]))
        ta, sa = self.resolve(self._agent(a, pane="w9:pA"))
        tb, sb = self.resolve(self._agent(b, pane="w9:pB"))
        self.assertNotEqual(sa, "native")
        self.assertNotEqual(sb, "native")
        self.assertNotIn("absolute", ta.lower())

    def test_legacy_good_guess_is_labelled_derived_not_native(self):
        path = self.write_pi("w/--h--/good.jsonl", _pi_tx(
            self.T0, "Audit the capacity adapter math",
            names=[("Audit the capacity adapter math", 1)]))
        self.assertEqual(self.resolve(self._agent(path)),
                         ("Audit the capacity adapter math", "instruction"))

    # ---- human names are protected ---------------------------------------

    def test_human_names_stay_native(self):
        for name, prompt in (
                ("w02-p8app", "You are lane w02-p8app for Wave 02"),
                ("ABYSSAL ULTIMATE", "Final system integration program"),
                ("Omarchy Ricing", "Run an Omarchy refinement and ricing pass"),
                ("Updater reliability", "Fix the APK staging race"),
                ("Tendril 更新 信頼性", "Fix the APK staging race")):
            path = self.write_pi("w/--h--/h-%d.jsonl" % abs(hash(name)),
                                 _pi_tx(self.T0, prompt, names=[(name, 1)]))
            self.assertEqual(self.resolve(self._agent(path)),
                             (name, "native"), name)

    def test_renamed_session_is_native_even_when_guess_shaped(self):
        """Only the extension's FIRST name can be a stored guess: a name set
        after another is a deliberate rename."""
        path = self.write_pi("w/--h--/ren.jsonl", _pi_tx(
            self.T0, "Audit the capacity adapter math",
            names=[("Old name", 1), ("Audit the capacity adapter", 50)]))
        self.assertEqual(self.resolve(self._agent(path)),
                         ("Audit the capacity adapter", "native"))

    def test_marker_names_keep_their_real_source(self):
        p1 = self.write_pi("w/--h--/mk1.jsonl", _pi_tx(
            self.T0, "Audit the capacity adapter math",
            names=[("Audit the capacity adapter math", 3)],
            markers=[("manual", "Audit the capacity adapter math", 3)]))
        self.assertEqual(self.resolve(self._agent(p1)),
                         ("Audit the capacity adapter math", "manual"))
        p2 = self.write_pi("w/--h--/mk2.jsonl", _pi_tx(
            self.T0, "whatever", names=[("BADM report", 3)],
            markers=[("scheduler", "BADM report", 3)]))
        self.assertEqual(self.resolve(self._agent(p2)),
                         ("BADM report", "scheduler"))

    def test_herdr_pane_label_is_authoritative(self):
        path = self.write_pi("w/--h--/hl.jsonl", _pi_tx(
            self.T0, "Audit the capacity adapter math",
            names=[("Pi side name", 1)]))
        titles = {os.path.realpath(path): {
            "title": "Phone name", "source": "manual", "at": self.T0 + 9}}
        agent = self._agent(path, pane_label="Updater reliability")
        self.assertEqual(self.resolve(agent, titles),
                         ("Updater reliability", "herdr"))
        # a scheduler routing token is never a human Herdr label
        agent = self._agent(path, pane_label="tendril-4be22c0a")
        self.assertEqual(self.resolve(agent, titles), ("Phone name", "manual"))

    def test_most_recent_explicit_name_wins(self):
        key = None
        # Pi /name typed AFTER the phone rename wins
        path = self.write_pi("w/--h--/rec.jsonl", _pi_tx(
            self.T0, "x", names=[("Typed in Pi", 600)]))
        key = os.path.realpath(path)
        titles = {key: {"title": "From the phone", "source": "manual",
                        "at": self.T0 + 300}}
        self.assertEqual(self.resolve(self._agent(path), titles),
                         ("Typed in Pi", "native"))
        # a phone rename AFTER the Pi name wins
        titles = {key: {"title": "From the phone", "source": "manual",
                        "at": self.T0 + 900}}
        self.assertEqual(self.resolve(self._agent(path), titles),
                         ("From the phone", "manual"))
        # the phone rename delivered into Pi (same name, later ts) stays manual
        p2 = self.write_pi("w/--h--/rec2.jsonl", _pi_tx(
            self.T0, "x", names=[("From the phone", 950)]))
        titles = {os.path.realpath(p2): {"title": "From the phone",
                                         "source": "manual",
                                         "at": self.T0 + 900}}
        self.assertEqual(self.resolve(self._agent(p2), titles),
                         ("From the phone", "manual"))

    def test_reset_name_does_not_resurface_as_native(self):
        path = self.write_pi("w/--h--/rst.jsonl", _pi_tx(
            self.T0, "Stabilize the tendril attach handshake",
            names=[("Temp label", 40)],
            markers=[("manual", "Temp label", 40)]))
        agent = self._agent(path, pane="w5:p1")
        tt.rename_session("w5:p1", "Temp label", agent=agent, home=self.home)
        tt.rename_session("w5:p1", None, agent=agent, home=self.home)
        for _ in range(2):              # the tombstone survives re-derivation
            titles = tt.load_cache(self.cache)
            got = self.resolve(agent, titles)
            tt._save_cache(titles, self.cache)
            self.assertEqual(got, ("Stabilize the Tendril attach",
                                   "instruction"))

    def test_heuristic_never_overwrites_a_manual_name(self):
        path = self.write_pi("w/--h--/man.jsonl", _pi_tx(
            self.T0, "Audit the capacity adapter math"))
        agent = self._agent(path, pane="w6:p1")
        ok, _ = tt.rename_session("w6:p1", "Mine", agent=agent,
                                  home=self.home)
        self.assertTrue(ok)
        for _ in range(3):
            titles = tt.load_cache(self.cache)
            self.assertEqual(self.resolve(agent, titles), ("Mine", "manual"))
            tt._save_cache(titles, self.cache)

    # ---- stability ---------------------------------------------------------

    def test_stale_cached_guess_rederives_once_then_holds(self):
        path = self.write_pi("w/--h--/dv.jsonl", _pi_tx(
            self.T0, "Is the absolute path correct? Fix the APK staging race"))
        key = os.path.realpath(path)
        # a v1 cache entry (no `dv`) holding the old fragment
        titles = {key: {"title": "Is the absolute path correct",
                        "source": "instruction", "at": self.T0,
                        "session_start": self.T0}}
        first = self.resolve(self._agent(path), titles)
        self.assertNotIn("absolute", first[0].lower())
        self.assertEqual(titles[key].get("dv", tt.DERIVER_VERSION),
                         tt.DERIVER_VERSION)
        # within one deriver version the title never moves
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "message", "message": {
                "role": "user", "content": "Rewrite everything else"}}) + "\n")
        self.assertEqual(self.resolve(self._agent(path), titles), first)

    def test_activity_never_becomes_identity(self):
        """The title is the session's first instruction / human name — never
        what the agent is doing right now."""
        path = self.write_pi("w/--h--/act.jsonl", _pi_tx(
            self.T0, "Harden the updater signing checks"))
        titles = {}
        t1 = self.resolve(self._agent(path), titles)
        with open(path, "a", encoding="utf-8") as f:
            for msg in ("Running Android compatibility tests",
                        "cat /home/seeno/.ssh/config"):
                f.write(json.dumps({"type": "message", "message": {
                    "role": "user", "content": msg}}) + "\n")
        self.assertEqual(self.resolve(self._agent(path), titles), t1)

    def test_old_host_cache_and_unnamed_sessions_never_crash(self):
        path = self.write_pi("w/--h--/old.jsonl", _pi_tx(self.T0, "ok"))
        junk = {os.path.realpath(path): {"title": 7, "source": "nope"},
                "x": "not a dict"}
        self.assertEqual(self.resolve(self._agent(path), junk),
                         ("tendril · Pi", "workspace"))
        self.assertEqual(self.resolve(self._agent(path), junk, ws=""),
                         (None, None))


class HerdrLabelWiring(TitlesTestBase):
    """A pane's explicit Herdr label (panes[].label) reaches the resolver,
    and a rename from the phone keeps an EXISTING Herdr label in step —
    TENDRIL never starts labelling unlabelled panes."""

    def _snap(self, path, label=None):
        pane = {"pane_id": "w4:p1", "tab_id": "w4:t1", "workspace_id": "w4"}
        if label is not None:
            pane["label"] = label
        return {"workspaces": [{"workspace_id": "w4", "label": "tendril",
                                "number": 1, "active_tab_id": "w4:t1"}],
                "panes": [pane],
                "agents": [{"pane_id": "w4:p1", "workspace_id": "w4",
                            "tab_id": "w4:t1", "agent": "pi",
                            "agent_status": "idle",
                            "agent_session": {"agent": "pi", "kind": "path",
                                              "source": "herdr:pi",
                                              "value": path}}]}

    def test_collect_joins_the_pane_label(self):
        path = self.write_pi("w/--h--/lbl.jsonl", _pi_session(
            1_800_000_000, "Audit the capacity adapter math"))
        rows = ra.collect(self._snap(path, label="Updater reliability"))
        agent = rows[0]["agents"][0]
        self.assertEqual(agent["pane_label"], "Updater reliability")
        self.assertEqual(tt.resolve_agent(agent, "tendril", [], titles={},
                                          home=self.home),
                         ("Updater reliability", "herdr"))
        rows = ra.collect(self._snap(path))
        self.assertNotIn("pane_label", rows[0]["agents"][0])

    def _rename(self, snap, title):
        calls = []
        orig = (ra.snapshot, ra.run, ra.HERDR)
        ra.snapshot = lambda: snap
        ra.HERDR = "/usr/bin/herdr-test"
        ra.run = lambda cmd, timeout=None: (calls.append(cmd) or (0, "", ""))
        try:
            import io
            from contextlib import redirect_stdout
            with redirect_stdout(io.StringIO()):
                rc = ra._rename_session_cmd(["w4:p1", title])
        finally:
            ra.snapshot, ra.run, ra.HERDR = orig
        return rc, calls

    def test_phone_rename_updates_an_existing_herdr_label_only(self):
        path = self.write_pi("w/--h--/rn.jsonl", _pi_session(
            1_800_000_000, "Audit the capacity adapter math"))
        sys.modules["tendril_titles"] = tt
        rc, calls = self._rename(self._snap(path, label="Old label"),
                                 "New name")
        self.assertEqual(rc, 0)
        self.assertIn(["/usr/bin/herdr-test", "pane", "rename", "w4:p1",
                       "New name"], calls)
        rc, calls = self._rename(self._snap(path), "Second name")
        self.assertEqual(rc, 0)
        self.assertFalse([c for c in calls if "rename" in c])


class LegacyAutoNameShape(unittest.TestCase):
    def test_shape(self):
        f = tt.looks_auto_named
        self.assertTrue(f("Is the absolute path",
                          "/home/x is the absolute path, use it"))
        self.assertTrue(f("Android repository",
                          "The Android repository has no remote."))
        self.assertTrue(f("Last physical blockers",
                          "TENDRIL v0.2.1 — LAST PHYSICAL BLOCKERS ONLY"))
        self.assertFalse(f("w02-p8app", "You are lane w02-p8app"))
        self.assertFalse(f("ABYSSAL ULTIMATE", "abyssal ultimate pass"))
        self.assertFalse(f("Omarchy Ricing", "Omarchy refinement and ricing"))
        self.assertFalse(f("Fix login", "Rewrite the capacity adapter"))
        self.assertFalse(f("A" * 40, "a" * 40))
        self.assertFalse(f(None, "x"))


class PhoneLauncher(unittest.TestCase):
    def test_launcher_passes_shell_checks(self):
        sh = shutil.which("sh")
        r = subprocess.run([sh, "-n", os.path.join(REPO, "phone", "tendril")],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_rename_verb_validation(self):
        script = os.path.join(REPO, "phone", "tendril")
        for argv, expect_refuse in (
            (["rename", "w16:pA", "Hello world"], False),
            (["rename", "w16:pA", "--clear"], False),
            (["rename", "w16", "Hello"], True),
            (["rename", "w16:pA", "has 'quote'"], True),
            (["rename", "w16:pA", "x" * 49], True),
        ):
            r = subprocess.run(["/bin/sh", script,
                                "nonexistent-host-x"] + argv,
                               capture_output=True, text=True, timeout=60,
                               env={**os.environ})
            refused = r.returncode == 2 and "usage:" in (r.stdout + r.stderr)
            self.assertEqual(refused, expect_refuse,
                             "argv %r → rc=%s out=%s err=%s"
                             % (argv, r.returncode, r.stdout, r.stderr))



class Durability(TitlesTestBase):
    """v0.3.5: a known name is not lost, wherever it stands in the file,
    whatever else is written meanwhile, and never goes to another session."""

    U = "11111111-2222-4333-8444-5555555555%02x"

    def pi(self, n, first="Audit the capacity adapter math", extra=()):
        rows = [{"type": "session", "version": 3, "id": "s%d" % n,
                 "timestamp": "2026-10-01T00:00:00.000Z", "cwd": "/h"}]
        if first:
            rows.append({"type": "message", "id": "m", "timestamp":
                         "2026-10-01T00:00:01.000Z", "message":
                         {"role": "user", "content": first}})
        rows += list(extra)
        return os.path.realpath(self.write_pi(
            "w/--h--/s%d.jsonl" % n, "".join(json.dumps(r) + "\n" for r in rows)))

    def grow(self, path, size=700_000):
        row = json.dumps({"type": "message", "message": {
            "role": "assistant", "content": "x" * 2000}}) + "\n"
        with open(path, "a", encoding="utf-8") as f:
            f.write(row * (size // len(row)))

    def poll(self, agents, now=None):
        rows = [{"label": "ws", "agents": agents}]
        doc = {"workspaces": [{"agents": [{"pane_id": a["pane_id"]}
                                          for a in agents]}]}
        tt.annotate_document(doc, rows, home=self.home, cache_path=self.cache,
                             now=now)
        return [(a.get("title"), a.get("title_source"))
                for a in doc["workspaces"][0]["agents"]], doc

    def agent(self, value, pane="w1:p1", harness="pi", kind="path"):
        return {"agent": harness, "pane_id": pane,
                "agent_session": {"kind": kind, "value": value}}

    def test_a_name_given_mid_session_outlives_what_is_written_after_it(self):
        path = self.pi(1)
        self.grow(path)
        with open(path, "a") as f:
            f.write(json.dumps({"type": "session_info", "id": "n", "name":
                                "Ledger rescue", "timestamp":
                                "2026-10-01T01:00:00.000Z"}) + "\n")
        a = self.agent(path)
        self.assertEqual(self.poll([a])[0], [("Ledger rescue", "native")])
        self.grow(path)
        self.assertEqual(self.poll([a])[0], [("Ledger rescue", "native")])
        # and to a host that never saw it before: the ends alone do not hold it
        for n in ("session-names.json", os.path.basename(self.cache)):
            p = os.path.join(os.path.dirname(self.cache), n)
            if os.path.exists(p):
                os.unlink(p)
        self.assertEqual(self.poll([a])[0], [("Ledger rescue", "native")])

    def test_a_manual_name_of_a_claude_session_survives_its_growth(self):
        """39 of 60 real transcripts begin with a row that has no time. The
        pin fell back to the file's mtime, and the name died with the next line."""
        u = self.U % 1
        p = self.write_claude(u, [{"type": "session-owner"}, {
            "type": "user", "timestamp": "2026-10-01T00:00:00.000Z",
            "message": {"role": "user", "content": "Fix the flaky ledger tests"}}])
        a = self.agent(u, harness="claude", kind="id")
        os.utime(p, (1_800_000_000, 1_800_000_000))
        old, tt.CACHE_FILE = tt.CACHE_FILE, self.cache
        try:
            self.assertTrue(tt.rename_session("w1:p1", "Mine", agent=a,
                                              home=self.home)[0])
        finally:
            tt.CACHE_FILE = old
        os.utime(p, (1_800_009_000, 1_800_009_000))
        self.assertEqual(self.poll([a])[0], [("Mine", "manual")])

    def test_a_poll_never_writes_over_a_rename_made_meanwhile(self):
        path = self.pi(2)
        a = self.agent(path)
        real = tt.resolve_agent
        old, tt.CACHE_FILE = tt.CACHE_FILE, self.cache

        def slow(*args, **kw):
            out = real(*args, **kw)
            tt.rename_session("w1:p1", "By hand", agent=a, home=self.home)
            return out
        tt.resolve_agent = slow
        try:
            self.poll([a])
        finally:
            tt.resolve_agent, tt.CACHE_FILE = real, old
        self.assertEqual(self.poll([a])[0], [("By hand", "manual")])

    def test_a_missing_file_a_failure_and_no_time_left_cost_no_name(self):
        path = self.pi(3)
        a = self.agent(path)
        want = [("Audit the capacity adapter math", "instruction")]
        self.assertEqual(self.poll([a])[0], want)
        os.rename(path, path + ".away")
        self.assertEqual(self.poll([a])[0], want)
        os.rename(path + ".away", path)
        real, budget = tt.resolve_agent, tt.RESOLVE_BUDGET_S
        tt.resolve_agent = lambda *x, **k: 1 / 0
        try:
            self.assertEqual(self.poll([a])[0], want)
        finally:
            tt.resolve_agent = real
        tt.RESOLVE_BUDGET_S = -1
        try:
            self.assertEqual(self.poll([a])[0], want)
        finally:
            tt.RESOLVE_BUDGET_S = budget

    def test_a_reset_name_stays_reset(self):
        path = self.pi(4, first="hi")
        a = self.agent(path)
        old, tt.CACHE_FILE = tt.CACHE_FILE, self.cache
        try:
            tt.rename_session("w1:p1", "Mine", agent=a, home=self.home)
            self.assertEqual(self.poll([a])[0], [("Mine", "manual")])
            tt.rename_session("w1:p1", None, agent=a, home=self.home)
        finally:
            tt.CACHE_FILE = old
        self.assertEqual(self.poll([a])[0], [("ws · Pi", "workspace")])

    def test_a_damaged_cache_is_kept_aside_not_written_over(self):
        path = self.pi(5)
        with open(self.cache, "w") as f:
            f.write('{"titles": {"cut off')
        self.poll([self.agent(path)])
        d = os.path.dirname(self.cache)
        self.assertTrue([n for n in os.listdir(d) if ".corrupt-" in n])
        self.assertTrue(tt.load_cache(self.cache))

    def test_the_task_names_the_session_as_soon_as_it_is_there(self):
        path = self.pi(6, first="hi")
        a = self.agent(path)
        self.assertEqual(self.poll([a])[0][0][1], "workspace")
        with open(path, "a") as f:
            f.write(json.dumps({"type": "message", "message": {
                "role": "user", "content": "Rebuild the search index"}}) + "\n")
        self.assertEqual(self.poll([a])[0],
                         [("Rebuild the search index", "instruction")])

    def test_a_session_pi_has_not_written_yet_is_named_from_its_prompt(self):
        path = os.path.join(os.path.realpath(self.home), "s", "new.jsonl")
        a = self.agent(path)
        self.assertEqual(self.poll([a])[0][0][1], "workspace")
        left = tt._first_prompt_file(path, self.home)
        os.makedirs(os.path.dirname(left), exist_ok=True)
        with open(left, "w") as f:
            json.dump({"turns": ["Rebuild the search index"]}, f)
        want = [("Rebuild the search index", "instruction")]
        self.assertEqual(self.poll([a])[0], want)
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            f.write(json.dumps({"type": "session", "id": "x", "timestamp":
                                "2026-10-01T00:00:00.000Z"}) + "\n")
        self.assertEqual(self.poll([a])[0], want)

    def test_evidence_in_other_shapes(self):
        for text, want in (
                ("# TENDRIL LINK — P0 CONNECTIVITY RECOVERY", "Connectivity recovery"),
                ("You are w01-a1-entry, a worker lane of TENDRIL Wave 01", "TENDRIL w01-a1-entry"),
                ("Read docs/wave-01/tasks/g1-shell-core.md and execute it", "Read g1-shell-core"),
                ("Where is the actual project manifest or state file?", "Project manifest"),
                ("Is the path right? Fix the APK staging race", "Fix the APK staging race")):
            self.assertEqual(tt.derive_from_turns([text])[0], want)
        for text in ("hi", "Reply with exactly: OK", "/model", '{"method":"x"}', "ok"):
            self.assertEqual(tt.derive_from_turns([text]), (None, 0), text)
        long = tt.derive_from_turns(["# " + "Reconciliation of international ledgers " * 9])[0]
        self.assertLessEqual(len(long), 40)

    def test_codex_sessions_are_named_from_their_rollouts(self):
        u = self.U % 7
        d = os.path.join(self.home, ".codex", "sessions", "2026", "10", "01")
        os.makedirs(d)
        with open(os.path.join(d, "rollout-2026-10-01T00-00-00-%s.jsonl" % u), "w") as f:
            for text in ("<environment_context>x", "Migrate the billing webhooks"):
                f.write(json.dumps({"type": "response_item", "payload": {
                    "type": "message", "role": "user",
                    "content": [{"type": "input_text", "text": text}]}}) + "\n")
        a = self.agent(u, harness="codex", kind="id")
        self.assertEqual(self.poll([a])[0],
                         [("Migrate the billing webhooks", "instruction")])

    def test_256_sessions_keep_their_own_names_in_any_order(self):
        jobs = ("ledger", "search", "billing", "parser", "image", "release")
        agents = [self.agent(self.pi(100 + i, "Repair %s module number%d"
                                     % (jobs[i % 6], i)), "w%d:p%d" % (i // 40, i))
                  for i in range(256)]
        t0 = time.monotonic()
        first, doc = self.poll(agents)
        took = time.monotonic() - t0
        self.assertEqual(len(set(first)), 256)
        self.assertTrue(all("number%d" % i in t for i, (t, _s) in enumerate(first)))
        sids = [a["sid"] for a in doc["workspaces"][0]["agents"]]
        self.assertEqual(len(set(sids)), 256)
        # moved to other panes, listed backwards: the session has the name
        moved = [dict(a, pane_id="w9:p%d" % i) for i, a in enumerate(agents)][::-1]
        t0 = time.monotonic()
        again, doc2 = self.poll(moved)
        self.assertEqual(again, first[::-1])
        self.assertEqual([a["sid"] for a in doc2["workspaces"][0]["agents"]], sids[::-1])
        print("256 titles: first poll %.2f s, next %.2f s" % (took, time.monotonic() - t0))
        # another session in a known pane has nothing of the one before it
        other = self.agent(self.pi(999, "hi"), agents[0]["pane_id"])
        self.assertEqual(self.poll([other])[0], [("ws · Pi", "workspace")])


if __name__ == "__main__":
    unittest.main()
