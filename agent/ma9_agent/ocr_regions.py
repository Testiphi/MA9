"""Named OCR fields on one normalized canvas, shared by both hosts."""
from __future__ import annotations

from .viewport import ViewportLayout, full_frame_roi, layout_of_frame

FULL = (0, 0, 1280, 720)
TOKEN_ROI = (686, 12, 106, 36)
DETAIL = (450, 580, 810, 130)
CURRENCY = (590, 0, 450, 65)
CAR_LIST = (0, 190, 1280, 480)
BANNER = (115, 50, 540, 115)

# These reference rectangles and recognition modes are checked against the
# generated desktop and Android rules. Only the original canvas uses SDK names.
OCR_NODES = {
    TOKEN_ROI: "MPReadEntryToken",
    FULL: "MPReadFull",
    DETAIL: "MPReadDetail",
    CURRENCY: "MPReadCurrency",
    CAR_LIST: "MPReadList",
    BANNER: "MPReadBanner",
}


def project(roi, layout: ViewportLayout):
    """Map a reference field exactly once. Inputs and outputs are xywh."""
    if roi == FULL:
        return 0, 0, layout.canvas_width, layout.canvas_height
    if roi == CAR_LIST:
        return layout.roi_xywh_to_canvas(roi, "stretch", v_anchor="center")
    if roi == BANNER:
        return layout.roi_xywh_to_canvas(roi, "left", v_anchor="top")
    if roi == TOKEN_ROI:
        return layout.roi_xywh_to_canvas(roi, "right", v_anchor="top")
    if roi == CURRENCY:
        # The wallet can be right-aligned or distributed across the top bar.
        x, y, w, h = layout.roi_xywh_to_canvas(roi, "right", v_anchor="top")
        left = min(x, round(layout.x_to_canvas(roi[0], "stretch"))) if layout.is_ultrawide else x
        return left, y, x+w-left, h
    if roi == DETAIL:
        # This band contains BOTH centered fuel and the right-aligned start
        # button. A single translation loses one end on an expanded screen.
        x, y, w, h = layout.roi_xywh_to_canvas(roi, "right", v_anchor="bottom")
        left = min(x, round(layout.x_to_canvas(roi[0], "center")))
        if layout.is_tall:
            left = max(0, left-24)  # Same extra margin as the tablet fuel reader.
        return left, y, x+w-left, h
    raise ValueError("未登记的 OCR 参考区域")


def on_frame(frame, roi):
    if roi == FULL:
        return full_frame_roi(frame)
    return project(roi, layout_of_frame(frame))


def padded_frame_rows(reader, context, frame):
    """A second full OCR view with a one-stride margin. Keep every original pixel and word."""
    import cv2

    pad = 32
    view = cv2.copyMakeBorder(frame, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    rows = reader.read(context, view, full_frame_roi(view))
    h, w = frame.shape[:2]
    result = []
    for row in rows:
        if len(row.get("box") or ()) != 4:
            return []
        x, y, width, height = row["box"]
        left, top = max(0, x-pad), max(0, y-pad)
        right, bottom = min(w, x+width-pad), min(h, y+height-pad)
        if left >= right or top >= bottom:
            return []
        result.append(dict(row, box=[left, top, right-left, bottom-top]))
    return result


def ink_components(mask, x, y):
    import cv2
    import numpy as np

    stats = cv2.connectedComponentsWithStats(mask.astype(np.uint8))[2]
    return sorted((int(x+l), int(y+t), int(w), int(h), int(n))
                  for l, t, w, h, n in stats[1:] if n >= 18)


def verified_lines(read_line, fields):
    """Two distinct crops of one field. A same-frame check cannot replace a fresh frame."""
    from .screen_evidence import compact, confidence

    fields = tuple(fields)
    if len(fields) < 2 or len(set(fields)) != len(fields):
        return None
    values = []
    for roi in fields:
        rows = read_line(roi)
        if (not rows or len(rows) != 1 or tuple(rows[0].get("box") or ()) != roi
                or confidence(rows[0]) < .97):
            return None
        text = compact(rows[0].get("text"))
        if not text:
            return None
        values.append(text)
    return tuple(values)
