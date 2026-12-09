"""Account priority editor model, independent of the desktop widget toolkit."""

from __future__ import annotations

import json
import os
import hashlib
from pathlib import Path
from typing import Any

from .garage_profile import load_profile, load_user_garage_scan
from .selection_strategy import LEAGUES, load_strategy, new_strategy, vehicle_index


class SelectionEditor:
    def __init__(self, root: Path, *, personal_garage_path: Path | None = None,
                 draft_path: Path | None = None):
        self.root = root.resolve()
        self.personal_source = None
        if (personal_garage_path is None) != (draft_path is None):
            raise ValueError("personal garage and isolated draft path must be supplied together")
        self.rotation = self._read("data/generated/champion_rotation.json")
        if personal_garage_path is None:
            self.catalog = self._read("data/generated/vehicle_catalog.json")
            self.garage = load_profile(self.root / "config/garage.json")
            self.path = self.root / "config/selection_strategy.json"
        else:
            source = Path(personal_garage_path).resolve()
            self.path = Path(draft_path).resolve()
            if ("config" in {part.casefold() for part in self.path.parts}
                    or self.path.is_relative_to(source.parent)):
                raise ValueError("personal draft must be outside config and the source scan directory")
            if self.rotation.get("status") != "approved":
                raise ValueError("personal draft requires the existing approved rotation")
            inputs = [source, source.parent / "scan-session.json",
                      source.parent / "effective-catalog.json",
                      self.root / "data/generated/champion_rotation.json"]
            pins = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in inputs}
            view = load_user_garage_scan(source)
            self.catalog, self.garage = view["catalog"], view["profile"]
            self.personal_source = {"path": str(source), "account_label": self.garage["account_label"],
                                    "scan_id": self.garage["scan_id"], "input_sha256": pins,
                                    "execution_certified": False}
            self._check_personal_inputs()
        self.vehicles = vehicle_index(self.catalog, self.rotation)
        self.default = new_strategy(self.catalog, self.rotation, self.garage)
        self.strategy = json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else self.default
        if self.personal_source is not None:
            if self.path.is_file() and self.strategy.get("personal_garage_source") != self.personal_source:
                raise ValueError("existing draft is not bound to this personal garage; choose a new draft path")
            self.strategy["personal_garage_source"] = self.personal_source
        if self.strategy.get("schema_version") != 1 or self.strategy.get("fallback") != "reverse":
            raise ValueError("unsupported selection strategy")
        if not isinstance(self.strategy.get("priorities"), dict):
            raise ValueError("selection strategy is missing priorities")
        self.complete()

    def _check_personal_inputs(self) -> None:
        if self.personal_source is not None:
            for path, digest in self.personal_source["input_sha256"].items():
                if hashlib.sha256(Path(path).read_bytes()).hexdigest() != digest:
                    raise ValueError("personal garage or approved rotation changed; reopen with a new draft")

    def _read(self, relative: str) -> dict[str, Any]:
        return json.loads((self.root / relative).read_text(encoding="utf-8"))

    def complete(self) -> None:
        """Keep manual ordering while appending newly scanned owned cars."""
        for rank in LEAGUES:
            eligible = self.default["priorities"][rank]
            old = self.strategy["priorities"].get(rank, [])
            if not isinstance(old, list):
                raise ValueError(f"invalid selection order for {rank}")
            current = list(dict.fromkeys(vehicle_id for vehicle_id in old if vehicle_id in eligible))
            current.extend(vehicle_id for vehicle_id in eligible if vehicle_id not in current)
            self.strategy["priorities"][rank] = current

    def move(self, rank: str, vehicle_id: str, direction: str) -> int:
        order = self.strategy["priorities"][rank]
        position = order.index(vehicle_id)
        target = {"up": max(0, position - 1), "down": min(len(order) - 1, position + 1),
                  "top": 0, "bottom": len(order) - 1}[direction]
        if direction in {"up", "down"}:
            order[position], order[target] = order[target], order[position]
        else:
            order.pop(position)
            order.insert(target, vehicle_id)
        return target

    def reset(self, rank: str) -> None:
        self.strategy["priorities"][rank] = self.default["priorities"][rank].copy()

    def save(self) -> None:
        self._check_personal_inputs()
        if self.personal_source is not None and self.strategy.get("personal_garage_source") != self.personal_source:
            raise ValueError("personal draft source binding changed")
        if self.personal_source is not None and self.path.is_file():
            existing = json.loads(self.path.read_text(encoding="utf-8"))
            if existing.get("personal_garage_source") != self.personal_source:
                raise ValueError("draft destination now belongs to another source; refusing to overwrite")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(self.strategy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        try:
            load_strategy(temporary, self.catalog, self.rotation, self.garage)
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def write_location_test(self, vehicle_id: str, direction: str, repeats: int = 3) -> Path:
        if self.personal_source is not None:
            raise ValueError("personal draft mode cannot prepare live vehicle location tests")
        if vehicle_id not in self.vehicles or not any(
                vehicle_id in ids for ids in self.strategy["priorities"].values()):
            raise ValueError("test vehicle must be confirmed owned")
        if direction not in {"start", "end"} or not 1 <= repeats <= 5:
            raise ValueError("invalid test direction or repeat count")
        destination = self.root / "config/vehicle_search_test.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema_version": 1, "vehicle_id": vehicle_id,
                   "from": direction, "repeats": repeats}
        temporary = destination.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, destination)
        return destination
