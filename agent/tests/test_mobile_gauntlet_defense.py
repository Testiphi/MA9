"""Single-task defensive qualifier tests. No live inputs or external OCR needed."""
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from gauntlet_replay import DailyReplay, Scene, word
from test_gauntlet_bo5 import paint_start, paint_continue, result
from test_gauntlet_hold import DUE, Replay, entry, retained
from ma9_agent import android_gauntlet as android
from ma9_agent.gauntlet_daily_fsm import observe_gauntlet_screen
from ma9_agent.gauntlet_guard import DailyGuard, Halt
from ma9_agent.gauntlet_mobile_defense import MobileDefenseRun
from ma9_agent.gauntlet_mobile_defense_pages import defense_scoreboard, defense_setup
from ma9_agent.gauntlet_mobile_qualifier import qualification_scoreboard


TRACKS = (("花都疾驰", "铁塔飞跃"), ("热带天堂", "地狱谷"), ("季风秘境", "碎石山路"),
          ("海港博物馆", "海洋爆冲"), ("古老斗技场", "旧时风情"))
STRATEGY = {"tracks": [dict(big=big, small=small) for big, small in TRACKS]}
TIMES = tuple(20123 + 1000*i for i in range(5))
PREPARE = dict(event="defense_prepare", mode="race", rounds=1)
HOLD = dict(event="defense_hold", mode="race", rounds=1, hold_clock="23:44:00", hold_confirmed=True,
            hold_due="2026-12-27T23:44:00+08:00")


def _scene_sample(scene):
    ui = DailyReplay([scene])
    return DailyGuard(ui, ui.capture, ui.ocr, ui.sleep, None).read("fixture")


def _setup(*, empty=False, painted=True, missing_time=None):
    xs = (260, 850, 964, 1076, 1190)
    rows = [word("资格赛"), word("自动选车", (150, 650, 86, 28)),
            word("会选择你性能分最高的五辆车", (438, 649, 290, 30)),
            word("开始", (1084, 646, 70, 40))]
    for index, (x, (big, small)) in enumerate(zip(xs, TRACKS)):
        if index:
            rows.extend([word(big, (x-38, 220, 76, 23)), word(small, (x-30, 237, 60, 19))])
        else:
            rows.extend([word(big, (x-60, 215, 120, 40)), word(small, (x-40, 250, 80, 24))])
        if empty:
            rows.append(word("选择车辆", ((x if index else 598)-33, 510, 66, 24)))
    if not empty:
        rows.extend([word("更换车辆", (565, 495, 66, 24)), word("TOUCHDRIVE", (842, 631, 136, 28)),
                     word("开", (863, 663, 24, 22)), word("关", (932, 663, 24, 22))])

    def paint(frame):
        if painted:
            frame[632:696, 65:321] = 255
        if not empty:
            paint_start(frame)
            frame[655:697, 840:908] = (0, 248, 194)
        for index, x in enumerate(xs):
            if index == missing_time:
                continue
            y = 370 if index else 292
            for offset in (-30, -22, -9, -1, 14, 22, 30):
                frame[y-1:y+1, x+offset-2:x+offset+3] = 255
            for dx, dy in ((-16, -5), (-16, 4), (8, 4)):
                frame[y+dy:y+dy+3, x+dx:x+dx+2] = 255
    return Scene(rows, paint=paint)


def _result_with_retry(*, white=True):
    def paint(frame):
        paint_continue(frame)
        if white:
            frame[635:701, 65:312] = 255
    clean = retained()
    return replace(clean, rows=[*clean.rows, word("重新开始1", (105, 648, 158, 36))], paint=paint)


def _series(*, auto=True, with_fifth=False):
    ready = _setup()
    scenes = [entry(), entry()]
    if auto:
        scenes.extend([_setup(empty=True)] * 2)
    scenes.extend([ready]*3)
    for index in range(1, 6 if with_fifth else 5):
        city, track = TRACKS[index-1]
        race = result(index, "已完成", button="继续" if index == 5 else "下一场比赛",
                      extra=[word(city, (62, 103, 104, 25)), word(track, (240, 103, 104, 25)),
                             word(f"00:2{index-1}.123", (434, 215, 140, 30))])
        scenes.extend([race, race])
    scenes.extend([_result_with_retry()] * 2)
    return scenes


def _ranked():
    return Scene([word("对决"), word("防御", (780, 640, 67, 38)),
                  word("挑战", (1085, 640, 67, 38)), word("5/5", (910, 70, 72, 28))])


class DefensePageTests(unittest.TestCase):
    def test_strict_request_contract(self):
        for opts in (PREPARE, HOLD):
            self.assertEqual(android.options(opts), (opts["event"], "race", 1))
            for key in ("event", "rounds", "mode"):
                if key != "event":
                    with self.assertRaises(ValueError):
                        android.options({k:v for k,v in opts.items() if k != key})
            for change in (dict(refresh=True), dict(mode="preview"), dict(rounds=True), dict(rounds=2),
                           dict(allow_submit_qualification=True), dict(run_limit="one"), dict(snipe_submit_now=True)):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    android.options(dict(opts, **change))
        for change in (dict(hold_clock="23:42:59"), dict(hold_confirmed=1), dict(hold_clock="23:45:00"),
                       dict(hold_confirmed=False), dict(hold_clock=None), dict(hold_confirmed=None),
                       dict(hold_due=None), dict(hold_due="2026-12-26T23:44:00+08:00"),
                       dict(hold_due="2026-12-27T23:44:00+09:00"), dict(hold_due="2026-12-27T23:44:01+08:00")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                android.options(dict(HOLD, **change))
        for change in (dict(hold_confirmed=False), dict(hold_clock="23:44:00")):
            with self.assertRaises(ValueError):
                android.options(dict(PREPARE, **change))

    def test_retry_button_is_never_an_action_or_legacy_exception(self):
        sample = _scene_sample(_result_with_retry())
        self.assertEqual(defense_scoreboard(sample), TIMES)
        plain = [dict(r, text="重新开始") if "重新开始" in r["text"] else r for r in sample.words]
        self.assertEqual(defense_scoreboard(replace(sample, words=plain)), TIMES)
        self.assertEqual(defense_scoreboard(replace(sample, words=[*plain, word("1", (266, 648, 20, 30))])), TIMES)
        for quote in ("2", "￥1", "购买", "确认"):
            with self.subTest(quote=quote), self.assertRaises(Halt):
                defense_scoreboard(replace(sample, words=[*plain, word(quote, (266, 648, 30, 30))]))
        with self.assertRaises(Halt):
            qualification_scoreboard(sample)
        for bad in (_scene_sample(_result_with_retry(white=False)),
                    replace(sample, words=[*sample.words, word("确认", confidence=.1)]),
                    replace(sample, words=[*sample.words, word("蓝币", confidence=.1)]),
                    replace(sample, words=[r for r in sample.words if r["text"] != "00:21.123"]),
                    replace(sample, words=[dict(r, text="重新开始2") if "重新开始" in r["text"] else r
                                           for r in sample.words]),
                    replace(sample, words=[dict(r, box=[990,640,165,35]) if "重新开始" in r["text"] else r
                                           for r in sample.words])):
            with self.assertRaises(Halt):
                defense_scoreboard(bad)

    def test_auto_pick_requires_explicit_five_empty_positions_and_blank_clocks(self):
        def analyze(scene):
            sample = _scene_sample(scene)
            page = observe_gauntlet_screen(sample.words, frame=sample.frame, strategy_data=STRATEGY)
            return defense_setup(sample, page)
        empty = _setup(empty=True)
        self.assertEqual(analyze(empty), (TRACKS, (193, 664)))
        self.assertEqual(analyze(_setup()), (TRACKS, None))
        for scene in (replace(empty, rows=[r for r in empty.rows if r["box"][0] != 817]),
                      replace(empty, rows=[*empty.rows, word("额外价格", (33, 440, 83, 22), .05)]),
                      replace(empty, rows=[*empty.rows, word("10", (281, 642, 24, 29))]),
                      _setup(empty=True, painted=False), _setup(empty=True, missing_time=1),
                      _setup(missing_time=4), replace(empty, rows=[*empty.rows, word("更换车辆")])):
            with self.assertRaises(Halt):
                analyze(scene)


class DefenseFlowTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        name = self.root / "bundle/data/generated/duel_mea_strategy.json"
        name.parent.mkdir(parents=True)
        name.write_text(json.dumps(STRATEGY), encoding="utf8")

    def play(self, scenes, *, opts=PREPARE, saved=None, conflict=False, late=False, abort_at=None):
        ui = self.ui = Replay(scenes, start=DUE-timedelta(hours=2))
        host = NS(context=ui, _stop_fn=lambda: ui.tasker.stopping, _emit_log=Mock(),
                  _probe_live_account_conflict=Mock(return_value=conflict),
                  storage=NS(bundle_root=self.root/"bundle", data_root=self.root/"data", debug_dir=self.root/"logs"))
        self.hold = hold = Mock(window=ui.window)
        hold.preflight.return_value = saved
        if late:
            hold.check_start.side_effect = Halt("已错过新开五场的安全窗口")

        def finish(times, record):
            record.update(phase="stop_hold_qualified", reason="qualification_held", screen="qualification_results",
                          submitted=False, attempted=False, hold_screen=True, qualification_times_ms=list(times))
            if opts["event"] == "defense_hold":
                record.update(phase="stop_daily_done", reason="ranked_lobby_observed", screen="ranked_lobby",
                              submitted=True, attempted=True, hold_screen=False)
        hold.finish.side_effect = finish

        def runner(bundle, catalog, log, races):
            def drive(context, decision):
                slot = decision.metadata["race_slot"]
                races.summaries.append(dict(race_slot=slot, verified=True))
                return slot != abort_at
            return drive

        def session(*args):
            return MobileDefenseRun(*args, capture=ui.capture, ocr=ui.ocr, sleep=ui.sleep)
        fake = NS(MobileDefenseHold=Mock(return_value=hold))
        with (patch.dict(sys.modules, {"ma9_agent.gauntlet_mobile_hold": fake}),
              patch.object(android, "MobileDefenseRun", side_effect=session),
              patch.object(android, "_runner", side_effect=runner),
              patch("ma9_agent.mp_workflows._series_catalog", return_value=None)):
            return android.run_android_gauntlet(host, dict(opts), time.monotonic())

    def test_auto_pick_once_five_distinct_receipts_and_no_submission(self):
        result = self.play(_series())
        self.assertEqual(result.status, "completed", result)
        self.assertEqual(self.ui.clicks[:2], [(1095,678), (193,664)])
        self.assertEqual(len(self.ui.clicks), 7)
        self.assertEqual(self.ui.captures, len(_series()))
        self.assertEqual(result.report["qualification_times_ms"], list(TIMES))
        self.assertTrue(result.report["prepared_defense"])
        self.assertFalse(result.report["reused_defense"] or result.report["submitted"] or result.report["attempted"])
        self.assertFalse(result.report["pending_challenge"])
        self.assertEqual(result.report["ticket_debits"], [])
        self.assertEqual(result.report["blue_before"], result.report["blue_after"])
        self.assertEqual(result.report["coins_before"], result.report["coins_after"])
        self.assertEqual([r["race_slot"] for r in result.report["races"]], [1, 2, 3, 4, 5])
        self.assertEqual(len(result.report["challenges"][0]["results"]), 5)
        self.hold.finish.assert_called_once()

    def test_ready_squad_is_not_overwritten_and_fifth_race_continue_is_verified(self):
        result = self.play(_series(auto=False, with_fifth=True))
        self.assertEqual(result.status, "completed", result)
        self.assertEqual(len(self.ui.clicks), 7)
        self.assertNotIn((193, 664), self.ui.clicks)
        self.assertFalse(result.report["submitted"])

    def test_existing_results_take_precedence_without_repeating_a_race(self):
        for opts in (PREPARE, HOLD):
            result = self.play([_result_with_retry()]*2, opts=opts, saved=TIMES)
            self.assertEqual((result.status, self.ui.clicks), ("completed", []), result)
            self.assertTrue(result.report["reused_defense"])
            self.assertFalse(result.report["prepared_defense"])
            self.assertEqual(result.report["submitted"], opts == HOLD)
            self.assertEqual(result.report["races"], [])
            self.hold.check_start.assert_not_called()

    def test_ranked_lobby_skips_both_modes_without_qualification_or_submission(self):
        for opts in (PREPARE, HOLD):
            result = self.play([_ranked()]*2, opts=opts)
            self.assertEqual(result.status, "skipped", result)
            self.assertEqual(result.report["reason"], "already_ranked")
            self.assertEqual(result.report["hold_screen"], False)
            self.assertEqual(result.report.get("hold_clock"), opts.get("hold_clock"))
            self.assertFalse(any(k in result.report for k in ("attempted_at", "delay_seconds", "hold_due", "receipt")))
            self.assertEqual(self.ui.clicks, [])
            self.hold.finish.assert_not_called()

    def test_qualifier_balance_ocr_is_optional_for_entry_retention_and_rank_check(self):
        cases = (([entry(), replace(entry(), blue=32918), retained(), retained()], "completed", 1),
                 ([_ranked(), replace(_ranked(), coins=None)], "skipped", 0),
                 ([retained(), replace(retained(), blue=None, coins=None)], "completed", 0))
        for scenes, status, clicks in cases:
            result = self.play(scenes)
            self.assertEqual(result.status, status, result)
            self.assertEqual(len(self.ui.clicks), clicks)
            self.assertEqual(result.report["ticket_debits"], [])

    def test_missing_proof_prepared_marker_and_late_start_all_stop(self):
        empty = _setup(empty=True)
        for scenes, kwargs, clicks in [
            ([entry(),entry(),empty], dict(saved=TIMES), 1),
            ([entry(),entry(),empty], dict(late=True), 1),
            ([entry(),entry(),empty,_setup()], {}, 1),
            ([entry(),entry(),empty,empty,empty], {}, 2),
            ([entry(),entry(),_setup(missing_time=0)], {}, 1),
            ([retained(),retained()], dict(saved=[1]*5), 0),
            ([retained()], dict(conflict=True), 0),
            ([result(3,"已完成")], {}, 0),
            ([Scene([word("重新开始"), word("取消"), word("确认")])], {}, 0),
        ]:
            with self.subTest(scenes=len(scenes), kwargs=kwargs):
                report = self.play(scenes, **kwargs)
                self.assertFalse(report.ok, report)
                self.assertEqual(report.status, "safety_stopped")
                self.assertEqual(len(self.ui.clicks), clicks, report)
                self.assertNotIn(report.report["reason"], ("IndexError", "AttributeError", "TypeError"))
                self.hold.finish.assert_not_called()

    def test_interrupted_race_survives_restart_and_forbids_all_new_actions(self):
        result = self.play(_series(), abort_at=2)
        self.assertFalse(result.ok)
        self.assertTrue(result.report["pending_challenge"])
        self.assertEqual(len(self.ui.clicks), 4)
        self.hold.finish.assert_not_called()
        second = self.play([entry()])
        self.assertFalse(second.ok)
        self.assertTrue(second.report["pending_challenge"])
        self.assertEqual(self.ui.clicks, [])
        self.hold.finish.assert_not_called()
