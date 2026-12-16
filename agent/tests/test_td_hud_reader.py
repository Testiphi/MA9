"""Offline unit tests for MA9's zero-OCR progress reader, 14px nitro bar detector, and TD HUD facade."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.race_controller import ScreenState, StrategyV2Controller
from ma9_agent.race_strategy_schema import STRATEGY_V2_SCHEMA_VERSION
from ma9_agent.td_hud_reader import (
    DEFAULT_PROGRESS_TEMPLATE_NPZ,
    MonotonicProgressTracker,
    TDHudReader,
    TDProgressReader,
    TDRouteIconDetector,
    read_nitro_bar,
)


def _render_progress_frame(
    progress: int | None,
    *,
    bg_bgr: tuple[int, int, int] = (35, 35, 45),
    shape: tuple[int, int] = (720, 1280),
) -> np.ndarray:
    """Render a synthetic 720p (or upscaled 1080p) BGR frame with calibrated progress digits."""
    frame = np.full((720, 1280, 3), bg_bgr, dtype=np.uint8)
    if progress is not None:
        with np.load(DEFAULT_PROGRESS_TEMPLATE_NPZ) as data:
            digits = data["digits"]
            pct = data["pct"]
            y_lo = int(data["y_slice"][0])
            w_dig = int(data["w_dig"])
            w_pct = int(data["w_pct"])
            h_tpl = int(data["y_slice"][1]) - y_lo

        def stamp(patch: np.ndarray, x_local: int) -> None:
            norm = patch / max(float(patch.max()), 1.0)
            y0 = TDProgressReader.ROI_Y0 + y_lo
            x0 = TDProgressReader.ROI_X0 + x_local
            region = frame[y0 : y0 + h_tpl, x0 : x0 + patch.shape[1]].astype(np.float32)
            blended = region * (1.0 - norm[:, :, None]) + 250.0 * norm[:, :, None]
            frame[y0 : y0 + h_tpl, x0 : x0 + patch.shape[1]] = np.clip(blended, 0, 255).astype(np.uint8)

        x_pct = 52 if progress >= 10 else 44
        stamp(pct, x_pct)
        stamp(digits[progress % 10], x_pct - 16)
        if progress >= 10:
            stamp(digits[(progress // 10) % 10], x_pct - 32)
        if progress == 100:
            stamp(digits[1], x_pct - 45)

    if shape != (720, 1280):
        frame = cv2.resize(frame, (shape[1], shape[0]), interpolation=cv2.INTER_LINEAR)
    return frame


def _paint_nitro_bar(
    frame_bgr: np.ndarray,
    *,
    fill_ratio: float,
    fill_rgb: tuple[int, int, int],
    pink_border: bool = False,
    blue_zone_cols: tuple[int, int] | None = None,
) -> np.ndarray:
    """Paint a canonical 1280x720 nitro bar onto a BGR frame."""
    out = frame_bgr.copy()
    fill_bgr = (fill_rgb[2], fill_rgb[1], fill_rgb[0])
    # Dark bar background
    out[36:54, 436:844] = (30, 30, 30)
    cols = int(round(404 * max(0.0, min(1.0, fill_ratio))))
    if cols > 0:
        out[38:52, 438 : 438 + cols] = fill_bgr
    if blue_zone_cols is not None:
        c0, c1 = blue_zone_cols
        # Cyan perfect nitro segment (RGB ~ 30, 210, 250 -> BGR 250, 210, 30)
        out[38:52, 438 + c0 : 438 + c1] = (250, 210, 30)
    if pink_border:
        # Pink/magenta SW glow border (RGB ~ 245, 70, 220 -> BGR 220, 70, 245)
        out[30:35, 450:830] = (220, 70, 245)
        out[55:60, 450:830] = (220, 70, 245)
    return out


def _paint_td_icons(frame_bgr: np.ndarray, xs: tuple[int, ...], selected_idx: int) -> np.ndarray:
    """Paint canonical TouchDrive route circles at cy=127 onto a 1280x720 BGR frame."""
    out = frame_bgr.copy()
    cy = 127
    yy, xx = np.mgrid[-42:43, -42:43]
    rr = np.hypot(xx, yy)
    for idx, cx in enumerate(xs):
        patch = out[cy - 42 : cy + 43, cx - 42 : cx + 43]
        if idx == selected_idx:
            # Vivid TouchDrive blue interior (RGB ~ 30, 140, 230 -> BGR 230, 140, 30) + white ring
            patch[rr <= 32.0] = (230, 140, 30)
            patch[(rr >= 33.0) & (rr <= 35.5)] = (245, 245, 245)
        else:
            # Dark gray unselected interior + light gray ring + white vertical arrow glyph
            patch[rr <= 27.5] = (45, 45, 45)
            patch[(rr >= 28.0) & (rr <= 30.5)] = (210, 210, 210)
        # Simple white upright arrow glyph inside r <= 18
        patch[(np.abs(xx) <= 4) & (np.abs(yy) <= 15)] = (248, 248, 248)
    return out


class TDProgressReaderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.reader = TDProgressReader()

    def test_portable_template_is_relative_to_its_own_marked_package(self):
        from tempfile import TemporaryDirectory
        from ma9_agent.td_hud_reader import _default_progress_template
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "测试包"
            source = root / "agent/ma9_agent/td_hud_reader.py"
            bundled = root / "agent/ma9-agent/_internal/ma9_agent/td_hud_reader.py"
            bundled.parent.mkdir(parents=True)
            digits = Path("data/generated/td_progress_digits.npz")
            self.assertEqual(_default_progress_template(source), root / digits)
            self.assertNotEqual(_default_progress_template(bundled), root / digits)
            (root / ".ma9-portable-root").touch()
            self.assertEqual(_default_progress_template(bundled), root / digits)
            self.assertEqual(_default_progress_template(source), root / digits)
            self.assertNotEqual(_default_progress_template(root / "other/_internal/ma9_agent/reader.py"), root / digits)

    def test_reads_single_two_and_three_digit_progress_in_bgr_and_rgb(self) -> None:
        for val in (0, 5, 9, 10, 42, 87, 99, 100):
            with self.subTest(progress=val):
                bgr = _render_progress_frame(val)
                res_bgr = self.reader.read_raw(bgr, bgr=True)
                self.assertEqual(res_bgr.raw_progress, val)
                self.assertGreaterEqual(res_bgr.confidence, 0.85)

                rgb = bgr[:, :, ::-1]
                res_rgb = self.reader.read_raw(rgb, bgr=False)
                self.assertEqual(res_rgb.raw_progress, val)

    def test_handles_bright_sky_and_1080p_resolution(self) -> None:
        # Vivid blue sky background (high B/G saturation) should be suppressed cleanly
        sky_bgr = _render_progress_frame(64, bg_bgr=(230, 150, 30))
        res_sky = self.reader.read_raw(sky_bgr, bgr=True)
        self.assertEqual(res_sky.raw_progress, 64)
        self.assertGreaterEqual(res_sky.confidence, 0.75)

        # 1920x1080 fast stride path
        f1080 = _render_progress_frame(37, shape=(1080, 1920))
        res_1080 = self.reader.read_raw(f1080, bgr=True)
        self.assertEqual(res_1080.raw_progress, 37)
        self.assertGreaterEqual(res_1080.confidence, 0.70)

    def test_rejects_non_race_blank_frames(self) -> None:
        blank = _render_progress_frame(None)
        res = self.reader.read_raw(blank, bgr=True)
        self.assertIsNone(res.raw_progress)
        self.assertEqual(res.confidence, 0.0)

    def test_monotonic_tracker_jump_confirmation_and_outlier_rejection(self) -> None:
        tracker = MonotonicProgressTracker(self.reader, max_jump=25, large_jump_confirm_thresh=6)
        p0, _, ok0 = tracker.update(_render_progress_frame(1), 0.5)
        self.assertTrue(ok0)
        self.assertEqual(p0, 1)

        # Small increment (1 -> 6, delta=5 <= 6) accepted immediately
        p1, _, ok1 = tracker.update(_render_progress_frame(6), 1.0)
        self.assertTrue(ok1)
        self.assertEqual(p1, 6)

        # Implausible jump (6 -> 80, delta=74 > 25) rejected immediately
        p_bad, _, ok_bad = tracker.update(_render_progress_frame(80), 1.2)
        self.assertFalse(ok_bad)
        self.assertEqual(p_bad, 6)

        # Backward frame (6 -> 3) rejected
        p_back, _, ok_back = tracker.update(_render_progress_frame(3), 1.4)
        self.assertFalse(ok_back)
        self.assertEqual(p_back, 6)

        # Moderate jump (6 -> 16, delta=10 > 6) requires 2 confirming frames
        p_pend, _, ok_pend = tracker.update(_render_progress_frame(16), 2.0)
        self.assertFalse(ok_pend)
        self.assertEqual(p_pend, 6)
        p_conf, _, ok_conf = tracker.update(_render_progress_frame(17), 2.2)
        self.assertTrue(ok_conf)
        self.assertEqual(p_conf, 17)


class NitroBarAndHudReaderTest(unittest.TestCase):
    def test_classifies_all_nitro_bar_stages_in_bgr_and_rgb(self) -> None:
        base = np.full((720, 1280, 3), (30, 30, 30), dtype=np.uint8)

        # Empty
        r_empty = read_nitro_bar(base, bgr=True)
        self.assertEqual(r_empty.nitro_stage, "empty")
        self.assertFalse(r_empty.sw_ready)
        self.assertFalse(r_empty.in_perfect_blue_zone)

        # Pure yellow active nitro
        f_yellow = _paint_nitro_bar(base, fill_ratio=0.70, fill_rgb=(245, 200, 30))
        r_yellow = read_nitro_bar(f_yellow, bgr=True)
        self.assertEqual(r_yellow.nitro_stage, "yellow")
        self.assertFalse(r_yellow.in_perfect_blue_zone)
        self.assertAlmostEqual(r_yellow.nitro_fill, 0.70, delta=0.03)

        # Yellow bar with localized cyan perfect-blue bracket (~9% width -> in_perfect_blue_zone=True)
        f_zone = _paint_nitro_bar(base, fill_ratio=0.75, fill_rgb=(245, 200, 30), blue_zone_cols=(140, 175))
        r_zone = read_nitro_bar(f_zone, bgr=True)
        self.assertEqual(r_zone.nitro_stage, "yellow")
        self.assertTrue(r_zone.in_perfect_blue_zone)
        # RGB parity check
        r_zone_rgb = read_nitro_bar(f_zone[:, :, ::-1], bgr=False)
        self.assertEqual(r_zone_rgb, r_zone)

        # Orange nitro
        f_orange = _paint_nitro_bar(base, fill_ratio=0.60, fill_rgb=(245, 100, 20))
        r_orange = read_nitro_bar(f_orange, bgr=True)
        self.assertEqual(r_orange.nitro_stage, "orange")
        self.assertFalse(r_orange.in_perfect_blue_zone)

        # Active Blue Perfect Nitro
        f_blue = _paint_nitro_bar(base, fill_ratio=0.55, fill_rgb=(30, 210, 250))
        r_blue = read_nitro_bar(f_blue, bgr=True)
        self.assertEqual(r_blue.nitro_stage, "blue_perfect")
        self.assertFalse(r_blue.in_perfect_blue_zone)

        # Full bar + pink glow border -> sw_ready
        f_sw = _paint_nitro_bar(base, fill_ratio=1.0, fill_rgb=(245, 210, 40), pink_border=True)
        r_sw = read_nitro_bar(f_sw, bgr=True)
        self.assertEqual(r_sw.nitro_stage, "sw_ready")
        self.assertTrue(r_sw.sw_ready)

        # Active Purple Shockwave
        f_purple = _paint_nitro_bar(base, fill_ratio=0.80, fill_rgb=(235, 60, 235), pink_border=True)
        r_purple = read_nitro_bar(f_purple, bgr=True)
        self.assertEqual(r_purple.nitro_stage, "purple_sw")

    def test_route_icon_detector_identifies_two_and_three_slots(self) -> None:
        det = TDRouteIconDetector()
        base = np.full((720, 1280, 3), (80, 110, 90), dtype=np.uint8)
        icons0, sel0 = det.detect(base, bgr=True)
        self.assertEqual((len(icons0), sel0), (0, -1))

        f2 = _paint_td_icons(base, (601, 678), selected_idx=1)
        icons2, sel2 = det.detect(f2, bgr=True)
        self.assertEqual(len(icons2), 2)
        self.assertEqual(sel2, 1)

        f3 = _paint_td_icons(base, (563, 640, 717), selected_idx=0)
        icons3, sel3 = det.detect(f3, bgr=True)
        self.assertEqual(len(icons3), 3)
        self.assertEqual(sel3, 0)

    def test_end_to_end_hud_reader_drives_strategy_v2_controller(self) -> None:
        strategy = {
            "schema_version": STRATEGY_V2_SCHEMA_VERSION,
            "city": "沙漠高速",
            "track": "桥间争霸",
            "status": "verified_live",
            "nitro_policy": {
                "auto_sw": True,
                "auto_perfect_blue": True,
                "sw_suppress_ranges": [],
                "blue_suppress_ranges": [],
                "fallback_nitro_interval_ms": 5000,
                "min_nitro_for_fallback": 0.40,
            },
            "actions": [
                {"id": "launch", "progress_gte": 2, "not_after": 8, "action": "nitro_yellow"},
                {"id": "left_fork", "progress_gte": 12, "not_after": 18, "action": "swipe_left"},
            ],
        }
        hud_reader = TDHudReader(detect_icons=True)
        ctrl = StrategyV2Controller(strategy, wait_for_icons=True)

        # Frame 0: loading screen (no progress digits) -> guard:no_progress
        cmd0, r0 = hud_reader.step_controller(ctrl, _render_progress_frame(None), 0.2)
        self.assertEqual(cmd0.source, "guard:no_progress")
        self.assertIsNone(r0.progress_for_controller)

        # Frame 1: progress=2% -> fires launch nitro_yellow
        f1 = _paint_nitro_bar(_render_progress_frame(2), fill_ratio=0.45, fill_rgb=(245, 200, 30))
        cmd1, r1 = hud_reader.step_controller(ctrl, f1, 1.0)
        self.assertEqual(r1.accepted_progress, 2)
        self.assertEqual(cmd1.nitro_cmd, "tap_1")
        self.assertIn("launch:nitro_yellow", cmd1.reasons)

        # Frame 2: progress=12% with 3 TD icons (right selected) -> fires swipe_left
        hud_reader.step_controller(ctrl, _render_progress_frame(7), 2.0)
        f2 = _paint_td_icons(_render_progress_frame(12), (563, 640, 717), selected_idx=2)
        cmd2, r2 = hud_reader.step_controller(ctrl, f2, 3.0)
        self.assertEqual(r2.hud_snapshot.icon_count, 3)
        self.assertEqual(r2.hud_snapshot.selected_icon_idx, 2)
        self.assertEqual(cmd2.route_cmd, "swipe_left")

        # Frame 3: progress=16% with SW ready -> auto_sw fires double_tap
        f3 = _paint_nitro_bar(_render_progress_frame(16), fill_ratio=1.0, fill_rgb=(245, 210, 40), pink_border=True)
        cmd3, r3 = hud_reader.step_controller(ctrl, f3, 4.0)
        self.assertTrue(r3.hud_snapshot.sw_ready)
        self.assertEqual(cmd3.nitro_cmd, "double_tap")
        self.assertIn("auto_sw", cmd3.reasons)

        # Frame 4: result interrupt overrides everything
        cmd4, _ = hud_reader.step_controller(ctrl, f3, 4.5, screen=ScreenState.RESULT)
        self.assertEqual(cmd4.source, "interrupt")

    def test_real_tracked_race_captures_when_present(self) -> None:
        captures = ROOT / "captures"
        samples = [
            ("多人游戏_比赛中_神山垭口_坠落_进度18.png", 18, "yellow", 2),
            ("多人游戏_比赛中_神山垭口_坠落_进度50.png", 50, "sw_ready", 0),
            ("多人游戏_比赛中_神山垭口_坠落_进度67.png", 67, "sw_ready", 0),
            ("多人游戏_比赛中_神山垭口_坠落_进度78.png", 78, "sw_ready", 3),
            ("多人游戏_比赛中_神山垭口_坠落_进度91.png", 91, "sw_ready", 2),
        ]
        if not all((captures / name).is_file() for name, *_ in samples):
            self.skipTest("tracked race captures unavailable")
        reader = TDProgressReader()
        icon_det = TDRouteIconDetector()
        for name, expected_p, expected_stage, expected_icons in samples:
            with self.subTest(sample=name):
                img = cv2.imdecode(np.fromfile(str(captures / name), dtype=np.uint8), cv2.IMREAD_COLOR)
                pr = reader.read_raw(img, bgr=True)
                ni = read_nitro_bar(img, bgr=True)
                ics, _ = icon_det.detect(img, bgr=True)
                self.assertEqual(pr.raw_progress, expected_p)
                self.assertGreaterEqual(pr.confidence, 0.85)
                self.assertEqual(ni.nitro_stage, expected_stage)
                self.assertEqual(len(ics), expected_icons)


if __name__ == "__main__":
    unittest.main()
