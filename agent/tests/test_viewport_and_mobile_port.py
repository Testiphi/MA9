"""Tests for mobile DevicePort abstraction, ViewportLayout, and full-screen MP map/milestone recognition."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

import cv2
import numpy as np

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(_ROOT / "agent"))

from ma9_agent.device_port import CallableDevicePort, DevicePort, MaaDeviceAdapter, as_device_port
from ma9_agent.models import League
from ma9_agent.mp_classic_screen import read_mp_lobby_status
from ma9_agent.mp_event_pool import Event
from ma9_agent.mp_event_screen import read_event_lobby
from ma9_agent.race_strategy_schema import RaceStrategyCatalog
from ma9_agent.track_recognizer import (
    TrackRecognizer,
    detect_mp_track_from_ocr,
    locate_mp_banner,
    mp_banner_ocr_roi,
    mp_navigation_blocked,
    recognize_mp_track_before_race,
)
from ma9_agent.viewport import ViewportLayout, detect_pillarbox_span, to_height_720p


def _word(text: str, cx: float, cy: float, w: float = 80, h: float = 28, conf: float = 0.98) -> dict:
    return {"text": text, "box": [cx - w / 2.0, cy - h / 2.0, w, h], "confidence": conf}


class ViewportAndDevicePortTests(unittest.TestCase):
    def test_standard_and_ios_16_9_layouts(self) -> None:
        f720 = np.zeros((720, 1280, 3), dtype=np.uint8)
        canvas, layout = to_height_720p(f720)
        self.assertIs(canvas, f720)
        self.assertTrue(layout.is_standard_16_9)
        self.assertFalse(layout.is_ultrawide)

        ios = np.full((750, 1334, 3), 40, dtype=np.uint8)
        c_ios, l_ios = to_height_720p(ios)
        self.assertEqual(c_ios.shape, (720, 1280, 3))
        self.assertTrue(l_ios.is_standard_16_9)

    def test_ultrawide_and_pillarboxed_projection(self) -> None:
        # 20:9 full-screen (2400x1080 -> 1600x720 undistorted)
        raw = np.full((1080, 2400, 3), 35, dtype=np.uint8)
        # Simulate 90px black OS pillarbox bars on left and right (-> 60px at 720p)
        raw[:, :90] = 0
        raw[:, 2400 - 90 :] = 0
        self.assertEqual(detect_pillarbox_span(raw), (90, 2310))

        canvas, layout = to_height_720p(raw)
        self.assertEqual(canvas.shape, (720, 1600, 3))
        self.assertTrue(layout.is_ultrawide)
        self.assertEqual((layout.active_left, layout.active_right), (60, 1540))
        self.assertEqual(layout.active_width, 1480)

        # Left-anchored point (100, 200) -> (160, 200) on 720p canvas -> (240, 300) raw
        self.assertEqual(layout.point_to_canvas((100, 200), "left"), (160, 200))
        self.assertEqual(layout.point_to_raw((100, 200), "left"), (240, 300))
        # Center-anchored point (640, 360) -> (800, 360) on 720p canvas -> (1200, 540) raw
        self.assertEqual(layout.point_to_canvas((640, 360), "center"), (800, 360))
        self.assertEqual(layout.point_to_raw((640, 360), "center"), (1200, 540))
        # Right-anchored point (1100, 650) -> 1540 - 180 = (1360, 650)
        self.assertEqual(layout.point_to_canvas((1100, 650), "right"), (1360, 650))

    def test_callable_device_port_and_maa_adapter_conformance(self) -> None:
        taps: list[tuple[int, int]] = []
        swipes: list[tuple[int, int, int, int, int]] = []
        stop_flag = False
        raw = np.full((1080, 2400, 3), 50, dtype=np.uint8)

        port = CallableDevicePort(
            capture_fn=lambda: raw,
            ocr_fn=lambda _img, roi: [{"text": "OK", "confidence": 0.99, "box": list(roi)}],
            tap_fn=lambda x, y: (taps.append((x, y)) or True),
            swipe_fn=lambda x1, y1, x2, y2, ms: (swipes.append((x1, y1, x2, y2, ms)) or True),
            stop_fn=lambda: stop_flag,
            sleep_fn=lambda _s: None,
            map_inputs_to_raw=True,
            safe_inset_left=40,
        )
        self.assertIsInstance(port, DevicePort)
        self.assertIs(as_device_port(port), port)

        cap = port.capture()
        self.assertEqual(cap.shape, (720, 1600, 3))
        self.assertTrue(port.tap(100, 200, anchor="left"))
        # (100 + 40) * 1.5 = 210, 200 * 1.5 = 300
        self.assertEqual(taps[-1], (210, 300))
        self.assertTrue(port.swipe(200, 400, 600, 400, 350, anchor="center"))
        self.assertEqual(swipes[-1], (540, 600, 1140, 600, 350))

        stop_flag = True
        self.assertFalse(port.tap(100, 200))
        self.assertFalse(port.sleep(1.0))

        ctx = MagicMock()
        ctx.tasker.stopping = False
        ctx.tasker.controller.post_screencap.return_value.get.return_value = np.zeros((720, 1280, 3), np.uint8)
        ctx.tasker.controller.post_click.return_value.wait.return_value = SimpleNamespace(succeeded=True)
        maa_port = as_device_port(ctx)
        self.assertIsInstance(maa_port, MaaDeviceAdapter)
        self.assertIsInstance(maa_port, DevicePort)
        self.assertEqual(maa_port.capture().shape, (720, 1280, 3))
        self.assertTrue(maa_port.tap(500, 300, anchor="center"))


class FullScreenMultiplayerRecognitionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        catalog = RaceStrategyCatalog.load(root / "data/generated/all_261_strategies_v2.json")
        cls.recognizer = TrackRecognizer(catalog)

    @staticmethod
    def _paint_mp_banner(frame: np.ndarray, x0: int, *, scale: float = 1.0) -> None:
        def rect(x: int, y: int, w: int, h: int, bgr: tuple[int, int, int]) -> None:
            cv2.rectangle(
                frame,
                (int(round(x * scale)), int(round(y * scale))),
                (int(round((x + w) * scale)), int(round((y + h) * scale))),
                bgr,
                -1,
            )

        # Aligned city white strip, track white strip, and pink lap strip
        rect(x0, 56, 120, 32, (245, 245, 245))
        rect(x0, 93, 210, 36, (245, 245, 245))
        rect(x0, 134, 96, 25, (90, 30, 235))

    def test_ultrawide_banner_location_roi_and_split_row_stitching(self) -> None:
        # 20:9 raw 2400x1080 with 80px safe-area notch shift at 720p (x0 = 120 + 80 = 200)
        raw = np.zeros((1080, 2400, 3), dtype=np.uint8)
        self._paint_mp_banner(raw, 200, scale=1.5)

        lap = locate_mp_banner(raw)
        self.assertIsNotNone(lap)
        self.assertAlmostEqual(lap[0], 200, delta=3)
        roi_raw = mp_banner_ocr_roi(raw, lap)
        # In raw 2400x1080 space, x should be ~(200 - 8) * 1.5 = 288, not squashed!
        self.assertAlmostEqual(roi_raw[0], 288, delta=6)
        self.assertGreaterEqual(roi_raw[2], 750)

        # Simulate split horizontal boxes on the same row where second fragment is 2px higher
        split_words = [
            {"text": "港口", "confidence": 0.96, "box": [375, 84, 70, 34]},
            {"text": "明珠", "confidence": 0.97, "box": [300, 86, 70, 34]},
            {"text": "南京路", "confidence": 0.96, "box": [410, 141, 105, 38]},
            {"text": "漫步", "confidence": 0.98, "box": [300, 143, 100, 38]},
            {"text": "1圈", "confidence": 0.99, "box": [300, 202, 70, 26]},
        ]
        res = detect_mp_track_from_ocr(split_words, self.recognizer, frame=raw)
        self.assertTrue(res.matched)
        self.assertEqual((res.city, res.track), ("明珠港口", "漫步南京路"))

        # End-to-end recognize_mp_track_before_race passes raw-space ROI to ocr_fn
        seen_rois: list[tuple[int, int, int, int]] = []
        hit = recognize_mp_track_before_race(
            SimpleNamespace(tasker=SimpleNamespace(stopping=False)),
            self.recognizer,
            capture_fn=lambda _ctx: raw,
            ocr_fn=lambda _ctx, _img, r: (seen_rois.append(r) or split_words),
        )
        self.assertTrue(hit.matched)
        self.assertEqual(seen_rois[0], roi_raw)

    def test_ultrawide_center_vs_navigation_block(self) -> None:
        frame = np.zeros((720, 1600, 3), dtype=np.uint8)
        # Center of 1600x720 is x=800 -> patch [320:378, 757:837]
        frame[320:378, 757:837] = (200, 60, 140)
        frame[335:360, 775:815] = (235, 235, 235)
        self.assertTrue(mp_navigation_blocked(frame, ()))

    def test_ultrawide_classic_lobby_milestone_never_bleeds_rank_into_score(self) -> None:
        # 19.5:9 (2340x1080 -> 1560x720) with +140px notch/layout shift:
        # Rank column moves to x=305 (which used to fall inside 290..530 milestone ROI!),
        # Milestone column moves to x=545 (which used to fall outside <=530!).
        frame = np.zeros((720, 1560, 3), dtype=np.uint8)
        dx = 140
        words = [
            _word("结束倒计时 12天14小时", 220 + dx, 98, 220),
            _word("幽灵系列赛", 190 + dx, 142, 180),
            _word("世界系列赛", 165 + dx, 188, 140),
            _word("1,680", 175 + dx, 302, 95),
            _word("我的评级分", 175 + dx, 336, 120),
            _word("312", 165 + dx, 568, 70),        # x = 305 -> rank_position!
            _word("我的排名", 165 + dx, 603, 100),
            _word("18,450", 405 + dx, 568, 110),    # x = 545 -> milestone_score!
            _word("系列赛分数", 405 + dx, 603, 120),
            _word("排行榜", 170 + dx, 655, 110),
            _word("里程碑", 405 + dx, 655, 110),
            _word("奖励", 645 + dx, 655, 110),
        ]
        status = read_mp_lobby_status(words, frame=frame)
        self.assertTrue(status.on_intro_screen)
        self.assertEqual(status.league, League.DIAMOND)
        self.assertEqual(status.rating, 1680)
        self.assertEqual(status.rank_position, 312)
        self.assertEqual(status.milestone_score, 18450)

    def test_ultrawide_raw_1080p_event_lobby_milestone_and_right_anchored_start(self) -> None:
        # Raw 2400x1080 (scale 1.5 -> 1600x720), left column shifted by dx=80 at 720p,
        # right-anchored 开始 button at x = 1600 - (1280 - 1115) = 1435 at 720p (* 1.5 = 2152 raw).
        raw = np.zeros((1080, 2400, 3), dtype=np.uint8)
        dx = 80

        def w1080(txt: str, cx720: float, cy720: float, w720: float = 90, h720: float = 28) -> dict:
            return _word(txt, cx720 * 1.5, cy720 * 1.5, w720 * 1.5, h720 * 1.5)

        words = [
            w1080("结束倒计时", 115 + dx, 98),
            w1080("05天14小时", 240 + dx, 98),
            w1080("试驾挑战", 165 + dx, 142),
            w1080("大师系列赛", 155 + dx, 188),
            w1080("职业", 110 + dx, 305, 60),
            w1080("1,240", 210 + dx, 305, 80),
            w1080("1,528", 165 + dx, 566, 80),
            w1080("4,250", 408 + dx, 566, 90),
            w1080("系列赛分数", 408 + dx, 605, 120),
            w1080("排行榜", 175 + dx, 655),
            w1080("里程碑", 408 + dx, 655),
            w1080("奖励", 645 + dx, 655),
            w1080("开始", 1435, 655),
        ]
        lobby = read_event_lobby(words, raw, Event.TRIAL)
        self.assertIsNotNone(lobby)
        self.assertEqual(lobby.league, "职业")
        self.assertEqual(lobby.rating, 1240)
        self.assertEqual(lobby.rank_position, 1528)
        self.assertEqual(lobby.milestone_score, 4250)


if __name__ == "__main__":
    unittest.main()
