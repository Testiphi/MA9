"""Local single-event gestures. The native TD loop owns HUD checks, stop and settlement."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
from typing import Mapping

from ..race_controller import TDControlCommand
from ..td_race_adapter import project_td_coords
from ..viewport import action_layout


_MISSING = "[自定义录制] 未找到有效本地录制文件，已自动回退通用策略继续运行"
_ACTIONS = {"tap", "click", "hold", "press", "swipe", "drift", "nitro", "left", "right"}
_KEYS = ("use_custom_tape", "custom_tape_path", "custom_tape_task_id", "live_card_id", "car_priority_overrides")


def solo_options(params):
    return {key: params[key] for key in _KEYS if key in params}


def _read(path):
    if not path.is_file() or not 0 < path.stat().st_size <= 1_500_000:
        raise ValueError("missing or oversized recording")
    doc = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(doc, dict):
        raise ValueError("invalid recording")
    return doc


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("invalid number")
    return value


def _point(row, doc, suffix=""):
    prefix = "n" if "nx" + suffix in row else ""
    x, y = (_number(row.get(prefix + axis + suffix)) for axis in ("x", "y"))
    if not prefix and max(x, y) > 1:
        w, h = (_number(row.get(k, doc.get(k))) for k in ("screen_w", "screen_h"))
        if w <= 1 or h <= 1:
            raise ValueError("invalid recording dimensions")
        x, y = x / w, y / h
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise ValueError("outside viewport")
    return x, y


def parse_steps(doc):
    rows = next((doc.get(k) for k in ("steps", "events", "actions") if doc.get(k)), None)
    if not isinstance(rows, list) or not 1 <= len(rows) <= 4096:
        raise ValueError("invalid step count")
    steps = []
    for row in rows:
        if not isinstance(row, dict) or row.get("action") not in _ACTIONS:
            raise ValueError("unknown gesture")
        action = row["action"]
        ms = _number(row.get("t_ms", row.get("offset_ms", row.get("timestamp_ms"))))
        duration = _number(row.get("duration_ms", 0))
        if ms < 0 or not 0 <= duration <= 300_000:
            raise ValueError("invalid time")
        if not steps:
            origin = ms if ms > 300_000 else 0
        offset = round(ms - origin)
        if not 0 <= offset <= 300_000:
            raise ValueError("outside timeline")
        xy = None
        if action in ("tap", "click", "swipe", "hold", "press") or "x" in row or "nx" in row:
            xy = _point(row, doc)
        end = _point(row, doc, "2") if action == "swipe" else None
        steps.append(dict(ms=offset, action=action, xy=xy, end=end, duration=round(duration)))
    return sorted(steps, key=lambda step: step["ms"])


def _source(mode, options, root):
    name = mode.removeprefix("daily.").removesuffix("_native")
    expected = "daily_" + name
    aliases = (expected, name, mode)
    if live := options.get("live_card_id"):
        aliases = ("live_" + str(live),)
    requested = options.get("custom_tape_task_id")
    if requested and requested not in aliases:
        if not live and isinstance(requested, str) and requested.startswith("live_"):
            aliases = (requested,)
        else:
            return None
    if not re.fullmatch("[a-zA-Z0-9_-]{1,128}", aliases[0]):
        return None
    state = root / "state" if root else None
    enabled, path = options.get("use_custom_tape"), options.get("custom_tape_path")
    if enabled is not None and enabled is not True:
        return None
    if not path and state and (state / "active_custom_tape.json").is_file():
        active = _read(state / "active_custom_tape.json")
        if active.get("enabled") is True and active.get("task_id") in aliases:
            path = active.get("tape_path")
            enabled = True
        elif not enabled:
            return None
    if not path and state:
        folder = state / "custom_event_tapes"
        path = next((folder / (key + ".json") for key in aliases if (folder / (key + ".json")).is_file()), None)
    if not path:
        if enabled:
            raise ValueError("no tape")
        return None
    doc = _read(Path(path))
    if doc.get("task_id", aliases[0]) not in aliases or doc.get("enabled", True) is not True:
        raise ValueError("different task")
    return doc


def _project(point, layout):
    x, y = point
    return (layout.active_left + min(layout.active_width - 1, round(x * layout.active_width)),
            min(layout.canvas_height - 1, round(y * layout.canvas_height)))


class CustomTapeRunner:
    """Fresh cursor per race. No worker threads, independent timers or menu input."""

    @classmethod
    def load(cls, mode, options, data_dir, log):
        try:
            root = data_dir or os.getenv("MA9_DATA_DIR")
            doc = _source(mode, options, Path(root) if isinstance(root, (str, os.PathLike)) else None)
            if doc is not None:
                return cls(doc, log)
        except (OSError, TypeError, ValueError, OverflowError, RecursionError):
            log(_MISSING)
        return None

    def __init__(self, doc, log):
        self.gestures = parse_steps(doc)
        self.plan = dict(status="custom_tape", actions=self.gestures)
        self.fired, self.log = 0, []
        self.layout = self.release = None
        self.emit, self.started, self.finished = log, False, False
        self.tail_at = self.gestures[-1]["ms"] + 900

    def capture(self, original):
        def observe(context):
            frame = original(context)
            self.layout = action_layout(frame)
            return frame
        return observe

    def step(self, ms, progress, valid, actuator):
        cmd = TDControlCommand(source="custom_tape")
        if not self.started:
            self.started = True
            self.emit(f"[自定义录制] 已启用本赛事本地录制操作进行驾驶回放（共 {len(self.gestures)} 步）")
        if progress >= 100:
            self.finished = True
        if self.finished or not valid or self.layout is None:
            self.release = None
            return cmd
        # Explicit coordinates are already in the active canvas. Avoid the actuator's
        # second projection, but refresh semantic buttons on every live capture.
        actuator.coords = project_td_coords(self.layout, actuator.reference_coords)
        actuator._custom_coords = True
        if self.release is not None:
            if ms >= self.release:
                self.release = None
                return cmd
            cmd.drift_cmd = "hold"
            if not actuator.supports_multitouch:
                return cmd
        if self.fired >= len(self.gestures):
            if ms >= self.tail_at and self.release is None:
                cmd.nitro_cmd = "tap_1"
                self.tail_at = ms + 1100
            return cmd
        item = self.gestures[self.fired]
        if ms < item["ms"]:
            return cmd
        action = item["action"]
        if self.release is not None and action in ("hold", "press", "drift"):
            return cmd
        self.log.append([self.fired, ms, progress, "fired"])
        self.fired += 1
        point = _project(item["xy"], self.layout) if item["xy"] else None
        if action in ("tap", "click"):
            cmd.route_cmd, cmd.route_target = "tap", point
        elif action in ("hold", "press", "drift"):
            if point:
                actuator.coords["brake_drift"] = point
            cmd.drift_cmd = "hold"
            self.release = ms + (item["duration"] or 250)
        elif action == "nitro":
            if point:
                actuator.coords["nitro"] = point
            cmd.nitro_cmd = "tap_1"
        else:
            if action == "swipe":
                end = _project(item["end"], self.layout)
                direction = "left" if end[0] < point[0] else "right"
                actuator.coords["swipe_" + direction + "_from"] = point
                actuator.coords["swipe_" + direction + "_to"] = end
            else:
                direction = action
            cmd.route_cmd = "swipe_" + direction
            # Native swipes block capture. Bound the interval until the next HUD check.
            actuator.swipe_duration_ms = min(item["duration"] or 140, 1000)
        return cmd


def event_replay(port, mode, joining):
    if joining:
        return None  # The existing mid-race recovery cannot establish a start-time origin.
    host = port.host
    options = getattr(host, "options", None)
    config = dict(options) if isinstance(options, Mapping) else {}
    if isinstance(params := getattr(port, "options", None), Mapping):
        config.update(params)

    def emit(message):
        host.journal("custom_tape", message=message)
        if callable(getattr(host.journal, "log", None)):
            host.journal.log(message)

    return CustomTapeRunner.load(mode, config, getattr(host, "data_root", None), emit)


def run_solo_td(driver, replay, context, strategy, **kwargs):
    if isinstance(replay, CustomTapeRunner):
        probe = kwargs.get("on_hud_gap")

        def gap(frame):
            replay.release = None
            result = probe(frame)
            if isinstance(result, str) and result.startswith("receipt:"):
                replay.finished = True
            return result

        if probe:
            kwargs["on_hud_gap"] = gap
        kwargs.update(manual_replay=replay, capture_fn=replay.capture(kwargs["capture_fn"]),
                      tick_interval_s=.02, interrupt_check_interval_s=.8, enable_route_retry=False)
        strategy = None
    return driver(context, strategy, **kwargs)
