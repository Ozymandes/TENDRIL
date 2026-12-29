#!/usr/bin/env python3
"""Run the whole suite the way CI does, with diagnostics that name a hang.

    python3 -u tests/run_suite.py            (TENDRIL_TEST_TIMEOUT=90 default)
    python3 -u tests/run_suite.py tests.test_usage test_health

Same tests as `python3 -m unittest discover -s tests`, plus:
- THE GUARDS are installed FIRST, before any test module imports — two
  complementary layers, both kept:
  * tests/hermetic.py (usage-attribution line): HOME into a fresh temp
    dir before module constants bind expanduser(); any WRITE under the
    operator's real ~/.cache/tendril, ~/.local or ~/.config raises; PATH
    pinned to a suite-owned dir whose ONLY herdr is a refusing fake
    (lifecycle verbs exit 97 and log; everyday tools symlinked in,
    host-power tools excluded);
  * tests/herdr_guard.py (herdr-safety line): HERDR_* env scrubbed;
    XDG_STATE_HOME/XDG_DATA_HOME redirected too (the stale
    started_by=tendril marker lived in the real state dir); and
    subprocess.run/Popen/call/check_call/check_output + os.system/os.popen
    intercepted — a lifecycle spawn of a REAL herdr-like binary raises
    AssertionError BEFORE the process spawns.
  ONE fake, not two: herdr_guard ADOPTS hermetic's refusing fake
  (install(adopt_fake=...)) — two fakes on PATH would make
  which("herdr") ambiguous and the two canary suites contradictory.
  Both scrubs are idempotent; no HERDR_* variable survives the pair,
  and the runner refuses to start if either guard did not arm.
- module names given on the command line ARE honored (only those modules
  run) — before v0.3.1 they were silently ignored and "one module" runs
  executed the whole suite, including live-server tests;
- every test name is printed (and flushed) BEFORE it runs, with its time;
- failures and errors are printed in full the moment they happen, so a
  later hang or job timeout cannot swallow them;
- a per-test watchdog: if one test runs longer than the timeout, every
  Python thread's stack is dumped (faulthandler), followed by the child
  processes still running under this runner, then the run exits 3. If a
  C call holds the GIL, faulthandler's own timer dumps the stacks 20s
  later and exits 1 (the START line above names the test).
Stdlib only; Python 3.9+.
"""
import faulthandler
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# THE GUARDS GO FIRST — before any test module (and its module-level
# subprocesses/resolution) can run. Order matters: hermetic pins PATH to
# its suite-owned fakebin dir FIRST; herdr_guard then scrubs HERDR_*
# again (idempotent), redirects XDG_STATE_HOME/XDG_DATA_HOME on top, and
# adopts hermetic's fake instead of building a second one.
import hermetic                           # noqa: E402
_SUITE_HOME = hermetic.redirect_home()
hermetic.install_guard()
hermetic.install_fake_herdr()      # scrubs HERDR_*; pins PATH to the fake
# Explicit, PID-bound arm marker for the raw-entrypoint guard. It lives
# in the fresh suite HOME above (0600) and is removed in main()'s finally;
# raw/unarmed processes always fail closed.
hermetic.arm_suite_run(_SUITE_HOME)
import herdr_guard                        # noqa: E402
_GUARD_STATE = herdr_guard.install(
    adopt_fake=(hermetic.fake_herdr_path(), hermetic.fake_herdr_log()))
# Load the REAL stdlib unittest directly: tests/unittest.py is a refusal
# shim, and sys.path[0] is this tests/ directory. Test modules then get
# the cached real module and unchanged import resolution.
unittest = hermetic.import_real_stdlib_unittest()

TIMEOUT = float(os.environ.get("TENDRIL_TEST_TIMEOUT", "90"))
# The installer stages the official TENDRIL Link release from GitHub on
# every install (v0.2.4); the suite runs the installer many times and must
# never touch the network for it. Tests of that step inject their opener.
os.environ["TENDRIL_LINK_FETCH"] = "0"

# ---------- hermetic drift backstop (usage-attribution line) ------------
# install_guard()'s write-guard raises at the moment of a guarded write;
# this before/after mtime snapshot of the REAL trees is the independent
# backstop: the run FAILS if anything TENDRIL-relevant appeared, vanished
# or changed under the operator's real trees while the suite ran.
_REAL_CACHE_BEFORE = {}


def _host_state():
    return {t: hermetic.snapshot_tree(t) for t in hermetic._GUARD_TREES}


def _descendants():
    """`ps` lines for every live descendant of this process."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,etime=,command="],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return ["(ps unavailable: %s)" % e]
    rows = {}
    for ln in out.splitlines():
        parts = ln.split(None, 3)
        if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
            rows[int(parts[0])] = (int(parts[1]), ln.strip())
    keep, frontier = [], {os.getpid()}
    while frontier:
        nxt = {pid for pid, (ppid, _) in rows.items() if ppid in frontier}
        keep += [rows[p][1] for p in sorted(nxt)]
        frontier = nxt
    return keep or ["(no child processes)"]


class Watchdog:
    def __init__(self, stream):
        self.stream = stream
        self.timer = None

    def arm(self, name):
        self.cancel()
        self.timer = threading.Timer(TIMEOUT, self.fire, args=(name,))
        self.timer.daemon = True
        self.timer.start()
        # Backstop that needs no GIL: a C call that blocks while holding it
        # (termios.tcsetattr on Python 3.9) starves the thread above.
        faulthandler.dump_traceback_later(TIMEOUT + 20, exit=True)

    def cancel(self):
        faulthandler.cancel_dump_traceback_later()
        if self.timer:
            self.timer.cancel()
            self.timer = None

    def fire(self, name):
        w = self.stream
        w.write("\n\n######## HUNG TEST (> %ss): %s\n" % (TIMEOUT, name))
        w.write("######## Python stacks (all threads):\n")
        w.flush()
        faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
        sys.stderr.flush()
        w.write("######## child processes still running:\n")
        for ln in _descendants():
            w.write("    " + ln + "\n")
        w.write("######## aborting the run (exit 3)\n")
        w.flush()
        os._exit(3)


class Result(unittest.TextTestResult):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.watchdog = Watchdog(self.stream)

    def startTest(self, test):
        self._t0 = time.monotonic()
        self.stream.write("START %s\n" % test.id())
        self.stream.flush()
        self.watchdog.arm(test.id())
        super().startTest(test)

    def stopTest(self, test):
        self.watchdog.cancel()
        super().stopTest(test)
        self.stream.write("      %.2fs\n" % (time.monotonic() - self._t0))
        self.stream.flush()

    def _now(self, kind, test, err):
        self.stream.write("\n======== %s (live): %s\n%s\n"
                          % (kind, test.id(), self._exc_info_to_string(err, test)))
        self.stream.flush()

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._now("FAIL", test, err)

    def addError(self, test, err):
        super().addError(test, err)
        self._now("ERROR", test, err)


def _main():
    global _REAL_CACHE_BEFORE
    faulthandler.enable()
    sys.path.insert(0, HERE)
    if not herdr_guard.active() or not herdr_guard.fake_herdr_path():
        sys.stderr.write("FATAL: herdr guard did not arm — refusing to "
                         "run any TENDRIL test\n")
        return 4
    if not hermetic.guard_is_active() or not hermetic.fake_herdr_path():
        sys.stderr.write("FATAL: hermetic guard did not arm — refusing to "
                         "run any TENDRIL test\n")
        return 4
    herdr_guard.suite_banner(sys.stderr)
    sys.stderr.write("herdr pinned to fake: %s (log: %s)\n"
                     % (hermetic.fake_herdr_path(),
                        hermetic.fake_herdr_log()))
    _REAL_CACHE_BEFORE = _host_state()
    names = [a for a in sys.argv[1:] if not a.startswith("-")]
    if names:
        # honor the argument: run ONLY the named modules (namespace
        # packages make `tests.test_x` importable from the repo root)
        sys.path.insert(0, os.path.dirname(HERE))
        suite = unittest.TestSuite()
        for n in names:
            if not n.startswith("tests.") \
                    and os.path.isfile(os.path.join(HERE, n.split(".")[-1]
                                                    + ".py")):
                n = "tests." + n
            suite.addTests(unittest.defaultTestLoader.loadTestsFromName(n))
    else:
        suite = unittest.defaultTestLoader.discover(HERE, top_level_dir=HERE)
    runner = unittest.TextTestRunner(stream=sys.stderr, verbosity=2,
                                     resultclass=Result)
    result = runner.run(suite)
    ok = result.wasSuccessful()
    # Hermetic backstop: nothing under the operator's real trees may have
    # appeared, vanished or changed while the suite ran.
    after = _host_state()
    drifted = []
    for tree in _REAL_CACHE_BEFORE:
        drifted += ["%s (under %s)" % (p, tree)
                    for p in hermetic.drift(_REAL_CACHE_BEFORE[tree],
                                            after[tree])]
    if drifted:
        ok = False
        sys.stderr.write(
            "\n======== HERMETIC GUARD: the suite touched the real host:"
            "\n  %s\n"
            % "\n  ".join(drifted[:20]))
    return 0 if ok else 1


def main():
    try:
        return _main()
    finally:
        hermetic.disarm_suite_run()


if __name__ == "__main__":
    sys.exit(main())
