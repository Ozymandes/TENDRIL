"""A machine without a service manager: what counts as a running scheduler, and
`tendril keep`, which is one. Real processes, temporary HOME, no Herdr."""
import fcntl
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(REPO, "bin")
if BIN not in sys.path:
    sys.path.insert(0, BIN)
import tendril_health as th  # noqa: E402
import tendril_schedule as ts  # noqa: E402


class Driven(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = t.name
        self.addCleanup(setattr, ts, "SYSTEMD_BOOTED", ts.SYSTEMD_BOOTED)
        ts.SYSTEMD_BOOTED = os.path.join(self.home, "nowhere")

    def unit(self):
        d = os.path.join(self.home, ".config", "systemd", "user")
        os.makedirs(d)
        open(os.path.join(d, "tendril-schedule.timer"), "w").close()

    def available(self, now):
        return ts.snapshot_section(now=now, home=self.home)[0]["available"]

    def test_a_timer_file_nobody_runs_is_no_scheduler(self):
        self.unit()
        self.assertFalse(self.available(1000), "no systemd: the file promises nothing")
        self.assertEqual({"state": "never", "by": "keep"}, ts.snapshot_section(now=1000, home=self.home)[0]["driver"])
        ts.SYSTEMD_BOOTED = self.home
        self.assertTrue(self.available(1000), "systemd, and no tick on record yet")

    def test_the_last_tick_is_the_proof(self):
        ts.note_tick(self.home, now=1000)
        self.assertTrue(self.available(1000 + ts.DRIVER_STALE_S))
        self.assertFalse(self.available(1001 + ts.DRIVER_STALE_S))
        self.unit()
        ts.SYSTEMD_BOOTED = self.home
        self.assertFalse(self.available(9999), "a stopped timer is a stopped scheduler")
        ts.note_tick(self.home, now=9999)
        self.assertTrue(self.available(9999))

    def test_a_keeper_that_is_gone_is_told_after_a_minute(self):
        lock = os.path.join(self.home, ".local", "state", "tendril", "keep.lock")
        with mock.patch.dict(os.environ, TENDRIL_TICK_BY="keep"):
            ts.note_tick(self.home, now=1000)
        self.assertTrue(self.available(1059), "a start script has time to start it again")
        self.assertFalse(self.available(1061))
        with open(lock, "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertTrue(self.available(1400), "a round may take long: it lives")
            self.assertFalse(self.available(1601), "but not for ever")
        ts.note_tick(self.home, now=1000)
        self.assertTrue(self.available(1500), "a cron line has no process to look for")

    def test_a_phone_is_told_why(self):
        def told(now):
            return ts.snapshot_section(now=now, home=self.home)[0]["driver"]
        ts.note_tick(self.home, now=1000)
        self.assertEqual({"state": "running", "by": "keep", "last": 1000}, told(1200))
        self.assertEqual({"state": "stopped", "by": "keep", "last": 1000}, told(99999))
        ts.SYSTEMD_BOOTED = self.home
        self.assertEqual({"state": "stopped", "by": "systemd", "last": 1000}, told(99999))

    def test_health_says_the_same_without_systemd(self):
        # in a full run other tests load the module under the same name again
        with mock.patch.dict(sys.modules, tendril_schedule=ts):
            self.health()

    def health(self):
        def doc(now):
            return th.health_doc(home=self.home, now=now, probe=lambda: ("running", "0.9.3", True), install="healthy", capacity={})
        self.assertEqual("absent", doc(1000)["scheduler"]["state"], "nothing installed, nothing ever ran")
        ts.note_tick(self.home, now=1000)
        d = doc(1100)
        self.assertEqual(("active", "active", 1000), (d["scheduler"]["state"], d["guardian"]["state"], d["scheduler"]["last_tick_at"]))
        self.assertEqual("inactive", d["notify"]["state"], "a cron line keeps no watcher")
        self.assertEqual("inactive", doc(99999)["scheduler"]["state"])


class Keep(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = t.name
        self.env = {"HOME": self.home, "PATH": os.path.join(self.home, "nothing"), "PYTHONDONTWRITEBYTECODE": "1",
                    "TENDRIL_SYSTEMD_BOOTED": os.path.join(self.home, "nowhere")}
        self.tick = os.path.join(self.home, ".local", "state", "tendril", "schedule.tick")

    def keep(self, *a, **k):
        return subprocess.Popen([sys.executable, os.path.join(BIN, "remote-agents"), "keep", *a], env=self.env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                # as from a terminal: a suite run in the background hands down an ignored Ctrl+C
                                preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL), **k)

    def test_once_ticks_and_ends(self):
        p = self.keep("--once")
        out, _ = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, out)
        self.assertTrue(os.path.isfile(self.tick))
        self.assertEqual(self.keep("--twice").wait(timeout=30), 2)

    def test_one_at_a_time_and_nothing_outlives_it(self):
        p = self.keep()
        for _ in range(200):
            if os.path.isfile(self.tick):
                break
            time.sleep(0.1)
        self.assertTrue(os.path.isfile(self.tick), "it ticks at once")
        second = self.keep()
        self.assertIn("already running", second.communicate(timeout=30)[0])
        kids = subprocess.run(["/usr/bin/pgrep", "-P", str(p.pid), "-f", "herdr-notify"], capture_output=True, text=True).stdout.split() \
            if os.path.exists("/usr/bin/pgrep") else []
        p.send_signal(signal.SIGINT)
        self.assertEqual(p.wait(timeout=30), 0)
        for _ in range(120):
            if not any(os.path.exists("/proc/" + k) for k in kids):
                break
            time.sleep(0.25)
        self.assertFalse([k for k in kids if os.path.exists("/proc/" + k)], "the watcher ended with it")
        p.stdout.close()

    def say(self, *a):
        p = self.keep(*a)
        out = p.communicate(timeout=90)[0]
        return p.returncode, out

    def until(self, ok, why, s=30):
        end = time.time() + s
        while time.time() < end:
            if ok():
                return
            time.sleep(0.1)
        self.fail(why)

    def kids(self, pid):
        """The keeper's notification process(es)."""
        out = []
        for k in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open("/proc/%s/stat" % k) as f:
                    st = f.read().rsplit(")", 1)[1].split()
                with open("/proc/%s/cmdline" % k, "rb") as f:
                    cmd = f.read()
            except OSError:
                continue
            if int(st[1]) == pid and st[0] != "Z" and b"herdr-notify" in cmd:
                out.append(int(k))
        return out

    def end(self, p):
        if p.poll() is None:
            p.kill()
        p.wait()
        p.stdout.close()

    def test_many_started_at_once_leave_one(self):
        ps = [self.keep() for _ in range(8)]
        for p in ps:
            self.addCleanup(self.end, p)
        self.until(lambda: sum(p.poll() is None for p in ps) == 1, "seven step aside")
        time.sleep(1)
        self.assertEqual(1, sum(p.poll() is None for p in ps))
        self.assertEqual({0}, {p.returncode for p in ps} - {None}, "stepping aside is no error")

    @unittest.skipUnless(os.path.isdir("/proc/self"), "reads /proc")
    def test_its_watcher_is_started_again_itself_it_is_not(self):
        p = self.keep()
        self.addCleanup(self.end, p)
        self.until(lambda: self.kids(p.pid), "it has a watcher")
        first = self.kids(p.pid)
        os.kill(first[0], signal.SIGKILL)
        self.until(lambda: self.kids(p.pid) not in ([], first), "a new watcher at the next round", 50)
        self.assertEqual(1, len(self.kids(p.pid)))
        self.assertIsNone(p.poll(), "by the same keeper")
        self.assertEqual((0, True), (lambda rc, out: (rc, "driven by tendril keep" in out))(*self.say("--status")))
        # the keeper itself: gone is gone, and that is what is said
        p.kill()
        p.wait()
        lock = os.path.join(os.path.dirname(self.tick), "keep.lock")
        time.sleep(6)
        self.assertFalse(ts.held(lock), "nothing of TENDRIL's started another")
        os.utime(self.tick, (time.time() - 61,) * 2)
        rc, out = self.say("--status")
        self.assertEqual((1, True), (rc, "Scheduler stopped: driven by nothing" in out), out)

    def test_it_ends_when_asked_and_an_old_request_ends_nobody(self):
        self.assertEqual(1, self.say("--stop")[0], "nobody there")
        p = self.keep()
        self.addCleanup(self.end, p)
        self.until(lambda: os.path.isfile(self.tick), "it ticks")
        rc, out = self.say("--stop")
        self.assertEqual((0, True), (rc, "has ended" in out), out)
        self.assertEqual(0, p.wait(timeout=30))
        q = self.keep()
        self.addCleanup(self.end, q)
        time.sleep(3)
        self.assertIsNone(q.poll(), "the request of before is spent")


if __name__ == "__main__":
    unittest.main()
