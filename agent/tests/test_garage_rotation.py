"""A phone rotation cannot authorize a stale garage correction or selection."""
from itertools import chain, repeat
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from engine_kit import VirtualClock
from ma9_agent.device_port import CallableDevicePort
from ma9_agent.engine.car_picker.scroll_driver import GarageScrollDriver, carousel_distance
from ma9_agent.engine.evidence import PageCatalog, PageRead, PageSpec
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.recovery import Fault, FaultError
from ma9_agent.viewport import capture_canvas


class GarageRotationTests(TestCase):
    def setUp(self):
        self.clock = VirtualClock()
        self.portrait = np.zeros((1584, 720, 3), np.uint8)
        self.first = np.full((720, 1584, 3), 150, np.uint8)
        self.first[190:665] = np.random.default_rng(19).integers(0, 256, (475, 1584, 3), np.uint8)
        self.second = np.roll(self.first, -400, axis=1)
        self.read = Mock(return_value=PageRead())
        self.ocr = Mock(return_value=[])
        self.swipe = Mock(return_value=True)

    def observer(self, frames):
        port = CallableDevicePort(capture_fn=lambda: next(frames), ocr_fn=self.ocr, safe_inset_left=78)
        catalog = PageCatalog([PageSpec("garage", self.read)])
        return Observer(port.capture, self.ocr, catalog, self.clock, lambda: False)

    def driver(self, resumed):
        # Arrival, pre-swipe check, two steady samples, OCR, then a rotation on the trim check.
        frames = chain([self.first, self.first, self.second, self.second, self.second,
                        self.portrait], repeat(resumed))
        obs = self.observer(frames)
        gate = SimpleNamespace(observer=obs, look=obs.look, foreign_input=obs.invalidate_cache)
        return GarageScrollDriver(gate, self.clock, self.swipe, origin_detector=None), obs.look()

    def test_no_page_read_or_ocr_until_landscape(self):
        observer = self.observer(iter((self.portrait, self.first)))
        bad = observer.look()
        self.assertIsNone(bad.page)
        self.assertFalse(bad.complete)
        self.read.assert_not_called()
        self.ocr.assert_not_called()
        self.assertEqual(observer.look().page, "garage")
        self.ocr.assert_called_once()

    def test_rotation_before_trim_reacquires_garage_without_second_swipe(self):
        driver, before = self.driver(self.second)
        self.assertTrue(driver.step("next", before=before)[0])
        self.swipe.assert_called_once()
        self.assertGreater(driver.last_settled.obs.seq, 6)
        self.assertEqual(self.ocr.call_count, 3)

    def test_persistent_portrait_discards_stale_selection_and_stops_polling(self):
        driver, before = self.driver(self.portrait)
        with self.assertRaises(FaultError) as raised:
            driver.step("next", before=before)
        self.assertEqual(raised.exception.fault, Fault.TRANSIENT)
        self.assertIsNone(driver.last_settled)
        self.swipe.assert_called_once()
        self.assertLess(self.clock.now, 2.5)

    def test_identical_pixels_after_cutout_flip_are_not_same_observation(self):
        left, _ = capture_canvas(self.first.copy(), safe_inset_left=78)
        right, _ = capture_canvas(self.first.copy(), safe_inset_right=78)
        self.assertGreater(carousel_distance(left, right), 2.8)
