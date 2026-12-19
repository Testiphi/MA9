"""Read-only, scene-specific fixtures for the prepare observer and executor.

Original 05AJ samples take priority. For tests about controls or geometry, a
second recording can prove the same assertion. Its own PNG and OCR are pinned
together. A filename below denotes a test role, not an alias on disk. Never
substitute a different vehicle state or generate an image for a missing role.
"""
from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

import cv2
import numpy as np


REPLAY = Path("MA9-evidence/20260928-05AJ-root-takeover/final-real-ocr-replay.json")
_PREPARE = ("MA9-evidence/20261002-05BB-four-page/repair2/package/MA9-preview/"
            "debug/global_garage_prepare/*/")
_RAW = "build/g22/scan/MA9-baseline/debug/global_garage_raw_evidence/*/"
_NO_WORDS = "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
# The 05BB list, both panel states and the D anchor are from one successful
# preparation. Its list observations deliberately requested no OCR.
RECORDED = {
    "刚进入全局车库_随机位置.png": (
        _PREPARE + "frame-001.png", "6f5a02695f930e92a19006d86caf3dcde914f480424d3b451d5156d85be38865", _NO_WORDS),
    "筛选面板_已拥有关闭.png": (
        _PREPARE + "frame-004.png", "a3c73d5a5c3da3b9484b6c2035ba88c6e3761dac528c86e1376702917e0557da",
        "802c86078fe8f5a839cdf1d192fe0cda9b92061a8759ffb4b5d25cc687d87adb"),
    "筛选面板_已拥有开启.png": (
        _PREPARE + "frame-005.png", "01384c04002987ca11df6090ed39cb23ac27f25f4d5d69d6ce7072b4a6afeee2",
        "5e6609917212ad5a0981cafd991960f45d075ec6925ef526e0520994e24fe7fc"),
    "切换已拥有后_D级最左端.png": (
        _PREPARE + "frame-020.png", "baa13542fafe74bb97a0836248a45590c790c9ba31fc4194374889344dc3cb9e", _NO_WORDS),
    "仅拥有S级页面.png": (
        _RAW + "segment-56/*/frame-007.png", "fd819c2b1b972bbe1adba8f9441125b1c218fc0a6cfc7465da1b50a7d8252e36", None),
    "仅拥有R级页面.png": (
        _RAW + "segment-66/*/frame-008.png", "fa3134143dda6a4e24bd5bd6ca45b680b14ec2fd4fe8f9a3e2083dbddf848821", None),
    # Here the assertion is the visible R divider, independent of filter state.
    "仅拥有切换前.png": (
        _RAW + "segment-66/*/frame-003.png", "711796d7601019deb4a396fa4267e195f5acd0718794474ad54e555ca902819d", None),
    "主页面.png": (
        "captures/多人游戏_主页选中_白金.png", "76fed5026b3e71ffe422a4ee979cd4fa82d33f02b11244b9b2d7d5ad08320ec8", None),
    # The unsupported-size check is independent of screen content.
    "已可解锁_银电_r兔_ipadpro比例.png": (
        "captures/reference_tablet/duel/01_防守_单图结算_第1场.jpg",
        "eb7045bc46877fff913057827aaa2db9f025bf8fc729da576c102d85ac90d77b", None),
}


class PrepareSamples:
    def __init__(self, root: Path, captures: Path):
        self.root, self.captures = root, captures
        # A standalone fixture directory must never search its grandparent.
        self.standard = captures.resolve() == (root / "captures/global_garage").resolve()

    def _sample(self, name):
        """Read one PNG. Return either its 05AJ record or its companion OCR digest."""
        original = self.captures / name
        if original.is_file():
            data = original.read_bytes()
            record = None
            replay = self.root / REPLAY
            if self.standard and replay.is_file():
                records = json.loads(replay.read_text(encoding="utf-8-sig"))["records"]
                record = next((row for row in records if row["file"] == name), None)
                if record and hashlib.sha256(data).hexdigest() != record["sha256"]:
                    raise AssertionError(f"05AJ image does not match its recorded OCR: {name}")
            return original, data, record
        if self.standard and name in RECORDED:
            pattern, digest, words = RECORDED[name]
            for path in sorted(self.root.glob(pattern)):
                if path.is_file():
                    data = path.read_bytes()
                    if hashlib.sha256(data).hexdigest() == digest:
                        return path, data, words
        raise unittest.SkipTest(f"recorded garage sample unavailable for {name}")

    def has(self, name):
        try:
            self._sample(name)
        except unittest.SkipTest:
            return False
        return True

    def image(self, name):
        _, data, _ = self._sample(name)
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise AssertionError(f"unreadable garage sample: {name}")
        return image

    def ocr(self, name, *, transcription=None):
        path, _, record = self._sample(name)
        if path != self.captures / name:
            companion = path.with_suffix(".ocr.json")
            if record is None or not companion.is_file():
                raise unittest.SkipTest(f"no recorded OCR for {name}")
            data = companion.read_bytes()
            if hashlib.sha256(data).hexdigest() != record:
                raise AssertionError(f"recorded OCR changed: {name}")
            return json.loads(data)
        if record is None:
            if transcription is not None:
                return transcription
            raise unittest.SkipTest("05AJ OCR replay unavailable")
        return [{"text": item["text"], "confidence": item["confidence"], "box": list(item["box"])}
                for item in record["ocr"]]
