"""Targeted unit tests for 20:9 ultrawide + hole-cutout regressions."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

import numpy as np

from ma9_agent import daily_event_screen as ds, mp_event_screen as mes, mp_hub, mp_stats, reward_controls, vehicle_screen
from ma9_agent.engine.car_picker.trial_vision import read_trial_top_tabs
from ma9_agent.engine.daily_event_pages import _non_footnote_pass_locked
from ma9_agent.engine.evidence import Observation
from ma9_agent.viewport import capture_canvas, layout_of_frame


def _uw_canvas(inset_left: int = 78) -> np.ndarray:
    canvas, _ = capture_canvas(np.zeros((720, 1600, 3), dtype=np.uint8), safe_inset_left=inset_left)
    return canvas


class UltrawideCutoutRegressionTests(unittest.TestCase):
    def test_currency_guard_parses_cutout_shifted_subpage_wallet(self) -> None:
        frame = _uw_canvas(78)
        frame[:56, :] = 40
        frame[16:44, 850:876] = (235, 160, 20)   # blue token pentagon
        frame[16:44, 1047:1072] = (20, 190, 235)  # gold coin disc
        rows = [
            {"text": "A", "confidence": 0.92, "box": [850, 28, 26, 21]},
            {"text": "42,066+", "confidence": 0.99, "box": [903, 22, 114, 30]},
            {"text": "C", "confidence": 0.94, "box": [1047, 24, 25, 26]},
            {"text": "28,640,594+", "confidence": 0.99, "box": [1080, 23, 150, 27]},
        ]
        parsed = mp_stats.parse_top_bar_currencies(rows, frame=frame)
        self.assertEqual(parsed.get("blue_tokens"), 42066)
        self.assertEqual(parsed.get("coins"), 28640594)

    def test_non_footnote_pass_locked_distinguishes_bottom_footnote_from_real_gate(self) -> None:
        from unittest.mock import patch

        frame = _uw_canvas(78)
        frame[:56, :] = 180
        frame[16:44, 850:876] = (235, 160, 20)
        frame[16:44, 1047:1072] = (20, 190, 235)
        footnote_rows = (
            {"text": "42,066+", "confidence": 0.99, "box": [903, 22, 114, 30]},
            {"text": "28,640,594+", "confidence": 0.99, "box": [1080, 23, 150, 27]},
            {"text": "最佳用时纪录", "confidence": 0.99, "box": [140, 640, 120, 26]},
            {"text": "在活动期间购买至尊通行证，即可自动领取", "confidence": 0.99, "box": [320, 646, 360, 24]},
            {"text": "与你车辆匹配的所有条件。", "confidence": 0.99, "box": [320, 672, 260, 24]},
            {"text": "单人奖励", "confidence": 0.99, "box": [1260, 195, 110, 30]},
            {"text": "比赛", "confidence": 0.99, "box": [1380, 648, 80, 34]},
        )
        with patch("ma9_agent.mp_event_screen._back_arrow", return_value=True):
            locked, clean = _non_footnote_pass_locked(Observation(1, 0.0, frame, footnote_rows))
        self.assertFalse(locked)
        self.assertEqual(len(clean), len(footnote_rows) - 1)

        gate_rows = (
            {"text": "剩余时间", "confidence": .99, "box": [220, 187, 140, 30]},
            {"text": "购买赛季通行证", "confidence": 0.99, "box": [1280, 640, 210, 36]},
            {"text": "寻车赛事", "confidence": 0.99, "box": [220, 130, 140, 40]},
        )
        locked2, _ = _non_footnote_pass_locked(Observation(1, 0.0, frame, gate_rows))
        self.assertTrue(locked2)

    def test_mp_hub_reads_four_stretched_ultrawide_columns(self) -> None:
        frame = _uw_canvas(78)
        rows = [
            {"text": "多人游戏", "confidence": 0.99, "box": [680, 660, 110, 32]},
            {"text": "幽灵", "confidence": 0.99, "box": [304, 400, 80, 32]},
            {"text": "世界系列赛", "confidence": 0.99, "box": [290, 445, 110, 28]},
            {"text": "大师系列赛", "confidence": 0.99, "box": [620, 445, 110, 28]},
            {"text": "周末系列赛", "confidence": 0.99, "box": [950, 445, 110, 28]},
            {"text": "擂台", "confidence": 0.99, "box": [1295, 400, 80, 32]},
        ]
        hub = mp_hub.read_hub(rows, frame=frame)
        self.assertIsNotNone(hub)
        assert hub is not None
        self.assertIn(mp_hub.Event.TRIAL, hub.centers)
        self.assertIn(mp_hub.Event.WEEKEND, hub.centers)
        self.assertLess(abs(hub.centers[mp_hub.Event.TRIAL] - 675), 35)
        self.assertLess(abs(hub.centers[mp_hub.Event.WEEKEND] - 1005), 35)

    def test_mp_event_lobby_accepts_exclamation_and_merged_countdown_and_ultrawide_dashes(self) -> None:
        frame = _uw_canvas(78)
        # Draw two white unranked dashes at y=550 (20px above 16:9 baseline) with offset_x=116
        frame[550:554, 191:203] = 240
        frame[550:554, 207:219] = 240
        self.assertTrue(mes.rank_dashes(frame, offset_x=116))
        self.assertFalse(mes.rank_dashes(_uw_canvas(78), offset_x=116))

        rows = [
            {"text": "结束倒计时：04天13小时", "confidence": 0.96, "box": [183, 112, 262, 31]},
            {"text": "试驾挑战！", "confidence": 0.99, "box": [177, 146, 201, 57]},
            {"text": "大师系列赛", "confidence": 0.99, "box": [177, 205, 192, 45]},
            {"text": "从这个联赛", "confidence": 0.99, "box": [240, 290, 140, 30]},
            {"text": "0", "confidence": 0.95, "box": [457, 534, 29, 38]},
            {"text": "系列赛分数", "confidence": 0.99, "box": [455, 574, 137, 33]},
            {"text": "排行榜", "confidence": 0.99, "box": [267, 632, 79, 35]},
            {"text": "里程碑", "confidence": 0.99, "box": [539, 632, 77, 35]},
            {"text": "奖励", "confidence": 0.99, "box": [820, 632, 55, 35]},
            {"text": "开始", "confidence": 0.99, "box": [1360, 634, 52, 32]},
        ]
        lobby = mes.read_event_lobby(rows, frame, mes.Event.TRIAL)
        self.assertIsNotNone(lobby)
        assert lobby is not None
        self.assertEqual(lobby.title, "试驾挑战")
        self.assertEqual(lobby.remaining, "04天13小时")
        self.assertTrue(lobby.unranked)
        self.assertEqual(lobby.milestone_score, 0)

    def test_trial_top_tabs_detects_cutout_shifted_five_shields(self) -> None:
        frame = _uw_canvas(78)
        for cx in (998, 1061, 1125, 1188, 1252):
            frame[135:165, cx - 10:cx + 10, 2] = 200
        # Active pink underline on tab 0 ("小白")
        frame[178:190, 998 - 18:998 + 18] = (120, 30, 230)
        bar = read_trial_top_tabs(frame)
        self.assertTrue(bar.present)
        self.assertEqual(bar.active_tier, "小白")

    def test_classic_selected_league_detects_cutout_shifted_nine_shields(self) -> None:
        from ma9_agent import mp_classic_screen as mcs
        from ma9_agent.models import League

        frame = _uw_canvas(78)
        frame[124:176, 710:1286] = (40, 25, 20)  # dark navy 9-league strip
        for cx in (744, 807, 871, 934, 998, 1061, 1125, 1188, 1252):
            frame[140:162, cx - 8:cx + 8, 2] = 200
        # Active pink underline on tab 6 (League.GOLD_I / index 6)
        frame[178:190, 1125 - 18:1125 + 18] = (120, 30, 230)
        lg = mcs.selected_league(frame)
        self.assertEqual(lg, list(League)[6])

    def test_ultrawide_detect_cards_accepts_418x218_cards(self) -> None:
        frame = _uw_canvas(78)
        frame[:] = 25
        for top in (210, 446):
            for left in (210, 646, 1082):
                frame[top:top + 218, left:left + 418] = 180
        boxes = vehicle_screen.detect_cards(frame)
        self.assertEqual(len(boxes), 6)
        self.assertTrue(all(w == 418 and h == 218 for _, _, w, h in boxes))

    def test_daily_cup_column_and_fraction_ultrawide(self) -> None:
        lay = layout_of_frame(_uw_canvas(78))
        centers = [ds.cup_column(lay, x)[0] for x in (224, 523, 822)]
        self.assertEqual(centers[1] - centers[0], centers[2] - centers[1])
        rows = [{"text": "10/10十", "confidence": 0.96, "box": [1394, 126, 70, 20]}]
        self.assertEqual(ds.fraction(rows, (1380, 110, 1500, 160), 10), (10, 10))

    def test_reward_control_allows_verified_trade_coin_reveal_and_blocks_real_price(self) -> None:
        frame = _uw_canvas(78)
        # White 继续 button bottom-right
        frame[630:682, 1300:1510] = 240
        # Pink 交易价格: badge + red-T token pill above £20
        frame[456:476, 860:950] = (140, 20, 235)
        frame[492:516, 875:896] = (45, 35, 225)
        rows = [
            {"text": "继续", "confidence": 0.99, "box": [1380, 642, 62, 30]},
            {"text": "交易价格:", "confidence": 0.98, "box": [862, 456, 86, 20]},
            {"text": "£20", "confidence": 0.95, "box": [898, 492, 46, 22]},
        ]
        obs = SimpleNamespace(node_id="reward.reveal", text="继续交易价格:£20", blue_tokens=42066, layout=None)
        self.assertIsNone(reward_controls.reward_control(frame, rows, obs))
        rows[-1]["text"] = "T20"
        obs.text = "继续交易价格:T20"
        ctrl = reward_controls.reward_control(frame, rows, obs)
        self.assertIsNotNone(ctrl)
        assert ctrl is not None
        self.assertEqual(ctrl.kind, "continue")

        # Without pink trade-coin proof, £20 must remain strictly blocked
        dark = _uw_canvas(78)
        dark[630:682, 1300:1510] = 240
        rows[-1]["text"] = "£20"
        obs.text = "继续交易价格:£20"
        blocked = reward_controls.reward_control(dark, rows, obs)
        self.assertIsNone(blocked)

    def test_detail_captions_cutout_shift_skips_stat_icons(self):
        """With safe_inset_left=78, detail_captions_hi/lo start cleanly after the icon column (x<=237)."""
        from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER

        frame_78 = _uw_canvas(78)
        rects_78 = DEFAULT_ROI_PROVIDER.rois_for("detail", frame_78)
        caption_rects = [r for r in rects_78 if 220 <= r[1] <= 380 and r[0] < 300]
        self.assertEqual(len(caption_rects), 2)
        for l, _t, r, _b in caption_rects:
            self.assertGreaterEqual(l, 236)
            self.assertLessEqual(l, 242)
            self.assertGreaterEqual(r, 340)
        self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio("detail", frame_78), 0.255)
        frame_0 = _uw_canvas(0)
        self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio("detail", frame_0), 0.255)

    def test_ultrawide_ticketed_start_label_bounds_covers_cx_1349(self):
        """Ultrawide ticketed Start CTA ('开始' at x=1315..1383, cx=1349) is normalized and fails closed on mismatch."""
        from ma9_agent.daily_start_label import verified_start_rows
        from ma9_agent.viewport import layout_of_frame

        frame = _uw_canvas(78)
        layout = layout_of_frame(frame)
        rows = [
            {"text": "开始", "confidence": 0.99, "box": [1315, 614, 68, 39]},
            {"text": "1", "confidence": 0.95, "box": [1408, 618, 18, 30]},
        ]
        cleaned = verified_start_rows(layout, rows, 1)
        self.assertIsNotNone(cleaned)
        self.assertEqual([r["text"] for r in cleaned], ["开始"])
        self.assertIsNone(verified_start_rows(layout, rows, 2))
        bad_rows = [
            {"text": "开始", "confidence": 0.99, "box": [1315, 614, 68, 39]},
            {"text": "100", "confidence": 0.95, "box": [1408, 618, 32, 30]},
        ]
        self.assertIsNone(verified_start_rows(layout, bad_rows, 1))

    def test_weekend_garage_list_identity_recognizes_ultrawide_cutout_header(self):
        """Ultrawide cutout Weekend garage puts '车辆选择' at y=120..168 and divider '周末对决' at x=217..308."""
        from types import SimpleNamespace
        from ma9_agent.mp_event_pool import Event
        from ma9_agent.mp_event_selection import list_identity

        frame = _uw_canvas(78)
        rows = [
            {"text": "车辆选择", "confidence": 0.99, "box": [219, 120, 157, 48]},
            {"text": "周末对决", "confidence": 0.98, "box": [217, 414, 91, 32]},
        ]
        self.assertTrue(list_identity(SimpleNamespace(frame=frame, words=rows), Event.WEEKEND, first=True))

    def test_stationary_with_wallet_ignores_ultrawide_free_pack_shimmer_but_catches_balance_change(self):
        """20:9 animated '免费包!' starts at x=1244; wallet check must exclude it while protecting 870..1236."""
        from ma9_agent.car_slots import stationary_with_wallet
        from ma9_agent.viewport import ViewportLayout, bind_capture

        a = _uw_canvas(78)
        b = a.copy()
        bind_capture(b, layout=ViewportLayout.from_frame(b, safe_inset_left=78))
        # Shimmer on '免费包!' (x=1250..1350) must NOT trip stationary_with_wallet.
        b[12:48, 1250:1350] = 250
        self.assertTrue(stationary_with_wallet(a, b))
        # Any change inside blue tokens / coins (x=920..960) MUST immediately return False.
        c = a.copy()
        bind_capture(c, layout=ViewportLayout.from_frame(c, safe_inset_left=78))
        c[18:40, 920:960] = 250
        self.assertFalse(stationary_with_wallet(a, c))

    def test_touch_swipe_synthesizes_atomic_swipe_on_pure_accessibility(self):
        """Pure-Accessibility CallableDevicePort (supports_multitouch=False) must synthesize swipe_fn from touch_swipe."""
        from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort
        from ma9_agent.mp_control import touch_swipe

        calls = []
        port = CallableDevicePort(
            capture_fn=lambda: _uw_canvas(78),
            ocr_fn=lambda _img, _roi: [],
            swipe_fn=lambda x1, y1, x2, y2, dur, c=0: (calls.append((x1, y1, x2, y2, dur, c)) or True),
            touch_down_fn=lambda *_a: False,
            touch_move_fn=lambda *_a: False,
            touch_up_fn=lambda *_a: False,
            supports_multitouch=False,
        )
        ctx = AndroidContextBridge(port)
        ok = touch_swipe(ctx, (1000, 342), (400, 342), 160, sleep=lambda _s: None)
        self.assertTrue(ok)
        self.assertEqual(len(calls), 1)
        x1, y1, x2, y2, dur, c = calls[0]
        self.assertEqual((x1, y1, x2, y2, c), (1000, 342, 400, 342, 0))
        self.assertGreaterEqual(dur, 120)

    def test_ultrawide_weekend_tail_detects_20px_dark_right_margin(self):
        """20:9 Weekend garage tail leaves ~20px pure dark margin; non-tail bright partial cards still return False."""
        from ma9_agent.mp_event_screen import _tail

        tail_frame = _uw_canvas(78)
        boxes = [(1168, 217, 412, 218), (1168, 448, 412, 218)]  # right=1580, gap=20
        # Even with the docked M9 ball grazing the lower-right margin (y=460..520), upper row is 100% dark -> tail.
        tail_frame[460:515, 1586:1600] = 220
        self.assertTrue(_tail(tail_frame, boxes))
        mid_frame = tail_frame.copy()
        mid_frame[220:430, 1588:1600] = 220
        self.assertFalse(_tail(mid_frame, boxes))


if __name__ == "__main__":
    unittest.main()
