"""Rotating series safety and shared lifecycle, with no device and no account data."""
from dataclasses import replace
import json
from unittest.mock import patch

import numpy as np
import cv2

from test_mp_runtime import (IsolatedMPTest, ROOT, _FakeContext, _FakeController,
                             _make_detail_frame, _make_list_frame)
from ma9_agent.gauntlet_guard import DailyGuard, Halt, Sample
from ma9_agent.models import League
from ma9_agent.mp_runtime import _interruption, check_mp_stop_condition
from ma9_agent.mp_loading import loading_grid_colour_only as _loading_grid_colour_only, passive_match_wait
from ma9_agent.mp_event_runtime import EventSession, Event, _merge_view
from ma9_agent.mp_event_rewards import first_league_reward, settlement_button, verify_receipt
from ma9_agent.mp_stats import save_guard_frame
from ma9_agent.mp_event_screen import locate_entry, read_event_lobby, LIMITS, SERIES, loading_paint
from ma9_agent.mp_event_selection import Listing, current_score, detail_car, survey_page
from ma9_agent.mp_workflows import BATCH_SIZE, run_batches
from ma9_agent.runtime_config import RuntimeConfig
from ma9_agent.track_recognizer import TrackRecognizer


def word(t, x, y, confidence=.99):
    return dict(text=t, box=[x-10, y-5, 20, 10], confidence=confidence)


def screen(frame, *items):
    frame[18:43, 648:673] = (240, 128, 20)
    return frame, [word("1,234+", 730, 25), word("22,345+", 910, 25), *[word(*i) for i in items]]


def intro(event, score=0, ranked=False):
    f = np.zeros((720, 1280, 3), np.uint8)
    f[630:675, 70:750] = 255
    f[625:675, 1000:1220] = (18, 250, 195)
    if not ranked:
        f[572:575, 81:91] = f[572:575, 95:105] = 255
    frame, rows = screen(f, ("试驾挑战" if event is Event.TRIAL else "无敌滑流", 150, 145),
                         (SERIES[event], 151, 187), ("结束倒计时", 120, 100), ("01天05小时", 245, 100),
                         ("排行榜", 170, 656), ("里程碑", 420, 656), ("奖励", 650, 656), ("开始", 1110, 650),
                         ("系列赛分数", 371, 604), ("1我的排名", 120, 604))
    if score is not None:
        rows.append(word(str(score), 342, 570))
    if ranked:
        rows += [word("1,240", 135, 570), word("1,030", 175, 301)]
    elif event is Event.TRIAL:
        rows += [word("从这个联赛", 160, 301), word("开始", 132, 325)]
    return frame, rows


def details():
    return screen(_make_detail_frame(), ("ZENVO", 207, 120), ("AURORA AGIL", 259, 145),
                  ("免费试驾", 213, 526), ("4,393", 985, 141), ("A", 1061, 138), ("4/4", 541, 666),
                  ("TOUCHDRIVE", 890, 626), ("开始", 1110, 650))


def selection(event):
    f = _make_list_frame(League.BRONZE)
    if event is Event.TRIAL:
        for x in range(784, 1006, 55):
            f[90:115, x-8:x+8] = 190
    f[130:135, 538:580] = 0
    frame, rows = screen(f, ("车辆选择", 161, 100), ("规定车辆", 548, 210),
                         ("4,393", 479, 245), ("ZENVO", 745, 326), ("AURORA AGIL", 768, 350),
                         ("4/4", 450, 395))
    if event is Event.WEEKEND:
        rows.append(word("周末对决", 141, 406))
    else:
        rows.insert(2, word("小白", 341, 405))
    return frame, rows


class EventRuntimeTests(IsolatedMPTest):
    def _survey(self, event, frame, words, read_number=None):
        series = EventSession(event, ROOT)
        intro_frame, intro_rows = intro(event)
        lobby = read_event_lobby(intro_rows, intro_frame, event)
        return survey_page(Sample(frame, words, 1234, 22345), lobby, series.catalog,
                           read_number or (lambda _: self.fail("unexpected numeric retry")), lambda: None)

    def test_unlock_and_star_up_are_excluded_even_when_ocr_misses_the_ribbon(self):
        f, words = selection(Event.WEEKEND)
        for label in ("解锁", "升 星", "升级", "需钥匙", "锁定", "未拥有", "已可解锁"):
            seen = self._survey(Event.WEEKEND, f, words+[word(label, 509, 208, .02)])
            self.assertEqual((seen[0][0]["reason"], seen[0][1]), ("locked_or_upgrade", None))
        for colour, blocked in (((18, 251, 195), True), ((5, 187, 243), True),
                                ((16, 127, 255), False), ((22, 160, 229), False)):
            f[198:220, 418:601] = colour
            info, card = self._survey(Event.WEEKEND, f, words)[0]
            self.assertEqual(info["reason"], "locked_or_upgrade" if blocked else None)
            self.assertEqual(card is None, blocked)

    def test_zero_and_conflicting_fuel_cannot_be_replaced_by_numeric_retry(self):
        f, words = selection(Event.TRIAL)
        for extra, reason in (([word("0/4", 453, 396, .04)], "fuel_unverified"),
                              ([words[-1], word("0/4", 452, 393)], "conflicting_fuel"),
                              ([words[-1], word("3/5", 454, 390)], "conflicting_fuel"),
                              ([words[-1], word("4,388", 501, 245)], "conflicting_score")):
            info, card = self._survey(Event.TRIAL, f, words[:-1]+extra)[0]
            self.assertEqual((info["reason"], card), (reason, None))
        weak = words[:-1]+[word("3/4", 453, 396, .3)]
        info, card = self._survey(Event.TRIAL, f, weak, lambda _: "4/4")[0]
        self.assertEqual((info["reason"], card), ("conflicting_fuel", None))
        _, card = self._survey(Event.TRIAL, f, words[:-1], lambda _: "4/4")[0]
        self.assertEqual(card.fuel, 4)
        detail, rows = details()
        with self.assertRaisesRegex(Halt, "event_fuel_conflict"):
            detail_car(Sample(detail, rows+[word("0/4", 542, 663, .15)], None, None), card, lambda _: "4/4")

    def test_overlap_veto_applies_in_both_directions_for_the_current_survey(self):
        f, words = selection(Event.WEEKEND)
        good = self._survey(Event.WEEKEND, f, words)
        for reason in ("locked_or_upgrade", "conflicting_fuel", "conflicting_score", "higher_league",
                       "no_fuel_indicator", "fuel_unverified"):
            bad = [({**good[0][0], "reason": reason}, None)]
            for sequence in ((good, bad), (bad, good), (good, bad, good)):
                pool, excluded = {}, set()
                for seen in sequence:
                    _merge_view(pool, excluded, seen)
                self.assertEqual(pool, {})
                self.assertEqual(excluded, {good[0][1].vehicle_id})

    def test_local_change_after_card_read_never_enters_detail(self):
        event = Event.TRIAL
        f, words = selection(event)
        sample = Sample(f, words, 1234, 22345)
        seen = self._survey(event, f, words)
        ctx = _FakeContext(_FakeController())
        series = EventSession(event, ROOT)
        for ys, xs, colour in ((slice(198, 220), slice(418, 601), (18, 251, 195)),
                               (slice(385, 410), slice(420, 486), (0, 0, 0)),
                               (slice(305, 340), slice(520, 600), (0, 0, 0))):
            change = f.copy()
            change[ys, xs] = colour
            series.guard = DailyGuard(ctx, lambda _: change, None, lambda _: None, None)
            with patch.object(series, "_page", return_value=(sample, seen)):
                with self.assertRaisesRegex(Halt, "event_view_changed"):
                    series._inspect(seen[0][1], sample)
            self.assertIs(series.guard.frame, change)
            self.assertEqual(ctx.tasker.controller.actions, [])

    def test_settlement_disabled_repeated_or_fading_button_is_not_an_action(self):
        ctx = _FakeContext(_FakeController())
        series = EventSession(Event.WEEKEND, ROOT)
        f = np.zeros((720, 1280, 3), np.uint8)
        point = 1052, 651
        rows = [word("比赛奖励", 200, 55), word("继续", *point)]
        self.assertIsNone(settlement_button(f, rows, point))
        f[620:680, 942:1172] = (16, 225, 186)
        row = {}
        fresh = f.copy()
        fresh_rows = rows
        series.guard = DailyGuard(ctx, lambda _: fresh.copy(), lambda *_: fresh_rows, lambda _: None, None)
        self.assertTrue(series.ready_to_continue(row, f, rows, point))
        self.assertFalse(series.ready_to_continue(row, f, rows, point))
        self.assertIsNone(settlement_button(f, rows+[word("观看广告", 1072, 550)], point))
        with self.assertRaises(Halt):
            settlement_button(f, rows+[word("购买", 701, 430, .3)], point)
        skip = [rows[0], word("错失机会", *point), word("观看广告", 1072, 550)]
        f[620:680, 942:1172] = 254
        fresh_rows = skip
        self.assertFalse(series.ready_to_continue(row, f, skip, point))
        fresh[:] = f
        self.assertTrue(series.ready_to_continue(row, f, skip, point))
        self.assertFalse(series.ready_to_continue(row, f, skip, point))
        self.assertEqual(ctx.tasker.controller.actions, [])

    def test_guard_reason_creates_real_png_on_windows(self):
        f, _ = details()
        base = self.outputs["stats_path"].parent
        path = base / save_guard_frame(base, 1, "popup:forbidden_purchase", f)
        self.assertNotIn(":", path.name)
        self.assertTrue(path.is_file() and path.stat().st_size > 0)
        np.testing.assert_array_equal(cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), 1), f)

    def test_first_promotion_requires_one_free_card_and_an_exact_receipt(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        f[626:681, 1034:1232] = (0, 201, 255)
        rows = [word(*r) for r in (("小白", 110, 80), ("晋级奖励", 310, 48), ("小白联赛", 310, 90),
                ("在系列赛中晋级新联赛的奖励", 381, 155), ("蓝币", 695, 270), ("15", 640, 440), ("领取", 1120, 652))]
        get = lambda w: Sample(f, w, None, None)
        self.assertEqual(first_league_reward(get(rows)), (1120, 652))
        for t in ("消耗", "购买", "点券", "蓝币", "确认", "解锁", "补票", "￥1"):
            self.assertIsNone(first_league_reward(get(rows+[word(t, 1100, 614, .1)])))
        with self.assertRaises(Halt):
            verify_receipt(get(rows))
        verify_receipt(get([word(*r) for r in (("你获得了这些奖励", 640, 85), ("蓝币", 710, 240),
                                               ("15", 640, 480), ("继续", 1150, 660))]))
        f[:] = 0
        self.assertIsNone(first_league_reward(get(rows)))

    def test_ranked_intro_needs_distinct_positions_rating_and_points(self):
        f, rows = intro(Event.TRIAL, 40, True)
        for rating, league in (("1,004", "小白"), ("1,051", "菜鸟"), ("1,150", "职业"),
                               ("1,450", "精英"), ("1,756", "大师")):
            lobby = read_event_lobby(rows[:-1]+[word(rating, 175, 301)], f, Event.TRIAL)
            self.assertEqual((lobby.rank_position, lobby.milestone_score, lobby.league), (1240, 40, league))
        self.assertIsNone(read_event_lobby(rows[:-1], f, Event.TRIAL))
        self.assertIsNone(read_event_lobby(rows+[word("1,120", 170, 300)], f, Event.TRIAL))

    def test_slipstream_tutorial_never_checks_box_or_retries(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        f[78:133, 12:82] = f[211:291, 964:1019] = (112, 32, 224)
        f[609:681, 1067:1244] = (10, 245, 180)
        words = [word(*x) for x in (("不甘落后?", 222, 250), ("滑流，阻止", 835, 450),
                                    ("不再提示", 182, 640), ("开始", 1157, 647))]
        for risk in (None, "购买", "补票", "门票", "异地登录", "取消", "stop"):
            series = EventSession(Event.TRIAL, ROOT)
            ctx = _FakeContext(_FakeController())
            def read(*_):
                if risk == "stop":
                    ctx.tasker.stopping = True
                return words+[word(risk, 1110, 650)] if risk else words
            series.guard = DailyGuard(ctx, lambda _: f, read, lambda _: None, None)
            row = dict(start_sent=True)
            if not risk:
                series.continue_slipstream(row, f)
            with self.assertRaises(Halt):
                series.continue_slipstream(row, f)
            self.assertEqual(ctx.tasker.controller.actions, [] if risk else [("click", 1157, 647)])

    def test_loading_paint_cannot_be_a_close_glyph(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        f[184:233, 860:912] = (40, 40, 237)
        words = [word("VS", 663, 349), word("1圈", 155, 147), word("4,393", 1124, 250)]
        def matches(rows, score):
            return loading_paint(f, rows, (887, 207), score, (123, 135, 224, 161))
        self.assertTrue(matches(words, 4393))
        self.assertFalse(matches(words, 4009))
        self.assertFalse(matches(words[1:], 4393))
        f[205:209, 885:889] = 250
        self.assertFalse(matches(words, 4393))

    def test_loading_wait_requires_all_grid_anchors_and_no_spend_words(self):
        src = ROOT / "captures/多人游戏_赛道加载_神山垭口_坠落.png"
        f = cv2.imdecode(np.frombuffer(src.read_bytes(), np.uint8), 1)
        f[536:559, 738:798] = (235, 111, 35)
        f[184:233, 860:912] = (45, 53, 213)
        rows = [dict(text="3,997", confidence=.99, box=[x, 488, 64, 24]) for x in (74, 380, 684)]
        rows += [word("VS", 663, 349), word("1圈", 155, 147), word("4,393", 1124, 250),
                 word("正在载入比赛……", 1067, 665)]
        d = replace(_interruption(f, rows), reason="forbidden_purchase_close_x", target=(887, 207))
        self.assertFalse(_loading_grid_colour_only(f, rows, d))
        def allowed(words):
            return _loading_grid_colour_only(f, words, d, event_car_score=4393)
        self.assertTrue(allowed(rows))
        for i in range(len(rows)):
            self.assertFalse(allowed(rows[:i] + rows[i+1:]))
        for cue in ("购买", "充值", "确认", "点券", "取消", "蓝币", "¥6", "PAY"):
            self.assertFalse(allowed(rows+[word(cue, 683, 510, .02)]))

    def test_match_cancel_needs_search_evidence_and_no_other_overlay(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        rows = [word("正在搜索玩家", 650, 600), word("取消", 650, 650)]
        det = _interruption(f, rows)
        def wait(words):
            return passive_match_wait(f, words, det, None, {})
        self.assertEqual(wait(rows), "searching_players")
        self.assertIsNone(wait(rows[1:]))
        for cue in ("购买", "广告", "确认", "点券", "登录", "连接错误"):
            self.assertIsNone(wait(rows + [word(cue, 650, 520, .05)]))

    def test_wrapped_track_wait_is_specific_to_verified_event_grid(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        f[36:68, 123:240] = 255
        f[72:153, 123:235] = 255
        f[155:182, 123:190] = (84, 0, 255)
        f[202:242, 841:881] = (45, 53, 213)
        f[536:559, 738:798] = (235, 111, 35)
        rows = [word("1圈", 155, 169), word("VS", 663, 349),
                word("4,009", 1141, 252, .83), word("正在载入比赛……", 1098, 671, .87)]
        rows.extend(dict(text="3,366", confidence=.99, box=[x, 488, 64, 24])
                    for x in (74, 380, 682))
        det = replace(_interruption(f, rows), reason="forbidden_purchase_close_x", target=(861, 222))

        def allows(words=rows, score=4009, popup=det):
            return _loading_grid_colour_only(f, words, popup, event_car_score=score)

        self.assertTrue(allows())
        for i in range(len(rows)):
            self.assertFalse(allows(rows[:i] + rows[i+1:]))
        for cue in ("广告", "支付", "点券", "确认", "连接失败", "其他设备登录", "服务器错误", "重试", "¥6"):
            self.assertFalse(allows(rows + [word(cue, 650, 510, .01)]))
        self.assertFalse(allows(rows + [word("购", 640, 500, .01), word("买", 660, 500, .01)]))
        self.assertFalse(allows(rows + [word("50", 850, 550, .01)]))
        self.assertFalse(allows([word("1圈", 155, 147)] + rows[1:]))
        self.assertFalse(allows(rows[:-1] + [rows[-2]]))
        self.assertFalse(allows(rows + [word("4,008", 1120, 250)]))
        self.assertFalse(allows(score=None))
        self.assertFalse(allows(score=4008))
        self.assertFalse(allows(popup=replace(det, reason="forbidden_purchase_no_safe_dismiss")))
        for key in ("visual_hit", "has_currency_symbol", "right_looks_like_price", "matched_keywords"):
            verdict = replace(det.currency_verdict, evidence={**det.currency_verdict.evidence, key: True})
            self.assertFalse(allows(popup=replace(det, currency_verdict=verdict)))
        f[222, 861] = 255
        self.assertFalse(allows())
        f[222, 861] = (45, 53, 213)
        f[155:182, 123:190] = 0
        self.assertFalse(allows())

    def test_weekend_reentry_requires_verified_head_before_selection(self):
        ctx = _FakeContext(_FakeController())
        series = EventSession(Event.WEEKEND, ROOT)
        f, rows = screen(_make_list_frame(League.BRONZE), ("车辆选择", 161, 100))
        middle = Sample(f, rows, 1234, 22345)
        head = Sample(f.copy(), rows+[word("周末对决", 145, 400)], 1234, 22345)
        head.frame[205:420, 305:690] = 201
        with patch.object(series, "_list_sample", side_effect=[middle, head]), patch.object(series, "_slide") as move:
            row = {}
            self.assertIs(series._head(row), head)
            move.assert_called_once_with(middle, -1, rewind=True)
            self.assertEqual(row["event_rewind"], 1)
        with patch.object(series, "_list_sample", return_value=middle), patch.object(series, "_slide") as move:
            with self.assertRaisesRegex(Halt, "event_head_unverified"):
                series._head({})
            self.assertEqual(move.call_count, 1)
        series.guard = DailyGuard(ctx, lambda _: f, lambda *_: rows, lambda _: None, None)
        ctx.tasker.stopping = True
        with self.assertRaisesRegex(Halt, "tasker_stopping"):
            series._head({})
        self.assertEqual(ctx.tasker.controller.actions, [])

    def test_four_cards_with_misaligned_badge(self):
        rows = [word(*r) for r in [("多人", 700, 658), ("经典系列赛", 210, 420), ("对决", 1065, 413),
            ("试驾挑战", 497, 416), ("大师系列赛", 497, 450), ("04天05小时", 497, 90),
            ("无敌滑流", 780, 416), ("周末对决", 786, 226), ("周末系列赛", 782, 450), ("01天05小时", 783, 90)]]
        self.assertEqual(locate_entry(rows, Event.WEEKEND).point, (780, 416))
        ranked = rows + [word("19332", 497, 381), word("9387", 781, 379)]
        self.assertEqual(locate_entry(ranked, Event.TRIAL).point, (497, 416))
        self.assertEqual(locate_entry(ranked, Event.WEEKEND).point, (780, 416))
        self.assertEqual(locate_entry(rows[:6], Event.TRIAL).point, (497, 416))
        for bad in (rows[:6], rows[:-1], rows + [word("未开放", 788, 170)], rows + [rows[7]],
                    [*rows[:7], word("周末对决", 497, 223), *rows[8:]]):
            self.assertIsNone(locate_entry(bad, Event.WEEKEND))

    def test_first_run_and_three_distinct_limits(self):
        for event, limit in [(Event.TRIAL, 6000), (Event.WEEKEND, 3000)]:
            f, rows = intro(event, None)
            self.assertEqual(LIMITS[event], limit)
            self.assertIsNone(read_event_lobby(rows, f, event).milestone_score)
            f[559:588, 315:333] = 255
            f[562:584, 320:329] = 0
            lobby = read_event_lobby(rows, f, event)
            self.assertEqual((lobby.milestone_score, lobby.rank_position, lobby.unranked), (0, None, True))
            self.assertIsNone(read_event_lobby(rows+[word("513", 343, 571)], f, event))
            self.assertIsNone(read_event_lobby(rows, f, Event.WEEKEND if event is Event.TRIAL else Event.TRIAL))
        for points, league, end, legend in [(33999, League.DIAMOND, False, False),
                                            (34000, League.DIAMOND, True, True),
                                            (10, League.LEGEND, False, True)]:
            for rule, expect in (("series_full", end), ("series_full_or_legend", legend)):
                self.assertEqual(check_mp_stop_condition(stop_rule=rule, league=league,
                                                         milestone_score=points)[0], expect)

    def test_positive_start_only(self):
        f, rows = details()
        car = Listing("agil", "Zenvo Aurora Agil", "A", 4393, 4393, 4, 4, (100, 195, 454, 227), True)
        def verify(words, candidate=car):
            return detail_car(Sample(f, words, None, None), candidate, lambda _: None)
        self.assertEqual(verify(rows).fuel, 4)
        for label in ("解锁车辆", "升星", "购买", "职业", "补充燃油", "花费", "开始 25"):
            with self.subTest(label=label):
                try:
                    self.assertIsNone(verify(rows[:-1]+[word(label, 1111, 650)]))
                except Halt:
                    pass
        self.assertIsNone(verify(rows[:-1]))
        self.assertIsNone(verify(rows, replace(car, title="Zenvo Aurora Tur")))
        self.assertIsNone(current_score("521"))
        self.assertEqual(current_score("4,005/4,073"), 4005)

    def replay(self, event, *, initial=0, final=60, cap=True, interrupt=None, live=True, scores=None):
        state = {"page": "intro", "reads": 0}
        boards = {"intro": intro(event, initial, initial > 0), "detail": details(),
                  "result": intro(event, final, True)}
        boards["list"] = selection(event)
        def tap(_, x, y):
            current = state["page"]
            self.assertEqual((x, y), (554, 320) if current == "list" else (1110, 650))
            state["page"] = {"intro":"list", "result":"list", "list":"detail", "detail":"sent"}[current]
        ctx = _FakeContext(_FakeController(tap))
        def ocr(_, frame, roi):
            page = state["page"]
            if page == "detail" and roi[2] == 1280:
                state["reads"] += 1
                if state["reads"] == 3 and interrupt:
                    if interrupt == "stop":
                        ctx.tasker.stopping = True
                    else:
                        return boards[page][1]+[word(interrupt, 1110, 650)]
            return boards[page][1]
        def run(*args):
            self.assertEqual(state["page"], "sent")
            if scores is not None:
                boards["result"] = intro(event, next(scores), True)
            state["page"] = "result"
            return dict(race_started=True, accepted_progress=100, status="finished_race", stop_reason="screen:result")
        series = EventSession(event, ROOT, stop_at_limit=cap, number_fn=lambda *_: None)
        cat = RuntimeConfig.load(ROOT).load_race_strategies("all_261")
        rec = TrackRecognizer(cat).recognize_from_lines(["沙漠高速", "长路漫漫"])
        with patch("ma9_agent.mp_runtime.recognize_mp_track_before_race", return_value=rec), \
                patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            out = run_batches(ctx, ROOT, cat, **self.outputs, series=series, allow_start_race=live,
                repeat=scores is not None, max_rounds=BATCH_SIZE if scores is not None else 1,
                capture_fn=lambda _: boards[state["page"]][0], ocr_fn=ocr, race_runner_fn=run,
                emit_gui_log=False, sleep=lambda _: None)
        self.assertNotEqual(out["status"], "runtime_error", out["rounds"][-1])
        return out, ctx.tasker.controller.actions

    def test_first_unranked_race_through_batch_boundary_and_milestone(self):
        goal = LIMITS[Event.TRIAL]
        scores = iter([100 * i for i in range(1, BATCH_SIZE+1)] + [goal + 15])
        out, actions = self.replay(Event.TRIAL, scores=scores)
        self.assertEqual((out["status"], out["workflow_completed"], out["completed_rounds"]),
                         ("stopped_target_reached", BATCH_SIZE + 1, 1))
        self.assertEqual(len(actions), 3 * (BATCH_SIZE + 1))
        row = out["rounds"][-1]
        self.assertFalse(row["lobby"]["unranked"])
        self.assertEqual(row["post_lobby"]["milestone_score"], goal + 15)
        status = json.loads(self.outputs["stats_path"].with_name("mp_status.json").read_bytes())
        self.assertEqual((status["event_name"], status["series_limit"], status["workflow_completed"],
                          status["phase"], status["milestone_score_latest"]),
                         ("试驾挑战", goal, 21, "stopped_target_reached", goal + 15))

    def test_weekend_continuous_ignores_cap_but_never_score_regression(self):
        goal = LIMITS[Event.WEEKEND]
        out, actions = self.replay(Event.WEEKEND, scores=iter([goal, goal+100, 0]), cap=False)
        self.assertEqual(out["status"], "event_score_regressed")
        self.assertEqual((len(actions), out["workflow_completed"]), (9, 2))

    def test_stops_before_input_and_after_confirmed_return(self):
        for event in Event:
            out, taps = self.replay(event, initial=LIMITS[event])
            self.assertEqual((out["status"], taps), ("stopped_target_reached", []))
            out, taps = self.replay(event, final=LIMITS[event])
            self.assertEqual((out["status"], out["completed_rounds"], len(taps)), ("stopped_target_reached", 1, 3))
            out, taps = self.replay(event, initial=LIMITS[event], final=LIMITS[event], cap=False)
            self.assertEqual((out["status"], out["completed_rounds"]), ("completed", 1))

    def test_interrupt_before_start_and_dry_run(self):
        for interrupt in ("stop", "解锁车辆", "门票", "购买", "升星"):
            out, taps = self.replay(Event.TRIAL, interrupt=interrupt)
            self.assertEqual(len(taps), 2, out["rounds"][-1])
            self.assertFalse(out["starts_race"])
            if interrupt == "stop":
                self.assertEqual(out["status"], "stopped")
        out, taps = self.replay(Event.TRIAL, live=False)
        self.assertEqual((out["status"], len(taps)), ("dry_run_ready", 2))
