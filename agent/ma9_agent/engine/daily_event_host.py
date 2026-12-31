"""Navigate, choose, drive and reconcile ticketed hunts, condition events and cups."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
from functools import cached_property
from pathlib import Path
import time
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Mapping

import numpy as np

from .. import daily_event_screen as screen
from ..device_port import ReceiptOverlay
from ..race_limits import android_round_limit
from . import event_runtime as events
from .canvas_gestures import swipe_canvas
from .gallery_navigation import CARD_WAIT, GallerySweep, gallery_blocked, gallery_failure, hunt_key
from .gallery_preview import preview_from_trial
from ..td_hud_reader import TDHudReader, resolve_progress_template_path
from ..td_race_adapter import run_td_strategy_race
from ..track_recognizer import TrackRecognizer
from .race_loading import read_loading_track
from .car_picker import (CarPicker, CardReader, DailyEventCarPolicy, EventColumnMemory,
                         GarageScrollDriver, PickerResult, PickerStatus, ScanSummary, canonical_car_key, parse_car_slot_spec)
from .chart import Finish, Run
from .classic_selection import switch_detail_touchdrive_on
from .daily_condition_parser import CarTimedStopLoss, ConditionCarPolicy, adapt_condition_strategy
from .condition_rotation import ConditionRotation
from .cups_rotation import ALL_CUP_GRADES, CupsRotation, cup_picker, cup_preview, selected_grades
from .live_events import load_live_events, skip_closed
from .dashboard_diag import human_stop_advice
from .drive_evidence import drive_evidence, record_event_route
from .daily_event_flow import ConditionEventJob, CupsEventJob, HuntEventJob, browse_details
from .daily_event_pages import HuntEntry, match_gallery_daily_entry
from .hunt_picker import hunt_policy
from .hunt_efficiency import MAXED, NO_MORE
from .hunt_session import HuntSession
from .hunt_objectives import gallery_blueprint_maxed
from .evidence import Car, Risk, Control
from .menu_evidence import button_risk, navigation_blocked
from ..screen_probe import complete_card, fresh_read
from .car_picker.scroll_driver import main_card_point, carousel_distance
from .loot_cycle_bridge import _FUEL_REASONS, daily_task_options, solo_fuel_report
from .loot_host import empty_pool_result
from .gateway import Stopped
from .fuel_fast_forward import handle_fuel_fast_forward
from .mp_flow import Drive
from .resource_pack import ResourceResolver

if TYPE_CHECKING:
    from .host import Host
_DRIVE_BREAKS = frozenset({"pause", "connection_error", "server_error", "conflict"})
_EVENT_GARAGE_PAGES = frozenset({"daily_event_garage", "loot_garage"})

def _card_risk(seen, card, point):
    from . import menu_evidence
    from ..screen_risk import SPEND, PRICE_OR_CONFIRMATION
    if button_risk is not menu_evidence.button_risk:
        return button_risk(seen.obs, point, size=(90, 56), artwork=True)
    if hasattr(menu_evidence, "vehicle_card_tap_risk"):
        return menu_evidence.vehicle_card_tap_risk(seen, card, point, size=(90, 56))
    return (type(card.capacity) is not int or type(card.fuel) is not int or not 0 <= card.fuel <= card.capacity
            or card.capacity <= 0 or not card.title
            or any(t in seen.obs.text for t in ("锁", "升级", "购买", "充值"))
            or SPEND.search(seen.obs.text) or PRICE_OR_CONFIRMATION.search(seen.obs.text))

@dataclass(frozen=True)
class TicketReconciliation:
    mode: str
    ok: bool
    reason: str
    tickets_before: int | None
    tickets_after: int | None
    ticket_cost: int | None
    tickets_spent_net: int | None
    blue_before: int | None
    blue_after: int | None
    blue_delta: int | None
    coins_before: int | None
    coins_after: int | None
    coins_delta: int | None
    cup_win: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in ("mode", "ok", "reason", "tickets_before", "tickets_after",
                                              "ticket_cost", "tickets_spent_net", "blue_delta", "coins_delta", "cup_win")}

def _wallet_pair(raw: Any) -> tuple[int, int] | None:
    if isinstance(raw, (tuple, list)) and len(raw) == 2:
        return tuple(v if type(v) is int and v >= 0 else None for v in raw)
    return None

def reconcile_ticket_round(mode: str, out_facts: Mapping[str, Any]) -> TicketReconciliation:
    """Keep optional meter deltas for statistics. Only the start button establishes the cost."""
    b0, c0 = _wallet_pair(out_facts.get("before")) or (None, None)
    b1, c1 = _wallet_pair(out_facts.get("after")) or (None, None)
    b_delta = (b1 - b0) if (b0 is not None and b1 is not None) else None
    c_delta = (c1 - c0) if (c0 is not None and c1 is not None) else None
    detail = out_facts.get("detail") if isinstance(out_facts.get("detail"), Mapping) else {}
    def meter(key, fallback=None):
        value = out_facts.get(key)
        return value if type(value) is int else fallback if type(fallback) is int else None
    t0, t1 = meter("tickets_before", detail.get("tickets")), meter("tickets_after")
    cost = meter("ticket_cost", detail.get("price"))
    cup_win = out_facts.get("cup_win") if isinstance(out_facts.get("cup_win"), bool) else None
    net = (t0 - t1) if (t0 is not None and t1 is not None) else None
    ok = cost in ((1,) if mode == "daily.cups" else (1, 2))
    reason = "ticket_reconciled" if ok else "unexpected_ticket_cost"
    if ok and (t0 is None or t1 is None):
        reason = "tickets_unobserved"
    elif ok and (net < cost-1 or net > cost):
        reason = "ticket_reading_changed"
    elif ok and None in (b0, c0, b1, c1):
        reason = "wallet_unobserved"

    return TicketReconciliation(mode, ok, reason, t0, t1, cost, net, b0, b1, b_delta, c0, c1, c_delta, cup_win)

def adapt_hunt_strategy(doc: Mapping[str, Any] | None, car_title: str | None, rating: int | None) -> Any:
    """Compatibility adapter for callers requesting only the matching action timings."""
    if (variant := events.hunt_strategy(doc, car_title, rating)) is doc:
        return doc
    actions = {a["id"]: a for a in variant["actions"]}
    return dict(doc, actions=[actions.get(a.get("id"), a) for a in doc["actions"]])

def resolve_daily_event_route(event: str, *, family: str = "daily_events") -> tuple[str, str, str]:
    low = str(event or "").strip().lower()
    if family == "daily_condition" or low == "condition":
        return "daily.condition", "条件赛事", "condition"
    if low in ("hunt", "hunt_rank"):
        return "daily.hunt", ("寻车排名" if low == "hunt_rank" else "寻车赛事"), low
    if low in ("cups", "cups_all"):
        return "daily.cups", ("全部杯赛连刷（D~S杯）" if low == "cups_all" else "杯赛蓝币"), "cups"
    up = low.upper()
    if up in ALL_CUP_GRADES:
        return "daily.cups", f"{up}级杯", up
    raise ValueError(f"unsupported daily event route: family={family!r}, event={event!r}")

@dataclass
class HuntRotation:
    """Retire individual cards, keeping the scheduler's one-race-per-run accounting."""
    completed_hunt_keys: set[str] = field(default_factory=set)
    fuel_dry_hunt_keys: set[str] = field(default_factory=set)
    blocked_hunt_keys: set[str] = field(default_factory=set)
    cooling: dict[str, int] = field(default_factory=dict)
    active_key: str = ""
    returning: bool = False
    preview_anchor: int | None = None

    def accepts(self, key):
        return bool(key and key not in self.completed_hunt_keys and key not in self.fuel_dry_hunt_keys
                    and key not in self.blocked_hunt_keys and (not self.active_key or self.active_key == key))

    def snapshot(self):
        return dict(completed_hunt_keys=sorted(self.completed_hunt_keys),
                    fuel_dry_hunt_keys=sorted(self.fuel_dry_hunt_keys),
                    blocked_hunt_keys=sorted(self.blocked_hunt_keys))

    def advance(self, memo, outcome, journal):
        if outcome.kind != "finished" or outcome.result not in ("round", "goal", "empty", "closed"):
            return False
        port, key = memo.port, self.active_key
        state = port.hunt_session
        reason = state.stopped or outcome.facts.get("reason")
        if not key:
            return False
        if reason in (MAXED, NO_MORE, "hunt_blueprint_maxed", "no_more_rewards"):
            self.completed_hunt_keys.add(key)
        elif reason == "pass_required":
            self.blocked_hunt_keys.add(key)
        elif reason in _FUEL_REASONS and outcome.result == "empty":
            self.fuel_dry_hunt_keys.add(key)
            ready = outcome.facts.get("next_fuel_ready_at")
            if type(ready) in (int, float) and 0 < ready < float("inf"):
                self.cooling[key] = int(ready)
        else:
            return False
        journal("hunt_chain", key=key, reason=reason)
        # Keep the report object already bound to the bridge, never the old board or car plan.
        report = state.report
        for name in ("hunt_stop_reason", "hunt_advice", "hunt_blueprint_maxed"):
            report.pop(name, None)
        report.update(self.snapshot())
        port.hunt_session = HuntSession(False, report=report)
        port.hunt_session.efficiency.finite_only = state.efficiency.finite_only
        port._hunt_refresh_board = None
        port._fuel_skipped.clear()
        port._inspected_tiles.clear()
        port._sweep.reset()
        self.active_key, self.returning = "", True
        return outcome.result != "round"

    def exhausted_search(self):
        facts = self.snapshot()
        if self.fuel_dry_hunt_keys:
            now = int(time.time())
            ready = max(now + 1, min(self.cooling.values(), default=now + 300))
            return Finish("empty", dict(facts, reason="no_fuel", next_fuel_ready_at=ready))
        if self.completed_hunt_keys:
            return Finish("goal", dict(facts, reason="all_open_hunts_finished"))
        return Finish("closed", dict(facts, reason="pass_required" if self.blocked_hunt_keys else "daily_event_unavailable"))


@dataclass
class DailyEventHost:
    host: "Host"
    catalog: Any
    mode_key: str = "daily.cups"
    event_arg: str | None = None
    options: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    preview: bool = False
    max_race_s: float = 195.0
    on_progress: Callable[..., Any] | None = None
    stop_loss: CarTimedStopLoss = field(default_factory=CarTimedStopLoss)
    skipped_cup_cars: set[str] = field(default_factory=set)
    completed_cup_grades: set[str] = field(default_factory=set)
    completed_condition_events: set[str] = field(default_factory=set)
    exhausted_condition_events: set[str] = field(default_factory=set)
    reconciliations: list[TicketReconciliation] = field(default_factory=list, init=False)
    hunt_rotation: HuntRotation | None = field(default=None, init=False)
    _drained: set[str] = field(default_factory=set, init=False)
    _fuel_skipped: set[str] = field(default_factory=set, init=False)
    _free_fuel_counts: dict[str, int] = field(default_factory=dict, init=False)
    _free_fuel_exhausted: set[str] = field(default_factory=set, init=False)
    _column_memory: EventColumnMemory = field(init=False)
    _inspected_tiles: list[np.ndarray] = field(default_factory=list, init=False)
    _sweep: GallerySweep = field(default_factory=GallerySweep, init=False)
    _last_car_facts: dict[str, Any] = field(default_factory=dict, init=False)
    last_error_facts: dict[str, Any] = field(default_factory=dict, init=False)
    route_info: dict[str, Any] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self._column_memory = EventColumnMemory(data_root=self.host.data_root)
        self.condition_rotation = (ConditionRotation(self.completed_condition_events, self.exhausted_condition_events,
                                                     screen.compact(self.condition_keyword or "").upper(),
                                                     rules=load_live_events(self.host.root, self.host.data_root))
                                   if self.mode_key == "daily.condition" else None)
        grades = selected_grades(self.options) if self.mode_key == "daily.cups" else ()
        self.event_arg = "cups" if grades else self.event_arg
        self.cups_rotation = (CupsRotation(self.completed_cup_grades, target_grades=grades or ALL_CUP_GRADES)
                              if self.cup_grade == "cups" else None)
        self.hunt_session = (HuntSession(self.event_arg == "hunt_rank")
                             if self.mode_key in ("daily.hunt", "daily.hunt_native") else None)
        if self.hunt_session:
            self.hunt_session.efficiency.finite_only = self.options.get("hunt_stop_on_finite_done") is True
        if (self.hunt_session and not self.hunt_session.ranked and not self.preview and not self.hunt_car
                and self.options.get("hunt_all_open", True) is True):
            self.hunt_rotation = HuntRotation()
            self._sweep.hunt_search = True
        if self.options.get("refill"):
            raise ValueError("state engine daily events never buy or refill tickets")
        self.ticket_refiller = None if self.preview else self.options.get("ticket_refiller")
        if self.ticket_refiller is not None:
            from .daily_event_refill import matches_daily_scope
            if not matches_daily_scope(self.ticket_refiller, self.event_arg):
                raise ValueError("补票授权与当前每日赛事不符")
        self._recognizer = TrackRecognizer(self.catalog)
        self._overlay = ReceiptOverlay(self.host.context, self.host.clock.sleep)
        self._vehicles = self._load_vehicles()
        self._ev_dir = self._resolve_event_image_dir()
        if self.mode_key == "daily.cups":
            self._sweep.cup_search = True
            self._sweep.cup_directory = self._ev_dir
        self._sweep.direction = 1 if self.mode_key in ("daily.cups", "daily.hunt", "daily.hunt_native") else -1

    def _resolve_event_image_dir(self):
        ev = ResourceResolver(self.host.root, self.host.data_root).image_dir() / "daily_events"
        return ev if ev.is_dir() else None

    def _load_vehicles(self) -> tuple[dict[str, Any], ...]:
        try:
            resolver = ResourceResolver(self.host.root, self.host.data_root)
            self._catalog_root = resolver.resolve_resource("data/generated/vehicle_catalog.json").parents[2]
            if self._catalog_root != resolver.bundle_root:
                screen.catalog.cache_clear()  # A new pack may replace the same path between tasks.
            rows = screen.catalog(self._catalog_root, self.host.data_root)
            return events.VehicleCatalog(rows, self.host.root, self.host.data_root)
        except (OSError, ValueError):
            return ()

    @property
    def cup_grade(self) -> str | None:
        if self.mode_key != "daily.cups":
            return None
        up = str(self.event_arg or self.options.get("grade") or "cups").strip().upper()
        if up not in ALL_CUP_GRADES and up != "CUPS":
            raise ValueError(f"invalid cup grade: {up!r}")
        return "cups" if up == "CUPS" else up

    @property
    def hunt_car(self) -> str | None:
        if self.hunt_session:
            for field_name in ("target_car", "hunt_car", "car", "car_name"):
                raw = self.options.get(field_name)
                if isinstance(raw, str) and raw.strip():
                    return raw.strip()
        return None

    @cached_property
    def condition_keyword(self) -> str | None:
        raw = self.options.get("event_keyword") or self.options.get("condition_keyword") or self.options.get("keyword")
        if self.mode_key != "daily.condition" or not isinstance(raw, str) or not raw.strip():
            return None
        key = screen.compact(raw).upper()
        try:
            path = ResourceResolver(self.host.root, self.host.data_root).resolve_resource("data/sources/planner_names.json")
            aliases = json.loads(path.read_bytes())
            names = [screen.compact(n).upper() for n, words in aliases.items() if key in map(str.upper, words)]
            if len(names) == 1:
                return names[0].removeprefix("BUGATTI")
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        return "CHIRONPURSPORT" if key == "PS龙" else raw.strip()

    def _swipe_canvas(self, start: tuple[int, int], end: tuple[int, int], duration_ms: int) -> bool:
        return swipe_canvas(self.host, start, end, duration_ms)

    def _match_gallery_entry(self, obs: Any) -> Control | None:
        if self.mode_key == "daily.cups":
            excluded = self.cups_rotation.excluded if self.cups_rotation else frozenset(self.completed_cup_grades)
            return match_gallery_daily_entry(obs, cup_grade=self.cup_grade or "cups",
                                             exclude_grades=excluded, vehicles=self._vehicles)
        if self.mode_key in ("daily.hunt", "daily.hunt_native"):
            target = self.hunt_session.title or self.hunt_car
            ctrl = match_gallery_daily_entry(obs, car_name=target, hunt_any=target is None,
                                            vehicles=self._vehicles, ranking=self.hunt_session.ranked,
                                            read_line=self.host.read_line, read_part=self.host.read_part)
            if self.hunt_rotation:
                self.hunt_rotation.preview_anchor = None
                if not isinstance(ctrl, HuntEntry):
                    return None
                if not self.hunt_rotation.accepts(hunt_key(ctrl.title, obs, gallery=True)):
                    self.hunt_rotation.preview_anchor = ctrl.point[0]
                    return None
            return ctrl
        return match_gallery_daily_entry(obs, keyword=self.condition_keyword, vehicles=self._vehicles)

    def _tap_confirmed_gallery_entry(self, ctrl: Control) -> bool:
        if ctrl.label != "进入" or self.hunt_session and not isinstance(ctrl, HuntEntry):
            return False
        self.host.clock.sleep(0.25)
        fresh = self.host.gateway.look(force_ocr=True)
        if fresh.page != "daily_gallery" or gallery_blocked(fresh) or not fresh.complete or fresh.obs.ocr_reused:
            return False
        again = self._match_gallery_entry(fresh.obs)
        if again is None or not ctrl.same(again) or button_risk(fresh.obs, again.point, label=again.label):
            return False
        rotation = getattr(self, "hunt_rotation", None)
        if rotation:
            rotation.active_key = hunt_key(again.title, fresh.obs, gallery=True)
        if self.hunt_session and gallery_blueprint_maxed(fresh.obs):
            self.hunt_session.title = ctrl.title
            self.hunt_session.stop("hunt_car_maxed")
            return True
        ok = bool(self.host.tap(*again.point))
        self.host.gateway.foreign_input()
        if ok:
            if self.hunt_session:
                self.hunt_session.title = ctrl.title
            self.host.clock.sleep(CARD_WAIT)
        return ok

    def _preview_unvisited_tile(self, seen: Any) -> bool:
        if self._ev_dir is None or seen.obs.frame is None:
            return False
        allow, rows = self._sweep.edges > 0, list(seen.obs.rows)
        if self.cups_rotation is not None:
            choice = self.cups_rotation.preview_tile(seen.obs.frame, self._ev_dir, self._inspected_tiles,
                                                     allow_slots=allow, rows=rows)
        elif self.mode_key == "daily.cups":
            choice = cup_preview(seen.obs.frame, self._ev_dir, self.cup_grade, self._inspected_tiles, allow, rows)
        else:
            kind = "condition" if self.mode_key == "daily.condition" else "hunt"
            rotation = getattr(self, "hunt_rotation", None)
            # Two neighbouring hunts may share the same unselected artwork. Preview by
            # slot within this view, then require the new heading and a fresh Enter.
            inspected = () if rotation else self._inspected_tiles
            tiles = screen.gallery_choices(seen.obs.frame, self._ev_dir, kind, inspected, allow_slots=allow, rows=rows)
            choices = (tile for tile in tiles if self._sweep.can_preview(tile[0]))
            if rotation and rotation.preview_anchor is not None:
                choice = min(choices, key=lambda t: (not t[1], abs(t[0] - rotation.preview_anchor)), default=None)
            else:
                choice = next(choices, None)
        return choice is not None and self._sweep.preview(self, seen, choice)

    def seek_gallery(self) -> bool:
        self.last_error_facts = {}
        seen = self.host.gateway.look(force_full=True)
        if seen.page == "ended_daily_reward_hub" or seen.facts.get("gallery_claim"):
            return True
        if phase := gallery_failure(seen, self._sweep):
            self.last_error_facts = dict(phase=phase)
            return False
        self._sweep.observe(self.host, seen, self)
        if self.hunt_rotation:
            self.hunt_rotation.returning = False
        if self.condition_rotation:
            return self.condition_rotation.seek(self, seen)
        self.host.gateway.purse.read(seen.facts)
        if (ctrl := self._match_gallery_entry(seen.obs)) and ctrl.label == "进入":
            risky = button_risk(seen.obs, ctrl.point, label=ctrl.label)
            if not risky and self._tap_confirmed_gallery_entry(ctrl):
                return True
            self.last_error_facts = dict(phase="gallery_risk" if risky else "gallery_input_unconfirmed")
            return False
        if self._preview_unvisited_tile(seen) or self.last_error_facts:
            return not self.last_error_facts
        if not self.options.get("cup_grades") and not self._sweep.preview_slots and preview_from_trial(self, seen):
            self._sweep.preview_slots.append((None, "trial"))
            return True
        moved = self._sweep.scroll(self.host, seen, 520)
        if self._sweep.blocked:
            self.last_error_facts = dict(phase=self._sweep.blocked)
        return moved

    def _build_picker_policy_and_reader(self, *args: Any, **kwargs: Any) -> tuple[DailyEventCarPolicy, CardReader]:
        drained = frozenset(self._drained)
        slots = parse_car_slot_spec(self.options.get("car_order") or self.options.get("car_slot_spec"))
        if self.mode_key == "daily.cups":
            grade = str(args[0]) if args else (self.cup_grade or "D")
            pending_cars = tuple(args[1]) if len(args) > 1 else tuple(kwargs.get("pending_cars") or ())
            return cup_picker(self, grade, pending_cars, slots, drained)
        if self.mode_key == "daily.condition":
            plan = args[0] if args else kwargs.get("plan")
            priority = tuple(getattr(plan, "priority_cars", ()) or ())
            blocked = frozenset(map(canonical_car_key, getattr(plan, "excluded_cars", ())))
            policy = ConditionCarPolicy(priority, slots, drained, excluded=blocked,
                                        allow_any_fallback=bool(getattr(plan, "general_pending", False)))
            return policy, CardReader(self._catalog_root, event_grid=True)
        if self.hunt_session and self.hunt_session.plan:
            hp = hunt_policy(self.hunt_session.plan, drained)
            return (replace(hp, slot_order=slots) if slots else hp), CardReader(self._catalog_root)
        pref_raw = self.options.get("cars")
        pref = tuple(str(c) for c in pref_raw) if isinstance(pref_raw, (list, tuple)) else ()
        return DailyEventCarPolicy(pref, slots, drained), CardReader(self._catalog_root)

    def _event_memory_key(self, run: Run) -> str:
        memo = getattr(run, "memo", None)
        ident = getattr(memo, "event_identity", None) or getattr(memo, "event_title", None)
        if self.mode_key == "daily.cups":
            grade = getattr(memo, "grade", None) or self.cup_grade
            goals = "packs" if getattr(memo, "farming_packs", False) else tuple(g.car for g in getattr(memo, "before_goals", ()))
            ident = (grade, ident, getattr(memo, "rotation_track", None), goals)
        elif self.mode_key in ("daily.hunt", "daily.hunt_native"):
            ident = ident or getattr(memo, "car_title", None) or self.hunt_session.title or self.hunt_car
            return f"{self.mode_key}:{self.event_arg}:{ident}" if ident else ""
        return f"{self.mode_key}:{ident}" if ident else ""

    def choose(self, run: Run, *args: Any, **kwargs: Any) -> PickerResult:
        self.last_error_facts, key = {}, self._event_memory_key(run)
        self._drained.difference_update(self._column_memory.tracked_keys(key, getattr(self.host, "ledger", None)))
        policy, reader = self._build_picker_policy_and_reader(*args, **kwargs)
        policy = events.apply_policy(policy, events.daily(self), self.host)
        rejected = getattr(getattr(run, "memo", None), "rejected", ())
        scroller = GarageScrollDriver(self.host.gateway, self.host.clock, self._swipe_canvas, garage_pages=_EVENT_GARAGE_PAGES)
        picker = CarPicker(
            self.host.gateway, self.host.clock, reader, scroller, policy, tap_fn=self.host.tap,
            fuel_popup=lambda car, seen: handle_fuel_fast_forward(
                self.host, run, car, seen, allow_free_refill=self.options.get("allow_free_fuel_fast_forward") is True,
                refill_counts=self._free_fuel_counts, exhausted_cars=self._free_fuel_exhausted),
            fuel_skipped=self._fuel_skipped | set(map(canonical_car_key, rejected)) if rejected else self._fuel_skipped,
            reread_roi=lambda roi: self.host.read_part(self.host.shown, roi),
            read_line=lambda roi: self.host.read_line(self.host.shown, roi),
            switch_td_on=lambda: switch_detail_touchdrive_on(self.host), max_swipes=24,
            column_memory=self._column_memory, event_key=key,
        )
        tracker = getattr(self.host.gateway, "tracker", None)
        seen = getattr(tracker, "last", None)
        clean = (seen and seen.page in _EVENT_GARAGE_PAGES and fresh_read(seen)
                 and seen.risk.level == seen.raw.level == Risk.CLEAR and not navigation_blocked(seen))
        if not clean:
            self.host.observer.invalidate_cache()
        mode = self.options.get("car_browse_mode", "swipe")
        picked = self._arrow_pick(picker) if mode is True or mode == "detail_arrow" else picker.pick(run, arrival=seen if clean else None)
        if self.mode_key == "daily.cups":
            self.skipped_cup_cars.update(getattr(picker, "blocked_skipped", ()))
        seen = getattr(tracker, "last", None)
        if (picked.status is PickerStatus.READY and picked.detail_sighting is None and seen and seen.page == "detail"
                and fresh_read(seen) and not navigation_blocked(seen) and seen.risk.level == seen.raw.level == Risk.CLEAR
                and seen.facts.get("playable") and "票券发车" in seen.read.controls and Car.of(seen.facts) == picked.car):
            picked = replace(picked, detail_sighting=seen)
        picked = empty_pool_result(picked, policy, self._column_memory, key)
        self._last_car_facts = dict(picked.facts)
        if picked.status.value != "ready":
            self.last_error_facts = {"phase": picked.reason, **dict(picked.facts)}
        return picked

    def _arrow_pick(self, picker):
        self._arrow_catalog = picker.reader.catalog
        policy = picker.policy
        if policy.slot_order or getattr(getattr(policy, "plan", None), "stop", False):
            return PickerResult(PickerStatus.UNSURE, "arrow_target_unconfirmed")
        # Local slots are not absolute garage positions. Only a verified name may carry to detail.
        previous = None
        for _ in range(2):
            seen = picker.scroller.wait_settled_garage()
            if navigation_blocked(seen) or seen.risk.level >= Risk.OFFER or not fresh_read(seen) or seen.facts.get("price"):
                return PickerResult(PickerStatus.UNSURE, "garage_unconfirmed")
            cards = [c for c in picker._visible(seen) if complete_card(seen.obs.frame, c)]
            if not cards:
                return PickerResult(PickerStatus.UNSURE, "garage_cards_unreadable")
            general = not policy.priority_cars
            _, target, _ = policy.decide(cards, ScanSummary(0, True, general, general, 0))
            card = target or cards[0]
            point = main_card_point(seen.obs.frame, card, grid=sum(c.box == card.box for c in cards) > 1)
            if not point or _card_risk(seen, card, point):
                return PickerResult(PickerStatus.UNSURE, "garage_card_blocked")
            if previous and (previous[:2] != (card, point) or seen.obs.seq <= previous[2].seq
                             or carousel_distance(previous[2].frame, seen.obs.frame) >= 3):
                return PickerResult(PickerStatus.UNSURE, "garage_card_changed")
            previous = card, point, seen.obs
        ok = self.host.tap(*point)
        picker.gateway.foreign_input()
        return browse_details(picker, card) if ok else PickerResult(PickerStatus.UNSURE, "card_tap_failed")

    def _bind_loading_strategy(self, entered: Callable[[], None], *, grade: str | None = None) -> tuple[Any, str]:
        pair = read_loading_track(self.host, self._recognizer, entered, grade=grade, ev_dir=self._ev_dir)
        if pair is None or self.catalog is None:
            return None, "unreadable"
        doc = self.catalog.get(*pair, allowed_statuses=("verified_live", "scouted"), allow_leaf_fallback=False)
        self.host.journal("track", key=f"{pair[0]}:{pair[1]}", decision="loading_ocr")
        return doc, "loading_ocr"

    def _gap(self, frame: np.ndarray) -> str | None:
        seen = self.host.observer.identify_after_hud_gap(frame, fallback=self.host.identify) if hasattr(getattr(self.host, "observer", None), "identify_after_hud_gap") else self.host.identify(frame)
        if seen.page in ("solo_result", "standings"):
            t = seen.facts.get("race_time")
            return f"receipt:time:{t}" if t else "receipt:solo"
        if seen.page in ("rewards", "offer", "triple_offer", "receipt"):
            return "receipt:rewards"
        return seen.page if seen.page in _DRIVE_BREAKS else None

    def drive(self, entered: Callable[[], None], *, joining: bool, **kwargs: Any) -> Drive:
        car_title = kwargs.get("car_title") or self._last_car_facts.get("vehicle_title")
        rating = self._last_car_facts.get("score")
        doc, _source = (None, "joining") if joining else self._bind_loading_strategy(entered, grade=kwargs.get("grade"))
        payload = events.route_payload(self.host, events.daily(self), doc, car_title, rating)
        if variant := events.strategy(doc, payload):
            doc, _source = variant, "event_playbook"
        record_event_route(self.host.journal, doc, _source)
        reader = TDHudReader(resolve_progress_template_path(self.host.root), detect_icons=True, detect_minimap=doc is None)
        flight = getattr(self.host.context, "race_in_flight", None)
        try:
            if callable(flight):
                flight(True)
            done = run_td_strategy_race(
                self.host.context, doc, hud_reader=reader, smart_drive_fallback=True,
                join_in_progress=joining, tick_interval_s=0.05, max_duration_s=self.max_race_s,
                start_timeout_s=85.0, on_enter=entered, verify_settlement=True, enable_aerial_guard=True, car_score=rating,
                capture_fn=self.host.capture, sleep=self.host.clock.sleep,
                monotonic=getattr(self.host.clock, "monotonic", time.monotonic),
                on_hud_gap=lambda frame: self._overlay.gap(frame, self.host.capture, self._gap),
            )
        finally:
            if callable(flight):
                flight(False)
            self._overlay.restore()
        self.route_info = drive_evidence(done)
        self.host.journal("race", status=done.status, reason=done.stop_reason, **self.route_info)
        if done.status == "stopped":
            raise Stopped
        return Drive.FINISHED if done.status == "finished_race" else Drive.LOST

    def on_settled(self, out_facts: Mapping[str, Any]) -> TicketReconciliation:
        rec = reconcile_ticket_round(self.mode_key, out_facts)
        self.reconciliations.append(rec)
        if rec.reason != "ticket_reconciled":
            self.ticket_refiller = None  # Never turn a missing meter into an extra purchase.
        self.host.journal("ticket_reconcile", **rec.to_dict())
        detail = out_facts.get("detail") or {}
        sel = out_facts.get("selection") or self._last_car_facts
        title = str(sel.get("vehicle_title") or sel.get("vehicle_id") or "").strip()
        car_key = canonical_car_key(title)
        if car_key:
            fuel_before = detail.get("fuel")
            self._column_memory.consume({car_key}, fuel_before, detail.get("tank"))
            if fuel_before == 1:
                self._drained.add(car_key)
            elif type(fuel_before) is int and fuel_before > 1:
                self._drained.discard(car_key)
        if self.mode_key == "daily.cups" and rec.cup_win is False and title:
            self.skipped_cup_cars.add(title)
        self._fuel_skipped.clear()
        if self.hunt_session:
            self.hunt_session.settled(self, out_facts, rec)
        if callable(self.on_progress):
            self.on_progress(rec, out_facts)
        return rec

def build_bridged_daily_event_job(host, strategies, *, mode_key, daily_options, daily_event_arg,
                                  preview) -> tuple[DailyEventHost, Any, dict[str, Any]]:
    port = DailyEventHost(host, strategies, mode_key=mode_key, event_arg=daily_event_arg,
                          options=dict(daily_options or {}), preview=preview)
    common = dict(name=mode_key, preview=preview, on_settled=port.on_settled, journal=host.journal)
    args = host.gateway, host.clock, port
    if port.cup_grade:
        job = CupsEventJob(*args, target_grade=port.cup_grade, skipped_cars=port.skipped_cup_cars, **common)
    elif port.hunt_session:
        job = HuntEventJob(*args, target_car=port.hunt_car, **common)
    elif port.condition_rotation:
        job = ConditionEventJob(*args, target_keyword=port.condition_keyword, stop_loss=port.stop_loss, **common)
    else:
        raise ValueError(f"unsupported native daily event mode: {mode_key!r}")
    meta = {"mode": mode_key, "reconciliations": port.reconciliations}
    for name, rotation in (("condition_rotation", port.condition_rotation), ("cups_rotation", port.cups_rotation),
                           ("hunt", port.hunt_session)):
        if rotation:
            meta[name] = rotation.report
    return port, job, meta

def run_android_daily_event_task(session, task_id, opts, started, conflict, execute_fn, result_cls) -> Any:
    if opts.get("refill"):
        raise ValueError("state engine daily events never buy or refill tickets")
    limit = android_round_limit(opts)
    grades = selected_grades(opts) if task_id == "daily_events" else ()
    ev = str(opts.get("event", "condition" if task_id == "daily_condition" else "cups_all" if grades else "D"))
    live = opts.get("mode", "preview") == "race"
    mode_key, label, ev_arg = resolve_daily_event_route(ev, family=task_id)
    if grades and mode_key == "daily.cups":
        label, ev_arg = "/".join(grades) + "级杯", "cups"
    limit = 1 if ev_arg == "hunt_rank" else limit
    d_opts = daily_task_options(opts, task_id, ev, getattr(session.storage, "data_root", None))
    refiller = d_opts.get("ticket_refiller")
    if skipped := skip_closed(session, task_id, opts, started, result_cls, refiller):
        skipped.report.update(completed_runs=0, fuel_exhausted=False)
        return skipped
    summary = execute_fn(
        session.context, session.storage.bundle_root, mode_key=mode_key, module_label=label,
        preview=not live, max_rounds=limit, wait_when_parked=False,
        hours=6.0 if limit is None else max(0.5, limit * 0.35), strict_rounds=True, retry_refused=False,
        conflict=conflict, daily_options=d_opts, daily_event_arg=ev_arg, emit_log=session._emit_log,
    )
    elapsed = time.monotonic() - started
    recs = [r.to_dict() for r in (summary.loot_meta.get("reconciliations") or ()) if hasattr(r, "to_dict")]
    for rec, facts in zip(recs, summary.settled_facts):
        rec.update(coins=facts.get("coins"), coins_known=facts.get("coins_known") is True,
                   solo_finish=facts.get("solo_finish") is True)
    played = max(summary.booked_rounds, getattr(summary, "played_rounds", 0))
    unknown = sum(r.get("coins_known") is False for r in recs) + max(0, played-len(recs))
    payload = dict(engine="state_machine", status_code=summary.status_code, terminal=summary.terminal,
                   event=ev, mode="race" if live else "preview", session=summary.session, facts=summary.facts,
                   race_in_flight=summary.race_in_flight, rounds_settled=played, coins_earned=summary.booked_coins,
                   unknown_coin_rounds=unknown, coins_known=unknown == 0, starts_sent=summary.starts_sent)
    if recs:
        payload["ticket_reconciliations"] = recs
    meta_key = {"hunt": "hunt", "hunt_rank": "hunt", "condition": "condition_rotation", "cups": "cups_rotation"}.get(ev_arg)
    if meta_key:
        payload.update(summary.loot_meta.get(meta_key) or {})
    if refiller is not None:
        payload["ticket_refill"] = refiller.report()
    payload.update(solo_fuel_report(summary, payload, limit, session.context, live))
    if summary.report.status == "stopped":
        return result_cls(True, task_id, "stopped", f"{label} · 已按指令安全停止", "stopped", elapsed, payload)
    term = summary.terminal
    clean = summary.report.status == "finished" and not summary.race_in_flight
    if clean and live and summary.starts_sent <= played:
        reason = summary.facts.get("reason")
        if term == "goal" and reason in ("task_slice_reached", "all_open_hunts_finished"):
            payload["reason"] = reason
            note = "已到轮转时间" if reason == "task_slice_reached" else "开放寻车均已完成"
            return result_cls(True, task_id, "completed", f"{label} · 已完成 {played} 局，{note}", reason, elapsed, payload)
        if payload["fuel_exhausted"] and reason == "no_fuel" and ev_arg == "hunt":
            payload["reason"] = reason
            return result_cls(True, task_id, "completed" if played else "skipped",
                              f"{label} · 已完成 {played} 局，剩余寻车等待回油", reason, elapsed, payload)
    if clean and summary.starts_sent == played == 0 and term in ("empty", "closed", "goal"):
        reason = ({"pass_required": "需要赛季通行证", "different_hunt_type": "当前为另一类寻车赛事",
                   "already_ranked": "已有排名成绩", "hunt_unknown": "寻车条件未能核实，未消耗门票",
                   "hunt_stop_loss": "寻车已止损", "no_open_cups": "当前暂无开放的级别杯赛",
                   "all_open_cups_finished": "当前开放杯赛均已完成或可用车油尽"}.get(summary.facts.get("reason"))
                  or ("已达目标" if term == "goal" else "赛事未开放" if term == "closed"
                  else "活动票不足" if summary.facts.get("reason") == "insufficient_tickets"
                  else "没有可用车辆或燃油"))
        reason = str(payload.get("hunt_advice") or reason).rstrip("。，")
        return result_cls(True, task_id, "skipped", f"{label} · {reason}，跳过", None, elapsed, payload)
    if clean and not live and term == "preview" and summary.starts_sent == 0:
        return result_cls(True, task_id, "completed", f"{label} · 预演完成，未发车", None, elapsed, payload)
    if clean and live and played:
        note = f"已完成 {played} 局"
        if unknown:
            note += f"，{unknown} 局金币数未确认"
        if ev_arg == "hunt_rank":
            note = "已跑 1 局，" + ("已登记成绩" if payload.get("ranking_recorded") else "排名待核实，不再重跑")
        elif payload.get("hunt_advice"):
            note += f"。{payload['hunt_advice']}"
        return result_cls(True, task_id, "completed", f"{label} · {note}", None, elapsed, payload)
    reason = summary.report.reason or summary.status_code
    if summary.race_in_flight or summary.starts_sent > summary.booked_rounds:
        payload["suspected_start"] = True
    advice = human_stop_advice(summary.status_code, reason)[1]
    if payload.get("ticket_refill", {}).get("pending"):
        advice = "上次补票结果待核对，请先检查活动票和蓝币"
    elif not payload.get("suspected_start") and "gallery_risk" in reason:
        advice = "赛事列表出现疑似价格或确认提示，已停止滑动"
    elif not payload.get("suspected_start") and "gallery_input_unconfirmed" in reason:
        advice = "赛事列表滑动未送达，请检查触控权限"
    elif "refill_detail_unconfirmed" in reason:
        advice = "选车后未能确认车辆、票价或票数，未补票"
    elif "refill_" in reason:
        advice = "补票状态未确认，已停止发车，请检查活动票和蓝币"
    return result_cls(False, task_id, "safety_stopped", f"{label} · {advice}", reason, elapsed, payload)

__all__ = [
    "DailyEventHost", "TicketReconciliation", "adapt_condition_strategy", "adapt_hunt_strategy",
    "build_bridged_daily_event_job", "reconcile_ticket_round", "resolve_daily_event_route", "run_android_daily_event_task",
]
