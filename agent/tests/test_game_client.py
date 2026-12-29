import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent import game_client as game
from ma9_agent.mp_continuation import daily_binding


class ClientWakeTest(unittest.TestCase):
    def setUp(self):
        self.active = self.home = "app.lawnchair/.LawnchairLauncher"
        self.clients = dict(game.CLIENTS)
        self.sent = []
        self.closed = []
        self.task = SimpleNamespace(stopping=False, controller=self)
        self.ctx = SimpleNamespace(tasker=self.task)

    def post_shell(self, cmd, timeout):
        from ma9_agent.huawei_overlay import TASK_QUERY
        if cmd == TASK_QUERY:
            return SimpleNamespace(done=True, succeeded=True, get=lambda: self.overlay)

        if cmd.startswith("pm list"):
            text = "".join("package:" + p + "\r\n" for p, _ in self.clients.values())
        elif cmd == game.HOME:
            text = self.home
        elif cmd == game.FOCUS:
            text = f"topResumedActivity=ActivityRecord{{abc u0 {self.active} t1}}"
        elif cmd.startswith("cmd package"):
            text = next(f"{p}/{a}" for p, a in self.clients.values() if cmd.endswith(" " + p))
        elif cmd.startswith("am start"):
            self.sent.append(cmd)
            self.active = cmd.split()[-1]
            text = "Starting: Intent"
        else:
            raise AssertionError(cmd)
        return SimpleNamespace(done=True, succeeded=True, get=lambda: text)

    def post_stop_app(self, package):
        self.closed.append(package)
        self.active = self.home
        return SimpleNamespace(done=True, succeeded=True)

    def restart(self, confirm=lambda: True):
        return game.restart_current(self.ctx, confirm=confirm, checkpoint=lambda: None)

    def test_mobile_port_only_inspects_and_cannot_close_or_reopen(self):
        vivo = game.CLIENTS["Vivo"][0]
        deny = Mock(side_effect=AssertionError("unexpected lifecycle action"))
        self.ctx.daily_game_port = SimpleNamespace(inspect=lambda: vivo, close=deny, reopen=deny)
        self.assertEqual(game.wake(self.ctx, inspect_only=True)["foreground"], "Vivo")
        self.assertIsNone(self.restart(deny))
        self.assertFalse(game.wake(self.ctx)["start_requested"])
        deny.assert_not_called()
        self.assertFalse(self.sent or self.closed)

    def test_android_context_without_shizuku_cannot_fall_back_to_shell(self):
        from ma9_agent.device_port import AndroidContextBridge

        ctx = AndroidContextBridge(SimpleNamespace(stopping=lambda: False))
        ctx.tasker = self.task
        with patch.object(self, "post_shell", side_effect=AssertionError("unexpected shell query")):
            self.assertIsNone(game.restart_current(ctx, confirm=lambda: True, checkpoint=lambda: None))
            self.assertEqual(game.wake(ctx, inspect_only=True)["status"], "unverified")
        self.assertFalse(self.sent or self.closed)

    def test_restart_is_bound_to_the_confirmed_foreground_and_launcher(self):
        for name, pair in self.clients.items():
            with self.subTest(name=name):
                self.sent.clear()
                self.closed.clear()
                self.active = game.component(*pair)
                self.assertEqual(self.restart(), name)
                self.assertEqual(self.closed, [pair[0]])
                self.assertEqual(self.sent, [f"am start {game.LAUNCH} -n {game.component(*pair)}"])

    def test_restart_refuses_unbound_apps_overlay_and_changes_during_check(self):
        self.assertIsNone(self.restart())  # desktop, even with installed packages
        self.active = "other.application/.MainActivity"
        self.assertIsNone(self.restart())
        self.active = "com.huawei.hwid/.Login"
        self.overlay = ""
        self.assertIsNone(self.restart())
        self.active = game.component(*self.clients["TapTap"])
        self.ctx.get_node_data = lambda _: {"attach": {"channel": "华为"}}
        self.assertIsNone(self.restart())
        self.ctx.get_node_data = lambda _: {"attach": {"channel": "自动"}}
        self.assertIsNone(self.restart(lambda: False))
        self.assertIsNone(self.restart(lambda: 1))
        def switch():
            self.active = game.component(*self.clients["九游"])
            return True
        self.assertIsNone(self.restart(switch))
        def cancel():
            self.task.stopping = True
            return True
        self.assertIsNone(self.restart(cancel))
        self.assertFalse(self.closed or self.sent)

    def test_restart_never_reopens_on_cancellation_or_another_foreground(self):
        for state in ("stop", "other", "failed"):
            with self.subTest(state=state):
                self.task.stopping = False
                self.active = game.component(*self.clients["小米"])
                def close(package):
                    self.task.stopping = state == "stop"
                    self.active = "elsewhere/.App" if state == "other" else self.home
                    return SimpleNamespace(done=True, succeeded=state != "failed")
                with patch.object(self, "post_stop_app", side_effect=close) as stop:
                    self.assertIsNone(self.restart())
                    stop.assert_called_once_with(self.clients["小米"][0])
                self.assertFalse(self.sent)

    def test_all_launchers_and_no_repeated_start(self):
        for name, pair in self.clients.items():
            self.active = self.home
            self.sent.clear()
            self.assertEqual(game.wake(self.ctx, name)["status"], "launched")
            self.assertEqual(game.wake(self.ctx)["status"], "already_open")
            self.assertEqual(self.sent, [f"am start {game.LAUNCH} -n {game.component(*pair)}"])

    def test_distributed_resources_drive_wake_without_rewriting_legacy_choice(self):
        from tempfile import TemporaryDirectory
        from tools import build_baseline_package as builder

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            builder.write_interface(root, builder.build_options())
            builder.copy_pipelines(root)
            ui = builder.read_json(root / "interface.json")
            channels = ui["option"]["游戏渠道"]
            # Released resources can still carry the original twelve channel IDs.
            names = [case["name"] for case in channels["cases"]]
            legacy = ["华为", "九游", "OPPO", "TapTap", "小米", "Vivo", "九游官包", "应用宝",
                      "4399", "TapTap官包", "B服官包", "B服共存"]
            self.assertIn(names, (["自动", *legacy], ["自动", *game.CLIENTS]))
            self.assertEqual(channels["cases"][0]["label"], "默认")
            self.assertEqual([r.get("label", r["name"]) for r in ui["resource"]], ["默认", *names[1:]])
            self.assertEqual(ui["resource"][0]["name"], "官服")  # historical MFA resource id
            for item in ui["resource"]:
                with self.subTest(resource=item["name"]):
                    paths = item["path"]
                    self.assertEqual(paths[0], "./resource")
                    folder = root / paths[-1] / "pipeline"
                    doc = builder.read_json(folder / ("channel.json" if len(paths) > 1 else "mp_universal.json"))
                    self.ctx.get_node_data = doc.get
                    self.assertEqual(game.selected_channel(self.ctx, "仅检测"), "仅检测")
                    name = "灵犀/九游官服" if item["name"] == "九游官包" else item["name"]
                    self.assertEqual(game.selected_channel(self.ctx, "小米"), name if len(paths) > 1 else "小米")
                    effective = game.selected_channel(self.ctx, "自动")
                    self.active = self.home
                    self.sent.clear()
                    report = game.wake(self.ctx, effective)
                    if len(paths) == 1:
                        self.assertEqual(report["status"], "choose_client")
                        self.assertIn("顶部「资源」", report["message"])
                        self.assertFalse(self.sent)
                    else:
                        self.assertEqual(report["foreground"], name)
                        self.assertEqual(len(self.sent), 1)

    def test_legacy_wake_and_coexist_fallback_target_only_aligames(self):
        del self.clients["九游"]
        for request in ("九游官包", "九游", "灵犀/九游官服"):
            self.active = self.home
            self.assertEqual(game.wake(self.ctx, request)["foreground"], "灵犀/九游官服")
            self.assertEqual(self.active, game.component(*self.clients["灵犀/九游官服"]))
        self.assertEqual(game.wake(self.ctx, "官服")["status"], "invalid")

    def test_default_missing_and_invalid_resource_do_not_guess(self):
        self.assertEqual(game.selected_channel(self.ctx, "九游"), "九游")
        self.ctx.get_node_data = lambda _: {}
        self.assertEqual(game.selected_channel(self.ctx, "OPPO"), "OPPO")
        for bad in (None, [], "官服", "OPPO; echo"):
            self.ctx.get_node_data = lambda _: {"attach": {"channel": bad}}
            with self.assertRaises(ValueError):
                game.selected_channel(self.ctx, "自动")
        self.assertFalse(self.sent)

    def test_wake_entry_uses_resource_and_refuses_to_switch_foreground(self):
        from ma9_agent import startup
        self.ctx.get_node_data = lambda _: {"attach": {"channel": "TapTap"}}
        self.active = "/".join(self.clients["华为"])
        with (patch("ma9_agent.mp_entry.reach_multiplayer", return_value=True) as reach,
              patch("ma9_agent.mp_runtime._emit_mp_gui_log")):
            self.assertFalse(startup.wake_and_prepare(self.ctx, Path("."), "华为"))
            reach.assert_not_called()
            self.assertFalse(self.sent)
            self.active = self.home
            self.assertTrue(startup.wake_and_prepare(self.ctx, Path("."), "华为"))
            self.assertEqual(self.active, game.component(*self.clients["TapTap"]))
            reach.assert_called_once()
            self.assertFalse(reach.call_args.kwargs["huawei"])

    def test_wake_from_verified_huawei_overlay(self):
        from test_huawei_overlay import TASK
        self.active = TASK.split(" u0 ")[1].split(" ")[0]
        self.overlay = TASK
        self.assertEqual(game.wake(self.ctx)["status"], "already_open")
        self.assertEqual(game.wake(self.ctx, "小米")["status"], "different_client")
        self.overlay = TASK.replace("t394}", "t395}")
        self.assertNotEqual(game.wake(self.ctx)["status"], "already_open")
        self.assertFalse(self.sent)

    def test_no_switching_or_guessing(self):
        self.assertEqual(game.wake(self.ctx)["status"], "choose_client")
        self.assertEqual(game.wake(self.ctx, "华为; echo")["status"], "invalid")
        self.active = "/".join(self.clients["华为"])
        self.assertEqual(game.wake(self.ctx, "小米")["status"], "different_client")
        self.assertEqual(game.wake(self.ctx, inspect_only=True)["foreground"], "华为")
        self.active = "com.other/.Login"
        self.assertEqual(game.wake(self.ctx, "华为")["status"], "not_home")
        self.clients["华为"] = (self.clients["华为"][0], ".Changed")
        self.assertEqual(game.wake(self.ctx, "华为")["status"], "launcher_changed")
        self.assertFalse(self.sent)

    def test_continuation_scope_changes_with_channel_controller_or_plan(self):
        params = dict(allow_start_race=True, max_rounds=10, fuel_policy="smart",
                      stop_rule="none", car_selection_mode="smart_priority")
        self.active = "/".join(self.clients["华为"])
        self.uuid = "device-A"
        original = daily_binding(self.ctx, params, {})
        self.assertTrue(original)
        self.assertNotIn(self.uuid, original)
        self.assertNotEqual(original, daily_binding(self.ctx, params, {"leagues": {"钻石": ["A"]}}))
        self.uuid = "device-B"
        self.assertNotEqual(original, daily_binding(self.ctx, params, {}))
        self.uuid = "device-A"
        self.active = "/".join(self.clients["小米"])
        self.assertNotEqual(original, daily_binding(self.ctx, params, {}))
        self.active = self.home
        self.assertIsNone(daily_binding(self.ctx, params, {}))
        self.assertFalse(self.sent)

    def test_single_install_and_stop_before_launch(self):
        self.clients = {"华为": self.clients["华为"]}
        post = self.post_shell
        def cancel(cmd, timeout):
            if cmd == game.HOME:
                self.task.stopping = True
            return post(cmd, timeout)
        with patch.object(self, "post_shell", side_effect=cancel):
            self.assertEqual(game.wake(self.ctx)["status"], "stopped")
        self.assertFalse(self.sent)
        self.task.stopping = False
        self.assertEqual(game.wake(self.ctx)["status"], "launched")
