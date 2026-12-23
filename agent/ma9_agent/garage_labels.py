"""Reference pictures for garage cards whose printed name OCR cannot settle.

The pictures and the rows that describe them live in ``garage_label_data.py``,
which ``tools/garage_labels.py`` writes. A Python module is the one place both
hosts can read at import time: the Android bundle stages ``ma9_agent/*.py`` and
knows its image folder only after the host has started.

Adding a car means adding a row there. The reader has one matcher for all rows
(``global_garage_screen._remaining_complete_label_image_identity``).
"""
from __future__ import annotations

import base64
from copy import deepcopy
from functools import lru_cache
import hashlib

import cv2
import numpy as np

from . import garage_label_data as data


def decode(entry) -> np.ndarray:
    """BGR pixels of one stored picture; a damaged picture must never be used."""
    raw = np.frombuffer(base64.b64decode(entry["png"]), np.uint8)
    pixels = cv2.imdecode(raw, cv2.IMREAD_COLOR)
    if (pixels is None or list(pixels.shape) != list(entry["shape"])
            or hashlib.sha256(pixels.tobytes()).hexdigest() != entry["sha256"]):
        raise ValueError("garage label picture does not match its digest")
    pixels.flags.writeable = False
    return pixels


@lru_cache(maxsize=None)
def picture(name: str) -> np.ndarray:
    return decode(data.PICTURES[name])


def source(name: str) -> dict:
    """Where a picture came from. Copied into reports, so callers may edit it."""
    return deepcopy(data.PICTURES[name]["source"])


def bind(row, pictures=None) -> dict:
    """One row with its pixels attached, in the shape the matcher reads."""
    pictures = data.PICTURES if pictures is None else pictures
    views = []
    for view in row["views"]:
        bound = {key: deepcopy(value) for key, value in view.items() if key != "pictures"}
        for part, name in view["pictures"].items():
            entry = pictures[name]
            bound[part + "_sha256"] = entry["sha256"]
            bound[part + "_pixels"] = decode(entry)
        views.append(bound)
    return {**{key: deepcopy(value) for key, value in row.items() if key != "views"}, "views": views}


def whole_labels() -> tuple:
    return tuple(bind(row) for row in data.WHOLE_LABELS)


def find(region: np.ndarray, pixels: np.ndarray):
    """Best placement of a picture in a region: ``(score, (x, y))``."""
    _, score, _, place = cv2.minMaxLoc(cv2.matchTemplate(region, pixels, cv2.TM_CCOEFF_NORMED))
    return score, place


def allows_small_text(row, model: str) -> bool:
    """Whether tiny print of this row may use the blurred second comparison.

    ``model`` is the raw reading. It has to show the words that tell this car
    from its siblings; the pictures still have to agree afterwards.
    """
    rule = row.get("small_text")
    return (rule is not None and not any(word in model for word in rule["without"])
            and all(any(word in model for word in group) for group in rule["with"]))
