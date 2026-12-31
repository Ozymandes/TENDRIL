#!/usr/bin/env python3
"""tendril_titles — the session naming layer (DESIGN-FINAL-POLISH §11).

Titles are OPERATIONAL identity: the primary string every surface shows for
a session. The HOST resolves one title per session per snapshot and ships it
on the wire as additive optional fields `title` (sanitized, <= 48 chars) and
`title_source` — nothing else changes (CONTRACT-0.2.md §1/§8).

No cloud, no LLM, no off-machine transcript text: titles are derived
locally from metadata the harness already records, and they travel only
over the existing private host->phone link. A title is an AUTHORED /
LOCALLY-DERIVED token (<= 48 chars), never terminal content — which is what
keeps it allowed on the wire at all (CONTRACT §0 bans terminal titles and
raw prompt text; `terminal_title` is never read here).

Precedence (first that yields wins; resolve_agent is the one authority;
v0.3.2 — the `llm` level joins between scheduler and the deriver):
  1. herdr        the pane's explicit Herdr label (`herdr pane rename`),
                  KEPT AT TOP for explicit renames — with one demotion: a
                  label that equals the current manual rename is that
                  rename's MIRROR (the rename flow echoes into herdr), so
                  the manual/native recency tie-break governs and a newer
                  harness-side rename is not silenced by the stale label.
                  Herdr labels carry no provenance and no timestamp (audit
                  §2.3), so an unexplained label still wins when nothing
                  contradicts it — "human typed this" is a TENDRIL
                  convention, never a herdr guarantee
  2. manual |     the MOST RECENT explicit human name: a TENDRIL rename
     native       (phone / host CLI) or the harness's own session name (Pi
                  `/name` / `--name`, Claude custom title)
  3. scheduler    title of the task that launched the pane
  4. llm          a model-generated name WITH provenance: the Pi-side
                  extension (tendril-auto-name) appends a tendril-title
                  marker {source:"llm"} beside each name it sets, and a
                  host-side naming job may write source:"llm" cache
                  entries. Below every human act, above the deterministic
                  deriver; manual/native names are never marked llm; a
                  --clear tombstone beats them like any other guess
  5. instruction  deterministic deriver on the first user turn
  6. workspace    "<workspace label> · <Harness>" fallback
  7. omit         the phone falls back to the harness name

Guesses are never names. Pi stores `/name` and an extension's
setSessionName() identically, and TENDRIL's pre-0.2.6 extension wrote its
own derived titles that way — so a heuristic fragment ("Is the absolute
path") reached the phone labelled as the user's own native name, outranked
everything and could never improve. That extension no longer names
sessions itself; it only delivers names the host queued (a phone rename,
a scheduled task title) and records a `tendril-title` provenance entry
beside each. Legacy stored guesses are recognised (looks_auto_named) and
re-derived. The level-5 salient-term summary is retired from session
naming: two co-occurring words are not evidence of what a session is
about — and since v0.3.2, cached `summary`-source entries are NOT SERVED
at all (_cache_valid treats them as invalid; a targeted `tendril naming
migrate` stamps them dv=0), so the "UI gdk4"-class fragments disappear on
the next resolve WITHOUT a DERIVER_VERSION bump.

Automatic model naming (v0.3.2, opt-in default OFF) lives inside the Pi
process: the vendored tendril-auto-name extension names on agent_settled
from a bounded conversation excerpt, marks every name it sets with the
tendril-title llm marker, and never renames a session a human named. The
host reader above ranks such names below every human act.

Stability: scheduler and instruction titles persist in
~/.local/state/tendril/session-titles.json (0600, keyed by the harness
session identity — transcript path or Claude UUID) and are not recomputed
while DERIVER_VERSION is unchanged; an improved deriver re-derives each
cached guess once. Pane reuse can never inherit a title: the cache is keyed
by the session identity, and every entry also stores the session's start
time — a mismatched start invalidates the entry. FORKED/CHILD SESSIONS
NEVER INHERIT A PARENT'S TITLE: cache keys are per-session identities,
backfill skips child layouts, the extensions refuse child sessions, and a
fork simply re-derives (or falls back) from its own first instruction.

Claude Code panes report agent_session {kind:"id", value:<uuid>} — no
local path. Their transcript is located under ~/.claude/projects/*/<uuid>.jsonl
(regular, under $HOME, bounded reads, mtime-memoized) and resolved through
the same precedence: native summary / custom title entry, else the first
meaningful user turn (meta, sidechain, command-wrapper and tool_result-only
entries are never instructions), else the salient-term summary — else the
workspace fallback, exactly as for Pi.
"""

import contextlib
import glob
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time

# --------------------------------------------------------------------------
# paths / storage

HOME = os.path.expanduser("~")
STATE_DIR = os.path.join(HOME, ".local", "state", "tendril")
CACHE_FILE = os.path.join(STATE_DIR, "session-titles.json")
PENDING_FILE = os.path.join(STATE_DIR, "pending-titles.json")
NAMES_NAME = "session-names.json"       # beside the cache: names read so far, per session
PI_SESSIONS_DIR = os.path.join(HOME, ".pi", "agent", "sessions")

CACHE_SCHEMA = 1
PENDING_SCHEMA = 1
PENDING_TTL_S = 600                     # a pending native rename expires
PENDING_CAP = 256                       # one entry per pane; 128 launches at once fit

WIRE_TITLE_CAP = 48                     # contract: `title` <= 48 chars
DERIVE_CAP = 32                         # §11 level-4 cap
EVIDENCE_CAP = 40                       # a title read off a heading, a brief or a question
FIRST_TURNS = 4                         # "hi" first, the task second: turns read for evidence
CHILD_TASK_CAP = 24                     # the short task label after the role

RESOLVE_BUDGET_S = 1.5                  # whole-snapshot title budget
RESOLVE_HARD_S = 3.0                    # and for those that have no title yet

SOURCES = ("manual", "herdr", "native", "scheduler", "llm", "instruction",
           "summary", "workspace")
# Sources whose title is a deterministic GUESS (cached per deriver version).
# `llm` is deliberately NOT here: its provenance is the tendril-title
# marker / the entry's own source field, it is never re-derived by a
# deriver bump, and cleared tombstones beat it like every other guess.
DERIVED_SOURCES = ("instruction", "summary")
# Bump whenever derive_title's output can change for the same input: every
# cached derived title re-derives once under the new rules (v2: questions,
# path-first statements and verb-only commands no longer derive; the
# summary level is retired from session naming).
DERIVER_VERSION = 2                     # evidence titles (v0.3.5) only fill gaps: no bump
# The Pi custom entry TENDRIL's extension appends beside a name it applied
# (`{"source": "manual"|"scheduler", "name": ...}`) — provenance Pi's own
# session_info entry cannot carry.
TITLE_MARKER = "tendril-title"

# The scheduler names agents `tendril-<id8>` (remote-agents _schedule_launcher);
# such a name is a routing token, NOT a native title — level 3 owns it.
SCHEDULER_NAME_RE = re.compile(r"^tendril-[0-9a-f]{8}$")
HASH_SUFFIX_RE = re.compile(r"-[0-9a-fA-F]{6,32}$")
PANE_RE = re.compile(r"^[A-Za-z0-9]+:[A-Za-z0-9]+$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                     r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
ISO_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt ](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))??"
    r"(?:[Zz]|([+-])(\d{2}):?(\d{2}))?$")

HEADER_BYTES = 4096
SCAN_WINDOW = 256 * 1024                # bounded transcript scan window
SCAN_MAX = 512 * 1024                   # hard per-file read cap
INSTRUCTION_CAP = 8192                  # per user turn fed to the deriver

# in-process mtime memo for bounded transcript reads within one process
_MEMO = {}                              # (path, mtime, kind) -> value
_MEMO_CAP = 512


def _memo_get(key):
    if len(_MEMO) > _MEMO_CAP:
        _MEMO.clear()
    return _MEMO.get(key)


def _memo_put(key, value):
    if len(_MEMO) > _MEMO_CAP:
        _MEMO.clear()
    _MEMO[key] = value
    return value


# --------------------------------------------------------------------------
# wire sanitization


def sanitize_title(v, cap=WIRE_TITLE_CAP):
    """Wire-safe title: control chars stripped, whitespace collapsed,
    trimmed, capped. None for non-strings and empty results."""
    if not isinstance(v, str):
        return None
    out = []
    pending = False
    for ch in v:
        if ch.isspace() or ch == "\u00a0":
            pending = bool(out)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F or 0x80 <= ord(ch) <= 0x9F \
                or 0x202A <= ord(ch) <= 0x202E or 0x2066 <= ord(ch) <= 0x2069:
            continue                        # C0/C1 + bidi controls: stripped
        else:
            if pending and out:
                out.append(" ")
            pending = False
            out.append(ch)
        if len(out) >= cap:
            break
    s = "".join(out)[:cap].strip()
    return s or None


# --------------------------------------------------------------------------
# the deterministic deriver (levels 4-5) — kept in lockstep with
# pi/tendril-session-title.ts; bin/title-vectors.json is the shared contract.

_BANNED = {
    "coding task", "general session", "pi agent", "new session", "help",
    "hi", "hello", "hey", "yo", "session", "task", "coding", "continue",
    "done", "ok", "okay", "yes", "no", "test", "testing", "prompt",
    "assistant", "agent", "the task", "my task", "greetings", "howdy",
}
_GREETING_RE = re.compile(
    r"^(hi+|hello+|hey+|yo+|howdy|greetings|good (morning|afternoon|"
    r"evening|day))\b", re.IGNORECASE)

# ---------------------------------------------------------------- casings
# Emphasis caps in prose (THE, ONLY, FAST, DISK, DEMO…) are NOT identity.
# A token keeps its written form only when it is a KNOWN acronym/product
# token, carries a digit (RC2, GLM-5.3, S21), or is internal-CamelCase
# (Z.AI, GitHub, iOS). Everything else sentence-cases; when unsure, sentence
# case. Map is lowercase key → canonical display.
_ACRONYMS = {
    "live": "LIVE", "rc2": "RC2", "ui": "UI", "ux": "UX", "api": "API",
    "ca": "CA", "cli": "CLI", "mcp": "MCP", "pr": "PR", "qa": "QA",
    "glm": "GLM", "apk": "APK", "s21": "S21", "ntfy": "ntfy",
    "z.ai": "Z.AI", "pi": "Pi", "herdr": "Herdr", "tendril": "Tendril",
    "omarchy": "Omarchy", "android": "Android",
}
# product/surface words alone are never a title ("Tendril LINK", "Pi")
_PRODUCT_WORDS = frozenset(
    "tendril link pi herdr live omarchy android glm z.ai codex claude "
    "arch linux macos windows ui".split())

def _early_be_clause(clause):
    """Narration ("Claude opus is the sole reviewer"): a bare is/are within
    the first few words is a statement, never a topic. Case-insensitive —
    a capitalised head ("Is the absolute path …") is the same narration."""
    return bool(re.match(r"^[a-zA-Z0-9' .\-]{0,40}\b(is|are|was|were)\b",
                         clause, re.IGNORECASE))


# A surviving prose head that is an auxiliary or a wh-word opens a QUESTION
# or a statement ("Is the absolute path …", "Can you check …", "What does
# …"), never a topic. Judged AFTER noise tokens (paths, ids, urls) drop: a
# prompt that begins "/home/x/repo is the absolute path" must not surface
# "Is the absolute path" once the path falls away.
_LEAD_AUX = frozenset("""
is are was were am be been do does did can could should would will shall
may might must has have had what why how where when which who whom whose
isn't aren't wasn't weren't don't doesn't didn't can't couldn't shouldn't
wouldn't won't
""".split())


def _is_camel(tok):
    return any(ch.islower() for ch in tok) \
        and any(ch.isupper() for ch in tok[1:])

def _normalize_word(w, first=False):
    """One word of a finished candidate: allowlist/digit/CamelCase keep
    their written form, everything else sentence-cases. A hyphenated token
    whose suffix segments are single letters is a designation ("Wave-A"):
    the suffixes stay uppercase, the head follows the first/mid rule."""
    key = w.lower()
    if key in _ACRONYMS:
        return _ACRONYMS[key]
    segs = w.split("-")
    if len(segs) > 1 and all(
            len(s) == 1 and s.isalpha() for s in segs[1:]):
        head = segs[0][:1].upper() + segs[0][1:].lower() if first \
            else segs[0].lower()
        return "-".join([head] + [s.upper() for s in segs[1:]])
    if any(ch.isdigit() for ch in w) or _is_camel(w):
        return w
    if first:
        return w[:1].upper() + w[1:].lower()
    return w.lower()

# ------------------------------------------------------------- tail back-off
# A title never ENDS on a function word, determiner, preposition, auxiliary,
# dangling adverb/adjective or a bare verb — a 32-char cut that lands there
# is a dangling clause. Back off to the last noun-like word; fewer than two
# meaningful words afterwards → fall through (None).
_TAIL_STOP = frozenset("""
to of the a an for with and or only is are be been being was were am in on at
by from into onto over under up down out off about as so that this these
those it its their our your my his her we they he she i you do does did done
has have had will would can could should shall may might must not no nor yes
ok okay run runs ran make makes making build building use uses used using
get gets getting go goes going work works working act acts act open opens
opened opening close start starts started stop stops stopped launch launches
launched configure configures configured install installs installed initialize initializes initialized download implement implements implementing integrate integrates integrated migrate migrated deploy deploys deployed add adds adding remove removes removing update updates
updating create creates creating delete write writes writing read reads
reading send send check checking verify verify test tests testing try trying
move copy keep let know think see look feel seem exist exists existed help
need needs want take takes give find tell ask say said come comes came
become becomes became leave leaves put mean means meant stay stays remain
remains happen happens happened begin begins began begin end ends ended
continue continues continued finish finishes finished complete completes
completed fail fails failed latest authoritative current important new own
same other more most very first last next each every all any some then now
here there please exactly verbatim yet still also both per via after before
between during without within across against among around behind below above
near since until toward towards upon while if because than when what which
who whom whose where why how least itself themselves myself yourself
final already
""".split())
_ADJ_TAIL_RE = re.compile(
    r"(ive|ful|ous|less|able|ible)$"        # authoritative, meaningful…
    r"|ed$"                                  # coordinated, integrated…
    r"|ing$"                                 # containing, running…
    r"|ly$")                                 # fully, exactly…
_ED_NOUNS = frozenset({"changed", "field", "content", "ground", "sound",
                       "thing", "king", "ring", "spring", "warning",
                       "family", "supply", "july", "ally", "rely"})

# ------------------------------------------------------- round-3 shape rules
# Negative instructions state a CONSTRAINT, never a topic ("Do not touch
# remote-agents"): the clause is skipped for the next qualifying one.
_NEGATIVE_CLAUSE_RE = re.compile(
    r"^(?:do not|don't|dont|never|avoid|stop|no)\b", re.IGNORECASE)
# a candidate never STARTS on a preposition ("With parallel capability …")
_LEAD_PREP = frozenset("""
with without within under over after before during between among amongst
across against around behind below beneath beside besides beyond despite
except inside outside through throughout toward towards until upon from
into onto off out up down near since via per at by in of on to for about
amid along
""".split())
_LEAD_ARTICLE = frozenset({"the", "a", "an"})
# "… to/into/from the <noun>" location tails are a direction, not a topic
_LOC_PREPS = frozenset({"to", "into", "from"})
_LOC_DET = frozenset({"the", "a", "an", "his", "her", "my", "your", "our",
                      "their", "its", "this", "that"})
# vague modifiers carry no identity; a verb-led candidate whose only object
# is vague-plus-generic-or-product is a weak fragment ("Open the pdf",
# "Locate the real local Tendril"), never a title
_VAGUE_MODS = frozenset(
    "real actual local remote current new whole entire full proper simple "
    "quick single one two some various own same other".split())
# generic nouns are never the lone object of a verb-led title, and never a
# summary term ("Result sentence", "Seconds agent", "Open the pdf")
_GENERIC_NOUNS = frozenset("""
result results sentence sentences word words composition compositions
second seconds agent agents prompt prompts truth truths adapter adapters
file files output outputs error errors pdf pdfs thing things stuff
worktree worktrees repo repos repository repositories directory directories
folder folders
""".split())
# bare verbs for the round-3 shapes: three in a row ("Locate inspect
# synchronize") and verb-led weak objects
_TITLE_VERBS = frozenset("""
open close locate inspect synchronize synchronise rename copy move run fix
update make build use get go work start stop launch add remove create delete
write read send check verify test try finalize finalise prepare merge
complete finish restore audit install integrate migrate deploy configure
initialize initialise implement refactor execute
""".split())
# internal-CamelCase product names stay salient summary terms; any other
# CamelCase token is a code identifier ("MouseArea", "AgentReach"), never one
_PRODUCT_CAMEL = frozenset({"github", "gitlab", "postgresql"})
# version/number-suffixed tokens ("Prompt-2", "-v1.0", "GLM-5.3") are build
# artefacts, never summary terms
_VERSION_SUFFIX_RE = re.compile(r"[-._]v?\d")


def _verb_stem_ok(lw):
    if lw in _TITLE_VERBS:
        return True
    for suf in ("ies", "es", "s", "ing", "ed"):
        if not lw.endswith(suf):
            continue
        stem = lw[:-len(suf)]
        if stem in _TITLE_VERBS:
            return True
        if suf == "ies" and stem + "y" in _TITLE_VERBS:
            return True
        if suf in ("es", "s") and stem + "e" in _TITLE_VERBS:
            return True
        if suf == "ing" and (stem + "e" in _TITLE_VERBS
                             or (len(stem) >= 3 and stem[-1] == stem[-2]
                                 and stem[:-1] in _TITLE_VERBS)):
            return True
        if suf == "ed" and (stem + "e" in _TITLE_VERBS
                            or (len(stem) >= 3 and stem[-1] == stem[-2]
                                and stem[:-1] in _TITLE_VERBS)):
            return True
        return False
    return False


def _is_verb(w):
    lw = w.lower().strip(".,;:!?()[]{}\"'")
    return bool(lw) and _verb_stem_ok(lw)


def _is_gerund(w):
    """A leading gerund narrates an activity ("Running Pi update results");
    only gerunds of KNOWN verbs count — unknown -ing words may be nouns."""
    lw = w.lower().strip(".,;:!?()[]{}\"'")
    if not lw.endswith("ing") or len(lw) < 6:
        return False
    stem = lw[:-3]
    return stem in _TITLE_VERBS or stem + "e" in _TITLE_VERBS \
        or (len(stem) >= 3 and stem[-1] == stem[-2]
            and stem[:-1] in _TITLE_VERBS)


def _generic_term(tok):
    """True when any hyphen/plus segment of the token is a generic noun
    ("GPU-adapter" → adapter)."""
    return any(p in _GENERIC_NOUNS for p in re.split(r"[-+]", tok.lower()))


def _tail_nounlike(words, allow_ing_tail=False):
    """True when the LAST word can end a title (noun-like / product token).
    Summaries allow -ing tails: their gerunds are salient topics
    ("Herdr flapping"), where an instruction cut's would dangle."""
    if not words:
        return False
    w = words[-1]
    lw = w.lower().strip(".,;:!?()[]{}\"'")
    if not lw:
        return False
    if lw in _TAIL_STOP:
        return False
    if lw in _ED_NOUNS:
        return True
    if lw.endswith("-quality"):
        return False
    if allow_ing_tail and lw.endswith("ing"):
        return True
    if _ADJ_TAIL_RE.search(lw) and len(lw) >= 5:
        return False
    return True

# --------------------------------------------------------- boilerplate lines
# Openers whose line is orchestration/cert/protocol scaffolding, never a
# topic: those sessions fall through to summary/workspace.
_SKIP_LINE_RES = (
    re.compile(r"^this (is|machine|session)\b", re.IGNORECASE),
    re.compile(r"^we (are|'re|will be)\b", re.IGNORECASE),
    re.compile(r"^i want this\b", re.IGNORECASE),
    # meta-statement ("The engine is real") — narration, never a topic
    re.compile(r"^the [a-z' ]{0,40}\b(is|are|was|were)\b", re.IGNORECASE),
    re.compile(r"^(wait|sleep)\b", re.IGNORECASE),
    re.compile(r"^repository root\b", re.IGNORECASE),
    re.compile(r"^this session exists\b", re.IGNORECASE),
    re.compile(r"^we (are|'re|will be) now\b", re.IGNORECASE),
    re.compile(r"^we are now\b", re.IGNORECASE),
    re.compile(r"^important (current|:|update)\b", re.IGNORECASE),
    re.compile(r"^use (your|the) (shell|subagent) tool\b", re.IGNORECASE),
    re.compile(r"^current state\b", re.IGNORECASE),
    re.compile(r"^preflight only\b", re.IGNORECASE),
    re.compile(r"^reply (exactly|with exactly)\b", re.IGNORECASE),
    re.compile(r"^mcp error\b", re.IGNORECASE),
    re.compile(r"^error\s*:", re.IGNORECASE),
    re.compile(r"^traceback \(most recent call last\)", re.IGNORECASE),
    re.compile(r"^read\b.{1,64}\bfirst\b", re.IGNORECASE),
    # tool-invocation cert prompts ("Call z_ai_vision …",
    # "Use the zai-mcp-vision tool")
    re.compile(r"^call [a-z][a-z0-9]*_[a-z0-9_]+\b", re.IGNORECASE),
    re.compile(r"^use (your|the) [a-z0-9.-]+ tool\b", re.IGNORECASE),
    re.compile(r"^execute this\b", re.IGNORECASE),
    # first-person status narration ("Am on Omarchy arch linux")
    re.compile(r"^(am|i am|i'm)\b", re.IGNORECASE),
    re.compile(r"^on (omarchy|arch|linux|mac\b|macos)\b", re.IGNORECASE),
    re.compile(r"^(have|had) around\b", re.IGNORECASE),
    # "I have around one hour …", "I'm on Omarchy …" — status narration
    re.compile(r"^(i|you|we) (have|had) (around|about|only)\b", re.IGNORECASE),
    re.compile(r"^i[\u2019']?m\b", re.IGNORECASE),
    re.compile(r"^confirm that this\b", re.IGNORECASE),
    re.compile(r"^call (the )?[a-z0-9._-]+ tool\b", re.IGNORECASE),
    # bare tool-call cert prompts ("Call summarize …")
    re.compile(r"^call [a-z_]{3,}\b", re.IGNORECASE),
    re.compile(r"^current (time|git|state|directory|status|problem)\b",
               re.IGNORECASE),
    # orchestrator-brief section headers picked as "titles"
    re.compile(r"^(the )?(primary goal|outcome|most important (rule|thing)"
               r"|critical routing rule|system context|project root)\b",
               re.IGNORECASE),
)
# sentinel routing tokens: ALL-CAPS-WITH-DASHES(-OK) — a cert/session token,
# never a topic. LINE-skip needs >= 3 segments (TENDRIL-D10-LIVE-OK):
# single-dash heads ("ONE-DAY sprint") are emphasis caps, not sentinels.
_SENTINEL_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+$")
_SENTINEL_LINE_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+){2,}$")
# dates are never salient summary terms: Aug-30, 2026-10-04, 10/04, 2026
_DATE_TOKEN_RE = re.compile(
    r"^(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[-._]?[0-9]{1,2}$"
    r"|^\d{4}-\d{2}-\d{2}$|^\d{1,2}[/.-]\d{1,2}(?:[/.]\d{2,4})?$|^\d{4}$",
    re.IGNORECASE)
# verb/protocol words are never summary terms ("<Model> Running",
# "<sentinel> Reply" are banned shapes)
# lowercase hyphen/dot compounds with NO digits are role/file labels
# ("general-purpose", "phase-one-complete"), never topics
_LABEL_COMPOUND_RE = re.compile(r"^[a-z]+(?:[-._][a-z]+)+$")
_SUMMARY_STOP = frozenset(
    "running run runs ran reply replies replied respond responding answer "
    "answers answered output exactly verbatim please working waits waiting "
    "wait active idle done fail failed failing error errors start starts "
    "started starting stop stops stopped summary current state says said "
    "using use used try trying tried let lets new now things stuff works "
    "worked keep keeps kept going goes gone make makes made need needs "
    "wanted want thanks good great nice best better worse bad bash zsh shell tool tools subagent subagents sleep full true false launch launches launching one two return returns image images finish finishes finished taskdone containing including regarding involving project root "
       "request requests background hello already reference command commands "
       "task calls call summarize analysis visual through max word urls url "
       "create created sudo nothing something anything everything".split())
# machine role ids a harness assigns sessions: `general-purpose#20894abc`
_ROLE_ID_RE = re.compile(
    r"^([A-Za-z][A-Za-z0-9._-]{1,40})#[0-9a-fA-F]{6,8}$")
# bare harness role names a Pi session may be natively labelled with: a ROLE,
# never a title — they get the same role · label treatment as `<role>#<id8>`
_ROLE_ONLY = frozenset({"explore", "plan", "general purpose",
                        "general-purpose"})
# label prefixes that STRIP to their content (label form keeps the topic)
_LABEL_RE = re.compile(
    r"^(task|context|role|note|important|current state)\s*:\s*",
    re.IGNORECASE)
# a line whose FIRST token is one of these reads as a command, not prose
_SHELL_WORDS = frozenset(
    "ps ls cd cat grep rm mv cp echo git npm npx pnpm yarn python python3 "
    "pip curl wget ssh scp make cargo docker kubectl systemctl sudo awk sed "
    "find tail head jq xargs chmod chown sh bash zsh node deno bun vi vim "
    "herdr tendril pi claude codex tmux ln mkdir touch diff patch sort uniq "
    "wc tr cut open xdg-open am journalctl".split())
# the shell-word guard fires only on command-SHAPED lines: metachars or flags
_SHELL_SHAPE_RE = re.compile(r"[|><;]|&&|\s-{1,2}[A-Za-z]|\$\(")
_FILLERS = (
    "please", "pls", "plz", "hey", "hi", "ok", "okay", "so", "then", "now",
    "also", "and", "but", "can you", "could you", "would you", "will you",
    "i want you to", "i need you to", "i'd like you to", "lets", "let's",
    "let us", "we need to", "we now need to", "now we need to", "we should", "help me", "try to", "kindly",
    "reply with", "respond with", "answer with",
    "exactly", "verbatim", "when ready", "asap",
)
# a title is prose: these characters never appear in a kept candidate
_DEBRIS_CHARS_RE = re.compile(r'["\'{}\[\]<>=|\\`]')
_PREAMBLE_RE = re.compile(
    r"^(you are|you're|you will act|you must act|act as|as an? [a-z]|"
    r"your role|i want you to act|take the role|role:)\b", re.IGNORECASE)
_HEADER_RE = re.compile(r"^#{1,6}\s+")
_BANNER_RE = re.compile(r"^([-_=*~·\u2500-\u257f]{5,})$")
_QUOTE_RE = re.compile(r"^>\s?")
_LIST_RE = re.compile(r"^([-*+•]|\d{1,2}[.)])\s+")
_MD_EMPH_RE = re.compile(r"^[*_`#>~\s]+|[*_`#>~\s]+$")
_URL_RE = re.compile(
    r"^(https?://|www\.)\S+$|^\S+/(?:\S+/)*\S+$", re.IGNORECASE)
_EMAIL_RE = re.compile(r"^[\w.+-]+@[\w-]+\.[\w.-]+$")
_FLAG_RE = re.compile(r"^-{1,2}[A-Za-z][A-Za-z0-9-]*$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]{8,}$")
_UUIDISH_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{12}$")
_SECRET_RE = re.compile(
    r"^(sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{8,}|gho_[A-Za-z0-9]{8,}|"
    r"xox[bp]-[A-Za-z0-9-]{8,}|AKIA[A-Z0-9]{8,}|Bearer\s+\S{8,})$")
# long mixed-class tokens (the shape of credentials), judged per token
_LONG_TOKEN_RE = re.compile(r"^[A-Za-z0-9_+/=-]{20,}$")
_WORD_RE = re.compile(r"[A-Za-z\u00c0-\u024f]{2,}")
_CLAUSE_SPLIT_RE = re.compile(
    r"(?<=[.!?])\s+|\s+[—–|;]\s*|\s*:\s+|,\s+(?=and |then |but )")
_TOKEN_SPLIT_RE = re.compile(r"\s+")

_STOPWORDS = frozenset("""
a an the and or but if then else for of to in on at by with from as is are
was were be been being do does did doing have has had i you he she it we
they me him her us them my your his its our their this that these those
what which who whom when where why how all any both each few more most
other some such no nor not only own same so than too very can will just
should now about into over under again further once here there why's
what's let lets get got make made need wants want like also very ok okay
sure thanks please yeah yup nah maybe stuff things work works keep keeps
keeping going still
""".split())


def _shouty_clause(clause):
    """True when every word in the clause is ALL-CAPS (a shouty banner)."""
    words = [w for w in _TOKEN_SPLIT_RE.split(clause) if w]
    return bool(words) and all(
        w.isupper() and any(ch.isalpha() for ch in w) for w in words)


def _all_product_words(words):
    """True when every word is a product/surface name — the product name
    alone is never a title ("Tendril LINK", "Pi")."""
    return bool(words) and all(
        _clean_token(w).lower() in _PRODUCT_WORDS for w in words)


def _sentence_case(words):
    """Allowlist/digit/CamelCase keep their written form; emphasis caps in
    prose (THE, ONLY, FAST, DISK…) and unsure cases sentence-case down."""
    return [_normalize_word(w, first=(i == 0)) for i, w in enumerate(words)]


def _clean_token(tok):
    tok = _MD_EMPH_RE.sub("", tok).strip(".,;:!?()[]{}\"'")
    return tok


def _is_noise(tok):
    if not tok:
        return True
    if _URL_RE.match(tok) or _EMAIL_RE.match(tok) or _FLAG_RE.match(tok):
        return True
    if _HEX_RE.match(tok) or _UUIDISH_RE.match(tok) or _SECRET_RE.match(tok):
        return True
    if _LONG_TOKEN_RE.match(tok):
        alpha = sum(ch.isalpha() for ch in tok)
        classes = len({any(c.islower() for c in tok),
                       any(c.isupper() for c in tok),
                       any(c.isdigit() for c in tok),
                       any(not c.isalnum() for c in tok)})
        # credential-shaped: long, mixed classes, not sentence vocabulary
        if classes >= 3 and alpha < len(tok) / 2:
            return True
    return False


def _meaningful_words(words):
    return [w for w in words if _WORD_RE.search(w)]


def _normalize_candidate(text):
    """Shared reduction: lines → first usable line → clause → filler-stripped
    token list. None when nothing usable survives."""
    if not isinstance(text, str) or not text.strip():
        return None
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    in_fence = False
    candidate = None
    for raw in lines:
        line = raw.strip()
        if line.startswith("```") or line.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence or not line:
            continue
        if _BANNER_RE.match(line) or _QUOTE_RE.match(line) \
                or line.startswith("|"):
            continue
        if line[:1] in "{" + "[":
            continue        # a JSON/protocol line (paths glue on!), not prose
        # a markdown header IS a title-shaped line: use its text
        line = _HEADER_RE.sub("", line).strip()
        if not line:
            continue
        # boilerplate openers (cert prompts, orchestration scaffolding,
        # error strings, sentinels): the line is never a topic — keep
        # scanning later lines; a session with none falls through.
        # Bullet markers strip FIRST ("- The engine is real" is narration).
        line = _LIST_RE.sub("", line).strip()
        if not line:
            continue
        if _SENTINEL_LINE_RE.match(_clean_token(
                _TOKEN_SPLIT_RE.split(line, 1)[0])):
            continue
        if any(rx.match(line) for rx in _SKIP_LINE_RES):
            continue
        # role preambles: drop the preamble SENTENCES, keep the rest of the
        # line when it continues past them ("You are X. Optimize Y")
        while line and _PREAMBLE_RE.match(line):
            parts = re.split(r"(?<=[.!?])\s+", line, maxsplit=1)
            if len(parts) == 2 and parts[1].strip():
                line = parts[1].strip()
            else:
                line = ""
        if not line:
            continue
        # label prefixes strip to their content ("Task: Herdr recovery fix")
        line = _LABEL_RE.sub("", line).strip()
        if not line:
            continue
        first = _clean_token(_TOKEN_SPLIT_RE.split(line, 1)[0]).lower()
        if first in _SHELL_WORDS and _SHELL_SHAPE_RE.search(line):
            continue                        # a command line, never a title
        stripped = _LIST_RE.sub("", line)
        if not stripped:
            continue
        candidate = stripped
        break
    if not candidate:
        return None
    candidate = _MD_EMPH_RE.sub("", candidate).strip()
    if not candidate:
        return None
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(candidate)
               if c and c.strip()]
    if not clauses:
        return None
    # the product name alone ("TENDRIL LINK —") and short shouty heads defer
    # to the next, more specific segment of the title line
    def _defers(c):
        words = _meaningful_words(c.split())
        return len(words) < 2 or (len(words) <= 2 and _shouty_clause(c)) \
            or _all_product_words(words)

    def _prep(c):
        # iteratively strip leading politeness/filler phrases
        changed = True
        while changed:
            changed = False
            low = c.lower()
            for f in _FILLERS:
                if low.startswith(f + " ") or low.startswith(f + ":") \
                        or low == f:
                    c = c[len(f):].lstrip(" ,.:;-—–")
                    changed = True
                    break
        return c.strip() or None

    start = 1 if (len(clauses) > 1 and _defers(clauses[0])) else 0
    clause = None
    for c in clauses[start:]:
        # a negative instruction ("Do not touch remote-agents") states a
        # constraint, never a topic — take the next qualifying clause
        if _NEGATIVE_CLAUSE_RE.match(c):
            continue
        c = _prep(c)
        if not c or _NEGATIVE_CLAUSE_RE.match(c):
            continue
        # a candidate never STARTS on a preposition ("With parallel …")
        if _clean_token(c.split(" ", 1)[0]).lower() in _LEAD_PREP:
            continue
        clause = c
        break
    if clause is None:
        return None
    # scaffolding clauses hide behind fillers ("and execute this as one"):
    # re-check AFTER the strip
    if re.match(r"^(execute this|this is|we are|i want this|wait|sleep)\b",
                clause, re.IGNORECASE) or _early_be_clause(clause):
        return None                     # scaffolding/narration, never a topic
    return clause or None


def _finalize(words, limit, allow_ing_tail=False):
    words = [w for w in (_clean_token(w) for w in words) if w]
    words = _meaningful_words(words)
    if len(words) < 2:
        return None
    low = [w.lower() for w in words]
    # three bare verbs in a row is a verb salad, never a topic
    # ("Locate inspect synchronize")
    if any(_is_verb(low[i]) and _is_verb(low[i + 1]) and _is_verb(low[i + 2])
           for i in range(len(low) - 2)):
        return None

    def _strip_loc_tails(ws, lo):
        # "… to/into/from the <noun>" location tails are a direction, not a
        # topic ("Copy one file to the windows" → "Copy one file")
        for _ in range(2):
            if len(ws) >= 4 and lo[-3] in _LOC_PREPS and lo[-2] in _LOC_DET:
                del ws[-3:]
                del lo[-3:]
            else:
                break

    _strip_loc_tails(words, low)
    words = _sentence_case(words)
    low = [w.lower() for w in words]
    # a leading article is scaffolding, not identity ("The de comitè parity")
    while len(words) > 2 and low[0] in _LEAD_ARTICLE:
        words.pop(0)
        low.pop(0)
    if words:
        words = _sentence_case(words)
    # clause-boundary back-off: never END on a function word, determiner,
    # preposition, auxiliary, dangling adjective or bare verb — back off to
    # the last noun-like word; too few words afterwards → fall through
    while words and not _tail_nounlike(words, allow_ing_tail):
        words.pop()
    if len(words) < 2:
        return None
    title = " ".join(words)
    # trailing punctuation debris never survives
    title = title.strip(" \t,;:—–-·")
    if len(title) > limit:
        cut = title[:limit]
        if " " in cut:
            cut = cut[:cut.rfind(" ")]
        title = cut.strip(" \t,;:—–-·")
        words = title.split(" ")
        low = [w.lower() for w in words]
        _strip_loc_tails(words, low)
        while len(words) >= 2 and not _tail_nounlike(words, allow_ing_tail):
            words.pop()
        title = " ".join(words)
    if len(words) < 2:
        return None
    # debris guard: letters must dominate, at least 4 letters total
    letters = sum(ch.isalpha() for ch in title)
    if letters < 4 or letters < len(title.replace(" ", "")) / 2:
        return None
    if _DEBRIS_CHARS_RE.search(title):
        return None                     # JSON/protocol debris, never prose
    norm = re.sub(r"[^a-z0-9 ]", "", title.lower()).strip()
    if norm in _BANNED or _GREETING_RE.match(norm):
        return None
    if _all_product_words(title.split(" ")):
        return None                     # the product name alone
    return title or None


def _weak_verb_object(title):
    """A verb-led candidate whose only remaining object is generic
    ("Open the pdf") or a product name ("Locate the real local Tendril") is
    a weak fragment, never a title: None (fall through)."""
    words = title.split(" ")
    if not words or not _is_verb(words[0]):
        return title
    skip = _STOPWORDS | _VAGUE_MODS
    rest = _meaningful_words([
        w for w in words[1:]
        if _clean_token(w).lower() not in skip and not _is_verb(w)])
    if not rest:
        return None                     # bare verb, no topic at all
    if len(rest) == 1:
        r = rest[0].lower()
        if r in _GENERIC_NOUNS or r in _PRODUCT_WORDS:
            return None
    return title


def derive_title(text, limit=DERIVE_CAP):
    """§11 level 4: a stable title from the first user instruction, or None.
    Deterministic, local, no network, no LLM."""
    clause = _normalize_candidate(text)
    if clause is None:
        return None
    words = [w for w in _TOKEN_SPLIT_RE.split(clause) if w]
    kept = [w for w in words if not _is_noise(_clean_token(w))]
    # a secret must NEVER surface: dropped along the way; if nothing
    # meaningful remains the candidate falls through (None).
    # Judge the SURVIVING prose head: noise tokens (dates, paths, ids) can
    # head the clause and only drop inside finalize.
    heads = _meaningful_words([_clean_token(w) for w in kept])
    if heads:
        # a leading gerund of a known verb narrates an activity, never a
        # topic ("Running Pi update results")
        if _is_gerund(heads[0]):
            return None
        # the surviving head never starts on a preposition
        # ("… With parallel capability")
        if heads[0].lower() in _LEAD_PREP:
            return None
        # nor on an auxiliary / wh-word: a question or a statement
        if heads[0].lower() in _LEAD_AUX:
            return None
        # narration re-checked on the surviving prose (the raw clause's
        # head may have been a path the narration guard could not read)
        if _early_be_clause(" ".join(heads)):
            return None
    # a question is never a topic, wherever its verb sits
    if clause.rstrip().endswith("?"):
        return None
    title = _finalize(kept, limit)
    return _weak_verb_object(title) if title else None


# ---------------------------------------------------------------- evidence
# derive_title() wants an instruction in prose. Half of the real first
# prompts are something else: a heading, a worker's brief, a question. Each
# still names its subject, in its own words; that is what is taken, and
# nothing is added. Used only when no turn yields a proper instruction title.
_HEAD_NOISE = frozenset(
    "project owner operation mission phase master directive definitive final "
    "the a an of and build complete ultimate resume from continue continuation "
    "commission task prompt handoff".split())
_LANE_RE = re.compile(
    r"^you are (?:the |an? )?(?:now )?(?:worker |lane |agent )?"
    r"(?P<id>[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+)\b", re.IGNORECASE)
_ROLE_RE = re.compile(
    r"^you are (?:acting as )?(?:the |an? )(?:[A-Za-z-]+, )*(?P<role>[A-Za-z][A-Za-z -]{3,60}?)"
    r"(?=[.,:;(]| who| that| for | of | in | responsible|$)", re.IGNORECASE)
_DOC_RE = re.compile(r"(?:^|[\s`(])((?:[\w.-]+/)*[\w-]{4,}\.(?:md|txt|json|ya?ml))\b")
_ASK_LEAD = frozenset("""
is are was were do does did can could should would will may might must has
have had what what's why how where when which who whom whose actually really
exactly please the a an my our your this that these those any some we i you it
there to so and also just still now if of about current actual real
""".split())
_CLAUSE_END_RE = re.compile(r"[.!?,;:](?=\s|$)|[()\[\]{}|]|\s[—–-]\s|/| and | or | that | which | so | because | when | if |\n")


# "We are doing a …", "You are configuring my …": who does it is not the subject
_DOING_RE = re.compile(
    r"^(?:we|you|i)(?: are|'re| am|'m) (?:now |about to |currently )?"
    r"(?:doing|performing|starting|opening|resuming|continuing|running|preparing"
    r"|working (?:on|in|inside)|operating (?:in|inside)|configuring|building"
    r"|entering|beginning) ", re.IGNORECASE)
# a piece of a sentence that says something ABOUT a thing is not its name
_SAYS_RE = re.compile(
    r"\b(?:is|are|was|were|has|have|had|i've|you've|we've|i|you|we|it|they|"
    r"finishes|returns?|exactly|goal|issue|job|important|critical|reply)\b", re.IGNORECASE)


def _evidence_words(text, lead=()):
    words = [_clean_token(w) for w in _TOKEN_SPLIT_RE.split(text) if w]
    words = [w for w in words if w and not _is_noise(w)
             and any(ch.isalnum() for ch in w)
             and not _SENTINEL_LINE_RE.match(w)]
    while words and words[0].lower() in lead:
        words.pop(0)
    return words


def _fit(words, limit):
    """At most five words and `limit` characters, never ending on a word that
    needs another one, never cutting inside a word."""
    out = []
    for w in words:
        if len(out) >= 5 or len(" ".join(out + [w])) > limit:
            break
        out.append(w)
    while out and out[-1].lower().strip("'") in (_TAIL_STOP | _LEAD_ARTICLE):
        out.pop()
    return out


def _wrap_evidence(words, limit, least=2):
    words = _fit(words, limit)
    t = " ".join(_sentence_case(words))
    if len(_meaningful_words(words)) < least or _DEBRIS_CHARS_RE.search(
            t.replace("'", "")):
        return None
    if re.sub(r"[^a-z0-9 ]", "", t.lower()).strip() in _BANNED \
            or _GREETING_RE.match(t):
        return None
    return t


def _capitals(line):
    """A heading set in capitals, whatever signs stand between its words."""
    letters = [ch for ch in line if ch.isalpha()]
    return len(letters) >= 4 and sum(c.isupper() for c in letters) > 0.85 * len(letters)


def _title_from_heading(line, limit):
    parts = [x for x in re.split(r"\s+[—–|-]+\s+|:\s+|\s+#+\s+|\s{2,}", line) if x]
    best = None
    for part in parts[:4]:
        words = _evidence_words(part, _HEAD_NOISE)
        while words and words[-1].lower() in ("pass", "directive"):
            words.pop()
        own = [w for w in _meaningful_words(words)
               if w.lower() not in _HEAD_NOISE | _PRODUCT_WORDS]
        if len(own) >= 2 or (own and len(words) >= 2):
            t = _wrap_evidence(words, limit)
            if t:
                return t
        if best is None and len(words) >= 2 \
                and any(ch.isdigit() for w in words for ch in w):
            best = _wrap_evidence(words, limit, 1)  # "Tendril link v0.3.5"
    return best


def derive_evidence(turns, limit=EVIDENCE_CAP):
    """A title from the first turns when none of them is a plain instruction:
    a worker's own id, a heading, a role with its document, the subject of a
    question. None when there is no such thing ("hi", a protocol line, "reply
    with exactly …"): then the session has no evidence yet, and is not given
    a made-up name."""
    for turn in (turns or [])[:FIRST_TURNS]:
        if not isinstance(turn, str) or not turn.strip():
            continue
        text = turn.strip()
        if text[:1] in "{[<" or text[:1] == "/" and " " not in text \
                or re.match(r"^(reply|respond|answer) (with )?(exactly|only)",
                            text, re.IGNORECASE):
            continue
        lines = [x.strip() for x in text.replace("\r", "\n").split("\n")
                 if x.strip() and not _BANNER_RE.match(x.strip())][:6]
        if not lines:
            continue
        flat = " ".join(lines)
        flat = re.sub(r"^(project|repo|repository|working directory|cwd)\s*:\s*"
                      r"\S*/\S*\s*", "", flat, flags=re.IGNORECASE)
        m = _LANE_RE.match(flat)
        if m and re.search(r"\d", m.group("id")):
            around = re.search(r"\b(?:of|for) (?:the )?(?:[a-z-]+ )*?"
                               r"([A-Z][A-Z0-9]{2,}|[A-Z][a-z]+[A-Z]\w+)\b", flat[:240])
            words = ([around.group(1)] if around else []) + [m.group("id")]
            return " ".join(words)[:limit]
        head = lines[0]
        if _HEADER_RE.match(head) or _capitals(
                re.split(r"\s+[—–-]\s+|:\s", head)[0]):
            for line in lines[:4]:
                if line is not head and not _HEADER_RE.match(line) \
                        and not _capitals(line):
                    break
                t = _title_from_heading(_HEADER_RE.sub("", line).strip("# "), limit)
                if t:
                    return t
        doc = _DOC_RE.search(flat[:600])
        stem = os.path.splitext(os.path.basename(doc.group(1)))[0] if doc else None
        m = _ROLE_RE.match(flat)
        if m:
            words = [w for w in _evidence_words(m.group("role"))
                     if w.lower() not in ("world-class", "senior", "lead",
                                          "exceptional", "expert")]
            if stem and len(words) <= 3:
                words = words + [stem]
            t = _wrap_evidence(words, limit)
            if t:
                return t
        if re.match(r"^read\b", flat, re.IGNORECASE):
            docs = [os.path.splitext(os.path.basename(x))[0]
                    for x in _DOC_RE.findall(flat[:600])]
            docs = [x for x in docs if not re.match(
                r"^(common|readme|agents|claude|rules)", x, re.IGNORECASE)]
            if docs:
                return sanitize_title("Read " + docs[0], limit)
        sentences = re.split(r"(?<=[.!?])\s+", flat)[:4]
        # the first sentence with a subject: what is asked about, not that it is asked
        for sent in sentences:
            if _is_noise(_clean_token(sent.split(" ", 1)[0])):
                continue                    # its subject is a path: not a name
            doing = _DOING_RE.match(sent)
            if doing:
                sent = sent[doing.end():]
            elif any(rx.match(sent) for rx in _SKIP_LINE_RES) \
                    or _NEGATIVE_CLAUSE_RE.match(sent) or _PREAMBLE_RE.match(sent):
                continue
            low = sent.lower()
            for f in _FILLERS:
                if low.startswith(f + " "):
                    sent = sent[len(f):].strip()
                    low = sent.lower()
            words = _evidence_words(
                " ".join(_evidence_words(sent, _ASK_LEAD)), _ASK_LEAD)
            clause = _CLAUSE_END_RE.split(" ".join(words))[0]
            t = _wrap_evidence(_evidence_words(clause), limit)
            if t and not _SAYS_RE.search(t) and _weak_verb_object(t):
                return t
    return None


def _behind_a_question(text):
    """"Is the path right? Fix the staging race": the instruction after it."""
    parts = re.split(r"(?<=[.!?])\s+", " ".join((text or "").split()))[:4]
    if len(parts) < 2 or not parts[0].endswith("?"):
        return None
    for sent in parts[1:]:
        t = derive_title(sent) if not _SAYS_RE.search(sent[:24]) else None
        if t:
            return t
    return None


def derive_from_turns(turns):
    """(title, tier) over the first turns: 1 = an instruction in prose, from
    the earliest turn that is one; 2 = other evidence; (None, 0) = none yet."""
    for t in (turns or [])[:FIRST_TURNS]:
        d = derive_title(t) or _behind_a_question(t)
        d = sanitize_title(d, WIRE_TITLE_CAP) if d else None
        if d:
            return d, 1
    d = derive_evidence(turns)
    d = sanitize_title(d, WIRE_TITLE_CAP) if d else None
    return (d, 2) if d else (None, 0)


def derive_summary(turns, limit=DERIVE_CAP):
    """§11 level 5: deterministic salient-term extraction across the first
    user turns — a NOUN PHRASE, never "<Model> Running", "<sentinel> Reply"
    or a date. Sentinel routing tokens, dates and verb/protocol words are
    never salient terms. None when nothing salient — the caller falls
    through."""
    if not isinstance(turns, list):
        return None
    turns = [t for t in turns[:3] if isinstance(t, str) and t.strip()]
    if not turns:
        return None
    scores = {}                             # lowercase key → [score, first]
    order = []
    for turn in turns:
        seen_in_turn = set()
        for raw in _TOKEN_SPLIT_RE.split(turn.replace("\n", " ")):
            tok = _clean_token(raw)
            if not tok or _is_noise(tok):
                continue
            if ":" in tok or "=" in tok:
                continue                    # config fragments (async:true)
            word = _WORD_RE.match(tok)
            if not word:
                continue
            key = tok.lower()
            if key in _STOPWORDS or key in _SUMMARY_STOP:
                continue
            if _SENTINEL_RE.match(tok) or _DATE_TOKEN_RE.match(tok):
                continue                    # routing tokens and dates
            if _LABEL_COMPOUND_RE.match(tok):
                continue                    # general-purpose, phase-one…
            # summary debris (round 3): config/path fragments, version-
            # suffixed tokens ("Prompt-2", "murex-specimen-engine-v1.0"),
            # generic nouns ("Result sentence") and internal-CamelCase code
            # identifiers ("MouseArea", "AgentReach") are never salient
            if any(ch in tok for ch in "._/-"):
                continue
            if _VERSION_SUFFIX_RE.search(tok):
                continue
            if _generic_term(tok):
                continue
            if _is_camel(tok) and tok.lower() not in _PRODUCT_CAMEL:
                continue
            # hash/package artefacts ("CBFD75", "foo2zjs") are never topics
            if tok.isalnum() and any(ch.isdigit() for ch in tok) \
                    and any(ch.isalpha() for ch in tok) \
                    and ((tok.isupper() and len(tok) >= 4)
                         or (tok.islower() and len(tok) >= 5)):
                continue
            if key not in scores:
                scores[key] = [0, len(order)]
                order.append(key)
            entry = scores[key]
            if key not in seen_in_turn:
                entry[0] += 3               # presence per turn
                seen_in_turn.add(key)
            if _is_camel(tok) or (tok == tok.upper()
                                  and any(ch.isalpha() for ch in tok)
                                  and key in _ACRONYMS):
                entry[0] += 3               # CamelCase / known acronym
            if any(ch.isdigit() for ch in tok):
                entry[0] += 2
            if any(ch in "._+/-" for ch in tok):
                entry[0] += 1
    ranked = sorted(order, key=lambda k: (-scores[k][0], scores[k][1]))
    top = [k for k in ranked[:2] if scores[k][0] >= 3]
    if len(top) < 2:
        return None
    # rebuild with the first-seen casing of each term
    cased = {}
    for turn in turns:
        for raw in _TOKEN_SPLIT_RE.split(turn.replace("\n", " ")):
            tok = _clean_token(raw)
            if tok and tok.lower() in scores and tok.lower() not in cased:
                cased[tok.lower()] = tok
    # a summary needs at least one real (non-acronym) word: pairs of bare
    # acronym tokens ("MCP Pi", "UI API", "LIVE QA") are debris, not a topic
    if all(sum(ch.islower() for ch in cased[k]) < 3 for k in top):
        return None
    words = [cased[k] for k in top]
    return _finalize(words, limit, allow_ing_tail=True)


def humanize_role(name):
    """`researcher_a1b2c3d4` → `Researcher`; `backend-scout#2cbfa86a` →
    `Backend scout`; `Explore` → `Explore`. The id tail (`_id8`, `#id8`)
    is a machine identifier, never prose."""
    if not isinstance(name, str) or not name.strip():
        return None
    n = name.strip()
    n = re.sub(r"[#+_-][0-9a-fA-F]{6,8}$", "", n)   # _<id8> / #<id8> tails
    n = re.sub(r"[#]+", " ", n)
    n = re.sub(r"[-_\s]+", " ", n).strip(" ._")
    if not n:
        return None
    if n[:1].islower():
        n = n[:1].upper() + n[1:]
    return n


# --------------------------------------------------------------------------
# bounded transcript readers (read-only; metadata only)


def _safe_mtime(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def _is_regular(path):
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except OSError:
        return False


def _under_home(rp, home=None):
    # Both sides resolved: a home reached through a symlink (macOS /var ->
    # /private/var, /home -> /var/home) must not make every file an "escape".
    home = os.path.realpath(home or HOME)
    return rp.startswith(home.rstrip(os.sep) + os.sep)


def _iter_jsonl(path, tail=False, window=SCAN_WINDOW):
    """Yield parsed dicts from the FIRST (or, with tail, the FIRST and LAST
    windows of a) JSONL file. Bounded by `window` per read."""
    try:
        size = os.stat(path).st_size
    except OSError:
        return
    if size <= 0:
        return
    ranges = []
    if tail and size > window:
        ranges.append((0, window))
        ranges.append((max(0, size - window), size))
    else:
        ranges.append((0, min(size, window)))
    seen = set()
    with open(path, "rb") as f:
        for off, end in ranges:
            f.seek(off)
            blob = f.read(end - off)
            if off:
                # drop the partial first line of a mid-file window
                nl = blob.find(b"\n")
                if nl >= 0:
                    blob = blob[nl + 1:]
            for line in blob.split(b"\n"):
                line = line.strip()
                if not line or len(line) > 262144:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if isinstance(d, dict):
                    # identity dedupe ONLY for entries that carry one: Claude
                    # custom-title rows (ai-title) have no id/timestamp, and
                    # collapsing them would freeze the FIRST title forever.
                    key = d.get("id"), d.get("type"), d.get("timestamp")
                    if key[0] or key[2]:
                        if key in seen:
                            continue
                        seen.add(key)
                    yield d


def _iso_to_epoch(v):
    if not isinstance(v, str):
        return None
    try:
        import calendar
        m = ISO_TS_RE.match(v.strip())
        if not m:
            return None
        y, mo, d, h, mi, s = (int(m.group(i)) for i in range(1, 7))
        frac = m.group(7)
        return calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0))
    except Exception:
        return None


def session_header(path):
    """Whitelist projection of the transcript header line:
    {id, ts, parent} — parent = parentSession (children only)."""
    key = (path, _safe_mtime(path), "header")
    hit = _memo_get(key)
    if hit is not None:
        return hit
    out = {}
    try:
        with open(path, "rb") as f:
            head = f.read(HEADER_BYTES)
    except OSError:
        return out
    line = head.split(b"\n", 1)[0][:HEADER_BYTES]
    try:
        d = json.loads(line)
    except Exception:
        d = None
    if isinstance(d, dict) and d.get("type") == "session":
        if isinstance(d.get("id"), str) and d["id"]:
            out["id"] = d["id"]
        ts = _iso_to_epoch(d.get("timestamp"))
        if ts:
            out["ts"] = ts
        ps = d.get("parentSession")
        if isinstance(ps, str) and ps:
            out["parent"] = ps
    return _memo_put(key, out)


def pi_native_info(path):
    """The Pi transcript's session NAME with its provenance evidence:
    {name, ts, only, marker} — `name` the latest session_info name (None
    when unnamed), `ts` its epoch, `only` True when that entry is also the
    FIRST session_info in the file (the name was set once and never
    changed), `marker` the source a TENDRIL provenance entry recorded for
    that exact name ("manual" / "scheduler" / "llm") or None. Head + tail
    windows, cached per mtime.

    Pi stores `/name`, `--name` and an extension's setSessionName() as the
    SAME session_info entry — nothing in it says who wrote it. The marker
    is how TENDRIL's own extension records the names it applied."""
    key = (path, _safe_mtime(path), "nameinfo")
    hit = _memo_get(key)
    if hit is not None:
        return hit
    first_id = None
    best = None                             # (ts, name, id)
    markers = {}                            # name -> source
    for d in _iter_jsonl(path, tail=True):
        t = d.get("type")
        if t == "custom" and d.get("customType") == TITLE_MARKER:
            data = d.get("data")
            # "manual"/"scheduler" = names the courier delivered; "llm" =
            # a name the vendored auto-naming extension generated
            if isinstance(data, dict) and isinstance(data.get("name"), str) \
                    and data.get("source") in ("manual", "scheduler", "llm"):
                markers[sanitize_title(data["name"])] = data["source"]
            continue
        if t != "session_info":
            continue
        name = d.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        if first_id is None:
            first_id = d.get("id") or id(d)
        ts = _iso_to_epoch(d.get("timestamp")) or 0
        if best is None or ts >= best[0]:
            best = (ts, name.strip(), d.get("id") or id(d))
    out = {"name": None, "ts": None, "only": False, "marker": None}
    if best is not None:
        name = sanitize_title(best[1], WIRE_TITLE_CAP)
        out = {"name": name, "ts": best[0] or None,
               "only": best[2] == first_id, "marker": markers.get(name)}
    return _memo_put(key, out)


def pi_native_name(path):
    """The latest session_info name in a Pi transcript, or None."""
    return pi_native_info(path).get("name")


def _phrase_tokens(text):
    """Lowercased prose tokens of a text, noise (paths, ids, secrets)
    removed — the token stream a derived title's words were cut from."""
    out = []
    for raw in _TOKEN_SPLIT_RE.split(text or ""):
        tok = _clean_token(raw)
        # the deriver keeps only words with 2+ letters (_meaningful_words):
        # "a", "&", "+" and bare numbers never reach a derived title
        if tok and not _is_noise(tok) and _WORD_RE.search(tok):
            out.append(tok.lower())
    return out


def looks_auto_named(name, first_instruction):
    """True when a Pi session name has the exact shape of a title TENDRIL's
    pre-0.2.6 extension derived from the first instruction and wrote with
    setSessionName() — a heuristic guess that was stored like a user's
    `/name`. The shape: <= DERIVE_CAP chars, 2-8 words, already in the
    deriver's own sentence-case normal form, and its words a contiguous run
    of the first instruction's prose tokens (a dropped leading article
    allowed). Human names (`w02-p8app`, `ABYSSAL ULTIMATE`, `Omarchy
    Ricing`, "Fix login" typed for a prompt about something else) fail it.
    Callers also require the name to be the only one ever set."""
    if not isinstance(name, str) or not isinstance(first_instruction, str):
        return False
    if len(name) > DERIVE_CAP:
        return False
    words = name.split(" ")
    if not 2 <= len(words) <= 8:
        return False
    if " ".join(_sentence_case(words)) != name:
        return False
    want = [w.lower() for w in words]
    toks = _phrase_tokens(first_instruction[:INSTRUCTION_CAP])
    n = len(want)
    for i in range(len(toks) - n + 1):
        if toks[i:i + n] == want:
            return True
        if toks[i] in _LEAD_ARTICLE and toks[i + 1:i + 1 + n] == want:
            return True
    return False


def _message_text(d):
    """The text of one transcript message entry, or None. Structure only —
    the text NEVER leaves this module except inside the deriver."""
    m = d.get("message")
    if not isinstance(m, dict):
        return None
    if m.get("role") != "user":
        return None
    c = m.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts = []
        for item in c:
            if isinstance(item, dict) and item.get("type") == "text" \
                    and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts) if parts else None
    return None


# ------------------------------------------------------------------------
# Claude Code transcripts (~/.claude/projects/<project>/<uuid>.jsonl)
# — read-only, bounded, same guards as the Pi path.

# a slash-command expansion / injected context is orchestration, never an
# instruction (string or text-block content alike)
_CLAUDE_CMD_WRAP_RE = re.compile(
    r"<command-|<local-command-stdout>|<system-reminder>")


def claude_transcript_path(uuid, home=None):
    """Locate one Claude Code transcript: ~/.claude/projects/<project>/
    <uuid>.jsonl. Guards mirror the Pi path: the file must exist, be a
    REGULAR file and resolve under $HOME; the directory walk is bounded and
    memoized per process (positive hits only — a missing transcript is
    re-probed, it may appear later). None when no transcript exists."""
    home = home or HOME
    if not isinstance(uuid, str) or not UUID_RE.match(uuid):
        return None
    mkey = ("cllocate", home, uuid)
    hit = _memo_get(mkey)
    if hit is not None:
        return hit.get("path")
    root = os.path.join(home, ".claude", "projects")
    path = None
    try:
        entries = os.listdir(root)[:512]
    except OSError:
        entries = []
    target = uuid + ".jsonl"
    for entry in entries:
        d = os.path.join(root, entry)
        if not os.path.isdir(d):
            continue
        p = os.path.join(d, target)
        if not _is_regular(p):
            continue
        rp = os.path.realpath(p)
        if not _under_home(rp, home):
            continue
        path = p
        break
    return _memo_put(mkey, {"path": path}).get("path")


def _claude_session_start(path):
    """The transcript's own start epoch: the first timestamp among its head
    lines (many begin with untimed bookkeeping rows), else None. Never the
    file's mtime: that moves with every line written, and a cached name
    pinned to it went stale two minutes after the session wrote again.
    Cached per mtime."""
    key = (path, _safe_mtime(path), "clstart")
    hit = _memo_get(key)
    if hit is not None and "start" in hit:
        return hit["start"]
    start = None
    for d in _iter_jsonl(path, window=65536):
        start = _iso_to_epoch(d.get("timestamp"))
        if start:
            break
    return _memo_put(key, {"start": start}).get("start")


def claude_native_title(path):
    """The newest native title in a Claude transcript — a `summary` entry
    (compaction) or the custom-title entry (ai-title) — sanitized, or None.
    JSONL is append-ordered, so the LAST non-empty candidate wins. Cached
    per mtime."""
    key = (path, _safe_mtime(path), "clnat")
    hit = _memo_get(key)
    if hit is not None and "name" in hit:
        return hit["name"]
    best = None
    for d in _iter_jsonl(path, tail=True):
        t = d.get("type")
        if t == "summary":
            v = d.get("summary")
        elif t == "ai-title":
            v = d.get("aiTitle")
        else:
            continue
        if isinstance(v, str) and v.strip():
            best = v.strip()
    name = sanitize_title(best, WIRE_TITLE_CAP)
    return _memo_put(key, {"name": name}).get("name")


def _claude_user_text(d):
    """One Claude entry's user-instruction text, or None. Skips non-user
    rows, isMeta, isSidechain, tool_result-only bodies and command
    wrappers; text blocks are joined when present."""
    if d.get("type") != "user":
        return None
    if d.get("isMeta") or d.get("isSidechain"):
        return None
    m = d.get("message")
    if not isinstance(m, dict) or m.get("role") != "user":
        return None
    c = m.get("content")
    if isinstance(c, str):
        text = c
    elif isinstance(c, list):
        parts = []
        for item in c:
            if isinstance(item, dict) and item.get("type") == "text" \
                    and isinstance(item.get("text"), str):
                parts.append(item["text"])
        text = "\n".join(parts) if parts else None
    else:
        return None
    if not text or not text.strip():
        return None
    if _CLAUDE_CMD_WRAP_RE.search(text):
        return None                     # a command wrapper, never a topic
    return text.strip()[:INSTRUCTION_CAP]


def claude_first_instructions(path, max_turns=3, window=SCAN_MAX):
    """The first <= max_turns meaningful Claude user instructions, oldest
    first, each capped. Cached per mtime."""
    key = (path, _safe_mtime(path), "clinstr", window)
    hit = _memo_get(key)
    if hit is not None and "turns" in hit:
        return hit["turns"]
    turns = []
    for d in _iter_jsonl(path, tail=False, window=window):
        if len(turns) >= max_turns:
            break
        text = _claude_user_text(d)
        if not text:
            continue
        turns.append(text)
    return _memo_put(key, {"turns": turns}).get("turns") or []


# ------------------------------------------------------------------------
# Codex rollouts (~/.codex/sessions/<y>/<m>/<d>/rollout-<time>-<uuid>.jsonl)


def codex_transcript_path(uuid, home=None):
    """Locate one Codex rollout by its session id: a regular file under
    $HOME, memoized per process. None when there is none."""
    home = home or HOME
    if not isinstance(uuid, str) or not UUID_RE.match(uuid):
        return None
    mkey = ("cxlocate", home, uuid)
    hit = _memo_get(mkey)
    if hit is not None:
        return hit.get("path")
    path = None
    for p in sorted(glob.glob(os.path.join(
            glob.escape(home), ".codex", "sessions", "*", "*", "*",
            "rollout-*-" + uuid + ".jsonl"))):
        rp = os.path.realpath(p)
        if _is_regular(rp) and _under_home(rp, home):
            path = rp
            break
    return _memo_put(mkey, {"path": path}).get("path")


def _codex_user_text(d):
    """One rollout row's user instruction, or None: injected context
    (<environment_context>, <user_instructions>, AGENTS.md) is not one."""
    p = d.get("payload")
    if not isinstance(p, dict):
        return None
    if d.get("type") == "event_msg" and p.get("type") == "user_message":
        text = p.get("message")
    elif d.get("type") == "response_item" and p.get("type") == "message" \
            and p.get("role") == "user" and isinstance(p.get("content"), list):
        text = "\n".join(c["text"] for c in p["content"]
                         if isinstance(c, dict) and isinstance(c.get("text"), str))
    else:
        return None
    text = text.strip() if isinstance(text, str) else ""
    if not text or text[:1] == "<" or text.startswith("# AGENTS.md"):
        return None
    return text[:INSTRUCTION_CAP]


def codex_first_instructions(path, max_turns=3, window=SCAN_MAX):
    turns = []
    for d in _iter_jsonl(path, window=window):
        text = _codex_user_text(d)
        if text and text not in turns:      # one prompt, recorded two ways
            turns.append(text)
            if len(turns) >= max_turns:
                break
    return turns


def codex_thread_name(uuid, home=None, first_instruction=None):
    """The latest name Codex keeps for a thread (~/.codex/session_index.
    jsonl), unless it is only the prompt's own beginning cut off."""
    path = os.path.join(home or HOME, ".codex", "session_index.jsonl")
    name = None
    for d in _iter_jsonl(path, window=4 * 1024 * 1024):
        if d.get("id") == uuid and isinstance(d.get("thread_name"), str):
            name = d["thread_name"].strip() or name
    if not name:
        return None
    flat = " ".join((first_instruction or "").split()).lower()
    if flat.startswith(" ".join(name.split()).lower().rstrip("….")):
        return None
    return sanitize_title(name)


def _turns_of(key, claude_tx=None, codex_tx=None, home=None):
    if claude_tx:
        return claude_first_instructions(claude_tx, max_turns=FIRST_TURNS)
    if codex_tx:
        return codex_first_instructions(codex_tx, max_turns=FIRST_TURNS)
    if key and os.path.isabs(key) and key.endswith(".jsonl") \
            and _is_regular(key) and _under_home(os.path.realpath(key), home):
        _drop_first_prompt(key, home)
        return first_instructions(key, max_turns=FIRST_TURNS)
    if key and os.path.isabs(key) and key.endswith(".jsonl"):
        return _first_prompts(key, home)
    return []


def _first_prompt_file(key, home=None):
    return os.path.join(
        home or HOME, ".local", "state", "tendril", "first-prompts",
        hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:32] + ".json")


def _first_prompts(key, home=None):
    """What the courier left of a Pi session that has no file yet: Pi writes
    it with the first answer, minutes after the prompt sometimes."""
    turns = _load_json(_first_prompt_file(key, home)).get("turns")
    return [t[:INSTRUCTION_CAP] for t in turns
            if isinstance(t, str)][:FIRST_TURNS] if isinstance(turns, list) else []


def _drop_first_prompt(key, home=None):
    try:
        os.unlink(_first_prompt_file(key, home))
    except OSError:
        pass


def first_instructions(path, max_turns=3, window=SCAN_MAX):
    """The first <= max_turns user instructions, each capped, oldest first.
    Cached per mtime; the raw text never leaves this module's callers that
    own the deriver."""
    key = (path, _safe_mtime(path), "instr", window)
    hit = _memo_get(key)
    if hit is not None and "turns" in hit:
        return hit["turns"]
    turns = []
    for d in _iter_jsonl(path, tail=False, window=window):
        if len(turns) >= max_turns:
            break
        if d.get("type") not in ("message", "user"):
            continue
        text = _message_text(d)
        if not text or not text.strip():
            continue
        turns.append(text.strip()[:INSTRUCTION_CAP])
    return _memo_put(key, {"turns": turns}).get("turns") or []


def session_sid(key):
    """The session's identity on the wire: 12 hex of sha256 over the cache
    key. The phone tells by it whether a pane still holds the same session;
    neither the path nor the id can be read back from it."""
    if not key:
        return None
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:12]


def session_key(agent, home=None):
    """The cache key for one herdr agent row: the agent_session value
    (transcript path / Claude UUID) — NOT the pane id, so a reused pane
    can never inherit another session's title. None when absent."""
    home = home or HOME
    sess = agent.get("agent_session") if isinstance(agent, dict) else None
    if not isinstance(sess, dict):
        return None
    value = sess.get("value")
    if not isinstance(value, str) or not value:
        return None
    kind = sess.get("kind")
    if kind == "path":
        rp = os.path.realpath(value)
        return rp if _under_home(rp, home) else None
    if kind == "id":
        return value if UUID_RE.match(value) else None
    return None


# --------------------------------------------------------------------------
# cache (the override + levels 3-5 persistence)


def _load_json(path):
    try:
        with open(path, "rb") as f:
            d = json.loads(f.read(64 * 1024 * 1024))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


@contextlib.contextmanager
def _locked(path):
    """One writer at a time over a shared state file. A poll and a rename
    each read, change and write the whole file: without this the slower one
    put back what it had read, and the other's name was gone."""
    f = None
    try:
        import fcntl
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        f = open(path + ".lock", "a")
        fcntl.flock(f, fcntl.LOCK_EX)
    except (ImportError, OSError):
        pass                                # an unlocked write beats none
    try:
        yield
    finally:
        if f is not None:
            f.close()


def _set_aside(path):
    """A state file that does not parse is kept beside, never written over."""
    try:
        if os.path.getsize(path) and not _load_json(path):
            with open(path, "rb") as f:
                json.loads(f.read())
    except ValueError:
        try:
            os.replace(path, "%s.corrupt-%d" % (path, int(time.time())))
        except OSError:
            pass
    except OSError:
        pass


def merge_cache(changed, before, cache_path=None):
    """Write only what this process changed: {key: entry | None}, each over
    the entry it was derived from. What somebody else wrote meanwhile (a
    rename from the phone) stands."""
    if not changed:
        return
    path = cache_path or CACHE_FILE
    with _locked(path):
        _set_aside(path)
        disk = load_cache(path)
        for k, v in changed.items():
            if disk.get(k) != before.get(k):
                continue
            if v is None:
                disk.pop(k, None)
            else:
                disk[k] = v
        _save_cache(disk, path)


def _save_json(path, doc, mode=0o600):
    try:
        d = os.path.dirname(path)
        os.makedirs(d, mode=0o700, exist_ok=True)
        body = json.dumps(doc, separators=(",", ":")).encode("utf-8")
        fd, tmp = tempfile.mkstemp(prefix=".titles-", dir=d)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(body)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, mode)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        pass


def load_cache(cache_path=None):
    cache_path = cache_path or CACHE_FILE
    d = _load_json(cache_path)
    titles = d.get("titles")
    return titles if isinstance(titles, dict) else {}


def _save_cache(titles, cache_path=None):
    _save_json(cache_path or CACHE_FILE, {"schema_version": CACHE_SCHEMA, "titles": titles})


def _cache_valid(entry, start, key=None):
    """Pane-reuse guard: the entry pins the session's own start; a session
    whose start differs (a reused pane, a new transcript) never inherits.
    A DERIVED entry is valid only for the deriver version that wrote it:
    an improved deriver re-derives each cached guess exactly once.
    `summary` is retired from naming entirely (v0.3.2): its cached entries
    are NEVER served again — targeted invalidation, no DERIVER_VERSION
    bump, so the "UI gdk4"-class fragments vanish on the next resolve."""
    if not isinstance(entry, dict):
        return False
    if not isinstance(entry.get("title"), str) or not entry["title"]:
        return False
    if entry.get("source") not in SOURCES:
        return False
    if entry.get("source") == "summary":
        return False
    if entry.get("source") in DERIVED_SOURCES \
            and entry.get("dv") != DERIVER_VERSION:
        return False
    if key and UUID_RE.match(key):
        return True                         # the id IS the session: no pin needed
    cs, s = entry.get("session_start"), start
    if isinstance(cs, (int, float)) and isinstance(s, (int, float)):
        if abs(cs - s) > 120:
            return False
    return True


def _start_of(agent, key):
    """The session's start epoch when the transcript says it: the header ts.
    None otherwise (Claude and Codex ids are the session's own; a file's
    mtime is no start: it moves)."""
    if key and os.path.isabs(key) and key.endswith(".jsonl"):
        return session_header(key).get("ts")
    return None


def _store(titles, key, title, source, start, pane=None):
    entry = {"title": title, "source": source, "at": int(time.time())}
    if source in DERIVED_SOURCES:
        entry["dv"] = DERIVER_VERSION
    prev = titles.get(key)
    if source != "manual" and isinstance(prev, dict) \
            and isinstance(prev.get("cleared"), str):
        entry["cleared"] = prev["cleared"]  # a reset outlives re-derivation
    if isinstance(start, (int, float)):
        entry["session_start"] = int(start)
    if pane:
        entry["pane"] = pane
    titles[key] = entry
    return entry


# --------------------------------------------------------------------------
# names read so far
#
# A transcript names its session anywhere in it: Pi's `/name` an hour in,
# Claude's `/rename`, a model's title. Reading only the first and last
# 256 KB lost such a name as soon as enough was written after it. Each
# transcript is now read once, forwards, and only what was added since; what
# was found stays on record, so a file that is missing for a moment, a poll
# that ran out of time or a restart cannot take a known name away.

NAMES_SCHEMA = 1
NAMES_STEP = 32 * 1024 * 1024               # bytes of one transcript per poll
NAMES_KEEP_S = 90 * 86400
_NAME_MARKS = (b'"session_info"', b'"tendril-title"', b'"custom-title"',
               b'"ai-title"', b'"summary"')


def names_path(cache_path=None):
    return os.path.join(os.path.dirname(cache_path or CACHE_FILE), NAMES_NAME)


def load_names(cache_path=None):
    d = _load_json(names_path(cache_path))
    n = d.get("sessions") if d.get("schema_version") == NAMES_SCHEMA else None
    return n if isinstance(n, dict) else {}


def _read_names(path, rec, step=NAMES_STEP):
    """Advance one record over what its transcript gained. True when it has
    read to the end."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    if rec.get("ino") != st.st_ino or rec.get("off", 0) > st.st_size:
        for k in ("off", "first", "best", "marks", "count"):
            rec.pop(k, None)                # another file: read it anew
        rec["ino"] = st.st_ino
    off = rec.get("off", 0)
    if off == st.st_size:
        return True
    end = min(st.st_size, off + step)
    with open(path, "rb") as f:
        f.seek(off)
        blob = f.read(end - off)
    cut = blob.rfind(b"\n") + 1
    if not cut:                             # one unfinished line
        if end < st.st_size:
            rec["off"] = end                # longer than a step: no name row
            return False
        return True
    if any(m in blob for m in _NAME_MARKS):
        for line in blob[:cut].split(b"\n"):
            if len(line) > 262144 or not any(m in line for m in _NAME_MARKS):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                _note_name(rec, d)
    rec["off"] = off + cut
    return end == st.st_size


def _note_name(rec, d):
    t = d.get("type")
    if t == "custom" and d.get("customType") == TITLE_MARKER:
        data = d.get("data")
        if isinstance(data, dict) and isinstance(data.get("name"), str) \
                and data.get("source") in ("manual", "scheduler", "llm"):
            marks = rec.setdefault("marks", {})
            marks.pop(sanitize_title(data["name"]) or "", None)
            marks[sanitize_title(data["name"]) or ""] = data["source"]
            while len(marks) > 16:
                marks.pop(next(iter(marks)))
        return
    # rank: a name the person gave in Claude outlives the ones Claude makes
    raw, rank = {"session_info": (d.get("name"), 0),
                 "custom-title": (d.get("customTitle"), 1),
                 "ai-title": (d.get("aiTitle"), 0),
                 "summary": (d.get("summary"), 0)}.get(t, (None, 0))
    name = sanitize_title(raw, WIRE_TITLE_CAP)
    if not name:
        return
    ts = _iso_to_epoch(d.get("timestamp")) or 0
    best = rec.get("best")
    rec["count"] = rec.get("count", 0) + 1
    if best is None or (rank, ts) >= (best.get("rank", 0), best.get("ts") or 0) \
            or rank >= best.get("rank", 0) and not ts:
        rec["best"] = {"name": name, "ts": ts, "rank": rank}


def _names_of(path, key, names):
    """{name, ts, only, marker} like pi_native_info, over the WHOLE file."""
    rec = names.setdefault(key, {})
    if _read_names(path, rec) or rec.get("best"):
        best = rec.get("best")
        if not best:
            return {"name": None, "ts": None, "only": False, "marker": None}
        return {"name": best["name"], "ts": best["ts"] or None,
                "only": rec.get("count") == 1,
                "marker": (rec.get("marks") or {}).get(best["name"])}
    return pi_native_info(path)             # still catching up: the two ends


# --------------------------------------------------------------------------
# resolution


def _herdr_title(agent):
    """Level 1: the name a human gave this pane IN HERDR — `herdr pane
    rename` (PaneInfo.label, joined onto the agent row as `pane_label` by
    collect()), or `name` when a Herdr build reports one on the agent row.
    Herdr is the session manager: its explicit label is the authoritative
    human name. A scheduler routing token (`tendril-<id8>`) never counts;
    a token-shaped agent name (`focus-runner-9a1b2c`) is humanized."""
    label = agent.get("pane_label")
    if isinstance(label, str) and label.strip() \
            and not SCHEDULER_NAME_RE.match(label.strip()):
        t = sanitize_title(label)
        if t:
            return t
    name = agent.get("name")
    if isinstance(name, str) and name.strip() \
            and not SCHEDULER_NAME_RE.match(name.strip()):
        stripped = HASH_SUFFIX_RE.sub("", name.strip()).strip(" -_.")
        if len(stripped) >= 3:
            # a Herdr agent name is a TOKEN ("focus-runner"), not prose:
            # separators become spaces and the head capitalizes. A name
            # the human wrote with spaces stays as written.
            if " " not in stripped and ("-" in stripped or "_" in stripped):
                stripped = stripped.replace("_", " ").replace("-", " ")
                stripped = stripped[:1].upper() + stripped[1:]
            return sanitize_title(stripped)
    return None


def _native_title(agent, key, titles, now, home=None, names=None):
    """The harness's own explicit session name: (title, source, ts) | None.
    Pi: the session_info name — EXCEPT a name TENDRIL's pre-0.2.6
    extension derived and stored itself (looks_auto_named, set once, no
    provenance marker): that is a guess, never the user's `/name`, and it
    is re-derived like any other guess. A name the extension applied from
    the host's queue carries a marker naming its real source. Claude: the
    transcript's native summary / custom title. A machine-assigned role id
    (`general-purpose#20894abc`) is NEVER shown raw: it is the child's ROLE
    — humanized, plus the short task label from the session's own first
    instruction when one derives."""
    home = home or HOME
    names = names if names is not None else {}
    if key and os.path.isabs(key) and key.endswith(".jsonl"):
        info = _names_of(key, key, names)
        name = info.get("name")
        if not name:
            return None
        cleared = (titles or {}).get(key) or {}
        if isinstance(cleared, dict) and cleared.get("cleared") == name:
            return None                 # reset from the phone: not a name
        role = _ROLE_ID_RE.match(name)
        if role:
            r = _role_native_title(key, role.group(1), home)
            return (r[0], r[1], info.get("ts")) if r else None
        # bare role names ("Explore", "Plan", "General purpose") are the
        # harness's agent role, not a title: label them like children do
        if name.strip().lower().replace("_", " ") in _ROLE_ONLY:
            r = _role_native_title(key, name, home, total_cap=32)
            return (r[0], r[1], info.get("ts")) if r else None
        if info.get("marker"):
            return name, info["marker"], info.get("ts")
        if info.get("only"):
            rec = names.setdefault(key, {})
            if rec.get("judged") != name:   # judged once, not on every poll
                turns = first_instructions(key, max_turns=1)
                rec["judged"] = name
                rec["guess"] = bool(turns and looks_auto_named(name, turns[0]))
            if rec.get("guess"):
                return None             # a stored guess, not a native name
        return name, "native", info.get("ts")
    if key and UUID_RE.match(key):
        cleared = (titles or {}).get(key) or {}
        cleared = cleared.get("cleared") if isinstance(cleared, dict) else None
        if str(agent.get("agent") or "").strip().lower() == "codex":
            cx = codex_transcript_path(key, home)
            turns = codex_first_instructions(cx, max_turns=1) if cx else []
            name = codex_thread_name(key, home, turns[0] if turns else None)
        else:
            cl = claude_transcript_path(key, home)
            name = _names_of(cl, key, names)["name"] if cl else \
                ((names.get(key) or {}).get("best") or {}).get("name")
        if name and name != cleared:
            return name, "native", None
    return None


def _role_native_title(path, role, home, total_cap=None):
    """Role natives: `Backend scout · <short task label>` — the humanized
    role name plus the first instruction's label; `None` for the label keeps
    the bare humanized role (never the raw hash). `total_cap` (role-only
    natives) bounds the WHOLE title, label included, at 32 chars."""
    role_name = humanize_role(role)
    if not role_name:
        return None
    label_cap = CHILD_TASK_CAP
    if total_cap:
        label_cap = min(label_cap, total_cap - len(role_name) - 3)
    label = None
    if label_cap >= 6:
        try:
            turns = first_instructions(path, max_turns=1, window=65536) \
                if path else []
            t = derive_title(turns[0]) if turns else None
            label = sanitize_title(t, label_cap) if t else None
        except Exception:
            label = None
    if label:
        return "%s · %s" % (role_name, label), "instruction"
    return role_name, "native"


def _target_kind(task):
    """"new" | "existing" — the snapshot section carries the kind word, the
    store the target dict; a task from before §7.3 targets always created
    its own session."""
    t = task.get("target")
    if isinstance(t, dict):
        t = t.get("kind")
    return t if t in ("new", "existing") else "new"


def _scheduler_title(pane, schedule_tasks):
    """Level 3: the title of the task that LAUNCHED this pane (the store
    keeps pane_id once a task starts; terminal tasks keep it too). A task
    merely SENT to an existing session never names it: that session's
    identity predates the task."""
    if not pane or not isinstance(schedule_tasks, list):
        return None
    best = None
    for t in schedule_tasks:
        if not isinstance(t, dict) or t.get("pane_id") != pane:
            continue
        if _target_kind(t) == "existing":
            continue
        title = t.get("title")
        if isinstance(title, str) and title.strip():
            started = t.get("started_at")
            best = (title.strip(),
                    started if isinstance(started, (int, float)) else 0)
            if t.get("state") == "RUNNING":
                break
    if not best:
        return None
    return sanitize_title(best[0], WIRE_TITLE_CAP)


def _sent_to_existing(pane, schedule_tasks, title):
    """True when the live schedule shows `title` belongs to a task that was
    sent to this pane's EXISTING session (a cached scheduler title from
    before 0.2.6 that must not stay the session's identity)."""
    for t in schedule_tasks or []:
        if isinstance(t, dict) and t.get("pane_id") == pane \
                and _target_kind(t) == "existing" \
                and sanitize_title(t.get("title"), WIRE_TITLE_CAP) == title:
            return True
    return False


def resolve_agent(agent, workspace_label, schedule_tasks,
                  titles=None, home=None, now=None, names=None):
    """(title|None, source|None) for one agent row. The precedence (each
    level only when every level above it yields nothing):

      1. herdr       the pane's explicit Herdr label (`herdr pane rename`)
                     — EXCEPT a label equal to the current manual rename:
                     that label is the rename's MIRROR, and the
                     manual/native recency tie-break governs instead (a
                     newer harness-side rename must not be silenced by
                     the stale label; the mirror case reports the true
                     manual/native source)
      2. manual /    the most recent EXPLICIT human name: a TENDRIL rename
         native      (phone / host CLI) or the harness's own session name
                     (Pi `/name` / `--name`, Claude custom title) — a Pi
                     rename made after a TENDRIL rename wins, and the reverse
      3. scheduler   the title of the task that launched the pane
      4. llm         a model-generated name WITH provenance (tendril-title
                     marker source llm beside the native name, or a
                     source-llm cache entry): below every human act,
                     above the deterministic deriver
      5. instruction the deterministic deriver on the first user turn
                     (cached per deriver version, never recomputed within it)
      6. workspace   "<workspace label> · <Harness>"
      7. omit        the phone falls back to the harness name

    A heuristic is never allowed to outrank or overwrite a human name, and
    a guess is never presented as a human name. `titles` = the loaded cache
    (mutated in memory; the caller persists)."""
    home = home or HOME
    now = now if now is not None else time.time()
    titles = titles if titles is not None else load_cache()
    harness = str(agent.get("agent") or "").strip().lower() or "agent"
    pane = agent.get("pane_id")
    key = session_key(agent, home)
    by_id = bool(key and UUID_RE.match(key))
    claude_tx = claude_transcript_path(key, home) \
        if by_id and harness != "codex" else None
    codex_tx = codex_transcript_path(key, home) \
        if by_id and harness == "codex" else None
    start = _start_of(agent, key)
    if start is None and claude_tx:
        start = _claude_session_start(claude_tx)

    cached = titles.get(key) if key else None
    valid = _cache_valid(cached, start, key)
    manual = cached if valid and cached.get("source") == "manual" else None

    # 1 herdr — top for explicit renames; the label that mirrors the
    # current manual rename (the rename flow echoes into herdr) falls
    # through to the recency logic below
    h = _herdr_title(agent)
    if h and not (manual and h == manual["title"]):
        return h, "herdr"

    # 2 manual / native — the most recent explicit human act wins. An
    # llm-marked native name is NOT a human act: split it out for level 4.
    nat = _native_title(agent, key, titles, now, home=home, names=names)
    nat_llm = None
    if nat is not None and nat[1] == "llm":
        nat_llm, nat = nat, None
    if manual and nat:
        n_title, n_source, n_ts = nat
        m_at = manual.get("at")
        if n_title == manual["title"] \
                or not isinstance(n_ts, (int, float)) \
                or not isinstance(m_at, (int, float)) or n_ts <= m_at:
            return manual["title"], "manual"
        return n_title, n_source       # renamed in the harness afterwards
    if manual:
        return manual["title"], "manual"
    sched = _scheduler_title(pane, schedule_tasks)
    if nat:
        n_title, n_source, _ts = nat
        # a scheduler-applied native name IS the scheduler's title
        if n_source == "native" and sched and n_title == sched:
            n_source = "scheduler"
        return n_title, n_source

    # 3 scheduler
    if sched:
        if key:
            _store(titles, key, sched, "scheduler", start, pane)
        return sched, "scheduler"
    if valid and cached.get("source") == "scheduler" \
            and not _sent_to_existing(pane, schedule_tasks, cached["title"]):
        return cached["title"], "scheduler"

    # 4 llm — a model-generated name with provenance (the tendril-title
    # marker source llm beside the native name, or a cache entry the
    # naming job wrote): below every human act, above the deriver; a
    # cleared tombstone beats it like every other guess
    if nat_llm:
        return nat_llm[0], "llm"
    if valid and cached.get("source") == "llm":
        return cached["title"], "llm"

    # 5 instruction — cached guesses hold within one deriver version. A
    # second-rate one (tier 2) gives way, once, to a proper instruction in
    # the turns that follow
    held = valid and cached.get("source") in DERIVED_SOURCES
    if held and (cached.get("tier") != 2
                 or cached.get("turns", 0) >= FIRST_TURNS):
        return cached["title"], cached["source"]
    turns = _turns_of(key, claude_tx, codex_tx, home)
    if held and len(turns) <= cached.get("turns", 0):
        return cached["title"], cached["source"]
    if turns:
        t4, tier = derive_from_turns(turns)
        if t4 and not (held and tier == 2):
            e = _store(titles, key, t4, "instruction", start, pane)
            if tier == 2:
                e.update(tier=2, turns=len(turns))
            return t4, "instruction"
    if held:
        titles[key] = dict(cached, turns=len(turns))
        return cached["title"], cached["source"]

    # 6 workspace fallback (deterministic; not persisted)
    wl = sanitize_title(workspace_label, 24) if workspace_label else None
    if wl:
        harness_disp = harness[:1].upper() + harness[1:] \
            if harness[:1].islower() else harness[:24]
        return "%s · %s" % (wl, harness_disp), "workspace"
    # 7 omit — the phone falls back to the harness
    return None, None


def annotate_document(doc, rows, home=None, cache_path=None, now=None):
    """Attach `title` + `title_source` (and `sid`, the session's identity) to
    every agent in a snapshot doc. `rows` are collect()'s selector rows in
    doc order. Best-effort by contract: a failure for one session serves the
    last title it had; only one that never had any stays without."""
    home = home or HOME
    now = now if now is not None else time.time()
    cache_path = cache_path or CACHE_FILE
    deadline = time.monotonic() + RESOLVE_BUDGET_S
    before = load_cache(cache_path)
    titles = dict(before)
    names = load_names(cache_path)
    was = json.dumps(names, sort_keys=True)
    tasks = (doc.get("schedule") or {}).get("tasks") \
        if isinstance(doc.get("schedule"), dict) else None
    todo = []
    for ws, row in zip(doc.get("workspaces") or [], rows):
        raw = {a.get("pane_id"): a for a in row.get("agents", [])
               if isinstance(a, dict)}
        for out in ws.get("agents", []):
            a = raw.get(out.get("pane_id"))
            if a is not None:
                todo.append((out, a, row.get("label"), session_key(a, home)))
    # who has no title yet comes first: a budget that runs out costs a
    # refresh, never a name
    todo.sort(key=lambda x: bool((names.get(x[3]) or {}).get("shown")))
    for out, a, label, key in todo:
        sid = session_sid(key)
        if sid:
            out["sid"] = sid
        shown = (names.get(key) or {}).get("shown") if key else None
        title = source = None
        late = time.monotonic() > deadline
        over = time.monotonic() > deadline + RESOLVE_HARD_S - RESOLVE_BUDGET_S
        if over and not shown:
            # a host seen for the first time, with gigabytes of transcripts:
            # what the cache holds now, the rest with the next poll
            held = titles.get(key) if key else None
            if _cache_valid(held, None, key):
                title, source = held["title"], held["source"]
        elif not (late and shown):
            try:
                title, source = resolve_agent(
                    a, label, tasks, titles=titles, home=home, now=now,
                    names=names)
            except Exception:
                title = source = None
        if shown and (not title or source == "workspace"):
            gone = titles.get(key)
            gone = gone.get("cleared") if isinstance(gone, dict) else None
            if shown.get("title") != gone:
                title, source = shown.get("title"), shown.get("source")
        if title and source:
            out["title"] = title
            out["title_source"] = source
            if key and source != "workspace":
                rec = names.setdefault(key, {})
                rec["shown"] = {"title": title, "source": source}
                if now - rec.get("at", 0) > 86400:
                    rec["at"] = int(now)    # a day's stamp: no write per poll
    changed = {k: v for k, v in titles.items() if before.get(k) is not v}
    merge_cache(changed, before, cache_path)
    names = {k: v for k, v in names.items()
             if isinstance(v, dict) and now - v.get("at", now) < NAMES_KEEP_S}
    if json.dumps(names, sort_keys=True) != was:
        path = names_path(cache_path)
        with _locked(path):
            _set_aside(path)
            # only a record of what files say: whoever read further wins
            disk = load_names(cache_path)
            for k, v in names.items():
                d = disk.get(k)
                if not isinstance(d, dict) or d.get("ino") != v.get("ino") \
                        or d.get("off", 0) <= v.get("off", 0):
                    disk[k] = v
            _save_json(path, {"schema_version": NAMES_SCHEMA,
                              "sessions": disk})


def known_titles(home=None, cache_path=None):
    """{session key: title} the host holds, for whoever lists sessions that
    are not running (the usage record). Workspace fallbacks are not names."""
    out = {}
    for k, v in load_names(cache_path).items():
        t = (v.get("shown") or {}).get("title") if isinstance(v, dict) else None
        if t:
            out[k] = t
    for k, e in load_cache(cache_path).items():
        if isinstance(e, dict) and e.get("title") \
                and (e.get("source") == "manual" or k not in out) \
                and _cache_valid(e, None):
            out[k] = e["title"]
    return out


# --------------------------------------------------------------------------
# children


_CHILD_MEMO_TTL = 900.0
_CHILD_READ_BUDGET = 24               # max child instruction reads per process
_child_reads = [0]


def child_title(path, name, home=None, now=None):
    """A child's display title: the humanized role name, plus the short
    task label derived from the child's own first instruction when one
    yields — `Researcher · Fix parser races`. Never just `subagent`;
    None when even the role is unknown (the phone keeps its fallbacks).
    Returns (title|None, source|None)."""
    home = home or HOME
    now = now if now is not None else time.time()
    role = humanize_role(name)
    label = None
    if path and os.path.isabs(path) and path.endswith(".jsonl") \
            and _is_regular(path) and _under_home(os.path.realpath(path), home) \
            and _child_reads[0] < _CHILD_READ_BUDGET:
        key = (path, _safe_mtime(path), "childlabel")
        hit = _memo_get(key)
        if hit is not None and hit.get("at", 0) > now - _CHILD_MEMO_TTL:
            label = hit.get("label")
        else:
            _child_reads[0] += 1
            turns = first_instructions(path, max_turns=1, window=65536)
            t = derive_title(turns[0]) if turns else None
            label = sanitize_title(t, CHILD_TASK_CAP) if t else None
            _memo_put(key, {"label": label, "at": now})
    if role and label:
        return "%s · %s" % (role, label), "instruction"
    if role:
        return role, "native"           # harness-recorded role metadata
    if label:
        return label, "instruction"
    return None, None


# --------------------------------------------------------------------------
# pending native titles (scheduler launch + manual rename → the live Pi
# extension consumes the entry for its own pane and calls setSessionName)


def enqueue_native(pane_id, title, kind="scheduled", now=None):
    """Queue one native-name delivery for a live Pi pane. Best-effort:
    the wire title is already correct without it (levels 1/3), this only
    makes Pi itself show the same name."""
    t = sanitize_title(title)
    if not t or not PANE_RE.match(pane_id or ""):
        return False
    now = now if now is not None else time.time()
    with _locked(PENDING_FILE):
        return _enqueue(pane_id, t, kind, now)


def _enqueue(pane_id, t, kind, now):
    doc = _load_json(PENDING_FILE)
    entries = doc.get("entries") if doc.get("schema_version") \
        == PENDING_SCHEMA else []
    entries = [e for e in entries if isinstance(e, dict)]
    now_i = int(now)
    entries = [e for e in entries
               if isinstance(e.get("ts"), int)
               and now_i - e["ts"] < PENDING_TTL_S
               and e.get("pane_id") != pane_id]
    entries.append({"pane_id": pane_id, "title": t, "kind": kind,
                    "ts": now_i})
    while len(entries) > PENDING_CAP:
        entries.pop(0)
    _save_json(PENDING_FILE,
               {"schema_version": PENDING_SCHEMA, "entries": entries})
    return True


def consume_native(pane_id, now=None):
    """Extension side: pop the pending entry for one pane (or None)."""
    if not PANE_RE.match(pane_id or ""):
        return None
    now = now if now is not None else time.time()
    doc = _load_json(PENDING_FILE)
    if doc.get("schema_version") != PENDING_SCHEMA:
        return None
    entries = [e for e in doc.get("entries", []) if isinstance(e, dict)]
    now_i = int(now)
    match = None
    keep = []
    for e in entries:
        ts = e.get("ts")
        if not isinstance(ts, int) or now_i - ts >= PENDING_TTL_S:
            continue
        if e.get("pane_id") == pane_id and match is None \
                and isinstance(e.get("title"), str):
            match = e
        else:
            keep.append(e)
    if match is None:
        return None
    _save_json(PENDING_FILE,
               {"schema_version": PENDING_SCHEMA, "entries": keep})
    return sanitize_title(match["title"])


# --------------------------------------------------------------------------
# rename (level 1) — host verb + phone verb


def rename_session(pane_id, title, agent=None, home=None, now=None):
    """Manual override for one pane's session. `title` None/--clear removes
    the override. `agent` is the live herdr row for the pane (the caller
    resolves it); no row → refuse (a pane-guarded override must never be
    written blind). Returns (ok, safe phrase)."""
    home = home or HOME
    now = now if now is not None else time.time()
    if not PANE_RE.match(pane_id or ""):
        return False, "bad pane id"
    if agent is None or not isinstance(agent, dict):
        return False, "pane not found"
    key = session_key(agent, home)
    if not key:
        return False, "session not identified"
    if title is None:
        with _locked(CACHE_FILE):
            _set_aside(CACHE_FILE)
            titles = load_cache()
            prev = titles.get(key)
            if isinstance(prev, dict) and prev.get("source") == "manual":
                # a tombstone, not a delete: the manual name was also
                # delivered into the harness's own session name, which must
                # not resurface as "native" once the human has reset it
                titles[key] = {"cleared": prev.get("title"),
                               "at": int(now)}
                _save_cache(titles)
        return True, None
    t = sanitize_title(title)
    if not t:
        return False, "empty title"
    start = _start_of(agent, key)
    with _locked(CACHE_FILE):
        _set_aside(CACHE_FILE)
        titles = load_cache()
        _store(titles, key, t, "manual", start, pane_id)
        _save_cache(titles)
    # native name too, when the pane is a live Pi session: the extension
    # picks the pending entry up within seconds. (An RPC route exists only
    # for headless `pi --mode rpc` sessions, which never host a herdr pane.)
    if str(agent.get("agent") or "").lower() == "pi":
        try:
            enqueue_native(pane_id, t, kind="manual", now=now)
        except Exception:
            pass
    return True, t


# --------------------------------------------------------------------------
# backfill (one-shot, idempotent; writes ONLY the host cache)


def _root_pi_sessions(home=None):
    """Bounded newest-first [(path, mtime)] of ROOT Pi transcripts: no
    parentSession in the header, and never the run/forks/child layouts."""
    home = home or HOME
    root = os.path.join(home, ".pi", "agent", "sessions")
    out = []
    if not os.path.isdir(root):
        return out
    for entry in os.listdir(root)[:512]:
        d = os.path.join(root, entry)
        if not os.path.isdir(d):
            continue
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            if not n.endswith(".jsonl"):
                continue
            p = os.path.join(d, n)
            mt = _safe_mtime(p)
            if mt is not None and _is_regular(p):
                out.append((p, mt))
    out.sort(key=lambda x: x[1], reverse=True)
    return out


def _root_claude_sessions(home=None):
    """Bounded newest-first [(path, uuid, mtime)] of Claude Code
    transcripts: ~/.claude/projects/<project>/<uuid>.jsonl, regular files
    under $HOME only."""
    home = home or HOME
    root = os.path.join(home, ".claude", "projects")
    out = []
    if not os.path.isdir(root):
        return out
    for entry in os.listdir(root)[:512]:
        d = os.path.join(root, entry)
        if not os.path.isdir(d):
            continue
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            if not n.endswith(".jsonl"):
                continue
            uuid = n[:-len(".jsonl")]
            if not UUID_RE.match(uuid):
                continue
            p = os.path.join(d, n)
            mt = _safe_mtime(p)
            if mt is not None and _is_regular(p) \
                    and _under_home(os.path.realpath(p), home):
                out.append((p, uuid, mt))
    out.sort(key=lambda x: x[2], reverse=True)
    return out


def backfill(dry_run=False, home=None, cache_path=None, limit=512,
             now=None, report_samples=15):
    """One-shot migration (§11): derive titles for root Pi sessions and
    Claude Code transcripts that have no native title and no cache entry,
    and persist level 4-5 titles in the host cache ONLY — existing JSONL
    files are never appended to. Idempotent: a second run is a no-op.
    Returns a report dict."""
    home = home or HOME
    now = now if now is not None else time.time()
    cache_path = cache_path or CACHE_FILE
    before = load_cache(cache_path)
    titles = dict(before)
    derived = {"instruction": 0, "summary": 0}
    skipped = {"named": 0, "child": 0, "cached": 0, "underived": 0}
    claude = {"scanned": 0,
              "derived": {"instruction": 0, "summary": 0},
              "skipped": {"native": 0, "cached": 0, "underived": 0}}
    samples = []
    scanned = 0
    for path, _mt in _root_pi_sessions(home)[:limit]:
        scanned += 1
        h = session_header(path)
        if h.get("parent"):
            skipped["child"] += 1
            continue
        info = pi_native_info(path)
        if info.get("name"):
            turns1 = first_instructions(path, max_turns=1)
            if info.get("marker") or not info.get("only") or not (
                    turns1 and looks_auto_named(info["name"], turns1[0])):
                skipped["named"] += 1
                continue
        if _cache_valid(titles.get(path), None):
            skipped["cached"] += 1
            continue
        turns = first_instructions(path, max_turns=FIRST_TURNS)
        title, tier = derive_from_turns(turns)
        source = "instruction" if title else None
        if not title:
            skipped["underived"] += 1
            continue
        title = sanitize_title(title, WIRE_TITLE_CAP)
        if not title:
            skipped["underived"] += 1
            continue
        derived[source] += 1
        if len(samples) < report_samples:
            samples.append(title)
        if not dry_run:
            e = _store(titles, path, title, source, h.get("ts"))
            if tier == 2:
                e.update(tier=2, turns=len(turns))
    # Claude Code transcripts: same migration, keyed by the session UUID
    # (the identity live panes carry), guarded the same way, cache-only.
    for path, uuid, _mt in _root_claude_sessions(home)[:limit]:
        claude["scanned"] += 1
        if _cache_valid(titles.get(uuid), None):
            claude["skipped"]["cached"] += 1
            continue
        native = claude_native_title(path)
        if native:
            claude["skipped"]["native"] += 1
            continue
        turns = claude_first_instructions(path, max_turns=FIRST_TURNS)
        title, tier = derive_from_turns(turns)
        source = "instruction" if title else None
        if not title:
            claude["skipped"]["underived"] += 1
            continue
        title = sanitize_title(title, WIRE_TITLE_CAP)
        if not title:
            claude["skipped"]["underived"] += 1
            continue
        claude["derived"][source] += 1
        if len(samples) < report_samples:
            samples.append(title)
        if not dry_run:
            e = _store(titles, uuid, title, source, _claude_session_start(path))
            if tier == 2:
                e.update(tier=2, turns=len(turns))
    if not dry_run and (derived["instruction"] or derived["summary"]
                        or claude["derived"]["instruction"]
                        or claude["derived"]["summary"]):
        merge_cache({k: v for k, v in titles.items()
                     if before.get(k) is not v}, before, cache_path)
    return {
        "dry_run": bool(dry_run),
        "scanned": scanned,
        "derived": derived,
        "skipped": skipped,
        "claude": claude,
        "cache_entries": len(load_cache(cache_path)),
        "samples": samples,
    }


# --------------------------------------------------------------------------
# CLI: `remote-agents titles backfill [--dry-run]` (host console)


def _cmd_backfill(argv):
    dry = "--dry-run" in argv
    if [a for a in argv if a not in ("--dry-run",)]:
        print("usage: remote-agents titles backfill [--dry-run]",
              file=sys.stderr)
        return 2
    report = backfill(dry_run=dry)
    print(json.dumps(report, separators=(",", ":")))
    return 0


def main(argv):
    if argv[:1] == ["backfill"]:
        return _cmd_backfill(argv[1:])
    print("usage: remote-agents titles backfill [--dry-run]",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
