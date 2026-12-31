"""Project tall Expand canvases to the measured garage readers. Inputs stay in canvas space."""
from dataclasses import replace

import cv2
import numpy as np

from ..global_garage_screen import SUPPORTED_SIZE
from ..viewport import layout_of_frame


def extra_height(frame):
    w, h = SUPPORTED_SIZE
    layout = layout_of_frame(frame)
    if frame.shape[1] == w and layout.safe_content_bounds() == (0, w):
        return max(0, frame.shape[0] - h)
    return 0


def control_delta(frame, action):
    # The header and checkbox follow the upper panel, Done follows its lower edge.
    extra = extra_height(frame)
    return round(extra * {"filter": .12, "toggle": .135, "apply": .93}[action])


def panel_view(obs):
    extra = extra_height(obs.frame)
    if not extra:
        return obs
    # Preserve the native square checkbox and button pixels. Only the gap between
    # the anchored groups stretches. The border, labels and controls must all pass.
    height = SUPPORTED_SIZE[1]
    top, bottom = (control_delta(obs.frame, name) for name in ("toggle", "apply"))
    y = np.arange(height)
    dy = np.interp(y, height*np.array([.072, .21, .72, .78]), [extra-bottom, top, top, bottom])
    source = np.rint(y+dy).astype(int)
    rows = []
    for r in obs.rows:
        if len(r.get("box") or ()) == 4:
            x, y, w, h = r["box"]
            start, end = np.searchsorted(source, [y, y+h])
            rows.append(dict(r, box=[x, int(start), w, int(end-start)]))
    return replace(obs, frame=obs.frame[source], rows=tuple(rows))


def grid_scale(frame):
    return 1 + round(.83*extra_height(frame)) / SUPPORTED_SIZE[1]


def grid_pixels(frame, scale):
    if scale == 1:
        return frame
    width, height = SUPPORTED_SIZE
    size = round(width/scale)
    grid = cv2.resize(frame[:round(height*scale)], (size, height), interpolation=cv2.INTER_AREA)
    return cv2.copyMakeBorder(grid, 0, 0, 0, width-size, cv2.BORDER_CONSTANT)


def grid_view(obs):
    # The tall two-row grid grows around the top edge, independently of the toolbar.
    scale = grid_scale(obs.frame)
    if scale == 1:
        return None
    frame = grid_pixels(obs.frame, scale)
    rows = tuple(dict(r, box=[round(n/scale) for n in r["box"]]) for r in obs.rows
                 if len(r.get("box") or ()) == 4)
    return replace(obs, frame=frame, rows=rows)
