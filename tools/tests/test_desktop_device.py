"""No ADB or game. Misdirected screenshots would invalidate every input check."""
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import desktop_device as source


def instance(index, port, **fields):
    return dict(dict(index=str(index), adb_port=port, adb_host_ip="local.test", error_code=0,
                     is_process_started=True, is_android_started=True), **fields)


class DesktopDeviceTests(unittest.TestCase):
    def setUp(self):
        config = patch.dict(os.environ, {"MA9_MUMU_ROOT": ""})
        config.start()
        self.addCleanup(config.stop)
        self.ctrl = self.enter_mock("maa.controller.AdbController")
        self.find = self.enter_mock("maa.toolkit.Toolkit.find_adb_devices")
        self.run = self.enter_mock("tools.desktop_device.subprocess.run")
        self.table = {"0": instance(0, 42), "2": instance(2, 421)}
        self.run.return_value.stdout = json.dumps(self.table).encode()
        self.target = SimpleNamespace(address="pad", adb_path=Path("sdk/adb"))

    def enter_mock(self, name):
        ctx = patch(name)
        self.addCleanup(ctx.stop)
        return ctx.start()

    def test_no_partial_address_or_implicit_first_device(self):
        for devices, address in [([self.target], "pa"), ([self.target], "pc"),
                                 ([self.target] * 2, "pad"), ([], "pad"), ([self.target], " ")]:
            self.find.return_value = devices
            with self.subTest(target=address), self.assertRaises(ValueError):
                source.desktop_controller(None, address)
        self.ctrl.assert_not_called()
        self.run.assert_not_called()

    def test_only_matching_adb_no_other_capture_config(self):
        self.find.return_value = [SimpleNamespace(address="pad2", adb_path="other"), self.target]
        source.desktop_controller(None, "pad")
        self.ctrl.assert_called_once_with(adb_path=self.target.adb_path, address="pad")
        self.run.assert_not_called()

    def test_explicit_adb_does_not_discover_any_devices(self):
        source.desktop_controller("adb", "pad")
        self.ctrl.assert_called_once_with(adb_path="adb", address="pad")
        self.find.assert_not_called()
        self.run.assert_not_called()

    def test_select_exact_native_endpoint_not_default_instance(self):
        from maa.define import MaaAdbScreencapMethodEnum as Methods
        adb = Path("emulator/nx_main/adb.exe")
        source.desktop_controller(adb, "local.test:421")
        self.find.assert_not_called()
        run_args = self.run.call_args.args[0]
        self.assertEqual(run_args[1:], ["info", "-v", "all"])
        self.assertEqual(Path(run_args[0]), adb.resolve().with_name("MuMuManager.exe"))
        self.ctrl.assert_called_once_with(
            adb_path=adb, address="local.test:421",
            screencap_methods=int(Methods.EmulatorExtras),
            config={"extras": {"mumu": {"enable": True, "path": adb.resolve().parents[1].as_posix(),
                                         "index": 2}}})

    def test_sdk_adb_can_select_configured_native_instance(self):
        os.environ["MA9_MUMU_ROOT"] = "other-root"
        source.desktop_controller("sdk/adb", "local.test:42")
        self.assertEqual(self.ctrl.call_args.kwargs["config"]["extras"]["mumu"]["index"], 0)
        self.assertEqual(self.ctrl.call_args.kwargs["adb_path"], "sdk/adb")

    def test_native_config_requires_unambiguous_live_address(self):
        adb = Path("emulator/nx_main/adb.exe")
        for bad in [None, [], {}, {"0": instance(0, 42)}, {"0": instance(2, 421)},
                    {"2": instance(2, 421, error_code=1)}, {"2": instance(2, 421, is_android_started=False)},
                    {"2": instance(2, 421, is_process_started=False)},
                    {"2": instance(2, 421), "1": instance(1, 421)}]:
            self.run.return_value.stdout = json.dumps(bad).encode()
            with self.subTest(table=bad), self.assertRaises(ValueError):
                source.desktop_controller(adb, "local.test:421")
        self.ctrl.assert_not_called()

    def test_manager_error_cannot_fall_back_to_another_capture(self):
        os.environ["MA9_MUMU_ROOT"] = "emulator"
        for failure in (OSError(), subprocess.TimeoutExpired("info", 1), ValueError()):
            self.run.side_effect = failure
            with self.assertRaises(RuntimeError):
                source.desktop_controller("sdk/adb", "local.test:421")
        self.ctrl.assert_not_called()

    def test_model_overlay_keeps_primary_ocr_and_external_packages_isolated(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            bundle = root / "assets/resource"
            packaged = root / "deps/runtime-bundle/mfa-skeleton"
            models = packaged / "resource/model/ocr"
            (models/"english_v4").mkdir(parents=True)
            (bundle/"model/ocr").mkdir(parents=True)
            for name in ("det.onnx", "keys.txt", "rec.onnx"):
                for directory in (models, bundle/"model/ocr"):
                    (directory/name).write_text(name, "utf8")
            verify = Mock(return_value={"english_v4": {}})
            resource = Mock()
            with patch.object(source, "__file__", str(root/"tools/desktop_device.py")), patch(
                    "runpy.run_path", return_value={"verified_ocr_models": verify}):
                source.load_desktop_resource(resource, bundle)
                verify.assert_called_once_with(packaged)
                resource.post_ocr_model.assert_called_once_with(models)
                resource.reset_mock()
                (models/"keys.txt").write_text("changed", "utf8")
                with self.assertRaises(ValueError):
                    source.load_desktop_resource(resource, bundle)
                resource.post_bundle.assert_not_called()
                source.load_desktop_resource(resource, root/"external/resource")
                resource.post_ocr_model.assert_not_called()
                verify.side_effect = ValueError("changed")
                with self.assertRaises(ValueError):
                    source.load_desktop_resource(resource, bundle)

    def test_source_runners_share_one_binding(self):
        tools = Path(__file__).resolve().parents[1]
        for name in ("daily_events", "daily_loot", "free_rewards", "daily_condition_event",
                     "nav_walk", "treasure_hunt", "live_task"):
            code = (tools / f"run_{name}.py").read_text("utf-8")
            self.assertIn("load_desktop_resource(", code)
            self.assertIn("desktop_controller(args.adb, args.address)", code, name)
            self.assertNotIn("devs[0]", code)
            self.assertNotIn("AdbController(", code)
        for name in ("season_event", "n74"):
            self.assertIn("run_device(args,", (tools / f"run_{name}.py").read_text("utf-8"))
