"""Zero-ticket daily.loot. Only launch may start a race."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import re
from typing import Any, Callable, Mapping, Protocol

from .car_picker import PickerResult, PickerStatus, canonical_car_key
from .chart import Budget, Chart, Engine, Fail, Finish, Go, Interrupt, Outcome, Press, Run, State, Wait
from .evidence import Car, Control, Risk, Sighting, assess_risk
from .gallery_navigation import GalleryRecovery, gallery_approach, gallery_search, hub_home
from .gallery_semantics import next_preview, retry_unchanged_preview
from .gateway import Effect, Gateway, Stopped
from .loot_cycle_bridge import RoundBoundary
from .loot_ticket_policy import TICKETS_PER_RACE, conflicting_cost, dismiss_loot_purchase, gallery_entry, start_barrier
from .mp_flow import (
    BUSY, INTERRUPTS, MENUS, RESULTS, SETTLE_EFFECTS, Drive, accepted, dismiss_server_error,
    entered, go, loaded, press, result, returned,
)
from .nav import make_navigate_state
from .solo_finish import track_triple
from .recovery import Fault, FaultError

F = frozenset
_APPROACH_BUDGET = Budget(360, inputs=40)
_MAX_SWEEPS = 16
_TARGETS = {"战利品入口", "战利品卡片"}


@contextmanager
def reward_notice_controls(catalog):
    """Resolve only the generic overlay conflict on a verified free challenge notice."""
    pages = catalog.pages
    purchase, notice = pages.get("purchase"), pages.get("notice")
    if not purchase or not notice:
        yield
        return

    def read(obs):
        hit = purchase.read(obs)
        if (not hit or hit.controls or hit.facts.get("reason") != "unresolved_spend_overlay"
                or not obs.complete or obs.ocr_reused or obs.reused_from is not None
                or "仍然挑战" not in obs.text or "没有更多" not in obs.text):
            return hit
        # The notice reader checks modal geometry, prices and the actual challenge contact.
        proof = notice.read(obs)
        if (proof and not proof.provisional and proof.facts.get("kind") == "no_more_rewards"
                and "仍然挑战" in proof.controls):
            risk = assess_risk(obs.rows, obs.frame)
            close = proof.controls.get("关闭")
            if risk.level == Risk.CLEAR or (risk.words == ("取消",) and close and close.label == "取消"):
                return None
        return hit

    try:
        pages["purchase"] = replace(purchase, read=read)
        yield
    finally:
        pages["purchase"] = purchase


class LootPort(Protocol):
    event_context_verified: bool

    def seek_gallery(self) -> bool: ...
    def choose(self, run: Run) -> PickerResult: ...
    def drive(self, entered: Callable[[], None], *, joining: bool) -> Drive: ...
    def on_settled(self, facts: Mapping[str, Any]) -> None: ...


@dataclass
class LootRound:
    port: LootPort
    preview: bool = False
    before_launch: Callable[..., str | None] | None = None
    on_settled: Callable[[Mapping[str, Any]], None] | None = None
    garage_request_input: int | None = None  # Input count before the first attempt to open the garage.
    garage_arrival: Sighting | None = None  # Discovery only. The picker must recheck before tapping.
    legacy_hub_entry: bool = False
    auto_claim_dispatched: bool = False
    auto_claim_attempts: int = 0
    auto_claim_at: float = float("-inf")
    auto_claim_reward_seen: bool = False
    auto_claim_done: bool = False
    reveal_sample: tuple[int, Control] | None = None
    reveal_attempts: int = 0
    reveal_at: float = float("-inf")
    gallery_sweeps: int = 0
    mid_right_entry: bool = False
    recovery: GalleryRecovery = field(default_factory=GalleryRecovery)
    leaving_club: bool = False
    solo_at: float | None = None
    gallery_since: float | None = None
    preview_requested: bool = False
    preview_target: Control | None = None
    entry_attempts: int = 0
    claim_attempts: int = 0
    inspected: list = field(default_factory=list)
    preview_uncertain: bool = False
    preview_retries: int = 0
    preview_uncertain_at: float | None = None
    selection: PickerResult | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    driven: bool = False
    _awards: set[tuple[int, int]] = field(default_factory=set)
    _unconfirmed: set[tuple[int, int]] = field(default_factory=set)
    boundary: RoundBoundary | None = None

    @property
    def has_remaining_goal(self):
        return not self.preview and getattr(self.port, "options", {}).get("credit_sink_mode") is True

    def reset_approach(self):
        self.garage_request_input = self.garage_arrival = self.gallery_since = None
        self.legacy_hub_entry = self.leaving_club = self.mid_right_entry = False
        self.solo_at = self.preview_target = self.preview_uncertain_at = None
        self.preview_requested = self.preview_uncertain = False
        self.entry_attempts = self.preview_retries = 0
        self.inspected.clear()
        if getattr(self.port, "event_context_verified", None) is True:
            self.port.event_context_verified = False

    @property
    def awards_uncertain(self) -> bool:
        return bool(self._unconfirmed - self._awards)

    @property
    def passive_awards(self) -> tuple[int, int]:
        return sum(row[0] for row in self._awards), sum(row[1] for row in self._awards)

    def record_award(self, facts: Mapping[str, Any], sent: bool) -> None:
        blue, coins = facts.get("passive_blue"), facts.get("passive_coins")
        if type(blue) is int and type(coins) is int and blue >= 0 and coins >= 0:
            # A lingering receipt may acknowledge the same button twice. Never count it twice.
            (self._awards if sent else self._unconfirmed).add((blue, coins))
            self.result["passive_awards"] = list(self.passive_awards)


def at_daily_gallery(run: Run, now) -> Any:
    memo = getattr(run, "memo", None)
    if isinstance(memo, LootRound) and hasattr(run, "clock"):
        at = run.clock.monotonic()
        if memo.gallery_since is None:
            memo.gallery_since = at
        elif at - memo.gallery_since > _APPROACH_BUDGET.seconds:
            return Fail(Fault.HOST, "loot_selection_unconfirmed")
    controls = now.read.controls if now.read is not None else {}
    facts = getattr(now, "facts", None) or {}
    if isinstance(memo, LootRound) and getattr(now, "page", None) == "daily_gallery":
        if "战利品卡片" not in controls and not facts.get("loot_selected"):
            text = getattr(getattr(now, "obs", None), "text", "")
            if facts.get("cup_cards") or re.search(r"寻车|[DCBAS]级杯|热带天堂|金币赛", text):
                memo.mid_right_entry = True
        revealed, memo.reveal_attempts, memo.reveal_sample = memo.reveal_attempts, 0, None
        if revealed and run.inputs + 4 > _APPROACH_BUDGET.inputs:
            return Go("approach")
    if "blue_tokens" in facts or "coins" in facts:
        run.purse.read(facts)
    if "关闭引导" in controls:
        return Press("关闭引导", Effect.DISMISS)
    expired = facts.get("entry_state") == "expired"
    card = controls.get("战利品卡片")
    if isinstance(memo, LootRound):
        memo.leaving_club, memo.solo_at = False, None
        if ("战利品入口" in controls or facts.get("loot_selected")
                or (expired and (not card or card != memo.preview_target))):
            memo.preview_requested = memo.preview_uncertain = False
            memo.preview_target = memo.preview_uncertain_at = None
            memo.preview_retries = 0
    if expired and not card:
        return Go("gallery_seek")
    if "战利品入口" in controls and not expired:
        return gallery_entry(memo, controls["战利品入口"].label, facts.get("entry_state"))
    if facts.get("loot_selected"):
        return Wait("waiting_for_loot_title") if run.streak < 2 else Go("gallery_seek")
    if getattr(memo, "preview_uncertain", False):
        at = run.clock.monotonic()
        if memo.preview_uncertain_at is None:
            memo.preview_uncertain_at = at
        if run.streak < 3 and at - memo.preview_uncertain_at < 3.0:
            return Wait("waiting_for_loot_title")
        if memo.preview_retries >= 2:
            return Fail(Fault.HOST, "loot_selection_unconfirmed")
        memo.preview_retries += 1
        memo.preview_uncertain = memo.preview_requested = False
        memo.preview_uncertain_at = None
    requested = getattr(run.memo, "preview_requested", False)
    if requested and not retry_unchanged_preview(run, now, card):
        if run.watched >= 9 and run.streak >= 3:
            return Fail(Fault.HOST, "loot_selection_unconfirmed")
        return Wait("waiting_for_loot_title")
    if card:
        def selected(_facts, sent):
            if requested:
                run.memo.preview_retries += 1
            run.memo.preview_requested, run.memo.preview_target = True, card
            # Once an acknowledged tap has been retried, wait for entry even if that retry is uncertain.
            run.memo.preview_uncertain = not sent and not requested
            run.memo.preview_uncertain_at = run.clock.monotonic() if run.memo.preview_uncertain else None
        return Press("战利品卡片", Effect.OPEN, on_dispatch=selected)
    if run.inputs and run.clock.monotonic() - run.last_input_at < 1.5:
        return Wait("gallery_settling")
    if getattr(getattr(memo, "port", None), "searching_art", False) is True:
        return Go("gallery_seek") if run.streak >= 2 else Wait("gallery_settling")
    if (sweep := getattr(getattr(memo, "port", None), "_sweep", None)) and sweep.preview_slots:
        choices = {k: c for k, c in controls.items() if k.startswith("预览赛事卡") and sweep.can_preview(c.point[0], k)}
        if not choices:
            return Go("gallery_seek")
        now = replace(now, read=replace(now.read, controls=choices))
    if preview := next_preview(run, now):
        name, remember = preview
        def dispatched(facts, sent):
            if sweep:
                sweep.preview_slots.append((controls[name].point[0], name))
            remember(facts, sent)
        return Press(name, Effect.OPEN, on_dispatch=dispatched)
    return Go("gallery_seek") if run.streak >= 3 else Wait("gallery_settling")


def seek_gallery(run: Run) -> Any:
    memo: LootRound = run.memo
    sweep = getattr(memo.port, "_sweep", None)
    if not memo.gallery_sweeps and sweep is not None and not sweep.edges and getattr(sweep, "directed", False) is not True:
        sweep.direction = -1 if memo.mid_right_entry else 1
    memo.gallery_sweeps += 1
    if memo.gallery_sweeps > _MAX_SWEEPS:
        return Fail(Fault.TRANSIENT, "gallery_search_unconfirmed")
    if not memo.port.seek_gallery():
        error = getattr(memo.port, "last_error_facts", None) or {}
        blocked = error.get("phase")
        if blocked == "gallery_uncertain" and (error.get("consecutive", 0) >= 3 or memo.gallery_sweeps >= 10):
            return Fail(Fault.HOST, blocked)
        if blocked in ("gallery_left", "gallery_uncertain"):
            return Go("approach")
        if blocked in ("gallery_risk", "gallery_input_unconfirmed"):
            return Fail(Fault.HOST, blocked)
        if getattr(sweep, "unconfirmed", False) is True:
            return Fail(Fault.TRANSIENT, "gallery_search_unconfirmed")
        return Fail(Fault.TRANSIENT, "loot_card_not_found")
    return Go("approach")


def at_loot_approach_hub(run: Run, now) -> Any:
    controls = now.read.controls if now.read else {}
    if now.facts.get("reward_tabs") or ("选车" in controls and not now.facts.get("cost_unconfirmed")):
        return at_loot_hub(run, now)
    return Go("hub")


def at_loot_approach_menu(base_handler):
    def handle(run: Run, now):
        if run.memo.garage_request_input is not None:
            return Wait("entering_loot_garage")
        if (run.memo.gallery_since is not None or now.facts.get("subpage") == "daily.gallery") and run.streak < 3:
            return Wait("confirm_left_gallery")
        return base_handler(run, now)

    return handle


def at_loot_hub(run: Run, now) -> Any:
    if now.facts.get("cost_unconfirmed") or conflicting_cost(now.facts):
        return Fail(Fault.HOST, "loot_ticket_not_free") if run.streak >= 3 else Wait("verify_loot_cost")
    if now.facts.get("reward_tabs"):
        if run.memo.solo_at is None and "单人奖励" in now.read.controls:
            def switched(_facts, _sent):
                run.memo.solo_at = run.clock.monotonic()
            return Press("单人奖励", Effect.OPEN, on_dispatch=switched)
        if (run.memo.solo_at is None or now.obs.at - run.memo.solo_at < 2.2 or run.streak < 2
                or run.memo.leaving_club or "返回" not in now.read.controls):
            return Wait("leaving_expired_club")
        def leaving(_facts, _sent):
            run.memo.leaving_club = True
        # The observed gallery relocates hub to approach after the back transition.
        return Press("返回", Effect.BACK, on_dispatch=leaving)
    run.purse.monitor(now.facts)
    controls = now.read.controls if now.read else {}
    # A slow recognizer may finish long after a pre-transition capture.
    captured_at = getattr(getattr(now, "obs", None), "at", run.clock.monotonic())
    if "选车" in controls:
        port = run.memo.port
        if port is not None and now.facts.get("ticket_cost") == TICKETS_PER_RACE:
            port.event_context_verified = True
        run.memo.auto_claim_done = True
        # A HOLD leaves inputs unchanged. SENT and UNSURE can both open the garage
        # while OCR is still reading the old hub, so only retry on a later stable hub.
        previous = run.memo.garage_request_input
        retry = previous is not None and run.inputs > previous
        elapsed = captured_at - run.last_input_at
        if run.inputs and (elapsed < 2.2 or (retry and (elapsed < 10.0 or run.streak < 3))):
            return Wait("waiting_loot_garage")
        if previous is None:
            run.memo.garage_request_input = run.inputs
        # Older ports expose only a semantic play control. Never carry it into another round.
        run.memo.legacy_hub_entry = ("ticket_cost" not in now.facts and getattr(now, "page", None) == "loot_hub"
                                     and getattr(controls["选车"], "label", None) == "比赛")
        return Press("选车", Effect.OPEN)
    if "自动领取" in controls:
        memo = run.memo
        if memo.auto_claim_dispatched:
            if memo.auto_claim_reward_seen:
                if (captured_at - run.last_input_at) < 3.0 or run.streak < 3:
                    return Wait("waiting_loot_play_after_claim")
                return Fail(Fault.HOST, "loot_auto_claim_not_cleared")
            retry = memo.auto_claim_attempts < 2
            if (captured_at - memo.auto_claim_at) < (5.0 if retry else 8.0) or run.streak < 3:
                return Wait("waiting_loot_auto_claim")
            if not retry:
                return Fail(Fault.TRANSIENT, "loot_auto_claim_no_progress")
        elif run.inputs > 0 and (captured_at - run.last_input_at) < 2.2:
            return Wait("waiting_loot_auto_claim")

        def _claimed(_facts, _sent):
            memo.auto_claim_dispatched = True
            memo.auto_claim_attempts += 1
            memo.auto_claim_at = run.clock.monotonic()

        return Press("自动领取", Effect.CONTINUE, on_dispatch=_claimed)
    return Wait("loot_hub_button_unready")


def at_loot_reveal(run: Run, now: Sighting) -> Any:
    memo = run.memo
    if memo.auto_claim_dispatched and not memo.auto_claim_done:
        memo.auto_claim_reward_seen = True
    previous, memo.reveal_sample = memo.reveal_sample, None
    button = now.read.controls.get("跳过")
    if (not button or not now.complete or now.read.provisional or now.obs.ocr_reused
            or now.obs.reused_from is not None or now.risk.level != Risk.CLEAR
            or button.label not in ("点击任意位置跳过", "点击任意位置继续", "点按任意位置继续")):
        return Wait("reveal")
    memo.reveal_sample = (now.obs.seq, button)
    if (not previous or previous[0] + 1 != now.obs.seq or not button.same(previous[1])
            or run.watched < 1.1 or now.obs.at - run.last_input_at < 1.6 or now.obs.at - memo.reveal_at < 1.6):
        return Wait("loot_reveal_settling")
    if memo.reveal_attempts >= 2:
        return Fail(Fault.TRANSIENT, "loot_reveal_no_progress")

    def dispatched(_facts, _sent):
        memo.reveal_sample = None
        memo.reveal_attempts += 1
        memo.reveal_at = run.clock.monotonic()

    return Press("跳过", Effect.CONTINUE, on_dispatch=dispatched)


def at_hub_receipt(run: Run, now) -> Any:
    """Acknowledge one or more sequential reward summary cards opened by ``自动领取``."""
    memo = run.memo
    if memo.auto_claim_dispatched:
        memo.auto_claim_reward_seen = True
    captured_at = getattr(getattr(now, "obs", None), "at", run.clock.monotonic())
    if run.inputs > 0 and (captured_at - run.last_input_at) < 1.2:
        return Wait("waiting_receipt_next")
    return Press("继续", Effect.CONTINUE)


def at_hub_menu(run: Run, now) -> Any:
    if now.page == "home":
        return hub_home(run, now)
    if run.memo.garage_request_input is not None:
        return Wait("entering_loot_garage")
    if run.memo.auto_claim_dispatched and not run.memo.auto_claim_done:
        captured_at = getattr(getattr(now, "obs", None), "at", run.clock.monotonic())
        obs_text = getattr(getattr(now, "obs", None), "text", "")
        same_or_toast = any(k in obs_text for k in ("每日车辆战利品", "红币", "额外图纸"))
        if (captured_at - run.last_input_at) < 10.0 or (same_or_toast and run.watched < 12.0):
            return Wait("returning_to_loot_hub")
    return Press("返回", Effect.BACK)


def _await_loot_hub(run: Run, now) -> Any:
    if run.memo.claim_attempts and now.facts.get("entry_state") == "enter_ready" and run.streak >= 2:
        return Go("approach")
    if run.watched < 10 or run.streak < 3:
        return Wait("entering_loot_hub")
    return Go("approach")


def arrived_at_garage(run: Run, now: Sighting) -> Go | Press:
    verified = getattr(run.memo.port, "event_context_verified", None)
    if verified is not True and (verified is False or not run.memo.legacy_hub_entry):
        return Press("返回", Effect.BACK)
    run.memo.garage_arrival = now
    return Go("choose")


def choose_loot(run: Run) -> Any:
    began = run.clock.monotonic() if isinstance(run, Run) else None
    try:
        picked = run.memo.selection = run.memo.port.choose(run)
    finally:
        run.memo.garage_arrival = None
    score = picked.car.score if picked.car is not None else (
        picked.candidate.score if picked.candidate is not None else None
    )
    model = canonical_car_key(picked.facts.get("vehicle_title") or picked.facts.get("vehicle_id"))
    if began is not None:
        run.log("stage_result", stage="business", page="loot_garage", method="ocr",
                confirmed=picked.status is PickerStatus.READY, elapsed_ms=round((run.clock.monotonic()-began)*1000))
    from .car_picker.picker import picker_diagnostics
    run.log("choice", choice=picked.status.value, **picker_diagnostics(picked.reason, picked.facts.get("picker_counts")), score=score,
            model=model if model in ("ktm", "leaf", "ds", "zl1") else "other",
            fuel=picked.car.fuel if picked.car else None, capacity=picked.car.tank if picked.car else None)
    if picked.status is PickerStatus.READY:
        if isinstance(run, Run) and picked.detail_sighting is not None:
            run.carry_sighting(picked.detail_sighting)
        return Go("launch")
    if picked.status is PickerStatus.EMPTY:
        return Finish("empty", dict(picked.facts, reason=picked.reason or "no_car_with_fuel"))
    if picked.fault is Fault.TRANSIENT and (picked.reason.startswith("detail_not_confirmed:page=detail,")
                                            or picked.reason == "detail_identity_mismatch"):
        return Fail(Fault.HOST, "loot_detail_unconfirmed")
    if picked.reason in ("uncertain_cards_seen", "scan_not_at_end", "max_swipes_exceeded"):
        return Fail(Fault.TRANSIENT, picked.reason)
    return Fail(picked.fault, "choice:" + (picked.reason or "picker_unsure"))


def at_loot_detail(run: Run, now) -> Any:
    """Treat vehicle statistics as telemetry. A free launch still needs fresh control evidence."""
    memo: LootRound = run.memo
    facts = now.facts
    picked = memo.selection
    balance = run.purse.monitor(facts)
    if isinstance(run, Run):
        run.log("loot_start_check", zero_ticket=facts.get("zero_ticket_verified") is True,
                figures_read=bool(facts.get("figures")), fuel_read=type(facts.get("fuel")) is int,
                td_on=facts.get("touchdrive") is True,
                playable=facts.get("playable") is True, ready=balance is not None,
                blue_read=type(facts.get("blue_tokens")) is int, coins_read=type(facts.get("coins")) is int,
                samples=run.purse.samples, rechecked=bool(facts.get("wallet_rechecked")))
    if barrier := start_barrier(facts):
        return barrier
    if (type(facts.get("fuel")) is not int or facts["fuel"] < 1
            or (not memo.preview and facts.get("touchdrive") is not True)):
        return Fail(Fault.HOST, "car_not_ready")
    chosen = picked.car if picked is not None else None
    car = Car.of(facts)
    if chosen is None:
        return Fail(Fault.HOST, "chosen_car_not_identified")
    if facts.get("playable") is not True:
        return Wait("start_not_lit")
    score = car.score or chosen.score or picked.facts.get("score")
    memo.detail = dict(facts)
    sel_facts = dict(picked.facts) if picked is not None else {}
    if memo.preview:
        return Finish("preview", dict(facts, selection=sel_facts, balance=balance, car_score=score))
    # Garage inspection can cross the deadline. Yield before reserving a cycle start.
    if memo.boundary and (reason := memo.boundary.reason()):
        return Finish("goal", dict(reason=reason))
    check_routes = getattr(memo.port, "preflight_routes", None)
    if check_routes is not None and not check_routes():
        return Fail(Fault.HOST, "route_missing")
    if memo.before_launch is not None:
        if veto := memo.before_launch({}, picked, facts, balance):
            return Finish("cycle_withheld", dict(facts, phase=veto))
    return Press("发车", Effect.START_RACE, then="drive", facts=dict(
        before=balance, car=car.or_else(chosen), score=score, price=TICKETS_PER_RACE,
        zero_ticket_verified=True, vehicle_title=sel_facts.get("vehicle_title")))


def drive_loot(run: Run) -> Any:
    joining = run.permit is None or run.memo.driven
    if not run.memo.driven:
        run.memo.reveal_attempts = 0
    run.memo.driven = True
    outcome = run.memo.port.drive(lambda: entered(run), joining=joining)
    run.log("drive", outcome=outcome.value, joining=joining)
    return Go("settle" if outcome is Drive.FINISHED else "reconcile")


def loot_receipt(run: Run, now) -> Press:
    """Only an acknowledged continuation on the final verified frame can explain wallet growth."""
    return Press("继续", Effect.CONTINUE, on_dispatch=run.memo.record_award if run.race else None)


def _loot_offer(run, now):
    base = now.facts.get("coins_earned")
    if (run.race and not run.memo.result.get("free_triple") and type(base) is int and 0 < base <= 20_000
            and not now.facts.get("fading") and now.facts.get("triple_coins") == 3 * base):
        run.memo.result["offer_base"] = base
    return track_triple(run, now, RESULTS["triple_offer"](run, now))

_LOOT_RESULTS = dict(RESULTS, triple_offer=_loot_offer, solo_result=result("继续", Effect.CONTINUE), receipt=loot_receipt)
_LOOT_ALL_MENUS = _LOOT_RETURN_MENUS = (*MENUS, "daily_gallery", "loot_hub", "loot_garage", "menu")
_LOOT_PAGES = ("loot_hub", "daily_gallery", "loot_garage", "receipt", "reveal", "home")
_LOOT_SETTLE = ("solo_result", "rewards", "triple_offer", "offer", "loot_hub")


def solo_transitions(hub, garage):
    garages = (garage,) if garage == "loot_garage" else (garage, "loot_garage")
    back = (hub, "receipt", "reveal", "home", "daily_gallery", garage)
    return {"home": ("daily_gallery", hub), "daily_gallery": (hub, "daily_gallery"),
            hub: (*garages, hub), "solo_result": ("rewards", "triple_offer", "offer", *back),
            "rewards": ("triple_offer", "offer", *back), "offer": back, "triple_offer": back,
            "receipt": back, "reveal": back}


_LOOT_NEXT = solo_transitions("loot_hub", "loot_garage")


def _loot_approach() -> State:
    state = make_navigate_state(
        "approach", "daily.loot_hub", on_target=go("hub"),
        extra_on=dict(_LOOT_RESULTS, reveal=at_loot_reveal, daily_gallery=at_daily_gallery,
                      loot_hub=at_loot_approach_hub, loot_garage=arrived_at_garage,
                      detail=press("返回", Effect.BACK)),
        pages=_LOOT_ALL_MENUS, waits=F({"matching", "loading", "race"}),
        exits=F({"hub", "gallery_seek", "choose", "entry_wait", "approach"}),
        extra_effects=SETTLE_EFFECTS, budget=_APPROACH_BUDGET,
    )
    def guarded(handler):
        def handle(run, now):
            if run.streak >= state.frames:
                return handler(run, now)
            if (now.page == "loot_hub" and not run.launched and not run.permit and now.complete
                    and not now.obs.ocr_reused and now.obs.reused_from is None and not now.read.provisional
                    and now.spec and not now.spec.modal and not now.spec.hazard
                    and now.raw.level == now.risk.level == Risk.CLEAR and not now.facts.get("reward_tabs")
                    and not now.facts.get("cost_unconfirmed") and not conflicting_cost(now.facts)
                    and now.facts.get("ticket_cost") == TICKETS_PER_RACE and "选车" in now.read.controls):
                return Go("hub")
            return Wait("confirm_loot_approach")
        return handle

    handlers = dict(state.on, menu=at_loot_approach_menu(state.on["menu"]))
    return replace(state, on={key: guarded(fn) for key, fn in handlers.items()}, frames=1,
                   single_frame_transition=True, probe_pages=_LOOT_PAGES, next_probes=_LOOT_NEXT)


LOOT_STATES = {
    s.name: s for s in (
        gallery_approach(_loot_approach(), _TARGETS),
        State("gallery_seek", run=gallery_search(seek_gallery, _TARGETS), exits=F({"approach"})),
        State(
            "entry_wait", frames=1, poll=.20, single_frame_transition=True, probe_pages=_LOOT_PAGES,
            on=dict(loot_hub=go("hub"), daily_gallery=_await_loot_hub, reveal=at_loot_reveal, receipt=at_hub_receipt),
            waits=F({"menu"}), exits=F({"hub", "approach"}), effects=F({Effect.CONTINUE}),
            budget=Budget(45), exhausted=Fail(Fault.HOST, "loot_entry_unconfirmed"),
        ),
        State(
            "hub", frames=1, poll=.20, single_frame_transition=True,
            on=dict(loot_hub=at_loot_hub, loot_garage=arrived_at_garage, reveal=at_loot_reveal,
                    receipt=at_hub_receipt, detail=press("返回", Effect.BACK), menu=at_hub_menu, home=at_hub_menu),
            exits=F({"choose", "approach"}), effects=F({Effect.OPEN, Effect.BACK, Effect.CONTINUE}),
            budget=Budget(90, inputs=12), exhausted=Fail(Fault.TRANSIENT, "loot_hub_unreadable"),
            probe_pages=_LOOT_PAGES, next_probes=_LOOT_NEXT,
        ),
        State("choose", run=choose_loot, exits=F({"launch"})),
        State("launch", on=dict(detail=at_loot_detail), exits=F({"drive"}),
              effects=F({Effect.START_RACE, Effect.BACK}), budget=Budget(25, inputs=1),
              exhausted=Fail(Fault.HOST, "start_not_ready")),
        State("drive", run=drive_loot, exits=F({"settle", "reconcile"})),
        State(
            "settle", on=dict(_LOOT_RESULTS, reveal=at_loot_reveal, **BUSY, **{p: returned for p in _LOOT_RETURN_MENUS}),
            exits=F({"reconcile"}), effects=SETTLE_EFFECTS, exhausted=Go("reconcile"),
            frames=1, poll=.20, single_frame_transition=True, budget=Budget(240, inputs=16),
            probe_pages=_LOOT_SETTLE, next_probes=_LOOT_NEXT,
        ),
        State(
            "reconcile", probe_pages=_LOOT_SETTLE,
            on=dict(matching=accepted(), loading=loaded("drive"), race=loaded("drive"), reveal=go("settle"),
                    **{p: go("settle") for p in _LOOT_RESULTS}, **{p: returned for p in _LOOT_RETURN_MENUS}),
            exits=F({"drive", "settle"}), budget=Budget(120), frames=4,
            exhausted=Fail(Fault.START_UNKNOWN, "no_evidence_of_a_race"),
        ),
    )
}

LOOT_INTERRUPTS = dict(INTERRUPTS, server_error=Interrupt(dismiss_server_error, frames=3),
                       purchase=Interrupt(dismiss_loot_purchase, limit=6))

LOOT_CHART = Chart("daily_loot", "approach", LOOT_STATES, LOOT_INTERRUPTS,
                   reconcile="reconcile", taken="conflict", visits=24)


class LootJob:
    """Native transactional job for ``daily.loot``."""

    def __init__(
        self, gateway: Gateway, clock: Any, port: LootPort, *,
        name: str = "daily.loot",
        preview: bool = False,
        before_launch: Callable[..., str | None] | None = None,
        on_settled: Callable[[Mapping[str, Any]], None] | None = None,
        intent: Any = None,
        journal: Callable[..., Any] = lambda event, **fields: None,
    ):
        from .mode_plugin import ActionIntent

        self.name, self.port, self.preview = name, port, preview
        self.boundary = RoundBoundary(clock, {} if preview else getattr(port, "options", {}), loot=True)
        if getattr(port, "event_context_verified", None) is True:
            port.event_context_verified = False
        self.before_launch = before_launch
        self.on_settled = on_settled
        self.uncredited: dict[str, Any] = {}
        eff_intent = ActionIntent("race_start") if intent is None else intent
        self.engine = Engine(LOOT_CHART, gateway, clock, preview=preview, intent=eff_intent, journal=journal)

    def run(self) -> Outcome:
        from .loot_pages import LootDetailCatalog

        if not self.engine.ledger.in_flight and (reason := self.boundary.reason()):
            return Outcome("finished", "goal", "done", facts=dict(reason=reason))
        port_settled = getattr(self.port, "on_settled", None)
        extra_settled = self.on_settled

        def _combined_settled(facts: Mapping[str, Any]) -> None:
            # The ledger has already booked this start. Retrying the job would start a new race.
            try:
                if callable(port_settled):
                    port_settled(facts)
                if callable(extra_settled):
                    extra_settled(facts)
            except Stopped:
                raise
            except Exception as exc:
                raise FaultError(Fault.HOST, "loot_settlement_callback_failed") from exc

        cb = _combined_settled if (callable(port_settled) or callable(extra_settled)) else None
        memo = LootRound(self.port, preview=self.preview, before_launch=self.before_launch, on_settled=cb,
                         boundary=self.boundary)
        host = getattr(self.port, "host", None)
        root, read_line = getattr(host, "root", None), getattr(host, "read_line", None)
        observer = self.engine.gateway.observer
        original = observer.catalog
        try:
            # The picker and final permit check must use the same proof. Other jobs share this observer.
            if getattr(host, "observer", None) is observer and root is not None and callable(read_line):
                observer.catalog = LootDetailCatalog(original, root, read_line)
            with reward_notice_controls(original):
                result = self.engine.run(self.name, memo)
        finally:
            observer.catalog = original
        # Campaign already bounds consecutive missing pages. A counter miss alone is not a wallet fault.
        if result.kind == "finished" and result.result == "uncredited":
            self.uncredited.update(result.facts, phase="uncredited")
            self.engine.journal("uncredited", job=self.name, reason=result.facts.get("reason"),
                                claimed=result.facts.get("coins_earned"))
        # A failed physical input is distinct from missing route telemetry.
        error = getattr(self.port, "route_info", {}).get("error")
        if error == "input_unconfirmed" and result.kind == "finished":
            return Outcome("failed", error, result.state, Fault.HOST, facts=result.facts)
        self.boundary.record(result)
        return result
