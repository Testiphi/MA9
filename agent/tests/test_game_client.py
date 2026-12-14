import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent import game_client as game
from ma9_agent.mp_continuation import daily_binding


class ClientWakeTest(unittest.TestCase):
    def setUp(self):
        self.active = self.home = "app.lawnchair/.LawnchairLauncher"
        self.clients = dict(game.CLIENTS)
        self.sent = []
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

    def test_five_launchers_and_no_repeated_start(self):
        for name, pair in self.clients.items():
            self.active = self.home
            self.sent.clear()
            self.assertEqual(game.wake(self.ctx, name)["status"], "launched")
            self.assertEqual(game.wake(self.ctx)["status"], "already_open")
            self.assertEqual(self.sent, [f"am start {game.LAUNCH} -n {game.component(*pair)}"])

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
