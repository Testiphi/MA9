"""Progress counters use the top edge, including on slightly taller canvases."""
import unittest

import cv2
import numpy as np

from ma9_agent.td_hud_reader import TDProgressReader
from ma9_agent.viewport import capture_canvas
from test_td_hud_reader import _render_progress_frame


class ProgressInsetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = TDProgressReader()
        cls.tiles = {p: _render_progress_frame(p)[54:86, 168:254].copy() for p in (0, 5, 10, 31, 99, 100)}

    def check_counter(self, frame, expected):
        value = self.reader.read_raw(frame)
        self.assertEqual(value.raw_progress, expected)
        self.assertGreaterEqual(value.confidence, .62)

    def test_inset_can_move_the_counter_without_changing_the_aspect_ratio(self):
        for height in (720, 800):
            for inset in (16, 24, 78):
                for shift, top in ((0, 54), (inset, 54), (inset, 22)):
                    for progress, tile in self.tiles.items():
                        with self.subTest(height=height, inset=inset, shift=shift, top=top, progress=progress):
                            frame = np.full((height, 1280, 3), 30, np.uint8)
                            frame[top:top+32, 168+shift:254+shift] = tile
                            canvas, _ = capture_canvas(frame, safe_inset_left=inset)
                            self.check_counter(canvas, progress)

    def test_taller_frames_keep_the_top_row_without_squashing(self):
        for height in (738, 740, 742, 744, 746, 800):
            for progress, tile in self.tiles.items():
                with self.subTest(height=height, progress=progress):
                    frame = np.full((height, 1280, 3), 30, np.uint8)
                    frame[54:86, 168:254] = tile
                    self.check_counter(capture_canvas(frame)[0], progress)
                    raw = cv2.resize(frame, None, fx=1.5, fy=1.5, interpolation=cv2.INTER_LINEAR)
                    self.check_counter(raw, progress)

    def test_an_inset_does_not_authorize_numbers_outside_the_counter(self):
        frame = np.full((800, 1280, 3), 30, np.uint8)
        frame[54:86, 610:696] = self.tiles[99]
        frame[240:272, 246:332] = self.tiles[31]
        canvas, _ = capture_canvas(frame, safe_inset_left=78)
        self.assertIsNone(self.reader.read_raw(canvas).raw_progress)
