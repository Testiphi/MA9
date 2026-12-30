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
from ..viewport import layout_of_frame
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


def _open_trial_garage(host: Any) -> Selection | None:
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
) -> tuple[Selection, dict[str, Any]]:
    """Select the strongest eligible fuelled Trial car via ``CarPicker`` (zero Start taps)."""
    if failed := _open_trial_garage(host):
        return failed, {"phase": failed.reason}
    # Clear page ROI hint so CarPicker's initial garage card scan reads full visible car rows.
    host.observer.invalidate_cache()

    reread_roi = lambda roi: host.read_part(host.shown, roi)
    read_line = lambda roi: host.read_line(host.shown, roi)

    def origin_sighting(seen: Any) -> bool:
        return is_trial_left_origin(
            seen.obs.frame, seen.obs.evidence, reread=reread_roi, read_line=read_line
        )

    reader = TrialCardReader(host.root, player_league=league)
    scroller = GarageScrollDriver(
        host.gateway,
        host.clock,
        lambda start, end, ms: swipe_canvas(host, start, end, ms),
        garage_pages=frozenset({"garage"}),
        origin_detector=None,
        origin_sighting_detector=origin_sighting,
        swipe_planner=trial_swipe_points,
    )
    policy = TrialCarPolicy(player_league=league, allow_weak=allow_weak)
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
        verdict = _trial_availability(league, res, pages)
        info["availability"] = verdict.to_dict() if verdict else None
        if verdict and verdict.kind == AVAIL_CONFIRMED_NO_FUEL:
            info["next_fuel_ready_at"] = _trial_ready_at(host._trial_memory, key, league, pages)
        if not verdict or verdict.stop_for_review or not verdict.switch_item_eligible:
            info["availability"] = dict(stop_for_review=False, switch_item_eligible=True, wait_eligible=True,
                                        reason="no_usable_car_seen")
        return Selection(Choice.EMPTY, res.reason or "event_no_available_car", facts=info), info
    return Selection(Choice.UNSURE, res.reason or "trial_picker_unsure", fault=res.fault, facts=info), info
