"""Headless Linux host compatibility.

Covers the supported headless profile without a desktop session:
- Python 3.10/3.9 host config fallback (Herdr `[keys]` without tomllib);
- console/snapshot and host facts with no desktop notifier, Hyprland/Omarchy,
  Mosh or Tailscale;
- truthful absent/degraded user systemd reporting for refresh/install;
- install dry-run/upgrade with missing optional components in a throwaway HOME.

Every write goes under a temp HOME; systemctl/herdr are stubs; nothing in the
live HOME or user systemd is touched.
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(REPO, "bin")
INSTALL = os.path.join(REPO, "install")
if BIN not in sys.path:
    sys.path.insert(0, BIN)

import tendril_host as th  # noqa: E402
import tendril_upgrade as tu  # noqa: E402


def load_cli():
    loader = SourceFileLoader("remote_agents_headless",
                              os.path.join(BIN, "remote-agents"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


ra = load_cli()

HELP_CONFIG_FIXTURE = (
    "[keys]\n"
    'prefix = "ctrl+space"\n'
    'detach = ["prefix+d", "alt+d", "ctrl+]"]\n'
    'new_tab = ["prefix+c", "alt+t"]\n'
    'switch_tab = ["prefix+1..9", "alt+1..9"]\n'
    'next_tab = "prefix+n"\n'
    'previous_tab = "prefix+p"\n'
    'next_workspace = ["prefix+shift+n", "alt+down"]\n'
    'previous_workspace = ["prefix+shift+p", "alt+up"]\n'
    'split_horizontal = ["prefix+h", "alt+enter"]\n'
    'close_pane = ["prefix+x", "alt+esc"]\n'
    'help = "prefix+?"\n'
)

HERDR_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "${TENDRIL_HERDR_LOG:-/dev/null}"
case "$1" in
  --version) echo "herdr 0.9.3" ;;
  status)
      [ "$2" = "server" ] || { echo "status: running"; \\
        echo "endpoint_compatible: yes"; exit 0; }
      echo '{"status":"running","running":true,"version":"0.9.3",'
      echo '"compatible":true,"endpoint_compatible":true}' ;;
  *) exit 0 ;;
esac
"""

SYSTEMCTL_OFFLINE_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$TENDRIL_SYSTEMCTL_LOG"
case "$1 $2" in
  "--user is-system-running") echo offline; exit 1 ;;
  "--user is-active") echo inactive; exit 3 ;;
esac
exit 0
"""

FORBIDDEN_SH_STUB = """#!/bin/sh
printf '%s %s\\n' "$0" "$*" >> "$TENDRIL_FORBIDDEN_LOG"
exit 126
"""


def stub_body(template):
    return template.split("\n", 1)[1]


class TempHome(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tendril-headless-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.stubdir = os.path.join(self.tmp, "bin")
        os.makedirs(self.home)
        os.makedirs(self.stubdir)

    def stub(self, name, body):
        path = os.path.join(self.stubdir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n" + body)
        os.chmod(path, 0o755)
        return path

    def headless_env(self, **over):
        e = dict(os.environ)
        e["HOME"] = self.home
        e["PATH"] = self.stubdir + os.pathsep + e.get("PATH", "")
        e["SHELL"] = "/bin/sh"
        e["PYTHONDONTWRITEBYTECODE"] = "1"
        e["TENDRIL_LINK_FETCH"] = "0"
        for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
                  "XDG_RUNTIME_DIR", "TENDRIL_ALIAS", "AGENT_ALIAS",
                  "REMOTE_AGENTS_CONFIG", "HERDR_BIN", "HERDR_CONFIG_PATH"):
            e.pop(k, None)
        e.update(over)
        return e


class Python310HerdrKeys(TempHome):
    def config(self, text=HELP_CONFIG_FIXTURE):
        path = os.path.join(self.home, "config.toml")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def fallback(self, path):
        with mock.patch.dict(sys.modules, {"tomllib": None}):
            return ra._herdr_keys(path)

    def test_tomllib_blocked_uses_stdlib_fallback_for_keys_table(self):
        path = self.config()
        keys = self.fallback(path)
        self.assertEqual(keys["__prefix"], "ctrl+space")
        self.assertEqual(keys["detach"], ["prefix+d", "alt+d", "ctrl+]"])
        self.assertEqual(keys["help"], ["prefix+?"])
        self.assertEqual(ra._render_chord("prefix+c", keys), "Ctrl+Space c")

    def test_fast_path_and_fallback_agree(self):
        path = self.config()
        self.assertEqual(ra._herdr_keys(path), self.fallback(path))

    def test_help_renders_config_under_python310_path(self):
        path = self.config()
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(sys.modules, {"tomllib": None}))
            stack.enter_context(mock.patch.object(
                ra, "_herdr_config_path", return_value=path))
            stack.enter_context(mock.patch.object(
                ra.shutil, "get_terminal_size",
                return_value=os.terminal_size((80, 24))))
            stack.enter_context(mock.patch.object(ra, "wait_for_key"))
            stack.enter_context(contextlib.redirect_stdout(out))
            ra.help_screen()
        text = ra.re.sub(r"\x1b\[[0-9;]*m", "", out.getvalue())
        self.assertIn("Ctrl+Space c", text)
        self.assertIn("Ctrl+Space d", text)
        self.assertNotIn("Ctrl+B", text)

    def test_fallback_reads_only_flat_keys_strings_and_arrays(self):
        path = self.config(
            "[other]\nprefix = \"wrong\"\n"
            "[keys]\n"
            "prefix = 'ctrl+b'  # comment\n"
            "foo = 12\n"
            "bar = true\n"
            "detach = [\n"
            "  \"prefix+d\",\n"
            "  \"alt+d\", # inline\n"
            "]\n"
            "[keys.indexed]\ntabs = \"ctrl\"\n")
        keys = self.fallback(path)
        self.assertEqual(keys["__prefix"], "ctrl+b")
        self.assertEqual(keys["detach"], ["prefix+d", "alt+d"])
        self.assertNotIn("foo", keys)
        self.assertNotIn("bar", keys)
        self.assertNotIn("indexed", keys)
        self.assertNotIn("tabs", keys)

    def test_malformed_or_missing_config_is_total(self):
        self.assertEqual(self.fallback(os.path.join(self.home, "missing")),
                         {})
        path = self.config("not toml [[[\n[keys]\nbroken = [\"open\"\n")
        self.assertIsInstance(self.fallback(path), dict)
        self.assertIsInstance(ra._parse_herdr_keys_toml("garbage = = ="), dict)


class HeadlessConsoleFacts(TempHome):
    def test_no_tailscale_or_mosh_selects_ssh_fallback(self):
        with mock.patch.object(ra.tendril_host, "tailscale_identity",
                               return_value=("", "")):
            with mock.patch.object(ra.shutil, "which", return_value=None):
                self.assertEqual(ra._pair_reach("server.lan"), "SSH")
                self.assertEqual(ra._pair_reach("host.ts.net"),
                                 "Tailscale + SSH")
            with mock.patch.object(ra.shutil, "which",
                                   side_effect=lambda n: "/usr/bin/mosh"
                                   if n == "mosh" else None):
                self.assertEqual(ra._pair_reach("server.lan"), "SSH")
                self.assertEqual(ra._pair_reach("host.ts.net"),
                                 "Tailscale + Mosh")

    def test_tailscale_missing_is_down_without_crashing_console(self):
        rows = [{"id": "w1", "label": "work", "number": 1, "focused": True,
                 "agents": [], "path": "", "rank": 3}]
        with mock.patch.object(ra, "run", return_value=(127, "", "not found")):
            self.assertEqual(ra.tailscale_parts(), ("DOWN", ""))
        with mock.patch.object(th, "tailscale_cli", return_value=None):
            self.assertEqual(th.tailscale_identity(), ("", ""))
            self.assertEqual(th.tailscale_ip(), "")
            self.assertEqual(th.facts(run=lambda *a, **k: (127, "", ""))
                             ["tailscale"], "down")
        out = io.StringIO()
        with mock.patch.object(ra, "tailscale_parts",
                               return_value=("DOWN", "")):
            with contextlib.redirect_stdout(out):
                ra.render(rows)
        plain = ra.re.sub(r"\x1b\[[0-9;]*m", "", out.getvalue())
        self.assertIn("DOWN", plain)
        self.assertIn("work", plain)

    def test_missing_notifier_module_and_notify_config_are_non_fatal(self):
        missing = os.path.join(self.home, "missing-herdr-notify")
        with mock.patch.object(ra, "NOTIFY_BIN", missing), \
                mock.patch.object(ra, "NOTIFY_ENV",
                                  os.path.join(self.home, "notify.env")):
            self.assertIsNone(ra._notify_module())
            self.assertIsNone(ra._schedule_notifier())
            self.assertEqual(ra._notify_config(), ("", "", ""))

    def test_info_reports_no_manager_instead_of_stopped(self):
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(ra, "tailscale_parts",
                                                  return_value=("DOWN", "")))
            stack.enter_context(mock.patch.object(
                ra, "run", return_value=(0, "Filesystem Size Used Avail "
                                            "Use% Mounted on\n/dev/root 1G 1G "
                                            "1G 1% /\n", "")))
            stack.enter_context(mock.patch.object(ra, "collect",
                                                  return_value=[]))
            stack.enter_context(mock.patch.object(ra, "wait_for_key"))
            stack.enter_context(mock.patch.object(
                ra.tendril_host, "backend", return_value=None))
            stack.enter_context(contextlib.redirect_stdout(out))
            ra.info()
        plain = ra.re.sub(r"\x1b\[[0-9;]*m", "", out.getvalue())
        self.assertIn("Watcher    NO MANAGER", plain)
        self.assertIn("tailscale down", plain)

    def test_snapshot_succeeds_without_desktop_tailscale_or_mosh(self):
        snap = {"result": {"snapshot": {
            "workspaces": [], "panes": [], "agents": [],
            "focused_pane_id": None}}}
        calls = []

        def fake_run(args, timeout=6):
            calls.append(list(args))
            if args[1:] == ["api", "snapshot"]:
                return 0, json.dumps(snap), ""
            if args[0] == "tailscale":
                return 127, "", "not found"
            return 0, "", ""

        out, err = io.StringIO(), io.StringIO()
        cache = tempfile.mkdtemp(prefix="tendril-headless-cache-")
        self.addCleanup(shutil.rmtree, cache, True)
        with contextlib.ExitStack() as stack:
            queue = [
                mock.patch.object(ra, "HERDR", "herdr"),
                mock.patch.object(ra, "HOST_LABEL", "headless-host"),
                mock.patch.object(ra, "run", fake_run),
                mock.patch.object(ra.sys, "argv", ["remote-agents", "snapshot"]),
                mock.patch.object(ra.sys, "stdout", out),
                mock.patch.object(ra.sys, "stderr", err),
                mock.patch.object(ra.time, "time", return_value=1760000000.4),
                mock.patch.dict(sys.modules, {"tendril_capacity": None,
                                              "tendril_schedule": None,
                                              "tendril_titles": None}),
            ]
            if ra.tendril_telemetry is not None:
                queue.append(mock.patch.object(
                    ra.tendril_telemetry, "CACHE_FILE",
                    os.path.join(cache, "telemetry-v2.json")))
            for c in queue:
                c.start()
                stack.callback(c.stop)
            rc = ra.main()
        self.assertEqual(rc, 0, err.getvalue())
        lines = out.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1)
        doc = json.loads(lines[0])
        self.assertEqual(doc["version"], 3)
        self.assertEqual(doc["host"], "headless-host")
        self.assertEqual(calls[0][1:], ["api", "snapshot"])


class SystemdRefreshTruth(TempHome):
    def make_pkg(self):
        pkg = tempfile.mkdtemp(prefix="tendril-headless-pkg-")
        self.addCleanup(shutil.rmtree, pkg, True)
        os.makedirs(os.path.join(pkg, "systemd"))
        for name in (th.SCHEDULE_UNIT, th.SCHEDULE_TIMER,
                     th.GUARDIAN_UNIT, th.GUARDIAN_TIMER):
            with open(os.path.join(pkg, "systemd", name), "w") as f:
                f.write("# %s body\n" % name)
        return pkg

    def run_fake(self, state="offline", active="inactive"):
        calls = []
        live = {"active": active}

        def run(args, timeout=6, **kw):
            calls.append(list(args))
            if args == ["systemctl", "--user", "is-system-running"]:
                out = "%s\n" % state
                return (0 if state == "running" else 1), out, ""
            if args[-2:-1] == ["is-active"]:
                cur = live["active"]
                return (0 if cur == "active" else 3), cur + "\n", ""
            if args[-2:-1] == ["is-enabled"]:
                return 0, "disabled\n", ""
            if args[-3:-2] == ["enable"]:
                live["active"] = "active"
                return 0, "", ""
            return 0, "", ""

        run.calls = calls
        return run

    def refresh(self, func, pkg, run, probe=True, preserve=False):
        out = io.StringIO()
        rc = func(pkg, run=run, out=out, home_dir=self.home,
                  which=lambda n: n == "systemctl",
                  probe_manager=probe, preserve=preserve)
        return rc, out.getvalue()

    def test_absent_schedule_manager_never_reloads_or_enables(self):
        pkg = self.make_pkg()
        run = self.run_fake("offline")
        rc, out = self.refresh(th.refresh_schedule, pkg, run)
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(os.path.join(
            self.home, ".config", "systemd", "user", th.SCHEDULE_UNIT)))
        self.assertIn("no live systemd user manager (offline)", out)
        self.assertIn("timer NOT activated", out)
        self.assertIn("remote-agents schedule tick", out)
        self.assertEqual(run.calls,
                         [["systemctl", "--user", "is-system-running"]])

    def test_absent_guardian_manager_never_reloads_or_enables(self):
        pkg = self.make_pkg()
        run = self.run_fake("offline")
        rc, out = self.refresh(th.refresh_guardian, pkg, run)
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(os.path.join(
            self.home, ".config", "systemd", "user", th.GUARDIAN_UNIT)))
        self.assertIn("no live systemd user manager (offline)", out)
        self.assertIn("remote-agents health tick", out)
        self.assertEqual(run.calls,
                         [["systemctl", "--user", "is-system-running"]])

    def test_degraded_manager_is_accepted_and_reported(self):
        pkg = self.make_pkg()
        run = self.run_fake("degraded", active="active")
        rc, out = self.refresh(th.refresh_schedule, pkg, run)
        self.assertEqual(rc, 0)
        self.assertIn("systemd user manager degraded", out)
        verbs = [c[2] for c in run.calls if len(c) > 2]
        self.assertIn("daemon-reload", verbs)
        self.assertIn("enable", verbs)

    def test_cli_probes_but_direct_refresh_keeps_legacy_sequence(self):
        pkg = self.make_pkg()
        run = self.run_fake("offline")
        rc, out = self.refresh(th.refresh_schedule, pkg, run, probe=False)
        self.assertEqual(rc, 0)
        self.assertFalse(any(c[-1] == "is-system-running"
                             for c in run.calls), run.calls)
        self.assertIn("scheduler: timer enabled", out)
        self.assertIn("scheduler: timer is active", out)

    def test_recovery_manager_reappears_no_false_preserve_activation(self):
        pkg = self.make_pkg()
        run = self.run_fake("offline")
        rc, out = self.refresh(th.refresh_schedule, pkg, run, preserve=True)
        self.assertEqual(rc, 0)
        self.assertIn("no live systemd user manager", out)
        self.assertEqual(run.calls,
                         [["systemctl", "--user", "is-system-running"]])
        run.calls[:] = []
        # manager answers again; upgrade path stays preserve (no enable/start)
        run = self.run_fake("running", active="inactive")
        rc, out = self.refresh(th.refresh_schedule, pkg, run, preserve=True)
        self.assertEqual(rc, 0)
        self.assertIn("content unchanged - states preserved", out)
        self.assertFalse(any(c[2] in ("enable", "start", "restart")
                             for c in run.calls if len(c) > 2), run.calls)
        # install/refresh path (not preserve) re-enables the now-live timer
        run = self.run_fake("running", active="inactive")
        rc, out = self.refresh(th.refresh_schedule, pkg, run)
        self.assertEqual(rc, 0)
        self.assertIn("timer was inactive - enabled", out)
        self.assertTrue(any(c[2] == "enable" for c in run.calls if len(c) > 2),
                        run.calls)

    def test_user_systemd_state_is_total(self):
        self.assertEqual(th._user_systemd_state(
            run=lambda *a, **k: (_ for _ in ()).throw(OSError("x"))), "")
        self.assertEqual(th._user_systemd_state(
            run=lambda *a, **k: (124, "", "timeout")), "")


class HeadlessInstall(TempHome):
    def write_stubs(self):
        self.herdr_log = os.path.join(self.tmp, "herdr.log")
        self.sysctl_log = os.path.join(self.tmp, "systemctl.log")
        self.forbidden_log = os.path.join(self.tmp, "forbidden.log")
        self.stub("herdr", stub_body(HERDR_STUB))
        self.stub("systemctl", stub_body(SYSTEMCTL_OFFLINE_STUB))
        for name in ("sudo", "notify-send", "hyprctl", "omarchy",
                     "curl", "wget"):
            self.stub(name, stub_body(FORBIDDEN_SH_STUB))
        return {
            "TENDRIL_HERDR_LOG": self.herdr_log,
            "TENDRIL_SYSTEMCTL_LOG": self.sysctl_log,
            "TENDRIL_FORBIDDEN_LOG": self.forbidden_log,
        }

    def logs(self, path):
        try:
            with open(path) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def run_install(self, *args):
        extra = self.write_stubs()
        env = self.headless_env(**extra)
        return subprocess.run(
            ["/bin/sh", INSTALL] + list(args), env=env,
            capture_output=True, text=True, timeout=240,
            stdin=subprocess.DEVNULL, cwd=self.home)

    def test_dry_run_headless_missing_optional_components_writes_nothing(self):
        p = self.run_install("--auto", "--dry-run")
        out = p.stdout + p.stderr
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("tailscale", out)
        self.assertIn("mosh", out)
        self.assertIn("NOT FOUND", out)
        self.assertIn("no service manager", out)
        self.assertIn("[dry-run]", out)
        self.assertEqual(self.logs(self.forbidden_log), [])
        self.assertEqual(self.logs(self.sysctl_log), [])
        found = []
        for root, dirs, files in os.walk(self.home):
            found.extend(dirs)
            found.extend(files)
        self.assertEqual(found, [], "dry-run wrote into the throwaway HOME")

    def test_upgrade_absent_user_systemd_reports_and_never_activates(self):
        extra = self.write_stubs()
        # herdr + systemctl stubs already created; avoid recreating them
        env = self.headless_env(**extra)
        p = subprocess.run(
            ["/bin/sh", INSTALL, "--upgrade"], env=env,
            capture_output=True, text=True, timeout=240,
            stdin=subprocess.DEVNULL, cwd=self.home)
        out = p.stdout + p.stderr
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("scheduler: no live systemd user manager (offline)", out)
        self.assertIn("guardian: no live systemd user manager (offline)", out)
        self.assertIn("remote-agents schedule tick", out)
        self.assertIn("remote-agents health tick", out)
        calls = self.logs(self.sysctl_log)
        self.assertTrue(calls, "expected the is-system-running probe")
        for call in calls:
            self.assertIn("is-system-running", call, calls)
        for verb in ("daemon-reload", "enable", "start", "restart", "stop"):
            self.assertFalse(any(call.split()[:2] == ["--user", verb]
                                 for call in calls), (verb, calls))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".ssh")))
        self.assertEqual(self.logs(self.forbidden_log), [])
        self.assertTrue(os.path.isfile(os.path.join(
            self.home, ".config", "systemd", "user", th.SCHEDULE_TIMER)))
        self.assertTrue(os.path.isfile(os.path.join(
            self.home, ".config", "systemd", "user", th.GUARDIAN_TIMER)))

    def test_upgrade_summary_names_missing_service_manager(self):
        self.assertEqual(
            tu.watcher_row(None, "no service manager: neither launchctl nor "
                                 "a running `systemctl --user` session."),
            "NO SERVICE MANAGER")
        self.assertEqual(tu.watcher_row("restarted", "running"), "restarted")
        self.assertEqual(tu.watcher_row(None, "running"), "running")
        self.assertEqual(tu.watcher_row(None, "stopped"), "NOT RUNNING")


if __name__ == "__main__":
    unittest.main()
