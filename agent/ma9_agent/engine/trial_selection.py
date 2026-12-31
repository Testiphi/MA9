"""Native ``engine/car_picker/`` adapter for Trial Challenge (``series.trial``).

Opens the Trial car list from the ``series`` introduction screen, scans unlocked
multi-column tiers via ``CarPicker(TrialCardReader, GarageScrollDriver, TrialCarPolicy)``
without hardcoded ``pitch=591`` assumptions, switches TouchDrive ON when OFF on
``detail``, and returns a ``Selection`` (never pressing Start).
"""
from __future__ import annotations

from typing import Any

from .canvas_gestures import swipe_canvas
from ..car_slots import series_positions
from ..cycle_policy import AVAIL_CONFIRMED_NO_FUEL, EMPTY_EVENT_STATUSES, classify_selection_outcome
from ..mp_event_pool import Event
from ..mp_event_screen import TRIAL_TIERS
from ..viewport import capture_overlay, layout_of_frame
from .car_picker import (
    CarPicker,
    EventColumnMemory,
    GarageScrollDriver,
    PickerStatus,
    TrialCarPolicy,
    TrialCardReader,
    is_trial_left_origin,
    trial_swipe_points,
)
from .classic_selection import fuel_ready_at, switch_detail_touchdrive_on
from .ledger import BOOKED
from .menu_evidence import button_risk, navigation_blocked
from .mp_flow import Choice, Selection
from .mp_preview_explain import with_preview
from .recovery import Fault


def weekend_error(reason, row):
    verdict = classify_selection_outcome("weekend", reason, row) if reason in EMPTY_EVENT_STATUSES else None
    pages = row.get("event_pages")
    info = dict(phase=reason, availability=verdict.to_dict() if verdict else None,
                event_pages=pages, event_candidates=row.get("event_candidates"), lobby=row.get("lobby"))
    if verdict and verdict.kind == AVAIL_CONFIRMED_NO_FUEL:
        slots = row.get("event_slot_order")
        positions = series_positions(pages, False) if slots else {}
        info["next_fuel_ready_at"] = fuel_ready_at(
            (card.get("grade"), None) for page in pages for card in page
            if card["reason"] in ("no_fuel_indicator", "fuel_unverified")
            and (not slots or positions[card["vehicle_id"]] in slots)
        )
    return verdict, info


def _trial_ready_at(memory, key, league, pages):
    """Only use bookmarks matching this survey, league and weak-fallback policy."""
    allowed = TRIAL_TIERS[:1] if league == "未排名" else TRIAL_TIERS[:TRIAL_TIERS.index(league) + 1]
    bookmarks = {r["vehicle_id"]: r for r in memory.events.get(key, ()) if r["fuel_remaining"] == 0}
    dry = []
    for page in pages:
        for card in page:
            if card.reason != "no_fuel" or card.fuel != 0 or card.tier not in allowed:
                continue
            row = bookmarks.get(card.vehicle_id, {})
            grade = row.get("grade") or memory.catalog.get(card.vehicle_id, {}).get("class")
            dry.append((grade, row.get("updated_at")))
    return fuel_ready_at(dry)


def _trial_availability(league, result, pages):
    """Pass every viewport to the shared validator, including contradictory overlaps."""
    cards, fueled = [], set()
    for page in pages:
        rows = []
        for card in page:
            reason = card.reason
            if card.uncertain:
                reason = "unverified"
            elif reason == "ready" and card.playable:
                reason = None
                fueled.add(card.vehicle_id)
            elif reason == "no_fuel" and card.fuel == 0 and not card.playable:
                reason = "no_fuel_indicator"
            rows.append(dict(vehicle_id=card.vehicle_id, reason=reason, required_league=card.tier,
                             score=card.score, maximum=card.max_score, fixed=card.regulated,
                             fuel=(card.fuel, card.capacity)))
        cards.append(rows)
    summary = result.summary
    if not summary or not (summary.swept_to_end or summary.at_right_edge) or len(pages) < summary.swipes + 1:
        cards = []
    # The unranked introduction grants the novice pool only. Preserve the real lobby
    # in the report and require a novice divider before evaluating that access scope.
    if league == "未排名" and any(c.tier == "小白" for page in pages for c in page):
        league = "小白"
    return classify_selection_outcome("trial", result.reason, dict(
        lobby={"league": league},
        event_pages=cards, event_candidates=len(fueled),
    ))


def _trial_model(seen):
    from .car_picker.mp_fastnav import identity, plate
    from .car_picker.priority_selector import exact_vehicle
    from .evidence import Car

    facts = seen.facts
    car = Car.of(facts)
    if (seen.page != "detail" or not CarPicker._clean(seen) or capture_overlay(seen.obs.frame)
            or any(facts.get(k) for k in ("blocked", "locked", "spend_prompt", "cost_unconfirmed"))
            or facts.get("price") not in (None, 0)
            or facts.get("playable") is not True or facts.get("touchdrive") is not True
            or "发车" not in seen.read.controls or facts.get("start_lit") is not True
            or type(car.score) is not int or car.score <= 0 or type(car.fuel) is not int or car.fuel < 1):
        return None
    names = [facts.get("vehicle_id"), facts.get("vehicle_title"), plate(seen.obs.rows, seen.obs.frame)]
    keys = {identity(name) for name in names if name}
    if len(keys) != 1:
        return None
    key = keys.pop()
    model = exact_vehicle(key)
    return (key, model.get("title") or names[1] or names[2], car)


def _trial_binding(lobby):
    from .car_picker.mp_fastnav import identity
    from .car_picker.priority_selector import exact_vehicle

    facts = lobby.facts
    names = {identity(facts[k]) for k in ("bound_vehicle_id", "vehicle_id", "vehicle_title") if facts.get(k)}
    for row in lobby.obs.rows:
        if (row.get("confidence") or 0) < .9:
            continue
        for label in ("试驾车辆", "指定车辆", "唯一可用车辆"):
            text = row.get("text", "").strip()
            if text.startswith(label):
                model = exact_vehicle(text[len(label):].lstrip(" ：:"))
                if model:
                    names.add(model["id"])
    single = facts.get("single_car_pool") is True or "单车试驾" in (lobby.obs.text + (facts.get("title") or ""))
    return names, single


def accept_bound_detail(host, lobby, after, league=None, rule=None):
    """The immediately preceding trial lobby must bind this specific direct landing."""
    from .car_picker.policy import TRIAL_TIER_ORDER
    from .car_picker.priority_selector import is_blacklisted, match_priority_rank, trial_rule

    reject = Selection(Choice.UNSURE, "trial_detail_unverified")
    source = lobby.facts
    league = league or source.get("league")
    if (lobby.page != "series" or source.get("series") != Event.TRIAL.value or not CarPicker._clean(lobby)
            or source.get("league") != league or league not in (*TRIAL_TIER_ORDER, "未排名")
            or after.obs.seq <= lobby.obs.seq):
        return reject
    bound, single = _trial_binding(lobby)
    if len(bound) > 1 or not bound and not single:
        return reject
    first = _trial_model(after)
    if first is None:
        return reject
    key, title, car = first
    if not key or not title or (bound and key not in bound):
        return reject
    rule = rule if rule is not None else trial_rule()
    if is_blacklisted(key, rule) or (rule.empty_fuel_behavior == "wait_selected" and rule.ordered
                                     and match_priority_rank(key, rule) is None):
        return reject
    host.clock.sleep(.18)
    fresh = host.gateway.look(force_ocr=True, force_full=True)
    if (fresh.spec and fresh.spec.hazard) or navigation_blocked(fresh):
        return Selection(Choice.UNSURE, "trial_detail_spend_risk", fault=Fault.SPENDING)
    if fresh.obs.seq <= after.obs.seq or _trial_model(fresh) != first:
        return reject
    for seen in (after, fresh):
        if (seen.facts.get("series", Event.TRIAL.value) != Event.TRIAL.value
                or seen.facts.get("league", league) != league
                or not bound and "免费试驾" not in seen.obs.text):
            return reject
        host.gateway.purse.read(seen.facts)
    facts = dict(vehicle_id=key, vehicle_title=title, league=league, rating=car.score,
                 access="free_try" if "免费试驾" in fresh.obs.text else "own", direct_detail=True)
    return Selection(Choice.READY, "selected_ready", car.score, facts, car=car)


def _open_trial_garage(host: Any, league=None, rule=None) -> Selection | None:
    """Open the Trial car list from ``series`` lobby if not already on ``garage``."""
    for attempt in range(8):
        if attempt:
            host.clock.sleep(0.25)
        seen = host.gateway.look(force_ocr=True)
        if seen.spec is not None and seen.spec.hazard:
            return Selection(Choice.UNSURE, f"trial_lobby_hazard:{seen.page}", fault=Fault.SPENDING)
        if navigation_blocked(seen):
            return Selection(Choice.UNSURE, "trial_lobby_spend_risk", fault=Fault.SPENDING)
        if seen.page == "garage":
            return None
        if seen.page != "series":
            continue
        if seen.facts.get("series") != Event.TRIAL.value:
            return Selection(Choice.UNSURE, "another_series")
        if "blue_tokens" in seen.facts or "coins" in seen.facts:
            host.gateway.purse.read(seen.facts)
        pt = layout_of_frame(seen.obs.frame).point_to_canvas((1110, 650), "right", v_anchor="bottom")
        if button_risk(seen.obs, pt):
            return Selection(Choice.UNSURE, "trial_lobby_spend_risk", fault=Fault.SPENDING)
        if not host.tap(*pt):
            return Selection(Choice.UNSURE, "trial_open_list_failed")
        host.gateway.foreign_input()
        for wait_idx in range(18):
            host.clock.sleep(0.35 if wait_idx else 0.70)
            after = host.gateway.look(force_ocr=True)
            if after.spec is not None and after.spec.hazard:
                return Selection(Choice.UNSURE, f"trial_list_hazard:{after.page}", fault=Fault.SPENDING)
            if navigation_blocked(after):
                return Selection(Choice.UNSURE, "trial_list_spend_risk", fault=Fault.SPENDING)
            if after.page == "garage":
                return None
            if after.page == "detail":
                return accept_bound_detail(host, seen, after, league, rule)
        return Selection(Choice.UNSURE, "trial_garage_not_opened")
    return Selection(Choice.UNSURE, "trial_lobby_unverified")


def _trial_memory(host, key):
    session = host.gateway.purse.session
    if getattr(host, "_trial_memory_session", None) != session or not hasattr(host, "_trial_memory"):
        host._trial_memory_session, host._trial_memory = session, EventColumnMemory(data_root=getattr(host, "data_root", None))
    host._trial_memory.reconcile_trial(host.ledger)
    pending = getattr(host, "_trial_last_fuel", None)
    host._trial_last_fuel = None
    if pending:
        expected, previous, car, keys = pending
        entry = host.ledger.entries.get(expected)
        if (previous == key and entry and entry.phase == BOOKED and entry.job == "series.trial"
                and entry.facts.get("session") == session and entry.facts.get("car") == car):
            host._trial_memory.consume(keys, car.fuel, car.tank)
    return host._trial_memory


def choose_trial_car(
    host: Any,
    league: str,
    *,
    allow_weak: bool = True,
    car_priority_overrides=None,
) -> tuple[Selection, dict[str, Any]]:
    """Select the strongest eligible fuelled Trial car via ``CarPicker`` (zero Start taps)."""
    from .car_picker.priority_selector import priority_rule, trial_context
    rule = trial_context.get()
    if rule is None or car_priority_overrides is not None:
        rule = priority_rule("mp2_trial", car_priority_overrides=car_priority_overrides,
                             root=host.root, data_dir=getattr(host, "data_root", None))
    if landing := _open_trial_garage(host, league, rule):
        if landing.choice is Choice.READY:
            return with_preview(landing), {}
        return landing, {"phase": landing.reason}
    # Clear page ROI hint so CarPicker's initial garage card scan reads full visible car rows.
    host.observer.invalidate_cache()

    reread_roi = lambda roi: host.read_part(host.shown, roi)
    read_line = lambda roi: host.read_line(host.shown, roi)

    def origin_sighting(seen: Any) -> bool:
        return is_trial_left_origin(seen.obs.frame, seen.obs.evidence, reread=reread_roi, read_line=read_line)

    reader = TrialCardReader(host.root, player_league=league)
    scroller = GarageScrollDriver(
        host.gateway, host.clock,
        lambda start, end, ms: swipe_canvas(host, start, end, ms),
        garage_pages=frozenset({"garage"}),
        origin_detector=None,
        origin_sighting_detector=origin_sighting,
        swipe_planner=trial_swipe_points,
    )
    policy = TrialCarPolicy(player_league=league, allow_weak=allow_weak, rule=rule)
    key = f"series.trial:{league}:{allow_weak}"
    pages = []
    picker = CarPicker(
        host.gateway,
        host.clock,
        reader,
        scroller,
        policy,
        tap_fn=host.tap,
        reread_roi=reread_roi,
        read_line=read_line,
        switch_td_on=lambda: switch_detail_touchdrive_on(host),
        max_swipes=14,
        column_memory=_trial_memory(host, key), event_key=key,
        on_page=pages.append, journal=getattr(host, "journal", None),
    )
    res = picker.pick()
    if res.status is PickerStatus.READY and res.car is not None and res.candidate is not None:
        cand = res.candidate
        host._trial_memory.trial_pending(key, host.ledger, host.gateway.purse.session, res.car, cand)
        score = res.car.score or cand.score
        max_score = cand.max_score
        weak = bool(
            type(score) is int and type(max_score) is int and max_score > 0
            and score * 10 <= max_score * 9
        )
        facts = dict(
            league=league, picker_counts=picker.counts,
            max_score=max_score,
            vehicle_id=cand.vehicle_id,
            vehicle_title=cand.title,
            access="free_try" if cand.regulated else "own",
            rating=score,
            tier=cand.tier,
            weak_fallback=weak,
        )
        return with_preview(Selection(Choice.READY, "selected_ready", score, facts, car=res.car), res), {}

    info = {"phase": res.reason, **dict(res.facts)}
    if res.status is PickerStatus.EMPTY:
        if res.reason == "wait_selected":
            from .car_picker.priority_selector import selected_dry
            dry = selected_dry(policy, res.summary.candidates_seen)
            waiting = wait_for_selected(True, dry)
            return waiting, dict(waiting.facts)
        verdict = _trial_availability(league, res, pages)
        info["availability"] = verdict.to_dict() if verdict else None
        if verdict and verdict.kind == AVAIL_CONFIRMED_NO_FUEL:
            info["next_fuel_ready_at"] = _trial_ready_at(host._trial_memory, key, league, pages)
        if not verdict or verdict.stop_for_review or not verdict.switch_item_eligible:
            info["availability"] = dict(stop_for_review=False, switch_item_eligible=True, wait_eligible=True,
                                        reason="no_usable_car_seen")
        return Selection(Choice.EMPTY, res.reason or "event_no_available_car", facts=info), info
    return Selection(Choice.UNSURE, res.reason or "trial_picker_unsure", fault=res.fault, facts=info), info


def wait_for_selected(trial, cars):
    from ..cycle_policy import AvailabilityVerdict
    from .car_picker.priority_selector import vehicle_info
    phase = "event_no_available_car" if trial else "selection_failed:no_playable_car_found"
    verdict = AvailabilityVerdict(AVAIL_CONFIRMED_NO_FUEL, True, True, False, "指定车辆已空油，等待自然回油",
                                  {"confirmed_zero_fuel": len(cars)} if cars else {})
    facts = dict(phase=phase, availability=verdict.to_dict(), wait_selected=True,
                 next_fuel_ready_at=fuel_ready_at((vehicle_info(c if isinstance(c, str) else c.title).get("class"), None) for c in cars))
    return Selection(Choice.EMPTY, "wait_selected", facts=facts)


def _open_classic(host, nav, scan, target, card, options):
    """Verify the same body and detail nameplate, including for an explicit below-floor choice."""
    from ..car_slots import stationary_with_wallet
    from ..models import League
    from ..mp_car_selection import ensure_touchdrive_on_detail
    from ..mp_card_screen import is_owned_filter_enabled_visual
    from ..mp_classic_screen import selected_league
    from ..mp_control import stopping
    from .car_picker.mp_memo_adapter import _classic_cards
    from .classic_detail_reader import is_same_list_semantic, poll_classic_detail, verify_classic_detail_identity
    from .evidence import Car
    from .gateway import Stopped

    tier = League.from_label(target.tier)
    if card is None:
        # Reposition by measured ordinal, then read the name, fuel and score again.
        landing = nav.seek(tier, target.slot)
        if not landing:
            return Selection(Choice.UNSURE, "mp_relocation_failed")
        card = next((raw for c, raw in _classic_cards(host, nav, tier, scan).items()
                     if c.box == landing.box and c.title == target.title and c.score == target.score and c.playable), None)
    if not card:
        return Selection(Choice.UNSURE, "mp_relocation_failed")
    before = nav.frame
    nav.sample({tier})
    confirmed = _classic_cards(host, nav, tier, scan)
    if not stationary_with_wallet(before, nav.frame) or not any(
            c.box == card.box and c.point == card.safe_target and c.title == target.title and c.playable
            and c.score == target.score and not scan.exclusions.excludes(tier.label, raw.vehicle_title, c.title)
            for c, raw in confirmed.items()):
        return Selection(Choice.UNSURE, "mp_relocation_failed")
    nav._verify_control(True)
    fresh = host.shown
    if (selected_league(fresh) != tier or not is_owned_filter_enabled_visual(fresh)
            or not is_same_list_semantic(fresh, tier)
            or not host.tap(*card.safe_target)):
        return Selection(Choice.UNSURE, "car_not_ready")
    host.gateway.foreign_input()
    params = dict(capture_fn=host.capture, ocr_fn=host.read_area, sleep=host.clock.sleep,
                  read_batch=host.read_roi_batch, is_stopping=stopping)
    frame, rows, det, stopped = poll_classic_detail(host.context, fresh, require_verified_fuel=True, **params)
    if stopped:
        raise Stopped
    if not det.playable or not det.fuel_cur or det.blocked_by_star_up_or_unlock:
        return Selection(Choice.UNSURE, "car_not_ready")
    frame, rows, name, rank, perf, error = verify_classic_detail_identity(
        host.context, card, frame, rows, rank_catalog=scan.catalog, slot_model=None,
        league_label=tier.label, attempts=[], **params)
    if error == "stopped":
        raise Stopped
    if (error or not perf or name != target.title or rank != target.score or perf.get("model") != name
            or perf["reason"] not in (None, "below_rank_floor") or not scan.plausible(perf)
            or scan.exclusions.detail_reason(tier.label, name, name, rows, frame, scan.catalog)):
        return Selection(Choice.UNSURE, "detail_identity_mismatch")
    if perf["reason"] == "below_rank_floor":
        perf.update(reason=None, rank_fallback=True, preferred_min=perf["min_rank"], min_rank=scan.floors[name])
    if det.touchdrive_on is False and options.get("auto_enable_td", True):
        det = ensure_touchdrive_on_detail(host.context, det, capture_fn=host.capture, ocr_fn=host.read_area,
                                          sleep=host.clock.sleep, read_detail_batch=host.read_roi_batch)
        if scan.exclusions.active(tier.label):
            frame = host.capture()
            if scan.exclusions.detail_reason(tier.label, None, name, host.read(frame), frame, scan.catalog):
                return Selection(Choice.UNSURE, "detail_identity_mismatch")
    if not det.playable or not det.fuel_cur or det.touchdrive_on is not True:
        return Selection(Choice.UNSURE, "car_not_ready")
    attempt = dict(league=tier.label, page=-1, initial_detail_title=name, performance=perf,
                   card=dict(card.to_dict(), vehicle_title=name), detail=det.to_dict(), strength={"reason": None})
    raw = dict(attempt, attempts=[attempt], starts_race=False, status="selected_ready", star_up_skips=0)
    return host.chosen(Car(None, rank, det.fuel_max, det.fuel_cur), "selected_ready",
                       dict(league=tier.label, max_score=perf["max_rank"], raw=raw, vehicle_id=target.vehicle_id))


def _classic_survey(port, tier, rule, memory, log):
    from ..models import League
    from ..mp_car_exclusions import CarExclusions
    from ..mp_car_policy import ClassicRankScan
    from ..mp_card_screen import is_owned_filter_enabled_visual
    from ..mp_slot_search import SlotNavigator
    from .car_picker.mp_memo_adapter import FAST_LOG, _classic_cards, league_pages
    from .car_picker.policy import MpCarPolicy
    from .car_picker.priority_selector import match_priority_rank
    from .car_picker.types import ScanSummary, PolicyAction

    host, strategy = port.host, port._strategy
    exclusions = CarExclusions(strategy, tier.label, port._ranks)
    scan = ClassicRankScan(strategy, port._ranks, exclusions, tier.label)
    nav = SlotNavigator(host.context, host.capture, host.read_area, host.clock.sleep, {}, 12, require_wallet=False)
    allow_lower = strategy.get("allow_lower_league_fallback", True)
    lowest = 0 if allow_lower else int(tier)
    history = []
    exhausted = False
    fast = memory.has_90pct is False and not rule.ordered

    def evaluate(page, swept=False):
        nonlocal exhausted
        memory.observe(page, swept=swept)
        skip = strategy.get("_refill_skip")
        available = [c for c, card in page.items() if not exclusions.excludes(c.tier, card.vehicle_title, c.title)
                     and not (skip and (skip["rating"] == c.score or skip["title"] == c.title))]
        summary = ScanSummary(0, False, swept, swept, 0, candidates_seen=tuple(history))
        decision = MpCarPolicy(rule, memory.has_90pct if fast else None).decide(available, summary)
        history.extend(available)
        if not decision:
            exhausted = bool(rule.ordered)
            return None
        action, target, _ = decision
        if target:
            return _open_classic(host, nav, scan, target, page.get(target), port.selection_options)
        if action is PolicyAction.EMPTY:
            return wait_for_selected(False, [c for c in history if c.reason == "no_fuel"
                                             and match_priority_rank(c, rule) is not None])

    if fast:
        log(FAST_LOG)
    initial = host.capture()
    if not is_owned_filter_enabled_visual(initial):
        nav.enable_owned(initial)
    current = nav.sample()
    if lowest <= current <= tier:
        page = _classic_cards(host, nav, current, scan)
        if chosen := evaluate(page):
            return chosen
        # Never relocate using an unanchored coordinate. Keep verified empty-tank evidence.
        history[:] = [c for c in history if c.reason == "no_fuel"]
    if exhausted or (not rule.ordered and memory.has_90pct is not None):
        return None
    for index in range(int(tier), lowest - 1, -1):
        for page, complete in league_pages(host, nav, League(index), scan):
            if chosen := evaluate(page, complete and index == lowest):
                return chosen
            if (exhausted and not (complete and index == lowest)) or (memory.has_90pct and not rule.ordered):
                return None
    if not rule.ordered and memory.has_90pct is False:
        # A fully measured first pass already has the original highest-rating fallback.
        best = max((c for c in history if c.playable), key=lambda c: c.score, default=None)
        if best:
            return _open_classic(host, nav, scan, best, page.get(best), port.selection_options)
    if rule.ordered and not any(match_priority_rank(c, rule) is not None for c in history):
        log("[优先选车] 已扫完当前段位可用车库，未找到已解锁的指定车，恢复智能选车")
    return None


def choose_classic_with_memo(memo, rule, log):
    from ..car_slots import SlotOrder
    from ..models import League
    from ..mp_slot_search import SlotBlocked
    from .car_picker.mp_memo_adapter import LeagueMemo
    from .classic_selection import choose_classic_car
    from .gateway import Stopped

    port, league = memo.port, memo.lobby["league"]
    strategy = port._strategy
    memory = LeagueMemo(league, port.host.root)
    chosen = None
    manual = (strategy.get("_car_slots") or {}).get(league) or (strategy.get("_car_slots") or {}).get("current")
    manual = isinstance(manual, SlotOrder)
    group = strategy.get("favorite_group", getattr(port.host.context, "mp_favorite_group", 0)) not in (0, "0", None)
    if rule.ordered and (manual or group):
        log("[优先选车] 同时配置了指定车位或收藏分组，无法确认优先车池，本轮安全退出")
        chosen = Selection(Choice.UNSURE, "mp_priority_scope_conflict")
    if (not manual and not group and (rule.ordered or (memory.has_90pct is not True
            and strategy.get("rank_fallback_policy") != "strict_90"))):
        try:
            chosen = _classic_survey(port, League.from_label(league), rule, memory, log)
        except SlotBlocked as exc:
            if str(exc) == "stopped":
                raise Stopped
            if rule.ordered:
                log("[优先选车] 车库未能完整核实，本轮安全退出，不改选其他车")
                chosen = Selection(Choice.UNSURE, str(exc))
    if chosen is not None:
        port.last_error_facts = {} if chosen.choice is Choice.READY else dict(chosen.facts)
    elif memory.has_90pct is True:
        chosen, port.last_error_facts = choose_classic_car(
            port.host, league, strategy=dict(strategy, rank_fallback_policy="strict_90"),
            ranks=port._ranks, options=port.selection_options)
    else:
        chosen = port.choose(league)
    if chosen.choice is Choice.READY:
        memory.selected(chosen)
    return with_preview(chosen)
