"""herdr_guard — suite-wide guarantee that tests cannot reach the real
Herdr server (v0.3.1 P0: two "hermetic" runs stopped the operator's live
server because only HOME/XDG_CACHE were redirected while HERDR_SOCKET_PATH
and XDG_STATE_HOME were inherited).

Installed at import, BEFORE anything else, by tests/run_suite.py:

  (a) every HERDR_* environment variable is scrubbed (HERDR_SOCKET_PATH
      above all — it aimed clients at the live server regardless of
      HOME); the scrubbed names are recorded for the canary test;
  (b) HOME, XDG_CACHE_HOME, XDG_CONFIG_HOME, XDG_STATE_HOME and
      XDG_DATA_HOME are redirected into a guarded temp dir — XDG_STATE_HOME
      matters most: paths() prefers it over HOME, so the real ownership
      state (a stale started_by=tendril marker) used to stay reachable;
  (c) a refusing fake `herdr` is built FIRST on PATH: lifecycle verbs
      (`server stop|start|restart|kill|...`) exit 97 and log; --version
      answers with a LOW version (0.0.1) so test-created stub herdr
      binaries keep winning newest-compatible detection in child
      processes exactly as they did before the guard existed;
      `status server --json` answers not-running; everything else exits
      1. Every invocation is logged. Resolution forcing: with HERDR_*
      scrubbed, a stub-less resolution lands on the fake whenever no
      real candidate outscores it — and whichever binary resolution
      picks, a LIFECYCLE spawn of a REAL binary is intercepted (d)
      and a lifecycle call through the fake exits 97 (layer c);
  (d) subprocess.run / Popen / call / check_call / check_output and
      os.system / os.popen are intercepted: any argv that would run a
      REAL (non-fake, non-temp) herdr-like binary in a LIFECYCLE shape
      — `herdr server ...`, a `--remote` command, or a kill shape —
      raises AssertionError BEFORE the process spawns. Read-only client
      probes (--version / status / api) on real binaries stay allowed:
      with HERDR_* scrubbed and HOME redirected they cannot reach the
      live server (they answer the default socket under the guarded
      HOME, which does not exist), and suite/child resolution probes
      rely on them.

`tests/test_herdr_guard.py` canary-proves each layer. The guard is
idempotent; import and call install() as early as possible.
"""
import functools
import os
import re
import subprocess
import sys
import tempfile

_STATE = {
    "active": False,
    "root": None,
    "bindir": None,
    "fake": None,
    "log": None,
    "scrubbed": [],
    "redirected": {},
    "real_home": None,
}

_LIFECYCLE_STR = re.compile(
    r"(^|[\s/])herdr(\.[\w.-]+)?\s+(\"server\"|'server'|server)\b")


def _is_lifecycle_argv(args):
    """True for a herdr argv that changes server state: anything starting
    `[herdr, "server", ...]`, any `--remote` command, or a kill shape.
    Read-only probes (status server --json, api snapshot, --version) are
    NOT lifecycle."""
    if not isinstance(args, (list, tuple)) or not args:
        return False
    rest = [a.decode("utf-8", "replace") if isinstance(a, bytes) else a
            for a in args[1:]]
    if rest and rest[0] == "server":
        return True                      # bare `server` = the start argv
    if "--remote" in rest:
        return True
    if "server" in rest and any(
            v in rest for v in ("stop", "kill", "restart")):
        return True
    return False


def active():
    return _STATE["active"]


def root():
    return _STATE["root"]


def fake_herdr_path():
    return _STATE["fake"]


def fake_herdr_log():
    return _STATE["log"]


def scrubbed_env_names():
    return list(_STATE["scrubbed"])


def real_home():
    """The operator's REAL home, recorded before redirection (canary use
    only — never write there)."""
    return _STATE["real_home"]


def _is_herdr_binary(a0):
    if not isinstance(a0, (str, bytes)):
        return False
    if isinstance(a0, bytes):
        try:
            a0 = a0.decode("utf-8", "replace")
        except Exception:
            return False
    base = os.path.basename(a0)
    return base == "herdr" or base.startswith("herdr.")


def _is_safe_location(a0):
    """True when the (realpath'd) binary lives under a temp dir — the
    guarded tree or any test-created stub dir — or when the binary is a
    script that self-identifies as a refusing test shim/fake (the
    director's safe-host-test shim and this guard's own fake). Real
    installs (/usr/bin, /usr/local, /opt, $HOME/...) are NOT safe."""
    try:
        rp = os.path.realpath(a0)
    except (OSError, ValueError, TypeError):
        return False
    tmp = os.path.realpath(tempfile.gettempdir())   # macOS: /var is /private/var
    if rp == tmp or rp.startswith(tmp + os.sep):
        return True
    try:
        with open(rp, "rb") as f:
            head = f.read(2048)
    except (OSError, ValueError):
        return False
    return (b"REFUSED lifecycle call in test env" in head
            or b"TENDRIL test-safety shim" in head
            or b"TENDRIL suite fake herdr" in head)


def assert_safe_argv(args):
    """Raise AssertionError when argv would run a REAL herdr binary in a
    LIFECYCLE shape (or a shell-string lifecycle spawn). Pure check —
    never spawns anything (the canary tests call it with real-looking
    paths precisely because nothing can execute)."""
    if isinstance(args, (str, bytes)):
        s = args.decode("utf-8", "replace") if isinstance(args, bytes) else args
        if _LIFECYCLE_STR.search(s):
            raise AssertionError(
                "HERDR GUARD: shell-string spawns a herdr lifecycle "
                "command: %r" % s)
        return
    if isinstance(args, (list, tuple)) and args and _is_herdr_binary(args[0]) \
            and not _is_safe_location(args[0]) and _is_lifecycle_argv(args):
        raise AssertionError(
            "HERDR GUARD: refusing to run a REAL herdr binary (%r) in a "
            "LIFECYCLE shape %r — tests must run the suite fake or a "
            "stub under %s" % (args[0], args, tempfile.gettempdir()))


def _wrap_spawn(fn, name):
    @functools.wraps(fn)
    def wrapper(args, *a, **kw):
        assert_safe_argv(args)
        return fn(args, *a, **kw)
    wrapper.__name__ = name
    return wrapper


def _install_subprocess_guard():
    subprocess.run = _wrap_spawn(subprocess.run, "run")
    subprocess.call = _wrap_spawn(subprocess.call, "call")
    subprocess.check_call = _wrap_spawn(subprocess.check_call, "check_call")
    subprocess.check_output = _wrap_spawn(subprocess.check_output,
                                          "check_output")
    _real_popen = subprocess.Popen

    class GuardedPopen(_real_popen):
        def __init__(self, args, *a, **kw):
            assert_safe_argv(args)
            super().__init__(args, *a, **kw)
    subprocess.Popen = GuardedPopen

    real_system = os.system

    def guarded_system(cmd):
        assert_safe_argv(cmd)
        return real_system(cmd)
    os.system = guarded_system

    real_popen_mod = os.popen

    def guarded_popen(cmd, *a, **kw):
        assert_safe_argv(cmd)
        return real_popen_mod(cmd, *a, **kw)
    os.popen = guarded_popen


_FAKE_HERDR = r"""#!/bin/sh
# TENDRIL suite fake herdr (tests/herdr_guard.py): logs every call,
# refuses every server lifecycle verb with exit 97, answers the two
# read-only probes honestly (no server running), refuses the rest.
# The 0.0.1 version DELIBERATELY loses newest-compatible detection to
# test-created stub herdr binaries (installer/upgrade fixtures record
# their stub, as they did before the guard); lifecycle safety does not
# depend on resolution: (c) refuses via the fake, (d) intercepts real
# lifecycle argv.
printf '%s\n' "fake-herdr argv: $*" >> "${TENDRIL_FAKE_HERDR_LOG:?}"
case "$1 $2" in
  "server stop"|"server start"|"server restart"|"server kill"|"server "*|"server")
    echo "herdr: REFUSED lifecycle call in test env: $*" >&2; exit 97 ;;
esac
case "$1" in
  --version) echo "herdr 0.0.1"; exit 0 ;;
  status) echo '{"status":"stopped","running":false}'; exit 0 ;;
esac
echo "herdr: unavailable in test env: $*" >&2
exit 1
"""


def install(adopt_fake=None):
    """Scrub env, redirect HOME/XDG_*, arm the fake herdr and the
    subprocess interception. Idempotent.

    adopt_fake — optional (fake_path, log_path): when the hermetic guard
    (tests/hermetic.py, usage-attribution line) already pinned PATH to
    ITS refusing fake, ADOPT that binary instead of building a second
    one. Two fakes on PATH would make which("herdr") ambiguous and the
    two canary suites (tests/test_herdr_guard.py,
    tests/test_hermetic_guard.py) contradictory; the adopted fake
    refuses lifecycle verbs with exit 97 and logs, exactly like the
    built one — only its --version/status probes exit 1 instead of
    answering, which the whole suite already tolerates (it is the fake
    the 1443-OK usage-line run used)."""
    if _STATE["active"]:
        return _STATE
    _STATE["real_home"] = os.environ.get("HOME")
    root_ = tempfile.mkdtemp(prefix="tendril-suite-")
    home = os.path.join(root_, "home")
    bindir = os.path.join(root_, "bin")
    for d in (home, bindir,
              os.path.join(home, ".cache"), os.path.join(home, ".config"),
              os.path.join(home, ".local", "state"),
              os.path.join(home, ".local", "share")):
        os.makedirs(d, exist_ok=True)
    if adopt_fake:
        fake = os.path.abspath(adopt_fake[0])
        log = adopt_fake[1]
        if not os.path.isfile(fake):
            raise RuntimeError("herdr_guard: adopt_fake %r is not a file"
                               % fake)
    else:
        log = os.path.join(root_, "fake-herdr.log")
        fake = os.path.join(bindir, "herdr")
        with open(fake, "w") as f:
            f.write(_FAKE_HERDR)
        os.chmod(fake, 0o755)
    os.environ["TENDRIL_FAKE_HERDR_LOG"] = log

    for k in [k for k in os.environ if k.startswith("HERDR_")]:
        _STATE["scrubbed"].append(k)
        del os.environ[k]

    for var, target in (("HOME", home),
                        ("XDG_CACHE_HOME", os.path.join(home, ".cache")),
                        ("XDG_CONFIG_HOME", os.path.join(home, ".config")),
                        ("XDG_STATE_HOME", os.path.join(home, ".local",
                                                        "state")),
                        ("XDG_DATA_HOME", os.path.join(home, ".local",
                                                       "share"))):
        _STATE["redirected"][var] = os.environ.get(var)
        os.environ[var] = target
    if not adopt_fake:
        os.environ["PATH"] = bindir + os.pathsep + os.environ.get("PATH", "")

    _install_subprocess_guard()
    _STATE.update({"active": True, "root": root_, "bindir": bindir,
                   "fake": fake, "log": log})
    return _STATE


def suite_banner(stream=None):
    """One stderr line naming the guard's choices (run_suite prints it)."""
    stream = stream or sys.stderr
    stream.write(
        "herdr_guard: HOME/XDG_* redirected under %s; HERDR_* scrubbed: "
        "%s; fake herdr: %s; real-herdr subprocess spawns raise\n"
        % (_STATE["root"], ",".join(_STATE["scrubbed"]) or "(none)",
           _STATE["fake"]))
    stream.flush()
