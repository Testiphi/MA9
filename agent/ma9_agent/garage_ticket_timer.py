"""Separate the refill countdown from the multiplayer garage shield probes."""
from __future__ import annotations

import cv2
import numpy as np

from .viewport import ViewportLayout, bind_capture, capture_overlay


def _has_stopwatch_and_text(badge: np.ndarray) -> bool:
    height = badge.shape[0]
    white = (badge.min(axis=2) > 150).astype(np.uint8)
    if white[:, height:].mean() < .06:
        return False
    clock = cv2.morphologyEx(white[:, :height], cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    contours, hierarchy = cv2.findContours(clock, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if hierarchy is None:
        return False
    for contour, relation in zip(contours, hierarchy[0]):
        _, y, width, ring_height = cv2.boundingRect(contour)
        if (relation[3] >= 0 and .40 * height <= ring_height <= .74 * height
                and .78 <= width / ring_height <= 1.24 and .10 * height <= y <= .38 * height):
            return True
    return False


def _timer_bounds(canvas: np.ndarray, layout: ViewportLayout) -> tuple[int, int, int, int] | None:
    # Countdown lengths vary and the pass badge can shift them left. Scan only
    # the right-side header above the cars, on the normalized viewport.
    left = round(layout.active_left + .50 * layout.active_width)
    right = round(layout.active_left + .90 * layout.active_width)
    top, bottom = 65, 192
    header = canvas[top:bottom, left:right, :3]
    if header.size == 0:
        return None
    blue, green, red = header.transpose(2, 0, 1)
    pink = ((red >= 190) & (green < 80) & (blue >= 55)).astype(np.uint8)
    _, _, components, _ = cv2.connectedComponentsWithStats(pink)
    bounds = []
    for x, y, width, height, area in components[1:]:
        if not (18 <= height <= 38 and 2.2 * height <= width <= 6.4 * height
                and area >= .60 * width * height):
            continue
        mask = pink[y:y + height, x:x + width]
        if min(float(mask[:3].mean()), float(mask[-3:].mean())) < .83:
            continue
        if _has_stopwatch_and_text(header[y:y + height, x:x + width]):
            bounds.append((left + int(x), top + int(y), int(width), int(height)))
    return bounds[0] if len(bounds) == 1 else None


def without_ticket_refill_timer(canvas: np.ndarray, layout: ViewportLayout) -> np.ndarray:
    """Mask the opaque badge only in a copy for shield probes, preserving other evidence."""
    bounds = _timer_bounds(canvas, layout)
    if bounds is None:
        return canvas
    left, top, width, height = bounds
    shield_view = canvas.copy()
    shield_view[top:top + height, left:left + width] = 0
    return bind_capture(shield_view, layout=layout, overlay=capture_overlay(canvas))
