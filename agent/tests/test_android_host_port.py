"""Offline simulation tests for Android local host port (zero-``maa`` runtime, sandbox & ultrawide TD)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "agent", ROOT, ROOT / "agent/tests", ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort, StoragePaths
from ma9_agent.mp_observation import FULL, FrameReader
from ma9_agent.mp_runtime import _emit_mp_gui_log
from ma9_agent.race_controller import TDControlCommand
from ma9_agent.selection_runtime import frame_of, ocr_roi
from ma9_agent.td_race_adapter import CONTACT_BRAKE, CONTACT_NITRO, CONTACT_ROUTE, MaaTDTouchActuator, project_td_coords
from ma9_agent.viewport import ViewportLayout


class AndroidHostPortTests(unittest.TestCase):
    def test_core_workflows_import_cleanly_when_maa_package_is_absent(self) -> None:
        """Simulate an Android embedded Python runtime (e.g. Chaquopy) without ``maa`` installed."""
        code = """
import importlib.abc
import sys

class BlockMaaFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "maa" or fullname.startswith("maa."):
            raise ModuleNotFoundError(f"Simulated Android environment: {fullname} is not installed")
        return None

sys.meta_path.insert(0, BlockMaaFinder())

modules = [
    "ma9_agent.viewport",
    "ma9_agent.device_port",
    "ma9_agent.android_host",
    "ma9_agent.screen_evidence",
    "ma9_agent.currency_guard",
    "ma9_agent.mp_stats",
    "ma9_agent.screen_risk",
    "ma9_agent.popup_vision",
    "ma9_agent.popup_recognition",
    "ma9_agent.common_popups",
    "ma9_agent.navigation",
    "ma9_agent.selection_runtime",
    "ma9_agent.mp_control",
    "ma9_agent.mp_observation",
    "ma9_agent.mp_classic_screen",
    "ma9_agent.mp_card_screen",
    "ma9_agent.mp_detail_match",
    "ma9_agent.mp_runtime",
    "ma9_agent.mp_event_runtime",
    "ma9_agent.vehicle_screen",
    "ma9_agent.vehicle_detail_stars",
    "ma9_agent.duel_home_zone",
    "ma9_agent.duel_map_screen",
    "ma9_agent.duel_vehicle_screen",
    "ma9_agent.duel_vehicle_runtime",
    "ma9_agent.duel_garage_survey",
    "ma9_agent.gauntlet_progress",
    "ma9_agent.gauntlet_guard",
    "ma9_agent.gauntlet_controls",
    "ma9_agent.gauntlet_daily_fsm",
    "ma9_agent.daily_loot",
    "ma9_agent.daily_event_screen",
    "ma9_agent.daily_events",
    "ma9_agent.n74_cards",
    "ma9_agent.n74",
    "ma9_agent.season_special",
    "ma9_agent.daily_condition_event",
    "ma9_agent.nav_index",
    "ma9_agent.free_rewards",
    "ma9_agent.treasure_hunt",
    "ma9_agent.webhook_notifier",
    "ma9_agent.daily_routine",
    "ma9_agent.td_hud_reader",
    "ma9_agent.td_race_adapter",
    "ma9_agent.basic_cycle",
    "ma9_agent.cycle_policy",
    "ma9_agent.pack_recovery",
]
for mod in modules:
    importlib.import_module(mod)
print("ANDROID_ZERO_MAA_OK", len(modules))
"""
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", "-c", code],
            cwd=str(ROOT),
            env={**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT / "agent"), str(Path(np.__file__).resolve().parents[1])))},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertIn("ANDROID_ZERO_MAA_OK 47", proc.stdout)

    def test_storage_paths_isolate_apk_bundle_from_android_writable_sandbox(self) -> None:
        with TemporaryDirectory() as temp_dir:
            sandbox = Path(temp_dir) / "android_files_dir"
            storage = StoragePaths.android(bundle_root=ROOT, data_root=sandbox)
            storage.ensure_writable_dirs()

            self.assertTrue((storage.static_data_dir / "generated/vehicle_catalog.json").is_file())
            self.assertTrue(storage.config_dir.is_dir())
            self.assertTrue(storage.debug_dir.is_dir())
            self.assertTrue(storage.output_dir.is_dir())

            # Writes stay strictly inside sandbox, while reads fall back to bundle_root unless overridden
            self.assertEqual(
                storage.resolve_read("data/generated/vehicle_catalog.json"),
                ROOT / "data/generated/vehicle_catalog.json",
            )
            custom_cfg = storage.resolve_write("config/mobile_prefs.json")
            custom_cfg.write_text('{"backend":"shizuku"}', encoding="utf-8")
            self.assertEqual(storage.resolve_read("config/mobile_prefs.json"), custom_cfg)

            # Pure-OpenCV template matching via AndroidContextBridge works without maa
            port = CallableDevicePort(
                capture_fn=lambda: np.zeros((720, 1280, 3), dtype=np.uint8),
                ocr_fn=lambda _img, _roi: [],
            )
            bridge = AndroidContextBridge(port, storage=storage)
            tpl_rel = "navigation/duel/detail_select_text.png"
            tpl = cv2.imread(str(storage.image_root / tpl_rel), cv2.IMREAD_COLOR)
            self.assertIsNotNone(tpl)
            canvas = np.zeros((720, 1280, 3), dtype=np.uint8)
            th, tw = tpl.shape[:2]
            canvas[640 : 640 + th, 1080 : 1080 + tw] = tpl
            hit, score, box = bridge.match_template(canvas, tpl_rel, roi=(1020, 610, 240, 100), threshold=0.9)
            self.assertTrue(hit)
            self.assertGreaterEqual(score, 0.99)
            self.assertEqual(box, (1080, 640, tw, th))
            for sc in (1., (802/720)**.5, 802/720):
                sample = cv2.resize(tpl, None, fx=sc, fy=sc, interpolation=cv2.INTER_LINEAR)
                sh, sw = sample.shape[:2]
                tall = np.zeros((802, 1280, 3), dtype=np.uint8)
                tall[722:722+sh, 1080:1080+sw] = sample
                result = bridge.match_template(tall, tpl_rel, (1020, 692, 240, 110), .98)
                self.assertTrue(result[0])
                self.assertEqual(result[2], (1080, 722, sw, sh))
                self.assertFalse(bridge.match_template(tall, tpl_rel, (140, 70, 30, 12), .98)[0])

    def test_android_20_9_ultrawide_td_projection_and_raw_pixel_dispatch(self) -> None:
        """Verify 2400x1080 (20:9 + 60px punch-hole inset) TD coords map accurately to native pixels."""
        events: list[tuple] = []
        raw_20_9 = np.full((1080, 2400, 3), 40, dtype=np.uint8)

        port = CallableDevicePort(
            capture_fn=lambda: raw_20_9,
            ocr_fn=lambda _img, roi: [{"text": "100%", "confidence": 0.99, "box": [roi[0], roi[1], 40, 20]}],
            tap_fn=lambda x, y, c=0: (events.append(("tap", x, y, c)) or True),
            swipe_fn=lambda x1, y1, x2, y2, ms, c=0: (events.append(("swipe", x1, y1, x2, y2, ms, c)) or True),
            touch_down_fn=lambda x, y, c: (events.append(("down", x, y, c)) or True),
            touch_move_fn=lambda x, y, c: (events.append(("move", x, y, c)) or True),
            touch_up_fn=lambda c: (events.append(("up", c)) or True),
            map_inputs_to_raw=True,
            supports_multitouch=True,
            safe_inset_left=60,
            sleep_fn=lambda _s: None,
        )
        gui_logs: list[str] = []
        bridge = AndroidContextBridge(port, gui_log_fn=gui_logs.append)

        # FrameReader & GUI logging work seamlessly over AndroidContextBridge
        reader = FrameReader(frame_of, ocr_roi, lambda: None)
        canvas = reader.capture(bridge)
        self.assertEqual(canvas.shape, (720, 1600, 3))
        rows = reader.read(bridge, canvas, FULL)
        self.assertEqual(rows[0]["text"], "100%")
        _emit_mp_gui_log(bridge, "[条件赛事] 安卓桥接就绪")
        self.assertEqual(gui_logs, ["[条件赛事] 安卓桥接就绪"])

        # Verify 1600x720 canvas TD projection + 1.5x raw 2400x1080 pixel dispatch
        layout = port.layout_of()
        projected = project_td_coords(layout)
        self.assertEqual(projected["brake_drift"], (258, 545))   # 198 + 60 left inset
        self.assertEqual(projected["nitro"], (1402, 545))        # 1600 - (1280 - 1082) right anchor
        self.assertEqual(projected["swipe_left_from"], (920, 360))   # 760 + 160 center shift
        self.assertEqual(projected["swipe_left_to"], (620, 360))     # 460 + 160 center shift

        actuator = MaaTDTouchActuator(bridge.tasker.controller, context=bridge, sleep=lambda _s: None)
        # Keep non-movable atomic swipe path so swipe_fn receives exact start/end coordinates
        actuator._movable = False
        actuator.sync_viewport(canvas)
        actuator.apply(TDControlCommand(drift_cmd="hold", nitro_cmd="tap_1", route_cmd="swipe_left"))

        # Shizuku/MaaTouch multitouch mode keeps brake down while firing nitro & route swipe concurrently
        self.assertTrue(actuator.drift_held)
        self.assertIn(("down", 387, 818, CONTACT_BRAKE), events)      # (258*1.5, 545*1.5)
        self.assertIn(("tap", 2103, 818, CONTACT_NITRO), events)      # (1402*1.5, 545*1.5)
        self.assertIn(("swipe", 1380, 540, 930, 540, 140, CONTACT_ROUTE), events)
        self.assertNotIn(("up", CONTACT_BRAKE), events)

    def test_accessibility_single_gesture_fallback_coordinates_drift_and_swipe(self) -> None:
        """Verify supports_multitouch=False releases & re-holds drift around concurrent route swipes."""
        events: list[tuple] = []
        port = CallableDevicePort(
            capture_fn=lambda: np.zeros((720, 1280, 3), dtype=np.uint8),
            ocr_fn=lambda _img, _roi: [],
            tap_fn=lambda x, y, c=0: (events.append(("tap", c)) or True),
            swipe_fn=lambda x1, y1, x2, y2, ms, c=0: (events.append(("swipe", c)) or True),
            touch_down_fn=lambda x, y, c: (events.append(("down", c)) or True),
            touch_up_fn=lambda c: (events.append(("up", c)) or True),
            supports_multitouch=False,
            sleep_fn=lambda _s: None,
        )
        bridge = AndroidContextBridge(port)
        actuator = MaaTDTouchActuator(bridge.tasker.controller, context=bridge, sleep=lambda _s: None)
        actuator._movable = False

        # Tick 1: start holding drift
        actuator.apply(TDControlCommand(drift_cmd="hold"))
        self.assertTrue(actuator.drift_held)
        self.assertEqual(events, [("down", CONTACT_BRAKE)])

        # Tick 2: route swipe arrives while drift remains held -> auto release, swipe, re-hold!
        events.clear()
        actuator.apply(TDControlCommand(drift_cmd="hold", route_cmd="swipe_right"))
        self.assertTrue(actuator.drift_held)
        self.assertEqual(
            events,
            [("up", CONTACT_BRAKE), ("swipe", CONTACT_ROUTE), ("down", CONTACT_BRAKE)],
        )

        # Tick 3: normal drift release
        events.clear()
        actuator.apply(TDControlCommand(drift_cmd="release", nitro_cmd="double_tap"))
        self.assertFalse(actuator.drift_held)
        self.assertEqual(
            events,
            [("up", CONTACT_BRAKE), ("tap", CONTACT_NITRO), ("tap", CONTACT_NITRO)],
        )

        # Starting several gestures on one tick must not generate a spurious brake pulse.
        events.clear()
        actuator.apply(TDControlCommand(drift_cmd="hold", nitro_cmd="tap_1", route_cmd="swipe_left"))
        self.assertEqual(events, [("tap", CONTACT_NITRO), ("swipe", CONTACT_ROUTE), ("down", CONTACT_BRAKE)])
        self.assertTrue(actuator.drift_held)
        actuator.release_all()
        self.assertEqual(events[-1], ("up", CONTACT_BRAKE))


if __name__ == "__main__":
    unittest.main()
