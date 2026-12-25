"""Read-only frame capture and OCR observation layer (`Observer`).

Separates camera capture, full-frame recognition, and partial/ROI closeup rereads
from ``Gateway`` input-delivery decisions. Contains zero page-specific names or
hardcoded UI coordinates; page-level ROI/carryover hints enter exclusively via
``PageMotionPolicy``.
"""
from __future__ import annotations

from dataclasses import replace
import math
from typing import Any, Callable

from ..viewport import layout_of_frame
from .closeup import SCALES, add_rows, read_difference, with_difference
from .diff_motion import Cells, _areas, _box_cells, _cell_place, _overlap, _valid_overlay
from .evidence import Observation, PageCatalog, Sighting
from .motion_policy import PageMotionPolicy


class Outdated(RuntimeError):
    """Raised immediately before tap delivery when pre-send re-verification detects drift."""


class Stopped(RuntimeError):
    """Raised when the host requests cooperative cancellation."""


class Observer:
    """Owns capture and OCR, and numbers every frame monotonically."""

    SLOW = .5
    QUICK = .18

    def __init__(self, capture: Callable[[], Any], recognize: Callable[[Any], list], catalog: PageCatalog,
                 clock, stopping: Callable[[], bool], *, parts: Callable[[Any, list, float], list | None] | None = None,
                 roi: Callable[[Any, tuple[int, int, int, int]], list] | None = None,
                 motion_policy: PageMotionPolicy | None = None):
        if motion_policy is None:
            from .detail_guard import DEFAULT_MOTION_GUARD
            motion_policy = DEFAULT_MOTION_GUARD
        self._capture, self._recognize, self._parts, self._roi = capture, recognize, parts, roi
        self.catalog, self.clock, self.stopping = catalog, clock, stopping
        self.motion_policy = motion_policy
        self.seq = 0
        self.reading = math.inf

    @property
    def in_parts(self) -> bool:
        return self.reading > self.QUICK

    def check(self):
        if self.stopping():
            raise Stopped

    def glance(self) -> Observation:
        self.check()
        began = self.clock.monotonic()
        frame = self._capture()
        self.check()
        self.seq += 1
        at = self.clock.monotonic()
        return Observation(self.seq, began if at - began > self.SLOW else at, frame, done=at)

    def look(self) -> Sighting:
        return self.read(self.glance())

    def read(self, shot: Observation) -> Sighting:
        began = self.clock.monotonic()
        rows = tuple(self._recognize(shot.frame))
        finished = self.clock.monotonic()
        self.reading = finished - began
        self.check()
        return self.catalog.read(replace(shot, rows=rows, complete=True, ocr_done=finished))

    def identify(self, frame) -> Sighting:
        rows = tuple(self._recognize(frame))
        self.check()
        return self.catalog.read(Observation(0, self.clock.monotonic(), frame, rows))

    def _read_decision_rois(self, page: str | None, picture, cells: Cells, ov, *, starting: bool) -> list[dict]:
        rois = self.motion_policy.decision_rois(page) if starting else ()
        if not rois or self._roi is None or not cells or not hasattr(picture, "dtype"):
            return []
        new = []
        h_img, w_img = picture.shape[:2]
        place_fn = layout_of_frame(picture).bounds_ltrb_to_canvas
        for _, area, anchor, v_anchor in rois:
            rl, rt, rr, rb = place_fn(area, anchor, v_anchor=v_anchor)
            cl, ct, cr, cb = max(0, round(rl)), max(0, round(rt)), min(w_img, round(rr)), min(h_img, round(rb))
            if cr - cl < 8 or cb - ct < 8 or not (_box_cells((cl, ct, cr, cb), picture.shape) & cells):
                continue
            found_roi = list(self._roi(picture, (cl, ct, cr - cl, cb - ct)) or ())
            if ov is not None:
                ol, ot, or_, ob = ov
                found_roi = [row for row in found_roi if not (
                    row.get("box") and ol <= row["box"][0] + row["box"][2] // 2 <= or_
                    and ot <= row["box"][1] + row["box"][3] // 2 <= ob
                )]
            new = add_rows(new, found_roi)
        return new

    def reread(self, seen: Sighting, fresh: Observation, cells: Cells, *, faint=False,
               self_moving: Cells = frozenset(), starting: bool = True,
               single_scale: bool = False) -> Sighting | None:
        if self._parts is None:
            return None
        if not self.in_parts:
            return self.read(fresh)
        places = _areas(cells, fresh.frame.shape, [r["box"] for r in seen.obs.rows if r.get("box")])
        rows = [r for r in seen.obs.rows if not any(_overlap(p, r.get("box")) for p in places)]
        rows = add_rows(rows, list(self.motion_policy.preserved_rows(seen, fresh.frame, places)))
        picture, height = fresh.frame, fresh.frame.shape[0]
        ov = _valid_overlay(fresh.frame)
        if ov is not None:
            l, t, r, b = ov
            picture = picture.copy()
            picture[t:b, l:r] = 0
        new = self._read_decision_rois(seen.page, picture, cells, ov, starting=starting)
        sm_places = tuple(_cell_place(c, fresh.frame.shape) for c in (cells & self_moving)) if self_moving else ()
        if faint and places:
            prev = seen.obs.frame
            if (prev_ov := _valid_overlay(prev)) is not None or ov is not None:
                prev = prev.copy()
                for mask_rect in (prev_ov, ov):
                    if mask_rect is not None:
                        ml, mt, mr, mb = mask_rect
                        prev[mt:mb, ml:mr] = 0
            mute_diff = self.motion_policy.mute_diff_regions(seen, fresh.frame)
            picture, places = with_difference(prev, picture, places, mute_diff=mute_diff)
        scales = (SCALES[:1] if single_scale else SCALES) if places else ()
        for scale in scales:
            began = self.clock.monotonic()
            found = self._parts(picture, places, scale)
            self.check()
            if found is None:
                if scale == SCALES[0]:
                    return self.read(fresh)
                break
            if ov is not None:
                l, t, r, b = ov
                found = [row for row in found if not (
                    row.get("box") and l <= row["box"][0] + row["box"][2] // 2 <= r
                    and t <= row["box"][1] + row["box"][3] // 2 <= b
                )]
            new = add_rows(new, read_difference(found, height, self_moving_places=sm_places) if faint else found)
            now = self.clock.monotonic()
            elapsed = now - began
            if now + elapsed - fresh.at > self.QUICK or now + 2.0 * elapsed - (fresh.done or fresh.at) > 0.22:
                break
        return self.catalog.read(replace(fresh, rows=(*rows, *new), complete=False, ocr_done=self.clock.monotonic()))

    def shows(self, page: str, *, looks=5) -> bool:
        for _ in range(looks):
            if self.look().page == page:
                return True
            self.clock.sleep(.3)
        return False


__all__ = ["Observer", "Outdated", "Stopped"]
