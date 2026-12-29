"""v0.3.1 last-stop detail (`last_stop_detail` + `last_stop_at`): the WHY
of a stopped turn, as host evidence on the wire.

Contract points under test (LINK-CONTRACT-0.2.md §8.3):
- a CLOSED vocabulary classified by the host from the stop record's own
  status word and error text — never transcript text on the wire;
- pi shape: assistant message `stopReason` + `errorMessage` on one record;
- Claude Code shape: the API-error record (`isApiErrorMessage: true`,
  failed request reports stop_reason "stop_sequence", text in
  message.content[].text) — normalised to an error stop;
- both new keys are optional, only alongside `last_stop`; omitted when the
  evidence is absent (a stop word with no text emits no class);
- a failed TOOL call inside a turn never sets any of the keys;
- aborted → cancelled; unrecognised text → unknown;
- pre-upgrade cache entries (no `stop_detail`) must not break: the class
  stays omitted until the next stop is scanned (no forced rescan);
- the 64 KB cap sheds the trio with `last_stop` (after cwd, before titles)
  and the enforced document still fits;
- the raw error text appears NOWHERE in the snapshot JSON or the cache.
"""
import importlib.util
import json
import os
import shutil
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(REPO, "bin", "remote-agents")
TELE = os.path.join(REPO, "bin", "tendril_telemetry.py")

NOW = 1760000000
UUID_OK = "11111111-2222-4333-8444-555555555555"
UUID_OK2 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def _load(name, path):
    loader = SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


tt = _load("tendril_telemetry_stop_test", TELE)
ra = _load("remote_agents_stop_test", CLI)


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + ".000Z"


def dumps(obj):
    return json.dumps(obj, separators=(",", ":"))


# ---------- fixtures (synthetic; shapes mirror the real transcripts) ----------
def pi_session_line(ts, cwd="/home/u/Projects/proj"):
    return {"type": "session", "version": 9, "id": "s1",
            "timestamp": iso(ts), "cwd": cwd}


def pi_user(ts, text="SECRET-PROMPT go"):
    return {"type": "message", "id": "u1", "parentId": "m1",
            "timestamp": iso(ts),
            "message": {"role": "user", "timestamp": ts * 1000,
                        "content": [{"type": "text", "text": text}]}}


def pi_usage(inp=1, out=1):
    return {"input": inp, "output": out, "cacheRead": 0, "cacheWrite": 0,
            "reasoning": 0, "totalTokens": inp + out,
            "cost": {"input": 0.0, "output": 0.0, "cacheRead": 0.0,
                     "cacheWrite": 0.0, "total": 0.0}}


def pi_assistant_stop(ts, stop="error", err=None):
    """The real pi shape: ONE assistant record carries stopReason and (for
    error/aborted stops) errorMessage."""
    m = {"role": "assistant", "timestamp": ts * 1000, "model": "glm-test-5",
         "provider": "zai", "usage": pi_usage(),
         "content": [{"type": "text", "text": "x"}],
         "stopReason": stop}
    if err is not None:
        m["errorMessage"] = err
    return {"type": "message", "id": "a%d" % ts, "parentId": "u1",
            "timestamp": iso(ts), "message": m}


def pi_tool_pair(ts):
    """A failed TOOL call inside a turn (never a turn-level stop)."""
    return [
        {"type": "message", "id": "at%d" % ts, "parentId": "u1",
         "timestamp": iso(ts),
         "message": {"role": "assistant", "timestamp": ts * 1000,
                     "model": "glm-test-5", "provider": "zai",
                     "usage": pi_usage(),
                     "content": [{"type": "toolCall", "id": "t1",
                                  "name": "bash", "arguments": {}}],
                     "stopReason": "toolUse"}},
        {"type": "message", "id": "rt%d" % ts, "parentId": "at%d" % ts,
         "timestamp": iso(ts + 10),
         "message": {"role": "toolResult", "toolCallId": "t1",
                     "toolName": "bash", "isError": True,
                     "timestamp": (ts + 10) * 1000,
                     "content": [{"type": "text",
                                  "text": "SECRET-TOOL-FAIL"}]}}]


def cl_session_dir(home, uuid):
    d = os.path.join(home, ".claude", "projects", "-home-u-SECRET")
    return d, os.path.join(d, uuid + ".jsonl")


def cl_api_error(ts, text):
    """The real Claude Code API-error record: isApiErrorMessage=true, the
    failed request's stop_reason ("stop_sequence"), error text as a
    message.content text item."""
    return {"parentUuid": "x", "isSidechain": False, "type": "assistant",
            "timestamp": iso(ts), "cwd": "/home/u/Projects/proj",
            "isApiErrorMessage": True,
            "message": {"role": "assistant", "model": "claude-test-5",
                        "stop_reason": "stop_sequence", "usage": {},
                        "content": [{"type": "text", "text": text}]}}


def cl_user_prompt(ts, text="SECRET-PROMPT go"):
    return {"parentUuid": None, "isSidechain": False, "type": "user",
            "timestamp": iso(ts), "cwd": "/home/u/Projects/proj",
            "message": {"role": "user", "content": text}}


def cl_tool_pair(ts):
    return [
        {"parentUuid": "x", "isSidechain": False, "type": "assistant",
         "timestamp": iso(ts), "cwd": "/home/u/Projects/proj",
         "message": {"role": "assistant", "model": "claude-test-5",
                     "usage": {},
                     "content": [{"type": "tool_use", "id": "toolu_1",
                                  "name": "Bash", "input": {}}]}},
        {"parentUuid": "x", "isSidechain": False, "type": "user",
         "timestamp": iso(ts + 10), "cwd": "/home/u/Projects/proj",
         "message": {"role": "user", "content": [
             {"type": "tool_result", "tool_use_id": "toolu_1",
              "is_error": True, "content": "SECRET-TOOL-FAIL"}]}}]


# ---------- harness ----------
class Base(unittest.TestCase):
    """One fake $HOME with a scratch cache path (never the live cache)."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tendril-stop-home-")
        self.cache = os.path.join(self.home, ".cache", "telemetry-v1.json")
        self.addCleanup(shutil.rmtree, self.home, True)

    def write_jsonl(self, path, lines):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("".join(dumps(x) + "\n" for x in lines))
        return path

    def run_tele(self, agents, now=NOW):
        return tt.for_agents(agents, home=self.home,
                             cache_path=self.cache, now=now)

    def pi_agent(self, path, status="idle"):
        return {"agent": "pi", "agent_status": status,
                "agent_session": {"kind": "path", "value": path}}

    def cl_agent(self, uuid=UUID_OK, status="idle"):
        return {"agent": "claude", "agent_status": status,
                "agent_session": {"kind": "id", "value": uuid}}

    def pi_stop_res(self, err, stop="error", status="idle", extra=()):
        path = self.write_jsonl(
            os.path.join(self.home, "s", "p.jsonl"),
            [pi_session_line(NOW - 300), pi_user(NOW - 300),
             pi_assistant_stop(NOW - 200, stop=stop, err=err)] + list(extra))
        return self.run_tele([self.pi_agent(path, status=status)])[0]

    def cl_error_res(self, text, status="idle", extra=()):
        _d, path = cl_session_dir(self.home, UUID_OK)
        self.write_jsonl(path, [cl_user_prompt(NOW - 300),
                                cl_api_error(NOW - 200, text)] + list(extra))
        return self.run_tele([self.cl_agent(status=status)])[0]

    def cache_bytes(self):
        with open(self.cache, "rb") as f:
            return f.read()


def stop_keys(res):
    return {k: res[k] for k in ("last_stop", "last_stop_detail",
                                "last_stop_at") if k in res}


# ---------- 1. the closed vocabulary, pi shapes ----------
class LastStopVocabularyPi(Base):

    def test_429_shape_is_provider_limited(self):
        # the real recorded shape: "429: {json…Rate limit reached…}"
        res = self.pi_stop_res(
            '429: {"code":"1302","message":"SECRET-RATE-PROSE for requests"}')
        self.assertEqual(stop_keys(res), {
            "last_stop": "error", "last_stop_detail": "provider_limited",
            "last_stop_at": NOW - 200})

    def test_usage_limit_is_provider_limited(self):
        res = self.pi_stop_res(
            "You've hit your usage limit. Your limit resets SECRET-RESET")
        self.assertEqual(res.get("last_stop_detail"), "provider_limited")

    def test_quota_wording_is_provider_limited(self):
        res = self.pi_stop_res('429: {"message":"quota exceeded"}')
        self.assertEqual(res.get("last_stop_detail"), "provider_limited")

    def test_529_overloaded(self):
        res = self.pi_stop_res(
            '529: {"error":{"type":"overloaded_error","message":"SECRET-O"}}')
        self.assertEqual(stop_keys(res), {
            "last_stop": "error", "last_stop_detail": "overloaded",
            "last_stop_at": NOW - 200})

    def test_503_capacity_is_overloaded(self):
        res = self.pi_stop_res("503 Service Unavailable SECRET-C")
        self.assertEqual(res.get("last_stop_detail"), "overloaded")

    def test_401_is_auth(self):
        res = self.pi_stop_res(
            '401: {"error":{"type":"authentication_error"}}')
        self.assertEqual(res.get("last_stop_detail"), "auth")

    def test_oauth_expired_is_auth(self):
        res = self.pi_stop_res("OAuth token has expired. SECRET-OAUTH")
        self.assertEqual(res.get("last_stop_detail"), "auth")

    def test_connection_reset_is_network(self):
        res = self.pi_stop_res("Connection error. ECONNRESET SECRET-NET")
        self.assertEqual(res.get("last_stop_detail"), "network")

    def test_timed_out_is_network(self):
        res = self.pi_stop_res("Request timed out after 600000ms")
        self.assertEqual(res.get("last_stop_detail"), "network")

    def test_prompt_too_long_is_context_overflow(self):
        res = self.pi_stop_res(
            "Prompt is too long: 250000 tokens > 200000 maximum")
        self.assertEqual(res.get("last_stop_detail"), "context_overflow")

    def test_context_length_wording_is_context_overflow(self):
        # a mid-text number must never classify alone: the word wins
        res = self.pi_stop_res("context length 429 tokens exceeded")
        self.assertEqual(res.get("last_stop_detail"), "context_overflow")

    def test_unknown_prose_is_unknown(self):
        res = self.pi_stop_res("SECRET-WEIRD the reactor is sad")
        self.assertEqual(stop_keys(res), {
            "last_stop": "error", "last_stop_detail": "unknown",
            "last_stop_at": NOW - 200})

    def test_aborted_is_cancelled(self):
        res = self.pi_stop_res("The operation was aborted.",
                               stop="aborted")
        self.assertEqual(stop_keys(res), {
            "last_stop": "aborted", "last_stop_detail": "cancelled",
            "last_stop_at": NOW - 200})

    def test_error_word_without_text_omits_detail(self):
        res = self.pi_stop_res(None)
        self.assertEqual(res.get("last_stop"), "error")
        self.assertNotIn("last_stop_detail", res)
        self.assertEqual(res.get("last_stop_at"), NOW - 200)

    def test_working_session_emits_nothing(self):
        res = self.pi_stop_res(
            '429: {"message":"SECRET-RATE-PROSE"}', status="working")
        self.assertEqual(stop_keys(res), {})

    def test_tool_failure_inside_a_turn_is_not_a_stop(self):
        path = self.write_jsonl(
            os.path.join(self.home, "s", "tool.jsonl"),
            [pi_session_line(NOW - 300), pi_user(NOW - 300)]
            + pi_tool_pair(NOW - 250))
        res = self.run_tele([self.pi_agent(path)])[0]
        self.assertEqual(stop_keys(res), {})
        self.assertEqual(res["trail"][-1], "E")   # the timeline keeps it

    def test_newer_prompt_clears_all_three(self):
        res = self.pi_stop_res(
            '429: {"message":"SECRET-RATE-PROSE"}',
            extra=[pi_user(NOW - 10)])
        self.assertEqual(stop_keys(res), {})


# ---------- 2. the closed vocabulary, Claude Code API-error records ----------
class LastStopVocabularyClaude(Base):

    def test_api_error_429_is_provider_limited(self):
        res = self.cl_error_res(
            "API Error: 429 SECRET-CL-PROSE rate_limit_error")
        self.assertEqual(stop_keys(res), {
            "last_stop": "error", "last_stop_detail": "provider_limited",
            "last_stop_at": NOW - 200})

    def test_usage_limit_prose_is_provider_limited(self):
        # the dominant recorded shape: no status code, prose limit notice
        res = self.cl_error_res(
            "You've hit your usage limit. Your limit resets SECRET-RESET")
        self.assertEqual(res.get("last_stop_detail"), "provider_limited")

    def test_529_overloaded(self):
        res = self.cl_error_res(
            'API Error: 529 {"type":"overloaded_error"} SECRET-O')
        self.assertEqual(res.get("last_stop_detail"), "overloaded")

    def test_gateway_timeout_is_network(self):
        res = self.cl_error_res(
            "Gateway timed out SECRET-GW; retry until the response completes")
        self.assertEqual(res.get("last_stop_detail"), "network")

    def test_dns_failure_is_network(self):
        res = self.cl_error_res("getaddrinfo EAI_AGAIN SECRET-DNS")
        self.assertEqual(res.get("last_stop_detail"), "network")

    def test_oauth_is_auth(self):
        res = self.cl_error_res("OAuth authentication has expired SECRET-A")
        self.assertEqual(res.get("last_stop_detail"), "auth")

    def test_prose_is_unknown(self):
        res = self.cl_error_res("SECRET-CL-WEIRD something else happened")
        self.assertEqual(res.get("last_stop_detail"), "unknown")

    def test_working_session_emits_nothing(self):
        res = self.cl_error_res("API Error: 429 SECRET-CL-PROSE",
                                status="working")
        self.assertEqual(stop_keys(res), {})

    def test_tool_failure_inside_a_turn_is_not_a_stop(self):
        _d, path = cl_session_dir(self.home, UUID_OK2)
        self.write_jsonl(path, [cl_user_prompt(NOW - 300)]
                         + cl_tool_pair(NOW - 250))
        res = self.run_tele([self.cl_agent(UUID_OK2)])[0]
        self.assertEqual(stop_keys(res), {})
        self.assertEqual(res["trail"][-1], "E")

    def test_normal_stop_never_sets_the_keys(self):
        _d, path = cl_session_dir(self.home, UUID_OK2)
        self.write_jsonl(path, [cl_user_prompt(NOW - 300)])
        res = self.run_tele([self.cl_agent(UUID_OK2)])[0]
        self.assertEqual(stop_keys(res), {})


# ---------- 3. privacy: the text never leaves the host ----------
class StopDetailPrivacy(Base):

    MARKS = ("SECRET-RATE-PROSE", "SECRET-CL-PROSE", "SECRET-WEIRD",
             "SECRET-TOOL-FAIL", "SECRET-PROMPT go")

    def test_text_absent_from_wire_and_cache(self):
        self.pi_stop_res(
            '429: {"code":"1302","message":"SECRET-RATE-PROSE limit"}')
        self.cl_error_res("API Error: 529 SECRET-CL-PROSE overloaded_error")
        blob = self.cache_bytes()
        wire = json.dumps(self.run_tele([]))  # no agents: nothing new
        for mark in self.MARKS:
            self.assertNotIn(mark.encode(), blob, "text leaked to cache")
            self.assertNotIn(mark, wire)
        # and the classes ARE there
        self.assertIn(b"provider_limited", blob)
        self.assertIn(b"overloaded", blob)

    def test_cache_holds_class_word_only(self):
        res = self.pi_stop_res('429: {"message":"SECRET-RATE-PROSE"}')
        entry = json.loads(self.cache_bytes())[
            os.path.realpath(os.path.join(self.home, "s", "p.jsonl"))]
        self.assertEqual(entry.get("stop_detail"), "provider_limited")
        for k, v in entry.items():
            self.assertNotIn("SECRET", str(v), "key %r holds text" % k)


# ---------- 4. pre-upgrade cache entries must not break ----------
class StopDetailOldCache(Base):

    def rewrite_entry(self, path, *keys):
        data = json.loads(self.cache_bytes())
        entry = data[os.path.realpath(path)]
        for k in keys:
            entry.pop(k, None)
        with open(self.cache, "w") as f:
            json.dump(data, f, separators=(",", ":"))

    def test_missing_detail_omitted_until_next_stop(self):
        path = os.path.join(self.home, "s", "p.jsonl")
        self.pi_stop_res('429: {"message":"SECRET-RATE-PROSE"}')
        self.rewrite_entry(path, "stop_detail")     # simulate pre-upgrade
        res = self.run_tele([self.pi_agent(path)])[0]
        self.assertEqual(res.get("last_stop"), "error")
        self.assertNotIn("last_stop_detail", res)   # stays omitted…
        self.assertEqual(res.get("last_stop_at"), NOW - 200)
        # …no forced rescan: the offset sits at EOF, the cache still has
        # no class word until the next stop is actually scanned
        entry = json.loads(self.cache_bytes())[os.path.realpath(path)]
        self.assertNotIn("stop_detail", entry)

    def test_next_stop_scans_the_class(self):
        path = os.path.join(self.home, "s", "p.jsonl")
        self.pi_stop_res(None)                      # first stop: no text
        self.rewrite_entry(path, "stop_detail")
        res = self.run_tele([self.pi_agent(path)])[0]
        self.assertNotIn("last_stop_detail", res)
        # a NEW stop (a newer prompt, then another error) is scanned
        with open(path, "a") as f:
            f.write(dumps(pi_user(NOW - 50)) + "\n")
            f.write(dumps(pi_assistant_stop(
                NOW - 40,
                err='503 Service Unavailable SECRET-C')) + "\n")
        res = self.run_tele([self.pi_agent(path)])[0]
        self.assertEqual(stop_keys(res), {
            "last_stop": "error", "last_stop_detail": "overloaded",
            "last_stop_at": NOW - 40})
        entry = json.loads(self.cache_bytes())[os.path.realpath(path)]
        self.assertEqual(entry.get("stop_detail"), "overloaded")

    def test_missing_stop_at_omits_last_stop_at(self):
        path = os.path.join(self.home, "s", "p.jsonl")
        self.pi_stop_res('429: {"message":"SECRET-RATE-PROSE"}')
        self.rewrite_entry(path, "stop_detail", "stop_at")
        res = self.run_tele([self.pi_agent(path)])[0]
        self.assertEqual(res.get("last_stop"), "error")
        self.assertNotIn("last_stop_detail", res)
        self.assertNotIn("last_stop_at", res)

    def test_aborted_from_an_old_cache_says_cancelled(self):
        # stop_reason "aborted" IS persisted pre-upgrade: the class comes
        # from the recorded stop word, not from text we no longer have
        path = os.path.join(self.home, "s", "p.jsonl")
        self.pi_stop_res(None, stop="aborted")
        self.rewrite_entry(path, "stop_detail")
        res = self.run_tele([self.pi_agent(path)])[0]
        self.assertEqual(stop_keys(res), {
            "last_stop": "aborted", "last_stop_detail": "cancelled",
            "last_stop_at": NOW - 200})

    def test_entry_without_stop_reason_has_no_keys(self):
        path = os.path.join(self.home, "s", "p.jsonl")
        self.pi_stop_res('429: {"message":"SECRET-RATE-PROSE"}')
        self.rewrite_entry(path, "stop_detail", "stop_at", "stop_reason")
        res = self.run_tele([self.pi_agent(path)])[0]
        self.assertEqual(stop_keys(res), {})


# ---------- 5. the 64 KB cap sheds the trio with last_stop ----------
class StopDetailShedding(unittest.TestCase):

    def doc_with(self, n_agents, with_stop=True):
        agents = []
        for i in range(n_agents):
            a = {"pane_id": "w1:p%d" % i, "tab_id": "w1:t1",
                 "agent": "pi", "status": "idle",
                 "focused": False, "harness": "pi", "prompt_ready": True,
                 "cwd": "/home/u/" + "p" * 300, "cwd_source": "pane",
                 "title": "T%d" % i, "title_source": "workspace",
                 "phase": "thinking", "trail": "PR",
                 "events": [{"kind": "prompt", "at": NOW}]}
            if with_stop:
                a.update({"last_stop": "error",
                          "last_stop_detail": "provider_limited",
                          "last_stop_at": NOW - 200})
            agents.append(a)
        return {"version": 3, "host": "h", "generated_at": NOW,
                "focused_workspace": None, "focused_pane": None,
                "workspaces": [{"id": "w1", "label": "l", "number": 1,
                                "focused": True, "agents": agents}],
                "capabilities": ["subagents", "etag", "session_cwd"]}

    def enforce(self, doc, cap):
        ra._SNAPSHOT_MAX_BYTES = cap
        try:
            ra._enforce_doc_cap(doc)
        finally:
            ra._SNAPSHOT_MAX_BYTES = 64 * 1024
        return doc["workspaces"][0]["agents"][0]

    def test_trio_survives_a_cwd_shed(self):
        # cap just under the with-cwd size: cwd sheds, telemetry survives
        doc = self.doc_with(1)
        a = self.enforce(doc, ra._doc_bytes(self.doc_with(1)) - 50)
        self.assertNotIn("cwd", a)
        self.assertNotIn("cwd_source", a)
        self.assertIn("last_stop", a)             # NOT shed with cwd
        self.assertIn("last_stop_detail", a)
        self.assertIn("last_stop_at", a)
        self.assertIn("title", a)

    def test_trio_sheds_with_the_telemetry_keys(self):
        # a cap that also forces the telemetry pass: the trio goes as one
        # unit with last_stop, BEFORE titles (§11)
        doc = self.doc_with(3)
        a = self.enforce(doc, 700)
        for k in ("last_stop", "last_stop_detail", "last_stop_at"):
            self.assertNotIn(k, a)
        self.assertIn("title", a)                 # titles are last

    def test_full_cap_still_fits(self):
        doc = self.doc_with(130)
        self.assertGreater(ra._doc_bytes(doc), 64 * 1024)
        ra._SNAPSHOT_MAX_BYTES = 64 * 1024
        try:
            ra._enforce_doc_cap(doc)
            self.assertLessEqual(ra._doc_bytes(doc), 64 * 1024)
        finally:
            ra._SNAPSHOT_MAX_BYTES = 64 * 1024


if __name__ == "__main__":
    unittest.main()
