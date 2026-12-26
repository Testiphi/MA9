"""Offline evidence and action-boundary tests. No host input is sent."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent.android_host import AndroidHostSession
from ma9_agent.basic_cycle import BasicCycle
from ma9_agent.device_port import CallableDevicePort
from ma9_agent.mp_control import click, touch_swipe
from ma9_agent.mp_observation import FrameReader
from ma9_agent.settlement_watch import (
    SettlementTimeout, SettlementWindow, before_input, multiplayer_stop, stop_detail,
)


class SettlementWatchTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.
        self.window = SettlementWindow(30, clock=lambda: self.now)
        frame = np.zeros((720, 1280, 3), np.uint8)
        self.reader = FrameReader(lambda _: frame, lambda *_: [], lambda: None)

    def poll(self):
        self.reader.capture(None)
        self.window.poll()

    def test_confirmed_receipt_exit_discards_only_three_new_captures(self):
        with self.window as w:
            self.poll()
            before_input("tap")
            verify = Mock(return_value=True)
            w.watch_exit(verify)
            for _ in range(3):
                self.poll()
                self.assertTrue(w.waiting_for_exit())
                self.assertFalse(w.returned("hub", required=1))
                with self.assertRaises(SettlementTimeout):
                    before_input("tap")
            self.poll()
            self.assertFalse(w.waiting_for_exit())
            self.assertEqual(verify.call_count, 3)
            self.assertEqual(w.inputs, 1)
            self.assertEqual(w.waits["receipt_exit"], 3)

    def test_receipt_exit_cannot_rearm_after_mismatch_input_or_deadline(self):
        with self.window as w:
            self.poll()
            for case in ("price", "changed", "expired", "stale"):
                verify = Mock(return_value=case != "price")
                w.watch_exit(verify)
                if case == "changed":
                    before_input("tap")
                if case == "expired":
                    self.now += 4.1
                if case != "stale":
                    self.poll()
                self.assertFalse(w.waiting_for_exit())
                verify.return_value = True
                self.poll()
                self.assertFalse(w.waiting_for_exit())

    def test_recycled_buffer_counts_only_distinct_consecutive_observations(self):
        with self.window as w:
            self.poll()
            self.assertFalse(w.returned("intro", required=2))
            self.assertFalse(w.returned("intro", required=2))
            self.assertEqual(w.matches, 1)
            self.poll()
            self.assertFalse(w.returned("list", required=2))
            self.poll()
            self.assertTrue(w.returned("list", required=2))
            self.assertEqual(w.captures, 3)
            self.assertEqual(w.waits["return_candidate"], 2)

    def test_overlays_wallet_motion_and_inner_captures_break_old_pairs(self):
        with self.window as w:
            for reason in ("late_popup", "wallet_changing", "reward_control"):
                self.poll()
                self.assertFalse(w.returned("hub", required=3))
                w.hold(reason)
                self.assertFalse(w.returning)
            self.poll()
            self.assertFalse(w.returned("hub", required=3))
            self.reader.capture(None)  # nested observer saw a different page
            self.poll()
            self.assertFalse(w.returned("hub", required=3))
            self.assertEqual(w.matches, 1)
            self.poll()
            self.assertFalse(w.returned("hub", required=3))
            self.poll()
            self.assertTrue(w.returned("hub", required=3))
            before_input("tap")
            self.assertFalse(w.returning)

    def test_an_unrecognized_frame_also_invalidates_return(self):
        with self.window as w:
            self.poll()
            self.assertFalse(w.returned("hub", required=2))
            self.poll()
            self.poll()
            self.assertFalse(w.returned("hub", required=2))
            self.poll()
            self.assertTrue(w.returned("hub", required=2))

    def test_hold_blocks_nested_tap_and_swipe_until_fresh_poll(self):
        controller = SimpleNamespace(post_click=Mock(), post_touch_down=Mock())
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=controller))
        with self.window as w, patch("ma9_agent.mp_control.canvas_point_to_controller", return_value=(3, 4)):
            self.poll()
            w.hold("reveal_symbol")
            with self.assertRaises(SettlementTimeout):
                click(ctx, 3, 4)
            self.reader.capture(ctx)
            with self.assertRaises(SettlementTimeout):
                touch_swipe(ctx, (3, 4), (40, 4), 260)
            controller.post_touch_down.assert_not_called()
            controller.post_click.assert_not_called()
            self.poll()
            w.hold("transition")
            w.poll()  # no new capture
            with self.assertRaises(SettlementTimeout):
                click(ctx, 3, 4)
            self.poll()
            w.stage = "reward"
            self.now += 0.125
            self.assertTrue(click(ctx, 3, 4))
            controller.post_click.assert_called_once_with(3, 4)
            self.assertEqual(w.snapshot()["last_input"], dict(stage="reward", kind="tap", poll=4, elapsed_ms=125))

    def test_deadline_survives_stage_changes_and_nested_readers(self):
        with self.window as w:
            self.poll()
            w.hold("animation")
            self.now = 39.99
            self.poll()
            w.stage = "pass"
            self.assertRaisesRegex(RuntimeError, "nested", SettlementWindow(90).__enter__)
            self.now = 40.
            self.assertRaises(SettlementTimeout, self.reader.capture, None)
            self.assertRaises(SettlementTimeout, before_input, "tap")
            self.assertEqual(w.snapshot()["input_attempts"], 0)
        before_input("tap")  # no stale context after an exit
        self.assertEqual(w.inputs, 0)

    def test_foil_deferral_is_read_only_and_intervening_pages_never_restore_budget(self):
        from ma9_agent.common_popups import classify_common_popup
        from test_season_reward import foil_reward

        for height in (720, 802):
            frame, rows, glint = foil_reward(height)
            rows.append(glint)

            def observe(words):
                self.reader.capture(None)
                w.poll()
                popup = classify_common_popup(words, frame=frame, allow_settlement=True)
                return w.wait_artwork(frame, words, popup, allow_badge=False)

            with self.subTest(height=height), SettlementWindow(30, clock=lambda: self.now) as w:
                for bad in ("6", "购买", "确认", "取消", "继续", "蓝币"):
                    adjacent = dict(text=bad, box=[432, glint["box"][1], 20, 18], confidence=.90)
                    self.assertFalse(observe(rows + [adjacent]))
                for _ in range(10):
                    self.assertTrue(observe(rows))
                    self.assertRaises(SettlementTimeout, before_input, "tap")
                    self.reader.capture(None)
                    w.poll()
                    w.hold("transition")
                self.assertFalse(observe(rows))
                self.assertEqual(w.snapshot()["waits"], {"reveal_symbol": 10, "transition": 10})
                self.assertEqual(w.inputs, 0)

    def test_android_cooperative_pause_cannot_deliver_an_expired_tap(self):
        def pause():
            self.now = 41.
            return False

        callback = Mock()
        port = CallableDevicePort(capture_fn=Mock(), ocr_fn=Mock(), tap_fn=callback,
                                  swipe_fn=callback, pause_wait_fn=pause)
        with self.window:
            self.poll()
            self.assertRaises(SettlementTimeout, port.tap, 3, 4)
            self.assertRaises(SettlementTimeout, port.swipe, 2, 3, 4, 5, 100)
        callback.assert_not_called()
        self.assertEqual(port.action_epoch, 0)

    def test_trace_keeps_cause_and_no_raw_screen(self):
        with self.window as w:
            self.poll()
            w.stage = "promotion"
            w.hold("promotion_preview")
            row = dict(result_confirmed=True, settlement_trace=w.snapshot(),
                       status="stopped_popup_guard", guard_check="league_preview",
                       popup_failure="league_preview_unverified",
                       popup_outcome=dict(kind="settlement_continue", reason="unverified_spend",
                                          account="private", metadata={"text": "private"}, target=[1120, 668]))
        detail = multiplayer_stop(row, "stopped_popup_guard")
        self.assertEqual(detail["stage"], "promotion")
        self.assertEqual(detail["check"], "league_preview")
        self.assertEqual(detail["cause"], "league_preview_unverified")
        self.assertTrue(detail["result_confirmed"])
        self.assertNotIn("private", json.dumps(detail))
        self.assertNotIn("1120", json.dumps(detail))
        self.assertEqual(stop_detail("entry", "https://example.invalid/private")["cause"], "unverified")
        old = dict(popup_outcome="unclassified", selection="none", status="stopped_popup_guard")
        self.assertEqual(multiplayer_stop(old, old["status"])["cause"], old["status"])

    def test_account_interruption_during_reward_uses_policy_without_reissuing_start(self):
        from ma9_agent.daily_loot import Loot
        from ma9_agent import daily_loot

        frame = np.full((802, 1280, 3), 24, np.uint8)
        frame[269:305, 1064:1100] = (80, 20, 235)
        y, x = np.indices((18, 18))
        frame[278:296, 1073:1091][np.minimum(abs(x-y), abs(x+y-17)) <= 2] = 245
        rows = [dict(text="检测到并行存取行为", confidence=.99, box=[470, 268, 340, 36]),
                dict(text="该账号从另一台设备登录。", confidence=.98, box=[445, 392, 390, 30])]

        def run(loot, args):
            state = args.run_progress
            state.observe_hub((100, 4000))
            self.assertTrue(cycle.authorize_loot(state.wallet, 0))
            self.assertTrue(cycle.send_start(cycle.permit_tap))
            state.begin()
            loot.stage = "result"
            loot.race_time = "00:23.100"
            loot.frame, loot.rows = frame, list(rows)
            if risk:
                loot.rows.append(dict(text=risk, confidence=.08, box=[600, 480, 80, 30]))
            loot.text = "".join(w["text"] for w in loot.rows)
            return loot.settle(state.wallet)

        for connected, risk in ((True, ""), (False, ""), (False, "确认购买"), (False, "¥6")):
            with self.subTest(connected=connected, risk=risk), TemporaryDirectory() as folder:
                root = Path(folder)
                host = AndroidHostSession(Path(__file__).resolve().parents[2], root, capture_fn=Mock(),
                                          ocr_fn=Mock(), tap_fn=Mock())
                cycle = host.context.basic_cycle = BasicCycle(root, "regular", "30m", scope="loot_only")
                job = json.loads(cycle.take_json())
                params = dict(job["params"], allow_accessibility_fallback=True, use_state_engine=False)
                outcome = (connected, "reconnected" if connected else "cycle_deadline")
                with patch.object(daily_loot, "_prepare_loot"), patch.object(Loot, "read"), patch.object(
                        Loot, "record"), patch.object(
                        Loot, "loop", autospec=True, side_effect=run) as rounds, patch.object(Loot, "tap") as tap, patch(
                        "ma9_agent.android_host.handle_account_conflict_reconnect", return_value=outcome) as reconnect:
                    result = host.run_task(job["task_id"], params)
                self.assertFalse(result.ok)
                self.assertEqual(rounds.call_count, 1, result)
                tap.assert_not_called()
                self.assertEqual(result.report["rounds_settled"], 0)
                self.assertTrue(result.report["race_in_flight"])
                detail = result.report["guard_detail"]
                self.assertTrue(detail["race_time_seen"])
                if risk:
                    reconnect.assert_not_called()
                    self.assertNotEqual(detail["cause"], "account_conflict")
                else:
                    reconnect.assert_called_once()
                    self.assertEqual(reconnect.call_args.args[2], "30m")
                    self.assertEqual(detail["cause"], "account_conflict")
                    self.assertEqual(detail["receipt"]["last_wait"], "account_conflict")
                    self.assertEqual(result.status, "safety_stopped" if connected else "cycle_deadline")
                cycle.emergency_stop(result.stop_reason)
                cycle.close(stop_reason=result.stop_reason, emergency=True)
                summary = json.loads((cycle.log / "summary.json").read_bytes())
                self.assertEqual(summary["guard_detail"], detail)
                self.assertTrue(summary["suspected_start"])
                self.assertEqual(summary["total_settled"], 0)

    def test_both_host_reports_preserve_original_code_and_navigation_cause(self):
        from ma9_agent.engine.bridge import BridgeSummary
        from ma9_agent.engine.campaign import Report

        nav_fail = BridgeSummary(
            ok=False,
            status_code="stop_safety_blocked",
            terminal="halted",
            booked_rounds=0,
            booked_coins=0,
            starts_sent=0,
            report=Report("halted", "popup:unverified_price_persisted", {"classic": 0}, {}),
        )
        for desktop in (False, True):
            with self.subTest(desktop=desktop), TemporaryDirectory() as folder:
                root = Path(folder)
                ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace()))
                opts = (dict(desktop_context=ctx) if desktop else
                        dict(capture_fn=Mock(), ocr_fn=Mock(), tap_fn=Mock()))
                log = []
                host = AndroidHostSession(root, root, log_fn=log.append, **opts)
                cycle = host.context.basic_cycle = BasicCycle(root, "check", "30m")
                job = json.loads(cycle.take_json())
                with patch("ma9_agent.engine.bridge.execute_bridged_job", return_value=nav_fail), patch.object(
                        host, "_probe_live_account_conflict", return_value=False):
                    res = host.run_task(job["task_id"], job["params"])
                self.assertFalse(res.ok)
                self.assertEqual(res.stop_reason, "popup:unverified_price_persisted")
                detail = res.report["guard_detail"]
                self.assertEqual(detail["stage"], "navigation")
                self.assertEqual(detail["cause"], "popup:unverified_price_persisted")
                cycle.emergency_stop(res.stop_reason)
                cycle.close(stop_reason=res.stop_reason, emergency=True)
                info = json.loads((cycle.log / "summary.json").read_bytes())
                self.assertEqual(info["guard_detail"], detail)
                self.assertFalse(info["suspected_start"])
                self.assertEqual(info["total_settled"], 0)
                self.assertFalse(cycle.proof_path.is_file())
                events = [json.loads(line) for line in (cycle.log / "events.jsonl").read_bytes().splitlines()]
                self.assertEqual([x["guard_detail"] for x in events if x["event"] == "emergency_stop"], [detail])
                path = root / "debug" / ("desktop_runs" if desktop else "android_runs")
                saved, = path.glob("*.json")
                self.assertEqual(json.loads(saved.read_bytes())["report"]["guard_detail"], detail)
                self.assertTrue(any("安全停机" in line for line in log))
