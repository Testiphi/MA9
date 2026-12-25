"""Read-only frame capture and OCR observation layer (`Observer`).

Separates camera capture, full-frame recognition, and partial/ROI closeup rereads
from ``Gateway`` input-delivery decisions. Contains zero page-specific names or
hardcoded UI coordinates; page-level ROI/carryover hints enter exclusively via
``PageMotionPolicy``.
"""
from __future__ import annotations

from dataclasses import replace
import math
import re
from typing import Any, Callable

from ..viewport import layout_of_frame
from .closeup import SCALES, add_rows, read_difference, with_difference
from .diff_motion import (
    Cells,
    StaticSkipPolicy,
    _areas,
    _box_cells,
    _cell_place,
    _overlap,
    _valid_overlay,
    changed_cells,
    expand_shimmer_cells,
    frames_nearly_static,
    static_thumb,
)
from .evidence import Observation, PageCatalog, Risk, Sighting
from .motion_policy import PageMotionPolicy

_START_TRIGGER_LABEL = re.compile(r"开始|开始比赛|PLAY|START")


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
                 motion_policy: PageMotionPolicy | None = None,
                 static_policy: StaticSkipPolicy | None = None):
        if motion_policy is None:
            from .detail_guard import DEFAULT_MOTION_GUARD
            motion_policy = DEFAULT_MOTION_GUARD
        self._capture, self._recognize, self._parts, self._roi = capture, recognize, parts, roi
        self.catalog, self.clock, self.stopping = catalog, clock, stopping
        self.motion_policy = motion_policy
        self.static_policy = StaticSkipPolicy() if static_policy is None else static_policy
        self.seq = 0
        self.reading = math.inf
        self.ocr_calls = 0
        self.ocr_skips = 0
        self.invalidate_cache()

    def invalidate_cache(self) -> None:
        """Drop any cached static-frame OCR reference immediately after input or risk."""
        self._static_base: Sighting | None = None
        self._static_prev: Sighting | None = None
        self._static_thumb: Any = None
        self._static_ov: tuple[int, int, int, int] | None = None
        self._static_shimmer: Cells = Cells()
        self._static_skips = 0

    @staticmethod
    def _same_controls(a: Sighting, b: Sighting) -> bool:
        ca, cb = a.read.controls, b.read.controls
        return set(ca) == set(cb) and all(ca[k].same(cb[k]) for k in ca)

    @staticmethod
    def _cacheable_sighting(seen: Sighting) -> bool:
        if seen.page is None or seen.spec is None or seen.spec.modal or seen.spec.hazard:
            return False
        if seen.risk.level > Risk.CLEAR:
            return False
        if "playable" in seen.facts or "touchdrive" in seen.facts:
            return False
        for ctrl in seen.read.controls.values():
            if not ctrl.navigates and _START_TRIGGER_LABEL.fullmatch(ctrl.label.strip().upper()):
                return False
        return True

    def _can_reuse(self, shot: Observation) -> bool:
        pol, base = self.static_policy, self._static_base
        if not pol.enabled or base is None or self._static_thumb is None:
            return False
        cap = pol.max_shimmer_skips if self._static_shimmer else pol.max_skips
        if self._static_skips >= cap:
            return False
        end = shot.at if shot.done is None else shot.done
        if end - base.obs.at > pol.max_window_s or shot.apart(base.obs):
            return False
        return frames_nearly_static(
            base.obs.frame, self._static_thumb, self._static_ov, shot.frame,
            pol, shimmer_cells=self._static_shimmer,
        )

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

    def look(self, *, force_ocr: bool = False) -> Sighting:
        shot = self.glance()
        if not force_ocr and self._can_reuse(shot):
            base = self._static_base
            assert base is not None
            reused = self.catalog.read(replace(
                shot, rows=base.obs.rows, complete=True,
                ocr_done=self.clock.monotonic(), ocr_reused=True, reused_from=base.obs.seq,
            ))
            if self._cacheable_sighting(reused) and reused.key == base.key:
                self._static_skips += 1
                self.ocr_skips += 1
                return reused
        return self.read(shot)

    def read(self, shot: Observation) -> Sighting:
        began = self.clock.monotonic()
        rows = tuple(self._recognize(shot.frame))
        finished = self.clock.monotonic()
        self.reading = finished - began
        self.ocr_calls += 1
        self.check()
        seen = self.catalog.read(replace(shot, rows=rows, complete=True, ocr_done=finished))
        info = static_thumb(shot.frame, self.static_policy) if (
            self.static_policy.enabled and self._cacheable_sighting(seen)
        ) else None
        if info is not None:
            shimmer: Cells = Cells()
            prior = self._static_base
            if (prior is not None and prior.key == seen.key
                    and not seen.obs.apart(prior.obs)
                    and prior.raw.words == seen.raw.words
                    and self._same_controls(prior, seen)):
                raw_diff = changed_cells(prior.obs.frame, shot.frame)
                if self._static_prev is not None and self._static_prev.key == seen.key:
                    raw_diff = raw_diff | changed_cells(self._static_prev.obs.frame, shot.frame)
                ctrl_boxes = [c.box for c in seen.read.controls.values()]
                shimmer = expand_shimmer_cells(
                    raw_diff, ctrl_boxes, shot.frame.shape,
                    self.static_policy.max_shimmer_cells,
                    self.static_policy.max_expanded_shimmer,
                )
                if self._static_shimmer:
                    merged = shimmer | self._static_shimmer
                    if len(merged) <= self.static_policy.max_expanded_shimmer:
                        shimmer = merged
            self._static_prev = prior if (prior is not None and prior.key == seen.key) else None
            self._static_base = seen
            self._static_thumb, self._static_ov = info
            self._static_shimmer = shimmer
            self._static_skips = 0
        else:
            self.invalidate_cache()
        return seen

    def identify(self, frame) -> Sighting:
        rows = tuple(self._recognize(frame))
        self.ocr_calls += 1
        self.check()
        return self.catalog.read(Observation(0, self.clock.monotonic(), frame, rows))

    def _read_decision_rois(self, page: str | None, picture, cells: Cells, ov, *,
                            starting: bool, force: bool = False) -> list[dict]:
        rois = self.motion_policy.decision_rois(page) if starting else ()
        if not rois or self._roi is None or (not force and not cells) or not hasattr(picture, "dtype"):
            return []
        new = []
        h_img, w_img = picture.shape[:2]
        place_fn = layout_of_frame(picture).bounds_ltrb_to_canvas
        for _, area, anchor, v_anchor in rois:
            rl, rt, rr, rb = place_fn(area, anchor, v_anchor=v_anchor)
            cl, ct, cr, cb = max(0, round(rl)), max(0, round(rt)), min(w_img, round(rr)), min(h_img, round(rb))
            if cr - cl < 8 or cb - ct < 8:
                continue
            if not force and not (_box_cells((cl, ct, cr, cb), picture.shape) & cells):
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

    def verify_full(self, seen: Sighting, fresh: Observation, cells: Cells, *,
                    faint_cells: Cells = Cells(), self_moving: Cells = Cells(),
                    starting: bool = True) -> Sighting | None:
        if faint_cells and self._parts is None:
            return None
        full = self.read(fresh)
        picture, height = fresh.frame, fresh.frame.shape[0]
        ov = _valid_overlay(fresh.frame)
        if ov is not None:
            l, t, r, b = ov
            picture = picture.copy()
            picture[t:b, l:r] = 0
        extra = self._read_decision_rois(seen.page, picture, cells, ov, starting=starting, force=True)
        if faint_cells and self._parts is not None and self.in_parts:
            places = _areas(faint_cells, fresh.frame.shape, [r["box"] for r in seen.obs.rows if r.get("box")])
            if places:
                sm_places = tuple(_cell_place(c, fresh.frame.shape)
                                  for c in (faint_cells & self_moving)) if self_moving else ()
                prev = seen.obs.frame
                if (prev_ov := _valid_overlay(prev)) is not None or ov is not None:
                    prev = prev.copy()
                    for mask_rect in (prev_ov, ov):
                        if mask_rect is not None:
                            ml, mt, mr, mb = mask_rect
                            prev[mt:mb, ml:mr] = 0
                mute_diff = self.motion_policy.mute_diff_regions(seen, fresh.frame)
                diff_pic, diff_places = with_difference(prev, picture, places, mute_diff=mute_diff)
                found = self._parts(diff_pic, diff_places, SCALES[0])
                self.check()
                if found is None:
                    return None
                if ov is not None:
                    l, t, r, b = ov
                    found = [row for row in found if not (
                        row.get("box") and l <= row["box"][0] + row["box"][2] // 2 <= r
                        and t <= row["box"][1] + row["box"][3] // 2 <= b
                    )]
                extra = add_rows(extra, read_difference(found, height, self_moving_places=sm_places))
        done_at = self.clock.monotonic()
        if not extra:
            return replace(full, obs=replace(full.obs, ocr_done=done_at))
        merged = tuple(add_rows(list(full.obs.rows), extra))
        if len(merged) == len(full.obs.rows):
            return replace(full, obs=replace(full.obs, ocr_done=done_at))
        return self.catalog.read(replace(full.obs, rows=merged, complete=True, ocr_done=done_at))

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
