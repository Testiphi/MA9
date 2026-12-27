"""Port-level regressions for geometry changes and rejected frame captures."""
from unittest import TestCase
import numpy as np

from ma9_agent.device_port import CallableDevicePort


class CaptureChangeTests(TestCase):
    def setUp(self):
        self.frame = np.full((720, 1600, 3), 32, np.uint8)
        self.sent = []
        self.releases = []
        self.port = CallableDevicePort(
            capture_fn=lambda: self.frame, ocr_fn=lambda *_: [], safe_inset_left=78, map_inputs_to_raw=True,
            tap_fn=lambda *xy: self.sent.append(xy) or True, swipe_fn=lambda *args: self.sent.append(args) or True,
            touch_move_fn=lambda *args: self.sent.append(args) or True, touch_down_fn=lambda *_: False,
            touch_up_fn=lambda slot: self.releases.append(slot) or True, supports_multitouch=False)

    def test_capture_time_inset_does_not_move_with_a_later_frame(self):
        old = self.port.capture()
        self.port.update_safe_insets(0, 78)
        self.frame = self.frame.copy()
        new = self.port.capture()
        self.assertEqual(self.port.layout_of(old).safe_inset_left, 78)
        self.assertEqual(self.port.layout_of(new).safe_inset_left, 0)
        self.assertEqual(self.port.layout_of(new).safe_inset_right, 78)

    def test_failed_portrait_capture_blocks_old_touches_until_fresh_landscape(self):
        self.port.capture()
        self.frame = np.full((1600, 720, 3), 32, np.uint8)
        with self.assertRaises(ValueError):
            self.port.capture()
        self.assertFalse(self.port.tap(400, 500))
        self.assertFalse(self.port.swipe(300, 300, 750, 300))
        self.assertFalse(self.port.touch_down(300, 320))
        self.assertEqual(self.sent, [])
        self.frame = np.full((900, 1600, 3), 32, np.uint8)
        self.port.capture()
        self.assertFalse(self.port.tap(1440, 410))
        self.assertFalse(self.port.tap(1440, 410, anchor="left"))
        self.assertFalse(self.port.tap(700, 721, v_anchor="bottom"))
        self.assertFalse(self.port.swipe(400, 300, 1390, 300))
        self.assertTrue(self.port.tap(640, 360))
        self.assertEqual(self.sent[0][:2], (800, 450))

    def test_no_synthetic_swipe_can_cross_a_geometry_boundary(self):
        self.port.capture()
        self.assertTrue(self.port.touch_down(1440, 620, contact=3))
        self.assertTrue(self.port.touch_move(740, 320, contact=3))
        self.frame = np.full((800, 1280, 3), 32, np.uint8)
        self.port.capture()
        self.assertFalse(self.port.touch_move(660, 330, contact=3))
        self.assertFalse(self.port.touch_up(contact=3))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.releases, [3])
        self.assertTrue(self.port.touch_down(800, 320, contact=3))
        self.assertTrue(self.port.touch_move(500, 320, contact=3))
        self.assertTrue(self.port.touch_up(contact=3))
        self.assertEqual(self.sent[0][:4], (800, 320, 500, 320))

    def test_pending_swipe_cannot_survive_recapture_even_if_surface_size_matches(self):
        self.port.capture()
        self.assertTrue(self.port.touch_down(1440, 620, contact=1))
        self.assertTrue(self.port.touch_move(740, 320, contact=1))
        self.port.capture()
        self.assertFalse(self.port.touch_up(contact=1))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.releases, [1])
