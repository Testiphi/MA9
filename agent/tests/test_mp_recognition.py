"""Scene-level invariants. These tests use no controller, private captures or online resources."""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from test_mp_event_runtime import ROOT, intro, selection, word
from test_mp_runtime import _FakeContext, _FakeController
from ma9_agent.gauntlet_guard import DailyGuard, Halt, Sample
from ma9_agent.mp_detail_match import TITLE_PANEL, event_title_proof
from ma9_agent.mp_event_runtime import EventSession, Event
from ma9_agent.mp_event_rewards import promotion_card, receipt_ready, reward_layout, settlement_button
from ma9_agent.mp_event_screen import locate_entry, read_event_lobby
from ma9_agent.mp_event_selection import Listing, ListObservation, survey_page
from ma9_agent.mp_interruptions import (
    MatchProbe, Probe, Response, _explicit_control, recognize_interruption,
)
from ma9_agent.mp_observation import FrameReader, FULL
from ma9_agent.popup_model import CommonPopupKind
from ma9_agent.screen_evidence import Evidence
from ma9_agent.screen_risk import risk_words
from ma9_agent.selection_runtime import ocr_roi


class EvidenceTests(unittest.TestCase):
    def test_normalized_positive_evidence_and_unlocated_veto(self):
        data = [word("４，００９", 1150, 241), word("购", 100, 200, .02),
                dict(text=" 买"), dict(text="4,004", box=[-1, 211, 12, 50], confidence=.99),
                word("开始", 1110, 650, float("nan")), word("开始", 1110, 650, True)]
        obs = Evidence.read(data)
        self.assertEqual(risk_words(data), ("购买",))
        self.assertEqual([w.text for w in obs.region((0, 0, 1280, 720))], ["4,009"])
        self.assertIsNone(Evidence.read([word("2", 20, 20), word("3", 20, 20, .01)]).value(
            (0, 0, 50, 50), int))

    def test_same_array_in_two_captures_is_two_ocr_generations(self):
        ctx = Mock()
        ctx.run_recognition.return_value = SimpleNamespace(all_results=[])
        capture = Mock(return_value=object())
        reader = FrameReader(capture, ocr_roi, Mock())
        for _ in range(2):
            frame = reader.capture(ctx)
            reader.read(ctx, frame, FULL)
            reader.read(ctx, frame, list(FULL))
            reader.read(ctx, frame, (686, 12, 106, 36))
            self.assertIs(reader.clean_frame(ctx), frame)
        self.assertEqual(capture.call_count, 2)
        self.assertEqual(ctx.run_recognition.call_count, 4)
        reader.reset()
        reader.clean_frame(ctx)
        self.assertEqual(capture.call_count, 3)

    def test_stop_during_capture_or_on_cached_path(self):
        frame = object()
        checks = Mock(side_effect=[None, Halt("tasker_stopping")])
        capture = Mock(return_value=frame)
        reader = FrameReader(capture, ocr_roi, checks)
        with self.assertRaises(Halt):
            reader.capture(None)
        self.assertIsNone(reader.frame)
        checks.side_effect = None
        ctx = Mock()
        ctx.run_recognition.return_value = None
        reader.read(ctx, reader.capture(ctx), FULL)
        checks.side_effect = Halt("tasker_stopping")
        with self.assertRaises(Halt):
            reader.read(ctx, frame, FULL)
        with self.assertRaises(Halt):
            reader.clean_frame(ctx)
        self.assertEqual(ctx.run_recognition.call_count, 1)
        self.assertEqual(capture.call_count, 2)

    def test_layout_is_inferred_from_anchors_not_card_order(self):
        for x, dy in ((610, -24), (505, 21), (775, 3)):
            rows = [word(*a) for a in [
                ("多人游戏", 641, 663), ("经典系列赛", 190, 410+dy), ("擂台", 1090, 411+dy),
                ("活动标题", x, 413+dy), ("周末系列赛", x-4, 447+dy),
                ("周末对决", x+3, 228), ("05小时26分", x, 102)]]
            entry = locate_entry(rows, Event.WEEKEND)
            self.assertEqual(entry.point, (x, 413+dy))
            for bad in (rows[:-1], rows[:5]+[word("周末对决", x+98, 228), rows[-1]],
                        rows+[word("大师系列赛", x+15, 447+dy, .1)],
                        rows+[word("试驾挑战", x, 412+dy)],
                        rows+[word("已结束", x, 229, .01)]):
                self.assertIsNone(locate_entry(bad, Event.WEEKEND))

    def test_zero_is_visual_only_with_unranked_proof_and_no_other_number(self):
        f, rows = intro(Event.TRIAL, None)
        f[559:588, 315:333] = 255
        f[562:584, 320:329] = 0
        good = read_event_lobby(rows+[word("O", 322, 571, .4)], f, Event.TRIAL)
        self.assertEqual(good.milestone_score, 0)
        for num in ("6", "8O", "1,003"):
            bad = read_event_lobby(rows+[word(num, 322, 571, .2)], f, Event.TRIAL)
            self.assertIsNone(bad.milestone_score)
        f[572:575, 81:105] = 0
        self.assertIsNone(read_event_lobby(rows, f, Event.TRIAL))

    def test_unverified_spend_and_unknown_close_layout_cannot_yield_input(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        for cue in ("广告", "点券", "补票", "支付", "¥6"):
            rows = [dict(text=cue, confidence=.03)]
            self.assertIs(recognize_interruption(f, rows, stage="matching").response, Response.STOP)
            passive = recognize_interruption(f, rows, stage="race")
            self.assertIs(passive.response, Response.OBSERVE)
            self.assertIsNone(passive.popup)
        for cue in ("断线", "服务器错误", "异地登录"):
            for stage in ("matching", "race"):
                verdict = recognize_interruption(f, [dict(text=cue, confidence=.03)], stage=stage)
                self.assertIs(verdict.response, Response.STOP)
        self.assertIs(recognize_interruption(f, [], stage="matching", probe=Probe.ERROR_LAYOUT).response,
                      Response.STOP)
        probe = MatchProbe()
        self.assertIs(probe.inspect(f, 0, tutorial=False), Probe.NONE)
        self.assertIs(probe.inspect(f.copy(), 1, tutorial=False), Probe.STABLE_MODAL)
        self.assertIs(probe.inspect(f.copy(), 2, tutorial=False), Probe.NONE)
        probe.reset()
        self.assertIs(probe.inspect(f.copy(), 5, tutorial=False), Probe.NONE)

    def test_no_control_from_missing_confidence_or_duplicate_target(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        retry = word("重试", 610, 480)
        rows = [word("连接错误", 540, 310)]
        def find(items):
            return _explicit_control(f, rows+items, CommonPopupKind.CONNECTION_ERROR)
        self.assertEqual(find([retry]), (610, 480))
        for items in ([retry, retry], [dict(text="重试", box=retry["box"])], [dict(retry, confidence=.2)],
                      [retry, dict(text="广告", confidence=.01)]):
            self.assertIsNone(find(items))


class EventObservationTests(unittest.TestCase):
    def setUp(self):
        self.ctx = _FakeContext(_FakeController())

    def guard(self, sequence):
        stream = iter(sequence)
        def capture(_):
            self.last = next(stream)
            return self.last[0].copy()
        return DailyGuard(self.ctx, capture, lambda *_: list(self.last[1]), lambda _: None, None)

    def test_each_trial_column_requires_its_own_trustworthy_badge(self):
        event = Event.TRIAL
        f, rows = selection(event)
        clean = [w for w in rows if w["text"] != "小白"]
        base = EventSession(event, ROOT)
        frame, words = intro(event, 500, True)
        lobby = read_event_lobby(words, frame, event)
        def review(extra, local=()):
            return survey_page(Sample(f, clean+extra, 1234, 22345), lobby, base.catalog,
                               lambda _: None, lambda: None, reread=lambda r: local)[0][0]["reason"]
        lower, higher = word("小白", 341, 405), word("职业", 341, 405)
        self.assertEqual(review([]), "league_unverified")
        self.assertEqual(review([word("小白", 120, 405)]), "league_unverified")
        self.assertEqual(review([higher]), "higher_league")
        self.assertEqual(review([lower, dict(higher, confidence=.01)]), "league_unverified")
        self.assertEqual(review([dict(higher, confidence=.01)], [lower]), "league_unverified")
        self.assertIsNone(review([], [lower]))

    def test_exact_independent_model_labels_and_unique_catalog_required(self):
        car = Listing("id", "Example Roadster 42", "B", 4890, 4723, 4, 4, (0, 0, 0, 0), False)
        catalog = {"id": dict(id="id", title=car.title)}
        rows = [word("EXAMPLE", 257, 120), word("R0ADSTER 42", 290, 148), word("ROADSTER 42", 102, 181)]
        local = [rows[0], word("ROADSTER 42", 290, 148), rows[2]]
        read = Mock(return_value=local)
        self.assertEqual(event_title_proof(rows, car, catalog, read), "title_and_card")
        read.assert_called_once_with(TITLE_PANEL)
        for bad in (rows[:2], rows+[word("SPORT", 380, 148)], [*rows[:2], word("ROADSTER 43", 105, 181)],
                    [rows[0], word("ROADSTER 43", 290, 148), rows[2]]):
            self.assertIsNone(event_title_proof(bad, car, catalog, read))
        for text in ("ROADSTER 43", "R0ADSTER 42", "ROADSTER"):
            read.return_value = [rows[0], word(text, 290, 148), rows[2]]
            self.assertIsNone(event_title_proof(rows, car, catalog, read))
        read.return_value = local
        catalog["other"] = dict(id="other", title="Other Roadster 42 LE")
        self.assertIsNone(event_title_proof(rows, car, catalog, read))

    def test_artwork_never_authorizes_input_or_removes_a_risk(self):
        f, rows = selection(Event.WEEKEND)
        f[:46, :300] = 255
        f[432:659, 410:864] = f[195:422, 410:864]
        rows += [word("选择参与此赛事的车辆。", 220, 130)]
        glyph = word("￥", 739, 226, .3)
        pending = rows+[glyph]
        series = EventSession(Event.WEEKEND, ROOT)
        self.assertIsNotNone(ListObservation.unresolved(Sample(f, pending, 1234, 22345), Event.WEEKEND))
        series.guard = self.guard([(f, pending), (f, rows), (f, rows)])
        result = series._list_sample("cards")
        self.assertEqual(result.words, rows)
        self.assertEqual(series.guard.readings, 3)
        for extra in ([word("购买", 400, 440, .01)], [word("6", 777, 220)], [word("确认", 720, 545)],
                      [word("广告", 410, 115, .02)], [dict(text="点券", confidence=.01)]):
            series.guard = self.guard([(f, pending+extra)])
            with self.assertRaises(Halt):
                series._list_sample("cards")
        changed = f.copy()
        changed[211:245, 725:752] = 0
        for second in ((f, pending), (f, rows+[word("支付", 400, 445, .01)]), (changed, rows),
                       (f, [word("1,233+", 730, 25)]+rows[1:])):
            series.guard = self.guard([(f, pending), second])
            with self.assertRaises(Halt):
                series._list_sample("cards")
        self.assertEqual(self.ctx.tasker.controller.actions, [])

    def test_promotion_uses_adjacent_tier_and_same_amount_receipt(self):
        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[626:681, 1034:1232] = (0, 201, 255)
        card = [word(*a) for a in [("菜鸟", 110, 80), ("菜鸟联赛", 310, 90), ("晋级奖励", 310, 48),
            ("在系列赛中晋级新联赛的奖励", 381, 155), ("蓝币", 695, 270), ("25", 640, 440), ("领取", 1120, 652)]]
        receipt = [word("你获得了这些奖励", 640, 85), word("蓝币", 710, 240), word("25", 640, 480)]
        ready = receipt+[word("继续", 1150, 660)]
        opening = receipt+[word("点击任意位置跳过", 650, 650)]
        first = Sample(frame, card, None, None)
        self.assertEqual(promotion_card(first).amount, 25)
        for bad in ("确认", "购买", "点券", "6元", "广告"):
            self.assertIsNone(promotion_card(replace(first, words=card+[word(bad, 100, 75, .01)])))
        self.assertFalse(receipt_ready(replace(first, words=opening), 25))
        with self.assertRaises(Halt):
            receipt_ready(replace(first, words=ready), 15)
        series = EventSession(Event.TRIAL, ROOT)
        f, words = intro(Event.TRIAL, 481, True)
        series.lobby = read_event_lobby(words, f, Event.TRIAL)
        row = dict(result_confirmed=True, race_finished=True)
        series.guard = self.guard([(frame, card), (frame, card), (frame, opening), (frame, ready)])
        self.assertTrue(series.promotion_reward(row, frame, card, None))
        self.assertEqual(row["event_promotion"], dict(league="菜鸟", blue_tokens=25))
        self.assertFalse(series.promotion_reward(row, frame, card, None))
        series.lobby = replace(series.lobby, league="职业")
        del row["event_promotion"]
        with self.assertRaisesRegex(Halt, "event_reward_league_changed"):
            series.promotion_reward(row, frame, card, None)
        self.assertEqual(self.ctx.tasker.controller.actions, [("click", 1120, 652)])

    def test_new_settlement_frame_must_prove_both_contents_and_target(self):
        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[618:685, 1030:1240] = (12, 240, 200)
        point = (1152, 655)
        rows = [word("名人堂", 135, 80), word("蓝币", 718, 241), word("28", 650, 475), word("继续", *point)]
        expanded = rows + [word("金币", 278, 241), word("88,000", 210, 475)]
        series = EventSession(Event.WEEKEND, ROOT)
        row = {}
        series.guard = self.guard([(frame, rows)]*2+[(frame, expanded)]*2)
        self.assertEqual(settlement_button(frame, rows, point), "showcase")
        self.assertTrue(series.ready_to_continue(row, frame, rows, point))
        self.assertFalse(series.ready_to_continue(row, frame, rows, point))
        self.assertTrue(series.ready_to_continue(row, frame, expanded, point))
        self.assertNotEqual(reward_layout(rows), reward_layout(expanded))
        series.guard = self.guard([(frame, rows+[word("广告", 511, 500, .01)])])
        with self.assertRaises(Halt):
            series.ready_to_continue({}, frame, rows, point)
        self.assertEqual(self.ctx.tasker.controller.actions, [])

    def test_disagreeing_intro_badge_cannot_elevate_a_trial_driver(self):
        f, rows = intro(Event.TRIAL, 500, True)
        for extra in ([word("职业", 91, 305)], [word("职业", 91, 305, .01)],
                      [word("小白", 91, 305), word("菜鸟", 132, 317, .01)]):
            self.assertIsNone(read_event_lobby(rows+extra, f, Event.TRIAL))

    def test_stop_during_a_regional_read_never_returns_an_action(self):
        f, rows = selection(Event.TRIAL)
        s = EventSession(Event.TRIAL, ROOT)
        reads = Mock(return_value=f)

        def cancel(*_):
            self.ctx.tasker.stopping = True
            return rows

        s.guard = DailyGuard(self.ctx, reads, cancel, lambda _: None, None)
        with self.assertRaisesRegex(Halt, "tasker_stopping"):
            s._region(Sample(f, rows, 1234, 22345), TITLE_PANEL)
        reads.assert_not_called()
        self.assertEqual(self.ctx.tasker.controller.actions, [])

    def test_server_rejection_can_only_back_from_two_clean_stable_lists(self):
        f, rows = selection(Event.TRIAL)
        f[:48, :58] = 255
        for x, y in ((32, 28), (42, 16), (42, 40)):
            f[y:y+4, x:x+4] = 0
        toast = f.copy()
        toast[251:430, 375:774] = 0
        s = EventSession(Event.TRIAL, ROOT)
        screen, intro_words = intro(Event.TRIAL, 500, True)
        s.lobby = read_event_lobby(intro_words, screen, Event.TRIAL)
        s.guard = self.guard([(toast, rows), (f, rows), (f, rows), (f, rows),
                              (screen, intro_words), (screen, intro_words)])
        self.assertEqual(s.after_rejection().words, intro_words)
        self.assertEqual(self.ctx.tasker.controller.actions, [("click", 40, 30)])
        self.ctx.tasker.controller.actions.clear()
        for last in (rows+[word("购买", 451, 269, .01)], rows+[word("断线", 451, 269)]):
            s.guard = self.guard([(toast, rows), (f, rows), (f, last)])
            with self.assertRaises(Halt):
                s.after_rejection()
        self.assertEqual(self.ctx.tasker.controller.actions, [])
