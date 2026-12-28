"""Canonical screen evidence for one 1280×720 observation. No device, file or session state.

Unlocated text can veto a decision. Only located, confident evidence can supply
an input target. Regions here use half-open (left, top, right, bottom) bounds.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil, isfinite
from typing import Iterable, Mapping
import re
import unicodedata

# Minimum top-edge touch clearance (3.5% of canvas height) to avoid Android status-bar pull-down gestures.
TOP_EDGE_SAFE_RATIO = 0.035


def min_top_safe_y(height: int) -> int:
    """Return minimum canvas Y strictly below Android's top status-bar gesture zone (y >= 0.035 * H)."""
    return max(1, int(ceil(max(1, int(height)) * TOP_EDGE_SAFE_RATIO)))


Area = tuple[int, int, int, int]
SCREEN: Area = (0, 0, 1280, 720)


def score_integer(text: str, *, lo: int, hi: int) -> int | None:
    """Accept only a complete integer or grouped thousands, never an OCR suffix."""
    token = unicodedata.normalize("NFKC", text).strip()
    if not re.fullmatch(r"(?:[0-9]{1,3}(?:[,.][0-9]{3})+|[0-9]{1,7})", token):
        return None
    value = int(token.replace(",", "").replace(".", ""))
    return value if lo <= value <= hi else None


def _arrow_ink(patch, coverage):
    """Find a dark chevron against its own pale surround, even under a warm display filter."""
    import cv2
    import numpy as np

    if patch.shape[0] < 48 or patch.shape[1] < 58 or not patch.size:
        return None
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    light = float(np.median(gray))
    b, g, r = (float(np.median(patch[:, :, i])) for i in range(3))
    # A clipped channel needs the independent whole-screen proof in control_pixels.
    if (light < 140 or b < .62*light or b > r+16 or g > r+16 or (r == 255 and r-b > 30)
            or (gray >= .83*light).mean() < coverage):
        return None
    return gray < .55*light


def _narrow_arrow(patch):
    ink = _arrow_ink(patch, .90)
    return ink is not None and all(ink[y:y+4, x:x+4].mean() > .20
                                   for x, y in ((32, 28), (42, 16), (42, 40)))


def _ultrawide_back_centroid(canvas, layout) -> tuple[int, int] | None:
    """Find one complete left chevron, including when a decorative strip precedes the plate."""
    import cv2
    import numpy as np
    from .vision import control_pixels

    left = layout.active_left
    limit = max(left, layout.safe_inset_left) - left + 164
    band = control_pixels(canvas, canvas[:60, left:left + limit + 54])
    dark = cv2.inRange(band, (0, 0, 0), (105, 105, 105))
    _, labels, stats, centers = cv2.connectedComponentsWithStats(dark)
    matches = []
    for i, (x, y, w, h, area) in enumerate(stats[1:], 1):
        if not (13 <= w <= 24 and 24 <= h <= 39 and .42 <= w / h <= .78
                and .12 <= area / (w * h) <= .42):
            continue
        cx, cy = map(round, centers[i])
        if not (78 <= cx <= limit and 27 <= cy <= 42):
            continue
        # Both arms must meet on the left. A dark X, digit, rectangular hole or
        # three disconnected specks on a bright banner are not a back control.
        ys, xs = np.where(labels[y:y+h, x:x+w] == i)
        expected = np.abs(2 * ys / (h - 1) - 1) * (w - 1)
        if (np.abs(xs - expected) <= 3.5).mean() < .91:
            continue
        plate = band[:, cx-78:cx+53]
        if np.median(plate) >= 185 and _arrow_ink(plate, .88) is not None:
            matches.append((left + cx, max(min_top_safe_y(canvas.shape[0]), cy)))
    return matches[0] if len(matches) == 1 else None


def back_arrow_point(frame, *, with_kind: bool = False):
    """Return the verified canvas center of the top-left white `<` back button, or None."""
    from .viewport import capture_overlay, try_to_height_720p
    from .vision import control_pixels

    if frame is None:
        return None
    canvas, layout = try_to_height_720p(frame)
    cover = capture_overlay(frame)

    def result(kind, pt):
        if cover is not None:
            l, t, r, b = cover
            x, y = pt
            if canvas is None or canvas.shape != frame.shape or (l < x+20 and r > x-20 and t < y+22 and b > y-22):
                return None
        return (kind, pt) if with_kind else pt

    if canvas is not None:
        x0 = max(0, min(canvas.shape[1] - 58, round(layout.x_to_canvas(0, "left"))))
        corner_xs = [x0]
        if layout.is_ultrawide:
            corner_xs = dict.fromkeys(max(0, min(canvas.shape[1] - 58, base + dx))
                                      for base in (x0, layout.active_left)
                                      for dx in (0, -4, 4, -8, 8, -12, 12, -16, 16))
        for cx0 in corner_xs:
            corner = canvas[:48, cx0:cx0 + 58]
            if corner.shape[0] < 48 or corner.shape[1] < 58:
                continue
            c = control_pixels(canvas, corner)
            if _narrow_arrow(c):
                return result("narrow", (cx0 + 40, 30))
        if layout.is_ultrawide and canvas.shape[0] >= 60:
            pt = _ultrawide_back_centroid(canvas, layout)
            if pt is not None:
                return result("wide", pt)
        return None
    corner = frame[:48, :58]
    if corner.shape[0] < 48 or corner.shape[1] < 58:
        return None
    c = control_pixels(None, corner)
    if _narrow_arrow(c):
        return result("narrow", (40, 30))
    return None


def bright_nav_pair(frame, rgb, layout, cover):
    """Prove the undimmed car/gear or back/house pair when fixed points fall on dark pixels."""
    import cv2
    import numpy as np

    if cover is not None and frame.shape[:2] != rgb.shape[:2]:
        return False
    if layout.is_ultrawide:
        bright = rgb[10:49].max(axis=2) >= 175
        if cover:
            l, t, r, b = cover
            bright[max(0, t-10):max(0, b-10), max(0, l):r] = False
        left = max(layout.active_left, layout.safe_inset_left) + 140
        right = round(layout.x_to_canvas(680, "right"))
        if (np.count_nonzero(bright[:, layout.active_left:left]) >= 40
                and np.count_nonzero(bright[:, right:layout.active_right]) >= 40):
            return True

    def icons(start, end):
        band = rgb[6:67, start:end]
        if not band.size:
            return
        white = cv2.inRange(band, (160, 160, 160), (255, 255, 255))
        _, labels, stats, _ = cv2.connectedComponentsWithStats(white)
        for i, (x, y, w, h, area) in enumerate(stats[1:], 1):
            if not (32 <= w <= 68 and 26 <= h <= 51 and 26 <= y + 6 + h / 2 <= 42):
                continue
            if cover is not None:
                l, t, r, b = cover
                if l < start+x+w and r > start+x and t < y+6+h and b > y+6:
                    continue
            mask = labels[y:y+h, x:x+w] == i
            bright = band[y:y+h, x:x+w].min(axis=2) >= 220
            if np.count_nonzero(bright & mask) < .12 * area:
                continue
            yield w / h, area / (w*h), cv2.resize(mask.astype(np.float32), (16, 16), interpolation=cv2.INTER_AREA)

    # Neither a bright square nor a strip of text has the four teeth and empty axle,
    # or the roof, solid walls and open doorway of the house.
    right = layout.active_right
    for aspect, fill, g in icons(max(0, right - 195), right):
        if not .88 <= aspect <= 1.14:
            continue
        if (.66 <= fill <= .86 and g[:3, :4].mean() < .1 and g[:3, 12:].mean() < .1
                and g[:3, 7:9].mean() > .60 and g[5:11].mean() > .9
                and g[12:, 6:10].mean() < .13 and min(g[12:, :5].mean(), g[12:, 11:].mean()) > .85):
            return back_arrow_point(frame) is not None
        if (.31 <= fill <= .49 and g[6:10, 6:10].mean() < .08
                and min(g[7:9, :2].mean(), g[7:9, -2:].mean(), g[:2, 7:9].mean(), g[-2:, 7:9].mean()) > .6
                and min(g[3:5, 5:11].mean(), g[11:13, 5:11].mean()) > .65):
            left = layout.active_left
            for ratio, mass, car in icons(left, left + 260):
                # Dark windshield and open space between two white tyres.
                if (1.45 <= ratio <= 1.92 and .46 <= mass <= .68 and car[:4, 5:11].mean() < .25
                        and car[5:14, 4:12].mean() > .82 and car[11:14].mean() > .82
                        and car[-1, 3:13].mean() < .16 and min(car[-1, :2].mean(), car[-1, -2:].mean()) > .45):
                    return True
    return False


def back_arrow(frame):
    """The dark chevron on the white top-left corner. Never sufficient to authorize a tap."""
    return back_arrow_point(frame) is not None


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


def home_icon_point(frame, template, *, discovery: bool = False) -> tuple[int, int] | None:
    """Return the verified canvas center of the top-right Home house icon, or None."""
    if frame is None or template is None:
        return None
    import cv2
    from .viewport import template_scales, try_to_height_720p
    from .vision import best_template_peak, control_pixels

    canvas, layout = try_to_height_720p(frame)
    if (canvas is None or getattr(template, "shape", ()) != (46, 47, 3)
            or not cv2.meanStdDev(template)[1].any()):
        return None
    x, y = layout.point_to_canvas((1250, 30), "right", v_anchor="top")
    samples = {1.0: template}
    extra_scales = (1.12, 1.18, 1.25) if layout.is_ultrawide else ()
    for scale in (*template_scales(canvas.shape[0], rounded=True)[1:], *extra_scales):
        if scale not in samples:
            samples[scale] = cv2.resize(template, (round(47 * scale), round(46 * scale)),
                                        interpolation=cv2.INTER_LINEAR)
    if layout.is_ultrawide:
        left = max(0, x - 145)
        right = min(canvas.shape[1], x + 36)
        bottom = min(canvas.shape[0], 76)
    else:
        left = x - (42 if discovery else 36)
        right = x + 34
        bottom = 66
    peak = best_template_peak(canvas, (left, 0, right, bottom), template, samples.items(), fixed_centers=True)
    if peak is None:
        return None
    cx, cy = peak.center
    if layout.is_ultrawide:
        if peak.score < (.90 if discovery else .94) or not x - 125 <= cx <= x + 16 or abs(cy - y) > 12:
            return None
    elif discovery:
        if peak.score < .90 or not left + 23 <= cx <= x + 6 or abs(cy - y) > 5:
            return None
    else:
        if peak.score < .94 or abs(cx-x) > 8 or abs(cy-y) > 7:
            return None
        if abs(cx-x) + abs(cy-y) > 5 and not back_arrow_point(canvas):
            return None
    l, t, w, h = peak.box
    patch = control_pixels(canvas, canvas[t:t + h, l:l + w])
    model = cv2.cvtColor(samples[peak.scale], cv2.COLOR_BGR2GRAY)
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    foreground, surround = gray[model > 190], gray[model < 80]
    if (not foreground.size or not surround.size or foreground.mean() < 128
            or foreground.mean() - surround.mean() < .55*foreground.mean()):
        return None
    if patch[:, :, 0].max() < 210 and not back_arrow_point(canvas):
        return None
    if cv2.matchTemplate(gray, model, cv2.TM_CCOEFF_NORMED).item() < (.89 if discovery else .93):
        return None
    safe_y = max(min_top_safe_y(canvas.shape[0]), round(cy))
    return round(cx), min(canvas.shape[0] - 1, safe_y)


def home_icon(frame, template, *, discovery: bool = False) -> bool:
    """Verify the house icon at its top-right anchor using template and measured-white checks."""
    return home_icon_point(frame, template, discovery=discovery) is not None


def compact(value):
    return "".join(unicodedata.normalize("NFKC", str("" if value is None else value)).split())


def merged(rows):
    return "".join(compact(r.get("text")) for r in rows if isinstance(r, Mapping)).upper()


def center(box, *, max_width: int = 2400, max_height: int = 1440):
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
    def read(cls, rows: Iterable[Mapping] | Evidence, *, max_width: int = 2400, max_height: int = 1440):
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
