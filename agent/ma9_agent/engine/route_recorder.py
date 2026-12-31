"""Lightweight in-app / tape race action recorder -> pure-data ``MA9R1:<base64url>`` encoder.

Zero ``maa`` imports, zero network I/O, zero spending authority. Never auto-promotes
recorded tracks to ``verified_live`` (always emits ``status="scouted"`` for Strategy v2).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import Any, Mapping, Sequence

from .route_share import decode_share_code, encode_share_code
from .route_share_schema import (
    PROTOCOL_VERSION, route_key,
    MAX_ACTIONS,
    MAX_X,
    MAX_Y,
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
    target: tuple[int, int] | None = None
    source: str = "algo_recorded"


def recording_status_text(state: str) -> str:
    """Display a recorder state without exposing internal codes as UI text."""
    return {"armed": "待进局录制", "recording": "局内录制中", "idle": "未录制",
            "stopped": "录制已停止"}.get(str(state).strip().lower(), "录制状态未知")


class LiveRouteActions:
    """Hold back overlapping actions until the brake is released, preserving DOWN order."""

    def __init__(self, emit):
        self.emit = emit
        self.down = None
        self.pending = []
        self.state = "armed"

    @property
    def status_text(self):
        return recording_status_text(self.state)

    def race_started(self):
        self.state = "recording"

    def record(self, ms, progress, op, target=None):
        self.race_started()
        if op == "D+":
            self.release(ms)
            self.down = ms, progress
        elif op == "D-":
            self.release(ms)
        elif self.down is None:
            self.emit(op, progress, target=target)
        elif len(self.pending) < MAX_ACTIONS:
            self.pending.append((op, progress, target))

    def release(self, ms):
        if self.down is None:
            return
        start, progress = self.down
        self.down = None
        self.emit("D+", progress, duration_ms=max(100, min(8000, ms - start)))
        for op, p, target in self.pending:
            self.emit(op, p, target=target)
        self.pending.clear()


def _parse_event(item: RecordedAction | Mapping[str, Any]) -> RecordedAction:
    if isinstance(item, RecordedAction):
        raw_action = item.action
        source = item.source
        prog, ms, dur, tgt = item.progress, item.elapsed_ms, item.duration_ms, item.target
    elif isinstance(item, Mapping):
        raw_action = str(item.get("action") or item.get("op") or "").strip().lower()
        prog = item.get("progress")
        ms = item.get("elapsed_ms", item.get("ms", 0.0))
        dur = item.get("duration_ms", item.get("max_duration_ms", 0.0))
        tgt = item.get("target", item.get("xy"))
        source = item.get("source", "algo_recorded")
    else:
        raise ValueError("recorded event must be RecordedAction or mapping")
    canonical = _ACTION_ALIASES.get(raw_action.strip().lower(), "")
    if source not in ("human_sampled", "algo_recorded"):
        raise ValueError("unknown route source")
    if tgt == "":
        tgt = None
    if tgt is not None and (not isinstance(tgt, (list, tuple)) or len(tgt) != 2
                            or not all(type(v) is int for v in tgt)
                            or not (0 <= tgt[0] <= MAX_X and 0 <= tgt[1] <= MAX_Y)):
        raise ValueError("invalid recorded target")
    if canonical == "tap" and tgt is None:
        raise ValueError("recorded tap requires normalized target")
    if canonical not in VALID_STRATEGY_V2_ACTIONS:
        raise ValueError(f"unsupported recorded action: {raw_action!r}")
    if not isinstance(prog, (int, float)) or isinstance(prog, bool):
        raise ValueError(f"invalid recorded progress: {prog!r}")
    if not isinstance(ms, (int, float)) or isinstance(ms, bool) or ms < 0:
        raise ValueError(f"invalid recorded elapsed_ms: {ms!r}")
    if not isinstance(dur, (int, float)) or isinstance(dur, bool) or dur < 0:
        raise ValueError(f"invalid recorded duration_ms: {dur!r}")
    if not all(isfinite(v) for v in (prog, ms, dur)):
        raise ValueError("non-finite route data")
    return RecordedAction(
        progress=max(0, min(100, int(round(prog)))),
        elapsed_ms=float(ms),
        action=canonical,
        duration_ms=min(15_000.0, float(dur)),
        target=tuple(tgt) if tgt is not None else None,
        source=source,
    )


def normalize_recorded_actions(
    events: Sequence[RecordedAction | Mapping[str, Any]],
    *,
    dedup_ms: float = 120.0,
) -> list[RecordedAction]:
    """Clamp progress to monotonic 0..100, deduplicate jitter, and cap to ``MAX_ACTIONS``."""
    parsed = []
    for ev in events:
        if isinstance(ev, Mapping) and "action" in ev and not str(ev["action"]).strip() and not ev.get("op"):
            continue  # Pre-fix progress heartbeat.
        parsed.append(_parse_event(ev))
    if not parsed:
        raise ValueError("recorded route cannot be empty")
    if len({ev.source for ev in parsed}) != 1:
        raise ValueError("mixed recording sources")
    parsed.sort(key=lambda e: (e.elapsed_ms, e.progress))
    out: list[RecordedAction] = []
    floor_progress = 0
    for ev in parsed:
        prog = max(floor_progress, ev.progress)
        if (out and out[-1].action == ev.action and out[-1].target == ev.target
                and out[-1].progress == prog and ev.elapsed_ms - out[-1].elapsed_ms < dedup_ms):
            continue
        floor_progress = prog
        out.append(RecordedAction(prog, ev.elapsed_ms, ev.action, ev.duration_ms, ev.target, ev.source))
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
            target=row.get("target"),
        ))
    return normalize_recorded_actions(raw)


def _encode_recording(payload, source, car_tag, lap_time_ms, display_name, version, created_at):
    meta = payload["meta"]
    meta.update(track_key=route_key(payload["city"], payload["track"]),
                display_name=display_name or meta["title"], car_tag=car_tag or "未指定",
                lap_time_ms=lap_time_ms, version=version,
                created_at=created_at or datetime.now(timezone.utc).isoformat(timespec="seconds"))
    code = encode_share_code(payload)
    return dict(ok=True, source=source, code=code, **decode_share_code(code).summary_dict())


def record_to_strategy_v2_share(
    city: str,
    track: str,
    events: Sequence[RecordedAction | Mapping[str, Any]],
    *,
    title: str = "",
    author: str = "local",
    summary: str = "",
    notes: str = "",
    car_tag: str = "", lap_time_ms: int = 0, display_name: str = "",
    version: str | int = PROTOCOL_VERSION, created_at: str = "",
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
            act["max_duration_ms"] = max(100, min(8000, round(ev.duration_ms)))
        if ev.action == "nitro_pair" and ev.source == "human_sampled" and ev.duration_ms:
            act["pair_delay_ms"] = int(round(ev.duration_ms))
        if ev.target:
            act["target"] = list(ev.target)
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
    # The closed MA9R1 schema permits provenance in notes, not an extra executable field.
    track_doc["notes"] = f"source={clean[0].source}" + ("\n" + str(notes).strip()[:512] if notes else "")
    payload = build_strategy_share_payload(
        track_doc,
        title=title.strip() or f"{city} · {track} 录制路线",
        author=author.strip() or "local",
        summary=summary.strip() or None,
    )
    return _encode_recording(payload, clean[0].source, car_tag, lap_time_ms, display_name, version, created_at)


def record_to_daily_loot_share(
    city: str,
    track: str,
    event_id: int,
    events: Sequence[RecordedAction | Mapping[str, Any]],
    *,
    route_id: str = "recorded_loot_v1",
    reason_prefix: str = "rec",
    title: str = "",
    car_tag: str = "", lap_time_ms: int = 0, display_name: str = "",
    version: str | int = PROTOCOL_VERSION, created_at: str = "",
) -> dict[str, Any]:
    """Convert recorded events into a self-verified ``MA9R1:`` Daily Loot share code."""
    clean = normalize_recorded_actions(events)
    loot_actions: list[dict[str, Any]] = []
    for ev in clean:
        if ev.source == "human_sampled" and ev.action in ("tap", "double_tap_360", "nitro_pair"):
            raise ValueError("use strategy_v2 for human route choices, spins or paired nitro")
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
        summary=f"source={clean[0].source}",
    )
    return _encode_recording(payload, clean[0].source, car_tag, lap_time_ms, display_name, version, created_at)


__all__ = [
    "RecordedAction",
    "normalize_recorded_actions",
    "record_to_daily_loot_share",
    "record_to_strategy_v2_share",
    "tape_events_to_recorded_actions",
]
