"""Native ``LootHost`` binding ``CarPicker(LootCarPolicy)`` and solo driving for ``LOOT_CHART``.

Completely independent of ``daily_loot.Loot`` and ``session_hooks._hooked``.
"""
from __future__ import annotations

from datetime import date
from dataclasses import dataclass, field, replace
from functools import cached_property
import time
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Mapping

import numpy as np

from ..car_slots import SlotOrder, interface_slots, read_slots
from ..device_port import ReceiptOverlay
from ..loot_replay import load_loot_rules
from .canvas_gestures import swipe_canvas
from .gallery_navigation import GallerySweep
from .fuel_fast_forward import handle_fuel_fast_forward
from .loot_ticket_policy import picker_popup
from ..td_hud_reader import TDHudReader, resolve_progress_template_path
from ..td_race_adapter import compute_strategy_fingerprint, run_td_strategy_race
from ..track_recognizer import TrackRecognizer
from .race_loading import read_loading_track
from .car_picker import (
    DEFAULT_LOOT_PRIORITY,
    CarCandidate,
    EventColumnMemory,
    GarageScrollDriver,
    LootCarPolicy,
    PickerResult,
    PickerStatus,
    candidate_keys,
    canonical_car_key,
    parse_car_slot_spec,
)
from .custom_tape_runner import event_replay, run_solo_td
from .solo_memo_and_priority import observe_pick, ordered_policy
from .loot_fastpick import _LootCards, _CreditSinkPicker, _LootPolicy, LootPicker, dry_keys
from .chart import Run
from .classic_selection import switch_detail_touchdrive_on
from .drive_evidence import drive_evidence
from .gateway import Stopped
from .loot_routes import route_for_car, weekly_routes
from . import event_runtime as events
from .mp_flow import Drive
from .recovery import game_day


def _scroll_credits(run, *, reverse=False):
    start, end = run._pt((957, 344), "center", "center"), run._pt((414, 344), "center", "center")
    run.swipe(*(end, start) if reverse else (start, end))


def rewind_credit_roster(run, balance, read_balances):
    """Return for a fresh second read, never tap a remembered screen position."""
    from ..car_slots import daily_head
    from ..garage_reset import verify_list_risk

    for _ in range(24):
        run.safe()
        verify_list_risk(run)
        if not run.car_list() or read_balances(run.frame, run.rows) != balance:
            raise RuntimeError("金币赛回看时列表或余额变化")
        if daily_head(run.frame):
            return
        _scroll_credits(run, reverse=True)
    raise RuntimeError("金币赛未确认车库起点")


def advance_credit_roster(run, balance, read_balances):
    """Move from a verified column, retaining a measurable overlap."""
    from ..car_slots import displacement, stationary
    from ..garage_reset import verify_list_risk
    from ..viewport import snapshot_canvas

    verify_list_risk(run)
    before = snapshot_canvas(run.frame)
    _scroll_credits(run)
    run.safe()
    verify_list_risk(run)
    if not run.car_list() or read_balances(run.frame, run.rows) != balance:
        raise RuntimeError("金币赛翻页后列表或余额变化")
    delta = displacement(before, run.frame)
    if delta == 0 and stationary(before, run.frame):
        return 0
    if not delta or delta < 35:
        raise RuntimeError("金币赛翻页位移不明，不降档")
    return delta


def empty_pool_result(picked, policy, memory, event_key):
    """Estimate one unit only for cars that would qualify with fuel restored."""
    from .car_picker.column_memory import _MINUTES

    if picked.status is not PickerStatus.EMPTY or not picked.summary or picked.reason not in ("", "no_car_with_fuel"):
        return picked
    now = int(time.time())
    rows = memory.events.get(event_key, ())
    eligible = replace(policy, drained_ids=frozenset())
    times = []
    priority = getattr(policy, "solo", None)
    pool = picked.summary.candidates_seen
    if priority and priority.wait and (selected := tuple(c for c in pool if priority.dry(c, policy))):
        pool = selected
        picked = replace(picked, facts=dict(picked.facts, waiting_selected=True))
    for car in pool:
        if (car.reason not in ("no_fuel", "empty", "fuel_temporarily_skipped", "")
                or car.fuel != 0 and car.reason != "fuel_temporarily_skipped"
                or policy.slot_order and car.slot not in policy.slot_order
                or not eligible.is_eligible(replace(car, playable=True, fuel=1))):
            continue
        keys = candidate_keys(car)
        row = next((r for r in rows if not r["fuel_remaining"] and keys.intersection(r["car_keys"])), {})
        grade = row.get("grade") or car.tier
        delay = 60 * _MINUTES.get(grade, 5)
        ready = int(row.get("updated_at", now)) + delay
        times.append(ready if now < ready <= now + delay else now + delay)
    if not times:
        return replace(picked, reason="no_eligible_car")
    return replace(picked, facts=dict(picked.facts, next_fuel_ready_at=min(times)))


if TYPE_CHECKING:
    from .host import Host

_DRIVE_BREAKS = frozenset({"pause", "connection_error", "server_error", "conflict"})


def _loot_visible(seen) -> bool:
    """Stop moving on a candidate. Only the chart may confirm and press it."""
    return seen.page == "daily_gallery" and bool(
        {"战利品卡片", "战利品入口", "关闭引导"}.intersection(seen.read.controls))


def _resolve_loot_policy_config(
    host: "Host",
    options: Mapping[str, Any],
) -> tuple[tuple[str, ...], tuple[int, ...]]:
    explicit_order = options.get("car_order") or options.get("car_slot_spec")
    if explicit_order:
        parsed_order = parse_car_slot_spec(explicit_order)
        if parsed_order:
            return (), parsed_order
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
    event_context_verified: bool = field(default=False, init=False)
    route_info: dict[str, Any] = field(default_factory=dict, init=False)
    _drained: set[str] = field(default_factory=set, init=False)
    _dry_until: dict[str, float] = field(default_factory=dict, init=False)
    _settled: bool = field(default=False, init=False)
    _absent_priority: set[str] = field(default_factory=set, init=False)
    _fuel_skipped: set[str] = field(default_factory=set, init=False)
    _free_fuel_counts: dict[str, int] = field(default_factory=dict, init=False)
    _free_fuel_exhausted: set[str] = field(default_factory=set, init=False)
    _sweep: GallerySweep = field(default_factory=GallerySweep, init=False)
    _last_car_facts: dict[str, Any] = field(default_factory=dict, init=False)
    last_error_facts: dict[str, Any] = field(default_factory=dict, init=False)

    @cached_property
    def _column_memory(self) -> EventColumnMemory:
        return EventColumnMemory(data_root=getattr(self.host, "data_root", None))

    def __post_init__(self) -> None:
        self._recognizer = TrackRecognizer(self.catalog)
        self._overlay = ReceiptOverlay(self.host.context, self.host.clock.sleep)
        self._card_reader = _LootCards(self.host.root, use_loot_templates=True)
        self._loot_rules = load_loot_rules(self.host.root, self.host.data_root)
        self._routes = weekly_routes(self.catalog, self._loot_rules)

    def _route_failure(self, reason: str) -> None:
        self.route_info["error"] = reason
        self.host.journal("route_unavailable", reason=reason)

    def preflight_routes(self) -> bool:
        return self.route_info.get("error") != "input_unconfirmed"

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

    @property
    def searching_art(self) -> bool:
        return self._sweep.edges == 0

    def seek_gallery(self) -> bool:
        """Sweep the Daily Events gallery strip horizontally once while enforcing risk & Purse isolation."""
        previous, self.last_error_facts = self.last_error_facts, {}
        seen = self.host.gateway.look(force_ocr=True, force_full=True)
        if seen.page == "daily_gallery" and ("blue_tokens" in seen.facts or "coins" in seen.facts):
            self.host.gateway.purse.read(seen.facts)
        if seen.page == "daily_gallery":
            from .menu_evidence import navigation_blocked
            if navigation_blocked(seen):
                self.last_error_facts = dict(phase="gallery_risk")
                return False
        moved = self._sweep.scroll(self.host, seen, 480, stop_at=_loot_visible)
        if self._sweep.blocked:
            self.last_error_facts = dict(phase=self._sweep.blocked)
            if self._sweep.blocked == "gallery_uncertain":
                self.last_error_facts["consecutive"] = previous.get("consecutive", 0) + 1
        return moved

    def choose(self, run: Run) -> PickerResult:
        """Select a fuelled Daily Car Loot vehicle via ``CarPicker`` without pressing Start."""
        now = self.host.clock.monotonic()
        self._dry_until = {k: until for k, until in self._dry_until.items() if until > now}
        self._drained = set(self._dry_until)
        self.last_error_facts = {}
        priority_ids, slot_order = _resolve_loot_policy_config(self.host, self.options)
        policy = _LootPolicy(
            credit_sink_mode=self.options.get("credit_sink_mode") is True,
            repeat=self._settled,
            allow_cross_grade=self.options.get("allow_cross_grade", True) is True,
            priority_ids=priority_ids,
            slot_order=slot_order,
            drained_ids=frozenset(self._drained),
            absent_ids=frozenset(self._absent_priority),
            explicit_priority=bool(self.options.get("cars") and priority_ids),
        )
        if not self.options.get("cars"):
            policy = events.apply_policy(policy, events.loot(self.host), self.host, loot_mode=True)
        policy = ordered_policy(policy, "loot", self)
        policy = replace(policy, priority_swipes=policy.swipe_budget)
        custom = getattr(policy, "solo", None)
        self._card_reader.unowned_only = None
        self._card_reader.owned_cards = {}
        scroller = GarageScrollDriver(
            self.host.gateway,
            self.host.clock,
            self._swipe_canvas,
            garage_pages=frozenset({"loot_garage"}),
        )
        surveyed: list[CarCandidate] = []
        picker = LootPicker(
            self.host.gateway,
            self.host.clock,
            self._card_reader,
            scroller,
            policy,
            max_swipes=policy.swipe_budget,
            tap_fn=self.host.tap,
            fuel_popup=picker_popup(self.host.gateway, lambda car, seen: handle_fuel_fast_forward(
                self.host, run, car, seen,
                allow_free_refill=self.options.get("allow_free_fuel_fast_forward") is True,
                refill_counts=self._free_fuel_counts,
                exhausted_cars=self._free_fuel_exhausted,
            )),
            fuel_skipped=self._fuel_skipped,
            reread_roi=lambda roi: self.host.read_part(self.host.shown, roi),
            read_line=lambda roi: self.host.read_line(self.host.shown, roi),
            switch_td_on=lambda: switch_detail_touchdrive_on(self.host),
            on_page=surveyed.extend,
            column_memory=None if custom else self._column_memory,
            event_key="daily.loot",
        )
        if run.memo.garage_arrival is None or run.memo.garage_arrival.page != "loot_garage":
            self.host.observer.invalidate_cache()
        picked = picker.pick(run, arrival=run.memo.garage_arrival)
        observe_pick(self, "loot", "daily.loot", picked, self._card_reader)
        picked = empty_pool_result(picked, policy, self._column_memory, "daily.loot")
        if picked.candidate and picked.status is PickerStatus.READY:
            card = picked.candidate
            picked = replace(picked, facts=dict(picked.facts, tier=card.tier, card_score=card.score))
        self._last_car_facts = dict(picked.facts)
        if picked.status is PickerStatus.READY:
            if not custom and not slot_order and not picker.at_bound:
                self._remember_priority(policy, picked, surveyed)
        else:
            self.last_error_facts = {"phase": picked.reason, **dict(picked.facts)}
        # Only the live loot catalog binds the zero badge and local readers to the captured pixels.
        from .loot_pages import LootDetailCatalog
        detail = picked.detail_sighting
        if (picked.status is PickerStatus.READY and detail is not None and detail is self.host.gateway.tracker.last
                and detail.facts.get("zero_ticket_verified") is True
                and isinstance(self.host.observer.catalog, LootDetailCatalog)):
            self.host.observer.confirm_next_capture(detail)
        return picked

    def _remember_priority(self, policy: LootCarPolicy, picked: PickerResult, surveyed: list[CarCandidate]) -> None:
        """Learn only from successful selections, scoped to this host's garage."""
        scan = picked.summary
        if scan is None:
            return
        priority = {canonical_car_key(key) for key in policy.priority_ids}
        fuelled = {canonical_car_key(key) for key in scan.fuelled_seen_ids}
        if picked.candidate:
            fuelled.update(candidate_keys(picked.candidate))
        for car in scan.candidates_seen:
            keys = priority.intersection(candidate_keys(car))
            if policy.is_eligible(car):
                fuelled.update(keys)
            elif not car.uncertain and car.reason == "locked_or_upgrade":
                self._absent_priority.update(keys)
            elif not car.uncertain and car.fuel == 0:
                self._drained.update(keys)
        self._drained.difference_update(fuelled)
        self._absent_priority.difference_update(fuelled)
        # Bookmark probes don't call on_page. Unknown cards below the rank bound
        # could still be priority cars, even if the eventual pick was confirmed.
        unclear = scan.uncertain_count and any(c.uncertain and not policy.beyond_priority_rank(c) for c in surveyed)
        if surveyed and not unclear and policy.priority_complete(scan, surveyed):
            self._absent_priority.update(priority - fuelled - self._drained - self._fuel_skipped)

    def confirm_loot_return(self, after, base):
        """Read at most two fresh hub frames, through the normal wallet fuse."""
        from .evidence import Risk

        gate = self.host.gateway
        purse, current = gate.purse, gate.ledger.current
        if (not current or current.job != "daily.loot" or not current.certain
                or current.facts.get("session") != purse.session or purse.blue_dropped):
            return None
        now = gate.tracker.last
        if not now:
            return None
        hub = now.page == "loot_hub" or (now.page == "menu" and "每日车辆战利品" in now.obs.text)
        if hub and (not after or None in after or not purse.samples):
            lower_blue = False
            for force_full in (now.page != "loot_hub", True):
                previous, now = now, gate.look(force_ocr=True, force_full=force_full)
                if (gate.ledger.current is not current or current.facts.get("session") != purse.session
                        or purse.blue_dropped or now.page not in ("loot_hub", "menu")
                        or now.risk.level >= Risk.DIALOG or not now.spec or now.spec.modal or now.spec.hazard):
                    return None
                before, blue = current.facts.get("before"), now.facts.get("blue_tokens")
                if before and type(before[0]) is int and type(blue) is int and blue < before[0]:
                    lower_blue = True
                    continue  # Let the normal second sample confirm a drop and trip the fuse.
                if lower_blue:
                    return None
                if (now.obs.seq <= previous.obs.seq or not now.complete or now.obs.ocr_reused
                        or now.obs.reused_from is not None or now.read.provisional or not purse.samples
                        or now.page == "menu" and "每日车辆战利品" not in now.obs.text):
                    continue
                pair = purse.monitor(now.facts)
                if None in pair:
                    continue
                if after and any(old is not None and new != old for old, new in zip(after, pair)):
                    return None
                current.loot_return = pair
                break
            if lower_blue:
                return None
        if type(base) is int and 0 < base <= 20_000 and not purse.blue_dropped:
            current.loot_base = base
        return current.loot_return

    def on_settled(self, out_facts: Mapping[str, Any]) -> None:
        # The skipped ad applies only to this selection. A new round can see naturally restored fuel.
        self._fuel_skipped.clear()
        detail = out_facts.get("detail") or {}
        before, after = out_facts.get("before"), out_facts.get("rechecked_after") or out_facts.get("after")
        def delta(i):
            return after[i]-before[i] if before and after and None not in (before[i], after[i]) else None
        award = out_facts.get("passive_awards") or (0, 0)
        self.host.journal("loot_booked", settlement="booked", race_coins=out_facts.get("coins"),
                          zero_ticket=detail.get("zero_ticket_verified") is True,
                          blue_delta=delta(0), passive_blue=award[0],
                          passive_coins=award[1], coin_delta=delta(1))
        sel = out_facts.get("selection") or self._last_car_facts
        self._settled = True
        models = {canonical_car_key(sel.get(k)) for k in ("vehicle_title", "vehicle_id")} - {""}
        from .car_picker.column_memory import _MINUTES
        fuel_before = detail.get("fuel")
        grade = sel.get("tier") or "D"
        keys = dry_keys(models, sel.get("card_score") or detail.get("score"))
        if models:
            self._column_memory.consume(models, fuel_before, detail.get("tank"))
        if type(fuel_before) is int and fuel_before == 1:
            until = self.host.clock.monotonic() + 60 * _MINUTES.get(grade, 5)
            self._dry_until.update(dict.fromkeys(keys, until))
            self._drained.update(keys)
        elif type(fuel_before) is int and fuel_before > 1:
            for key in keys:
                self._dry_until.pop(key, None)
            self._drained.difference_update(keys)

    def _bind_loading_strategy(self, entered: Callable[[], None]) -> tuple[Any, str]:
        review = {}
        pair = read_loading_track(self.host, self._recognizer, entered, loot=True, report=review)
        self.host.journal("stage_result", stage="page", page="loading", **review)
        scheduled = self._scheduled_weekday_pair()
        if pair:
            source = "loading_ocr_weekly" if scheduled == pair else "loading_ocr"
        else:
            pair, source = scheduled, "scheduled_weekday"
        doc = self._routes.get(pair)
        self.host.journal("track", decision=source if doc else "smart_drive",
                          confirmed=review.get("confirmed", False))
        return doc, source if doc else "smart_drive"

    def _gap(self, frame: np.ndarray) -> str | None:
        identify = getattr(getattr(self.host, "observer", None), "identify_after_hud_gap", None)
        seen = identify(frame, fallback=self.host.identify) if identify else self.host.identify(frame)
        if seen.page in ("solo_result", "standings"):
            t = seen.facts.get("race_time")
            return f"receipt:time:{t}" if t else "receipt:solo"
        if seen.page in ("rewards", "offer", "triple_offer", "receipt"):
            return "receipt:rewards"
        return seen.page if seen.page in _DRIVE_BREAKS else None

    def _record_drive(self, done, actions) -> str | None:
        """Keep controller progress separate from acknowledged gestures on the active input channel."""
        evidence = drive_evidence(done)
        failures, counts = evidence["input_failures"], evidence["touch_counts"]
        expected = self.route_info.get("strategy_sha256_12")
        self.route_info.update(evidence)
        self.host.journal("race", status=done.status, reason=done.stop_reason, **evidence)
        if failures:
            return "input_unconfirmed"
        if self.route_info.get("kind") == "smart_drive":
            return None if any(counts.values()) else "no_actions"
        if not done.accepted_progress or not done.fired_actions:
            return "no_progress" if not done.accepted_progress else "no_actions"
        if done.fallback_takeover_triggered or not expected or evidence["strategy_sha256_12"] != expected:
            return "route_mismatch"
        if not any(counts.values()):
            return "input_unconfirmed"
        for direction in ("swipe_left", "swipe_right"):
            needed = sum(1 for action in actions if action.get("op", action.get("action")) == direction)
            if counts.get("route_" + direction, 0) < needed:
                return "route_incomplete"
        return None

    def drive(self, entered: Callable[[], None], *, joining: bool) -> Drive:
        doc, source = (None, "smart_drive") if joining else self._bind_loading_strategy(entered)
        route = route_for_car(doc, self._last_car_facts, source, self._loot_rules, host=self.host) if doc else None
        custom = event_replay(self, "daily.loot", joining)
        replay = custom or (route.replay if route else None)
        self.route_info.clear()
        self.route_info.update(route.evidence() if route else dict(kind="smart_drive", actions=0))
        self.route_info["decision"] = source
        if custom:
            self.route_info.update(kind="custom_tape", decision="custom_tape", actions=len(custom.gestures))
        plan = replay.plan if replay is not None else route.doc if route else doc
        self.route_info["strategy_sha256_12"] = compute_strategy_fingerprint(plan)
        self.host.journal("route_bound", **self.route_info)
        reader = TDHudReader(
            resolve_progress_template_path(self.host.root),
            detect_icons=True,
            detect_minimap=doc is None,
        )
        flight = getattr(self.host.context, "race_in_flight", None)
        try:
            if callable(flight):
                flight(True)
            done = run_solo_td(run_td_strategy_race, replay,
                self.host.context,
                doc,
                hud_reader=reader,
                manual_replay=replay,
                smart_drive_fallback=True,
                join_in_progress=joining,
                tick_interval_s=(0.02 if replay else 0.05),
                max_duration_s=self.max_race_s,
                start_timeout_s=85.0,
                on_enter=entered,
                verify_settlement=True, enable_aerial_guard=True,
                car_score=self._last_car_facts.get("score"),
                capture_fn=self.host.capture,
                sleep=self.host.clock.sleep,
                monotonic=getattr(self.host.clock, "monotonic", time.monotonic),
                on_hud_gap=lambda frame: self._overlay.gap(frame, self.host.capture, self._gap),
            )
        finally:
            if callable(flight):
                flight(False)
            self._overlay.restore()
        error = self._record_drive(done, plan["actions"] if plan else ())
        if done.status == "stopped":
            raise Stopped
        if error == "input_unconfirmed":
            self._route_failure(error)
        elif error:
            self.route_info["quality"] = error
            self.host.journal("route_quality", reason=error)
        if done.status != "finished_race":
            return Drive.LOST
        return Drive.FINISHED
