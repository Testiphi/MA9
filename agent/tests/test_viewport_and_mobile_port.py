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
from ma9_agent.mp_event_screen import locate_entry, read_event_lobby
from ma9_agent.mp_hub import read_hub, upper_entry
from ma9_agent.race_strategy_schema import RaceStrategyCatalog
from ma9_agent.td_race_adapter import project_td_coords
from ma9_agent.track_recognizer import (
    TrackRecognizer,
    detect_mp_track_from_ocr,
    locate_mp_banner,
    mp_banner_ocr_roi,
    mp_navigation_blocked,
    recognize_mp_track_before_race,
)
from ma9_agent.viewport import ViewportLayout, capture_canvas, detect_pillarbox_span, layout_of_frame, to_height_720p


def _word(text: str, cx: float, cy: float, w: float = 80, h: float = 28, conf: float = 0.98) -> dict:
    return {"text": text, "box": [cx - w / 2.0, cy - h / 2.0, w, h], "confidence": conf}


class ViewportAndDevicePortTests(unittest.TestCase):
    def test_template_scale_uses_normalized_height_not_raw_pixels(self) -> None:
        from ma9_agent.viewport import template_scales
        for w, h, expected in [(1920,1080,720),(3040,1904,802),(2400,1080,720),(2048,1536,960),
                               (2436,1125,720),(2160,1440,853)]:
            layout = ViewportLayout.from_frame(np.full((h,w,3), 45, dtype=np.uint8))
            self.assertEqual(layout.canvas_height, expected)
            scales = template_scales(layout.canvas_height)
            self.assertEqual(len(scales), 1 if expected == 720 else 3)
            self.assertEqual(scales[0], 1.)
            self.assertAlmostEqual(scales[-1], expected / 720)
            self.assertAlmostEqual(template_scales(expected, rounded=True)[-1], round(expected / 720, 4))
            if len(scales) == 3:
                self.assertAlmostEqual(scales[1]**2, scales[2])
        self.assertEqual(template_scales(730), (1.0,))

    def test_axis_exact_inverse_at_rounded_canvas_sizes(self) -> None:
        from ma9_agent.viewport import canvas_point_to_controller, record_controller_layout
        class Controller:
            pass
        for w, h in ((3040, 1904), (1922, 1094), (1608, 912), (1152, 720),
                     (2160, 1440), (2456, 1080), (2048, 1536), (960, 540)):
            with self.subTest(display=(w, h)):
                raw = np.full((h, w, 3), 80, np.uint8)
                layout = ViewportLayout.from_frame(raw)
                cw, ch = layout.canvas_width, layout.canvas_height
                self.assertEqual(layout.canvas_roi_to_raw((0, 0, cw, ch)), (0, 0, w, h))
                taps = []
                port = CallableDevicePort(capture_fn=lambda: raw, ocr_fn=lambda *_: [],
                    tap_fn=lambda x, y, c: taps.append((x, y)) or True, map_inputs_to_raw=True)
                port.capture()
                ctrl = Controller()
                record_controller_layout(ctrl, layout)
                for anchor, v_anchor in (("left", "top"), ("center", "center"), ("right", "bottom")):
                    point = (1060, 650)
                    x, y = layout.point_to_canvas(point, anchor, v_anchor)
                    expected = round(x*w/cw), round(y*h/ch)
                    self.assertEqual(layout.point_to_raw(point, anchor, v_anchor), expected)
                    self.assertEqual(canvas_point_to_controller(ctrl, x, y), expected)
                    self.assertTrue(port.tap(x, y))
                    self.assertTrue(port.tap(*point, anchor=anchor, v_anchor=v_anchor))
                    self.assertEqual(taps[-2:], [expected, expected])

    def test_transient_controller_wrappers_share_handle_layout(self) -> None:
        """MaaFramework Tasker.controller allocates a fresh wrapper per access; layout must survive GC."""
        import ctypes
        import gc
        from ma9_agent.viewport import canvas_point_to_controller, controller_layout, record_controller_layout

        class TransientWrapper:
            def __init__(self, addr: int) -> None:
                self._handle = ctypes.c_void_p(addr)

        raw_tablet = np.full((720, 1150, 3), 60, np.uint8)
        layout = ViewportLayout.from_frame(raw_tablet)
        self.assertEqual((layout.canvas_width, layout.canvas_height), (1280, 801))
        addr = 0x7F11223344
        record_controller_layout(TransientWrapper(addr), layout)
        gc.collect()
        fresh_wrapper = TransientWrapper(addr)
        self.assertEqual(controller_layout(fresh_wrapper), layout)
        # Home icon at (1250, 30) on 1280x801 canvas must scale inside 1150x720 controller bounds.
        cx, cy = canvas_point_to_controller(fresh_wrapper, 1250, 30)
        self.assertEqual((cx, cy), (1123, 27))
        self.assertLess(cx, 1150)
        self.assertLess(cy, 720)
        # Daily tab at (564, 754) on 1280x801 must scale inside 1150x720 controller bounds.
        dx, dy = canvas_point_to_controller(fresh_wrapper, 564, 754)
        self.assertEqual((dx, dy), (507, 678))
        self.assertLess(dy, 720)

        class StrictReadOnlyProxy:
            def __getattr__(self, name: str):
                raise PermissionError(f"proxy forbids controller.{name}")

        proxy = StrictReadOnlyProxy()
        record_controller_layout(proxy, layout)
        self.assertEqual(controller_layout(proxy), layout)
        self.assertEqual(canvas_point_to_controller(proxy, 1250, 30), (1123, 27))

    def test_cutout_and_pillarbox_overlap_only_once(self) -> None:
        raw = np.full((720, 1600, 3), 50, np.uint8)
        raw[:, :84] = raw[:, -50:] = 0
        lt = ViewportLayout.from_frame(raw, safe_inset_left=60, safe_inset_right=72)
        self.assertEqual(lt.x_to_canvas(198, "left"), 282)
        self.assertEqual(lt.x_to_canvas(1082, "right"), 1330)
        for edge in ("left", "right", "center", "stretch"):
            for x in (50, 325, 1051):
                self.assertAlmostEqual(x, lt.x_from_canvas(lt.x_to_canvas(x, edge), edge))

    def test_capture_projects_only_confirmed_pillarbox_edges(self) -> None:
        for left, right, inset_left, inset_right in (
            (0, 0, 68, 72), (80, 0, 0, 0), (80, 0, 68, 72), (0, 110, 68, 72), (50, 100, 68, 72),
        ):
            with self.subTest(bars=(left, right), insets=(inset_left, inset_right)):
                raw = np.full((720, 1600, 3), 40, np.uint8)
                raw[:, :left] = raw[:, 1600-right:] = 0
                canvas, layout = capture_canvas(raw, safe_inset_left=inset_left, safe_inset_right=inset_right)
                self.assertIs(canvas, raw)
                self.assertEqual(layout_of_frame(canvas), layout)
                self.assertEqual((layout.active_left, layout.active_right), (left, 1600 - right))
                self.assertEqual(layout.point_to_canvas((0, 0), "left"), (max(left, inset_left), 0))
                self.assertEqual(layout.point_to_canvas((1279, 0), "right"), (1599 - max(right, inset_right), 0))
                self.assertEqual(layout.point_to_canvas((640, 0), "center"), (800 + (left - right) // 2, 0))

    def test_asymmetric_pillars_ignore_short_system_handles_but_not_vertical_content(self):
        for content, left, right in ((1280, 88, 0), (1280, 0, 140), (1280, 140, 0),
                                     (1320, 140, 140), (1430, 30, 140), (1280, 88, 88)):
            with self.subTest(width=content, left=left, right=right):
                raw = np.full((720, left + content + right, 3), 81, np.uint8)
                raw[:, :left] = raw[:, left+content:] = 0
                if left:
                    raw[338:383, :4] = 150
                if right:
                    raw[330:390, -5:-1] = 180
                canvas, layout = capture_canvas(raw, safe_inset_left=min(56, left), safe_inset_right=min(72, right))
                self.assertEqual((layout.active_left, layout.active_right), (left, left + content))
                self.assertEqual(layout.is_ultrawide, content/720 > 16/9+.03)
                self.assertEqual(layout.point_to_canvas((100, 300), "left"), (left+100, 300))
                self.assertEqual(layout.point_to_canvas((1180, 300), "right"), (left+content-100, 300))
                self.assertEqual(layout_of_frame(canvas), layout)
        raw = np.full((720, 1368, 3), 64, np.uint8)
        raw[:, :88] = 0
        raw[358:362, :45] = 150
        self.assertEqual(detect_pillarbox_span(raw), (88, 1368))
        raw[100:187, :4] = 90
        self.assertEqual(detect_pillarbox_span(raw), (0, 1368))

    def test_dark_edges_without_a_confirmed_boundary_do_not_contract(self) -> None:
        raw = np.full((720, 1600, 3), 40, np.uint8)
        raw[:, :240] = 0  # Beyond the maximum plausible single-side bar for this aspect.
        self.assertEqual(detect_pillarbox_span(raw), (0, 1600))
        raw[:] = 0
        self.assertEqual(detect_pillarbox_span(raw), (0, 1600))
        raw[120:160, 120:240] = 245  # A glyph in a dark transition does not establish the active span.
        self.assertEqual(detect_pillarbox_span(raw), (0, 1600))
        raw[:] = 40
        raw[:280, :80] = raw[440:, :80] = 0  # A dark corner cannot span the measured band.
        raw[:, -110:-30] = 0  # A dark region away from the edge is not a pillarbox.
        self.assertEqual(detect_pillarbox_span(raw), (0, 1600))
        raw[:, :80] = 0
        raw[240, :80] = 40  # A non-black row interrupts the full strip.
        self.assertEqual(detect_pillarbox_span(raw), (0, 1600))

    def test_pillarbox_rois_and_controls_share_capture_mapping(self) -> None:
        raw = np.full((1080, 2400, 3), 40, np.uint8)
        raw[:, :90] = raw[:, -105:] = 0
        taps = []
        port = CallableDevicePort(capture_fn=lambda: raw, ocr_fn=lambda *_: [],
            tap_fn=lambda x, y: taps.append((x, y)) or True, map_inputs_to_raw=True,
            safe_inset_left=48, safe_inset_right=90)
        canvas = port.capture()
        layout = port.layout_of(canvas)
        self.assertEqual((layout.active_left, layout.active_right), (60, 1530))
        self.assertEqual(layout.roi_xywh_to_canvas((198, 178, 30, 30), "left"), (258, 178, 30, 30))
        for point, anchor, projected, expected in (
            ((198, 178), "left", (258, 178), (387, 267)),
            ((1210, 178), "right", (1440, 178), (2160, 267)),
        ):
            with self.subTest(anchor=anchor):
                self.assertEqual(layout.point_to_canvas(point, anchor), projected)
                self.assertTrue(port.tap(*point, anchor=anchor))
                self.assertTrue(port.tap(*projected))
                self.assertEqual(taps[-2:], [expected, expected])

    def test_pillarbox_boundary_uses_the_actual_resized_width(self) -> None:
        raw = np.full((734, 1633, 3), 40, np.uint8)
        raw[:, :79] = 0
        canvas, layout = capture_canvas(raw)
        self.assertEqual(canvas.shape, (720, 1602, 3))
        self.assertEqual(layout.active_left, 78)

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

    def test_tall_tablet_16_10_and_3_2_expand_projection(self) -> None:
        # 16:10 capture (1024x641 -> 1280x801 isotropic Unity Expand canvas, extra_height=+81)
        raw_16_10 = np.full((641, 1024, 3), 45, dtype=np.uint8)
        canvas_16_10, layout_16_10 = to_height_720p(raw_16_10)
        self.assertEqual(canvas_16_10.shape, (801, 1280, 3))
        self.assertTrue(layout_16_10.is_tall)
        self.assertFalse(layout_16_10.is_ultrawide)
        self.assertEqual(layout_16_10.extra_height, 81)
        self.assertEqual(layout_16_10.y_to_canvas(30, "top"), 30.0)
        self.assertAlmostEqual(layout_16_10.y_to_canvas(416, "center"), 456.5)
        self.assertEqual(layout_16_10.y_to_canvas(664, "bottom"), 745.0)
        self.assertEqual(layout_16_10.y_from_canvas(745, "bottom"), 664.0)
        td_16_10 = project_td_coords(layout_16_10)
        self.assertEqual(td_16_10["brake_drift"], (198, 626))  # 545 + 81 bottom anchor
        self.assertEqual(td_16_10["nitro"], (1082, 626))
        self.assertEqual(td_16_10["swipe_left_from"], (760, 400))  # 360 + 40 center anchor

        # 3:2 tablet capture (2420x1668 -> 1280x882 isotropic canvas, extra_height=+162)
        raw_3_2 = np.full((1668, 2420, 3), 45, dtype=np.uint8)
        canvas_3_2, layout_3_2 = to_height_720p(raw_3_2)
        self.assertEqual(canvas_3_2.shape, (882, 1280, 3))
        self.assertEqual(layout_3_2.extra_height, 162)

        # MaaFramework ADB short-side=720 frame on 16:10 tablet: raw (720, 1152) -> canvas (800, 1280)
        ctx = MagicMock()
        ctx.tasker.stopping = False
        ctx.tasker.controller.post_screencap.return_value.get.return_value = np.full((720, 1152, 3), 40, np.uint8)
        ctx.tasker.controller.post_click.return_value.wait.return_value = SimpleNamespace(succeeded=True)
        maa_16_10 = MaaDeviceAdapter(ctx)
        self.assertEqual(maa_16_10.capture().shape, (800, 1280, 3))
        # Canvas coordinate (535, 754) maps back by 1152/1280 = 0.9 -> (481, 679) inside 1152x720!
        self.assertTrue(maa_16_10.tap(535, 754))
        ctx.tasker.controller.post_click.assert_called_with(481, 679)
        # 720p reference point (640, 660, bottom) -> canvas (640, 740) -> controller (576, 666)
        self.assertTrue(maa_16_10.tap(640, 660, anchor="center", v_anchor="bottom"))
        ctx.tasker.controller.post_click.assert_called_with(576, 666)

    def test_cross_aspect_mp_hub_recognition_16_10_and_20_9(self) -> None:
        # Real 16:10 (1280x801) Multiplayer Hub boxes where bottom tabs sit at y=737..767 (>720)
        rows_16_10 = [
            _word("幽灵系列赛", 353, 457, 172, 37),
            _word("世界系列赛", 355, 495, 111, 23),
            _word("11天22小时", 352, 128, 117, 26),
            _word("试驾挑战", 640, 458, 138, 38),
            _word("大师系列赛", 639, 497, 117, 28),
            _word("04天22小时", 639, 129, 117, 22),
            _word("对决", 923, 453, 80, 47),
            _word("赛区V", 925, 487, 72, 32),
            _word("多人", 798, 737, 57, 37),
        ]
        self.assertIsNotNone(read_hub(rows_16_10))
        self.assertEqual(upper_entry(rows_16_10).text, "幽灵系列赛")
        trial_16_10 = locate_entry(rows_16_10, Event.TRIAL)
        self.assertIsNotNone(trial_16_10)
        self.assertEqual((trial_16_10.title, trial_16_10.remaining), ("试驾挑战", "04天22小时"))

        # 20:9 ultrawide (1600x720, dx=+160) Multiplayer Hub with frame passed
        frame_20_9 = np.zeros((720, 1600, 3), dtype=np.uint8)
        dx = 160
        rows_20_9 = [
            _word("幽灵系列赛", 355 + dx, 418, 165, 36),
            _word("世界系列赛", 355 + dx, 455, 110, 26),
            _word("11天22小时", 355 + dx, 91, 115, 24),
            _word("试驾挑战", 640 + dx, 417, 135, 36),
            _word("大师系列赛", 640 + dx, 452, 115, 26),
            _word("04天22小时", 640 + dx, 91, 115, 24),
            _word("对决", 925 + dx, 414, 78, 42),
            _word("赛区V", 925 + dx, 447, 70, 30),
            _word("多人", 798 + dx, 654, 55, 34),
        ]
        self.assertEqual(upper_entry(rows_20_9, frame=frame_20_9).point, (355 + dx, 418))
        trial_20_9 = locate_entry(rows_20_9, Event.TRIAL, frame=frame_20_9)
        self.assertIsNotNone(trial_20_9)
        self.assertEqual(trial_20_9.point, (640 + dx, 417))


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
