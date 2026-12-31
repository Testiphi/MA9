"""Daily event round state, gallery decisions and ticketed start verification."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol
from .car_picker import PickerResult
from ..screen_probe import detail_vehicle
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
