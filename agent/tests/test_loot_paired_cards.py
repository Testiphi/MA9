"""The shifted card grid can recover an empty loot scan, never a new page."""
import unittest
from unittest.mock import patch

import numpy as np

from ma9_agent.engine.car_picker import CardReader, LootCarPolicy, PolicyAction, ScanSummary
from ma9_agent.vehicle_screen import card_roi, detect_cards, read_page
from ma9_agent.viewport import bind_capture, layout_of_frame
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
                self.assertEqual(detect_cards(frame), [])
                self.assertEqual(read_page(frame, rows, list(self.reader.catalog.values())), [])
                cards = self.reader.read_visible(frame, rows)
                self.assertEqual([(c.score, c.fuel) for c in cards], [(1381, 6), (1476, 6)])
                summary = ScanSummary(0, True, False, False, 0)
                self.assertEqual(LootCarPolicy().decide(cards, summary)[0], PolicyAction.SCROLL_NEXT)

    def test_partial_or_displaced_rows_cannot_supply_a_target(self):
        for opts in (dict(single=True), dict(lower_shift=14), dict(left=0), dict(left=892)):
            with self.subTest(opts=opts):
                frame, rows = _garage(**opts)
                self.assertEqual(self.reader.read_visible(frame, rows), ())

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
                self.assertEqual(self.reader.read_visible(frame, rows), ())

    def test_header_and_spending_guards_are_required(self):
        frame, rows = _garage()
        self.assertEqual(self.reader.read_visible(frame, rows[1:]), ())
        for text in ("确认购买", "30元", "蓝币", "网络中断", "周末对决"):
            with self.subTest(text=text):
                warning = _row(620, 320, 90, 30, text)
                self.assertEqual(self.reader.read_visible(frame, [*rows, warning]), ())
        frame[65:170, 70:340] = 0
        self.assertEqual(self.reader.read_visible(frame, rows), ())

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
        self.assertEqual([(c.title, c.reason) for c in cards], [("KTM X-Bow GTX", "fuel_unverified")])
        self.assertIsNone(cards[0].fuel)
        self.assertIsNone(cards[0].score)
        self.assertFalse(LootCarPolicy().is_eligible(cards[0]))
        for amount in (1, 3, 6):
            meter = _row(cx-354, cy+94, 45, 28, f"{amount}/6")
            rating = _row(cx-358, cy-60, 65, 28, "1,738")
            car, = self.reader.read_visible(frame, [rows[0], meter, rating])
            self.assertEqual((car.fuel, car.capacity, car.score), (amount, 6, 1738))
            self.assertTrue(LootCarPolicy().is_eligible(car))
