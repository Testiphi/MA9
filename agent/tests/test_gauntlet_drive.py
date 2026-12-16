import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import cv2

from ma9_agent.gauntlet_drive import (
    AttackDriveCheck, drive_label, drive_mode, nitro_feedback, record_drive_feedback,
)
from ma9_agent.gauntlet_guard import DailyGuard, Halt, Sample
from ma9_agent.td_hud_reader import _MM_PLAYER_X_720P, _MM_PLAYER_Y_720P, _MM_RIM6_720P


class AttackControls(unittest.TestCase):
    def setUp(self):
        self.label = drive_label(Path(__file__).resolve().parents[2])
        self.assertIsNotNone(self.label)
        self.off = np.zeros((720, 1280, 3), np.uint8)
        self.off[99:127, 35:184] = self.label
        self.off[53, (51, 71)] = 255
        for dx, dy in _MM_RIM6_720P:
            self.off[_MM_PLAYER_Y_720P + dy, _MM_PLAYER_X_720P + dx] = (0, 0, 240)
        for x in (1071, 1255):
            self.off[(98, 127), x] = (100, 10, 220)
        self.on = self.off.copy()
        red = self.off[101:128, 201:229]
        red[9, 7:23] = red[14:16, 5:23] = (0, 0, 240)
        red[17:24, 7:10] = red[17:24, 17:20] = (0, 0, 240)
        lime = self.on[101:128, 201:229]
        lime[5:7, 7:24] = lime[12:15, 5:23] = lime[16:24, 15:19] = (0, 240, 190)
        self.monitor = Mock()
        self.io = self.monitor.io
        self.io.read.side_effect = lambda stage, frame: Sample(frame, [], None, None)
        self.report = {}
        self.guard = AttackDriveCheck(self.monitor, self.label, self.report)

    def test_needs_full_hud_label_and_strokes(self):
        self.assertEqual(drive_mode(self.on, self.label), "on")
        self.assertEqual(drive_mode(self.off, self.label), "off")
        for roi in (np.s_[53, 51], np.s_[97:129, 33:186], np.s_[220:260, 115:155],
                    np.s_[92:133, 1050:1270], np.s_[101:128, 201:229]):
            frame = self.off.copy()
            frame[roi] = (0, 0, 240) if roi[-1] == slice(201, 229) else 0
            self.assertIsNone(drive_mode(frame, self.label))
        self.assertIsNone(drive_mode(self.off, None))
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "resource/image/navigation/race/race_touchdrive.png"
            path.parent.mkdir(parents=True)
            path.touch()
            self.assertIsNone(drive_label(root))

    def test_two_confirmations_one_toggle_and_receipt(self):
        self.monitor.capture.side_effect = [self.off, self.off.copy(), self.off.copy(), self.on, self.off]
        self.assertIs(self.guard.capture(None), self.on)
        self.assertEqual(self.report, {"mode":"on", "toggled":True})
        self.assertIs(self.guard.capture(None), self.off)
        self.io.tap.assert_called_once_with((213, 114), "touchdrive_enable_failed")

    def test_on_or_changed_mode_cannot_toggle(self):
        for frames in ([self.on], [self.off, self.on], [self.off, np.zeros_like(self.off)]):
            self.monitor.capture.side_effect = frames
            AttackDriveCheck(self.monitor, self.label, {}).capture(None)
        self.io.read.assert_not_called()
        self.io.tap.assert_not_called()

    def test_prompt_or_stop_prevents_touch(self):
        for signal in ("确认购买", "暂停", "取消", "stopped"):
            self.monitor.capture.side_effect = [self.off, self.off.copy()]
            self.io.read.side_effect = lambda stage, frame: Sample(
                frame, [dict(text=signal, confidence=.99, box=[500, 360, 124, 32])], None, None)
            if signal == "stopped":
                self.monitor.check.side_effect = Halt("tasker_stopping", "stopped")
            with self.assertRaises(Halt):
                AttackDriveCheck(self.monitor, self.label, {}).capture(None)
            self.io.tap.assert_not_called()

    @patch("ma9_agent.mp_runtime._emit_mp_gui_log")
    def test_check_samples_preexisting_hud_only_and_stops_after_two_positive_frames(self, emit):
        visible = self.on.copy()
        cv2.circle(visible, (198,552), 20, (160,160,160), -1)
        cv2.circle(visible, (198,552), 7, (0,0,0), -1)
        cv2.rectangle(visible, (1062,539),(1097,596),(170,170,170),-1)
        previous = dict(ms=0,accepted=0,liveness=SimpleNamespace(alive=True))
        guard = AttackDriveCheck(self.monitor,self.label,self.report,SimpleNamespace(rows=[previous]))
        self.monitor.capture.return_value = visible
        guard.capture(None)
        self.assertNotIn("buttons",self.report)
        previous["accepted"] = 5
        for ms in (100,200,600,800,1200,3200):
            previous["ms"] = ms
            guard.capture(None)
        self.assertEqual(self.report["buttons"],"visible")
        self.assertEqual(len(self.report["button_samples"]),2)
        self.assertEqual(self.monitor.capture.call_count,7)
        self.io.read.assert_not_called()
        self.io.tap.assert_not_called()
        emit.assert_not_called()

    @patch("ma9_agent.mp_runtime._emit_mp_gui_log")
    def test_missing_buttons_warn_once_without_touch_or_hud_gap(self, emit):
        self.guard.sample_controls(np.zeros_like(self.on),0)
        self.assertNotIn("buttons",self.report)
        for ms in range(500,2000,500):
            self.guard.sample_controls(self.on,ms)
        emit.assert_not_called()
        for ms in range(2000,8000,500):
            self.guard.sample_controls(self.on,ms)
        self.assertEqual(self.report["buttons"],"missing")
        self.assertEqual(len(self.report["button_samples"]),8)
        emit.assert_called_once()
        self.io.tap.assert_not_called()


class NitroResponse(unittest.TestCase):
    def row(self, ms, stage="yellow", fill=.63, cmd="none", alive=True):
        return dict(ms=ms, hud=SimpleNamespace(nitro_fill=fill, nitro_stage=stage),
                    command=SimpleNamespace(nitro_cmd=cmd), liveness=SimpleNamespace(alive=alive))

    def test_attempt_needs_fuel_time_and_live_feedback(self):
        attempts = [self.row(0, fill=.1, cmd="tap_1"), self.row(50, cmd="double_tap"),
                    self.row(260, cmd="tap_1", alive=False)]
        end = [self.row(1900, "empty", 0, "tap_1")]
        for signal in (self.row(410, "orange"), self.row(1200, "empty", 0),
                       self.row(900, fill=.49), self.row(900, "purple_sw")):
            self.assertEqual(nitro_feedback(attempts + [signal] + end),
                             dict(nitro_attempts=1, nitro_responses=1))
        for gap in (self.row(800, "empty", 0, alive=False), self.row(900), self.row(1700, "orange")):
            self.assertEqual(nitro_feedback(attempts + [gap] + end),
                             dict(nitro_attempts=1, nitro_responses=0))

    @patch("ma9_agent.mp_runtime._emit_mp_gui_log")
    def test_warning_counts_complete_runs_and_clears_on_response(self, emit):
        io = SimpleNamespace(context=None, nitro_unresponsive=0)
        rows = [self.row(i * 200, cmd="tap_1") for i in range(5)] + [self.row(2600)]
        tape = SimpleNamespace(error=None, dropped=0, inputs_dropped=0, rows=rows)
        report = {}
        record_drive_feedback(io, tape, report, "发夹弯冲刺")
        self.assertEqual(report["unresponsive_races"], 1)
        self.assertIn("发夹弯冲刺", emit.call_args.args[1])
        self.assertIn("5 次喷气", emit.call_args.args[1])
        tape.inputs_dropped = 1
        record_drive_feedback(io, tape, report, "隧道")
        self.assertEqual(io.nitro_unresponsive, 1)
        self.assertEqual(report["feedback_unavailable"], "incomplete_tape")
        tape.inputs_dropped = 0
        tape.rows = [{}]
        record_drive_feedback(io, tape, report, "隧道")
        self.assertEqual(report["feedback_unavailable"], "KeyError")
        tape.rows = rows
        record_drive_feedback(io, tape, {}, "隧道")
        self.assertEqual(io.nitro_unresponsive, 2)
        tape.rows.insert(-1, self.row(1200, "orange"))
        record_drive_feedback(io, tape, {}, "隧道")
        self.assertEqual(io.nitro_unresponsive, 0)
        emit.assert_called_once()

    def test_two_unresponsive_races_prevent_the_next_purchase_or_challenge(self):
        from gauntlet_replay import DailyReplay, lobby, opponents
        from ma9_agent.gauntlet_daily_fsm import GauntletDailyMode, GauntletDailyPolicy

        def after_series(*args):
            guard = DailyGuard(*args)
            guard.nitro_unresponsive = 2
            return guard

        policy = GauntletDailyPolicy(mode=GauntletDailyMode.SANDBAG_DAILY, allow_start_race=True,
                                     allow_coin_refresh=True, daily_blue_tickets=True, prefer_revenge=False)
        for scene in (lobby(gloves=11), opponents(gloves=11)):
            replay = DailyReplay([scene])
            with patch("ma9_agent.gauntlet_daily_fsm.DailyGuard", side_effect=after_series):
                result = replay.run(policy=policy)
            self.assertEqual(result.status, "stop_safety_blocked")
            self.assertIn("触摸屏", result.stop_reason)
            self.assertEqual(replay.clicks, [])

    def test_confirmation_needs_separate_observable_windows_not_an_input_burst(self):
        for stamps in ((0,100,200,300,400), (0,1800,3600)):
            rows = [self.row(ms,cmd="tap_1" if ms in stamps else "none")
                    for ms in range(0,stamps[-1]+1800,100)]
            windows = []
            nitro_feedback(rows,silent_windows=windows)
            self.assertEqual(windows,[0] if stamps[-1]<500 else list(stamps))
        for sparse in ([self.row(100)], [self.row(100),self.row(200)],
                       [self.row(500),self.row(1100,alive=False)]):
            windows = []
            nitro_feedback([self.row(0,cmd="tap_1")]+sparse+[self.row(2500)],silent_windows=windows)
            self.assertEqual(windows,[])

    @patch("ma9_agent.mp_runtime._emit_mp_gui_log")
    def test_slow_losses_only_support_an_input_failure(self, emit):
        def assess(buttons, weak, *, own="00:53.217", times=(0,1900), response=False, lost=True, streak=0):
            io = SimpleNamespace(context=None,nitro_unresponsive=0,weak_losses=streak,
                                 weak_opponent=weak,drive_blocked=None,
                                 race_evidence=dict(race_time=own,opponent_time="00:46.799",won=not lost))
            rows = [self.row(ms,cmd="tap_1" if ms in times else "none",
                             fill=.2 if response and ms==600 else .63) for ms in range(0,10600,100)]
            tape = SimpleNamespace(error=None,dropped=0,inputs_dropped=0,rows=rows)
            report = dict(buttons=buttons)
            record_drive_feedback(io,tape,report,"测试赛道")
            return io.drive_blocked
        self.assertEqual(assess("missing",False),"missing_buttons")
        self.assertEqual(assess("unknown",True),"silent_weak_loss")
        self.assertEqual(assess("unknown",True,own="00:47.016",streak=1),"silent_weak_loss")
        self.assertEqual(assess("unknown",False,times=(0,200,400,1900,3800)),"silent_inputs")
        self.assertIsNone(assess("missing",True,response=True,streak=2))
        self.assertIsNone(assess("visible",True,own="00:47.016"))
        self.assertIsNone(assess("unknown",False))
        self.assertIsNone(assess("unknown",True,own="00:00.000"))
        self.assertIsNone(assess("unknown",True,lost=False))
        self.assertIsNone(assess("missing",True,times=(0,100,200,300,400)))
        self.assertIsNone(assess("missing",True,times=(),streak=3))

    def test_stops_after_first_verified_result_and_does_not_leave_or_continue_on_restart(self):
        from gauntlet_replay import DailyReplay
        from ma9_agent.gauntlet_guard import GuardedHook
        from ma9_agent.gauntlet_drive_settings import pending_review
        from test_gauntlet_bo5 import ACTIVE, ready, result
        def drive(context,decision,*,guard,verify_return):
            verify_return()
            guard.drive_blocked = "missing_buttons"
            return True
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = result(1,"失利")
            for initial in (True,False):
                replay = DailyReplay(([ready(),ready()] if initial else [])+[page])
                report = replay.run(policy=ACTIVE,race_runner_hook=GuardedHook(drive),budget_root=root/"config")
                self.assertEqual(report.status,"stop_safety_blocked",report.to_dict())
                self.assertIn("触摸屏",report.stop_reason)
                self.assertEqual(len(replay.clicks),int(initial))
                self.assertEqual(pending_review(root),"missing_buttons")
                self.assertFalse(report.history[-1]["starts_race"])
                if initial:
                    self.assertEqual(report.history[0]["receipt"],"bo5_race_result")
            self.assertFalse((root/"config/gauntlet-tickets").exists())
