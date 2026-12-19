"""Evidence routing only. Temporary byte fixtures never enter a vision acceptance test."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from garage_prepare_samples import PrepareSamples, RECORDED, REPLAY


class PrepareSampleTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.captures = self.root / "captures/global_garage"
        self.captures.mkdir(parents=True)
        self.samples = PrepareSamples(self.root, self.captures)
        self.record = self.root / "other" / "one.png"
        self.record.parent.mkdir()
        self.record.write_bytes(b"picture")
        self.words = self.record.with_suffix(".ocr.json")
        self.words.write_bytes(b'[{"text":"paired"}]')
        digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        registration = ("other/*.png", digest(self.record), digest(self.words))
        patches = patch.dict(RECORDED, {"role.png": registration})
        patches.start()
        self.addCleanup(patches.stop)

    def test_dependency_is_per_role_and_a_standalone_folder_stays_isolated(self):
        self.assertTrue(self.samples.has("role.png"))
        self.assertFalse(self.samples.has("unrecorded.png"))
        custom = PrepareSamples(self.root, self.root / "standalone")
        self.assertFalse(custom.has("role.png"))
        self.record.write_bytes(b"different")
        self.assertFalse(self.samples.has("role.png"))

    def test_companion_is_required_and_never_replaced_with_another_transcription(self):
        self.assertEqual(self.samples.ocr("role.png", transcription=[]), [{"text": "paired"}])
        self.words.write_bytes(b"[]")
        with self.assertRaisesRegex(AssertionError, "OCR changed"):
            self.samples.ocr("role.png", transcription=[])
        self.words.unlink()
        with self.assertRaises(unittest.SkipTest):
            self.samples.ocr("role.png", transcription=[])

    def test_a_present_original_cannot_fall_back_on_a_hash_mismatch(self):
        original = self.captures / "role.png"
        original.write_bytes(b"original")
        replay = self.root / REPLAY
        replay.parent.mkdir(parents=True)
        record = dict(file=original.name, sha256=hashlib.sha256(original.read_bytes()).hexdigest(),
                      ocr=[dict(text="original", confidence=.95, box=[2, 4, 10, 9])])
        replay.write_text(json.dumps(dict(records=[record])), encoding="utf-8")
        self.assertEqual(self.samples.ocr(original.name, transcription=[]), record["ocr"])
        original.write_bytes(b"different")
        with self.assertRaisesRegex(AssertionError, "does not match"):
            self.samples.ocr(original.name, transcription=[])
        with self.assertRaisesRegex(AssertionError, "does not match"):
            self.samples.image(original.name)
