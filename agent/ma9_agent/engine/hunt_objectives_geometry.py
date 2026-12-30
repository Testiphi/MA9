"""Hunt card bounds and progress colours measured on the current reward strip."""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class Panel:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def cx(self) -> int:
        return (self.left + self.right) // 2

    def rect(self, left, top, right, bottom):
        """Map a fraction of this particular card to canvas LTRB."""
        return (self.left + round(left * self.width), self.top + round(top * self.height),
                self.left + round(right * self.width), self.top + round(bottom * self.height))

    def crop(self, frame, *bounds):
        x, y, r, b = self.rect(*bounds)
        return frame[y:b, x:r]


def _edges(frame, upper: bool):
    """Horizontal borders in separate upper/lower bands, including narrow edge fragments."""
    height = frame.shape[0]
    lo, hi = (.275, .455) if upper else (.69, .895)
    a, b = round(lo * height), round(hi * height)
    offset = round(.005 * height) * (-1 if upper else 1)
    band = frame[a:b]
    contrast = cv2.absdiff(band, frame[a + offset:b + offset])
    weak = cv2.inRange(contrast, (0, 0, 0), (38, 38, 38))
    dark = cv2.inRange(band, (0, 0, 0), (84, 84, 84))
    mask = cv2.bitwise_not(cv2.bitwise_or(weak, dark))
    for op, span in ((cv2.MORPH_CLOSE, .009), (cv2.MORPH_OPEN, .014)):
        mask = cv2.morphologyEx(mask, op, np.ones((1, round(span * height)), np.uint8))
    for x, y, w, h, _ in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if .012 * height < w < .64 * height and h < .03 * height:
            yield int(x), int(a + y + (0 if upper else h)), int(x + w)


def _side(frame, card: Panel, left: bool) -> bool:
    """A horizontal clipping point is not a card side, even if the label still fits."""
    x = card.left if left else card.right
    radius = max(3, round(.012 * card.width))
    if x < radius * 2 or x + radius * 2 > frame.shape[1]:
        return False
    lo, hi = card.top + radius, card.bottom - radius
    band = frame[lo:hi, x - radius:x + radius]
    # Compare each interior candidate border column to the gutter on the outside.
    outer = x + (-2 if left else 2) * radius
    delta = np.abs(band.astype(np.int16) - frame[lo:hi, outer:outer + 1])
    line = delta.max(axis=(1, 2)) >= 38
    if x < .08 * frame.shape[0]:
        # The message tab can cover either side of a clipped card, but not both corners.
        end = len(line)//8
        if line[:end].mean() >= .85 and line[-end:].mean() >= .85 and line.mean() >= .5:
            return True
    return bool(line.mean() >= .75)


def _restore_tops(tops, bottoms, height, gutter):
    """An equal-pitch row of bases can bridge gaps in a shared horizontal border."""
    bases = sorted((x, y, r) for x, y, r in bottoms if r-x >= .235*height)
    for first, middle, last in zip(bases, bases[1:], bases[2:]):
        width = first[2]-first[0]
        pitch = middle[0]-first[0]
        row = (first, middle, last)
        if (not 1.012*width <= pitch <= 1.45*width or abs(last[0]-middle[0]-pitch) > gutter
                or any(abs(y-first[1]) > gutter or abs(r-x-width) > gutter for x, y, r in row)):
            continue
        for left, bottom, right in row:
            parts = [(x, y, r) for x, y, r in tops if x >= left-gutter and r <= right+gutter
                     and 1.03*width <= bottom-y <= 1.33*width]
            for x, y, r in parts:
                if abs(x-left) > gutter or abs(r-right) <= gutter:
                    continue
                line = [(a, b) for a, t, b in parts if abs(t-y) <= gutter and a >= x]
                if (any(abs(b-right) <= gutter for _, b in line)
                        and sum(b-a for a, b in line) >= .55*width):
                    yield left, y, right
                    break


def locate_panels(frame, layout) -> tuple[tuple[Panel, ...], bool, bool]:
    """Find entire cards and exposed gutters. A visible sliver vetoes the respective endpoint."""
    tops, bottoms = tuple(_edges(frame, True)), tuple(_edges(frame, False))
    height = frame.shape[0]
    gutter = max(4, round(height * .007))
    outer_l, outer_r = layout.active_left, layout.active_right
    panels = []
    for left, top, right in dict.fromkeys((*tops, *_restore_tops(tops, bottoms, height, gutter))):
        width = right - left
        if (width < .235 * height or left < outer_l + gutter or right > outer_r - gutter):
            continue
        ends = [bottom for x, bottom, end in bottoms
                if abs(x - left) <= gutter and abs(end - right) <= gutter
                and 1.03 * width <= bottom - top <= 1.33 * width]
        if not ends:
            continue
        panel = Panel(left, top, right, max(ends))
        if _side(frame, panel, True) and _side(frame, panel, False):
            panels.append(panel)
    if not panels:
        return (), False, False
    panels.sort(key=lambda box: box.left)
    first, last = panels[0], panels[-1]
    for previous, card in zip(panels, panels[1:]):
        if (abs(first.top - card.top) > gutter or abs(first.bottom - card.bottom) > gutter
                or abs(first.width - card.width) > .045 * first.width
                or not .012 * card.width <= card.left - previous.right <= .45 * card.width):
            return (), False, False
    # The margin by itself cannot prove an endpoint. During a swipe the previous
    # card may still occupy the first few percent of the viewport.
    # Require the inward vertical edge too. An info icon can mimic a top stroke.
    def remnant(left):
        boundary = first.left if left else last.right
        for edges, level in ((tops, first.top), (bottoms, first.bottom)):
            for x, y, r in edges:
                if abs(y-level) > gutter or (r >= boundary if left else x <= boundary):
                    continue
                start = r-first.width if left else x
                if _side(frame, Panel(start, first.top, start+first.width, first.bottom), not left):
                    return True
        return False
    # The card strip can be inset with the controls or span the active artwork.
    anchors_l = outer_l, max(outer_l, layout.safe_inset_left)
    anchors_r = outer_r, min(outer_r, layout.canvas_width - layout.safe_inset_right)
    left_end = (any(.16 * first.width < first.left - a < .47 * first.width for a in anchors_l)
                and not remnant(True))
    right_end = (any(.16 * last.width < a - last.right < .47 * last.width for a in anchors_r)
                 and not remnant(False))
    return tuple(panels), left_end, right_end


_BLUE = ((111, 56, 0), (218, 148, 55))
_GREEN = ((0, 161, 110), (106, 255, 235))
_RED = ((35, 0, 155), (151, 65, 255))


def _fraction(area, bounds):
    return cv2.countNonZero(cv2.inRange(area, *bounds)) / (area.shape[0] * area.shape[1])


def progress_tone(frame, panel: Panel) -> str:
    """Read the pill and the two flanking rule segments independently of the caption."""
    center = panel.crop(frame, .423, .66, .577, .733)
    wings = (panel.crop(frame, .13, .642, .30, .75), panel.crop(frame, .70, .642, .87, .75))
    if all(_fraction(area, _GREEN) > .65 for area in wings):
        # Completed finite goals invert the pill. The tick sits in the left half.
        tick = panel.crop(frame, .390, .665, .463, .73)
        dark = _fraction(center, ((0, 0, 0), (86, 77, 78)))
        return "complete" if dark > .48 and _fraction(tick, _GREEN) > .025 else "unknown"
    for tone, bounds in (("blue", _BLUE), ("green", _GREEN), ("red", _RED)):
        if _fraction(center, bounds) < .42:
            continue
        if all((cv2.inRange(area, *bounds) > 0).mean(axis=1).max() > .65 for area in wings):
            return tone
    return "unknown"
