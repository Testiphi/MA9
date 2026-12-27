"""Native ``LootHost`` binding ``CarPicker(LootCarPolicy)`` and solo driving for ``LOOT_CHART``.

Completely independent of ``daily_loot.Loot`` and ``session_hooks._hooked``.
"""
from __future__ import annotations

from datetime import date
from dataclasses import dataclass, field
import time
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Mapping

import cv2
import numpy as np

from ..car_slots import SlotOrder, interface_slots, read_slots
from ..device_port import ReceiptOverlay
from ..loot_replay import daily_replay, load_loot_rules
from ..mp_control import touch_swipe
from ..td_hud_reader import TDHudReader, is_race_hud_alive, resolve_progress_template_path
from ..td_race_adapter import run_td_strategy_race
from ..track_recognizer import TrackRecognizer, canonical_city_of
from ..viewport import layout_of_frame
from .car_picker import (
    DEFAULT_LOOT_PRIORITY,
    CarPicker,
    CardReader,
    GarageScrollDriver,
    LootCarPolicy,
    PickerResult,
    canonical_car_key,
)
from .chart import Run
from .classic_selection import switch_detail_touchdrive_on
from .evidence import Risk
from .gallery_timer import can_scroll_gallery
from .gateway import Stopped
from .mp_flow import Drive
from .recovery import game_day

if TYPE_CHECKING:
    from .host import Host

_DRIVE_BREAKS = frozenset({"pause", "connection_error", "server_error", "conflict"})


def _gallery_strip(frame: np.ndarray) -> np.ndarray | None:
    if frame is None or not hasattr(frame, "shape") or frame.ndim != 3:
        return None
    layout = layout_of_frame(frame)
    x0, y0, x1, y1 = layout.bounds_ltrb_to_canvas((100, 532, 1180, 619), "stretch", v_anchor="bottom")
    patch = frame[max(0, y0):min(frame.shape[0], y1), max(0, x0):min(frame.shape[1], x1)]
    return patch.copy() if patch.size else None


def _resolve_loot_policy_config(
    host: "Host",
    options: Mapping[str, Any],
) -> tuple[tuple[str, ...], tuple[int, ...]]:
    explicit_order = options.get("car_order")
    if explicit_order:
        return (), tuple(int(x) for x in explicit_order)
    explicit_cars = options.get("cars")
    if explicit_cars:
        return tuple(canonical_car_key(str(c)) for c in explicit_cars), ()
    try:
        slots = interface_slots(host.context, scope="loot")
        if slots is None:
            slots = read_slots(host.data_root, "loot")
    except ValueError:
        slots = {}
    if isinstance(slots, SlotOrder) and slots:
        return (), tuple(int(x) for x in slots)
    return DEFAULT_LOOT_PRIORITY, ()


@dataclass
class LootHost:
    """Pure engine host adapter for ``daily.loot`` (``LOOT_CHART``)."""

    host: "Host"
    catalog: Any
    options: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    max_race_s: float = 195.0
    _drained: set[str] = field(default_factory=set, init=False)
    _sweep_dir: int = field(default=-1, init=False)
    _sweep_edges: int = field(default=0, init=False)
    _last_car_facts: dict[str, Any] = field(default_factory=dict, init=False)
    last_error_facts: dict[str, Any] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self._recognizer = TrackRecognizer(self.catalog)
        self._overlay = ReceiptOverlay(self.host.context, self.host.clock.sleep)
        self._card_reader = CardReader(self.host.root, grade_filter="D", use_loot_templates=True)
        self._loot_rules = load_loot_rules(self.host.root, self.host.data_root)

    def _scheduled_weekday_pair(self) -> tuple[str, str] | None:
        week = self._loot_rules.get("week")
        if not isinstance(week, list) or len(week) != 7:
            return None
        try:
            idx = date.fromisoformat(game_day(self.host.clock.wall())).weekday()
            entry = week[idx]
            return (str(entry[0]), str(entry[1]))
        except (ValueError, IndexError, TypeError):
            return None

    def _swipe_canvas(self, start: tuple[int, int], end: tuple[int, int], duration_ms: int) -> bool:
        ctrl = getattr(getattr(self.host.context, "tasker", None), "controller", None)
        if ctrl is not None and getattr(ctrl, "supports_multitouch", True) is False and hasattr(ctrl, "post_swipe"):
            from ..viewport import canvas_point_to_controller

            p1 = canvas_point_to_controller(ctrl, int(start[0]), int(start[1]))
            p2 = canvas_point_to_controller(ctrl, int(end[0]), int(end[1]))
            job = ctrl.post_swipe(p1[0], p1[1], p2[0], p2[1], int(duration_ms), contact=0)
            return bool(getattr(job.wait() if hasattr(job, "wait") else job, "succeeded", False))
        return bool(touch_swipe(self.host.context, start, end, duration_ms))

    def seek_gallery(self) -> bool:
        """Sweep the Daily Events gallery strip horizontally once while enforcing risk & Purse isolation."""
        seen = self.host.gateway.look(force_ocr=True)
        if not can_scroll_gallery(seen, self.host.read_line):
            self.host.journal("loot_seek_blocked", page=seen.page, risk=seen.risk.level.name)
            return False
        if "blue_tokens" in seen.facts or "coins" in seen.facts:
            self.host.gateway.purse.read(seen.facts)
        before_strip = _gallery_strip(seen.obs.frame)
        layout = layout_of_frame(seen.obs.frame)
        left = layout.point_to_canvas((280, 585), "center", v_anchor="bottom")
        right = layout.point_to_canvas((1000, 585), "center", v_anchor="bottom")
        p1, p2 = (right, left) if self._sweep_dir > 0 else (left, right)
        ok = self._swipe_canvas(p1, p2, 480)
        self.host.journal("loot_seek", start=p1, end=p2, sent=ok, timer_check=seen.risk.level > Risk.GLYPH)
        self.host.gateway.foreign_input()
        if not ok:
            return False
        self.host.clock.sleep(1.05)
        after = self.host.gateway.look()
        self.host.observer.invalidate_cache()
        after_strip = _gallery_strip(after.obs.frame) if after.obs.frame is not None else None
        if before_strip is not None and after_strip is not None and before_strip.shape == after_strip.shape:
            if float(cv2.absdiff(before_strip, after_strip).mean()) < 2.2:
                self._sweep_dir *= -1
                self._sweep_edges += 1
                if self._sweep_edges >= 2:
                    self._sweep_edges = 0
                    return False
        return True

    def choose(self, run: Run) -> PickerResult:
        """Select a fuelled Daily Car Loot vehicle via ``CarPicker`` without pressing Start."""
        self.last_error_facts = {}
        priority_ids, slot_order = _resolve_loot_policy_config(self.host, self.options)
        policy = LootCarPolicy(
            priority_ids=priority_ids,
            slot_order=slot_order,
            drained_ids=frozenset(self._drained),
        )
        scroller = GarageScrollDriver(
            self.host.gateway,
            self.host.clock,
            self._swipe_canvas,
            garage_pages=frozenset({"loot_garage"}),
        )
        picker = CarPicker(
            self.host.gateway,
            self.host.clock,
            self._card_reader,
            scroller,
            policy,
            tap_fn=self.host.tap,
            reread_roi=lambda roi: self.host.read_part(self.host.shown, roi),
            read_line=lambda roi: self.host.read_line(self.host.shown, roi),
            switch_td_on=lambda: switch_detail_touchdrive_on(self.host),
        )
        self.host.observer.invalidate_cache()
        picked = picker.pick(run)
        self._last_car_facts = dict(picked.facts)
        if picked.status.value != "ready":
            self.last_error_facts = {"phase": picked.reason, **dict(picked.facts)}
        return picked

    def on_settled(self, out_facts: Mapping[str, Any]) -> None:
        detail = out_facts.get("detail") or {}
        sel = out_facts.get("selection") or self._last_car_facts
        car_key = canonical_car_key(str(sel.get("vehicle_title") or sel.get("vehicle_id") or ""))
        if not car_key:
            return
        fuel_before = detail.get("fuel")
        if fuel_before == 1:
            self._drained.add(car_key)
        elif type(fuel_before) is int and fuel_before > 1:
            self._drained.discard(car_key)

    def _bind_loading_strategy(self, entered: Callable[[], None]) -> tuple[Any, str]:
        requested = str(self.options.get("track") or "自动识别").strip()
        if requested and requested != "自动识别" and self.catalog is not None:
            for city, tracks in getattr(self.catalog, "tracks", {}).items():
                if requested in tracks:
                    return tracks[requested], "configured"

        deadline = self.host.clock.monotonic() + 20.0
        last_pair: tuple[str, str] | None = None
        while self.host.clock.monotonic() < deadline:
            frame = self.host.capture()
            hud = is_race_hud_alive(frame, bgr=True)
            if getattr(hud, "entry_signal", hud.alive):
                entered()
                break
            rows = self.host.read(frame)
            lines = [str(r["text"]).replace("櫻", "樱") for r in rows if r.get("confidence", 0.0) >= 0.80]
            hits: set[tuple[str, str]] = set()
            cities = {c for ln in lines if (c := canonical_city_of(ln))}
            for seq in (*([ln] for ln in lines), lines):
                hit = self._recognizer.recognize_from_lines(seq)
                if hit.in_strategy_catalog and str(hit.method).startswith("exact_"):
                    hits.add((hit.city, hit.track))
            pair = next(iter(hits)) if len(hits) == 1 else None
            if pair and cities and cities != {pair[0]}:
                pair = None
            if pair and pair == last_pair and self.catalog is not None:
                entered()
                doc = self.catalog.get(*pair, allowed_statuses=None, allow_leaf_fallback=False)
                scheduled = self._scheduled_weekday_pair()
                source = "loading_ocr_weekly" if scheduled == pair else "loading_ocr"
                self.host.journal("track", key=f"{pair[0]}:{pair[1]}", decision=source)
                return doc, source
            last_pair = pair
            self.host.clock.sleep(0.14 if last_pair else 0.24)
        return None, "unreadable"

    def _gap(self, frame: np.ndarray) -> str | None:
        seen = self.host.identify(frame)
        if seen.page in ("solo_result", "standings"):
            t = seen.facts.get("race_time")
            return f"receipt:time:{t}" if t else "receipt:solo"
        if seen.page in ("rewards", "offer", "triple_offer"):
            return "receipt:rewards"
        return seen.page if seen.page in _DRIVE_BREAKS else None

    def drive(self, entered: Callable[[], None], *, joining: bool) -> Drive:
        doc, map_source = (None, "joining") if joining else self._bind_loading_strategy(entered)
        car_meta = {
            "vehicle_title": str(self._last_car_facts.get("vehicle_title") or "").upper().replace("-", " "),
            "grade": "D",
            "rating": self._last_car_facts.get("score"),
        }
        replay = daily_replay(doc, car_meta, map_source, rules=self._loot_rules) if doc is not None else None
        reader = TDHudReader(
            resolve_progress_template_path(self.host.root),
            detect_icons=True,
            detect_minimap=(doc is None),
        )
        try:
            done = run_td_strategy_race(
                self.host.context,
                doc,
                hud_reader=reader,
                manual_replay=replay,
                smart_drive_fallback=(doc is None),
                join_in_progress=joining,
                tick_interval_s=(0.02 if replay else 0.05),
                max_duration_s=self.max_race_s,
                start_timeout_s=85.0,
                on_enter=entered,
                verify_settlement=True,
                capture_fn=self.host.capture,
                sleep=self.host.clock.sleep,
                monotonic=getattr(self.host.clock, "monotonic", time.monotonic),
                on_hud_gap=lambda frame: self._overlay.gap(frame, self.host.capture, self._gap),
            )
        finally:
            self._overlay.restore()
        self.host.journal(
            "race", status=done.status, reason=done.stop_reason, progress=done.accepted_progress,
            fired=getattr(done, "fired_actions", 0), takeover=getattr(done, "fallback_takeover_triggered", False),
        )
        if done.status == "stopped":
            raise Stopped
        return Drive.FINISHED if done.status == "finished_race" else Drive.LOST
