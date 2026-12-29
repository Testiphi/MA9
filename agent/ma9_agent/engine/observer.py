"""Read-only frame capture and two-tier anchor-ROI OCR observation layer (`Observer`).

L1 reads the hinted page or a bounded set of expected pages with a shared
center modal guard. An unconfirmed probe falls back to full OCR on the same
capture. Ordinary page hints allow two consecutive misses before relocation.

Only identical captures can share a full OCR reading for up to two seconds.
"""
from __future__ import annotations

from dataclasses import replace
import math
from typing import Any, Callable, Sequence

import numpy as np

from ..viewport import action_layout, capture_overlay, snapshot_canvas
from .evidence import Observation, PageCatalog, Risk, Sighting, assess_risk
from .fast_roi_probe import probe_has_prompt, probe_plan_for, retry_full_on_miss, visible_probe_pages
from .page_rois import PageRoiProvider, Rect, UnmappedRegion, read_roi_list, roi_union_pixels
from .result_candidates import pending_transition, read_only_result, result_regions


class Outdated(RuntimeError):
    """Raised immediately before tap delivery when pre-send re-verification detects drift."""


class Stopped(RuntimeError):
    """Raised when the host requests cooperative cancellation."""


class Observer:
    """Owns capture and two-tier (L1 batch ROI / L2 full-frame) OCR observation."""

    SLOW = .5
    ROI_MISS_LIMIT = 2
    STATIC_REUSE_LIMIT = 2.0

    def __init__(
        self,
        capture: Callable[[], Any],
        recognize: Callable[[Any], list],
        catalog: PageCatalog,
        clock,
        stopping: Callable[[], bool],
        *,
        roi: Callable[[Any, tuple[int, int, int, int]], list] | None = None,
        batch_roi: Callable[[Any, Sequence[Rect]], list] | None = None,
        roi_provider: PageRoiProvider | None = None,
        **_legacy: Any,
    ):
        del _legacy  # Legacy keyword compatibility only.
        self._capture, self._recognize = capture, recognize
        self._roi, self._batch_roi, self._roi_provider = roi, batch_roi, roi_provider
        self.catalog, self.clock, self.stopping = catalog, clock, stopping
        self.seq = 0
        self.reading = math.inf
        self.ocr_calls = 0
        self.ocr_skips = 0
        self.roi_ocr_calls = 0
        self.full_ocr_calls = 0
        self.last_pixel_ratio = 1.0
        self.last_roi_mode = ""
        self.capture_ms = 0
        self._probe_pages: tuple[str, ...] = ()
        self.invalidate_cache()

    def set_probe_pages(self, pages: Sequence[str] | None) -> None:
        self._probe_pages = tuple(dict.fromkeys(pages or ()))

    def invalidate_cache(self) -> None:
        """Drop both the full reading and ROI hint after input or foreign interaction."""
        self._last_full: Observation | None = None
        self._roi_hint: str | None = None
        self._roi_misses = 0
        self._full_only: str | None = None
        self._deferred_probe = False

    def _is_covered(self, page: str) -> bool:
        """True when another catalog page covers ``page`` (e.g. a generic fallback like ``menu``)."""
        return any(page in spec.covers for spec in self.catalog.pages.values())

    def hint_page(self, page: str | None) -> None:
        """Set the known-page hint for the next L1 ROI pass if declared and non-fallback."""
        if page != self._full_only:
            self._full_only = None
        elif page is not None:
            self._roi_hint = None
            return
        if (page and self._roi_provider is not None and self._roi_provider.has_page(page)
                and not self._is_covered(page)):
            self._roi_hint = page
            self._roi_misses = 0
        else:
            self._roi_hint = None
            self._roi_misses = 0

    def check(self) -> None:
        if self.stopping():
            raise Stopped

    def glance(self) -> Observation:
        self.check()
        began = self.clock.monotonic()
        try:
            frame = self._capture()
        except ValueError:  # Rotation may briefly expose a non-landscape capture.
            frame = None
        self.check()
        self.seq += 1
        at = self.clock.monotonic()
        self.capture_ms = max(0, round(1000*(at-began)))
        if frame is None:
            self.invalidate_cache()
            return Observation(self.seq, began, None, (), done=at, complete=False)
        return Observation(self.seq, began if at - began > self.SLOW else at, frame, done=at)

    def _run_roi_ocr(self, frame: Any, rects: Sequence[Rect]) -> tuple[dict, ...]:
        if self._batch_roi is not None:
            return tuple(self._batch_roi(frame, rects) or ())
        assert self._roi is not None
        return tuple(read_roi_list(self._roi, frame, rects))

    def _read_regions(self, shot: Observation, rects: Sequence[Rect]) -> Sighting | None:
        self._last_full = None
        began = self.clock.monotonic()
        try:
            rows = self._run_roi_ocr(shot.frame, rects)
        except UnmappedRegion:
            self.check()
            return None
        finished = self.clock.monotonic()
        self.reading = finished - began
        self.ocr_calls += 1
        self.roi_ocr_calls += 1
        self.last_roi_mode = "roi"
        h, w = shot.frame.shape[:2]
        self.last_pixel_ratio = roi_union_pixels(rects, shot.frame.shape) / (h * w)
        self.check()
        return self.catalog.read(replace(shot, rows=rows, complete=True, ocr_done=finished))

    def _try_roi_read(self, shot: Observation) -> Sighting | None:
        prov, hint = self._roi_provider, self._roi_hint
        if (prov is None or hint is None
                or (self._batch_roi is None and self._roi is None)
                or shot.frame is None or not hasattr(shot.frame, "shape")):
            return None
        probing = hint in self._probe_pages
        if probing:
            if not visible_probe_pages((hint,), shot.frame, prov):
                return None
        elif prov.needs_full_scan(shot.frame):
            return None
        rects = prov.rois_for(hint, shot.frame)
        seen = self._read_regions(shot, rects) if rects else None
        if ((seen is None or seen.page is None or seen.read.prefer_full_ocr or self._is_covered(seen.page))
                and retry_full_on_miss(hint, shot.frame)):
            # Recheck this capture. hint_page clears the latch if full OCR finds a different page.
            self._full_only = hint
            return None
        if seen is None:
            return None
        if seen.page is not None:
            # Keep this reading intact (including all vetoes). Subsequent independent
            # captures stay on full OCR until a page change or an input resets the hint.
            incomplete = seen.read.incomplete_fields()
            if seen.read.prefer_full_ocr or incomplete:
                self._full_only = seen.page
            if (incomplete or seen.risk.level >= Risk.OFFER or seen.raw.level >= Risk.OFFER
                    or (probing and seen.page != hint)
                    or (self._probe_pages and probe_has_prompt(seen))
                    or (seen.spec is not None and seen.spec.modal and not seen.read.controls)
                    or (not self._is_covered(hint) and self._is_covered(seen.page))):
                return None  # Immediate L2 safety/fidelity escalation on risk, modal, or covered fallback.
            self.hint_page(seen.page if seen.raw.level < Risk.NOUN else None)
            return seen
        if probing or assess_risk(seen.obs.rows, shot.frame).level >= Risk.OFFER:
            return None  # Immediate L2 safety escalation on unframed offer/price text.
        self._roi_misses += 1
        if self._roi_misses >= self.ROI_MISS_LIMIT:
            self._roi_misses = 0
            return None  # Two consecutive L1 misses -> auto-downgrade to 1 full-frame L2 scan.
        return seen

    def _try_probe_roi_read(self, shot: Observation) -> Sighting | None:
        if (self._roi_hint is not None or self._full_only is not None or not self._probe_pages
                or self._roi_provider is None or (self._batch_roi is None and self._roi is None)):
            return None
        allowed, rects = probe_plan_for(self._probe_pages, shot.frame, self._roi_provider)
        if not allowed or not rects:
            return None
        seen = self._read_regions(shot, rects)
        if (seen is None or seen.page not in allowed or seen.spec is None or seen.spec.modal or seen.spec.hazard
                or seen.read.incomplete_fields() or seen.risk.level >= Risk.OFFER or seen.raw.level >= Risk.OFFER):
            return None
        if not self._deferred_probe and (pending := pending_transition(seen, self._probe_pages)) is not None:
            self._deferred_probe = True
            return pending
        if probe_has_prompt(seen):
            return None
        if seen.read.prefer_full_ocr:
            self._full_only = seen.page
        else:
            self.hint_page(seen.page if seen.raw.level < Risk.NOUN else None)
        return seen

    def _reuse_static(self, shot: Observation) -> Sighting | None:
        seed = self._last_full
        if (seed is None or shot.seq <= seed.seq or not 0 <= shot.at - seed.at < self.STATIC_REUSE_LIMIT
                or capture_overlay(shot.frame) != capture_overlay(seed.frame)
                or action_layout(shot.frame) != action_layout(seed.frame)
                or not np.array_equal(shot.frame, seed.frame)):
            return None
        self.check()
        self.ocr_skips += 1
        self.reading = 0.0
        return self.catalog.read(replace(shot, rows=seed.rows, ocr_reused=True, reused_from=seed.seq))

    def read(self, shot: Observation, *, force_full: bool = False, force_ocr: bool = False) -> Sighting:
        if shot.frame is None:
            return Sighting(shot, note="unknown")
        if not force_full:
            if (roi_seen := self._try_roi_read(shot)) is not None:
                return roi_seen
            if self._roi_hint is None and (probe_seen := self._try_probe_roi_read(shot)) is not None:
                return probe_seen
            if not force_ocr and (reused := self._reuse_static(shot)) is not None:
                return reused
        self._last_full = None
        began = self.clock.monotonic()
        rows = tuple(self._recognize(shot.frame))
        finished = self.clock.monotonic()
        self.reading = finished - began
        self.ocr_calls += 1
        self.full_ocr_calls += 1
        self.last_roi_mode = "full"
        self.last_pixel_ratio = 1.0
        self.check()
        seen = self.catalog.read(replace(shot, rows=rows, complete=True, ocr_done=finished))
        if seen.read.prefer_full_ocr or seen.read.incomplete_fields():
            self._full_only = seen.page
        elif seen.page and (snapshot := snapshot_canvas(shot.frame)) is not None:
            self._last_full = replace(seen.obs, frame=snapshot)
        # A full scan may see a passive offer outside the probe. Clearing a latched
        # same-page fallback here would alternate partial/full identities forever.
        keep_full = self._full_only == seen.page
        self.hint_page(seen.page if keep_full or seen.raw.level < Risk.NOUN else None)
        return seen

    def look(self, *, force_ocr: bool = False, force_full: bool = False) -> Sighting:
        return self.read(self.glance(), force_full=force_full, force_ocr=force_ocr)

    def identify_after_hud_gap(
        self, frame: Any, *, fallback: Callable[[Any], Sighting] | None = None,
    ) -> Sighting:
        """Try a read-only result candidate and fall back to unrestricted identification."""
        identify = self.identify if fallback is None else fallback
        self._last_full = None
        self.check()
        provider = self._roi_provider
        if provider is not None and self._batch_roi is not None:
            rects = result_regions(frame, provider)
            if rects:
                began = self.clock.monotonic()
                try:
                    rows = self._run_roi_ocr(frame, rects)
                except Stopped:
                    raise
                except Exception:
                    self.check()
                    return identify(frame)
                finished = self.clock.monotonic()
                self.ocr_calls += 1
                self.roi_ocr_calls += 1
                self.check()
                shot = Observation(0, began, frame, rows, done=began, complete=False, ocr_done=finished)
                candidate = read_only_result(self.catalog.read(shot))
                if candidate is not None:
                    self.last_roi_mode = "result_candidate"
                    self.last_pixel_ratio = roi_union_pixels(rects, frame.shape) / (frame.shape[0] * frame.shape[1])
                    self.invalidate_cache()
                    return candidate
        return identify(frame)

    def identify(self, frame: Any) -> Sighting:
        self._last_full = None
        began = self.clock.monotonic()
        rows = tuple(self._recognize(frame))
        finished = self.clock.monotonic()
        self.ocr_calls += 1
        self.full_ocr_calls += 1
        self.last_roi_mode = "full"
        self.last_pixel_ratio = 1.0
        self.check()
        seen = self.catalog.read(Observation(0, began, frame, rows, done=began, ocr_done=finished))
        self.hint_page(seen.page if seen.raw.level < Risk.NOUN else None)
        return seen

    def shows(self, page: str, *, looks: int = 5) -> bool:
        for _ in range(looks):
            if self.look(force_full=True).page == page:
                return True
            self.clock.sleep(.3)
        return False


__all__ = ["Observer", "Outdated", "Stopped"]
