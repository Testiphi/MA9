"""Synthetic list-to-detail handoffs. All controller jobs are local fakes."""
import unittest
from unittest.mock import Mock, patch

from ma9_agent.car_slots import series_positions
from ma9_agent.gauntlet_guard import DailyGuard, Halt, Sample
from ma9_agent.mp_event_runtime import Event, EventSession
from ma9_agent.mp_event_screen import read_event_lobby
from ma9_agent.mp_event_selection import survey_page
from ma9_agent.mp_slot_screen import PITCH
from test_mp_event_runtime import intro, selection
from pathlib import Path
from ma9_agent.car_slots import slot_order
from ma9_agent.models import League
from ma9_agent.mp_car_selection import select_mp_car_smart
from ma9_agent.mp_slot_search import SlotNavigator, SlotBlocked
from ma9_agent.mp_classic_screen import MP_OWNED_TOGGLE_TAP_720P
from ma9_agent.vehicle_screen import LEAGUE_CENTERS
from test_mp_event_runtime import details, screen, word
from test_mp_runtime import _FakeContext, _FakeController, _make_list_frame

ROOT = Path(__file__).resolve().parents[2]
TIER = League.ELITE


def grid(tier=TIER, *, origin=210, owned=True, marker=True, dry_top=False, score=4393):
    frame, rows = screen(_make_list_frame(tier, owned_on=owned, with_card=False),
                         ("车辆选择", 149, 94), ("选择参与此赛事的车辆", 223, 163))
    frame[:50, :615] = frame[:50, 1030:] = 231
    if marker:
        rows.append(word(tier.label, origin - 69, 415))
    x = origin
    for y in (195, 432):
        frame[y:y+227, x:x+454] = (30, 169, 228)
        frame[y+34:y+177:6, x+5:x+441] = (94, 36, 67)
        frame[y+185:y+215, x+10:x+85] = (35, 70, 180) if dry_top and y == 195 else (18, 250, 195)
        rows.extend((word(f"{score:,}", x+72, y+48), word("ZENVO", x+338, y+137),
                     word("AURORA AGIL", x+355, y+155)))
    return frame, rows


def select(ctx, capture, ocr, order="1,2"):
    return select_mp_car_smart(ctx, TIER, rank_catalog=[("ZENVO AURORA AGIL", 4400, 6)],
                               selection_strategy={"_car_slots": {TIER.label: slot_order(order)}},
                               capture_fn=capture, ocr_fn=ocr, sleep=lambda _: None)


class ClassicHandoff(unittest.TestCase):
    def setUp(self):
        self.control = _FakeController()
        self.ctx = _FakeContext(self.control)

    def navigator(self, data, *, ocr=None, sleep=lambda _: None):
        f, w = data
        return SlotNavigator(self.ctx, lambda _: f, ocr or (lambda *_: w), sleep, {}, 8)

    def test_owned_heart_can_precede_a_late_bronze_reset_without_a_second_toggle(self):
        initial = grid(owned=False)
        for late in (League.BRONZE, League.PLATINUM):
            with self.subTest(late=late):
                self.control.actions.clear()
                nav = self.navigator(initial)
                sequence = [(TIER,False),(TIER,False),(TIER,True),(late,True),(late,True)]
                def read(allowed=None, *, owned=True):
                    tier, enabled = sequence.pop(0)
                    self.assertEqual(owned,enabled)
                    if allowed is not None:
                        self.assertIn(tier,allowed)
                    nav.frame,nav.rows = grid(tier,owned=enabled)
                    return tier
                nav.sample = read
                if late == League.BRONZE:
                    self.assertIs(nav.enable_owned(initial[0]),nav.frame)
                    self.assertFalse(sequence)
                else:
                    with self.assertRaisesRegex(SlotBlocked,"position_obstructed"):
                        nav.enable_owned(initial[0])
                self.assertEqual(self.control.actions,[("click",*MP_OWNED_TOGGLE_TAP_720P)])

    def test_named_divider_can_have_a_nondefault_offset_and_needs_two_reads(self):
        for x in (210, 413, 663):
            with self.subTest(x=x):
                data = grid(origin=x)
                ocr = Mock(return_value=data[1])
                self.assertEqual(self.navigator(data, ocr=ocr).anchor(TIER), x)
                self.assertEqual(ocr.call_count, 2)
        self.assertFalse(self.control.actions)

    def test_user_total_conflicting_with_a_measured_width_cannot_relabel_a_reverse_slot(self):
        nav = self.navigator(grid())
        nav.layouts[TIER.label] = 16
        with self.assertRaisesRegex(SlotBlocked, "position_total_unverified"):
            nav.seek(TIER, 33, total=34, direct=True)
        self.assertFalse(self.control.actions)

    def test_measured_next_divider_cannot_disagree_with_declared_total(self):
        data = grid()
        data[1].append(word(League.MASTER.label, 210 + PITCH + 128 - 69, 417))
        nav = self.navigator(data)
        with self.assertRaisesRegex(SlotBlocked, "position_total_unverified"):
            nav.seek(TIER, 1, total=4, direct=True)
        self.assertFalse(self.control.actions)

    def test_reselects_once_and_never_accepts_an_unlabelled_grid(self):
        nav = self.navigator(grid(marker=False))
        with self.assertRaisesRegex(SlotBlocked, "position_origin_unverified"):
            nav.anchor(TIER)
        self.assertEqual(self.control.actions, [("click", LEAGUE_CENTERS[int(TIER)], 106)])

    def test_movement_after_valid_anchor_never_selects_the_previous_card(self):
        first, second = grid(), grid(origin=413)
        current = first
        def ocr(_, frame, roi):
            nonlocal current
            rows = current[1]
            current = second if current is first else first
            return rows
        result = select(self.ctx, lambda _: current[0], ocr)
        self.assertEqual(result["status"], "position_obstructed")
        self.assertFalse(result["starts_race"])
        self.assertEqual(self.control.actions, [])

    def test_weak_currency_rechecks_in_place_but_a_price_or_login_never_clears_by_retry(self):
        f, w = grid()
        mark = word("¥", 894, 102, .2)
        for item in (word("50", 921, 104), word("购买", 500, 412),
                     word("异地登录", 432, 320), word("是否确认", 550, 340)):
            ocr = Mock(side_effect=[w + [mark, item], w, w, w])
            with self.assertRaisesRegex(SlotBlocked, "position_obstructed"):
                self.navigator((f, w), ocr=ocr).anchor(TIER)
            ocr.assert_called_once()
        ocr = Mock(side_effect=[w + [mark], w, w, w])
        self.assertEqual(self.navigator((f, w), ocr=ocr).anchor(TIER), 210)
        self.assertEqual(ocr.call_count, 4)
        self.assertFalse(self.control.actions)

    def test_both_balances_title_and_owned_must_survive_the_second_read(self):
        data = grid()
        for defect in ("blue", "coins", "unreadable", "label", "owned", "dimmed"):
            with self.subTest(defect=defect):
                change, words = grid(owned=defect != "owned")
                if defect in ("blue", "coins"):
                    words[0 if defect == "blue" else 1]["text"] = "12,341+"
                elif defect == "unreadable":
                    words.pop(1)
                elif defect == "label":
                    words.pop(2)
                elif defect == "dimmed":
                    change[:50] = 25
                nav = self.navigator(data)
                seen = []
                nav.capture = lambda _: change if seen else data[0]
                def ocr(_, f, roi):
                    seen.append(True)
                    return words if f is change else data[1]
                nav.ocr = ocr
                with self.assertRaisesRegex(SlotBlocked, "position_obstructed"):
                    nav.anchor(TIER)
                self.assertFalse(self.control.actions)

    def test_stop_before_tab_filter_or_next_capture_blocks_all_input(self):
        for stop in ("sleep", "ocr", "filter"):
            with self.subTest(stop=stop):
                self.ctx.tasker.stopping = False
                data = grid(marker=False, owned=stop != "filter")
                def sleep(_):
                    if stop == "sleep":
                        self.ctx.tasker.stopping = True
                def ocr(*_):
                    self.ctx.tasker.stopping = True
                    return data[1]
                nav = self.navigator(data, sleep=sleep, ocr=ocr)
                with self.assertRaisesRegex(SlotBlocked, "stopped"):
                    if stop == "filter":
                        nav.enable_owned(data[0])
                    else:
                        nav.anchor(TIER)
                self.assertFalse(self.control.actions)

    def test_toggle_then_bronze_reset_reanchors_target_skips_empty_top_and_stops_on_detail(self):
        off, bronze, current, detail = grid(owned=False), grid(League.BRONZE), grid(dry_top=True), details()
        pages = (off, bronze, current, detail)
        def capture(_):
            return pages[len(self.control.actions)][0]
        def ocr(_, frame, roi):
            return next(rows for photo, rows in pages if photo is frame)
        result = select(self.ctx, capture, ocr)
        self.assertEqual(result["status"], "selected_ready")
        self.assertFalse(result["starts_race"])
        self.assertEqual(result["car_slot"]["ordinal"], 2)
        self.assertTrue(result["slot_search"][-1]["same_view"])
        self.assertEqual(self.control.actions, [("click", *MP_OWNED_TOGGLE_TAP_720P),
                                               ("click", LEAGUE_CENTERS[int(TIER)], 106),
                                               ("click", 364, 570)])

    def test_owned_never_toggles_again_on_timeout_or_risk(self):
        for defect in ("never_on", "price", "title", "switch", "wallet", "stop"):
            with self.subTest(defect=defect):
                self.control.actions.clear()
                self.ctx.tasker.stopping = False
                initial, second = grid(owned=False), grid(owned=False)
                if defect == "price":
                    second[1].append(word("购买", 590, 439))
                if defect == "title":
                    second[1].pop(2)
                if defect == "switch":
                    second = grid(owned=True)
                if defect == "wallet":
                    second[1][0]["text"] = "1,230+"
                count = 0
                def ocr(_, frame, roi):
                    nonlocal count
                    count += 1
                    if defect == "stop" and count == 2:
                        self.ctx.tasker.stopping = True
                    return initial[1] if frame is initial[0] else second[1]
                result = select(self.ctx, lambda _: initial[0] if count == 0 else second[0], ocr)
                self.assertEqual(result["status"], "stopped" if defect == "stop" else "position_obstructed")
                expected = [("click", *MP_OWNED_TOGGLE_TAP_720P)] if defect == "never_on" else []
                self.assertEqual(self.control.actions, expected)

    def test_owned_state_flipping_after_ocr_never_receives_the_toggle(self):
        off, on = grid(owned=False), grid(owned=True)
        ocr = Mock(return_value=off[1])
        result = select(self.ctx, lambda _: on[0] if ocr.call_count >= 2 else off[0], ocr)
        self.assertEqual(result["status"], "position_obstructed")
        self.assertFalse(self.control.actions)

    def test_wallet_or_other_row_change_just_before_tap_cannot_open_a_car(self):
        for defect in ("wallet", "other_row"):
            with self.subTest(defect=defect):
                self.control.actions.clear()
                data = grid()
                changed = data[0].copy()
                if defect == "wallet":
                    changed[15:37, 903:948] = 204
                else:
                    changed[505:592, 235:604] = 0
                ocr = Mock(return_value=data[1])
                result = select(self.ctx, lambda _: changed if ocr.call_count >= 2 else data[0], ocr)
                self.assertFalse(result["starts_race"])
                self.assertEqual(self.control.actions, [])

    def test_recycled_capture_buffer_still_detects_wallet_change_before_selection(self):
        frame, words = grid()
        ocr = Mock(return_value=words)
        def capture(_):
            if ocr.call_count >= 2:
                frame[16:38, 909:957] = 204
            return frame
        result = select(self.ctx, capture, ocr)
        self.assertEqual(result["status"], "position_obstructed")
        self.assertEqual(self.control.actions, [])

    def test_enable_owned_clears_persistent_inactive_elite_shield_yen_across_900p_scaling_and_blocks_fake_yen(self):
        import cv2

        tpl = cv2.imdecode(
            __import__("numpy").fromfile(ROOT / "assets/resource/image/navigation/multiplayer/league_icons.png",
                                         __import__("numpy").uint8),
            1,
        )
        # Simulate Diamond selected with owned=False -> owned=True, and 1600x900 -> 1280x720 scaling jitter on shield
        off_f, off_w = grid(League.DIAMOND, owned=False)
        on_f, on_w = grid(League.DIAMOND, owned=True)
        for f in (off_f, on_f):
            f[90:123, 871:914] = tpl[:, 330:373]
            # Round-trip 1280x720 -> 1600x900 -> 1280x720 like live MuMu display scaling
            up = cv2.resize(f, (1600, 900), interpolation=cv2.INTER_LINEAR)
            f[:] = cv2.resize(up, (1280, 720), interpolation=cv2.INTER_AREA)
        yen = word("￥", 892, 104, .31)
        off_yen = off_w + [yen]
        on_yen = on_w + [yen]

        # 1) Positive: enable_owned succeeds even when PP-OCRv5 emits '￥' at (892, 104) on EVERY single read!
        self.control.actions.clear()
        nav = SlotNavigator(self.ctx, lambda _: on_f if self.control.actions else off_f,
                            lambda _, f, roi: list(on_yen if f is on_f else off_yen),
                            lambda _: None, {}, 8)
        out = nav.enable_owned(off_f)
        self.assertIsNotNone(out)
        self.assertEqual(self.control.actions, [("click", *MP_OWNED_TOGGLE_TAP_720P)])

        # 2) Negative: painting a real 'Y'/'¥' stroke onto the shield badge MUST block without clicking!
        self.control.actions.clear()
        tampered = off_f.copy()
        cv2.putText(tampered, "Y", (883, 114), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (180, 80, 255), 2)
        cv2.line(tampered, (882, 106), (900, 106), (180, 80, 255), 2)
        nav_bad = SlotNavigator(self.ctx, lambda _: tampered, lambda *_: list(off_yen), lambda _: None, {}, 8)
        with self.assertRaisesRegex(SlotBlocked, "position_obstructed"):
            nav_bad.enable_owned(tampered)
        self.assertEqual(self.control.actions, [])


def event_list(event, *, x=210, marker=True, tier="小白"):
    frame, rows = selection(event)
    box = frame[195:422, 410:864].copy()
    frame[195:422, 410:864] = (45, 20, 10)
    frame[195:422, x:x+454] = box
    for item in rows:
        if item["text"] in ("4,393", "ZENVO", "AURORA AGIL", "4/4", "规定车辆"):
            item["box"][0] += x - 410
    rows = [r for r in rows if r["text"] not in ("小白", "周末对决")]
    if marker:
        rows.append(word(tier if event is Event.TRIAL else "周末对决", x-69, 405))
    return Sample(frame, rows, 1234, 22345)


class RotatingHandoff(unittest.TestCase):
    def setUp(self):
        self.control = _FakeController()
        self.ctx = _FakeContext(self.control)

    def session(self, event, order=(1, 2)):
        series = EventSession(event, ROOT)
        frame, rows = intro(event)
        series.lobby = read_event_lobby(rows, frame, event)
        series.car_slots = slot_order(order) if order else {}
        series.guard = DailyGuard(self.ctx, lambda _: frame, lambda *_: [], lambda _: None, None)
        return series

    def test_displaced_numbered_trial_and_weekend_reset_to_physical_head(self):
        for event in Event.TRIAL, Event.WEEKEND:
            series = self.session(event)
            for first in (event_list(event, x=410),
                          event_list(event, x=401, marker=event is Event.TRIAL, tier="职业")):
                with self.subTest(event=event, x=first.words[-1]["box"][0]):
                    head = event_list(event)
                    row = {}
                    with patch.object(series, "_list_sample", side_effect=[first, head, head]), \
                            patch.object(series, "_slide") as move:
                        self.assertIs(series._head(row), head)
                    self.assertEqual(row["event_rewind"], 1)
                    move.assert_called_once_with(first, -1, rewind=True)
                    self.assertFalse(self.control.actions)

    def test_invalid_head_never_opens_a_vehicle_or_swipes_forever(self):
        for event in Event.TRIAL, Event.WEEKEND:
            series = self.session(event)
            displaced = event_list(event, marker=False)
            series._list_sample = Mock(return_value=displaced)
            series._slide = Mock()
            with self.assertRaisesRegex(Halt, "event_head_unverified"):
                series._head({})
            self.assertEqual(series._slide.call_count, 1)
            series._slide.reset_mock()
            series._list_sample.return_value = event_list(Event.TRIAL if event is Event.WEEKEND else Event.WEEKEND)
            with self.assertRaisesRegex(Halt, "wrong_event_list"):
                series._head({})
            series._slide.assert_not_called()
        self.assertFalse(self.control.actions)

    def test_return_actions_never_inherit_positioning_and_only_tap_verified_back(self):
        for event in Event.TRIAL, Event.WEEKEND:
            for reason in ("rejected", "empty", "changed", "wrong_balance", "no_marker"):
                with self.subTest(event=event.name, reason=reason):
                    self.control.actions.clear()
                    series = self.session(event)
                    listing = event_list(event, x=410 if event is Event.TRIAL else 210,
                                         tier="职业", marker=reason != "no_marker")
                    frame = listing.frame
                    frame[:48, :58] = 255
                    for x, y in ((32, 28), (42, 16), (42, 40)):
                        frame[y:y+4, x:x+4] = 0
                    final = frame.copy()
                    if reason == "changed":
                        final[507:596, 235:607] = 241
                    series.guard = DailyGuard(self.ctx, Mock(side_effect=[frame, frame]+[final]*50),
                                              lambda *_: listing.words, lambda _: None, None)
                    series._head = Mock(side_effect=AssertionError("unexpected positioning"))
                    series._intro = Mock(return_value=(series.lobby, listing))
                    if reason == "wrong_balance":
                        with self.assertRaisesRegex(Halt, "event_balance_changed"):
                            series.back_from_empty_list(expected_blue=1233)
                    elif reason == "changed" or reason == "no_marker" and event is Event.WEEKEND:
                        with self.assertRaises(Halt):
                            series.after_rejection()
                    elif reason == "empty":
                        series.back_from_empty_list(expected_blue=1234)
                    else:
                        self.assertIs(series.after_rejection(), listing)
                    passed = reason in ("empty", "rejected") or reason == "no_marker" and event is Event.TRIAL
                    self.assertEqual(self.control.actions, [("click", 40, 30)] if passed else [])
                    series._head.assert_not_called()

    def test_trial_origin_with_occupied_but_locked_first_column_preserves_physical_numbers(self):
        series = self.session(Event.TRIAL)
        for defect in ("locked", "empty", "unknown"):
            with self.subTest(defect=defect):
                sample = event_list(Event.TRIAL)
                if defect == "locked":
                    sample.words.append(word("锁定", 518, 243))
                elif defect == "empty":
                    sample.frame[380:416, 210:301] = 66
                else:
                    sample.words[:] = [r for r in sample.words if r["text"] not in ("ZENVO", "AURORA AGIL")]
                info, car = survey_page(sample, series.lobby, series.catalog, lambda _: None, series.guard.check)[0]
                self.assertIsNone(car)
                page = [info, dict(vehicle_id="C", required_league="职业", box=[801, 195, 454, 227])]
                self.assertEqual(series_positions([page], True).get("C"), 3)

    def test_conflicting_tier_cannot_assign_ordinals_from_one_available_row(self):
        page = [dict(vehicle_id="A", required_league="小白", box=[210, 195, 454, 227]),
                dict(vehicle_id="B", required_league="职业", box=[210, 432, 454, 227])]
        self.assertEqual(series_positions([page], True), {})

    def test_series_order_runs_to_exact_detail_or_vetoes_last_moment_change(self):
        for event in Event.TRIAL, Event.WEEKEND:
            for defect in (None, "wallet", "fuel", "price", "cancel"):
                with self.subTest(event=event.name, defect=defect):
                    self.control.actions.clear()
                    self.ctx.tasker.stopping = False
                    series = self.session(event, order=(1,))
                    sample = event_list(event)
                    detail, words = details()
                    if defect == "price":
                        sample.words.append(word("是否确认", 561, 388))
                    def capture(_):
                        return detail if len(self.control.actions) >= 2 else sample.frame
                    def ocr(_, frame, roi):
                        return words if len(self.control.actions) >= 2 else sample.words
                    series.guard = DailyGuard(self.ctx, capture, ocr, lambda _: None, None)
                    series.sleep = lambda _: None
                    raw = series.guard.capture
                    def changed(stage):
                        # A controller may hand out the same ndarray for every capture.
                        frame = raw(stage)
                        if stage == "event_card_verify":
                            if defect == "wallet":
                                frame[17:33, 902:951] = 208
                            elif defect == "fuel":
                                frame[380:406, 220:291] = 32
                            elif defect == "cancel":
                                self.ctx.tasker.stopping = True
                        return frame
                    series.guard.capture = changed
                    row = {}
                    expected = [("click", 1110, 650)]
                    if defect:
                        with self.assertRaises(Halt):
                            series._choose(row)
                    else:
                        self.assertIsNotNone(series._choose(row))
                        self.assertEqual(row["car_slot"]["ordinal"], 1)
                        expected.append(("click", 354, 320))
                    self.assertEqual(self.control.actions, expected)
