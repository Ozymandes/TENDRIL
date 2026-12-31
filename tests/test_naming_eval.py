"""Stream D — the naming EVALUATION harness (hermetic).

Synthetic, sanitized fixtures ONLY (built from the audit's cache-shape
descriptions + invented conversations — never real transcript content).
The LLM call is faked at the pi-ai compat boundary (test/fake-compat.mjs
through the loader hook): NO network, NO external provider contact — the
extension under test is the vendored pi/tendril-auto-name.

Scenarios (each driven through the extension's real event flow —
session_start / agent_settled / session_info_changed / /auto-name):
  active session · long session with a compaction summary · short task ·
  thin evidence (user message only → no naming) · manually named (never
  renamed) · provider outage (error → no name written + warn-once +
  cooldown) · duplicate fingerprint (cooldown skip) · changed excerpt
  (eligible again) · marker provenance written on success · disabled by
  default (opt-in default-off) · /auto-name works while automatic:false ·
  prompt normalization + wire cap · in-flight abort when a human renames.

OLD-vs-NEW host chain comparison (pure Python, always runs): for the same
fixture transcripts, assert what the NEW reader (bin/tendril_titles.py)
reports — the llm title when enabled+healthy (provenance marker present),
the deriver fallback when disabled/failed, and that retired `summary`
garbage is never served again.

node is located without PATH (see naming_harness.find_node); the node
scenarios skip when no node binary exists, the host-chain asserts always
run.
"""
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(REPO, "bin")

import naming_harness as nh                     # noqa: E402


def load_mod(name, path):
    loader = SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


tt = load_mod("tendril_titles_eval", os.path.join(BIN, "tendril_titles.py"))

# ---------------------------------------------------------------------------
# fixture conversations (synthetic — sanitized structural shapes)


def _cfg(**over):
    cfg = {"automatic": True, "provider": "zai", "model": "glm-5.3-flash",
           "cooldownMs": 300000, "maxTitleChars": 48}
    cfg.update(over)
    return cfg


FIXTURES = {
    "active": {
        "entries": [
            {"role": "user", "text": "Rewrite the pairing bloom timings"},
            {"role": "assistant",
             "text": "Done — the bloom phase now eases in over 200ms."},
        ],
    },
    "compaction": {
        "entries": [
            {"role": "user", "text": "First investigation of the slow "
                                     "scheduler tick"},
            {"role": "assistant", "text": "Found a leaked timer handle."},
            {"compaction": "Earlier work: profiled the scheduler tick and "
                           "identified the timer leak."},
            {"role": "user", "text": "Continue fixing the scheduler drift"},
            {"role": "assistant", "text": "The drift correction is in."},
        ],
    },
    "short": {
        "entries": [
            {"role": "user", "text": "Bump the version to 0.3.2"},
            {"role": "assistant", "text": "Version bumped."},
        ],
    },
    "thin": {                               # nothing to name yet → NO naming
        "entries": [
            {"role": "user", "text": "hello"},
            {"role": "assistant", "text": "Hello! What shall we do?"},
        ],
    },
    "outage": {
        "entries": [
            {"role": "user", "text": "Audit the capacity adapter math"},
            {"role": "assistant", "text": "The math checks out."},
        ],
    },
}

SCENARIOS = [
    # active session: named, marker written, one bounded LLM call
    {"name": "active", "config": _cfg(), "entries": FIXTURES["active"]["entries"],
     "steps": [{"type": "settle", "respond": "ok:Pairing Bloom Polish"}]},
    # long session with a compaction summary: the summary reaches the prompt
    {"name": "compaction", "config": _cfg(),
     "entries": FIXTURES["compaction"]["entries"],
     "steps": [{"type": "settle", "respond": "ok:Scheduler Drift Fix"}]},
    # short task
    {"name": "short", "config": _cfg(), "entries": FIXTURES["short"]["entries"],
     "steps": [{"type": "settle", "respond": "ok:Version Bump"}]},
    # thin evidence: a greeting and its answer → no naming at all.
    # Repointed (v0.3.5): this pinned that a task without an answer yet is
    # no evidence, which left every session unnamed for its whole first turn
    {"name": "thin", "config": _cfg(), "entries": FIXTURES["thin"]["entries"],
     "steps": [{"type": "settle", "respond": "ok:Must Not Appear"}]},
    # manually named: never renamed
    {"name": "manually-named", "config": _cfg(), "presetName": "My Own Name",
     "entries": FIXTURES["active"]["entries"],
     "steps": [{"type": "settle", "respond": "ok:Must Not Appear"}]},
    # provider outage: no name, warn once, and a duplicate settle within
    # the cooldown makes NO second call
    {"name": "outage", "config": _cfg(), "entries": FIXTURES["outage"]["entries"],
     "steps": [{"type": "settle", "respond": "error:503 upstream outage"},
               {"type": "settle", "respond": "ok:Must Not Appear"}]},
    # duplicate fingerprint on a HEALTHY first call: the session is named,
    # a second settle of the same excerpt never re-asks the model
    {"name": "duplicate-fingerprint", "config": _cfg(),
     "entries": FIXTURES["active"]["entries"],
     "steps": [{"type": "settle", "respond": "ok:Pairing Bloom Polish"},
               {"type": "settle", "respond": "ok:Must Not Appear"}]},
    # changed excerpt after the cooldown: eligible again
    {"name": "changed-excerpt", "config": _cfg(),
     "entries": FIXTURES["outage"]["entries"],
     "steps": [{"type": "settle", "respond": "error:503 upstream outage"},
               {"type": "advance", "ms": 300000},
               {"type": "settle", "respond": "ok:Capacity Adapter Audit"}]},
    # normalization: markdown/quotes/prefixes stripped (upstream behavior)
    {"name": "normalization", "config": _cfg(),
     "entries": FIXTURES["active"]["entries"],
     "steps": [{"type": "settle", "respond": "ok:Title: \"Pairing Bloom\""}]},
    # wire cap: the config cap bounds the stored name
    {"name": "cap", "config": _cfg(maxTitleChars=48),
     "entries": FIXTURES["active"]["entries"],
     "steps": [{"type": "settle",
                "respond": "ok:Pairing Bloom Polish Timing Rewrite With A "
                           "Very Long Trailing Description To Be Bounded"}]},
    # opt-in default-off: no config at all → the settle names nothing
    {"name": "disabled-by-default", "config": None,
     "entries": FIXTURES["active"]["entries"],
     "steps": [{"type": "settle", "respond": "ok:Must Not Appear"}]},
    # /auto-name stays available while automatic:false (explicit user act)
    {"name": "auto-name-command", "config": _cfg(automatic=False),
     "entries": FIXTURES["active"]["entries"],
     "steps": [{"type": "autoName", "respond": "ok:Commanded Title"}]},
    # a human renaming mid-flight aborts the in-flight request; no name,
    # no marker, no warning (upstream manual-name protection)
    {"name": "manual-abort", "config": _cfg(), "presetName": None,
     "entries": FIXTURES["active"]["entries"],
     "steps": [{"type": "settleAsync", "respond": "ok:Must Not Appear"},
               {"type": "rename", "name": "Typed In Pi"},
               {"type": "awaitSettle"}]},
    # v0.3.5: the prompt itself starts the request; the settle asks nothing more
    {"name": "first-prompt", "config": _cfg(), "entries": [],
     "steps": [{"type": "prompt", "text": "Rewrite the pairing bloom timings",
                "respond": "ok:Pairing Bloom Timings"},
               {"type": "settle", "respond": "ok:Must Not Appear"}]},
    {"name": "greeting-then-task", "config": _cfg(), "entries": [],
     "steps": [{"type": "prompt", "text": "hi", "respond": "ok:Must Not Appear"},
               {"type": "prompt", "text": "Audit the capacity adapter math",
                "respond": "ok:Capacity Adapter Audit"}]},
    {"name": "resumed", "config": _cfg(), "resumed": "ok:Pairing Bloom Timings",
     "entries": FIXTURES["active"]["entries"], "steps": []},
    {"name": "child", "config": _cfg(), "child": True,
     "entries": FIXTURES["active"]["entries"],
     "steps": [{"type": "settle", "respond": "ok:Must Not Appear"}]},
    {"name": "retry", "config": _cfg(), "entries": [],
     "steps": [{"type": "prompt", "text": "Audit the capacity adapter math",
                "respond": "error:503 upstream outage"},
               {"type": "timer", "respond": "error:503 upstream outage"},
               {"type": "timer", "respond": "ok:Capacity Adapter Audit"}]},
    {"name": "retry-is-bounded", "config": _cfg(), "entries": [],
     "steps": [{"type": "prompt", "text": "Audit the capacity adapter math",
                "respond": "error:503 upstream outage"}]
     + [{"type": "timer", "respond": "error:503 upstream outage"}] * 9},
    {"name": "limit", "config": _cfg(), "entries": [],
     "steps": [{"type": "prompt", "text": "Audit the capacity adapter math",
                "respond": "error:429 Usage limit reached. Retry after 7200 seconds"}]},
    # another session of the same host, while the limit stands: it does not ask
    {"name": "limit-other-session", "config": _cfg(), "entries": [], "sameHost": True,
     "steps": [{"type": "prompt", "text": "Rebuild the search index",
                "respond": "ok:Must Not Appear"},
               {"type": "timer", "respond": "ok:Search Index Rebuild"}]},
    {"name": "generic-answer", "config": _cfg(), "entries": [],
     "steps": [{"type": "prompt", "text": "Audit the capacity adapter math",
                "respond": "ok:New Coding Session"}]},
]

# a second copy of "outage" proves the cooldown skip purely by fingerprint
# (same excerpt, immediate settle) — folded into the "outage" scenario
# above via its second step.


class ExtensionScenarios(unittest.TestCase):
    """Driven through the vendored extension's real code path (node, fake
    compat boundary). Skips when node is unavailable."""

    results = None

    @classmethod
    def setUpClass(cls):
        if nh.find_node() is None:
            raise unittest.SkipTest("node not available")
        cls.results = {r["scenario"]: r
                       for r in nh.run_extension_scenarios(SCENARIOS)}
        missing = [s["name"] for s in SCENARIOS if s["name"] not in cls.results]
        assert not missing, "harness did not report: %s" % missing

    def _get(self, name):
        return self.results[name]

    def test_active_session_named_with_provenance(self):
        r = self._get("active")
        self.assertEqual(r["name"], "Pairing Bloom Polish")
        self.assertEqual(r["llmCalls"], 1)
        self.assertEqual(r["warnings"], 0)
        self.assertEqual(r["marker"],
                         {"type": "tendril-title",
                          "data": {"source": "llm",
                                   "name": "Pairing Bloom Polish"}})
        # bounded privacy exposure: excerpt within the 12k total budget
        # (plus the fixed prompt scaffolding)
        self.assertLessEqual(r["promptChars"], 13000)
        self.assertGreater(r["promptChars"], 0)

    def test_compaction_summary_reaches_prompt(self):
        r = self._get("compaction")
        self.assertEqual(r["name"], "Scheduler Drift Fix")
        self.assertTrue(r["promptHasSummary"],
                        "the compaction summary must be part of the excerpt")

    def test_short_task_named(self):
        r = self._get("short")
        self.assertEqual(r["name"], "Version Bump")
        self.assertEqual(r["marker"]["data"]["source"], "llm")

    def test_thin_evidence_never_named(self):
        r = self._get("thin")
        self.assertIsNone(r["name"])
        self.assertEqual(r["llmCalls"], 0)
        self.assertIsNone(r["marker"])

    def test_the_first_prompt_names_the_session_beside_its_turn(self):
        r = self._get("first-prompt")
        self.assertEqual((r["name"], r["llmCalls"], r["clock"]),
                         ("Pairing Bloom Timings", 1, 0))
        r = self._get("greeting-then-task")
        self.assertEqual((r["name"], r["llmCalls"]), ("Capacity Adapter Audit", 1))
        self.assertEqual(self._get("resumed")["name"], "Pairing Bloom Timings")

    def test_a_subagent_costs_no_request(self):
        self.assertEqual(self._get("child")["llmCalls"], 0)

    def test_a_failure_is_retried_further_and_further_apart_and_not_for_ever(self):
        r = self._get("retry")
        self.assertEqual((r["name"], r["llmCalls"], r["warnings"]),
                         ("Capacity Adapter Audit", 3, 1))
        self.assertEqual(r["clock"], 30_000 + 120_000)
        r = self._get("retry-is-bounded")
        self.assertIsNone(r["name"])
        self.assertEqual((r["llmCalls"], r["waits"], r["warnings"]), (6, [], 1))
        self.assertIn("Next try", r["notifications"][0]["message"])

    def test_a_limit_is_met_once_by_one_session_and_waited_out_by_all(self):
        r = self._get("limit")
        self.assertEqual((r["llmCalls"], r["waits"]), (1, [7_200_000]))
        r = self._get("limit-other-session")
        self.assertEqual((r["name"], r["llmCalls"]), ("Search Index Rebuild", 1))
        self.assertGreaterEqual(r["clock"], 7_200_000)
        self.assertLess(r["clock"], 7_200_000 + 60_000)

    def test_an_answer_that_names_nothing_is_a_failure(self):
        r = self._get("generic-answer")
        self.assertIsNone(r["name"])
        self.assertEqual(r["waits"], [30_000])

    def test_manually_named_never_renamed(self):
        r = self._get("manually-named")
        self.assertEqual(r["name"], "My Own Name")
        self.assertEqual(r["llmCalls"], 0)
        self.assertIsNone(r["marker"])

    def test_provider_outage_cooldown_skip(self):
        r = self._get("outage")
        self.assertIsNone(r["name"])            # no name on failure
        self.assertEqual(r["llmCalls"], 1)      # the retry was cooled down
        self.assertEqual(r["warnings"], 1)      # warned once, not twice
        self.assertIsNone(r["marker"])

    def test_duplicate_fingerprint_healthy_path(self):
        r = self._get("duplicate-fingerprint")
        self.assertEqual(r["name"], "Pairing Bloom Polish")
        self.assertEqual(r["llmCalls"], 1)

    def test_changed_excerpt_eligible_after_cooldown(self):
        """After a failed call the fingerprint cooled down; a changed
        excerpt after the cooldown is eligible again and the second
        (successful) call names the session."""
        r = self._get("changed-excerpt")
        self.assertEqual(r["llmCalls"], 2)
        self.assertEqual(r["names"], ["Capacity Adapter Audit"])

    def test_normalization_strips_markdown_and_quotes(self):
        r = self._get("normalization")
        self.assertEqual(r["name"], "Pairing Bloom")

    def test_cap_bounds_the_name(self):
        r = self._get("cap")
        self.assertIsNotNone(r["name"])
        self.assertLessEqual(len(r["name"]), 40)  # though the config says 48
        self.assertFalse(r["name"].endswith(" "))

    def test_disabled_by_default(self):
        r = self._get("disabled-by-default")
        self.assertIsNone(r["name"])
        self.assertEqual(r["llmCalls"], 0)

    def test_auto_name_command_works_while_automatic_false(self):
        r = self._get("auto-name-command")
        self.assertEqual(r["name"], "Commanded Title")
        self.assertEqual(r["marker"]["data"]["source"], "llm")
        self.assertEqual(r["llmCalls"], 1)

    def test_manual_rename_aborts_in_flight(self):
        r = self._get("manual-abort")
        self.assertEqual(r["names"], [])        # the aborted title never lands
        self.assertEqual(r["llmCalls"], 1)      # one call was started…
        self.assertIsNone(r["marker"])          # …aborted before naming
        self.assertEqual(r["warnings"], 0)      # aborts fail silently


class HostChainOldVsNew(unittest.TestCase):
    """The same fixtures read through the HOST reader (bin/
    tendril_titles.py): the NEW chain's outputs, always asserted (no
    node needed). OLD behavior for contrast is documented in each
    docstring; the changed pins carry explicit fail-before notes in
    tests/test_naming.py (HerdrMirrorRule) and here."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tendril-eval-host-")
        self.sess = os.path.join(self.home, "sessions")
        self.T0 = 1_800_000_000

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def _write(self, rel, body):
        p = os.path.join(self.sess, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        return p

    def _resolve(self, path, titles=None):
        agent = {"pane_id": "w1:p1", "agent": "pi", "agent_status": "idle",
                 "agent_session": {"agent": "pi", "kind": "path",
                                   "source": "herdr:pi",
                                   "value": path}}
        return tt.resolve_agent(agent, "tendril", [],
                                titles=titles if titles is not None else {},
                                home=self.home)

    def test_llm_title_when_enabled_and_healthy(self):
        """NEW: marker present → (title, llm). OLD equivalent: an unmarked
        native name would surface as "native" (rank 2, as if human)."""
        p = self._write("w/--h--/on.jsonl", nh.pi_session(
            self.T0, "Rewrite the pairing bloom timings",
            name="Pairing Bloom Polish",
            markers=[("llm", "Pairing Bloom Polish", 3)]))
        self.assertEqual(self._resolve(p), ("Pairing Bloom Polish", "llm"))

    def test_deriver_fallback_when_disabled_or_failed(self):
        """NEW: no marker, no native name → the deterministic deriver.
        Identical OLD output at level 4 (the fallback is unchanged)."""
        p = self._write("w/--h--/off.jsonl", nh.pi_session(
            self.T0, "Audit the capacity adapter math"))
        self.assertEqual(self._resolve(p), ("Audit the capacity adapter math",
                                            "instruction"))

    def test_summary_garbage_never_served(self):
        """NEW: the retired summary source is dead (cache-shape from the
        audit §4: 'UI gdk4'). OLD: served while dv==2."""
        p = self._write("w/--h--/sum.jsonl", nh.pi_session(
            self.T0, "Audit the capacity adapter math"))
        key = os.path.realpath(p)
        titles = {key: {"title": "UI gdk4", "source": "summary",
                        "dv": 2, "at": self.T0 + 9,
                        "session_start": self.T0}}
        self.assertEqual(self._resolve(p, titles),
                         ("Audit the capacity adapter math", "instruction"))

    def test_manual_rename_still_absolute(self):
        """NEW and OLD: a manual rename beats everything, including a
        newer llm-generated name (manual names are never marked llm)."""
        p = self._write("w/--h--/man.jsonl", nh.pi_session(
            self.T0, "Rewrite the pairing bloom timings",
            name="Pairing Bloom Polish",
            markers=[("llm", "Pairing Bloom Polish", 3)]))
        key = os.path.realpath(p)
        titles = {key: {"title": "Mine", "source": "manual",
                        "at": self.T0 + 40}}
        self.assertEqual(self._resolve(p, titles), ("Mine", "manual"))


if __name__ == "__main__":
    unittest.main()
