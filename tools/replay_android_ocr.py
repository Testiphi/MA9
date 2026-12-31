"""Offline replay of the Android PP-OCR preprocessing and CTC output on a saved canvas.

Uses the repository's bundled models and an optional local ONNX Runtime CPU.
Does not attach to a device, initialize MFA, download models or send input.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.ocr_pipeline import DETECT_THRESHOLD, LINE_HEIGHT, OcrPipeline, decode_line, vocabulary

DEFAULT_MODELS = ROOT / "assets/resource/model/ocr"


def _decode(probs, target, padded, vocab):
    codes = probs.argmax(axis=1)
    return decode_line(codes, probs[np.arange(len(codes)), codes], target, padded, vocab)


class AndroidReplayOcr(OcrPipeline):
    def __init__(self, models=DEFAULT_MODELS, *, legacy=False):
        import onnxruntime as ort
        self.models = Path(models)
        self._checkout = ROOT if self.models == DEFAULT_MODELS else None
        if self._checkout and not (self.models / "det.onnx").exists():
            if __package__:
                from .offline_assets import model_checkout
            else:
                from offline_assets import model_checkout
            self._checkout = model_checkout(ROOT)
            self.models = self._checkout / "assets/resource/model/ocr"
        options = ort.SessionOptions()
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        options.intra_op_num_threads = 4
        self.det, self.rec = (ort.InferenceSession(str(self.models / f"{name}.onnx"), options,
                                                  providers=["CPUExecutionProvider"]) for name in ("det", "rec"))
        self.vocab = vocabulary(self.models / "keys.txt")
        self._options, self._english = options, None
        if legacy:  # Reproduce saved 0.5.20 and earlier captures without changing the shipped reader.
            self.component_threshold, self.padding, self.minimum_score = .50, 1.5*.65, .45
            self.detector_image = _legacy_detector
            self.line_image = lambda crop, width: cv2.resize(crop.astype(np.float32), (width, LINE_HEIGHT))

    def _reader(self, model):
        if not model:
            return self.rec, self.vocab
        if model != "english_v4":
            raise ValueError("未登记的 OCR 模型")
        if self._english is None:
            import onnxruntime as ort
            folder = self.models / model
            if not folder.is_dir() and self._checkout:
                folder = self._checkout / "deps/runtime-bundle/mfa-skeleton/resource/model/ocr" / model
            session = ort.InferenceSession(str(folder / "rec.onnx"), self._options,
                                           providers=["CPUExecutionProvider"])
            self._english = session, vocabulary(folder / "keys.txt")
        return self._english

    def vocabulary(self, model):
        return self._reader(model)[1]

    def detect(self, pixels):
        mean = np.float32([.485, .456, .406])
        std = np.float32([.229, .224, .225])
        tensor = pixels.astype(np.float32) * (1 / (255 * std)) - mean / std
        output = self.det.run(None, {"x": tensor.transpose(2, 0, 1)[None]})[0]
        if (output.shape != (1, 1, *pixels.shape[:2]) or not np.isfinite(output).all()
                or output.min() < -1e-6 or output.max() > 1.00001):
            raise ValueError("无效的检测图")
        values = output.reshape(-1)
        points = np.flatnonzero(values >= DETECT_THRESHOLD)
        return points, np.minimum(values[points], 1.)

    def recognize(self, strips, padded, model, classes):
        session = self._reader(model)[0]
        tensor = np.zeros((len(strips), 3, LINE_HEIGHT, padded), dtype=np.float32)
        for i, strip in enumerate(strips):
            tensor[i, :, :, :strip.shape[1]] = strip.transpose(2, 0, 1)*np.float32(2/255)-1
        output = session.run(None, {"x": tensor})[0]
        if output.ndim != 3 or output.shape[0] != len(strips) or output.shape[2] != classes:
            raise ValueError("OCR 模型与字典不匹配")
        codes = output.argmax(axis=-1)
        return codes, np.take_along_axis(output, codes[...,None], axis=-1)[...,0]


def _legacy_detector(frame):
    h, w = frame.shape[:2]
    ratio = min(1., 736. / max(w,h))
    rw, rh = (max(1, int(n*ratio/32 + .5))*32 for n in (w,h))
    xs = (np.arange(rw, dtype=np.float32)*np.float32(w/rw)).astype(np.intp).clip(0,w-1)
    ys = (np.arange(rh, dtype=np.float32)*np.float32(h/rh)).astype(np.intp).clip(0,h-1)
    return frame[ys[:,None], xs]


def main():
    parser = argparse.ArgumentParser(description="在电脑离线复核安卓端已保存的识别画面")
    parser.add_argument("image", type=Path, help="安卓业务日志中的画布截图")
    parser.add_argument("--roi", type=int, nargs=4, metavar=("X", "Y", "W", "H"))
    parser.add_argument("--exclude", type=int, nargs=4, metavar=("L", "T", "R", "B"))
    parser.add_argument("--models", type=Path, default=DEFAULT_MODELS)
    parser.add_argument("--only-rec", action="store_true")
    parser.add_argument("--model", default="", choices=["", "english_v4"])
    parser.add_argument("--legacy", action="store_true", help="按 0.5.20 及更早版本预处理旧截图")
    args = parser.parse_args()
    frame = cv2.imdecode(np.fromfile(args.image, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        parser.error("图片不可读")
    rows = AndroidReplayOcr(args.models, legacy=args.legacy)(frame, args.roi, exclude=args.exclude,
                                        only_rec=args.only_rec, model=args.model)
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
