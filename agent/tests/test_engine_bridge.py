"""Unit tests for the Phase 2 dual-platform EngineBridge gray switch."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

from ma9_agent.android_host import AndroidHostSession
from ma9_agent.engine.bridge import (
    BridgeSummary,
    ENGINE_GRAY_ENV,
    ENGINE_GRAY_REL,
    _BoundedJob,
    _StatusMirror,
    classic_goal_from_params,
    gray_engine_enabled,
    run_desktop_daily,
    run_desktop_mp_classic,
    run_desktop_mp_series,
)
from ma9_agent.mp_event_pool import Event
from ma9_agent.mp_workflows import SeriesSettings
from ma9_agent.engine.campaign import Report
from ma9_agent.engine.chart import Outcome
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.status_server import latest_snapshot, project

ROOT = Path(__file__).resolve().parents[2]


class EngineBridgeTests(unittest.TestCase):
    def test_loot_selection_log_displays_positive_detail_fuel_and_known_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            messages = []
            mirror = _StatusMirror(Path(tmp), "车辆战利品", emit_log=messages.append)
            mirror.on_journal_line(json.dumps(dict(event="job", name="daily.loot")))
            base = dict(event="choice", choice="ready", model="ds", fuel=2, capacity=6)
            for changes in ({}, {"model": "private"}, {"fuel": 0}, {"capacity": 99}, {"choice": "unsure"},
                            {"fuel": 65536, "capacity": 7}, {"capacity": 0}, {"fuel": True}):
                mirror.on_journal_line(json.dumps({**base, **changes}))
            self.assertEqual(len(messages), 4)
            self.assertIn("DS，油量 2/6", messages[0])
            self.assertIn("DS，油量 2/99", messages[2])
            self.assertIn("DS，油量 65536/7", messages[3])
            self.assertNotIn("private", str(messages))

    def test_gray_switch_defaults_race_engines_on_and_honors_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(ENGINE_GRAY_ENV, None)
                self.assertTrue(gray_engine_enabled(root, mode="multiplayer"))
                self.assertTrue(gray_engine_enabled(root, mode="daily_loot"))
                self.assertTrue(gray_engine_enabled(root, mode="daily_events"))

                cfg = root / ENGINE_GRAY_REL
                cfg.parent.mkdir(parents=True, exist_ok=True)
                cfg.write_text(
                    json.dumps({"enabled": True, "modes": {"multiplayer": True, "daily_loot": False}}),
                    encoding="utf-8",
                )
                self.assertTrue(gray_engine_enabled(root, mode="multiplayer"))
                self.assertFalse(gray_engine_enabled(root, mode="daily_loot"))
                self.assertTrue(gray_engine_enabled(root, mode="daily_events"))

                cfg.write_text(
                    json.dumps({"enabled": True, "modes": {"multiplayer": False}}),
                    encoding="utf-8",
                )
                self.assertFalse(gray_engine_enabled(root, mode="multiplayer"))

                with mock.patch.dict(os.environ, {ENGINE_GRAY_ENV: "0"}):
                    self.assertFalse(gray_engine_enabled(root, mode="multiplayer"))
                    self.assertTrue(
                        gray_engine_enabled(root, params={"use_state_engine": True}, mode="multiplayer")
                    )

    def test_classic_goal_translation_respects_preview_and_stop_rules(self):
        self.assertEqual(
            classic_goal_from_params({"allow_start_race": False, "stop_rule": "series_full"}).milestone,
            None,
        )
        self.assertEqual(
            classic_goal_from_params({"allow_start_race": True, "stop_rule": "series_full"}).milestone,
            34000,
        )
        g_legend = classic_goal_from_params({"allow_start_race": True, "stop_rule": "series_full_or_legend"})
        self.assertEqual(g_legend.milestone, 34000)
        self.assertIn("传奇", g_legend.leagues)
        self.assertEqual(
            classic_goal_from_params({
                "allow_start_race": True,
                "stop_rule": "target_rating",
                "stop_target_rating": 1900,
            }).rating,
            1900,
        )
        g_lg = classic_goal_from_params({
            "allow_start_race": True,
            "stop_rule": "target_league",
            "stop_target_league": "翡翠",
        })
        self.assertTrue(g_lg.reached({"league": "钻石"}))
        self.assertFalse(g_lg.reached({"league": "白金"}))

        g_comb = classic_goal_from_params({
            "allow_start_race": True,
            "stop_rule": "series_full_and_league",
            "stop_target_league": "翡翠",
        })
        self.assertFalse(g_comb.reached({"milestone": 34000, "league": "白金"}))
        self.assertTrue(g_comb.reached({"milestone": 34000, "league": "钻石"}))

        g_fixed = classic_goal_from_params({
            "allow_start_race": True,
            "allowed_leagues": ("白银", "黄金", "白金"),
        })
        self.assertEqual(g_fixed.allowed_leagues, frozenset({"白银", "黄金", "白金"}))

    def test_basic_cycle_deadline_during_armed_start_cancels_ledger_cleanly(self):
        from ma9_agent.basic_cycle import BasicCycle
        from ma9_agent.engine.classic_selection import advance_classic_fuel
        from ma9_agent.engine.cycle_bridge import make_cycle_hooks
        from ma9_agent.engine.ledger import CANCELLED, StartWithheld
        from ma9_agent.engine.mp_flow import Choice, Selection
        from ma9_agent.mp_card_screen import MPCardVisual

        for expire_during_pause in (False, True):
            with self.subTest(expire_during_pause=expire_during_pause), tempfile.TemporaryDirectory() as tmp:
                data_root = Path(tmp)
                t = [100.0]
                wall = [10000.0]
                cycle = BasicCycle(data_root, "regular", "30m", clock=lambda: t[0], now=lambda: wall[0])
                job = json.loads(cycle.take_json())
                self.assertEqual(job["params"]["event"], "classic")

                ledger_path = data_root / "debug/engine/starts.jsonl"
                ledger = StartLedger(ledger_path, lambda: wall[0])
                clicks: list[tuple[int, int]] = []

                class DummyHost:
                    def __init__(self):
                        self.ledger = ledger
                        self.start_tap_wrapper = None

                    def tap(self, x: int, y: int) -> bool:
                        if self.start_tap_wrapper is not None and self.ledger.in_flight and self.ledger.current.phase == "armed":
                            return bool(self.start_tap_wrapper(lambda: self._raw_tap(x, y)))
                        return self._raw_tap(x, y)

                    def _raw_tap(self, x: int, y: int) -> bool:
                        if expire_during_pause:
                            # Simulate cooperative pause crossing the 2h cycle deadline right before permit_tap!
                            t[0] += 7300.0
                            wall[0] += 7300.0
                        if not cycle.permit_tap():
                            return False
                        clicks.append((x, y))
                        return True

                dummy_host = DummyHost()
                before_launch, _ = make_cycle_hooks(cycle, dummy_host, "classic")

                card = MPCardVisual(0, (430, 195, 450, 227), True, "HAS_OIL", 1000, True, False, 5, 5,
                                    3229, (500, 250), vehicle_title="TEST", priority_index=0)
                picked = Selection(Choice.READY, "selected_ready", 3229, facts={
                    "league": "白金",
                    "max_score": 3300,
                    "raw": {
                        "league": "白金",
                        "card": card.to_dict(),
                        "performance": {"model": "TEST", "rating": 3229},
                        "detail": {"fuel_cur": 4, "fuel_max": 5, "touchdrive_on": True},
                    },
                })
                lobby_facts = {"league": "白金", "rating": 1420, "milestone": 500}
                detail_facts = {"playable": True, "touchdrive": True, "fuel": 4, "tank": 5, "score": 3229}
                self.assertIsNone(before_launch(lobby_facts, picked, detail_facts, (500, 10000)))
                self.assertIsNotNone(cycle.active_start)

                permit = ledger.reserve("classic", session="s1", before=(500, 10000))
                ledger.arm(permit)
                self.assertTrue(ledger.in_flight)

                if not expire_during_pause:
                    t[0] += 7300.0
                    wall[0] += 7300.0

                with self.assertRaises(StartWithheld):
                    dummy_host.tap(1110, 650)

                self.assertEqual(clicks, [])
                self.assertFalse(cycle.delivered)
                self.assertFalse(cycle.suspected_start)
                self.assertIsNone(cycle.active_start)
                self.assertEqual(cycle.reservations, 0)
                self.assertFalse(ledger.in_flight)
                self.assertEqual(ledger.entries[permit.entry.id].phase, CANCELLED)
                self.assertIs(ledger.entries[permit.entry.id].facts.get("delivered"), False)

                reloaded = StartLedger(ledger_path, lambda: wall[0])
                self.assertFalse(reloaded.in_flight)
                self.assertEqual(reloaded.entries[permit.entry.id].phase, CANCELLED)
                cycle.close()

        # Also verify multi-round Classic fuel-order advancement helper preserves rotate/drain semantics.
        strat_rot = {"fuel_policy": "rotate", "leagues": {"青铜": ["first", "second"]}}
        raw_first = {
            "league": "青铜",
            "card": {"priority_index": 0, "vehicle_title": "FIRST"},
            "performance": {"model": "FIRST", "rating": 3229},
        }
        advance_classic_fuel(strat_rot, {
            "selection": {"raw": raw_first},
            "lobby": {"league": "青铜"},
            "post_lobby": {"league": "青铜"},
            "detail": {"fuel": 3, "tank": 4},
        })
        self.assertEqual(strat_rot["leagues"]["青铜"], ["second", "first"])

    def test_bounded_job_stops_cleanly_at_exact_max_rounds_and_updates_status_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            debug = Path(tmp) / "debug"
            ledger = StartLedger(debug / "engine/starts.jsonl", lambda: 1000.0)
            lines: list[str] = []
            mirror = _StatusMirror(debug, "多人上", emit_log=lines.append, goal_text="目标 2 局")
            calls = [0]

            class FakeJob:
                name = "classic"

                def run(self):
                    idx = calls[0]
                    calls[0] += 1
                    before_coins = 1000 + idx * 3500
                    p = ledger.reserve("classic", session=1, before=(100, before_coins))
                    ledger.arm(p)
                    ledger.advance("pressed")
                    ledger.advance("entered")
                    ledger.advance("finished")
                    from ma9_agent.engine.ledger import Receipt

                    ledger.settle(Receipt("classic", 1, p.entry.id, 3500, (100, before_coins + 3500),
                                          (f"01100{calls[0]}", 1), "result"))
                    return Outcome("finished", "round", "settle", facts={
                        "league": "精英",
                        "rating": 1840 + calls[0],
                        "milestone": 34000,
                        "finish_rank": 1,
                        "coins": 3500,
                    })

            bounded = _BoundedJob(FakeJob(), ledger, max_rounds=2, wait_when_parked=False, mirror=mirror)
            r1 = bounded.run()
            self.assertEqual(r1.result, "round")
            self.assertEqual(bounded.booked_rounds, 1)
            r2 = bounded.run()
            self.assertEqual(r2.result, "goal")
            self.assertEqual(bounded.terminal_result, "round_limit")
            self.assertEqual(bounded.booked_rounds, 2)
            # A subsequent scheduler check would not launch a 3rd race.
            r3 = bounded.run()
            self.assertEqual(calls[0], 2)
            self.assertEqual(r3.result, "goal")

            snap = latest_snapshot(debug)
            projected = project(snap)
            self.assertEqual(projected["event"], "多人上")
            self.assertEqual(projected["completed"], 2)
            self.assertEqual(projected["win_streak"], 2)
            self.assertEqual(projected["league"], "精英")

            # A race launched in THIS bounded run that closes as uncredited (e.g. toast over top-bar balance)
            # still counts toward max_rounds so single-ticket runs never spend an extra ticket.
            class ToastUncreditedJob:
                name = "daily.cups"

                def run(self):
                    from ma9_agent.engine.ledger import Receipt

                    p = ledger.reserve("daily.cups", session="s2", before=(200, 5000))
                    ledger.arm(p)
                    ledger.advance("pressed", delivered=True)
                    ledger.advance("entered")
                    ledger.advance("finished")
                    ledger.settle(Receipt("daily.cups", "s2", p.entry.id, 4200, None, ("0040016", 1), "result"))
                    return Outcome("finished", "uncredited", "collect", facts={"reason": "balance_unreadable"})

            b_cup = _BoundedJob(ToastUncreditedJob(), ledger, max_rounds=1, wait_when_parked=False, mirror=mirror)
            out_cup = b_cup.run()
            self.assertEqual(out_cup.result, "goal")
            self.assertEqual(b_cup.terminal_result, "round_limit")
            self.assertEqual(b_cup.played_rounds, 1)

    def test_unprotected_trial_counts_played_rounds_even_when_rating_is_missing(self):
        from engine_kit import VirtualClock
        from ma9_agent.engine.campaign import Campaign, Plan
        from ma9_agent.engine.ledger import Receipt

        for result in ("uncredited", "round"):
            with self.subTest(result=result), tempfile.TemporaryDirectory() as tmp:
                clock = VirtualClock()
                folder = Path(tmp)
                ledger = StartLedger(folder / "starts.jsonl", clock.wall)
                restart = mock.Mock()
                before = (200, 5000)
                after = (200, 8500) if result == "round" else None
                lines = []

                class Trial:
                    name = "series.trial"

                    def run(self):
                        permit = ledger.reserve(self.name, session="trial", before=before)
                        ledger.arm(permit)
                        ledger.advance("entered")
                        ledger.advance("finished")
                        ledger.settle(Receipt(self.name, "trial", permit.entry.id, 3500, after, ("012345",)))
                        return Outcome("finished", result, "settle", facts={})

                job = _BoundedJob(Trial(), ledger, max_rounds=2, wait_when_parked=False, strict_rounds=True,
                                  mirror=_StatusMirror(folder, "多人中", emit_log=lines.append))
                campaign = Campaign([Plan(job)], ledger, clock, folder / "board.json", restart=restart)
                report = campaign.run(seconds=120)
                self.assertIn(report.status, ("deadline", "finished"))
                self.assertEqual((job.played_rounds, ledger.used("series.trial")), (2, 2))
                restart.assert_not_called()
                self.assertEqual(any("第 1 局已结算" in line for line in lines), result == "round")

    def test_desktop_adapters_write_reports_and_propagate_failure_reasons(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
            ok_summary = BridgeSummary(
                ok=True,
                status_code="dry_run_ready",
                terminal="preview",
                booked_rounds=0,
                booked_coins=0,
                starts_sent=0,
                report=Report("finished", "classic: preview", {"classic": 0}, {}),
                facts={"league": "精英", "fuel": 4},
            )
            with mock.patch("ma9_agent.engine.bridge.execute_bridged_job", return_value=ok_summary), \
                 mock.patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                self.assertTrue(run_desktop_mp_classic(ctx, root, {"allow_start_race": False}))
            saved = json.loads((root / "debug/mp_loop_run_live.json").read_text("utf-8"))
            self.assertEqual(saved["engine"], "state_machine")
            self.assertEqual(saved["status"], "dry_run_ready")
            self.assertFalse(saved["starts_race"])

            fail_summary = BridgeSummary(
                ok=False,
                status_code="stop_safety_blocked",
                terminal="halted",
                booked_rounds=0,
                booked_coins=0,
                starts_sent=0,
                report=Report("halted", "spending: purchase:dismiss_unconfirmed", {"daily.loot": 0}, {}),
            )
            from ma9_agent.player_workflow import current

            state = {"task": "车辆战利品", "stage": "启动"}
            tok = current.set(state)
            try:
                with mock.patch("ma9_agent.engine.bridge.execute_bridged_job", return_value=fail_summary), \
                     mock.patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                    self.assertFalse(run_desktop_daily(ctx, root, "daily_loot", SimpleNamespace(mode="race", rounds=1, track="自动识别")))
                self.assertEqual(state["reason"], "stop_safety_blocked")
            finally:
                current.reset(tok)

    def test_android_host_preserves_shizuku_gate_and_routes_when_gray_switch_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "data"
            data_root.mkdir()
            frame = np.zeros((720, 1280, 3), np.uint8)
            no_mt = AndroidHostSession(
                ROOT,
                data_root,
                capture_fn=lambda: frame,
                ocr_fn=lambda img, roi, **kw: [],
                supports_multitouch=False,
            )
            # Even with use_state_engine=True, live racing on Android MUST require Shizuku multitouch.
            blocked = no_mt.run_task("multiplayer", {"mode": "race", "event": "classic", "use_state_engine": True})
            self.assertFalse(blocked.ok)
            self.assertEqual(blocked.status, "shizuku_required")

            mt = AndroidHostSession(
                ROOT,
                data_root,
                capture_fn=lambda: frame,
                ocr_fn=lambda img, roi, **kw: [],
                supports_multitouch=True,
            )
            fake_summary = BridgeSummary(
                ok=True,
                status_code="completed",
                terminal="round_limit",
                booked_rounds=1,
                booked_coins=4200,
                starts_sent=1,
                report=Report("finished", "classic: goal", {"classic": 1}, {}),
                facts={"coins": 4200},
            )
            with mock.patch("ma9_agent.engine.bridge.execute_bridged_job", return_value=fake_summary) as mocked:
                res = mt.run_task("multiplayer", {"mode": "race", "event": "classic", "use_state_engine": True})
            self.assertTrue(res.ok)
            self.assertEqual(res.status, "completed")
            self.assertEqual(res.report["engine"], "state_machine")
            self.assertEqual(res.report["rounds_settled"], 1)
            mocked.assert_called_once()

    def test_top_dock_emoji_is_stripped_globally_without_weakening_text_or_currency_vetoes(self):
        from ma9_agent.engine.evidence import strip_system_edge_noise

        frame = np.zeros((720, 1280, 3), np.uint8)
        rows = [
            {"text": "晋级奖励", "confidence": 0.99, "box": [224, 34, 137, 38]},
            {"text": "😍", "confidence": 0.38, "box": [554, 0, 44, 25]},
            {"text": "¥", "confidence": 0.20, "box": [554, 0, 44, 25]},
            {"text": "9", "confidence": 0.30, "box": [554, 0, 44, 25]},
            {"text": "买", "confidence": 0.30, "box": [554, 0, 44, 25]},
            {"text": "😍", "confidence": 0.38, "box": [554, 120, 44, 25]},
        ]
        filtered = strip_system_edge_noise(rows, frame)
        self.assertEqual(len(filtered), 5)
        self.assertNotIn({"text": "😍", "confidence": 0.38, "box": [554, 0, 44, 25]}, filtered)

    def test_detail_periodic_badge_and_back_self_motion_guards(self):
        import cv2
        from engine_kit import VirtualClock
        from ma9_agent.engine.evidence import PageCatalog
        from ma9_agent.engine.gateway import Effect, Gateway, Observer
        from ma9_agent.engine.mp_pages import multiplayer_pages
        from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
        from test_engine_pages import J50, shot

        base, base_rows = shot(J50)
        cat = PageCatalog(multiplayer_pages(ROOT))

        def run_action(frame_after, extra_rows, button: str, effect: Effect) -> bool:
            with tempfile.TemporaryDirectory() as td:
                clk, taps = VirtualClock(), []
                rows = [*base_rows, *extra_rows]
                obs = Observer(
                    lambda: (clk.sleep(0.02) or frame_after.copy()),
                    lambda _im: (clk.sleep(0.30) or list(rows)),
                    cat,
                    clk,
                    lambda: False,
                    roi_provider=DEFAULT_ROI_PROVIDER,
                )
                led = StartLedger(Path(td) / "act.jsonl", clk.wall)
                gw = Gateway(obs, lambda *a: taps.append(a) or True, led)
                gw.look()
                permit = led.reserve("classic", before=(22606, 17743118)) if effect is Effect.START_RACE else None
                res = gw.press(button, effect, permit)
                return bool(res.dispatched and len(taps) == 1)

        # Positive 1: START_RACE tolerates left-edge [!] badge '！', marquee wrap fragments, and periodic foil wave.
        after_badge = base.copy()
        after_badge[310:330, 26:42] = (20, 225, 245)
        after_badge[100:150, 80:145] = (90, 180, 220)
        self.assertTrue(run_action(after_badge, (
            {"text": "！", "confidence": 0.542, "box": [29, 318, 11, 12]},
            {"text": "PUR SPORT", "confidence": 0.95, "box": [172, 133, 140, 27]},
            {"text": "CH", "confidence": 0.91, "box": [365, 131, 38, 31]},
            {"text": "回", "confidence": 0.66, "box": [4, 346, 26, 23]},
        ), "发车", Effect.START_RACE))

        # Negative 1: Price/spend words anywhere on screen block START_RACE 100%.
        for threat, box in (
            ("$9", [90, 120, 36, 18]),
            ("BUY", [90, 120, 44, 18]),
            ("购买", [540, 320, 54, 24]),
            ("¥9", [540, 320, 40, 24]),
        ):
            self.assertFalse(run_action(after_badge, ({"text": threat, "confidence": 0.90, "box": box},),
                                        "发车", Effect.START_RACE), threat)

        # Positive 2 & Negative 2: Effect.BACK passes periodic crown sheen, while paid center popup blocks!
        crown_sheen = base.copy()
        cv2.line(crown_sheen, (240, 12), (295, 48), (250, 250, 250), 3)
        self.assertTrue(run_action(crown_sheen, (), "返回", Effect.BACK))
        self.assertFalse(run_action(crown_sheen, (
            {"text": "购买", "confidence": 0.96, "box": [540, 320, 56, 24]},
            {"text": "确认", "confidence": 0.96, "box": [620, 380, 56, 24]},
        ), "返回", Effect.BACK))


if __name__ == "__main__":
    unittest.main()
