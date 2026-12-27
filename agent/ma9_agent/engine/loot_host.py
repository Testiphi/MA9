"""Native ``LootHost`` binding ``CarPicker(LootCarPolicy)`` and solo driving for ``LOOT_CHART``.

Completely independent of ``daily_loot.Loot`` and ``session_hooks._hooked``.
"""
from __future__ import annotations

from datetime import date
from dataclasses import dataclass, field
import time
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Mapping

import numpy as np

from ..car_slots import SlotOrder, interface_slots, read_slots
from ..device_port import ReceiptOverlay
from ..loot_replay import load_loot_rules
from .canvas_gestures import swipe_canvas
from .gallery_navigation import GallerySweep
from ..td_hud_reader import TDHudReader, is_race_hud_alive, resolve_progress_template_path
from ..td_race_adapter import run_td_strategy_race
from ..track_recognizer import TrackRecognizer
from .race_loading import read_loading_track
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
from .gateway import Stopped
from .loot_routes import route_for_car, weekly_routes
from .mp_flow import Drive
from .recovery import game_day

if TYPE_CHECKING:
    from .host import Host

_DRIVE_BREAKS = frozenset({"pause", "connection_error", "server_error", "conflict"})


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
    route_info: dict[str, Any] = field(default_factory=dict, init=False)
    _drained: set[str] = field(default_factory=set, init=False)
    _sweep: GallerySweep = field(default_factory=GallerySweep, init=False)
    _last_car_facts: dict[str, Any] = field(default_factory=dict, init=False)
    last_error_facts: dict[str, Any] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self._recognizer = TrackRecognizer(self.catalog)
        self._overlay = ReceiptOverlay(self.host.context, self.host.clock.sleep)
        self._card_reader = CardReader(self.host.root, grade_filter="D", use_loot_templates=True)
        self._loot_rules = load_loot_rules(self.host.root, self.host.data_root)
        self._routes = weekly_routes(self.catalog, self._loot_rules)

    def _route_failure(self, reason: str) -> None:
        self.route_info["error"] = reason
        self.host.journal("route_unavailable", reason=reason)

    def preflight_routes(self) -> bool:
        if not self._routes:
            self._route_failure("route_missing")
        return not self.route_info.get("error")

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
        return swipe_canvas(self.host, start, end, duration_ms)

    def seek_gallery(self) -> bool:
        """Sweep the Daily Events gallery strip horizontally once while enforcing risk & Purse isolation."""
        seen = self.host.gateway.look(force_ocr=True)
        if seen.page == "daily_gallery" and ("blue_tokens" in seen.facts or "coins" in seen.facts):
            self.host.gateway.purse.read(seen.facts)
        return self._sweep.scroll(self.host, seen, 480)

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
        pair = read_loading_track(self.host, self._recognizer, entered)
        if pair is None:
            return None, "unreadable"
        source = "loading_ocr_weekly" if self._scheduled_weekday_pair() == pair else "loading_ocr"
        self.host.journal("track", key=f"{pair[0]}:{pair[1]}", decision=source)
        return self._routes.get(pair), source

    def _gap(self, frame: np.ndarray) -> str | None:
        seen = self.host.identify(frame)
        if seen.page in ("solo_result", "standings"):
            t = seen.facts.get("race_time")
            return f"receipt:time:{t}" if t else "receipt:solo"
        if seen.page in ("rewards", "offer", "triple_offer"):
            return "receipt:rewards"
        return seen.page if seen.page in _DRIVE_BREAKS else None

    def _observe_until_result(self) -> Drive:
        """After a delivered start we still owe a receipt, even when no route is safe to run."""
        stop = self.host.clock.monotonic() + self.max_race_s
        try:
            while self.host.clock.monotonic() < stop:
                frame = self.host.capture()
                if not is_race_hud_alive(frame, bgr=True).alive:
                    signal = self._overlay.gap(frame, self.host.capture, self._gap)
                    if signal:
                        return Drive.FINISHED if signal.startswith("receipt:") else Drive.LOST
                self.host.clock.sleep(0.55)
        finally:
            self._overlay.restore()
        return Drive.LOST

    def drive(self, entered: Callable[[], None], *, joining: bool) -> Drive:
        doc, source = (None, "joining") if joining else self._bind_loading_strategy(entered)
        if doc is None:
            self._route_failure("joining" if joining else "track_unrecognized")
            return self._observe_until_result()
        route = route_for_car(doc, self._last_car_facts, source, self._loot_rules)
        replay = route.replay
        self.route_info.clear()
        self.route_info.update(route.evidence())
        self.host.journal("route_bound", **self.route_info)
        reader = TDHudReader(
            resolve_progress_template_path(self.host.root),
            detect_icons=True,
            detect_minimap=False,
        )
        try:
            done = run_td_strategy_race(
                self.host.context,
                doc,
                hud_reader=reader,
                manual_replay=replay,
                smart_drive_fallback=False,
                join_in_progress=False,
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
        self.route_info.update(progress=done.accepted_progress, fired=done.fired_actions,
                               takeover=done.fallback_takeover_triggered)
        self.host.journal(
            "race", status=done.status, reason=done.stop_reason, progress=done.accepted_progress,
            fired=done.fired_actions, takeover=done.fallback_takeover_triggered,
        )
        if done.status == "stopped":
            raise Stopped
        if done.status != "finished_race":
            return Drive.LOST
        if not done.accepted_progress or not done.fired_actions:
            self._route_failure("no_progress" if not done.accepted_progress else "no_actions")
        return Drive.FINISHED
