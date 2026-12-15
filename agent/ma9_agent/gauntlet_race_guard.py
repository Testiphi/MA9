"""Gauntlet-only interrupt and finish checks around the shared TD driver."""
from __future__ import annotations

import re

from .common_popups import is_in_race_pause_menu_visual
from .gauntlet_reconnect import conflict_corner
from .account_conflict import account_conflict_from_ocr
from .currency_guard import is_forbidden_purchase_visual
from .gauntlet_daily_fsm import GauntletScreenState, observe_gauntlet_screen, verify_bo5_result
from .gauntlet_guard import DailyGuard, Halt, merged, require_clear


class RaceMonitor:
    """Use the driver's current frame. Never dismiss, reconnect or recapture on failure."""

    def __init__(self, io: DailyGuard, decision):
        self.io = io
        self.decision = decision
        self.failure = None
        self.frame = self.inspected = None
        self.results = {}
        self.finish_animation = False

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
        elif conflict_corner(self.frame):
            sample = self.io.read("race_phone_check", frame=self.frame)
            if account_conflict_from_ocr(sample.words)["detected"]:
                self.failure = Halt("account_conflict", "stop_handoff_critical")
        self.check()
        return self.frame

    def check_result(self, obs):
        verify_bo5_result(obs, self.decision)
        # During a HUD gap, on driver exit and after returning to the daily
        # loop, the same numbered race must not change identity or outcome.
        outcome = (obs.bo5_race_index, obs.bo5_race_won, obs.attack_summary_won)
        if self.results.setdefault(obs.screen, outcome) != outcome:
            raise Halt("bo5_result_changed", "stop_hook_failed")

    def inspect(self, frame, stage):
        self.check()
        self.frame = frame
        sample = self.io.recheck_bo5(self.io.read(stage, frame=frame))
        self.frame = frame = sample.frame
        # A pink countdown digit can match the generic close-X template.
        # No modal action is possible in this observer.
        require_clear(sample, allow_close_x=False)
        text = merged(sample.words)
        if re.search("暂停|继续比赛|恢复比赛|GAMEMENU|PAUSED|RESUMERACE", text):
            raise Halt("race_pause_menu")
        if re.search("确认|确定|是否|取消|重试|立即领取|错失机会|CONFIRM|CANCEL|RETRY|CLAIMNOW", text):
            raise Halt("race_unexpected_dialog")
        obs = observe_gauntlet_screen(sample.words, frame=frame, allow_generic_close_x=False)
        self.io.check()
        if obs.screen is not GauntletScreenState.UNKNOWN:
            self.check_result(obs)
        self.finish_animation = (stage in ("race_hud_gap", "finish_animation", "race_end")
                                 and obs.screen is GauntletScreenState.UNKNOWN and not self.results
                                 and ("要挑战" in text or not any(
                                     w.get("confidence",0) >= .7 and len(w["text"].strip()) >= 2
                                     for w in sample.words)))
        self.inspected = obs
        return obs

    def on_hud_gap(self, frame):
        """The TD adapter releases held touches before this OCR callback."""
        try:
            obs = self.inspect(frame, "race_hud_gap")
            if obs.screen in self.results:
                return "bo5_receipt"
        except Halt as exc:
            self.failure = exc
            return exc.reason
        return None

    def verify(self, summary):
        self.check()
        if summary.status == "stopped" or summary.stop_reason == "tasker_stopping":
            raise Halt("tasker_stopping", "stopped")
        if summary.status != "finished_race" or summary.race_started is not True:
            raise Halt(f"race_{summary.status}:{summary.stop_reason}", "stop_hook_failed")
        # The shared runner also calls rewards, ads, rank changes and prolonged
        # HUD absence "finished_race". They cannot authorise another race.
        explicit = summary.stop_reason == "screen:result" and summary.last_screen == "result"
        missing = summary.stop_reason == "hud_absent_after_race" and summary.last_screen == "unknown"
        if not explicit and not missing:
            raise Halt("race_end_unverified:" + summary.stop_reason, "stop_hook_failed")
        if self.frame is not None:
            obs = self.inspected or self.inspect(self.frame, "race_end")
            # Some tracks keep the chase camera past the HUD timeout.
            # Only wait on an empty post-finish transition. A conflicting
            # result, popup or interruption is terminal on its first frame.
            if (missing or explicit) and (getattr(summary, "accepted_progress", 0) or 0) >= 99:
                for _ in range(8):
                    if not self.finish_animation:
                        break
                    self.io.wait(.6)
                    obs = self.inspect(self.io.capture("finish_animation"), "finish_animation")
            if obs.screen is GauntletScreenState.UNKNOWN:
                raise Halt("bo5_finish_receipt_unverified", "stop_hook_failed")
        elif not explicit:
            raise Halt("race_end_without_frame", "stop_hook_failed")
        self.check()
