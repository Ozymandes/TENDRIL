"""v0.3.3 native task editing, pause/resume and recurrence (host side)."""
import importlib.util
import json
import os
import threading
import time
import unittest
from datetime import datetime
from importlib.machinery import SourceFileLoader
from unittest import mock
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name, path):
    loader = SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


base = _load("tendril_schedule_test_base", os.path.join(HERE, "test_schedule.py"))
ts, NOW = base.ts, base.NOW
b64, payload, cap_of = base.b64, base.payload, base.cap_of
snap_of, pane, rec_launcher = base.snap_of, base.pane, base.rec_launcher
CAIRO = ZoneInfo("Africa/Cairo")
BERLIN = ZoneInfo("Europe/Berlin")


def local(zone, *ymdhm, fold=0):
    return int(datetime(*ymdhm, tzinfo=zone, fold=fold).timestamp())


class NativeBase(base.Base):
    def put(self, now=NOW, **over):
        doc = payload(**over)
        if "repeat" in over:
            doc.pop("trigger", None) if "trigger" not in over else None
        task, err = ts.decode_add(b64(doc), now, capacity=cap_of(),
                                  which=lambda k: True, home=self.home)
        self.assertIsNone(err)
        saved, err = ts.add_task(self.store, task, now)
        self.assertIsNone(err)
        return saved

    def edit(self, task_id, now=NOW, rev=1, **changes):
        return ts.update_task(self.store, task_id, b64(dict(changes, rev=rev)),
                              now, capacity=cap_of(), which=lambda k: True,
                              home=self.home)

    def rows(self):
        return ts.load_store(self.store)[0]["tasks"]

    def get(self, tid):
        return next(t for t in self.rows() if t["id"] == tid)

    def go(self, now, panes=(), log=None, pane_id="w15:p9"):
        return ts.run_tick(self.store, now=now, snap=snap_of(list(panes)),
                           capacity=cap_of(),
                           launcher=rec_launcher(pane=pane_id, log=log))


LATER = {"kind": "at", "at": int(NOW) + 7200}


class UpdateTests(NativeBase):
    def test_edit_keeps_the_id_and_records_what_changed(self):
        t = self.put(trigger=LATER)
        new = {"kind": "at", "at": int(NOW) + 9000}
        got, err, _ = self.edit(t["id"], now=NOW + 5, title="Renamed",
                                trigger=new)
        self.assertIsNone(err)
        self.assertEqual((got["id"], got["created_at"]),
                         (t["id"], t["created_at"]))
        self.assertEqual(got["rev"], 2)
        self.assertEqual(got["due_at"], new["at"])
        self.assertEqual(got["prompt"], t["prompt"])    # untouched field
        self.assertEqual(got["edits"], [
            {"at": int(NOW + 5), "rev": 2, "what": ["title", "trigger"]}])
        self.assertEqual(len(self.rows()), 1)

    def test_a_refused_edit_leaves_the_armed_task_byte_identical(self):
        t = self.put(trigger=LATER)
        before = json.dumps(self.get(t["id"]), sort_keys=True)
        for changes, want in (
                ({"title": ""}, ts.E_TITLE),
                ({"trigger": {"kind": "at", "at": 5}}, ts.E_TRIGGER),
                ({"trigger": {"kind": "at", "at": int(NOW) - 5}}, ts.E_PAST),
                ({"repeat": {"every": "daily", "time": "25:00",
                             "tz": "UTC"}}, ts.E_REPEAT),
                ({"repeat": {"every": "daily", "time": "09:00",
                             "tz": "Mars/Base"}}, ts.E_TZ),
                ({"harness": "nope"}, ts.E_HARNESS),
                ({"bogus": 1}, ts.E_FIELDS)):
            got, err, _ = self.edit(t["id"], **changes)
            self.assertIsNone(got, changes)
            self.assertEqual(err, want, changes)
            self.assertEqual(json.dumps(self.get(t["id"]), sort_keys=True),
                             before, changes)

    def test_a_save_that_fails_loses_nothing(self):
        t = self.put(trigger=LATER)
        with mock.patch.object(ts.os, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.edit(t["id"], title="Renamed")
        self.assertEqual(self.get(t["id"])["title"], t["title"])
        self.assertEqual(self.get(t["id"])["state"], ts.QUEUED)

    def test_stale_revision_is_a_conflict_with_the_current_task(self):
        t = self.put(trigger=LATER)
        self.edit(t["id"], title="First")
        got, err, cur = self.edit(t["id"], title="Second")
        self.assertIsNone(got)
        self.assertEqual(err, ts.E_CONFLICT)
        self.assertEqual((cur["title"], cur["rev"]), ("First", 2))
        self.assertEqual(ts.CODES[err], "conflict")

    def test_two_simultaneous_edits_only_one_wins(self):
        t = self.put(trigger=LATER)
        out = []
        gate = threading.Barrier(2)

        def worker(name):
            gate.wait()
            out.append(self.edit(t["id"], title=name)[1])
        ws = [threading.Thread(target=worker, args=(n,)) for n in "ab"]
        [w.start() for w in ws]
        [w.join() for w in ws]
        self.assertEqual(sorted(map(str, out)),
                         sorted(["None", ts.E_CONFLICT]))
        self.assertEqual(self.get(t["id"])["rev"], 2)

    def test_running_and_finished_tasks_refuse_edits(self):
        t = self.put()
        self.go(NOW)
        self.assertEqual(self.get(t["id"])["state"], ts.RUNNING)
        self.assertEqual(self.edit(t["id"], title="x")[1], ts.E_RUNNING_EDIT)
        self.assertEqual(ts.pause_task(self.store, t["id"], NOW)[1],
                         ts.E_RUNNING_EDIT)
        self.go(NOW + 60, [pane("w15:p9", "idle")])
        self.assertEqual(self.edit(t["id"], title="x")[1], ts.E_FINISHED)
        self.assertEqual(self.edit("t-20260101-00000000", title="x")[1],
                         ts.E_NO_TASK)

    def test_an_edit_that_loses_the_race_to_the_tick_is_refused(self):
        t = self.put()
        real = ts._build_task

        def slow(*a, **k):
            built = real(*a, **k)
            self.go(NOW)                       # the tick launches meanwhile
            return built
        with mock.patch.object(ts, "_build_task", side_effect=slow):
            got, err, cur = self.edit(t["id"], title="Too late")
        self.assertEqual(err, ts.E_RUNNING_EDIT)
        self.assertEqual(cur["state"], ts.RUNNING)
        self.assertEqual(self.get(t["id"])["title"], t["title"])

    def test_edited_task_runs_exactly_once_with_the_new_words(self):
        t = self.put(trigger=LATER)
        self.edit(t["id"], prompt="new words",
                  trigger={"kind": "at", "at": int(NOW) + 60})
        log = []
        for dt in (0, 60, 61, 7200, 7260):
            self.go(NOW + dt, [pane("w15:p9", "working")], log)
        self.assertEqual(log, [t["id"]])

    def test_a_words_only_edit_keeps_the_wait_and_its_notice(self):
        t = self.put(trigger={"kind": "at", "at": base.DUE,
                              "provider": "claude"})
        seen = []
        ts.run_tick(self.store, now=NOW, snap=snap_of([]),
                    capacity=cap_of("exhausted"),
                    notifier=lambda k, x: seen.append(k))
        self.assertEqual(self.get(t["id"])["state"], ts.WAITING_FOR_CAPACITY)
        self.edit(t["id"], title="Words")
        self.assertEqual(self.get(t["id"])["state"], ts.WAITING_FOR_CAPACITY)
        ts.run_tick(self.store, now=NOW + 30, snap=snap_of([]),
                    capacity=cap_of("exhausted"),
                    notifier=lambda k, x: seen.append(k))
        self.assertEqual(seen, ["waiting"])

    def test_no_change_is_said(self):
        t = self.put(trigger=LATER)
        self.assertEqual(self.edit(t["id"], title=t["title"])[1],
                         ts.E_NO_CHANGE)
        self.assertEqual(self.edit(t["id"])[1], ts.E_NO_CHANGE)
        self.assertEqual(self.get(t["id"])["rev"], 1)

    def test_a_task_from_an_older_host_is_editable(self):
        t = self.put(trigger=LATER)
        store = ts.load_store(self.store)[0]
        store["tasks"][0].pop("rev")
        ts.save_store(store)
        got, err, _ = self.edit(t["id"], title="Upgraded")
        self.assertIsNone(err)
        self.assertEqual(got["rev"], 2)

    def test_trigger_kind_can_change_both_ways(self):
        t = self.put(trigger=LATER)
        got, err, _ = self.edit(t["id"], trigger={"kind": "when_available",
                                                  "provider": "claude"})
        self.assertEqual((err, got["state"], got["due_at"]),
                         (None, ts.WAITING_FOR_CAPACITY, None))
        got, err, _ = self.edit(t["id"], rev=2, trigger=LATER)
        self.assertEqual((err, got["state"], got["due_at"]),
                         (None, ts.QUEUED, LATER["at"]))


class ReviewRegressionTests(NativeBase):
    """The independent review of 45f8b1a (2026-12-26)."""

    def test_words_edit_of_a_ready_task_never_strands_it(self):
        t = self.put(trigger={"kind": "when_available",
                              "provider": "claude"})
        store = ts.load_store(self.store)[0]
        store["tasks"][0].update(
            state=ts.READY, target={"kind": "existing", "pane": "w15:p5",
                                    "harness": "pi"})
        ts.save_store(store)
        look = lambda p: {"agent": "pi", "workspace_id": "w15",
                          "status": "working", "started_at": None}
        got, err, _ = ts.update_task(
            self.store, t["id"], b64({"rev": 1, "title": "Words"}), NOW,
            capacity=cap_of(), which=lambda k: True, home=self.home,
            lookup=look)
        self.assertEqual((err, got["state"]), (None, ts.WAITING_FOR_CAPACITY))
        log = []
        self.go(NOW + 30, [pane("w15:p5", "idle")], log, pane_id="w15:p5")
        self.assertEqual(log, [t["id"]])

    def test_words_edit_of_a_due_series_keeps_that_occurrence(self):
        nine = local(CAIRO, 2026, 12, 26, 9, 0)
        s = self.put(now=nine - 3600, repeat=DAILY)
        got, err, _ = self.edit(s["id"], now=nine + 10, title="Late words")
        self.assertEqual((err, got["due_at"]), (None, nine))
        log = []
        self.go(nine + 20, log=log)
        self.assertEqual(log, [ts.run_id_of(s["id"], nine)])

    def test_hostile_payloads_are_refusals_never_tracebacks(self):
        t = self.put(trigger=LATER)
        for changes in ({"target": "x"}, {"target": 5}, {"target": []},
                        {"trigger": "x"}, {"repeat": "x"}, {"title": {}},
                        {"workspace": []}, {"harness": {}}):
            got, err, _ = self.edit(t["id"], **changes)
            self.assertIsNone(got, changes)
            self.assertTrue(err, changes)
        deep = base.base64.urlsafe_b64encode(
            b"[" * 12000).decode().rstrip("=")
        self.assertEqual(ts.decode_add(deep, NOW)[1], ts.E_JSON)
        self.assertEqual(ts.update_task(self.store, t["id"], deep, NOW)[1],
                         ts.E_JSON)

    def test_resume_asks_the_provider_outside_the_lock(self):
        t = self.put(trigger={"kind": "on_reset", "provider": "claude"})
        ts.pause_task(self.store, t["id"], NOW)

        def capacity(pid):
            with ts._locked(self.store + ".lock", blocking=False):
                pass                           # raises if resume holds it
            return cap_of(resets_at=int(NOW) + 900)(pid)
        got, err = ts.resume_task(self.store, t["id"], NOW, capacity)
        self.assertEqual((err, got["state"], got["due_at"]),
                         (None, ts.WAITING_FOR_RESET, int(NOW) + 900))

    def test_a_clock_set_back_does_not_freeze_a_running_task(self):
        t = self.put()
        self.go(NOW)
        store = ts.load_store(self.store)[0]
        store["tasks"][0]["launched_at"] = NOW + 86400
        ts.save_store(store)
        stamped = dict(snap_of([pane("w15:p9", "idle")]),
                       **{ts.TAKEN_AT: NOW + 60})
        ts.run_tick(self.store, now=NOW + 60, snap=stamped)
        self.assertEqual(self.get(t["id"])["state"], ts.DONE)


class PauseTests(NativeBase):
    def test_paused_never_fires_and_resumes(self):
        t = self.put(trigger={"kind": "at", "at": int(NOW) + 60})
        ts.pause_task(self.store, t["id"], NOW)
        log = []
        self.go(NOW + 120, log=log)
        self.assertEqual(log, [])
        self.assertEqual(ts.resume_task(self.store, t["id"], NOW + 120)[1],
                         ts.E_PAST)            # would fire on the spot
        _, err, _ = self.edit(t["id"], now=NOW + 120, rev=2,
                              trigger={"kind": "at", "at": int(NOW) + 300})
        self.assertIsNone(err)
        self.assertEqual(self.get(t["id"])["state"], ts.PAUSED)
        got, err = ts.resume_task(self.store, t["id"], NOW + 130)
        self.assertEqual((err, got["state"]), (None, ts.QUEUED))
        self.go(NOW + 300, log=log)
        self.assertEqual(log, [t["id"]])

    def test_double_pause_and_resume_are_refused(self):
        t = self.put(trigger=LATER)
        self.assertEqual(ts.resume_task(self.store, t["id"], NOW)[1],
                         ts.E_NOT_PAUSED)
        ts.pause_task(self.store, t["id"], NOW)
        self.assertEqual(ts.pause_task(self.store, t["id"], NOW)[1],
                         ts.E_PAUSED)
        got, err = ts.cancel_task(self.store, t["id"], NOW)
        self.assertEqual((err, got["state"]), (None, ts.CANCELLED))


DAILY = {"every": "daily", "time": "09:00", "tz": "Africa/Cairo"}


class RepeatRuleTests(unittest.TestCase):
    def rule(self, **r):
        got, err = ts._valid_repeat(r, NOW)
        self.assertIsNone(err, r)
        return got

    def test_only_the_bounded_model_is_accepted(self):
        for bad in ({"every": "cron", "expr": "* * * * *"}, "daily", {},
                    {"every": "daily", "time": "9:00", "tz": "UTC"},
                    {"every": "weekly", "time": "09:00", "tz": "UTC"},
                    {"every": "weekly", "days": [], "time": "09:00",
                     "tz": "UTC"},
                    {"every": "weekly", "days": [0], "time": "09:00",
                     "tz": "UTC"},
                    {"every": "weekly", "days": [True], "time": "09:00",
                     "tz": "UTC"},
                    {"every": "interval", "minutes": 14},
                    {"every": "interval", "minutes": 10081},
                    {"every": "interval", "minutes": 60, "tz": "UTC"},
                    {"every": "daily", "time": "09:00", "tz": "UTC", "x": 1}):
            self.assertEqual(ts._valid_repeat(bad, NOW)[1], ts.E_REPEAT, bad)
        for tz in ("../../etc/passwd", "/etc/passwd", "", None, "Nope/Nope",
                   "A" * 65):
            self.assertEqual(ts._valid_repeat(
                {"every": "daily", "time": "09:00", "tz": tz}, NOW)[1],
                ts.E_TZ, tz)

    def test_daily_is_strictly_after(self):
        r = self.rule(**DAILY)
        at = local(CAIRO, 2026, 12, 26, 9, 0)
        self.assertEqual(ts.next_occurrence(r, at - 1), at)
        self.assertEqual(ts.next_occurrence(r, at), at + 86400)

    def test_weekly_days(self):
        r = self.rule(every="weekly", days=[5, 1, 1], time="18:30",
                      tz="Africa/Cairo")
        self.assertEqual(r["days"], [1, 5])
        sat = local(CAIRO, 2026, 12, 26, 12, 0)       # a Saturday
        mon = ts.next_occurrence(r, sat)
        self.assertEqual(mon, local(CAIRO, 2026, 12, 28, 18, 30))
        self.assertEqual(ts.next_occurrence(r, mon),
                         local(CAIRO, 2027, 1, 1, 18, 30))

    def test_dst_gap_fires_once_the_gap_later(self):
        r = self.rule(every="daily", time="02:30", tz="Europe/Berlin")
        before = local(BERLIN, 2027, 3, 27, 12, 0)
        at = ts.next_occurrence(r, before)
        self.assertEqual(datetime.fromtimestamp(at, BERLIN).strftime(
            "%Y-%m-%d %H:%M"), "2027-03-28 03:30")
        self.assertEqual(datetime.fromtimestamp(ts.next_occurrence(r, at),
                                                BERLIN).strftime(
            "%Y-%m-%d %H:%M"), "2027-03-29 02:30")

    def test_dst_overlap_fires_once_the_first_time(self):
        r = self.rule(every="daily", time="02:30", tz="Europe/Berlin")
        at = ts.next_occurrence(r, local(BERLIN, 2026, 10, 24, 12, 0))
        self.assertEqual(at, local(BERLIN, 2026, 10, 25, 2, 30, fold=0))
        self.assertEqual(datetime.fromtimestamp(ts.next_occurrence(r, at),
                                                BERLIN).strftime(
            "%Y-%m-%d %H:%M"), "2026-10-26 02:30")

    def test_interval_is_elapsed_time(self):
        r = {"every": "interval", "minutes": 90, "anchor": 10 ** 9}
        self.assertEqual(ts.next_occurrence(r, 10 ** 9 - 5), 10 ** 9)
        self.assertEqual(ts.next_occurrence(r, 10 ** 9), 10 ** 9 + 5400)
        self.assertEqual(ts.next_occurrence(r, 10 ** 9 + 5401),
                         10 ** 9 + 10800)


class SeriesTests(NativeBase):
    T0 = local(CAIRO, 2026, 12, 26, 8, 0)
    NINE = local(CAIRO, 2026, 12, 26, 9, 0)

    def series(self, repeat=None):
        return self.put(now=self.T0, repeat=repeat or DAILY)

    def runs(self, sid):
        return [t for t in self.rows() if t.get("series") == sid]

    def test_series_arms_its_next_occurrence_and_reads_as_a_one_off(self):
        s = self.series()
        self.assertEqual((s["state"], s["due_at"], s["trigger"]),
                         (ts.QUEUED, self.NINE,
                          {"kind": "at", "at": self.NINE}))
        p = ts.project(s)
        self.assertEqual(p["repeat"], DAILY)
        self.assertNotIn("prompt", p)

    def test_each_occurrence_runs_once_as_its_own_task(self):
        s = self.series()
        log = []
        for dt in (0, 30, 60):
            self.go(self.NINE + dt, [pane("w15:p9", "working")], log)
        self.assertEqual(len(log), 1)
        run = self.runs(s["id"])[0]
        self.assertEqual((run["state"], run["occurrence"], run["id"]),
                         (ts.RUNNING, self.NINE,
                          ts.run_id_of(s["id"], self.NINE)))
        cur = self.get(s["id"])
        self.assertEqual((cur["state"], cur["due_at"], cur["last_run"]),
                         (ts.QUEUED, self.NINE + 86400, run["id"]))
        self.go(self.NINE + 600, [pane("w15:p9", "idle")], log)
        self.assertEqual(self.runs(s["id"])[0]["state"], ts.DONE)
        self.go(self.NINE + 86400, log=log)
        self.assertEqual(len(log), 2)
        self.assertEqual(len(set(log)), 2)

    def test_crash_between_persist_and_launch_never_reruns(self):
        s = self.series()

        class Died(BaseException):
            pass

        def launcher(task):
            raise Died()
        with self.assertRaises(Died):
            ts.run_tick(self.store, now=self.NINE, snap=snap_of([]),
                        capacity=cap_of(), launcher=launcher)
        # on disk: the run is RUNNING and the series already moved on
        self.assertEqual(self.get(s["id"])["due_at"], self.NINE + 86400)
        log = []
        self.go(self.NINE + 30, log=log)
        self.assertEqual(log, [])
        self.assertEqual(self.runs(s["id"])[0]["failure"], "interrupted")

    def test_clock_set_back_never_repeats_an_occurrence(self):
        s = self.series()
        log = []
        self.go(self.NINE + 5, log=log)
        self.go(self.NINE + 60, [pane("w15:p9", "idle")], log)
        self.go(self.NINE - 1800, log=log)     # NTP stepped back
        self.assertEqual(self.get(s["id"])["due_at"], self.NINE)
        self.go(self.NINE + 1, log=log)
        self.assertEqual(len(log), 1)
        self.assertEqual(self.get(s["id"])["due_at"], self.NINE + 86400)

    def test_clock_jump_forward_and_back_does_not_strand_the_series(self):
        s = self.series()
        far = self.NINE + 400 * 86400
        self.go(far)                           # a bogus RTC for one tick
        self.go(self.T0 + 60)
        self.assertEqual(self.get(s["id"])["due_at"], self.NINE)

    def test_missed_occurrences_are_skipped_and_said_never_piled_up(self):
        s = self.series()
        log = []
        wake = self.NINE + 3 * 86400 + 2 * 3600        # asleep for days
        self.go(wake, log=log)
        self.assertEqual(log, [])
        cur = self.get(s["id"])
        self.assertEqual(cur["last_skip"]["reason"],
                         "the host was not running")
        self.assertEqual(cur["due_at"], self.NINE + 4 * 86400)

    def test_every_missed_occurrence_is_accounted_for(self):
        s = self.series()
        self.go(self.NINE + 3 * 86400 + 2 * 3600)      # asleep for days
        self.assertEqual(self.get(s["id"])["skips"], [
            {"at": self.NINE, "reason": "the host was not running",
             "through": self.NINE + 3 * 86400, "count": 4}])
        self.go(self.NINE + 4 * 86400)                 # this one runs
        self.go(self.NINE + 4 * 86400 + 60, [pane("w15:p9", "idle")])
        self.go(self.NINE + 5 * 86400 + 2 * 3600)      # and this one is missed
        cur = self.get(s["id"])
        self.assertEqual([k["at"] for k in cur["skips"]],
                         [self.NINE, self.NINE + 5 * 86400])
        self.assertNotIn("count", cur["skips"][1])
        self.assertEqual(len(self.runs(s["id"])), 1)
        self.assertEqual(ts.project(cur)["skips"], cur["skips"])

    def test_a_night_of_overlaps_is_one_entry_and_the_list_is_bounded(self):
        s = self.series({"every": "interval", "minutes": 15,
                         "anchor": self.NINE})
        busy, idle = [pane("w15:p9", "working")], [pane("w15:p9", "idle")]
        self.go(self.NINE)
        for i in range(1, 9):
            self.go(self.NINE + i * 900, busy)
        self.assertEqual(self.get(s["id"])["skips"], [
            {"at": self.NINE + 900, "count": 8,
             "reason": "the previous run was still active",
             "through": self.NINE + 8 * 900}])
        at = self.NINE + 8 * 900
        for _ in range(ts.SERIES_SKIPS_KEPT + 3):
            self.go(at + 60, idle)
            self.go(at + 900)                          # runs
            self.go(at + 1800, busy)                   # overlaps
            at += 1800
        self.assertEqual(len(self.get(s["id"])["skips"]),
                         ts.SERIES_SKIPS_KEPT)

    def test_what_a_wrong_clock_missed_is_taken_back(self):
        s = self.series()
        self.go(self.NINE + 400 * 86400)
        self.assertEqual(self.get(s["id"])["skips"][0]["count"], 401)
        self.go(self.T0 + 60)
        self.assertEqual(self.get(s["id"])["skips"], [])

    def test_a_short_outage_still_runs_the_occurrence(self):
        s = self.series()
        log = []
        self.go(self.NINE + ts.REPEAT_GRACE_S - 1, log=log)
        self.assertEqual(len(log), 1)
        self.assertEqual(self.runs(s["id"])[0]["occurrence"], self.NINE)

    def test_overlap_with_a_running_run_is_skipped(self):
        s = self.series({"every": "interval", "minutes": 15,
                         "anchor": self.NINE})
        log = []
        busy = [pane("w15:p9", "working")]
        self.go(self.NINE, log=log)
        self.go(self.NINE + 900, busy, log)
        self.assertEqual(len(log), 1)
        self.assertEqual(self.get(s["id"])["last_skip"],
                         {"at": self.NINE + 900,
                          "reason": "the previous run was still active"})
        self.go(self.NINE + 1800 - 30, [pane("w15:p9", "idle")], log)
        self.go(self.NINE + 1800, log=log)
        self.assertEqual(len(log), 2)

    def test_editing_a_series_changes_only_the_future(self):
        s = self.series()
        self.go(self.NINE)
        run = self.runs(s["id"])[0]
        got, err, _ = self.edit(s["id"], now=self.NINE + 60, prompt="v2",
                                repeat=dict(DAILY, time="10:00"))
        self.assertIsNone(err)
        self.assertEqual(got["due_at"], self.NINE + 3600)
        self.assertNotEqual(self.get(run["id"])["prompt"], "v2")
        self.assertEqual(self.edit(run["id"], title="x")[1],
                         ts.E_RUNNING_EDIT)

    def test_words_only_edit_of_a_series_keeps_its_time(self):
        s = self.series()
        got, err, _ = self.edit(s["id"], now=self.T0 + 5, title="Renamed")
        self.assertEqual((err, got["due_at"], got["edits"][-1]["what"]),
                         (None, self.NINE, ["title"]))

    def test_series_to_one_off_and_back(self):
        s = self.series()
        at = {"kind": "at", "at": self.NINE + 7}
        got, err, _ = self.edit(s["id"], now=self.T0, repeat=None, trigger=at)
        self.assertIsNone(err)
        self.assertNotIn("repeat", got)
        self.assertEqual(got["due_at"], at["at"])
        got, err, _ = self.edit(s["id"], now=self.T0, rev=2, repeat=DAILY)
        self.assertEqual((err, got["due_at"]), (None, self.NINE))

    def test_paused_series_resumes_at_a_future_occurrence(self):
        s = self.series()
        ts.pause_task(self.store, s["id"], self.T0)
        log = []
        self.go(self.NINE + 60, log=log)
        got, err = ts.resume_task(self.store, s["id"], self.NINE + 7200)
        self.assertEqual((err, got["due_at"]), (None, self.NINE + 86400))
        self.go(self.NINE + 7230, log=log)
        self.assertEqual(log, [])

    def test_cancelled_series_stops_and_its_run_lives_on(self):
        s = self.series()
        self.go(self.NINE)
        ts.cancel_task(self.store, s["id"], self.NINE + 5)
        log = []
        self.go(self.NINE + 86400, [pane("w15:p9", "working")], log)
        self.assertEqual(log, [])
        self.assertEqual(self.runs(s["id"])[0]["state"], ts.RUNNING)

    def test_old_host_code_would_treat_it_as_one_task(self):
        # the additive contract: every key an old tick reads is in place
        s = self.get(self.series()["id"])
        ev = ts._queued_tick(dict(s), self.NINE, None)
        self.assertEqual(ev["to"], ts.READY)

    def test_series_history_is_bounded(self):
        s = self.series({"every": "interval", "minutes": 15,
                         "anchor": self.NINE})
        one_off = self.put(now=self.T0, prompt="keep me",
                           trigger={"kind": "at", "at": self.T0 - 5})
        self.go(self.T0)
        self.go(self.T0 + 30, [pane("w15:p9", "idle")])
        for i in range(ts.SERIES_RUNS_KEPT + 6):
            at = self.NINE + i * 900
            self.go(at)
            self.go(at + 60, [pane("w15:p9", "idle")])
        self.go(self.NINE + 899 + (ts.SERIES_RUNS_KEPT + 5) * 900)
        self.assertLessEqual(len(self.runs(s["id"])), ts.SERIES_RUNS_KEPT + 1)
        self.assertEqual(self.get(one_off["id"])["state"], ts.DONE)

    def test_delivery_is_reported_apart_from_the_outcome(self):
        self.series()
        self.go(self.NINE)
        run = next(t for t in self.rows() if t.get("series"))
        p = ts.project(run)
        self.assertEqual(p["state"], ts.RUNNING)
        self.assertIn("delivered_at", p)
        self.assertNotIn("finished_at", p)

    def test_the_section_says_how_many_runs_its_list_was_cut_from(self):
        path = ts.store_paths(self.home)[1]
        row = {"title": "A", "prompt": "a", "workspace": "w1", "harness": "pi",
               "trigger": {"kind": "at", "at": 5}, "created_at": 1}
        n = ts.SECTION_TERMINAL_MAX + 3
        os.makedirs(os.path.dirname(path), exist_ok=True)
        store = {"schema_version": 1, "tasks": [
            dict(row, id="t-20261220-%08x" % i, state=ts.DONE,
                 finished_at=i + 1) for i in range(n)]}
        with open(path, "w") as f:
            json.dump(store, f)
        sec, _ = ts.snapshot_section(home=self.home)
        self.assertEqual((sec["finished"], len(sec["tasks"])),
                         (n, ts.SECTION_TERMINAL_MAX))

    def test_section_advertises_the_verbs(self):
        self.with_timer()
        sec, _ = ts.snapshot_section(home=self.home)
        self.assertEqual(sec["features"], ["update", "pause", "repeat"])
        self.assertIn("tz", sec)


class CliTests(NativeBase):
    """remote-agents schedule update|pause|resume, as the phone calls them."""

    def cli(self, *args):
        ra = base.RA
        out = __import__("io").StringIO()
        with mock.patch.dict(os.environ, {"HOME": self.home}), \
                mock.patch.object(ts, "store_paths",
                                  lambda home=None: (None, self.store, None)), \
                mock.patch.dict(__import__("sys").modules,
                                {"tendril_schedule": ts}), \
                mock.patch.object(ra, "_schedule_capacity",
                                  lambda: cap_of()), \
                mock.patch.object(ts, "_installed",
                                  lambda *a, **k: True), \
                mock.patch("sys.stdout", out):
            code = ra._schedule_cmd(list(args))
        return code, json.loads(out.getvalue())

    def test_structured_outcomes(self):
        soon = {"kind": "at", "at": int(time.time()) + 7200}
        t = self.put(now=time.time(), trigger=soon)
        code, doc = self.cli("update", t["id"], b64({"rev": 1, "title": "N"}))
        self.assertEqual((code, doc["ok"], doc["task"]["title"],
                          doc["task"]["rev"]), (0, True, "N", 2))
        self.assertNotIn("prompt", doc["task"])
        code, doc = self.cli("update", t["id"], b64({"rev": 1, "title": "M"}))
        self.assertEqual((code, doc["code"], doc["task"]["title"]),
                         (1, "conflict", "N"))
        self.assertNotIn("prompt", doc["task"])
        self.assertEqual(self.cli("pause", t["id"])[1]["task"]["state"],
                         "PAUSED")
        self.assertEqual(self.cli("pause", t["id"])[1]["code"], "state")
        self.assertEqual(self.cli("resume", t["id"])[1]["task"]["state"],
                         "QUEUED")
        self.assertEqual(self.cli("resume", "t-1")[1]["code"], "invalid")
        self.assertEqual(self.cli("pause", "t-20260101-00000000")[1]["code"],
                         "not_found")


if __name__ == "__main__":
    unittest.main()
