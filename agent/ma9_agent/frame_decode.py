"""Multi-region, cross-frame RGBA_8888 decoding with row-padding and Alpha-shift diagnostics.

Never guesses channel layout on a single dark, blank, or constant-color frame.
Alpha-first (ARGB) correction activates only after multiple consecutive informative frames
confirm lane 0 is pinned opaque across spatially distinct regions while lane 3 carries signal.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

# Five spatially distinct normalized regions: top-left, top-right, center, bottom-left, bottom-right.
_REGIONS: tuple[tuple[float, float, float, float], ...] = (
    (0.05, 0.05, 0.35, 0.30),
    (0.65, 0.05, 0.95, 0.30),
    (0.30, 0.35, 0.70, 0.65),
    (0.05, 0.70, 0.35, 0.95),
    (0.65, 0.70, 0.95, 0.95),
)


@dataclass(frozen=True)
class FrameDecodeReport:
    layout: str
    informative: bool
    regions_informative: int
    stride_used: int
    padding_bytes: int
    stride_inferred: bool
    alpha_corrected: bool
    reason: str


def _row_continuity(buf: memoryview, w: int, h: int, stride: int) -> float:
    """Lower mean vertical difference across 3 sampled strips means rows align cleanly."""
    if h < 6 or w < 8:
        return 0.0
    arr = np.ndarray((h, w, 4), dtype=np.uint8, buffer=buf, strides=(stride, 4, 1))
    ys = np.linspace(max(1, h // 6), max(2, h - 2), num=min(24, h - 2), dtype=int)
    xs = slice(0, w, max(1, w // 64))
    diff = np.abs(arr[ys, xs, :3].astype(np.int16) - arr[ys - 1, xs, :3].astype(np.int16))
    return float(diff.mean())


def _resolve_stride(buf: memoryview, w: int, h: int, row_stride: int | None) -> tuple[int, bool]:
    tight = w * 4
    if row_stride is not None:
        stride = int(row_stride)
        if stride < tight:
            raise ValueError(f"row_stride ({stride}) smaller than width*4 ({tight})")
        expected = stride * (h - 1) + tight
        if len(buf) < expected:
            raise ValueError(f"RGBA buffer too short: got {len(buf)} bytes, need >= {expected}")
        return stride, False
    expected_tight = tight * h
    if len(buf) < expected_tight:
        raise ValueError(f"RGBA buffer too short: got {len(buf)} bytes, need >= {expected_tight}")
    if len(buf) > expected_tight and len(buf) % h == 0:
        cand = len(buf) // h
        if tight < cand <= tight + 8192 and cand % 16 == 0:
            # Verify vertical row continuity only when content is non-constant.
            tight_score = _row_continuity(buf, w, h, tight)
            cand_score = _row_continuity(buf, w, h, cand)
            if tight_score >= 6.0 and cand_score <= tight_score * 0.65:
                return cand, True
    return tight, False


def inspect_rgba_channels(rgba: np.ndarray) -> tuple[str, bool, int, str]:
    """Analyze 5 spatial regions to classify ``rgba`` vs ``alpha_first`` without guessing on dark/flat frames."""
    h, w = rgba.shape[:2]
    if h < 8 or w < 8:
        return "insufficient", False, 0, "small_frame"
    informative_regions = 0
    lane0_opaque = 0
    lane3_opaque = 0
    lane3_signal = 0
    lane0_signal = 0
    for fx0, fy0, fx1, fy1 in _REGIONS:
        x0, x1 = max(0, int(w * fx0)), min(w, max(int(w * fx0) + 2, int(w * fx1)))
        y0, y1 = max(0, int(h * fy0)), min(h, max(int(h * fy0) + 2, int(h * fy1)))
        sx, sy = max(1, (x1 - x0) // 24), max(1, (y1 - y0) // 16)
        patch = rgba[y0:y1:sy, x0:x1:sx]
        if patch.size == 0:
            continue
        flat = patch.reshape(-1, 4)
        means = flat.mean(axis=0)
        stds = flat.std(axis=0)
        spans = flat.max(axis=0).astype(np.int16) - flat.min(axis=0).astype(np.int16)
        high = (flat >= 250).mean(axis=0)
        rich_lanes = int(np.count_nonzero((spans >= 24) & (stds >= 8.0)))
        if rich_lanes >= 2 and float(means.max()) >= 16.0:
            informative_regions += 1
        if high[0] >= 0.99 and stds[0] < 1.5:
            lane0_opaque += 1
        if high[3] >= 0.99 and stds[3] < 1.5:
            lane3_opaque += 1
        if means[3] < 235.0 and stds[3] >= 8.0:
            lane3_signal += 1
        if means[0] < 235.0 and stds[0] >= 8.0:
            lane0_signal += 1
    if informative_regions < 3:
        return "insufficient", False, informative_regions, "dark_or_constant_frame"
    if lane3_opaque == 5 and lane0_opaque < 5 and lane0_signal >= 2:
        return "rgba", True, informative_regions, "rgba_verified"
    if lane0_opaque == 5 and lane3_opaque == 0 and lane3_signal >= 3:
        return "alpha_first", True, informative_regions, "alpha_first_detected"
    return "insufficient", True, informative_regions, "ambiguous_alpha_lane"


class RgbaFrameDecoder:
    """Cross-frame evidence tracker for Alpha-shift correction and stride diagnostics."""

    def __init__(self, *, confirm_frames: int = 2):
        self.confirm_frames = max(2, int(confirm_frames))
        self.alpha_first_streak = 0
        self.confirmed_alpha_first = False
        self.last_report: FrameDecodeReport | None = None

    def reset(self) -> None:
        self.alpha_first_streak = 0
        self.confirmed_alpha_first = False
        self.last_report = None

    def decode(
        self,
        raw_bytes: bytes | bytearray | memoryview,
        width: int,
        height: int,
        row_stride: int | None = None,
    ) -> np.ndarray:
        w, h = int(width), int(height)
        if w <= 0 or h <= 0:
            raise ValueError(f"invalid RGBA dimensions: {w}x{h}")
        buf = memoryview(raw_bytes)
        stride, inferred = _resolve_stride(buf, w, h, row_stride)
        rgba = np.ndarray((h, w, 4), dtype=np.uint8, buffer=buf, strides=(stride, 4, 1))
        layout, informative, regions, reason = inspect_rgba_channels(rgba)
        if informative:
            if layout == "alpha_first":
                self.alpha_first_streak += 1
                if self.alpha_first_streak >= self.confirm_frames:
                    self.confirmed_alpha_first = True
            elif layout == "rgba":
                self.alpha_first_streak = 0
                self.confirmed_alpha_first = False
            else:
                self.alpha_first_streak = 0
        corrected = self.confirmed_alpha_first
        self.last_report = FrameDecodeReport(
            layout=layout,
            informative=informative,
            regions_informative=regions,
            stride_used=stride,
            padding_bytes=stride - w * 4,
            stride_inferred=inferred,
            alpha_corrected=corrected,
            reason=reason,
        )
        if corrected:
            return cv2.cvtColor(np.ascontiguousarray(rgba[:, :, 1:4]), cv2.COLOR_RGB2BGR)
        return cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)


def rgba_bytes_to_bgr(
    raw_bytes: bytes | bytearray | memoryview,
    width: int,
    height: int,
    row_stride: int | None = None,
    *,
    decoder: RgbaFrameDecoder | None = None,
) -> np.ndarray:
    """Convert Android ``RGBA_8888`` bytes (with optional row padding) to BGR."""
    if decoder is not None:
        return decoder.decode(raw_bytes, width, height, row_stride)
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        raise ValueError(f"invalid RGBA dimensions: {w}x{h}")
    buf = memoryview(raw_bytes)
    stride, _ = _resolve_stride(buf, w, h, row_stride)
    rgba = np.ndarray((h, w, 4), dtype=np.uint8, buffer=buf, strides=(stride, 4, 1))
    return cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)
