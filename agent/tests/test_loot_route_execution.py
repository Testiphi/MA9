"""Exercise the real seven-map catalog and the last line before issuing driving inputs."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent.engine.loot_host import LootHost
from ma9_agent.engine.loot_routes import weekly_routes
from ma9_agent.engine.mp_flow import Drive
from ma9_agent.loot_replay import load_loot_rules
from ma9_agent.runtime_config import load_resolved_strategies
from ma9_agent.td_hud_reader import TDProgressReader
from ma9_agent.td_race_adapter import compute_strategy_fingerprint
from test_td_hud_reader import _render_progress_frame

ROOT = Path(__file__).resolve().parents[2]


class LootRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = load_loot_rules(ROOT)
        cls.catalog = load_resolved_strategies(ROOT)

    def port(self):
        port = object.__new__(LootHost)
        port.host = SimpleNamespace(root=ROOT, context=None, clock=Mock(), capture=Mock(), journal=Mock())
        port._overlay = Mock()
        port._last_car_facts = {"vehicle_title": "KTM X-Bow GTX", "score": 1738}
        port._loot_rules = self.rules
        port._routes = weekly_routes(self.catalog, self.rules)
        port.route_info = {}
        return port

    def test_all_seven_real_documents_reach_controller_with_stall_recovery_armed(self):
        port = self.port()
        self.assertTrue(port.preflight_routes())
        self.assertEqual(len(port._routes), 7)
        with patch("ma9_agent.engine.loot_host.run_td_strategy_race") as driver:
            driver.return_value = SimpleNamespace(status="finished_race", stop_reason="screen:result",
                                                  accepted_progress=99, fired_actions=6, fallback_takeover_triggered=False)
            for city, track, event_id in self.rules["week"]:
                with self.subTest(track=track):
                    doc = port._routes[city, track]
                    port._bind_loading_strategy = Mock(return_value=(doc, "loading_ocr"))
                    self.assertIs(port.drive(Mock(), joining=False), Drive.FINISHED)
                    self.assertIs(driver.call_args.args[1], doc)
                    self.assertTrue(driver.call_args.kwargs["smart_drive_fallback"])
                    self.assertEqual(port.route_info["event_id"], event_id)
                    self.assertGreater(port.route_info["actions"], 0)
                    self.assertEqual(port.route_info["kind"], "replay" if event_id in {2, 45, 50} else "strategy")
                    if track == "铁道迷":
                        self.assertEqual(port.route_info["actions"], 10)
            driver.return_value.accepted_progress = 0
            driver.return_value.fired_actions = 0
            self.assertIs(port.drive(Mock(), joining=False), Drive.FINISHED)
            self.assertEqual(port.route_info["quality"], "no_progress")
            self.assertTrue(port.preflight_routes())

    def test_route_proof_requires_acknowledged_inputs_and_expected_strategy(self):
        port = self.port()
        doc = port._routes["西部牧场", "铁道迷"]
        fingerprint = compute_strategy_fingerprint(doc)
        counts = dict(route_swipe_left=1, route_swipe_right=2, nitro_tap=5)
        base = dict(status="finished_race", stop_reason="screen:result", accepted_progress=99,
                    fired_actions=10, planned_actions=10, missed_actions=0, fallback_takeover_triggered=False,
                    strategy_sha256_12=fingerprint, touch_counts=counts, action_exceptions=[])
        for expected, changes in (
            (None, {}),
            ("route_mismatch", dict(strategy_sha256_12="other")),
            ("route_mismatch", dict(fallback_takeover_triggered=True)),
            ("input_unconfirmed", dict(touch_counts={})),
            ("input_unconfirmed", dict(touch_counts=dict(counts, release_failed=1))),
            ("input_unconfirmed", dict(touch_counts=dict(counts, route_swipe_failed=1))),
            ("input_unconfirmed", dict(action_exceptions=[[0, "a11y_input_error", "td_click_failed"]])),
            ("route_incomplete", dict(touch_counts=dict(counts, route_swipe_right=1))),
        ):
            with self.subTest(changes=changes):
                port.route_info = {"strategy_sha256_12": fingerprint}
                done = SimpleNamespace(**{**base, **changes})
                self.assertEqual(port._record_drive(done, doc["actions"]), expected)
                self.assertEqual(port.route_info["fired"], 10)
                self.assertEqual(port.route_info["touch_counts"], done.touch_counts)

    def test_rejected_accessibility_swipe_or_deferred_stationary_hold_is_not_success(self):
        from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort
        from ma9_agent.race_controller import TDControlCommand
        from ma9_agent.td_race_adapter import MaaTDTouchActuator

        port = CallableDevicePort(capture_fn=lambda: np.zeros((720, 1280, 3), np.uint8), ocr_fn=lambda *_: [],
                                  touch_down_fn=lambda *_: False, touch_up_fn=lambda *_: False,
                                  swipe_fn=lambda *_: False, supports_multitouch=False)
        context = AndroidContextBridge(port)
        actuator = MaaTDTouchActuator(context.tasker.controller, context=context, sleep=lambda _: None)
        actuator.apply(TDControlCommand(drift_cmd="hold"))
        actuator.apply(TDControlCommand(drift_cmd="release"))
        actuator.apply(TDControlCommand(route_cmd="swipe_right"))
        self.assertFalse(actuator.last_swipe_ok)
        self.assertEqual(actuator.touch_counts["route_swipe_right"], 0)
        self.assertEqual(actuator.touch_counts["route_swipe_failed"], 1)
        self.assertEqual(actuator.touch_counts["drift_up"], 0)
        self.assertEqual(actuator.touch_counts["release_failed"], 1)

    def test_missing_duplicate_wrong_event_and_empty_route_block_starts(self):
        week = self.rules["week"]
        for bad in (week[:6], week[:6] + week[:1], week[:6] + [[*week[6][:2], 1999]]):
            self.assertFalse(weekly_routes(self.catalog, {"week": bad}))
        cat = Mock()
        cat.get.return_value = dict(city=week[0][0], track=week[0][1], status="verified_live",
                                    event_id=week[0][2], actions=[])
        self.assertFalse(weekly_routes(cat, self.rules))
        self.assertFalse(cat.get.call_args.kwargs["allow_leaf_fallback"])

    def test_missing_banner_uses_the_weekday_route_and_a_recognized_map_takes_precedence(self):
        port = self.port()
        port._recognizer = Mock()
        port.host.clock.wall.return_value = 1798356000
        pair = port._scheduled_weekday_pair()
        actual = next(p for p in port._routes if p != pair)
        with patch("ma9_agent.engine.loot_host.read_loading_track", side_effect=[None, actual, pair]):
            doc, source = port._bind_loading_strategy(Mock())
            self.assertIs(doc, port._routes[pair])
            self.assertEqual(source, "scheduled_weekday")
            self.assertEqual(port._bind_loading_strategy(Mock()), (port._routes[actual], "loading_ocr"))
            self.assertEqual(port._bind_loading_strategy(Mock()), (port._routes[pair], "loading_ocr_weekly"))

    def test_without_a_document_smart_drive_runs_and_checks_the_real_finish(self):
        port = self.port()
        port._bind_loading_strategy = Mock(return_value=(None, "smart_drive"))
        with patch("ma9_agent.engine.loot_host.run_td_strategy_race") as driver:
            driver.return_value = SimpleNamespace(status="finished_race", stop_reason="screen:result",
                accepted_progress=97, fired_actions=0, touch_counts=dict(nitro_tap=4))
            for joining in (True, False):
                self.assertIs(port.drive(Mock(), joining=joining), Drive.FINISHED)
                self.assertTrue(port.preflight_routes())
                self.assertEqual(port.route_info["kind"], "smart_drive")
                self.assertIsNone(driver.call_args.args[1])
                self.assertTrue(driver.call_args.kwargs["smart_drive_fallback"])
                self.assertTrue(driver.call_args.kwargs["verify_settlement"])
                self.assertEqual(driver.call_args.kwargs["join_in_progress"], joining)
            self.assertEqual(driver.call_count, 2)

    def test_weekday_replay_and_strategy_yield_to_live_hud_after_a_progress_stall(self):
        from engine_kit import VirtualClock
        from ma9_agent.race_controller import TDHudSnapshot
        from ma9_agent.td_hud_reader import HudLivenessReading, NitroBarReading, ProgressReadResult, TDHudFrameReading
        from test_td_robustness import FakeMultiTouchController, FakeStalledHudReader

        for event, kind in ((2, "replay"), (8, "strategy")):
            with self.subTest(event=event):
                port = self.port()
                ctrl, clock = FakeMultiTouchController(), VirtualClock()
                port.host.context = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl, stopping=False))
                port.host.clock = clock
                port._recognizer = Mock()
                port._scheduled_weekday_pair = lambda: next(k for k, d in port._routes.items() if d["event_id"] == event)
                port.host.identify = Mock(return_value=SimpleNamespace(page="receipt"))
                port._overlay.gap.side_effect = lambda frame, capture, probe: probe(frame)
                image = np.zeros((720, 1280, 3), np.uint8)
                def capture(_context):
                    clock.sleep(1.)
                    return image
                port.host.capture = capture
                readings = []
                # 5% is inside event 2's normal 0-12% nitro ban. Once stalled, this
                # stale position must not suppress visual fallback for the entire race.
                for i in range(17):
                    alive, p = i < 15, 5 if i == 0 else None
                    readings.append(TDHudFrameReading(
                        progress_for_controller=p, accepted_progress=5, progress_accepted_now=p is not None,
                        progress_result=ProgressReadResult(p, .95, .95, .95, 0., 48),
                        nitro=NitroBarReading(.8, False, "partial", False), icons=[], selected_icon_idx=-1,
                        hud_snapshot=TDHudSnapshot(nitro_fill=.8, nitro_stage="partial", hud_alive=alive),
                        hud_liveness=HudLivenessReading(alive=alive, pause_hit=alive,
                                                        pink_hits=5 if alive else 0, minimap_rim_hits=0),
                    ))
                with patch("ma9_agent.engine.loot_host.read_loading_track", return_value=None), \
                        patch("ma9_agent.engine.loot_host.TDHudReader", return_value=FakeStalledHudReader(readings)), \
                        patch.object(port, "_record_drive", wraps=port._record_drive) as recorded:
                    self.assertIs(port.drive(Mock(), joining=False), Drive.FINISHED)
                self.assertEqual(port.route_info["decision"], "scheduled_weekday")
                self.assertEqual(port.route_info["kind"], kind)
                self.assertTrue(port.route_info["takeover"])
                self.assertGreater(port.route_info["touch_counts"].get("nitro_tap", 0), 0)
                events = recorded.call_args.args[0].control_events
                takeover = next(i for i, e in enumerate(events) if e[2] == "TK")
                self.assertTrue(any(e[2] == "N1" and e[4] == "F" for e in events[takeover+1:]), events)
                self.assertEqual(port.route_info["input_failures"], 0)
                self.assertEqual(port.host.identify.call_count, 2)
                self.assertTrue(port.preflight_routes())

    def test_standalone_receipt_is_a_settlement_candidate_on_both_paths(self):
        from ma9_agent.engine.host import RaceHost
        host = SimpleNamespace(identify=lambda _: SimpleNamespace(page="receipt"))
        for cls in (RaceHost, LootHost):
            self.assertEqual(cls._gap(SimpleNamespace(host=host), None), "receipt:rewards")


class CounterTests(unittest.TestCase):
    def test_scaled_notched_counter_right_edge_and_digits(self):
        reader = TDProgressReader()
        for w, x, scale in ((1520, 214, 1.075), (1560, 264, 1.15), (1600, 318, 1.15), (1680, 324, 1.225)):
            canvas = np.full((720, w, 3), 30, np.uint8)
            for n in (0, 5, 10, 31, 58, 72, 99, 100):
                with self.subTest(width=w, progress=n):
                    glyphs = _render_progress_frame(n)[54:86, 168:254]
                    scaled = cv2.resize(glyphs, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
                    top = round(54 * scale)
                    canvas[top:top+len(scaled), x:x+scaled.shape[1]] = scaled
                    self.assertEqual(reader.read_raw(canvas).raw_progress, n)
            canvas[:] = 250
            self.assertIsNone(reader.read_raw(canvas).raw_progress)
