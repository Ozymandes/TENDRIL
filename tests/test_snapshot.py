"""LIVE MAP snapshot: `remote-agents snapshot` + phone launcher plumbing.

The document is the read-only mirror TENDRIL Link's map renders (schema v3,
documented in the app's Topology.kt). Contract points under test here:
- the v1 fields unchanged (never cwd/terminal titles/sessions), plus the
  v2 `harness` tag, and the v3 top-level `capabilities` marker;
- status vocabulary collapses to working/blocked/done/idle else "unknown";
- stdout carries the ONE JSON line or NOTHING (reason on stderr, exit 1);
- phone/tendril snapshot dials plain BatchMode SSH, never Mosh, no TTY;
- the whole wire document stays ≤ 64 KB (contract §0) and the optional
  capacity/schedule sections follow the hook tuple contract.
"""
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(REPO, "bin", "remote-agents")
LAUNCHER = os.path.join(REPO, "phone", "tendril")

# RC2 connection reuse (mirrors phone/tendril): see tests/test_phone_verbs.py.
CM = "-o ControlMaster=auto -o ControlPath=~/.ssh/tendril-cm-%C"
BATCH_CM = CM + " -o ControlPersist=120 -o ConnectionAttempts=1"


def load_cli():
    loader = SourceFileLoader("remote_agents_snapshot", CLI)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


ra = load_cli()

AGENTS = [
    {"pane_id": "w15:p1", "workspace_id": "w15", "tab_id": "w15:t1",
     "agent": "pi", "agent_status": "working", "focused": True,
     "cwd": "/home/u/Projects/tendril", "foreground_cwd": "/home/u/secret",
     "agent_session": "pi-s1", "terminal_title": "pi secret title"},
    {"pane_id": "w15:p2", "workspace_id": "w15", "tab_id": "w15:t2",
     "agent": "claude", "agent_status": "weird-status", "focused": False,
     "cwd": "/home/u/claude-project", "agent_session": "cl-s1",
     "terminal_title": "claude secret title"},
]

SNAPSHOT = {"result": {"snapshot": {
    "workspaces": [
        {"workspace_id": "w15", "label": "tendril", "number": 3,
         "focused": True, "active_tab_id": "w15:t1"},
        {"workspace_id": "wK", "label": "kindle-notes", "number": 9,
         "focused": False, "active_tab_id": "wK:t1",
         "agent_status": "idle", "agent_session": "ws-session",
         "terminal_title": "ws title", "cwd": "/home/u/ws-secret"},
    ],
    "panes": [
        {"pane_id": "w15:p1", "tab_id": "w15:t1",
         "cwd": "/home/u/pane-secret", "foreground_cwd": "/home/u/pane-secret",
         "agent": "pi", "agent_status": "working",
         "agent_session": "pane-session", "terminal_title": "pane title"},
    ],
    "agents": AGENTS,
    "focused_pane_id": "w15:p1",
    "focused_tab_id": "w15:t1",
}}}

DOC_KEYS = {"version", "host", "generated_at", "focused_workspace",
            "focused_pane", "workspaces", "capabilities", "health", "etag"}
WS_KEYS = {"id", "label", "number", "focused", "agents"}
AGENT_KEYS = {"pane_id", "tab_id", "agent", "status", "focused",
              "harness", "prompt_ready",
              "title", "title_source",  # §11 session titles (additive)
              # v0.3.1 (optional, user-approved): cwd arrives only when a
              # source had one; both fields appear together or not at all.
              "cwd", "cwd_source"}


class SnapshotCommand(unittest.TestCase):
    """main(["snapshot"]) with the herdr client fully faked."""

    def setUp(self):
        self.out = io.StringIO()
        self.err = io.StringIO()
        self.run_calls = []

    def fake_run(self, snapshot_envelope):
        def run(args, timeout=6):
            self.run_calls.append(list(args))
            if args[1:] == ["api", "snapshot"]:
                if snapshot_envelope is None:
                    return 1, "", "herdr: connection refused"
                return 0, json.dumps(snapshot_envelope), ""
            return 0, "status: running\nendpoint_compatible: yes\n", ""
        return run

    def main(self, argv, envelope=SNAPSHOT, herdr="herdr"):
        ctx = [
            mock.patch.object(ra, "HERDR", herdr),
            mock.patch.object(ra, "HOST_LABEL", "testhost"),
            mock.patch.object(ra, "run", self.fake_run(envelope)),
            mock.patch.object(ra.sys, "argv", ["remote-agents"] + argv),
            mock.patch.object(ra.sys, "stdout", self.out),
            mock.patch.object(ra.sys, "stderr", self.err),
        ]
        if ra.tendril_telemetry is not None:
            # keep the telemetry cache out of the developer's real ~/.cache
            ctx.append(mock.patch.object(ra.tendril_telemetry, "CACHE_FILE",
                                         os.path.join(tempfile.mkdtemp(
                                             prefix="tendril-snap-cache-"),
                                             "telemetry-v2.json")))
        # the sibling capacity/schedule hooks are other modules' territory:
        # pin them ABSENT (None makes `import` raise) so these tests assert
        # the exact base document regardless of what is installed.
        ctx.append(mock.patch.dict(sys.modules,
                                   {"tendril_capacity": None,
                                    "tendril_schedule": None}))
        for c in ctx:
            c.start()
        try:
            with mock.patch.object(ra.time, "time", return_value=1760000000.4):
                return ra.main()
        finally:
            for c in reversed(ctx):
                c.stop()

    def doc(self):
        lines = self.out.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1, "exactly ONE line of output")
        return json.loads(lines[0])

    def test_schema_v3_exact_shape(self):
        self.assertEqual(self.main(["snapshot"]), 0)
        doc = self.doc()
        self.assertEqual(set(doc), DOC_KEYS)
        self.assertEqual(doc["version"], 3)
        self.assertIsInstance(doc["capabilities"], list)
        self.assertIn("subagents", doc["capabilities"])
        self.assertEqual(doc["host"], "testhost")
        self.assertEqual(doc["generated_at"], 1760000000)
        self.assertIsInstance(doc["generated_at"], int)
        self.assertEqual(doc["focused_workspace"], "w15")
        self.assertEqual(doc["focused_pane"], "w15:p1")
        self.assertEqual(len(doc["workspaces"]), 2)
        for ws in doc["workspaces"]:
            self.assertEqual(set(ws), WS_KEYS)
            for a in ws["agents"]:
                self.assertEqual(set(a), AGENT_KEYS)

    def test_agent_fields_are_projected_and_status_vocabulary(self):
        self.assertEqual(self.main(["snapshot"]), 0)
        agents = self.doc()["workspaces"][0]["agents"]
        self.assertEqual(agents, [
            {"pane_id": "w15:p1", "tab_id": "w15:t1", "agent": "pi",
             "status": "working", "focused": True, "harness": "pi",
             "prompt_ready": False,
             "cwd": "/home/u/Projects/tendril", "cwd_source": "pane",
             "title": "tendril \u00b7 Pi", "title_source": "workspace"},
            {"pane_id": "w15:p2", "tab_id": "w15:t2", "agent": "claude",
             "status": "unknown", "focused": False, "harness": "claude",
             "prompt_ready": False,
             "cwd": "/home/u/claude-project", "cwd_source": "pane",
             "title": "tendril \u00b7 Claude", "title_source": "workspace"},
        ])

    def test_never_leaks_titles_or_sessions_cwd_is_the_v031_exception(self):
        self.assertEqual(self.main(["snapshot"]), 0)
        text = self.out.getvalue()
        # §11: a resolved session title is AUTHORED/locally-derived wire
        # data (CONTRACT-0.2.md §8); terminal titles (content-derived), the
        # agent_session mapping and every secret-shaped value stay banned.
        # v0.3.1 (user-approved 2026-11-07) narrows the no-cwd invariant to
        # ONE sanitized per-session field pair: "secret" still never appears,
        # which proves foreground_cwd (/home/u/secret), the pane-only cwd
        # (/home/u/pane-secret) and the agent-less workspace cwd
        # (/home/u/ws-secret) never leak — only the agent rows' own cwd does.
        for needle in ("terminal_title", "agent_session", "secret"):
            self.assertNotIn(needle, text)
        doc = self.doc()
        agents = doc["workspaces"][0]["agents"]
        self.assertEqual(agents[0]["cwd"], "/home/u/Projects/tendril")
        self.assertEqual(agents[0]["cwd_source"], "pane")
        self.assertEqual(agents[1]["cwd"], "/home/u/claude-project")
        self.assertEqual(agents[1]["cwd_source"], "pane")
        self.assertIn("session_cwd", doc["capabilities"])

    def test_workspaces_in_selector_order(self):
        self.assertEqual(self.main(["snapshot"]), 0)
        doc = self.doc()
        # a resolved herdr binary, as on a real host (CI runners have none)
        with mock.patch.object(ra, "HERDR", "/fake/herdr"), \
                mock.patch.object(ra, "run", self.fake_run(SNAPSHOT)):
            rows = ra.collect()
        self.assertEqual([w["id"] for w in doc["workspaces"]],
                         [r["id"] for r in rows])

    def test_herdr_down_exits_one_with_empty_stdout(self):
        self.assertEqual(self.main(["snapshot"], envelope=None), 1)
        self.assertEqual(self.out.getvalue(), "")
        self.assertIn("cannot reach the Herdr server", self.err.getvalue())

    def test_missing_herdr_client_exits_one_with_empty_stdout(self):
        self.assertEqual(self.main(["snapshot"], herdr=None), 1)
        self.assertEqual(self.out.getvalue(), "")
        self.assertIn("no compatible herdr", self.err.getvalue())

    def test_json_flag_is_accepted_and_identical(self):
        self.assertEqual(self.main(["snapshot", "--json"]), 0)
        first = self.out.getvalue()
        self.out.seek(0)
        self.out.truncate()
        self.assertEqual(self.main(["snapshot"]), 0)
        self.assertEqual(json.loads(first), json.loads(self.out.getvalue()))

    def test_extra_arg_is_a_usage_error(self):
        self.assertEqual(self.main(["snapshot", "w15"]), 2)
        self.assertIn("usage", self.err.getvalue())
        self.assertEqual(self.out.getvalue(), "")

    def test_snapshot_runs_headless_without_selector(self):
        # snapshot is a mode word, not a session-token position: it never
        # opens the selector, and the herdr snapshot call is what feeds it.
        self.assertEqual(self.main(["snapshot"]), 0)
        self.assertIn(["herdr", "api", "snapshot"], self.run_calls)
        self.assertEqual(self.doc()["version"], 3)

    def test_etag_is_a_stable_16hex_content_tag(self):
        self.assertEqual(self.main(["snapshot"]), 0)
        doc = self.doc()
        self.assertRegex(doc["etag"], r"^[0-9a-f]{16}$")
        # same content (generated_at excluded) -> the SAME tag
        self.out.seek(0)
        self.out.truncate()
        self.assertEqual(self.main(["snapshot"]), 0)
        self.assertEqual(self.doc()["etag"], doc["etag"])

    def test_if_none_match_on_unchanged_content_answers_tiny(self):
        self.assertEqual(self.main(["snapshot"]), 0)
        etag = self.doc()["etag"]
        self.out.seek(0)
        self.out.truncate()
        self.assertEqual(self.main(["snapshot", "--if-none-match", etag]), 0)
        doc = self.doc()
        self.assertTrue(doc["not_modified"])
        self.assertEqual(doc["etag"], etag)
        self.assertNotIn("workspaces", doc)      # the tiny reply
        self.assertLess(len(self.out.getvalue()), 400)

    def test_if_none_match_on_changed_content_answers_full(self):
        self.assertEqual(self.main(["snapshot"]), 0)
        etag = self.doc()["etag"]
        # the content changed underneath (a different herdr state):
        changed = json.loads(json.dumps(SNAPSHOT))
        changed["result"]["snapshot"]["agents"][0]["agent_status"] = "done"
        self.out.seek(0)
        self.out.truncate()
        self.assertEqual(self.main(["snapshot", "--if-none-match", etag],
                                   envelope=changed), 0)
        doc = self.doc()
        self.assertIsNone(doc.get("not_modified"))
        self.assertNotEqual(doc["etag"], etag)   # new content, new tag
        self.assertIn("workspaces", doc)

    def test_if_none_match_validates_the_etag_shape(self):
        for bad in ("ZZZ", "0123456789abcdef0", "", "0123456789ABCDEF"):
            self.err.seek(0)
            self.err.truncate(0)
            self.out.seek(0)
            self.out.truncate(0)
            self.assertEqual(self.main(["snapshot", "--if-none-match", bad]),
                             2, bad)
            self.assertEqual(self.out.getvalue(), "")   # nothing on the wire
            self.assertIn("usage", self.err.getvalue())


class SnapshotLauncher(unittest.TestCase):
    """phone/tendril snapshot end-to-end against a recording ssh stub."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tendril-snapshot-launcher-")
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self.bindir = os.path.join(self.tmp, "bin")
        os.makedirs(self.bindir)
        self.record = os.path.join(self.tmp, "calls.log")
        ssh = ("#!/bin/sh\n"
               "printf 'ssh %s\\n' \"$*\" >> \"$TENDRIL_RECORD\"\n"
               "echo 'SNAPSHOT-JSON-LINE'\n")
        with open(os.path.join(self.bindir, "ssh"), "w") as f:
            f.write(ssh)
        os.chmod(os.path.join(self.bindir, "ssh"), 0o755)

    def calls(self):
        try:
            with open(self.record) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def run_launcher(self, args, alias="testhost"):
        env = dict(os.environ)
        env["PATH"] = self.bindir + os.pathsep + env.get("PATH", "")
        env["TENDRIL_RECORD"] = self.record
        env["REMOTE_AGENTS_BIN"] = "remote-agents"
        env["HOME"] = os.path.join(self.tmp, "isolated home")
        os.makedirs(env["HOME"], exist_ok=True)
        env.pop("XDG_CONFIG_HOME", None)
        if alias is None:
            env.pop("TENDRIL_ALIAS", None)
            env.pop("AGENT_ALIAS", None)
        else:
            env["TENDRIL_ALIAS"] = alias
            env.pop("AGENT_ALIAS", None)
        return subprocess.run(["sh", LAUNCHER] + args, env=env,
                              capture_output=True, text=True, timeout=60)

    def test_snapshot_dials_default_alias_over_plain_batchmode_ssh(self):
        p = self.run_launcher(["snapshot"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls(), [
            "ssh -o BatchMode=yes -o ConnectTimeout=6 " + BATCH_CM
            + " testhost remote-agents snapshot",
        ])
        self.assertIn("SNAPSHOT-JSON-LINE", p.stdout)

    def test_explicit_alias_snapshot_respects_the_alias(self):
        p = self.run_launcher(["otherhost", "snapshot"], alias="unused")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls(), [
            "ssh -o BatchMode=yes -o ConnectTimeout=6 " + BATCH_CM
            + " otherhost remote-agents snapshot",
        ])
        self.assertNotIn("unused", " ".join(self.calls()))

    def test_snapshot_never_uses_mosh_or_a_tty(self):
        self.run_launcher(["snapshot"])
        joined = " ".join(self.calls())
        self.assertNotIn("mosh", joined)
        self.assertNotIn("-t", joined.split("ssh ")[1].split(" testhost")[0])

    def test_snapshot_without_alias_fails_fast(self):
        p = self.run_launcher(["snapshot"], alias=None)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.calls(), [])
        self.assertIn("usage", p.stdout + p.stderr)

    def test_snapshot_rejects_dash_alias_without_connecting(self):
        p = self.run_launcher(["-x", "snapshot"])
        self.assertEqual(p.returncode, 2)
        self.assertEqual(self.calls(), [])
        self.assertIn("not an SSH alias", p.stdout + p.stderr)


class DocCap(unittest.TestCase):
    """Contract §0: the whole wire document stays ≤ 64 KB, and shrinking it
    never touches the v1 agent/workspace fields."""

    V1 = ("pane_id", "tab_id", "agent", "status", "focused", "harness")

    def build(self, n):
        ws = {"id": "w1", "label": "lab", "number": 1, "focused": True,
              "agents": []}
        for i in range(n):
            ws["agents"].append({
                "pane_id": "w1:p%d" % i, "tab_id": "w1:t%d" % i,
                "agent": "pi", "status": "working", "focused": i == 0,
                "harness": "pi",
                "model": "m" * 40, "provider": "p" * 40, "effort": "high",
                "started_at": 1, "context_tokens": 1, "output_tokens": 1,
                "cost_usd": 0.0, "tool": "bash", "tool_started_at": 2,
                "activity": "a" * 3000, "trail": "PRTPRTPRTPRT",
                "phase": "thinking",
                "last_event": {"kind": "reply", "at": 3},
                "events": [{"kind": "reply", "at": t} for t in range(12)],
                "children": [{"id": "%08x" % j, "kind": "subagent",
                              "harness": "pi", "status": "done",
                              "name": "worker"} for j in range(8)],
            })
        return {"version": 3, "host": "h", "generated_at": 1,
                "focused_workspace": "w1", "focused_pane": "w1:p0",
                "workspaces": [ws], "capabilities": ["subagents"]}

    def test_oversized_document_is_capped_and_keeps_v1_fields(self):
        doc = self.build(40)
        self.assertGreater(ra._doc_bytes(doc), ra._SNAPSHOT_MAX_BYTES)
        ra._enforce_doc_cap(doc)
        self.assertLessEqual(ra._doc_bytes(doc), ra._SNAPSHOT_MAX_BYTES)
        for key in ("version", "host", "generated_at", "focused_workspace",
                    "focused_pane", "workspaces", "capabilities"):
            self.assertIn(key, doc)
        for ws in doc["workspaces"]:
            self.assertTrue(WS_KEYS <= set(ws))
            for a in ws["agents"]:
                for k in self.V1:
                    self.assertIn(k, a)

    def test_document_under_the_cap_is_untouched(self):
        doc = self.build(2)
        before = json.dumps(doc, sort_keys=True)
        ra._enforce_doc_cap(doc)
        self.assertEqual(json.dumps(doc, sort_keys=True), before)


def _fake_module(name, fn):
    m = types.ModuleType(name)
    m.snapshot_section = fn
    return m


class PromptReady(unittest.TestCase):
    """§7.3: prompt_ready = launchable harness + agent present + idle/done
    (host-computed; the phone derives Busy / Needs input / Not supported
    from status itself)."""

    def test_table(self):
        f = ra._prompt_ready
        self.assertTrue(f("idle", "pi"))
        self.assertTrue(f("done", "claude"))
        self.assertFalse(f("working", "pi"))       # busy
        self.assertFalse(f("blocked", "pi"))       # needs input
        self.assertFalse(f("unknown", "pi"))
        self.assertFalse(f("idle", "tcsh"))        # not a launchable harness


class OptionalSections(unittest.TestCase):
    """Contract §1 hook signature: tendril_capacity.snapshot_section(
    budget_s) and tendril_schedule.snapshot_section() return
    (section_dict | None, capability_string). Absence, failure or an empty
    section omits BOTH the section and the capability."""

    def call(self, cap="absent", sched="absent", health="absent",
            usage="absent"):
        # NOTE: sibling modules may be importable depending on ambient
        # sys.path (other test files insert REPO/bin), so every case pins
        # ALL module slots explicitly: None makes `import` raise. Every
        # hook must be pinned — an unpinned slot would read the REAL host
        # cache/HOME and make these tests non-hermetic (usage added in
        # v0.3.1 alongside capacity/schedule/health).
        mods = {}
        for key, val in (("tendril_capacity", cap), ("tendril_schedule",
                                                     sched),
                         ("tendril_health", health),
                         ("tendril_usage", usage)):
            if val == "absent" or val is None:
                mods[key] = None            # `import` raises ImportError
            else:
                mods[key] = _fake_module(key, val)
        with mock.patch.dict(sys.modules, mods):
            return ra._optional_sections()

    def test_absent_hooks_omit_sections_and_capabilities(self):
        self.assertEqual(self.call(), ({}, []))
        self.assertEqual(self.call(sched=None), ({}, []))
        self.assertEqual(self.call(cap=None), ({}, []))

    def test_tuple_contract_registers_section_and_capability(self):
        sec = {"generated_at": 1, "providers": []}
        extra, caps = self.call(cap=lambda budget_s=1.0, discovered=None: (sec, "capacity"))
        self.assertEqual(extra, {"capacity": sec})
        self.assertEqual(caps, ["capacity"])

    def test_active_provider_hints_reach_capacity_discovery(self):
        seen = []

        def capacity(budget_s=1.0, discovered=None):
            seen.extend(discovered or [])
            return {"generated_at": 1, "providers": []}, "capacity"

        hint = {"provider": "openai", "model": "gpt-5.6-sol",
                "harness": "pi", "source": "active_sessions"}
        with mock.patch.dict(sys.modules, {
                "tendril_capacity": _fake_module("tendril_capacity", capacity),
                "tendril_schedule": None, "tendril_health": None,
                "tendril_usage": None}):
            extra, caps = ra._optional_sections(provider_hints=[hint])
        self.assertEqual(seen, [hint])
        self.assertEqual(caps, ["capacity"])
        self.assertIn("capacity", extra)

    def test_none_section_registers_nothing(self):
        self.assertEqual(self.call(cap=lambda budget_s=1.0, discovered=None: (None,
                                                             "capacity")),
                         ({}, []))

    def test_empty_section_registers_no_capability(self):
        self.assertEqual(self.call(cap=lambda budget_s=1.0, discovered=None: ({}, "capacity")),
                         ({}, []))

    def test_bare_dict_section_is_tolerated(self):
        sec = {"generated_at": 2, "providers": [{"id": "claude"}]}
        extra, caps = self.call(cap=lambda budget_s=1.0, discovered=None: sec)
        self.assertEqual(extra, {"capacity": sec})
        self.assertEqual(caps, ["capacity"])

    def test_hook_exception_is_swallown_and_does_not_block_the_sibling(self):
        def boom(budget_s=1.0, discovered=None):
            raise RuntimeError("boom")
        sec = {"available": True, "tasks": []}
        extra, caps = self.call(cap=boom,
                                sched=lambda snap=None: (sec, "schedule"))
        self.assertEqual(extra, {"schedule": sec})
        self.assertEqual(caps, ["schedule"])

    def test_snapshot_doc_embeds_hook_sections_and_capabilities(self):
        cap = ({"generated_at": 7, "providers": [{"id": "claude"}]},
               "capacity")
        sched = ({"available": True, "tasks": []}, "schedule")
        health = ({"available": True}, "health")
        usage = ({"v": 1, "window_days": 30, "generated_at": 7,
                  "tokens": {"in": 1, "out": 2, "cw": 0, "cr": 0}},
                 "usage_attribution")

        def fake_run(args, timeout=6):
            if args[1:] == ["api", "snapshot"]:
                return 0, json.dumps(SNAPSHOT), ""
            return 0, "status: running\n", ""

        with mock.patch.dict(sys.modules, {
                "tendril_capacity": _fake_module("tendril_capacity",
                                                 lambda budget_s=1.0, discovered=None: cap),
                "tendril_schedule": _fake_module("tendril_schedule",
                                                 lambda snap=None: sched),
                "tendril_health": _fake_module("tendril_health",
                                               lambda: health),
                "tendril_usage": _fake_module("tendril_usage",
                                              lambda snap=None: usage)}), \
             mock.patch.object(ra, "HERDR", "herdr"), \
             mock.patch.object(ra, "HOST_LABEL", "testhost"), \
             mock.patch.object(ra, "run", fake_run):
            doc, code = ra._snapshot_doc()
        self.assertEqual(code, 0)
        self.assertEqual(doc["capacity"]["generated_at"], 7)
        self.assertEqual(doc["schedule"], {"available": True, "tasks": []})
        self.assertEqual(doc["health"], {"available": True})
        self.assertEqual(doc["usage"]["tokens"],
                         {"in": 1, "out": 2, "cw": 0, "cr": 0})
        self.assertEqual(doc["capabilities"],
                         # both sides: session_cwd (cwd pair present) AND
                         # usage_attribution (the usage section attached);
                         # order follows the merged assembler: base,
                         # session_cwd, optional sections, titles last
                         ["subagents", "etag", "session_cwd", "capacity",
                          "schedule", "health", "usage_attribution",
                          "titles", "wide"])
        self.assertLessEqual(ra._doc_bytes(doc), ra._SNAPSHOT_MAX_BYTES)

    def test_capacity_refresh_token_is_last_and_only_when_supported(self):
        def fake_run(args, timeout=6):
            if args[1:] == ["api", "snapshot"]:
                return 0, json.dumps(SNAPSHOT), ""
            return 0, "status: running\n", ""

        def section(budget_s=1.0, discovered=None):
            return {"generated_at": 1, "providers": []}, "capacity"

        for supported in (True, False):
            mod = _fake_module("tendril_capacity", section)
            if supported:
                mod.refresh_section = lambda: {}
            with mock.patch.dict(sys.modules, {
                    "tendril_capacity": mod, "tendril_schedule": None,
                    "tendril_health": None, "tendril_usage": None}), \
                 mock.patch.object(ra, "HERDR", "herdr"), \
                 mock.patch.object(ra, "HOST_LABEL", "testhost"), \
                 mock.patch.object(ra, "run", fake_run):
                doc, _ = ra._snapshot_doc()
            caps = doc["capabilities"]
            self.assertEqual("capacity_refresh" in caps, supported)
            if supported:
                self.assertEqual(caps[-3:], ["titles", "capacity_refresh", "wide"])

    def test_failed_refresh_is_an_error_not_an_empty_provider_list(self):
        def boom():
            raise RuntimeError("boom")
        mod = _fake_module("tendril_capacity", boom)
        mod.refresh_section = boom
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(sys.modules, {"tendril_capacity": mod}), \
             mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = ra._capacity_cmd(["--refresh", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("refresh failed", err.getvalue())

    def test_hook_failure_omits_the_section_from_the_doc(self):
        def boom(budget_s=1.0, discovered=None):
            raise RuntimeError("boom")

        def fake_run(args, timeout=6):
            if args[1:] == ["api", "snapshot"]:
                return 0, json.dumps(SNAPSHOT), ""
            return 0, "status: running\n", ""

        with mock.patch.dict(sys.modules, {
                "tendril_capacity": _fake_module("tendril_capacity", boom),
                "tendril_schedule": None,
                "tendril_health": None,
                "tendril_usage": None}), \
             mock.patch.object(ra, "HERDR", "herdr"), \
             mock.patch.object(ra, "HOST_LABEL", "testhost"), \
             mock.patch.object(ra, "run", fake_run):
            doc, code = ra._snapshot_doc()
        self.assertEqual(code, 0)
        self.assertNotIn("capacity", doc)
        self.assertNotIn("schedule", doc)
        self.assertNotIn("health", doc)
        self.assertEqual(doc["capabilities"], ["subagents", "etag", "session_cwd", "titles", "wide"])



class WideSnapshot(unittest.TestCase):
    """v0.3.5: the whole population reaches the phone, whatever its size."""

    def doc(self, n, per=40):
        import random
        rnd = random.Random(7)
        words = [w.strip(".,") for w in (__doc__ or "x").split()] + ["ledger", "parser"]

        def agent(i):
            say = lambda k: " ".join(rnd.choice(words) for _ in range(k))
            return {"pane_id": "w%d:p%d" % (i // per, i), "tab_id": "w%d:t%d" % (i // per, i),
                    "agent": "pi", "harness": "pi", "focused": False, "prompt_ready": True,
                    "status": ("working", "idle", "done", "blocked")[i % 4],
                    "sid": "%012x" % rnd.getrandbits(48), "title": (say(5) + " %d" % i)[-48:],
                    "title_source": "instruction", "model": "claude-opus-5-6",
                    "provider": "claude", "effort": "medium", "started_at": 1_800_000_000 + i * 37,
                    "context_tokens": rnd.randrange(200_000), "output_tokens": rnd.randrange(90_000),
                    "activity": say(5)[:64], "trail": "PTTRTTEPTTRT", "cost_usd": rnd.random(),
                    "cwd": "/home/u/Projects/" + say(1) + "-%d" % i, "cwd_source": "session",
                    "events": [{"kind": "tool", "tool": "bash", "at": 1_800_000_000 + rnd.randrange(9999)} for _ in range(12)],
                    "children": [{"id": "%08x" % rnd.getrandbits(32), "name": say(2), "status": "done",
                                  "started_at": 1_800_000_000 + rnd.randrange(9999)} for _ in range(i % 5)]}
        rows = [agent(i) for i in range(n)]
        return {"version": 3, "host": "h", "generated_at": 1, "capabilities": ["etag"],
                "capacity": {"providers": []}, "schedule": {"tasks": []},
                "usage": {"sessions": [{"key": "%016x" % rnd.getrandbits(64), "tokens": {"in": rnd.randrange(10**7)}} for _ in range(min(n, 300))]},
                "workspaces": [{"id": "w%d" % w, "label": "w%d" % w, "agents": rows[w * per:(w + 1) * per]}
                               for w in range((n + per - 1) // per)]}

    def unpack(self, line):
        import base64
        import gzip
        return json.loads(gzip.decompress(base64.b64decode(json.loads(line)["gz"])))

    def test_every_session_and_name_fits_what_termux_hands_over(self):
        for n in (0, 1, 4, 32, 33, 64, 128, 256, 1000):
            doc = self.doc(n)
            want = [(a["pane_id"], a["title"], a["status"], a["sid"])
                    for w in doc["workspaces"] for a in w["agents"]]
            t0 = time.monotonic()
            line = ra._fit_wide(doc)
            took = time.monotonic() - t0
            got = self.unpack(line)
            self.assertLessEqual(len(line), 100 * 1024)
            self.assertEqual([(a["pane_id"], a["title"], a["status"], a["sid"])
                              for w in got["workspaces"] for a in w["agents"]], want)
            self.assertIn("capacity", got)
            self.assertIn("schedule", got)
            if n <= 128:
                self.assertNotIn("shed", got, n)
            print("%4d sessions: %6d B plain, %5d B on the wire, %.2f s, shed %s"
                  % (n, len(json.dumps(got)), len(line), took, got.get("shed", [])))

    def test_the_phones_own_fixture(self):
        """TENDRIL_WIRE_OUT=<file> writes this host's answer for 256 sessions:
        the Android tests read it (app/src/test/resources/wire)."""
        d = self.doc(256)
        for w in d["workspaces"]:
            w["label"] = "space " + w["id"][1:]
            for a in w["agents"]:
                for c in a["children"]:
                    c["harness"] = "pi"
        d.update(generated_at=1_800_020_000, etag="0123456789abcdef",
                 capabilities=["etag", "titles", "wide"])
        line = ra._fit_wide(d)
        self.assertEqual(sum(len(w["agents"]) for w in self.unpack(line)["workspaces"]), 256)
        if os.environ.get("TENDRIL_WIRE_OUT"):
            with open(os.environ["TENDRIL_WIRE_OUT"], "w") as f:
                f.write(line + "\n")

    def test_the_verb_packs_answers_unchanged_and_says_what_plain_left_out(self):
        big = self.doc(256)
        with mock.patch.object(ra, "_snapshot_doc", lambda cap=True: (json.loads(json.dumps(big)), 0)):
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                self.assertEqual(ra.main_args(["snapshot", "--wide"]) if hasattr(ra, "main_args")
                                 else ra._snapshot_cmd(wide=True), 0)
            etag = self.unpack(out.getvalue())["etag"]
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                ra._snapshot_cmd(if_none_match=etag, wide=True)
            self.assertTrue(json.loads(out.getvalue())["not_modified"])

        def fake_run(args, timeout=6):
            if args[1:] == ["api", "snapshot"]:
                snap = json.loads(json.dumps(SNAPSHOT))
                body = snap["result"]["snapshot"]
                one = body["agents"][0]
                body["agents"] = [dict(one, pane_id="%s:p%d" % (one["workspace_id"], i), cwd="/home/u/" + "d%d" % i * 60) for i in range(256)]
                return 0, json.dumps(snap), ""
            return 0, "status: running\n", ""
        with mock.patch.object(ra, "HERDR", "herdr"), mock.patch.object(ra, "run", fake_run):
            plain, _ = ra._snapshot_doc()
            wide, _ = ra._snapshot_doc(cap=False)
        self.assertEqual(plain["shed"], ["plain"])
        self.assertNotIn("shed", wide)
        for doc in (plain, wide):
            self.assertEqual(sum(len(w["agents"]) for w in doc["workspaces"]), 256)


if __name__ == "__main__":
    unittest.main()
