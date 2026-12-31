"""Two-row multiplayer geometry, user priorities and the independent detail gate."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_mp_event_runtime import details, word
from test_mp_runtime import _FakeContext, _FakeController, _make_list_frame
from ma9_agent.car_slots import slot_order
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.models import League
from ma9_agent.mp_car_selection import select_mp_car_smart
from ma9_agent.mp_detail_match import _verify_detail, position_title
from ma9_agent.mp_event_runtime import Event, EventSession
from ma9_agent.mp_slot_screen import (FIRST, BADGE_OFFSET, GAP, PITCH, classic_origin,
                                     last_column, measured_columns, reverse_shorter)
from ma9_agent.mp_slot_search import SlotBlocked, SlotNavigator


def card(x, y=195, trial=False):
    return SimpleNamespace(box=(x, y, 452, 227), fully_visible=True, rating=4381,
                           is_event_free_try=trial, fuel_status="HAS_OIL")


def view(*cards):
    return dict(cards=list(cards), dividers=[])


class GeometryTests(unittest.TestCase):
    def setUp(self):
        self.tier = League.ELITE
        self.frame = _make_list_frame(self.tier, with_card=False)
        self.ctx = _FakeContext(_FakeController())

    def test_origin_uses_active_league_and_both_possible_tab_landings(self):
        for origin in (210, 413):
            rows = [word("精英", origin - BADGE_OFFSET, 416)]
            cards = view(card(origin), card(origin, 432))
            self.assertEqual(classic_origin(self.frame, cards, rows, self.tier), origin)
            self.assertIsNone(classic_origin(self.frame, cards, rows, League.DIAMOND))
            self.assertIsNone(classic_origin(self.frame, cards, rows * 2, self.tier))
            self.assertIsNone(classic_origin(self.frame, view(card(origin + 13)), rows, self.tier))
            blocked = self.frame.copy()
            blocked[490:640, origin - BADGE_OFFSET - 12:origin - BADGE_OFFSET + 12] = 255
            self.assertIsNone(classic_origin(blocked, cards, rows, self.tier))
        self.assertIsNone(classic_origin(_make_list_frame(self.tier, owned_on=False), cards, rows, self.tier))

    def test_direction_depends_on_observed_width_and_never_wraps_legend(self):
        # Representative inspection results are fixtures, never runtime defaults.
        examples = [(38, 23), (40, 23), (42, 25), (41, 25), (34, 21),
                    (48, 27), (31, 19), (12, 9), (9, None)]
        for tier, (n, cut) in zip(League, examples):
            columns = (n + 1) // 2
            first = next((i for i in range(1, n+1) if reverse_shorter(tier, i, columns)), None)
            self.assertEqual(first, cut)
            self.assertFalse(reverse_shorter(tier, n, None))
            self.assertFalse(reverse_shorter(tier, 2*columns+1, columns))
        rows = [word("宗师", 959, 415)]
        offset = FIRST + 16 * PITCH + GAP - BADGE_OFFSET - 959
        self.assertEqual(measured_columns(self.frame, rows, self.tier, offset), 16)
        self.assertIsNone(measured_columns(self.frame, rows, self.tier, offset - 25))
        self.assertIsNone(measured_columns(self.frame, rows, League.EMERALD, offset))
        self.assertIsNone(measured_columns(self.frame, rows, League.LEGEND, offset))

    def test_odd_tail_uses_short_overlap_before_drag_and_keeps_two_row_verification(self):
        import numpy as np
        from ma9_agent.car_slots import displacement

        nav = SlotNavigator(self.ctx, None, None, lambda _: None, {}, 8)
        original = np.random.default_rng(74).integers(0, 255, self.frame.shape, dtype="uint8")
        original[432:, 955:] = 14
        self.assertIsNone(displacement(original, np.roll(original, -886, axis=1), wide=True))
        nav.frame = original

        def settle(_):
            nav.frame = np.roll(original, -469, axis=1)
            return self.tier

        nav.sample = settle
        with patch("ma9_agent.mp_slot_search.touch_swipe", return_value=True) as swipe:
            self.assertEqual(nav.drag(False, True, self.tier), (469, self.tier))
            self.assertEqual([p[0] for p in swipe.call_args.args[1:3]], [945, 402])
            swipe.reset_mock()
            nav.frame = original.copy()
            nav.frame[430:, 645:] = 14
            with self.assertRaisesRegex(SlotBlocked, "position_shift_unverified"):
                nav.drag(False, True, self.tier)
            swipe.assert_not_called()

    def test_reverse_landing_checks_last_row_and_reuses_the_same_column(self):
        nav = SlotNavigator(self.ctx, None, None, None, {}, 8)
        nav.frame, nav.rows, nav.view = self.frame, [], view()
        nav.anchor = Mock(return_value=FIRST)
        shift = 887
        x = FIRST - GAP - PITCH + shift
        lower = card(x, 432)
        tail = view(card(x, trial=True), lower)
        offset = FIRST + 16 * PITCH - x

        def slide(*_):
            nav.view = tail
            return shift, self.tier

        nav.drag = Mock(side_effect=slide)
        with patch("ma9_agent.mp_slot_search.card_warning", return_value=False):
            self.assertIsNone(nav.seek(self.tier, 33, total=34, direct=True))
            self.assertIs(nav.seek(self.tier, 34, total=34, direct=True), lower)
        nav.anchor.assert_called_once_with(League.MASTER)
        nav.drag.assert_called_once_with(True, True, self.tier)
        self.assertTrue(nav.trace[-1]["same_view"])
        self.assertEqual(last_column(self.frame, tail, offset, 17), 34)
        tail["cards"].pop()
        self.assertEqual(last_column(self.frame, tail, offset, 17), 33)
        nav.landing = None
        with self.assertRaisesRegex(SlotBlocked, "position_total_unverified"):
            nav.seek(self.tier, 34, total=34, direct=True)
        self.frame[480:638, x+65:x+295] = 255
        self.assertIsNone(last_column(self.frame, tail, offset, 17))

    def test_layout_is_measured_only_from_the_next_badge(self):
        cache = {}
        nav = SlotNavigator(self.ctx, None, None, None, cache, 8)
        nav.frame, nav.view = self.frame, view()
        nav.rows = [word("宗师", FIRST + PITCH + GAP - BADGE_OFFSET, 416)]
        nav.anchor = Mock(return_value=FIRST)
        nav.drag = Mock(side_effect=AssertionError("cannot cross into next league"))
        self.assertIsNone(nav.seek(self.tier, 6, direct=True))
        self.assertEqual(cache, {"精英": 1})
        self.assertEqual(nav.trace[0]["direction"], "forward")

    def test_price_veto_is_never_removed_from_a_stationary_list(self):
        rows = [word("车辆选择", 189, 92), word("选择参与此赛事的车辆", 371, 174),
                word("¥", 892, 106, .2), word("50", 921, 106)]
        nav = SlotNavigator(self.ctx, lambda _: self.frame, lambda *_: rows, lambda _: None, {}, 8)
        with patch("ma9_agent.mp_slot_search.click") as tap, self.assertRaisesRegex(SlotBlocked, "obstructed"):
            nav.anchor(self.tier)
        tap.assert_not_called()

    def test_direct_order_never_falls_through_to_another_league_or_ocr_list(self):
        orders = {"精英": slot_order([20, 19]), "钻石": slot_order([1])}
        with patch.object(SlotNavigator, "seek", return_value=None) as seek:
            result = select_mp_car_smart(
                self.ctx, self.tier, selection_strategy={"_car_slots": orders},
                rank_catalog=[("SAMPLE", 3000, 4)], capture_fn=lambda _: self.frame,
                ocr_fn=Mock(side_effect=AssertionError("unexpected list scan")), sleep=lambda _: None)
        self.assertEqual(result["status"], "no_playable_car_found")
        self.assertEqual([c.args for c in seek.call_args_list], [(self.tier, 20), (self.tier, 19)])
        self.assertFalse(result["starts_race"])


class IndependentDetailTests(unittest.TestCase):
    def test_weak_numbered_car_returns_to_list_only_after_two_clean_matches(self):
        from ma9_agent.mp_card_screen import MPCardVisual

        listing = _make_list_frame(League.ELITE)
        detail, rows = details()
        candidate = MPCardVisual(0, (410, 195, 454, 227), True, "HAS_OIL", 200,
                                 False, False, 5, 6, 4393, (510, 308), vehicle_title="CLIPPED")
        for conflict in (None, "购买", "score", "model", "fuel"):
            control = _FakeController()
            second = [dict(r) for r in rows]
            if conflict == "购买":
                second.append(word(conflict, 550, 325))
            elif conflict:
                target, changed = {"score": ("4,393", "4,394"), "model": ("AURORA AGIL", "OTHER MODEL"),
                                   "fuel": ("4/4", "2/4")}[conflict]
                next(r for r in second if r["text"] == target)["text"] = changed
            screens = iter([rows, rows, second])
            tried = []

            def seek(nav, tier, number, **kw):
                tried.append(number)
                nav.frame = listing
                nav.trace.append(dict(direction="forward", shifts=[]))
                return candidate if number == 1 else None

            with patch.object(SlotNavigator, "seek", seek), \
                    patch("ma9_agent.mp_car_selection._same_ordered_card", return_value=True), \
                    patch("ma9_agent.mp_event_screen._back_arrow", return_value=True), \
                    patch("ma9_agent.mp_car_selection.is_modal_top_bar_dimmed", return_value=False):
                result = select_mp_car_smart(
                    _FakeContext(control), League.ELITE, rank_catalog=[("ZENVO AURORA AGIL", 5000, 6)],
                    selection_strategy={"_car_slots": {"精英": slot_order([1, 2])}},
                    capture_fn=lambda _: detail if len(control.actions) == 1 else listing,
                    ocr_fn=lambda *_: next(screens), sleep=lambda _: None)
            self.assertFalse(result["starts_race"])
            if conflict:
                self.assertEqual(result["status"], "position_detail_changed")
                self.assertEqual(tried, [1])
                self.assertEqual(control.actions, [("click", 510, 308)])
            else:
                self.assertEqual(result["status"], "no_playable_car_found")
                self.assertEqual(tried, [1, 2])
                self.assertEqual(control.actions, [("click", 510, 308), ("click", 40, 30)])

    def test_verified_return_from_weak_slot_requires_consistent_safe_detail(self):
        from ma9_agent.mp_car_selection import _same_weak_detail
        f, rows = details()
        model = "ZENVO AURORA AGIL"
        # The synthetic car-detail fixture has neither the top bar nor Back.
        with patch("ma9_agent.mp_event_screen._back_arrow", return_value=True) as arrow, \
                patch("ma9_agent.mp_car_selection.is_modal_top_bar_dimmed", return_value=False) as dim:
            self.assertTrue(_same_weak_detail(f, rows, model, 4393, 4))
            pulse = f.copy()
            pulse[615:690,980:1240] = (130,253,223)
            self.assertIsNone(_same_weak_detail(pulse,rows,model,4393,4))
            self.assertIs(_same_weak_detail(pulse,rows+[word("充值",550,329)],model,4393,4),False)
            self.assertIs(_same_weak_detail(pulse,rows,"OTHER",4393,4),False)
            pulse[615:690,980:1240] = 128
            self.assertIs(_same_weak_detail(pulse,rows,model,4393,4),False)
            for title, rank, fuel in [(model, 4300, 4), ("OTHER", 4393, 4), (model, 4393, 3)]:
                self.assertFalse(_same_weak_detail(f, rows, title, rank, fuel))
            for risk in ("购买", "充值", "¥9", "补充燃油", "其他设备"):
                self.assertFalse(_same_weak_detail(f, rows + [word(risk, 550, 329)], model, 4393, 4))
            dim.return_value = True
            self.assertFalse(_same_weak_detail(f, rows, model, 4393, 4))
            dim.return_value, arrow.return_value = False, False
            self.assertFalse(_same_weak_detail(f, rows, model, 4393, 4))

    def test_clipped_plate_only_resolves_with_a_strong_separate_miniature(self):
        f, rows = details()
        title = "ZENVO AURORA AGIL"
        clipped = [dict(r, text="AURORA AGI") if r["text"] == "AURORA AGIL" else r for r in rows]
        self.assertNotEqual(position_title(clipped), title)
        self.assertNotEqual(position_title(clipped + [word("AURORA AGIL", 96, 182, .51)]), title)
        clipped.append(word("AURORA AGIL", 96, 182))
        self.assertEqual(position_title(clipped), title)
        proof = dict(card=dict(rating=4393, vehicle_title=""), league="精英",
                     detail=dict(touchdrive_on=True, fuel_cur=4, fuel_max=4),
                     car_slot=dict(model=title, league="精英"), initial_detail_title=title,
                     performance=dict(model=title, rating=4393))
        self.assertIsNone(_verify_detail(f, clipped, proof)[0])
        for changed in (dict(league="白银"), dict(initial_detail_title="ZENVO AURORA TUR"),
                        dict(performance=dict(model=title, rating=4394)),
                        dict(card=dict(rating=4394, vehicle_title=title))):
            self.assertEqual(_verify_detail(f, clipped, {**proof, **changed})[0], "position_detail_changed")
        proof["detail"]["fuel_cur"] = 3
        self.assertEqual(_verify_detail(f, clipped, proof)[0], "fuel_changed")

    def test_trial_and_weekend_select_only_the_requested_eligible_slots(self):
        for event in (Event.TRIAL, Event.WEEKEND):
            session = object.__new__(EventSession)
            session.event, session.allow_weak = event, False
            cars = []
            for key, score in (("A", 1000), ("B", 950), ("C", 980)):
                car = SimpleNamespace(title=key, vehicle_id=key, score=score, maximum=1000, fuel=4)
                car.same = lambda other, car=car: other is car
                cars.append(car)
            pages = [[dict(vehicle_id=c.vehicle_id, required_league="小白",
                           box=[210 if i < 2 else (801 if event is Event.TRIAL else 673),
                                195 if i % 2 == 0 else 432, 452, 227]) for i, c in enumerate(cars)]]
            session._survey = lambda row: (None, list(zip(pages[0], cars)), {c.title: c for c in cars})
            session._inspect = lambda c, _, seen=None: c
            session.car_slots = slot_order([2, 3])
            row = {"event_pages": pages}
            self.assertIs(session._choose(row), cars[1])
            self.assertEqual(row["car_slot"], dict(ordinal=2, model="B"))
            cars[1].score = 900
            self.assertIs(session._choose(row), cars[2])
            session.car_slots = slot_order([4])
            with self.assertRaisesRegex(Halt, "event_no_available_car"):
                session._choose(row)
