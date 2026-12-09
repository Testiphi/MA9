"""Account-specific vehicle priorities shared by the UI and multiplayer builder.

The saved lists are ordered for the *player's current league*. A lower-league car
may be preferred before a car from the current league. Unknown ownership never
means unowned in the garage, but it cannot be selected by an account strategy.
"""

from __future__ import annotations

import json
import hashlib
from pathlib import Path
from typing import Any

from .garage_profile import owned_vehicle_ids, load_user_garage_scan
from .models import League


LEAGUES = tuple(league.label for league in League)


def vehicle_index(catalog: dict[str, Any], rotation: dict[str, Any]) -> dict[str, dict[str, str]]:
    result = {row["id"]: {"catalog_id": row["id"], "title": row["title"], "league": row["league"]}
              for row in catalog["vehicles"]}
    # Approved rotation contains reviewed league overrides for a few vehicles.
    for group in rotation["groups"]:
        for vehicle in group["vehicles"]:
            result[vehicle["catalog_id"]]["league"] = group["league"]
    return result


def default_priorities(rotation: dict[str, Any], owned_ids: set[str] | None = None) -> dict[str, list[str]]:
    groups = {group["league"]: sorted(group["vehicles"], key=lambda item: item["order"])
              for group in rotation["groups"]}
    return {
        current: [vehicle["catalog_id"]
                  for rank in reversed(LEAGUES[:index + 1])
                  for vehicle in groups.get(rank, [])
                  if owned_ids is None or vehicle["catalog_id"] in owned_ids]
        for index, current in enumerate(LEAGUES)
    }


def new_strategy(catalog: dict[str, Any], rotation: dict[str, Any],
                 garage: dict[str, Any]) -> dict[str, Any]:
    """Seed every player league with all confirmed-owned compatible cars.

    The approved recommendations remain first; the rest follow catalog order
    within each vehicle league until the user changes the order in the UI.
    """
    owned = owned_vehicle_ids(garage)
    indexed = vehicle_index(catalog, rotation)
    recommended = default_priorities(rotation, owned)
    priorities: dict[str, list[str]] = {}
    for current in LEAGUES:
        allowed = {vehicle_id for vehicle_id in owned if vehicle_id in indexed
                   and League.from_label(indexed[vehicle_id]["league"]) <= League.from_label(current)}
        ordered = list(recommended[current])
        seen = set(ordered)
        for rank in reversed(LEAGUES[:LEAGUES.index(current) + 1]):
            for row in catalog["vehicles"]:
                vehicle_id = row["id"]
                if vehicle_id in allowed and indexed[vehicle_id]["league"] == rank and vehicle_id not in seen:
                    ordered.append(vehicle_id)
                    seen.add(vehicle_id)
        priorities[current] = ordered
    return {"schema_version": 1, "fallback": "reverse", "priorities": priorities}


def load_strategy(path: Path, catalog: dict[str, Any], rotation: dict[str, Any],
                  garage: dict[str, Any] | None) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    strategy = json.loads(path.read_text(encoding="utf-8"))
    if strategy.get("schema_version") != 1 or strategy.get("fallback") != "reverse":
        raise ValueError(f"unsupported selection strategy: {path}")
    priorities = strategy.get("priorities")
    if not isinstance(priorities, dict) or set(priorities) != set(LEAGUES):
        raise ValueError("selection strategy must contain all nine player leagues")
    if garage is None:
        raise ValueError("account selection strategy requires a garage profile")
    vehicles = vehicle_index(catalog, rotation)
    owned = owned_vehicle_ids(garage)
    for current, ids in priorities.items():
        if not isinstance(ids, list) or any(not isinstance(vehicle_id, str) for vehicle_id in ids):
            raise ValueError(f"invalid priority list for {current}")
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate vehicle in {current} priorities")
        for vehicle_id in ids:
            if vehicle_id not in vehicles:
                raise ValueError(f"unknown vehicle ID in {current} priorities: {vehicle_id}")
            if vehicle_id not in owned:
                raise ValueError(f"vehicle is not confirmed owned in {current} priorities: {vehicle_id}")
            if League.from_label(vehicles[vehicle_id]["league"]) > League.from_label(current):
                raise ValueError(f"vehicle is above {current}: {vehicle_id}")
    return strategy


def planned_vehicles(current: str, catalog: dict[str, Any], rotation: dict[str, Any],
                     strategy: dict[str, Any] | None = None) -> list[dict[str, str]]:
    indexed = vehicle_index(catalog, rotation)
    ids = (strategy["priorities"][current] if strategy is not None
           else default_priorities(rotation)[current])
    return [indexed[vehicle_id].copy() for vehicle_id in ids]


def load_personal_strategy(path: Path, *, account_label: str, expected_sha256: str,
                           catalog: dict[str, Any], rotation: dict[str, Any]) -> dict[str, Any]:
    """Explicit read-only KW draft adapter; never activates or certifies execution."""
    path = Path(path)
    if not path.is_absolute() or not isinstance(account_label, str) or not account_label.strip():
        raise ValueError("personal strategy requires an absolute path and explicit account label")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("personal strategy SHA mismatch")
    snapshot = json.loads(raw)
    binding = snapshot.get("personal_garage_source")
    if (not isinstance(binding, dict) or set(binding) != {
            "path", "account_label", "scan_id", "input_sha256", "execution_certified"}
            or not isinstance(binding["path"], str)
            or binding["account_label"] != account_label or binding["execution_certified"] is not False):
        raise ValueError("invalid personal strategy account/source binding")
    source = Path(binding["path"])
    pins = binding["input_sha256"]
    if not source.is_absolute() or not isinstance(pins, dict) or len(pins) != 4:
        raise ValueError("personal strategy requires four explicit input pins")
    required = {str(source), str(source.parent / "scan-session.json"),
                str(source.parent / "effective-catalog.json")}
    if not required <= set(pins):
        raise ValueError("personal garage/session/catalog pins missing")
    rotation_path = Path(next(iter(set(pins) - required)))
    if not rotation_path.is_absolute() or rotation_path.name != "champion_rotation.json":
        raise ValueError("invalid pinned personal rotation path")

    def check_inputs():
        for filename, digest in pins.items():
            if not Path(filename).is_absolute() or hashlib.sha256(Path(filename).read_bytes()).hexdigest() != digest:
                raise ValueError("personal strategy input SHA mismatch")

    check_inputs()
    view = load_user_garage_scan(source)
    garage = view["profile"]
    pinned_rotation = json.loads(rotation_path.read_bytes())
    if (garage.get("account_label") != account_label or garage.get("scan_id") != binding["scan_id"]
            or view["catalog"] != catalog or pinned_rotation != rotation
            or rotation.get("status") != "approved"):
        raise ValueError("personal strategy account/scan/runtime catalog or rotation mismatch")
    strategy = load_strategy(path, view["catalog"], pinned_rotation, garage)
    if strategy != snapshot:
        raise ValueError("personal strategy changed while reading")
    check_inputs()
    if path.read_bytes() != raw:
        raise ValueError("personal strategy changed while reading")
    return {"strategy": strategy, "catalog": view["catalog"], "rotation": pinned_rotation,
            "garage": garage, "source_binding": binding, "strategy_path": str(path),
            "strategy_sha256": expected_sha256, "execution_certified": False}
