"""Lightweight in-app / tape race action recorder -> pure-data ``MA9R1:<base64url>`` encoder.

Zero ``maa`` imports, zero network I/O, zero spending authority. Never auto-promotes
recorded tracks to ``verified_live`` (always emits ``status="scouted"`` for Strategy v2).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .route_share import decode_share_code, encode_share_code
from .route_share_schema import (
    KIND_DAILY_LOOT,
    KIND_STRATEGY_V2,
    MAX_ACTIONS,
    VALID_STRATEGY_V2_ACTIONS,
    build_loot_share_payload,
    build_strategy_share_payload,
)

_ACTION_ALIASES: dict[str, str] = {
    "left": "swipe_left",
    "route_left": "swipe_left",
    "swipe_left": "swipe_left",
    "right": "swipe_right",
    "route_right": "swipe_right",
    "swipe_right": "swipe_right",
    "drift": "hold_drift",
    "hold": "hold_drift",
    "hold_drift": "hold_drift",
    "360": "double_tap_360",
    "spin": "double_tap_360",
    "double_tap_360": "double_tap_360",
    "nitro": "nitro_yellow",
    "nitro_yellow": "nitro_yellow",
    "blue": "nitro_blue",
    "nitro_blue": "nitro_blue",
    "orange": "nitro_orange",
    "nitro_orange": "nitro_orange",
    "sw": "nitro_sw",
    "shockwave": "nitro_sw",
    "nitro_sw": "nitro_sw",
    "cut": "nitro_cut",
    "tap_cut": "nitro_cut",
    "nitro_cut": "nitro_cut",
    "nitro_pair": "nitro_pair",
    "tap": "tap",
}

_LOOT_OP_MAP: dict[str, str] = {
    "swipe_left": "swipe_left",
    "swipe_right": "swipe_right",
    "hold_drift": "hold",
    "nitro_cut": "tap_cut",
    "nitro_yellow": "nitro",
    "nitro_blue": "nitro",
    "nitro_orange": "nitro",
    "nitro_sw": "nitro",
    "nitro_pair": "nitro",
    "tap": "nitro",
}


@dataclass(frozen=True)
class RecordedAction:
    progress: int
    elapsed_ms: float
    action: str
    duration_ms: float = 0.0
    target: str = ""


def _parse_event(item: RecordedAction | Mapping[str, Any]) -> RecordedAction:
    if isinstance(item, RecordedAction):
        raw_action = item.action
        prog, ms, dur, tgt = item.progress, item.elapsed_ms, item.duration_ms, item.target
    elif isinstance(item, Mapping):
        raw_action = str(item.get("action") or item.get("op") or "").strip().lower()
        prog = item.get("progress")
        ms = item.get("elapsed_ms", item.get("ms", 0.0))
        dur = item.get("duration_ms", 0.0)
        tgt = str(item.get("target") or "").strip()
    else:
        raise ValueError("recorded event must be RecordedAction or mapping")
    canonical = _ACTION_ALIASES.get(raw_action.strip().lower(), "")
    if canonical not in VALID_STRATEGY_V2_ACTIONS:
        raise ValueError(f"unsupported recorded action: {raw_action!r}")
    if not isinstance(prog, (int, float)) or isinstance(prog, bool):
        raise ValueError(f"invalid recorded progress: {prog!r}")
    if not isinstance(ms, (int, float)) or isinstance(ms, bool) or ms < 0:
        raise ValueError(f"invalid recorded elapsed_ms: {ms!r}")
    if not isinstance(dur, (int, float)) or isinstance(dur, bool) or dur < 0:
        raise ValueError(f"invalid recorded duration_ms: {dur!r}")
    return RecordedAction(
        progress=max(0, min(100, int(round(prog)))),
        elapsed_ms=float(ms),
        action=canonical,
        duration_ms=min(15_000.0, float(dur)),
        target=tgt[:48],
    )


def normalize_recorded_actions(
    events: Sequence[RecordedAction | Mapping[str, Any]],
    *,
    dedup_ms: float = 120.0,
) -> list[RecordedAction]:
    """Clamp progress to monotonic 0..100, deduplicate jitter, and cap to ``MAX_ACTIONS``."""
    if not events:
        raise ValueError("recorded route cannot be empty")
    parsed = [_parse_event(ev) for ev in events]
    parsed.sort(key=lambda e: (e.elapsed_ms, e.progress))
    out: list[RecordedAction] = []
    floor_progress = 0
    for ev in parsed:
        prog = max(floor_progress, ev.progress)
        if out and out[-1].action == ev.action and out[-1].progress == prog and (ev.elapsed_ms - out[-1].elapsed_ms) < dedup_ms:
            continue
        floor_progress = prog
        out.append(RecordedAction(prog, ev.elapsed_ms, ev.action, ev.duration_ms, ev.target))
        if len(out) >= MAX_ACTIONS:
            break
    if not out:
        raise ValueError("recorded route produced zero valid actions")
    return out


def tape_events_to_recorded_actions(tape_rows: Sequence[Mapping[str, Any]]) -> list[RecordedAction]:
    """Extract lightweight ``RecordedAction`` steps from ``TrainingTape`` row dicts."""
    raw: list[RecordedAction] = []
    for row in tape_rows:
        if not isinstance(row, Mapping):
            continue
        cmd = row.get("command") or row.get("action")
        if not isinstance(cmd, str) or not cmd.strip():
            continue
        canonical = _ACTION_ALIASES.get(cmd.strip().lower(), "")
        if canonical not in VALID_STRATEGY_V2_ACTIONS:
            continue
        prog = row.get("progress")
        ms = row.get("ms", row.get("elapsed_ms", 0.0))
        if not isinstance(prog, (int, float)) or isinstance(prog, bool):
            continue
        dur = row.get("duration_ms", 0.0)
        raw.append(RecordedAction(
            progress=max(0, min(100, int(round(prog)))),
            elapsed_ms=max(0.0, float(ms)) if isinstance(ms, (int, float)) else 0.0,
            action=canonical,
            duration_ms=max(0.0, float(dur)) if isinstance(dur, (int, float)) else 0.0,
        ))
    return normalize_recorded_actions(raw)


def record_to_strategy_v2_share(
    city: str,
    track: str,
    events: Sequence[RecordedAction | Mapping[str, Any]],
    *,
    title: str = "",
    author: str = "local",
    summary: str = "",
    notes: str = "",
) -> dict[str, Any]:
    """Convert recorded events into a self-verified ``MA9R1:`` Strategy v2 share code."""
    clean = normalize_recorded_actions(events)
    actions: list[dict[str, Any]] = []
    for idx, ev in enumerate(clean, 1):
        act: dict[str, Any] = {
            "id": f"rec_{idx:03d}",
            "progress_gte": ev.progress,
            "once": True,
            "action": ev.action,
        }
        if ev.duration_ms > 0 and ev.action == "hold_drift":
            act["max_duration_ms"] = int(round(ev.duration_ms))
        if ev.target:
            act["target"] = ev.target
        actions.append(act)
    track_doc: dict[str, Any] = {
        "schema_version": 2,
        "city": city,
        "track": track,
        "status": "scouted",  # Never auto-promote recorded routes without live finish proof.
        "nitro_policy": {
            "auto_sw": True,
            "auto_perfect_blue": False,
            "sw_suppress_ranges": [],
            "blue_suppress_ranges": [],
            "fallback_nitro_interval_ms": 4500,
            "min_nitro_for_fallback": 0.35,
        },
        "actions": actions,
    }
    if notes:
        track_doc["notes"] = str(notes).strip()[:512]
    payload = build_strategy_share_payload(
        track_doc,
        title=title.strip() or f"{city} · {track} 录制路线",
        author=author.strip() or "local",
        summary=summary.strip() or None,
    )
    code = encode_share_code(payload)
    decoded = decode_share_code(code)
    return {
        "ok": True,
        "kind": KIND_STRATEGY_V2,
        "city": decoded.city,
        "track": decoded.track,
        "code": code,
        "sha256": decoded.sha256,
        "action_count": decoded.action_count,
        "wire_bytes": decoded.wire_bytes,
    }


def record_to_daily_loot_share(
    city: str,
    track: str,
    event_id: int,
    events: Sequence[RecordedAction | Mapping[str, Any]],
    *,
    route_id: str = "recorded_loot_v1",
    reason_prefix: str = "rec",
    title: str = "",
) -> dict[str, Any]:
    """Convert recorded events into a self-verified ``MA9R1:`` Daily Loot share code."""
    clean = normalize_recorded_actions(events)
    loot_actions: list[dict[str, Any]] = []
    for ev in clean:
        op = _LOOT_OP_MAP.get(ev.action)
        if not op:
            continue
        if op == "nitro":
            entry: dict[str, Any] = {"op": op, "progress": ev.progress, "ms": round(ev.elapsed_ms, 1), "xy": [1070, 539]}
        elif op == "hold":
            entry = {
                "op": op, "progress": ev.progress, "ms": round(ev.elapsed_ms, 1),
                "xy": [210, 539], "duration_ms": round(max(120.0, ev.duration_ms), 1),
            }
        elif op == "tap_cut":
            entry = {
                "op": op, "progress": ev.progress, "ms": round(ev.elapsed_ms, 1),
                "xy": [210, 539], "duration_ms": round(max(60.0, ev.duration_ms or 100.0), 1),
            }
        elif op == "swipe_left":
            entry = {
                "op": op, "progress": ev.progress, "ms": round(ev.elapsed_ms, 1),
                "xy": [720, 360], "end": [440, 360], "duration_ms": round(max(120.0, ev.duration_ms or 180.0), 1),
            }
        else:
            entry = {
                "op": "swipe_right", "progress": ev.progress, "ms": round(ev.elapsed_ms, 1),
                "xy": [560, 360], "end": [840, 360], "duration_ms": round(max(120.0, ev.duration_ms or 180.0), 1),
            }
        loot_actions.append(entry)
    if not loot_actions:
        raise ValueError("no daily_loot-compatible actions in recorded route")
    route_doc = {
        "event_id": int(event_id),
        "city": city,
        "track": track,
        "route_id": route_id,
        "reason_prefix": reason_prefix,
        "actions": loot_actions,
    }
    payload = build_loot_share_payload(
        route_doc,
        title=title.strip() or f"{city} · {track} 战利品录制",
    )
    code = encode_share_code(payload)
    decoded = decode_share_code(code)
    return {
        "ok": True,
        "kind": KIND_DAILY_LOOT,
        "city": decoded.city,
        "track": decoded.track,
        "event_id": decoded.event_id,
        "code": code,
        "sha256": decoded.sha256,
        "action_count": decoded.action_count,
        "wire_bytes": decoded.wire_bytes,
    }


__all__ = [
    "RecordedAction",
    "normalize_recorded_actions",
    "record_to_daily_loot_share",
    "record_to_strategy_v2_share",
    "tape_events_to_recorded_actions",
]
