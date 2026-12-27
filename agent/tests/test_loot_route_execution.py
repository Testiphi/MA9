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

    def test_all_seven_real_documents_reach_controller_without_generic_driver(self):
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
                    self.assertFalse(driver.call_args.kwargs["smart_drive_fallback"])
                    self.assertEqual(port.route_info["event_id"], event_id)
                    self.assertGreater(port.route_info["actions"], 0)
                    self.assertEqual(port.route_info["kind"], "replay" if event_id in {2, 45, 50} else "strategy")
                    if track == "铁道迷":
                        self.assertEqual(port.route_info["actions"], 10)
            driver.return_value.accepted_progress = 0
            driver.return_value.fired_actions = 0
            self.assertIs(port.drive(Mock(), joining=False), Drive.FINISHED)
            self.assertEqual(port.route_info["error"], "no_progress")
            self.assertFalse(port.preflight_routes())

    def test_missing_duplicate_wrong_event_and_empty_route_block_starts(self):
        week = self.rules["week"]
        for bad in (week[:6], week[:6] + week[:1], week[:6] + [[*week[6][:2], 1999]]):
            self.assertFalse(weekly_routes(self.catalog, {"week": bad}))
        cat = Mock()
        cat.get.return_value = dict(city=week[0][0], track=week[0][1], status="verified_live",
                                    event_id=week[0][2], actions=[])
        self.assertFalse(weekly_routes(cat, self.rules))
        self.assertFalse(cat.get.call_args.kwargs["allow_leaf_fallback"])

    def test_lost_identity_observes_receipt_without_any_driving(self):
        port = self.port()
        port._bind_loading_strategy = Mock(return_value=(None, "unreadable"))
        port._observe_until_result = Mock(return_value=Drive.FINISHED)
        with patch("ma9_agent.engine.loot_host.run_td_strategy_race") as driver:
            for joining in (True, False):
                self.assertIs(port.drive(Mock(), joining=joining), Drive.FINISHED)
                self.assertFalse(port.preflight_routes())
            driver.assert_not_called()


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
