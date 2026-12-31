"""The shifted card grid can recover an empty loot scan, never a new page."""
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent.engine.car_picker import CardReader, CarPicker, LootCarPolicy, PolicyAction, ScanSummary, PickerResult, PickerStatus
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.vehicle_screen import card_roi, detect_cards, read_page
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame
from test_ultrawide_cutout_loot import ROOT, _row, _stamp_template


def _garage(*, left=96, width=465, lower_shift=0, single=False, shift_y=0):
    frame = np.full((720, 1280, 3), (54, 26, 4), np.uint8)
    frame[:48, :58] = 255
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y:y+4, x:x+4] = 0
    _stamp_template(frame, "daily_loot/garage.png", 200, 119)
    rows = [_row(100, 81, 131, 35, "车辆选择")]
    for i, (score, title) in enumerate(((1381, "Mitsubishi Lancer Evolution"), (1476, "BMW Z4 LCI E89"))):
        if i and single:
            break
        x, y = left + i*lower_shift, 195 + 242*i + shift_y
        box = x, y, width, (width + 1)//2
        frame[y:y+box[3], x:x+width] = (20, 152, 226)
        frame[y+100:y+130, x+145:x+213] = (60, 48, 39)
        frame[y+190:y+220, x+12:x+88] = (20, 220, 180)
        rows.extend((_row(*card_roi(box, 24, 34, 69, 31), str(score)),
                     _row(*card_roi(box, 30, 183, 45, 35), "6/6"),
                     _row(*card_roi(box, 309, 133, 125, 20), title)))
    return frame, rows


class LootPairedCardsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = CardReader(ROOT, grade_filter="D", use_loot_templates=True)

    def test_two_complete_rows_recover_only_the_loot_reader_and_keep_seeking_ktm(self):
        for width, dy in ((465, 0), (466, 1), (464, 2)):
            with self.subTest(width=width, dy=dy):
                frame, rows = _garage(width=width, shift_y=dy)
                self.assertEqual(len(detect_cards(frame)), 2)
                self.assertEqual(len(read_page(frame, rows, list(self.reader.catalog.values()))), 2)
                cards = self.reader.read_visible(frame, rows)
                self.assertEqual([(c.score, c.fuel) for c in cards], [(1381, 6), (1476, 6)])
                summary = ScanSummary(0, True, False, False, 0)
                self.assertEqual(LootCarPolicy().decide(cards, summary)[0], PolicyAction.SCROLL_NEXT)

    def test_partial_or_displaced_rows_cannot_supply_a_target(self):
        for opts in (dict(left=0), dict(left=892)):
            with self.subTest(opts=opts):
                frame, rows = _garage(**opts)
                self.assertEqual(self.reader.read_visible(frame, rows), ())

    def test_low_contrast_columns_use_the_measured_rows_on_phone_and_tablet(self):
        for width, height, upper, lower, h in ((1600, 720, 216, 454, 218), (1280, 802, 226, 477, 242)):
            with self.subTest(size=(width, height)):
                frame, _ = capture_canvas(np.full((height, width, 3), (54, 26, 4), np.uint8),
                                          safe_inset_left=64 if width == 1600 else 0)
                rows = [_row(108, 80, 140, 34, "车辆选择"), _row(109, 130, 220, 32, "选择参与此赛事的车辆")]
                for y in (upper, lower):
                    box = (300, y, 2*h, h)
                    frame[y:y+h, 300:300+2*h] = (56, 61, 33)
                    frame[y+h//2:y+h//2+23, 455:511] = 145
                    x0, y0, w0, h0 = card_roi(box, 8, 182, 89, 37)
                    frame[y0:y0+h0, x0:x0+w0] = (20, 220, 180)
                    rows.extend((_row(*card_roi(box, 24, 34, 69, 31), "1,738"),
                                 _row(*card_roi(box, 30, 183, 45, 35), "6/6"),
                                 _row(*card_roi(box, 309, 133, 125, 20), "KTM X-Bow GTX")))
                self.assertEqual(detect_cards(frame), [])
                self.assertEqual(read_page(frame, rows, list(self.reader.catalog.values())), [])
                found = self.reader.read_visible(frame, rows)
                self.assertEqual([c.box for c in found], [(300, y, 2*h, h) for y in (upper, lower)])
                self.assertTrue(all(c.playable and c.fuel == 6 and c.score == 1738 for c in found))
                self.assertFalse(self.reader.read_visible(frame, rows + [_row(510, 306, 130, 46, "确认购买")]))

                # Paired recovery must fail closed when the lower row disappears
                # or shifts independently of the upper row.
                for shift in (None, 14):
                    broken = frame.copy()
                    broken[lower:] = (54, 26, 4)
                    if shift:
                        broken[lower:, shift:] = frame[lower:, :-shift]
                    self.assertEqual(self.reader.read_visible(broken, rows), ())

    def test_arrival_frame_repairs_only_the_priority_score_before_any_swipe(self):
        frame, rows = _garage()
        rows = [dict(r, text="KTM X-Bow GTX") if r["text"].startswith("Mitsubishi") else r for r in rows
                if r["text"] != "1381" and not r["text"].startswith("BMW")]
        box = (96, 195, 465, 233)
        for i in range(3):
            x, y, w, h = card_roi(box, 12+19*i, 13, 11, 11)
            frame[y:y+h, x:x+w] = (20, 230, 245)
        score_area = card_roi(box, 24, 34, 69, 31)
        read_line = Mock(return_value=[_row(*score_area, "1,738")])
        retry = Mock(side_effect=AssertionError("unexpected secondary card or name retry"))
        seen = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT).read(Observation(1, .1, frame, tuple(rows)))
        self.assertEqual(seen.page, "loot_garage")
        gateway = Mock()
        gateway.tracker.last = seen
        picker = CarPicker(gateway, Mock(), self.reader, Mock(garage_pages={"loot_garage"}), LootCarPolicy(), tap_fn=Mock(),
                           read_line=read_line, reread_roi=retry)
        with patch.object(picker, "_reconfirm_and_tap_card", return_value=True) as confirm, \
                patch.object(picker, "_confirm_detail_landing", return_value="ready"):
            self.assertEqual(picker._visible_priority(None), "ready")
        self.assertEqual(confirm.call_args.args[1].score, 1738)
        read_line.assert_called_once_with(score_area)
        retry.assert_not_called()
        read_line.reset_mock()
        fast = self.reader.read_visible(frame, rows, read_line=read_line, reread_roi=retry)
        self.assertTrue(LootCarPolicy().preferred(fast[0]))
        read_line.assert_called_once_with(score_area)
        retry.assert_not_called()
        impossible = self.reader.read_visible(frame, rows, read_line=lambda _: [_row(*score_area, "2,500")])
        self.assertFalse(LootCarPolicy().is_eligible(impossible[0]))

        # Y700 can lose just the fraction on the fully visible KTM. Recover
        # it before requesting names or numbers on partially visible cards.
        fuel_area = card_roi(box, 30, 183, 45, 35)
        missing = [r for r in rows if r["text"] != "6/6"] + [_row(*score_area, "1,738")]
        fuel = Mock(return_value=[_row(*fuel_area, "6/6")])
        repaired = self.reader.read_visible(frame, missing, read_line=fuel, reread_roi=retry)
        fuel.assert_called_once_with(fuel_area)
        retry.assert_not_called()
        self.assertTrue(LootCarPolicy().preferred(repaired[0]))
        self.assertEqual((repaired[0].fuel, repaired[0].capacity), (6, 6))

    def test_origin_arrival_survives_reset_only_while_the_cards_are_stationary(self):
        from engine_kit import VirtualClock
        from ma9_agent.engine.car_picker import GarageScrollDriver
        from ma9_agent.engine.gateway import Gateway, Observer

        frame, rows = _garage()
        clock = VirtualClock()
        catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
        observer = Observer(lambda: frame.copy(), lambda _: rows, catalog, clock, lambda: False)
        gateway = Gateway(observer, self.fail, None)
        scroller = GarageScrollDriver(gateway, clock, self.fail, garage_pages=frozenset({"loot_garage"}),
                                      origin_detector=lambda _: True)
        arrival = gateway.look(force_full=True)
        gateway.tracker.reset()
        seen, at_origin = scroller.ensure_origin(arrival=arrival)
        self.assertTrue(at_origin)
        self.assertIs(seen, arrival)
        self.assertEqual(observer.full_ocr_calls, 1)
        frame, rows = _garage(left=368)
        fresh, _ = scroller.ensure_origin(arrival=arrival)
        self.assertIsNot(fresh, arrival)
        self.assertEqual(observer.full_ocr_calls, 2)

    def test_recheck_searches_for_duplicates_but_confines_other_models_to_the_target(self):
        from ma9_agent.engine.car_picker import card_reader as cr

        frame, _ = capture_canvas(np.full((720, 1600, 3), (54, 26, 4), np.uint8), safe_inset_left=78)
        grid = [(x, y, 430, 218) for y in (216, 454) for x in (182, 623, 1064)]
        box = grid[4]
        frame[644:670, 635:710] = (20, 224, 196)
        _stamp_template(frame, "daily_loot/ktm.png", 979, 540, .92)
        rows = [_row(*card_roi(box, 24, 34, 69, 31), "1,738"),
                _row(*card_roi(box, 30, 183, 45, 35), "6/6"),
                _row(*card_roi(box, 309, 133, 125, 20), "KTM X-Bow GTX")]
        with patch.object(cr, "detect_cards", return_value=grid), \
                patch.object(cr, "template_peak", wraps=cr.template_peak) as matches:
            cards = self.reader.read_visible(frame, rows)
            chosen = next(c for c in cards if c.box == box)
            self.assertTrue(chosen.playable)
            self.assertEqual(matches.call_count, 24)
            matches.reset_mock()
            self.assertEqual(self.reader.read_visible(frame.copy(), rows, recheck=chosen), (chosen,))
            self.assertEqual(matches.call_count, 9)
            self.assertEqual(sum(c.args[2] == "ktm" for c in matches.call_args_list), 6)
            # The new camera frame must identify the same car. Its old identity
            # is only a search hint, never an excuse to ignore a changed card.
            changed = frame.copy()
            _stamp_template(changed, "daily_loot/leaf.png", 979, 540, .92)
            self.assertEqual(self.reader.read_visible(changed, rows, recheck=chosen), ())
            duplicate = frame.copy()
            _stamp_template(duplicate, "daily_loot/ktm.png", 538, 540, .92)
            self.assertEqual(self.reader.read_visible(duplicate, rows, recheck=chosen), ())
            locked = [*rows, _row(700, 542, 110, 36, "尚未解锁")]
            self.assertFalse(any(c.playable for c in self.reader.read_visible(frame, locked, recheck=chosen)))
            matches.reset_mock()
            shifted = replace(chosen, box=(box[0]+1, *box[1:]))
            self.assertEqual(self.reader.read_visible(frame, rows, recheck=shifted), cards)
            self.assertEqual(matches.call_count, 24)

    def test_chart_reset_does_not_rewind_past_ktm_or_skip_the_fresh_recheck(self):
        from engine_kit import VirtualClock
        from ma9_agent.engine.car_picker import GarageScrollDriver
        from ma9_agent.engine.gateway import Gateway, Observer

        frame, rows = _garage(left=368)
        rows = [dict(r, text="KTM X-Bow GTX") if r["text"].startswith("Mitsubishi")
                else dict(r, text="1,738") if r["text"] == "1381" else r for r in rows]
        for i in range(3):
            x, y, w, h = card_roi((368, 195, 465, 233), 12+19*i, 13, 11, 11)
            frame[y:y+h, x:x+w] = (20, 230, 245)
        clock = VirtualClock()
        catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
        observer = Observer(lambda: frame.copy(), lambda _: rows, catalog, clock, lambda: False)
        gateway = Gateway(observer, self.fail, None)
        swipe = Mock(side_effect=AssertionError("rewound past the visible priority car"))
        scroller = GarageScrollDriver(gateway, clock, swipe, garage_pages=frozenset({"loot_garage"}))
        self.assertFalse(scroller.at_origin(frame))
        tap = Mock(return_value=True)
        picker = CarPicker(gateway, clock, self.reader, scroller, LootCarPolicy(), tap_fn=tap)
        gateway.tracker.reset()
        with patch.object(picker, "_confirm_detail_landing", return_value=PickerResult(PickerStatus.READY)):
            self.assertEqual(picker._scan(None).status, PickerStatus.READY)
        self.assertEqual(observer.full_ocr_calls, 2)
        tap.assert_called_once()
        swipe.assert_not_called()
        # The chart may retain the arrival for discovery, but after the reset
        # it may never reuse it as the independent tap check.
        arrival = gateway.look(force_full=True)
        gateway.tracker.reset()
        tap.reset_mock()
        before = observer.full_ocr_calls
        with patch.object(picker, "_confirm_detail_landing", return_value=PickerResult(PickerStatus.READY)):
            self.assertEqual(picker._scan(None, arrival).status, PickerStatus.READY)
        self.assertEqual(observer.full_ocr_calls, before + 1)
        tap.assert_called_once()
        swipe.assert_not_called()
        tap.reset_mock()
        observer._recognize = lambda _: [*rows, _row(580, 555, 140, 39, "确认购买")]
        self.assertIsNone(picker._visible_priority(None, arrival))
        tap.assert_not_called()

    def test_occlusion_and_blank_panels_fail_closed(self):
        for kind in ("overlay", "missing_edge", "flat_body", "no_score"):
            with self.subTest(kind=kind):
                frame, rows = _garage()
                if kind == "overlay":
                    bind_capture(frame, layout=layout_of_frame(frame), overlay=(222, 295, 340, 381))
                elif kind == "missing_edge":
                    frame[270:322, 90:110] = 15
                elif kind == "flat_body":
                    frame[260:346, 220:336] = 18
                else:
                    rows = [r for r in rows if not r["text"].isdigit()]
                cards = self.reader.read_visible(frame, rows)
                # Recovery by the independent grid reader is allowed. Never authorize
                # a blind priority tap based solely on the recovered rectangles.
                self.assertFalse(any(LootCarPolicy().preferred(c) for c in cards))
                summary = ScanSummary(0, True, False, False, 0)
                self.assertEqual(LootCarPolicy().decide(cards, summary)[0], PolicyAction.SCROLL_NEXT)
                if kind == "no_score":
                    self.assertTrue(all(c.score is None for c in cards))

    def test_header_and_spending_guards_are_required(self):
        frame, rows = _garage()
        catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)

        def blocked(words):
            seen = catalog.read(Observation(1, .1, frame, tuple(words)))
            self.assertNotEqual(seen.page, "loot_garage")
            self.assertNotIn("选车", seen.read.controls)

        blocked(rows[1:])
        for text in ("确认购买", "30元", "蓝币", "网络中断", "周末对决"):
            with self.subTest(text=text):
                warning = _row(620, 320, 90, 30, text)
                blocked([*rows, warning])
        frame[65:170, 70:340] = 0
        blocked(rows)

    def test_specialized_template_keeps_priority_over_the_alternate_grid(self):
        frame, rows = _garage()
        cx, cy = 480, 532
        _stamp_template(frame, "daily_loot/ktm.png", cx, cy)
        frame[cy+95:cy+128, cx-390:cx-291] = (20, 220, 180)
        for i in range(3):
            sx = cx - 367 + 20*i
            frame[cy-78:cy-69, sx-5:sx+6] = (35, 225, 240)
        with patch("ma9_agent.vehicle_screen._paired_loot_boxes", side_effect=AssertionError("unexpected retry")):
            cards = self.reader.read_visible(frame, rows[:1])
        cards = [c for c in cards if c.title]
        self.assertEqual([(c.title, c.reason) for c in cards], [("KTM X-Bow GTX", "fuel_unverified")])
        self.assertIsNone(cards[0].fuel)
        self.assertIsNone(cards[0].score)
        self.assertFalse(LootCarPolicy().is_eligible(cards[0]))
        for amount in (1, 3, 6):
            meter = _row(cx-354, cy+94, 45, 28, f"{amount}/6")
            rating = _row(cx-358, cy-60, 65, 28, "1,738")
            car, = [c for c in self.reader.read_visible(frame, [rows[0], meter, rating]) if c.title]
            self.assertEqual((car.fuel, car.capacity, car.score), (amount, 6, 1738))
            self.assertTrue(LootCarPolicy().is_eligible(car))
