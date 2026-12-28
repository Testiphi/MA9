"""Menu-only viewing bounds. Keep all captured pixels and the original touch coordinates."""
from dataclasses import replace

import cv2
import numpy as np

from ..viewport import ViewportLayout, layout_of_frame


def menu_panel_layout(frame: np.ndarray) -> ViewportLayout:
    """Locate paired navy side panels on a normalized menu, without changing capture or input geometry."""
    layout = layout_of_frame(frame)
    if (not layout.is_ultrawide or getattr(frame, "ndim", 0) != 3 or frame.shape[2] != 3
            or frame.shape[:2] != (layout.canvas_height, layout.canvas_width) or frame.dtype != np.uint8):
        return layout
    limit = min(layout.extra_width // 2, layout.canvas_height // 5)
    if limit < 5:
        return layout

    def seam(band):
        # Compression can feather the transition over two columns. Require an
        # extended vertical boundary and a dark blue outer strip on both sides.
        b, g, r = cv2.split(band)
        jump = cv2.max(cv2.absdiff(b[:, 1:], b[:, :-1]), cv2.absdiff(r[:, 1:], r[:, :-1]))
        votes = np.count_nonzero(jump > 11, axis=0)
        width = 1 + int(votes.argmax())
        if width < 4 or votes[width - 1] < layout.canvas_height * .18:
            return 0
        navy = (cv2.subtract(b, r) > 8) & (cv2.max(b, g) < 90)
        return width if navy[:, :width-1].mean() >= .88 else 0

    view = frame[:, layout.active_left:layout.active_right]
    left = seam(view[:, :limit+1])
    if not left:
        return layout
    right = seam(view[:, -limit-1:][:, ::-1])
    if not right or abs(left - right) > 2:
        return layout
    return replace(layout, active_left=layout.active_left + left, active_right=layout.active_right - right)
