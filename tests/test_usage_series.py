"""v0.3.3 sub-daily consumption: 15-minute slots and `usage --series`."""
import importlib.util
import io
import json
import os
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
_l = SourceFileLoader("tendril_usage_test_base",
                      os.path.join(HERE, "test_usage.py"))
_s = importlib.util.spec_from_loader(_l.name, _l)
base = importlib.util.module_from_spec(_s)
_l.exec_module(base)
tc, tu, ra, NOW, iso = base.tc, base.tu, base.ra, base.NOW, base.iso
tu.tc = tc            # one capacity module: the one these tests patch
U = {"in": 100, "out": 40, "cw": 10, "cr": 900}


class SeriesTests(base.Base):
    def series(self, window="24h", now=NOW):
        return tu.series(window, now=now, home=self.home,
                         cache_path=self.cache)

    def codex(self, events, model="gpt-5.6-sol", sid="cx-1"):
        d = os.path.join(self.home, ".codex", "sessions", "2026", "01", "01")
        os.makedirs(d, exist_ok=True)
        rows = [{"type": "session_meta", "timestamp": iso(NOW - 9999),
                 "payload": {"type": "session_meta", "id": sid,
                             "cwd": "/home/u/cx"}}]
        if model:
            rows.append({"type": "turn_context", "timestamp": iso(NOW - 9998),
                         "payload": {"model": model}})
        for off, i, c, o in events:
            rows.append({"type": "event_msg", "timestamp": iso(NOW - off),
                         "payload": {"type": "token_count", "info": {
                             "last_token_usage": {
                                 "input_tokens": i, "cached_input_tokens": c,
                                 "output_tokens": o}}}})
        p = os.path.join(d, "rollout-%s.jsonl" % sid)
        with open(p, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(r, separators=(",", ":")) + "\n"
                            for r in rows))
        return p

    @staticmethod
    def total(doc):
        t = [0, 0, 0, 0]
        for r in doc["rows"]:
            for b in r["b"]:
                for i in range(4):
                    t[i] += b[i + 1]
        return t

    def test_a_record_lands_in_the_slot_its_own_timestamp_names(self):
        self.pi_session("s", "a", "sid-a", [("m1", 3 * 3600, U),
                                            ("m2", 60, U)])
        d = self.series()
        self.assertEqual((d["slot_min"], d["buckets"]), (15, 96))
        self.assertEqual((d["from"] % 900, d["complete_since"]),
                         (0, d["from"]))
        row = d["rows"][0]
        self.assertEqual((row["provider"], row["model"]), ("zai", "glm-5"))
        at = [d["from"] + b[0] * 900 for b in row["b"]]
        for start, off in zip(at, (3 * 3600, 60)):
            self.assertTrue(start <= NOW - off < start + 900)
        self.assertEqual([b[1:] for b in row["b"]], [[100, 40, 10, 900]] * 2)

    def test_quiet_buckets_are_absent_and_nothing_is_spread(self):
        self.pi_session("s", "a", "sid-a", [("m1", 7200, U)])
        self.assertEqual(len(self.series()["rows"][0]["b"]), 1)

    def test_slots_reconcile_with_the_daily_ledger(self):
        self.pi_session("s", "a", "sid-a",
                        [("m%d" % i, i * 1700, U) for i in range(40)])
        self.claude_session("p", "11111111-2222-3333-4444-555555555555",
                            [("c%d" % i, i * 900, U) for i in range(9)])
        self.codex([(i * 1000, 500, 300, 20) for i in range(7)])
        self.series("7d")
        files = tc._load_cache(self.cache)["files"]
        checked = 0
        for e in files.values():
            for agg in tu._entry_providers(e).values():
                days = {}
                for per in agg["slots"].values():
                    for k, v in per.items():
                        d = days.setdefault(
                            tc._local_date(int(k) * 900), [0] * 4)
                        for i in range(4):
                            d[i] += v[i]
                self.assertEqual(days, {
                    d: [b["in"], b["out"], b["cw"], b["cr"]]
                    for d, b in agg["days"].items()})
                checked += 1
        self.assertEqual(checked, 3)

    def test_7d_is_hourly_and_holds_the_same_spend(self):
        self.pi_session("s", "a", "sid-a",
                        [("m%d" % i, i * 1700, U) for i in range(40)])
        day, week = self.series("24h"), self.series("7d")
        self.assertEqual((week["slot_min"], week["buckets"]), (60, 168))
        self.assertEqual(self.total(week), [4000, 1600, 400, 36000])
        self.assertLessEqual(self.total(day)[0], self.total(week)[0])

    def test_codex_model_comes_from_its_turn_context(self):
        self.codex([(60, 500, 300, 20)])
        row = self.series()["rows"][0]
        self.assertEqual((row["provider"], row["model"]),
                         ("codex", "gpt-5.6-sol"))
        self.assertEqual(row["b"][0][1:], [200, 20, 0, 300])

    def test_an_unnamed_model_stays_unnamed(self):
        self.codex([(60, 500, 300, 20)], model=None)
        self.assertNotIn("model", self.series()["rows"][0])

    def test_sessions_carry_their_own_split_and_only_known_facts(self):
        self.pi_session("s", "a", "sid-a", [("m1", 60, U)], cwd="/home/u/one")
        self.pi_session("s", "b", "sid-b", [("m2", 60, U), ("m3", 70, U)],
                        cwd=None)
        d = self.series()
        self.assertEqual([s["by_model"][0]["t"][0] for s in d["sessions"]],
                         [200, 100])
        self.assertNotIn("project", d["sessions"][0])
        self.assertEqual(d["sessions"][1]["project"], "one")
        self.assertNotIn("pane_id", d["sessions"][1])
        text = json.dumps(d)
        for secret in ("sid-a", "/home/u", "a.jsonl"):
            self.assertNotIn(secret, text)

    def test_upgrade_keeps_daily_history_and_admits_the_gap(self):
        """An older version scanned this file: its bytes are never read
        again, so sub-daily data before the upgrade is UNKNOWN."""
        p = self.pi_session("s", "a", "sid-a", [("m1", 5 * 3600, U)])
        tc.collect(now=NOW - 3600, home=self.home, cache_path=self.cache)
        c = tc._load_cache(self.cache)
        c.pop("slots_since")
        for e in c["files"].values():
            for agg in e["prov"].values():
                agg.pop("slots")
        tc._save_cache(c, self.cache)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "message", "id": "m2", "timestamp": iso(NOW - 60),
                "message": {"role": "assistant", "provider": "zai",
                            "model": "glm-5", "usage": {
                                "input": 7, "output": 3, "cacheWrite": 0,
                                "cacheRead": 0}}},
                separators=(",", ":")) + "\n")
        up = NOW - 1800
        with mock.patch.object(tc, "LOCAL_MIN_S", 0):
            tc.collect(now=up, home=self.home, cache_path=self.cache)
            d = self.series()
        self.assertGreaterEqual(d["complete_since"], up)
        self.assertLess(d["complete_since"], up + 900)
        self.assertEqual(self.total(d), [7, 3, 0, 0])
        days = {}
        for e in tc._load_cache(self.cache)["files"].values():
            for agg in e["prov"].values():
                for b in agg["days"].values():
                    days["in"] = days.get("in", 0) + b["in"]
        self.assertEqual(days["in"], 107)      # the ledger lost nothing

    def test_an_unfinished_scan_claims_nothing(self):
        self.pi_session("s", "a", "sid-a", [("m1", 60, U)])
        self.pi_session("s", "b", "sid-b", [("m2", 60, U)])
        real = tc.collect
        with mock.patch.object(tc, "collect", lambda **k: real(
                **dict(k, budget_s=-1.0))):
            d = self.series()
        self.assertTrue(d["catching_up"])
        self.assertEqual(d["rows"], [])
        self.assertEqual(d["complete_since"], d["from"] + 96 * 900)
        with mock.patch.object(tc, "LOCAL_MIN_S", 0):
            d = self.series()
        self.assertNotIn("catching_up", d)
        self.assertEqual(self.total(d), [200, 80, 20, 1800])

    def test_a_woken_codex_tombstone_keeps_counting(self):
        p = self.codex([(9000, 500, 300, 20)])
        self.series()
        c = tc._load_cache(self.cache)
        rp = os.path.realpath(p)
        c["files"][rp] = tc._tombstone_of(c["files"][rp])
        tc._save_cache(c, self.cache)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "event_msg", "timestamp": iso(NOW - 60),
                "payload": {"type": "token_count", "info": {
                    "last_token_usage": {"input_tokens": 10,
                                         "cached_input_tokens": 0,
                                         "output_tokens": 5}}}},
                separators=(",", ":")) + "\n")
        with mock.patch.object(tc, "LOCAL_MIN_S", 0):
            d = self.series()
        self.assertEqual(self.total(d), [10, 5, 0, 0])

    def test_slots_are_pruned_and_days_are_not(self):
        self.pi_session("s", "a", "sid-a", [("m1", 60, U)])
        self.series()
        later = NOW + tc.SLOT_KEEP_S + 7200
        with mock.patch.object(tc, "LOCAL_MIN_S", 0):
            tc.collect(now=later, home=self.home, cache_path=self.cache)
        e = next(iter(tc._load_cache(self.cache)["files"].values()))
        agg = e["prov"]["zai"]
        self.assertNotIn("slots", agg)
        self.assertEqual(len(agg["days"]), 1)

    def test_no_usage_is_an_empty_series_not_an_error(self):
        d = self.series()
        self.assertEqual((d["rows"], d["sessions"]), ([], []))

    def test_snapshot_only_names_the_series_it_never_carries_it(self):
        self.pi_session("s", "a", "sid-a", [("m1", 60, U)])
        sec, _ = tu.snapshot_section(now=NOW, home=self.home,
                                     cache_path=self.cache)
        self.assertEqual(sec["series"], {"24h": 15, "7d": 60})
        self.assertNotIn("rows", sec)

    def test_reply_stays_bounded(self):
        for s in range(90):
            self.pi_session("s", "f%d" % s, "sid-%d" % s, [
                ("m%d-%d" % (s, i), i * 900, U) for i in range(95)])
        d = self.series()
        self.assertEqual(len(d["sessions"]), tu.SERIES_SESSIONS)
        self.assertEqual(d["sessions_more"]["count"],
                         90 - tu.SERIES_SESSIONS)
        self.assertLess(len(json.dumps(d, separators=(",", ":"))), 64 * 1024)

    def test_every_provider_lists_its_own_and_the_rest_adds_up(self):
        """A small provider used to fall off the list whole, and its own page
        then called all of it unattributed."""
        big = {"in": 9000, "out": 900, "cw": 90, "cr": 5}
        for s in range(70):
            self.pi_session("s", "f%d" % s, "sid-%d" % s, [("m%d" % s, 60 + s, big)])
        for s in range(12):
            self.codex([(300 + s, 50, 30, 2)], sid="cx-%d" % s)
        d = self.series()
        self.assertLessEqual(len(d["sessions"]), tu.SERIES_LISTED)
        listed = {}
        for row in d["sessions"]:
            for m in row["by_model"]:
                k = (m["provider"], m.get("model"))
                listed[k] = [a + b for a, b in zip(listed.get(k, [0] * 4), m["t"])]
        self.assertGreaterEqual(sum(
            any(m["provider"] == "codex" for m in r["by_model"])
            for r in d["sessions"]), tu.SERIES_EACH)
        more = {(m["provider"], m.get("model")): m for m in d["sessions_more"]["by_model"]}
        for row in d["rows"]:
            k = (row["provider"], row.get("model"))
            total = [sum(c[i] for c in row["b"]) for i in range(1, 5)]
            rest = more.get(k, {"t": [0] * 4})["t"]
            self.assertEqual(total, [a + b for a, b in zip(listed.get(k, [0] * 4), rest)], k)
        self.assertEqual(d["sessions_more"]["tokens"],
                         sum(sum(m["t"][:3]) for m in more.values()))

    def test_a_running_codex_session_meets_its_record_and_its_title(self):
        u = "11111111-2222-4333-8444-555555555501"
        p = self.codex([(60, 500, 300, 20)], sid=u)
        q = os.path.join(os.path.dirname(p), "rollout-2026-01-01T00-00-00-%s.jsonl" % u)
        os.rename(p, q)
        snap = {"agents": [{"agent": "codex", "pane_id": "w1:p4", "workspace_id": "w1",
                            "agent_session": {"kind": "id", "value": u}}]}
        self.assertEqual(tu._live_specs(snap, self.home),
                         [(os.path.realpath(q), "codex", "w1:p4", "w1")])
        import tendril_titles as tt
        with mock.patch.object(tt, "known_titles", lambda home=None: {u: "Migrate billing"}):
            row = tu.series("24h", snap=snap, now=NOW, home=self.home,
                            cache_path=self.cache)["sessions"][0]
        self.assertEqual((row["pane_id"], row["title"]), ("w1:p4", "Migrate billing"))

    def test_cli(self):
        for bad in ([], ["--series"], ["--series", "1h"],
                    ["--series", "24h", "x"], ["24h"]):
            with mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(ra._usage_cmd(bad), 2, bad)
        out = io.StringIO()
        fake = mock.Mock(series=lambda w, snap=None: {"v": 1, "window": w})
        with mock.patch.dict("sys.modules", {"tendril_usage": fake}), \
                mock.patch.object(ra, "snapshot", lambda: None), \
                mock.patch("sys.stdout", out):
            self.assertEqual(ra._usage_cmd(["--series", "24h"]), 0)
        self.assertEqual(json.loads(out.getvalue()),
                         {"v": 1, "window": "24h"})


if __name__ == "__main__":
    unittest.main()
