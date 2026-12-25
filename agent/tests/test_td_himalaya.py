"""Exercise the ordinary MA9 controller, strategy bundles and actuator without a device."""
import copy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_td_race_adapter import FakeController
from ma9_agent.race_controller import ScreenState, StrategyV2Controller, TDHudSnapshot
from ma9_agent.td_race_adapter import MaaTDTouchActuator
from ma9_agent.training_tape import TrainingTape

DATA = Path(__file__).resolve().parents[2] / "data/generated"
THREE = ("left_arrow", "barrel_roll", "right_arrow")
TWO = ("left_arrow", "right_arrow")
TARGET = "target_left_fork"


def hud(selected, kinds=THREE, **kwargs):
    return TDHudSnapshot(icon_count=len(kinds), icon_kinds=kinds, selected_icon_idx=selected, **kwargs)


def read(group):
    path = DATA / (group + "_strategies_v2.json")
    return json.loads(path.read_bytes())["tracks"]["神山垭口"]


class HimalayaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.maps = read("all_261")

    def controller(self, name="山崩", wait=False, **changes):
        doc = copy.deepcopy(self.maps[name])
        doc.update(changes)
        return StrategyV2Controller(doc, wait_for_icons=wait, max_progress_jump=100)

    def test_bindings_and_closed_intervals(self):
        variants = {**read("multiplayer"), **read("gauntlet")}
        for name, start, end, icons in (
            ("山崩", 57, 62, THREE), ("悬崖峭壁", 58, 62, THREE),
            ("冰雪大地", 91, 95, THREE), ("洞穴热浪", 39, 43, TWO),
        ):
            doc = self.maps[name]
            self.assertEqual(doc["status"], "verified_live" if name == "山崩" else "scouted")
            self.assertEqual(doc["actions"], variants[name]["actions"])
            for wait in (True, False):
                for p in (start, end):
                    with self.subTest(name=name, wait=wait, progress=p):
                        c = self.controller(name, wait)
                        self.assertTrue(c.has_target_fork)
                        self.assertEqual(c.step(1, p, hud(1, icons)).route_cmd, "swipe_left")
                        self.assertEqual(c.step(1.4, p, hud(1, icons)).route_cmd, "none")
                c = self.controller(name, wait)
                self.assertEqual(c.step(1, end, hud(-1, ())).route_cmd, "none")
                c.step(1.1, end+1, hud(1, icons))
                self.assertIn(c._left_fork.index, c._missed_idx)

    def test_highlight_and_actual_mock_inputs(self):
        for wait in (False, True):
            c = self.controller(wait=wait)
            device = FakeController()
            driver = MaaTDTouchActuator(device, sleep=lambda _: None)
            tape = TrainingTape(c.doc)
            driver.trace_inputs(tape)
            c._verify_route = ("swipe_right", 0, 62, 2, "previous")
            for t, p, snapshot, reason in (
                (0., 57, hud(-1, ()), None),
                (.1, 57, hud(2), "first"),
                (.2, 58, hud(1), None),
                (.387, 58, hud(-1, ()), None),
                (.41, 58, hud(-1), None),
                (.45, 59, hud(1, ("other", "barrel_roll", "other")), "confirmed_middle"),
                (.8, 60, hud(0), None),
                (.9, 61, hud(2), None),
            ):
                cmd = c.step(t, p, snapshot)
                self.assertIsNone(c._verify_route)
                self.assertEqual(cmd.route_cmd, "swipe_left" if reason else "none")
                if reason:
                    self.assertIn(TARGET + ":" + reason, cmd.reasons)
                tape.tick = c.trace.tick
                driver.apply(cmd)
            self.assertEqual([tick for tick, op, contact, _ in tape.events
                              if op == "swipe" and contact == 3], [2, 6])
            self.assertEqual(len([e for e in device.events if e[0] == "swipe" and e[6] == 3]), 2)
            self.assertEqual(driver.touch_counts["route_swipe_left"], 2)
            c.reset()
            cmd = c.step(1, 57, hud(0))
            self.assertEqual(cmd.route_cmd, "none")
            self.assertIn(TARGET + ":already_left", cmd.reasons)
            before = len(tape.events)
            driver.apply(cmd)
            self.assertFalse(any(e[2] == 3 for e in tape.events[before:]))
            self.assertEqual(c.summary_stats()["already_left"], 1)
            self.assertEqual(c.summary_stats()["fired_actions"], sum(e["status"] == "fired" for e in c.events_log))
            self.assertEqual(c.trace.exceptions[-1][-1], TARGET + ":already_left")
            c.reset()
            self.assertEqual(c.step(1, 57, hud(1)).route_cmd, "swipe_left")

    def test_timeout_change_and_no_blind_retry(self):
        for seq in (
            [(.751, hud(1))],
            [(.74, hud(2)), (1.451, hud(1))],
            [(.4, hud(1, TWO)), (.5, hud(1))],
            [(.4, hud(-1)), (.8, hud(1))],
            [(.3, hud(2)), (.6, hud(2)), (.9, hud(2))],
            [(.3, hud(0)), (.6, hud(1))],
        ):
            c = self.controller()
            c.step(0, 57, hud(2))
            for t, snapshot in seq:
                self.assertEqual(c.step(t, 59, snapshot).route_cmd, "none")
        for t in (.28, .75, 1.45):
            c = self.controller()
            c.step(0, 57, hud(2))
            if t > .75:
                c.step(.75, 58, hud(2))
            self.assertEqual(c.step(t, 59, hud(1)).route_cmd, "swipe_left")

    def test_rejected_missing_interrupt_and_takeover(self):
        c = self.controller()
        c.step(0, 57, hud(-1))
        self.assertEqual(c.step(.1, 57, hud(2), progress_accepted_now=False).route_cmd, "none")
        self.assertEqual(c.step(.2, 56, hud(2)).route_cmd, "none")
        self.assertEqual(c.step(.3, 57, hud(2), screen=ScreenState.UNKNOWN).route_cmd, "none")
        self.assertEqual(c.step(.4, None, hud(2)).route_cmd, "none")
        self.assertEqual(c.step(.5, 58, TDHudSnapshot(icon_count=2, icon_kinds=THREE, selected_icon_idx=1)).route_cmd, "none")
        self.assertEqual(c.step(.6, 58, hud(2, ("left_arrow", "straight_arrow", "right_arrow"))).route_cmd, "none")
        self.assertNotIn(c._left_fork.index, c._done_idx)
        c.activate_smart_drive_takeover()
        self.assertFalse(any(TARGET in r for r in c.step(.7, 59, hud(2)).reasons))
        self.assertNotIn(c._left_fork.index, c._done_idx)

    def test_exclusive_group_and_parallel_channels(self):
        c = self.controller("洞穴热浪")
        for i, kinds in enumerate((THREE, TWO[::-1], ("left_arrow", "straight_arrow"))):
            self.assertEqual(c.step(i*.1, 39, hud(1, kinds)).route_cmd, "none")
        self.assertEqual(c.step(.4, 39, hud(1, TWO)).route_cmd, "swipe_left")
        for name, p, icons in (("洞穴热浪", 42, TWO), ("悬崖峭壁", 60, THREE), ("冰雪大地", 94, THREE)):
            c = self.controller(name)
            cmd = c.step(1, p, hud(1, icons))
            self.assertEqual((cmd.route_cmd, cmd.drift_cmd), ("swipe_left", "hold"))
        target = next(a for a in self.maps["山崩"]["actions"] if a["id"] == TARGET)
        for action in ("swipe_right", "nitro_yellow"):
            other = dict(id="other", progress_gte=57, action=action, not_after=60)
            c = self.controller(actions=[target, other])
            cmd = c.step(0, 57, hud(2))
            if action == "swipe_right":
                self.assertEqual(cmd.route_cmd, "swipe_right")
                self.assertNotIn(0, c._done_idx)
            else:
                self.assertEqual((cmd.route_cmd, cmd.nitro_cmd), ("swipe_left", "tap_1"))
                self.assertTrue(any(s.startswith("other:") for s in cmd.reasons))

    def test_wrong_identity_and_legacy_actions(self):
        for name in ("坠落", "山地速降", "狂飙洞穴", "信仰之跃"):
            self.assertFalse(self.controller(name).has_target_fork)
        target = next(a for a in self.maps["山崩"]["actions"] if a["id"] == TARGET)
        for changes in (dict(event_id=372), dict(city_asset="OTHER"), dict(en_route_name="CLIFFHANGER"),
                        dict(actions=[dict(target, not_after=61)])):
            c = self.controller(**changes)
            self.assertFalse(c.has_target_fork)
            self.assertEqual(c.step(1, 57, hud(2)).route_cmd, "none")
        c = self.controller(actions=[dict(target, id="old", progress_gte=58)])
        self.assertFalse(c.has_target_fork)
        self.assertEqual(c.step(1, 57, hud(2)).route_cmd, "none")
        self.assertEqual(c.step(2, 58, hud(-1, ())).route_cmd, "swipe_left")

    def test_packaged_driver_matches_source(self):
        from ma9_agent.training_tape import _program
        with TemporaryDirectory() as tmp, patch.object(sys, "path", [str(DATA.parents[1] / "tools"), *sys.path]):
            from build_baseline_package import write_coverage_manifest
            root = Path(tmp)
            write_coverage_manifest(root)
            source = _program()["driver_sha256_16"]
            self.assertTrue(source)
            with patch.object(sys, "frozen", True, create=True), patch.object(
                sys, "executable", str(root / "agent/ma9-agent/ma9-agent.exe")
            ):
                self.assertEqual(_program()["driver_sha256_16"], source)
