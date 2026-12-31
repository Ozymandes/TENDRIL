"""Stream E unit tests — the v0.3.2 naming stack's new pure functions and
hermetic verb runs:

- duplicate third-party naming-package detection (bin/tendril_naming.py)
  + parity with the vendored TS detector (pi/tendril-auto-name/detect.ts
  via node — skipped when node is unavailable) + list parity with
  third-party-naming-packages.json;
- the SIMPLIFIED reader precedence (bin/tendril_titles.py): the `llm`
  level (below manual/native/scheduler, above the deriver; marker- and
  cache-sourced; cleared tombstones win), `summary`-source cache entries
  no longer served (no DERIVER_VERSION bump), and the herdr mirror rule
  (a label equal to the manual rename falls to the recency logic — a
  newer native rename wins; FAILS-BEFORE documented: the pre-v0.3.2
  reader returned "herdr" for every one of these);
- `naming migrate` counting (targeted dv=0 stamping; nothing else
  touched; --dry-run writes nothing);
- verb argument parsing (pure);
- the FULL verb lifecycle against a TEMP home only (install idempotence +
  self-check + refusal/remediation + --replace-third-party, status,
  enable's static registry check against a synthetic catalog binary,
  disable, rollback) — NEVER the real home;
- registry_check itself: models.json layer, binary layer, chunk-boundary
  scan, honest available-models listing on a miss.

Hermetic: temp homes/temp binaries only; no herdr; no network (the pi
binary is only ever READ by the static check, never run).
"""
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(REPO, "bin")
VENDORED = os.path.join(REPO, "pi", "tendril-auto-name")

import naming_harness as nh                     # noqa: E402


def load_mod(name, path):
    loader = SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


tt = load_mod("tendril_titles_naming_tests", os.path.join(BIN, "tendril_titles.py"))
nm = load_mod("tendril_naming_tests", os.path.join(BIN, "tendril_naming.py"))
sys.modules["tendril_titles"] = tt              # for nm.cmd_migrate's import


def _agent(path=None, harness="pi", name=None, pane="w9:pA", pane_label=None):
    a = {"pane_id": pane, "agent": harness, "agent_status": "idle",
         "name": name}
    if pane_label:
        a["pane_label"] = pane_label
    if path:
        a["agent_session"] = {"agent": harness, "kind": "path",
                              "source": "herdr:pi", "value": path}
    return a


# a synthetic catalog shaped like Pi's embedded zai.json, for the static
# registry check (never the real binary)
def _catalog_binary(dir_path, provider="zai", models=("glm-5.3-flash",
                                                      "glm-5.2",
                                                      "glm-5.3")):
    entries = ", ".join(
        '"chat:%s": { id: "%s", name: "X %s", api: "openai-completions", '
        'provider: "%s", baseUrl: "https://example.invalid/api" }'
        % (m, m, m.upper(), provider) for m in models)
    blob = ("var %s_default = { \"openai-completions\": { %s } };\n"
            % (provider, entries)).encode()
    p = os.path.join(dir_path, "pi-fake-catalog")
    with open(p, "wb") as f:
        f.write(blob)
    return p


class CollisionDetection(unittest.TestCase):
    def test_normalize(self):
        f = nm.normalize_package_entry
        self.assertEqual(f("npm:pi-auto-session-name"), "pi-auto-session-name")
        self.assertEqual(f("npm:pi-auto-session-name@0.1.1"),
                         "pi-auto-session-name")
        self.assertEqual(f("git:github.com/edxeth/pi-auto-session-titles@v1"),
                         "edxeth/pi-auto-session-titles")
        self.assertEqual(f("git:github.com/edxeth/pi-auto-session-titles"),
                         "edxeth/pi-auto-session-titles")
        self.assertEqual(f("@pixu1980/pi-sessions"), "@pixu1980/pi-sessions")
        self.assertEqual(f("@pixu1980/pi-sessions@2.0.0"),
                         "@pixu1980/pi-sessions")
        self.assertEqual(f("pi-sessions-turbo"), "pi-sessions-turbo")
        self.assertEqual(f(""), "")
        self.assertEqual(f(None), "")

    def test_settings_package_collisions(self):
        got = nm.detect_naming_collisions(
            ["npm:pi-zai-mcp", "npm:pi-auto-session-name",
             "git:github.com/edxeth/pi-auto-session-titles@v1"],
            ["tendril-session-title.ts", "herdr-agent-state.ts"])
        self.assertEqual([(c["kind"], c["match"]) for c in got],
                         [("settings-package", "pi-auto-session-name"),
                          ("settings-package", "edxeth/pi-auto-session-titles")])
        for c in got:
            self.assertIn("--replace-third-party", c["remediation"])

    def test_extension_dir_collisions(self):
        got = nm.detect_naming_collisions(
            [], ["pi-sessions", "pi-session-auto-rename.ts",
                 "pi-sessions-turbo", "tendril-session-title.ts"])
        self.assertEqual([(c["kind"], c["entry"], c["match"]) for c in got],
                         [("extension-dir", "pi-sessions", "@pixu1980/pi-sessions"),
                          ("extension-dir", "pi-session-auto-rename.ts",
                           "pi-session-auto-rename"),
                          ("extension-dir", "pi-sessions-turbo",
                           "pi-sessions-turbo")])

    def test_clean_host_and_garbage(self):
        self.assertEqual(nm.detect_naming_collisions(
            ["npm:pi-subagents", "npm:@tintinweb/pi-subagents",
             "npm:context-mode", "git:github.com/x/pi-optoharness@main"],
            ["tendril-session-title.ts", "herdr-agent-state.ts"]), [])
        self.assertEqual(nm.detect_naming_collisions(
            [42, "", None], [None, 7]), [])
        # our own install never collides
        self.assertEqual(nm.detect_naming_collisions(
            [], ["tendril-auto-name", "tendril-auto-name.ts"]), [])

    def test_known_list_matches_vendored_json(self):
        with open(os.path.join(VENDORED,
                               "third-party-naming-packages.json"),
                  encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(sorted(data), sorted(nm.KNOWN_NAMING_PACKAGES),
                         "embedded fallback list must match the vendored JSON")
        self.assertEqual(nm.load_known_namers(VENDORED), data)
        # fallback when the tree is unreadable
        self.assertEqual(nm.load_known_namers("/nonexistent-path"),
                         list(nm.KNOWN_NAMING_PACKAGES))

    def test_ts_detector_parity_via_node(self):
        if nh.find_node() is None:
            self.skipTest("node not available")
        r = subprocess.run([nh.find_node(), nh.DETECT_TEST],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0,
                         "TS detector parity failed:\n%s%s"
                         % (r.stdout, r.stderr))
        self.assertIn("parity holds", r.stdout)


class LlmPrecedence(unittest.TestCase):
    """The `llm` level: below manual/native/scheduler, above instruction.

    Every resolve here runs against a temp home and synthetic
    transcripts; no real state, no network."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tendril-naming-home-")
        self.sess = os.path.join(self.home, "sessions")
        os.makedirs(os.path.join(self.sess, "w", "--h--"), exist_ok=True)
        self.T0 = 1_800_000_000

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def write_pi(self, rel, body):
        p = os.path.join(self.sess, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        return p

    def resolve(self, agent, titles=None, tasks=None):
        return tt.resolve_agent(agent, "tendril", tasks or [],
                                titles=titles if titles is not None else {},
                                home=self.home)

    def test_llm_marker_name_is_generated_level(self):
        p = self.write_pi("w/--h--/llm.jsonl", nh.pi_session(
            self.T0, "Rewrite the pairing bloom timings",
            name="Pairing Bloom Polish",
            markers=[("llm", "Pairing Bloom Polish", 3)]))
        self.assertEqual(self.resolve(_agent(p)),
                         ("Pairing Bloom Polish", "llm"))

    def test_llm_below_manual(self):
        p = self.write_pi("w/--h--/llm2.jsonl", nh.pi_session(
            self.T0, "Rewrite the pairing bloom timings",
            name="Pairing Bloom Polish",
            markers=[("llm", "Pairing Bloom Polish", 3)]))
        key = os.path.realpath(p)
        titles = {key: {"title": "From the phone", "source": "manual",
                        "at": self.T0 + 50}}
        self.assertEqual(self.resolve(_agent(p), titles),
                         ("From the phone", "manual"))

    def test_llm_below_scheduler(self):
        p = self.write_pi("w/--h--/llm3.jsonl", nh.pi_session(
            self.T0, "Audit the capacity adapter math",
            name="Capacity Adapter Audit",
            markers=[("llm", "Capacity Adapter Audit", 3)]))
        tasks = [{"pane_id": "w9:pA", "title": "Capacity audit",
                  "state": "RUNNING", "started_at": self.T0 + 10,
                  "target": {"kind": "new"}}]
        self.assertEqual(self.resolve(_agent(p), tasks=tasks),
                         ("Capacity audit", "scheduler"))

    def test_llm_marker_sticks_to_its_name_only(self):
        """A human rename AFTER the generated name: the marker is keyed to
        the name it annotated — the new session_info name is unmarked, so
        it is a human native, ranked at level 2."""
        p = self.write_pi("w/--h--/llm4.jsonl", nh.pi_session(
            self.T0, "Rewrite the pairing bloom timings",
            name="Pairing Bloom Polish",
            markers=[("llm", "Pairing Bloom Polish", 3)],
            extra_names=[("My Own Name", 600)]))
        self.assertEqual(self.resolve(_agent(p)),
                         ("My Own Name", "native"))

    def test_llm_cache_entry(self):
        """A source-llm cache entry (a host-side naming job's write) ranks
        at the same level; no dv stamping involved."""
        p = self.write_pi("w/--h--/llm5.jsonl", nh.pi_session(
            self.T0, "Stabilize the tendril attach handshake"))
        key = os.path.realpath(p)
        titles = {key: {"title": "Attach Handshake Stabilized",
                        "source": "llm", "at": self.T0 + 30,
                        "session_start": self.T0}}
        self.assertEqual(self.resolve(_agent(p), titles),
                         ("Attach Handshake Stabilized", "llm"))

    def test_llm_above_instruction_deriver(self):
        p = self.write_pi("w/--h--/llm6.jsonl", nh.pi_session(
            self.T0, "Audit the capacity adapter math"))
        key = os.path.realpath(p)
        titles = {key: {"title": "Attach Handshake Stabilized",
                        "source": "llm", "at": self.T0 + 30,
                        "session_start": self.T0}}
        self.assertEqual(self.resolve(_agent(p), titles),
                         ("Attach Handshake Stabilized", "llm"))

    def test_cleared_tombstone_beats_llm(self):
        p = self.write_pi("w/--h--/llm7.jsonl", nh.pi_session(
            self.T0, "Rewrite the pairing bloom timings",
            name="Pairing Bloom Polish",
            markers=[("llm", "Pairing Bloom Polish", 3)]))
        key = os.path.realpath(p)
        titles = {key: {"cleared": "Pairing Bloom Polish",
                        "at": self.T0 + 60}}
        title, source = self.resolve(_agent(p), titles)
        self.assertEqual(source, "instruction")
        self.assertNotEqual(title, "Pairing Bloom Polish")

    def test_llm_never_reported_without_provenance(self):
        """Disabled/failed naming: the same conversation has NO marker and
        no llm cache entry — the chain never reports llm (deriver
        fallback instead)."""
        p = self.write_pi("w/--h--/llm8.jsonl", nh.pi_session(
            self.T0, "Audit the capacity adapter math"))
        title, source = self.resolve(_agent(p))
        self.assertEqual((title, source), ("Audit the capacity adapter math",
                                           "instruction"))

    def test_start_pin_gates_llm_cache_entry(self):
        """Pane reuse: a new session in the same pane identity path never
        inherits the old llm entry."""
        p = self.write_pi("w/--h--/llm9.jsonl", nh.pi_session(
            self.T0 + 5000, "Audit the capacity adapter math"))
        key = os.path.realpath(p)
        titles = {key: {"title": "Old Session Title", "source": "llm",
                        "at": self.T0, "session_start": self.T0}}
        title, source = self.resolve(_agent(p), titles)
        self.assertEqual(source, "instruction")


class SummaryInvalidation(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tendril-naming-sum-")
        self.sess = os.path.join(self.home, "sessions")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def _transcript(self):
        os.makedirs(os.path.join(self.sess, "w", "--h--"), exist_ok=True)
        p = os.path.join(self.sess, "w", "--h--", "s.jsonl")
        with open(p, "w", encoding="utf-8") as f:
            f.write(nh.pi_session(1_800_000_000,
                                  "Audit the capacity adapter math"))
        return p

    def test_retired_summary_entries_are_never_served(self):
        p = self._transcript()
        key = os.path.realpath(p)
        titles = {key: {"title": "UI gdk4", "source": "summary",
                        "dv": tt.DERIVER_VERSION, "at": 1_800_000_100,
                        "session_start": 1_800_000_000}}
        self.assertFalse(tt._cache_valid(titles[key], 1_800_000_000),
                         "summary entries must be hard-invalid (no dv bump)")
        title, source = tt.resolve_agent(_agent(p), "tendril", [],
                                         titles=dict(titles),
                                         home=self.home)
        self.assertEqual((title, source), ("Audit the capacity adapter math",
                                           "instruction"))
        self.assertNotEqual(title, "UI gdk4")

    def test_no_deriver_version_bump_needed(self):
        self.assertEqual(tt.DERIVER_VERSION, 2,
                         "the targeted fix must NOT bump the deriver")

    def test_instruction_entries_still_dv_gated(self):
        entry = {"title": "x", "source": "instruction", "dv": 1}
        self.assertFalse(tt._cache_valid(entry, None))
        entry["dv"] = tt.DERIVER_VERSION
        self.assertTrue(tt._cache_valid(entry, None))

    def test_derive_summary_contract_kept(self):
        """derive_summary stays (vector-pinned) but is never served as a
        source again."""
        self.assertEqual(
            tt.derive_summary(["the CA field density drops near the meter "
                               "cells",
                               "render the density as a heat map"]),
            "CA density")
        self.assertIn("summary", tt.SOURCES)
        self.assertIn("llm", tt.SOURCES)


class HerdrMirrorRule(unittest.TestCase):
    """herdr label kept at top for explicit renames; a label EQUAL to the
    manual rename is its mirror → the manual/native recency tie-break
    governs. FAILS-BEFORE: the pre-v0.3.2 reader returned "herdr" in the
    mirror cases below, silently outranking a newer native rename."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tendril-naming-hm-")
        self.sess = os.path.join(self.home, "sessions")
        self.T0 = 1_800_000_000

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def _write(self, rel, body):
        os.makedirs(os.path.dirname(os.path.join(self.sess, rel)),
                    exist_ok=True)
        p = os.path.join(self.sess, rel)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        return p

    def resolve(self, agent, titles):
        return tt.resolve_agent(agent, "tendril", [], titles=titles,
                                home=self.home)

    def test_unexplained_label_still_wins(self):
        p = self._write("w/--h--/h1.jsonl", nh.pi_session(
            self.T0, "Audit the capacity adapter math",
            name="Pi side name"))
        titles = {os.path.realpath(p): {
            "title": "Phone name", "source": "manual", "at": self.T0 + 9}}
        agent = _agent(p, pane_label="Updater reliability")
        self.assertEqual(self.resolve(agent, titles),
                         ("Updater reliability", "herdr"))

    def test_label_only_evidence_wins(self):
        p = self._write("w/--h--/h2.jsonl", nh.pi_session(
            self.T0, "Audit the capacity adapter math"))
        self.assertEqual(self.resolve(_agent(p, pane_label="Focus runner"),
                                      {}),
                         ("Focus runner", "herdr"))

    def test_mirror_with_newer_native_loses_to_it(self):
        p = self._write("w/--h--/h3.jsonl", nh.pi_session(
            self.T0, "x", name="Typed in Pi",
            extra_names=[("Typed in Pi 2", 900)]))
        key = os.path.realpath(p)
        titles = {key: {"title": "From the phone", "source": "manual",
                        "at": self.T0 + 300}}
        agent = _agent(p, pane_label="From the phone")
        self.assertEqual(self.resolve(agent, titles),
                         ("Typed in Pi 2", "native"))

    def test_mirror_without_native_reports_manual(self):
        p = self._write("w/--h--/h4.jsonl", nh.pi_session(
            self.T0, "Audit the capacity adapter math"))
        key = os.path.realpath(p)
        titles = {key: {"title": "Phone name", "source": "manual",
                        "at": self.T0 + 300}}
        agent = _agent(p, pane_label="Phone name")
        self.assertEqual(self.resolve(agent, titles),
                         ("Phone name", "manual"))

    def test_mirror_recency_native_older_manual_newer(self):
        p = self._write("w/--h--/h5.jsonl", nh.pi_session(
            self.T0, "x", name="Typed in Pi",
            extra_names=[("Typed in Pi", 10)]))
        key = os.path.realpath(p)
        titles = {key: {"title": "From the phone", "source": "manual",
                        "at": self.T0 + 900}}
        agent = _agent(p, pane_label="From the phone")
        self.assertEqual(self.resolve(agent, titles),
                         ("From the phone", "manual"))

    def test_scheduler_routing_token_never_a_label(self):
        p = self._write("w/--h--/h6.jsonl", nh.pi_session(
            self.T0, "Audit the capacity adapter math"))
        self.assertEqual(self.resolve(
            _agent(p, name="tendril-4be22c0a", pane_label="tendril-4be22c0a"),
            {}), ("Audit the capacity adapter math", "instruction"))


class Migrate(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tendril-naming-mig-")
        self.cache = os.path.join(self.home, "state", "session-titles.json")
        os.makedirs(os.path.dirname(self.cache), exist_ok=True)
        titles = {
            "k1": {"title": "UI gdk4", "source": "summary",
                   "dv": 2, "at": 1, "session_start": 100},
            "k2": {"title": "GLM julius", "source": "summary",
                   "dv": 2, "at": 2, "session_start": 200},
            "k3": {"title": "Already stale", "source": "summary",
                   "dv": 1, "at": 3},
            "k4": {"title": "Human name", "source": "manual", "at": 4},
            "k5": {"title": "Derived", "source": "instruction",
                   "dv": 2, "at": 5},
            "k6": {"title": "Generated", "source": "llm", "at": 6},
            "k7": {"title": "Scheduled", "source": "scheduler", "at": 7},
        }
        with open(self.cache, "w", encoding="utf-8") as f:
            json.dump({"schema_version": 1, "titles": titles}, f)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def _titles(self):
        with open(self.cache, encoding="utf-8") as f:
            return json.load(f)["titles"]

    def test_migrate_stamps_only_served_summary_entries(self):
        out = io.StringIO()
        rc = nm.cmd_migrate({"dry": False, "cache_path": self.cache},
                            home=self.home, stdout=out)
        self.assertEqual(rc, 0)
        self.assertIn("3 total, 2 were served, stamped 2", out.getvalue())
        t = self._titles()
        self.assertEqual(t["k1"]["dv"], 0)
        self.assertEqual(t["k2"]["dv"], 0)
        self.assertEqual(t["k3"]["dv"], 1)      # already stale: untouched
        self.assertNotIn("dv", t["k4"])          # manual untouched
        self.assertEqual(t["k5"]["dv"], 2)       # instruction untouched
        self.assertNotIn("dv", t["k6"])          # llm untouched
        self.assertNotIn("dv", t["k7"])          # scheduler untouched
        # no DERIVER_VERSION bump happened
        self.assertEqual(tt.DERIVER_VERSION, 2)

    def test_migrate_idempotent(self):
        nm.cmd_migrate({"dry": False, "cache_path": self.cache},
                       home=self.home, stdout=io.StringIO())
        out = io.StringIO()
        rc = nm.cmd_migrate({"dry": False, "cache_path": self.cache},
                            home=self.home, stdout=out)
        self.assertEqual(rc, 0)
        self.assertIn("0 were served", out.getvalue())

    def test_migrate_dry_run_writes_nothing(self):
        before = self._titles()
        out = io.StringIO()
        rc = nm.cmd_migrate({"dry": True, "cache_path": self.cache},
                            home=self.home, stdout=out)
        self.assertEqual(rc, 0)
        self.assertIn("dry run: would stamp 2 invalid", out.getvalue())
        self.assertEqual(self._titles(), before)


class ArgParsing(unittest.TestCase):
    def test_valid(self):
        cases = [
            (["install"], {"verb": "install", "replace": False,
                           "source": None}),
            (["install", "--replace-third-party"],
             {"verb": "install", "replace": True}),
            (["install", "--source", "/tmp/x"], {"verb": "install",
                                                 "source": "/tmp/x"}),
            (["status"], {"verb": "status"}),
            (["enable"], {"verb": "enable", "provider": None,
                          "model": None}),
            (["enable", "--provider", "zai", "--model", "glm-5.3-flash"],
             {"verb": "enable", "provider": "zai",
              "model": "glm-5.3-flash"}),
            (["disable"], {"verb": "disable"}),
            (["migrate"], {"verb": "migrate", "dry": False}),
            (["migrate", "--dry-run"], {"verb": "migrate", "dry": True}),
            (["rollback"], {"verb": "rollback"}),
        ]
        for argv, expect in cases:
            args, err = nm.parse_naming_args(argv)
            self.assertIsNone(err, "argv %r: %s" % (argv, err))
            for k, v in expect.items():
                self.assertEqual(args[k], v, "argv %r field %s" % (argv, k))

    def test_invalid(self):
        for argv in ([], ["frobnicate"], ["install", "extra"],
                     ["install", "--wat"], ["enable", "--dry-run"],
                     ["enable", "--provider"], ["status", "--dry-run"],
                     ["migrate", "--source", "/x"], ["install", "--source"]):
            args, err = nm.parse_naming_args(argv)
            self.assertIsNone(args, "argv %r should not parse" % (argv,))
            self.assertTrue(err)


class VerbLifecycle(unittest.TestCase):
    """The full install/status/enable/disable/rollback lifecycle against
    a TEMP home. Tests never run these against the real home."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tendril-naming-lc-")
        self.out = io.StringIO()
        self.err = io.StringIO()
        os.makedirs(os.path.join(self.home, ".pi", "agent", "extensions"),
                    exist_ok=True)
        self.settings = os.path.join(self.home, ".pi", "agent",
                                     "settings.json")
        with open(self.settings, "w", encoding="utf-8") as f:
            json.dump({"packages": ["npm:pi-zai-mcp"], "extensions": []}, f)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def settings_untouched(self):
        """The VERBS must never write settings.json: the file right now
        must equal what it was right before the last verb call."""
        with open(self.settings, "rb") as f:
            self.assertEqual(f.read(), self.settings_before,
                             "settings.json must never be touched")

    def install(self, argv=("install",)):
        with open(self.settings, "rb") as f:
            self.settings_before = f.read()
        rc = nm.main(list(argv), home=self.home, stdout=self.out,
                     stderr=self.err)
        self.settings_untouched()
        return rc

    def run_verb(self, argv):
        with open(self.settings, "rb") as f:
            self.settings_before = f.read()
        self.out = io.StringIO()
        self.err = io.StringIO()
        return nm.main(list(argv), home=self.home, stdout=self.out,
                       stderr=self.err)

    def test_install_status_idempotence_selfcheck(self):
        self.assertEqual(self.install(), 0)
        idir = nm.install_dir(self.home)
        for name in nm.INSTALL_FILES:
            self.assertTrue(os.path.isfile(os.path.join(idir, name)),
                            "%s missing" % name)
        self.assertEqual(os.stat(os.path.join(idir, "index.ts")).st_mode
                         & 0o777, 0o644)
        stamp = nm.read_stamp(self.home)
        self.assertEqual(stamp["version"], nm.VENDORED_VERSION)
        self.assertEqual(stamp["upstream"], "pi-auto-session-name@0.1.1")
        self.assertIn("index.ts", stamp["files"])
        # self-check: stamped hash == actual file hash == source hash
        for name, want in stamp["files"].items():
            got = nm.sha256_file(os.path.join(idir, name))
            src = nm.sha256_file(os.path.join(VENDORED, name))
            self.assertEqual(got, want, name)
            self.assertEqual(got, src, name)
        # exactly one discovery form: no package.json, no test files
        listing = sorted(os.listdir(idir))
        self.assertNotIn("package.json", listing)
        self.assertNotIn("test", listing)
        # test/ and detect.ts stay out of the installed tree
        self.assertNotIn("detect.ts", listing)
        self.assertNotIn("config.example.json", listing)
        # status
        self.out = io.StringIO()
        self.assertEqual(nm.main(["status"], home=self.home,
                                 stdout=self.out), 0)
        self.assertIn("installed: %s" % nm.VENDORED_VERSION,
                      self.out.getvalue())
        self.assertIn("intact", self.out.getvalue())
        self.assertIn("enabled: no", self.out.getvalue())
        # idempotent second install is a no-op
        self.out = io.StringIO()
        self.assertEqual(self.install(), 0)
        self.assertIn("already installed", self.out.getvalue())
        # tamper → status reports MODIFIED; re-install restores
        with open(os.path.join(idir, "index.ts"), "a", encoding="utf-8") as f:
            f.write("\n// tampered\n")
        self.out = io.StringIO()
        self.assertEqual(nm.main(["status"], home=self.home,
                                 stdout=self.out), 0)
        self.assertIn("MODIFIED", self.out.getvalue())
        self.out = io.StringIO()
        self.assertEqual(self.install(), 0)
        self.assertNotIn("already installed", self.out.getvalue())
        stamp, drift = nm.verify_install(self.home)
        self.assertEqual(drift, [])

    def test_install_refuses_third_party_with_remediation(self):
        with open(self.settings, "w", encoding="utf-8") as f:
            json.dump({"packages": ["npm:pi-auto-session-name"],
                       "extensions": []}, f)
        self.out = io.StringIO()
        rc = self.install()
        self.assertEqual(rc, 3)
        text = self.out.getvalue()
        self.assertIn("refusing", text)
        self.assertIn("npm:pi-auto-session-name", text)
        self.assertIn("--replace-third-party", text)
        self.assertFalse(os.path.isdir(nm.install_dir(self.home)))
        # the flag unblocks (and reports the override)
        self.out = io.StringIO()
        self.assertEqual(self.install(("install", "--replace-third-party")),
                         0)
        self.assertIn("--replace-third-party", self.out.getvalue())
        # an extensions-dir collision refuses too
        shutil.rmtree(nm.install_dir(self.home))
        with open(self.settings, "w", encoding="utf-8") as f:
            json.dump({"packages": [], "extensions": []}, f)
        os.makedirs(os.path.join(nm.extensions_dir(self.home), "pi-sessions"))
        self.out = io.StringIO()
        self.assertEqual(self.install(), 3)
        self.assertIn("pi-sessions", self.out.getvalue())

    def test_enable_requires_install_and_static_registry(self):
        rc = self.run_verb(["enable"])
        self.assertEqual(rc, 1)
        self.assertIn("not installed", self.err.getvalue())
        self.assertEqual(self.install(), 0)
        # unknown model: honest refusal + available list (synthetic binary)
        binp = _catalog_binary(self.home)
        self.out = io.StringIO()
        self.err = io.StringIO()
        rc = nm.main(["enable", "--model", "nope-9"], home=self.home,
                     stdout=self.out, stderr=self.err, binaries=[binp])
        self.assertEqual(rc, 1)
        text = self.err.getvalue()
        self.assertIn("refusing to enable", text)
        self.assertIn("zai/nope-9 not found", text)
        self.assertIn("glm-5.3-flash", text)     # the available list
        self.assertFalse(os.path.exists(nm.config_path(self.home)))
        # the default candidate resolves against the synthetic catalog
        self.out = io.StringIO()
        self.err = io.StringIO()
        rc = nm.main(["enable"], home=self.home, stdout=self.out,
                     stderr=self.err, binaries=[binp])
        self.assertEqual(rc, 0)
        with open(nm.config_path(self.home), encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertEqual(cfg["provider"], "zai")
        self.assertEqual(cfg["model"], "glm-5.3-flash")
        self.assertTrue(cfg["automatic"])
        self.assertEqual(cfg["maxTitleChars"], 40)
        self.assertEqual(cfg["cooldownMs"], 300000)
        stamp = nm.read_stamp(self.home)
        self.assertTrue(stamp.get("config_created"))
        self.assertIn("privacy", self.out.getvalue())
        self.settings_untouched()
        # enable backs up nothing when no prior config existed
        self.assertFalse(os.path.exists(nm.backup_path(self.home)))

    def test_enable_then_disable_then_rollback(self):
        self.assertEqual(self.install(), 0)
        binp = _catalog_binary(self.home)
        self.assertEqual(nm.main(["enable"], home=self.home,
                                 stdout=self.out, binaries=[binp]), 0)
        # a second enable (changed model) keeps the FIRST config backup
        with open(nm.config_path(self.home), encoding="utf-8") as f:
            first = f.read()
        self.assertEqual(nm.main(["enable", "--provider", "zai",
                                  "--model", "glm-5.2"],
                                 home=self.home, stdout=self.out,
                                 binaries=[binp]), 0)
        with open(nm.backup_path(self.home), encoding="utf-8") as f:
            self.assertEqual(f.read(), first)
        # disable rewrites automatic:false, keeps the rest
        self.assertEqual(nm.main(["disable"], home=self.home,
                                 stdout=self.out), 0)
        with open(nm.config_path(self.home), encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertFalse(cfg["automatic"])
        self.assertEqual(cfg["model"], "glm-5.2")
        # status reflects it
        self.out = io.StringIO()
        nm.main(["status"], home=self.home, stdout=self.out)
        self.assertIn("no — automatic:false", self.out.getvalue())
        # rollback removes the files; the config is restored from the
        # backup (the first enable's content), backup removed
        self.assertEqual(self.run_verb(["rollback"]), 0)
        self.assertFalse(os.path.isdir(nm.install_dir(self.home)))
        with open(nm.config_path(self.home), encoding="utf-8") as f:
            restored = json.load(f)
        self.assertEqual((restored["provider"], restored["model"],
                          restored["automatic"]),
                         ("zai", "glm-5.3-flash", True))
        self.assertFalse(os.path.exists(nm.backup_path(self.home)))
        self.out = io.StringIO()
        self.assertEqual(nm.main(["status"], home=self.home,
                                 stdout=self.out), 0)
        self.assertIn("not installed", self.out.getvalue())

    def test_rollback_restores_prior_config_backup(self):
        self.assertEqual(self.install(), 0)
        binp = _catalog_binary(self.home)
        # a pre-existing config gets backed up at first enable
        with open(nm.config_path(self.home), "w", encoding="utf-8") as f:
            json.dump({"provider": "x", "model": "y", "automatic": False},
                      f)
        self.assertEqual(nm.main(["enable"], home=self.home,
                                 stdout=self.out, binaries=[binp]), 0)
        self.assertTrue(os.path.exists(nm.backup_path(self.home)))
        self.assertEqual(nm.main(["rollback"], home=self.home,
                                 stdout=self.out), 0)
        with open(nm.config_path(self.home), encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertEqual((cfg["provider"], cfg["model"], cfg["automatic"]),
                         ("x", "y", False))
        self.assertFalse(os.path.exists(nm.backup_path(self.home)))

    def test_rollback_refuses_an_unknown_directory(self):
        idir = nm.install_dir(self.home)
        os.makedirs(idir)
        with open(os.path.join(idir, "something.ts"), "w") as f:
            f.write("// not ours\n")
        rc = self.run_verb(["rollback"])
        self.assertEqual(rc, 1)
        self.assertIn("no TENDRIL version stamp", self.err.getvalue())
        self.assertTrue(os.path.isdir(idir), "must not delete a foreign dir")

    def test_status_when_not_installed(self):
        self.out = io.StringIO()
        rc = nm.main(["status"], home=self.home, stdout=self.out)
        self.assertEqual(rc, 0)
        self.assertIn("not installed", self.out.getvalue())
        self.assertIn("collisions: none", self.out.getvalue())

    def test_install_missing_source_refuses(self):
        rc = self.run_verb(["install", "--source", "/nonexistent"])
        self.assertEqual(rc, 1)
        self.assertIn("cannot locate the vendored naming tree",
                      self.err.getvalue())
        self.assertFalse(os.path.isdir(nm.install_dir(self.home)))


class RegistryCheck(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tendril-naming-reg-")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def test_models_json_layer(self):
        mj = {"providers": {"zai": {"models": [{"id": "mine-1"}]}}}
        ok, detail, avail = nm.registry_check("zai", "mine-1",
                                              models_json=mj)
        self.assertTrue(ok)
        self.assertIn("models.json", detail)
        ok, detail, avail = nm.registry_check("zai", "nope", models_json=mj)
        self.assertFalse(ok)
        self.assertEqual(avail, ["mine-1"])

    def test_binary_layer_and_available_listing(self):
        binp = _catalog_binary(self.home)
        ok, detail, avail = nm.registry_check("zai", "glm-5.3-flash",
                                              binary_paths=[binp])
        self.assertTrue(ok)
        self.assertIn("built-in catalog", detail)
        ok, detail, avail = nm.registry_check("zai", "nope",
                                              binary_paths=[binp])
        self.assertFalse(ok)
        self.assertEqual(avail, ["glm-5.3-flash", "glm-5.2", "glm-5.3"])

    def test_chunk_boundary_scan(self):
        """The catalog entry straddling an 8 MiB chunk boundary must be
        found (the scan keeps an overlap tail)."""
        p = os.path.join(self.home, "big")
        pad = b"#" * (8 * 1024 * 1024 - 40)
        entry = (b'"chat:edge-model": { id: "edge-model", '
                 b'name: "Edge", api: "openai-completions", '
                 b'provider: "zai", baseUrl: "https://e.invalid" }')
        with open(p, "wb") as f:
            f.write(pad + entry)
        ok, _, _ = nm.registry_check("zai", "edge-model", binary_paths=[p])
        self.assertTrue(ok)

    def test_missing_paths_and_corrupt_models_json(self):
        ok, _, avail = nm.registry_check("zai", "glm-5.3-flash",
                                         models_json=None, binary_paths=[])
        self.assertFalse(ok)
        self.assertEqual(avail, [])
        ok, _, _ = nm.registry_check("zai", "glm-5.3-flash",
                                     binary_paths=["/nonexistent"])
        self.assertFalse(ok)


class RealPiStaticCheck(unittest.TestCase):
    """The enable-time check OUTCOME on this machine's Pi install: a
    read-only static registry scan of the real pi binary (the binary is
    never executed; nothing is enabled). Records the answer the report
    cites; skips when no pi binary resolves."""

    def test_zai_glm_5_3_flash_resolves(self):
        pi_bin = shutil.which("pi")
        if not pi_bin:
            for pattern in ("/home/seeno/.local/share/mise/installs/"
                            "pi/*/pi/pi",
                            os.path.join(nh._REAL_HOME,
                                         ".local/share/mise/installs/"
                                         "pi/*/pi/pi")):
                import glob as _glob
                hits = sorted(_glob.glob(pattern))
                if hits:
                    pi_bin = hits[-1]
                    break
        if not pi_bin:
            self.skipTest("no pi binary found")
        ok, detail, avail = nm.registry_check("zai", "glm-5.3-flash",
                                              models_json=None,
                                              binary_paths=[pi_bin])
        print("static registry check on %s: ok=%s detail=%s avail=%s"
              % (pi_bin, ok, detail, (avail or [])[:8]))
        self.assertTrue(ok, "zai/glm-5.3-flash must resolve in the "
                            "built-in catalog of %s" % pi_bin)


if __name__ == "__main__":
    unittest.main()
