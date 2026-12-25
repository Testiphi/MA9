"""Canonical screen evidence for one 1280×720 observation. No device, file or session state.

Unlocated text can veto a decision. Only located, confident evidence can supply
an input target. Regions here use half-open (left, top, right, bottom) bounds.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Iterable, Mapping
import re
import unicodedata


Area = tuple[int, int, int, int]
SCREEN: Area = (0, 0, 1280, 720)


def score_integer(text: str, *, lo: int, hi: int) -> int | None:
    """Accept only a complete integer or grouped thousands, never an OCR suffix."""
    token = unicodedata.normalize("NFKC", text).strip()
    if not re.fullmatch(r"(?:[0-9]{1,3}(?:[,.][0-9]{3})+|[0-9]{1,7})", token):
        return None
    value = int(token.replace(",", "").replace(".", ""))
    return value if lo <= value <= hi else None


def back_arrow(frame):
    """The dark chevron on the white top-left corner. Never sufficient to authorize a tap."""
    from .viewport import try_to_height_720p

    canvas, layout = try_to_height_720p(frame)
    if canvas is not None:
        x0 = max(0, min(canvas.shape[1] - 58, round(layout.x_to_canvas(0, "left"))))
        corner = canvas[:48, x0:x0 + 58]
    else:
        corner = frame[:48, :58]
    if corner.shape[0] < 48 or corner.shape[1] < 58:
        return False
    from .vision import control_pixels

    # A warm projection may lower all blue values. Only the visual control
    # uses a measured white point; OCR and risk inspection retain the raw frame.
    corner = control_pixels(canvas, corner)
    return ((corner.min(axis=2) > 215).mean() > .90 and all(
        (corner[y:y+4, x:x+4].max(axis=2) < 100).mean() > .20
        for x, y in ((32, 28), (42, 16), (42, 40))))


_HOME_TEMPLATE_CACHE: dict[str, object] = {}


def navigation_template(root):
    """Load and cache the 46x47 top-right Home house icon template."""
    if root is None:
        return None
    from pathlib import Path
    import cv2
    import numpy as np

    base = Path(root)
    key = str(base)
    if key in _HOME_TEMPLATE_CACHE:
        return _HOME_TEMPLATE_CACHE[key]
    path = base / "resource/image/navigation/home.png"
    if not path.is_file():
        path = base / "assets/resource/image/navigation/home.png"
    home = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), 1) if path.is_file() else None
    tpl = home if home is not None and getattr(home, "shape", ()) == (46, 47, 3) else None
    if tpl is not None:
        _HOME_TEMPLATE_CACHE[key] = tpl
    return tpl


def home_icon(frame, template, *, discovery: bool = False) -> bool:
    """Verify the house icon at its top-right anchor using template and measured-white checks."""
    if frame is None or template is None:
        return False
    import cv2
    from .viewport import template_scales, try_to_height_720p
    from .vision import best_template_peak, control_pixels

    canvas, layout = try_to_height_720p(frame)
    if (canvas is None or getattr(template, "shape", ()) != (46, 47, 3)
            or not cv2.meanStdDev(template)[1].any()):
        return False
    x, y = layout.point_to_canvas((1250, 30), "right", v_anchor="top")
    left = x - (42 if discovery else 30)
    samples = {1.0: template}
    for scale in template_scales(canvas.shape[0], rounded=True)[1:]:
        samples[scale] = cv2.resize(template, (round(47 * scale), round(46 * scale)),
                                    interpolation=cv2.INTER_LINEAR)
    peak = best_template_peak(canvas, (left, 0, x + 30, 60), template, samples.items(), fixed_centers=True)
    if peak is None:
        return False
    cx, cy = peak.center
    if discovery:
        if peak.score < .90 or not left + 23 <= cx <= x + 6 or abs(cy - y) > 5:
            return False
    elif peak.score < .94 or abs(cx - x) > 2 or abs(cy - y) > 2:
        return False
    l, t, w, h = peak.box
    patch = control_pixels(canvas, canvas[t:t + h, l:l + w])
    diff = cv2.absdiff(patch, samples[peak.scale]).mean()
    return bool(diff < (20 if discovery else 14))


def compact(value):
    return "".join(unicodedata.normalize("NFKC", str("" if value is None else value)).split())


def merged(rows):
    return "".join(compact(r.get("text")) for r in rows if isinstance(r, Mapping)).upper()


def center(box, *, max_width: int = 1280, max_height: int = 720):
    if not isinstance(box, (tuple, list)) or len(box) != 4:
        return None
    limit = max(max_width, max_height)
    if not all(type(n) in (float, int) and 0 <= n <= limit for n in box):
        return None
    x, y, w, h = box
    if not (w > 0 and h > 0 and x + w <= max_width and y + h <= max_height):
        return None
    return x + w / 2, y + h / 2


def confidence(row, default=0.0):
    value = row.get("confidence", default)
    return value if type(value) in (float, int) and 0 <= value <= 1 and isfinite(value) else -1.


def only(values):
    iterator = iter(values)
    first = next(iterator, None)
    marker = object()
    return first if next(iterator, marker) is marker else None


@dataclass(frozen=True, slots=True)
class Word:
    text: str
    x: float
    y: float
    width: float
    height: float
    score: float

    @property
    def point(self):
        return round(self.x), round(self.y)

    def inside(self, bounds: Area):
        l, t, r, b = bounds
        return l <= self.x < r and t <= self.y < b


@dataclass(frozen=True, slots=True)
class Evidence:
    """Normalized text and geometry. Lifetime is strictly one OCR result."""
    words: tuple[Word, ...]
    all_text: str

    @classmethod
    def read(cls, rows: Iterable[Mapping] | Evidence, *, max_width: int = 1280, max_height: int = 720):
        if isinstance(rows, cls):
            return rows
        tokens = []
        labels = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            text = compact(row.get("text"))
            if not text:
                continue
            labels.append(text)
            point = center(row.get("box"), max_width=max_width, max_height=max_height)
            score = confidence(row)
            if point is not None and score >= 0:
                tokens.append(Word(text, *point, *row["box"][2:], score))
        return cls(tuple(tokens), "".join(labels).upper())

    @classmethod
    def for_frame(cls, rows: Iterable[Mapping] | Evidence, frame=None):
        if isinstance(rows, cls):
            return rows
        if frame is not None and getattr(frame, "ndim", 0) >= 2:
            from .viewport import ocr_bounds_for_frame

            mw, mh = ocr_bounds_for_frame(frame)
            return cls.read(rows, max_width=mw, max_height=mh)
        return cls.read(rows)

    def region(self, bounds: Area, threshold=.85):
        return (w for w in self.words if w.score >= threshold and w.inside(bounds))

    def unique(self, bounds: Area, labels, threshold=.85):
        return only(w for w in self.region(bounds, threshold) if w.text in labels)

    def value(self, bounds: Area, parse, threshold=.85):
        """Require a strong read and reject contradictory values even if weak."""
        found = set()
        strong = False
        for token in self.region(bounds, 0):
            value = parse(token.text)
            if value is None:
                continue
            found.add(value)
            strong |= token.score >= threshold
        return only(found) if strong else None


def words_in(rows, area: Area, threshold=.85, *, frame=None):
    if isinstance(rows, Evidence):
        ev = rows
    elif frame is not None:
        ev = Evidence.for_frame(rows, frame)
    else:
        mw = max(1280, int(round(area[2])))
        mh = max(720, int(round(area[3])))
        ev = Evidence.read(rows, max_width=mw, max_height=mh)
    for word in ev.region(area, threshold):
        yield word.text, *word.point
