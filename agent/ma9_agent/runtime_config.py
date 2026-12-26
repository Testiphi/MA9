"""Load and validate the existing MA9 data sources for the Agent runtime."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .garage_profile import load_profile
from .race_strategy_schema import RaceStrategyCatalog, load_race_strategies
from .selection_strategy import load_strategy, load_personal_strategy


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    project_root: Path
    profile: dict[str, Any]
    rotation: dict[str, Any]
    tracks: dict[str, Any]
    selection_strategy: dict[str, Any] | None = None
    personal_selection: dict[str, Any] | None = None

    @classmethod
    def load(cls, project_root: str | Path, *, personal_strategy_path: Path | None = None,
             personal_account_label: str | None = None,
             personal_strategy_sha256: str | None = None) -> "RuntimeConfig":
        root = Path(project_root).resolve()
        personal_args = (personal_strategy_path, personal_account_label, personal_strategy_sha256)
        if any(value is not None for value in personal_args) and not all(value is not None for value in personal_args):
            raise ValueError("personal offline strategy requires path, account and SHA together")

        def read(relative: str) -> dict[str, Any]:
            path = root / relative
            with path.open("r", encoding="utf-8") as stream:
                value = json.load(stream)
            if value.get("schema_version") != 1:
                raise ValueError(f"unsupported schema in {path}")
            return value

        profile = read("data/multiplayer_profile.json")
        rotation = read("data/generated/champion_rotation.json")
        tracks = read("data/sources/multiplayer_tracks.json")
        if rotation.get("status") != "approved":
            raise ValueError("champion rotation has not been approved")
        if not rotation.get("groups"):
            raise ValueError("champion rotation contains no groups")
        if not tracks.get("tracks"):
            raise ValueError("track source contains no tracks")
        strategy_path = root / "config/selection_strategy.json"
        strategy = None
        personal = None
        if personal_strategy_path is not None:
            personal = load_personal_strategy(personal_strategy_path,
                account_label=personal_account_label, expected_sha256=personal_strategy_sha256,
                catalog=read("data/generated/vehicle_catalog.json"), rotation=rotation)
            strategy = personal["strategy"]
        elif strategy_path.is_file():
            catalog = read("data/generated/vehicle_catalog.json")
            garage_path = root / "config/garage.json"
            garage = load_profile(garage_path) if garage_path.is_file() else None
            strategy = load_strategy(strategy_path, catalog, rotation, garage)
        return cls(root, profile, rotation, tracks, strategy, personal)

    def summary(self) -> dict[str, Any]:
        return {
            "current_league": self.profile["current_league"],
            "supported_leagues": self.profile["supported_leagues"],
            "rotation_groups": len(self.rotation["groups"]),
            "vehicles": sum(len(group.get("vehicles", [])) for group in self.rotation["groups"]),
            "tracks": len(self.tracks["tracks"]),
            "selection_source": ("personal_offline" if self.personal_selection is not None else
                                 "account" if self.selection_strategy is not None else "approved_rotation"),
            "current_priority_count": (len(self.selection_strategy["priorities"][self.profile["current_league"]])
                                       if self.selection_strategy is not None else None),
        }

    def load_race_strategies(
        self,
        source: str | Path | None = None,
        *,
        data_root: str | Path | None = None,
    ) -> RaceStrategyCatalog:
        """Load optional v2/v1 race strategies from a named bundle, path, or default Gauntlet bundle.

        Named shortcuts:
          - ``"all"`` / ``"all_261"`` -> ``data/generated/all_261_strategies_v2.json`` (261 tracks)
          - ``"multiplayer"`` / ``"mp"`` -> ``data/generated/multiplayer_strategies_v2.json`` (178 tracks)
          - ``"gauntlet"`` -> ``data/generated/gauntlet_strategies_v2.json`` (83 tracks)
        """
        from .engine.resource_pack import ResourceResolver
        from .gauntlet_certification import apply_wins
        from .ma9_log import log

        resolver = ResourceResolver(self.project_root, data_root or self.project_root)
        named = {
            "all": "data/generated/all_261_strategies_v2.json",
            "all_261": "data/generated/all_261_strategies_v2.json",
            "multiplayer": "data/generated/multiplayer_strategies_v2.json",
            "mp": "data/generated/multiplayer_strategies_v2.json",
            "gauntlet": "data/generated/gauntlet_strategies_v2.json",
        }
        if source is not None:
            key = str(source).strip().lower()
            if key in named:
                rel = named[key]
                builtin = resolver.builtin_path(rel)
                resolved = resolver.resolve_resource(rel)
                if resolved.exists():
                    try:
                        return apply_wins(self.project_root, load_race_strategies(resolved))
                    except (OSError, ValueError) as exc:
                        if resolved == builtin or not builtin.exists():
                            raise
                        log("PKG", 3, "override_fallback", path=rel, reason=type(exc).__name__)
                        return apply_wins(self.project_root, load_race_strategies(builtin))
            p = Path(source)
            if not p.is_absolute() and (self.project_root / p).exists():
                return load_race_strategies(self.project_root / p)
            return load_race_strategies(source)
        for rel in (
            "data/generated/all_261_strategies_v2.json",
            "data/generated/gauntlet_strategies_v2.json",
            "config/race_strategies",
            "config/gauntlet_strategies_v2.json",
        ):
            candidate = self.project_root / rel
            if candidate.exists():
                return apply_wins(self.project_root, load_race_strategies(candidate))
        return RaceStrategyCatalog()


def load_resolved_strategies(
    bundle_root: str | Path,
    data_root: str | Path | None = None,
    rel_path: str = "data/generated/all_261_strategies_v2.json",
) -> RaceStrategyCatalog:
    """Load a strategy bundle via ``ResourceResolver`` with fail-closed fallback to ``bundle_root``."""
    from .engine.resource_pack import ResourceResolver
    from .ma9_log import log

    resolver = ResourceResolver(bundle_root, data_root)
    builtin = resolver.builtin_path(rel_path)
    resolved = resolver.resolve_resource(rel_path)
    try:
        return load_race_strategies(resolved)
    except (OSError, ValueError) as exc:
        if resolved == builtin:
            raise
        log("PKG", 3, "override_fallback", path=rel_path, reason=type(exc).__name__)
        return load_race_strategies(builtin)
