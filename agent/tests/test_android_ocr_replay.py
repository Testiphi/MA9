"""Offline replay checks with in-memory ONNX substitutes and no device inputs."""
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from tools.replay_android_ocr import AndroidReplayOcr, _decode


class AndroidReplayChecks(TestCase):
    def test_ctc_blanks_repeats_and_padding(self):
        vocab = ["", "票", "2", "元"]
        values = np.eye(4, dtype=np.float32)[[1, 1, 0, 1, 2, 0, 3, 3]]
        self.assertEqual(_decode(values, 16, 32, vocab), ("票票2", 1.))
        self.assertEqual(_decode(values, 32, 32, vocab), ("票票2元", 1.))

    def test_single_line_skips_detection_and_rejects_overlay_overlap(self):
        engine = AndroidReplayOcr.__new__(AndroidReplayOcr)
        engine.det, engine.rec = Mock(), Mock()
        engine.vocab = ["", "2"]
        engine.rec.run.return_value = [np.float32([[[.01, .99], [.1, .9]]])]
        frame = np.zeros((160, 200, 3), dtype=np.uint8)
        roi = (80, 45, 56, 24)
        self.assertEqual(engine(frame, roi, only_rec=True, exclude=(120,12,141,50)), [])
        engine.rec.run.assert_not_called()
        rows = engine(frame, roi, only_rec=True, exclude=(0,0,20,20))
        self.assertEqual(rows[0]["box"], list(roi))
        self.assertEqual(rows[0]["text"], "2")
        engine.det.run.assert_not_called()
        engine.rec.run.assert_called_once()

    def test_roi_offset_exclusion_and_threshold(self):
        engine = AndroidReplayOcr.__new__(AndroidReplayOcr)
        engine.det, engine.rec = Mock(), Mock()
        engine.vocab = ["", "2"]
        det = np.zeros((1, 1, 32, 64), dtype=np.float32)
        det[0, 0, 10:20, 12:24] = .91
        det[0, 0, 10:20, 42:54] = .48
        engine.det.run.return_value = [det]
        engine.rec.run.return_value = [np.float32([[[.01, .99], [.1, .9]]])]
        frame = np.zeros((128, 128, 3), dtype=np.uint8)
        roi = 20, 40, 64, 32
        rows = engine(frame, roi)
        self.assertEqual([w["text"] for w in rows], ["2"])
        self.assertEqual(rows[0]["box"], [29, 47, 18, 16])
        self.assertEqual(engine(frame, roi, exclude=(30, 50, 44, 60)), [])
        self.assertEqual(engine(frame, (0, 0, 2, 2)), [])
        self.assertEqual(engine.rec.run.call_count, 1)
