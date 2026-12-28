"""Mosh-only entry-outcome visibility (v0.3.3 EAGLE C+B host-only).

The phone launcher builds a per-launch >=128-bit entry-outcome nonce, the
remote shell inside MOSH_CMD writes the entry exit status to a private
atomic record for EVERY mosh entry attempt, pauses boundedly on failure,
and the existing post-mosh BatchMode ssh consume returns the outcome
additively (`outcome_v=1` + `entry_rc=<n>|absent`). The launcher then
propagates the failure exit code (or fails closed with 70) instead of
falling through to the login-shell handoff.

All HOME/state paths are temp dirs; stubs execute the REAL bin/remote-agents
consume handler. Stdlib only.
"""
import contextlib
import importlib.util
import io
import os
import pty
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER = os.path.join(REPO, "phone", "tendril")
RA = os.path.join(REPO, "bin", "remote-agents")

LINK_NONCE = "0123456789abcdef"
OUTCOME_NONCE = "0123456789abcdef0123456789abcdef"
AM_LINE = "am start -n app.tendril.link/.MainActivity"

# mosh stub: like real mosh-client, it runs the remote shell payload and
# ALWAYS exits 0 unless TENDRIL_MOSH_RC says otherwise (mosh drops the
# remote status). TENDRIL_MOSH_SKIP skips the payload (old-host/self tests).
MOSH_STUB = (
    'printf \'mosh %s\\n\' "$*" >> "$TENDRIL_RECORD"\n'
    'if [ -n "${TENDRIL_MOSH_SKIP:-}" ]; then exit "${TENDRIL_MOSH_RC:-0}"; fi\n'
    'while [ $# -gt 0 ] && [ "$1" != "--" ]; do shift; done\n'
    '[ $# -gt 0 ] && shift\n'
    '[ "$1" = "sh" ] && shift\n'
    '[ "$1" = "-lc" ] && shift\n'
    'sh -c "$1"\n'
    'exit "${TENDRIL_MOSH_RC:-0}"\n')

# ssh stub: key probe `true` succeeds quietly; the post-mosh consume runs
# the REAL `remote-agents --link-open-request ...` against the temp HOME
# unless a test simulates an old host (TENDRIL_OLD_HOST) or retrieval
# failure (TENDRIL_CONSUME_RC). Every other ssh call exits TENDRIL_SSH_RC.
SSH_STUB = (
    'case " $*" in *" true") exit 0 ;; esac\n'
    'printf \'ssh %s\\n\' "$*" >> "$TENDRIL_RECORD"\n'
    'last=""; for a in "$@"; do last="$a"; done\n'
    'case "$last" in\n'
    '  *"--link-open-request"*)\n'
    '    if [ -n "${TENDRIL_OLD_HOST:-}" ]; then\n'
    '      [ -n "${TENDRIL_FLAG_OPEN:-}" ] && printf \'open\\n\'\n'
    '      exit "${TENDRIL_OLD_SSH_RC:-0}"\n'
    '    fi\n'
    '    if [ "${TENDRIL_CONSUME_RC:-0}" != "0" ]; then exit "$TENDRIL_CONSUME_RC"; fi\n'
    '    sh -c "$last"; exit $?\n'
    '    ;;\n'
    '  *) exit "${TENDRIL_SSH_RC:-0}" ;;\n'
    'esac\n')

# ssh stub that answers a canned consume response (decision-table cases).
RESPONSE_SSH_STUB = (
    'case " $*" in *" true") exit 0 ;; esac\n'
    'printf \'ssh %s\\n\' "$*" >> "$TENDRIL_RECORD"\n'
    'case " $*" in *"--link-open-request"*) '
    'printf \'%b\' "${TENDRIL_CONSUME_RESPONSE:-}" ;; esac\n'
    'exit "${TENDRIL_CONSUME_RC:-0}"\n')

# remote-agents wrapper on PATH: fakes only `enter` (TENDRIL_REMOTE_RC);
# everything else (notably --link-open-request) is the REAL host script.
REMOTE_WRAPPER = (
    '#!/bin/sh\n'
    'if [ "$1" = "enter" ]; then\n'
    '  printf \'remote-agents %s\\n\' "$*" >> "$TENDRIL_RECORD"\n'
    '  exit "${TENDRIL_REMOTE_RC:-0}"\n'
    'fi\n'
    'exec "$TENDRIL_PY" "$TENDRIL_RA" "$@"\n')

AM_STUB = 'printf \'am %s\\n\' "$*" >> "$TENDRIL_RECORD"\nexit 0\n'
TERMUX_AM_STUB = ('printf \'termux-am %s\\n\' "$*" >> "$TENDRIL_RECORD"\n'
                  'exit 0\n')


def load_ra():
    loader = SourceFileLoader("remote_agents_entry_outcome", RA)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def record_path(home, nonce):
    return os.path.join(home, ".local", "state", "tendril",
                        "entry-outcome", nonce)


def write_outcome_record(home, nonce, rc=1, content=None):
    d = os.path.join(home, ".local", "state", "tendril", "entry-outcome")
    os.makedirs(d, mode=0o700, exist_ok=True)
    path = os.path.join(d, nonce)
    if content is None:
        content = "outcome_v=1\nentry_rc=%s\n" % rc
    with open(path, "w") as fh:
        fh.write(content)
    os.chmod(path, 0o600)
    return path


class LauncherEntryOutcome(unittest.TestCase):
    """Full launcher -> remote shell MOSH_CMD -> real consume handler."""

    maxDiff = None

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tendril entry outcome ")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "phone home")
        self.bindir = os.path.join(self.tmp, "stub bin")
        os.makedirs(self.home)
        os.makedirs(self.bindir)
        self.record = os.path.join(self.tmp, "calls.log")
        self.stub("ssh", SSH_STUB)
        self.stub("mosh", MOSH_STUB)
        self.stub("am", AM_STUB)
        self.stub("termux-am", TERMUX_AM_STUB)
        self.ra_wrapper()

    def stub(self, name, body):
        path = os.path.join(self.bindir, name)
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + body)
        os.chmod(path, 0o755)

    def ra_wrapper(self):
        path = os.path.join(self.bindir, "remote-agents")
        with open(path, "w") as f:
            f.write(REMOTE_WRAPPER)
        os.chmod(path, 0o755)

    def env(self, **over):
        e = dict(os.environ)
        e["PATH"] = os.pathsep.join([self.bindir, "/usr/bin", "/bin"])
        e["HOME"] = self.home
        e["TENDRIL_RECORD"] = self.record
        e["TENDRIL_PY"] = sys.executable
        e["TENDRIL_RA"] = RA
        for k in ("TENDRIL_ALIAS", "AGENT_ALIAS", "TENDRIL_SSH_RC",
                  "TENDRIL_MOSH_RC", "TENDRIL_REMOTE_RC",
                  "TENDRIL_CONSUME_RC", "TENDRIL_OLD_HOST",
                  "TENDRIL_FLAG_OPEN", "TENDRIL_OLD_SSH_RC",
                  "TENDRIL_ENTRY_PAUSE_S", "TENDRIL_MOSH_SKIP",
                  "TENDRIL_CONSUME_RESPONSE", "TENDRIL_FAKE_PARENT_COMM",
                  "TERMUX_VERSION", "PREFIX", "TENDRIL_SHELL_HANDOFF",
                  "REMOTE_AGENTS_BIN", "TENDRIL_LINK_NONCE",
                  "TENDRIL_ENTRY_NONCE"):
            e.pop(k, None)
        e.update(over)
        return e

    def run_launcher(self, args, stdin_data=None, timeout=20, **over):
        if stdin_data is None:
            return subprocess.run(
                ["sh", LAUNCHER] + list(args), env=self.env(**over),
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=timeout)
        return subprocess.run(
            ["sh", LAUNCHER] + list(args), env=self.env(**over),
            input=stdin_data, capture_output=True, text=True, timeout=timeout)

    def popen_launcher(self, args, **over):
        return subprocess.Popen(
            ["sh", LAUNCHER] + list(args), env=self.env(**over),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True)

    def calls(self):
        try:
            with open(self.record) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def clear(self):
        open(self.record, "w").close()

    def ssh_calls(self):
        return [c for c in self.calls() if c.startswith("ssh ")]

    def mosh_calls(self):
        return [c for c in self.calls() if c.startswith("mosh ")]

    def consume_calls(self):
        return [c for c in self.ssh_calls() if "--link-open-request" in c]

    def am_calls(self):
        return [c for c in self.calls() if c.startswith(("am ", "termux-am "))]

    def outcome_dir(self):
        return os.path.join(self.home, ".local", "state", "tendril",
                            "entry-outcome")

    def outcome_files(self):
        d = self.outcome_dir()
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def mosh_outcome_nonces(self):
        text = "\n".join(self.mosh_calls())
        return re.findall(r"_en=([0-9a-f]{32})", text)

    def mosh_link_nonces(self):
        text = "\n".join(self.mosh_calls())
        return re.findall(r"TENDRIL_LINK_NONCE=([0-9a-f]{16})", text)

    def termux_prefix(self):
        prefix = os.path.join(self.tmp, "usr")
        os.makedirs(os.path.join(prefix, "bin"), exist_ok=True)
        login = os.path.join(prefix, "bin", "login")
        with open(login, "w") as f:
            f.write('#!/bin/sh\nprintf \'login\\n\' >> "$TENDRIL_RECORD"\n'
                    'echo LOGIN-SHELL-READY\n')
        os.chmod(login, 0o755)
        return prefix

    def run_in_pty(self, args, timeout=6, **over):
        env = self.env(TENDRIL_ALIAS="testhost", TERMUX_VERSION="0.118.0",
                       PREFIX=self.termux_prefix(),
                       TENDRIL_FAKE_PARENT_COMM="com.termux", **over)
        pid, fd = pty.fork()
        if pid == 0:
            os.execvpe("sh", ["sh", LAUNCHER] + list(args), env)
        out = b""
        end = time.monotonic() + timeout
        status = None
        while time.monotonic() < end:
            r, _, _ = select.select([fd], [], [], 0.1)
            if r:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    chunk = b""
                if chunk:
                    out += chunk
            wpid, st = os.waitpid(pid, os.WNOHANG)
            if wpid:
                status = st
                break
        if status is None:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            os.waitpid(pid, 0)
            os.close(fd)
            self.fail("launcher hung in PTY: %r" % out[-200:])
        # drain any buffered output, then reap
        while True:
            r, _, _ = select.select([fd], [], [], 0.05)
            if not r:
                break
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        os.close(fd)
        if os.WIFEXITED(status):
            code = os.WEXITSTATUS(status)
        else:
            code = -os.WTERMSIG(status)
        return code, out.decode(errors="replace")

    # ---------- positive / unchanged paths ----------

    def test_successful_mosh_entry_writes_and_consumes_entry_rc_0(self):
        p = self.run_launcher(["testhost", "enter", "w2V:pD"],
                              TENDRIL_REMOTE_RC="0")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("session entry failed", p.stdout + p.stderr)
        nonces = self.mosh_outcome_nonces()
        self.assertEqual(len(nonces), 1)
        self.assertRegex(nonces[0], r"^[0-9a-f]{32}$")
        consume = self.consume_calls()
        self.assertEqual(len(consume), 1)
        self.assertIn("--link-open-request", consume[0])
        self.assertTrue(consume[0].endswith(
            "%s %s" % (self.mosh_link_nonces()[0], nonces[0])),
            consume[0])
        self.assertEqual(self.outcome_files(), [])      # consumed once
        self.assertEqual(self.am_calls(), [])

    def test_success_prints_no_failure_and_leaves_no_record(self):
        p = self.run_launcher(["testhost", "enter", "w15"],
                              TENDRIL_REMOTE_RC="0")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout, "")
        self.assertEqual(p.stderr, "")
        self.assertEqual(self.outcome_files(), [])

    def test_ssh_branch_is_unchanged_on_success_and_failure(self):
        # When mosh itself fails, the launcher falls back to the ssh branch:
        # no outcome record/consume, and the existing D2 exit propagation.
        ok = self.run_launcher(["testhost", "enter", "w15"],
                               TENDRIL_MOSH_SKIP="1",
                               TENDRIL_MOSH_RC="17",
                               TENDRIL_SSH_RC="0")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertEqual(self.outcome_files(), [])
        self.assertFalse(any("--link-open-request" in c
                             for c in self.ssh_calls()))
        self.clear()
        bad = self.run_launcher(["testhost", "enter", "w15"],
                                TENDRIL_MOSH_SKIP="1",
                                TENDRIL_MOSH_RC="17",
                                TENDRIL_SSH_RC="2")
        self.assertEqual(bad.returncode, 2, bad.stdout + bad.stderr)
        self.assertIn("session entry failed (exit 2)", bad.stderr)
        self.assertEqual(self.outcome_files(), [])
        self.assertFalse(any("--link-open-request" in c
                             for c in self.ssh_calls()))

    # ---------- bounded pause: early / no / late Enter ----------

    def test_early_enter_closes_the_pause_and_phone_exits_the_failure_code(self):
        proc = self.popen_launcher(["testhost", "enter", "w15"],
                                   TENDRIL_REMOTE_RC="1",
                                   TENDRIL_ENTRY_PAUSE_S="5")
        t0 = time.monotonic()
        out, err = proc.communicate(input="\n", timeout=10)
        elapsed = time.monotonic() - t0
        self.assertEqual(proc.returncode, 1, out + err)
        self.assertLess(elapsed, 4.0, "Enter did not close read -t early")
        self.assertIn("session entry failed (exit 1)", err)
        self.assertEqual(self.outcome_files(), [])      # consumed
        self.assertEqual(len(self.consume_calls()), 1)

    def test_no_enter_pause_times_out_bounded_and_still_exits_failure_code(self):
        proc = self.popen_launcher(["testhost", "enter", "w15"],
                                   TENDRIL_REMOTE_RC="1",
                                   TENDRIL_ENTRY_PAUSE_S="1")
        t0 = time.monotonic()
        try:
            rc = proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            self.fail("bounded pause hung without Enter")
        elapsed = time.monotonic() - t0
        out = proc.stdout.read()
        err = proc.stderr.read()
        try:
            proc.stdin.close()
        except OSError:
            pass
        self.assertEqual(rc, 1, out + err)
        self.assertGreaterEqual(elapsed, 0.7)
        self.assertLess(elapsed, 4.0)
        self.assertIn("session entry failed (exit 1)", err)
        self.assertEqual(self.outcome_files(), [])
        self.assertEqual(len(self.consume_calls()), 1)

    def test_late_enter_yields_the_recorded_failure_exactly_once(self):
        proc = self.popen_launcher(["testhost", "enter", "w15"],
                                   TENDRIL_REMOTE_RC="1",
                                   TENDRIL_ENTRY_PAUSE_S="1")
        t0 = time.monotonic()
        time.sleep(1.3)
        try:
            proc.stdin.write("\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
        try:
            rc = proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            self.fail("late Enter path hung")
        elapsed = time.monotonic() - t0
        out = proc.stdout.read()
        err = proc.stderr.read()
        try:
            proc.stdin.close()
        except OSError:
            pass
        self.assertEqual(rc, 1, out + err)
        self.assertLess(elapsed, 4.5)
        self.assertEqual(len(self.mosh_calls()), 1)
        self.assertEqual(len(self.consume_calls()), 1)
        self.assertEqual(self.outcome_files(), [])
        self.assertEqual(err.count(
            "[tendril] session entry failed (exit 1) - see the message above."),
            2)  # once remote in-band, once phone decision line

    def test_default_pause_is_literal_read_t_45(self):
        p = self.run_launcher(["testhost", "enter", "w15"],
                              TENDRIL_REMOTE_RC="0")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        mosh = self.mosh_calls()
        self.assertEqual(len(mosh), 1)
        self.assertIn("read -t 45 _er_wait", mosh[0])
        self.assertIn("session entry failed", mosh[0])
        self.assertTrue(mosh[0].endswith("; exit $_er"), mosh[0])

    def test_pause_override_accepts_only_integers_1_to_120(self):
        valid = ("1", "45", "120")
        for value in valid:
            self.clear()
            p = self.run_launcher(["testhost", "enter", "w15"],
                                  TENDRIL_REMOTE_RC="0",
                                  TENDRIL_ENTRY_PAUSE_S=value)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("read -t %s _er_wait" % value, self.mosh_calls()[0])
        invalid = ("", "0", "-1", "121", "999", "abc", "45.5", " 45",
                   "1; touch pwned", "45\n")
        for value in invalid:
            self.clear()
            p = self.run_launcher(["testhost", "enter", "w15"],
                                  TENDRIL_REMOTE_RC="0",
                                  TENDRIL_ENTRY_PAUSE_S=value)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            cmd = self.mosh_calls()[0]
            self.assertIn("read -t 45 _er_wait", cmd, repr(value))
            self.assertEqual(cmd.count("read -t "), 1, repr(value))
            self.assertNotIn("pwned", cmd, repr(value))
            self.assertNotIn("\n", cmd, repr(value))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "pwned")))

    # ---------- decision table / fail-closed ----------

    def test_decision_table_canned_outcomes(self):
        cases = [
            ("outcome_v=1\nentry_rc=2\n", 2, True),
            ("outcome_v=1\nentry_rc=1\n", 1, True),
            ("outcome_v=1\nentry_rc=127\n", 127, True),
            ("outcome_v=1\nentry_rc=absent\n", 70, True),
            ("outcome_v=1\nentry_rc=007\n", 70, True),
            ("outcome_v=1\nentry_rc=256\n", 70, True),
            ("outcome_v=1\nentry_rc=abc\n", 70, True),
            ("outcome_v=1\n", 70, True),
            ("outcome_v=2\nentry_rc=0\n", 70, True),
            ("outcome_v=1\nentry_rc=0\n", 0, False),
        ]
        for response, expected, fail in cases:
            self.clear()
            self.stub("ssh", RESPONSE_SSH_STUB)
            p = self.run_launcher(["testhost", "enter", "w15"],
                                  TENDRIL_MOSH_SKIP="1",
                                  TENDRIL_CONSUME_RESPONSE=response)
            self.assertEqual(p.returncode, expected,
                             "%r -> %s/%s" % (response, p.stdout, p.stderr))
            if fail:
                self.assertIn("session entry failed", p.stderr, response)
            else:
                self.assertNotIn("session entry failed",
                                 p.stdout + p.stderr)

    def test_retrieval_ssh_failure_exits_255_and_keeps_record_safe(self):
        for ssh_rc in ("255", "124"):
            self.clear()
            if os.path.isdir(self.outcome_dir()):
                for name in self.outcome_files():
                    os.remove(os.path.join(self.outcome_dir(), name))
            p = self.run_launcher(["testhost", "enter", "w15"],
                                  TENDRIL_REMOTE_RC="1",
                                  TENDRIL_ENTRY_PAUSE_S="1",
                                  TENDRIL_CONSUME_RC=ssh_rc)
            self.assertEqual(p.returncode, 255, p.stdout + p.stderr)
            self.assertIn("session entry failed (exit 255)", p.stderr)
            nonces = self.mosh_outcome_nonces()
            self.assertEqual(len(nonces), 1)
            path = os.path.join(self.outcome_dir(), nonces[0])
            self.assertTrue(os.path.isfile(path), self.outcome_files())
            st = os.stat(path)
            self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
            dir_st = os.stat(self.outcome_dir())
            self.assertEqual(stat.S_IMODE(dir_st.st_mode), 0o700)
            with open(path) as fh:
                content = fh.read()
            self.assertEqual(content, "outcome_v=1\nentry_rc=1\n")
            self.assertNotIn(nonces[0], content)
            self.assertEqual([n for n in self.outcome_files()
                              if n.startswith(".")], [])

    def test_success_writes_entry_rc_0_record_before_consume(self):
        p = self.run_launcher(["testhost", "enter", "w15"],
                              TENDRIL_REMOTE_RC="0",
                              TENDRIL_CONSUME_RC="255")
        self.assertEqual(p.returncode, 255, p.stdout + p.stderr)
        nonce = self.mosh_outcome_nonces()[0]
        path = os.path.join(self.outcome_dir(), nonce)
        self.assertTrue(os.path.isfile(path))
        with open(path) as fh:
            self.assertEqual(fh.read(), "outcome_v=1\nentry_rc=0\n")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_old_host_without_outcome_v_keeps_the_legacy_path(self):
        p = self.run_launcher(["testhost", "enter", "w15"],
                              TENDRIL_MOSH_SKIP="1",
                              TENDRIL_OLD_HOST="1")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("session entry failed", p.stdout + p.stderr)
        self.assertEqual(self.am_calls(), [])
        # flags: the second outcome arg is still sent; old host ignores it
        consume = self.consume_calls()
        self.assertEqual(len(consume), 1)
        self.assertEqual(len(self.mosh_outcome_nonces()), 1)
        self.clear()
        p = self.run_launcher(["testhost", "enter", "w15"],
                              TENDRIL_MOSH_SKIP="1",
                              TENDRIL_OLD_HOST="1",
                              TENDRIL_FLAG_OPEN="1")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.am_calls(), [AM_LINE])

    def test_link_key_outcome_75_is_success_not_failure(self):
        self.stub("ssh", RESPONSE_SSH_STUB)
        p = self.run_launcher(
            ["testhost", "enter", "w15"], TENDRIL_MOSH_SKIP="1",
            TENDRIL_CONSUME_RESPONSE="open\noutcome_v=1\nentry_rc=75\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("session entry failed", p.stdout + p.stderr)
        self.assertEqual(self.am_calls(), [AM_LINE])

    def test_failure_never_hands_off_to_login_shell(self):
        code, out = self.run_in_pty(
            ["enter", "w15"], timeout=4, TENDRIL_REMOTE_RC="1",
            TENDRIL_ENTRY_PAUSE_S="1")
        self.assertEqual(code, 1, out)
        self.assertIn("session entry failed (exit 1)", out)
        self.assertNotIn("LOGIN-SHELL-READY", out)
        self.assertNotIn("login", self.calls())

    def test_success_still_hands_off_to_login_shell_in_tty(self):
        code, out = self.run_in_pty(["enter", "w15"], timeout=6,
                                    TENDRIL_REMOTE_RC="0")
        self.assertEqual(code, 0, out)
        self.assertNotIn("session entry failed", out)
        self.assertIn("LOGIN-SHELL-READY", out)

    # ---------- simultaneous launches / recovery / security ----------

    def test_simultaneous_launches_use_distinct_nonces_and_never_cross_consume(self):
        p1 = self.popen_launcher(["testhost", "enter", "w15"],
                                 TENDRIL_REMOTE_RC="2",
                                 TENDRIL_ENTRY_PAUSE_S="1")
        p2 = self.popen_launcher(["testhost", "enter", "w16"],
                                 TENDRIL_REMOTE_RC="3",
                                 TENDRIL_ENTRY_PAUSE_S="1")
        results = []
        for proc, expected in ((p1, 2), (p2, 3)):
            try:
                rc = proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                self.fail("simultaneous launch hung")
            out = proc.stdout.read()
            err = proc.stderr.read()
            try:
                proc.stdin.close()
            except OSError:
                pass
            results.append((rc, out, err))
            self.assertEqual(rc, expected, out + err)
        nonces = self.mosh_outcome_nonces()
        self.assertEqual(len(nonces), 2)
        self.assertNotEqual(nonces[0], nonces[1])
        for nonce in nonces:
            self.assertRegex(nonce, r"^[0-9a-f]{32}$")
        consumes = self.consume_calls()
        self.assertEqual(len(consumes), 2)
        self.assertTrue(any(c.endswith(nonces[0]) for c in consumes))
        self.assertTrue(any(c.endswith(nonces[1]) for c in consumes))
        self.assertEqual(self.outcome_files(), [])

    def test_connection_failure_then_recovery_with_new_nonce(self):
        # mosh itself dies before the remote runs: fallback ssh path is
        # unchanged, no outcome record, no poisoning.
        first = self.run_launcher(["testhost", "enter", "w15"],
                                  TENDRIL_MOSH_SKIP="1",
                                  TENDRIL_MOSH_RC="17",
                                  TENDRIL_SSH_RC="0")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn("mosh failed - falling back to ssh", first.stdout)
        self.assertEqual(self.outcome_files(), [])
        n1 = self.mosh_outcome_nonces()
        self.assertEqual(len(n1), 1)
        self.clear()
        # a failed entry afterwards consumes its own record cleanly
        second = self.run_launcher(["testhost", "enter", "w15"],
                                   TENDRIL_REMOTE_RC="1",
                                   TENDRIL_ENTRY_PAUSE_S="1")
        self.assertEqual(second.returncode, 1, second.stdout + second.stderr)
        self.assertEqual(self.outcome_files(), [])
        self.clear()
        # and the next launch with a fresh nonce works normally
        third = self.run_launcher(["testhost", "enter", "w15"],
                                  TENDRIL_REMOTE_RC="0")
        self.assertEqual(third.returncode, 0, third.stdout + third.stderr)
        self.assertEqual(self.outcome_files(), [])
        n3 = self.mosh_outcome_nonces()
        self.assertEqual(len(n3), 1)
        self.assertNotEqual(n1[0], n3[0])

    def test_each_launch_has_a_fresh_128_bit_nonce_and_16_hex_link_nonce(self):
        nonces = []
        links = []
        for _ in range(3):
            self.clear()
            p = self.run_launcher(["testhost", "enter", "w15"],
                                  TENDRIL_REMOTE_RC="0")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            nonces.extend(self.mosh_outcome_nonces())
            links.extend(self.mosh_link_nonces())
        self.assertEqual(len(nonces), 3)
        self.assertEqual(len(set(nonces)), 3)
        self.assertEqual(len(links), 3)
        self.assertEqual(len(set(links)), 3)
        for n in nonces:
            self.assertRegex(n, r"^[0-9a-f]{32}$")
            self.assertNotIn(n, links)
        for l in links:
            self.assertRegex(l, r"^[0-9a-f]{16}$")

    def test_shell_sweep_removes_old_outcome_records(self):
        d = self.outcome_dir()
        os.makedirs(d, mode=0o700, exist_ok=True)
        old = os.path.join(d, "f" * 32)
        with open(old, "w") as fh:
            fh.write("outcome_v=1\nentry_rc=2\n")
        os.chmod(old, 0o600)
        stale = time.time() - 700
        os.utime(old, (stale, stale))
        p = self.run_launcher(["testhost", "enter", "w15"],
                              TENDRIL_REMOTE_RC="0")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(os.path.exists(old))
        self.assertEqual(self.outcome_files(), [])

    def test_missing_command_127_is_recorded_and_propagated(self):
        p = self.run_launcher(["testhost", "enter", "w15"],
                              TENDRIL_REMOTE_RC="127",
                              TENDRIL_ENTRY_PAUSE_S="1")
        self.assertEqual(p.returncode, 127, p.stdout + p.stderr)
        self.assertIn("session entry failed (exit 127)", p.stderr)
        self.assertEqual(self.outcome_files(), [])


class RemoteAgentsEntryOutcome(unittest.TestCase):
    """bin/remote-agents additive consume helper, TTL, atomic consume-once."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tendril entry ra ")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "host home")
        os.makedirs(self.home)
        self.ra = load_ra()

    def consume(self, link=LINK_NONCE, outcome=OUTCOME_NONCE):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            with contextlib.redirect_stdout(out):
                rc = self.ra._link_open_request(link, outcome)
        self.assertEqual(rc, 0)
        return out.getvalue()

    def test_one_arg_consume_response_is_byte_compatible(self):
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            self.assertEqual(self.ra._link_open_request(LINK_NONCE), 0)
        d = os.path.join(self.home, ".local", "state", "tendril", "link-open")
        os.makedirs(d, mode=0o700, exist_ok=True)
        with open(os.path.join(d, LINK_NONCE), "w") as fh:
            fh.write("open\n")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            with contextlib.redirect_stdout(out):
                self.assertEqual(self.ra._link_open_request(LINK_NONCE), 0)
        self.assertEqual(out.getvalue(), "open\n")

    def test_consume_once_prints_versioned_outcome_and_removes_record(self):
        path = write_outcome_record(self.home, OUTCOME_NONCE, rc=2)
        self.assertEqual(self.consume(), "outcome_v=1\nentry_rc=2\n")
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.consume(), "outcome_v=1\nentry_rc=absent\n")
        self.assertEqual(self.outcome_entries(), [])

    def test_open_request_and_outcome_can_both_be_consumed(self):
        d = os.path.join(self.home, ".local", "state", "tendril", "link-open")
        os.makedirs(d, mode=0o700, exist_ok=True)
        with open(os.path.join(d, LINK_NONCE), "w") as fh:
            fh.write("open\n")
        write_outcome_record(self.home, OUTCOME_NONCE, rc=1)
        out = self.consume()
        self.assertEqual(out, "open\noutcome_v=1\nentry_rc=1\n")

    def outcome_entries(self):
        d = os.path.join(self.home, ".local", "state", "tendril",
                         "entry-outcome")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def test_ttl_sweep_applies_to_all_records(self):
        old = write_outcome_record(self.home, "a" * 32, rc=1)
        fresh = write_outcome_record(self.home, OUTCOME_NONCE, rc=3)
        stale = time.time() - self.ra.ENTRY_OUTCOME_TTL_S - 5
        os.utime(old, (stale, stale))
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            self.assertEqual(self.ra._consume_entry_outcome(OUTCOME_NONCE), 3)
        self.assertFalse(os.path.exists(old))
        self.assertFalse(os.path.exists(fresh))

    def test_expired_record_is_absent_and_removed(self):
        path = write_outcome_record(self.home, OUTCOME_NONCE, rc=1)
        stale = time.time() - self.ra.ENTRY_OUTCOME_TTL_S - 5
        os.utime(path, (stale, stale))
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            self.assertIsNone(self.ra._consume_entry_outcome(OUTCOME_NONCE))
        self.assertFalse(os.path.exists(path))

    def test_malformed_and_unreadable_records_fail_closed_as_absent(self):
        for content in ("", "garbage\n", "outcome_v=1\n",
                        "outcome_v=1\nentry_rc=abc\n",
                        "outcome_v=1\nentry_rc=999\n",
                        "outcome_v=2\nentry_rc=0\n",
                        "outcome_v=1\nentry_rc=-1\n",
                        "outcome_v=1\nentry_rc=1 \n"):
            path = write_outcome_record(self.home, OUTCOME_NONCE,
                                        content=content)
            with mock.patch.dict(os.environ, {"HOME": self.home}):
                self.assertIsNone(
                    self.ra._consume_entry_outcome(OUTCOME_NONCE), content)
            self.assertFalse(os.path.exists(path))
        path = write_outcome_record(self.home, OUTCOME_NONCE, rc=1)
        os.chmod(path, 0o000)
        if os.geteuid() == 0:
            os.chmod(path, 0o600)
            self.skipTest("root can read a 000 file")
        try:
            with mock.patch.dict(os.environ, {"HOME": self.home}):
                self.assertIsNone(
                    self.ra._consume_entry_outcome(OUTCOME_NONCE))
        finally:
            if os.path.exists(path):
                os.chmod(path, 0o600)

    def test_invalid_outcome_nonce_never_escapes_the_state_dir_or_consumes(self):
        victim = write_outcome_record(self.home, OUTCOME_NONCE, rc=1)
        for bad in ("../../x", LINK_NONCE, OUTCOME_NONCE.upper(),
                    OUTCOME_NONCE + "0", "", None):
            with mock.patch.dict(os.environ, {"HOME": self.home}):
                self.assertIsNone(self.ra._consume_entry_outcome(bad), bad)
        self.assertTrue(os.path.exists(victim))
        self.assertEqual(self.consume(outcome="../../x"),
                         "outcome_v=1\nentry_rc=absent\n")
        self.assertTrue(os.path.exists(victim))

    def test_only_own_nonce_is_consumed_no_cross_consumption(self):
        a = write_outcome_record(self.home, "a" * 32, rc=2)
        b = write_outcome_record(self.home, "b" * 32, rc=3)
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            self.assertEqual(self.ra._consume_entry_outcome("a" * 32), 2)
            self.assertIsNone(self.ra._consume_entry_outcome("a" * 32))
            self.assertEqual(self.ra._consume_entry_outcome("b" * 32), 3)
        self.assertFalse(os.path.exists(a))
        self.assertFalse(os.path.exists(b))

    def test_old_8cabec1_handler_ignores_the_extra_arg_and_emits_no_outcome_v(self):
        # Mirror of 8cabec1's dispatch: only args[i+1] is passed to
        # _link_open_request; any trailing outcome nonce is ignored.
        d = os.path.join(self.home, ".local", "state", "tendril", "link-open")
        os.makedirs(d, mode=0o700, exist_ok=True)
        with open(os.path.join(d, LINK_NONCE), "w") as fh:
            fh.write("open\n")
        record = write_outcome_record(self.home, OUTCOME_NONCE, rc=1)
        argv = ["--link-open-request", LINK_NONCE, OUTCOME_NONCE]
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            i = argv.index("--link-open-request")
            with contextlib.redirect_stdout(out):
                rc = self.ra._link_open_request(
                    argv[i + 1] if i + 1 < len(argv) else None)
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "open\n")
        self.assertNotIn("outcome_v", out.getvalue())
        self.assertTrue(os.path.exists(record))     # old host cannot consume it

    def test_trailing_newline_nonces_are_rejected_without_file_access(self):
        record = write_outcome_record(self.home, OUTCOME_NONCE, rc=2)
        before = os.stat(record).st_mtime_ns
        self.assertEqual(
            self.consume(outcome=OUTCOME_NONCE + "\n"),
            "outcome_v=1\nentry_rc=absent\n")
        self.assertTrue(os.path.exists(record))
        self.assertEqual(os.stat(record).st_mtime_ns, before)
        self.assertEqual(self.outcome_entries(), [OUTCOME_NONCE])
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            self.assertIsNone(
                self.ra._consume_entry_outcome(OUTCOME_NONCE + "\n"))
        self.assertEqual(self.outcome_entries(), [OUTCOME_NONCE])
        # link nonce with a trailing newline is rejected too: its open
        # request is neither honored nor touched.
        d = os.path.join(self.home, ".local", "state", "tendril", "link-open")
        os.makedirs(d, mode=0o700, exist_ok=True)
        flag = os.path.join(d, LINK_NONCE)
        with open(flag, "w") as fh:
            fh.write("open\n")
        before = os.stat(flag).st_mtime_ns
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            with contextlib.redirect_stdout(out):
                rc = self.ra._link_open_request(LINK_NONCE + "\n")
        self.assertEqual((rc, out.getvalue()), (0, ""))
        self.assertTrue(os.path.exists(flag))
        self.assertEqual(os.stat(flag).st_mtime_ns, before)
        self.assertEqual(os.listdir(d), [LINK_NONCE])
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            self.assertFalse(
                self.ra._request_link_open(LINK_NONCE + "\n"))
        self.assertEqual(os.listdir(d), [LINK_NONCE])

    def test_consumed_claim_leaves_no_temp_files(self):
        write_outcome_record(self.home, OUTCOME_NONCE, rc=1)
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            self.assertEqual(self.ra._consume_entry_outcome(OUTCOME_NONCE), 1)
        self.assertEqual(self.outcome_entries(), [])


if __name__ == "__main__":
    unittest.main()
