"""Interactive selector input, selection, and workspace creation behavior."""
import contextlib
import importlib.util
import io
import os
import pty
import shutil
import signal
import subprocess
import sys
import termios
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(REPO, "bin", "remote-agents")


def load_cli():
    loader = SourceFileLoader("remote_agents_interaction", CLI)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


ra = load_cli()


def tty_settings(fd):
    """termios attributes minus PENDIN: macOS's kernel sets that status bit
    itself when canonical mode returns with input pending; it is not a
    setting anyone chose, so restore checks ignore it."""
    attrs = termios.tcgetattr(fd)
    attrs[3] &= ~getattr(termios, "PENDIN", 0)
    return attrs


class KeyReader(unittest.TestCase):
    def setUp(self):
        self.master, self.slave = pty.openpty()
        # A real terminal always reads what the tty echoes. Without a
        # reader, restoring with TCSADRAIN waits forever on macOS for that
        # echo to drain (Linux returns at once for ptys).
        # A separate process, not a thread: on Python 3.9 the blocked
        # tcsetattr holds the GIL, so a reader thread could never run.
        self._drain = subprocess.Popen(["cat"], stdin=self.master,
                                       stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)

    def tearDown(self):
        self._drain.kill()
        self._drain.wait(5)
        os.close(self.master)
        os.close(self.slave)

    def read(self, data):
        with ra.raw_terminal(self.slave):
            os.write(self.master, data)
            return ra.read_key(self.slave)

    def test_csi_ss3_and_modified_arrow_sequences(self):
        self.assertEqual(self.read(bytes([27]) + b"[A"), "up")
        self.assertEqual(self.read(bytes([27]) + b"OB"), "down")
        self.assertEqual(self.read(bytes([27]) + b"[1;5A"), "up")
        self.assertEqual(self.read(bytes([27]) + b"[1;2B"), "down")

    def test_bare_escape_is_bounded_and_not_an_eof(self):
        self.assertEqual(self.read(bytes([27])), "escape")

    def test_terminal_modes_restore_after_success_and_exception(self):
        original = tty_settings(self.slave)
        with ra.raw_terminal(self.slave):
            self.assertNotEqual(tty_settings(self.slave), original)
        self.assertEqual(tty_settings(self.slave), original)

        with self.assertRaisesRegex(RuntimeError, "boom"):
            with ra.raw_terminal(self.slave):
                raise RuntimeError("boom")
        self.assertEqual(tty_settings(self.slave), original)

    def test_numeric_input_supports_multi_digit_and_backspace_and_restores_tty(self):
        original = tty_settings(self.slave)
        output = io.StringIO()
        with mock.patch.object(ra.sys, "stdout", output):
            os.write(self.master, b"123" + bytes([127]) + b"4" + bytes([13]))
            self.assertEqual(ra.read_menu_action(True, self.slave), ("line", "124"))
        self.assertEqual(tty_settings(self.slave), original)

    def test_enter_and_footer_keys_are_distinct_actions(self):
        with mock.patch.object(ra.sys, "stdout", io.StringIO()):
            with ra.raw_terminal(self.slave):
                os.write(self.master, bytes([13]))
                self.assertEqual(ra._read_tty_action(self.slave), ("enter", ""))
                for key in (b"n", b"N", b"i", b"I", b"?", b"r", b"R", b"q", b"Q"):
                    with self.subTest(key=key):
                        os.write(self.master, key)
                        self.assertEqual(ra._read_tty_action(self.slave),
                                         ("line", key.decode()))

    def test_footer_key_dispatches_after_buffered_digits_without_enter(self):
        with mock.patch.object(ra.sys, "stdout", io.StringIO()):
            with ra.raw_terminal(self.slave):
                for key in (b"n", b"N", b"i", b"I", b"?", b"r", b"R", b"q", b"Q"):
                    with self.subTest(key=key):
                        os.write(self.master, b"123" + key)
                        self.assertEqual(ra._read_tty_action(self.slave),
                                         ("line", key.decode()))

    def test_prompt_fits_narrow_screen_without_an_extra_blank_row(self):
        output = io.StringIO()
        with mock.patch.object(ra.sys, "stdout", output):
            os.write(self.master, b"q")
            self.assertEqual(ra.read_menu_action(True, self.slave), ("line", "q"))
        plain = ra.re.sub(r"\x1b\[[0-9;]*m", "", output.getvalue())
        self.assertNotIn("\n", plain)
        self.assertLessEqual(len(plain), 34)
        self.assertIn("number + Enter", plain)

    def test_wait_for_key_accepts_any_tty_key_without_enter(self):
        stdin = mock.Mock()
        stdin.isatty.return_value = True
        stdin.fileno.return_value = self.slave
        with mock.patch.object(ra.sys, "stdin", stdin):
            with ra.raw_terminal(self.slave):
                os.write(self.master, b"x")
                ra.wait_for_key()

    def test_non_tty_keeps_line_input(self):
        with mock.patch("builtins.input", return_value="12") as read_line:
            self.assertEqual(ra.read_menu_action(False), ("line", "12"))
        read_line.assert_called_once_with("> ")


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


class _HerdrConfigFixture(unittest.TestCase):
    """The help overlay advertises this host's REAL Herdr chords — read
    from config.toml. Tests must pin a SYNTHETIC config (HERDR_CONFIG_PATH)
    instead of depending on the operator's live ~/.config/herdr — the
    same fixture test_help_reads_the_real_herdr_config uses."""

    def setUp(self):
        super().setUp()
        d = tempfile.mkdtemp(prefix="tendril-help-config ")
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "config.toml")
        with open(path, "w", encoding="utf-8") as f:
            f.write(HELP_CONFIG_FIXTURE)
        env = mock.patch.dict(os.environ, {"HERDR_CONFIG_PATH": path})
        env.start()
        self.addCleanup(env.stop)


class Panels(_HerdrConfigFixture):
    def test_help_lists_selector_keys_default_bridge_and_opt_out(self):
        output = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(output))
            stack.enter_context(mock.patch.object(ra, "wait_for_key"))
            ra.help_screen()
        text = output.getvalue()
        for expected in ("new shell in cwd", "host/workspace info", "quit selector",
                         "detach (host bridge)", "Ctrl+Home bridge: default on.",
                         "TENDRIL_DETACH_BRIDGE=0", "false/no/off/empty"):
            self.assertIn(expected, text)
        self.assertIn("Alt+↓", text)
        # Alt+Up is a real binding in this host's Herdr config (previous
        # workspace) — verified operational, no longer desktop-only.
        self.assertIn("Alt+↑", text)

    def test_help_pages_fit_phone_screen_including_any_key_prompt(self):
        for height in (22, 31):
            with self.subTest(height=height):
                output = io.StringIO()
                with contextlib.ExitStack() as stack:
                    stack.enter_context(contextlib.redirect_stdout(output))
                    stack.enter_context(mock.patch.object(
                        ra.shutil, "get_terminal_size",
                        return_value=os.terminal_size((34, height))))
                    wait = stack.enter_context(mock.patch.object(ra, "wait_for_key"))
                    ra.help_screen()
                pages = output.getvalue().split("\033[H\033[2J")[1:]
                self.assertGreater(len(pages), 1)
                self.assertEqual(wait.call_count, len(pages))
                for page in pages:
                    plain = ra.re.sub(r"\x1b\[[0-9;]*m", "", page)
                    self.assertLessEqual(len(plain.splitlines()), height)
                    for line in plain.splitlines():
                        self.assertLessEqual(len(line), 34)
                self.assertIn("press any key for more", pages[0])
                self.assertIn("press any key to return", pages[-1])
                self.assertIn("TENDRIL_DETACH_BRIDGE=0", output.getvalue())

    def test_info_returns_via_any_key_wait(self):
        """Both host-fact paths, on any OS: /proc (Linux) and sysctl/vm_stat
        (macOS). Only the listed commands may run."""
        darwin_answers = {
            ("sysctl", "-n", "kern.boottime"): "{ sec = 1700000000, usec = 0 } Tue Nov 14\n",
            ("sysctl", "-n", "hw.memsize"): "17179869184\n",
            ("vm_stat",): "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
                          "Pages free: 21894.\nPages inactive: 201301.\n"
                          "Pages speculative: 51234.\n",
            ("pmset", "-g", "batt"): "Now drawing from 'AC Power'\n",
        }

        def fake_run(args, timeout=6):
            command = args[0]
            if command == "tailscale" or command.endswith("/Tailscale"):
                return 1, "", ""
            if command == "uptime":
                return 0, "up 1 hour\n", ""
            if command == "df":
                return 0, "Filesystem Size Used Avail Use% Mounted on\n/dev/root 100G 20G 80G 20% /\n", ""
            if command in ("systemctl", "launchctl"):
                return 1, "", ""
            if tuple(args) in darwin_answers:
                return 0, darwin_answers[tuple(args)], ""
            self.fail(f"unexpected command: {args}")

        def fake_open(path, *args, **kwargs):
            if path == "/proc/loadavg":
                return io.StringIO("0.1 0.2 0.3 4/100 1\n")
            if path == "/proc/uptime":
                return io.StringIO("3600.5 100.0\n")
            if path == "/proc/meminfo":
                return io.StringIO("MemAvailable: 1024 kB\nMemTotal: 4096 kB\n")
            raise OSError(path)

        real_exists = os.path.exists
        for procfs in (True, False):
            with self.subTest(procfs=procfs), contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(
                    ra.tendril_host.os.path, "exists",
                    lambda p, real=real_exists, on=procfs:
                        on if p.startswith("/proc/") else real(p)))
                wait = stack.enter_context(mock.patch.object(ra, "wait_for_key"))
                stack.enter_context(mock.patch.object(ra, "run", side_effect=fake_run))
                stack.enter_context(mock.patch.object(ra, "collect", return_value=[]))
                stack.enter_context(mock.patch("builtins.open", side_effect=fake_open))
                stack.enter_context(mock.patch("builtins.input", side_effect=AssertionError("line input used")))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    ra.info()
                wait.assert_called_once_with()
                self.assertIn("free", out.getvalue())       # memory line rendered


class Selection(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"id": "w1", "focused": False},
            {"id": "w2", "focused": True},
            {"id": "w3", "focused": False},
        ]

    def test_initial_selection_prefers_focused_workspace(self):
        self.assertEqual(ra.selection_index(self.rows), 1)

    def test_refresh_preserves_selected_id_then_falls_back_sensibly(self):
        reordered = [self.rows[2], self.rows[0], self.rows[1]]
        self.assertEqual(ra.selection_index(reordered, "w3", 0), 0)
        removed = [{"id": "w1", "focused": False},
                   {"id": "w2", "focused": True}]
        self.assertEqual(ra.selection_index(removed, "gone", 1), 1)
        self.assertEqual(ra.selection_index([self.rows[0]], "gone", 2), 0)

    def test_navigation_clamps_and_empty_lists_are_safe(self):
        self.assertEqual(ra.move_selection(self.rows, 0, -1), 0)
        self.assertEqual(ra.move_selection(self.rows, 2, 1), 2)
        self.assertIsNone(ra.selection_index([]))
        self.assertIsNone(ra.move_selection([], None, 1))

    def test_number_selection_is_multi_digit_and_bounds_checked(self):
        self.assertEqual(ra.workspace_number("12", 12), 11)
        self.assertIsNone(ra.workspace_number("0", 12))
        self.assertIsNone(ra.workspace_number("13", 12))
        self.assertIsNone(ra.workspace_number("9" * 5000, 12))

    def test_selected_row_has_a_plain_visible_marker(self):
        menu_rows = [dict(row, label=f"workspace-{i}", agents=[], path="", rank=3)
                     for i, row in enumerate(self.rows)]
        buf = io.StringIO()
        with mock.patch.object(ra, "tailscale_parts", return_value=("DOWN", "")):
            with contextlib.redirect_stdout(buf):
                ra.render(menu_rows, selected=1)
        self.assertIn("> 2", buf.getvalue())

    def test_enter_attaches_the_selected_row_after_navigation(self):
        menu_rows = [dict(row, label=f"workspace-{i}", agents=[], path="", rank=3)
                     for i, row in enumerate(self.rows)]
        attached = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(ra, "render"))
            stack.enter_context(mock.patch.object(ra, "read_menu_action", side_effect=[
                ("navigate", "down"), ("enter", ""), ("line", "q")]))
            stack.enter_context(mock.patch.object(
                ra, "attach", side_effect=lambda row: attached.append(row["id"])))
            stack.enter_context(mock.patch.object(ra, "collect", return_value=menu_rows))
            self.assertEqual(ra.menu_loop(menu_rows, tty_mode=True, fd=0), 0)
        self.assertEqual(attached, ["w3"])

    def test_enter_and_numeric_selection_are_safe_for_empty_lists(self):
        notes = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                ra, "render", side_effect=lambda rows, note, selected: notes.append(note)))
            stack.enter_context(mock.patch.object(ra, "read_menu_action", side_effect=[
                ("enter", ""), ("line", "12"), ("line", "q")]))
            attach = stack.enter_context(mock.patch.object(ra, "attach"))
            stack.enter_context(mock.patch.object(ra, "collect", return_value=[]))
            self.assertEqual(ra.menu_loop([], tty_mode=False), 0)
        attach.assert_not_called()
        self.assertEqual(notes, ["", "no workspaces to attach", "no workspaces to attach"])


class CollectCwd(unittest.TestCase):
    def test_active_focused_pane_cwd_wins_over_inactive_tab_and_first_agent(self):
        snap = {
            "workspaces": [{"workspace_id": "w1", "label": "project",
                            "number": 1, "focused": True, "active_tab_id": "active"}],
            "agents": [
                {"workspace_id": "w1", "cwd": "/agent/first"},
                {"workspace_id": "w1", "cwd": "/agent/second"},
            ],
            "panes": [
                {"pane_id": "inactive", "tab_id": "inactive", "focused": True,
                 "foreground_cwd": "/tab/inactive", "cwd": "/tab/inactive"},
                {"pane_id": "active-other", "tab_id": "active", "focused": False,
                 "foreground_cwd": "/pane/other", "cwd": "/pane/other"},
                {"pane_id": "active-focused", "tab_id": "active", "focused": True,
                 "foreground_cwd": "/pane/focused/foreground", "cwd": "/pane/focused"},
            ],
        }
        with mock.patch.object(ra, "snapshot", return_value=snap):
            rows = ra.collect()
        self.assertEqual(rows[0]["path"], "/pane/focused/foreground")

    def test_collect_falls_back_to_active_pane_cwd_then_agent_cwd(self):
        base = {"workspaces": [{"workspace_id": "w1", "active_tab_id": "active"}],
                "agents": [{"workspace_id": "w1", "cwd": "/agent/cwd"}],
                "panes": [{"pane_id": "p1", "tab_id": "active", "focused": True,
                           "cwd": "/pane/cwd"}]}
        with mock.patch.object(ra, "snapshot", return_value=base):
            self.assertEqual(ra.collect()[0]["path"], "/pane/cwd")

        base["panes"] = [{"pane_id": "p1", "tab_id": "active", "focused": True}]
        base["agents"] = [
            {"workspace_id": "w1", "foreground_cwd": "/agent/foreground", "cwd": "/agent/cwd"},
            {"workspace_id": "w1", "cwd": "/agent/second"},
        ]
        with mock.patch.object(ra, "snapshot", return_value=base):
            self.assertEqual(ra.collect()[0]["path"], "/agent/foreground")


class WorkspaceCreation(unittest.TestCase):
    def test_new_workspace_without_usable_workspace_cwd_falls_back_to_process_cwd(self):
        created = {"result": {"workspace": {"workspace_id": "w-new"}}}
        with tempfile_directory() as cwd:
            with contextlib.ExitStack() as stack:
                create = stack.enter_context(mock.patch.object(
                    ra, "ws_create", return_value=(created, None)))
                stack.enter_context(mock.patch.object(ra, "collect", return_value=[]))
                stack.enter_context(mock.patch.object(ra.os, "getcwd", return_value=cwd))
                result = ra.new_workspace([], None)

        self.assertEqual(result, "w-new")
        create.assert_called_once_with(cwd)

    def test_new_workspace_uses_home_when_deleted_cwd_and_getcwd_fails(self):
        created = {"result": {"workspace": {"workspace_id": "w-home"}}}
        rows = [{"id": "stale", "focused": True, "path": "/deleted/workspace"}]
        home = "/test/home"
        with contextlib.ExitStack() as stack:
            create = stack.enter_context(mock.patch.object(
                ra, "ws_create", return_value=(created, None)))
            stack.enter_context(mock.patch.object(ra, "collect", return_value=[]))
            stack.enter_context(mock.patch.object(
                ra.os, "getcwd", side_effect=OSError("deleted current directory")))
            stack.enter_context(mock.patch.object(ra.os.path, "expanduser", return_value=home))
            result = ra.new_workspace(rows, 0)

        self.assertEqual(result, "w-home")
        create.assert_called_once_with(home)

    def test_new_workspace_create_failure_does_not_attach(self):
        with tempfile_directory() as cwd:
            rows = [{"id": "w0", "focused": True, "path": cwd}]
            with contextlib.ExitStack() as stack:
                create = stack.enter_context(mock.patch.object(
                    ra, "ws_create", return_value=(None, "permission denied")))
                collect = stack.enter_context(mock.patch.object(ra, "collect"))
                attach = stack.enter_context(mock.patch.object(ra, "attach"))
                output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                result = ra.new_workspace(rows, 0)

        self.assertIsNone(result)
        create.assert_called_once_with(cwd)
        collect.assert_not_called()
        attach.assert_not_called()

    def test_project_launcher_uses_workspace_id_for_agent_name(self):
        with tempfile_directory() as root:
            project = os.path.join(root, "Project")
            os.mkdir(project)
            created = {"result": {
                "workspace": {"workspace_id": "w-project", "label": "Project"},
                "root_pane": {"pane_id": "p-project"},
            }}
            started = []
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(ra, "PROJECT_ROOTS", [root]))
                stack.enter_context(mock.patch.object(ra, "collect", side_effect=[[], []]))
                stack.enter_context(mock.patch.object(ra, "ask_agent", return_value="claude"))
                stack.enter_context(mock.patch.object(ra, "confirm", return_value=True))
                stack.enter_context(mock.patch.object(
                    ra, "ws_create", return_value=(created, None)))
                stack.enter_context(mock.patch.object(
                    ra, "start_agent", side_effect=lambda *args:
                    started.append(args) or (True, "")))
                stack.enter_context(mock.patch("builtins.input", return_value="1"))
                self.assertEqual(ra.project_launcher(), "w-project")
            self.assertEqual(started, [(
                ra.agent_name_for_workspace("Project", project, "w-project"),
                "claude", "p-project")])

    def test_ws_create_omits_optional_label_but_preserves_explicit_callsite_labels(self):
        with mock.patch.object(ra, "run", return_value=(0, "{}", "")) as run:
            ra.ws_create("/tmp/project", None, focus=False)
            self.assertEqual(run.call_args.args[0], [ra.HERDR, "workspace", "create",
                                                    "--cwd", "/tmp/project", "--no-focus"])
            ra.ws_create("/tmp/project", "shell-123", focus=True)
            self.assertEqual(run.call_args.args[0], [ra.HERDR, "workspace", "create",
                                                    "--cwd", "/tmp/project", "--label",
                                                    "shell-123", "--focus"])

    def test_agent_name_is_slugged_to_herdr_name_constraints(self):
        for label in ("Workspace with spaces", "42 project", "東京", "x" * 80):
            name = ra.agent_name_for_workspace(label, "/tmp/fallback")
            self.assertRegex(name, r"^[a-z][a-z0-9_-]{0,31}$")

    def test_agent_names_for_different_workspaces_are_unique_and_valid(self):
        first = ra.agent_name_for_workspace("shared label", "/one/project", "w1")
        second = ra.agent_name_for_workspace("shared-label", "/two/project", "w2")
        self.assertNotEqual(first, second)
        for name in (first, second):
            self.assertRegex(name, r"^[a-z][a-z0-9_-]{0,31}$")


class DirectoryInheritance(unittest.TestCase):
    """Workspace cwd selection and the retained quick-shell helper behavior."""

    def test_current_ws_dir_prefers_selected_then_focused(self):
        with tempfile_directory() as sel_dir, tempfile_directory() as foc_dir:
            rows = [{"id": "w1", "focused": True, "path": foc_dir},
                    {"id": "w2", "focused": False, "path": sel_dir}]
            self.assertEqual(ra.current_ws_dir(rows, 1), sel_dir)
            self.assertEqual(ra.current_ws_dir(rows, None), foc_dir)
            self.assertIsNone(ra.current_ws_dir(
                [{"id": "w", "focused": False, "path": "/definitely/not/here"}], 0))
            self.assertIsNone(ra.current_ws_dir([], None))

    def test_n_dispatch_creates_and_attaches_native_shell_without_prompting(self):
        created = {"result": {"workspace": {"workspace_id": "w-shell"}}}
        with tempfile_directory() as cwd:
            rows = [{"id": "w0", "focused": True, "path": cwd}]
            shell_row = {"id": "w-shell", "label": os.path.basename(cwd),
                         "focused": False, "path": cwd}
            refreshed_rows = rows + [shell_row]
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(ra, "render"))
                stack.enter_context(mock.patch.object(
                    ra, "read_menu_action",
                    side_effect=[("line", "N"), ("line", "q")]))
                create = stack.enter_context(mock.patch.object(
                    ra, "ws_create", return_value=(created, None)))
                stack.enter_context(mock.patch.object(
                    ra, "collect", side_effect=[refreshed_rows, refreshed_rows]))
                attach = stack.enter_context(mock.patch.object(ra, "attach"))
                for name in ("ask_dir", "ask_agent", "confirm", "start_agent"):
                    stack.enter_context(mock.patch.object(
                        ra, name, side_effect=AssertionError(f"{name} must not be called")))
                stack.enter_context(mock.patch(
                    "builtins.input", side_effect=AssertionError("input must not be called")))
                self.assertEqual(ra.menu_loop(rows, tty_mode=True, fd=0), 0)

        create.assert_called_once_with(cwd)
        attach.assert_called_once_with(shell_row)

    def test_quick_shell_inherits_selected_cwd_else_home(self):
        created = {"result": {"workspace": {"workspace_id": "s1"}}}
        with tempfile_directory() as cwd:
            rows = [{"id": "w0", "focused": True, "path": cwd}]
            creates = []
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(
                    ra, "ws_create", side_effect=lambda path, label=None:
                    creates.append((path, label)) or (created, None)))
                stack.enter_context(mock.patch.object(ra, "collect", return_value=rows))
                stack.enter_context(mock.patch.object(ra, "attach"))
                ra.quick_shell(rows, 0)
                ra.quick_shell([], None)
        self.assertEqual(creates[0][0], cwd)
        self.assertEqual(creates[1][0], os.path.expanduser("~"))
        for path, label in creates:
            self.assertRegex(label, r"^shell-\d{6}$")

    def test_menu_passes_selection_into_n_flow_only(self):
        rows = [{"id": "w1", "focused": True}, {"id": "w2", "focused": False}]
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(ra, "render"))
            stack.enter_context(mock.patch.object(
                ra, "read_menu_action",
                side_effect=[("navigate", "down"), ("line", "n"), ("line", "q")]))
            new_workspace = stack.enter_context(mock.patch.object(ra, "new_workspace"))
            quick_shell = stack.enter_context(mock.patch.object(ra, "quick_shell"))
            stack.enter_context(mock.patch.object(ra, "collect", return_value=rows))
            ra.menu_loop(rows, tty_mode=True, fd=0)
        new_workspace.assert_called_once_with(rows, 1)
        quick_shell.assert_not_called()

    def test_removed_p_s_l_t_keys_do_not_dispatch_menu_actions(self):
        rows = [{"id": "w1", "focused": True}]
        tmpdir = tempfile.mkdtemp(prefix="tendril selector keys ")
        self.addCleanup(shutil.rmtree, tmpdir, True)
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(ra, "render"))
            stack.enter_context(mock.patch.object(
                ra, "read_menu_action",
                side_effect=[("line", key) for key in ("P", "p", "S", "s", "L", "l", "T", "t")]
                + [("line", "q")]))
            project = stack.enter_context(mock.patch.object(ra, "project_launcher"))
            shell = stack.enter_context(mock.patch.object(ra, "quick_shell"))
            last = stack.enter_context(mock.patch.object(ra, "load_last"))
            run = stack.enter_context(mock.patch.object(ra, "run"))
            stack.enter_context(mock.patch.object(ra, "collect", return_value=rows))
            # The L/l presses leave the phone-consumed link-open flag — land
            # it in a throwaway HOME, never in the operator's real state.
            stack.enter_context(mock.patch.dict(os.environ, {"HOME": tmpdir}))
            os.environ.pop("SSH_CONNECTION", None)
            ra.menu_loop(rows, tty_mode=False)
        project.assert_not_called()
        shell.assert_not_called()
        last.assert_not_called()
        run.assert_not_called()


class CtrlHomeBridge(unittest.TestCase):
    """CTRL+HOME -> ESC[1;5H -> rewritten to ESC d (Herdr's Alt+D detach).
    Verified Termux encoding: termux-app KeyHandler.getCode,
    KEYCODE_MOVE_HOME + transformForModifiers(KEYMOD_CTRL) -> 1;5H.
    Everything else must pass through byte-for-byte."""

    def test_ctrl_home_becomes_detach(self):
        tail, out = ra._detach_translate(b"\x1b[1;5H")
        self.assertEqual(out, b"\x1bd")
        self.assertEqual(tail, b"")

    def test_plain_home_passes_through(self):
        for home in (b"\x1b[H", b"\x1bOH"):     # normal + cursor-app mode
            tail, out = ra._detach_translate(home)
            self.assertEqual(out, home)          # byte-identical
            self.assertEqual(tail, b"")

    def test_shift_tab_passes_through(self):
        """Shift+Tab is ESC [ Z - Termux sends it for SHIFT+TAB
        (KeyHandler KEYCODE_TAB + KEYMOD_SHIFT) and pi binds it to the
        reasoning-effort toggle (app.thinking.cycle). It must reach the
        session byte-for-byte and stay distinguishable from plain TAB."""
        tail, out = ra._detach_translate(b"\x1b[Z")
        self.assertEqual(out, b"\x1b[Z")
        self.assertEqual(tail, b"")

    def test_shift_tab_stays_distinct_from_plain_tab(self):
        tail, out = ra._detach_translate(b"\x1b[Z\t")
        self.assertEqual(out, b"\x1b[Z\t")       # both arrive, order kept
        self.assertEqual(tail, b"")

    def test_shift_tab_split_across_reads_reassembles(self):
        # ESC alone is an ambiguous prefix (Ctrl+Home could still follow);
        # the bridge may hold it, but the reassembled stream is intact
        tail, out = ra._detach_translate(b"\x1b")
        self.assertEqual(out, b"")
        tail, out = ra._detach_translate(tail + b"[")
        self.assertEqual(out, b"")
        self.assertEqual(tail, b"\x1b[")
        tail, out = ra._detach_translate(tail + b"Z")
        self.assertEqual(out, b"\x1b[Z")
        self.assertEqual(tail, b"")

    def test_shift_tab_and_ctrl_home_interleave_correctly(self):
        tail, out = ra._detach_translate(b"\x1b[Z\x1b[1;5H\t\x1b[Z")
        self.assertEqual(out, b"\x1b[Z\x1bd\t\x1b[Z")   # only Ctrl+Home rewrites
        self.assertEqual(tail, b"")

    def test_ctrl_end_and_other_sequences_pass_through(self):
        for seq in (b"\x1b[1;5F", b"\x1b[1;5D", b"\x1b[5~", b"\x1b[A"):
            tail, out = ra._detach_translate(seq)
            self.assertEqual(out, seq)
            self.assertEqual(tail, b"")

    def test_ctrl_close_bracket_and_alt_d_pass_through(self):
        for seq in (b"\x1d", b"\x1bd", b"\x1b[27;5u"):
            tail, out = ra._detach_translate(seq)
            self.assertEqual(out, seq)
            self.assertEqual(tail, b"")

    def test_split_across_reads_still_translates(self):
        tail, out = ra._detach_translate(b"ls\r\x1b[1;")
        self.assertEqual(out, b"ls\r")
        tail, out = ra._detach_translate(tail + b"5H pwd\r")
        self.assertEqual(out, b"\x1bd pwd\r")
        self.assertEqual(tail, b"")

    def test_ambiguous_tail_is_forwarded_when_cancelled(self):
        tail, out = ra._detach_translate(b"\x1b[1;")
        self.assertEqual(out, b"")
        self.assertEqual(tail, b"\x1b[1;")
        tail, out = ra._detach_translate(tail + b"A")   # not ctrl+home
        self.assertEqual(out, b"\x1b[1;A")
        self.assertEqual(tail, b"")

    def test_multiple_sequences_in_one_stream(self):
        tail, out = ra._detach_translate(b"a\x1b[1;5Hb\x1b[1;5Hc")
        self.assertEqual(out, b"a\x1bdb\x1bdc")
        self.assertEqual(tail, b"")

    # ---- real-PTY harness: driver runs _attach_session with our pty slave

    def _bridge_session(self, stub_body, through_attach=False):
        """Start a driver with stdin/stdout on a fresh pty, on a machine whose
        Herdr TENDRIL configured. through_attach: a clean host instead, whose
        Herdr nobody configured, through attach()'s real gate with focus/cache
        side effects stubbed. Returns (process, master, slave, original
        termios, tmpdir)."""
        tmp = tempfile.mkdtemp(prefix="tendril-bridge-")
        if not through_attach:
            os.makedirs(os.path.join(tmp, ".config", "herdr"))
            with open(os.path.join(tmp, ".config", "herdr",
                                   "config.toml"), "w") as f:
                f.write('[keys]\ndetach = ["prefix+d", "alt+d"]\n')
        stub = os.path.join(tmp, "stub-herdr")
        with open(stub, "w") as f:
            f.write(stub_body)
        os.chmod(stub, 0o755)
        driver_path = os.path.join(tmp, "driver.py")
        with open(driver_path, "w") as f:
            f.write(
                "from importlib.machinery import SourceFileLoader\n"
                "import importlib.util\n"
                "mod = importlib.util.module_from_spec(\n"
                "    importlib.util.spec_from_loader(\n"
                "        'ra', SourceFileLoader('ra', %r)))\n" % CLI +
                "SourceFileLoader('ra', %r).exec_module(mod)\n" % CLI +
                "mod.HERDR = %r\n" % stub +
                ("mod.run = lambda *a, **kw: (0, '', '')\n"
                 "mod.save_last = lambda row: None\n"
                 "mod.attach({'id': 'w-test', 'label': 'test'})\n"
                 if through_attach else "mod._attach_session()\n"))
        master, slave = pty.openpty()
        orig = tty_settings(slave)   # before the driver can go raw
        env = dict(os.environ, HOME=tmp)
        for key in ("TERMUX_VERSION", "TENDRIL_DETACH_BRIDGE", "HERDR_ENV",
                    "XDG_CONFIG_HOME", "HERDR_CONFIG_PATH"):
            env.pop(key, None)
        proc = subprocess.Popen(
            [sys.executable, driver_path], stdin=slave, stdout=slave,
            stderr=slave, close_fds=True, env=env)
        return proc, master, slave, orig, tmp

    def _read_until(self, master, predicate, timeout=8.0):
        import select as sel
        out = b""
        deadline = time.time() + timeout
        while time.time() < deadline:
            r, _, _ = sel.select([master], [], [], 0.3)
            if not r:
                if predicate(out):
                    break
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
            if predicate(out):
                break
        return out

    ECHO_STUB = (
        "#!/usr/bin/env python3\n"
        "import os, sys, termios, tty\n"
        "old = termios.tcgetattr(0)\n"
        "tty.setraw(0)\n"
        "buf = b''\n"
        "try:\n"
        "    while True:\n"
        "        d = os.read(0, 1024)\n"
        "        if not d:\n"
        "            break\n"
        "        buf += d\n"
        "        sys.stdout.write(d.hex())\n"
        "        sys.stdout.flush()\n"
        "        if b'\\x1bd' in buf:\n"   # detach key reached the session: exit
        "            break\n"
        "finally:\n"
        "    termios.tcsetattr(0, termios.TCSADRAIN, old)\n")

    def test_pty_roundtrip_home_kept_ctrl_home_detaches_and_tty_restored(self):
        """HOME alone reaches the session unchanged; Ctrl+Home reaches it as
        the ESC d detach; the session exits, the user tty is restored and the
        bridge exits 0."""
        proc, master, slave, orig, tmp = self._bridge_session(self.ECHO_STUB)
        self.addCleanup(self._cleanup, proc, master, slave, tmp)
        time.sleep(0.8)                      # let the bridge go raw
        os.write(master, b"\x1b[H")          # HOME alone
        time.sleep(0.3)
        os.write(master, b"\x1b[1;5H")       # CTRL+HOME -> ESC d
        out = self._read_until(master, lambda b: b"1b5b481b64" in b)
        self.assertIn(b"1b5b48", out)        # HOME forwarded verbatim
        self.assertIn(b"1b5b481b64", out)    # ...then ESC d (the detach)
        self.assertEqual(proc.wait(10), 0)   # session exit reaped cleanly
        self.assertEqual(tty_settings(slave), orig)

    def test_pty_roundtrip_shift_tab_reaches_session_verbatim(self):
        """The phone-side regression this release fixes: Shift+Tab (ESC [ Z,
        pi's reasoning-effort toggle) rides the live bridge byte-for-byte
        and stays distinguishable from plain TAB."""
        stub = self.ECHO_STUB.replace("buf = b''\n",
                                      "print('BRIDGE_READY', flush=True)\nbuf = b''\n")
        proc, master, slave, orig, tmp = self._bridge_session(stub)
        self.addCleanup(self._cleanup, proc, master, slave, tmp)
        self._read_until(master, lambda data: b"BRIDGE_READY" in data)
        os.write(master, b"\x1b[Z\t")        # Shift+Tab, then plain Tab
        out = self._read_until(master, lambda b: b"1b5b5a09" in b)
        self.assertIn(b"1b5b5a09", out)      # ESC [ Z TAB: order and bytes kept
        self.assertIsNone(proc.poll())       # session still alive, bridge intact
        # a Ctrl+Home still detaches through the same bridge
        os.write(master, b"\x1b[1;5H")
        out = self._read_until(master, lambda b: b"1b64" in b)
        self.assertIn(b"1b64", out)
        self.assertEqual(proc.wait(10), 0)

    def test_clean_host_attach_uses_real_bridge_and_translates_ctrl_home(self):
        # repointed: it expected Alt+D (1b64), which a Herdr nobody configured
        # hands to the agent; its own detach is prefix q, Ctrl+B q
        stub = self.ECHO_STUB.replace("b'\\x1bd' in buf", "b'\\x02q' in buf")
        stub = stub.replace("buf = b''\n",
                                      "print('BRIDGE_READY', flush=True)\nbuf = b''\n")
        proc, master, slave, orig, tmp = self._bridge_session(stub, through_attach=True)
        self.addCleanup(self._cleanup, proc, master, slave, tmp)
        ready = self._read_until(master, lambda data: b"BRIDGE_READY" in data)
        self.assertIn(b"BRIDGE_READY", ready)
        self.assertIn(b"Ctrl+Home", ready)
        os.write(master, b"\x1b[1;5H")
        out = self._read_until(master, lambda data: b"0271" in data)
        self.assertIn(b"0271", out)
        self.assertEqual(proc.wait(10), 0)
        self.assertEqual(tty_settings(slave), orig)

    def test_held_partial_sequence_flushes_when_input_goes_idle(self):
        """A cancelled combo must not hold bytes until the next keystroke:
        after the select timeout the held prefix is forwarded as-is."""
        proc, master, slave, orig, tmp = self._bridge_session(self.ECHO_STUB)
        self.addCleanup(self._cleanup, proc, master, slave, tmp)
        time.sleep(0.8)
        os.write(master, b"\x1b[1;")         # partial: could still complete
        seen = self._read_until(master, lambda b: b"1b5b313b" in b, timeout=4.0)
        self.assertIn(b"1b5b313b", seen)     # forwarded by the idle flush
        os.write(master, b"A")
        out = self._read_until(master, lambda b: b"41" in b, timeout=4.0)
        self.assertIn(b"41", out)
        os.close(master)                     # hangup: bridge must not hang
        self.assertIsNotNone(proc.wait(10))

    def test_master_close_exits_promptly(self):
        proc, master, slave, orig, tmp = self._bridge_session(self.ECHO_STUB)
        self.addCleanup(self._cleanup, proc, master, slave, tmp)
        time.sleep(0.8)
        os.close(master)                     # hangup: bridge must restore + exit
        self.assertIsNotNone(proc.wait(10))

    def test_resize_propagates_to_the_session(self):
        import fcntl
        import struct
        stub = (
            "#!/usr/bin/env python3\n"
            "import fcntl, os, signal, struct, sys, termios, tty\n"
            "def report(*_):\n"
            "    s = fcntl.ioctl(0, termios.TIOCGWINSZ, b'\\0'*8)\n"
            "    rows, cols = struct.unpack('HH', s[:4])\n"
            "    sys.stdout.write('SIZE:%dx%d\\n' % (rows, cols))\n"
            "    sys.stdout.flush()\n"
            "signal.signal(signal.SIGWINCH, report)\n"
            "report()\n"
            "tty.setraw(0)\n"
            "try:\n"
            "    while True:\n"
            "        if not os.read(0, 256):\n"
            "            break\n"
            "finally:\n"
            "    pass\n")
        proc, master, slave, orig, tmp = self._bridge_session(stub)
        self.addCleanup(self._cleanup, proc, master, slave, tmp)
        time.sleep(0.8)
        fcntl.ioctl(master, termios.TIOCSWINSZ,
                    struct.pack("HHHH", 41, 97, 0, 0))
        os.kill(proc.pid, signal.SIGWINCH)
        out = self._read_until(master, lambda b: b"SIZE:41x97" in b, timeout=5.0)
        self.assertIn(b"SIZE:41x97", out)

    @staticmethod
    def _cleanup(proc, master, slave, tmp):
        for fd in (master, slave):
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            proc.terminate()
            proc.wait(5)
        except (subprocess.TimeoutExpired, OSError):
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)


class DetachGate(unittest.TestCase):
    """The host TTY bridge is enabled by default; false-like values opt out."""

    ENV_KEYS = ("TERMUX_VERSION", "TENDRIL_DETACH_BRIDGE")

    def test_gate_matrix(self):
        saved = {k: os.environ.get(k) for k in self.ENV_KEYS}
        try:
            for env, want in (
                    ({"TERMUX_VERSION": "0.118"}, True),
                    ({}, True),
                    ({"TENDRIL_DETACH_BRIDGE": "1"}, True),
                    ({"TENDRIL_DETACH_BRIDGE": "0"}, False),
                    ({"TENDRIL_DETACH_BRIDGE": "false"}, False),
                    ({"TENDRIL_DETACH_BRIDGE": "no"}, False),
                    ({"TENDRIL_DETACH_BRIDGE": "off"}, False),
                    ({"TENDRIL_DETACH_BRIDGE": ""}, False),
                    ({"TERMUX_VERSION": "x", "TENDRIL_DETACH_BRIDGE": "off"}, False),
            ):
                for k in self.ENV_KEYS:
                    os.environ.pop(k, None)
                os.environ.update(env)
                self.assertEqual(ra._bridge_enabled(), want, env)
        finally:
            for k in self.ENV_KEYS:
                os.environ.pop(k, None)
                if saved[k] is not None:
                    os.environ[k] = saved[k]

    def test_attach_hint_and_attach_path_follow_the_gate(self):
        row = {"id": "w9", "label": "demo"}
        for enabled in (True, False):
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.dict(os.environ, {"HERDR_ENV": "0"}))
                stack.enter_context(mock.patch.object(
                    ra, "_bridge_enabled", return_value=enabled))
                run = stack.enter_context(mock.patch.object(ra, "run"))
                bridge = stack.enter_context(mock.patch.object(ra, "_attach_session"))
                sub = stack.enter_context(mock.patch.object(ra.subprocess, "run"))
                stack.enter_context(mock.patch.object(ra, "save_last"))
                buf = io.StringIO()
                stack.enter_context(contextlib.redirect_stdout(buf))
                ra.attach(row)
            self.assertEqual(bridge.called, enabled)
            self.assertEqual(sub.called, not enabled)
            self.assertIn("Ctrl+Home" if enabled else "Alt+D", buf.getvalue())
            self.assertIn("menu returns here", buf.getvalue())

    def test_clean_host_environment_attaches_through_default_bridge(self):
        row = {"id": "w9", "label": "demo"}
        with mock.patch.dict(os.environ, {}, clear=True):
            with contextlib.ExitStack() as stack:
                bridge = stack.enter_context(mock.patch.object(ra, "_attach_session"))
                stack.enter_context(mock.patch.object(ra, "run"))
                stack.enter_context(mock.patch.object(ra, "save_last"))
                stack.enter_context(mock.patch.object(ra.subprocess, "run"))
                with contextlib.redirect_stdout(io.StringIO()):
                    ra.attach(row)
        bridge.assert_called_once_with()

    def test_attach_session_falls_back_without_tty(self):
        attached = []
        orig_stdin = sys.stdin
        r, w = os.pipe()
        test_stdin = os.fdopen(r, "rb")
        sys.stdin = test_stdin
        with mock.patch.object(
                ra.subprocess, "run",
                lambda args, check=False: attached.append(args)):
            try:
                ra._attach_session()
            finally:
                sys.stdin = orig_stdin
                test_stdin.close()
                os.close(w)
        self.assertTrue(attached and attached[0][1:3] == ["session", "attach"])


@contextlib.contextmanager
def tempfile_directory():
    import tempfile
    with tempfile.TemporaryDirectory(prefix="Tendril Café ") as path:
        yield path


if __name__ == "__main__":
    unittest.main()


class DashboardQuit(unittest.TestCase):
    """q / Q on the dashboard: exits at once (0) and, on a TTY, leaves a
    clean screen with the cursor shown - the last frame no longer sits on
    top of the returned prompt (v0.2.4). Proven end to end over real mosh
    (direct, after a Herdr attach/detach cycle, and via `enter`); this pins
    the dashboard's own half."""

    def run_quit(self, key, tty_mode):
        rows = [{"id": "w1", "label": "a", "number": 1, "focused": True,
                 "path": "/tmp", "rank": 0, "agents": []}]
        buf = io.StringIO()
        with mock.patch.object(ra, "render"), \
                mock.patch.object(ra, "collect") as collect, \
                mock.patch.object(ra, "read_menu_action",
                                  return_value=("line", key)), \
                contextlib.redirect_stdout(buf):
            rc = ra.menu_loop(rows, tty_mode=tty_mode, fd=0)
        collect.assert_not_called()                 # no host round trip on quit
        return rc, buf.getvalue()

    def test_q_and_Q_exit_with_a_clean_screen_on_a_tty(self):
        for key in ("q", "Q"):
            with self.subTest(key=key):
                rc, out = self.run_quit(key, tty_mode=True)
                self.assertEqual(rc, 0)
                self.assertTrue(out.endswith("\033[?25h\033[H\033[2J"), repr(out))

    def test_line_mode_quit_prints_nothing(self):
        rc, out = self.run_quit("q", tty_mode=False)
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")


class HelpKey(unittest.TestCase):
    """H opens the Help overlay from the selector; ? keeps working; closing
    it returns to exactly the previous menu state."""

    def setUp(self):
        self.master, self.slave = pty.openpty()
        self._drain = subprocess.Popen(["cat"], stdin=self.master,
                                       stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)

    def tearDown(self):
        self._drain.kill()
        self._drain.wait(5)
        os.close(self.master)
        os.close(self.slave)

    def one_key_action(self, data):
        with mock.patch.object(ra.sys, "stdout", io.StringIO()):
            with ra.raw_terminal(self.slave):
                os.write(self.master, data)
                return ra.read_menu_action(True, self.slave)

    def test_h_and_question_mark_are_single_key_actions(self):
        for data in (b"h", b"H", b"?"):
            with self.subTest(key=data):
                self.assertEqual(self.one_key_action(data), ("line", data.decode()))

    def test_other_letters_still_type_into_the_line(self):
        # 'h' must never swallow a label being typed: letters that are not
        # menu verbs stay text (only the verb set expanded). Typable letters
        # need Enter — they are the line buffer, not a verb.
        for ch in (b"g", b"x"):
            with self.subTest(key=ch):
                with mock.patch.object(ra.sys, "stdout", io.StringIO()):
                    with ra.raw_terminal(self.slave):
                        os.write(self.master, ch + bytes([13]))
                        self.assertEqual(ra.read_menu_action(True, self.slave),
                                         ("line", ch.decode()))

    def test_menu_loop_opens_help_and_returns_to_the_same_state(self):
        rows = [{"id": "w1", "focused": True}, {"id": "w2", "focused": False}]
        with contextlib.ExitStack() as stack:
            renders = []
            stack.enter_context(mock.patch.object(
                ra, "render",
                side_effect=lambda rows_, note, selected: renders.append(selected)))
            stack.enter_context(mock.patch.object(ra, "read_menu_action", side_effect=[
                ("navigate", "down"),       # select w2 — the state to preserve
                ("line", "h"),              # H opens Help
                ("line", "q")]))            # then Q quits the menu
            help_screen = stack.enter_context(mock.patch.object(ra, "help_screen"))
            stack.enter_context(mock.patch.object(ra, "collect", return_value=rows))
            self.assertEqual(ra.menu_loop(rows, tty_mode=True, fd=0), 0)
        help_screen.assert_called_once_with()
        # Renders: the opening frame (focused w1 = 0), after the navigate
        # (w2 = 1), and after Help — the SAME selection (w2 = 1): Help
        # consumed only its own key and changed nothing.
        self.assertEqual(renders, [0, 1, 1])

    def test_q_after_closing_help_quits_but_q_inside_help_does_not(self):
        # help_screen consumes its own keys (wait_for_key): a Q pressed while
        # Help is open closes Help and nothing else.
        rows = [{"id": "w1", "focused": True}]
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(ra, "render"))
            stack.enter_context(mock.patch.object(ra, "read_menu_action", side_effect=[
                ("line", "h"), ("line", "q")]))
            real_wait = []

            def fake_wait_for_key():
                real_wait.append(1)         # the help's key: consumed here

            stack.enter_context(mock.patch.object(ra, "wait_for_key",
                                                  side_effect=fake_wait_for_key))
            stack.enter_context(mock.patch.object(ra, "collect", return_value=rows))
            # rc 0 and the action list consumed EXACTLY: the help's pages
            # took their keys through wait_for_key (>= 1 page), and the
            # menu's own "q" quit — a Q inside Help never leaked into the
            # menu loop as a second quit (that would raise StopIteration).
            rc = ra.menu_loop(rows, tty_mode=True, fd=0)
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(len(real_wait), 1)


class HelpOverlay(_HerdrConfigFixture):
    """The overlay's content: sections, the H advertisement, the close
    contract, and the phone-screen fit."""

    def render_help(self, width=48, height=24):
        output = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(output))
            stack.enter_context(mock.patch.object(
                ra.shutil, "get_terminal_size",
                return_value=os.terminal_size((width, height))))
            stack.enter_context(mock.patch.object(ra, "wait_for_key"))
            ra.help_screen()
        return output.getvalue()

    def test_sections_split_menu_from_herdr_and_recovery(self):
        text = ra.re.sub(r"\x1b\[[0-9;]*m", "", self.render_help())
        for section in ("TENDRIL MENU", "TENDRIL ATTACH VIEW",
                        "HERDR FULL CLIENT (RUN: herdr)", "TERMUX PRESS MECHANICS"):
            self.assertIn(section, text)
        # The overlay is reachable and closable by its documented keys:
        self.assertIn("show this help", text)
        self.assertIn("closes Help, menu intact", text)
        # Mirror honesty: the menu's session view responds ONLY to detach.
        self.assertIn("detach to selector", text)
        self.assertIn("responds ONLY", text)
        # Dependency-labelled bridge + its opt-out (the truth tests pin).
        self.assertIn("detach (host bridge)", text)
        self.assertIn("TENDRIL_DETACH_BRIDGE=0", text)
        self.assertIn("false/no/off/empty", text)
        self.assertIn("Ctrl+Home bridge: default on.", text)
        self.assertIn("Alt+\u2193", text)
        self.assertIn("Alt+\u2191", text)
        self.assertIn("new shell in cwd", text)
        self.assertIn("host/workspace info", text)
        self.assertIn("quit selector", text)
        self.assertIn("number + Enter", text)

    def test_help_reads_the_real_herdr_config_not_assumed_defaults(self):
        """SYNTHETIC: the in-Herdr chords come from config.toml — a
        ctrl+space prefix must render Ctrl+Space, never a hardcoded Ctrl+B,
        and every advertised chord must exist in the parsed config."""
        fixture = (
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
        import tempfile
        d = tempfile.mkdtemp(prefix="tendril-help-config ")
        path = os.path.join(d, "config.toml")
        with open(path, "w", encoding="utf-8") as f:
            f.write(fixture)
        keys = ra._herdr_keys(path)
        self.assertEqual(keys["__prefix"], "ctrl+space")
        self.assertEqual(ra._render_chord("prefix+c", keys), "Ctrl+Space c")
        self.assertEqual(ra._render_chord("prefix+shift+n", keys), "Ctrl+Space Shift+n")
        self.assertEqual(ra._render_chord("alt+esc", keys), "Alt+Esc")
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(mock.patch.object(
                ra.shutil, "get_terminal_size",
                return_value=os.terminal_size((80, 24))))
            stack.enter_context(mock.patch.object(ra, "wait_for_key"))
            stack.enter_context(mock.patch.object(ra, "_herdr_config_path",
                                                  return_value=path))
            ra.help_screen()
        text = ra.re.sub(r"\x1b\[[0-9;]*m", "", out.getvalue())
        for want in ("Ctrl+Space c", "Alt+T", "Ctrl+Space 1..9", "Alt+1..9",
                     "Ctrl+Space d", "Ctrl+]", "Ctrl+Space ?",
                     "Ctrl+Space Shift+n", "Alt+\u2193", "Alt+\u2191"):
            self.assertIn(want, text)
        # phantom keys must never come back: nothing renders under a
        # prefix the config does not name
        self.assertNotIn("Ctrl+B", text)
        self.assertNotIn("workspace picker", text.lower())

    def test_attach_hint_names_the_real_detach_chords(self):
        """SYNTHETIC: the attach banner derives its detach hints from the
        config (Ctrl+Space d), never a hardcoded Ctrl+B d."""
        import tempfile
        d = tempfile.mkdtemp(prefix="tendril-attach-hint ")
        path = os.path.join(d, "config.toml")
        with open(path, "w", encoding="utf-8") as f:
            f.write('[keys]\nprefix = "ctrl+space"\n'
                    'detach = ["prefix+d", "alt+d", "ctrl+]"]\n')
        rows = [{"id": "w1", "label": "tendril", "focused": True,
                 "agents": [], "path": "", "rank": 3}]
        buf = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k != "HERDR_ENV"}
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
            stack.enter_context(mock.patch.object(ra, "_herdr_config_path",
                                                  return_value=path))
            stack.enter_context(mock.patch.object(ra, "save_last"))
            stack.enter_context(mock.patch.object(ra, "run"))
            stack.enter_context(mock.patch.object(ra, "_attach_session"))
            stack.enter_context(mock.patch.object(ra, "HERDR_ENV", "", create=True))
            stack.enter_context(contextlib.redirect_stdout(buf))
            ra.attach(rows[0])
        text = ra.re.sub(r"\x1b\[[0-9;]*m", "", buf.getvalue())
        self.assertIn("Ctrl+Home", text)
        self.assertIn("Ctrl+Space d", text)
        self.assertIn("Alt+D", text)
        self.assertNotIn("Ctrl+B", text)

    def test_help_pages_fit_an_80x24_terminal(self):
        output = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(output))
            stack.enter_context(mock.patch.object(
                ra.shutil, "get_terminal_size",
                return_value=os.terminal_size((80, 24))))
            wait = stack.enter_context(mock.patch.object(ra, "wait_for_key"))
            ra.help_screen()
        pages = output.getvalue().split("\033[H\033[2J")[1:]
        self.assertGreaterEqual(len(pages), 1)
        self.assertEqual(wait.call_count, len(pages))
        for page in pages:
            plain = ra.re.sub(r"\x1b\[[0-9;]*m", "", page)
            self.assertLessEqual(len(plain.splitlines()), 24)
            for line in plain.splitlines():
                self.assertLessEqual(len(line), 80)
        self.assertIn("press any key to return", pages[-1])

    def test_narrow_terminal_pages_like_the_menu_does(self):
        output = self.render_help(width=34, height=22)
        pages = output.split("\033[H\033[2J")[1:]
        self.assertGreater(len(pages), 1)
        for page in pages:
            plain = ra.re.sub(r"\x1b\[[0-9;]*m", "", page)
            self.assertLessEqual(len(plain.splitlines()), 22)
            for line in plain.splitlines():
                self.assertLessEqual(len(line), 34)

    def test_selector_footer_advertises_help(self):
        rows = [dict(row, label="workspace-0", agents=[], path="", rank=3,
                     focused=False) for row in [{"id": "w1"}]]
        buf = io.StringIO()
        with mock.patch.object(ra, "tailscale_parts", return_value=("DOWN", "")):
            with contextlib.redirect_stdout(buf):
                ra.render(rows, selected=None)
        self.assertIn("H Help", buf.getvalue())
