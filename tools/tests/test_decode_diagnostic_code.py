"""Unit tests for F9 `tools/decode_diagnostic_code.py` (`MA9D1:`)."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import sys
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.decode_diagnostic_code import MAX_CODE_CHARS, PREFIX, decode_diagnostic_code


def _encode(doc: dict) -> str:
    raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    comp = zlib.compress(raw, level=9)
    return PREFIX + base64.urlsafe_b64encode(comp).decode("ascii").rstrip("=")


class DecodeDiagnosticCodeTests(unittest.TestCase):
    def test_valid_ma9d1_round_trip(self):
        payload = {
            "v": 1,
            "summary": "【MA9 诊断摘要】\n版本 0.2.0-beta (108) · Android API 36\n输入通道 Shizuku 多指",
            "ctx": {"event": "bundle_context", "canvas_width": 1280, "canvas_height": 802, "revision": "caa024c"},
            "journal": [{"event": "loot_report", "rounds_settled": 2, "race_in_flight": False}],
            "anomaly": {"reason": "none"},
        }
        code = _encode(payload)
        self.assertLessEqual(len(code), MAX_CODE_CHARS)
        decoded = decode_diagnostic_code(code)
        self.assertEqual(decoded, payload)

    def test_rejects_bad_prefix_length_corrupt_zipbomb_and_forbidden_fields(self):
        with self.assertRaises(ValueError):
            decode_diagnostic_code("MA9R1:abc")
        with self.assertRaises(ValueError):
            decode_diagnostic_code(PREFIX + "A" * (MAX_CODE_CHARS + 1))
        with self.assertRaises(ValueError):
            decode_diagnostic_code(PREFIX + "not_valid_zlib!!!")
        # Zip-bomb guard (> 128 KB uncompressed)
        bomb = PREFIX + base64.urlsafe_b64encode(zlib.compress(b"a" * (200 * 1024), 9)).decode("ascii").rstrip("=")
        with self.assertRaises(ValueError):
            decode_diagnostic_code(bomb)
        # Forbidden balance/secret field fails closed
        leaked = _encode({"v": 1, "summary": "ok", "journal": [{"blue_tokens": 12345}]})
        with self.assertRaises(ValueError):
            decode_diagnostic_code(leaked)


if __name__ == "__main__":
    unittest.main()
