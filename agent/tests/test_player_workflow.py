import json
from datetime import date, datetime, timedelta, timezone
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
        continuous = next(p for p in self.ui["preset"] if p["label"] == "一键持续运行")
        custom = next(p for p in self.ui["preset"] if p["label"] == "自定义")
        optional = {t["name"] for t in self.ui["task"] if t["label"] in ("擂台", "杯赛蓝币", "条件赛事", "寻车赛事")}
        self.assertEqual(len(optional), 4)
        self.assertEqual([t for t in continuous["task"] if t["name"] not in optional],
                         [t for t in custom["task"] if t["name"] not in optional])
        self.assertFalse(any(t["enabled"] for t in custom["task"] if t["name"] in optional))
        for profile in self.ui["preset"]:
            for t in profile["task"]:
                self.assertIn(t["name"], [task["name"] for task in self.ui["task"]])
                for key, choice in t.get("option", {}).items():
                    self.assertIn(choice, [c["name"] for c in self.ui["option"][key]["cases"]])

    def test_route_retry_is_on_and_independent_on_each_scripted_race_task(self):
        from ma9_agent.td_route_retry import CONFIG_NODE, route_retry_enabled

        option = self.ui["option"]["通用补划"]
        self.assertEqual((option["type"], option["default_case"]), ("switch", "Yes"))
        self.assertEqual([case["name"] for case in option["cases"]], ["Yes", "No"])
        self.assertTrue(route_retry_enabled(self.ctx))
        self.assertIs(self.nodes[CONFIG_NODE]["attach"]["enable_route_retry"], True)
        for case in option["cases"]:
            enabled = case["name"] == "Yes"
            override = case["pipeline_override"]
            self.assertEqual(override, {CONFIG_NODE: {"attach": {"enable_route_retry": enabled}}})
            self.assertIs(route_retry_enabled(SimpleNamespace(get_node_data=override.get)), enabled)

        non_driving_entries = (
            "国服_开始唤醒",
            "用户车库_自动扫描识别并导出",
            "赛季_狂飙寻宝入口",
            "通用_免费福利入口",
            "通用_日常收尾入口",
            "通用_推送测试入口",
        )
        scripted = {task["name"] for task in self.ui["task"] if task["entry"] not in non_driving_entries}
        self.assertEqual(len(scripted), 13)
        for task in self.ui["task"]:
            self.assertEqual(task.get("option", []).count("通用补划"), int(task["name"] in scripted))
        for preset in self.ui["preset"]:
            for task in preset["task"]:
                expected = "Yes" if task["name"] in scripted else None
                self.assertEqual(task.get("option", {}).get("通用补划"), expected)

    def test_route_retry_matches_developer_interface(self):
        import re

        source = (builder.ROOT / "assets/interface.json").read_text(encoding="utf-8-sig")
        clean = re.sub(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*[\s\S]*?\*/',
                       lambda match: match[0] if match[0].startswith('"') else "", source)
        dev = json.loads(clean)
        self.assertEqual(dev["option"]["通用补划"], self.ui["option"]["通用补划"])
        self.assertEqual({t["entry"] for t in dev["task"] if "通用补划" in t.get("option", [])},
                         {"多人循环3局_入口", "多人循环20局_入口", "多人_全部刷满入口", "赛季_N74入口"})

    def test_slot_selection_only_on_tasks_with_a_choice_of_cars(self):
        from ma9_agent.car_slots import interface_slots
        options = self.ui["option"]
        affected = {t["entry"] for t in self.ui["task"] if "顺位兜底" in t.get("option", [])}
        self.assertEqual(affected, {"多人_周末对决入口", "每日车辆战利品_入口"})
        for key, label, count, mode in (("多人上选车方式", "多人上", 9, "classic"),
                                        ("多人中选车方式", "试驾挑战（多人中）", 5, "trial")):
            self.assertEqual([t["label"] for t in self.ui["task"] if key in t.get("option", [])], [label])
            case = options[key]["cases"][1]
            inputs = options[case["option"][0]]["inputs"]
            self.assertEqual(len(inputs), count)
            self.assertTrue(all(i["default"] == "" for i in inputs))
            nodes = dict(case["pipeline_override"])
            nodes["通用_配置_指定顺位"] = {"attach": {mode+"_1": "3，1,5", mode+"_2": ""}}
            self.assertEqual(interface_slots(SimpleNamespace(get_node_data=nodes.get)),
                             {inputs[1]["label"]: (3,1,5)})
        opt = options["顺位兜底"]
        self.assertEqual(opt["default_case"], opt["cases"][0]["name"])
        self.assertEqual(opt["cases"][1]["option"], ["指定顺位"])
        self.assertEqual([v["name"] for v in options["指定顺位"]["inputs"]], ["slot_order"])
        self.assertEqual(options["指定顺位"]["inputs"][0]["default"], "")
        for case, expected in zip(opt["cases"], [{}, (3,1,5), None], strict=True):
            nodes = dict(case["pipeline_override"])
            nodes["通用_配置_指定顺位"] = {"attach":{"slot_order":"3，1,5"}}
            self.assertEqual(interface_slots(SimpleNamespace(get_node_data=nodes.get)),expected)

    def test_one_click_ticket_modes_do_not_inherit_custom_options(self):
        from ma9_agent.daily_event_options import daily_event_options
        continuous = next(p for p in self.ui["preset"] if p["label"] == "一键持续运行")
        custom = next(p for p in self.ui["preset"] if p["label"] == "自定义")
        for title, event, cap in (("杯赛", "cups", 25), ("寻车", "hunt", 10)):
            key = title + "模式"
            item = next(t for t in continuous["task"] if key in t.get("option", {}))
            self.assertEqual(item["enabled"], title == "杯赛")
            self.assertEqual(item["option"], {key: builder.AVAILABLE_TICKETS_MODE, "通用补划": "Yes"})
            defaults = next(t for t in custom["task"] if t["name"] == item["name"])
            self.assertFalse(defaults["enabled"])
            self.assertEqual(defaults["option"][key], "预演（不发车）")
            cases = self.ui["option"][key]["cases"]
            self.assertEqual([c["name"] for c in cases[:-1]], ["预演（不发车）", "实战"]
                             + (["只领已结束的每日排名奖励"] if title == "杯赛" else []))
            case = cases[-1]
            self.assertEqual(case["name"], item["option"][key])
            self.assertNotIn("option", case)
            raw = case["pipeline_override"]["每日"+title+"_入口"]["custom_action_param"]
            ctx = SimpleNamespace(get_node_data=Mock(side_effect=AssertionError("hidden child read")))
            args = daily_event_options(ctx, json.dumps(raw))
            self.assertEqual((args.mode, args.rounds, args.event, args.retry_close),
                             ("race", cap, event, event == "cups"))
            self.assertTrue(args.available_only)
            self.assertFalse(args.refill or args.claim_old or args.hunt_car)
            with self.assertRaises(ValueError):
                daily_event_options(ctx, json.dumps(dict(raw, refill=True)))

    def test_daily_menu_shows_cost_controls_only_during_racing(self):
        from ma9_agent.daily_event_options import daily_event_options
        options = self.ui["option"]
        daily = [t for t in self.ui["task"] if t["group"] == ["每日赛事"]]
        self.assertEqual([t["label"] for t in daily], ["杯赛蓝币", "条件赛事", "寻车赛事", "车辆战利品"])
        cond_mode = options["条件赛事模式"]
        self.assertEqual(cond_mode["default_case"], "预演（不发车）")
        self.assertEqual(cond_mode["cases"][0]["option"], ["条件赛事目标"])
        self.assertEqual(cond_mode["cases"][1]["option"], ["条件赛事目标", "条件赛事场数", "条件赛事补票"])
        self.assertNotIn("option", cond_mode["cases"][2])
        self.assertEqual(options["条件赛事补票"]["default_case"], "不足即停")
        for title, goal in (("杯赛", "杯赛级别"), ("寻车", "寻车目标")):
            mode = options[title+"模式"]
            self.assertEqual(mode["default_case"], "预演（不发车）")
            preview, live = mode["cases"][:2]
            self.assertEqual(preview["option"], [goal])
            self.assertEqual(live["option"][:2], [goal, title+"场数"])
            self.assertEqual(live["option"][-1], title+"补票")
            self.assertEqual(options[title+"补票"]["default_case"], "不足即停")
            self.assertEqual(options[title+"场数"]["default_case"], "1 场")
            for key in live["option"]:
                obj = options[key]
                self.assertEqual(obj["cases"][0]["name"], obj["default_case"])
                self.nodes.update(obj["cases"][0]["pipeline_override"])
            def decode(case):
                raw = case["pipeline_override"]["每日"+title+"_入口"]["custom_action_param"]
                return daily_event_options(self.ctx, json.dumps(raw))
            first = decode(live)
            self.assertEqual((first.mode, first.rounds, first.refill, first.claim_old),
                             ("race", 1, False, False))
            self.assertEqual(first.event, "cups" if title == "杯赛" else "hunt")
            self.assertEqual(first.retry_close, title == "杯赛")
            self.assertIsNone(first.hunt_car)
            self.nodes.update(options[title+"补票"]["cases"][1]["pipeline_override"])
            self.assertTrue(decode(live).refill)
            self.assertFalse(decode(preview).refill)
            if title == "杯赛":
                only = mode["cases"][2]
                self.assertNotIn("option", only)
                claims = decode(only)
                self.assertEqual((claims.mode, claims.rounds, claims.refill), ("claim", 0, False))

    def test_hunt_wait_is_explicit_and_disjoint_from_cost_authorization(self):
        from ma9_agent.daily_event_options import daily_event_options
        options = self.ui["option"]
        def decode(index):
            entry = options["寻车模式"]["cases"][index]["pipeline_override"]["每日寻车_入口"]
            return daily_event_options(self.ctx, json.dumps(entry["custom_action_param"]))
        self.assertEqual(len(options["杯赛补票"]["cases"]), 2)
        supply = options["寻车补票"]
        self.assertEqual(supply["default_case"], "不足即停")
        self.assertEqual([c["name"] for c in supply["cases"]],
                         ["不足即停", "缺票时补满一次（最多 50 蓝币）", "等自然恢复再查（最多 60 分钟）"])
        for index in (0, 1, 2, 0):
            self.nodes.update(supply["cases"][index]["pipeline_override"])
            self.assertEqual((decode(1).refill, decode(1).wait_recovery), (index == 1, index == 2))
            for mode in (0, 2):
                self.assertFalse(decode(mode).refill or decode(mode).wait_recovery)
        self.nodes["每日寻车_补票"] = {"attach": {"refill": True, "wait_recovery": True}}
        with self.assertRaisesRegex(ValueError, "授权"):
            decode(1)

    def test_duel_garage_source_is_opt_in_and_isolated_from_hidden_fields(self):
        from ma9_agent.gauntlet_options import resolve_gauntlet_options
        source = self.ui["option"]["擂台选车依据"]
        task = next(t for t in self.ui["task"] if t["entry"] == "对决_日常入口")
        custom = next(p for p in self.ui["preset"] if p["label"] == "自定义")
        preset = next(t for t in custom["task"] if t["name"] == task["name"])
        self.assertEqual(preset["option"]["擂台选车依据"], "原车库（默认）")
        fixed = dict(garage_account_label="fixed", garage_scan_id="a"*32)
        self.assertEqual(resolve_gauntlet_options(self.ctx, fixed)["garage_scan_id"], "a"*32)
        self.nodes.update(source["cases"][0]["pipeline_override"])
        self.nodes["对决_配置_车库账号"] = dict(attach=dict(
            account_label="other", daily_blue_tickets=True, allow_coin_refresh=True, allow_start_race=True))
        params = resolve_gauntlet_options(self.ctx, fixed)
        for key in (*fixed, "allow_coin_refresh", "allow_start_race", "daily_blue_tickets"):
            self.assertNotIn(key, params)
        self.nodes.update(source["cases"][1]["pipeline_override"])
        params = resolve_gauntlet_options(self.ctx, fixed)
        self.assertEqual(params["garage_account_label"], "other")
        self.assertNotIn("garage_scan_id", params)
        self.assertNotIn("daily_blue_tickets", params)
        for label in ("", "  ", True, None, "{account_label}"):
            self.nodes["对决_配置_车库账号"]["attach"] = {"account_label": label}
            with self.assertRaises(ValueError):
                resolve_gauntlet_options(self.ctx, fixed)
        self.nodes["对决_配置_选车依据"]["attach"] = {"garage_source": None}
        with self.assertRaises(ValueError):
            resolve_gauntlet_options(self.ctx, {})

    def test_latest_unexported_scan_blocks_all_navigation_and_does_not_fall_back(self):
        from runtime_action import GauntletDailyRunAction
        from ma9_agent.gauntlet_options import bind_garage
        from ma9_agent.user_garage_processing import new_session, write
        params = dict(mode="sandbag_daily", allow_start_race=True,
                      garage_source="scan", garage_account_label="test")
        def exported(label):
            folder, session = new_session(self.root, label)
            write(folder / "scan-session.json", dict(session, export_written=True))
            write(folder / "garage.json", {})
            return session["scan_id"]
        first = exported("test")
        exported("Test")
        self.assertEqual(bind_garage(self.root, params)["garage_scan_id"], first)
        folder, session = new_session(self.root, "test")
        write(folder / "garage.json", {})
        with patch("ma9_agent.mp_entry.reach_multiplayer") as navigate:
            for exported_flag in (False, 1, "true"):
                write(folder / "scan-session.json", dict(session, export_written=exported_flag))
                with self.assertRaisesRegex(ValueError, "未导出"):
                    GauntletDailyRunAction.execute(self.ctx, self.root, params, navigate=True)
            navigate.assert_not_called()
        write(folder / "scan-session.json", dict(session, export_written=True))
        generated = self.root / "data/generated"
        generated.mkdir(parents=True, exist_ok=True)
        (generated / "duel_mea_strategy.json").write_text("{}", encoding="utf8")
        with patch("runtime_action.RuntimeConfig.load"), patch("ma9_agent.mp_entry.reach_multiplayer") as nav, \
                patch("ma9_agent.gauntlet_runtime_hooks.build_default_gauntlet_hooks",
                      side_effect=ValueError("binding mismatch")) as build:
            with self.assertRaisesRegex(ValueError, "binding mismatch"):
                GauntletDailyRunAction.execute(self.ctx, self.root, params, navigate=True)
            nav.assert_not_called()
            self.assertEqual(build.call_args.kwargs["garage_scan_id"], session["scan_id"])
            self.assertEqual(build.call_args.kwargs["garage_account_label"], "test")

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

    def test_duel_schedule_uses_the_same_reset_in_beijing_and_tokyo(self):
        from ma9_agent.player_workflow import duel_schedule
        for offset in (8,9):
            tz = timezone(timedelta(hours=offset))
            reset = datetime(2026,12,16,offset,0,tzinfo=tz)
            old_day, late = duel_schedule(reset-timedelta(seconds=1),20,0)
            self.assertEqual((old_day,late.date()),(date(2026,12,15),)*2)
            new_day, tonight = duel_schedule(reset,20,0)
            self.assertEqual((new_day,tonight.date()),(date(2026,12,16),)*2)
            self.assertEqual(duel_schedule(tonight,0,15)[1],datetime(2026,12,17,0,15,tzinfo=tz))
            self.assertEqual(duel_schedule(reset,offset,0), (new_day,reset))
        with self.assertRaises(ValueError):
            duel_schedule(reset,True,0)

    def test_daily_ticket_budget_and_scheduler_roll_over_at_eight_beijing(self):
        from ma9_agent.gauntlet_budget import game_day
        from ma9_agent.player_workflow import duel_schedule

        reset = datetime(2027, 1, 1, 8, tzinfo=timezone(timedelta(hours=8)))
        for instant, expected in ((reset - timedelta(seconds=1), "20261231"), (reset, "20270101")):
            with patch("ma9_agent.gauntlet_budget.datetime") as clock:
                clock.now.side_effect = lambda zone: instant.astimezone(zone)
                self.assertEqual(game_day(), expected)
            for offset in (-5, 0, 8, 9):
                with self.subTest(instant=instant, offset=offset):
                    local = instant.astimezone(timezone(timedelta(hours=offset)))
                    day, _ = duel_schedule(local, 20, 0)
                    self.assertEqual(day.strftime("%Y%m%d"), expected)

    def test_duel_schedule_cancels_on_reset_before_any_run(self):
        from ma9_agent.player_workflow import scheduled_duel
        self.enable_schedule()
        tz = timezone(timedelta(hours=8))
        clock = Mock(side_effect=[datetime(2026,12,16,19,59,tzinfo=tz),datetime(2026,12,17,8,tzinfo=tz)])
        called = Mock()
        with self.assertRaisesRegex(RuntimeError, "已跨擂台"):
            scheduled_duel(self.ctx, self.root, called, clock=clock)
        called.assert_not_called()
        self.assertFalse((self.root/"debug/scheduled-duel").exists())

    def enable_schedule(self):
        cases = self.ui["option"]["定时下防"]["cases"]
        self.assertEqual([c["name"] for c in cases], ["关闭", "按时执行", "到点只打明确下防（保票）"])
        for i, case in enumerate(cases):
            node = case["pipeline_override"]["对决_配置_定时下防"]["attach"]
            self.assertEqual((node["scheduled"], node["confirmed_only"]),(i>0,i==2))
        self.nodes.update(cases[-1]["pipeline_override"])

    def test_hold_action_uses_only_beijing_clock_and_the_live_mixed_defense(self):
        from runtime_action import GauntletDailyRunAction
        from ma9_agent.gauntlet_daily_fsm import GauntletDailyMode
        from ma9_agent.gauntlet_hold import SundayWindow
        from ma9_agent.player_workflow import gui_stop
        self.enable_schedule()
        self.nodes.update(self.ui["option"]["擂台运行"]["cases"][-1]["pipeline_override"])
        self.nodes["对决_配置_进组时间"]["attach"]["hold_clock"] = "23:43:35"
        folder = self.root / "data/generated"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "duel_mea_strategy.json").write_text("{}", encoding="utf8")
        hooks = dict(attack_state=Mock(), race_state=SimpleNamespace(summaries=[]),
                     defense_setup_hook=Mock(), attack_lineup_hook=Mock(), race_runner_hook=Mock())
        hooks["attack_state"].to_dict.return_value = {}
        with (patch("runtime_action.find_project_root", return_value=self.root),
              patch("runtime_action.RuntimeConfig.load"), patch("builtins.print"),
              patch("ma9_agent.player_workflow.scheduled_duel") as schedule,
              patch("ma9_agent.gauntlet_runtime_hooks.build_default_gauntlet_hooks", return_value=hooks) as build,
              patch("ma9_agent.mp_entry.reach_multiplayer", return_value=True) as enter,
              patch("ma9_agent.gauntlet_daily_fsm.run_gauntlet_daily_loop") as run,
              patch("ma9_agent.gauntlet_hold.SundayWindow", side_effect=lambda value: SundayWindow(
                  value, clock=lambda: datetime(2026, 12, 18, tzinfo=timezone.utc)))):
            run.return_value = SimpleNamespace(status="stop_daily_done", stop_reason="ranked_lobby_observed",
                                               to_dict=lambda: {})
            self.assertTrue(GauntletDailyRunAction().run(self.ctx, SimpleNamespace(custom_action_param="{}")))
            schedule.assert_not_called()
            enter.assert_called_once_with(self.ctx, self.root, "gauntlet", collect_ended=True)
            self.assertTrue(build.call_args.kwargs["mixed_defense"])
            self.assertIs(run.call_args.kwargs["defense_setup_hook"], hooks["defense_setup_hook"])
            self.assertEqual(run.call_args.kwargs["hold_window"].due.isoformat(), "2026-12-20T23:43:35+08:00")
            policy = run.call_args.args[1]
            self.assertIs(policy.mode, GauntletDailyMode.QUALIFIER_HOLD)
            self.assertTrue(policy.defense_only and policy.allow_start_race)
            self.assertFalse(policy.allow_coin_refresh or policy.allow_ticket_fill or policy.daily_blue_tickets
                             or policy.confirmed_only or policy.snipe_submit_now or policy.allow_submit_qualification)
        for code, level, text in [
            ("hold_time_invalid", "出现异常", "进组时间无效，请核对北京时间设置"),
            ("hold_window_missed", "正常停止", "已错过本次进组时间，未提交资格赛"),
            ("hold_result_unverified", "出现异常", "未能核实五场资格赛成绩，未提交进组"),
            ("hold_submit_unverified", "出现异常", "未能确认是否已进组，请核对资格赛结果，勿重复提交"),
            ("hold_clock_changed", "出现异常", "系统时间发生变化，已取消本次进组"),
        ]:
            self.assertEqual(gui_stop("擂台", code), f"[{level}] [擂台] {text}")

    def test_hold_invalid_or_expired_clock_never_navigates(self):
        from runtime_action import GauntletDailyRunAction
        from ma9_agent.gauntlet_hold import SundayWindow
        self.nodes.update(self.ui["option"]["擂台运行"]["cases"][-1]["pipeline_override"])
        folder = self.root / "data/generated"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "duel_mea_strategy.json").write_text("{}", encoding="utf8")
        argv = SimpleNamespace(custom_action_param="{}")
        from ma9_agent.gauntlet_hold import BEIJING
        expired = datetime(2026, 12, 20, 23, 44, 6, tzinfo=BEIJING)
        with (patch("runtime_action.find_project_root", return_value=self.root),
              patch("runtime_action.RuntimeConfig.load"), patch("builtins.print"),
              patch("ma9_agent.mp_entry.reach_multiplayer") as enter,
              patch("ma9_agent.mp_runtime._emit_mp_gui_log") as messages,
              patch("ma9_agent.player_workflow.scheduled_duel") as schedule,
              patch.object(SundayWindow, "now", return_value=expired)):
            self.nodes["对决_配置_进组时间"]["attach"]["hold_clock"] = "23:45:00"
            self.assertFalse(GauntletDailyRunAction().run(self.ctx, argv))
            self.assertIn("进组时间无效，请核对北京时间设置", messages.call_args.args[1])
            self.nodes["对决_配置_进组时间"]["attach"]["hold_clock"] = "23:44:00"
            argv.custom_action_param = '{"bind_runtime_hooks":false}'
            self.assertTrue(GauntletDailyRunAction().run(self.ctx, argv))
            self.assertIn("已错过本次进组时间，未提交资格赛", messages.call_args.args[1])
            schedule.assert_not_called()
            enter.assert_not_called()

    def test_scheduled_daily_auto_qualifies_and_preserves_saved_tickets(self):
        from runtime_action import GauntletDailyRunAction
        from ma9_agent.player_workflow import scheduled_duel
        self.enable_schedule()
        self.nodes["对决_配置_下防小时"]["attach"]["hour"] = 9
        self.nodes["对决_配置_擂台运行"]["attach"] = dict(mode="sandbag_daily", allow_start_race=True)
        result = SimpleNamespace(status="stop_saved_tickets", stop_reason="no_eligible_weak_defense")
        def scheduled(ctx, root, execute):
            return scheduled_duel(ctx, root, execute, clock=lambda:datetime(2026,12,16,20,tzinfo=timezone.utc))
        with patch("runtime_action.find_project_root",return_value=self.root), \
                patch.object(GauntletDailyRunAction, "execute",return_value=result) as execute, \
                patch("ma9_agent.player_workflow.scheduled_duel", side_effect=scheduled):
            for _ in range(2):
                self.assertTrue(GauntletDailyRunAction().run(self.ctx, SimpleNamespace(custom_action_param="{}")))
        execute.assert_called_once()
        params = execute.call_args.args[2]
        self.assertTrue(params["confirmed_only"])
        self.assertTrue(params["allow_submit_qualification"])
        record = json.loads((self.root/"debug/scheduled-duel/2026-12-16.json").read_bytes())
        self.assertEqual((record["status"],record["reason"]),("completed","no_eligible_weak_defense"))
        self.assertTrue(record["confirmed_only"])

    def test_corrupt_schedule_never_falls_back_to_immediate_attack(self):
        from ma9_agent.player_workflow import scheduled_duel
        called = Mock()
        for enabled, save in (("true", False), (True, 1), (False, True), (True, "false")):
            with self.subTest(enabled=enabled, save=save):
                self.nodes["对决_配置_定时下防"] = {"attach": dict(scheduled=enabled, confirmed_only=save)}
                with self.assertRaisesRegex(ValueError, "选项无效"):
                    scheduled_duel(self.ctx, self.root, called)
        called.assert_not_called()
        self.assertFalse((self.root/"debug/scheduled-duel").exists())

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
        self.assertTrue(params["allow_submit_qualification"])
        for key in ("allow_coin_refresh", "daily_blue_tickets"):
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

    def test_arena_stop_report_retains_code_and_next_check(self):
        for code, hint in (("coin_pending_review","不要再次刷新"),("daily_ticket_receipt_unverified","账本"),
                           ("daily_price_unverified","点券"),("attack_lineup:edge_changed","边缘车辆"),
                           ("opponent_profile_unverified","性能分"),("series_return_timeout","手套")):
            reason = "擂台停止 stop_safety_blocked " + code
            failure(self.ctx,self.root,dict(task="持续运行",stage="擂台日常"),reason)
            state = json.loads((self.root / "debug/player-stop.json").read_bytes())
            self.assertEqual(state["reason"],reason)
            self.assertIn(hint,state["advice"])
            self.assertFalse(state["can_continue"])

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
