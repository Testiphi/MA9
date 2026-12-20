"""Offline replay of the Android PP-OCR preprocessing and CTC output on a saved canvas.

Uses the repository's bundled models and an optional local ONNX Runtime CPU.
Does not attach to a device, initialize MFA, download models or send input.
"""
from __future__ import annotations

import argparse
import json
from math import ceil
from pathlib import Path

import cv2
import numpy as np


DEFAULT_MODELS = Path(__file__).resolve().parents[1] / "assets/resource/model/ocr"


def _detect_boxes(frame, detect):
    height, width = frame.shape[:2]
    ratio = min(1., 736. / max(width, height))
    w, h = (max(1, int(n * ratio / 32 + .5)) * 32 for n in (width, height))
    sx, sy = np.float32(width / w), np.float32(height / h)
    xs = (np.arange(w, dtype=np.float32) * sx).astype(np.intp).clip(0, width - 1)
    ys = (np.arange(h, dtype=np.float32) * sy).astype(np.intp).clip(0, height - 1)
    bgr = frame[ys[:, None], xs].astype(np.float32)
    mean = np.float32([.485, .456, .406])
    std = np.float32([.229, .224, .225])
    tensor = bgr * (1 / (255 * std)) - mean / std
    prob = detect.run(None, {"x": tensor.transpose(2, 0, 1)[None]})[0][0, 0]
    count, labels, stats, _ = cv2.connectedComponentsWithStats((prob >= .30).astype("uint8"), connectivity=4)
    sums = np.bincount(labels.ravel(), prob.ravel(), minlength=count)
    for index in range(1, count):
        x, y, bw, bh, n = map(int, stats[index])
        if n < 6 or bw < 3 or bh < 2 or sums[index] < .50 * n:
            continue
        pad = np.float32(bw * bh * 1.5 / (2 * (bw + bh))) * np.float32(.65)
        left, top = max(0, int((x - pad) * sx + .5)), max(0, int((y - pad) * sy + .5))
        right = min(width, int((x + bw + pad) * sx + .5))
        bottom = min(height, int((y + bh + pad) * sy + .5))
        if min(right - left, bottom - top) >= 3:
            yield left, top, right - left, bottom - top


def _decode(probs, target, padded, vocab):
    steps = min(len(probs), ceil(len(probs) * target / padded) + 2)
    codes = probs[:steps].argmax(axis=1)
    valid = (codes > 0) & (codes < len(vocab)) & (codes != np.r_[-1, codes[:-1]])
    if not valid.any():
        return "", 0.
    text = "".join(vocab[i] for i in codes[valid]).strip()
    return text, float(probs[np.flatnonzero(valid), codes[valid]].clip(0, 1).mean())


class AndroidReplayOcr:
    def __init__(self, models=DEFAULT_MODELS):
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        self.det, self.rec = (ort.InferenceSession(str(models / f"{name}.onnx"), options,
                                                  providers=["CPUExecutionProvider"]) for name in ("det", "rec"))
        self.vocab = [""] + (models / "keys.txt").read_text("utf8").splitlines() + [" "]

    def __call__(self, frame, roi=None, *, exclude=None):
        h, w = frame.shape[:2]
        x, y, rw, rh = roi or (0, 0, w, h)
        x, y = max(0, min(w-1, x)), max(0, min(h-1, y))
        canvas = frame[y:y+max(0, rh), x:x+max(0, rw)]
        if min(canvas.shape[:2]) < 4:
            return []
        crops = []
        for bx, by, bw, bh in _detect_boxes(canvas, self.det):
            if (exclude and exclude[0] <= x + bx + bw//2 <= exclude[2]
                    and exclude[1] <= y + by + bh//2 <= exclude[3]):
                continue
            target = max(16, min(640, ceil(float(np.float32(48) * np.float32(bw/bh)))))
            crops.append((target, bx, by, bw, bh))
        crops.sort(key=lambda entry: entry[0])
        rows = []
        for start in range(0, len(crops), 8):
            batch = crops[start:start+8]
            padded = (batch[-1][0] + 7) // 8 * 8
            tensor = np.zeros((len(batch), 3, 48, padded), dtype=np.float32)
            for i, (target, bx, by, bw, bh) in enumerate(batch):
                crop = canvas[by:by+bh, bx:bx+bw].astype(np.float32)
                scaled = cv2.resize(crop, (target, 48), interpolation=cv2.INTER_LINEAR)
                tensor[i, :, :, :target] = scaled.transpose(2, 0, 1) * np.float32(2/255) - 1
            output = self.rec.run(None, {"x": tensor})[0]
            for (target, bx, by, bw, bh), prob in zip(batch, output):
                value, score = _decode(prob, target, padded, self.vocab)
                if value and score >= .45:
                    rows.append(dict(text=value, confidence=score, box=[x+bx, y+by, bw, bh]))
        return sorted(rows, key=lambda row: (row["box"][1]//12, row["box"][0]))


def main():
    parser = argparse.ArgumentParser(description="在电脑离线复核安卓端已保存的识别画面")
    parser.add_argument("image", type=Path, help="安卓业务日志中的画布截图")
    parser.add_argument("--roi", type=int, nargs=4, metavar=("X", "Y", "W", "H"))
    parser.add_argument("--exclude", type=int, nargs=4, metavar=("L", "T", "R", "B"))
    parser.add_argument("--models", type=Path, default=DEFAULT_MODELS)
    args = parser.parse_args()
    frame = cv2.imdecode(np.fromfile(args.image, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        parser.error("图片不可读")
    rows = AndroidReplayOcr(args.models)(frame, args.roi, exclude=args.exclude)
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
