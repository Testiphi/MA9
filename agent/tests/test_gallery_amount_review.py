"""Synthetic gallery frames. A disputed OCR amount can only lead to a bounded wait."""
from pathlib import Path
import unittest
import sys
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
from ma9_agent import daily_event_screen as screen, daily_loot
from ma9_agent.screen_risk import risk_words


def word(text="0日0元", score=.33, rect=(915, 325, 36, 30)):
    return dict(text=text, confidence=score, box=list(rect))


class AmountWaitTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.full((720, 1280, 3), (28, 7, 47), np.uint8)
        self.raw = [word()]
        self.session = z = daily_loot.Loot(None, ROOT, ROOT)
        z.frame = self.frame.copy()
        z.rows = self.raw
        z.record, z.tap, z.read = Mock(), Mock(), Mock()
        z.button = Mock(return_value=(362, 650))
        z.gallery = Mock(return_value=True)
        z.current_tickets = Mock(return_value=8)
        badge = patch.object(screen, "selected_zero_gallery", return_value=(271, 155))
        balance = patch.object(daily_loot, "read_balances", return_value=(900, 3000))
        self.badge, self.balance = badge.start(), balance.start()
        self.addCleanup(badge.stop)
        self.addCleanup(balance.stop)
        self.addCleanup(z.tap.assert_not_called)

    def observe(self, *views, edit=None):
        z = self.session
        frames = iter(views)

        def read(_delay):
            z.n += 1
            z.frame = self.frame.copy()
            z.rows = next(frames)
            if edit:
                edit(z)
        z.read.side_effect = read
        z.check_gallery()

    def test_discard_and_require_two_consecutive_new_raw_reads(self):
        self.assertEqual(risk_words(self.raw), ("0元",))
        self.observe([], self.raw, [], [])
        self.assertEqual(self.session.n, 4)
        self.assertEqual(self.raw, [word()])
        self.assertEqual(risk_words(self.raw), ("0元",))
        self.assertEqual([c.args[0] for c in self.session.record.call_args_list],
                         ["gallery_amount_wait", "gallery_amount_cleared"])
        self.session.rows = [word()]
        with self.assertRaises(RuntimeError):
            self.session.check_gallery()
        self.assertEqual(self.session.n, 4)

    def test_no_pair_and_recurrent_amount_never_clear(self):
        with self.assertRaises(RuntimeError):
            self.observe(*([self.raw, []] * 3))
        self.assertEqual(self.session.n, 6)
        self.assertEqual(self.session.record.call_count, 1)

    def test_complete_prices_nearby_digits_and_secondary_warnings_never_retry(self):
        cases = [[word(t, .02)] for t in ("0元", "0円", "50元", "0.00元", "0天3元", "¥0", "0首付0元", "0元0元")]
        cases += [[word(score=c)] for c in (0, .45, .99, float("nan"))]
        cases += [[word(), word(t, .02, (672, 331, 108, 40))] for t in
                  ("购买", "充值", "点券", "蓝币", "断开连接", "￥", "6元", "0元", "支付")]
        cases += [[word(), word("33", .1, (965, 325, 22, 19))],
                  [word(rect=(915, 565, 36, 30))], [word(rect=(915, 325, 80, 30))]]
        for rows in cases:
            with self.subTest(rows=rows):
                self.session.rows = rows
                with self.assertRaises(RuntimeError):
                    self.session.check_gallery()
                self.session.read.assert_not_called()

    def test_light_sharp_or_malformed_patches_cannot_start_review(self):
        for color in ((255, 255, 255), (0, 0, 210), (12, 34, 55)):
            frame = self.frame.copy()
            frame[334:344, 923:934] = color
            with self.subTest(pixel=color):
                self.assertIsNone(screen.disputed_background_amount(frame, self.raw))
        for rect in ((1, 1, 37, 31), (915, 325, -1, 30), (920, 330, 32), (940, 321, 33, True)):
            self.assertFalse(screen.dark_art_patch(self.frame, rect))
        frame = np.full((802, 1280, 3), (27, 6, 53), np.uint8)
        mark = word("0月0元", rect=(804, 410, 36, 33))
        self.assertIs(screen.disputed_background_amount(frame, [mark]), mark)

    def test_changed_wallet_or_controls_veto_before_second_clean_read(self):
        self.balance.side_effect = [(900, 3000), (899, 3000)]
        with self.assertRaises(RuntimeError):
            self.observe([])
        self.assertEqual(self.session.n, 1)

    def test_changed_tickets_veto(self):
        self.session.current_tickets.side_effect = [8, 7]
        with self.assertRaises(RuntimeError):
            self.observe([])

    def test_moved_button_veto(self):
        self.session.button.side_effect = [(362, 650), (385, 650)]
        with self.assertRaises(RuntimeError):
            self.observe([])

    def test_bright_amount_on_second_read_vetoes_even_if_ocr_loses_it(self):
        def edit(z):
            if z.n == 2:
                z.frame[331:337, 920:934] = 245
        with self.assertRaises(RuntimeError):
            self.observe([], [], edit=edit)

    def test_new_purchase_veto_after_one_clean_frame(self):
        with self.assertRaises(RuntimeError):
            self.observe([], [word("购买", .01)])

    def test_missing_zero_or_unrelated_event_never_starts_wait(self):
        self.badge.return_value = None
        with self.assertRaises(RuntimeError):
            self.observe()
        self.session.tape_mode = "other"
        self.badge.return_value = (271, 155)
        with self.assertRaises(RuntimeError):
            self.observe()
        self.session.read.assert_not_called()

    def test_visual_veto_does_not_wait(self):
        with patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=True):
            with self.assertRaises(RuntimeError):
                self.observe()
        self.session.read.assert_not_called()


class DailyLootBgRiskRowsTests(unittest.TestCase):
    def _make_gallery_frame(self):
        frame = np.full((802, 1280, 3), (26, 2, 41), np.uint8)
        # Bright top bar with blue-token icon so modal-dim and currency checks pass
        frame[:56, :] = (70, 50, 40)
        frame[14:46, 650:682] = (235, 130, 20)
        frame[4:52, 1000:1200] = (0, 220, 250)
        return frame

    def _make_gallery_rows(self, ghost=None):
        rows = [
            {"text": "28,054 +", "confidence": 0.94, "box": [700, 16, 101, 27]},
            {"text": "23,705,633+", "confidence": 0.99, "box": [859, 16, 136, 26]},
            {"text": "15小时03分", "confidence": 0.99, "box": [91, 141, 160, 37]},
            {"text": "每日车辆战利品", "confidence": 0.999, "box": [82, 203, 296, 56]},
            {"text": "每日车辆战利品活动规则：使用低一级的车挑战纪录", "confidence": 0.99, "box": [89, 296, 667, 33]},
            {"text": "36天07小时", "confidence": 0.99, "box": [78, 540, 129, 25]},
            {"text": "15天07小时", "confidence": 0.99, "box": [513, 538, 130, 28]},
            {"text": "进入", "confidence": 0.999, "box": [356, 721, 48, 30]},
        ]
        rows.append(ghost if ghost is not None else word("0日0元", 0.33, (1192, 441, 37, 31)))
        return rows

    def test_duplicate_controls_incomplete_wallet_or_repeated_clock_keep_veto(self):
        from ma9_agent.screen_risk import daily_loot_bg_risk_rows
        f=self._make_gallery_frame()
        base=self._make_gallery_rows()
        with patch("ma9_agent.mp_event_screen._back_arrow", return_value=True), \
                patch("ma9_agent.popup_vision.is_modal_top_bar_dimmed", return_value=False), \
                patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=False):
            for text in ("进入", "领取", "确认", "价格", "是否"):
                rows=base+[word(text,.15,(310,688,90,32))]
                self.assertIs(daily_loot_bg_risk_rows(rows,f),rows)
            for index in (0,1,7):
                rows=base[:index]+base[index+1:]
                self.assertIs(daily_loot_bg_risk_rows(rows,f),rows)
            overlap=[dict(w,box=base[5]["box"]) if w is base[6] else w for w in base]
            self.assertIs(daily_loot_bg_risk_rows(overlap,f),overlap)
            with patch("ma9_agent.mp_stats.parse_top_bar_currencies",return_value={}):
                self.assertIs(daily_loot_bg_risk_rows(base,f),base)

    def test_filters_static_dark_maroon_ghost_on_verified_daily_loot_gallery(self):
        from ma9_agent.screen_risk import daily_loot_bg_risk_rows
        frame = self._make_gallery_frame()
        rows = self._make_gallery_rows()
        with patch("ma9_agent.mp_event_screen._back_arrow", return_value=True), \
                patch("ma9_agent.popup_vision.is_modal_top_bar_dimmed", return_value=False), \
                patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=False):
            filtered = daily_loot_bg_risk_rows(rows, frame)
        self.assertEqual(filtered, rows[:-1])
        self.assertEqual(risk_words(filtered), ())

    def test_fails_closed_on_real_prices_bright_pixels_modals_and_missing_proofs(self):
        from ma9_agent.screen_risk import daily_loot_bg_risk_rows
        frame = self._make_gallery_frame()
        base = self._make_gallery_rows()
        with patch("ma9_agent.mp_event_screen._back_arrow", return_value=True), \
                patch("ma9_agent.popup_vision.is_modal_top_bar_dimmed", return_value=False), \
                patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=False):
            for bad_text in ("0元", "6元", "1元", "¥0", "0.00元", "30元", "0首付0元"):
                rows = self._make_gallery_rows(word(bad_text, 0.25, (1192, 441, 37, 31)))
                self.assertIs(daily_loot_bg_risk_rows(rows, frame), rows)
            for extra in ("购买", "充值", "确认", "取消", "蓝币", "断开连接"):
                rows = base + [{"text": extra, "confidence": 0.15, "box": [500, 350, 60, 28]}]
                self.assertIs(daily_loot_bg_risk_rows(rows, frame), rows)
            # Confidence too high
            hi = self._make_gallery_rows(word("0日0元", 0.46, (1192, 441, 37, 31)))
            self.assertIs(daily_loot_bg_risk_rows(hi, frame), hi)
            # Left side box rejected
            left = self._make_gallery_rows(word("0日0元", 0.33, (500, 441, 37, 31)))
            self.assertIs(daily_loot_bg_risk_rows(left, frame), left)
            # Bright / green / blue pixel in ghost patch rejected
            for color in ((255, 255, 255), (20, 35, 20), (75, 2, 41), (26, 2, 120)):
                im = frame.copy()
                im[450:456, 1200:1206] = color
                self.assertIs(daily_loot_bg_risk_rows(base, im), base)
            # Missing title or rule text or clocks rejected
            no_title = [r for r in base if r["text"] != "每日车辆战利品"]
            self.assertIs(daily_loot_bg_risk_rows(no_title, frame), no_title)
            no_rules = [r for r in base if "活动规则" not in r["text"]]
            self.assertIs(daily_loot_bg_risk_rows(no_rules, frame), no_rules)
            one_clock = [r for r in base if r["text"] != "15天07小时"]
            self.assertIs(daily_loot_bg_risk_rows(one_clock, frame), one_clock)
        # Missing back arrow or dimmed top bar or forbidden purchase visual rejected
        with patch("ma9_agent.mp_event_screen._back_arrow", return_value=False), \
                patch("ma9_agent.popup_vision.is_modal_top_bar_dimmed", return_value=False), \
                patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=False):
            self.assertIs(daily_loot_bg_risk_rows(base, frame), base)
        with patch("ma9_agent.mp_event_screen._back_arrow", return_value=True), \
                patch("ma9_agent.popup_vision.is_modal_top_bar_dimmed", return_value=True), \
                patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=False):
            self.assertIs(daily_loot_bg_risk_rows(base, frame), base)
        with patch("ma9_agent.mp_event_screen._back_arrow", return_value=True), \
                patch("ma9_agent.popup_vision.is_modal_top_bar_dimmed", return_value=False), \
                patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=True):
            self.assertIs(daily_loot_bg_risk_rows(base, frame), base)
