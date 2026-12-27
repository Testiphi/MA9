"""One BGR input, box and CTC contract for native ONNX and offline replay.

Inference adapters return only the detector pixels above threshold and the
winning class of each CTC step. Neither adapter decides which text to trust.
"""
from __future__ import annotations

from functools import lru_cache
from math import ceil
from pathlib import Path

import cv2
import numpy as np

from .vision import InvalidOcr
from .viewport import clamp_roi

DETECT_LIMIT = 960
DETECT_THRESHOLD = .30
# Match the desktop FastDeploy DB box gate, not a character confidence gate.
COMPONENT_THRESHOLD = .60
BOX_PADDING = 1.5
LINE_HEIGHT = 48
LINE_WIDTH = 640
BATCH_SIZE = 8
# Little-endian pair of (flat map position or class index, probability).
PAIR = np.dtype([("index", "<i4"), ("score", "<f4")])


def request_roi(frame, roi=None, *, model="", only_rec=False):
    """Validate the same observation request before either host runs inference."""
    if model not in ("", "english_v4"):
        raise ValueError("未登记的 OCR 模型")
    if not isinstance(frame, np.ndarray):
        return roi  # SDK recording adapters may provide a non-array image handle.
    if frame.ndim != 3 or frame.shape[2] != 3 or frame.dtype != np.uint8:
        raise InvalidOcr("OCR 需要 BGR 图像")
    h, w = frame.shape[:2]
    x, y, rw, rh = tuple(map(int, roi)) if roi is not None else (0, 0, w, h)
    if min(rw, rh, w, h) < 1 or x >= w or y >= h or x+rw <= 0 or y+rh <= 0:
        raise InvalidOcr("OCR 范围越界")
    result = clamp_roi((x, y, rw, rh), w, h)
    if only_rec and result != (x, y, rw, rh):
        raise InvalidOcr("单行 OCR 不允许截断字段")
    return result


def scaled_input(frame):
    """Resize only the detector input. Recognition always samples original pixels."""
    h, w = frame.shape[:2]
    ratio = min(1., DETECT_LIMIT / max(w, h))
    shape = tuple(max(1, int(n * ratio / 32 + .5)) * 32 for n in (w, h))
    if shape == (w, h):
        return frame
    return cv2.resize(frame, shape, interpolation=cv2.INTER_LINEAR)


def detect_regions(points, scores, size, original, *, threshold=COMPONENT_THRESHOLD, padding=None):
    w, h = size
    width, height = original
    if not len(points):
        return
    if (points.ndim != 1 or scores.shape != points.shape or points[0] < 0 or points[-1] >= w*h
            or np.any(points[1:] <= points[:-1]) or not np.isfinite(scores).all()
            or np.any(scores < np.float32(DETECT_THRESHOLD)) or np.any(scores > 1.00001)):
        raise InvalidOcr("OCR 检测输出无效")
    mask = np.zeros(h*w, np.uint8)
    mask[points] = 1
    # OpenCV 4.5.5's default four-way labeller can fail on short, sparse score
    # crops. SAUF keeps four-way adjacency and emits labels in row-major order.
    image = mask.reshape(h, w)
    if hasattr(cv2, "connectedComponentsWithStatsWithAlgorithm"):
        count, labels, stats, _ = cv2.connectedComponentsWithStatsWithAlgorithm(image, 4, cv2.CV_32S, cv2.CCL_WU)
    else:
        count, labels, stats, _ = cv2.connectedComponentsWithStats(image, connectivity=4)
    sums = np.bincount(labels.reshape(-1)[points], scores, minlength=count)
    sx, sy = np.float32(width / w), np.float32(height / h)
    for i in range(1, count):
        x, y, bw, bh, n = map(int, stats[i])
        if n < 6 or bw < 3 or bh < 2 or sums[i] < threshold * n:
            continue
        # A compact label is often flush against an icon. Keep the original
        # margin for long lines and reduce bleed from a neighbouring control
        # for short labels. No text, symbol, colour or device is special-cased.
        margin = BOX_PADDING if bw >= 3*bh else BOX_PADDING * .84
        pad = np.float32(bw * bh * (margin if padding is None else padding) / (2 * (bw + bh)))
        left, top = max(0, int((x - pad) * sx + .5)), max(0, int((y - pad) * sy + .5))
        right = min(width, int((x + bw + pad) * sx + .5))
        bottom = min(height, int((y + bh + pad) * sy + .5))
        if min(right - left, bottom - top) >= 3:
            yield left, top, right - left, bottom - top


def decode_line(codes, scores, target, padded, vocab):
    """Collapse CTC repeats only after blanks have been accounted for."""
    steps = min(len(codes), ceil(len(codes) * target / padded) + 2)
    codes = codes[:steps]
    valid = (codes > 0) & (codes != np.r_[-1, codes[:-1]])
    if not valid.any():
        return "", 0.
    value = "".join(vocab[i] for i in codes[valid]).strip()
    return value, float(scores[:steps][valid].clip(0, 1).mean())


class OcrPipeline:
    """The backend provides detect(), vocabulary() and recognize() only."""

    padding = None
    component_threshold = COMPONENT_THRESHOLD
    minimum_score = 0.
    detector_image = staticmethod(scaled_input)

    @staticmethod
    def line_image(crop, width):
        return cv2.resize(crop, (width, LINE_HEIGHT), interpolation=cv2.INTER_LINEAR)

    def __call__(self, frame, roi=None, *, exclude=None, only_rec=False, model=""):
        x, y, rw, rh = request_roi(frame, roi, model=model, only_rec=only_rec)
        if min(rw, rh) < 4:
            return []
        canvas = frame[y:y+rh, x:x+rw]
        if only_rec:
            if (exclude and exclude[0] < x+rw and exclude[2] >= x
                    and exclude[1] < y+rh and exclude[3] >= y):
                return []
            boxes = [(0, 0, rw, rh)]
        else:
            detected = self.detector_image(canvas)
            points, scores = self.detect(detected)
            boxes = detect_regions(points, scores, detected.shape[1::-1], (rw, rh),
                                   threshold=self.component_threshold, padding=self.padding)

        crops = []
        for bx, by, bw, bh in boxes:
            if (exclude and exclude[0] <= x+bx+bw//2 <= exclude[2]
                    and exclude[1] <= y+by+bh//2 <= exclude[3]):
                continue
            target = max(16, min(LINE_WIDTH, ceil(float(np.float32(LINE_HEIGHT) * np.float32(bw/bh)))))
            crops.append((target, bx, by, bw, bh))
        if not crops:
            return []
        crops.sort(key=lambda t: t[0])
        vocab = self.vocabulary(model)
        rows = []
        for start in range(0, len(crops), BATCH_SIZE):
            batch = crops[start:start+BATCH_SIZE]
            padded = (batch[-1][0] + 7) // 8 * 8
            strips = [self.line_image(canvas[by:by+bh, bx:bx+bw], target)
                      for target, bx, by, bw, bh in batch]
            codes, scores = self.recognize(strips, padded, model, len(vocab))
            if (codes.ndim != 2 or len(codes) != len(batch) or not codes.size or codes.shape != scores.shape
                    or codes.min() < 0 or codes.max() >= len(vocab) or not np.isfinite(scores).all()
                    or scores.min() < 0 or scores.max() > 1.00001):
                raise InvalidOcr("OCR 识别输出无效")
            for (target, bx, by, bw, bh), ids, probs in zip(batch, codes, scores):
                value, score = decode_line(ids, probs, target, padded, vocab)
                # A low score cannot hide a warning. Each business guard has its
                # own positive threshold, the original evidence stays available.
                if value and score >= self.minimum_score:
                    rows.append(dict(text=value, confidence=score, box=[x+bx, y+by, bw, bh]))
        return sorted(rows, key=lambda r: ((r["box"][1]-y)//12, r["box"][0]))


@lru_cache(maxsize=4)
def vocabulary(path):
    return ("", *Path(path).read_text("utf8").splitlines(), " ")


def unpack_pairs(raw, batch=None):
    raw = bytes(raw)
    if len(raw) % PAIR.itemsize or (batch and (not raw or len(raw) % (batch*PAIR.itemsize))):
        raise InvalidOcr("OCR 桥接输出长度无效")
    values = np.frombuffer(raw, dtype=PAIR)
    if batch:
        values = values.reshape(batch, -1)
    return values["index"], values["score"]


class BridgeOcr(OcrPipeline):
    """Chaquopy inference adapter. Large model outputs never cross the bridge."""

    def __init__(self, bridge, models):
        self.bridge = bridge
        self.models = Path(models)

    def detect(self, pixels):
        h, w = pixels.shape[:2]
        return unpack_pairs(self.bridge.ocrDetectBgr(pixels.tobytes(), w, h, DETECT_THRESHOLD))

    def vocabulary(self, model):
        return vocabulary(self.models / model / "keys.txt")

    def recognize(self, strips, padded, model, classes):
        widths = [int(strip.shape[1]) for strip in strips]
        packed = b"".join(memoryview(strip).cast("B") for strip in strips)
        result = self.bridge.ocrLinesBgr(packed, widths, padded, model, classes)
        return unpack_pairs(result, len(strips))
