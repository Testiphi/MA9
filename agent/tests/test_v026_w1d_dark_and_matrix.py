"""Offline checks for asymmetric capture geometry and one-shot local contrast recovery."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from agent.tests.test_td_hud_reader import _render_progress_frame
from ma9_agent import track_recognizer as tracks
from ma9_agent.frame_decode import rgba_bytes_to_bgr
from ma9_agent.td_hud_reader import TDHudReader, TDProgressReader
from ma9_agent.td_race_adapter import _ProgressWithContrast, run_td_strategy_race
from ma9_agent.viewport import capture_canvas
from tools.emulator_resolution_matrix import PRESETS_BY_KEY, verify_case


HUD_PATH = Path(r"E:\hzz\work\MA9\debug\v026_dual_qa_20261229\mumu_r1_130s.png")


class CaptureGeometryTests(unittest.TestCase):
    def test_surface_raw_and_precropped_widths_do_not_imply_insets(self):
        for key, surface, raw in (("fhd_2408", 1606, 1605), ("fhd_2376", 1584, 1584)):
            case = verify_case(PRESETS_BY_KEY[key])
            self.assertTrue(case["ok"], case["errors"])
            self.assertEqual(case["geometry"]["surface_size"], [surface, 720])
            self.assertEqual(case["geometry"]["canvas_size"], [raw, 720])
        for width in (1606, 1605, 1560, 1584, 1280):
            canvas, layout = capture_canvas(np.full((720, width, 3), 96, np.uint8))
            self.assertEqual(canvas.shape, (720, width, 3))
            self.assertEqual((layout.safe_inset_left, layout.safe_inset_right), (0, 0))
            self.assertEqual(layout.point_to_canvas((198, 545), "left"), (198, 545))

    def test_asymmetric_bars_are_deducted_once_on_the_reported_side(self):
        for width, inset in ((1606, 44), (1605, 44), (1560, 44), (1280, 35)):
            for bar in ((0, 21, 44, 46) if width > 1280 else (0,)):
                for left, right in ((inset, 0), (0, inset)):
                    with self.subTest(width=width, bar=bar, left=left, right=right):
                        frame = np.full((720, width, 3), 96, np.uint8)
                        if bar:
                            frame[:, :bar] = 0
                            if right:
                                frame = frame[:, ::-1].copy()
                        _, layout = capture_canvas(frame, safe_inset_left=left, safe_inset_right=right)
                        self.assertEqual(layout.active_left, bar if left else 0)
                        self.assertEqual(width - layout.active_right, bar if right else 0)
                        self.assertEqual(layout.safe_inset_left, max(0, left - bar))
                        self.assertEqual(layout.safe_inset_right, max(0, right - bar))
                        dx = max(bar, inset)
                        self.assertEqual(layout.point_to_canvas((198, 545), "left"),
                                         (198 + (dx if left else 0), 545))
                        self.assertEqual(layout.point_to_canvas((1082, 545), "right"),
                                         (width - 198 - (dx if right else 0), 545))

    def test_rgba_2408_stride_9728_preserves_every_pixel(self):
        rgba = np.full((1080, 2432, 4), 255, np.uint8)
        y, x = np.ogrid[:1080, :2408]
        rgba[:, :2408, 0] = x % 251
        rgba[:, :2408, 1] = y % 253
        rgba[:, :2408, 2] = (x + y) % 239
        bgr = rgba_bytes_to_bgr(rgba.tobytes(), 2408, 1080, row_stride=9728)
        np.testing.assert_array_equal(bgr, rgba[:, :2408, 2::-1])


class DarkBannerTests(unittest.TestCase):
    def test_exact_mean_and_percentile_gates(self):
        for low, high, enabled in ((0, 12, True), (0, 11, False), (40, 56, False), (39, 55, True)):
            crop = np.full((10, 30, 3), low, np.uint8)
            crop[:, :10 if low == 0 else 15] = high
            before = crop.copy()
            result = tracks.stretch_dark_roi(crop)
            self.assertEqual(result is not None, enabled)
            if enabled:
                self.assertFalse(np.shares_memory(result, crop))
                np.testing.assert_array_equal(result, np.where(before == low, 0, 255))
            np.testing.assert_array_equal(crop, before)
        crop = np.zeros((10, 20, 3), np.uint8)
        crop[:2] = 15  # mean 3, enough contrast
        self.assertIsNone(tracks.stretch_dark_roi(crop))
        crop[:] = 14
        crop[:2] = 34
        crop[2:4] = 24
        crop[9, 9] = 255  # One bright outlier below 1% of the sample.
        stretched = tracks.stretch_dark_roi(crop)
        self.assertAlmostEqual(int(stretched[2, 0, 0]), 127, delta=2)

    @staticmethod
    def banner(background=12):
        frame = np.full((720, 1280, 3), 180, np.uint8)
        frame[10:220, 85:660] = background
        frame[56:88, 120:240] = 74
        frame[93:129, 120:330] = 74
        frame[134:159, 120:216] = (27, 9, 71)
        return frame

    @staticmethod
    def poll(frame, ocr):
        return tracks.recognize_mp_track_before_race(
            object(), tracks.TrackRecognizer(), timeout_s=0.5, monotonic=iter((0., 1.)).__next__,
            capture_fn=lambda _: frame, ocr_fn=ocr,
        )

    def test_dark_strips_and_empty_ocr_retry_on_copied_banner_only(self):
        frame = self.banner()
        before = frame.copy()
        words = [{"text": "沙漠高速"}, {"text": "沙漠狂奔"}]
        ocr = Mock(side_effect=[[], words])
        with patch.object(tracks, "_locate_banner_strips", wraps=tracks._locate_banner_strips) as locate:
            result = self.poll(frame, ocr)
        self.assertEqual(locate.call_count, 2)
        self.assertEqual(result.canonical_key, "沙漠高速/沙漠狂奔")
        self.assertTrue(result.banner_lit)
        self.assertEqual(ocr.call_count, 2)
        _, original, (x, y, w, h) = ocr.call_args_list[0].args
        _, crop, local = ocr.call_args_list[1].args
        self.assertIs(original, frame)
        self.assertEqual(local, (0, 0, w, h))
        self.assertFalse(np.shares_memory(frame, crop))
        np.testing.assert_array_equal(crop, tracks.stretch_dark_roi(frame[y:y+h, x:x+w]))
        np.testing.assert_array_equal(frame, before)

    def test_banner_retry_limits(self):
        hit = [{"text": "沙漠高速"}, {"text": "沙漠狂奔"}]
        for words, calls in ((hit, 1), ([{"text": "LOADING"}], 1), (None, 2), ([], 2)):
            ocr = Mock(return_value=words)
            self.poll(self.banner(), ocr)
            self.assertEqual(ocr.call_count, calls)
        normal = cv2.convertScaleAbs(self.banner(24), alpha=3.3)
        ocr = Mock(return_value=[])
        with patch.object(tracks, "_locate_banner_strips", wraps=tracks._locate_banner_strips) as locate:
            self.poll(normal, ocr)
        self.assertEqual((locate.call_count, ocr.call_count), (1, 1))
        for value in (0, 18, 48):
            ocr = Mock()
            self.poll(np.full_like(normal, value), ocr)
            ocr.assert_not_called()


class DarkProgressTests(unittest.TestCase):
    def check_read(self, frame, expected, extra_calls):
        reader = TDProgressReader()
        before = frame.copy()
        with patch.object(reader, "_read_roi_band", wraps=reader._read_roi_band) as band:
            primary = reader.read_raw(frame)
            baseline = band.call_count
            band.reset_mock()
            result = _ProgressWithContrast(reader).read_raw(frame)
            self.assertEqual(band.call_count, baseline + extra_calls)
        self.assertEqual(result.raw_progress, expected)
        if extra_calls:
            self.assertIsNone(primary.raw_progress)
        else:
            self.assertEqual(result, primary)
        np.testing.assert_array_equal(frame, before)

    def test_synthetic_retry_and_normal_or_flat_misses(self):
        dark = cv2.convertScaleAbs(_render_progress_frame(42), alpha=0.11)
        local = np.full_like(dark, 195)
        local[54:86, 168:254] = dark[54:86, 168:254]
        self.check_read(local, 42, 1)
        wide = np.full((720, 1606, 3), 5, np.uint8)
        wide[54:86, 212:298] = dark[54:86, 168:254]
        self.check_read(capture_canvas(wide, safe_inset_left=44)[0], 42, 1)
        pillarboxed = np.pad(local, ((0, 0), (163, 163), (0, 0)))
        canvas, layout = capture_canvas(pillarboxed, safe_inset_left=44)
        self.assertEqual((layout.active_left, layout.active_width, layout.safe_inset_left), (163, 1280, 0))
        self.check_read(canvas, 42, 1)
        self.check_read(_render_progress_frame(42), 42, 0)
        for low, high, extra in ((0, 0, 0), (14, 25, 0), (40, 56, 0), (6, 18, 1)):
            frame = np.full_like(dark, low)
            frame[54:70, 168:254] = high
            self.check_read(frame, None, extra)

    @unittest.skipUnless(HUD_PATH.is_file(), "local MuMu HUD fixture unavailable")
    def test_mumu_hud_zero_is_a_hit_and_deeper_dim_recovers(self):
        frame = cv2.imdecode(np.fromfile(HUD_PATH, np.uint8), cv2.IMREAD_COLOR)
        self.check_read(frame, 0, 0)
        self.check_read(cv2.convertScaleAbs(frame, alpha=0.30), 0, 0)
        self.check_read(cv2.convertScaleAbs(frame, alpha=0.10), 0, 1)

    def test_adapter_updates_tracker_once_and_restores_injected_reader(self):
        reader = TDHudReader()
        tracker = reader.progress_tracker
        original = tracker.reader
        frame = cv2.convertScaleAbs(_render_progress_frame(3), alpha=0.11)
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=object()))
        with patch.object(tracker, "update_from_result", wraps=tracker.update_from_result) as update:
            with self.assertRaisesRegex(RuntimeError, "end offline capture"):
                run_td_strategy_race(
                    context, hud_reader=reader, enable_route_retry=False, tick_interval_s=0,
                    capture_fn=Mock(side_effect=[frame, RuntimeError("end offline capture")]),
                )
        self.assertIs(tracker.reader, original)
        self.assertEqual(update.call_count, 1)
        self.assertEqual(update.call_args.args[0].raw_progress, 3)
        self.assertEqual((tracker.n_accepted, tracker.n_rejected), (1, 0))


if __name__ == "__main__":
    unittest.main()
