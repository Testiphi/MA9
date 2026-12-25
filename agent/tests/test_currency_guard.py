"""Offline unit tests for hard blue-token / currency spending guards."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.currency_guard import (
    GAUNTLET_REFRESH_ROIS_720P,
    PURCHASE_MODAL_COORDS_720P,
    PURCHASE_MODAL_ROIS_720P,
    SpendDecisionStatus,
    evaluate_purchase_popup,
    evaluate_refill_modal,
    has_blue_token_pixels,
    inspect_gauntlet_refresh_button,
    inspect_gauntlet_refresh_confirm_modal,
    is_forbidden_purchase_visual,
    is_pass_full_free_refill_label,
    is_safe_settlement_button,
    is_strictly_safe_free_label,
    is_watch_ad_label,
)


def _blank_bgr(h: int = 720, w: int = 1280) -> np.ndarray:
    return np.zeros((h, w, 3), dtype=np.uint8)


def _paint_rgb_rect(bgr: np.ndarray, roi: tuple[int, int, int, int], rgb: tuple[int, int, int]) -> None:
    x, y, w, h = roi
    bgr[y : y + h, x : x + w] = (rgb[2], rgb[1], rgb[0])


def _synthetic_spend_modal_bgr() -> np.ndarray:
    img = _blank_bgr()
    # Dark outer backdrop + top-left dim
    img[:, :] = (40, 20, 15)  # BGR -> RGB(15,20,40)
    # Bright top white rule at y=155
    img[153:158, 180:1100] = (230, 230, 230)
    # Dark navy header band at y=187
    img[175:210, 180:1100] = (60, 35, 25)
    # Blue lateral border at x=150 & x=1129, y=336
    img[320:360, 145:160] = (190, 90, 30)  # RGB(30,90,190)
    img[320:360, 1120:1135] = (190, 90, 30)
    # Dark blue modal interior at x=192 & x=1084, y=336
    img[320:360, 185:210] = (80, 50, 35)
    img[320:360, 1070:1100] = (80, 50, 35)
    # Pure white left Cancel button (302,518)..(576,586)
    img[510:595, 295:585] = (250, 250, 250)
    # Bright lime right confirm button (705,518)..(979,586) -> RGB(200,245,40)
    img[510:595, 695:985] = (40, 245, 200)
    return img


class CurrencyGuardPixelTest(unittest.TestCase):
    def test_trade_symbol_geometry_is_measured_at_both_canvas_heights(self):
        from ma9_agent.currency_guard import red_trade_icon
        import numpy as np
        for h in (720, 802):
            f = np.zeros((h, 1280, 3), np.uint8)
            top = 517+(h-720)//2
            red = (55,30,240)
            stamp = f[top+1:top+19,621:639]
            stamp[:] = red
            stamp[4:6,4:15] = stamp[6:15,8:11] = 0
            self.assertEqual(red_trade_icon(f,640,top,[1.]), 630)
            self.assertIsNone(red_trade_icon(f,654,top,[1.]))
            self.assertIsNone(red_trade_icon(f,640,top+4,[1.]))
            stamp[:] = red
            self.assertIsNone(red_trade_icon(f,640,top,[1.]))
            stamp[:] = (220,100,20)
            stamp[4:6,4:15] = stamp[6:15,8:11] = 0
            self.assertIsNone(red_trade_icon(f,640,top,[1.]))

    def test_trade_hollow_t_requires_complete_rim_cap_and_stem(self):
        from ma9_agent.currency_guard import _hollow_trade_center
        import numpy as np
        symbol = np.zeros((23,50),np.uint8)
        symbol[1:19,27:45] = 255
        symbol[5:7,31:42] = 0
        symbol[7:16,35:38] = 0
        self.assertEqual(_hollow_trade_center(symbol),(36,10))
        for fault in ("wrong_stem","open","split","extra_hole","solid","plus","other_icon"):
            bad = symbol.copy()
            if fault == "wrong_stem":
                bad[7:16,35:38] = 255
                bad[7:16,31:34] = 0
            if fault == "open":
                bad[:7,35] = 0
            if fault == "split":
                bad[8,35:38] = 255
            if fault == "extra_hole":
                bad[12,29] = 0
            if fault == "solid":
                bad[1:19,27:45] = 255
            if fault == "plus":
                bad[2:5,35:38] = 0
            if fault == "other_icon":
                bad[5:13,1:8] = 255
            self.assertIsNone(_hollow_trade_center(bad), fault)

    def test_blue_token_pixel_detection_and_noise_rejection(self) -> None:
        img = _blank_bgr()
        roi = GAUNTLET_REFRESH_ROIS_720P["refresh_blue_scan"]
        detected, hits = has_blue_token_pixels(img, roi)
        self.assertFalse(detected)
        self.assertEqual(hits, 0)

        # Paint gold coins (RGB 240, 190, 30) -> must not trigger blue token
        _paint_rgb_rect(img, (roi[0] + 10, roi[1] + 5, 40, 25), (240, 190, 30))
        detected, hits = has_blue_token_pixels(img, roi)
        self.assertFalse(detected)

        # Single stray blue pixel -> below min_hits=2
        img[roi[1], roi[0]] = (220, 120, 20)
        detected, hits = has_blue_token_pixels(img, roi, min_hits=2)
        self.assertFalse(detected)
        self.assertEqual(hits, 1)

        # Real blue-token icon patch (RGB 30, 130, 225)
        _paint_rgb_rect(img, (roi[0] + 60, roi[1] + 5, 25, 25), (30, 130, 225))
        detected, hits = has_blue_token_pixels(img, roi, min_hits=2)
        self.assertTrue(detected)
        self.assertGreaterEqual(hits, 4)

        # Also works on 1920x1080 frames via canonical normalization
        img_1080 = np.zeros((1080, 1920, 3), dtype=np.uint8)
        img_1080[190:230, 1400:1450] = (220, 120, 25)
        detected_1080, _ = has_blue_token_pixels(img_1080, roi)
        self.assertTrue(detected_1080)

    def test_forbidden_purchase_visual_detector(self) -> None:
        self.assertFalse(is_forbidden_purchase_visual(_blank_bgr()))
        self.assertTrue(is_forbidden_purchase_visual(_synthetic_spend_modal_bgr()))


class PurchasePopupGuardTest(unittest.TestCase):
    def test_blocks_cn_and_en_blue_token_purchase_and_picks_cancel(self) -> None:
        v_cn = evaluate_purchase_popup("确认购买", "是否消耗 50 蓝币立即补充？", "取消", "50")
        self.assertFalse(v_cn.allowed)
        self.assertEqual(v_cn.status, SpendDecisionStatus.BLOCKED_BLUE_TOKEN)
        self.assertEqual(v_cn.action, "click_cancel")
        self.assertEqual(v_cn.safe_dismiss_target, PURCHASE_MODAL_COORDS_720P["cancel"])

        v_en = evaluate_purchase_popup("PURCHASE", "Buy more tickets using blue tokens?", "CANCEL", "25")
        self.assertFalse(v_en.allowed)
        self.assertEqual(v_en.status, SpendDecisionStatus.BLOCKED_BLUE_TOKEN)
        self.assertEqual(v_en.action, "click_cancel")

    def test_blocks_real_money_and_numeric_price_button(self) -> None:
        v_cash = evaluate_purchase_popup("超值礼包", "限时优惠", "取消", "￥30")
        self.assertFalse(v_cash.allowed)
        self.assertEqual(v_cash.status, SpendDecisionStatus.BLOCKED_REAL_MONEY)
        self.assertEqual(v_cash.detected_currency, "real_money")

        v_price = evaluate_purchase_popup("确认", "加速完成", "", "150")
        self.assertFalse(v_price.allowed)
        self.assertEqual(v_price.status, SpendDecisionStatus.BLOCKED_PRICE_BUTTON)
        self.assertEqual(v_price.action, "click_close_x_or_abort")

    def test_blocks_when_right_button_has_blue_token_pixels(self) -> None:
        img = _synthetic_spend_modal_bgr()
        rx, ry, rw, rh = PURCHASE_MODAL_ROIS_720P["right_btn"]
        _paint_rgb_rect(img, (rx + 20, ry + 20, 30, 30), (20, 125, 230))
        v = evaluate_purchase_popup("", "", "取消", "", frame=img)
        self.assertFalse(v.allowed)
        self.assertEqual(v.status, SpendDecisionStatus.BLOCKED_BLUE_TOKEN)
        self.assertTrue(v.evidence["right_blue_token_hit"])

    def test_allows_non_spend_safe_modal(self) -> None:
        v = evaluate_purchase_popup("比赛准备", "是否立即开始比赛", "取消", "开始")
        self.assertTrue(v.allowed)
        self.assertEqual(v.status, SpendDecisionStatus.NOT_A_SPEND_POPUP)


class RefillModalGuardTest(unittest.TestCase):
    def test_free_and_watch_ad_classification(self) -> None:
        self.assertTrue(is_pass_full_free_refill_label("FREE REFILL"))
        self.assertTrue(is_pass_full_free_refill_label("免费补充"))
        self.assertFalse(is_pass_full_free_refill_label("SKIP FOR FREE"))

        self.assertTrue(is_strictly_safe_free_label("FREE"))
        self.assertTrue(is_strictly_safe_free_label("免费"))
        self.assertFalse(is_strictly_safe_free_label("FREE 50"))
        self.assertFalse(is_strictly_safe_free_label("FREE WATCH AD"))

        self.assertTrue(is_watch_ad_label("WATCH AD"))
        self.assertTrue(is_watch_ad_label("观看广告"))
        self.assertFalse(is_watch_ad_label("SKIP AD 50"))

        v_full = evaluate_refill_modal("免费补充", "观看广告", allow_free=True, allow_watch_ad=False)
        self.assertTrue(v_full.allowed)
        self.assertEqual(v_full.action, "free_full")

        v_one = evaluate_refill_modal("50 蓝币", "免费", allow_free=True, allow_watch_ad=False)
        self.assertTrue(v_one.allowed)
        self.assertEqual(v_one.action, "free_one")

        v_ad_off = evaluate_refill_modal("50 蓝币", "观看广告", allow_free=True, allow_watch_ad=False)
        self.assertFalse(v_ad_off.allowed)
        self.assertEqual(v_ad_off.status, SpendDecisionStatus.BLOCKED_BLUE_TOKEN)

        v_ad_on = evaluate_refill_modal("50 蓝币", "观看广告", allow_free=True, allow_watch_ad=True)
        self.assertTrue(v_ad_on.allowed)
        self.assertEqual(v_ad_on.action, "watch_ad")

    def test_blue_token_pixels_override_free_text(self) -> None:
        img = _blank_bgr()
        roi = (643, 456, 350, 94)
        _paint_rgb_rect(img, (700, 480, 30, 30), (25, 130, 230))
        v = evaluate_refill_modal("", "免费", allow_free=True, frame=img, right_btn_roi=roi)
        self.assertFalse(v.allowed)
        self.assertEqual(v.status, SpendDecisionStatus.BLOCKED_BLUE_TOKEN)


class GauntletRefreshGuardTest(unittest.TestCase):
    def test_free_refresh_allowed_when_no_blue_pixels(self) -> None:
        v = inspect_gauntlet_refresh_button("免费刷新", frame=_blank_bgr())
        self.assertTrue(v.allowed)
        self.assertEqual(v.status, SpendDecisionStatus.SAFE_FREE)
        self.assertEqual(v.detected_cost, 0)

        v_en = inspect_gauntlet_refresh_button("REFRESH FREE", frame=_blank_bgr())
        self.assertTrue(v_en.allowed)
        self.assertEqual(v_en.status, SpendDecisionStatus.SAFE_FREE)

    def test_blue_token_pixels_and_small_numbers_always_blocked(self) -> None:
        img = _blank_bgr()
        roi = GAUNTLET_REFRESH_ROIS_720P["refresh_blue_scan"]
        _paint_rgb_rect(img, (roi[0] + 40, roi[1] + 8, 28, 28), (20, 120, 225))

        # Even if text claims 50000 coins and coin refresh is enabled, blue pixels hard-block!
        v_px = inspect_gauntlet_refresh_button(
            "刷新 50,000", frame=img, allow_coin_refresh=True
        )
        self.assertFalse(v_px.allowed)
        self.assertEqual(v_px.status, SpendDecisionStatus.BLOCKED_BLUE_TOKEN)

        # Small numbers like 15 / 50 / 250 are suspected blue tokens
        for label in ("REFRESH 15", "刷新 50", "立即刷新 250"):
            v_small = inspect_gauntlet_refresh_button(label, frame=_blank_bgr(), allow_coin_refresh=True)
            self.assertFalse(v_small.allowed, label)
            self.assertEqual(v_small.status, SpendDecisionStatus.BLOCKED_BLUE_TOKEN, label)

    def test_coin_refresh_policy_cap_and_daily_limit(self) -> None:
        # Disabled by default
        v_off = inspect_gauntlet_refresh_button("刷新 25,000", allow_coin_refresh=False)
        self.assertFalse(v_off.allowed)
        self.assertEqual(v_off.detected_cost, 25000)

        # Enabled and within limits
        v_ok = inspect_gauntlet_refresh_button(
            "REFRESH NOW 50,000",
            allow_coin_refresh=True,
            max_coin_cost=100_000,
            used_coin_refreshes_today=2,
            daily_coin_refresh_limit=5,
        )
        self.assertTrue(v_ok.allowed)
        self.assertEqual(v_ok.status, SpendDecisionStatus.SAFE_COINS)
        self.assertEqual(v_ok.detected_cost, 50000)

        # Exceeds daily limit
        v_lim = inspect_gauntlet_refresh_button(
            "刷新 50000",
            allow_coin_refresh=True,
            used_coin_refreshes_today=5,
            daily_coin_refresh_limit=5,
        )
        self.assertFalse(v_lim.allowed)
        self.assertEqual(v_lim.status, SpendDecisionStatus.BLOCKED_DAILY_LIMIT)

        # Exceeds cost cap
        v_cap = inspect_gauntlet_refresh_button(
            "刷新 250,000",
            allow_coin_refresh=True,
            max_coin_cost=200_000,
        )
        self.assertFalse(v_cap.allowed)
        self.assertEqual(v_cap.status, SpendDecisionStatus.BLOCKED_COST_EXCEEDED)

    def test_confirm_modal_secondary_blue_token_guard(self) -> None:
        img = _blank_bgr()
        roi = GAUNTLET_REFRESH_ROIS_720P["confirm_modal"]
        _paint_rgb_rect(img, (roi[0] + 100, roi[1] + 50, 30, 30), (25, 130, 225))
        v = inspect_gauntlet_refresh_confirm_modal("确认刷新对手", frame=img, allow_coin_refresh=True)
        self.assertFalse(v.allowed)
        self.assertEqual(v.status, SpendDecisionStatus.BLOCKED_BLUE_TOKEN)
        self.assertEqual(v.action, "stop")
        self.assertIsNone(v.safe_dismiss_target)

        v_ok = inspect_gauntlet_refresh_confirm_modal(
            "消耗 50,000 金币刷新对手", frame=_blank_bgr(), allow_coin_refresh=True
        )
        self.assertTrue(v_ok.allowed)
        self.assertEqual(v_ok.status, SpendDecisionStatus.SAFE_COINS)

    def test_no_guessed_prices_or_implicit_confirmations(self):
        for msg in ("", "免费", "刷新 0000+", "刷新 2,5000", "刷新 5 0000", "刷新 50 25000",
                    "刷新 25000 元", "刷新 50,000 20", "购买金币刷新 25,000", "免费刷新广告"):
            with self.subTest(label=msg):
                self.assertFalse(inspect_gauntlet_refresh_button(msg, allow_coin_refresh=True).allowed)
        for msg in ("", "确认刷新", "50,000", "确认消费", "确定购买", "花费金币刷新对手",
                    "使用 50,000 刷新对手", "消耗 50,000 金币购买门票", "消耗 50,000 金币刷新对手 50",
                    "花费250,000金币刷新对手", "刷新对手 1.0000 金币", "免费刷新 50", "刷新对手 0 金币"):
            with self.subTest(modal=msg):
                v = inspect_gauntlet_refresh_confirm_modal(msg, allow_coin_refresh=True)
                self.assertFalse(v.allowed)
                self.assertIsNone(v.safe_dismiss_target)
        for invalid in (False, "true", 1, None):
            self.assertFalse(inspect_gauntlet_refresh_confirm_modal(
                "消耗 50,000 金币刷新对手", allow_coin_refresh=invalid).allowed)

    def test_settlement_button_blacklist(self) -> None:
        self.assertTrue(is_safe_settlement_button("继续"))
        self.assertTrue(is_safe_settlement_button("NEXT"))
        self.assertTrue(is_safe_settlement_button("点击任意位置继续"))
        for bad in ("购买", "BUY PACK", "升级", "STAR UP", "￥18", "观看广告", "消耗蓝币"):
            self.assertFalse(is_safe_settlement_button(bad), bad)


if __name__ == "__main__":
    unittest.main()
