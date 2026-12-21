"""Trusted OCR assets shared by the portable host, Android and the replay tools."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path


ENGLISH_OCR_PINS = {
    "rec.onnx": "af88197ae6ab9f391e59f3f26ad8a6851c1cbbebb91d37834fb7bc21f779a8d7",
    "det.onnx": "8c3b7ee97913a7942b8565669dc9acbe8846fbbaf4b63e1d7fdb339005574a33",
    "keys.txt": "f27a6aa993c9cb67a588e7ea9aea90bb96b8e51dec6ce98bd7e76c104c1829fe",
}


def verified_ocr_models(root):
    """Use the same English name reader. Android reuses the primary detector."""
    root = Path(root)
    models = root / "resource/model/ocr"
    if not models.is_dir():
        models = root / "ocr"
    extra = models / "english_v4"
    if not extra.is_dir():
        return {}
    for name, digest in ENGLISH_OCR_PINS.items():
        path = extra / name
        if name == "det.onnx" and models == root / "ocr":
            path = models / name
        if not path.is_file() or sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("named English OCR model provenance changed")
    return {"english_v4": ENGLISH_OCR_PINS.copy()}
