"""Count actual detector and recognizer batches on the shared Python OCR pipeline."""
from __future__ import annotations

from threading import Lock

from .ocr_pipeline import OcrPipeline


class RapidOcrEngine(OcrPipeline):
    """Instrument a native BridgeOcr or CPU ONNX backend without counting boxes as runs."""

    def __init__(self, backend: OcrPipeline):
        self.backend = backend
        self.det_runs = self.rec_runs = 0
        self._lock = Lock()

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {"det_runs": self.det_runs, "rec_runs": self.rec_runs}

    def detect(self, pixels):
        with self._lock:
            self.det_runs += 1
        return self.backend.detect(pixels)

    def vocabulary(self, model):
        return self.backend.vocabulary(model)

    def recognize(self, strips, padded, model, classes):
        with self._lock:
            self.rec_runs += 1
        return self.backend.recognize(strips, padded, model, classes)
