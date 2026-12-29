"""Closed-loop canvas strokes. Positive columns reveal cards to the right."""
from dataclasses import dataclass
from statistics import median

import cv2
import numpy as np

from ..viewport import ViewportLayout, action_layout, capture_overlay
from .canvas_gestures import garage_gutter, horizontal_shift, swipe_veto
from .evidence import Risk


@dataclass(frozen=True)
class Stroke:
    start: tuple[int, int]
    end: tuple[int, int]
    duration_ms: int
    end_hold_ms: int = 110


@dataclass(frozen=True)
class Motion:
    dx: int
    col_pitch: float
    residual: float
    strokes: int
    confirmed: bool


def _span(layout: ViewportLayout):
    return (max(layout.active_left, layout.safe_inset_left),
            min(layout.active_right, layout.canvas_width-layout.safe_inset_right))


def column_pitch(layout, centers):
    """Two matching intervals are required. Ignore duplicate rows and missing edge cards."""
    left, right = _span(layout)
    xs = sorted(set(x for x in centers if left < x < right))
    gaps = [b-a for a, b in zip(xs, xs[1:]) if .06*(right-left) < b-a < .42*(right-left)]
    if len(gaps) < 2:
        return None
    pitch = median(gaps)
    consistent = [d for d in gaps if abs(d-pitch) <= .12*pitch]
    return median(consistent) if len(consistent) > len(gaps)/2 else None


def stroke(frame, dx, *, gallery, end_hold_ms=110):
    layout = action_layout(frame)
    if not layout:
        return None
    left, right = _span(layout)
    margin = round(.055*layout.canvas_height)
    y = round(.79*layout.canvas_height) if gallery else garage_gutter(layout)
    spans = [(left+margin, right-margin)]
    if (box := capture_overlay(frame)) and box[1]-margin <= y <= box[3]+margin:
        a, b = spans[0]
        spans = [(a, min(b, box[0]-margin)), (max(a, box[2]+margin), b)]
    a, b = max(spans, key=lambda s: s[1]-s[0])
    distance = round(abs(dx))
    if not .06*layout.canvas_height <= distance < b-a:
        return None
    x = (a+b-distance)//2
    start, end = (x+distance, y), (x, y)
    if dx < 0:
        start, end = end, start
    duration = round(260+430*distance/(right-left))
    return Stroke(start, end, duration, max(90, end_hold_ms))


def _sample(frame, layout, gallery):
    if action_layout(frame) != layout:
        return None
    left, right = _span(layout)
    if gallery:
        top, bottom = (round(layout.canvas_height*f) for f in (.74, .86))
    else:
        top, bottom = (round(layout.y_to_canvas(y, "center")) for y in (190, 665))
    band = frame[top:bottom, left:right].copy()
    if box := capture_overlay(frame):
        x, y, r, b = box
        band[max(0, y-top):max(0, b-top), max(0, x-left):max(0, r-left)] = 0
    return band


def _still(a, b):
    if a is None or b is None or a.shape != b.shape:
        return False
    delta = cv2.absdiff(a[::3, ::3], b[::3, ::3])
    return all(strip.mean() < 2.8 for strip in np.array_split(delta, 3, axis=1))


def settle(observer, clock, sample):
    """First compare at 120 and 190 ms. A late coast must stop inside the same deadline."""
    deadline = clock.monotonic()+2.2
    previous = None
    for i in range(32):
        delay = .12 if not i else .07
        if clock.monotonic()+delay > deadline:
            break
        clock.sleep(delay)
        current = sample(observer.glance().frame)
        if clock.monotonic() > deadline:
            break
        if _still(previous, current):
            return current
        previous = current
    return None


def _safe(seen, page):
    return (seen.page == page and seen.spec is not None and seen.complete and not seen.read.provisional
            and not seen.obs.ocr_reused and seen.obs.reused_from is None and not seen.facts.get("guide")
            and seen.raw.level == seen.risk.level == Risk.CLEAR and swipe_veto(seen) is None)


class CarouselController:
    """Inject a single-stroke transport accepting end_hold_ms and page-specific card readers."""

    def __init__(self, gateway, clock, swipe):
        self.gate, self.clock, self.swipe = gateway, clock, swipe
        self._carry = None

    def move(self, columns, *, page, centers, semantic):
        """Read x centers and a stable visible-card identity from fresh sightings. Never press."""
        before = self.gate.look(force_full=True)
        carry, self._carry = self._carry, None
        if (page not in {"daily_gallery", "garage", "loot_garage", "daily_event_garage"}
                or type(columns) is not int or not columns or not _safe(before, page)):
            return None
        frame = before.obs.frame
        layout = action_layout(frame)
        pitch = column_pitch(layout, centers(before))
        origin = semantic(before)
        if not pitch or origin is None:
            return None
        gallery = page == "daily_gallery"
        sample = lambda f: _sample(f, layout, gallery)
        initial = sample(frame)
        if any(part.std() < 12 for part in np.array_split(cv2.cvtColor(initial, cv2.COLOR_BGR2GRAY), 2)):
            return None
        if not _still(initial, sample(self.gate.observer.glance().frame)):
            return None
        key = (page, layout, origin)
        target = columns*pitch
        if carry and carry[0] == key and abs(carry[1]) < pitch*.2:
            target += carry[1]
        error, total = target, 0
        for attempt in (1, 2):
            plan = stroke(frame, error, gallery=gallery)
            if not plan:
                return None
            self.gate.foreign_input()
            if not self.swipe(plan.start, plan.end, plan.duration_ms, end_hold_ms=plan.end_hold_ms):
                return None
            stable = settle(self.gate.observer, self.clock, sample)
            if stable is None:
                return None
            after = self.gate.look(force_full=True)
            frame = after.obs.frame
            if (not _safe(after, page) or after.obs.seq <= before.obs.seq
                    or not _still(stable, sample(frame))):
                return None
            identity = semantic(after)
            measured = horizontal_shift(initial, stable, target)
            next_pitch = column_pitch(layout, centers(after))
            if (identity is None or identity == origin or measured is None or not next_pitch
                    or abs(next_pitch-pitch) > .12*pitch or measured*target <= 0):
                return None
            total, error = measured, target-measured
            if abs(error) <= .15*pitch:
                self._carry = ((page, layout, identity), error)
                return Motion(total, pitch, error, attempt, True)
            if abs(error) > .50*pitch or abs(error) < .06*layout.canvas_height:
                break
            before = after
        return Motion(total, pitch, error, attempt, False)
