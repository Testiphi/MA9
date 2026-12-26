"""Unit tests for fail-closed Daily Start button label verification (``daily_start_label.py``)."""
from __future__ import annotations

import unittest

from ma9_agent.daily_event_screen import verified_start_rows as screen_verified_start_rows
from ma9_agent.daily_start_label import verified_start_rows
from ma9_agent.viewport import ViewportLayout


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


if __name__ == "__main__":
    unittest.main()
