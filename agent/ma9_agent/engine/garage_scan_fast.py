"""Capture pacing for the owned list. Stability is never ownership evidence."""
import cv2
import numpy as np

from .. import global_garage_screen as screen
from ..global_garage_screen import ROW_BANDS, SUPPORTED_SIZE
from ..viewport import action_layout
from .garage_scan_layout import grid_pixels, grid_scale


def grid_band(frame):
    # Match grid_view's upper-edge anchor. Include entire cards (especially
    # locked/trial labels outside the nameplate), plus OCR context on both sides.
    scale = grid_scale(frame)
    return round(ROW_BANDS[0][0]*scale)-18, round(ROW_BANDS[-1][1]*scale)+18


def stationary(first, second):
    if first.shape != second.shape or not action_layout(first) or action_layout(first) != action_layout(second):
        return False
    top, bottom = grid_band(first)
    if bottom > first.shape[0]:
        return False
    # Local motion of a single nameplate must not vanish in a screen average.
    delta = cv2.absdiff(first[top:bottom:4, ::4], second[top:bottom:4, ::4])
    tiles = cv2.resize(delta, (24, 12), interpolation=cv2.INTER_AREA)
    return bool(tiles.max() <= 8 and delta.mean() <= 1.5)


def confirmation_roi(first, second):
    """Only the first proof can be cropped. The action frame gets full OCR.

    Outside the grid require exact same pixels as the full safety reading.
    No OCR rows, ownership flags or names are copied between captures.
    """
    if first.shape != second.shape or first.shape[1] != SUPPORTED_SIZE[0]:
        return None
    top, bottom = grid_band(first)
    if not (np.array_equal(first[:top], second[:top]) and np.array_equal(first[bottom:], second[bottom:])):
        return None
    scale = grid_scale(first)
    grid = grid_pixels(first, scale)
    if grid.shape[1::-1] != SUPPORTED_SIZE:
        return None
    boxes = [s["box"] for s in complete_slots(grid)]
    left, right = 0, first.shape[1]
    if boxes:
        # Bound every complete card, never clip its status, class or rank.
        start = max(left, round(min(b[0] for b in boxes)*scale)-20)
        stop = min(right, round(max(b[0]+b[2] for b in boxes)*scale)+20)
        if (np.array_equal(first[top:bottom, :start], second[top:bottom, :start])
                and np.array_equal(first[top:bottom, stop:], second[top:bottom, stop:])):
            left, right = start, stop
    return (left, top, right-left, bottom-top)


def complete_slots(image):
    # Clipped slots are never projectable. Avoid running the model identity
    # and family disambiguation passes on those unusable observations.
    return [s for s in screen.detect_card_boxes(image)
            if not (s["clipped_left"] or s["clipped_right"] or s["geometry_uncertain"])]
