import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from decal_review import extract, stitch


class DecalReviewTest(unittest.TestCase):
    def test_stitch_and_repeated_endpoint(self):
        rng = np.random.default_rng(1)
        cards = [(rng.integers(0, 256, (269, 185, 3), dtype=np.uint8), False) for _ in range(10)]
        pages = [cards[:5], cards[4:9], cards[5:], cards[5:]]
        self.assertEqual(len(stitch(pages)), 10)
        for invalid in [[cards[:4], cards[5:]], [cards[:5], [(cards[4][0], True)]],
                        [[cards[0]] * 2, [cards[0]] * 2]]:
            with self.assertRaises(ValueError):
                stitch(invalid)

    def test_partial_and_uncertain_trade(self):
        frame = np.zeros((900, 1600, 3), np.uint8)
        for y in (356, 586):
            frame[y, 120:305] = 255
            frame[y, 1500:] = 255
        self.assertEqual(len(extract(frame)), 1)
        frame[590:600, 180:190] = (70, 0, 240)
        with self.assertRaises(ValueError):
            extract(frame)
        frame[590:600, 180:240] = (70, 0, 240)
        self.assertTrue(extract(frame)[0][1])
