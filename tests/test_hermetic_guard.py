"""Hermetic guard: the suite never touches the real host.

The DELIBERATE CANARY (marked in the test ids) attempts exactly the write
that once polluted the operator's host — appending to the real
~/.cache/tendril/capacity.json — and asserts the guard BLOCKS it before
any byte lands. Every case here must PASS with the guard active and FAIL
 loudly without it (tests/run_suite.py installs the guard for the whole
run; standalone runs install it in setUpClass too).

Guard contract (tests/hermetic.py):
- HOME/XDG_CACHE_HOME/XDG_CONFIG_HOME point at a temp dir for the run;
- write-mode opens and os write primitives under the real
  ~/.cache/tendril, ~/.local, ~/.config raise AssertionError;
- reads of the real host are NOT intercepted (probing read-only was the
  pre-v0.3.1 style); writes are the hermeticity violation.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hermetic                                   # noqa: E402

hermetic.install_guard()                          # standalone runs too
hermetic.scrub_herdr_env()                        # standalone runs too
hermetic.install_fake_herdr()                     # standalone runs too


class HermeticGuardCanary(unittest.TestCase):
    """CANARY CASES — a deliberate hostile write must be caught."""

    def setUp(self):
        # never a false green: the canaries mean something only when the
        # guard AND the fake herdr are actually installed
        if not hermetic.guard_is_active():
            self.skipTest("hermetic guard not installed")
        if not hermetic.fake_herdr_path():
            self.skipTest("suite fake herdr not installed")

    def test_canary_append_to_real_capacity_cache_is_blocked(self):
        target = os.path.join(hermetic.REAL_HOME, ".cache", "tendril",
                              "capacity.json")
        with self.assertRaises(AssertionError):
            with open(target, "a") as f:
                f.write("CANARY-NEVER-LANDS")
        # nothing may have been created either
        self.assertFalse(os.path.exists(os.path.join(
            hermetic.REAL_HOME, ".cache", "tendril", "canary-probe")))

    def test_canary_real_config_and_local_writes_are_blocked(self):
        for rel in (os.path.join(".config", "tendril", "x.json"),
                    os.path.join(".local", "share", "tendril", "x")):
            target = os.path.join(hermetic.REAL_HOME, rel)
            with self.assertRaises(AssertionError):
                open(target, "w").close()
            with self.assertRaises(AssertionError):
                os.makedirs(target)

    def test_canary_real_cache_replace_and_unlink_are_blocked(self):
        target = os.path.join(hermetic.REAL_HOME, ".cache", "tendril", "x")
        tmp = tempfile.mktemp()
        with self.assertRaises(AssertionError):
            os.replace(tmp, target)
        with self.assertRaises(AssertionError):
            os.unlink(target)

    def test_canary_herdr_env_scrubbed_and_resolution_is_the_fake(self):
        # (a) NO HERDR_* variable survived the suite start
        self.assertEqual(
            [k for k in os.environ if k.startswith("HERDR_")], [])
        # (b) the only herdr on PATH is the refusing fake
        fake = hermetic.fake_herdr_path()
        self.assertEqual(shutil.which("herdr"), fake)
        # (c) resolution the way bin/remote-agents does it lands on the
        #     fake — never on a real install (/usr/bin, mise, asdf)
        import importlib.util
        from importlib.machinery import SourceFileLoader
        th = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "bin", "tendril_herdr.py")
        loader = SourceFileLoader("tendril_herdr_canary", th)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        m = importlib.util.module_from_spec(spec)
        loader.exec_module(m)
        res = m.resolve(config={}, env=os.environ)
        self.assertEqual(res.get("bin"), fake)
        # (d) a lifecycle verb through the resolved binary is REFUSED
        #     (exit 97) and logged — the incident cannot repeat
        p = subprocess.run([res["bin"], "server", "stop"],
                           capture_output=True, text=True, timeout=10)
        self.assertEqual(p.returncode, 97)
        self.assertIn("REFUSED lifecycle call", p.stderr)
        log = hermetic.fake_herdr_log()
        self.assertTrue(log and os.path.isfile(log))
        with open(log, encoding="utf-8", errors="replace") as f:
            self.assertIn("server stop", f.read())

    def test_fake_bin_dir_has_no_system_lifecycle_tools(self):
        # everyday tools are symlinked for the suite, but nothing that
        # could reach host services or the network — those stay injectable
        bindir = os.path.dirname(hermetic.fake_herdr_path())
        for banned in ("systemctl", "systemd-run", "launchctl", "pmset",
                       "curl", "wget", "ssh", "adb"):
            self.assertFalse(os.path.exists(os.path.join(bindir, banned)),
                             banned)

    def test_tmp_home_writes_still_work(self):
        # the redirected (or any temp) home remains fully writable
        base = os.environ.get("HOME") or tempfile.gettempdir()
        p = os.path.join(tempfile.mkdtemp(), "probe.json")
        with open(p, "w") as f:
            f.write("{}")
        self.assertTrue(os.path.exists(p))
        self.assertTrue(hermetic.guard_is_active())

    def test_guard_trees_are_the_real_operator_home(self):
        # the guard must defend the REAL home even while HOME is redirected
        if os.path.realpath(os.path.expanduser("~")) == hermetic.REAL_HOME:
            self.skipTest("standalone run: HOME not redirected by run_suite")
        for t in hermetic._GUARD_TREES:
            self.assertTrue(t.startswith(hermetic.REAL_HOME + os.sep))


if __name__ == "__main__":
    unittest.main()
