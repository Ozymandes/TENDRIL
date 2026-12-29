#!/usr/bin/env python3
"""tendril_schedule — the TENDRIL host scheduler (LINK-CONTRACT-0.2 §3/§4).

State machine (every row of contract §3 is implemented in tick()):

    add ──► QUEUED (`at`) · WAITING_FOR_RESET (`on_reset`, resets_at known)
        └─► WAITING_FOR_CAPACITY (`when_available`, or `on_reset` unknown)
    clock ≥ at, provider not exhausted            QUEUED              → READY
    clock ≥ at, provider exhausted                QUEUED              → WAITING_FOR_CAPACITY
    limiting window renewed AND the provider
    reports usable capacity since                 WAITING_FOR_RESET   → READY
    a reset time turns up (`on_reset` only)       WAITING_FOR_CAPACITY → WAITING_FOR_RESET
    provider ∈ {ready, pressure, critical}        WAITING_FOR_CAPACITY → READY (`on_reset`: only after it was used up)
    RUNNING + launch_token persisted (fsync)
    BEFORE launching                              READY               → RUNNING
    launch error                                  RUNNING             → FAILED
    RUNNING, never launched, no pane (crash)      RUNNING             → FAILED `interrupted` (never relaunched)
    pane reports done/idle after prompt           RUNNING             → DONE
    pane disappears                               RUNNING             → DONE `session ended`
    cancel (QUEUED/WAITING_*/READY/PAUSED)                            → CANCELLED
    pause  (QUEUED/WAITING_*/READY)                                   → PAUSED
    resume                                        PAUSED              → as added
    update (any of the above)                     same id, rev + 1    → as added
    cancel RUNNING                                                    → refused
    DONE / FAILED / CANCELLED                     immutable

Recurrence (v0.3.3): a task with a `repeat` rule is a SERIES. It keeps one
id for life, never runs itself and is therefore editable at any time. When
an occurrence is due the tick spawns an ordinary RUN task (own id derived
from series + occurrence, `series`/`occurrence` set) and moves the series'
due_at on, both in ONE atomic save — so a crash, a restart or a clock step
can neither repeat nor half-record an occurrence. Its trigger is always
{"kind":"at","at":<next occurrence>}: older phones and older hosts read a
series as a plain one-off task for its next occurrence.
  * daily / weekly fire at a wall-clock HH:MM in the rule's IANA zone. In a
    DST gap (that time does not exist) they fire the gap's length later; in
    a DST overlap (it exists twice) they fire once, the first time.
  * interval counts elapsed minutes from its anchor; DST never moves it.
  * an occurrence is SKIPPED, and said so in last_skip and in the bounded
    `skips` ({at, reason[, through, count]}, oldest first), when the previous
    run is still active or the host was down past REPEAT_GRACE_S.

Storage: ~/.local/state/tendril/schedule.json (dir 0700, file 0600),
{"schema_version":1,"tasks":[…]}. Every mutation holds flock on
schedule.json.lock; every save is atomic tmp+fsync+os.replace+dir-fsync.
A corrupt store is quarantined aside and the tick refuses with a clear
error; a wrong schema_version refuses without quarantining.

tick(store, now, snap, capacity, launcher, notifier) is pure in the
testable sense: time, snapshot, capacity, launcher and notifier are all
injected. It DOES persist through the injected store (the contract's
"writes RUNNING + launch_token (fsync) then launches" ordering), so the
crash window between those two steps is real and testable.

The systemd user timer (systemd/tendril-schedule.timer →
tendril-schedule.service → `remote-agents schedule tick`) drives ticks
every 30 s; there is no systemd on macOS, where the tick is a documented
no-op unless run by hand (docs/MACOS.md).

Stdlib only; Python 3.9+.
"""
import base64
import contextlib
import copy
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import time
import uuid
from datetime import datetime, timedelta

try:
    from zoneinfo import ZoneInfo
except ImportError:                         # pragma: no cover (3.9+ has it)
    ZoneInfo = None

SCHEMA_VERSION = 1

QUEUED = "QUEUED"
WAITING_FOR_RESET = "WAITING_FOR_RESET"
WAITING_FOR_CAPACITY = "WAITING_FOR_CAPACITY"
READY = "READY"
RUNNING = "RUNNING"
DONE = "DONE"
FAILED = "FAILED"
CANCELLED = "CANCELLED"
PAUSED = "PAUSED"
TERMINAL = (DONE, FAILED, CANCELLED)

USABLE = ("ready", "pressure", "critical")   # tendril_capacity's states
USED_UP_PCT = 98.0            # = tendril_capacity.EXHAUSTED_PCT
RESET_JITTER_S = 60           # a reset time that moves less has not moved

TRIGGER_KINDS = ("at", "on_reset", "when_available")

# contract §4: the wire forms are fixed; validate BEFORE decoding
PAYLOAD_RE = re.compile(r"^[A-Za-z0-9_-]{1,16384}$")
ID_RE = re.compile(r"^t-[0-9]{8}-[a-f0-9]{8}$")
WORKSPACE_RE = re.compile(r"^w[A-Za-z0-9_-]{1,31}$")
PANE_RE = re.compile(r"^[A-Za-z0-9]+:[A-Za-z0-9]+$")
PROVIDER_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")

TITLE_MAX = 80
PROMPT_MIN = 1
PROMPT_MAX = 8000
FINGERPRINT_WINDOW = 60.0        # seconds (contract: duplicate add within 60 s)
SECTION_TASKS_MAX = 30           # snapshot §1: ≤ 30 tasks
SECTION_TERMINAL_MAX = 20        # …all non-terminal + newest 20 terminal

# v0.3.3 native edit + recurrence
FEATURES = ("update", "pause", "repeat")     # advertised in the section
REPEAT_KINDS = ("daily", "weekly", "interval")
INTERVAL_MIN = 15                            # minutes
INTERVAL_MAX = 7 * 24 * 60
REPEAT_GRACE_S = 3600                        # later than this = missed
OVERLAP_MAX_S = 900                          # longest plausible tick
SERIES_SKIPS_KEPT = 10                       # missed stretches kept per series
SERIES_RUNS_KEPT = 30                        # finished runs kept per series
EDITS_KEPT = 10                              # audit entries kept per task
TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
TZ_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}$")

# launchable = herdr agent start --kind values (verified live);
# "installed" additionally requires the harness executable on PATH.
HARNESSES = ("pi", "claude", "codex", "gemini", "cursor", "devin", "agy",
             "cline", "omp", "mastracode", "opencode", "copilot", "kimi",
             "kiro", "droid", "amp", "grok", "hermes", "kilo", "qodercli",
             "qwen", "letta", "maki", "muse")

# one-line JSON replies; only `schedule show` ever returns prompt text
E_MALFORMED = "malformed payload"
E_B64 = "payload is not valid base64url"
E_JSON = "payload is not valid JSON"
E_OBJECT = "payload must be a JSON object"
E_FIELDS = "unexpected field in payload"
E_TITLE = "title must be 1..80 characters"
E_PROMPT = "prompt must be 1..8000 characters"
E_WORKSPACE = "invalid workspace id"
E_HARNESS = "harness is not launchable"
E_INSTALLED = "harness is not installed"
E_TRIGGER = "invalid trigger"
E_DUPLICATE = "duplicate task"
E_NO_TASK = "no such task"
E_FINISHED = "already finished"
E_RUNNING = "running — open the session to stop it"
E_ID = "invalid task id"
E_REPEAT = "invalid repeat rule"
E_TZ = "unknown time zone"
E_CONFLICT = "this task changed since you opened it"
E_RUNNING_EDIT = "running — it can no longer be changed"
E_RUN_EDIT = "this is one run of a repeating task — edit the series"
E_PAST = "its time has passed — pick a new time"
E_PAUSED = "already paused"
E_NOT_PAUSED = "not paused"
E_NO_CHANGE = "nothing to change"
E_CORRUPT = "schedule store corrupt - quarantined; refusing to tick"

# one stable word per refusal a phone must act on; the rest are "invalid"
CODES = {E_NO_TASK: "not_found", E_FINISHED: "finished",
         E_RUNNING_EDIT: "running", E_CONFLICT: "conflict",
         E_RUN_EDIT: "run_of_series", E_PAST: "past", E_CORRUPT: "store",
         E_PAUSED: "state", E_NOT_PAUSED: "state", E_NO_CHANGE: "no_change"}

# §7.3 existing-session targets
TARGET_NEW = "new"
TARGET_EXISTING = "existing"
E_TARGET = "invalid target"
E_PANE = "pane not found"
E_HARNESS_MISMATCH = "harness mismatch"
E_SESSION_CHANGED = "session changed"
E_SESSION_BUSY = "session busy"
E_SESSION_INPUT = "session needs input"
EXISTING_WAIT_MAX_S = 15 * 60     # §7.3: busy/blocked retry bound

# FAILED phrases (contract §3) — everything else collapses to the generic one
LAUNCH_PHRASES = ("launch refused", "workspace missing", "prompt rejected")


class Store(dict):
    """The loaded schedule document. `path` rides on the instance, never
    inside the JSON keys, so the on-disk shape stays exactly
    {"schema_version":1,"tasks":[…]}."""

    def __init__(self, path, tasks=None):
        super().__init__()
        self["schema_version"] = SCHEMA_VERSION
        self["tasks"] = [] if tasks is None else tasks
        self.path = path


# ---------------------------------------------------------------- paths
E_NO_HERDR = "herdr unavailable"      # run_tick only; never a task phrase
TAKEN_AT = "_taken_at"               # snapshot stamp: when it was asked for


def store_paths(home=None):
    """(state_dir, schedule.json, schedule.json.lock) under
    $XDG_STATE_HOME (default ~/.local/state)."""
    if home is None:
        root = os.environ.get("XDG_STATE_HOME") or os.path.join(
            os.path.expanduser("~"), ".local", "state")
    else:
        root = os.path.join(home, ".local", "state")
    d = os.path.join(root, "tendril")
    return d, os.path.join(d, "schedule.json"), os.path.join(d, "schedule.json.lock")


def timer_installed(home=None):
    """True when the user systemd timer unit is installed (the tick's
    driver; macOS hosts have none — the documented no-op)."""
    base = home or os.path.expanduser("~")
    return os.path.isfile(os.path.join(
        base, ".config", "systemd", "user", "tendril-schedule.timer"))


DRIVER_STALE_S = 600
KEEPER_GONE_S = 60


def _ticked_by_keeper(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            return os.read(fd, 8).strip() == b"keep"
        finally:
            os.close(fd)
    except OSError:
        return False


def note_tick(home=None, now=None):
    """The scheduler was run, by whatever runs it here. Its file's time is
    the only thing that proves a timer: a unit file proves an intention."""
    d, _, _ = store_paths(home)
    path = os.path.join(d, "schedule.tick")
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            # by a running keeper: then its lock says more than the time does
            if os.environ.get("TENDRIL_TICK_BY") == "keep":
                os.write(fd, b"keep\n")
        finally:
            os.close(fd)
        now = time.time() if now is None else now
        os.utime(path, (now, now))
    except OSError:
        pass                                    # a tick never fails on this


def driven(home=None, now=None):
    """True when something really runs the tick: it ran within the last ten
    minutes. Before a first tick is on record (a fresh install, an upgrade)
    an installed timer counts where systemd runs the machine at all; on a
    host without it the unit file would promise what nobody keeps.
    Where `tendril keep` ran it last and no keeper lives any more, a minute
    is enough: time for a start script to start it again, no more."""
    d, _, _ = store_paths(home)
    now = time.time() if now is None else now
    path = os.path.join(d, "schedule.tick")
    try:
        age = now - os.lstat(path).st_mtime
        if age > KEEPER_GONE_S and _ticked_by_keeper(path) \
                and not held(os.path.join(d, "keep.lock")):
            return False
        return age <= DRIVER_STALE_S
    except OSError:
        return timer_installed(home) and os.path.isdir(SYSTEMD_BOOTED)


# sd_booted(3); the environment only names another place for the tests
SYSTEMD_BOOTED = os.environ.get("TENDRIL_SYSTEMD_BOOTED") or "/run/systemd/system"


def last_tick(home=None):
    """When the tick last ran (epoch seconds), or None: no run is on record."""
    try:
        return int(os.lstat(os.path.join(store_paths(home)[0], "schedule.tick")).st_mtime)
    except OSError:
        return None


def held(path):
    """True while a live process has the lock at [path]. Looking takes it for
    an instant and gives it back; whoever wants it has the patience for that."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def driver(home=None, now=None):
    """What runs the scheduler here, for a phone that has to say why it does
    not: {"state": "running"|"stopped"|"never", "by": "systemd"|"keep"
    [, "last": epoch]}. `by` names what this machine would use, never a
    command; `stopped` has run before, `never` has not."""
    at = last_tick(home)
    out = {"state": "running" if driven(home, now) else "never" if at is None else "stopped",
           "by": "systemd" if os.path.isdir(SYSTEMD_BOOTED) else "keep"}
    if at is not None:
        out["last"] = at
    return out


# ---------------------------------------------------------------- store I/O
def _fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def save_store(store):
    """Atomic persist: tmp in the same dir → fsync → chmod 0600 →
    os.replace → dir fsync. Creates the state dir 0700 if needed."""
    d = os.path.dirname(store.path)
    os.makedirs(d, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(d, 0o700)
    body = json.dumps({"schema_version": store.get("schema_version"),
                       "tasks": store.get("tasks", [])},
                      separators=(",", ":")).encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".schedule-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, store.path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _fsync_dir(d)


def _quarantine(path, now):
    """Move a corrupt store aside (never delete — the user's tasks)."""
    with contextlib.suppress(OSError):
        os.replace(path, "%s.corrupt-%d" % (path, int(now * 1000)))


def load_store(path, now=None, quarantine=True):
    """(Store|None, error|None). Missing file → a fresh empty store.
    Corrupt JSON/shape → quarantined aside + clear error (refuse to tick).
    Wrong schema_version → refused WITHOUT quarantining (it is not
    garbage, it is a newer writer). Structurally broken single tasks are
    dropped alone; the store never blocks on one bad row."""
    now = time.time() if now is None else now
    if not os.path.isfile(path):
        return Store(path), None
    try:
        with open(path, "rb") as f:
            raw = f.read()
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, OSError):
        if quarantine:
            _quarantine(path, now)
        return None, E_CORRUPT
    if not isinstance(doc, dict) or not isinstance(doc.get("tasks"), list):
        if quarantine:
            _quarantine(path, now)
        return None, E_CORRUPT
    if doc.get("schema_version") != SCHEMA_VERSION:
        return None, "schedule store schema %s not supported" % (
            doc.get("schema_version"),)
    tasks = []
    for t in doc["tasks"]:
        if (isinstance(t, dict) and isinstance(t.get("id"), str)
                and isinstance(t.get("state"), str)):
            tasks.append(t)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    return Store(path, tasks), None


@contextlib.contextmanager
def _locked(lock_path, blocking=True):
    d = os.path.dirname(lock_path)
    os.makedirs(d, exist_ok=True)
    # Symlink refusal before chmod/open: a symlinked state dir or lock
    # would point the 0700 tightening and the lock write at an attacker's
    # target. O_NOFOLLOW backstops the lstat→open race (symlink swap →
    # ELOOP instead of silently locking the target); O_NONBLOCK keeps a
    # weirdly-held fd from half-blocking the open, and is cleared right
    # after so LOCK_EX below keeps its normal blocking semantics.
    if stat.S_ISLNK(os.lstat(d).st_mode):
        raise OSError("refusing symlinked schedule state dir: %s" % d)
    if os.path.lexists(lock_path) \
            and stat.S_ISLNK(os.lstat(lock_path).st_mode):
        raise OSError("refusing symlinked schedule lock: %s" % lock_path)
    with contextlib.suppress(OSError):
        os.chmod(d, 0o700)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                 | os.O_NONBLOCK, 0o600)
    try:
        os.set_blocking(fd, True)
        fcntl.flock(fd, fcntl.LOCK_EX
                    | (0 if blocking else fcntl.LOCK_NB))
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# ---------------------------------------------------------------- validation
def _installed(kind, which=None, home=None):
    """The harness executable must exist: PATH first, then the canonical
    install dirs SSH sessions may not have on PATH."""
    which = which or shutil.which
    if which(kind):
        return True
    base = home or os.path.expanduser("~")
    for d in (os.path.join(base, ".local", "bin"), "/usr/local/bin",
              "/opt/homebrew/bin"):
        if os.path.isfile(os.path.join(d, kind)):
            return True
    return False


def _valid_trigger(raw):
    """Strict trigger schema: {kind: at, at: epoch[, provider]} or
    {kind: on_reset|when_available, provider} — nothing else."""
    if not isinstance(raw, dict) or raw.get("kind") not in TRIGGER_KINDS:
        return None, E_TRIGGER
    kind = raw["kind"]
    if kind == "at":
        at = raw.get("at")
        if (isinstance(at, bool) or not isinstance(at, (int, float))
                or not 10 ** 8 <= at <= 4 * 10 ** 9):
            return None, E_TRIGGER
        out = {"kind": "at", "at": int(at)}
        if "provider" in raw:
            p = raw["provider"]
            if not isinstance(p, str) or not PROVIDER_RE.match(p):
                return None, E_TRIGGER
            out["provider"] = p
    else:
        p = raw.get("provider")
        if not isinstance(p, str) or not PROVIDER_RE.match(p):
            return None, E_TRIGGER
        out = {"kind": kind, "provider": p}
    if set(raw) - set(out):
        return None, E_TRIGGER
    return out, None


def _zone(name):
    """ZoneInfo|None for a validated IANA name (None: unknown here)."""
    if ZoneInfo is None or not isinstance(name, str) or len(name) > 64 \
            or not TZ_RE.match(name):
        return None
    try:
        return ZoneInfo(name)
    except Exception:
        return None


def _valid_repeat(raw, now):
    """(rule|None, error|None). Strict: {every: daily, time, tz} ·
    {every: weekly, days: [1..7 ISO], time, tz} · {every: interval,
    minutes[, anchor]} — a bounded model, never a cron expression."""
    if raw is None:
        return None, None
    if not isinstance(raw, dict) or raw.get("every") not in REPEAT_KINDS:
        return None, E_REPEAT
    every = raw["every"]
    if every == "interval":
        m = raw.get("minutes")
        if isinstance(m, bool) or not isinstance(m, int) \
                or not INTERVAL_MIN <= m <= INTERVAL_MAX:
            return None, E_REPEAT
        a = raw.get("anchor", int(now) + m * 60)
        if isinstance(a, bool) or not isinstance(a, int) \
                or not 10 ** 8 <= a <= 4 * 10 ** 9:
            return None, E_REPEAT
        out = {"every": every, "minutes": m, "anchor": a}
    else:
        t, tz = raw.get("time"), raw.get("tz")
        if not isinstance(t, str) or not TIME_RE.match(t):
            return None, E_REPEAT
        if _zone(tz) is None:
            return None, E_TZ
        out = {"every": every, "time": t, "tz": tz}
        if every == "weekly":
            days = raw.get("days")
            if not isinstance(days, list) or not 1 <= len(days) <= 7 \
                    or any(isinstance(d, bool) or not isinstance(d, int)
                           or not 1 <= d <= 7 for d in days):
                return None, E_REPEAT
            out["days"] = sorted(set(days))
    if set(raw) - set(out):
        return None, E_REPEAT
    return out, None


def host_zone(home=None):
    """This host's IANA zone name, or None when it cannot be named."""
    name = os.environ.get("TZ", "").lstrip(":")
    if not name:
        try:
            real = os.path.realpath("/etc/localtime")
            name = real.split("/zoneinfo/", 1)[1] \
                if "/zoneinfo/" in real else ""
        except OSError:
            name = ""
    return name if name and _zone(name) is not None else None


def next_occurrence(rule, after):
    """The first occurrence strictly after `after` (epoch), or None."""
    if rule.get("every") == "interval":
        step = rule["minutes"] * 60
        a = rule["anchor"]
        if after < a:
            return a
        return a + (int(after - a) // step + 1) * step
    zone = _zone(rule.get("tz"))
    if zone is None:
        return None
    hh, mm = (int(x) for x in rule["time"].split(":"))
    days = rule.get("days") or [1, 2, 3, 4, 5, 6, 7]
    day = datetime.fromtimestamp(after, zone).date() - timedelta(days=1)
    for _ in range(10):
        if day.isoweekday() in days:
            # fold=0: the first of two; in a gap the pre-gap offset applies,
            # which lands the gap's length later on the wall clock
            at = int(datetime(day.year, day.month, day.day, hh, mm,
                              tzinfo=zone, fold=0).timestamp())
            if at > after:
                return at
        day += timedelta(days=1)
    return None


def _valid_target(raw, harness=None):
    """Strict §7.3 target schema: absent or {"kind":"new"} → a new pane;
    {"kind":"existing","pane","harness"[,"agent_started_at"]} → an
    existing session (pane id shape = the herdr wire format, e.g.
    w16:p5 or w9:pB — pane/tab suffixes are base-36-ish alphanumerics on
    real hosts). A top-level harness, when present, must agree. Nothing
    else is accepted; a malformed target rejects the whole add."""
    if raw is None:
        return {"kind": TARGET_NEW}, None
    if not isinstance(raw, dict):
        return None, E_TARGET
    if set(raw) - {"kind", "pane", "harness", "agent_started_at"}:
        return None, E_TARGET
    kind = raw.get("kind")
    if kind == TARGET_NEW:
        if set(raw) != {"kind"}:
            return None, E_TARGET
        return {"kind": TARGET_NEW}, None
    if kind != TARGET_EXISTING:
        return None, E_TARGET
    pane = raw.get("pane")
    if not isinstance(pane, str) or not PANE_RE.match(pane):
        return None, E_TARGET
    th = raw.get("harness")
    if not isinstance(th, str) or th not in HARNESSES:
        return None, E_TARGET
    if isinstance(harness, str) and harness and harness != th:
        return None, E_TARGET
    out = {"kind": TARGET_EXISTING, "pane": pane, "harness": th}
    if "agent_started_at" in raw:
        v = raw["agent_started_at"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) \
                or not 10 ** 8 <= v <= 4 * 10 ** 9:
            return None, E_TARGET
        out["agent_started_at"] = int(v)
    return out, None


def _existing_ok(target, workspace, lookup):
    """Add-time §7.3 validation through the host-injected lookup(pane) →
    row|None: the pane must exist in the task's workspace and host an
    agent of that harness; a pinned agent_started_at must still match the
    live agent (pane-reuse guard). Without a lookup nothing can be
    verified — refused (never guessed)."""
    if lookup is None:
        return E_PANE
    try:
        row = lookup(target["pane"])
    except Exception:
        return E_PANE
    if not isinstance(row, dict):
        return E_PANE
    ws = row.get("workspace_id")
    if ws is not None and ws != workspace:
        return E_PANE
    if str(row.get("agent") or "").lower() != target["harness"]:
        return E_HARNESS_MISMATCH
    pinned = target.get("agent_started_at")
    started = row.get("started_at")
    if isinstance(pinned, int) and isinstance(started, (int, float)) \
            and int(started) != pinned:
        return E_SESSION_CHANGED
    return None


def fingerprint_of(title, prompt, workspace, harness, trigger,
                   target_kind=TARGET_NEW):
    canon = json.dumps([title, prompt, workspace, harness, trigger,
                        target_kind],
                       sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def new_id(fingerprint, now):
    day = time.strftime("%Y%m%d", time.gmtime(now))
    digest = hashlib.sha256(
        (fingerprint + str(int(now))).encode("utf-8")).hexdigest()[:8]
    return "t-%s-%s" % (day, digest)


def _decode_doc(payload):
    """(dict|None, error|None) for a b64url JSON object payload."""
    if not isinstance(payload, str) or not PAYLOAD_RE.match(payload):
        return None, E_MALFORMED
    try:
        raw = base64.urlsafe_b64decode(
            payload + "=" * (-len(payload) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None, E_B64
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError):
        return None, E_JSON
    if not isinstance(doc, dict):
        return None, E_OBJECT
    return doc, None


def decode_add(payload, now, capacity=None, which=None, home=None,
               lookup=None):
    """(task|None, error|None). Validates the b64url regex BEFORE decoding,
    then strict JSON fields (contract §4, plus the §7.3 optional target).
    `capacity` (provider_id → provider_state|None) resolves a known
    resets_at for on_reset adds; `lookup` (pane → agent row|None)
    validates an existing-session target against the live map at add."""
    doc, err = _decode_doc(payload)
    if err:
        return None, err
    return _build_task(doc, now, capacity, which, home, lookup)


FIELDS = ("title", "prompt", "workspace", "harness", "trigger", "target",
          "repeat")


def _build_task(doc, now, capacity=None, which=None, home=None, lookup=None):
    """The ONE validation both add and update go through."""
    if set(doc) - set(FIELDS):
        return None, E_FIELDS
    title = doc.get("title")
    if not isinstance(title, str) or not 1 <= len(title) <= TITLE_MAX:
        return None, E_TITLE
    prompt = doc.get("prompt")
    if (not isinstance(prompt, str)
            or not PROMPT_MIN <= len(prompt) <= PROMPT_MAX):
        return None, E_PROMPT
    workspace = doc.get("workspace")
    if not isinstance(workspace, str) or not WORKSPACE_RE.match(workspace):
        return None, E_WORKSPACE
    target, err = _valid_target(doc.get("target"), doc.get("harness"))
    if err:
        return None, err
    if target["kind"] == TARGET_NEW:
        harness = doc.get("harness")
        if not isinstance(harness, str) or harness not in HARNESSES:
            return None, E_HARNESS
        if not _installed(harness, which=which, home=home):
            return None, E_INSTALLED
    else:
        # an existing session already runs this harness (the pane proves
        # the executable exists — the install check would only false-fail)
        harness = target["harness"]
        err = _existing_ok(target, workspace, lookup)
        if err:
            return None, err
    repeat, err = _valid_repeat(doc.get("repeat"), now)
    if err:
        return None, err
    raw_trigger = doc.get("trigger")
    if repeat is not None:
        # the rule decides the time; the trigger may only add a provider
        if raw_trigger is None:
            raw_trigger = {"kind": "at"}
        if not isinstance(raw_trigger, dict) \
                or raw_trigger.get("kind") != "at":
            return None, E_REPEAT
        first = next_occurrence(repeat, now)
        if first is None:
            return None, E_REPEAT
        raw_trigger = dict(raw_trigger, at=first)
    trigger, err = _valid_trigger(raw_trigger)
    if err:
        return None, err

    fp = fingerprint_of(title, prompt, workspace, harness, trigger,
                        target["kind"])
    task = {
        "id": new_id(fp, now),
        "title": title,
        "prompt": prompt,
        "workspace": workspace,
        "workspace_label": "",
        "harness": harness,
        "trigger": trigger,
        "target": target,
        "state": None,
        "due_at": None,
        "created_at": int(now),
        "started_at": None,
        "finished_at": None,
        "pane_id": None,
        "failure": None,
        # internal (never projected into the snapshot): fingerprint,
        # launch_token, notified, resets_at
        "fingerprint": fp,
        "launch_token": None,
        "notified": {},
        "resets_at": None,
        "rev": 1,
    }
    if repeat is not None:
        task["repeat"] = repeat
    _arm(task, capacity)
    return task, None


def _arm(task, capacity):
    """Set the waiting state a (new, edited or resumed) task starts in."""
    trigger = task["trigger"]
    task["resets_at"] = None
    task["due_at"] = None
    for k in ("reason", "target_wait_since", "reset_kind", "reset_limited"):
        task.pop(k, None)
    if trigger["kind"] == "at":
        task["state"] = QUEUED
        task["due_at"] = trigger["at"]
    elif trigger["kind"] == "when_available":
        task["state"] = WAITING_FOR_CAPACITY
    else:                                   # on_reset
        _await_reset(task, _reset_target(
            _capacity_of(capacity, trigger["provider"])))
        task["state"] = WAITING_FOR_CAPACITY if task["resets_at"] is None \
            else WAITING_FOR_RESET


# ---------------------------------------------------------------- mutations
def _refuse_edit(task):
    """(error|None): why this task cannot be edited, paused or resumed."""
    if task is None:
        return E_NO_TASK
    if task["state"] == RUNNING:
        return E_RUNNING_EDIT
    if task["state"] in TERMINAL:
        return E_FINISHED
    if task.get("series"):
        return E_RUN_EDIT
    return None


def _stamp_edit(task, now, what):
    task["rev"] = int(task.get("rev") or 1) + 1
    task["updated_at"] = int(now)
    log = [e for e in (task.get("edits") or []) if isinstance(e, dict)]
    log.append({"at": int(now), "rev": task["rev"], "what": what})
    task["edits"] = log[-EDITS_KEPT:]


def update_task(path, task_id, payload, now, capacity=None, which=None,
                home=None, lookup=None):
    """(task|None, error|None, current|None). The native edit: `payload` is
    {"rev": N, <changed fields>}; fields left out keep their value. The
    merged task passes the same validation as an add, then replaces the old
    one under the store lock in ONE atomic save, with the same id and
    created_at — any refusal leaves the armed task exactly as it was.
    `rev` must be the revision the editor opened (older tasks count as 1):
    a concurrent edit or a tick that already launched it is a refusal with
    the current task, never an overwrite."""
    doc, err = _decode_doc(payload)
    if err:
        return None, err, None
    rev = doc.pop("rev", None)
    if isinstance(rev, bool) or not isinstance(rev, int):
        return None, E_FIELDS, None
    if not doc:
        return None, E_NO_CHANGE, None

    def merged(task):
        base = {k: copy.deepcopy(task[k]) for k in FIELDS
                if task.get(k) is not None}
        # a series' stored `at` is derived; its rule recomputes it
        if base.get("repeat") is not None and "trigger" not in doc:
            base["trigger"].pop("at", None)
        target = doc.get("target")
        if isinstance(target, dict) and target != base.get("target") \
                and "harness" not in doc \
                and target.get("kind") == TARGET_EXISTING:
            base.pop("harness", None)
        base.update(doc)
        return {k: v for k, v in base.items() if v is not None}

    # validate outside the lock (it may ask Herdr and the provider cache)...
    seen, err = get_task(path, task_id)
    if err:
        return None, err, None
    err = _refuse_edit(seen)
    if err:
        return None, err, seen
    if rev != int(seen.get("rev") or 1):
        return None, E_CONFLICT, seen
    built, err = _build_task(merged(seen), now, capacity, which, home, lookup)
    if err:
        return None, err, seen
    if built["trigger"]["kind"] == "at" and "repeat" not in built \
            and "trigger" in doc and built["trigger"]["at"] <= now:
        return None, E_PAST, seen
    # ...then commit only if nothing moved in between
    with _locked(path + ".lock"):
        store, err = load_store(path, now=now)
        if err:
            return None, err, None
        task = _find(store["tasks"], task_id)
        err = _refuse_edit(task)
        if err:
            return None, err, task
        if rev != int(task.get("rev") or 1):
            return None, E_CONFLICT, task
        if "trigger" not in doc and "repeat" not in doc:
            # a words-only edit never moves the time: a series that is due
            # right now must still run this occurrence
            built["trigger"] = copy.deepcopy(task["trigger"])
        changed = [k for k in FIELDS
                   if built.get(k) != (task.get(k) if k != "target" else
                                       task.get(k) or {"kind": TARGET_NEW})]
        if not changed:
            return None, E_NO_CHANGE, task
        was_paused = task["state"] == PAUSED
        timing = {"trigger", "repeat"} & set(changed)
        keep = {k: task.get(k) for k in ("state", "due_at", "resets_at",
                                         "reason", "reset_kind",
                                         "reset_limited")}
        for k in FIELDS + ("fingerprint", "state", "due_at", "resets_at",
                           "reset_kind", "reset_limited"):
            if k in built:
                task[k] = built[k]
            else:
                task.pop(k, None)
        task["launch_token"] = None
        task.pop("target_wait_since", None)
        if timing:
            task["notified"] = {}
            task.pop("reason", None)
        else:
            for k, v in keep.items():         # same wait, new words
                if v is not None:
                    task[k] = v
                else:
                    task.pop(k, None)
            if task.get("state") == READY:
                # re-judged by the next tick, from a state that kind of
                # trigger can actually leave again
                task["state"] = QUEUED if task["trigger"]["kind"] == "at" \
                    else WAITING_FOR_RESET if task.get("resets_at") \
                    else WAITING_FOR_CAPACITY
        if "workspace" in changed:
            task["workspace_label"] = ""
        if was_paused:
            task["state"] = PAUSED
        _stamp_edit(task, now, sorted(changed))
        save_store(store)
    return task, None, None


def pause_task(path, task_id, now):
    """(task|None, error|None): hold a waiting task without losing it."""
    with _locked(path + ".lock"):
        store, err = load_store(path, now=now)
        if err:
            return None, err
        task = _find(store["tasks"], task_id)
        err = _refuse_edit(task)
        if err is None and task["state"] == PAUSED:
            err = E_PAUSED
        if err:
            return None, err
        task["state"] = PAUSED
        _stamp_edit(task, now, ["paused"])
        save_store(store)
    return task, None


def resume_task(path, task_id, now, capacity=None):
    """(task|None, error|None). A series resumes at its next FUTURE
    occurrence; a one-off whose time passed while paused is refused (it
    would fire the moment it is resumed). The provider is asked BEFORE the
    lock: a slow read must never hold up the other verbs."""
    seen, err = get_task(path, task_id)
    if err:
        return None, err
    entry = None
    if (seen.get("trigger") or {}).get("kind") == "on_reset":
        entry = _capacity_of(capacity, seen["trigger"].get("provider"))
    with _locked(path + ".lock"):
        store, err = load_store(path, now=now)
        if err:
            return None, err
        task = _find(store["tasks"], task_id)
        err = _refuse_edit(task)
        if err is None and task["state"] != PAUSED:
            err = E_NOT_PAUSED
        if err:
            return None, err
        if task.get("repeat"):
            at = next_occurrence(task["repeat"], now)
            if at is None:
                return None, E_TZ
            task["trigger"]["at"] = at
        elif task["trigger"]["kind"] == "at" and task["trigger"]["at"] <= now:
            return None, E_PAST
        _arm(task, lambda _provider: entry)
        _stamp_edit(task, now, ["resumed"])
        save_store(store)
    return task, None


def add_task(path, task, now):
    """flock { load → duplicate checks (same id, or same fingerprint
    within 60 s) → append → save } → (task|None, error|None). No push on
    add: the user just created the task on the phone — TASK WAITING only
    fires later, from tick(), when an `at` task comes due but the provider
    is exhausted."""
    with _locked(path + ".lock"):
        store, err = load_store(path, now=now)
        if err:
            return None, err
        for t in store["tasks"]:
            if t.get("id") == task["id"]:
                return None, E_DUPLICATE
            if (t.get("fingerprint") == task["fingerprint"]
                    and now - (t.get("created_at") or 0) < FINGERPRINT_WINDOW):
                return None, E_DUPLICATE
        store["tasks"].append(task)
        save_store(store)
    return task, None


def cancel_task(path, task_id, now):
    """(cancelled|None, error|None). RUNNING is refused per contract;
    terminal states are immutable."""
    with _locked(path + ".lock"):
        store, err = load_store(path, now=now)
        if err:
            return None, err
        task = _find(store["tasks"], task_id)
        if task is None:
            return None, E_NO_TASK
        if task["state"] == RUNNING:
            return None, E_RUNNING
        if task["state"] in TERMINAL:
            return None, E_FINISHED
        # cancelling a series stops future occurrences; a run already on
        # its way is its own task and keeps its own outcome
        task["state"] = CANCELLED
        task["finished_at"] = int(now)
        save_store(store)
    return task, None


def get_task(path, task_id):
    """(full task|None, error|None) — the only reader that returns the
    prompt (schedule show)."""
    with _locked(path + ".lock"):
        store, err = load_store(path)
        if err:
            return None, err
        task = _find(store["tasks"], task_id)
    if task is None:
        return None, E_NO_TASK
    return task, None


def list_tasks(path):
    """(tasks, error|None) — raw rows; callers project (never the prompt)."""
    with _locked(path + ".lock"):
        store, err = load_store(path)
        if err:
            return None, err
        tasks = list(store["tasks"])
    tasks.sort(key=_recency_key, reverse=True)
    return tasks, None


def _find(tasks, task_id):
    for t in tasks:
        if t.get("id") == task_id:
            return t
    return None


def _recency_key(t):
    live = 0 if t.get("state") in TERMINAL else 1
    return (live, t.get("created_at") or 0, t.get("finished_at") or 0)


# ---------------------------------------------------------------- tick
def launch_name(task):
    """The herdr agent/tab name for a task: deterministic from its id."""
    return "tendril-" + str(task.get("id", "")).split("-")[-1]


def _capacity_of(capacity, provider):
    if capacity is None or not provider:
        return None
    try:
        entry = capacity(provider)
    except Exception:
        return None
    return entry if isinstance(entry, dict) else None


def _reset_target(entry):
    """(resets_at|None, kind|None, limited): the renewal ON RESET waits for.

    limited - a quota is used up now. Every used-up window has to renew before
    anything runs, so it is the LAST of theirs; a window with allowance left
    is never waited for. When the provider says it is used up but no window
    says which one, the last reported reset is the safe answer.
    not limited - nothing holds the provider back: the NEXT reported reset,
    or the last one when the provider's state cannot be judged at all.
    A tool-call allowance never limits prompts and is no candidate."""
    def last(ws):
        return max(ws, key=lambda w: w["resets_at"]) if ws else None
    windows = [w for w in (entry or {}).get("windows") or []
               if isinstance(w, dict) and w.get("measure") != "tool_calls"]
    timed = [w for w in windows if isinstance(w.get("resets_at"), int)
             and not isinstance(w.get("resets_at"), bool)]
    state = (entry or {}).get("state")

    def used_up(w):
        pct = w.get("used_pct")
        if pct is None:                       # the active-429 window
            return state == "exhausted"
        return pct >= USED_UP_PCT
    spent = [w for w in windows if used_up(w)]
    limited = bool(spent) or state == "exhausted"
    if spent:
        pick = last([w for w in timed if used_up(w)])
    elif limited or state not in USABLE:
        pick = last(timed)
    else:
        pick = min(timed, key=lambda w: w["resets_at"]) if timed else None
    if pick is None:
        return None, None, limited
    return pick["resets_at"], pick.get("kind"), limited


def _await_reset(task, target):
    """Write down which renewal an ON RESET task waits for."""
    task["resets_at"], task["reset_kind"], task["reset_limited"] = target
    task["due_at"] = task["resets_at"]


def _notify(notifier, task, kind):
    """TASK STARTED / TASK WAITING / TASK FAILED — exactly once per
    transition, gated on the persisted notified set."""
    if notifier is None:
        return
    slot = task.setdefault("notified", {})
    if slot.get(kind):
        return
    slot[kind] = True
    try:
        notifier(kind, task)
    except Exception:
        pass                                  # a push must never fail a tick


def _transition(task, old, new, now, failure=None):
    task["state"] = new
    if failure is not None:
        task["failure"] = failure
    if new == RUNNING:
        task["started_at"] = int(now)
    if new in TERMINAL:
        task["finished_at"] = int(now)
    return {"id": task["id"], "from": old, "to": new, "at": int(now)}


def _queued_tick(task, now, capacity):
    trig = task.get("trigger") or {}
    at = trig.get("at")
    if isinstance(at, bool) or not isinstance(at, (int, float)) or now < at:
        return None
    entry = _capacity_of(capacity, trig.get("provider"))
    if entry and entry.get("state") == "exhausted":
        return _transition(task, task["state"], WAITING_FOR_CAPACITY, now)
    return _transition(task, task["state"], READY, now)


def _renewed_early(task, entry, resets):
    """The used-up window this task waits for has allowance again AND a new
    period (a later reset, or none started yet). Allowance that merely comes
    back inside the same period is what CAPACITY is for, not a reset."""
    if not task.get("reset_limited") or not task.get("reset_kind"):
        return False
    for w in entry.get("windows") or []:
        if isinstance(w, dict) and w.get("kind") == task["reset_kind"] \
                and w.get("measure") != "tool_calls" \
                and w.get("used_pct") is not None:
            r = w.get("resets_at")
            return r is None or r > resets + RESET_JITTER_S
    return False


def _confirms(task, entry, resets):
    """The provider reports usable capacity, from a reading that knows of the
    renewal: it was taken after it, or shows the window's new period. (A
    passed window is dropped from an older reading, whose remaining windows
    would look usable without saying anything about this one.)"""
    if not entry or entry.get("state") not in USABLE:
        return False
    if (entry.get("observed_at") or 0) >= resets:
        return True
    return any(isinstance(w, dict) and w.get("kind") == task.get("reset_kind")
               and (w.get("resets_at") is None or w["resets_at"] > resets)
               for w in entry.get("windows") or [])


def _reset_tick(task, now, capacity):
    """ON RESET: the limiting quota renews, THEN the provider confirms usable
    capacity, then it runs - once. Until the renewal the target follows what
    the provider reports; after it, only a used-up quota can move it on (the
    renewed window's own next reset must not, or it would never run)."""
    provider = (task.get("trigger") or {}).get("provider")
    entry = _capacity_of(capacity, provider)
    resets = task.get("resets_at")
    if not isinstance(resets, int):           # hand-edited store: arm again
        task["state"] = WAITING_FOR_CAPACITY
        return None
    target = _reset_target(entry)
    if now < resets:
        if target[2] is False and entry and entry.get("state") in USABLE \
                and task.get("reset_limited"):
            if not _renewed_early(task, entry, resets):
                return None                   # room, but no reset: keep waiting
            task["resets_at"] = task["due_at"] = int(now)
            return _transition(task, task["state"], READY, now)
        if target[0] is not None and target[0] > now \
                and (target[2] or entry.get("state") in USABLE):
            _await_reset(task, target)
        return None
    if target[2]:                             # still, or again, used up
        if target[0] is not None and target[0] > now:
            _await_reset(task, target)
        task.pop("reason", None)
        return None
    if _confirms(task, entry, resets):
        task.pop("reason", None)
        return _transition(task, task["state"], READY, now)
    task["reason"] = "waiting for %s to confirm capacity" \
        % (provider or "")[:16]
    return None


def _no_capacity_reason(provider):
    """Why a WAITING_FOR_CAPACITY task is not moving (safe phrase ≤ 60)."""
    return "%s does not report capacity to this host" % (provider or "")[:16]


def _unknown_reset_tick(task, now, entry):
    """ON RESET armed without a reset time. (handled, event|None): a used-up
    quota with allowance again has renewed; a reset time that turns up is
    waited for; usable capacity alone is NOT a reset and never runs it."""
    target = _reset_target(entry)
    if target[2]:
        task["reset_limited"] = True
    usable = bool(entry) and entry.get("state") in USABLE
    if usable and task.get("reset_limited") and not target[2]:
        return False, None                    # renewed: run it as usable
    if target[0] is not None and target[0] > now and (usable or target[2]):
        task.pop("reason", None)
        _await_reset(task, target)
        return True, _transition(task, task["state"], WAITING_FOR_RESET, now)
    if usable:
        task["reason"] = "%s reports no coming reset" % (
            (task.get("trigger") or {}).get("provider") or "")[:16]
        return True, None
    return False, None                        # used up or silent: as below


def _capacity_tick(task, now, capacity):
    entry = _capacity_of(capacity, (task.get("trigger") or {}).get("provider"))
    if (task.get("trigger") or {}).get("kind") == "on_reset":
        handled, ev = _unknown_reset_tick(task, now, entry)
        if handled:
            return ev
    if entry and entry.get("state") in USABLE:
        task.pop("reason", None)              # moving again
        return _transition(task, task["state"], READY, now)
    if entry and entry.get("state") == "exhausted":
        task.pop("reason", None)              # reported: exhaustion says why
        return None
    # no sample or unknown state → carry the reason for the phone's
    # "why isn't this moving" line; cleared as soon as a sample arrives
    provider = (task.get("trigger") or {}).get("provider") or ""
    task["reason"] = _no_capacity_reason(provider) if provider else None
    return None


def _snap_predates_launch(task, snap):
    """D-W51-01: a snapshot taken before this task's launch was accepted
    knows nothing about it — a missing or idle pane in it is no evidence
    that the session ended. Unstamped snapshots/tasks are judged as before."""
    taken, launched = snap.get(TAKEN_AT), task.get("launched_at")
    if not isinstance(taken, (int, float)) \
            or not isinstance(launched, (int, float)):
        return False
    # a snapshot can only trail a launch by the time one tick takes; any
    # larger gap means the clock was set back, not that it is old
    return 0 < launched - taken <= OVERLAP_MAX_S


def _running_tick(task, now, snap):
    """Crash/finish dispositions for RUNNING tasks. No snapshot → no
    evidence, leave alone. A pane the launcher never recorded and that
    nothing can match is a crash → FAILED `interrupted` (never
    relaunched). A recorded pane that is gone → DONE `session ended`."""
    if not isinstance(snap, dict) or _snap_predates_launch(task, snap):
        return None
    panes = [p for p in (snap.get("panes") or []) if isinstance(p, dict)]
    pane_id = task.get("pane_id")
    if pane_id:
        for p in panes:
            if p.get("pane_id") == pane_id:
                if p.get("agent_status") in ("done", "idle"):
                    return _transition(task, task["state"], DONE, now)
                return None                   # working/blocked/unknown: still going
        return _transition(task, task["state"], DONE, now, failure="session ended")
    return _transition(task, task["state"], FAILED, now, failure="interrupted")


def run_id_of(series_id, occurrence):
    """One id per (series, occurrence) for ever: the duplicate guard."""
    day = time.strftime("%Y%m%d", time.gmtime(occurrence))
    return "t-%s-%s" % (day, hashlib.sha256(
        ("%s@%d" % (series_id, occurrence)).encode("ascii")).hexdigest()[:8])


def _record_skip(series, due, now, reason):
    """Write down that `due` never ran. A long outage misses more than `due`:
    `count` and `through` say how many and up to which. Misses that follow one
    another for one reason are one entry, so a night of them does not push
    the week before out of the list. `last_skip` stays what it always was."""
    rule, through, count = series["repeat"], due, 1
    if rule.get("every") == "interval":       # counted, not walked
        step = rule["minutes"] * 60
        count += max(0, int(now - due) // step)
        through += (count - 1) * step
    while rule.get("every") != "interval":
        at = next_occurrence(rule, through)
        if at is None or at > now:
            break
        through, count = at, count + 1
    skips = [s for s in series.get("skips") or [] if isinstance(s, dict)]
    last = skips[-1] if skips else None
    if last and last.get("reason") == reason and next_occurrence(
            rule, last.get("through", last["at"])) == due:
        last["through"] = through
        last["count"] = last.get("count", 1) + count
    else:
        entry = {"at": due, "reason": reason}
        if count > 1:
            entry.update(through=through, count=count)
        skips.append(entry)
    series["skips"] = skips[-SERIES_SKIPS_KEPT:]
    series["last_skip"] = {"at": due, "reason": reason}


def _series_tick(series, tasks, now):
    """Advance one armed series. Returns the run to append, or None. The
    caller persists the run and the moved due_at together."""
    rule = series["repeat"]
    due = series.get("due_at")
    upcoming = next_occurrence(rule, now)
    if upcoming is None:
        return None                           # zone data vanished: hold
    if not isinstance(due, (int, float)) or due > upcoming:
        # the clock was set back (or the row is damaged): re-aim. The run id
        # below still refuses any occurrence that already ran.
        series["due_at"] = series["trigger"]["at"] = due = upcoming
        if series.get("skips"):               # what a wrong clock "missed" was not
            series["skips"] = [s for s in series["skips"]
                               if s.get("through", s["at"]) <= now]
    if now < due:
        return None
    due = int(due)
    series["due_at"] = series["trigger"]["at"] = upcoming

    rid = run_id_of(series["id"], due)
    if any(t.get("id") == rid for t in tasks):
        return None                           # this occurrence already ran
    grace = REPEAT_GRACE_S
    if rule["every"] == "interval":
        grace = min(grace, rule["minutes"] * 60)
    if now - due > grace:
        _record_skip(series, due, now, "the host was not running")
        return None
    if any(t.get("series") == series["id"] and t.get("state") not in TERMINAL
           for t in tasks if isinstance(t, dict)):
        _record_skip(series, due, now, "the previous run was still active")
        return None
    run = {k: copy.deepcopy(series[k]) for k in (
        "title", "prompt", "workspace", "workspace_label", "harness",
        "target", "fingerprint") if k in series}
    trigger = {"kind": "at", "at": due}
    if (series["trigger"] or {}).get("provider"):
        trigger["provider"] = series["trigger"]["provider"]
    run.update({
        "id": rid, "trigger": trigger, "state": QUEUED, "due_at": due,
        "created_at": int(now), "started_at": None, "finished_at": None,
        "pane_id": None, "failure": None, "launch_token": None,
        "notified": {}, "resets_at": None, "rev": 1,
        "series": series["id"], "occurrence": due})
    series["last_run"] = rid
    return run


def _prune_runs(tasks):
    """Bound a series' finished runs (its prompts are copies); every other
    task's history is untouched. Newest kept."""
    by = {}
    for t in tasks:
        if isinstance(t, dict) and t.get("series") \
                and t.get("state") in TERMINAL:
            by.setdefault(t["series"], []).append(t)
    drop = set()
    for runs in by.values():
        runs.sort(key=lambda t: t.get("occurrence") or 0, reverse=True)
        drop.update(id(t) for t in runs[SERIES_RUNS_KEPT:])
    if drop:
        tasks[:] = [t for t in tasks if id(t) not in drop]


def _pane_row(snap, pane_id):
    """The herdr snapshot row for one pane id (its agent facts ride on
    the pane rows), or None."""
    if not isinstance(snap, dict) or not pane_id:
        return None
    for rows in (snap.get("panes"), snap.get("agents")):
        for p in rows or []:
            if isinstance(p, dict) and p.get("pane_id") == pane_id:
                return p
    return None


def _target_of(task):
    t = task.get("target")
    return t if isinstance(t, dict) and t.get("kind") == TARGET_EXISTING \
        else None


def _existing_gate(task, now, snap, started_at_of=None):
    """§7.3 launch gate for an existing-session target. Returns "go",
    "defer", or a FAILED phrase. The pane must still exist in the task's
    workspace hosting that harness, and (when the add pinned
    agent_started_at) the same agent must still sit there — pane-id reuse
    ⇒ `session changed`. The agent must be idle/done to dispatch:
    working ⇒ the task stays READY and is retried each tick for ≤ 15 min
    then `session busy`; herdr blocked ⇒ never dispatched, same bound,
    then `session needs input`."""
    target = _target_of(task)
    row = _pane_row(snap, target.get("pane"))
    if row is None or str(row.get("agent") or "").lower() \
            != target.get("harness"):
        return E_SESSION_CHANGED
    ws = row.get("workspace_id")
    if ws is not None and ws != task.get("workspace"):
        return E_SESSION_CHANGED
    pinned = target.get("agent_started_at")
    if isinstance(pinned, int) and started_at_of is not None:
        try:
            cur = started_at_of(row)
        except Exception:
            cur = None
        if isinstance(cur, (int, float)) and int(cur) != pinned:
            return E_SESSION_CHANGED
    st = row.get("agent_status")
    if st in ("idle", "done"):
        return "go"
    since = task.get("target_wait_since")
    if not isinstance(since, (int, float)):
        task["target_wait_since"] = int(now)
        return "defer"
    if now - since < EXISTING_WAIT_MAX_S:
        return "defer"
    return E_SESSION_INPUT if st == "blocked" else E_SESSION_BUSY


def reconcile(path, now, snap):
    """§7.3 snapshot-side latency reconcile for RUNNING tasks: pane gone
    ⇒ DONE `session ended`; the pane's agent idle/done after the task's
    dispatch (started_at set) ⇒ DONE. Persisted under a NON-blocking
    flock — when the tick holds the lock the reconcile is skipped whole
    (the 30 s tick stays authoritative). Never launches, never fails a
    task, never raises. Returns the number of transitions."""
    n = 0
    if not isinstance(snap, dict):
        return n
    try:
        with _locked(path + ".lock", blocking=False):
            store, err = load_store(path, now=now)
            if err:
                return 0
            for task in store["tasks"]:
                if not isinstance(task, dict):
                    continue
                if task.get("state") != RUNNING or not task.get("pane_id") \
                        or not task.get("started_at") \
                        or _snap_predates_launch(task, snap):
                    continue                    # tick owns every other call
                row = _pane_row(snap, task["pane_id"])
                if row is None:
                    _transition(task, RUNNING, DONE, now,
                                failure="session ended")
                    n += 1
                elif row.get("agent_status") in ("done", "idle"):
                    _transition(task, RUNNING, DONE, now)
                    n += 1
            if n:
                save_store(store)
    except (BlockingIOError, OSError):
        pass                                    # lock busy (or locked dir):
    except Exception:
        pass                                    # never fail a snapshot
    return n


def tick(store, now, snap, capacity, launcher, notifier,
         started_at_of=None):
    """One scheduler pass over the loaded store. Transitions first, then a
    single atomic persist (READY tasks go to disk as RUNNING + launch_token
    — contract's fsync-before-launch point), and only then the launches.
    Returns the list of transition events. Caller must hold the store's
    flock (run_tick does)."""
    events = []
    launches = []
    taken_panes = set()       # existing panes this very pass dispatches to
    for task in store.get("tasks", []):
        if not isinstance(task, dict):
            continue
        st = task.get("state")
        if st in TERMINAL or st == PAUSED:
            continue                          # immutable / held by the user
        if task.get("repeat"):
            run = _series_tick(task, store["tasks"], now)
            if run is not None:
                # joins this same pass; persisted together with the series'
                # new due_at before anything launches
                store["tasks"].append(run)
            continue
        if st == RUNNING:
            ev = _running_tick(task, now, snap)
        elif st == QUEUED:
            ev = _queued_tick(task, now, capacity)
        elif st == WAITING_FOR_RESET:
            ev = _reset_tick(task, now, capacity)
        elif st == WAITING_FOR_CAPACITY:
            ev = _capacity_tick(task, now, capacity)
        else:
            ev = None
        if ev:
            ev["from"] = st
            events.append(ev)
            if st == QUEUED and task["state"] == WAITING_FOR_CAPACITY:
                # TASK WAITING: the `at` task came due but the provider is
                # exhausted — exactly once per task via the notified gate.
                # (Adding a task never pushes: the user just created it.)
                _notify(notifier, task, "waiting")
        if task.get("state") == READY:
            task.pop("reason", None)          # no longer stuck on capacity
            if _target_of(task) is not None:
                verdict = _existing_gate(task, now, snap, started_at_of)
                if verdict == "defer":
                    continue
                if verdict != "go":            # a FAILED phrase (§7.3)
                    task["state"] = FAILED
                    task["failure"] = verdict
                    task["finished_at"] = int(now)
                    events.append({"id": task["id"], "from": READY,
                                   "to": FAILED, "at": int(now),
                                   "failure": verdict})
                    _notify(notifier, task, "failed")
                    continue
                if _target_of(task).get("pane") in taken_panes:
                    continue                  # one prompt per pane per pass
                taken_panes.add(_target_of(task).get("pane"))
                task.pop("target_wait_since", None)
            task["launch_token"] = uuid.uuid4().hex
            events.append(_transition(task, READY, RUNNING, now))
            launches.append(task)
    _prune_runs(store["tasks"])
    save_store(store)                         # RUNNING + tokens on disk FIRST
    for task in launches:
        ok, pane_id, err = _launch_one(launcher, task)
        if ok:
            task["pane_id"] = pane_id
            task["launched_at"] = time.time()  # the launcher has its proof
            _notify(notifier, task, "started")
        else:
            task["state"] = FAILED
            task["failure"] = err
            task["finished_at"] = int(now)
            events.append({"id": task["id"], "from": RUNNING, "to": FAILED,
                           "at": int(now), "failure": err})
            _notify(notifier, task, "failed")
        save_store(store)
    return events


def _launch_one(launcher, task):
    """(ok, pane_id, safe_failure_phrase). The launcher is host-supplied
    (remote-agents' argv sequence); it must never be able to crash the
    tick, and only contract phrases survive."""
    if launcher is None:
        return False, None, "launch refused"
    try:
        ok, pane_id, err = launcher(task)
    except Exception:
        return False, None, "launch refused"
    if ok:
        if isinstance(pane_id, str) and PANE_RE.match(pane_id):
            return True, pane_id, None
        return False, None, "launch refused"
    return False, None, (err if err in LAUNCH_PHRASES else "launch refused")


def run_tick(path, now=None, snap=None, capacity=None, launcher=None,
             notifier=None, started_at_of=None):
    """The flock-serialized entry point (one tick at a time per host).
    (summary|None, error|None); a corrupt/quarantined store refuses here.
    `snap` may be a callable: it is then taken INSIDE the lock, so a tick
    that waited for an overlapping one never judges — or dispatches — from
    the world as it was before that tick's launches (D-W51-01)."""
    with _locked(path + ".lock"):
        if callable(snap):
            snap = snap()
            if snap is None:
                return None, E_NO_HERDR
        now = time.time() if now is None else now
        store, err = load_store(path, now=now)
        if err:
            return None, err
        events = tick(store, now, snap, capacity, launcher, notifier,
                      started_at_of=started_at_of)
    return {"tick": {"at": int(now), "launched": sum(
        1 for e in events if e["to"] == RUNNING), "transitions": len(events)},
        "events": events}, None


# ---------------------------------------------------------------- snapshot
def project(task):
    """Contract §1 task shape for snapshot/list/add replies: never the
    prompt, fingerprint, launch_token or notified set. `reason` rides
    only on a WAITING_FOR_CAPACITY task whose provider reports nothing
    (the phone's 'why isn't this moving' line)."""
    out = {}
    for k in ("id", "title", "workspace", "workspace_label", "harness",
              "trigger", "state", "due_at", "created_at", "started_at",
              "finished_at", "pane_id", "failure", "rev", "updated_at",
              "repeat", "series", "occurrence", "last_run", "last_skip",
              "skips"):
        v = task.get(k)
        if v is None:
            continue
        out[k] = copy.deepcopy(v) if isinstance(v, (dict, list)) else v
    if isinstance(task.get("launched_at"), (int, float)):
        # the agent took the prompt: DELIVERY, distinct from the outcome
        out["delivered_at"] = int(task["launched_at"])
    out.setdefault("rev", 1)
    t = task.get("target")                    # §7.3: the kind word only
    if isinstance(t, dict) and t.get("kind") in (TARGET_NEW,
                                                 TARGET_EXISTING):
        out["target"] = t["kind"]
    if task.get("state") in (WAITING_FOR_CAPACITY, WAITING_FOR_RESET) \
            and task.get("reason"):
        out["reason"] = task["reason"]
    return out


def _section_tasks(tasks):
    live = [t for t in tasks if t.get("state") not in TERMINAL]
    done = [t for t in tasks if t.get("state") in TERMINAL]
    live.sort(key=lambda t: t.get("created_at") or 0, reverse=True)
    done.sort(key=lambda t: t.get("finished_at")
              or t.get("created_at") or 0, reverse=True)
    out = [project(t) for t in live[:SECTION_TASKS_MAX]]
    for t in done[:SECTION_TERMINAL_MAX]:
        if len(out) >= SECTION_TASKS_MAX:
            break
        out.append(project(t))
    return out


def snapshot_section(now=None, home=None, snap=None):
    """(section|None, "schedule") for the snapshot assembler — never
    raises, never contains prompt text. available is False when nothing drives
    the tick here (driven()) or the store refuses. When the
    caller passes the herdr snapshot it already fetched (snap=), RUNNING
    tasks are reconciled first under a non-blocking flock (§7.3 latency:
    DONE when the pane is idle/done after dispatch or gone) — the
    snapshot never launches and never blocks on the tick's lock."""
    try:
        now = time.time() if now is None else now
        _, path, _ = store_paths(home)
        if snap is not None:
            reconcile(path, now, snap)
        tasks, err = [], None
        if os.path.isfile(path):
            store, err = load_store(path, now=now, quarantine=False)
            if err is None:
                tasks = store["tasks"]
        ok = err is None and driven(home, now)
        # `features` (v0.3.3) names the edit verbs this host answers; an
        # older phone ignores it, an older host never sends it
        return {"available": ok, "features": list(FEATURES),
                "tz": host_zone(home),
                "driver": driver(home, now),
                # the list below is cut to the newest; this says of how many
                "finished": sum(1 for t in tasks
                                if t.get("state") in TERMINAL),
                "tasks": [] if err else _section_tasks(tasks)}, "schedule"
    except Exception:
        return None, "schedule"
