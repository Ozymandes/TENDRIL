#!/usr/bin/env python3
"""Hermetic guard for the TENDRIL test suite.

The suite must never read or write the OPERATOR's real host state. Every
fixture is synthetic; transcripts are read only from a fake $HOME; caches
are written only to temp dirs. Two layers:

1. `redirect_home()` — point HOME / XDG_CACHE_HOME at a fresh temp dir.
   Called from run_suite.py BEFORE any test module is imported, so module
   constants that bind expanduser() at import time (tendril_capacity's
   CACHE_FILE/HOME, tendril_usage's defaults) land inside the temp dir.

2. `install_guard()` — monkeypatch builtins.open and the os write
   primitives so any WRITE-mode access under the REAL home's
   ~/.cache/tendril, ~/.local or ~/.config raises immediately (read-only
   opens are not intercepted — probing the real host read-only was the
   pre-v0.3.1 test style; writes are the hermeticity violation).

3. `scrub_herdr_env()` + `install_fake_herdr()` — the herdr half of the
   v0.3.1 incident: a bare run inherited the operator's live-server env
   (HERDR_SOCKET_PATH etc.) and bin/remote-agents RESOLVES the real
   herdr binary at import time — detect() then probes every candidate
   (including /usr/bin/herdr and mise installs) with real subprocesses.
   The suite therefore (a) drops every HERDR_* variable, (b) pins PATH
   to a suite-owned dir whose ONLY herdr is a refusing fake (lifecycle
   verbs exit 97, everything else exits 1 — every call logged), (c)
   points tendril_herdr's fixed-dir override at an empty temp dir, so
   binary resolution can only ever land on the fake. Everyday tools the
   suite execs are symlinked into that dir; anything missing fails
   loudly and the farm is extended — never by re-adding a real PATH.

`REAL_HOME` is resolved once at import time, BEFORE any redirection, and
is what the guard defends. The mtime snapshot helpers back the runner's
before/after comparison (run_suite.py fails the run on drift).

Stdlib only; importing this module has no side effects.
"""
import builtins
import getpass
import json
import os
import pwd
import re
import stat
import sys


def _operator_home():
    """The operator's REAL home — even when the process already runs
    with a redirected $HOME (the safety wrapper sets HOME before python
    starts): passwd is the truth, env can lie."""
    try:
        return os.path.realpath(pwd.getpwnam(getpass.getuser()).pw_dir)
    except Exception:
        return os.path.realpath(os.path.expanduser("~"))


# Resolved at import time: the operator's real home, whatever $HOME says.
REAL_HOME = _operator_home()

# The three real host trees tests must never touch (read OR write).
_GUARD_TREES = (os.path.join(REAL_HOME, ".cache", "tendril"),
                os.path.join(REAL_HOME, ".local"),
                os.path.join(REAL_HOME, ".config"))

_ACTIVE = False
_SAVED = {}


def guarded_tree(path):
    """True when `path` sits under a guarded real host tree."""
    if not isinstance(path, (str, bytes, os.PathLike)):
        return False
    try:
        p = os.path.abspath(os.fspath(path))
    except (TypeError, ValueError):
        return False
    return any(p == t or p.startswith(t + os.sep) for t in _GUARD_TREES)


def _guard_write(name):
    if guarded_tree(name):
        raise AssertionError(
            "hermetic guard: tests must never touch the real host tree (%s)"
            % name)


def install_guard():
    """Patch builtins.open + os write primitives. Idempotent. Returns True
    the first time (callers may skipIf already-installed)."""
    global _ACTIVE
    if _ACTIVE:
        return False
    _SAVED["open"] = builtins.open

    def guarded_open(file, mode="r", *args, **kwargs):
        if mode and any(m in mode for m in ("w", "a", "x", "+")):
            _guard_write(file)
        return _SAVED["open"](file, mode, *args, **kwargs)

    builtins.open = guarded_open

    for name in ("replace", "rename", "makedirs", "mkdir", "remove",
                 "unlink", "rmdir", "symlink", "link", "mkfifo", "mknod",
                 "truncate", "touch"):
        fn = getattr(os, name, None)
        if fn is None or not callable(fn):
            continue
        _SAVED["os." + name] = fn

        def make_guarded(fn, name):
            def guarded(*args, **kwargs):
                for a in args[:2]:            # path-ish args come first
                    if isinstance(a, (str, bytes, os.PathLike)):
                        _guard_write(a)
                return fn(*args, **kwargs)
            guarded.__name__ = "guarded_" + name
            return guarded

        setattr(os, name, make_guarded(fn, name))
    _ACTIVE = True
    return True


def scrub_herdr_env(env=None):
    """Remove EVERY HERDR_* variable (the live-server coordinates the
    v0.3.1 incident runs inherited). Idempotent; returns the removed
    names so the runner/tests can evidence the scrub."""
    env = os.environ if env is None else env
    removed = [k for k in list(env) if k.startswith("HERDR_")]
    for k in removed:
        del env[k]
    return removed


FAKE_BIN_TAG = "[suite-fake]"           # marks the suite fake's log lines
_FAKE_DIR = None                        # set by install_fake_herdr()
_FAKE_HERDR = None
_FAKE_LOG = None
_FAKE_REMOVED_ENV = None

# Tools the suite legitimately execs (statically enumerated from
# subprocess/shutil.which call sites under tests/ and bin/). Deliberately
# EXCLUDED: anything with host power over services or the network
# (systemctl, systemd-run, launchctl, pmset, osascript, open, curl,
# wget, ssh, mosh*, adb) — tests inject fakes for those or skip.
FAKE_BIN_TOOLS = (
    "sh", "bash", "env", "ps", "git", "cat", "sed", "awk", "grep",
    "find", "sort", "head", "tail", "wc", "tr", "cut", "stat",
    "sha256sum", "base64", "mktemp", "readlink", "realpath", "touch",
    "diff", "cmp", "sleep", "date", "id", "uname", "hostname", "tar",
    "gzip", "gunzip", "python3", "python", "iconv", "mkdir", "cp",
    "mv", "rm", "chmod", "basename", "dirname", "which", "xargs",
    "true", "false", "tee", "jq", "zsh", "od", "ln", "install",
    # the fixture rig queues on the persistent locks through eagle-lock.sh,
    # which execs a bare `flock` (no service or network power)
    "flock",
)

_FAKE_HERDR_SH = """#!/bin/sh
# TENDRIL suite hermeticity: the ONLY herdr the test suite can resolve.
# Refuses every lifecycle verb (exit 97); everything else is unavailable
# (exit 1). Every invocation is logged so a run can be audited.
LOG="${TENDRIL_SHIM_LOG:-%s}"
echo "$(date -u +%%FT%%TZ) %s pid=$$ ppid=$PPID argv: $*" >> "$LOG"
case "$1 $2" in
  "server stop"*|"server start"*|"server restart"*|"server kill"*|"server "*|"server")
    echo "%s: REFUSED lifecycle call in test env: $*" >&2; exit 97;;
esac
exit 1
"""


def fake_herdr_path():
    return _FAKE_HERDR


def fake_herdr_log():
    return _FAKE_LOG


def is_suite_fake(path):
    """True when `path` IS the suite's refusing fake herdr — the skip
    gates of the (few) live-CLI tests use this to keep meaning: their
    'a real herdr is installed' precondition must stay FALSE under the
    guard even though which("herdr") now resolves to the fake."""
    fake = _FAKE_HERDR
    if not fake or not path:
        return False
    try:
        return os.path.samefile(path, fake)
    except OSError:
        return os.path.abspath(path) == os.path.abspath(fake)


def install_fake_herdr(tmp=None):
    """Pin herdr resolution to a refusing fake: PATH becomes ONLY the
    suite-owned bin dir (fake herdr + symlinked everyday tools), and
    tendril_herdr's TENDRIL_HERDR_FIXED_DIRS override points at an empty
    dir, so candidate_paths()/detect() can never see a real install.
    Idempotent; returns the fake's path (or the previously installed
    one). Must run before test modules import (remote-agents resolves
    at import time)."""
    global _FAKE_DIR, _FAKE_HERDR, _FAKE_LOG, _FAKE_REMOVED_ENV
    if _FAKE_HERDR:
        return _FAKE_HERDR
    import tempfile
    tmp = tmp or tempfile.mkdtemp(prefix="tendril-suite-fakebin-")
    bindir = os.path.join(tmp, "bin")
    os.makedirs(bindir, exist_ok=True)
    empty = os.path.join(tmp, "no-herdr-dirs")
    os.makedirs(empty, exist_ok=True)
    _FAKE_LOG = os.environ.get("TENDRIL_SHIM_LOG") or os.path.join(
        tmp, "herdr-shim.log")
    fake = os.path.join(bindir, "herdr")
    with open(fake, "w", encoding="utf-8") as f:
        f.write(_FAKE_HERDR_SH
                % (_FAKE_LOG, FAKE_BIN_TAG, FAKE_BIN_TAG))
    os.chmod(fake, stat.S_IRWXU)          # 0700
    for tool in FAKE_BIN_TOOLS:
        link = os.path.join(bindir, tool)
        if os.path.lexists(link):
            continue
        # macOS keeps sh, cat, ps and their like in /bin
        for place in ("/usr/bin", "/bin", "/usr/sbin", "/sbin"):
            if os.path.exists(os.path.join(place, tool)):
                os.symlink(os.path.join(place, tool), link)
                break           # a missing tool fails loudly when execed
    _FAKE_DIR = bindir
    _FAKE_HERDR = fake
    _FAKE_REMOVED_ENV = scrub_herdr_env()
    os.environ["PATH"] = bindir
    os.environ["TENDRIL_HERDR_FIXED_DIRS"] = empty
    return fake


def guard_is_active():
    return _ACTIVE


# ---------------------------------------------------------------------------
# Raw-entrypoint guard (tests/run_suite.py is the ONE canonical runner).
#
# Arming is deliberately NOT an in-process flag and NOT derived from an
# inherited variable: run_suite.py writes a 0600 JSON marker inside ITS
# suite-owned temp HOME and exports its absolute path as TENDRIL_SUITE_ARM.
# The marker is bound to the runner's PID. Validation fails closed on a
# missing/corrupt marker, wrong version/shape, wrong owner/mode, marker
# outside a suite-owned temp HOME, or a PID other than this process -- so a
# child subprocess that inherits the environment is NOT authorized.
# ---------------------------------------------------------------------------
SUITE_ARM_ENV = "TENDRIL_SUITE_ARM"
SUITE_ARM_BASENAME = ".tendril-suite-arm.json"
SUITE_ARM_VERSION = 1
SUITE_TEMP_HOME_PREFIX = "tendril-suite-home-"
REFUSAL_EXIT = 86
_ARM_NONCE_RE = re.compile(r"^[0-9a-f]{32}$")


def arm_suite_run(home):
    """Called ONLY by tests/run_suite.py, after redirect_home(). Creates a
    0600 arm marker bound to this process's PID inside the suite temp HOME
    and exports its path. Returns the marker path."""
    if os.environ.get(SUITE_ARM_ENV):
        raise RuntimeError(
            "hermetic guard: suite run already armed (%s is set)"
            % SUITE_ARM_ENV)
    if not home or not os.path.isdir(home):
        raise RuntimeError(
            "hermetic guard: arm_suite_run needs the suite temp HOME")
    path = os.path.join(home, SUITE_ARM_BASENAME)
    data = {"version": SUITE_ARM_VERSION, "pid": os.getpid(),
            "nonce": os.urandom(16).hex()}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, (json.dumps(data, sort_keys=True) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.environ[SUITE_ARM_ENV] = path
    return path


def disarm_suite_run():
    """Remove this process's arm marker and environment entry (best effort)."""
    path = os.environ.pop(SUITE_ARM_ENV, None)
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass
    return path


def suite_arm_status(pid=None):
    """Return (ok, reason) for the explicit run_suite arm state. Fail-closed
    on every missing, malformed, foreign, or inherited marker."""
    pid = os.getpid() if pid is None else pid
    raw = os.environ.get(SUITE_ARM_ENV)
    if not raw:
        return False, "arm marker is missing (%s is not set)" % SUITE_ARM_ENV
    if not isinstance(raw, str) or not os.path.isabs(raw):
        return False, "arm marker path is not absolute: %r" % (raw,)
    if os.path.basename(raw) != SUITE_ARM_BASENAME:
        return False, "arm marker has unexpected filename: %r" \
            % os.path.basename(raw)
    parent = os.path.dirname(raw)
    if not os.path.basename(parent).startswith(SUITE_TEMP_HOME_PREFIX):
        return False, "arm marker is not inside a suite-owned temp HOME: %r" \
            % parent
    try:
        st = os.lstat(raw)
    except OSError as exc:
        return False, "arm marker is unreadable: %s" % exc
    if not stat.S_ISREG(st.st_mode):
        return False, "arm marker is not a regular file (symlink rejected)"
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return False, "arm marker owner does not match current user"
    if st.st_mode & 0o022:
        return False, "arm marker is writable by group or others"
    if st.st_size > 4096:
        return False, "arm marker is oversized/malformed"
    try:
        with open(raw, "r", encoding="utf-8") as f:
            body = f.read(4097)
    except (OSError, ValueError) as exc:
        return False, "arm marker is unreadable: %s" % exc
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return False, "arm marker is malformed JSON"
    if not isinstance(data, dict) or set(data) != {"version", "pid", "nonce"}:
        return False, "arm marker has malformed fields"
    version = data.get("version")
    if isinstance(version, bool) or version != SUITE_ARM_VERSION:
        return False, "arm marker has unsupported version: %r" % (version,)
    mpid = data.get("pid")
    if not isinstance(mpid, int) or isinstance(mpid, bool):
        return False, "arm marker has malformed pid"
    nonce = data.get("nonce")
    if not isinstance(nonce, str) or not _ARM_NONCE_RE.match(nonce):
        return False, "arm marker has malformed nonce"
    if mpid != pid:
        return False, (
            "arm marker is bound to pid %d, current pid %d "
            "(inherited or foreign authorization refused)" % (mpid, pid))
    return True, "armed by tests/run_suite.py (pid %d)" % pid


def suite_is_armed(pid=None):
    return suite_arm_status(pid=pid)[0]


def _refuse_raw_invocation(context, why):
    msg = (
        "TENDRIL TEST GUARD: REFUSED raw test invocation (%s)\n"
        "Reason: %s\n"
        "Host tests run ONLY through the canonical runner:\n"
        "  python3 -u tests/run_suite.py [tests.<module> ...]\n"
        "Raw `python3 -m unittest`, pytest, and direct test-module "
        "execution are blocked.\n" % (context, why))
    sys.stderr.write(msg)
    sys.stderr.flush()
    raise SystemExit(REFUSAL_EXIT)


def require_suite_armed(context="raw test invocation", pid=None):
    """Refuse with a deterministic diagnostic + exit 86 unless tests/
    run_suite.py explicitly armed THIS process. Returns only when armed."""
    ok, why = suite_arm_status(pid=pid)
    if not ok:
        _refuse_raw_invocation(context, why)


def _native_unittest_paths():
    real_dir = os.path.join(os.path.dirname(os.__file__), "unittest")
    return real_dir, os.path.join(real_dir, "__init__.py")


def import_real_stdlib_unittest():
    """Import the real stdlib unittest directly from the stdlib path,
    ignoring any unittest.py shadow shim on sys.path. Registers it in
    sys.modules['unittest'] for the canonical runner."""
    import importlib.util
    real_dir, init = _native_unittest_paths()
    if not os.path.isfile(init):
        raise RuntimeError(
            "hermetic guard: real stdlib unittest not found at %s" % init)
    existing = sys.modules.get("unittest")
    if existing is not None and getattr(existing, "__file__", None) == init:
        return existing
    spec = importlib.util.spec_from_file_location(
        "unittest", init, submodule_search_locations=[real_dir])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["unittest"] = mod
    spec.loader.exec_module(mod)
    return mod


def load_real_stdlib_unittest(module):
    """Armed shim proxy: populate an already-importing shadow module with
    the real stdlib unittest package (keeps the canonical import name)."""
    import importlib.util
    real_dir, init = _native_unittest_paths()
    if not os.path.isfile(init):
        raise RuntimeError(
            "hermetic guard: real stdlib unittest not found at %s" % init)
    name = module.__name__
    module.__package__ = name
    module.__path__ = [real_dir]
    spec = importlib.util.spec_from_file_location(
        name, init, submodule_search_locations=[real_dir])
    module.__spec__ = spec
    module.__file__ = init
    module.__loader__ = spec.loader
    spec.loader.exec_module(module)
    return module


def redirect_home():
    """Fresh temp $HOME (+XDG_CACHE_HOME) for the whole test process.
    Returns the temp dir. Must run BEFORE test modules are imported."""
    import tempfile
    tmp = tempfile.mkdtemp(prefix="tendril-suite-home-")
    os.environ["HOME"] = tmp
    os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, ".cache")
    os.environ["XDG_CONFIG_HOME"] = os.path.join(tmp, ".config")
    return tmp


def snapshot_tree(root, cap=20000):
    """{abspath: (mtime_ns, size)} for a bounded walk of one real tree —
    the before/after drift check the runner runs around the whole suite.
    Capped: a tree bigger than `cap` entries is only partially walked
    (still catches almost any test-driven write)."""
    out = {}
    if not os.path.isdir(root):
        return out
    stack = [root]
    while stack and len(out) < cap:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    out[entry.path] = (st.st_mtime_ns, st.st_size)
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    if len(out) >= cap:
                        break
        except OSError:
            continue
    return out


def _tendril_relevant(path):
    """True for paths TENDRIL or Herdr could ever write: the whole
    ~/.cache/tendril tree and tendril/herdr/remote-agents entries under
    ~/.local and ~/.config. The drift BACKSTOP is scoped to these — the
    operator's live desktop writes unrelated files (~/.config/qimgv …)
    during a run, and those must not fail the suite. The write GUARD
    (install_guard) stays full-tree: it raises on any guarded WRITE at
    the moment it happens."""
    p = path
    for marker in ("tendril", "herdr", "remote-agents"):
        if marker in p:
            return True
    return False


def drift(before, after):
    """Human-readable list of TENDRIL-relevant paths that appeared,
    vanished or changed (see _tendril_relevant)."""
    changed = []
    for p in sorted(set(before) | set(after)):
        b, a = before.get(p), after.get(p)
        if b != a and _tendril_relevant(p):
            changed.append(p)
    return changed
