"""Gauntlet-only interrupt and finish checks around the shared TD driver."""
from __future__ import annotations

import re

from .common_popups import is_in_race_pause_menu_visual
from .currency_guard import is_forbidden_purchase_visual
from .gauntlet_daily_fsm import observe_gauntlet_screen, verify_bo5_result
from .gauntlet_guard import DailyGuard, Halt, merged, require_clear


class RaceMonitor:
    """Use the driver's current frame. Never dismiss, reconnect or recapture on failure."""

    def __init__(self, io: DailyGuard):
        self.io = io
        self.failure = None
        self.frame = self.inspected = None

    def check(self):
        self.io.check()
        if self.failure is not None:
            raise self.failure

    def capture(self, _context):
        self.check()
        self.inspected = None
        self.frame = self.io.capture("race_frame")
        # These overlays can leave part of the racing HUD visible.
        if is_forbidden_purchase_visual(self.frame):
            self.failure = Halt("race_purchase_prompt")
        elif is_in_race_pause_menu_visual(self.frame):
            self.failure = Halt("race_pause_menu")
        self.check()
        return self.frame

    def inspect(self, frame, stage):
        self.check()
        self.frame = frame
        sample = self.io.read(stage, frame=frame)
        require_clear(sample)
        text = merged(sample.words)
        if re.search("暂停|继续比赛|恢复比赛|GAMEMENU|PAUSED|RESUMERACE", text):
            raise Halt("race_pause_menu")
        if re.search("确认|确定|是否|取消|重试|CONFIRM|CANCEL|RETRY", text):
            raise Halt("race_unexpected_dialog")
        self.inspected = sample
        return sample

    def on_hud_gap(self, frame):
        """The TD adapter releases held touches before this OCR callback."""
        try:
            self.inspect(frame, "race_hud_gap")
        except Halt as exc:
            self.failure = exc
            return exc.reason
        return None

    def verify(self, summary, decision):
        self.check()
        if summary.status == "stopped" or summary.stop_reason == "tasker_stopping":
            raise Halt("tasker_stopping", "stopped")
        if summary.status != "finished_race" or summary.race_started is not True:
            raise Halt(f"race_{summary.status}:{summary.stop_reason}", "stop_hook_failed")
        # The shared runner also calls rewards, ads, rank changes and prolonged
        # HUD absence "finished_race". They cannot authorise another race.
        explicit = summary.stop_reason == "screen:result" and summary.last_screen == "result"
        if not explicit and summary.stop_reason != "hud_absent_after_race":
            raise Halt("race_end_unverified:" + summary.stop_reason, "stop_hook_failed")
        if self.frame is not None:
            sample = self.inspected or self.inspect(self.frame, "race_end")
            # A missing HUD alone can also be a loading screen or disconnect.
            if not explicit:
                obs = observe_gauntlet_screen(sample.words, frame=sample.frame)
                verify_bo5_result(obs, decision)
        elif not explicit:
            raise Halt("race_end_without_frame", "stop_hook_failed")
        self.check()
