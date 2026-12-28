"""Guard tests for the canonical-runner arming and raw-entrypoint refusal.

Runs under tests/run_suite.py (the canonical runner). Raw invocations are
exercised ONLY as isolated subprocesses with env -i HOME=<fresh temp>
PATH=/usr/bin:/bin; nothing in these tests touches the operator's real HOME
or live fixtures.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.join(REPO, "tests")
FIXTURES_DIR = os.path.join(TESTS_DIR, "fixtures")

sys.path.insert(0, TESTS_DIR)
import hermetic                                   # noqa: E402

PYTHON = shutil.which("python3", path="/usr/bin:/bin") or "/usr/bin/python3"


def _isolated_env(home, extra=None):
    env = {"HOME": home, "PATH": "/usr/bin:/bin"}
    if extra:
        env.update(extra)
    return env


def _run_python(args, home, cwd=REPO, extra_env=None, timeout=60):
    return subprocess.run(
        [PYTHON] + list(args), cwd=cwd, env=_isolated_env(home, extra_env),
        capture_output=True, text=True, timeout=timeout)


def _read_or_empty(path):
    if not path or not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def _written(home):
    """What a refused run left in HOME. The Python of macOS makes an empty
    ~/Library/Caches by itself before any of our code runs."""
    return [n for n in os.listdir(home)
            if not (sys.platform == "darwin" and n == "Library")]


class RawEntrypointGuardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="tendril-guard-test-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)

    def _home(self, prefix="tendril-guard-home-"):
        path = tempfile.mkdtemp(prefix=prefix, dir=self._tmp)
        return path

    def _assert_refused(self, proc, expected_fragment, label):
        self.assertEqual(proc.returncode, hermetic.REFUSAL_EXIT,
                         "%s rc=%r stderr=%r" % (label, proc.returncode,
                                                 proc.stderr[-800:]))
        self.assertIn("TENDRIL TEST GUARD: REFUSED raw test invocation",
                      proc.stderr, label)
        self.assertIn(expected_fragment, proc.stderr, label)
        self.assertIn("tests/run_suite.py", proc.stderr, label)
        self.assertIn("tests/run_suite.py", proc.stderr, label)

    def _canonical_runner_node(self, home):
        return _run_python(
            ["-u", "tests/run_suite.py",
             "tests.test_hermetic_guard.HermeticGuardCanary."
             "test_tmp_home_writes_still_work"],
            home, cwd=REPO, timeout=90)

    # ---- Positive -------------------------------------------------------
    def test_positive_canonical_runner_is_explicitly_armed_and_runs(self):
        self.assertTrue(hermetic.guard_is_active())
        self.assertTrue(hermetic.suite_is_armed())
        self.assertNotEqual(
            os.path.realpath(os.environ.get("HOME", "")),
            hermetic.REAL_HOME)
        mark = os.environ.get(hermetic.SUITE_ARM_ENV)
        self.assertTrue(mark and os.path.isabs(mark))
        self.assertEqual(os.path.basename(mark),
                         hermetic.SUITE_ARM_BASENAME)
        self.assertTrue(
            os.path.basename(os.path.dirname(mark)).startswith(
                hermetic.SUITE_TEMP_HOME_PREFIX))
        st = os.stat(mark)
        self.assertTrue(stat.S_ISREG(st.st_mode))
        self.assertEqual(stat.S_IMODE(st.st_mode) & 0o077, 0)
        with open(mark, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["pid"], os.getpid())
        self.assertEqual(data["version"], hermetic.SUITE_ARM_VERSION)

        home = self._home()
        proc = self._canonical_runner_node(home)
        self.assertEqual(proc.returncode, 0,
                         "stderr=%r" % (proc.stderr[-1500:],))
        self.assertIn("START tests.test_hermetic_guard.HermeticGuardCanary."
                      "test_tmp_home_writes_still_work", proc.stderr)
        self.assertIn("Ran 1 test", proc.stderr)
        self.assertIn("OK", proc.stderr)
        # The child ran through the armed path (its own marker is internal).
        self.assertIn("herdr pinned to fake:", proc.stderr)

    # ---- Negative -------------------------------------------------------
    def test_negative_raw_entrypoints_refuse_isolated_without_writes(self):
        home = self._home()
        fixtures_before = hermetic.snapshot_tree(FIXTURES_DIR)
        fake_log = hermetic.fake_herdr_log()
        fake_log_before = _read_or_empty(fake_log)

        cases = [
            ("python3 -m unittest tests.test_hermetic_guard", REPO,
             ["-m", "unittest", "tests.test_hermetic_guard"],
             "python3 -m unittest from repository root"),
            ("python3 -m unittest discover -s tests -t tests", REPO,
             ["-m", "unittest", "discover", "-s", "tests", "-t", "tests"],
             "python3 -m unittest from repository root"),
            ("cd tests && python3 -m unittest test_hermetic_guard",
             TESTS_DIR,
             ["-m", "unittest", "test_hermetic_guard"],
             "python3 -m unittest from the tests directory"),
            ("python3 tests/test_hermetic_guard.py", REPO,
             ["tests/test_hermetic_guard.py"],
             "direct test-module execution"),
            ("cd tests && python3 -m test_hermetic_guard", TESTS_DIR,
             ["-m", "test_hermetic_guard"],
             "direct test-module execution"),
            ("python3 -m pytest tests/test_hermetic_guard.py", REPO,
             ["-m", "pytest", "tests/test_hermetic_guard.py"],
             "python3 -m pytest from repository root"),
            ("raw import tests.test_hermetic_guard", REPO,
             ["-c", "import tests.test_hermetic_guard"],
             "package import"),
            ("raw pytest conftest load", REPO,
             ["-c",
              "import runpy; runpy.run_path('tests/conftest.py', "
              "run_name='conftest')"],
             "pytest"),
        ]
        for label, cwd, args, fragment in cases:
            with self.subTest(label=label):
                proc = _run_python(args, home, cwd=cwd, timeout=30)
                self._assert_refused(proc, fragment, label)
                self.assertEqual(_written(home), [],
                                 "%s wrote into isolated HOME" % label)

        self.assertEqual(hermetic.snapshot_tree(FIXTURES_DIR),
                         fixtures_before,
                         "raw attempts changed test fixtures")
        self.assertEqual(_read_or_empty(fake_log), fake_log_before,
                         "raw attempts invoked/changed fake herdr log")

    # ---- Boundary -------------------------------------------------------
    def _marker_payload(self, **overrides):
        data = {"version": hermetic.SUITE_ARM_VERSION,
                "pid": os.getpid(),
                "nonce": "0123456789abcdef0123456789abcdef"}
        data.update(overrides)
        return data

    def _write_marker(self, payload, mode=0o600, raw=None):
        home = self._home(prefix=hermetic.SUITE_TEMP_HOME_PREFIX)
        path = os.path.join(home, hermetic.SUITE_ARM_BASENAME)
        body = raw if raw is not None else json.dumps(payload)
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(path, mode)
        return path

    def test_boundary_malformed_and_missing_arm_state_fail_closed(self):
        orig = os.environ.get(hermetic.SUITE_ARM_ENV)
        self.addCleanup(self._restore_arm, orig)

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(hermetic.SUITE_ARM_ENV, None)
            self.assertFalse(hermetic.suite_arm_status()[0])

        bad = [
            ("relative path", "relative-arm.json", "not absolute"),
            ("non-json", self._write_marker(None, raw="{"),
             "malformed JSON"),
            ("missing fields",
             self._write_marker({"version": 1, "pid": os.getpid()}),
             "malformed fields"),
            ("bad version",
             self._write_marker(self._marker_payload(version=999)),
             "unsupported version"),
            ("bad nonce",
             self._write_marker(self._marker_payload(nonce="zz")),
             "malformed nonce"),
            ("bad pid type",
             self._write_marker(self._marker_payload(pid="123")),
             "malformed pid"),
            ("foreign pid",
             self._write_marker(self._marker_payload(
                 pid=os.getpid() + 1)),
             "inherited or foreign authorization refused"),
            ("group writable",
             self._write_marker(self._marker_payload(), mode=0o660),
             "writable by group or others"),
            ("oversized",
             self._write_marker(None, raw="x" * 5000),
             "oversized/malformed"),
        ]
        for label, path, fragment in bad:
            with self.subTest(label=label):
                with mock.patch.dict(
                        os.environ, {hermetic.SUITE_ARM_ENV: path},
                        clear=False):
                    ok, why = hermetic.suite_arm_status()
                self.assertFalse(ok, label)
                self.assertIn(fragment, why, label)

        # Non-existent marker path.
        ghost_home = self._home(prefix=hermetic.SUITE_TEMP_HOME_PREFIX)
        ghost = os.path.join(ghost_home, hermetic.SUITE_ARM_BASENAME)
        with mock.patch.dict(os.environ, {hermetic.SUITE_ARM_ENV: ghost},
                             clear=False):
            ok, why = hermetic.suite_arm_status()
        self.assertFalse(ok)
        self.assertIn("unreadable", why)

        # Marker outside a suite-owned temp HOME.
        other_home = self._home(prefix="not-suite-owned-")
        other = os.path.join(other_home, hermetic.SUITE_ARM_BASENAME)
        with open(other, "w", encoding="utf-8") as f:
            f.write(json.dumps(self._marker_payload()))
        os.chmod(other, 0o600)
        with mock.patch.dict(os.environ, {hermetic.SUITE_ARM_ENV: other},
                             clear=False):
            ok, why = hermetic.suite_arm_status()
        self.assertFalse(ok)
        self.assertIn("not inside a suite-owned temp HOME", why)

        # Symlink marker is rejected.
        real_target = self._write_marker(self._marker_payload())
        link_home = self._home(prefix=hermetic.SUITE_TEMP_HOME_PREFIX)
        link = os.path.join(link_home, hermetic.SUITE_ARM_BASENAME)
        os.symlink(real_target, link)
        with mock.patch.dict(os.environ, {hermetic.SUITE_ARM_ENV: link},
                             clear=False):
            ok, why = hermetic.suite_arm_status()
        self.assertFalse(ok)
        self.assertIn("symlink rejected", why)

        # A valid marker for THIS pid passes validation (sanity check).
        valid = self._write_marker(self._marker_payload())
        with mock.patch.dict(os.environ, {hermetic.SUITE_ARM_ENV: valid},
                             clear=False):
            ok, why = hermetic.suite_arm_status()
        self.assertTrue(ok, why)

    def test_boundary_armed_shim_proxies_real_stdlib_unittest(self):
        # An explicitly armed process importing the tests/unittest.py shadow
        # gets the real stdlib package (no test runner is executed here).
        arm_home = self._home(prefix=hermetic.SUITE_TEMP_HOME_PREFIX)
        code = (
            "import importlib.util, os, sys; "
            "sys.path.insert(0, 'tests'); "
            "import hermetic as h; "
            "h.arm_suite_run(sys.argv[1]); "
            "spec = importlib.util.spec_from_file_location("
            "'unittest', 'tests/unittest.py'); "
            "m = importlib.util.module_from_spec(spec); "
            "sys.modules['unittest'] = m; "
            "spec.loader.exec_module(m); "
            "import unittest as u; "
            "from unittest import mock; "
            "assert u.__file__.endswith('/unittest/__init__.py'), u.__file__; "
            "assert hasattr(u, 'TestCase') and hasattr(mock, 'patch'); "
            "print('PROXY_OK')")
        proc = _run_python(["-c", code, arm_home], self._home(), cwd=REPO,
                           timeout=30)
        self.assertEqual(proc.returncode, 0,
                         "stdout=%r stderr=%r" % (proc.stdout, proc.stderr))
        self.assertIn("PROXY_OK", proc.stdout)

    def _restore_arm(self, orig):
        if orig is None:
            os.environ.pop(hermetic.SUITE_ARM_ENV, None)
        else:
            os.environ[hermetic.SUITE_ARM_ENV] = orig

    def test_boundary_environment_cannot_inherit_authorization(self):
        # Marker is valid for the PARENT pid; the raw child inherits the env
        # path and decoy arm variables but has a different pid -> fail closed.
        marker = self._write_marker(self._marker_payload())
        raw_home = self._home()
        extra = {
            hermetic.SUITE_ARM_ENV: marker,
            "TENDRIL_SUITE_ARMED": "1",
            "TENDRIL_TEST_ARMED": "1",
            "TENDRIL_SUITE_RUN": "1",
        }
        proc = _run_python(["-m", "unittest", "tests.test_hermetic_guard"],
                           raw_home, cwd=REPO, extra_env=extra, timeout=30)
        self._assert_refused(proc, "python3 -m unittest from repository root",
                             "inherited env -m unittest")
        self.assertIn("bound to pid", proc.stderr)
        self.assertIn("inherited or foreign authorization refused", proc.stderr)
        self.assertEqual(_written(raw_home), [])

        # Also malformed/truncated env value fails closed.
        with mock.patch.dict(os.environ, {hermetic.SUITE_ARM_ENV: "1"},
                             clear=False):
            ok, why = hermetic.suite_arm_status()
        self.assertFalse(ok)
        self.assertIn("not absolute", why)

    # ---- Recovery -------------------------------------------------------
    def test_recovery_refusal_does_not_poison_canonical_runner(self):
        marker_before = os.environ.get(hermetic.SUITE_ARM_ENV)
        with open(marker_before, encoding="utf-8") as f:
            arm_body_before = f.read()

        refusal_home = self._home()
        refused = _run_python(["-m", "unittest", "tests.test_hermetic_guard"],
                              refusal_home, cwd=REPO, timeout=30)
        self._assert_refused(refused,
                             "python3 -m unittest from repository root",
                             "recovery raw refusal")
        self.assertEqual(_written(refusal_home), [])
        # Parent arming is untouched by a refused child.
        self.assertTrue(hermetic.suite_is_armed())
        with open(marker_before, encoding="utf-8") as f:
            self.assertEqual(f.read(), arm_body_before)

        # Subsequent canonical runner execution still succeeds.
        proc = self._canonical_runner_node(self._home())
        self.assertEqual(proc.returncode, 0,
                         "stderr=%r" % (proc.stderr[-1500:],))
        self.assertIn("Ran 1 test", proc.stderr)
        self.assertIn("OK", proc.stderr)

    # ---- Security -------------------------------------------------------
    def test_security_isolated_refusal_no_live_writes_or_herdr(self):
        home = self._home()
        fixtures_before = hermetic.snapshot_tree(FIXTURES_DIR)
        fake_log = hermetic.fake_herdr_log()
        fake_log_before = _read_or_empty(fake_log)

        env = _isolated_env(home)
        self.assertEqual(set(env), {"HOME", "PATH"})
        self.assertNotEqual(os.path.realpath(env["HOME"]),
                            hermetic.REAL_HOME)
        self.assertNotIn(hermetic.REAL_HOME, env["HOME"])

        proc = _run_python(["tests/test_hermetic_guard.py"], home,
                           cwd=REPO, timeout=30)
        self._assert_refused(proc, "direct test-module execution",
                             "security direct refusal")
        self.assertEqual(_written(home), [])
        self.assertEqual(hermetic.snapshot_tree(FIXTURES_DIR),
                         fixtures_before)
        self.assertEqual(_read_or_empty(fake_log), fake_log_before)
        # Guard refused before installing/launching anything: no herdr spawn.
        self.assertNotIn("REFUSED lifecycle call", proc.stderr)


if __name__ == "__main__":
    unittest.main()
