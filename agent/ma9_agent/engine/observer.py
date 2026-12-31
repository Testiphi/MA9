"""Read-only frame capture and two-tier anchor-ROI OCR observation layer (`Observer`).

L1 reads the hinted page or a bounded set of expected pages with a shared
center modal guard. An unconfirmed probe falls back to full OCR on the same
capture. Ordinary page hints allow two consecutive misses before relocation.

Reuse the brightness grid for a bounded pre-tap motion check.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import math
import re
from zlib import crc32
from typing import Any, Callable, Sequence

import cv2
import numpy as np

from .evidence import Control, Observation, PageCatalog, Risk, Sighting, assess_risk
from .maintenance_notice import CODE, MaintenanceWatch
from .fast_roi_probe import (GUARDED_HINTS, probe_has_prompt, probe_plan_for, retry_full_on_miss,
                             visible_probe_pages)
from .page_rois import DEFAULT_ROI_PROVIDER, GENERIC_MENU, PageRoiProvider, Rect, UnmappedRegion, read_roi_list, roi_union_pixels
from .recovery import Fault, FaultError
from .result_candidates import pending_transition, read_only_result, result_regions

DIM_SCREEN_PAUSE_PROMPT = "检测到屏幕亮度过低（可能触发系统省电自动压暗），为防止误触已安全暂停，请关闭省电调光后点击继续"


class DimScreenPause(FaultError):
    def __init__(self):
        super().__init__(Fault.INPUT, DIM_SCREEN_PAUSE_PROMPT)


def _gray_grid(frame):
    """Sample a bounded grid on the original canvas. Never pass the thumbnail to OCR."""
    if not isinstance(frame, np.ndarray) or frame.ndim not in (2, 3) or not frame.size:
        return None
    h, w = frame.shape[:2]
    thumb = cv2.resize(frame, (min(w, 128), min(h, 72)), interpolation=cv2.INTER_NEAREST)
    gray = cv2.cvtColor(thumb, cv2.COLOR_BGR2GRAY) if thumb.ndim == 3 else thumb
    return gray


def _frame_differs(before: Any, after: Any) -> bool:
    """Lightweight thumbnail check used solely by unknown-screen freeze detection in ``chart.py``."""
    if before is None or after is None or not hasattr(before, "shape") or not hasattr(after, "shape"):
        return before is not after and before != after
    if before.shape != after.shape or getattr(before, "ndim", 0) < 2:
        return True
    thumb_size = (32, 18)
    a = cv2.resize(before, thumb_size, interpolation=cv2.INTER_AREA)
    b = cv2.resize(after, thumb_size, interpolation=cv2.INTER_AREA)
    diff = cv2.absdiff(a, b)
    return int(diff.max()) > 12 or float(diff.mean()) > 1.5


def _failure_category(exc: Exception) -> str:
    """Keep bridge exception text local. A failed recheck need not be a capture failure."""
    message = str(exc)
    for marker in ("capture_format", "capture_size", "capture_stride", "capture_buffer",
                   "capture_stale", "capture_blank"):
        if marker in message:
            return marker
    for marker, category in (
        ("等待录屏新帧超时", "frame_timeout"), ("录屏未就绪", "projection_unavailable"),
        ("录屏尺寸已变化", "geometry_changed"), ("另一个录屏请求尚未完成", "capture_busy"),
        ("OCR 未就绪", "ocr_unavailable"), ("capture_callback_not_bound", "capture_unbound"),
    ):
        if marker in message:
            return category
    return "unclassified"


class Outdated(RuntimeError):
    """Raised immediately before tap delivery when pre-send re-verification detects drift."""


class Stopped(RuntimeError):
    """Raised when the host requests cooperative cancellation."""


def poll_frame(gateway, *, starting, recheck, waiting):
    """Only state-machine waits opt the pause-aware Gateway observer into reuse."""
    observer = gateway.observer
    if recheck:
        return gateway.look(force_ocr=True, force_full=True)
    if starting or not isinstance(observer, Observer):
        return gateway.look(force_ocr=starting)
    observer._menu_poll = waiting
    try:
        return gateway.look(force_ocr=False)
    finally:
        observer._menu_poll = None


class Observer:
    """Owns capture and two-tier (L1 batch ROI / L2 full-frame) OCR observation."""

    SLOW = .5
    ROI_MISS_LIMIT = 2
    DIM_FRAMES, DIM_SECONDS = 10, 6.5

    def __init__(self, capture: Callable[[], Any], recognize: Callable[[Any], list], catalog: PageCatalog,
                 clock, stopping: Callable[[], bool], *,
                 roi: Callable[[Any, tuple[int, int, int, int]], list] | None = None,
                 batch_roi: Callable[[Any, Sequence[Rect]], list] | None = None,
                 roi_provider: PageRoiProvider | None = None, **_legacy: Any):
        del _legacy  # Legacy keyword compatibility only.
        self._capture, self._recognize = capture, recognize
        self._roi, self._batch_roi, self._provider = roi, batch_roi, roi_provider
        self.catalog, self.clock, self.stopping = catalog, clock, stopping
        self._root = getattr(getattr(recognize, "__self__", None), "root", None)
        self.seq = self.capture_epoch = 0
        self.reading = math.inf
        self.ocr_calls = self.ocr_skips = self.roi_ocr_calls = self.full_ocr_calls = 0
        self.last_pixel_ratio = 1.0
        self.last_roi_mode = ""
        self.capture_ms = 0
        self._probe_pages: tuple[str, ...] = ()
        self.reset_session()

    def reset_session(self) -> None:
        """Forget the session peak and expire old evidence without recycling sequence IDs."""
        self._garage_sample = None
        self.maintenance = MaintenanceWatch(getattr(self._recognize, "__self__", None))
        self.peak_p98 = 0
        self.p5 = self.p50 = self.p98 = self.span = self._highlight_seq = None
        self._reset_dim(self.seq)

    def _reset_dim(self, discard_through):
        self.dim_hold = self.dim_fused = False
        self.dim_count, self._dim_since = 0, None
        self._expire_frames(discard_through)

    def _expire_frames(self, discard_through):
        self._discard_through = discard_through
        self.capture_epoch += 1
        self.invalidate_cache()

    def expired(self, shot: Observation) -> bool:
        return 0 < shot.seq <= self._discard_through

    def moving(self, seq: int, *, confirming=False) -> bool:
        """Only compare recent independent captures. Ignore glints and small HUD changes."""
        before, old = self._previous_grid
        at, grid = self._grid
        if (seq != self.seq or old is None or grid is None or grid.shape != old.shape
                or not 0 < at - before <= 1.5):
            return confirming  # Lost motion history cannot confirm a previously moving control.
        # A large luminance jump across at least 8% of the grid, not a flashing icon.
        return bool(np.count_nonzero(cv2.absdiff(old, grid) > 40) >= .08 * grid.size)

    def _check_brightness(self, frame, at):
        self._highlight_seq = None
        grid = _gray_grid(frame)
        self._previous_grid, self._grid = self._grid, (at, grid)
        if grid is None:
            self.p5 = self.p50 = self.p98 = self.span = None
            self.dim_count, self._dim_since = 0, None
            return
        self.p5, self.p50, p95, self.p98, p995, p999 = np.percentile(grid, (5, 50, 95, 98, 99.5, 99.9)).tolist()
        self.span = self.p98 - self.p5
        self.peak_p98 = max(self.peak_p98, self.p98)
        textured = p95 - self.p5 >= 3
        cliff = self.peak_p98 >= 130 and self.p98 < .45 * self.peak_p98
        dark = textured and self.p98 < 65
        # Local highlights rule out global dimming even after a steep fall from the session peak.
        if p995 >= 78 or p999 >= 95:
            if self.dim_hold:
                self._reset_dim(self.seq - 1)
            elif dark and p999 >= 160 and not cliff:
                self._highlight_seq = self.seq  # Still require full OCR proof for an isolated glint.
            return
        if dark and (self.p98 >= 16 or cliff):
            if not self.dim_count:
                self._dim_since = at
            self.dim_hold = True
            self.dim_count += 1
            if self.dim_count >= self.DIM_FRAMES and at - self._dim_since >= self.DIM_SECONDS:
                self.dim_fused = True
        else:
            # Transitions break continuity. A previous block still needs positive recovery.
            self.dim_count, self._dim_since = 0, None
        if self.dim_hold:
            self._expire_frames(self.seq)
        if self.dim_fused:
            raise DimScreenPause()

    @property
    def _roi_provider(self):
        # A shared observer follows temporary job catalogs, preserving explicit providers.
        if self._provider is DEFAULT_ROI_PROVIDER:
            return getattr(type(self.catalog), "roi_provider", self._provider)
        return self._provider

    @contextmanager
    def prioritize(self, pages: Sequence[str]):
        """Visit local readers first, retaining every modal, conflict and risk check."""
        catalog = self.catalog
        original = catalog.pages
        first = {p: original[p] for p in pages if p in original}
        self._roi_hint = None  # Ignore the old state hint, preserving any mandatory full scan.
        catalog.pages = {**first, **original}
        try:
            yield
        finally:
            catalog.pages = original

    def set_probe_pages(self, pages: Sequence[str] | None) -> None:
        self._probe_pages = tuple(dict.fromkeys(pages or ()))

    def invalidate_cache(self) -> None:
        """Reset current-page ROI hint after input or foreign interaction."""
        self._previous_grid = self._grid = (0.0, None)
        self._roi_hint: str | None = None
        self._roi_misses = 0
        self._full_only: str | None = None
        self._deferred_probe = False
        self._menu_sample = None
        self._menu_poll = None

    def confirm_next_capture(self, seen: Sighting) -> None:
        """An explicit second opinion must always run independent recognition."""
        self._menu_sample = None

    def _signature(self, frame):
        from ..viewport import action_layout, capture_overlay

        if not isinstance(frame, np.ndarray) or not (layout := action_layout(frame)) or self._grid[1] is None:
            return None
        # Area averages catch changes between nearest-neighbour brightness samples.
        # Hash the active pixels too, including small captions and price icons.
        active = frame[:, layout.active_left:layout.active_right]
        color = cv2.resize(active, (64, 36), interpolation=cv2.INTER_AREA)
        return (layout, capture_overlay(frame), self._probe_pages, id(self.catalog), crc32(self._grid[1]), crc32(color),
                crc32(np.ascontiguousarray(active)))

    def _reuse_menu(self, sample, shot):
        seen, signature = sample
        old = seen.obs
        if (shot.seq != old.seq + 1 or self.seq != shot.seq or not shot.complete or shot.apart(old)
                or not 0 <= self.clock.monotonic() - old.ocr_done <= 1.
                or self._full_only is not None or self._signature(shot.frame) != signature):
            return None
        self.ocr_skips += 1
        self.reading, self.last_pixel_ratio, self.last_roi_mode = 0., 0., "stable_menu"
        # No controls, wallet values or independent votes can come from a waiting hint.
        hint = replace(seen.read, controls={}, facts={}, provisional=True)
        return replace(seen, read=hint, obs=replace(shot, rows=old.rows, complete=False,
                                                   ocr_reused=True, reused_from=old.seq))

    def _is_covered(self, page: str) -> bool:
        return page == GENERIC_MENU

    def _classify(self, obs):
        from .portal_pages import with_navigation_controls
        return with_navigation_controls(self.catalog.read(obs), self._root)

    def _finish_read(self, shot, rows, began) -> Sighting:
        # Settlement votes and shop exits need the first pass timestamp during classification.
        # Gateway freshness starts only after synchronous field OCR has also finished.
        seen = self._classify(replace(shot, rows=rows, complete=True, ocr_done=self.clock.monotonic()))
        finished = self.clock.monotonic()
        if shot.seq:
            self.reading = finished - began
        return replace(seen, obs=replace(seen.obs, ocr_done=finished))

    def _hint_known(self, seen):
        safe = (self._roi_provider is not None and seen.spec and not seen.spec.hazard and not seen.spec.modal and not seen.read.provisional
                and max(seen.raw.level, seen.risk.level) < Risk.OFFER and not probe_has_prompt(seen))
        self.hint_page(seen.page if safe else None)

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
        if self.maintenance.confirmed:
            raise Stopped(CODE)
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
        self._check_brightness(frame, at)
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
        began = self.clock.monotonic()
        try:
            rows = self._run_roi_ocr(shot.frame, rects)
        except UnmappedRegion:
            self.check()
            return None
        self.ocr_calls += 1
        self.roi_ocr_calls += 1
        self.last_roi_mode = "roi"
        h, w = shot.frame.shape[:2]
        self.last_pixel_ratio = roi_union_pixels(rects, shot.frame.shape) / (h * w)
        self.check()
        return self._finish_read(shot, rows, began)

    def _needs_full(self, seen):
        if seen.read.prefer_full_ocr:
            return True
        retry = getattr(self._roi_provider, "retry_incomplete", None)
        return seen.read.incomplete_fields() and not (
            retry and not seen.read.provisional and not seen.facts.get("cost_unconfirmed")
            and seen.raw.level == Risk.CLEAR and retry(seen.page, seen.obs.frame))

    def _try_roi_read(self, shot: Observation) -> Sighting | None:
        prov, hint = self._roi_provider, self._roi_hint
        if (prov is None or hint is None
                or (self._batch_roi is None and self._roi is None)
                or shot.frame is None or not hasattr(shot.frame, "shape")):
            return None
        probing = hint in self._probe_pages
        if self._probe_pages or hint in GUARDED_HINTS:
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
            # Always escalate missing fields on this capture. Only safe, fully covered
            # pages can resume local reads on the next independent capture.
            incomplete = seen.read.incomplete_fields()
            if self._needs_full(seen):
                self._full_only = seen.page
            if (incomplete or seen.risk.level >= Risk.OFFER or seen.raw.level >= Risk.OFFER
                    or (probing and seen.page != hint)
                    or ((self._probe_pages or hint in GUARDED_HINTS) and probe_has_prompt(seen))
                    or (hint in GUARDED_HINTS and seen.read.prefer_full_ocr)
                    or (seen.spec is not None and seen.spec.modal and not seen.read.controls)
                    or (not self._is_covered(hint) and self._is_covered(seen.page))):
                return None  # Immediate L2 safety/fidelity escalation on risk, modal, or covered fallback.
            self._hint_known(seen)
            return seen
        if probing or hint in GUARDED_HINTS or assess_risk(seen.obs.rows, shot.frame).level >= Risk.OFFER:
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
            self._hint_known(seen)
        return seen

    def read(self, shot: Observation, *, force_full: bool = False) -> Sighting:
        from .menu_evidence import passive_menu

        poll, self._menu_poll = self._menu_poll, None
        sample, self._menu_sample = self._menu_sample, None
        poll = (poll and not force_full and self.maintenance.pending is None and not self.dim_hold
                and shot.seq != self._highlight_seq and not self.expired(shot) and shot.frame is not None)
        if poll and sample and (hint := self._reuse_menu(sample, shot)):
            return hint
        seen = self._read_capture(shot, force_full=force_full or self.maintenance.pending is not None)
        seen = self.maintenance.verify(self, shot, seen)
        self._observe_account(seen)
        if (poll and seen.complete and seen.obs.seq == self.seq and seen.obs.ocr_done is not None
                and not seen.obs.ocr_reused and seen.obs.reused_from is None and not self._needs_full(seen)
                and not seen.read.incomplete_fields() and passive_menu(seen)
                and (signature := self._signature(shot.frame)) is not None):
            self._menu_sample = seen, signature
        return seen

    def _read_capture(self, shot: Observation, *, force_full: bool) -> Sighting:
        if shot.seq == self._highlight_seq:
            self._highlight_seq = None
            seen = self._read_full(shot)
            if not seen.read.incomplete_fields() and any(
                    control.same(Control(word.text, word.point))
                    for control in seen.read.controls.values() for word in seen.obs.evidence.words if word.score >= .95):
                return seen
            self._expire_frames(shot.seq)
            return Sighting(replace(shot, complete=False), note="unconfirmed_highlight")
        if self.dim_hold or self.expired(shot):
            self.reading, self.last_roi_mode = 0.0, ""
            self.ocr_skips += 1
            return Sighting(replace(shot, complete=False), note="dim_screen" if self.dim_hold else "expired")
        if shot.frame is None:
            return Sighting(shot, note="unknown")
        if not force_full:
            if (roi_seen := self._try_roi_read(shot)) is not None:
                return roi_seen
            if self._roi_hint is None and (probe_seen := self._try_probe_roi_read(shot)) is not None:
                return probe_seen
        return self._read_full(shot)

    def _observe_account(self, seen):
        from .account_memo import get_account_memo_store
        from .menu_evidence import home_garage_total

        obs = seen.obs
        if not obs.seq or not obs.complete or obs.ocr_reused or obs.reused_from is not None:
            return
        for word in obs.evidence.words:
            if word.score >= .93 and re.fullmatch(
                    r"(?:恭喜[你您]?)?(?:已解锁|解锁车辆|车辆已解锁|升星成功|车辆升星|车辆升级成功)[!！]?", word.text):
                self._garage_sample = None
                get_account_memo_store().notify_vehicle_progressed(reason=word.text)
                return
        count = home_garage_total(seen)
        if count is not None:
            # Home ROI scans normally omit this slot. Wait for another independent
            # positive read without forcing an extra OCR pass or a navigation step.
            previous = self._garage_sample
            self._garage_sample = (obs.seq, count)
            if previous and previous[0] < obs.seq and previous[1] == count:
                get_account_memo_store().observe_garage_total_cars(count)

    def _read_full(self, shot: Observation) -> Sighting:
        began = self.clock.monotonic()
        rows = tuple(self._recognize(shot.frame))
        self.ocr_calls += 1
        self.full_ocr_calls += 1
        self.last_roi_mode, self.last_pixel_ratio = "full", 1.0
        self.check()
        seen = self._finish_read(shot, rows, began)
        if self._full_only == seen.page and seen.page in GUARDED_HINTS and not self._needs_full(seen):
            self._full_only = None
        if shot.seq and self._needs_full(seen):
            self._full_only = seen.page
        # A full scan may see a passive offer outside the probe. Clearing a latched
        # same-page fallback here would alternate partial/full identities forever.
        keep_full = shot.seq and self._full_only == seen.page
        if keep_full:
            self.hint_page(seen.page)
        else:
            self._hint_known(seen)
        return seen

    def look(self, *, force_ocr: bool = False, force_full: bool = False) -> Sighting:
        self._menu_poll = self._menu_poll is not False and not force_ocr and not force_full
        try:
            return self.read(self.glance(), force_full=force_full)
        finally:
            self._menu_poll = None

    def identify_after_hud_gap(
        self, frame: Any, *, fallback: Callable[[Any], Sighting] | None = None,
    ) -> Sighting:
        """Try a read-only result candidate and fall back to unrestricted identification."""
        identify = self.identify if fallback is None else fallback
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
        began = self.clock.monotonic()
        return self._read_full(Observation(0, began, frame, done=began))

    def shows(self, page: str, *, looks: int = 5) -> bool:
        for _ in range(looks):
            if self.look(force_full=True).page == page:
                return True
            self.clock.sleep(.3)
        return False


__all__ = ["Observer", "Outdated", "Stopped", "DimScreenPause", "DIM_SCREEN_PAUSE_PROMPT"]
