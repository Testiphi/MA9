"""Frozen v1 contract and Strategy Format v2 validator/loader for track strategies.

This module uses only the Python standard library and performs no OCR, clock
reading, or device I/O. It preserves the frozen v1 multiplayer table contract
unchanged while adding Strategy Format v2 (``schema_version: 2``) validation,
multi-format loading (single track JSON, per-track directory tree, aggregated
bundle JSON, or legacy v1 table), alias/status resolution, and benchmark
extraction for lineup planning.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, field
from enum import Enum
import json
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping, Sequence

from .race_controller import ActionKind


# ---------------------------------------------------------------------------
# Frozen v1 contract constants & schemas (kept backward-compatible)
# ---------------------------------------------------------------------------

MAX_PROGRESS_JUMP = 25
DEFAULT_NOT_AFTER_MARGIN = 10
NO_PROGRESS_TIMEOUT_MS = 1000
IDENTITY_HARD_LIMIT_MS = 15_000
DEFAULT_ONCE = True
DEFAULT_PAIR_DELAY_MS = 750
REQUIRED_ACTION_FIELDS = frozenset({"progress_gte", "action"})
OPTIONAL_ACTION_FIELDS = frozenset({"target", "pair_delay_ms", "once", "not_after"})

# Integer percentages match RaceController's existing progress interface;
# fractional thresholds must not be silently truncated by int(...).
ACTION_POINT_SCHEMA = {
    "type": "object",
    "required": sorted(REQUIRED_ACTION_FIELDS),
    "additionalProperties": False,
    "properties": {
        "progress_gte": {"type": "integer", "minimum": 0, "maximum": 100},
        "action": {"enum": [kind.value for kind in ActionKind]},
        "target": {
            "type": "array", "minItems": 2, "maxItems": 2,
            "prefixItems": [
                {"type": "integer", "minimum": 0, "maximum": 1279},
                {"type": "integer", "minimum": 0, "maximum": 719},
            ],
        },
        "pair_delay_ms": {"type": "integer", "minimum": 0, "default": DEFAULT_PAIR_DELAY_MS},
        "once": {"type": "boolean", "default": DEFAULT_ONCE},
        "not_after": {"type": "integer", "minimum": 0, "maximum": 100},
    },
    "allOf": [{"if": {"properties": {"action": {"const": ActionKind.TAP.value}}},
               "then": {"required": ["target"]}}],
}
STRATEGY_TABLE_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "propertyNames": {"type": "string", "pattern": r"\S"},
    "additionalProperties": {
        "type": "object",
        "propertyNames": {"type": "string", "pattern": r"\S"},
        "additionalProperties": {"type": "array", "items": ACTION_POINT_SCHEMA},
    },
}


# ---------------------------------------------------------------------------
# Strategy Format v2 (schema_version: 2) constants, dataclasses & schemas
# ---------------------------------------------------------------------------

STRATEGY_V2_SCHEMA_VERSION = 2
STRATEGY_V2_BUNDLE_FORMAT = "ma9_td_gauntlet_strategy_bundle_v2"
DEFAULT_BLUE_FALLBACK_MS = 480
# Recommended conservative blue-nitro timing for live emulator runs when a
# track strategy leaves blue_fallback_ms unset.
RECOMMENDED_BLUE_FALLBACK_MS = 650
DEFAULT_MAX_DRIFT_MS = 1400
DEFAULT_POST_360_DELAY_MS = 320
DEFAULT_ALLOWED_LIVE_STATUSES = ("verified_live", "scouted", "draft_3d_prior")


class TDActionKind(str, Enum):
    SWIPE_LEFT = "swipe_left"
    SWIPE_RIGHT = "swipe_right"
    TAP = "tap"
    HOLD_DRIFT = "hold_drift"
    DOUBLE_TAP_360 = "double_tap_360"
    NITRO_YELLOW = "nitro_yellow"
    NITRO_BLUE = "nitro_blue"
    NITRO_ORANGE = "nitro_orange"
    NITRO_SW = "nitro_sw"
    NITRO_CUT = "nitro_cut"
    NITRO_PAIR = "nitro_pair"


VALID_V2_ACTIONS = frozenset(kind.value for kind in TDActionKind)
VALID_V2_POST_NITRO = frozenset({"none", "yellow", "blue", "orange", "sw"})
VALID_V2_STATUSES = frozenset({"draft_3d_prior", "scouted", "verified_live"})
VALID_V2_BUCKETS = frozenset({"30s", "60s", "cyclic_or_long", "unknown"})

ALLOWED_V2_ACTION_FIELDS = frozenset(
    {
        "id",
        "progress_gte",
        "not_after",
        "once",
        "action",
        "target",
        "until_progress_gte",
        "max_duration_ms",
        "exit_nitro",
        "post_nitro",
        "post_delay_ms",
        "blue_fallback_ms",
        "require_sw",
        "pair_delay_ms",
        "note",
    }
)

ALLOWED_V2_NITRO_POLICY_FIELDS = frozenset(
    {
        "auto_sw",
        "auto_perfect_blue",
        "sw_suppress_ranges",
        "blue_suppress_ranges",
        "fallback_nitro_interval_ms",
        "min_nitro_for_fallback",
    }
)

ALLOWED_V2_TRACK_FIELDS = frozenset(
    {
        "schema_version",
        "city",
        "track",
        "aliases",
        "en_route_name",
        "city_asset",
        "event_id",
        "duration_bucket",
        "race_length_m",
        "status",
        "has_special_route",
        "special_route_note",
        "nitro_policy",
        "actions",
        "notes",
        "benchmarks",
    }
)


@dataclass
class NitroPolicyV2:
    auto_sw: bool = True
    auto_perfect_blue: bool = True
    sw_suppress_ranges: list[list[int]] = field(default_factory=list)
    blue_suppress_ranges: list[list[int]] = field(default_factory=list)
    fallback_nitro_interval_ms: int = 4500
    min_nitro_for_fallback: float = 0.35

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any] | None) -> "NitroPolicyV2":
        if not raw:
            return cls()
        return cls(
            auto_sw=bool(raw.get("auto_sw", True)),
            auto_perfect_blue=bool(raw.get("auto_perfect_blue", True)),
            sw_suppress_ranges=[[int(r[0]), int(r[1])] for r in raw.get("sw_suppress_ranges", [])],
            blue_suppress_ranges=[[int(r[0]), int(r[1])] for r in raw.get("blue_suppress_ranges", [])],
            fallback_nitro_interval_ms=int(raw.get("fallback_nitro_interval_ms", 4500)),
            min_nitro_for_fallback=float(raw.get("min_nitro_for_fallback", 0.35)),
        )


TRACK_STRATEGY_V2_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "MA9 TouchDrive Track Strategy v2",
    "type": "object",
    "required": ["schema_version", "city", "track", "nitro_policy", "actions"],
    "additionalProperties": False,
    "properties": {
        "schema_version": {"const": STRATEGY_V2_SCHEMA_VERSION},
        "city": {"type": "string", "minLength": 1},
        "track": {"type": "string", "minLength": 1},
        "aliases": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "en_route_name": {"type": "string"},
        "city_asset": {"type": "string"},
        "event_id": {"type": "integer"},
        "duration_bucket": {"enum": sorted(VALID_V2_BUCKETS)},
        "race_length_m": {"type": "number", "minimum": 0},
        "status": {"enum": sorted(VALID_V2_STATUSES)},
        "has_special_route": {"type": "boolean"},
        "special_route_note": {"type": ["string", "null"]},
        "notes": {"type": "string"},
        "nitro_policy": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "auto_sw": {"type": "boolean", "default": True},
                "auto_perfect_blue": {"type": "boolean", "default": True},
                "sw_suppress_ranges": {
                    "type": "array",
                    "items": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 2,
                        "items": {"type": "integer", "minimum": 0, "maximum": 100},
                    },
                },
                "blue_suppress_ranges": {
                    "type": "array",
                    "items": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 2,
                        "items": {"type": "integer", "minimum": 0, "maximum": 100},
                    },
                },
                "fallback_nitro_interval_ms": {"type": "integer", "minimum": 1000, "maximum": 30000},
                "min_nitro_for_fallback": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            },
        },
        "actions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["progress_gte", "action"],
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string"},
                    "progress_gte": {"type": "integer", "minimum": 0, "maximum": 100},
                    "not_after": {"type": "integer", "minimum": 0, "maximum": 100},
                    "once": {"type": "boolean", "default": True},
                    "action": {"enum": sorted(VALID_V2_ACTIONS)},
                    "target": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 2,
                        "prefixItems": [
                            {"type": "integer", "minimum": 0, "maximum": 1279},
                            {"type": "integer", "minimum": 0, "maximum": 719},
                        ],
                    },
                    "until_progress_gte": {"type": "integer", "minimum": 0, "maximum": 100},
                    "max_duration_ms": {"type": "integer", "minimum": 100, "maximum": 8000},
                    "exit_nitro": {"enum": sorted(VALID_V2_POST_NITRO)},
                    "post_nitro": {"enum": sorted(VALID_V2_POST_NITRO)},
                    "post_delay_ms": {"type": "integer", "minimum": 0, "maximum": 2000},
                    "blue_fallback_ms": {"type": "integer", "minimum": 100, "maximum": 1500},
                    "require_sw": {"type": "boolean"},
                    "pair_delay_ms": {"type": "integer", "minimum": 0, "maximum": 5000},
                    "note": {"type": "string"},
                },
            },
        },
        "benchmarks": {"type": "array", "items": {"type": "object"}},
    },
}

STRATEGY_BUNDLE_V2_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "MA9 TouchDrive Strategy Bundle v2",
    "type": "object",
    "required": ["schema_version", "tracks"],
    "properties": {
        "schema_version": {"const": STRATEGY_V2_SCHEMA_VERSION},
        "format": {"type": "string"},
        "total_tracks": {"type": "integer", "minimum": 0},
        "status_counts": {
            "type": "object",
            "additionalProperties": {"type": "integer", "minimum": 0},
        },
        "aliases": {
            "type": "object",
            "additionalProperties": {
                "type": "array",
                "minItems": 2,
                "maxItems": 2,
                "items": {"type": "string", "minLength": 1},
            },
        },
        "tracks": {
            "type": "object",
            "propertyNames": {"type": "string", "pattern": r"\S"},
            "additionalProperties": {
                "type": "object",
                "propertyNames": {"type": "string", "pattern": r"\S"},
                "additionalProperties": TRACK_STRATEGY_V2_JSON_SCHEMA,
            },
        },
    },
}


# ---------------------------------------------------------------------------
# Shared validation helpers
# ---------------------------------------------------------------------------

def _integer_in(value: Any, lower: int, upper: int | None = None) -> bool:
    return type(value) is int and value >= lower and (upper is None or value <= upper)


def _validate_point(point: Any) -> None:
    if not isinstance(point, dict) or not REQUIRED_ACTION_FIELDS <= point.keys():
        raise ValueError("action point requires progress_gte and action")
    if point.keys() - (REQUIRED_ACTION_FIELDS | OPTIONAL_ACTION_FIELDS):
        raise ValueError("unknown action point fields")
    if not _integer_in(point["progress_gte"], 0, 100):
        raise ValueError("progress_gte must be an integer percentage")
    if point["action"] not in [kind.value for kind in ActionKind]:
        raise ValueError("action must be an ActionKind value")
    if point["action"] == ActionKind.TAP and "target" not in point:
        raise ValueError("tap requires target")
    if "target" in point:
        target = point["target"]
        if (not isinstance(target, list) or len(target) != 2
                or not _integer_in(target[0], 0, 1279) or not _integer_in(target[1], 0, 719)):
            raise ValueError("target must be [x, y] in the normalized 1280x720 frame")
    if "pair_delay_ms" in point and not _integer_in(point["pair_delay_ms"], 0):
        raise ValueError("pair_delay_ms must be a nonnegative integer")
    if "once" in point and type(point["once"]) is not bool:
        raise ValueError("once must be boolean")
    if "not_after" in point and not _integer_in(point["not_after"], point["progress_gte"], 100):
        raise ValueError("not_after must be an integer between progress_gte and 100")


def validate_strategy_table(table: dict[str, Any] | None) -> None:
    """Raise ValueError for invalid v1 normalized data; None/{} mean no strategy.

    Equal thresholds are allowed and preserve input order. Leaf names must be
    globally unique. This does not mutate input or insert defaults; ingestion
    must materialize not_after=min(100, progress_gte+10) in its local copy.
    A malformed table is rejected here; the caller reports it and uses fallback.
    """
    if table is None:
        return
    if not isinstance(table, dict):
        raise ValueError("track strategy must be a normalized object, never raw text")
    leaves: set[str] = set()
    for major, tracks in table.items():
        if not isinstance(major, str) or not major.strip() or not isinstance(tracks, dict):
            raise ValueError("major map must have a nonempty name and an object of tracks")
        for name, points in tracks.items():
            if not isinstance(name, str) or not name.strip() or not isinstance(points, list):
                raise ValueError("track must have a nonempty name and an action list")
            if name in leaves:
                raise ValueError(f"duplicate track leaf: {name}")
            leaves.add(name)
            previous = -1
            for point in points:
                _validate_point(point)
                threshold = point["progress_gte"]
                if threshold < previous:
                    raise ValueError(f"track actions must be ordered by progress_gte: {name}")
                previous = threshold


def _validate_ranges_v2(ranges: Any, name: str) -> None:
    if not isinstance(ranges, list):
        raise ValueError(f"{name} must be a list of [start_pct, end_pct]")
    for item in ranges:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or not _integer_in(item[0], 0, 100)
            or not _integer_in(item[1], 0, 100)
            or item[0] > item[1]
        ):
            raise ValueError(f"{name} entry invalid (need [start, end] with 0<=start<=end<=100): {item!r}")


def validate_nitro_policy_v2(policy: Any) -> None:
    if not isinstance(policy, dict):
        raise ValueError("nitro_policy must be an object")
    unknown = set(policy.keys()) - ALLOWED_V2_NITRO_POLICY_FIELDS
    if unknown:
        raise ValueError(f"unknown nitro_policy fields: {sorted(unknown)}")
    for field_name in ("auto_sw", "auto_perfect_blue"):
        if field_name in policy and type(policy[field_name]) is not bool:
            raise ValueError(f"nitro_policy.{field_name} must be boolean")
    if "sw_suppress_ranges" in policy:
        _validate_ranges_v2(policy["sw_suppress_ranges"], "nitro_policy.sw_suppress_ranges")
    if "blue_suppress_ranges" in policy:
        _validate_ranges_v2(policy["blue_suppress_ranges"], "nitro_policy.blue_suppress_ranges")
    if "fallback_nitro_interval_ms" in policy and not _integer_in(policy["fallback_nitro_interval_ms"], 1000, 30000):
        raise ValueError("nitro_policy.fallback_nitro_interval_ms must be int in [1000, 30000]")
    if "min_nitro_for_fallback" in policy:
        value = policy["min_nitro_for_fallback"]
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not (0.0 <= float(value) <= 1.0):
            raise ValueError("nitro_policy.min_nitro_for_fallback must be float in [0.0, 1.0]")


def validate_action_point_v2(point: Any) -> None:
    if not isinstance(point, dict):
        raise ValueError("action point must be an object")
    if not REQUIRED_ACTION_FIELDS <= point.keys():
        raise ValueError("action point requires 'progress_gte' and 'action'")
    unknown = set(point.keys()) - ALLOWED_V2_ACTION_FIELDS
    if unknown:
        raise ValueError(f"unknown action point fields: {sorted(unknown)}")

    p_gte = point["progress_gte"]
    if not _integer_in(p_gte, 0, 100):
        raise ValueError(f"progress_gte must be integer in [0, 100], got {p_gte!r}")

    action = point["action"]
    if action not in VALID_V2_ACTIONS:
        raise ValueError(f"invalid action {action!r}; expected one of {sorted(VALID_V2_ACTIONS)}")

    if "once" in point and type(point["once"]) is not bool:
        raise ValueError("once must be boolean")
    if "not_after" in point and not _integer_in(point["not_after"], p_gte, 100):
        raise ValueError(f"not_after must be integer in [{p_gte}, 100]")
    if "id" in point and (not isinstance(point["id"], str) or not point["id"].strip()):
        raise ValueError("id must be a non-empty string")
    if "note" in point and not isinstance(point["note"], str):
        raise ValueError("note must be a string")

    if action == TDActionKind.TAP.value and "target" not in point:
        raise ValueError("action='tap' requires target=[x, y] in 1280x720")
    if "target" in point:
        target = point["target"]
        if (not isinstance(target, list) or len(target) != 2
                or not _integer_in(target[0], 0, 1279) or not _integer_in(target[1], 0, 719)):
            raise ValueError(f"target must be [x, y] integers in 1280x720, got {target!r}")

    if "until_progress_gte" in point and not _integer_in(point["until_progress_gte"], p_gte, 100):
        raise ValueError(f"until_progress_gte must be int in [{p_gte}, 100], got {point['until_progress_gte']!r}")
    if "max_duration_ms" in point and not _integer_in(point["max_duration_ms"], 100, 8000):
        raise ValueError("max_duration_ms must be int in [100, 8000]")
    if "exit_nitro" in point and point["exit_nitro"] not in VALID_V2_POST_NITRO:
        raise ValueError(f"exit_nitro must be in {sorted(VALID_V2_POST_NITRO)}")
    if "post_nitro" in point and point["post_nitro"] not in VALID_V2_POST_NITRO:
        raise ValueError(f"post_nitro must be in {sorted(VALID_V2_POST_NITRO)}")
    if "post_delay_ms" in point and not _integer_in(point["post_delay_ms"], 0, 2000):
        raise ValueError("post_delay_ms must be int in [0, 2000]")
    if "blue_fallback_ms" in point and not _integer_in(point["blue_fallback_ms"], 100, 1500):
        raise ValueError("blue_fallback_ms must be int in [100, 1500]")
    if "require_sw" in point and type(point["require_sw"]) is not bool:
        raise ValueError("require_sw must be boolean")
    if "pair_delay_ms" in point and not _integer_in(point["pair_delay_ms"], 0, 5000):
        raise ValueError("pair_delay_ms must be int in [0, 5000]")


def validate_track_strategy_v2(doc: Any) -> None:
    """Strictly validate a single TrackStrategyV2 JSON dict without mutating it."""
    if not isinstance(doc, dict):
        raise ValueError("track strategy v2 must be a JSON object")
    unknown = set(doc.keys()) - ALLOWED_V2_TRACK_FIELDS
    if unknown:
        raise ValueError(f"unknown track strategy fields: {sorted(unknown)}")
    if doc.get("schema_version") != STRATEGY_V2_SCHEMA_VERSION:
        raise ValueError(f"schema_version must be {STRATEGY_V2_SCHEMA_VERSION}, got {doc.get('schema_version')!r}")
    for req_field in ("city", "track"):
        if not isinstance(doc.get(req_field), str) or not doc[req_field].strip():
            raise ValueError(f"'{req_field}' must be a non-empty string")
    if "status" in doc and doc["status"] not in VALID_V2_STATUSES:
        raise ValueError(f"invalid status: {doc['status']!r}")
    if "duration_bucket" in doc and doc["duration_bucket"] not in VALID_V2_BUCKETS:
        raise ValueError(f"invalid duration_bucket: {doc['duration_bucket']!r}")
    if "aliases" in doc:
        if not isinstance(doc["aliases"], list) or not all(isinstance(a, str) and a.strip() for a in doc["aliases"]):
            raise ValueError("aliases must be a list of non-empty strings")
    if "has_special_route" in doc and type(doc["has_special_route"]) is not bool:
        raise ValueError("has_special_route must be boolean")
    if "special_route_note" in doc and doc["special_route_note"] is not None and not isinstance(doc["special_route_note"], str):
        raise ValueError("special_route_note must be string or null")
    if "benchmarks" in doc:
        if not isinstance(doc["benchmarks"], list) or not all(isinstance(b, dict) for b in doc["benchmarks"]):
            raise ValueError("benchmarks must be a list of objects")

    if "nitro_policy" not in doc:
        raise ValueError("track strategy v2 requires 'nitro_policy'")
    validate_nitro_policy_v2(doc["nitro_policy"])

    actions = doc.get("actions")
    if not isinstance(actions, list):
        raise ValueError("track strategy v2 requires 'actions' list")
    previous = -1
    for idx, point in enumerate(actions):
        try:
            validate_action_point_v2(point)
        except ValueError as exc:
            raise ValueError(f"{doc['city']}/{doc['track']} actions[{idx}]: {exc}") from exc
        if point["progress_gte"] < previous:
            raise ValueError(
                f"{doc['city']}/{doc['track']} actions must be non-decreasing in progress_gte "
                f"(actions[{idx}]={point['progress_gte']} < {previous})"
            )
        previous = point["progress_gte"]


def validate_strategy_bundle_v2(bundle: Any) -> None:
    """Validate an aggregated multi-track Strategy v2 bundle without mutating it."""
    if not isinstance(bundle, dict):
        raise ValueError("strategy bundle must be a JSON object")
    if bundle.get("schema_version") != STRATEGY_V2_SCHEMA_VERSION:
        raise ValueError(f"bundle schema_version must be {STRATEGY_V2_SCHEMA_VERSION}")
    tracks = bundle.get("tracks")
    if not isinstance(tracks, dict):
        raise ValueError("bundle requires 'tracks' mapping city -> track -> TrackStrategyV2")
    if "aliases" in bundle:
        aliases = bundle["aliases"]
        if not isinstance(aliases, dict):
            raise ValueError("bundle aliases must be an object")
        for key, value in aliases.items():
            if (not isinstance(key, str) or not key.strip()
                    or not isinstance(value, list) or len(value) != 2
                    or not all(isinstance(part, str) and part.strip() for part in value)):
                raise ValueError(f"invalid bundle alias entry: {key!r} -> {value!r}")
    leaves: set[str] = set()
    for city, city_map in tracks.items():
        if not isinstance(city, str) or not city.strip() or not isinstance(city_map, dict):
            raise ValueError(f"invalid city entry: {city!r}")
        for track, doc in city_map.items():
            if not isinstance(track, str) or not track.strip():
                raise ValueError(f"invalid track name under {city}")
            if track in leaves:
                raise ValueError(f"duplicate track leaf name across bundle: {track}")
            leaves.add(track)
            validate_track_strategy_v2(doc)
            if doc["city"] != city or doc["track"] != track:
                raise ValueError(f"key mismatch: ({city}, {track}) != ({doc['city']}, {doc['track']})")


# ---------------------------------------------------------------------------
# Stateless progress & window guards (shared by v1 and v2)
# ---------------------------------------------------------------------------

def progress_is_acceptable(previous: int, current: int | None, *, max_jump: int = MAX_PROGRESS_JUMP) -> bool:
    """A rejected frame must cause no strategy dispatch or baseline update.

    The caller initializes previous=0 at race start. Rejected/missing frames
    count toward its unreadable timeout; recovery compares to the last accepted
    value, never to the rejected value. No wall clock belongs in this module.
    """
    return (type(previous) is int and type(current) is int
            and 0 <= previous <= current <= 100
            and current - previous <= max_jump)


def action_window_status(point: Mapping[str, Any], progress: int) -> Literal["pending", "due", "missed"]:
    """Classify a validated point against an accepted reading, without dispatch.

    The upper bound is inclusive. The caller retires a missed point and records
    exactly one miss, including for once=False; it must never replay it later.
    """
    threshold = point["progress_gte"]
    if progress < threshold:
        return "pending"
    if progress > point.get("not_after", min(100, threshold + DEFAULT_NOT_AFTER_MARGIN)):
        return "missed"
    return "due"


def progress_in_ranges(progress: int | None, ranges: Sequence[Sequence[int]]) -> bool:
    if progress is None:
        return False
    return any(int(item[0]) <= progress <= int(item[1]) for item in ranges)


# ---------------------------------------------------------------------------
# Multi-format v2/v1 strategy loader, bundle builder & catalog resolver
# ---------------------------------------------------------------------------

def _upgrade_v1_table_to_bundle(table: dict[str, Any]) -> dict[str, Any]:
    """Convert a validated legacy v1 strategy table into an in-memory v2 bundle."""
    validate_strategy_table(table)
    tracks: dict[str, dict[str, dict[str, Any]]] = {}
    for major, minor_map in table.items():
        for minor, points in minor_map.items():
            v2_actions: list[dict[str, Any]] = []
            for idx, pt in enumerate(points):
                action = pt["action"]
                if action not in VALID_V2_ACTIONS:
                    raise ValueError(f"legacy v1 action {action!r} is not a racing action in v2")
                item: dict[str, Any] = {
                    "id": f"v1_{idx}",
                    "progress_gte": pt["progress_gte"],
                    "not_after": pt.get("not_after", min(100, pt["progress_gte"] + DEFAULT_NOT_AFTER_MARGIN)),
                    "once": pt.get("once", DEFAULT_ONCE),
                    "action": action,
                }
                if "target" in pt:
                    item["target"] = list(pt["target"])
                if "pair_delay_ms" in pt:
                    item["pair_delay_ms"] = pt["pair_delay_ms"]
                v2_actions.append(item)
            tracks.setdefault(major, {})[minor] = {
                "schema_version": STRATEGY_V2_SCHEMA_VERSION,
                "city": major,
                "track": minor,
                "aliases": [],
                "status": "verified_live",
                "nitro_policy": NitroPolicyV2().to_dict(),
                "actions": v2_actions,
                "benchmarks": [],
            }
    bundle = {
        "schema_version": STRATEGY_V2_SCHEMA_VERSION,
        "format": STRATEGY_V2_BUNDLE_FORMAT,
        "total_tracks": sum(len(v) for v in tracks.values()),
        "status_counts": {"verified_live": sum(len(v) for v in tracks.values())} if tracks else {},
        "aliases": {},
        "tracks": tracks,
    }
    validate_strategy_bundle_v2(bundle)
    return bundle


def load_track_strategy_v2(path: str | Path) -> dict[str, Any]:
    """Load and validate a single TrackStrategyV2 JSON file."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_track_strategy_v2(doc)
    return doc


def build_strategy_bundle_v2(strategies_dir: str | Path) -> dict[str, Any]:
    """Aggregate per-track ``<city>/<track>.json`` v2 files into a validated bundle."""
    root = Path(strategies_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"strategy directory not found: {root}")
    tracks: dict[str, dict[str, dict[str, Any]]] = {}
    aliases: dict[str, list[str]] = {}
    status_counts: dict[str, int] = {}

    for json_file in sorted(root.rglob("*.json")):
        doc = load_track_strategy_v2(json_file)
        city, track = doc["city"], doc["track"]
        tracks.setdefault(city, {})[track] = doc
        status = doc.get("status", "draft_3d_prior")
        status_counts[status] = status_counts.get(status, 0) + 1
        for alt in doc.get("aliases", []):
            aliases[f"{city}/{alt}"] = [city, track]

    bundle: dict[str, Any] = {
        "schema_version": STRATEGY_V2_SCHEMA_VERSION,
        "format": STRATEGY_V2_BUNDLE_FORMAT,
        "total_tracks": sum(len(v) for v in tracks.values()),
        "status_counts": status_counts,
        "aliases": aliases,
        "tracks": tracks,
    }
    validate_strategy_bundle_v2(bundle)
    return bundle


def export_v1_compat_table(bundle: dict[str, Any]) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Downgrade a Strategy v2 bundle to legacy MA9 v1 ``race_strategy_schema`` table format."""
    validate_strategy_bundle_v2(bundle)
    out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for city, city_map in bundle["tracks"].items():
        for track, doc in city_map.items():
            pts_v1: list[dict[str, Any]] = []
            for action_doc in doc["actions"]:
                act = action_doc["action"]
                p_gte = int(action_doc["progress_gte"])
                not_after = int(action_doc.get("not_after", min(100, p_gte + DEFAULT_NOT_AFTER_MARGIN)))
                once = bool(action_doc.get("once", True))
                if act == TDActionKind.TAP.value:
                    pts_v1.append({
                        "progress_gte": p_gte,
                        "action": "tap",
                        "target": list(action_doc["target"]),
                        "once": once,
                        "not_after": not_after,
                    })
                elif act == TDActionKind.SWIPE_LEFT.value:
                    pts_v1.append({
                        "progress_gte": p_gte,
                        "action": "tap",
                        "target": [563, 127],
                        "once": once,
                        "not_after": not_after,
                    })
                elif act == TDActionKind.SWIPE_RIGHT.value:
                    pts_v1.append({
                        "progress_gte": p_gte,
                        "action": "tap",
                        "target": [717, 127],
                        "once": once,
                        "not_after": not_after,
                    })
                elif act in (
                    TDActionKind.NITRO_YELLOW.value,
                    TDActionKind.NITRO_BLUE.value,
                    TDActionKind.NITRO_ORANGE.value,
                    TDActionKind.NITRO_SW.value,
                    TDActionKind.NITRO_PAIR.value,
                ):
                    delay = int(
                        action_doc.get(
                            "pair_delay_ms",
                            action_doc.get(
                                "blue_fallback_ms",
                                120 if act in ("nitro_orange", "nitro_sw") else DEFAULT_PAIR_DELAY_MS,
                            ),
                        )
                    )
                    pts_v1.append({
                        "progress_gte": p_gte,
                        "action": "nitro_pair",
                        "pair_delay_ms": delay,
                        "once": once,
                        "not_after": not_after,
                    })
            out.setdefault(city, {})[track] = pts_v1
    validate_strategy_table(out)
    return out


class RaceStrategyCatalog:
    """In-memory index over validated Strategy v2 (or upgraded v1) track documents."""

    def __init__(self, bundle: dict[str, Any] | None = None, *, source_format: str = "empty") -> None:
        if bundle is None:
            bundle = {
                "schema_version": STRATEGY_V2_SCHEMA_VERSION,
                "format": STRATEGY_V2_BUNDLE_FORMAT,
                "total_tracks": 0,
                "status_counts": {},
                "aliases": {},
                "tracks": {},
            }
        else:
            validate_strategy_bundle_v2(bundle)
            bundle = deepcopy(bundle)

        self.bundle = bundle
        self.source_format = source_format
        self._by_pair: dict[tuple[str, str], dict[str, Any]] = {}
        self._alias_pairs: dict[tuple[str, str], tuple[str, str]] = {}
        self._by_leaf: dict[str, list[tuple[str, str]]] = {}

        for city, city_map in bundle["tracks"].items():
            for track, doc in city_map.items():
                pair = (city, track)
                self._by_pair[pair] = doc
                self._by_leaf.setdefault(track, []).append(pair)
                for alt in doc.get("aliases", []):
                    self._alias_pairs[(city, alt)] = pair
                    self._by_leaf.setdefault(alt, []).append(pair)

        for key, target in (bundle.get("aliases") or {}).items():
            target_pair = (target[0], target[1])
            if target_pair not in self._by_pair:
                continue
            if "/" in key:
                alt_city, alt_track = key.split("/", 1)
                self._alias_pairs[(alt_city, alt_track)] = target_pair
                if target_pair not in self._by_leaf.get(alt_track, ()):
                    self._by_leaf.setdefault(alt_track, []).append(target_pair)

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> "RaceStrategyCatalog":
        """Load from an already-parsed v2 bundle, single v2 track, or legacy v1 table."""
        if payload is None or payload == {}:
            return cls(None, source_format="empty")
        if not isinstance(payload, dict):
            raise ValueError("race strategy payload must be a JSON object")

        version = payload.get("schema_version")
        if version == STRATEGY_V2_SCHEMA_VERSION:
            if "tracks" in payload:
                validate_strategy_bundle_v2(payload)
                return cls(payload, source_format="v2_bundle")
            validate_track_strategy_v2(payload)
            city, track = payload["city"], payload["track"]
            status = payload.get("status", "draft_3d_prior")
            aliases = {f"{city}/{alt}": [city, track] for alt in payload.get("aliases", [])}
            bundle = {
                "schema_version": STRATEGY_V2_SCHEMA_VERSION,
                "format": STRATEGY_V2_BUNDLE_FORMAT,
                "total_tracks": 1,
                "status_counts": {status: 1},
                "aliases": aliases,
                "tracks": {city: {track: payload}},
            }
            return cls(bundle, source_format="v2_track")
        if version is not None:
            raise ValueError(f"unsupported race strategy schema_version: {version!r}")

        # No schema_version -> legacy v1 table {major: {minor: [point, ...]}}
        return cls(_upgrade_v1_table_to_bundle(payload), source_format="v1_compat")

    @classmethod
    def load(cls, source: str | Path | dict[str, Any] | None) -> "RaceStrategyCatalog":
        """Load strategies from a directory tree, bundle JSON, single track JSON, v1 JSON, or dict."""
        if source is None:
            return cls(None, source_format="empty")
        if isinstance(source, dict):
            return cls.from_payload(source)
        path = Path(source)
        if path.is_dir():
            return cls(build_strategy_bundle_v2(path), source_format="v2_dir")
        if not path.is_file():
            raise FileNotFoundError(f"race strategy source not found: {path}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_payload(payload)

    @property
    def total_tracks(self) -> int:
        return len(self._by_pair)

    def status_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for doc in self._by_pair.values():
            st = str(doc.get("status", "draft_3d_prior"))
            counts[st] = counts.get(st, 0) + 1
        return counts

    def resolve_pair(
        self,
        city: str | None,
        track: str | None,
        *,
        allow_leaf_fallback: bool = True,
    ) -> tuple[str, str] | None:
        """Resolve a (city, track) pair using exact match, aliases, or unique leaf fallback."""
        c = (city or "").strip()
        t = (track or "").strip()
        if not t:
            return None
        if c:
            if (c, t) in self._by_pair:
                return (c, t)
            if (c, t) in self._alias_pairs:
                return self._alias_pairs[(c, t)]
        if allow_leaf_fallback:
            matches = self._by_leaf.get(t, [])
            if len(matches) == 1:
                return matches[0]
        return None

    def get(
        self,
        city: str | None,
        track: str | None,
        *,
        allowed_statuses: Iterable[str] | None = DEFAULT_ALLOWED_LIVE_STATUSES,
        allow_leaf_fallback: bool = True,
    ) -> dict[str, Any] | None:
        """Return a deep copy of the resolved TrackStrategyV2 if its status is permitted."""
        pair = self.resolve_pair(city, track, allow_leaf_fallback=allow_leaf_fallback)
        if pair is None:
            return None
        doc = self._by_pair[pair]
        if allowed_statuses is not None:
            allowed = set(allowed_statuses)
            if doc.get("status", "draft_3d_prior") not in allowed:
                return None
        return deepcopy(doc)

    def extract_td_live_scores(
        self,
        *,
        allowed_statuses: Iterable[str] | None = DEFAULT_ALLOWED_LIVE_STATUSES,
        mode: str = "strategy_v2",
    ) -> dict[tuple[str, str], dict[str, float]]:
        """Extract best measured lap times keyed by ``(city, track) -> {nickname: seconds}``.

        Also indexes known track aliases under the same score map so lineup
        planners using either canonical or aliased track names find the scores.
        """
        allowed = set(allowed_statuses) if allowed_statuses is not None else None
        scores: dict[tuple[str, str], dict[str, float]] = {}
        for pair, doc in self._by_pair.items():
            if allowed is not None and doc.get("status", "draft_3d_prior") not in allowed:
                continue
            per_car: dict[str, float] = {}
            for bm in doc.get("benchmarks") or []:
                if mode and bm.get("mode") != mode:
                    continue
                car_key = bm.get("nickname") or bm.get("car")
                time_val = bm.get("official_time_s")
                if not isinstance(car_key, str) or not car_key.strip():
                    continue
                if not isinstance(time_val, (int, float)) or isinstance(time_val, bool):
                    continue
                t_s = float(time_val)
                if t_s <= 0:
                    continue
                prev = per_car.get(car_key)
                if prev is None or t_s < prev:
                    per_car[car_key] = t_s
            if not per_car:
                continue
            scores[pair] = dict(per_car)
            for alt in doc.get("aliases", []):
                scores.setdefault((pair[0], alt), dict(per_car))
        return scores

    def export_v1_compat(self) -> dict[str, dict[str, list[dict[str, Any]]]]:
        return export_v1_compat_table(self.bundle)


def load_race_strategies(source: str | Path | dict[str, Any] | None) -> RaceStrategyCatalog:
    """Convenience entry point to load v2 directory/bundle/track or v1 table strategies."""
    return RaceStrategyCatalog.load(source)
