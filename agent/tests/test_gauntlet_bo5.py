"""Offline controller replays for race permissions, BO5 bindings and interrupts."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gauntlet_replay import DailyReplay, Scene, lobby, word
from ma9_agent.gauntlet_controls import race_button_lit
from ma9_agent.gauntlet_daily_fsm import (
    GauntletActionKind as Action, GauntletDailyMode, GauntletDailyPolicy,
    GauntletDailyStateMachine, GauntletObservation, GauntletScreenState as Screen,
    observe_gauntlet_screen,
)
from ma9_agent.gauntlet_runtime_hooks import TDRaceHookState, make_td_race_runner_hook
from ma9_agent.race_strategy_schema import RaceStrategyCatalog
from ma9_agent.td_race_adapter import TDRaceRunSummary, run_td_strategy_race
from test_currency_guard import _synthetic_spend_modal_bgr
import test_td_race_adapter as td

ACTIVE = GauntletDailyPolicy(mode=GauntletDailyMode.SANDBAG_DAILY, allow_start_race=True)
BUTTON = (1030, 636, 172, 40)
PAIR = ("沙漠高速", "桥间争霸")


def paint_start(frame):
    frame[606:704, 973:1258] = (0, 130, 251)


def paint_continue(frame):
    frame[606:704, 973:1258] = (19, 252, 196)


def ready(title="挑战", *, button="开始", box=BUTTON, confidence=.99, extra=(), **kwargs):
    kwargs.setdefault("paint", paint_start)
    return Scene([word(title), word("自动选车"), word(button, box, confidence), *extra], **kwargs)


def result(n, outcome="获胜", *, button="下一场比赛", box=BUTTON, extra=(), **kwargs):
    kwargs.setdefault("paint", paint_continue)
    return Scene([word(f"比赛#{n} {outcome}"), word(button, box), *extra], **kwargs)


def finish(**changes):
    return replace(TDRaceRunSummary(
        status="finished_race", race_started=True, stop_reason="screen:result", last_screen="result",
        ticks=50, accepted_progress=98, strategy_track=None, strategy_status=None,
        fired_actions=0, missed_actions=0, elapsed_s=31.,
    ), **changes)


def runner(fn, *, state=None, catalog=None, **opts):
    return make_td_race_runner_hook(
        strategy_catalog=catalog or RaceStrategyCatalog(), race_fn=fn, state=state,
        hud_reader_factory=lambda: None, **opts)


def real_driver(ctx, doc, **opts):
    return run_td_strategy_race(ctx, doc, tick_interval_s=0,
                                monotonic=td.FakeClock(step_s=.5).monotonic, **opts)


def progress_18(frame):
    frame[:] = td._render_progress_frame(18)


def squad(outcomes, *, tracks=None):
    return GauntletObservation(
        screen=Screen.ATTACK_SQUAD, reason="replay", ready_to_start=True, tickets_cur=4,
        attack_snapshot=dict(
            tracks=tracks or [PAIR] * 5, slot_outcomes=outcomes,
            attack_session_slots=[
                {"slot": i, "status": "unplayed" if value == "pending" else value}
                for i, value in enumerate(outcomes, 1)
            ],
        ),
    )


def assert_saved(test, folder, ui, record):
    case = Path(folder) / record["case"]
    test.assertEqual(json.loads((case / "report.json").read_bytes()), record)
    image = cv2.imdecode(np.frombuffer((case / "frame.png").read_bytes(), np.uint8), 1)
    np.testing.assert_array_equal(image, ui.current)
    test.assertEqual(len(list(Path(folder).glob("*/frame.png"))), 1)
    test.assertFalse(ui.leaks)


class BO5ReceiptTest(unittest.TestCase):
    def test_bo5_passive_price_check_binds_outcome(self):
        from unittest.mock import Mock
        from ma9_agent.gauntlet_guard import DailyGuard, Halt, Sample
        def receipt(n, weak=False):
            scene = result(n, extra=[word("¥", (850, 110, 20, 20), .38)] if weak else [])
            return Sample(scene.render(1)[0], scene.rows, None, None)
        io = DailyGuard(None, None, None, lambda _: None, None)
        io.wait = Mock()
        io.read = Mock(side_effect=[receipt(1, True), receipt(1), receipt(1)])
        self.assertEqual(io.recheck_bo5(receipt(1, True)).words, result(1).rows)
        self.assertEqual(io.read.call_count, 3)
        io.read = Mock(return_value=receipt(2))
        with self.assertRaises(Halt):
            io.recheck_bo5(receipt(1, True))
        from dataclasses import replace
        clean = replace(receipt(1), blue=100, coins=30)
        io.read = Mock(side_effect=[clean, replace(clean, coins=29)])
        with self.assertRaisesRegex(Halt, "bo5_result_changed"):
            io.recheck_bo5(receipt(1, True))

    def test_no_policy_or_no_runner_never_taps(self):
        for screen in (ready(), ready("资格赛"), result(2)):
            for policy, status in ((replace(ACTIVE, allow_start_race=False), "stop_dry_run_ready"),
                                   (ACTIVE, "stop_hook_required")):
                ui = DailyReplay([screen])
                report = ui.run(policy=policy)
                self.assertEqual(report.status, status, report.to_dict())
                self.assertEqual((ui.captures, ui.clicks), (1, []))

    def test_unknown_conflicting_weak_or_final_result_cannot_advance(self):
        for scene in (result(0), result(6), result(5), result(2, button="返回大厅"),
                      result(2, extra=[word("比赛#4 失利")]), result(2, extra=[word("比赛#2 失败")]),
                      result(1, extra=[word("比赛#4 失败", confidence=.2)]),
                      Scene([word("下一场比赛", BUTTON)]), Scene([word("RACE WON"), word("NEXT RACE", BUTTON)]),
                      Scene([word("比赛#1 获胜", confidence=.61), word("下一场比赛", BUTTON)])):
            with self.subTest(words=scene.rows):
                ui = DailyReplay([scene])
                report = ui.run(policy=ACTIVE, race_runner_hook=lambda *_: True)
                self.assertEqual(report.status, "stop_safety_blocked")
                self.assertEqual((ui.captures, ui.clicks), (1, []))

    def test_overlap_repeats_race_number(self):
        title = word("比赛#3", (69,70,108,33))
        for text, x, expected in (("3失败",161,3),("4失败",161,None),("3失败",180,None)):
            obs = observe_gauntlet_screen([title,word(text,(x,70,77,33)), word("下一场比赛", BUTTON)])
            self.assertEqual(obs.bo5_race_index, expected)
            if expected:
                self.assertIs(obs.bo5_race_won, False)

    def test_receipt_pairs_by_geometry_instead_of_ocr_stream_order(self):
        # An unrelated clock/map may occur between title and outcome in the OCR array.
        for idx, label, expected in ((1, "已完成", "qualification"), (2, "获胜", "attack")):
            rows = [word("下一场比赛", (1278, 978, 179, 45)), word(label, (205, 86, 87, 44)),
                    word("赛道名称", (305, 126, 109, 34)), word(f"比赛#{idx}", (84, 86, 141, 40))]
            for sample in (rows, rows[::-1]):
                obs = observe_gauntlet_screen(sample, image_size=(1567, 1080))
                self.assertEqual((obs.bo5_race_kind, obs.bo5_race_index), (expected, idx))
        rows = [word("RACE #3", (71, 60, 135, 32)), word("WON", (214, 63, 73, 27)), word("NEXT RACE", BUTTON)]
        self.assertEqual(observe_gauntlet_screen(rows).bo5_race_index, 3)

    def test_receipt_never_joins_irrelevant_outcomes_or_ambiguous_headers(self):
        start = word("比赛#2", (61, 62, 122, 28))
        victory = word("获胜", (184, 61, 53, 29))
        for labels in ([start, word("获胜", (184, 101, 50, 29))],
                       [start, word("获胜", (530, 62, 120, 28))],
                       [start, dict(victory, confidence=.55)],
                       [start, victory, dict(victory, text="失败")],
                       [start, victory, dict(start, text="比赛#1", confidence=.32)],
                       [word("比赛#2 已完成", (530, 236, 122, 26))]):
            obs = observe_gauntlet_screen([*labels, word("下一场比赛", BUTTON)])
            self.assertIsNone(obs.bo5_race_index)
            self.assertTrue(GauntletDailyStateMachine(ACTIVE).decide(obs).terminal)

    def test_reference_button_pixels_at_historical_ocr_centers(self):
        # These points are measurements on the stored images, never input targets.
        base = Path(__file__).resolve().parents[2] / "captures"
        tablet = base / "reference_tablet/duel"
        samples = [
            (tablet, "01_*.jpg", (1367, 999), False, True),
            (tablet, "02_*.jpg", (1368, 1000), False, True),
            (tablet, "03_*.jpg", (1367, 1000), False, True),
            (tablet, "04_*.jpg", (1367, 1000), False, True),
            (tablet, "10_*.jpg", (1362, 992), True, False),
            (tablet, "12_*.jpg", (1297, 1024), False, True),
            (base, "*对决*第1赛道展开_已选车_可开始.png", (1118, 665), True, True),
            (base, "*对决*第1赛道展开_未选车.png", (1116, 661), True, False),
        ]
        for folder, pattern, point, start, lit in samples:
            with self.subTest(pattern=pattern):
                path, = folder.glob(pattern)
                frame = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), 1)
                self.assertIs(race_button_lit(frame, point, start=start), lit)

    def test_disabled_label_or_extra_cost_rejects_both_frames(self):
        self.assertFalse(observe_gauntlet_screen(ready("资格赛", extra=[word("选择车辆")]).rows).ready_to_start)
        for active, veto in [(ready(), ready(paint=None)), (result(2), result(2, paint=None)),
                             (result(2), result(2, paint=paint_start)),
                             (ready(), ready(extra=[word("1", (1197, 645, 12, 21))]))]:
            for sequence in ([veto], [active, veto]):
                ui = DailyReplay(sequence)
                report = ui.run(policy=ACTIVE, race_runner_hook=lambda *_: True)
                self.assertEqual(report.status, "stop_safety_blocked", report.to_dict())
                self.assertEqual((ui.captures, ui.clicks), (len(sequence), []))

    def test_changed_second_frame_blocks_every_input(self):
        pairs = [(ready(), other) for other in (
            ready("资格赛"), ready(confidence=.7), ready(blue=32918),
            ready(extra=[word("购买")]), ready(extra=[word("开始", (955, 625, 80, 25))]),
            ready(box=(940, 620, 90, 30)), ready(extra=[word("取消")]),
        )]
        pairs += [(result(1), other) for other in (result(2), result(1, "失利"),
                                                   result(1, "已完成"), result(1, box=(40, 40, 30, 20)))]
        for first, other in pairs:
            with self.subTest(other=other.rows):
                ui = DailyReplay([first, other])
                report = ui.run(policy=ACTIVE, race_runner_hook=lambda *_: True)
                self.assertEqual(report.status, "stop_safety_blocked", report.to_dict())
                self.assertEqual((ui.captures, ui.clicks), (2, []))

    def test_false_none_truthy_error_and_stop_are_not_success(self):
        for outcome in (False, None, 1, "completed", finish(), RuntimeError(), "stop"):
            def run(ctx, _decision):
                ctx.event("runner")
                if outcome == "stop":
                    ctx.tasker.stopping = True
                    return True
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

            ui = DailyReplay([ready(), ready(), result(1)])
            report = ui.run(policy=ACTIVE, race_runner_hook=run)
            expected = ("stopped" if outcome == "stop" else
                        "stop_runtime_error" if isinstance(outcome, Exception) else "stop_hook_failed")
            self.assertEqual(report.status, expected)
            self.assertEqual((ui.captures, len(ui.clicks), ui.events[-1]), (2, 1, "runner"))
            self.assertFalse(ui.leaks)

    def test_restart_warning_is_not_a_free_start_even_after_a_zero_result(self):
        for scene in (Scene([word("资格赛失利"), word("00:00.000")] * 5 +
                            [word("重新开始资格赛1", BUTTON)]),
                      Scene([word("重新开始"), word("重新开始资格赛会导致你当前的进度丢失。"),
                             word("重新开始资格赛1", (524, 541, 240, 36))])):
            with TemporaryDirectory() as folder:
                ui = DailyReplay([scene])
                report = ui.run(policy=ACTIVE, race_runner_hook=lambda *_: True, evidence_dir=folder)
                self.assertEqual(report.status, "stop_safety_blocked", report.to_dict())
                self.assertEqual((ui.captures, ui.clicks), (1, []))
                assert_saved(self, folder, ui, report.guard)

    def test_even_success_requires_matching_receipt_before_next_input(self):
        for after in (ready(), lobby(), result(1), result(3), result(2, "已完成"),
                      result(2, extra=[word("异地登录")]), result(2, blue=32000),
                      Scene([word("挑战获胜"), word("继续", BUTTON)])):
            with TemporaryDirectory() as folder:
                ui = DailyReplay([result(1), result(1), after])
                report = ui.run(policy=ACTIVE, race_runner_hook=lambda *_: True, evidence_dir=folder)
                self.assertIn(report.status, ("stop_hook_failed", "stop_safety_blocked", "stop_handoff_critical"))
                self.assertEqual((ui.captures, len(ui.clicks)), (3, 1))
                self.assertNotIn("receipt", report.history[0])
                assert_saved(self, folder, ui, report.guard)

    def test_stop_at_every_boundary_without_late_input_or_capture(self):
        scenes = [result(4), result(4)] + [Scene([word("挑战失利"), word("继续", BUTTON)], paint=paint_continue)] * 2 + [lobby()]

        def race(ctx, _doc, **_opts):
            ctx.event("runner")
            return finish()

        normal = DailyReplay(scenes)
        self.assertEqual(normal.run(policy=ACTIVE, race_runner_hook=runner(race)).status, "stop_no_tickets")
        self.assertEqual(len(normal.clicks), 2)
        for event in range(1, len(normal.events) + 1):
            with self.subTest(event=event):
                ui = DailyReplay(scenes)
                ui.stop_at = event
                report = ui.run(policy=ACTIVE, race_runner_hook=runner(race))
                self.assertEqual(report.status, "stopped")
                self.assertEqual(ui.events, normal.events[:event])
                self.assertIsNone(report.guard)
                self.assertFalse(ui.leaks)

    def test_five_qualification_races_have_no_attack_strategy_or_sixth_start(self):
        scenes = [ready("资格赛")] * 2
        for n in range(1, 5):
            scenes += [result(n, "已完成")] * 2
        scenes.append(Scene([word("资格赛结果"), word("完成资格赛")]))
        ui = DailyReplay(scenes)
        state = TDRaceHookState(current_race_slot=1, planned_tracks=[PAIR] * 5)
        docs = []

        def race(_ctx, doc, **_opts):
            docs.append(doc)
            return finish()

        report = ui.run(policy=replace(ACTIVE, mode=GauntletDailyMode.QUALIFIER_HOLD),
                        race_runner_hook=runner(race, state=state))
        self.assertEqual(report.status, "stop_hold_qualified", report.to_dict())
        self.assertEqual(docs, [None] * 5)
        self.assertEqual(len(ui.clicks), 5)
        self.assertEqual(state.planned_tracks, [])
        self.assertEqual([r["race_slot"] for r in state.summaries], list(range(1, 6)))


class BO5BindingTest(unittest.TestCase):
    def setUp(self):
        self.catalog = RaceStrategyCatalog.from_payload(td.TDRaceAdapterLoopTest()._sample_strategy())
        self.fsm = GauntletDailyStateMachine(ACTIVE, strategy_catalog=self.catalog)
        self.state = TDRaceHookState()
        self.ui = DailyReplay([])
        self.calls = []

        def race(_ctx, doc, **opts):
            self.calls.append((doc, opts["smart_drive_fallback"]))
            return finish()

        self.hook = runner(race, catalog=self.catalog, state=self.state)

    def test_resume_from_first_pending_slot_never_uses_ticket_count(self):
        decision = self.fsm.decide(squad(["win", "loss"] + ["pending"] * 3,
                                          tracks=[None, None, PAIR, PAIR, None]))
        self.assertEqual(decision.metadata["race_slot"], 3)
        decision.metadata["strategies"].reverse()  # the explicit slot is authoritative
        self.assertTrue(self.hook(self.ui, decision))
        self.assertEqual(self.calls[-1][0]["track"], PAIR[1])
        self.assertEqual(self.state.current_race_slot, 2)
        self.assertEqual(self.fsm.memory.bo5_wins_observed, 1)
        advance = self.fsm.decide(observe_gauntlet_screen(result(3).rows))
        self.assertEqual(advance.metadata["race_slot"], 4)
        self.assertTrue(self.hook(self.ui, advance))
        self.assertEqual(self.calls[-1][0]["track"], PAIR[1])
        self.assertEqual(self.fsm.memory.bo5_wins_observed, 2)
        self.assertTrue(self.fsm.decide(observe_gauntlet_screen(result(3).rows)).terminal)
        self.assertEqual(self.fsm.memory.bo5_wins_observed, 2)

    def test_out_of_order_outcomes_do_not_start(self):
        decision = self.fsm.decide(squad(["pending", "loss"] + ["pending"] * 3))
        self.assertEqual(decision.action, Action.STOP_SAFETY_BLOCKED)
        self.assertFalse(decision.starts_race)

    def test_missing_city_mismatched_city_wrong_status_and_duplicate_slots(self):
        self.assertIsNotNone(self.catalog.get("别的城市", PAIR[1]))  # catalog default guesses by leaf
        for track in (None, ("别的城市", PAIR[1]), ("", PAIR[1])):
            decision = self.fsm.decide(squad(["pending"] * 5, tracks=[track] + [PAIR] * 4))
            self.assertFalse(decision.metadata["strategies"][0]["strategy_found"])
            self.assertTrue(self.hook(self.ui, decision))
            self.assertEqual(self.calls[-1], (None, True))
        start = self.fsm.decide(squad(["pending"] * 5))
        plan = start.metadata["strategies"]
        for override in ({"strategies": plan[:3]}, {"strategies": plan[:4] + [plan[0]]},
                         {"strategies": [dict(plan[0], track="别的城市/桥间争霸")] + plan[1:]},
                         {"strategies": [dict(plan[0], strategy_found=False)] + plan[1:]},
                         {"race_slot": 2}, {"race_slot": True}, {"race_slot": None},
                         {"attack_advice": {"unplayed_slots": [2, 3, 4, 5], "unknown_slots": []}}):
            decision = replace(start, metadata={**start.metadata, **override})
            self.assertTrue(self.hook(self.ui, decision))
            self.assertEqual(self.calls[-1], (None, True))
        restricted = GauntletDailyStateMachine(replace(ACTIVE, allow_strategy_statuses=("scouted",)),
                                              strategy_catalog=self.catalog)
        self.assertTrue(self.hook(self.ui, restricted.decide(squad(["pending"] * 5))))
        self.assertEqual(self.calls[-1], (None, True))

    def test_new_series_and_unknown_or_changed_continuation_cannot_reuse_routes(self):
        start = self.fsm.decide(squad(["pending"] * 5))
        advance = self.fsm.decide(observe_gauntlet_screen(result(1).rows))
        self.assertTrue(self.hook(self.ui, advance))  # no local record for the previous run
        self.assertEqual(self.calls[-1], (None, True))
        for change in ({"result_slot": 3}, {"race_slot": 3}, {"strategies": []},
                       {"strategies": [dict(s, track="另一区/别的图") for s in start.metadata["strategies"]]}):
            self.assertTrue(self.hook(self.ui, start))
            self.assertIsNotNone(self.calls[-1][0])
            self.assertTrue(self.hook(self.ui, replace(advance, metadata={**advance.metadata, **change})))
            self.assertEqual(self.calls[-1], (None, True))
            self.assertEqual(self.state.planned_tracks, [])
        for title in ("资格赛", "挑战"):
            self.assertTrue(self.hook(self.ui, start))
            decision = self.fsm.decide(observe_gauntlet_screen(ready(title).rows))
            self.assertTrue(self.hook(self.ui, decision))
            self.assertEqual(self.calls[-1], (None, True))
            self.assertEqual(self.state.planned_tracks, [])
            self.assertEqual(self.fsm.memory.last_planned_tracks, [])


class BO5InterruptTest(unittest.TestCase):
    def test_bare_hud_absence_timeout_rewards_and_ads_are_not_a_finish(self):
        for changes in (dict(status="max_duration"), dict(status="interrupt"), dict(status="stopped"),
                        dict(status="start_timeout"), dict(race_started=False), dict(last_screen="unknown"),
                        dict(stop_reason="hud_absent_after_race", last_screen="unknown"),
                        dict(stop_reason="screen:ad_opportunity"), dict(stop_reason="screen:reward"),
                        dict(stop_reason="screen:rank_change"), dict(stop_reason="screen:hall_reward")):
            ui = DailyReplay([ready(), ready(), result(1)])
            state = TDRaceHookState()
            report = ui.run(policy=ACTIVE, race_runner_hook=runner(lambda *a, **kw: finish(**changes), state=state))
            self.assertEqual(report.status, "stopped" if changes.get("status") == "stopped" else "stop_hook_failed")
            self.assertEqual((ui.captures, len(ui.clicks)), (2, 1))
            self.assertFalse(state.summaries[-1]["verified"])
            self.assertIsNone(state.current_race_slot)

    def test_abandoned_or_ambiguous_series_results_never_authorise_continue(self):
        for texts in ([word("挑战失利"), word("未完成", confidence=.48)], [word("挑战失败"), word("DNF")],
                      [word("挑战获胜"), word("挑战失利")], [word("资格赛结果"), word("00:00.000")],
                      [word("挑战获胜", confidence=.72)], [word("比赛#5 获胜"), word("中途退出")]):
            scene = Scene([*texts, word("继续", BUTTON)], paint=paint_continue)
            for prefix in ([], [result(4), result(4)]):
                with self.subTest(texts=texts, mid_series=bool(prefix)):
                    ui = DailyReplay([*prefix, scene])
                    state = TDRaceHookState()
                    report = ui.run(policy=ACTIVE, race_runner_hook=runner(lambda *_a, **_kw: finish(), state=state))
                    self.assertEqual(report.status, "stop_safety_blocked", report.to_dict())
                    self.assertIn(report.stop_reason, ("bo5_result_incomplete", "bo5_result_conflicting_titles",
                                                       "bo5_result_weak_title"))
                    self.assertEqual((ui.captures, len(ui.clicks)), (len(prefix) + 1, int(bool(prefix))))
                    self.assertIsNone(state.current_race_slot)

    def test_result_cannot_change_after_driver_exits_or_during_hud_gap(self):
        for in_driver in (False, True):
            def run(ctx, doc, *, capture_fn, on_hud_gap, **opts):
                on_hud_gap(capture_fn(ctx))
                if in_driver:
                    capture_fn(ctx)
                return finish()

            ui = DailyReplay([result(1), result(1), result(2), result(2, "失败"), result(2)])
            state = TDRaceHookState()
            with TemporaryDirectory() as folder:
                report = ui.run(policy=ACTIVE, race_runner_hook=runner(run, state=state), evidence_dir=folder)
                self.assertEqual(report.stop_reason, "bo5_result_changed")
                self.assertEqual((ui.captures, len(ui.clicks)), (4, 1))
                self.assertNotIn("receipt", report.history[0])
                self.assertFalse(state.summaries[-1]["verified"])
                assert_saved(self, folder, ui, report.guard)

    def test_wrong_return_rolls_back_even_if_driver_reported_a_clean_finish(self):
        state = TDRaceHookState()
        ui = DailyReplay([result(2), result(2), result(4)])
        report = ui.run(policy=ACTIVE, race_runner_hook=runner(lambda *_a, **_kw: finish(), state=state))
        self.assertEqual(report.status, "stop_hook_failed")
        self.assertEqual(report.stop_reason, "bo5_finish_receipt_unverified")
        self.assertEqual(state.summaries[-1]["driver_status"], "finished_race")
        self.assertFalse(state.summaries[-1]["verified"])
        self.assertIsNone(state.current_race_slot)
        self.assertFalse(state.planned_tracks)
        self.assertEqual(ui.captures, 3)

    def test_first_mismatched_result_in_driver_is_terminal_even_if_next_frame_would_match(self):
        def race(ctx, doc, *, capture_fn, **opts):
            capture_fn(ctx)
            return finish()

        for wrong in (result(3), result(1, "已完成"), Scene()):
            ui = DailyReplay([result(1), result(1), wrong, result(2)])
            report = ui.run(policy=ACTIVE, race_runner_hook=runner(race))
            self.assertEqual(report.stop_reason, "bo5_finish_receipt_unverified")
            self.assertEqual((ui.captures, len(ui.clicks)), (3, 1))

    def test_missing_hud_frame_does_not_request_a_new_screenshot(self):
        def race(ctx, doc, *, on_hud_gap, **opts):
            on_hud_gap(None)
            return finish()

        ui = DailyReplay([ready(), ready(), result(1)])
        with TemporaryDirectory() as folder:
            report = ui.run(policy=ACTIVE, race_runner_hook=runner(race), evidence_dir=folder)
            self.assertEqual(report.stop_reason, "invalid_frame")
            self.assertEqual((ui.captures, len(ui.clicks)), (2, 1))
            self.assertNotIn("frame", report.guard)

    def test_hud_absence_needs_the_correct_result_on_the_actual_end_frame(self):
        def race(ctx, doc, *, capture_fn, on_hud_gap, **opts):
            frame = capture_fn(ctx)
            on_hud_gap(frame)
            return finish(stop_reason="hud_absent_after_race", last_screen="unknown")

        for end, ok in ((result(2), True), (result(3), False), (Scene(), False), (result(2, "已完成"), False)):
            ui = DailyReplay([result(1), result(1), end, result(2)])
            report = ui.run(policy=replace(ACTIVE, max_steps=1), race_runner_hook=runner(race))
            self.assertEqual("receipt" in report.history[0], ok)
            self.assertEqual(ui.captures, 4 if ok else 3)
            self.assertEqual(ui.events.count("ocr"), ui.captures)
            self.assertEqual(len(ui.clicks), 1)
            self.assertEqual(report.status, "max_steps" if ok else "stop_hook_failed")

    def test_hud_gap_is_sticky_even_when_driver_claims_success_and_saves_that_frame(self):
        def race(ctx, doc, *, capture_fn, on_hud_gap, **opts):
            outcome = on_hud_gap(capture_fn(ctx))
            reasons.append(outcome)
            return finish()

        for prompt, critical in (("你的账号已在其他设备登录", True), ("网络连接中断", True),
                                 ("连接超时", True), ("暂停", False), ("是否继续", False),
                                 ("立即领取", False), ("断线", True), ("连接错误", True),
                                 ("领取奖励，观看广告", False), ("支付蓝币", False), ("", False)):
            with self.subTest(prompt=prompt), TemporaryDirectory() as folder:
                reasons = []
                scene = Scene([word(prompt)]) if prompt else Scene(blue=32918)
                state = TDRaceHookState()
                ui = DailyReplay([result(1), result(1), scene, result(2)])
                report = ui.run(policy=ACTIVE, race_runner_hook=runner(race, state=state), evidence_dir=folder)
                self.assertEqual(report.status, "stop_handoff_critical" if critical else "stop_safety_blocked")
                self.assertEqual(reasons, [report.stop_reason])
                self.assertEqual(report.guard["stage"], "race_hud_gap")
                self.assertEqual((ui.captures, len(ui.clicks)), (3, 1))
                self.assertFalse(state.summaries[-1]["verified"])
                self.assertEqual(state.summaries[-1]["stop_reason"], report.stop_reason)
                assert_saved(self, folder, ui, report.guard)

    def test_purchase_or_pause_visual_vetoes_even_before_next_hud_read(self):
        def pause(frame):
            for y in (216, 317, 422, 528, 634):
                frame[y, (979, 1209)] = 255

        def purchase(frame):
            frame[:] = _synthetic_spend_modal_bgr()

        for paint, reason in ((pause, "race_pause_menu"), (purchase, "race_purchase_prompt")):
            with TemporaryDirectory() as folder:
                ui = DailyReplay([ready(), ready(), Scene(paint=paint)])
                hook = runner(lambda ctx, doc, **opts: opts["capture_fn"](ctx))
                report = ui.run(policy=ACTIVE, race_runner_hook=hook, evidence_dir=folder)
                self.assertEqual(report.stop_reason, reason)
                self.assertEqual((ui.captures, len(ui.clicks), ui.events[-1]), (3, 1, "capture"))
                assert_saved(self, folder, ui, report.guard)

    def test_real_driver_five_races_on_unknown_map_require_each_hud_gap_receipt(self):
        scenes = [ready(), ready()]
        for n in range(1, 6):
            end = (result(n, "获胜" if n % 2 else "失利") if n < 5 else
                   Scene([word("挑战获胜"), word("继续", BUTTON)], paint=paint_continue))
            # Two racing frames, five half-seconds without HUD, then independent
            # return and button recheck. A pure timeout is never a result.
            scenes += [Scene(paint=progress_18)] * 2 + [end] * 7
        ui = DailyReplay(scenes + [lobby()])
        ctrl = ui.tasker.controller = td.FakeController()
        state = TDRaceHookState()
        report = ui.run(policy=ACTIVE, race_runner_hook=runner(real_driver, state=state))
        self.assertEqual(report.status, "stop_no_tickets", report.to_dict())
        self.assertEqual(ui.captures, 48)
        self.assertEqual([e[0] for e in ctrl.events], ["click"] * 6)
        self.assertEqual([s["race_slot"] for s in state.summaries], [None, 2, 3, 4, 5])
        self.assertTrue(all(s["verified"] and s["stop_reason"] == "screen:result"
                            and s["strategy_track"] is None for s in state.summaries))
        self.assertEqual([s["receipt"] for s in report.history if s.get("starts_race")],
                         ["bo5_race_result"] * 4 + ["attack_result_summary"])

    def test_real_driver_releases_drift_on_stop_interruption_and_capture_failure(self):
        catalog = RaceStrategyCatalog.from_payload(td.TDRaceAdapterLoopTest()._sample_strategy())
        decision = GauntletDailyStateMachine(ACTIVE, strategy_catalog=catalog).decide(squad(["pending"] * 5))

        for label, status in (("STOP", "stopped"), ("CAPTURE_ERROR", "stop_hook_failed"),
                              ("异地登录", "stop_handoff_critical"), ("网络中断", "stop_handoff_critical"),
                              ("暂停", "stop_safety_blocked"), ("购买蓝币", "stop_safety_blocked")):
            with self.subTest(label=label), TemporaryDirectory() as folder:
                ui = DailyReplay([Scene(paint=progress_18), Scene(paint=progress_18), Scene([word(label)])])
                ctrl = ui.tasker.controller = td.FakeController()
                state = TDRaceHookState()
                at_gap = []

                def capture(ctx):
                    if ui.captures == 2 and label == "CAPTURE_ERROR":
                        raise OSError("simulated capture failure")
                    frame = ui.capture(ctx)
                    if ui.captures == 3 and label == "STOP":
                        ctx.tasker.stopping = True
                    return frame

                def ocr(ctx, frame, roi):
                    at_gap.append(ctrl.events[-1])
                    return ui.ocr(ctx, frame, roi)

                hook = runner(real_driver, state=state, catalog=catalog, capture_fn=capture, ocr_fn=ocr,
                              sleep=ui.sleep, evidence_dir=folder)
                self.assertFalse(hook(ui, decision))
                report = state.summaries[-1]
                self.assertEqual(report["status"], status, report)
                self.assertEqual([e[0] for e in ctrl.events], ["touch_down", "touch_up"])
                self.assertEqual(ctrl.events[-1], ("touch_up", 1))
                if label == "CAPTURE_ERROR":
                    self.assertNotIn("frame", report["guard"])
                    self.assertEqual(ui.captures, 2)
                    continue
                self.assertEqual(ui.captures, 3)
                if label == "STOP":
                    self.assertNotIn("guard", report)
                    self.assertFalse(at_gap)
                    continue
                self.assertEqual(at_gap, [("touch_up", 1)])
                assert_saved(self, folder, ui, report["guard"])
