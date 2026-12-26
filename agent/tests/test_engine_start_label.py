"""Unit tests for fail-closed Daily Start button, ticket meter noise, and italic fuel helpers."""
from __future__ import annotations

from pathlib import Path
import unittest

import cv2
import numpy as np

from ma9_agent import daily_event_screen as screen
from ma9_agent.daily_event_screen import verified_start_rows as screen_verified_start_rows
from ma9_agent.daily_start_label import is_ticket_icon_noise, verified_start_rows
from ma9_agent.detail_fuel_italic import detail_fuel_or_italic_rows
from ma9_agent.mp_classic_screen import MPDetailStatus
from ma9_agent.viewport import ViewportLayout

IMAGES = Path(__file__).resolve().parents[2] / "assets/resource/image/daily_events"


def _y700_layout() -> ViewportLayout:
    return ViewportLayout(1280, 802, 1280, 802, 0, 1280)


def _hd_layout() -> ViewportLayout:
    return ViewportLayout(1280, 720, 1280, 720, 0, 1280)


def _row(text: str, box: list[int], conf: float = 0.96) -> dict:
    return {"text": text, "box": box, "confidence": conf}


class DailyStartLabelTests(unittest.TestCase):
    def test_merged_and_real_y700_split_ticket_labels_pass_and_strip_digit(self):
        layout = _y700_layout()
        outside = _row("TOUCHDRIVE", [818, 695, 139, 26], 1.0)

        # 1) Single merged box: 开始今2
        out = verified_start_rows(layout, [outside, _row("开始今2", [1048, 704, 120, 49], 0.84)], 2)
        self.assertIsNotNone(out)
        self.assertEqual([r["text"] for r in out], ["TOUCHDRIVE", "开始"])

        # 2) Real Y700 split pair (09:19:23): 开始今 + 2
        rows_split_pair = [
            outside,
            _row("开始今", [1048, 708, 106, 42], 0.96),
            _row("2", [1137, 715, 23, 26], 0.98),
        ]
        out_pair = verified_start_rows(layout, rows_split_pair, 2)
        self.assertIsNotNone(out_pair)
        self.assertEqual([r["text"] for r in out_pair], ["TOUCHDRIVE", "开始"])
        self.assertEqual(screen_verified_start_rows(layout, rows_split_pair, 2), out_pair)

        # 3) Real Y700 split with misread single-char ticket icon between 开始 and 2 (09:19:19)
        rows_split_icon = [
            outside,
            _row("开始", [1050, 711, 63, 34], 1.0),
            _row("Y", [1100, 702, 49, 51], 0.42),
            _row("2", [1146, 719, 11, 16], 0.55),
        ]
        out_icon = verified_start_rows(layout, rows_split_icon, 2)
        self.assertIsNotNone(out_icon)
        self.assertEqual([r["text"] for r in out_icon], ["TOUCHDRIVE", "开始", "Y"])

        # 4) 16:9 1-ticket split pair: 开始 + 1
        out_one = verified_start_rows(
            _hd_layout(),
            [_row("开始", [1050, 628, 62, 34], 0.99), _row("1", [1134, 634, 16, 22], 0.92)],
            1,
        )
        self.assertIsNotNone(out_one)
        self.assertEqual([r["text"] for r in out_one], ["开始"])

    def test_spending_prices_currency_glyphs_and_wrong_digits_100_percent_vetoed(self):
        layout = _y700_layout()
        cases = (
            ("dollar_99", 2, [_row("开始", [1050, 711, 63, 34]), _row("$99", [1120, 715, 42, 26])]),
            ("yen_30", 2, [_row("开始", [1050, 711, 63, 34]), _row("¥30", [1120, 715, 42, 26])]),
            ("split_dollar_and_2", 2, [
                _row("开始", [1050, 711, 63, 34]), _row("$", [1114, 715, 16, 24]), _row("2", [1137, 715, 20, 24])
            ]),
            ("blue_token_and_2", 2, [
                _row("开始", [1050, 711, 63, 34]), _row("蓝币", [1102, 715, 34, 24]), _row("2", [1140, 715, 20, 24])
            ]),
            ("buy_and_2", 2, [
                _row("开始", [1050, 711, 63, 34]), _row("购买", [1102, 715, 34, 24]), _row("2", [1140, 715, 20, 24])
            ]),
            ("pay_and_2", 2, [
                _row("开始", [1050, 711, 63, 34]), _row("PAY", [1102, 715, 34, 24]), _row("2", [1140, 715, 20, 24])
            ]),
            ("skip_and_2", 2, [
                _row("开始", [1050, 711, 63, 34]), _row("跳过", [1102, 715, 34, 24]), _row("2", [1140, 715, 20, 24])
            ]),
            ("wrong_split_digit_1", 2, [_row("开始今", [1048, 708, 106, 42]), _row("1", [1137, 715, 23, 26])]),
            ("wrong_merged_digit_1", 2, [_row("开始今1", [1048, 704, 120, 49])]),
            ("multi_digit_20", 2, [_row("开始今", [1048, 708, 106, 42]), _row("20", [1135, 715, 30, 26])]),
            ("multi_digit_99", 2, [_row("开始", [1050, 711, 63, 34]), _row("99", [1135, 715, 30, 26])]),
            ("two_split_digits", 2, [
                _row("开始", [1050, 711, 63, 34]), _row("2", [1124, 715, 16, 24]), _row("2", [1144, 715, 16, 24])
            ]),
            ("merged_plus_extra_digit", 2, [_row("开始今2", [1048, 708, 106, 42]), _row("2", [1158, 715, 16, 24])]),
            ("zero_cost_split_reject", 0, [_row("开始", [1050, 711, 63, 34]), _row("0", [1137, 715, 20, 24])]),
            ("zero_cost_digit2_reject", 0, [_row("开始", [1050, 711, 63, 34]), _row("2", [1137, 715, 20, 24])]),
            ("digit_left_of_start", 2, [_row("2", [1040, 715, 16, 24]), _row("开始", [1070, 711, 63, 34])]),
            ("digit_wrong_row", 2, [_row("开始", [1050, 700, 63, 24]), _row("2", [1137, 744, 16, 20])]),
            ("low_conf_digit", 2, [_row("开始今", [1048, 708, 106, 42]), _row("2", [1137, 715, 23, 26], 0.35)]),
            ("arbitrary_word_between", 2, [
                _row("开始", [1050, 711, 63, 34]), _row("FREE", [1096, 715, 36, 22]), _row("2", [1140, 715, 18, 22])
            ]),
            ("cost_out_of_range", 5, [_row("开始", [1050, 711, 63, 34])]),
        )
        for name, cost, rows in cases:
            with self.subTest(case=name):
                self.assertIsNone(verified_start_rows(layout, rows, cost), name)

    def test_italic_fuel_718_ignores_regen_timer_caption_above_fuel_roi(self):
        frame = np.full((802, 1280, 3), 18, dtype=np.uint8)
        # Yellow fuel can to the left of [504, 729, 56, 31]
        frame[729:758, 472:498] = (20, 200, 220)
        # Bright white numerator '7'
        frame[731:755, 508:520] = (240, 240, 240)
        # Right-slanted yellow/white '/' (top shifts >= 5px right of bottom)
        for dy in range(24):
            sx = 534 - dy // 3
            frame[731 + dy, sx:sx + 3] = (40, 220, 235)
        # Bright yellow denominator '8'
        frame[731:755, 542:556] = (40, 220, 235)

        det = MPDetailStatus(True, "开始", False, None, None, None, True, False)
        rows = [
            _row("16分39秒后补充", [500, 689, 128, 23], 0.998),
            _row("718", [504, 729, 56, 31], 0.91),
            _row("开始今2", [1048, 704, 120, 49], 0.95),
        ]
        found = detail_fuel_or_italic_rows(
            frame, rows, det, lambda _roi: [_row("718", [504, 729, 56, 31], 0.92)]
        )
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["text"], "7/8")

        # Competing digit inside FUEL_READ_ROI itself still vetoes.
        found_bad = detail_fuel_or_italic_rows(
            frame,
            [*rows, _row("9", [570, 732, 16, 22], 0.88)],
            det,
            lambda _roi: [_row("718", [504, 729, 56, 31], 0.92)],
        )
        self.assertEqual(found_bad, [])

    def test_y700_scaled_ticket_icon_and_pass_star_noise_require_verified_lines(self):
        # Build Y700 1280x802 frame with 1.1139x scaled ticket icon (template score ~0.93-0.95, below 0.96)
        frame = np.full((802, 1280, 3), 14, dtype=np.uint8)
        tpl = screen._template(IMAGES, "tickets")
        scaled = cv2.resize(tpl, (round(tpl.shape[1] * 1.1139), round(tpl.shape[0] * 1.1139)))
        ix, iy = 1106, 109
        sh, sw = scaled.shape[:2]
        frame[iy - sh // 2:iy - sh // 2 + sh, ix - sw // 2:ix - sw // 2 + sw] = scaled
        # Green '+' right of 8/10+ so meter_fields succeeds
        frame[109:111, ix + 100:ix + 120] = (0, 235, 185)
        frame[100:120, ix + 109:ix + 111] = (0, 235, 185)
        fields = screen.meter_fields(frame, (ix, iy))
        self.assertIsNotNone(fields)

        def read_line(roi):
            if roi == fields[0]:
                return [_row("8/10+", list(roi), 0.99)]
            if roi == fields[1]:
                return [_row("8/10", list(roi), 0.99)]
            return []

        # Ticket icon OCR'd as low-conf '2' -> verified via double read_line as 8!
        rows_icon = [_row("2", [1084, 89, 41, 40], 0.10), _row("8/10+", [1128, 93, 110, 33], 0.99)]
        self.assertEqual(screen.tickets(frame, rows_icon, IMAGES, False, read_line=read_line), 8)

        # Pass gold-star badge strictly left of icon at conf=0.07 -> allowed by is_ticket_icon_noise,
        # while higher conf (>=0.25) or digit inside fraction field is strictly rejected!
        self.assertTrue(is_ticket_icon_noise((1078, 196), ((1100, 180, 105, 32),), _row("1", [1029, 192, 20, 16], 0.07), "1"))
        self.assertFalse(is_ticket_icon_noise((1078, 196), ((1100, 180, 105, 32),), _row("1", [1029, 192, 20, 16], 0.30), "1"))
        self.assertFalse(is_ticket_icon_noise((1078, 196), ((1100, 180, 105, 32),), _row("6", [1102, 192, 20, 16], 0.04), "6"))
        self.assertFalse(is_ticket_icon_noise((1078, 196), ((1100, 180, 105, 32),), _row("$", [1029, 192, 20, 16], 0.05), "$"))


if __name__ == "__main__":
    unittest.main()
