"""Daily event round state, gallery decisions and ticketed start verification."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol
from .car_picker import PickerResult, PickerStatus, canonical_car_key
from .purse import balance_of
from .daily_screen_recognizers import positive_fuel
from ..screen_probe import detail_vehicle, fresh_read
from .menu_evidence import navigation_blocked
from .chart import Fail, Finish, Go, Press, Run, Wait
from .daily_condition_parser import CarTimedStopLoss, ConditionCard, ConditionPlan
from .rank_claim_hub import DailyClaims
from .daily_event_refill import RefillRequest, post_refill_guard
from .evidence import Car, Risk, Sighting
from .gallery_navigation import GalleryRecovery, GallerySweep
from .gateway import Effect
from .loot_cycle_bridge import RoundBoundary
from .hunt_rank_detail import HuntRankDetail
from .mp_flow import Drive, reselect
from .recovery import Fault


_EVENT_HUBS = ("condition_event_hub", "daily_hunt_hub", "daily_cups_hub")
_CLAIM_TARGETS = {"领取结算入口", "预览结算卡"}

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
    direct_origin: tuple | None = None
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
    rejection_sample: tuple | None = None
    boundary: RoundBoundary | None = None

    def reset_approach(self):
        self.rejection_sample = None
        self.hub_seen = False
        self.direct_origin = None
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

def confirmed_ticket_refusal(run, now, entry):
    """Only a verified refusal with unchanged, already insufficient stock can release this start."""
    from .ledger import ARMED, PRESSED
    permit = run.permit
    if (entry.phase not in (ARMED, PRESSED) or entry.id != run.start
            or getattr(permit, "entry", None) is not entry or not permit.used
            or now.facts.get("ticket_panel_verified") is not True or now.page != "purchase"
            or not fresh_read(now) or now.obs.at <= run.idle_until or "X" not in now.read.controls):
        return False
    # Use the armed detail snapshot, not the earlier hub meter. The game can
    # debit the last ticket before loading appears. Never retry that launch.
    before = entry.facts.get("tickets")
    cost, left = entry.facts.get("price"), now.facts.get("tickets")
    return (type(cost) is int and cost in (1, 2) and type(permit.price) is int and permit.price == cost
            and not entry.facts.get("cost_unconfirmed") and not entry.facts.get("zero_ticket_verified")
            and type(before) is int and type(left) is int and 0 <= before == left < cost)


def ticket_shortage(run, now, field="ticket_cost"):
    memo, cost, left = run.memo, now.facts.get(field), now.facts.get("tickets")
    if (getattr(memo.port, "ticket_refiller", None) is not None
            or memo.refill_attempted or type(cost) is not int or cost not in (1, 2)
            or type(left) is not int or not 0 <= left < cost or not getattr(now, "complete", False)
            or not fresh_read(now) or now.facts.get("pulse") or now.facts.get("spend_prompt")
            or now.risk.level > Risk.GLYPH or navigation_blocked(now) or now.facts.get("cost_unconfirmed")
            or now.facts.get("zero_ticket_verified") or getattr(run, "launched", False)
            or getattr(run, "race", None) or getattr(run, "permit", None)):
        return None
    if now.facts.get("pass_locked") or isinstance(memo, CupsRound) and cost != 1:
        return None
    if field == "ticket_cost" and isinstance(memo, HuntRound) and not now.facts.get("car_title"):
        return None
    if field == "price" and (cost != memo.ticket_cost or not memo.hub_seen):
        return None
    run.purse.monitor(now.facts)
    return Finish("empty", dict(reason="tickets_exhausted", tickets=left, ticket_cost=cost))


def picker_shortage(run, picked):
    """Recognize a modal during delegated car selection. Only its physical close is permitted."""
    from .gateway import Verdict

    if (picked.status is PickerStatus.READY or getattr(run.memo.port, "ticket_refiller", None) is not None
            or run.memo.refill_attempted or not run.memo.hub_seen or run.launched or run.race or run.permit):
        return None
    gate = getattr(getattr(run.memo.port, "host", None), "gateway", None)
    last = getattr(getattr(gate, "tracker", None), "last", None)
    if not last or last.page not in ("purchase", "detail") or not fresh_read(last) or last.obs.at <= run.last_input_at:
        return None
    if last.page == "detail":
        return ticket_shortage(run, last, "price")
    if last.facts.get("reason") != "event_tickets_empty" or "X" not in last.read.controls:
        return None
    check = gate.look(force_ocr=True, force_full=True)
    if (check.page == "purchase" and fresh_read(check) and check.obs.seq > last.obs.seq
            and check.facts.get("reason") == "event_tickets_empty"
            and last.read.controls["X"].same(check.read.controls.get("X"))
            and gate.press("X", Effect.DISMISS).verdict is Verdict.SENT):
        return Finish("empty", dict(reason="tickets_exhausted"))


def _at_ticketed_detail(run: Run, now: Any, *, allow_back=True) -> Any:
    memo, facts = run.memo, now.facts
    if empty := ticket_shortage(run, now, "price"):
        return empty
    if not memo.hub_seen or not memo.event_identity:
        return Fail(Fault.LOST, "event_identity_unconfirmed")
    picked = memo.selection
    if picked is None and getattr(memo, "reselected", False):
        return Wait("returning_to_garage")
    balance = run.purse.monitor(facts)
    if memo.refill_attempted and (veto := post_refill_guard(run, now)):
        return veto
    previous, memo.rejection_sample = memo.rejection_sample, None
    fuel = facts.get("fuel")
    if (type(fuel) is int and fuel == 0 or facts.get("blocked")) and facts.get("touchdrive") is not False:
        name = picked and (picked.facts.get("vehicle_title") or getattr(picked.candidate, "title", None))
        if (allow_back and name and run.permit is None and not run.launched and run.race is None and memo.bounces < 3
                and now.risk.level == Risk.CLEAR and not navigation_blocked(now) and now.spec and not now.spec.hazard
                and now.complete and not now.obs.ocr_reused and "返回" in now.read.controls):
            reason = facts.get("blocked") or "no_fuel"
            if facts.get("spend_prompt") or str(reason).startswith(("currency_guard:", "spend_prompt")):
                return Fail(Fault.SPENDING, "detail_spend_risk")
            if (now.raw.level != Risk.CLEAR or now.read.provisional or now.obs.reused_from is not None
                    or facts.get("cost_unconfirmed")):
                return Wait("confirm_car_unavailable")
            identity = (name, reason, Car.of(facts), facts.get("vehicle_id"), facts.get("vehicle_title"))
            if previous != (now.obs.seq - 1, identity) or run.streak < 2:
                memo.rejection_sample = now.obs.seq, identity
                return Wait("confirm_car_unavailable")

            def rejected(_facts, sent):
                if not sent:
                    return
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
    if isinstance(memo, ConditionRound) and memo.ticket_cost is not None and price != memo.ticket_cost:
        return Fail(Fault.SPENDING, "condition_ticket_cost_changed")
    if (facts.get("zero_ticket_verified") or (tickets is not None or not isinstance(memo, ConditionRound))
            and (type(tickets) is not int or not price <= tickets <= 10)):
        return Wait("ticket_count_unconfirmed")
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
    if sel_facts.get("direct_detail") and not direct_matches(run, now, sel_facts):
        return Wait("direct_identity_unconfirmed")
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


def _open_garage(run, controls):
    if "选车" not in controls or run.inputs > 0 and run.watched < 2.2:
        return Wait("event_hub_unready" if "选车" not in controls else "waiting_cups_garage")
    if isinstance(run.memo, CupsRound):
        return open_bound_garage(run.memo)
    run.memo.hub_seen = True
    return Press("选车", Effect.OPEN)


def open_bound_garage(memo):
    """Only a dispatched, rechecked hub action can introduce a direct detail."""
    memo.direct_origin = None
    memo.hub_seen = True
    def dispatched(facts, sent):
        identity = facts.get("grade" if isinstance(memo, CupsRound) else "car_title")
        cost, left = facts.get("ticket_cost"), facts.get("tickets")
        if (sent and identity and identity == memo.event_identity and type(cost) is int
                and cost == memo.ticket_cost and type(left) is int and left == memo.tickets_before
                and cost <= left <= 10 and not facts.get("pass_locked") and not memo.refill_request):
            memo.direct_origin = identity, cost, left, balance_of(facts)
    return Press("选车", Effect.OPEN, on_dispatch=dispatched)


def direct_matches(run, now, previous=None):
    memo, facts = run.memo, now.facts
    if not memo.direct_origin or not memo.hub_seen or not now.read or not fresh_read(now):
        return None
    identity, cost, before, wallet = memo.direct_origin
    car, price, tickets = Car.of(facts), facts.get("price"), facts.get("tickets")
    if (run.launched or run.permit or run.race or now.page != "detail" or navigation_blocked(now)
            or now.obs.at <= run.last_input_at or facts.get("pulse") or now.spec and (now.spec.hazard or now.spec.modal)
            or now.raw.level != Risk.CLEAR or now.risk.level != Risk.CLEAR
            or identity != memo.event_identity or type(price) is not int or price != cost
            or type(tickets) is not int or not before <= tickets <= min(10, before+1)
            or wallet and balance_of(facts) != wallet or facts.get("zero_ticket_verified")
            or facts.get("spend_prompt") or facts.get("cost_unconfirmed") or facts.get("blocked")
            or not facts.get("playable") or facts.get("touchdrive") is not True
            or "票券发车" not in now.read.controls or type(car.score) is not int or car.score <= 0
            or not positive_fuel(car.fuel, car.tank)):
        return None
    opts = getattr(memo.port, "options", {}) or {}
    if opts.get("car_order") or opts.get("car_slot_spec"):
        return None
    info = detail_vehicle(now.obs, dict(enumerate(getattr(memo.port, "_vehicles", ()))))
    if not info or not info.get("id") or not info.get("title"):
        return None
    title = info["title"]
    if (title in memo.rejected or canonical_car_key(title) in getattr(memo.port, "_drained", ())
            or facts.get("vehicle_id", info["id"]) != info["id"] or facts.get("vehicle_title", title) != title):
        return None
    if isinstance(memo, CupsRound):
        if (identity != memo.grade or info.get("class") != identity or price != 1
                or memo.pending_cars != (title,) or title in memo.skipped_cars):
            return None
    elif isinstance(memo, HuntRound):
        state = getattr(memo.port, "hunt_session", None)
        if (not state or state.ranked or state.title != identity or not state.plan or state.plan.stop
                or tuple(state.plan.priority_cars) != (title,) or not state.plan.accepts(title, car.score)):
            return None
    else:
        return None
    proof = dict(vehicle_title=title, vehicle_id=info["id"], score=car.score, direct_detail=True)
    return proof if previous is None or previous == proof else None


def direct_bound_car(run, now):
    memo = run.memo
    if empty := ticket_shortage(run, now, "price"):
        return empty
    if memo.direct_origin and run.streak < 2:
        return Wait("direct_detail_settling")
    if not (proof := direct_matches(run, now)):
        return Press("返回", Effect.BACK)
    memo.selection = PickerResult(PickerStatus.READY, "direct_detail", car=Car.of(now.facts), facts=proof)
    memo.port._last_car_facts = dict(proof)
    if isinstance(memo, HuntRound):
        memo.port.hunt_session.after_pick(memo.selection)
    run.carry_sighting(now)
    return Go("launch")
