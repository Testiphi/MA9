"""Read priority options before mode-specific adapters filter Android task parameters."""
from __future__ import annotations

from copy import deepcopy
import json
import math
import os
from pathlib import Path
from typing import Mapping

from .account_memo import get_account_memo_store
from .account_memo_boundaries import LEAGUES, normalize_league_key, read_json, resolve_account_memo_path

_ACTIVE = {}


def _parse(payload):
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (ValueError, RecursionError):
            return None
    return payload if isinstance(payload, Mapping) else None


def _leaf(row):
    out = {}
    for prefix in ("ordered", "preferred", "blacklisted"):
        for suffix in ("ids", "titles"):
            key = f"{prefix}_{suffix}"
            values = row.get(key)
            if isinstance(values, list):
                out[key] = list(dict.fromkeys(v.strip() for v in values if isinstance(v, str) and v.strip()))
    if "empty_fuel_behavior" in row:
        wait = row["empty_fuel_behavior"] == "wait_selected"
        out["empty_fuel_behavior"] = "wait_selected" if wait else "fallback_auto"
    return out


def _normalize(payload):
    result = {}
    for key, value in payload.items():
        if not isinstance(key, str) or not isinstance(value, Mapping):
            continue
        key = key.strip().lower()
        if key in ("loot", "credits", "hunt", "condition", "mp2_trial"):
            result[key] = _leaf(value)
        elif key in ("mp1", "cups"):
            scopes = {}
            for scope, row in value.items():
                if not isinstance(scope, str) or not isinstance(row, Mapping):
                    continue
                label = normalize_league_key(scope) if key == "mp1" else scope.strip().upper()
                if label in (LEAGUES.values() if key == "mp1" else ("D", "C", "B", "A", "S")):
                    scopes[label] = _leaf(row)
            result[key] = scopes
    return result


def get_active_car_priority_overrides() -> dict:
    return deepcopy(_ACTIVE)


def set_active_car_priority_overrides(payload):
    global _ACTIVE
    _ACTIVE = _normalize(_parse(payload) or {})


def parse_car_priority_overrides(options=None, data_dir: str | Path | None = None) -> dict:
    """An explicit empty object clears prior preferences, even with an older file on disk."""
    raw = (options.get("car_priority_overrides") if isinstance(options, Mapping)
           else getattr(options, "car_priority_overrides", None))
    for source in (raw, os.environ.get("MA9_CAR_PRIORITY_JSON")):
        if (payload := _parse(source)) is not None:
            return _normalize(payload)
    if not isinstance(data_dir, (str, Path)) or not data_dir:
        data_dir = os.environ.get("MA9_DATA_DIR") or None
    state = resolve_account_memo_path(data_dir).parent
    return _normalize(read_json(state / "car_priority_overrides.json"))


def sync_bridge_options(options, data_dir=None):
    global _ACTIVE
    _ACTIVE = parse_car_priority_overrides(options, data_dir)
    get = options.get if isinstance(options, Mapping) else lambda key, default=None: getattr(options, key, default)
    enabled = get("pass_free_enabled", get("allow_pass_free_refill", False))
    get_account_memo_store().sync_ui_pass_toggle(enabled is True or str(enabled).lower() in ("1", "true"))


def _task_options(mode, source):
    """Allow only typed, mode-specific host overrides. A named hunt always wins."""
    get = source.get if isinstance(source, Mapping) else lambda key, default=None: getattr(source, key, default)
    def positive(value):
        return value if type(value) in (int, float) and 0 < value < math.inf else 0

    minutes = get("task_slice_minutes") if mode in (
        "daily.loot", "daily_loot", "loot", "daily.cups", "daily.hunt", "daily.hunt_native", "daily.condition",
        "classic", "series.classic", "series.trial", "gauntlet") else 0
    options = {"task_slice_minutes": positive(minutes)}
    if mode in ("daily.loot", "daily_loot", "loot"):
        options.update(credit_sink_mode=get("credit_sink_mode") is True, preempt_at_epoch=positive(get("preempt_at_epoch")))
    elif mode in ("daily.hunt", "daily.hunt_native"):
        car = next((value.strip() for value in (get("target_car"), get("hunt_car"), get("car"), get("car_name"))
                    if isinstance(value, str) and value.strip()), None)
        if car:
            options["car"] = car
        options["hunt_all_open"] = not car and get("hunt_all_open", True) is True
    return options
