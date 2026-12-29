"""Canaries for the suite-wide herdr guard (tests/herdr_guard.py).

Every case here PASSES with the guard active and FAILS loudly without it.
The incident shape (2026-11-08: a "hermetic" run inherited
HERDR_SOCKET_PATH + XDG_STATE_HOME, resolved a real herdr client, found
the live server via the socket and the stale started_by=tendril marker in
the real state dir, and stopped it) must be impossible under this guard.
"""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import herdr_guard                                    # noqa: E402

herdr_guard.install()          # standalone runs too (idempotent)


class EnvScrubCanary(unittest.TestCase):
    def test_no_herdr_env_vars_survive(self):
        self.assertEqual(
            [k for k in os.environ if k.startswith("HERDR_")], [],
            "HERDR_* env survived into the suite — with "
            "HERDR_SOCKET_PATH the suite can reach the live server")

    def test_home_and_state_are_redirected(self):
        real = herdr_guard.real_home()
        for var in ("HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME",
                    "XDG_STATE_HOME", "XDG_DATA_HOME"):
            self.assertTrue(os.environ.get(var, "").startswith(
                herdr_guard.root() or "\0"),
                "%s was not redirected" % var)
        self.assertNotEqual(os.environ.get("HOME"), real)

    def test_state_dir_is_not_the_operators(self):
        # paths() prefers XDG_STATE_HOME — it must NOT point at the real
        # ~/.local/state (where the stale started_by marker lives)
        real = herdr_guard.real_home() or ""
        self.assertFalse(
            os.environ.get("XDG_STATE_HOME", "").startswith(real))


class FakeHerdrCanary(unittest.TestCase):
    def test_path_resolves_to_the_fake(self):
        import shutil
        self.assertEqual(shutil.which("herdr"), herdr_guard.fake_herdr_path())

    def test_fake_refuses_stop_with_97_and_logs(self):
        p = subprocess.run([herdr_guard.fake_herdr_path(),
                            "server", "stop"],
                           capture_output=True, text=True, timeout=10)
        self.assertEqual(p.returncode, 97)
        self.assertIn("REFUSED lifecycle call", p.stderr)
        with open(herdr_guard.fake_herdr_log()) as f:
            self.assertIn("server stop", f.read())

    def test_fake_refuses_start_and_restart_too(self):
        for verb in (("server", "start"), ("server", "restart")):
            p = subprocess.run([herdr_guard.fake_herdr_path(), *verb],
                               capture_output=True, text=True, timeout=10)
            self.assertEqual(p.returncode, 97, verb)

    def test_resolution_can_never_yield_a_working_lifecycle(self):
        # the way bin/remote-agents resolves at import: whatever binary
        # resolution lands on under the guard, `server stop` through it
        # is either the fake (refused, exit 97, logged) or a REAL binary
        # whose lifecycle spawn the guard intercepts (AssertionError).
        # The incident shape — a real binary actually stopping the live
        # server — is impossible either way.
        import importlib.util
        from importlib.machinery import SourceFileLoader
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        loader = SourceFileLoader(
            "tendril_herdr_canary",
            os.path.join(repo, "bin", "tendril_herdr.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        m = importlib.util.module_from_spec(spec)
        loader.exec_module(m)
        resolved = m.resolve(config={}, env=os.environ).get("bin")
        self.assertTrue(resolved, "herdr resolution found nothing")
        if resolved == herdr_guard.fake_herdr_path():
            p = subprocess.run([resolved, "server", "stop"],
                               capture_output=True, text=True, timeout=10)
            self.assertEqual(p.returncode, 97)
        else:
            with self.assertRaises(AssertionError):
                subprocess.run([resolved, "server", "stop"],
                               capture_output=True, timeout=10)


class SubprocessInterceptionCanary(unittest.TestCase):
    """The deep layer: a REAL herdr path must raise BEFORE exec.

    The canary uses a NON-EXISTENT path under a real-install prefix:
    - guard working → AssertionError before any spawn attempt;
    - guard broken → FileNotFoundError (still nothing executed — the
      path does not exist), so the canary can NEVER run a real herdr.
    """

    REALISH = os.path.join("/usr/bin", "herdr.guard-canary-does-not-exist")

    def test_checker_rejects_real_install_paths(self):
        # pure check, no spawn: a REAL-install path shape (/usr/bin/herdr)
        # must be rejected by the argv validator. If a real binary ever
        # sits there, this still only VALIDATES the argv string — the
        # validator never spawns.
        with self.assertRaises(AssertionError):
            herdr_guard.assert_safe_argv(
                [os.path.join("/usr/bin", "herdr"), "server", "stop"])

    def test_subprocess_run_of_a_realish_herdr_raises(self):
        with self.assertRaises(AssertionError):
            subprocess.run([self.REALISH, "server", "stop"],
                           capture_output=True, timeout=10)

    def test_popen_of_a_realish_herdr_raises(self):
        with self.assertRaises(AssertionError):
            subprocess.Popen([self.REALISH, "server", "stop"])

    def test_shell_string_lifecycle_spawn_raises(self):
        with self.assertRaises(AssertionError):
            subprocess.run("herdr server stop", shell=True,
                           capture_output=True, timeout=10)

    def test_tmp_stub_herdr_stays_runnable(self):
        # test-created stubs under temp dirs must keep working
        d = tempfile.mkdtemp(prefix="guard-canary-stub-")
        stub = os.path.join(d, "herdr")
        with open(stub, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(stub, 0o755)
        p = subprocess.run([stub, "server", "stop"], capture_output=True,
                           timeout=10)
        self.assertEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
