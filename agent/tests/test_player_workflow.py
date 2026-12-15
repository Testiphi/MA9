import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent"))
from tools import build_baseline_package as builder
from ma9_agent.player_workflow import DailyArena, failure


class ScheduledArenaTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        builder.write_interface(self.root, builder.build_options())
        builder.copy_pipelines(self.root)
        self.ui = builder.read_json(self.root / "interface.json")
        self.nodes = {}
        for path in (self.root / "resource/pipeline").glob("*.json"):
            self.nodes.update(builder.read_json(path))
        self.ctx = SimpleNamespace(get_node_data=self.nodes.get, tasker=SimpleNamespace(stopping=False))
        self.run_arena = Mock(return_value=SimpleNamespace(status="stop_daily_done", stop_reason="ranked_lobby_observed"))
        self.now = datetime.now().replace(hour=20, minute=0)
        self.nav = self.enterContext(patch("ma9_agent.navigation.recover_navigation", return_value=True))
        self.enterContext(patch("ma9_agent.mp_runtime._emit_mp_gui_log"))

    def enable(self, *keys):
        for key in keys:
            suffix = {"定时下防": "定时", "定时进攻": "进攻", "定时提交资格赛": "提交"}[key]
            self.nodes["持续_" + suffix] = {"attach": {"enabled": True}}

    def new(self):
        return DailyArena(self.ctx, self.root, self.run_arena, self.now.date())

    def test_defaults_and_independent_parameters(self):
        self.assertFalse(self.new().check("daily", self.now))
        self.assertEqual(self.ui["option"]["定时下防"]["default_case"], "关闭")
        for key in ("定时进攻", "定时提交资格赛"):
            self.assertNotIn(key, self.ui["option"])
        self.assertEqual(self.ui["option"]["本轮购票"]["default_case"], "关闭")
        self.assertEqual(self.ui["option"]["提交资格赛"]["default_case"], "不提交")
        self.assertNotIn("持续运行入口", [t["entry"] for t in self.ui["task"]])
        self.assertEqual(self.nodes["多人_全部刷满入口"]["custom_action_param"]["mode"], "all_milestones")
        continuous, custom = self.ui["preset"][:2]
        arena = next(t["name"] for t in self.ui["task"] if t["label"] == "擂台")
        self.assertEqual(continuous["task"], [t for t in custom["task"] if t["name"] != arena])
        for profile in self.ui["preset"]:
            for t in profile["task"]:
                self.assertIn(t["name"], [task["name"] for task in self.ui["task"]])
                for key, choice in t.get("option", {}).items():
                    self.assertIn(choice, [c["name"] for c in self.ui["option"][key]["cases"]])

    def test_paid_refresh_option_reaches_live_policy(self):
        from runtime_action import GauntletDailyRunAction
        options = self.ui["option"]["金币换对手"]
        choice = options["cases"][1]["pipeline_override"]["对决_配置_金币换对手"]["attach"]
        directory = self.root / "data/generated"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "duel_mea_strategy.json").write_text("{}", encoding="utf8")
        with patch("runtime_action.RuntimeConfig.load"), patch("builtins.print"), patch(
                "ma9_agent.gauntlet_daily_fsm.run_gauntlet_daily_loop") as run:
            run.return_value.to_dict.return_value = {}
            GauntletDailyRunAction.execute(self.ctx, self.root, dict(
                mode="sandbag_daily", allow_start_race=True, bind_runtime_hooks=False, **choice))
            policy = run.call_args.args[1]
            self.assertTrue(policy.refresh_per_attack)
            self.assertTrue(policy.allow_coin_refresh)
            self.assertFalse(policy.daily_blue_tickets)
            self.assertEqual(policy.daily_coin_refresh_limit, 5)
            self.assertEqual(policy.allow_strategy_statuses, ("verified_live", "scouted"))
            GauntletDailyRunAction.execute(self.ctx, self.root, dict(
                mode="sandbag_daily", allow_start_race=True, bind_runtime_hooks=False,
                allowed_strategy_statuses=["verified_live"]))
            self.assertEqual(run.call_args.args[1].allow_strategy_statuses, ("verified_live",))

    def test_duel_queue_wait_and_stop(self):
        from ma9_agent.player_workflow import scheduled_duel
        self.nodes["对决_配置_定时下防"]["attach"]["scheduled"] = True
        called = Mock(return_value=True)
        def cancel(ctx, seconds):
            ctx.tasker.stopping = True
        at = self.now.replace(hour=19)
        self.assertFalse(scheduled_duel(self.ctx, self.root, called, clock=lambda: at, waiter=cancel))
        called.assert_not_called()
        self.ctx.tasker.stopping = False
        for hour in (20, 21):
            self.assertTrue(scheduled_duel(self.ctx, self.root, called, clock=lambda: at.replace(hour=hour)))
        called.assert_called_once()

    def test_once_across_restart_and_no_spending(self):
        self.enable("定时下防")
        arena = self.new()
        self.assertFalse(arena.check("daily", self.now - timedelta(minutes=1)))
        self.assertTrue(arena.check("daily", self.now))
        self.assertFalse(self.new().check("all", self.now))
        self.assertEqual([c.args[-1] for c in self.nav.call_args_list], ["gauntlet", "daily"])
        params = self.run_arena.call_args.args[-1]
        self.assertTrue(params["defense_only"])
        for key in ("allow_submit_qualification", "allow_coin_refresh", "daily_blue_tickets"):
            self.assertFalse(params[key])

    def test_independent_opt_in(self):
        self.enable("定时下防", "定时进攻", "定时提交资格赛")
        self.nodes["持续_时间"]["attach"]["clock"] = "19:57"
        self.assertTrue(self.new().check("all", self.now))
        params = self.run_arena.call_args.args[-1]
        self.assertTrue(params["allow_submit_qualification"])
        self.assertFalse(params["defense_only"])

    def test_unknown_does_not_return_or_retry(self):
        self.enable("定时下防")
        self.run_arena.return_value.status = "stop_handoff_critical"
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                self.new().check("daily", self.now)
        self.nav.assert_called_once()
        self.run_arena.assert_called_once()

    def test_stop_and_date_change(self):
        self.enable("定时下防")
        with self.assertRaises(RuntimeError):
            self.new().check("daily", self.now + timedelta(days=1))
        self.ctx.tasker.stopping = True
        with self.assertRaises(RuntimeError):
            self.new().check("daily", self.now)
        self.nav.assert_not_called()
        self.run_arena.assert_not_called()

    def test_invalid_time(self):
        self.enable("定时下防")
        self.nodes["持续_时间"]["attach"]["clock"] = "24:00"
        with self.assertRaises(ValueError):
            self.new()

    def test_stop_report(self):
        failure(self.ctx, self.root, dict(task="多人上", stage="检查进度", evidence="local", recovery=[]), "未决")
        state = json.loads((self.root / "debug/player-stop.json").read_bytes())
        self.assertFalse(state["can_continue"])
        self.assertEqual(state["reason"], "未决")
        self.assertIn("交易", state["advice"])

    def test_preflight_rejects_black_frame_and_bad_list(self):
        from ma9_agent.player_workflow import preflight
        controller = self.ctx.tasker.controller = Mock()
        frame = controller.post_screencap.return_value.get.return_value
        frame.shape = (720, 1280, 3)
        frame.max.return_value = 0
        with self.assertRaisesRegex(ValueError, "黑屏"):
            preflight(self.ctx, self.root, "多人上")
        frame.max.return_value = 255
        (self.root / "config").mkdir()
        (self.root / "config/mp_car_selection_strategy.json").write_text("{}")
        with patch("ma9_agent.runtime_config.RuntimeConfig.load"), self.assertRaisesRegex(ValueError, "车单"):
            preflight(self.ctx, self.root, "持续运行")

    def test_stop_after_navigation_does_not_launch(self):
        self.enable("定时下防")
        def stop(*args):
            self.ctx.tasker.stopping = True
            return True
        self.nav.side_effect = stop
        with self.assertRaises(RuntimeError):
            self.new().check("all", self.now)
        self.run_arena.assert_not_called()

    def test_unopened_queue_items_require_no_track_input(self):
        definitions = {t["name"]: t for t in self.ui["task"]}
        self.assertEqual(definitions["开始唤醒"]["option"], ["游戏渠道"])
        self.assertNotIn("局内启动", self.ui["option"])
        self.assertNotIn("战利品赛道", self.ui["option"])
        for profile in self.ui["preset"]:
            if profile["label"] not in ("自定义", "一键持续运行", "车辆战利品"):
                continue
            for item in profile["task"]:
                choices = item.get("option", {})
                pending = list(definitions[item["name"]].get("option", []))
                while pending:
                    key = pending.pop()
                    spec = self.ui["option"][key]
                    self.assertNotIn("inputs", spec, key)
                    case = next(c for c in spec["cases"] if c["name"] == choices[key])
                    pending.extend(case.get("option", []))
                if item["name"] == "每日车辆战利品":
                    self.assertEqual(choices["战利品模式"], "持续运行")
