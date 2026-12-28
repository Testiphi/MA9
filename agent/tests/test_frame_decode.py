"""P0-3.5 multi-region & cross-frame RGBA_8888 decode, row-padding, and Alpha-shift tests."""
from __future__ import annotations

import unittest

import cv2
import numpy as np

from ma9_agent.frame_decode import RgbaFrameDecoder, inspect_rgba_channels, rgba_bytes_to_bgr


def _textured_bgr(w: int = 160, h: int = 120, seed: int = 7) -> np.ndarray:
    """Rich multi-region gradient + striped pattern with distinct R/G/B signal across all 5 regions."""
    yy, xx = np.mgrid[0:h, 0:w]
    b = ((xx * 3 + yy * 2 + seed * 17) % 210 + 20).astype(np.uint8)
    g = (((xx // 4) * 29 + (yy // 3) * 19 + seed * 31) % 200 + 20).astype(np.uint8)
    r = ((np.sin(xx / 5.0 + seed) * 85 + np.cos(yy / 4.0) * 85 + 115)).clip(15, 225).astype(np.uint8)
    return np.stack([b, g, r], axis=2)


def _pack_rgba(bgr: np.ndarray, *, alpha_first: bool = False, pad_bytes: int = 0) -> tuple[bytes, int]:
    h, w = bgr.shape[:2]
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    alpha = np.full((h, w, 1), 255, dtype=np.uint8)
    plane = np.concatenate([alpha, rgb], axis=2) if alpha_first else np.concatenate([rgb, alpha], axis=2)
    stride = w * 4 + pad_bytes
    if pad_bytes == 0:
        return plane.tobytes(), stride
    out = np.full((h, stride), 0xAB, dtype=np.uint8)
    out[:, :w * 4] = plane.reshape(h, w * 4)
    return out.tobytes(), stride


class FrameDecodeTests(unittest.TestCase):
    def test_standard_rgba_with_explicit_padding_and_inferred_padding(self):
        bgr = _textured_bgr(160, 120, seed=1)
        raw, stride = _pack_rgba(bgr, alpha_first=False, pad_bytes=64)
        # Explicit row_stride ignores garbage padding bytes (0xAB)
        out = rgba_bytes_to_bgr(raw, 160, 120, stride)
        self.assertTrue(np.array_equal(out, bgr))
        # Omitted final row padding still valid
        trimmed = raw[:stride * 119 + 160 * 4]
        self.assertTrue(np.array_equal(rgba_bytes_to_bgr(trimmed, 160, 120, stride), bgr))
        # Omitted row_stride on aligned padded informative buffer infers stride cleanly
        dec = RgbaFrameDecoder()
        inferred = rgba_bytes_to_bgr(raw, 160, 120, None, decoder=dec)
        self.assertTrue(np.array_equal(inferred, bgr))
        self.assertIsNotNone(dec.last_report)
        self.assertTrue(dec.last_report.stride_inferred)
        self.assertEqual(dec.last_report.padding_bytes, 64)
        self.assertFalse(dec.last_report.alpha_corrected)

    def test_dark_and_constant_frames_never_guess_or_flip_channels(self):
        dec = RgbaFrameDecoder(confirm_frames=2)
        for name, pixel in (
            ("black", (0, 0, 0, 255)),
            ("dark_gray", (8, 10, 9, 255)),
            ("solid_white", (255, 255, 255, 255)),
            ("solid_argb_like", (255, 40, 80, 120)),
        ):
            buf = np.broadcast_to(np.array(pixel, dtype=np.uint8), (120, 160, 4)).copy()
            layout, informative, _, reason = inspect_rgba_channels(buf)
            self.assertEqual((layout, informative, reason), ("insufficient", False, "dark_or_constant_frame"), name)
            dec.decode(buf.tobytes(), 160, 120, 160 * 4)
            self.assertFalse(dec.confirmed_alpha_first, name)
            self.assertEqual(dec.alpha_first_streak, 0, name)

    def test_cross_frame_alpha_first_requires_two_informative_frames_and_recovers_on_rgba(self):
        dec = RgbaFrameDecoder(confirm_frames=2)
        bgr1 = _textured_bgr(160, 120, seed=3)
        bgr2 = _textured_bgr(160, 120, seed=9)
        raw1, s1 = _pack_rgba(bgr1, alpha_first=True, pad_bytes=32)
        raw2, s2 = _pack_rgba(bgr2, alpha_first=True, pad_bytes=32)

        # Frame 1: detects alpha_first but does NOT flip on a single frame!
        out1 = dec.decode(raw1, 160, 120, s1)
        self.assertFalse(dec.confirmed_alpha_first)
        self.assertFalse(dec.last_report.alpha_corrected)
        self.assertEqual(dec.last_report.layout, "alpha_first")
        self.assertEqual(dec.alpha_first_streak, 1)
        self.assertFalse(np.array_equal(out1, bgr1))

        # Intervening dark frame MUST NOT advance streak or trigger flip
        dark = np.zeros((120, 160, 4), dtype=np.uint8)
        dark[:, :, 0] = 255
        dec.decode(dark.tobytes(), 160, 120, 160 * 4)
        self.assertFalse(dec.confirmed_alpha_first)
        self.assertEqual(dec.alpha_first_streak, 1)

        # Frame 2 (second informative alpha_first frame): confirms and accurately decodes BGR!
        out2 = dec.decode(raw2, 160, 120, s2)
        self.assertTrue(dec.confirmed_alpha_first)
        self.assertTrue(dec.last_report.alpha_corrected)
        self.assertTrue(np.array_equal(out2, bgr2))

        # Standard RGBA frame immediately reverts back to normal RGBA decoding
        normal_raw, sn = _pack_rgba(bgr1, alpha_first=False, pad_bytes=0)
        out3 = dec.decode(normal_raw, 160, 120, sn)
        self.assertFalse(dec.confirmed_alpha_first)
        self.assertFalse(dec.last_report.alpha_corrected)
        self.assertTrue(np.array_equal(out3, bgr1))


if __name__ == "__main__":
    unittest.main()
