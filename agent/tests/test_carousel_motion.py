"""Native post-swipe samples, bounded motion polling and at most one confirmed trim."""
import os
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from engine_kit import VirtualClock
from ma9_agent.engine.canvas_gestures import correction, horizontal_shift, settled_frame
from ma9_agent.engine.car_picker.scroll_driver import GarageScrollDriver, _car_rows
from ma9_agent.engine.evidence import Risk
from ma9_agent.engine.gallery_navigation import _gallery_strip
from ma9_agent.engine.recovery import FaultError


class MotionTests(unittest.TestCase):
    def test_late_coast_no_ocr_and_never_more_than_two_point_two_seconds(self):
        clock = VirtualClock()
        observer = Mock()
        values = iter([0, 64, 160, 230, 230])
        observer.glance.side_effect = lambda: NS(frame=np.full((8, 8), next(values), np.uint8))
        self.assertEqual(settled_frame(observer, clock, lambda f: f)[0, 0], 230)
        self.assertLess(clock.now, .7)
        observer.look.assert_not_called()
        start = clock.now
        observer.glance.side_effect = lambda: NS(frame=np.full((8, 8), 80*(observer.glance.call_count%2), np.uint8))
        self.assertIsNone(settled_frame(observer, clock, lambda f: f))
        self.assertLessEqual(clock.now-start, 2.2)
        self.assertGreater(clock.now-start, 1.9)

    def test_small_error_no_texture_and_different_row_offsets_never_correct(self):
        frame = np.zeros((720, 1280, 3), np.uint8)
        self.assertIsNone(horizontal_shift(frame, frame, 660))
        for actual in (None, 0, -520, 642, 15):
            self.assertIsNone(correction(frame, (980, 345), (320, 345), actual))
        image = np.random.default_rng(7).integers(0, 256, frame.shape, dtype=np.uint8)
        after = np.roll(image, -400, axis=1)
        after[360:] = np.roll(after[360:], 40, axis=1)
        self.assertIsNone(horizontal_shift(image, after, 660))

    def test_measure_both_directions_and_revalidate_before_exactly_one_trim(self):
        for dx in (402, 853, -402, -853):
            for dialog in (True, False):
                with self.subTest(dx=dx, dialog=dialog):
                    self._step(dx, dialog)

    def _step(self, shift, blocked):
        clock, gate = VirtualClock(), Mock()
        image = np.random.default_rng(43).integers(0, 256, (720, 1280, 3), dtype=np.uint8)
        value = NS(frame=image)
        movements = []
        def swipe(a, b, duration):
            movements.append(a[0]-b[0])
            value.frame = np.roll(value.frame, -shift if len(movements) == 1 else b[0]-a[0], axis=1)
            return True

        def read(**kw):
            modal = bool(blocked and movements)
            return NS(page="conflict" if modal else "garage", spec=NS(hazard=False, modal=modal),
                      risk=NS(level=Risk.CLEAR), read=NS(provisional=False), complete=True, facts={},
                      obs=NS(frame=value.frame, once=lambda _: False, ocr_reused=False))

        gate.observer.glance.side_effect = lambda: NS(frame=value.frame)
        gate.look.side_effect = read
        driver = GarageScrollDriver(gate, clock, swipe, origin_detector=None)
        args = dict(direction="next" if shift > 0 else "prev", before=read())
        if blocked:
            with self.assertRaisesRegex(FaultError, "conflict"):
                driver.step(**args)
            self.assertEqual(len(movements), 1)
        else:
            self.assertTrue(driver.step(**args)[0])
            self.assertEqual(movements, [movements[0], movements[0]-shift])
            self.assertEqual(horizontal_shift(image, value.frame, movements[0]), movements[0])
        self.assertEqual(gate.foreign_input.call_count, len(movements))
        gate.press.assert_not_called()

    @unittest.skipUnless(os.environ.get("MA9_SCROLL_SAMPLES"), "private paired frames stay local")
    def test_real_garage_and_gallery_motion(self):
        base = Path(os.environ["MA9_SCROLL_SAMPLES"])
        for folder, index, measure, expected in (("P0-1-M4", 13, _gallery_strip, -703),
                                                 ("P0-1-M5", 6, _car_rows, -754),
                                                 ("P0-1-M5", 8, _car_rows, 643),
                                                 ("P0-1-Y5", 9, _car_rows, 407)):
            def sample(i):
                path = base/folder/f"s{i:04d}.png"
                image = cv2.imdecode(np.fromfile(path, np.uint8), 1)
                return measure(cv2.resize(image, (1280, 802 if "-Y" in folder else 720)))
            delta = horizontal_shift(sample(index-1), sample(index), expected)
            self.assertAlmostEqual(delta, expected, delta=2)
