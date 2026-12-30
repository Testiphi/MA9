"""Daily Condition, Hunt and Cup rounds. Only a verified ticket button can start a race."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping, Protocol

from .car_picker import PickerResult, PickerStatus, CarCandidate, ScanSummary
from ..screen_probe import DetailProbe, detail_vehicle
from .menu_evidence import button_risk, navigation_blocked
from .chart import Budget, Chart, Engine, Fail, Finish, Go, Interrupt, Outcome, Press, Run, State, Wait
from .condition_rotation import direct_condition_car, inspect_condition_board
from .daily_condition_parser import (CarTimedStopLoss, ConditionCard, ConditionPlan,
                                     parse_race_time_ms as _parse_race_time_ms, plan_condition_round,
                                     record_condition_adaptation)
from .daily_event_refill import RefillRequest, check_detail, perform_refill, post_refill_guard, prepare_if_allowed
from .evidence import Car, Risk, Sighting
from .gallery_navigation import GalleryRecovery, GallerySweep, gallery_approach, gallery_search, hub_home
from .gateway import Effect, Gateway
from .ledger import ARMED, PRESSED, REJECTED
from .loot_cycle_bridge import condition_pool_result
from .loot_flow import solo_transitions
from .hunt_rank_detail import HuntRankDetail
from .hunt_session import hunt_hub as at_hunt_hub, scan_hunt
from .mp_flow import (BUSY, INTERRUPTS, MENUS, RESULTS, SETTLE_EFFECTS, Drive, accepted, dismiss_purchase,
                      dismiss_server_error, entered, go, loaded, press, reselect, result, returned)
from .nav import make_navigate_state
from .recovery import Fault
from .race_loading import TicketPrompt
from .solo_finish import record_ticket_return

F = frozenset
_EVENT_HUBS = ("condition_event_hub", "daily_hunt_hub", "daily_cups_hub")
_TARGETS = {"赛事入口"}

class ConditionEventPort(Protocol):
    def seek_gallery(self) -> bool: ...
    def choose(self, run: Run, plan: ConditionPlan) -> PickerResult: ...
    def drive(self, entered: Callable[[], None], *, joining: bool, plan: ConditionPlan) -> Drive: ...

class HuntEventPort(Protocol):
    def seek_gallery(self) -> bool: ...
    def choose(self, run: Run, car_title: str | None) -> PickerResult: ...
    def drive(self, entered: Callable[[], None], *, joining: bool, car_title: str | None) -> Drive: ...

class CupsEventPort(Protocol):
    def seek_gallery(self) -> bool: ...
    def choose(self, run: Run, grade: str, pending_cars: tuple[str, ...]) -> PickerResult: ...
    def drive(self, entered: Callable[[], None], *, joining: bool, grade: str, rotation_track: str | None) -> Drive: ...

@dataclass
class _DailyRoundBase:
    """Shared working memory for one ticketed daily event round."""

    port: Any
    preview: bool = False
    on_settled: Callable[[Mapping[str, Any]], None] | None = None
    hub_seen: bool = False
    gallery_sweeps: int = 0
    recovery: GalleryRecovery = field(default_factory=GalleryRecovery)
    event_identity: str | None = None
    ticket_cost: int = 1
    tickets_before: int | None = None
    selection: PickerResult | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    driven: bool = False
    adapted: bool = False
    refill_request: RefillRequest | None = None
    refill_attempted: bool = False
    refill_home: Any = None

    def reset_approach(self):
        self.hub_seen = False
        self.event_identity = self.tickets_before = self.selection = self.refill_request = None
        if isinstance(self, CupsRound):
            self.gallery_frame = None
        elif isinstance(self, ConditionRound):
            self.surveyed = self.plan = None
            self.board_visible = False
        elif isinstance(self, HuntRound):
            self.rank_detail = HuntRankDetail()

@dataclass
class ConditionRound(_DailyRoundBase):
    target_keyword: str | None = None
    stop_loss: CarTimedStopLoss = field(default_factory=CarTimedStopLoss)
    speed_only_cars: set[str] = field(default_factory=set)
    before_cards: tuple[ConditionCard, ...] = ()
    surveyed: tuple[ConditionCard, ...] | None = None
    board_visible: bool = False
    plan: ConditionPlan | None = None

@dataclass
class HuntRound(_DailyRoundBase):
    ticket_cost: int = 2
    target_car: str | None = None
    car_title: str | None = None
    rank_detail: HuntRankDetail = field(default_factory=HuntRankDetail)

@dataclass
class CupsRound(_DailyRoundBase):
    target_grade: str | None = None
    skipped_cars: set[str] = field(default_factory=set)
    grade: str | None = None
    before_goals: tuple[Any, ...] = ()
    pending_cars: tuple[str, ...] = ()
    rotation_track: str | None = None
    gallery_frame: Sighting | None = None

def _at_gallery(run: Run, now: Any) -> Any:
    sweep = getattr(run.memo.port, "_sweep", None)
    if "blue_tokens" in now.facts or "coins" in now.facts:
        run.purse.read(now.facts)
    if run.inputs and run.last_press:  # last_press alone can be from a previous approach.
        ((origin, _), _, effect), _ = run.last_press
        if effect is Effect.BACK and origin in _EVENT_HUBS and sweep:
            sweep.confirm_hub_return(now)
    controls = now.read.controls if now.read is not None else {}
    if "关闭引导" in controls:
        return Press("关闭引导", Effect.DISMISS)
    if "赛事入口" in controls and now.risk.level <= Risk.GLYPH:
        return Press("赛事入口", Effect.OPEN)
    if run.streak < (3 if isinstance(run.memo, HuntRound) else 2):
        return Wait("gallery_settling")
    if isinstance(run.memo, CupsRound) and isinstance(sweep, GallerySweep):
        run.memo.gallery_frame = now
    return Go("gallery_seek")

def _seek_gallery(run: Run) -> Any:
    memo = run.memo
    memo.gallery_sweeps += 1
    rotation = getattr(memo.port, "condition_rotation", None)
    cups_rot = getattr(memo.port, "cups_rotation", None)
    if memo.gallery_sweeps > (26 if isinstance(memo, HuntRound) else 20 if rotation or cups_rot else 10):
        return Fail(Fault.TRANSIENT, "gallery_search_unconfirmed")
    sweep = getattr(memo.port, "_sweep", None)
    seen = None
    if isinstance(memo, CupsRound):
        seen, memo.gallery_frame = memo.gallery_frame, None
    moved = sweep.scan_cups(memo.port, seen) if seen is not None else memo.port.seek_gallery()
    if not moved:
        error = getattr(memo.port, "last_error_facts", None) or {}
        if error.get("phase") in ("gallery_risk", "gallery_input_unconfirmed"):
            return Fail(Fault.HOST, error["phase"])
        if error or not getattr(sweep, "complete", False) or sweep.unconfirmed or sweep.blocked:
            return Fail(Fault.TRANSIENT, "gallery_search_unconfirmed")
        memo.gallery_sweeps = 0
        if rotation or cups_rot:
            return rotation.exhausted_search(memo.port) if rotation else cups_rot.exhausted_search(confirmed=True)
        return Finish("closed", dict(reason="daily_event_unavailable"))
    return Go("approach")

def at_condition_hub(run: Run, now: Any) -> Any:
    memo: ConditionRound = run.memo
    memo.refill_request = None
    facts = now.facts
    rotation = getattr(memo.port, "condition_rotation", None)
    if rotation and (leave := rotation.visit(memo, now)):
        return leave
    if facts.get("pass_locked"):
        return Finish("closed", dict(reason="pass_required", title=facts.get("title")))
    if not rotation and memo.target_keyword and memo.target_keyword not in str(facts.get("title") or ""):
        return Press("返回", Effect.BACK, then="approach")
    run.purse.monitor(facts)
    cards: tuple[ConditionCard, ...] = memo.surveyed or tuple(facts.get("cards") or ())
    if rotation and facts.get("event_kind") == "condition":
        memo.board_visible = True
        cards = rotation.available(memo.event_identity, cards)
        if memo.surveyed is None and not memo.hub_seen and not any(c.actionable for c in cards):
            return Go("condition_scan")
    plan = plan_condition_round(cards, stop_loss=memo.stop_loss, speed_only_cars=memo.speed_only_cars)
    memo.before_cards, memo.plan = cards, plan
    if not rotation:
        memo.event_identity = facts.get("title")
    if cards and plan.all_done:
        if plan.pending_locked and all(c.locked for c in cards):
            return Finish("closed", dict(reason="conditions_locked", pending_locked=plan.pending_locked))
        return Finish("goal", dict(title=facts.get("title"), pending_locked=plan.pending_locked))
    cost, tickets = facts.get("ticket_cost"), facts.get("tickets")
    if not memo.event_identity or not cards:
        return Wait("condition_cards_unreadable")
    ref = getattr(memo.port, "ticket_refiller", None)
    if (ref is not None and ref.scope[3] == "free" and type(tickets) is int
            and (tickets == 0 or type(cost) is int and tickets < cost)):
        if not prepare_if_allowed(run, now, "condition", memo.event_identity):
            return Finish("empty", dict(reason="insufficient_tickets"))
    memo.ticket_cost = cost or memo.ticket_cost
    memo.tickets_before = tickets if type(tickets) is int else memo.tickets_before
    if "选车" not in (now.read.controls if now.read else {}):
        return Wait("condition_hub_unready")
    if run.inputs > 0 and run.watched < 2.2:
        return Wait("waiting_event_garage")
    memo.hub_seen = True
    return Press("选车", Effect.OPEN)

def _direct_hunt_detail(run: Run, now: Any) -> Any:
    memo = run.memo
    state = getattr(memo.port, "hunt_session", None)
    if not (state and state.ranked and memo.hub_seen and memo.event_identity == state.title):
        return Press("返回", Effect.BACK)
    picked = memo.rank_detail.observe(run, now)
    if not isinstance(picked, PickerResult):
        return picked
    memo.selection = picked
    memo.port._last_car_facts = dict(picked.facts)
    return _handle_picker_outcome(run, picked)

def at_cups_hub(run: Run, now: Any) -> Any:
    """Inspect a D/C/B/A/S Class Cup hub, enforcing the one-ticket cap and pending goals."""
    memo: CupsRound = run.memo
    memo.refill_request = None
    facts = now.facts
    controls = now.read.controls if now.read else {}
    grade = facts.get("grade")
    cups_rot = getattr(memo.port, "cups_rotation", None)
    if cups_rot and grade and not cups_rot.accepts(grade):
        return Press("返回", Effect.BACK, then="approach")
    if facts.get("pass_locked"):
        return Finish("closed", dict(reason="pass_required", grade=grade))
    if memo.target_grade and memo.target_grade != "cups" and grade != memo.target_grade:
        return Press("返回", Effect.BACK, then="approach")
    if facts.get("ranking_tab"):
        return Press("单人奖励", Effect.OPEN) if "单人奖励" in controls else Wait("cups_ranking_tab_settling")
    run.purse.monitor(facts)
    cost = facts.get("ticket_cost")
    if cost is not None and cost != 1:
        return Fail(Fault.SPENDING, "unexpected_cup_ticket_cost")
    tickets = facts.get("tickets")
    goals = tuple(facts.get("goals") or ())
    pending = tuple(g.car for g in goals if g.pending and g.car not in memo.skipped_cars)
    if goals and not any(g.pending for g in goals):
        return Finish("goal", dict(reason="cup_goals_completed", grade=grade))
    if type(tickets) is int and tickets < 1:
        if not pending or memo.target_grade != grade or not prepare_if_allowed(run, now, grade, grade):
            return Finish("empty", dict(reason="insufficient_tickets", grade=grade, tickets=tickets, ticket_cost=1))
    if not goals:
        return Wait("cups_goals_unreadable")
    if not pending:
        return Fail(Fault.TRANSIENT, "uncertain_cards_seen")
    memo.event_identity = grade
    memo.grade, memo.before_goals, memo.pending_cars = grade, goals, pending
    memo.rotation_track, memo.ticket_cost = facts.get("rotation_track"), 1
    memo.tickets_before = tickets if type(tickets) is int else memo.tickets_before
    if "选车" not in controls:
        return Wait("cups_hub_unready")
    if run.inputs > 0 and run.watched < 2.2:
        return Wait("waiting_cups_garage")
    memo.hub_seen = True
    return Press("选车", Effect.OPEN)

def _at_hub_menu(run: Run, now: Any) -> Any:
    if now.page == "home":
        return hub_home(run, now)
    return Wait("entering_event_garage") if run.memo.hub_seen else Press("返回", Effect.BACK)

def _at_event_garage(run: Run, now: Any) -> Any:
    return Go("choose") if run.memo.hub_seen else Press("返回", Effect.BACK)

def _choose_event(run: Run) -> Any:
    memo = run.memo
    if not memo.hub_seen:
        return Go("hub")
    args = ((memo.grade or memo.target_grade or "D", memo.pending_cars) if isinstance(memo, CupsRound)
            else (memo.plan or plan_condition_round(memo.before_cards),))
    memo.selection = memo.port.choose(run, *args)
    return _handle_picker_outcome(run, memo.selection)

def _choose_hunt(run: Run) -> Any:
    memo: HuntRound = run.memo
    if not memo.hub_seen:
        return Go("hub")
    state = getattr(memo.port, "hunt_session", None)
    if state and (state.ranked or not state.plan):
        return Fail(Fault.HOST, "hunt_garage_unconfirmed")
    memo.selection = memo.port.choose(run, memo.car_title)
    if state:
        state.after_pick(memo.selection)
        if getattr(state, "stopped", None) == "hunt_stop_loss":
            return Finish("empty", {"reason": state.stopped})
    return _handle_picker_outcome(run, memo.selection)

def browse_details(picker, first):
    """No swipes, refills or upgrades. Two fresh, matching reads authorize a single input."""
    gate, policy = picker.gateway, picker.policy
    probe = DetailProbe(picker.reader.catalog)
    max_steps = 25
    for step in range(max_steps + 1):
        for _ in range(10):
            picker.clock.sleep(.23)
            seen = gate.look(force_ocr=True, force_full=True)
            if navigation_blocked(seen) or seen.risk.level >= Risk.OFFER:
                return PickerResult(PickerStatus.UNSURE, "detail_spend_risk", fault=Fault.SPENDING)
            if "blue_tokens" in seen.facts or "coins" in seen.facts:
                gate.purse.read(seen.facts)
            car = Car.of(seen.facts)
            if match := probe.observe(seen, car):
                info, point = match
                break
        else:
            return PickerResult(PickerStatus.UNSURE, "detail_change_unconfirmed")
        if not step and (info["title"] != first.title or car.score != first.score or car.fuel < first.fuel
                         or first.capacity is not None and car.tank != first.capacity):
            return PickerResult(PickerStatus.UNSURE, "detail_identity_mismatch")
        card = CarCandidate(str(info["id"]), info["title"], car.score, info.get("maximum"), car.fuel, car.tank,
                            None, None, (0, 0), (0, 0, 0, 0), seen.facts.get("playable") is True, False)
        general = not policy.priority_cars
        summary = ScanSummary(0, True, general, general, 0, tuple(probe.visited))
        if policy.decide([card], summary)[1] is not None and not seen.facts.get("blocked"):
            extra = getattr(policy, "detail_facts", lambda *_: {})(card, car)
            if extra is None or seen.facts.get("touchdrive") is not True:
                return PickerResult(PickerStatus.UNSURE, "detail_not_ready")
            facts = dict(extra, vehicle_title=card.title, vehicle_id=card.vehicle_id, score=car.score,
                         fuel=car.fuel, tank=car.tank, swipes=0, arrow_steps=step)
            return PickerResult(PickerStatus.READY, "selected_ready", card, car, summary, facts=facts)
        if step == max_steps or not point or button_risk(seen.obs, point, compact_icon=True):
            return PickerResult(PickerStatus.UNSURE, "detail_arrow_unavailable")
        ok = picker.tap_fn(*point)
        gate.foreign_input()
        if not ok:
            return PickerResult(PickerStatus.UNSURE, "detail_arrow_failed")

def _handle_picker_outcome(run: Run, picked: PickerResult) -> Any:
    score = getattr(picked.car if picked.car is not None else picked.candidate, "score", None)
    from .car_picker.picker import picker_diagnostics
    run.log("choice", choice=picked.status.value, **picker_diagnostics(picked.reason, picked.facts.get("picker_counts")), score=score)
    if picked.status is PickerStatus.READY:
        return Go("refill_check" if run.memo.refill_request else "launch")
    if picked.status is PickerStatus.EMPTY:
        extra = dict(picked.facts, reason=picked.reason or "no_car_with_fuel")
        if isinstance(run.memo, CupsRound) and run.memo.grade:
            extra.setdefault("grade", run.memo.grade)
        return Finish("empty", extra)
    if picked.reason in ("uncertain_cards_seen", "scan_not_at_end", "max_swipes_exceeded"):
        return Fail(Fault.TRANSIENT, picked.reason)
    return Fail(picked.fault, "choice:" + (picked.reason or "picker_unsure"))

def _at_ticketed_detail(run: Run, now: Any) -> Any:
    memo, facts = run.memo, now.facts
    if not memo.hub_seen or not memo.event_identity:
        return Fail(Fault.LOST, "event_identity_unconfirmed")
    picked = memo.selection
    if picked is None and getattr(memo, "reselected", False):
        return Wait("returning_to_garage")
    balance = run.purse.monitor(facts)
    if memo.refill_attempted and (veto := post_refill_guard(run, now)):
        return veto
    price, tickets = facts.get("price"), facts.get("tickets")
    if isinstance(memo, ConditionRound) and (price is None or facts.get("fuel") is None):
        return Wait("condition_start_transient")
    allowed_prices = (1,) if isinstance(memo, CupsRound) else (1, 2)
    if type(price) is not int or price not in allowed_prices:
        return Fail(Fault.SPENDING, "unexpected_ticket_cost")
    if isinstance(memo, HuntRound) and getattr(memo.port, "hunt_session", None) and price != memo.ticket_cost:
        return Fail(Fault.SPENDING, "hunt_ticket_cost_changed")
    if not facts.get("fuel") or (not memo.preview and facts.get("touchdrive") is not True):
        return Fail(Fault.TRANSIENT, "car_not_ready")
    chosen = picked.car if picked is not None else None
    car = Car.of(facts)
    if chosen is None:
        return Fail(Fault.TRANSIENT, "chosen_car_not_identified")
    doubt = car.doubt(chosen)
    if doubt == "another_car":
        return reselect(run)
    if not facts.get("playable") or now.read is None or "票券发车" not in now.read.controls:
        return Wait("start_not_lit")
    if doubt:
        return Wait(doubt)
    memo.detail = dict(facts)
    sel_facts = dict(picked.facts) if picked is not None else {}
    if "arrow_steps" in sel_facts:
        info = detail_vehicle(now.obs, memo.port._arrow_catalog)
        if not info or info["title"] != sel_facts["vehicle_title"] or car.score != chosen.score:
            return Wait("detail_identity_unconfirmed")
    if memo.preview:
        return Finish("preview", dict(facts, selection=sel_facts, balance=balance, car_score=car.score))
    return Press("票券发车", Effect.START_RACE, then="drive", facts=dict(
        before=balance, car=car.or_else(chosen), score=car.score, price=price, tickets=tickets,
        vehicle_title=sel_facts.get("vehicle_title"), event_identity=memo.event_identity, ticket_button_verified=True))

def _run_drive(run: Run) -> Any:
    memo = run.memo
    if isinstance(memo, ConditionRound):
        options = dict(plan=memo.plan or plan_condition_round(memo.before_cards))
    elif isinstance(memo, HuntRound):
        title = memo.selection.facts.get("vehicle_title") if memo.selection else None
        options = dict(car_title=title or memo.car_title)
    else:
        options = dict(grade=memo.grade or memo.target_grade or "D", rotation_track=memo.rotation_track)
    joining = run.permit is None or memo.driven
    memo.driven = True
    try:
        outcome = memo.port.drive(lambda: entered(run), joining=joining, **options)
    except TicketPrompt:
        return Go("reconcile")
    run.log("drive", outcome=outcome.value, joining=joining)
    return Go("settle" if outcome is Drive.FINISHED else "reconcile")

def _returned_condition(run: Run, now: Any) -> Any:
    if not record_ticket_return(run, now):
        return Wait("waiting_return_to_event")
    memo: ConditionRound = run.memo
    if (not memo.adapted and now.page == "condition_event_hub"
            and memo.before_cards and memo.selection is not None):
        after_cards = tuple(now.facts.get("cards") or ())
        if after_cards:
            memo.adapted = True
            car_title = (memo.selection.facts or {}).get("vehicle_title") or (
                memo.selection.candidate.title if memo.selection.candidate else None
            )
            plan = memo.plan
            target_ms = plan.target_clock_by_car.get(car_title) if (plan and car_title) else None
            actual_ms = _parse_race_time_ms(memo.result.get("race_time"))
            switched, stopped = record_condition_adaptation(
                car_title, had_stunts=bool(plan and plan.stunt_targets),
                actual_ms=actual_ms, target_ms=target_ms,
                before_cards=memo.before_cards, after_cards=after_cards,
                speed_only_cars=memo.speed_only_cars, stop_loss=memo.stop_loss,
            )
            if switched:
                run.log("switch_car_to_speed_only", car=car_title)
            if stopped:
                run.log("car_timed_stop_loss", car=car_title, misses=memo.stop_loss.misses_of(car_title))
    return returned(run, now)

def _returned_hunt(run: Run, now: Any) -> Any:
    if not record_ticket_return(run, now):
        return Wait("waiting_return_to_event")
    state = getattr(run.memo.port, "hunt_session", None)
    if state and run.race and run.race.certain and now.page == "daily_hunt_hub":
        if now.facts.get("event_kind") != state.event:
            return Wait("waiting_return_to_event")
        if state.ranked:
            run.memo.result["ranking_recorded"] = now.facts.get("rank_status") == "done"
    return returned(run, now)

def _returned_cups(run: Run, now: Any) -> Any:
    if not record_ticket_return(run, now):
        return Wait("waiting_return_to_event")
    memo: CupsRound = run.memo
    if now.page == "daily_cups_hub":
        memo.result["cup_grade"] = memo.grade or now.facts.get("grade")
        after_goals = tuple(now.facts.get("goals") or ())
        if memo.before_goals and after_goals and memo.selection is not None:
            played_car = (memo.selection.facts or {}).get("vehicle_title") or getattr(memo.selection.candidate, "title", None)
            before_map = {g.car: g for g in memo.before_goals}
            after_map = {g.car: g for g in after_goals}
            if played_car and played_car in before_map and played_car in after_map:
                memo.result["cup_win"] = after_map[played_car].done > before_map[played_car].done
    return returned(run, now)

_EVENT_RESULTS = dict(RESULTS, solo_result=result("继续", Effect.CONTINUE))
_EVENT_RETURN_MENUS = (*MENUS, "daily_gallery", *_EVENT_HUBS, "daily_event_garage", "loot_garage")
_EVENT_ALL_MENUS = (*_EVENT_RETURN_MENUS, "menu")

def _event_purchase(run, now):
    if now.facts.get("reason") != "event_tickets_empty":
        return dismiss_purchase(run, now)
    entry = run.race
    if entry is not None:
        if entry.phase not in (ARMED, PRESSED) or not run.permit or entry.id != run.start:
            return Press("X", Effect.DISMISS)
        run.saw(REJECTED, code="insufficient_tickets")
    return Press("X", Effect.DISMISS, then="tickets_empty")

_EVENT_INTERRUPTS = dict(INTERRUPTS, server_error=Interrupt(dismiss_server_error, frames=3),
                         purchase=Interrupt(_event_purchase, exits=F({"tickets_empty"}), limit=6))

def _build_daily_event_chart(
    name: str, hub_page: str, hub_handler: Callable[..., Any], return_handler: Callable[..., Any],
) -> Chart:
    hunt, condition, cups = hub_page == "daily_hunt_hub", hub_page == "condition_event_hub", hub_page == "daily_cups_hub"
    detail = direct_condition_car if condition else _direct_hunt_detail if hunt else press("返回", Effect.BACK)
    hub_exits = {"hunt_scan", "launch", "refill_check"} if hunt else {"launch", "condition_scan"} if condition else set()
    pages = (hub_page, "daily_gallery", "daily_event_garage", "loot_garage", "receipt", "reveal", "home")
    transitions = solo_transitions(hub_page, "daily_event_garage")
    settle = ("solo_result", "rewards", "triple_offer", "offer", *pages)
    states = {s.name: s for s in (
        gallery_approach(replace(make_navigate_state(
            "approach", "daily.gallery", on_target=_at_gallery,
            extra_on=dict(_EVENT_RESULTS, daily_gallery=_at_gallery,
                          **{hub_page: go("hub"), "daily_event_garage": press("返回", Effect.BACK),
                             "loot_garage": press("返回", Effect.BACK)}),
            pages=_EVENT_ALL_MENUS, waits=F({"reveal", "matching", "loading", "race"}),
            exits=F({"hub", "gallery_seek"}), extra_effects=SETTLE_EFFECTS, budget=Budget(150, inputs=20),
        ), probe_pages=("daily_gallery", hub_page, *pages[2:]), next_probes=transitions), _TARGETS),
        State("gallery_seek", run=gallery_search(_seek_gallery, _TARGETS), exits=F({"approach"})),
        State("tickets_empty", run=lambda run: Finish("empty", {"reason": "insufficient_tickets"})),
        State("hub", frames=1, poll=.20, single_frame_transition=True, probe_pages=pages, next_probes=transitions,
            on={hub_page: hub_handler, "daily_event_garage": _at_event_garage, "loot_garage": _at_event_garage,
                "detail": detail, "menu": _at_hub_menu, "home": _at_hub_menu},
            exits=F({"choose", "approach"} | hub_exits), effects=F({Effect.OPEN, Effect.BACK}),
            budget=Budget(85 if hunt else 45, inputs=6), exhausted=Fail(Fault.TRANSIENT, f"{hub_page}_unreadable"),
        ),
        State("choose", run=_choose_hunt if hunt else _choose_event, exits=F({"hub", "launch", "refill_check"})),
        State("refill_check", on={"detail": check_detail}, frames=3, exits=F({"refill", "launch"}),
              budget=Budget(25), exhausted=Fail(Fault.HOST, "refill_detail_unconfirmed")),
        State("refill", run=perform_refill, exits=F({"launch"}), budget=Budget(120)),
        State("launch", on=dict(detail=_at_ticketed_detail), exits=F({"drive"}),
              effects=F({Effect.START_RACE, Effect.BACK}), budget=Budget(25, inputs=1),
              exhausted=Fail(Fault.TRANSIENT, "start_not_ready")),
        State("drive", run=_run_drive, exits=F({"settle", "reconcile"})),
        State(
            "settle", on=dict(_EVENT_RESULTS, **BUSY, **{p: return_handler for p in _EVENT_ALL_MENUS}),
            waits=F({"reveal"}), exits=F({"reconcile"}), effects=SETTLE_EFFECTS, frames=1, poll=.20,
            single_frame_transition=True, budget=Budget(240, inputs=16), exhausted=Go("reconcile"),
            probe_pages=settle, next_probes=transitions,
        ),
        State("reconcile", probe_pages=settle, on=dict(matching=accepted(), loading=loaded("drive"), race=loaded("drive"), reveal=go("settle"),
                    **{p: go("settle") for p in _EVENT_RESULTS}, **{p: return_handler for p in _EVENT_ALL_MENUS}),
              exits=F({"drive", "settle"}), budget=Budget(120), exhausted=Fail(Fault.START_UNKNOWN, "no_evidence_of_a_race"), frames=4),
    )}
    if hunt:
        states["hunt_scan"] = State("hunt_scan", run=scan_hunt, exits=F({"hub"}), budget=Budget(150))
    if condition:
        states["condition_scan"] = State("condition_scan", run=inspect_condition_board, exits=F({"hub"}))
    return Chart(name, "approach", states, _EVENT_INTERRUPTS, reconcile="reconcile", taken="conflict",
                 visits=44 if condition else 24 if cups else 28)

CONDITION_EVENT_CHART = _build_daily_event_chart("daily_condition", "condition_event_hub", at_condition_hub,
                                                 _returned_condition)
HUNT_EVENT_CHART = _build_daily_event_chart("daily_hunt_native", "daily_hunt_hub", at_hunt_hub, _returned_hunt)
CUPS_EVENT_CHART = _build_daily_event_chart("daily_cups", "daily_cups_hub", at_cups_hub, _returned_cups)

def _make_ticket_engine(chart: Chart, gateway: Gateway, clock: Any, *, preview: bool, journal: Callable[..., Any]) -> Engine:
    from .mode_plugin import ActionIntent

    return Engine(chart, gateway, clock, preview=preview,
                  intent=ActionIntent("ticket_debit", cost_currency="event_ticket", cost_amount=1), journal=journal)

class ConditionEventJob:
    """Declarative transactional job for PS Dragon & rotating Daily Condition Events."""

    def __init__(self, gateway: Gateway, clock: Any, port: ConditionEventPort, *, name: str = "daily.condition",
                 preview: bool = False, target_keyword: str | None = None,
                 stop_loss: CarTimedStopLoss | None = None, speed_only_cars: set[str] | None = None,
                 on_settled: Callable[[Mapping[str, Any]], None] | None = None,
                 journal: Callable[..., Any] = lambda event, **fields: None):
        self.name, self.port, self.preview = name, port, preview
        self.target_keyword, self.on_settled = target_keyword, on_settled
        self.stop_loss = stop_loss if stop_loss is not None else CarTimedStopLoss()
        self.speed_only_cars = speed_only_cars if speed_only_cars is not None else set()
        self.cooling = {}
        self.engine = _make_ticket_engine(CONDITION_EVENT_CHART, gateway, clock, preview=preview, journal=journal)

    def run(self) -> Outcome:
        rotation = getattr(self.port, "condition_rotation", None)
        for _ in range(16):
            memo = ConditionRound(self.port, preview=self.preview, on_settled=self.on_settled,
                                  target_keyword=self.target_keyword, stop_loss=self.stop_loss,
                                  speed_only_cars=self.speed_only_cars)
            outcome = condition_pool_result(self.engine.run(self.name, memo), memo.event_identity, self.cooling)
            if not rotation or not rotation.advance(memo, outcome, self.engine.journal):
                break
        return outcome

class HuntEventJob:
    """Declarative transactional job for Daily Car Hunt (including Pass Hunt zero-spend guard)."""

    def __init__(self, gateway: Gateway, clock: Any, port: HuntEventPort, *, name: str = "daily.hunt_native",
                 preview: bool = False, target_car: str | None = None,
                 on_settled: Callable[[Mapping[str, Any]], None] | None = None,
                 journal: Callable[..., Any] = lambda event, **fields: None):
        self.name, self.port, self.preview = name, port, preview
        self.target_car, self.on_settled = target_car, on_settled
        self.engine = _make_ticket_engine(HUNT_EVENT_CHART, gateway, clock, preview=preview, journal=journal)

    def run(self) -> Outcome:
        session = getattr(self.port, "hunt_session", None)
        if session and (stop := session.end_if_done()):
            return stop
        memo = HuntRound(self.port, preview=self.preview, on_settled=self.on_settled, target_car=self.target_car)
        return self.engine.run(self.name, memo)

class CupsEventJob:
    """Declarative transactional job for D/C/B/A/S Class Cups, one ticket per start."""

    def __init__(self, gateway: Gateway, clock: Any, port: CupsEventPort, *, name: str = "daily.cups",
                 preview: bool = False, target_grade: str | None = None, skipped_cars: set[str] | None = None,
                 on_settled: Callable[[Mapping[str, Any]], None] | None = None,
                 journal: Callable[..., Any] = lambda event, **fields: None):
        self.name, self.port, self.preview = name, port, preview
        self.target_grade, self.on_settled = target_grade, on_settled
        self.skipped_cars = skipped_cars if skipped_cars is not None else set()
        self.engine = _make_ticket_engine(CUPS_EVENT_CHART, gateway, clock, preview=preview, journal=journal)

    def run(self) -> Outcome:
        rotation = getattr(self.port, "cups_rotation", None)
        for _ in range(7 if rotation else 1):
            memo = CupsRound(self.port, preview=self.preview, on_settled=self.on_settled,
                             target_grade=self.target_grade, skipped_cars=self.skipped_cars)
            outcome = self.engine.run(self.name, memo)
            if not rotation or not rotation.advance(memo, outcome, self.engine.journal):
                break
        return rotation.finalize(outcome) if rotation else outcome

__all__ = [
    "CONDITION_EVENT_CHART", "CUPS_EVENT_CHART", "ConditionEventJob", "ConditionEventPort", "ConditionRound",
    "CupsEventJob", "CupsEventPort", "CupsRound", "HUNT_EVENT_CHART", "HuntEventJob", "HuntEventPort",
    "HuntRound", "at_condition_hub", "at_cups_hub", "at_hunt_hub",
]
