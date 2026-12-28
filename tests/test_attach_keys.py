"""What a key becomes on its way through the attach bridge. A real pty on both
sides and a stand-in for Herdr that writes down every byte it is given, and
when. No Herdr, no network, temporary HOME."""
import os
import pty
import select
import sys
import tempfile
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERDR = r"""#!%s
import os, select, sys, time, tty
tty.setraw(0)
log = open(os.environ["KEY_LOG"], "w", buffering=1)
os.write(1, b"\x1b[?1003hREADY")
end = time.time() + 20
n = 0
while time.time() < end:
    if select.select([0], [], [], 0.05)[0]:
        d = os.read(0, 4096)
        if not d or d == b"q":
            break
        log.write("%%f %%s\n" %% (time.time(), d.hex()))
    if os.environ.get("KEY_SPIN"):
        n += 1
        os.write(1, b"\r" + b"|/-+"[n %% 4:n %% 4 + 1])
""" % sys.executable
ATTACH = ("import importlib.util as u, importlib.machinery as m, sys; sys.path.insert(0, sys.argv[1]);"
          "l = m.SourceFileLoader('ra', sys.argv[1] + '/remote-agents'); s = u.spec_from_loader('ra', l);"
          "r = u.module_from_spec(s); l.exec_module(r); r.HERDR = sys.argv[2]; r._attach_session()")
# what Termux sends (KeyHandler.java), and what the pane must get
KEYS = [("a", b"a", b"a"), ("Enter", b"\r", b"\r"), ("Escape", b"\x1b", b"\x1b"), ("Tab", b"\t", b"\t"),
        ("Shift+Tab", b"\x1b[Z", b"\x1b[Z"), ("Up", b"\x1b[A", b"\x1b[A"), ("Down", b"\x1b[B", b"\x1b[B"),
        ("Right", b"\x1b[C", b"\x1b[C"), ("Left", b"\x1b[D", b"\x1b[D"), ("application Up", b"\x1bOA", b"\x1bOA"),
        ("Ctrl+C", b"\x03", b"\x03"), ("Ctrl+D", b"\x04", b"\x04"), ("Ctrl+Z", b"\x1a", b"\x1a"), ("Alt+d", b"\x1bd", b"\x1bd"),
        ("Home", b"\x1b[H", b"\x1b[H"), ("PgUp", b"\x1b[5~", b"\x1b[5~"), ("Ctrl+Right", b"\x1b[1;5C", b"\x1b[1;5C"),
        ("text", "\u00fc\u0639".encode(), "\u00fc\u0639".encode()), ("Ctrl+Home detaches", b"\x1b[1;5H", b"\x1bd")]


class Keys(unittest.TestCase):
    def go(self, spin):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        herdr, log = os.path.join(t.name, "herdr"), os.path.join(t.name, "keys")
        with open(herdr, "w", encoding="utf-8") as f:
            f.write(HERDR)
        os.chmod(herdr, 0o755)
        env = {"HOME": t.name, "PATH": "/usr/bin:/bin", "TERM": "xterm-256color", "KEY_LOG": log,
               "PYTHONDONTWRITEBYTECODE": "1", "TENDRIL_CLIENT": "termux", **({"KEY_SPIN": "1"} if spin else {})}
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(sys.executable, [sys.executable, "-c", ATTACH, os.path.join(REPO, "bin"), herdr], env)
        self.addCleanup(os.waitpid, pid, 0)
        self.addCleanup(os.close, fd)
        out = b""

        def pump(s):
            nonlocal out
            end = time.time() + s
            while time.time() < end:
                if select.select([fd], [], [], 0.02)[0]:
                    try:
                        out += os.read(fd, 4096)
                    except OSError:
                        return
        end = time.time() + 20
        while b"READY" not in out and time.time() < end:
            pump(0.1)
        self.assertIn(b"READY", out)
        self.assertIn(b"\x1b[?1002h", out)
        sent = []
        for _, typed, _ in KEYS:
            sent.append(time.time())
            os.write(fd, typed)
            pump(0.35)
        os.write(fd, b"q")
        pump(0.5)
        with open(log, encoding="ascii") as f:
            got = [(float(a), bytes.fromhex(b)) for a, b in (line.split() for line in f)]
        return sent, got

    def check(self, spin):
        sent, got = self.go(spin)
        self.assertEqual([k[2] for k in KEYS], [b for _, b in got], "each key by itself, in order, nothing added")
        for (name, _, _), at, (arrived, _) in zip(KEYS, sent, got):
            self.assertLess(arrived - at, 0.3, name + " arrived while it was the last key pressed")

    def test_every_key_on_a_quiet_screen(self):
        self.check(False)

    def test_every_key_while_an_agent_draws(self):
        """Escape used to wait for a second of silence that a spinner never
        gives, and then reached the pane fused with the next key, as Alt."""
        self.check(True)


if __name__ == "__main__":
    unittest.main()
