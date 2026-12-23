"""Capture-scoped OCR. A new observation always invalidates every previous ROI."""
from __future__ import annotations

from .selection_runtime import ocr_roi, read_ocr_region
from .settlement_watch import captured
from .viewport import full_frame_roi, layout_of_frame
from .ocr_regions import FULL, TOKEN_ROI, OCR_NODES


class FrameReader:
    """Own one device observation, its OCR results, and the last guard evidence.

    Neither object identity nor pixel equality proves independent capture. Even
    a controller recycling the same ndarray advances a generation on capture.
    Injected recognizers own their read semantics and are never memoized.
    """

    def __init__(self, capture, recognize, check):
        self._capture = capture
        self._recognize = recognize
        self._check = check
        self._cache = {}
        self.native = recognize is ocr_roi or recognize is read_ocr_region
        self.frame = None

    def reset(self):
        self.frame = None
        self._cache.clear()

    def capture(self, context):
        self._check()
        self.reset()
        try:
            frame = self._capture(context)
            self._check()
        except Exception:
            captured(valid=False)
            raise
        self.frame = frame
        captured(valid=frame is not None and bool(getattr(frame, "size", True)))
        return frame

    def read(self, context, frame, roi, *, only_rec=False):
        self._check()
        roi = tuple(roi)
        full = full_frame_roi(frame)
        standard = full == FULL
        if roi == FULL:
            roi = full  # same capture, same pixels, one cache key on every aspect
        cacheable = self.native and frame is not None and self.frame is frame
        # The same pixels can be a multi-line detection request or a single
        # known label. Never return evidence from the other recognition mode.
        key = ("line", roi) if only_rec else roi
        if cacheable and key in self._cache:
            return self._cache[key]
        node = OCR_NODES.get(roi) if standard and not only_rec else None
        if self.native:
            # A full/list read never needs the letterbox scan for this one counter.
            token = roi[1:] == TOKEN_ROI[1:] and roi == (
                TOKEN_ROI if standard else layout_of_frame(frame).roi_xywh_to_canvas(TOKEN_ROI, "right"))
            words = read_ocr_region(context, frame, roi, node=node, only_rec=only_rec or token)
        else:
            words = self._recognize(context, frame, roi)
        self._check()
        if cacheable:
            self._cache[key] = words
        return words

    def clean_frame(self, context):
        """Only valid immediately after the popup loop reports a clean observation."""
        self._check()
        if full_frame_roi(self.frame) in self._cache:
            return self.frame
        return self.capture(context)
