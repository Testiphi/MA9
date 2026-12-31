"""Daily Condition, Hunt and Cup rounds. Only a verified ticket button can start a race."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping, Protocol

from .car_picker.picker import picker_diagnostics
from .car_picker import PickerResult, PickerStatus, CarCandidate, ScanSummary, canonical_car_key
from ..screen_probe import DetailProbe, detail_vehicle, fresh_read
from .menu_evidence import button_risk, navigation_blocked, navigation_risk
from .chart import Budget, Chart, Engine, Fail, Finish, Go, Interrupt, Outcome, Press, Run, State, Wait
from .cups_rotation import cup_goals, farm_packs
from .condition_rotation import direct_condition_car, inspect_condition_board
from .daily_condition_parser import CarTimedStopLoss, ConditionCard, ConditionPlan, plan_condition_round
from .daily_event_pages import arrow_detail, gallery_claim
from .rank_claim_hub import DailyClaims, reward_overlay
from .daily_event_refill import RefillRequest, check_detail, perform_refill, post_refill_guard, prepare_if_allowed
from .evidence import Car, Risk, Sighting
from .gallery_navigation import GalleryRecovery, GallerySweep, gallery_approach, gallery_search, hub_home, hunt_key
from .gateway import Effect
from .ledger import ARMED, PRESSED, REJECTED
from .loot_cycle_bridge import RoundBoundary, condition_pool_result
from .loot_flow import reward_notice_controls, solo_transitions
from .hunt_rank_detail import HuntRankDetail
from .hunt_session import hunt_hub, reward_page, scan_hunt
from .mp_flow import (BUSY, INTERRUPTS, MENUS, RESULTS, SETTLE_EFFECTS, Drive, accepted, dismiss_purchase,
                      dismiss_server_error, entered, go, loaded, press, reselect, result, returned)
from .nav import make_navigate_state
from .recovery import Fault
from .race_loading import TicketPrompt
from .solo_finish import record_ticket_return, track_triple

F = frozenset
_EVENT_HUBS = ("condition_event_hub", "daily_hunt_hub", "daily_cups_hub")
_CLAIM_TARGETS = {"领取结算入口", "预览结算卡"}
_TARGETS = {"赛事入口", *_CLAIM_TARGETS}

@contextmanager
def daily_reward_controls(port, claims):
    """Scope the extra readers to this host's daily job, including gateway rechecks."""
    catalog = getattr(getattr(getattr(port, "host", None), "observer", None), "catalog", None)
    pages = getattr(catalog, "pages", None)
    if not isinstance(pages, dict) or not {"daily_gallery", "ended_daily_reward_hub", "purchase"} <= pages.keys():
        yield
        return
    gallery = pages["daily_gallery"]
    overlays = {k: pages[k] for k in ("notice", "purchase") if k in pages}
    images = port._ev_dir.parent if port._ev_dir else None

    def read_gallery(obs):
        base = gallery.read(obs)
        if not base or "领取" not in obs.text or port.preview:
            return base
        claim = gallery_claim(obs, port.host.read_line, images=images, preview=True)
        return claims.gallery(base, claim, port._sweep.origin)

    try:
        pages["daily_gallery"] = replace(gallery, read=read_gallery)
        for name, spec in overlays.items():
            pages[name] = reward_overlay(spec, pages["ended_daily_reward_hub"].read)
        if getattr(port, "hunt_session", None):
            with reward_notice_controls(catalog):
                yield
        else:
            yield
    finally:
        pages["daily_gallery"] = gallery
        pages.update(overlays)


def at_ended_reward_hub(run, now):
    claims = run.memo.claims
    run.purse.read(now.facts)
    if run.streak < (2 if now.page == "daily_gallery" else 3) or not (key := claims.action(now)):
        return Wait("daily_reward_verifying")
    if run.permit is not None or run.launched or run.race is not None or run.memo.preview and key != "返回":
        return Fail(Fault.HOST, "daily_claim_not_allowed")
    effect = Effect.BACK if key == "返回" else Effect.CONTINUE
    # The long footer opens the prize panel. Keep its exact label for the gateway's face check.
    if key in _CLAIM_TARGETS or key == "单人奖励" or (
            key == "领取排名奖励" and now.read.controls[key].label == "领取奖励"):
        effect = Effect.OPEN
    return Press(key, effect, on_dispatch=lambda facts, sent: sent and claims.dispatched(key, facts, run.clock.monotonic()))

class DailyEventPort(Protocol):
    def seek_gallery(self) -> bool: ...
    def choose(self, run: Run, *args: Any) -> PickerResult: ...
    def drive(self, entered: Callable[[], None], *, joining: bool, **kwargs: Any) -> Drive: ...

ConditionEventPort = HuntEventPort = CupsEventPort = DailyEventPort

@dataclass
class _DailyRoundBase:
    port: Any
    preview: bool = False
    on_settled: Callable[[Mapping[str, Any]], None] | None = None
    hub_seen: bool = False
    gallery_sweeps: int = 0
    gallery_frame: Sighting | None = None
    recovery: GalleryRecovery = field(default_factory=GalleryRecovery)
    event_identity: str | None = None
    ticket_cost: int = 1
    tickets_before: int | None = None
    selection: PickerResult | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    driven: bool = False
    refill_request: RefillRequest | None = None
    refill_attempted: bool = False
    refill_home: Any = None
    claims: DailyClaims = field(default_factory=DailyClaims)
    rejected: set[str] = field(default_factory=set)
    bounces: int = 0
    boundary: RoundBoundary | None = None

    def reset_approach(self):
        self.hub_seen = False
        self.event_identity = self.tickets_before = self.selection = self.refill_request = None
        self.gallery_frame = None
        if isinstance(self, ConditionRound):
            self.surveyed = self.plan = None
            self.board_visible = False
        elif isinstance(self, HuntRound):
            self.rank_detail = HuntRankDetail()

@dataclass
class ConditionRound(_DailyRoundBase):
    target_keyword: str | None = None
    stop_loss: CarTimedStopLoss = field(default_factory=CarTimedStopLoss)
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
    farming_packs: bool = False
    rotation_track: str | None = None

def _at_gallery(run: Run, now: Any) -> Any:
    sweep = getattr(run.memo.port, "_sweep", None)
    run.purse.read(now.facts)
    if run.inputs and run.last_press:
        ((origin, _), _, effect), _ = run.last_press
        if effect is Effect.BACK and origin in _EVENT_HUBS and sweep:
            sweep.confirm_hub_return(now)
    controls = now.read.controls if now.read is not None else {}
    if run.memo.claims.waiting and run.memo.claims.claimed and run.streak < 3:
        return Wait("reward_wallet_refresh")
    run.memo.claims.waiting = ""
    if "关闭引导" in controls and now.risk.level < Risk.OFFER:
        return Press("关闭引导", Effect.DISMISS)
    if _CLAIM_TARGETS.intersection(controls) and now.risk.level < Risk.OFFER:
        return at_ended_reward_hub(run, now)
    if (not run.memo.preview and now.obs.frame is not None
            and run.memo.claims.wait_for_flash(now, getattr(sweep, "origin", None))):
        return Wait("gallery_claim_flash")
    if ("赛事入口" in controls and now.risk.level <= Risk.GLYPH
            and not (isinstance(run.memo, HuntRound) and getattr(run.memo.port, "hunt_rotation", None))
            and (not isinstance(run.memo, CupsRound) or not getattr(run.memo.port, "cups_rotation", None)
                 or controls["赛事入口"].same(run.memo.port._match_gallery_entry(now.obs)))):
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
    seen, memo.gallery_frame = memo.gallery_frame, None
    moved = sweep.scan_cups(memo.port, seen) if seen is not None else memo.port.seek_gallery()
    hunt = getattr(memo.port, "hunt_session", None)
    if hunt and hunt.stopped:
        return Finish(hunt.terminal, {"reason": hunt.stopped})
    if not moved:
        error = getattr(memo.port, "last_error_facts", None) or {}
        if error.get("phase") in ("gallery_risk", "gallery_input_unconfirmed"):
            return Fail(Fault.HOST, error["phase"])
        if error or not getattr(sweep, "complete", False) or sweep.unconfirmed or sweep.blocked:
            return Fail(Fault.TRANSIENT, "gallery_search_unconfirmed")
        memo.gallery_sweeps = 0
        if rotation or cups_rot:
            return rotation.exhausted_search(memo.port) if rotation else cups_rot.exhausted_search(confirmed=True)
        if hunts := getattr(memo.port, "hunt_rotation", None):
            return hunts.exhausted_search()
        return Finish("closed", dict(reason="daily_event_unavailable"))
    return Go("approach")

def at_condition_hub(run: Run, now: Any) -> Any:
    memo, facts = run.memo, now.facts
    memo.refill_request = None
    rotation = getattr(memo.port, "condition_rotation", None)
    if rotation and (leave := rotation.visit(memo, now)):
        return leave
    if facts.get("pass_locked"):
        return Finish("closed", dict(reason="pass_required", title=facts.get("title")))
    if not rotation and memo.target_keyword and memo.target_keyword not in str(facts.get("title") or ""):
        return Press("返回", Effect.BACK, then="approach")
    run.purse.monitor(facts)
    cards: tuple[ConditionCard, ...] = memo.surveyed or tuple(facts.get("cards") or ())
    memo.stop_loss.check_return(cards)
    if rotation and facts.get("event_kind") == "condition":
        memo.board_visible = True
        cards = rotation.available(memo.event_identity, cards)
        available = any(c.actionable and not memo.stop_loss.is_blocked(c.car) for c in cards)
        if memo.surveyed is None and not memo.hub_seen and not available:
            return Go("condition_scan")
    plan = plan_condition_round(cards, stop_loss=memo.stop_loss)
    memo.before_cards, memo.plan = cards, plan
    if not rotation:
        memo.event_identity = facts.get("title")
    if plan.general_pending and memo.stop_loss.zero_reward_streak >= 2:
        return Finish("goal", {"reason": "no_more_obtainable_rewards"})
    if plan.all_done:
        if rotation and plan.pending_locked and not memo.board_visible:
            return Wait("condition_board_unconfirmed")
        reason = "no_more_obtainable_rewards" if memo.stop_loss.blocked_cars else "conditions_completed"
        return Finish("goal", dict(reason=reason, title=facts.get("title"), pending_locked=plan.pending_locked))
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
    return _open_garage(run, now.read.controls if now.read else {})

def _event_back(run, now):
    # A pass banner can make the hub OFFER. Require independent proof for the top bar.
    if (run.launched or run.permit or not now.read or not fresh_read(now)
            or now.risk.level > Risk.OFFER or navigation_blocked(now)
            or now.risk.level == Risk.OFFER and not now.facts.get("pass_locked")):
        return Wait("event_exit_unverified")
    for key in ("返回", "主页"):
        button = now.read.controls.get(key)
        if button and button.label == key and navigation_risk(now, button).level == Risk.CLEAR:
            return Press(key, Effect.BACK)
    return Wait("event_exit_unverified")

def at_hunt_hub(run: Run, now: Any) -> Any:
    rotation = getattr(run.memo.port, "hunt_rotation", None)
    if rotation:
        # A new chart can still be looking at the old garage's parent hub.
        if rotation.returning:
            return Press("返回", Effect.BACK, then="approach")
        title = now.facts.get("car_title")
        if title and not rotation.active_key and now.facts.get("event_kind", "hunt") == "hunt":
            key = hunt_key(title, getattr(now, "obs", None), gallery=False)
            if not rotation.accepts(key):
                return Press("返回", Effect.BACK, then="approach")
            rotation.active_key = key
    result = hunt_hub(run, now)
    if (isinstance(result, Finish) and result.facts.get("reason") == "pass_required"
            and (rotation or now.risk.level == Risk.OFFER)):
        if not fresh_read(now):
            return Wait("confirm_pass_exit")
        back = _event_back(run, now)
        if isinstance(back, Press) and back.control == "返回":
            run.memo.car_title = result.facts.get("car_title")
            return replace(back, then="pass_exit")
    return result


def _direct_hunt_detail(run: Run, now: Any) -> Any:
    state = getattr((memo := run.memo).port, "hunt_session", None)
    if not (state and state.ranked and memo.hub_seen and memo.event_identity == state.title):
        return Press("返回", Effect.BACK)
    if not isinstance(picked := memo.rank_detail.observe(run, now), PickerResult):
        return picked
    memo.selection, memo.port._last_car_facts = picked, dict(picked.facts)
    return _handle_picker_outcome(run, picked)

def at_cups_hub(run: Run, now: Any) -> Any:
    """Inspect a D/C/B/A/S Class Cup hub, enforcing the one-ticket cap and pending goals."""
    memo, facts = run.memo, now.facts
    memo.refill_request = None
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
    return cup_goals(run, now, grade) or _open_garage(run, controls)

def _open_garage(run, controls):
    if "选车" not in controls or run.inputs > 0 and run.watched < 2.2:
        return Wait("event_hub_unready" if "选车" not in controls else "waiting_cups_garage")
    run.memo.hub_seen = True
    return Press("选车", Effect.OPEN)

def _at_hub_menu(run: Run, now: Any) -> Any:
    if now.page == "home":
        return hub_home(run, now)
    return Wait("entering_event_garage") if run.memo.hub_seen else Press("返回", Effect.BACK)

def _choose_condition(run, plan):
    # The fast picker can lose its tap recheck before logging any card counts.
    # Re-discover from a new garage frame only, never replay a tap or a swipe.
    port = run.memo.port
    picked = port.choose(run, plan)
    for retry in (1, 2):
        scan = picked.summary
        if (picked.status is not PickerStatus.UNSURE or picked.reason != "car_not_ready"
                or picked.fault != Fault.TRANSIENT or picked.candidate or picked.car
                or any((picked.facts.get("picker_counts") or {}).values())
                or scan and (scan.swipes or scan.rewinds or scan.swept_to_end)):
            break
        host = getattr(port, "host", None)
        if not host:
            break
        run.clock.sleep(.35)
        seen = host.gateway.look(force_ocr=True, force_full=True)
        if (seen.page not in ("daily_event_garage", "loot_garage") or not fresh_read(seen)
                or seen.raw.level != Risk.CLEAR or seen.risk.level != Risk.CLEAR
                or seen.facts.get("price") or navigation_blocked(seen)):
            break
        run.log("condition_garage_retry", attempt=retry, page=seen.page)
        picked = port.choose(run, plan)
    return picked

def _choose_event(run: Run) -> Any:
    if not (memo := run.memo).hub_seen:
        return Go("hub")
    state = getattr(memo.port, "hunt_session", None)
    if isinstance(memo, CupsRound):
        memo.pending_cars = tuple(c for c in memo.pending_cars if c not in memo.skipped_cars)
        memo.farming_packs = not memo.pending_cars and farm_packs(memo.port)
        if memo.rejected and not memo.pending_cars and not memo.farming_packs:
            return Finish("empty", dict(grade=memo.grade, reason="no_car_with_fuel"))
        args = memo.grade or memo.target_grade or "D", memo.pending_cars
    elif isinstance(memo, HuntRound):
        if state and (state.ranked or not state.plan):
            return Fail(Fault.HOST, "hunt_garage_unconfirmed")
        args = (memo.car_title,)
    else:
        memo.selection = _choose_condition(run, memo.plan or plan_condition_round(memo.before_cards))
        return _handle_picker_outcome(run, memo.selection, from_garage=True)
    memo.selection = memo.port.choose(run, *args)
    if isinstance(memo, CupsRound) and memo.refill_request and memo.farming_packs:
        # Bind the free refill check to the picked, grade-filtered pack car, never the whole garage.
        card = memo.selection.candidate
        if (memo.selection.status is PickerStatus.READY and card and card.tier == memo.grade and card.title
                and memo.refill_request.service.scope[3] == "free"):
            memo.pending_cars = (card.title,)
    if isinstance(memo, HuntRound) and state:
        state.after_pick(memo.selection)
        if state.stopped:
            return Finish(state.terminal, {"reason": state.stopped})
    return _handle_picker_outcome(run, memo.selection, from_garage=True)

_choose_hunt = _choose_event

def browse_details(picker, first):
    """No swipes, refills or upgrades. Two fresh, matching reads authorize a single input."""
    gate, policy = picker.gateway, picker.policy
    probe = DetailProbe(picker.reader.catalog)
    for step in range(26):
        if isinstance(observed := arrow_detail(picker, probe), PickerResult):
            return observed
        seen, car, info, point = observed
        if not step and (info["title"] != first.title or car.score != first.score or car.fuel < first.fuel
                         or first.capacity is not None and car.tank != first.capacity):
            return PickerResult(PickerStatus.UNSURE, "detail_identity_mismatch")
        card = CarCandidate(str(info["id"]), info["title"], car.score, info.get("maximum"), car.fuel, car.tank,
                            None, None, (0, 0), (0, 0, 0, 0), seen.facts.get("playable") is True, False)
        general = not policy.priority_cars
        summary = ScanSummary(0, True, general, general, 0, tuple(probe.visited))
        if (policy.decide([card], summary)[1] is not None and not seen.facts.get("blocked")
                and canonical_car_key(card.title) not in picker.fuel_skipped):
            extra = getattr(policy, "detail_facts", lambda *_: {})(card, car)
            if extra is None or seen.facts.get("touchdrive") is not True:
                return PickerResult(PickerStatus.UNSURE, "detail_not_ready")
            facts = dict(extra, vehicle_title=card.title, vehicle_id=card.vehicle_id, score=car.score,
                         fuel=car.fuel, tank=car.tank, swipes=0, arrow_steps=step)
            return PickerResult(PickerStatus.READY, "selected_ready", card, car, summary, facts=facts)
        if step == 25 or not point or button_risk(seen.obs, point, compact_icon=True):
            return PickerResult(PickerStatus.UNSURE, "detail_arrow_unavailable")
        ok = picker.tap_fn(*point)
        gate.foreign_input()
        if not ok:
            return PickerResult(PickerStatus.UNSURE, "detail_arrow_failed")

def _handle_picker_outcome(run: Run, picked: PickerResult, *, from_garage=False) -> Any:
    score = getattr(picked.car if picked.car is not None else picked.candidate, "score", None)
    run.log("choice", choice=picked.status.value, **picker_diagnostics(picked.reason, picked.facts.get("picker_counts")), score=score)
    if picked.status is PickerStatus.READY:
        if picked.detail_sighting is not None:
            run.carry_sighting(picked.detail_sighting)
        elif from_garage:
            return Go("check_car")
        return Go("refill_check" if run.memo.refill_request else "launch")
    if picked.status is PickerStatus.EMPTY:
        extra = dict(picked.facts, reason=picked.reason or "no_car_with_fuel")
        if isinstance(run.memo, CupsRound) and run.memo.grade:
            extra.setdefault("grade", run.memo.grade)
        return Finish("goal" if picked.reason == "no_eligible_car" else "empty", extra)
    if picked.reason in ("uncertain_cards_seen", "scan_not_at_end", "max_swipes_exceeded"):
        return Fail(Fault.TRANSIENT, picked.reason)
    return Fail(picked.fault, "choice:" + (picked.reason or "picker_unsure"))

def _check_car(run, now):
    if now.facts.get("fuel") == 0 or now.facts.get("blocked"):
        return _at_ticketed_detail(run, now)
    run.carry_sighting(now)
    return Go("refill_check" if run.memo.refill_request and not run.memo.refill_attempted else "start")

def _at_ticketed_detail(run: Run, now: Any, *, allow_back=True) -> Any:
    memo, facts = run.memo, now.facts
    if not memo.hub_seen or not memo.event_identity:
        return Fail(Fault.LOST, "event_identity_unconfirmed")
    picked = memo.selection
    if picked is None and getattr(memo, "reselected", False):
        return Wait("returning_to_garage")
    balance = run.purse.monitor(facts)
    if memo.refill_attempted and (veto := post_refill_guard(run, now)):
        return veto
    fuel = facts.get("fuel")
    if (type(fuel) is int and fuel == 0 or facts.get("blocked")) and facts.get("touchdrive") is not False:
        name = picked and (picked.facts.get("vehicle_title") or getattr(picked.candidate, "title", None))
        if (allow_back and name and run.permit is None and not run.launched and run.race is None and memo.bounces < 3
                and now.risk.level == Risk.CLEAR and not navigation_blocked(now) and now.spec and not now.spec.hazard
                and now.complete and not now.obs.ocr_reused and "返回" in now.read.controls):
            def rejected(_facts, _sent):
                memo.rejected.add(name)
                memo.bounces += 1
                if isinstance(memo, CupsRound):
                    memo.skipped_cars.add(name)
            return Press("返回", Effect.BACK, then="choose", on_dispatch=rejected)
        return Fail(Fault.TRANSIENT, "car_not_ready")
    price, tickets = facts.get("price"), facts.get("tickets")
    if isinstance(memo, ConditionRound) and price is None:
        return Wait("condition_start_transient")
    allowed_prices = (1,) if isinstance(memo, CupsRound) else (1, 2)
    if type(price) is not int or price not in allowed_prices:
        return Fail(Fault.SPENDING, "unexpected_ticket_cost")
    if isinstance(memo, HuntRound) and getattr(memo.port, "hunt_session", None) and price != memo.ticket_cost:
        return Fail(Fault.SPENDING, "hunt_ticket_cost_changed")
    # Launch can seed the streak, so the first start poll may already be frame two.
    # Wait for fresh fuel evidence without borrowing the picker's earlier reading.
    if (fuel is None and facts.get("touchdrive") is True
            and now.raw.level == now.risk.level == Risk.CLEAR and run.streak < 4):
        return Wait("fuel_unconfirmed")
    if type(fuel) is not int or fuel <= 0 or (not memo.preview and facts.get("touchdrive") is not True):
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
    if memo.boundary and not memo.refill_attempted and (reason := memo.boundary.reason()):
        return Finish("goal", dict(reason=reason))
    return Press("票券发车", Effect.START_RACE, then="drive", facts=dict(
        before=balance, car=car.or_else(chosen), score=car.score, price=price, tickets=tickets,
        vehicle_title=sel_facts.get("vehicle_title"), event_identity=memo.event_identity, ticket_button_verified=True))

def _run_drive(run: Run) -> Any:
    if isinstance(memo := run.memo, ConditionRound):
        options = dict(plan=memo.plan or plan_condition_round(memo.before_cards))
    elif isinstance(memo, HuntRound):
        title = memo.selection.facts.get("vehicle_title") if memo.selection else None
        options = dict(car_title=title or memo.car_title)
    else:
        options = dict(grade=memo.grade or memo.target_grade or "D", rotation_track=memo.rotation_track)
    joining, memo.driven = run.permit is None or memo.driven, True
    try:
        outcome = memo.port.drive(lambda: entered(run), joining=joining, **options)
    except TicketPrompt:
        return Go("reconcile")
    run.log("drive", outcome=outcome.value, joining=joining)
    return Go("settle" if outcome is Drive.FINISHED else "reconcile")

def _returned_event(run, now):
    if not record_ticket_return(run, now):
        return Wait("waiting_return_to_event")
    state = getattr((memo := run.memo).port, "hunt_session", None)
    if state and run.race and run.race.certain and now.page == "daily_hunt_hub":
        if now.facts.get("event_kind") != state.event:
            return Wait("waiting_return_to_event")
        if state.ranked:
            memo.result["ranking_recorded"] = now.facts.get("rank_status") == "done"
    if isinstance(memo, CupsRound) and now.page == "daily_cups_hub":
        memo.result["cup_grade"] = memo.grade or now.facts.get("grade")
        before = {g.car: g.done for g in memo.before_goals}
        after = {g.car: g.done for g in now.facts.get("goals") or ()}
        car = memo.selection and (memo.selection.facts.get("vehicle_title") or getattr(memo.selection.candidate, "title", None))
        if car and car in before and car in after and not memo.farming_packs:
            memo.result["cup_win"] = after[car] > before[car]
    decision = returned(run, now)
    if isinstance(memo, ConditionRound) and isinstance(decision, Finish) and decision.result == "round":
        car = (decision.facts.get("selection") or {}).get("vehicle_title") or getattr(getattr(memo.selection, "candidate", None), "title", None)
        after = now.facts.get("cards", ()) if now.page == "condition_event_hub" else ()
        memo.stop_loss.observe_race(car, before_cards=memo.before_cards, after_cards=after,
                                    reward_drop_seen=memo.result.get("reward_drop_seen", False))
        run.log("condition_rewards", zero_reward_streak=memo.stop_loss.zero_reward_streak,
                car=car, blocked=memo.stop_loss.is_blocked(car))
    return decision

def _award(run, now):
    reward_page(run, now)
    return Wait("revealing_rewards") if now.page == "reveal" else RESULTS["receipt"](run, now)

def _award_transition(run, now):
    reward_page(run, now)
    return Go("settle")

_EVENT_RESULTS = dict(RESULTS, solo_result=result("继续", Effect.CONTINUE),
                      triple_offer=lambda run, now: track_triple(run, now, RESULTS["triple_offer"](run, now)))
_EVENT_ALL_MENUS = (*MENUS, "daily_gallery", *_EVENT_HUBS, "daily_event_garage", "loot_garage", "menu")

def _event_purchase(run, now):
    if now.facts.get("reason") != "event_tickets_empty":
        return dismiss_purchase(run, now)
    if (entry := run.race) is not None:
        if entry.phase not in (ARMED, PRESSED) or not run.permit or entry.id != run.start:
            return Press("X", Effect.DISMISS)
        run.saw(REJECTED, code="insufficient_tickets")
    return Press("X", Effect.DISMISS, then="tickets_empty")

_EVENT_INTERRUPTS = dict(INTERRUPTS, server_error=Interrupt(dismiss_server_error, frames=3),
                         purchase=Interrupt(_event_purchase, exits=F({"tickets_empty"}), limit=6))

def _build_daily_event_chart(name: str, hub_page: str, hub_handler: Callable, return_handler: Callable = _returned_event) -> Chart:
    hunt, condition, cups = hub_page == "daily_hunt_hub", hub_page == "condition_event_hub", hub_page == "daily_cups_hub"
    detail = direct_condition_car if condition else _direct_hunt_detail if hunt else press("返回", Effect.BACK)
    hub_exits = {"hunt_scan", "launch", "refill_check", "pass_exit"} if hunt else {"launch", "condition_scan"} if condition else set()
    pages = (hub_page, "daily_gallery", "daily_event_garage", "loot_garage", "receipt", "reveal", "home")
    transitions = solo_transitions(hub_page, "daily_event_garage")
    transitions["daily_gallery"] += ("ended_daily_reward_hub",)
    settle = ("solo_result", "rewards", "triple_offer", "offer", *pages)
    def garage(run, now):
        if not run.memo.hub_seen:
            return Press("返回", Effect.BACK)
        run.carry_sighting(now)
        return Go("choose")
    rewards = dict.fromkeys(("ended_daily_reward_hub", "reveal", "receipt"), at_ended_reward_hub)
    # Only the final start owns a permit. A preflight may still return to the garage.
    preflight = State("check_car", on={"detail": _check_car}, exits=F({"choose", "refill_check", "start"}), effects=F({Effect.BACK}))
    states = {s.name: s for s in (
        gallery_approach(replace(make_navigate_state(
            "approach", "daily.gallery", on_target=_at_gallery,
            extra_on=dict(_EVENT_RESULTS, **rewards, daily_gallery=_at_gallery,
                          **{page: _event_back for page in _EVENT_HUBS if page != hub_page},
                          **{hub_page: go("hub"), "daily_event_garage": press("返回", Effect.BACK),
                             "loot_garage": press("返回", Effect.BACK)}),
            pages=_EVENT_ALL_MENUS, waits=F({"matching", "loading", "race"}),
            exits=F({"hub", "gallery_seek"}), extra_effects=SETTLE_EFFECTS, budget=Budget(180, inputs=48),
        ), probe_pages=("receipt", "reveal", "daily_gallery", *_EVENT_HUBS, "ended_daily_reward_hub", "daily_event_garage", "loot_garage", "home"),
            next_probes=transitions), _TARGETS),
        State("gallery_seek", run=gallery_search(_seek_gallery, _TARGETS), exits=F({"approach"})),
        State("tickets_empty", run=lambda run: Finish("empty", {"reason": "insufficient_tickets"})),
        State("hub", frames=1, poll=.20, single_frame_transition=True, probe_pages=pages, next_probes=transitions,
            on={**rewards, "daily_gallery": go("approach"),
                hub_page: hub_handler, "daily_event_garage": garage, "loot_garage": garage,
                "detail": detail, "menu": _at_hub_menu, "home": _at_hub_menu},
            exits=F({"choose", "approach"} | hub_exits), effects=F({Effect.OPEN, Effect.BACK, Effect.CONTINUE}),
            budget=Budget(85 if hunt else 45, inputs=6), exhausted=Fail(Fault.TRANSIENT, f"{hub_page}_unreadable"),
        ),
        State("choose", run=_choose_event, exits=F({"hub", "check_car", "launch", "refill_check"})),
        preflight, replace(preflight, name="launch", frames=1, single_frame_transition=True),
        State("refill_check", on={"detail": check_detail}, frames=3, exits=F({"refill", "launch"}),
              budget=Budget(25), exhausted=Fail(Fault.HOST, "refill_detail_unconfirmed")),
        State("refill", run=perform_refill, exits=F({"launch"}), budget=Budget(120)),
        State("start", on=dict(detail=lambda r, n: _at_ticketed_detail(r, n, allow_back=False)), exits=F({"drive"}),
              effects=F({Effect.START_RACE, Effect.BACK}), budget=Budget(25, inputs=1),
              exhausted=Fail(Fault.TRANSIENT, "start_not_ready")),
        State("drive", run=_run_drive, exits=F({"settle", "reconcile"})),
        State(
            "settle", on=dict(_EVENT_RESULTS, reveal=_award, receipt=_award, **BUSY, **{p: return_handler for p in _EVENT_ALL_MENUS}),
            exits=F({"reconcile"}), effects=SETTLE_EFFECTS, frames=1, poll=.20,
            single_frame_transition=True, budget=Budget(240, inputs=16), exhausted=Go("reconcile"),
            probe_pages=settle, next_probes=transitions,
        ),
        State("reconcile", probe_pages=settle, on=dict(matching=accepted(), loading=loaded("drive"), race=loaded("drive"), reveal=_award_transition,
                    **{p: _award_transition if p == "receipt" else go("settle") for p in _EVENT_RESULTS}, **{p: return_handler for p in _EVENT_ALL_MENUS}),
              exits=F({"drive", "settle"}), budget=Budget(120), exhausted=Fail(Fault.START_UNKNOWN, "no_evidence_of_a_race"), frames=4),
    )}
    if hunt:
        states["pass_exit"] = State("pass_exit", on={
            "daily_hunt_hub": lambda run, now: Wait("leaving_pass_hunt"),
            "daily_gallery": lambda run, now: Finish("closed", dict(reason="pass_required", car_title=run.memo.car_title)),
        }, budget=Budget(20), exhausted=Fail(Fault.TRANSIENT, "pass_exit_unconfirmed"))
        states["hunt_scan"] = State("hunt_scan", run=scan_hunt, exits=F({"hub"}), budget=Budget(150))
    if condition:
        states["condition_scan"] = State("condition_scan", run=inspect_condition_board, exits=F({"hub"}))
    return Chart(name, "approach", states, _EVENT_INTERRUPTS, reconcile="reconcile", taken="conflict",
                 visits=44 if condition else 24 if cups else 28)

CONDITION_EVENT_CHART = _build_daily_event_chart("daily_condition", "condition_event_hub", at_condition_hub)
HUNT_EVENT_CHART = _build_daily_event_chart("daily_hunt_native", "daily_hunt_hub", at_hunt_hub)
CUPS_EVENT_CHART = _build_daily_event_chart("daily_cups", "daily_cups_hub", at_cups_hub)

class _DailyJob:
    def __init__(self, gateway, clock, port, *, name=None, preview=False, on_settled=None,
                 journal=lambda event, **kw: None, **options):
        from .mode_plugin import ActionIntent
        self.name, self.port, self.preview = name or self.default_name, port, preview
        self.cooling = {}
        options.pop("speed_only_cars", None)
        self.boundary = RoundBoundary(clock, {} if preview else getattr(port, "options", {}))
        self.options = dict(options, preview=preview, on_settled=on_settled, boundary=self.boundary)
        if self.round_type is ConditionRound:
            self.options["stop_loss"] = options.get("stop_loss") or CarTimedStopLoss()
        if self.round_type is CupsRound and options.get("skipped_cars") is None:
            self.options["skipped_cars"] = set()
        intent = ActionIntent("ticket_debit", cost_currency="event_ticket", cost_amount=1)
        self.engine = Engine(self.chart, gateway, clock, preview=preview, intent=intent, journal=journal)
        self.claims = DailyClaims()

    def run(self) -> Outcome:
        session = getattr(self.port, "hunt_session", None)
        if session and (stop := session.end_if_done()):
            return stop
        rotation = getattr(self.port, self.rotation, None) if self.rotation else None
        claims = self.claims
        for _ in range(self.attempts if rotation else 1):
            if not self.engine.ledger.in_flight and (reason := self.boundary.reason()):
                return Outcome("finished", "goal", "done", facts=dict(reason=reason))
            memo = self.round_type(self.port, claims=claims, **self.options)
            with daily_reward_controls(self.port, claims):
                outcome = self.engine.run(self.name, memo)
            self.boundary.record(outcome)
            if outcome.facts.get("reason") == "task_slice_reached":
                return outcome
            if isinstance(memo, ConditionRound):
                outcome = condition_pool_result(outcome, memo.event_identity, self.cooling)
            if not rotation or not rotation.advance(memo, outcome, self.engine.journal):
                break
        else:
            if isinstance(memo, HuntRound):
                return Outcome("failed", "gallery_search_unconfirmed", "approach", Fault.TRANSIENT)
        return rotation.finalize(outcome) if rotation and isinstance(memo, CupsRound) else outcome

class ConditionEventJob(_DailyJob):
    chart, round_type, default_name = CONDITION_EVENT_CHART, ConditionRound, "daily.condition"
    rotation, attempts = "condition_rotation", 16

class HuntEventJob(_DailyJob):
    chart, round_type, default_name = HUNT_EVENT_CHART, HuntRound, "daily.hunt_native"
    rotation, attempts = "hunt_rotation", 16

class CupsEventJob(_DailyJob):
    chart, round_type, default_name = CUPS_EVENT_CHART, CupsRound, "daily.cups"
    rotation, attempts = "cups_rotation", 7

__all__ = [
    "CONDITION_EVENT_CHART", "CUPS_EVENT_CHART", "HUNT_EVENT_CHART", "ConditionEventJob", "CupsEventJob", "HuntEventJob",
    "ConditionEventPort", "CupsEventPort", "HuntEventPort", "ConditionRound", "CupsRound", "HuntRound",
    "at_condition_hub", "at_cups_hub", "at_hunt_hub",
]
