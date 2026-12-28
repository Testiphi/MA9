"""Synthetic control shapes for decorated phone borders and dark top-bar samples."""
from pathlib import Path
from unittest import TestCase

import cv2
import numpy as np

from ma9_agent.popup_vision import is_modal_top_bar_dimmed
from ma9_agent.screen_evidence import back_arrow_point, navigation_template
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame


def decorated(width=1680, glyph="left", light=245):
    frame = np.full((720, width, 3), 32, np.uint8)
    margin = (width - 1560) // 2
    plate = np.int32([[0, 0], [172, 0], [0, 172]]) + [margin, 0]
    cv2.fillConvexPoly(frame, plate.astype(np.int32), (light,) * 3)
    shapes = {
        "left": [[(89, 20), (73, 35), (89, 50)]],
        "right": [[(73, 20), (89, 35), (73, 50)]],
        "cross": [[(73, 20), (89, 50)], [(89, 20), (73, 50)]],
        "slash": [[(73, 20), (89, 50)]],
        "blank": [],
    }
    for points in shapes[glyph]:
        cv2.polylines(frame, [np.int32(points) + np.int32((margin, 0))], False, (15,) * 3, 2)
    return frame


def dashboard():
    frame = np.full((720, 1680, 3), 32, np.uint8)
    frame[29:51, 164:224] = 240
    frame[49:55, 164:171] = frame[49:55, 217:224] = 240
    cv2.polylines(frame, [np.int32([(171, 29), (177, 19), (211, 19), (217, 29)])], False, (240,) * 3, 1)
    cv2.circle(frame, (1551, 36), 16, (243,) * 3, -1)
    for angle in np.arange(8) * np.pi / 4:
        tip = (1551 + round(20*np.cos(angle)), 36 + round(20*np.sin(angle)))
        cv2.line(frame, (1551, 36), tip, (243,) * 3, 4)
    cv2.circle(frame, (1551, 36), 9, (24,) * 3, -1)
    return frame


class DecoratedTopBarTests(TestCase):
    def test_uses_real_chevron_without_changing_active_span_or_touch_projection(self):
        for width in (1570, 1600, 1680):
            frame, layout = capture_canvas(decorated(width))
            self.assertEqual((layout.active_left, layout.active_right), (0, width))
            self.assertEqual(back_arrow_point(frame, with_kind=True), ("wide", ((width-1560)//2 + 81, 35)))
        raw = cv2.resize(decorated(), (2100, 900))
        frame, layout = capture_canvas(raw)
        x, y = layout.canvas_point_to_raw(back_arrow_point(frame))
        self.assertAlmostEqual(x, 176, delta=2)
        self.assertAlmostEqual(y, 44, delta=2)

    def test_rejects_reversed_arrow_cross_slope_dark_plate_and_covered_arrow(self):
        for glyph in ("right", "cross", "slash", "blank"):
            self.assertIsNone(back_arrow_point(decorated(glyph=glyph)), glyph)
        self.assertIsNone(back_arrow_point(decorated(light=153)))
        frame = decorated()
        bind_capture(frame, layout=layout_of_frame(frame), overlay=(139, 22, 170, 50))
        self.assertIsNone(back_arrow_point(frame))

    def test_gear_and_car_must_both_be_lit_and_uncovered(self):
        self.assertFalse(is_modal_top_bar_dimmed(dashboard()))
        self.assertFalse(is_modal_top_bar_dimmed(dashboard()[:, :, ::-1], bgr=False))
        self.assertTrue(is_modal_top_bar_dimmed(dashboard() // 2))
        for start, end in ((164, 224), (1528, 1575)):
            frame = dashboard()
            bind_capture(frame, layout=layout_of_frame(frame), overlay=(start, 19, end, 48))
            self.assertTrue(is_modal_top_bar_dimmed(frame))
            for fill in (25, 255):
                frame = dashboard()
                frame[12:61, start:end] = fill
                self.assertTrue(is_modal_top_bar_dimmed(frame))

    def test_tall_gallery_with_sample_on_chevron_requires_the_house(self):
        frame = np.full((802, 1280, 3), 30, np.uint8)
        frame[:48, :58] = 245
        cv2.polylines(frame, [np.int32([(44, 16), (32, 30), (44, 43)])], False, (8,) * 3, 3)
        frame[28:31, 34:40] = 8
        self.assertTrue(is_modal_top_bar_dimmed(frame))
        frame[7:53, 1227:1274] = navigation_template(Path(__file__).resolve().parents[2])
        self.assertFalse(is_modal_top_bar_dimmed(frame))
        frame[:48, :58] = 32
        self.assertTrue(is_modal_top_bar_dimmed(frame))
