"""Wallet slots use the visible top bar; controls keep their independent anchors."""
from __future__ import annotations

import unittest

import cv2
import numpy as np

from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER as provider, read_roi_batch
from ma9_agent.viewport import ViewportLayout, bind_capture


def canvas(width, height=720, *, left=0, right=0, bar=0):
    frame = np.zeros((height, width, 3), np.uint8)
    layout = ViewportLayout(width, height, width, height, bar, width-bar, left, right)
    return bind_capture(frame, layout=layout)


class WalletSafeRoiTests(unittest.TestCase):
    def test_observed_cutout_boxes_survive_atlas_and_inverse_mapping(self):
        # Real 20:9 bounding boxes, with anonymous connected components in place of account data.
        frame = canvas(1600, left=78)
        boxes = ((902, 20, 116, 33), (1074, 20, 158, 31), (1309, 602, 144, 63))
        for x, y, w, h in boxes:
            frame[y:y+h, x:x+w] = 255

        def read(image):
            components = cv2.connectedComponentsWithStats(image[:, :, 0])[2][1:]
            return [dict(text=str(i), confidence=.99, box=box[:4].tolist()) for i, box in enumerate(components)]

        for page, expected in (("detail", boxes), ("loot_hub", boxes[:2])):
            with self.subTest(page=page):
                rows = read_roi_batch(read, frame, provider.rois_for(page, frame))
                found = {tuple(row["box"]) for row in rows}
                self.assertTrue(set(expected) <= found, found)

    def test_projection_uses_intersection_of_safe_and_active_spans(self):
        for width in (1560, 1600, 1680):
            for left, right, bar in ((0, 0, 0), (26, 0, 0), (78, 0, 0), (0, 68, 0), (33, 38, 0), (22, 0, 47)):
                frame = canvas(width, left=left, right=right, bar=bar)
                start, end = max(left, bar), width - max(right, bar)

                def column(x):
                    return round(start + (end - start)*x/1280)

                for page in ("detail", "loot_hub", "home", "daily_gallery", "loot_garage"):
                    with self.subTest(width=width, safe=(left, right, bar), page=page):
                        blue, gold = provider.rois_for(page, frame)[:2]
                        self.assertLessEqual(blue[0], column(650))
                        self.assertGreaterEqual(blue[2], column(796))
                        self.assertLessEqual(gold[0], column(840))
                        self.assertGreaterEqual(gold[2], column(997))
                        self.assertLess(blue[2], gold[0])

    def test_other_anchors_and_hot_page_budgets(self):
        for w, h in ((1280, 720), (1280, 802), (1560, 720), (1600, 720), (1680, 720)):
            for left in (0, 35, 76):
                with self.subTest(size=(w, h), left=left):
                    frame = canvas(w, h, left=left)
                    for page in ("home", "detail", "loot_hub", "standings", "rewards", "offer", "menu"):
                        self.assertLessEqual(provider.pixel_ratio(page, frame), .255, page)
                    rects = provider.rois_for("detail", frame)
                    if w == 1280:
                        self.assertEqual(rects[0], (640, 10, 1002, 50))
                    else:
                        # Left-side cutouts cannot shift the right-aligned Start or ticket controls.
                        no_cutout = provider.rois_for("detail", canvas(w, h))
                        self.assertEqual(rects[-3:], no_cutout[-3:])
