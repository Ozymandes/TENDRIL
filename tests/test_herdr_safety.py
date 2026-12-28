"""v0.3.1 P0 — the herdr lifecycle invariant, regression-tested.

INVARIANT: TENDRIL never terminates a running Herdr server — not on a
stale or matching started_by marker, not on a version or protocol
mismatch, not from any recovery/heal/guardian/upgrade/scheduler or phone
request. `start` only revives when nothing answers; `restart` refuses
non-destructively while one answers; `stop` is a human-only gated act.

All tests mock run/popen/starter/stopper — no real herdr subprocess is
ever spawned (the suite guard in tests/herdr_guard.py backs that up).
The source scan pins the stop argv to its single gated site in bin/.
"""
import importlib.util
import inspect
import json
import os
import re
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(REPO, "bin")
HEALTH = os.path.join(BIN, "tendril_health.py")
CLI = os.path.join(BIN, "remote-agents")

NOW = 1_800_000_000.0


def load_mod(name, path):
    loader = SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


th = load_mod("tendril_health_safety", HEALTH)


class FakeClock:
    def __init__(self, start=NOW):
        self.t = float(start)

    def epoch(self):
        return self.t

    def mono(self):
        return self.t

    def sleep(self, d):
        self.t += float(d)


def probe_of(seq, version="0.9.5"):
    """probe() popping canned (state, version, protocol_ok) triples; the
    last canned triple repeats once the sequence runs dry."""
    seq = list(seq)
    last = seq[-1] if seq else ("down", None, None)

    def probe():
        return seq.pop(0) if seq else last
    return probe


class SafetyBase(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tendril-safety-")
        self.p = th.paths(self.home)
        self.clock = FakeClock()
        self.started, self.stops, self.runs = [], [], []

    def state(self):
        doc, _err = th.load_state(self.p["state"])
        return doc

    def verb(self, verb, probe=None, starter=None, stopper=None, api=None,
             client_version=None, gate=None, herdr="/fake/herdr"):
        started, stops = self.started, self.stops

        def default_starter():
            started.append(self.clock.t)
            return True, None
        starter = starter or default_starter
        if stopper is None:
            def stopper():
                stops.append(1)
                return True
        if api is None:
            api = lambda: True
        elif isinstance(api, list):
            seq = list(api)
            api = lambda: (seq.pop(0) if seq else seq[-1]) if seq else True
        return th.herdr_verb(verb, host="omarchy", herdr=herdr,
                             run=lambda a, t: (self.runs.append(a), 0, "", "")
                             [1:],
                             home=self.home,
                             probe=probe if probe is not None
                             else probe_of([]),
                             api=api,
                             starter=starter, stopper=stopper,
                             epoch=self.clock.epoch, mono=self.clock.mono,
                             sleep=self.clock.sleep,
                             client_version=client_version,
                             gate=gate)


# ----------------------------------------------- the invariant: no auto-stop
class NoAutoStopOnMismatch(SafetyBase):
    """Any mismatch — ownership marker, version gap, protocol verdict —
    must end in a refusal with the human instruction. Never a stop."""

    def assert_refusal(self, doc, started_max=0):
        self.assertFalse(doc["ok"])
        self.assertEqual(doc["error"], th.E_MISMATCH)
        self.assertEqual(doc["herdr"], {"state": "running"})
        self.assertEqual(doc["fix"], th.E_MISMATCH_FIX)
        self.assertEqual(self.stops, [], "a stop was attempted!")
        self.assertLessEqual(len(self.started), started_max)
        self.assertFalse(os.path.isfile(self.p["guard"]))

    def test_stale_tendril_marker_restart_never_stops(self):
        # THE INCIDENT: a stale started_by=tendril (Oct 13) marker in a
        # reachable state file + any mismatch must NOT authorize a stop
        th.save_state(self.p["state"], {"started_by": "tendril",
                                        "started_at": 123})
        doc = self.verb("restart", probe=probe_of(
            [("running", "0.8.2", False)]))
        self.assert_refusal(doc)
        # the marker is left untouched: it authorizes nothing, so there
        # is nothing to scrub
        self.assertEqual(self.state().get("started_by"), "tendril")

    def test_stale_tendril_marker_start_never_stops(self):
        th.save_state(self.p["state"], {"started_by": "tendril",
                                        "started_at": 123})
        doc = self.verb("start", probe=probe_of(
            [("running", "0.8.2", False)]))
        self.assert_refusal(doc)

    def test_version_mismatch_0_8_2_client_vs_0_9_5_server(self):
        # the incident's binary story: /usr/bin/herdr 0.8.2 facing the
        # live 0.9.5 server through the inherited socket
        doc = self.verb("restart", client_version="0.8.2",
                        probe=probe_of([("running", "0.9.5", None)]))
        self.assert_refusal(doc)
        doc = self.verb("start", client_version="0.8.2",
                        probe=probe_of([("running", "0.9.5", None)]))
        self.assert_refusal(doc)

    def test_protocol_incompatible_server_is_never_stopped(self):
        doc = self.verb("restart", probe=probe_of(
            [("running", "0.9.5", False)]))
        self.assert_refusal(doc)
        doc = self.verb("start", probe=probe_of(
            [("running", "0.9.5", False)]))
        self.assert_refusal(doc)

    def test_foreign_mismatched_server_refused_with_instruction(self):
        # no marker at all — same refusal shape as the owned case now
        doc = self.verb("restart", probe=probe_of(
            [("running", "0.8.2", False)]))
        self.assert_refusal(doc)

    def test_mismatch_start_clears_guard_but_touches_nothing_else(self):
        self.touch("guard")
        doc = self.verb("start", probe=probe_of(
            [("running", "0.8.2", False)]))
        self.assert_refusal(doc)
        self.assertFalse(os.path.isfile(self.p["guard"]),
                        "start still clears the guard first")

    def touch(self, name):
        th._atomic_write(self.p[name], b"x")


class RunningCompatibleNeverTouched(SafetyBase):
    """An active, unrelated workspace/pane behind a compatible server:
    start reports running without starting anything; restart refuses."""

    def test_start_reports_running_without_touching(self):
        doc = self.verb("start", probe=probe_of(
            [("running", "0.9.5", True)]), api=lambda: True)
        self.assertEqual(doc, {"ok": True, "herdr": {"state": "running"}})
        self.assertEqual(self.started, [])
        self.assertEqual(self.stops, [])

    def test_restart_refused_non_destructively(self):
        doc = self.verb("restart", probe=probe_of(
            [("running", "0.9.5", True)]), api=lambda: True)
        self.assertEqual(doc, {"ok": False, "error": th.E_RUNNING})
        self.assertEqual(self.started, [])
        self.assertEqual(self.stops, [])
        self.assertFalse(os.path.isfile(self.p["guard"]))

    def test_restart_refused_on_mismatch_even_when_answering(self):
        doc = self.verb("restart", probe=probe_of(
            [("running", "0.9.5", False)]), api=lambda: True)
        self.assertFalse(doc["ok"])
        self.assertEqual(self.stops, [])


# -------------------------------------------------- the human-only stop gate
class StopGateMatrix(SafetyBase):
    """16 cells: TTY x confirmation flag x SSH x inside-pane. Exactly one
    cell may stop; every refusal runs no stopper and writes no guard."""

    FLAG = th.STOP_CONFIRM_FLAG

    def cell(self, tty, flag, ssh, pane):
        env = {}
        if ssh:
            env["SSH_CONNECTION"] = "10.0.0.1 1 10.0.0.2 22"
            env["SSH_CLIENT"] = "10.0.0.1 1 22"
        if pane:
            env["HERDR_PANE_ID"] = "w2V:pA"
        argv = ["remote-agents", "herdr", "stop"] + ([self.FLAG] if flag
                                                     else [])
        stdin = type("TTY", (), {"isatty": lambda s: tty})()
        return th.stop_gate(argv=argv, stdin=stdin, env=env)

    def test_only_fully_confirmed_interactive_local_cell_stops(self):
        for tty in (False, True):
            for flag in (False, True):
                for ssh in (False, True):
                    for pane in (False, True):
                        ok, reason = self.cell(tty, flag, ssh, pane)
                        want = tty and flag and not ssh and not pane
                        self.assertEqual(
                            ok, want,
                            "tty=%s flag=%s ssh=%s pane=%s -> %s (%s)"
                            % (tty, flag, ssh, pane, ok, reason))
                        if not want:
                            self.assertTrue(reason)

    def test_gated_away_stop_writes_no_guard_and_runs_no_stopper(self):
        doc = self.verb("stop", probe=probe_of([("running", "0.9.5", None)]),
                        gate=lambda: (False, "invoked over SSH"))
        self.assertFalse(doc["ok"])
        self.assertIn("refusing to stop Herdr", doc["error"])
        self.assertIn("invoked over SSH", doc["error"])
        self.assertIn(self.FLAG, doc["error"])
        self.assertEqual(self.stops, [])
        self.assertFalse(os.path.isfile(self.p["guard"]))

    def test_gated_in_stop_writes_guard_before_stopper_then_ok(self):
        order = []

        def stopper():
            order.append(("stopper", os.path.isfile(self.p["guard"])))
            return True
        doc = self.verb("stop", probe=probe_of([("running", "0.9.5", None)]),
                        stopper=stopper, gate=lambda: (True, ""))
        self.assertEqual(doc, {"ok": True, "herdr": {"state": "stopped"}})
        self.assertEqual(order, [("stopper", True)])
        self.assertTrue(os.path.isfile(self.p["guard"]))
        self.assertNotIn("started_by", self.state())

    def test_unconfirmed_default_stopper_never_runs_argv(self):
        # the unconfirmed make_stopper (the default everywhere) refuses
        # without spawning — a code path can no longer "forget" to gate
        calls = []
        stopper = th.make_stopper(
            "/fake/herdr",
            run=lambda a, t: (calls.append(a), 0, "", "")[1:])
        self.assertFalse(stopper())
        self.assertEqual(calls, [])
        armed = th.make_stopper(
            "/fake/herdr",
            run=lambda a, t: (calls.append(a), 0, "", "")[1:],
            confirmed=True)
        self.assertTrue(armed())
        self.assertEqual(calls, [["/fake/herdr", "server", "stop"]])

    def test_stop_failure_after_gate_keeps_guard(self):
        doc = self.verb("stop", probe=probe_of([("running", "0.9.5", None)]),
                        stopper=lambda: False, gate=lambda: (True, ""))
        self.assertEqual(doc, {"ok": False, "error": th.E_STOP})
        self.assertTrue(os.path.isfile(self.p["guard"]))


# ---------------------------------------------------------- entry points
class GuardianTickNeverLifecycle(SafetyBase):
    def test_run_tick_has_no_lifecycle_parameters(self):
        for name in ("starter", "stopper", "restart", "make_stopper"):
            self.assertNotIn(name, inspect.signature(th.run_tick).parameters)

    def test_a_full_tick_never_emits_lifecycle_argv(self):
        calls = []

        def run(args, timeout):
            calls.append(args)
            if args[:1] == ["/fake/herdr"]:
                if args[1:3] == ["status", "server"]:
                    return 0, '{"running":true,"version":"0.9.5",' \
                              '"protocol":22}', ""
                return 0, "{}", ""
            return 1, "", "absent"

        with mock.patch.dict(os.environ,
                             {"XDG_STATE_HOME": os.path.join(
                                 self.home, ".local", "state")}):
            summary = th.run_tick(host="omarchy", herdr="/fake/herdr",
                                  run=run, home=self.home, now=NOW)
        self.assertEqual(summary["state"], "running")
        for args in calls:
            self.assertNotIn("stop", args)
            self.assertNotIn("restart", args)
            self.assertNotIn("kill", args)


class RemoteAgentsVerbs(SafetyBase):
    """`remote-agents herdr ...` routing + the phone-reachable verb."""

    @classmethod
    def setUpClass(cls):
        # the guard is active (run_suite installs it first): module-level
        # resolution lands on the suite fake, never on a real install
        cls.ra = load_mod("remote_agents_safety", CLI)

    def _cmd(self, *args):
        """Run ra._herdr_cmd with stdout/stderr captured; returns
        (rc, parsed-json-or-None)."""
        import io
        import contextlib
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.ra._herdr_cmd(list(args))
        doc = None
        if out.getvalue().strip():
            doc = json.loads(out.getvalue().strip().splitlines()[-1])
        return rc, doc

    def test_herdr_verb_routing_carries_no_home_or_gate_override(self):
        # routing stays as deployed; the gate inside herdr_verb is what
        # protects it (no home= → XDG_STATE_HOME decides, env-scrubbed)
        captured = {}

        class FakeTH:
            STOP_CONFIRM_FLAG = th.STOP_CONFIRM_FLAG

            @staticmethod
            def herdr_verb(verb, **kw):
                captured["verb"] = verb
                captured["kw"] = kw
                return {"ok": True, "herdr": {"state": "running"}}

        with mock.patch.dict(sys.modules, {"tendril_health": FakeTH}):
            rc, _doc = self._cmd("restart")
        self.assertEqual(rc, 0)
        self.assertEqual(captured["verb"], "restart")
        self.assertNotIn("gate", captured["kw"])
        self.assertNotIn("home", captured["kw"])

    def test_stop_with_wrong_extra_arg_is_a_usage_error(self):
        class ShapeOnly:
            STOP_CONFIRM_FLAG = th.STOP_CONFIRM_FLAG

        with mock.patch.dict(sys.modules, {"tendril_health": ShapeOnly}):
            self.assertEqual(self._cmd("stop", "extra")[0], 2)
            self.assertEqual(self._cmd("restart", "x")[0], 2)
            self.assertEqual(
                self._cmd("restart", th.STOP_CONFIRM_FLAG)[0], 2)

    def test_cli_stop_without_confirmation_is_refused_nonzero(self):
        # full routing through the REAL tendril_health: no TTY in a test
        # run → the gate refuses; rc 1; ONE JSON error line; HERDR=None
        # so even the (unreached) stopper could not spawn anything
        with mock.patch.object(self.ra, "HERDR", None):
            rc, doc = self._cmd("stop")
        self.assertEqual(rc, 1)
        self.assertIsNotNone(doc)
        self.assertFalse(doc["ok"])
        self.assertIn("refusing to stop Herdr", doc["error"])
        self.assertIn(th.STOP_CONFIRM_FLAG, doc["error"])

    def test_phone_restart_over_ssh_is_non_destructive(self):
        # the ONLY argv the Android app can build is `herdr restart`
        # (RecoveryClient.restartArgs) — over SSH it must never kill:
        # running+compatible ⇒ "already running"; mismatch ⇒ refusal
        env = {"SSH_CONNECTION": "10.0.0.1 1 10.0.0.2 22"}
        with mock.patch.dict(os.environ, env):
            doc = self.verb("restart", probe=probe_of(
                [("running", "0.9.5", True)]), api=lambda: True,
                gate=lambda: (True, ""))          # gate even if it asked
            self.assertEqual(doc, {"ok": False, "error": th.E_RUNNING})
            self.assertEqual(self.stops, [])
            doc = self.verb("restart", probe=probe_of(
                [("running", "0.8.2", False)]), gate=lambda: (True, ""))
            self.assertFalse(doc["ok"])
            self.assertEqual(self.stops, [])


class SourceScan(unittest.TestCase):
    """One choke point: the stop argv exists ONLY inside the gated
    make_stopper in tendril_health.py; nowhere else in bin/ may a server
    lifecycle argv, a kill of herdr, or a --remote construction appear."""

    ALLOWED_STOP_SITE = os.path.join(BIN, "tendril_health.py")
    STOP_ARGV = re.compile(
        r"[\"\']server[\"\']\s*,\s*[\"\'](stop|kill|restart)[\"\']")
    KILL = re.compile(
        r"\bpkill\b|\bkillall\b|\bos\.kill\s*\(|\.send_signal\s*\(|"
        r"\bSIGKILL\b|\bterminate\s*\(")
    REMOTE = re.compile(r"--remote")

    def bin_files(self):
        for name in sorted(os.listdir(BIN)):
            p = os.path.join(BIN, name)
            if os.path.isfile(p) and not name.endswith((".pyc", ".json")):
                yield p

    def test_stop_argv_exists_only_at_the_gated_site(self):
        sites = {}
        for p in self.bin_files():
            with open(p, encoding="utf-8", errors="replace") as f:
                n = len(self.STOP_ARGV.findall(f.read()))
            if n:
                sites[p] = n
        expected = {self.ALLOWED_STOP_SITE: 1}
        self.assertEqual(sites, expected,
                         "`server stop/kill/restart` argv construction "
                         "must exist exactly once (gated make_stopper)")

    def test_the_site_is_confirmed_gated(self):
        with open(self.ALLOWED_STOP_SITE, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("def make_stopper(herdr, run=None, confirmed=False)",
                      src)
        self.assertIn("if not herdr or not confirmed:", src)
        # and the only armed construction sits behind the gate in the
        # stop verb
        armed = re.search(r"make_stopper\(herdr, run, confirmed=True\)",
                          src)
        self.assertIsNotNone(armed)
        gate_first = src.index("gok, greason = (gate or stop_gate)()")
        self.assertLess(gate_first, armed.start())

    def test_no_kill_tools_or_remote_lifecycle_anywhere_in_bin(self):
        for p in self.bin_files():
            with open(p, encoding="utf-8", errors="replace") as f:
                src = f.read()
            m = self.KILL.search(src)
            self.assertIsNone(m, "%s uses a kill primitive: %s"
                              % (p, m.group(0) if m else ""))
            m = self.REMOTE.search(src)
            self.assertIsNone(m, "%s builds a --remote herdr command: %s"
                              % (p, m.group(0) if m else ""))

    def test_start_argv_is_the_bare_supported_lifecycle(self):
        # start = [herdr, "server"] (systemd-run --collect ... server /
        # detached Popen) — never a stop-then-start
        with open(self.ALLOWED_STOP_SITE, encoding="utf-8") as f:
            src = f.read()
        self.assertIn('"--collect", herdr, "server"]', src)
        self.assertIn("popen([herdr, \"server\"], stdin=subprocess.DEVNULL",
                      src)


class MakeStarterStillSafe(SafetyBase):
    """Offline revival is preserved ONLY on a definitive down — checked
    twice (first probe AND the pre-start re-check)."""

    def test_start_only_starts_when_nothing_answers(self):
        doc = self.verb("start", probe=probe_of(
            [("down", None, None), ("down", None, None),
             ("running", "0.9.5", True)]),
            api=lambda: True)
        self.assertEqual(doc, {"ok": True, "herdr": {"state": "running"}})
        self.assertEqual(len(self.started), 1)   # offline revival is safe
        self.assertEqual(self.stops, [])

    def test_restart_when_down_starts_and_verifies(self):
        doc = self.verb("restart", probe=probe_of(
            [("down", None, None), ("down", None, None),
             ("running", "0.9.5", True)]),
            api=lambda: True)
        self.assertEqual(doc, {"ok": True, "herdr": {"state": "running"}})
        self.assertEqual(len(self.started), 1)
        self.assertEqual(self.stops, [])


if __name__ == "__main__":
    unittest.main()
