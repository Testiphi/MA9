"""Daily Credits, Condition, Hunt and Cup rounds. A verified fare is required at launch."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from typing import Any, Callable

from .car_picker.picker import picker_diagnostics
from .car_picker import PickerResult, PickerStatus, CarCandidate, ScanSummary, canonical_car_key
from ..screen_probe import DetailProbe, fresh_read
from .menu_evidence import button_risk, navigation_blocked, navigation_risk
from .chart import Budget, Chart, Engine, Fail, Finish, Go, Interrupt, Outcome, Press, Run, State, Wait
from .cups_rotation import cup_goals, farm_packs
from .condition_rotation import condition_in_race, condition_open
from .condition_rotation import direct_condition_car, inspect_condition_board, _gallery_title, event_title
from .solo_memo_and_priority import (remember_hunt, observe_finish, record_event_memo, remember_reward_notice,
                                     should_skip_solo_event)
from .daily_condition_parser import CarTimedStopLoss, ConditionCard, plan_condition_round
from .daily_event_pages import arrow_detail, gallery_claim
from .daily_credits_pages import (JOB as CREDITS, HUB as CREDIT_HUB, credits_controls, at_credits_hub,
                                  credits_entered, credits_return, credits_start, prior_attempt)
from .daily_screen_recognizers import ticket_prompt_reader
from .rank_claim_hub import DailyClaims, reward_overlay
from .daily_event_refill import check_detail, perform_refill, prepare_if_allowed
from .evidence import Risk
from .gallery_navigation import gallery_approach, gallery_search, hub_home, hunt_key
from .gateway import Effect
from .ledger import ARMED, PRESSED, REJECTED
from .loot_cycle_bridge import RoundBoundary, condition_pool_result
from .loot_flow import confirm_detail_exit, reward_notice_controls, solo_transitions
from .hunt_session import hunt_hub, reward_page, scan_hunt
from .mp_flow import BUSY, INTERRUPTS, MENUS, RESULTS, SETTLE_EFFECTS, Drive, accepted, dismiss_purchase, dismiss_server_error, entered, go, loaded, press, result, returned
from .nav import make_navigate_state
from .recovery import Fault
from .race_loading import TicketPrompt
from .solo_finish import record_ticket_return, track_triple
from .daily_event_flow_helpers import (
    _EVENT_HUBS as OTHER_HUBS, _CLAIM_TARGETS, at_ended_reward_hub, DailyEventPort, ConditionEventPort, HuntEventPort,
    CupsEventPort, _DailyRoundBase, ConditionRound, HuntRound, CupsRound, _at_gallery, _seek_gallery,
    _at_ticketed_detail,
)

_EVENT_HUBS = (*OTHER_HUBS, CREDIT_HUB)
F = frozenset
_TARGETS = {"赛事入口", *_CLAIM_TARGETS}

@contextmanager
def daily_reward_controls(port, claims):
    """Scope the extra readers to this host's daily job, including gateway rechecks."""
    catalog = getattr(getattr(getattr(port, "host", None), "observer", None), "catalog", None)
    pages = getattr(catalog, "pages", None)
    if not isinstance(pages, dict) or not {"daily_gallery", "ended_daily_reward_hub", "purchase"} <= pages.keys():
        yield
        return
    if getattr(port, "mode_key", None) == CREDITS:
        with credits_controls(port, pages):
            yield
        return
    gallery = pages["daily_gallery"]
    overlays = {k: pages[k] for k in ("notice", "purchase") if k in pages}
    images = port._ev_dir.parent if getattr(port, "_ev_dir", None) else None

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
            if not getattr(port, "ticket_refiller", None):
                pages["purchase"] = ticket_prompt_reader(pages["purchase"], images)
            with reward_notice_controls(catalog):
                yield
        else:
            yield
    finally:
        pages["daily_gallery"] = gallery
        pages.update(overlays)


def at_condition_hub(run: Run, now: Any) -> Any:
    memo, facts = run.memo, now.facts
    memo.refill_request = None
    if not memo.hub_seen:
        memo.opening = None
    elif getattr(memo, "opening", None):
        return Wait("condition_transition")
    rotation = getattr(memo.port, "condition_rotation", None)
    if rotation and (leave := rotation.visit(memo, now)):
        return leave
    if facts.get("pass_locked"):
        return Finish("closed", dict(reason="pass_required", title=facts.get("title")))
    if not rotation and memo.target_keyword and memo.target_keyword not in str(facts.get("title") or ""):
        return Press("返回", Effect.BACK, then="approach")
    balance = run.purse.monitor(facts)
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
        if (not memo.preview and memo.surveyed and cards and all(not c.pending for c in cards)
                and not getattr(rotation, "depleted", {}).get(memo.event_identity)):
            record_event_memo("condition", memo.event_identity, "reward_exhausted", port=memo.port)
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
    return condition_open(run, facts, _open_garage(run, now.read.controls if now.read else {}), balance)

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
            if not rotation.accepts(key) or should_skip_solo_event("hunt", key, port=run.memo.port):
                return Press("返回", Effect.BACK, then="approach")
            rotation.active_key = key
    if empty := hunt_shortage(run, now, "ticket_cost"):
        return empty
    result = hunt_hub(run, now)
    if isinstance(result, Finish) and result.facts.get("reason") == "hunt_car_maxed":
        run.memo.car_title = now.facts.get("car_title")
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
    if isinstance(memo, CreditsRound):
        args = (memo.before_goals[-1].rating,)
    elif isinstance(memo, CupsRound):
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

def hunt_shortage(run, now, field):
    memo, cost, left = run.memo, now.facts.get(field), now.facts.get("tickets")
    if (not isinstance(memo, HuntRound) or getattr(memo.port, "ticket_refiller", None) is not None
            or memo.refill_attempted or type(cost) is not int or cost not in (1, 2)
            or type(left) is not int or not 0 <= left < cost or not fresh_read(now)
            or now.risk.level > Risk.GLYPH or run.launched or run.race):
        return None
    if field == "ticket_cost" and (not now.facts.get("car_title") or now.facts.get("pass_locked")):
        return None
    if field == "price" and (cost != memo.ticket_cost or not memo.hub_seen or now.facts.get("blocked")):
        return None
    run.purse.monitor(now.facts)
    return Finish("empty", dict(reason="tickets_exhausted", tickets=left, ticket_cost=cost))

def _start_event(run, now):
    if isinstance(run.memo, CreditsRound):
        return credits_start(run, now)
    return hunt_shortage(run, now, "price") or _at_ticketed_detail(run, now, allow_back=False)

def _check_car(run, now):
    if empty := hunt_shortage(run, now, "price"):
        return empty
    if now.facts.get("fuel") == 0 or now.facts.get("blocked"):
        return _at_ticketed_detail(run, now)
    run.memo.rejection_sample = None
    run.carry_sighting(now)
    return Go("refill_check" if run.memo.refill_request and not run.memo.refill_attempted else "start")

def _run_drive(run: Run) -> Any:
    if isinstance(memo := run.memo, CreditsRound):
        options = {}
    elif isinstance(memo, ConditionRound):
        options = dict(plan=memo.plan or plan_condition_round(memo.before_cards))
    elif isinstance(memo, HuntRound):
        title = memo.selection.facts.get("vehicle_title") if memo.selection else None
        options = dict(car_title=title or memo.car_title)
    else:
        options = dict(grade=memo.grade or memo.target_grade or "D", rotation_track=memo.rotation_track)
    joining, memo.driven = run.permit is None or memo.driven or getattr(memo, "join_running", False), True
    if hasattr(memo, "join_running"):
        entered(run)
    try:
        on_enter = credits_entered if isinstance(memo, CreditsRound) else entered
        outcome = memo.port.drive(lambda: on_enter(run), joining=joining, **options)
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

def _solo_gallery(run, now):
    decision = _at_gallery(run, now)
    if not isinstance(decision, Press) or decision.control != "赛事入口":
        return decision
    memo, port = run.memo, run.memo.port
    if isinstance(memo, CreditsRound):
        memo.event_identity = now.facts.get("title")
    rotation = getattr(port, "condition_rotation", None)
    if isinstance(memo, ConditionRound) and rotation and now.obs.frame is not None:
        key = event_title(_gallery_title(now.obs), rotation.rules)
        if should_skip_solo_event("condition", key, port=port):
            return Go("gallery_seek")
    if isinstance(memo, HuntRound) and (session := getattr(port, "hunt_session", None)) and not session.ranked:
        title = getattr(now.read.controls["赛事入口"], "title", None)
        if title:
            key = hunt_key(title, now.obs, gallery=True)
            if should_skip_solo_event("hunt", key, port=port):
                return Go("gallery_seek")
            port._solo_hunt_key = key
    return decision


def _build_daily_event_chart(name: str, hub_page: str, hub_handler: Callable, return_handler: Callable = _returned_event) -> Chart:
    hunt, condition, cups = hub_page == "daily_hunt_hub", hub_page == "condition_event_hub", hub_page == "daily_cups_hub"
    detail = confirm_detail_exit(direct_condition_car if condition else _direct_hunt_detail if hunt else press("返回", Effect.BACK))
    direct = dict(loading=condition_in_race, race=condition_in_race) if condition else {}
    hub_exits = {"hunt_scan", "launch", "refill_check", "pass_exit"} if hunt else {"launch", "condition_scan", "drive"} if condition else set()
    pages = (hub_page, "daily_gallery", "daily_event_garage", "loot_garage", "receipt", "reveal", "home")
    transitions = solo_transitions(hub_page, "daily_event_garage")
    transitions["daily_gallery"] += ("ended_daily_reward_hub",)
    if condition:
        transitions[hub_page] += ("detail", "loading", "race")
    settle = ("solo_result", "rewards", "triple_offer", "offer", *pages)
    def garage(run, now):
        if not run.memo.hub_seen:
            return Press("返回", Effect.BACK)
        if condition:
            run.memo.opening = None
        run.carry_sighting(now)
        return Go("choose")
    rewards = dict.fromkeys(("ended_daily_reward_hub", "reveal", "receipt"), at_ended_reward_hub)
    # Only the final start owns a permit. A preflight may still return to the garage.
    preflight = State("check_car", on={"detail": _check_car, **direct},
                      exits=F({"choose", "refill_check", "start", "drive"}), effects=F({Effect.BACK}),
                      budget=Budget(85 if condition else 30))
    states = {s.name: s for s in (
        gallery_approach(replace(make_navigate_state(
            "approach", "daily.gallery", on_target=_solo_gallery,
            extra_on=dict(_EVENT_RESULTS, **rewards, daily_gallery=_solo_gallery,
                          **{page: _event_back for page in _EVENT_HUBS if page != hub_page},
                          **{hub_page: go("hub"), "daily_event_garage": press("返回", Effect.BACK),
                             "loot_garage": press("返回", Effect.BACK)}),
            pages=_EVENT_ALL_MENUS, waits=F({"matching", "loading", "race"}),
            exits=F({"hub", "gallery_seek"}), extra_effects=SETTLE_EFFECTS, budget=Budget(180, inputs=48),
        ), probe_pages=("receipt", "reveal", "daily_gallery", *_EVENT_HUBS, "ended_daily_reward_hub", "daily_event_garage", "loot_garage", "home"),
            next_probes=transitions), _TARGETS),
        State("gallery_seek", run=gallery_search(_seek_gallery, _TARGETS), exits=F({"approach"})),
        State("tickets_empty", run=lambda run: Finish("empty", {"reason": "tickets_exhausted"
              if hunt and not getattr(run.memo.port, "ticket_refiller", None) else "insufficient_tickets"})),
        State("hub", frames=1, poll=.20, single_frame_transition=True, probe_pages=pages, next_probes=transitions,
            on={**rewards, **direct, "daily_gallery": go("approach"),
                hub_page: hub_handler, "daily_event_garage": garage, "loot_garage": garage,
                "detail": detail, "menu": _at_hub_menu, "home": _at_hub_menu},
            exits=F({"choose", "approach"} | hub_exits), effects=F({Effect.OPEN, Effect.BACK, Effect.CONTINUE}),
            budget=Budget(100 if condition else 85 if hunt else 45, inputs=6), exhausted=Fail(Fault.TRANSIENT, f"{hub_page}_unreadable"),
        ),
        State("choose", run=_choose_event, exits=F({"hub", "check_car", "launch", "refill_check"})),
        preflight, replace(preflight, name="launch", frames=1, single_frame_transition=True),
        State("refill_check", on={"detail": check_detail}, frames=3, exits=F({"refill", "launch"}),
              budget=Budget(25), exhausted=Fail(Fault.HOST, "refill_detail_unconfirmed")),
        State("refill", run=perform_refill, exits=F({"launch"}), budget=Budget(120)),
        State("start", on=dict(direct, detail=_start_event), exits=F({"drive"}),
              effects=F({Effect.START_RACE, Effect.BACK}), budget=Budget(85 if condition else 25, inputs=1),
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

class CreditsRound(_DailyRoundBase):
    before_goals = ()
    before = None

CREDITS_EVENT_CHART = _build_daily_event_chart("daily_credits", CREDIT_HUB, at_credits_hub, credits_return)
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
        if (self.round_type is CupsRound and getattr(self.port, "host", None) is not None
                and not self.engine.ledger.in_flight and not self.preview
                and not farm_packs(self.port)):
            grades = rotation.target_grades if rotation else (self.options.get("target_grade"),)
            skipped = {g for g in grades if g and g != "cups" and should_skip_solo_event(
                "cups", "cup_" + g.lower(), port=self.port, journal=self.engine.journal)}
            if rotation:
                rotation.remembered = skipped
            if skipped and len(skipped) == len(grades):
                return Outcome("finished", "closed", "done", facts=dict(reason="solo_memo_skip"))
        claims = self.claims
        for _ in range(self.attempts if rotation else 1):
            if not self.engine.ledger.in_flight and (reason := self.boundary.reason()):
                return Outcome("finished", "goal", "done", facts=dict(reason=reason))
            memo = self.round_type(self.port, claims=claims, **self.options)
            with daily_reward_controls(self.port, claims):
                outcome = self.engine.run(self.name, memo)
            observe_finish(self.port, memo, outcome)
            if isinstance(memo, HuntRound):
                remember_hunt(memo, outcome)
            elif outcome.kind == "finished" and outcome.facts.get("reason") == "no_more_rewards":
                remember_reward_notice(memo)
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

class CreditsEventJob(_DailyJob):
    chart, round_type, default_name = CREDITS_EVENT_CHART, CreditsRound, CREDITS
    rotation, attempts = None, 1

    def run(self):
        return prior_attempt(self) or super().run()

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
    "CREDITS_EVENT_CHART", "CreditsEventJob", "CreditsRound", "CONDITION_EVENT_CHART", "CUPS_EVENT_CHART", "HUNT_EVENT_CHART", "ConditionEventJob", "CupsEventJob", "HuntEventJob",
    "ConditionEventPort", "CupsEventPort", "HuntEventPort", "ConditionRound", "CupsRound", "HuntRound",
    "at_condition_hub", "at_cups_hub", "at_hunt_hub",
]
