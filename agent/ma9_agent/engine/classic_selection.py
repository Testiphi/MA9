"""Classic multiplayer car-strategy assembly, slot binding, and TouchDrive detail helper.

Extracted from ``host.py`` so ``ClassicHost`` and ``SeriesHost`` remain concise device
adapters while strategy construction, fuel-order advancement, and car-list selection
outcome classification live in one cohesive module.
"""
from __future__ import annotations

from dataclasses import replace
import time
from typing import Any, Mapping

from ..car_slots import LeagueOrders, SlotOrder, interface_slots, parse_car_slot_spec, read_slots
from ..cycle_policy import AVAIL_CONFIRMED_NO_FUEL, AVAIL_RECOGNITION_UNCERTAIN, classify_selection_outcome
from ..device_port import AndroidContextBridge
from ..models import League
from ..mp_car_exclusions import CarExclusions
from ..mp_car_policy import (
    advance_fuel_order,
    build_effective_car_strategy,
    configure_fuel_policy,
    load_mp_car_selection_strategy,
)
from ..mp_car_selection import max_rank_catalog, stock_ranks
from ..mp_card_screen import _norm_car_key
from ..mp_classic_screen import MP_DETAIL_TD_ON_TAP_720P
from ..mp_event_selection import catalog_for_events
from ..viewport import layout_of_frame
from .car_picker.column_memory import _MINUTES
from .evidence import Car
from .gateway import Stopped
from .mp_flow import Choice, Selection
from .resource_pack import ResourceResolver
from .session_hooks import _unsure


def fuel_ready_at(candidates):
    """Earliest one-unit recovery from confirmed dry cars, never a launch authorization."""
    now = int(time.time())
    deadlines = []
    for grade, observed in candidates:
        if grade not in _MINUTES:
            continue
        period = 60 * _MINUTES[grade]
        if not isinstance(observed, (int, float)) or not now - period < observed <= now:
            observed = now
        deadlines.append(int(observed) + period)
    return min(deadlines, default=now + 300)


def _classic_dry_cars(found, host, strategy, league):
    """List-only scans report counts. Recover known last-unit cars from booked rounds in this pool."""
    dry = []
    for attempt in found.get("attempts") or ():
        card, detail = attempt.get("card") or {}, attempt.get("detail") or {}
        if detail.get("blocked_by_star_up_or_unlock") or (attempt.get("strength") or {}).get("reason"):
            continue
        if detail.get("fuel_cur") != 0 and card.get("fuel_status") != "NO_OIL":
            continue
        dry.append((card, detail.get("grade") or attempt.get("grade"), None))
    if "dry_cars" in found:
        dry.extend((card, None, at) for card, at in found["dry_cars"])
    elif (found.get("card_counts") or {}).get("no_oil"):
        dry.extend((card, None, at) for (pool, _), (card, at) in strategy.get("_last_units", {}).items()
                   if pool == league)
    catalog = None
    for card, grade, observed in dry:
        grade = grade or card.get("grade") or card.get("class")
        if not grade and getattr(host, "root", None):
            if catalog is None:
                try:
                    catalog = catalog_for_events(host.root)
                except (OSError, ValueError, KeyError):
                    catalog = {}
            grade = catalog.get(card.get("vehicle_id"), {}).get("class")
            if not grade and (title := _norm_car_key(card.get("vehicle_title"))):
                matches = {r["class"] for r in catalog.values() if _norm_car_key(r["title"]) == title}
                if len(matches) == 1:
                    grade = matches.pop()
        if observed is None or observed + 60 * _MINUTES.get(grade, 0) > time.time():
            yield grade, observed


def build_classic_strategy_and_ranks(host: Any, base_strategy: Mapping[str, Any] | None,
                                     options: Mapping[str, Any]) -> tuple[dict[str, Any], list]:
    """Assemble per-run effective car strategy, slot orders, stock ranks, and max-rank catalog."""
    root, data_root = host.root, host.data_root
    local_rel = "config/mp_car_selection_strategy.json"
    if base_strategy is not None:
        base = dict(base_strategy)
    else:
        source = next((path / local_rel for path in (data_root, root) if (path / local_rel).is_file()), None)
        if source is None:
            source = ResourceResolver(root, data_root).resolve_resource("data/sources/mp_car_selection_strategy.json")
        base = load_mp_car_selection_strategy(source)
    # The Android bridge emits False even when the task has no rank option.
    # Preserve explicit overrides and legacy desktop callers that supplied False.
    legacy = options.get("allow_rank_fallback")
    if legacy is False and isinstance(host.context, AndroidContextBridge) and not options.get("rank_fallback_explicit"):
        legacy = None
    strategy = build_effective_car_strategy(
        base,
        car_selection_mode=str(options.get("car_selection_mode", "smart_priority")),
        custom_priority_cars=options.get("custom_priority_cars"),
        zero_swipe_fast_reuse=options.get("zero_swipe_fast_reuse"),
        allow_lower_league_fallback=options.get("allow_lower_league_fallback"),
        rank_fallback_policy=options.get("rank_fallback_policy"),
        allow_rank_fallback=legacy,
        rank_fallback_explicit=options.get("rank_fallback_explicit"),
    )
    configure_fuel_policy(strategy, options.get("fuel_policy"))
    slots = interface_slots(host.context, scope="classic")
    if slots is None:
        slots = {lg.label: cfg for lg in League if (cfg := read_slots(data_root, "classic." + lg.label))}
    elif slots and not isinstance(slots, LeagueOrders):
        slots = {"current": slots}
    else:
        slots = dict(slots)
    if isinstance(options.get("league_slot_orders"), Mapping):
        for lg_name, spec in options["league_slot_orders"].items():
            if parsed := parse_car_slot_spec(spec, max_per_range=200, max_total=200, max_slot=200):
                slots[str(lg_name)] = SlotOrder(parsed)
    elif options.get("car_order") or options.get("car_slot_spec"):
        if parsed := parse_car_slot_spec(options.get("car_order") or options.get("car_slot_spec"),
                                         max_per_range=200, max_total=200, max_slot=200):
            slots["current"] = SlotOrder(parsed)
    strategy.update(_car_slots=slots, _slot_layouts={}, _stock_ranks=stock_ranks(root), _observations={})
    return strategy, max_rank_catalog(root)


def advance_classic_fuel(strategy: dict[str, Any], settled_facts: Mapping[str, Any]) -> None:
    """Update in-memory fuel rotation / position hint after one booked classic round."""
    raw_sel = (settled_facts.get("selection") or {}).get("raw")
    detail = settled_facts.get("detail") or {}
    if not isinstance(raw_sel, dict):
        return
    row = dict(
        status="completed",
        settled=True,
        returned=True,
        result_confirmed=True,
        selection=raw_sel,
        player_league=(settled_facts.get("lobby") or {}).get("league"),
        post_lobby=settled_facts.get("post_lobby") or {},
        final_detail=dict(fuel_cur=detail.get("fuel"), fuel_max=detail.get("tank")),
    )
    advance_fuel_order(strategy, row)
    card = raw_sel.get("card") or {}
    model = (raw_sel.get("performance") or {}).get("model") or card.get("vehicle_title")
    if model and row["player_league"]:
        last_units = strategy.setdefault("_last_units", {})
        key = row["player_league"], _norm_car_key(model)
        if detail.get("fuel") == 1:
            rating = (raw_sel.get("performance") or {}).get("rating") or card.get("rating")
            last_units[key] = (dict(card, vehicle_title=model, rating=rating, league=raw_sel.get("league")), time.time())
        else:
            last_units.pop(key, None)


def choose_classic_car(host: Any, league: str, *, strategy: dict[str, Any], ranks: list,
                       options: Mapping[str, Any]) -> tuple[Selection, dict[str, Any]]:
    """Run smart 9-league selection and classify ready / empty / uncertain outcomes."""
    from ..mp_car_selection import select_mp_car_smart

    detail_sink: dict[str, Any] = {}
    found = select_mp_car_smart(
        host.context,
        League.from_label(league),
        rank_catalog=ranks,
        selection_strategy=strategy,
        require_verified_fuel=True,
        ensure_owned_filter=bool(options.get("ensure_owned_filter", True)),
        auto_enable_td=bool(options.get("auto_enable_td", True)),
        capture_fn=host.capture,
        ocr_fn=host.read_area,
        sleep=host.clock.sleep,
        detail_sink=detail_sink,
        read_detail_batch=host.read_roi_batch,
    )
    status = str(found.get("status"))
    if status == "stopped":
        raise Stopped
    if status == "selected_ready":
        performance, detail = found.get("performance") or {}, found.get("detail") or {}
        exclusions = CarExclusions(strategy, league, ranks)
        target = found.get("league") or league
        if exclusions.excludes(target, found.get("initial_detail_title"), performance.get("model")):
            status = "car_disabled"
        elif exclusions.active(target) and not performance.get("model"):
            status = "disabled_identity_unverified"
        if status != "selected_ready":
            found = dict(found, status=status)
    if status == "selected_ready":
        score = performance.get("rating")
        claim = Car(None, score if type(score) is int else None, detail.get("fuel_max"), detail.get("fuel_cur"))
        verified = (detail_sink.get("frame"), detail_sink.get("rows")) if detail_sink.get("rows") else None
        sel = host.chosen(claim, status, dict(
            league=found.get("league"),
            max_score=performance.get("max_rank"),
            raw=found,
        ), verified=verified)
        return sel, {}
    phase = "selection_failed:" + status
    verdict = classify_selection_outcome("classic", phase, dict(selection=found))
    info = dict(phase=phase, raw=found, availability=verdict.to_dict() if verdict else None)
    if verdict and verdict.kind == AVAIL_CONFIRMED_NO_FUEL:
        # The legacy classifier can default to no fuel even for lock-only attempts.
        dry = list(_classic_dry_cars(found, host, strategy, league))
        if dry or (found.get("card_counts") or {}).get("no_oil", 0) > 0:
            info["next_fuel_ready_at"] = fuel_ready_at(dry)
    empty = verdict is not None and verdict.kind != AVAIL_RECOGNITION_UNCERTAIN
    sel = Selection(Choice.EMPTY, status, facts=info) if empty else replace(_unsure(status), facts=info)
    return sel, info


def switch_detail_touchdrive_on(host: Any) -> bool:
    """Enable TouchDrive on a clean car-detail screen when currently OFF."""
    seen = host.identify(host.capture())
    if seen.page != "detail" or seen.facts.get("touchdrive") is not False or seen.risk.level:
        return False
    tx, ty = layout_of_frame(seen.obs.frame).point_to_canvas(
        MP_DETAIL_TD_ON_TAP_720P, "right", v_anchor="bottom"
    )
    if not host.tap(tx, ty):
        return False
    host.gateway.foreign_input()
    host.clock.sleep(0.45)
    after = host.identify(host.capture())
    return after.page == "detail" and not after.risk.level and after.facts.get("touchdrive") is True
