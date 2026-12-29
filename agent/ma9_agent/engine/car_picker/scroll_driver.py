"""Horizontal garage scroll driver with risk veto and ``Gateway`` / ``Purse`` isolation.

Responsibilities:
- Verify the current garage, foreground and swipe lane before every gesture;
- Swipe left/right in viewport-mapped coordinates and **always** invoke
  ``gateway.foreign_input()`` (which resets ``Tracker`` and calls ``Purse.interrupt()``);
- Wait for 2-frame stationary carousel settle before returning observations;
- Detect left origin and right list boundary + deduplicate overlapping viewports.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal, Sequence

import cv2
import numpy as np

from ...viewport import action_layout, capture_overlay, layout_of_frame, template_scales, try_to_height_720p
from ..canvas_gestures import garage_gutter, correction, horizontal_drag, horizontal_shift, settled_frame, swipe_veto
from ..evidence import Sighting
from ..gateway import Gateway
from ..recovery import Fault, FaultError
from .policy import candidate_keys
from .types import CarCandidate, SwipeOpenedDetail


def owned_view(frame) -> bool | None:
    """Read the car tile between the heart and funnel, even when the funnel is inverted."""
    layout = action_layout(frame)
    if layout is None:
        return None
    height = layout.canvas_height
    right = layout.active_right
    left = right - round(.55 * height)
    top = round(.09 * height)
    strip = frame[top:round(.29 * height), left:right]
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    # Use the two flanking square tiles as the ruler. The middle tile can be
    # disabled (grey car on navy), selected (white outline) or white.
    contours, _ = cv2.findContours((gray >= 100).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    tiles = [(x, y, w, h) for x, y, w, h in map(cv2.boundingRect, contours)
             if .055 * height <= h <= .105 * height and .90 <= w/h <= 1.10]
    pairs = [(a, b) for a in tiles for b in tiles
             if abs(a[1]-b[1]) <= .08*a[3] and abs(a[2]-b[2]) <= .1*a[2]
             and 2.0 <= (b[0]-a[0])/a[2] <= 2.25]
    if len(pairs) != 1:
        return None
    (x, y, w, h), (end, _, _, _) = pairs[0]
    x = round((x + end)/2)
    cover = capture_overlay(frame)
    if cover and cover[0] < left+x+w and cover[2] > left+x and cover[1] < top+y+h and cover[3] > top+y:
        return None
    inner = gray[y+h//8:y+h-h//8, x+w//8:x+w-w//8]
    light, dark = (inner > 180).mean(), (inner < 75).mean()
    border = gray[y:y+h, x:x+w]
    if dark > .48 and ((inner > 100).mean() > .08 or (border > 180).mean() > .12):
        return True
    if light > .48 and dark > .08:
        return False
    return None


def view_pending(frame) -> bool:
    """Hold classic selection if its toggle would undo the visible active filter."""
    from ...mp_card_screen import is_owned_filter_enabled_visual
    return owned_view(frame) is True and not is_owned_filter_enabled_visual(frame)


def main_card_point(frame, card, *, grid=False):
    """Check a projected vehicle point against the active canvas and the physical card."""
    layout = action_layout(frame)
    x, y, w, h = card.box
    if not layout or h <= 0 or not 1.70 <= w/h <= 2.25:
        return None
    px, py = card.point
    if grid:
        # A repeated cell template describes the grid origin. Only accept
        # already centred taps in neighbouring cells, never remap a stray tap.
        x += max(0, (px-x)//w)*w
        y += max(0, (py-y)//h)*h
    if not x <= px < x+w or not y <= py < y+h:
        return None
    if not (.30 <= (px-x)/w <= .38 and .54 <= (py-y)/h <= .68):
        if grid:
            return None
        px, py = x + round(.34*w), y + round(.61*h)
    left = max(layout.active_left, layout.safe_inset_left)
    right = min(layout.active_right, layout.canvas_width-layout.safe_inset_right)
    if left+.1*w <= px < right-.1*w and .15*h <= py < layout.canvas_height-.15*h:
        return px, py
    return None


def is_loot_left_origin(frame: np.ndarray) -> bool:
    """Detect the empty blue left margin + first-column card borders on Daily Car Loot garage."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return False
    ch = int(canvas.shape[0])
    dx = int(round(layout.x_to_canvas(49, "left") - 49))
    for sc in template_scales(ch):
        ok = True
        m0, m1 = int(round(49 * sc)) + dx, int(round(89 * sc)) + dx
        b0 = int(round((93 if sc == 1.0 else 92) * sc)) + dx
        b1 = int(round((101 if sc == 1.0 else 102) * sc)) + dx
        bh = int(round(195 * sc))
        for ref_y in (210, 450):
            y = int(round(layout.y_to_canvas(ref_y, "center"))) if sc == 1.0 else int(round(ref_y * sc))
            band = canvas[max(0, y):min(ch, y + bh)]
            if band.shape[0] < 160 or b1 > canvas.shape[1] or m0 < 0:
                ok = False
                break
            if float((band[:, m0:m1].max(axis=2) < 105).mean()) < 0.94:
                ok = False
                break
            if float((band[:, b0:b1].min(axis=2) > 130).mean(axis=0).max()) < 0.80:
                ok = False
                break
        if ok:
            return True
    if ch > 730:
        m0, m1, b0, b1 = 46 + dx, 79 + dx, 80 + dx, 104 + dx
        if m0 >= 0 and b1 <= canvas.shape[1]:
            bands = [canvas[max(0, int(round(layout.y_to_canvas(ry, "center")))):
                            min(ch, int(round(layout.y_to_canvas(ry, "center"))) + 195)]
                     for ry in (210, 450)]
            if all(b.shape[0] >= 160
                   and float((b[:, m0:m1].max(axis=2) < 105).mean()) >= 0.94
                   and float((b[:, b0:b1].min(axis=2) > 130).mean(axis=0).max()) >= 0.80
                   for b in bands):
                return True
    return False


def _car_rows(frame: np.ndarray) -> np.ndarray | None:
    if frame is None or not hasattr(frame, "shape") or frame.ndim != 3:
        return None
    layout = layout_of_frame(frame)
    fh = int(frame.shape[0])
    y0 = max(0, int(round(layout.y_to_canvas(190, "center"))))
    y1 = min(fh, int(round(layout.y_to_canvas(665, "center"))))
    if y1 - y0 < 60:
        return None
    return frame[y0:y1]


def _carousel_thumbnail(frame: np.ndarray) -> np.ndarray | None:
    rows = _car_rows(frame)
    if rows is None:
        return None
    gray = cv2.cvtColor(rows, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, (160, 60), interpolation=cv2.INTER_AREA)


def carousel_distance(a: np.ndarray, b: np.ndarray) -> float:
    if (a is None or b is None or a.shape != b.shape or layout_of_frame(a) != layout_of_frame(b)
            or capture_overlay(a) != capture_overlay(b)):
        return 999.0
    ta, tb = _carousel_thumbnail(a), _carousel_thumbnail(b)
    if ta is None or tb is None:
        return 999.0
    return float(np.mean(cv2.absdiff(ta, tb)))


@dataclass
class ViewportMemory:
    """Deduplicates cards across overlapping horizontal viewports."""

    resolved: dict[str, CarCandidate]
    fuelled: set[str]
    unresolved_slots: set[str]

    def __init__(self) -> None:
        self.resolved = {}
        self.fuelled = set()
        self.unresolved_slots = set()
        self._by_primary: dict[str, CarCandidate] = {}

    def resolved_candidates(self) -> tuple[CarCandidate, ...]:
        return tuple(self._by_primary.values())

    def observe(
        self,
        swipes: int,
        candidates: Sequence[CarCandidate],
        *,
        is_eligible: Callable[[CarCandidate], bool] | None = None,
    ) -> int:
        for idx, cand in enumerate(candidates):
            keys = candidate_keys(cand)
            primary = next(iter(sorted(keys)), None)
            if not cand.uncertain and primary:
                self._by_primary[primary] = cand
                self.resolved[primary] = cand
                eligible = (
                    bool(is_eligible(cand))
                    if is_eligible is not None
                    else (cand.playable and type(cand.fuel) is int and cand.fuel > 0)
                )
                for k in keys:
                    self.resolved[k] = cand
                    self.unresolved_slots.discard(f"id:{k}")
                    if eligible:
                        self.fuelled.add(k)
                    else:
                        self.fuelled.discard(k)
            else:
                tag = f"id:{primary}" if primary else f"vp:{swipes}:{idx}:{cand.box[0] // 80}"
                if cand.uncertain and not (primary and primary in self.resolved):
                    self.unresolved_slots.add(tag)
        return len(self.unresolved_slots)


class GarageScrollDriver:
    """Safe horizontal scroll driver over ``Gateway`` with 2-frame stationary checks."""

    def __init__(
        self,
        gateway: Gateway,
        clock: Any,
        swipe_fn: Callable[[tuple[int, int], tuple[int, int], int], bool],
        *,
        garage_pages: frozenset[str] = frozenset({"loot_garage", "garage"}),
        origin_detector: Callable[[np.ndarray], bool] | None = is_loot_left_origin,
        origin_sighting_detector: Callable[[Sighting], bool] | None = None,
        swipe_planner: Callable[[np.ndarray, Literal["next", "prev"], bool], tuple[tuple[int, int], tuple[int, int], int]] | None = None,
    ):
        self.gateway = gateway
        self.clock = clock
        self.swipe_fn = swipe_fn
        self.garage_pages = garage_pages
        self.origin_detector = origin_detector
        self.origin_sighting_detector = origin_sighting_detector
        self.swipe_planner = swipe_planner
        self.last_settled: Sighting | None = None
        self.moves = {"prev": 0, "next": 0}

    def _validate_sighting(self, seen: Sighting) -> None:
        if seen.spec is not None and (seen.spec.hazard or seen.spec.modal):
            fault = Fault.SESSION if seen.page == "conflict" else (
                Fault.SPENDING if seen.spec.hazard else Fault.TRANSIENT
            )
            raise FaultError(fault, f"garage_overlay:{seen.page}")
        if veto := swipe_veto(seen):
            fault = {"layout": Fault.TRANSIENT, "session": Fault.SESSION}.get(veto, Fault.SPENDING)
            raise FaultError(fault, f"garage_overlay:{veto}")
        if seen.page not in self.garage_pages:
            raise FaultError(Fault.TRANSIENT, f"garage_unexpected_page:{seen.page}")
        if "blue_tokens" in seen.facts or "coins" in seen.facts:
            self.gateway.purse.read(seen.facts)

    def wait_settled_garage(self, *, max_polls: int = 24, poll_s: float = 0.16,
                            after_drag=False) -> Sighting | SwipeOpenedDetail:
        """Spend at most 2.2 s on motion, then validate a fresh observation before any input."""
        deadline = self.clock.monotonic() + 2.2
        for _ in range(2):
            frame = settled_frame(self.gateway.observer, self.clock, _carousel_thumbnail,
                                  limit=deadline-self.clock.monotonic(), polls=max_polls, interval=poll_s)
            if frame is None:
                break
            seen = self.gateway.look(force_ocr=True)
            if after_drag and seen.page == "menu":
                self.clock.sleep(.35)
                seen = self.gateway.look(force_ocr=True)
            if after_drag and seen.page == "detail" and not swipe_veto(seen):
                return SwipeOpenedDetail(seen)
            if seen.page is None:
                continue
            self._validate_sighting(seen)
            if carousel_distance(frame, seen.obs.frame) < 2.8 and owned_view(frame) == owned_view(seen.obs.frame):
                self.last_settled = seen
                return seen
        raise FaultError(Fault.TRANSIENT, "garage_not_stationary")

    def at_origin(self, frame_or_sighting: Any) -> bool:
        if self.origin_sighting_detector is not None and isinstance(frame_or_sighting, Sighting):
            return bool(self.origin_sighting_detector(frame_or_sighting))
        frame = frame_or_sighting.obs.frame if isinstance(frame_or_sighting, Sighting) else frame_or_sighting
        return bool(self.origin_detector and frame is not None and self.origin_detector(frame))

    def ensure_origin(self, *, max_rewinds: int = 6, arrival: Sighting | None = None) -> tuple[Sighting, bool] | SwipeOpenedDetail:
        """Settle the garage and rewind left until the list origin is reached."""
        seen = arrival or getattr(getattr(self.gateway, "tracker", None), "last", None)
        if (self.garage_pages == frozenset({"loot_garage"}) and seen and seen.page == "loot_garage"
                and seen.complete and not seen.obs.ocr_reused and seen.obs.reused_from is None
                and not seen.read.provisional and self.at_origin(seen)):
            self._validate_sighting(seen)
            if carousel_distance(seen.obs.frame, self.gateway.observer.glance().frame) < 2.8:
                self.last_settled = seen
                return seen, True
            self.last_settled = None
        if seen is None or seen is not self.last_settled:
            seen = self.wait_settled_garage()
        if self.at_origin(seen):
            return seen, True
        for _ in range(max_rewinds):
            step = self.step("prev", wide=True, before=seen)
            if isinstance(step, SwipeOpenedDetail):
                return step
            moved, at_left, _ = step
            seen = self.last_settled or self.wait_settled_garage()
            if at_left or not moved or self.at_origin(seen):
                return seen, True
        return seen, self.at_origin(seen)

    def step(
        self,
        direction: Literal["next", "prev"],
        *,
        wide: bool = False,
        before: Sighting | None = None,
    ) -> tuple[bool, bool, bool] | SwipeOpenedDetail:
        """Execute one risk-checked horizontal swipe and isolate ``Gateway`` + ``Purse``."""
        if before is not None:
            self._validate_sighting(before)
            check_shot = self.gateway.observer.glance()
            if carousel_distance(before.obs.frame, check_shot.frame) >= 2.8:
                before = self.wait_settled_garage()
        else:
            before = self.wait_settled_garage()
        before_frame = before.obs.frame
        if self.swipe_planner is not None:
            start, end, dur = self.swipe_planner(before_frame, direction, wide)
        else:
            from ...vehicle_screen import detect_cards
            layout = layout_of_frame(before_frame)
            y = garage_gutter(layout, detect_cards(before_frame))
            if direction == "next":
                p1, p2, dur = ((1080, y), (220, y), 460) if wide else ((980, y), (320, y), 420)
            else:
                p1, p2, dur = ((180, y), (1120, y), 320) if wide else ((300, y), (960, y), 380)
            start = round(layout.x_to_canvas(p1[0], "center")), y
            end = round(layout.x_to_canvas(p2[0], "center")), y
        drag = horizontal_drag(before_frame, start, end, dur)
        if not drag:
            raise FaultError(Fault.TRANSIENT, "garage_swipe_obstructed")
        start, end, dur = drag
        self.moves[direction] += 1
        after = self._drag(start, end, dur)
        if isinstance(after, SwipeOpenedDetail):
            return SwipeOpenedDetail(after.seen, direction)
        actual = horizontal_shift(_car_rows(before_frame), _car_rows(after.obs.frame), start[0]-end[0])
        trim = correction(after.obs.frame, start, end, actual)
        if (trim and before.page == after.page and after.complete and not after.obs.ocr_reused
                and layout_of_frame(before_frame) == layout_of_frame(after.obs.frame)
                and capture_overlay(before_frame) == capture_overlay(after.obs.frame)
                and not after.read.provisional and not (direction == "prev" and self.at_origin(after))):
            fresh = self.gateway.observer.glance().frame
            if carousel_distance(after.obs.frame, fresh) >= 2.8:
                # Rotation or late motion invalidates both the correction and the cached selection.
                self.last_settled = None
                after = self.wait_settled_garage()
            elif correction(fresh, start, end, actual):
                after = self._drag(*trim)
        if isinstance(after, SwipeOpenedDetail):
            return SwipeOpenedDetail(after.seen, direction)
        moved = carousel_distance(before_frame, after.obs.frame) >= 3.0
        at_left = self.at_origin(after) or (direction == "prev" and not moved)
        return moved, at_left, direction == "next" and not moved

    def _drag(self, start, end, dur):
        try:
            ok = bool(self.swipe_fn(start, end, dur))
        finally:
            self.last_settled = None
            self.gateway.foreign_input()
        if not ok:
            raise FaultError(Fault.TRANSIENT, "garage_swipe_failed")
        return self.wait_settled_garage(after_drag=True)
