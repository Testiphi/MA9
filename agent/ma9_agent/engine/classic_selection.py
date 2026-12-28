"""Classic multiplayer car-strategy assembly, slot binding, and TouchDrive detail helper.

Extracted from ``host.py`` so ``ClassicHost`` and ``SeriesHost`` remain concise device
adapters while strategy construction, fuel-order advancement, and car-list selection
outcome classification live in one cohesive module.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping

from ..car_slots import LeagueOrders, SlotOrder, interface_slots, parse_car_slot_spec, read_slots
from ..cycle_policy import AVAIL_RECOGNITION_UNCERTAIN, classify_selection_outcome
from ..models import League
from ..mp_car_exclusions import CarExclusions
from ..mp_car_policy import (
    advance_fuel_order,
    build_effective_car_strategy,
    configure_fuel_policy,
    load_mp_car_selection_strategy,
)
from ..mp_car_selection import max_rank_catalog, stock_ranks
from ..mp_classic_screen import MP_DETAIL_TD_ON_TAP_720P
from ..viewport import layout_of_frame
from .evidence import Car
from .gateway import Stopped
from .mp_flow import Choice, Selection
from .resource_pack import ResourceResolver
from .session_hooks import _unsure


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
    strategy = build_effective_car_strategy(
        base,
        car_selection_mode=str(options.get("car_selection_mode", "smart_priority")),
        custom_priority_cars=options.get("custom_priority_cars"),
        zero_swipe_fast_reuse=options.get("zero_swipe_fast_reuse"),
        allow_lower_league_fallback=options.get("allow_lower_league_fallback"),
    )
    configure_fuel_policy(strategy, options.get("fuel_policy"))
    if options.get("allow_rank_fallback") is not None:
        strategy["allow_rank_fallback"] = bool(options["allow_rank_fallback"])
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
