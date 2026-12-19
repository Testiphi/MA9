"""Offline garage handoffs. Synthetic frames, real guards and no controller."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent import daily_event_screen as screen
from ma9_agent.car_slots import daily_head, slot_order
from ma9_agent.daily_events import DailyEvents
from ma9_agent.daily_loot import Loot
from ma9_agent.garage_reset import BLOCKED, reapply_daily_filter, seek_origin
from test_global_garage_prepare_executor import (DONE_TARGET, FILTER_TARGET, PANEL_LABELS,
                                                synthetic_list, synthetic_panel)
from test_mp_event_runtime import screen as with_wallet, word


ROOT = Path(__file__).resolve().parents[2]
BALANCE = (1234, 22345)
CAR = "Ginetta G60"


def listing(*, head=False, short=False, glyph="funnel", title=None):
    frame = synthetic_list(glyph)
    ref = ROOT / "assets/resource/image/daily_loot/garage.png"
    header = cv2.imdecode(np.fromfile(ref, np.uint8), 1)
    h, w = header.shape[:2]
    frame[76:76+h, 65:65+w] = header
    if head:
        frame[210:405, 96] = frame[450:645, 96] = 232
    if short:
        frame[436:660] = 26
    frame, rows = with_wallet(frame, ("车辆选择", 149, 99), ("选择参与此赛事的车辆", 227, 165))
    if title:
        frame[389:414, 106:171] = (10, 245, 185)
        rows.append(word(title, 428, 340))
    return frame, rows


def panel(owned="off", lime=True):
    return synthetic_panel(owned, lime), [dict(r) for r in PANEL_LABELS]


def show(session, data):
    session.frame, session.rows = data
    session.text = "".join(r["text"].replace(" ", "") for r in session.rows)
    session.n += 1


class OriginTests(unittest.TestCase):
    def test_no_counter_is_a_position_and_two_matching_samples_are_required(self):
        fresh = Mock(side_effect=["inertia", "left"])
        rewind = Mock(side_effect=["left", "left"])
        result = seek_origin("middle", at_origin=lambda s: s == "left", observe=fresh,
                             rewind=rewind, same=lambda a, b: a == b, limit=2)
        self.assertEqual(result, ("left", 2))
        self.assertEqual(rewind.call_args_list[-1].args, ("inertia", 2))
        rewind.reset_mock()
        rewind.side_effect = None
        self.assertIsNone(seek_origin("left", at_origin=bool, observe=lambda: "other",
                                      rewind=rewind, same=lambda a, b: a == b, limit=0))
        rewind.assert_not_called()

    def test_stop_during_second_sample_does_not_trigger_another_attempt(self):
        rewind = Mock()
        with self.assertRaisesRegex(RuntimeError, "stop"):
            seek_origin("left", at_origin=bool, observe=Mock(side_effect=RuntimeError("stop")),
                        rewind=rewind, same=Mock(), limit=9)
        rewind.assert_not_called()


class GarageTests(unittest.TestCase):
    def setUp(self):
        self.log = Path(self.enterContext(TemporaryDirectory()))
        self.ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        self.click = self.enterContext(patch("ma9_agent.daily_loot.click", return_value=True))
        self.swipe = self.enterContext(patch("ma9_agent.daily_loot.touch_swipe", return_value=True))
        self.event_swipe = self.enterContext(patch("ma9_agent.daily_events.touch_swipe", return_value=True))
        self.s = Loot(self.ctx, ROOT, self.log)
        self.s.record = Mock()
        self.s.slot_balance = BALANCE
        self.s.read = Mock()

    def sequence(self, first, *others, session=None):
        s = session or self.s
        s.garage_filter_used = False
        show(s, first)
        reads = iter(others)
        def read(*_, **kwargs):
            data = next(reads)
            if callable(data):
                data = data()
            show(s, data)
            if kwargs.get("visual_only"):
                s.rows, s.text = [], ""
            return s.text
        s.read = Mock(side_effect=read)

    def points(self):
        return [c.args[1:3] for c in self.click.call_args_list]

    def test_panel_round_trip_preserves_both_ownership_states_and_rechecks_the_result(self):
        for state in ("on", "off"):
            with self.subTest(state=state):
                self.click.reset_mock()
                middle, filters, head = listing(), panel(state), listing(head=True)
                self.sequence(middle, middle, filters, filters, middle, head, head)
                reapply_daily_filter(self.s, BALANCE, daily_head)
                self.assertEqual(self.points(), [FILTER_TARGET, DONE_TARGET])
                self.assertEqual(self.s.read.call_count, 6)
                self.s.record.assert_called_with("garage_filter_origin", owned=state)
                self.swipe.assert_not_called()

    def test_already_returned_to_origin_does_not_open_filter(self):
        self.sequence(listing(head=True), listing(head=True))
        reapply_daily_filter(self.s, BALANCE, daily_head)
        self.click.assert_not_called()

    def test_motion_cannot_disappear_when_the_controller_recycles_its_buffer(self):
        middle, head = listing(), listing(head=True)
        def changed():
            middle[0][265:355, 210:798] = 0
            return middle
        self.sequence(middle, changed, panel(), panel(), head, head)
        with self.assertRaisesRegex(RuntimeError, BLOCKED):
            reapply_daily_filter(self.s, BALANCE, daily_head)
        self.click.assert_not_called()

    def test_autoselect_and_position_fallback_share_one_filter_attempt_per_visit(self):
        middle, filters, head = listing(), panel(), listing(head=True)
        self.sequence(middle, middle, filters, filters, head, head, middle, middle)
        reapply_daily_filter(self.s, BALANCE, daily_head)
        self.s.read(.25)
        with self.assertRaisesRegex(RuntimeError, BLOCKED):
            reapply_daily_filter(self.s, BALANCE, daily_head)
        self.assertEqual(self.points(), [FILTER_TARGET, DONE_TARGET])

    def test_continually_moving_list_keeps_the_original_six_swipe_bound(self):
        a, b = listing(), listing()
        b[0][271:361, 231:790] = 0
        self.sequence(a, b, a, b, a, b, a, b)
        with self.assertRaisesRegex(RuntimeError, BLOCKED):
            self.s.reset_garage()
        self.assertEqual(self.swipe.call_count, 6)
        self.click.assert_not_called()

    def test_filter_requires_two_fresh_safe_identical_lists(self):
        for defect in ("balance", "title", "instruction", "funnel", "drift", "price", "cancel", "stop"):
            with self.subTest(defect=defect):
                second, rows = listing(glyph="heart" if defect == "funnel" else "funnel")
                if defect == "balance":
                    rows[1]["text"] = "22,344+"
                if defect == "title":
                    rows[2]["text"] = "车辆详情"
                if defect == "instruction":
                    rows.pop()
                if defect == "price":
                    rows.append(word("确认购买", 480, 346))
                if defect == "cancel":
                    rows.append(word("取消", 574, 465))
                if defect == "drift":
                    second[265:355, 210:798] = 0
                def changed():
                    if defect == "stop":
                        self.ctx.tasker.stopping = True
                    return second, rows
                self.sequence(listing(), changed)
                with self.assertRaises(RuntimeError):
                    reapply_daily_filter(self.s, BALANCE, daily_head)
                self.click.assert_not_called()

    def test_panel_requires_stable_owned_clear_filters_and_exact_done_control(self):
        for defect in ("owned", "sort", "extras", "done", "label", "price", "balance", "stop"):
            with self.subTest(defect=defect):
                self.click.reset_mock()
                second, rows = panel("on" if defect == "owned" else "off", lime=defect != "done")
                if defect == "sort":
                    rows[2]["text"] = "降序"
                if defect == "extras":
                    second[334:371, 319:356] = (44, 190, 150)
                if defect == "label":
                    rows[0]["text"] = "其他"
                if defect == "price":
                    rows.append(word("确认花费", 200, 345))
                if defect == "balance":
                    second, extra = with_wallet(second)
                    extra[1]["text"] = "22,344+"
                    rows.extend(extra)
                def changed():
                    if defect == "stop":
                        (self.log / "STOP").touch()
                    return second, rows
                self.sequence(listing(), listing(), panel(), changed)
                with self.assertRaises(RuntimeError):
                    reapply_daily_filter(self.s, BALANCE, daily_head)
                self.assertEqual(self.points(), [FILTER_TARGET])

    def test_filter_success_requires_two_fresh_left_frames_and_same_wallet(self):
        for defect in ("no_motion", "one_frame", "balance", "wrong_page", "price"):
            with self.subTest(defect=defect):
                self.click.reset_mock()
                head = listing(head=True)
                other, rows = listing(head=defect != "no_motion")
                if defect == "balance":
                    rows[0]["text"] = "1,233+"
                if defect == "price":
                    rows.append(word("购买", 550, 425))
                if defect == "wrong_page":
                    rows[2]["text"] = "筛选条件"
                data = [listing()] * 7 if defect == "one_frame" else [(other, rows)] * 7
                if defect == "one_frame":
                    data[-1] = head
                self.sequence(listing(), listing(), panel(), panel(), *data)
                with self.assertRaises(RuntimeError):
                    reapply_daily_filter(self.s, BALANCE, daily_head)
                self.assertEqual(self.points(), [FILTER_TARGET, DONE_TARGET])

    def test_stalled_loot_gets_only_one_filter_round_trip(self):
        middle, filters, head = listing(), panel(), listing(head=True)
        self.sequence(middle, *([middle] * 3), filters, filters, head, head)
        self.s.reset_garage()
        self.assertEqual(self.swipe.call_count, 2)
        self.assertEqual(self.points(), [FILTER_TARGET, DONE_TARGET])
        self.assertTrue(self.s.left_edge())

    def test_bad_reset_balance_or_price_prevents_further_swipes(self):
        for failure in ("balance", "price", "confirm"):
            with self.subTest(failure=failure):
                self.swipe.reset_mock()
                bad = listing()
                if failure == "balance":
                    bad[1][0]["text"] = "1,230+"
                else:
                    bad[1].append(word("购买" if failure == "price" else "是否确认", 530, 374))
                self.sequence(listing(), bad)
                with self.assertRaises(RuntimeError):
                    self.s.reset_garage()
                self.swipe.assert_called_once()
                self.click.assert_not_called()

    def test_short_named_event_is_not_an_ordinal_origin(self):
        for mode in ("D", "hunt"):
            with self.subTest(mode=mode):
                self.click.reset_mock()
                e = DailyEvents(self.ctx, ROOT, self.log, SimpleNamespace(event=mode, rounds=0, mode="preview"))
                e.event = CAR if e.hunt else "D"
                e.base = SimpleNamespace(balance=BALANCE)
                e.record, e.observe_hub = Mock(), Mock(return_value=e.base)
                e.hub_button = Mock(return_value=(1100, 650))
                e.any_hub = Mock(return_value=False)
                head = listing(head=True, short=True, title=CAR)
                self.assertFalse(daily_head(head[0]))
                self.sequence(listing(), head, head, head, head, session=e)
                goals = [screen.Goal(CAR, 0, 1, 10)]
                self.assertEqual(e.find_car(goals), CAR)
                self.assertEqual(self.points(), [(1100, 650), (236, 314)])
                self.swipe.assert_not_called()
                self.event_swipe.assert_not_called()

    def test_numbered_selection_never_assumes_a_short_list_is_at_origin(self):
        head = listing(head=True, short=True, title=CAR)
        self.sequence(head, *([head]*30))
        self.s.reader.read = Mock(return_value=head[1])
        with self.assertRaisesRegex(RuntimeError, BLOCKED):
            self.s.numbered_card(None, slot_order([1]), BALANCE, loot=True)
        self.assertEqual(self.swipe.call_count, 2)
        self.assertNotIn((236, 314), self.points())
        self.assertEqual(self.points(), [FILTER_TARGET])

    def test_no_orphaned_car_tap_if_numbered_anchor_moves_before_final_check(self):
        head = listing(head=True, title=CAR)
        moved = listing(head=True, title=CAR)
        moved[0][287:359, 175:510] = 0
        self.sequence(head, head, moved, head)
        self.assertIsNone(self.s.numbered_card(None, slot_order([1]), BALANCE, loot=True))
        self.click.assert_not_called()
        self.swipe.assert_not_called()
