"""Strict pure-data schema validation and builders for MA9 route share codes (`MA9R1`).

Contains zero executable hooks, zero ``maa`` imports, and zero I/O. Enforces:
- Strict allowlists on every JSON object (envelope, metadata, Strategy v2, Daily Loot);
- Defense-in-depth denylist rejecting reflection/code/shell/script keys and NUL/control chars;
- Exact coordinate (1280x720), progress (0..100, non-decreasing), timing, and count caps.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import math
import re
from typing import Any, Mapping

from .resource_pack import FORBIDDEN_JSON_KEYS, VALID_LOOT_OPS

SHARE_PREFIX = "MA9R1:"
SHARE_FORMAT = "ma9_route_share"
PROTOCOL_VERSION = 1

KIND_STRATEGY_V2 = "strategy_v2"
KIND_DAILY_LOOT = "daily_loot"
VALID_KINDS: frozenset[str] = frozenset({KIND_STRATEGY_V2, KIND_DAILY_LOOT})

MAX_SHARE_CODE_CHARS = 24_576
MAX_WIRE_BYTES = 16_384
MAX_PAYLOAD_BYTES = 32_768
MAX_JSON_DEPTH = 12
MAX_ACTIONS = 200
MAX_SUPPRESS_RANGES = 32
MAX_ALIASES = 16
MAX_NAME_LEN = 96
MAX_ID_LEN = 64
MAX_NOTE_LEN = 512
MAX_TRACK_NOTES_LEN = 2048
MAX_EVENT_ID = 999_999
MAX_X = 1279
MAX_Y = 719
MAX_LOOT_MS = 300_000.0
MAX_LOOT_DURATION_MS = 15_000.0
MAX_LOOT_RATING = 10_000

VALID_STRATEGY_V2_ACTIONS: frozenset[str] = frozenset({
    "swipe_left", "swipe_right", "tap", "hold_drift", "double_tap_360",
    "nitro_yellow", "nitro_blue", "nitro_orange", "nitro_sw", "nitro_cut", "nitro_pair",
})
VALID_POST_NITRO: frozenset[str] = frozenset({"none", "yellow", "blue", "orange", "sw"})
VALID_STATUSES: frozenset[str] = frozenset({"draft_3d_prior", "scouted", "verified_live"})
VALID_BUCKETS: frozenset[str] = frozenset({"30s", "60s", "cyclic_or_long", "unknown"})

_ENVELOPE_KEYS = frozenset({"format", "version", "kind", "city", "track", "event_id", "meta", "strategy", "loot"})
_META_KEYS = frozenset({"title", "author", "summary", "created_at", "version", "track_key",
                        "display_name", "car_tag", "lap_time_ms"})
_STRATEGY_KEYS = frozenset({
    "nitro_policy", "actions", "aliases", "en_route_name", "city_asset",
    "duration_bucket", "race_length_m", "status", "has_special_route", "special_route_note", "notes",
})
_NITRO_POLICY_KEYS = frozenset({
    "auto_sw", "auto_perfect_blue", "sw_suppress_ranges",
    "blue_suppress_ranges", "fallback_nitro_interval_ms", "min_nitro_for_fallback",
})
_V2_ACTION_KEYS = frozenset({
    "id", "progress_gte", "not_after", "once", "action", "target", "until_progress_gte",
    "max_duration_ms", "exit_nitro", "post_nitro", "post_delay_ms", "blue_fallback_ms",
    "require_sw", "pair_delay_ms", "note",
})
_LOOT_BODY_KEYS = frozenset({
    "route_id", "reason_prefix", "independent_drift", "ktm_only",
    "allow_ds_unrated_verified", "requires_loading_ocr", "actions",
    "variant_key", "vehicle_title", "rating",
})
_LOOT_ACTION_KEYS = frozenset({"op", "progress", "ms", "xy", "duration_ms", "end", "anchor_ms"})

FORBIDDEN_EXEC_KEYS: frozenset[str] = frozenset(k.lower() for k in FORBIDDEN_JSON_KEYS) | frozenset({
    "__proto__", "__import__", "__builtins__", "__globals__", "constructor", "prototype",
    "compile", "command", "shell", "script", "code", "bytecode", "callable", "lambda",
    "hook", "hooks", "module", "import", "pickle", "syscall", "system", "entrypoint",
    "binary", "payload_code", "adb", "sh",
})

_SAFE_IDENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,95}$")
_SAFE_ACTION_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")


@dataclass(frozen=True)
class DecodedRouteShare:
    """Verified, immutable result of decoding an ``MA9R1:<base64url>`` route share code."""

    version: int
    kind: str
    city: str
    track: str
    event_id: int | None
    sha256: str
    payload: dict[str, Any]
    action_count: int
    wire_bytes: int
    raw_bytes: int
    route_id: str | None = None
    variant_key: str | None = None

    def summary_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "version": self.version,
            "kind": self.kind,
            "city": self.city,
            "track": self.track,
            "event_id": self.event_id,
            "sha256": self.sha256,
            "action_count": self.action_count,
            "wire_bytes": self.wire_bytes,
            "raw_bytes": self.raw_bytes,
        }
        if "meta" in self.payload:
            out["meta"] = self.payload["meta"]
        if self.route_id is not None:
            out["route_id"] = self.route_id
        if self.variant_key is not None:
            out["variant_key"] = self.variant_key
        return out


def no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key rejected: {key!r}")
        out[key] = val
    return out


def reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant rejected: {token!r}")


def scan_safe_tree(obj: Any, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise ValueError(f"JSON nesting exceeds max depth {MAX_JSON_DEPTH}")
    if isinstance(obj, dict):
        for key, val in obj.items():
            if not isinstance(key, str):
                raise ValueError("JSON keys must be strings")
            if key.lower() in FORBIDDEN_EXEC_KEYS or key.startswith("__"):
                raise ValueError(f"forbidden executable/reflection key rejected: {key!r}")
            scan_safe_tree(val, depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            scan_safe_tree(item, depth + 1)
    elif isinstance(obj, str) and "\x00" in obj:
        raise ValueError("NUL byte rejected in route payload")


def _check_keys(obj: Any, allowed: frozenset[str], name: str, required: tuple[str, ...] = ()) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{name} must be a JSON object")
    missing = [k for k in required if k not in obj]
    if missing:
        raise ValueError(f"{name} missing required field(s): {missing}")
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise ValueError(f"{name} has unsupported field(s): {unknown}")
    return obj


def _check_int(val: Any, lo: int, hi: int, name: str) -> int:
    if type(val) is not int or not (lo <= val <= hi):
        raise ValueError(f"{name} must be integer in [{lo}, {hi}], got {val!r}")
    return val


def _check_num(val: Any, lo: float, hi: float, name: str) -> int | float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} must be finite number in [{lo}, {hi}], got {val!r}")
    fval = float(val)
    if not math.isfinite(fval) or not (lo <= fval <= hi):
        raise ValueError(f"{name} out of range [{lo}, {hi}]: {val!r}")
    return val


def _check_bool(val: Any, name: str) -> bool:
    if type(val) is not bool:
        raise ValueError(f"{name} must be boolean")
    return val


def _check_str(
    val: Any,
    name: str,
    max_len: int,
    *,
    allow_empty: bool = False,
    multiline: bool = False,
    pattern: re.Pattern[str] | None = None,
) -> str:
    if not isinstance(val, str):
        raise ValueError(f"{name} must be string")
    if len(val) > max_len or (not allow_empty and not val.strip()):
        raise ValueError(f"{name} length invalid (max {max_len})")
    for ch in val:
        code = ord(ch)
        if code == 127 or (code < 32 and (not multiline or ch not in ("\n", "\t"))):
            raise ValueError(f"{name} contains forbidden control character")
    if pattern is not None and not pattern.fullmatch(val):
        raise ValueError(f"{name} contains illegal characters: {val!r}")
    return val


def _check_xy(val: Any, name: str) -> list[int]:
    if not isinstance(val, list) or len(val) != 2:
        raise ValueError(f"{name} must be [x, y] coordinate pair")
    return [_check_int(val[0], 0, MAX_X, f"{name}[0]"), _check_int(val[1], 0, MAX_Y, f"{name}[1]")]


def _validate_nitro_policy(raw: Any) -> dict[str, Any]:
    pol = _check_keys(raw, _NITRO_POLICY_KEYS, "strategy.nitro_policy")
    out: dict[str, Any] = {}
    for flag in ("auto_sw", "auto_perfect_blue"):
        if flag in pol:
            out[flag] = _check_bool(pol[flag], f"nitro_policy.{flag}")
    for rkey in ("sw_suppress_ranges", "blue_suppress_ranges"):
        if rkey in pol:
            ranges = pol[rkey]
            if not isinstance(ranges, list) or len(ranges) > MAX_SUPPRESS_RANGES:
                raise ValueError(f"nitro_policy.{rkey} must be list of <= {MAX_SUPPRESS_RANGES} pairs")
            cleaned: list[list[int]] = []
            for idx, item in enumerate(ranges):
                if not isinstance(item, list) or len(item) != 2:
                    raise ValueError(f"nitro_policy.{rkey}[{idx}] must be [start, end]")
                lo = _check_int(item[0], 0, 100, f"{rkey}[{idx}][0]")
                hi = _check_int(item[1], lo, 100, f"{rkey}[{idx}][1]")
                cleaned.append([lo, hi])
            out[rkey] = cleaned
    if "fallback_nitro_interval_ms" in pol:
        out["fallback_nitro_interval_ms"] = _check_int(
            pol["fallback_nitro_interval_ms"], 1000, 30000, "fallback_nitro_interval_ms"
        )
    if "min_nitro_for_fallback" in pol:
        out["min_nitro_for_fallback"] = float(
            _check_num(pol["min_nitro_for_fallback"], 0.0, 1.0, "min_nitro_for_fallback")
        )
    return out


def _validate_strategy_action(raw: Any, idx: int) -> dict[str, Any]:
    pt = _check_keys(raw, _V2_ACTION_KEYS, f"strategy.actions[{idx}]", required=("progress_gte", "action"))
    p_gte = _check_int(pt["progress_gte"], 0, 100, f"actions[{idx}].progress_gte")
    action = pt["action"]
    if not isinstance(action, str) or action not in VALID_STRATEGY_V2_ACTIONS:
        raise ValueError(f"actions[{idx}].action illegal: {action!r}")
    out: dict[str, Any] = {"progress_gte": p_gte, "action": action}
    if "id" in pt:
        out["id"] = _check_str(pt["id"], f"actions[{idx}].id", MAX_ID_LEN, pattern=_SAFE_ACTION_ID_RE)
    if "not_after" in pt:
        out["not_after"] = _check_int(pt["not_after"], p_gte, 100, f"actions[{idx}].not_after")
    if "once" in pt:
        out["once"] = _check_bool(pt["once"], f"actions[{idx}].once")
    if action == "tap" and "target" not in pt:
        raise ValueError(f"actions[{idx}]: tap requires target [x, y]")
    if "target" in pt:
        out["target"] = _check_xy(pt["target"], f"actions[{idx}].target")
    if "until_progress_gte" in pt:
        out["until_progress_gte"] = _check_int(pt["until_progress_gte"], p_gte, 100, f"actions[{idx}].until_progress_gte")
    if "max_duration_ms" in pt:
        out["max_duration_ms"] = _check_int(pt["max_duration_ms"], 100, 8000, f"actions[{idx}].max_duration_ms")
    for nkey in ("exit_nitro", "post_nitro"):
        if nkey in pt:
            if pt[nkey] not in VALID_POST_NITRO:
                raise ValueError(f"actions[{idx}].{nkey} illegal: {pt[nkey]!r}")
            out[nkey] = pt[nkey]
    if "post_delay_ms" in pt:
        out["post_delay_ms"] = _check_int(pt["post_delay_ms"], 0, 2000, f"actions[{idx}].post_delay_ms")
    if "blue_fallback_ms" in pt:
        out["blue_fallback_ms"] = _check_int(pt["blue_fallback_ms"], 100, 1500, f"actions[{idx}].blue_fallback_ms")
    if "require_sw" in pt:
        out["require_sw"] = _check_bool(pt["require_sw"], f"actions[{idx}].require_sw")
    if "pair_delay_ms" in pt:
        out["pair_delay_ms"] = _check_int(pt["pair_delay_ms"], 0, 5000, f"actions[{idx}].pair_delay_ms")
    if "note" in pt:
        out["note"] = _check_str(pt["note"], f"actions[{idx}].note", MAX_NOTE_LEN, allow_empty=True, multiline=True)
    return out


def _validate_strategy_body(raw: Any) -> dict[str, Any]:
    body = _check_keys(raw, _STRATEGY_KEYS, "strategy", required=("nitro_policy", "actions"))
    actions_raw = body["actions"]
    if not isinstance(actions_raw, list) or not (1 <= len(actions_raw) <= MAX_ACTIONS):
        raise ValueError(f"strategy.actions must contain 1..{MAX_ACTIONS} items")
    actions: list[dict[str, Any]] = []
    prev_p = -1
    for idx, item in enumerate(actions_raw):
        clean_pt = _validate_strategy_action(item, idx)
        if clean_pt["progress_gte"] < prev_p:
            raise ValueError(f"strategy.actions[{idx}].progress_gte must be non-decreasing")
        prev_p = clean_pt["progress_gte"]
        actions.append(clean_pt)
    out: dict[str, Any] = {"nitro_policy": _validate_nitro_policy(body["nitro_policy"]), "actions": actions}
    if "aliases" in body:
        al = body["aliases"]
        if not isinstance(al, list) or len(al) > MAX_ALIASES:
            raise ValueError(f"strategy.aliases must be list of <= {MAX_ALIASES} names")
        out["aliases"] = [_check_str(a, f"strategy.aliases[{i}]", MAX_NAME_LEN) for i, a in enumerate(al)]
    if "en_route_name" in body:
        out["en_route_name"] = _check_str(body["en_route_name"], "strategy.en_route_name", MAX_NAME_LEN, allow_empty=True)
    if "city_asset" in body:
        out["city_asset"] = _check_str(body["city_asset"], "strategy.city_asset", MAX_ID_LEN, pattern=_SAFE_IDENT_RE)
    if "duration_bucket" in body:
        if body["duration_bucket"] not in VALID_BUCKETS:
            raise ValueError(f"invalid strategy.duration_bucket: {body['duration_bucket']!r}")
        out["duration_bucket"] = body["duration_bucket"]
    if "race_length_m" in body:
        out["race_length_m"] = _check_num(body["race_length_m"], 0.0, 100_000.0, "strategy.race_length_m")
    if "status" in body:
        if body["status"] not in VALID_STATUSES:
            raise ValueError(f"invalid strategy.status: {body['status']!r}")
        out["status"] = body["status"]
    if "has_special_route" in body:
        out["has_special_route"] = _check_bool(body["has_special_route"], "strategy.has_special_route")
    if "special_route_note" in body:
        sp = body["special_route_note"]
        out["special_route_note"] = None if sp is None else _check_str(
            sp, "strategy.special_route_note", MAX_NOTE_LEN, allow_empty=True, multiline=True
        )
    if "notes" in body:
        out["notes"] = _check_str(body["notes"], "strategy.notes", MAX_TRACK_NOTES_LEN, allow_empty=True, multiline=True)
    return out


def _validate_loot_action(raw: Any, idx: int) -> dict[str, Any]:
    act = _check_keys(raw, _LOOT_ACTION_KEYS, f"loot.actions[{idx}]", required=("op", "progress", "ms", "xy"))
    op = act["op"]
    if not isinstance(op, str) or op not in VALID_LOOT_OPS:
        raise ValueError(f"loot.actions[{idx}].op illegal: {op!r}")
    out: dict[str, Any] = {
        "op": op,
        "progress": _check_int(act["progress"], 0, 100, f"loot.actions[{idx}].progress"),
        "ms": _check_num(act["ms"], 0.0, MAX_LOOT_MS, f"loot.actions[{idx}].ms"),
        "xy": _check_xy(act["xy"], f"loot.actions[{idx}].xy"),
    }
    if op == "nitro":
        if "duration_ms" in act or "end" in act:
            raise ValueError(f"loot.actions[{idx}]: nitro must not define duration_ms or end")
    else:
        if "duration_ms" not in act:
            raise ValueError(f"loot.actions[{idx}]: {op} requires duration_ms")
        out["duration_ms"] = _check_num(act["duration_ms"], 1.0, MAX_LOOT_DURATION_MS, f"loot.actions[{idx}].duration_ms")
        if op in ("swipe_left", "swipe_right"):
            if "end" not in act:
                raise ValueError(f"loot.actions[{idx}]: {op} requires end [x, y]")
            out["end"] = _check_xy(act["end"], f"loot.actions[{idx}].end")
        elif "end" in act:
            raise ValueError(f"loot.actions[{idx}]: {op} must not define end")
    if "anchor_ms" in act:
        out["anchor_ms"] = _check_num(act["anchor_ms"], 0.0, MAX_LOOT_MS, f"loot.actions[{idx}].anchor_ms")
    return out


def _validate_loot_body(raw: Any) -> dict[str, Any]:
    body = _check_keys(raw, _LOOT_BODY_KEYS, "loot", required=("route_id", "actions"))
    actions_raw = body["actions"]
    if not isinstance(actions_raw, list) or not (1 <= len(actions_raw) <= MAX_ACTIONS):
        raise ValueError(f"loot.actions must contain 1..{MAX_ACTIONS} items")
    actions: list[dict[str, Any]] = []
    prev_p, prev_ms = -1, -1.0
    for idx, item in enumerate(actions_raw):
        clean_act = _validate_loot_action(item, idx)
        if clean_act["progress"] < prev_p or float(clean_act["ms"]) < prev_ms:
            raise ValueError(f"loot.actions[{idx}] progress/ms must be non-decreasing")
        prev_p, prev_ms = clean_act["progress"], float(clean_act["ms"])
        actions.append(clean_act)
    out: dict[str, Any] = {
        "route_id": _check_str(body["route_id"], "loot.route_id", MAX_NAME_LEN, pattern=_SAFE_IDENT_RE),
        "actions": actions,
    }
    if "reason_prefix" in body:
        out["reason_prefix"] = _check_str(body["reason_prefix"], "loot.reason_prefix", 32, pattern=_SAFE_IDENT_RE)
    for bkey in ("independent_drift", "ktm_only", "allow_ds_unrated_verified", "requires_loading_ocr"):
        if bkey in body:
            out[bkey] = _check_bool(body[bkey], f"loot.{bkey}")
    if "variant_key" in body:
        out["variant_key"] = _check_str(body["variant_key"], "loot.variant_key", MAX_ID_LEN, pattern=_SAFE_IDENT_RE)
        if "vehicle_title" in body:
            out["vehicle_title"] = _check_str(body["vehicle_title"], "loot.vehicle_title", MAX_NAME_LEN)
        if "rating" in body:
            out["rating"] = _check_int(body["rating"], 1, MAX_LOOT_RATING, "loot.rating")
    elif "vehicle_title" in body or "rating" in body:
        raise ValueError("loot.vehicle_title/rating require loot.variant_key")
    return out


def route_key(city: str, track: str) -> str:
    return f"{city.strip()}/{track.strip()}"


def validate_route_share_payload(doc: Any) -> dict[str, Any]:
    """Validate and return a clean canonical copy of a route share payload dict."""
    scan_safe_tree(doc)
    env = _check_keys(doc, _ENVELOPE_KEYS, "route_share", required=("format", "version", "kind", "city", "track"))
    if env["format"] != SHARE_FORMAT:
        raise ValueError(f"unsupported share format: {env['format']!r}")
    if type(env["version"]) is not int or env["version"] != PROTOCOL_VERSION:
        raise ValueError(f"unsupported share version: {env['version']!r}")
    kind = env["kind"]
    if kind not in VALID_KINDS:
        raise ValueError(f"unsupported route share kind: {kind!r}")
    out: dict[str, Any] = {
        "format": SHARE_FORMAT,
        "version": PROTOCOL_VERSION,
        "kind": kind,
        "city": _check_str(env["city"], "city", MAX_NAME_LEN),
        "track": _check_str(env["track"], "track", MAX_NAME_LEN),
    }
    if "event_id" in env and env["event_id"] is not None:
        out["event_id"] = _check_int(env["event_id"], 1, MAX_EVENT_ID, "event_id")
    elif kind == KIND_DAILY_LOOT:
        raise ValueError("daily_loot route share requires positive integer event_id")
    if "meta" in env:
        meta = _check_keys(env["meta"], _META_KEYS, "meta")
        limits = {"title": MAX_NAME_LEN, "author": MAX_ID_LEN, "summary": 256, "created_at": MAX_ID_LEN,
                  "display_name": MAX_NAME_LEN, "track_key": 2 * MAX_NAME_LEN + 1,
                  "car_tag": MAX_NAME_LEN, "version": MAX_ID_LEN}
        clean_meta = {}
        for mk, mv in meta.items():
            if mk == "lap_time_ms" or (mk == "version" and isinstance(mv, int)):
                clean_meta[mk] = _check_int(mv, 0 if mk == "lap_time_ms" else 1, 86_400_000, f"meta.{mk}")
            else:
                clean_meta[mk] = _check_str(mv, f"meta.{mk}", limits[mk], multiline=(mk == "summary"))
        if "track_key" in meta and meta["track_key"] != route_key(out["city"], out["track"]):
            raise ValueError("meta.track_key must match city/track")
        if clean_meta:
            out["meta"] = clean_meta
    if kind == KIND_STRATEGY_V2:
        if "strategy" not in env or "loot" in env:
            raise ValueError("strategy_v2 payload requires 'strategy' and forbids 'loot'")
        out["strategy"] = _validate_strategy_body(env["strategy"])
    else:
        if "loot" not in env or "strategy" in env:
            raise ValueError("daily_loot payload requires 'loot' and forbids 'strategy'")
        out["loot"] = _validate_loot_body(env["loot"])
    return out


def _attach_meta(
    payload: dict[str, Any],
    *,
    title: str | None = None,
    author: str | None = None,
    summary: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    meta = {
        k: v
        for k, v in (("title", title), ("author", author), ("summary", summary), ("created_at", created_at))
        if v is not None
    }
    if meta:
        payload["meta"] = meta
    return validate_route_share_payload(payload)


def build_strategy_share_payload(
    track_doc: Mapping[str, Any],
    *,
    title: str | None = None,
    author: str | None = None,
    summary: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Convert a Strategy v2 track document into a validated canonical route share payload."""
    doc_dict = dict(track_doc)
    scan_safe_tree(doc_dict)
    _check_keys(doc_dict, _STRATEGY_KEYS | {"schema_version", "city", "track", "event_id", "benchmarks"}, "track_doc")
    if doc_dict.get("schema_version") not in (None, 2):
        raise ValueError(f"expected Strategy v2 track document, got schema_version={doc_dict.get('schema_version')!r}")
    strategy = {k: deepcopy(doc_dict[k]) for k in _STRATEGY_KEYS if k in doc_dict}
    strategy.setdefault("nitro_policy", {
        "auto_sw": True, "auto_perfect_blue": True, "sw_suppress_ranges": [],
        "blue_suppress_ranges": [], "fallback_nitro_interval_ms": 4500, "min_nitro_for_fallback": 0.35,
    })
    payload: dict[str, Any] = {
        "format": SHARE_FORMAT,
        "version": PROTOCOL_VERSION,
        "kind": KIND_STRATEGY_V2,
        "city": doc_dict.get("city"),
        "track": doc_dict.get("track"),
        "strategy": strategy,
    }
    if doc_dict.get("event_id") is not None:
        payload["event_id"] = doc_dict["event_id"]
    return _attach_meta(payload, title=title, author=author, summary=summary, created_at=created_at)


def build_loot_share_payload(
    route_doc: Mapping[str, Any],
    *,
    variant_key: str | None = None,
    title: str | None = None,
    author: str | None = None,
    summary: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Convert a Daily Loot route entry (or named variant) into a validated route share payload."""
    doc_dict = dict(route_doc)
    scan_safe_tree(doc_dict)
    _check_keys(doc_dict, _LOOT_BODY_KEYS | {"event_id", "city", "track", "variants"}, "route_doc")
    if variant_key is not None:
        variants = doc_dict.get("variants")
        if not isinstance(variants, Mapping) or variant_key not in variants:
            raise ValueError(f"loot route variant not found: {variant_key!r}")
        src = _check_keys(
            variants[variant_key],
            frozenset({"route_id", "vehicle_title", "rating", "requires_loading_ocr", "actions"}),
            f"variants.{variant_key}",
            required=("route_id", "actions"),
        )
        loot_body: dict[str, Any] = {
            "variant_key": variant_key,
            "route_id": src["route_id"],
            "actions": deepcopy(src["actions"]),
        }
        for opt in ("vehicle_title", "rating", "requires_loading_ocr"):
            if opt in src:
                loot_body[opt] = deepcopy(src[opt])
    else:
        loot_body = {k: deepcopy(doc_dict[k]) for k in _LOOT_BODY_KEYS if k in doc_dict}
    payload: dict[str, Any] = {
        "format": SHARE_FORMAT,
        "version": PROTOCOL_VERSION,
        "kind": KIND_DAILY_LOOT,
        "event_id": doc_dict.get("event_id"),
        "city": doc_dict.get("city"),
        "track": doc_dict.get("track"),
        "loot": loot_body,
    }
    return _attach_meta(payload, title=title, author=author, summary=summary, created_at=created_at)


__all__ = [
    "DecodedRouteShare", "FORBIDDEN_EXEC_KEYS", "KIND_DAILY_LOOT", "KIND_STRATEGY_V2",
    "MAX_ACTIONS", "MAX_EVENT_ID", "MAX_JSON_DEPTH", "MAX_LOOT_DURATION_MS", "MAX_LOOT_MS",
    "MAX_PAYLOAD_BYTES", "MAX_SHARE_CODE_CHARS", "MAX_WIRE_BYTES", "PROTOCOL_VERSION",
    "SHARE_FORMAT", "SHARE_PREFIX", "VALID_BUCKETS", "VALID_KINDS", "VALID_LOOT_OPS",
    "VALID_POST_NITRO", "VALID_STATUSES", "VALID_STRATEGY_V2_ACTIONS",
    "build_loot_share_payload", "build_strategy_share_payload", "no_duplicate_keys",
    "reject_json_constant", "scan_safe_tree", "validate_route_share_payload",
]
