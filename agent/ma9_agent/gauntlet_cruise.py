"""Qualification-only TD cruising. No synthetic input, braking or waits."""
from dataclasses import replace

from .td_hud_reader import TDHudReader


def cruise_options(opts):
    for key in ("sandbag_mode", "qualifier_cruise"):
        if key in opts and type(opts[key]) is not bool:
            raise ValueError("资格赛下防开关必须为布尔值")
    target = opts.get("sandbag_qualifier_target_sec")
    if target is not None and (type(target) not in (int, float) or not 0 < target < float("inf")):
        raise ValueError("资格赛巡航目标必须为正秒数")
    enabled = opts.get("qualifier_cruise", opts.get("sandbag_mode") is True or target is not None)
    return enabled, target


class CruiseReader(TDHudReader):
    """Keep raw bar, progress tracker and HUD evidence. Gate only controller boost triggers."""

    def __init__(self, reader, target_sec, trace):
        self.reader, self.target_sec, self.trace = reader, target_sec, trace
        self.progress_tracker = reader.progress_tracker
        self.detect_icons = reader.detect_icons

    def enable_route_icons(self, *, four_slots):
        self.reader.enable_route_icons(four_slots=four_slots)
        self.detect_icons = True

    def reset(self):
        self.reader.reset()
        self.started = self.advanced = None
        self.progress = 0
        self.released = False

    def read_frame(self, frame, t_s, *, bgr=True):
        reading = self.reader.read_frame(frame, t_s, bgr=bgr)
        if self.released:
            return reading
        if self.started is None and (reading.hud_liveness.alive or reading.progress_accepted_now):
            self.started = self.advanced = t_s
        if self.started is not None:
            if reading.progress_accepted_now and reading.accepted_progress > self.progress:
                self.progress, self.advanced = reading.accepted_progress, t_s
            elapsed = t_s - self.started
            # Target is a soft pace ceiling, never a reason to wait at the line.
            if self.progress >= 90:
                reason = "finish"
            elif t_s - self.advanced >= 6:
                reason = "progress_stalled"
            elif self.target_sec and self.progress and elapsed >= self.target_sec * self.progress / 100 + 2:
                reason = "behind_target"
            else:
                reason = None
            if reason:
                self.released = True
                self.trace.update(cruise_release=reason, cruise_seconds=round(elapsed, 2))
                return reading
        hud = replace(reading.hud_snapshot, sw_ready=False, in_perfect_blue_zone=False)
        return replace(reading, hud_snapshot=hud)


def sandbag_cruise_policy(reader, target_sec, trace):
    """Use the game's TD route, leaving only ordinary single taps and finish recovery."""
    trace.update(qualifier_cruise=True, sandbag_qualifier_target_sec=target_sec)
    return CruiseReader(reader, target_sec, trace)
