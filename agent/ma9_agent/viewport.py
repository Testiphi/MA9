"""Viewport normalization and anchor-aware ROI mapping for 16:9 and full-screen mobile displays.

Canonical reference coordinates in MA9 are authored against 1280x720 (16:9).
On full-screen mobile/tablet devices (e.g. 18:9, 19.5:9, 20:9, 21:9, or iOS 1334x750),
scaling uniformly to height=720 preserves 1:1 glyph and template proportions while shifting
UI elements according to their horizontal anchor (left, center, right, or stretch) and any
OS safe-area pillarbox bars.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np

Anchor = Literal["left", "center", "right", "stretch"]
REF_WIDTH = 1280
REF_HEIGHT = 720
REF_ASPECT = REF_WIDTH / REF_HEIGHT
MIN_LANDSCAPE_ASPECT = 1.50
MAX_LANDSCAPE_ASPECT = 2.60


def detect_pillarbox_span(frame: np.ndarray, *, max_luma: int = 10) -> tuple[int, int]:
    """Detect active horizontal pixel span ``(x0, x1)`` excluding pure-black OS side bars."""
    h, w = frame.shape[:2]
    if w <= 0 or h <= 0:
        return 0, max(0, w)
    ratio = w / h
    if ratio <= REF_ASPECT + 0.03:
        return 0, w
    # Sample middle 80% of height so top/bottom dark bars cannot look like a side pillarbox.
    y0, y1 = int(h * 0.10), max(int(h * 0.10) + 1, int(h * 0.90))
    band = frame[y0:y1, :, :3]
    col_peak = band.max(axis=(0, 2))
    max_bar = int(round((w - h * REF_ASPECT) * 0.65))
    if max_bar <= 2:
        return 0, w
    left = 0
    while left < max_bar and int(col_peak[left]) <= max_luma:
        left += 1
    right = w
    while (w - right) < max_bar and right > left + 1 and int(col_peak[right - 1]) <= max_luma:
        right -= 1
    if (right - left) / h < REF_ASPECT - 0.04:
        return 0, w
    return left, right


@dataclass(frozen=True, slots=True)
class ViewportLayout:
    """Bidirectional coordinate mapper between canonical 1280x720 and a live device frame."""

    raw_width: int
    raw_height: int
    canvas_width: int
    canvas_height: int
    active_left: int
    active_right: int
    safe_inset_left: int = 0
    safe_inset_right: int = 0

    @property
    def scale_to_720p(self) -> float:
        return self.canvas_height / self.raw_height if self.raw_height else 1.0

    @property
    def active_width(self) -> int:
        return max(1, self.active_right - self.active_left)

    @property
    def extra_width(self) -> int:
        return self.active_width - REF_WIDTH

    @property
    def is_standard_16_9(self) -> bool:
        return (
            self.canvas_width == REF_WIDTH
            and self.canvas_height == REF_HEIGHT
            and self.active_left == 0
            and self.active_right == REF_WIDTH
            and self.safe_inset_left == 0
            and self.safe_inset_right == 0
        )

    @property
    def is_ultrawide(self) -> bool:
        return (self.raw_width / max(1, self.raw_height)) > REF_ASPECT + 0.03

    @classmethod
    def from_frame(
        cls,
        frame: np.ndarray | None,
        *,
        safe_inset_left: int = 0,
        safe_inset_right: int = 0,
    ) -> ViewportLayout:
        if frame is None or getattr(frame, "ndim", 0) < 2:
            return cls(REF_WIDTH, REF_HEIGHT, REF_WIDTH, REF_HEIGHT, 0, REF_WIDTH)
        h, w = int(frame.shape[0]), int(frame.shape[1])
        if h <= 0 or w <= 0:
            raise ValueError(f"invalid frame dimensions: {w}x{h}")
        ratio = w / h
        if abs(ratio - REF_ASPECT) <= 0.03:
            return cls(w, h, REF_WIDTH, REF_HEIGHT, 0, REF_WIDTH, safe_inset_left, safe_inset_right)
        if not (MIN_LANDSCAPE_ASPECT <= ratio <= MAX_LANDSCAPE_ASPECT):
            raise ValueError(f"unsupported landscape aspect ratio {ratio:.3f} ({w}x{h})")
        scale = REF_HEIGHT / h
        cw = max(REF_WIDTH, int(round(w * scale)))
        raw_l, raw_r = detect_pillarbox_span(frame)
        al = min(cw - 1, max(0, int(round(raw_l * scale))))
        ar = min(cw, max(al + 1, int(round(raw_r * scale))))
        return cls(w, h, cw, REF_HEIGHT, al, ar, safe_inset_left, safe_inset_right)

    def x_to_canvas(self, x_ref: float, anchor: Anchor = "left") -> float:
        if anchor == "left":
            return self.active_left + self.safe_inset_left + x_ref
        if anchor == "right":
            return self.active_right - self.safe_inset_right - (REF_WIDTH - x_ref)
        if anchor == "center":
            return self.active_left + self.extra_width / 2.0 + x_ref
        return self.active_left + x_ref * (self.active_width / REF_WIDTH)

    def x_from_canvas(self, x_canvas: float, anchor: Anchor = "left") -> float:
        if anchor == "left":
            return x_canvas - self.active_left - self.safe_inset_left
        if anchor == "right":
            return REF_WIDTH - (self.active_right - self.safe_inset_right - x_canvas)
        if anchor == "center":
            return x_canvas - self.active_left - self.extra_width / 2.0
        return (x_canvas - self.active_left) * (REF_WIDTH / self.active_width)

    def point_to_canvas(self, pt_ref: tuple[int, int], anchor: Anchor = "left") -> tuple[int, int]:
        x = int(round(self.x_to_canvas(pt_ref[0], anchor)))
        y = int(round(pt_ref[1]))
        return (
            max(0, min(self.canvas_width - 1, x)),
            max(0, min(self.canvas_height - 1, y)),
        )

    def point_to_raw(self, pt_ref: tuple[int, int], anchor: Anchor = "left") -> tuple[int, int]:
        cx, cy = self.point_to_canvas(pt_ref, anchor)
        inv = 1.0 / self.scale_to_720p
        return (
            max(0, min(self.raw_width - 1, int(round(cx * inv)))),
            max(0, min(self.raw_height - 1, int(round(cy * inv)))),
        )

    def roi_xywh_to_canvas(
        self,
        roi_ref: tuple[int, int, int, int],
        anchor: Anchor = "left",
        *,
        pad_x: int = 0,
    ) -> tuple[int, int, int, int]:
        """Map a ``(x, y, w, h)`` 1280x720 ROI into the 720p-height canvas."""
        x, y, w, h = roi_ref
        if anchor == "stretch":
            x0 = int(round(self.x_to_canvas(x, "stretch"))) - pad_x
            x1 = int(round(self.x_to_canvas(x + w, "stretch"))) + pad_x
        else:
            x0 = int(round(self.x_to_canvas(x, anchor))) - pad_x
            x1 = x0 + int(w) + 2 * pad_x
        x0 = max(0, min(self.canvas_width - 1, x0))
        x1 = max(x0 + 1, min(self.canvas_width, x1))
        y0 = max(0, min(self.canvas_height - 1, int(y)))
        y1 = max(y0 + 1, min(self.canvas_height, int(y + h)))
        return x0, y0, x1 - x0, y1 - y0

    def bounds_ltrb_to_canvas(
        self,
        bounds_ref: tuple[int, int, int, int],
        anchor: Anchor = "left",
        *,
        expand_right_for_inset: int = 0,
    ) -> tuple[int, int, int, int]:
        """Map half-open ``(left, top, right, bottom)`` bounds into the 720p-height canvas."""
        left, top, right, bottom = bounds_ref
        x, y, w, h = self.roi_xywh_to_canvas((left, top, right - left, bottom - top), anchor)
        r = min(self.canvas_width, x + w + max(0, int(expand_right_for_inset)))
        return x, y, r, y + h

    def canvas_roi_to_raw(self, roi_canvas: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        """Convert a ``(x, y, w, h)`` ROI on the 720p-height canvas into raw frame coordinates."""
        if (self.raw_width, self.raw_height) == (self.canvas_width, self.canvas_height):
            x, y, w, h = roi_canvas
            x0 = max(0, min(self.raw_width - 1, int(x)))
            y0 = max(0, min(self.raw_height - 1, int(y)))
            x1 = max(x0 + 1, min(self.raw_width, int(x + w)))
            y1 = max(y0 + 1, min(self.raw_height, int(y + h)))
            return x0, y0, x1 - x0, y1 - y0
        inv = 1.0 / self.scale_to_720p
        x, y, w, h = roi_canvas
        x0 = max(0, min(self.raw_width - 1, int(round(x * inv))))
        y0 = max(0, min(self.raw_height - 1, int(round(y * inv))))
        x1 = max(x0 + 1, min(self.raw_width, int(round((x + w) * inv))))
        y1 = max(y0 + 1, min(self.raw_height, int(round((y + h) * inv))))
        return x0, y0, x1 - x0, y1 - y0


def to_height_720p(frame: np.ndarray) -> tuple[np.ndarray, ViewportLayout]:
    """Scale ``frame`` uniformly to height=720 without horizontal aspect distortion."""
    arr = np.asarray(frame)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"expected HxWx3 image frame, got shape={arr.shape}")
    layout = ViewportLayout.from_frame(arr)
    bgr = arr if arr.shape[2] == 3 else arr[:, :, :3]
    if (arr.shape[1], arr.shape[0]) == (layout.canvas_width, layout.canvas_height):
        return bgr, layout
    interp = cv2.INTER_AREA if arr.shape[0] > layout.canvas_height else cv2.INTER_LINEAR
    return cv2.resize(bgr, (layout.canvas_width, layout.canvas_height), interpolation=interp), layout
