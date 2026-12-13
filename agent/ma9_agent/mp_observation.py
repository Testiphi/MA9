"""Capture-scoped OCR. A new observation always invalidates every previous ROI."""
from __future__ import annotations

from .selection_runtime import ocr_roi


FULL = (0, 0, 1280, 720)

# Existing named nodes avoid cloning the entire resource pipeline per read.
OCR_NODES = {
    (686, 12, 106, 36): "MPReadEntryToken",
    FULL: "MPReadFull",
    (450, 580, 810, 130): "MPReadDetail",
    (590, 0, 450, 65): "MPReadCurrency",
    (0, 190, 1280, 480): "MPReadList",
    (115, 50, 540, 115): "MPReadBanner",
}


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
        self.native = recognize is ocr_roi
        self.frame = None

    def reset(self):
        self.frame = None
        self._cache.clear()

    def capture(self, context):
        self._check()
        self.reset()
        frame = self._capture(context)
        self._check()
        self.frame = frame
        return frame

    def read(self, context, frame, roi):
        self._check()
        roi = tuple(roi)
        cacheable = self.native and frame is not None and self.frame is frame
        if cacheable and roi in self._cache:
            return self._cache[roi]
        node = OCR_NODES.get(roi)
        if self.native and node and hasattr(context, "run_recognition"):
            detail = context.run_recognition(node, frame)
            words = [dict(text=r.text, confidence=float(r.score), box=list(r.box))
                     for r in (detail.all_results or ())] if detail else []
        else:
            words = self._recognize(context, frame, roi)
        self._check()
        if cacheable:
            self._cache[roi] = words
        return words

    def clean_frame(self, context):
        """Only valid immediately after the popup loop reports a clean observation."""
        self._check()
        if FULL in self._cache:
            return self.frame
        return self.capture(context)
