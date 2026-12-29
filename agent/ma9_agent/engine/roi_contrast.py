"""Local OCR contrast. The display capture and its purchasing evidence remain untouched."""
import cv2
import numpy as np

from ..viewport import action_layout, bind_capture, capture_overlay


def stretch_dark_roi(patch):
    """Return a detached image or None for a normal, flat or nearly black crop."""
    if patch is None or patch.dtype != np.uint8 or not patch.size:
        return None
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY) if patch.ndim == 3 else patch
    lo, hi = np.percentile(gray, (2, 98))
    if hi-lo < 12 or hi >= 226 or gray.mean() < 3 or gray.mean() > 110:
        return None
    table = np.clip((np.arange(256)-lo)*(255/(hi-lo)), 0, 255).astype(np.uint8)
    return cv2.LUT(patch, table)


def enhanced(frame, roi):
    x, y, w, h = roi
    if x < 0 or y < 0 or w <= 0 or h <= 0 or y+h > frame.shape[0] or x+w > frame.shape[1]:
        return None
    cover = capture_overlay(frame)
    if cover and cover[0] < x+w and x < cover[2] and cover[1] < y+h and y < cover[3]:
        return None
    return stretch_dark_roi(frame[y:y+h, x:x+w])


def race_view(frame):
    """Retry a HUD or track-banner miss with independent white points on a private canvas."""
    from ..track_recognizer import MP_BANNER_FULL_ROI_720P
    from ..td_hud_reader import TDProgressReader as Progress

    layout = action_layout(frame)
    if not layout:
        return None
    w, h = layout.active_width, layout.canvas_height
    view = None
    regions = [layout.roi_xywh_to_canvas(MP_BANNER_FULL_ROI_720P, "left"),
               (layout.active_left, 0, round(.19*w), round(.36*h)),
               (layout.active_right-round(.18*w), 0, round(.18*w), round(.21*h))]
    for top, bottom in ((Progress.ROI_Y0, Progress.ROI_Y1), (Progress.ALT_Y0, Progress.ALT_Y1)):
        regions.append(layout.roi_xywh_to_canvas(
            (Progress.ROI_X0, top, Progress.ROI_X1-Progress.ROI_X0, bottom-top), "left"))
    for roi in regions:
        patch = enhanced(frame, roi)
        if patch is not None:
            if view is None:
                view = frame.copy()
            x, y, width, height = roi
            view[y:y+height, x:x+width] = patch
    return None if view is None else bind_capture(view, layout=layout, overlay=capture_overlay(frame))
