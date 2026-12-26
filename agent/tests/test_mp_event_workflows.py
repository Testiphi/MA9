"""Generated player task contracts and long-running MP batch boundaries."""
from __future__ import annotations

from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import patch

from test_mp_runtime import IsolatedMPTest, ROOT, _FakeContext, _FakeController
from ma9_agent.mp_event_screen import Event, LIMITS, CLASSIC_LIMIT
from ma9_agent.mp_workflows import BATCH_SIZE, RUN_LENGTHS, RunDisplay, complete_batch, resolve_series, run_batches
from runtime_action import MPEventRunAction, resolve_mp_loop_params


def successful():
    row = dict(status="completed", start_sent=True, entered=True, race_finished=True,
               result_confirmed=True, result_evidence=["settlement_ocr"], settled=True, returned=True)
    return dict(status="completed", max_rounds=BATCH_SIZE, completed_rounds=BATCH_SIZE,
                stats=dict(matches_completed=BATCH_SIZE, start_operations=BATCH_SIZE),
                rounds=[dict(row, round=i + 1) for i in range(BATCH_SIZE)])


class WorkflowTests(IsolatedMPTest):
    def setUp(self):
        super().setUp()
        import importlib.util
        spec = importlib.util.spec_from_file_location("workflow_builder", ROOT / "tools/build_baseline_package.py")
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        self.builder = builder
        root = self.outputs["stats_path"].parent
        builder.write_interface(root, builder.build_options())
        builder.copy_pipelines(root)
        self.ui = json.loads((root / "interface.json").read_bytes())
        self.nodes = {}
        for path in (root / "resource/pipeline").glob("*.json"):
            self.nodes.update(json.loads(path.read_bytes()))
        self.ctx = _FakeContext(_FakeController())
        self.ctx.get_node_data = self.nodes.get

    def set_option(self, name, case):
        value = next(c for c in self.ui["option"][name]["cases"] if c["name"] == case)
        self.nodes.update(value["pipeline_override"])

    def argv(self, event):
        entry = f"多人_{event.value}入口"
        node = self.nodes[entry]
        self.assertEqual(node["custom_action"], "ma9_mp_event_run")
        return SimpleNamespace(node_name=entry, custom_action_param=json.dumps(node["custom_action_param"]))

    def test_weekend_queue_skips_unless_claim_is_explicit(self):
        from runtime_action import MPEventRunAction
        self.ctx.tasker.stopping = False
        queue = next(p for p in self.ui["preset"] if p["label"] == "自定义")
        selected = next(t["option"] for t in queue["task"] if t["name"] == Event.WEEKEND.value)
        self.assertEqual(selected["领取周末奖励"], "No")
        for key, val in selected.items():
            self.set_option(key, val)
        with (patch("runtime_action.find_project_root", return_value=self.outputs["stats_path"].parent),
              patch("ma9_agent.mp_entry.reach_multiplayer", return_value=True),
              patch("ma9_agent.mp_workflows.MilestoneNavigation") as nav,
              patch("ma9_agent.mp_closed.claim_weekend") as claim,
              patch("ma9_agent.mp_workflows.run_series") as run):
            nav.return_value.hub.return_value = (Event.TRIAL,)
            nav.return_value.closed = {Event.WEEKEND}
            self.assertTrue(MPEventRunAction().run(self.ctx, self.argv(Event.WEEKEND)))
            claim.assert_not_called()
            self.set_option("领取周末奖励", "Yes")
            self.assertTrue(MPEventRunAction().run(self.ctx, self.argv(Event.WEEKEND)))
            claim.assert_called_once()
            run.assert_not_called()

    def test_new_presets_only_start_selected_event(self):
        self.assertEqual(
            [t["label"] for t in self.ui["task"][1:5]],
            ["免费福利", "周末对决（多人右）", "试驾挑战（多人中）", "多人上"],
        )
        for t in self.ui["task"]:
            self.assertIn(t["entry"], self.nodes)
            for key in t.get("option", []):
                self.assertIn(key, self.ui["option"])
        for name, option in self.ui["option"].items():
            for obj in [option, *option.get("cases", [])]:
                self.assertFalse(set(obj.get("pipeline_override", {})) - self.nodes.keys(), name)
        for event in Event:
            self.assertEqual(resolve_series(self.ctx, self.argv(event)).mode, "preview")
            task = next(t for t in self.ui["task"] if t["name"] == event.value)
            self.assertTrue(task["default_check"])
        self.nodes["多人_配置_段位锁定"] = {"attach": {"player_league": "传奇"}}
        continuous = next(p for p in self.ui["preset"] if p["name"] == "一键持续运行")
        for name, cap in [("经典多人", CLASSIC_LIMIT), *((e.value, LIMITS[e]) for e in Event)]:
            label = {"经典多人": "多人上", "试驾挑战": "试驾挑战（多人中）", "周末对决": "周末对决（多人右）"}[name]
            t = next(t for t in self.ui["task"] if t["label"] == label)
            selected = next(item for item in continuous["task"] if item["name"] == t["name"])
            self.assertTrue(selected["enabled"])
            self.assertEqual(t["label"], label)
            for key, val in selected["option"].items():
                self.set_option(key, val)
            if name == "经典多人":
                p = self.classic()
                self.assertEqual((p["stop_rule"], p["max_rounds"], p["repeat_batches"]),
                                 ("series_full", BATCH_SIZE, True))
                self.assertNotIn("player_league", p)
            else:
                cfg = resolve_series(self.ctx, self.argv(Event(name)))
                self.assertTrue(cfg.limit and cfg.repeat and cfg.live and cfg.allow_weak)
        self.set_option("试驾挑战_运行方式", "持续运行")
        self.set_option("试驾挑战_选车", "改选可用车中性能最高的")
        trial = resolve_series(self.ctx, self.argv(Event.TRIAL))
        weekend = resolve_series(self.ctx, self.argv(Event.WEEKEND))
        self.assertTrue(trial.repeat and trial.live and not trial.limit and trial.allow_weak)
        self.assertTrue(weekend.limit and weekend.allow_weak)
        self.assertEqual(set(RUN_LENGTHS) - {"single","three"}, {c["pipeline_override"]["周末对决_配置_运行"]["attach"]["mode"]
                                          for c in self.ui["option"]["周末对决_运行方式"]["cases"]})

    def test_continuous_settings_use_new_key_not_legacy_indices(self):
        options = self.ui["option"]
        self.assertNotIn("多人_运行局数", options)
        rounds = options["多人_循环方式"]["cases"]
        self.assertEqual({c["name"] for c in rounds}, {"持续运行", "持续运行（挂机容错）", "自定义局数"})
        self.assertEqual(rounds[-1]["option"], ["多人_自定义局数"])
        self.assertEqual(options["多人_运行模式"]["cases"][0]["name"], "仅选车预演")
        stop = options["多人_达标停止"]["cases"]
        self.assertEqual([c["pipeline_override"]["多人_配置_达标停止"]["attach"]["stop_rule"]
                          for c in stop[:7]], ["none", "target_league", "target_rating", "target_milestone",
                                              "target_rank", "league_or_rank", "league_and_rank"])
        self.assertEqual(options["多人_达标停止"]["default_case"], "刷满即停（34000 分）")

    def test_rank_override_only_if_advanced(self):
        self.set_option("多人_运行模式","实机自动开赛")
        self.set_option("多人_低分兜底","No")
        self.assertNotIn("allow_rank_fallback",self.classic())
        self.nodes["多人_配置_高级设置"] = {"attach":{"advanced_enabled":True}}
        self.assertIs(self.classic()["allow_rank_fallback"],False)

    def test_custom_upper_limit(self):
        continuous = next(p for p in self.ui["preset"] if p["name"] == "一键持续运行")
        classic_item = next(t for t in continuous["task"] if t["name"].startswith("经典多人"))
        for key, val in classic_item["option"].items():
            self.set_option(key, val)
        self.set_option("多人_达标停止", "目标段位")
        self.set_option("多人_目标段位", "宗师")
        p = self.classic()
        self.assertEqual((p["stop_rule"], p["stop_target_league"], p["max_rounds"]),
                         ("target_league", "宗师", BATCH_SIZE))

    def test_upper_combined_goal_reuses_league_and_ignores_stale_branch_values(self):
        continuous = next(p for p in self.ui["preset"] if p["name"] == "一键持续运行")
        classic_item = next(t for t in continuous["task"] if t["name"].startswith("经典多人"))
        for key, val in classic_item["option"].items():
            self.set_option(key, val)
        self.set_option("多人_达标停止", "满分且达到目标段位")
        self.set_option("多人_目标段位", "翡翠")
        self.nodes["多人_配置_目标里程碑"] = {"attach": {"stop_target_milestone": "3"}}
        p = self.classic()
        self.assertEqual((p["stop_rule"], p["stop_target_league"]), ("series_full_and_league", "翡翠"))
        self.assertNotIn("stop_target_milestone", p)
        self.set_option("多人_达标停止", "刷满即停（34000 分）")
        self.assertNotIn("stop_target_league", self.classic())
        self.set_option("多人_运行模式", "仅选车预演")
        self.assertEqual(self.classic()["stop_rule"], "none")
        self.assertTrue(p["record_race_tape"] and p["allow_start_race"])
        self.assertFalse(p["upload_race_tape_enabled"])

    def test_player_tabs_and_layout(self):
        labels = [preset["label"] for preset in self.ui["preset"]]
        self.assertEqual(
            labels,
            ["首次预演（不发车）", "每日车辆战利品", "多人挂机 · 上/中", "一键持续运行", "三项轮转", "自定义", "车库扫描", "免费福利", "日常收尾", "特殊赛事", "周末爆冲（赛季）", "条件赛事", "狂飙寻宝", "推送测试"],
        )
        self.assertEqual(
            [t["label"] for t in self.ui["task"] if t["default_check"]],
            ["开始唤醒", "免费福利", "周末对决（多人右）", "试驾挑战（多人中）", "多人上", "杯赛蓝币", "日常收尾", "车辆战利品"],
        )
        self.assertNotIn("刷满之后", self.ui["option"])
        self.assertNotIn("多人运行时_赛道横幅识别", {t["entry"] for t in self.ui["task"]})
        duel = next(t for t in self.ui["task"] if t["entry"] == "对决_日常入口")
        self.assertEqual(duel["option"],["擂台运行","提交资格赛","定时下防","下防小时","下防分钟","金币换对手","本轮购票","顶号处理","通用补划","擂台选车依据"])
        self.assertEqual(self.ui["option"]["金币换对手"]["default_case"], "关闭")
        self.assertTrue(all(len(t["label"]) <= (9 if t["name"] in ("试驾挑战", "周末对决", "周末爆冲") else 5)
                            for t in self.ui["task"]))
        for preset in self.ui["preset"]:
            if preset["label"] == "一键持续运行":
                labels = {t["name"]: t["label"] for t in self.ui["task"]}
                self.assertEqual([(labels[t["name"]], t["enabled"]) for t in preset["task"]],
                                 [("开始唤醒", True), ("免费福利", True), ("周末对决（多人右）", True), ("试驾挑战（多人中）", True), ("多人上", True),
                                  ("杯赛蓝币", True), ("条件赛事", False), ("寻车赛事", False), ("日常收尾", True), ("车辆战利品", True)])
            elif preset["label"] == "自定义":
                labels = {t["name"]: t["label"] for t in self.ui["task"]}
                self.assertEqual([(labels[t["name"]], t["enabled"]) for t in preset["task"]],
                                 [("开始唤醒", True), ("免费福利", True), ("周末对决（多人右）", True), ("试驾挑战（多人中）", True), ("多人上", True),
                                  ("擂台", False), ("杯赛蓝币", False), ("条件赛事", False), ("寻车赛事", False), ("日常收尾", True), ("车辆战利品", True)])
                self.assertEqual(preset["task"][2]["option"]["周末自动跳过"], "Yes")
            elif preset["label"] == "首次预演（不发车）":
                labels = {t["name"]: t["label"] for t in self.ui["task"]}
                self.assertEqual([(labels[t["name"]], t["enabled"]) for t in preset["task"]],
                                 [("开始唤醒", True), ("多人上", True)])
                self.assertEqual(preset["task"][1]["option"]["多人_运行模式"], "仅选车预演")
            else:
                self.assertEqual(len(preset["task"]), 1)
                self.assertTrue(preset["task"][0]["enabled"])
        key = "UI.DashboardCardGrid.Layout.TaskQueueView"
        layout = {key: [{"Id": name} for name in ("settings", "task_list", "live_view", "log", "task_desc")],
                  "UI.MainWindow.PositionX": "120", "UI.MainWindow.PositionY": "90"}
        self.builder.player_layout(layout)
        self.assertEqual(set(layout), {key})
        cells = set()
        for card in layout[key]:
            self.assertEqual((card["ColSpan"], card["RowSpan"]),
                             (card["ExpandedColSpan"], card["ExpandedRowSpan"]))
            for x in range(card["Col"], card["Col"] + card["ColSpan"]):
                for y in range(card["Row"], card["Row"] + card["RowSpan"]):
                    self.assertNotIn((x, y), cells)
                    cells.add((x, y))
        self.assertEqual(cells, {(x, y) for x in range(12) for y in range(8)})

    def classic(self):
        return resolve_mp_loop_params(self.ctx, json.dumps(self.nodes["多人_通用循环入口"]["custom_action_param"]))

    def test_classic_legend_or_continuous_and_preview_reset(self):
        self.set_option("多人_运行模式", "实机自动开赛")
        self.set_option("多人_循环方式", "持续运行（挂机容错）")
        self.assertTrue(self.classic()["idle_recovery"])
        self.assertTrue(self.classic()["repeat_batches"])
        self.set_option("多人_循环方式", "持续运行")
        self.set_option("多人_达标停止", "刷满或上传奇即停")
        self.assertEqual(self.classic()["stop_rule"], "series_full_or_legend")
        self.set_option("多人_达标停止", "仅按局数")
        self.assertEqual(self.classic()["stop_rule"], "none")
        self.assertTrue(self.classic()["repeat_batches"])
        self.set_option("多人_运行模式", "仅选车预演")
        self.assertFalse(self.classic().get("repeat_batches"))
        self.set_option("多人_运行模式", "实机自动开赛")
        self.set_option("多人_循环方式", "自定义局数")
        self.nodes["多人_配置_自定义局数"] = {"attach": {"max_rounds": 999}}
        self.assertFalse(self.classic().get("repeat_batches"))
        self.assertEqual(self.classic()["max_rounds"], 999)

    def test_reject_wrong_entry_unknown_and_untyped_choices_without_input(self):
        argv = self.argv(Event.TRIAL)
        with self.assertRaises(ValueError):
            resolve_series(self.ctx, SimpleNamespace(node_name="多人_周末对决入口",
                                                     custom_action_param=argv.custom_action_param))
        for suffix, bad in (("运行", {"mode": "race"}), ("运行", {"mode": True}),
                            ("选车", {"allow_weak": 1}), ("运行", {"allow_start_race": True}),
                            ("选车", {"upload_race_tape_enabled": True})):
            name = f"试驾挑战_配置_{suffix}"
            with patch.dict(self.nodes, {name: {"attach": bad}}), patch("ma9_agent.mp_workflows.run_series") as run:
                with patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                    self.assertFalse(MPEventRunAction().run(self.ctx, argv))
                run.assert_not_called()
        self.assertEqual(self.ctx.tasker.controller.actions, [])

    def test_partial_or_conflicting_report_cannot_authorize_more_races(self):
        report = successful()
        for change in ({"completed_rounds": "20"}, {"stats": None}, {"stats": {}},
                       {"rounds": None}, {"rounds": [{}] * BATCH_SIZE},
                       {"diagnostics": ["round:write_failed"]}, {"stop_reason": "done"}):
            self.assertFalse(complete_batch(dict(report, **change), BATCH_SIZE))
        for change in ({"round": 1}, {"result_evidence": []}, {"result_evidence": ["hud"]},
                       {"result_evidence": "result_screen"}, {"stop_reason": "goal"}):
            broken = deepcopy(report)
            broken["rounds"][3].update(change)
            self.assertFalse(complete_batch(broken, BATCH_SIZE))

    def test_only_repeat_fully_confirmed_batches(self):
        def run():
            return run_batches(self.ctx, self.outputs["stats_path"].parent, None,
                               repeat=True, max_rounds=BATCH_SIZE, allow_start_race=True)
        first = successful()
        reached = dict(status="stopped_target_reached", completed_rounds=2)
        with patch("ma9_agent.engine.bridge.execute_bridged_batch", side_effect=[first, reached]) as loop, \
                patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            self.assertEqual(run()["workflow_completed"], BATCH_SIZE + 2)
            self.assertEqual(loop.call_count, 2)
            self.assertEqual([c.kwargs["workflow_offset"] for c in loop.call_args_list], [0, BATCH_SIZE])
        for key in ("entered", "start_sent", "settled", "result_confirmed", "returned", "race_finished"):
            broken = deepcopy(first)
            broken["rounds"][1][key] = False
            with patch("ma9_agent.engine.bridge.execute_bridged_batch", return_value=broken) as loop, \
                    patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                self.assertEqual(run()["status"], "batch_unverified")
                self.assertEqual(loop.call_count, 1)
        def interrupt(*args, **kw):
            self.ctx.tasker.stopping = True
            return first
        with patch("ma9_agent.engine.bridge.execute_bridged_batch", side_effect=interrupt) as loop:
            run()
            self.assertIsNone(run())
            self.assertEqual(loop.call_count, 1)

    def test_goal_does_not_present_the_journal_size_as_a_stop_condition(self):
        for event in Event:
            series = SimpleNamespace(event=event, limit=LIMITS[event])
            run = RunDisplay.from_options(series, BATCH_SIZE, BATCH_SIZE, "none", None)
            self.assertEqual(run.goal, f"系列赛 {LIMITS[event]} 分即停")
            self.assertEqual(run.count(1), "21")
            self.assertEqual(run.snapshot(2)["workflow_completed"], 22)
            series.limit = None
            run = RunDisplay.from_options(series, BATCH_SIZE, 0, "series_full_or_legend", 1234)
            self.assertEqual(run.goal, "持续运行")
            self.assertIsNone(run.score_limit)
        classic = RunDisplay.from_options(None, BATCH_SIZE, 0, "series_full_or_legend", None)
        from ma9_agent.models import League
        upper = RunDisplay.from_options(None, 3, None, "target_league", None, League.MASTER)
        self.assertEqual((upper.event, upper.goal), ("多人上", "最多 3 局，达到宗师或以上即停"))
        self.assertEqual(classic.goal, "系列赛 34000 分或升入传奇即停")
        self.assertEqual(RunDisplay.from_options(None, 3, None, "none", None).count(2), "2/3")

    def test_all_milestone_hub_geometry(self):
        from ma9_agent.mp_workflows import milestone_events
        from test_mp_event_runtime import word

        def cards(x, *, four=None):
            left, arena = (210, 1065) if (x == 497 if four is None else four) else (355, 925)
            return [word(*r) for r in [("多人", 700, 658), ("经典系列赛", left, 420),
                    ("对决", arena, 413), ("试驾挑战", x, 416), ("大师系列赛", x, 450),
                    ("04天05小时", x, 90)]]

        self.assertEqual(milestone_events(cards(640)), (Event.TRIAL,))
        self.assertIsNone(milestone_events(cards(497)))
        self.assertIsNone(milestone_events(cards(640, four=True)))
        self.assertIsNone(milestone_events(cards(640) + [word("周末对决", 786, 226)]))
        self.assertEqual(milestone_events(cards(497) + [word(*r) for r in [
            ("无敌滑流", 780, 416), ("周末对决", 786, 226), ("周末系列赛", 782, 450),
            ("01天05小时", 783, 90)]]), (Event.WEEKEND, Event.TRIAL))

    def test_all_milestone_entry_is_explicit(self):
        from runtime_action import MPAllMilestonesAction
        task = next(t for t in self.ui["task"] if t["label"] == "里程碑刷满")
        self.assertFalse(task["default_check"])
        self.assertEqual(self.nodes[task["entry"]]["custom_action"], "ma9_mp_all_milestones")
        for entry, settings in ((task["entry"], "{}"), ("多人_试驾挑战入口", '{"mode":"all_milestones"}')):
            argv = SimpleNamespace(node_name=entry, custom_action_param=settings)
            self.assertFalse(MPAllMilestonesAction().run(self.ctx, argv))

    def test_daily_handoff_only_after_verified_completion(self):
        from runtime_action import MPAllMilestonesAction
        self.ctx.tasker.stopping = False
        entry = "持续运行入口"
        argv = SimpleNamespace(node_name=entry, custom_action_param=json.dumps(
            self.nodes[entry]["custom_action_param"]))
        self.nodes["每日车辆战利品_赛道"] = {"attach": {"track": "喧闹铁路"}}
        with (patch("runtime_action.find_project_root",return_value=self.outputs["stats_path"].parent),
              patch("ma9_agent.game_client.wake", return_value=dict(status="already_open", message="前台")),
              patch("ma9_agent.daily_loot.Loot.strategy"),
              patch("ma9_agent.mp_entry.reach_multiplayer",return_value=True),
              patch("ma9_agent.mp_workflows.run_all_milestones") as full,
              patch("ma9_agent.navigation.recover_navigation") as nav,
              patch("ma9_agent.daily_loot.run",return_value=True) as loot):
            for status in ("partial","milestone_unverified","stopped"):
                full.return_value = dict(status=status,events=[])
                self.assertFalse(MPAllMilestonesAction().run(self.ctx, argv))
            nav.assert_not_called()
            full.return_value = dict(status="completed",events=[],handoff_blue=12345)
            nav.return_value = False
            self.assertFalse(MPAllMilestonesAction().run(self.ctx, argv))
            loot.assert_not_called()
            nav.return_value = True
            self.assertTrue(MPAllMilestonesAction().run(self.ctx, argv))
            options = loot.call_args.args[-1]
            self.assertEqual((options.rounds,options.track),(-1,"喧闹铁路"))
            self.assertIs(options.coin_run,full.call_args.kwargs["coin_run"])
            self.assertEqual(options.expected_blue,12345)
            full.return_value["status"]="fallback_ready"
            self.assertTrue(MPAllMilestonesAction().run(self.ctx, argv))
            self.assertEqual(loot.call_count,2)

    def test_legacy_loop_entries_stay_bounded_and_ignore_form(self):
        from runtime_action import MPLoopRunAction
        self.ctx.tasker.stopping = False
        from ma9_agent.models import League
        folder = ROOT / "assets/resource/pipeline"
        self.assertEqual(list(folder.glob("multiplayer_loop_*.json")), [])
        nodes = json.loads((folder / "multiplayer_loop.json").read_bytes())
        self.assertEqual(len(nodes), 2)
        self.set_option("多人_运行模式", "实机自动开赛")
        self.set_option("多人_循环方式", "持续运行（挂机容错）")
        for count in (3, 20):
            entry = f"多人循环{count}局_入口"
            self.assertEqual(nodes[entry]["custom_action"], "ma9_mp_loop_run")
            args = nodes[entry]["custom_action_param"]
            argv = SimpleNamespace(node_name=entry, custom_action_param=json.dumps(args))
            with patch("ma9_agent.engine.bridge.run_desktop_mp_classic", return_value=False) as run:
                MPLoopRunAction()._run_locked(self.ctx, argv)
                params = run.call_args.args[2]
                self.assertEqual(params["max_rounds"], count)
                self.assertFalse(params.get("repeat_batches") or params.get("idle_recovery") or params["upload_race_tape_enabled"])
                self.assertEqual(params["allowed_leagues"], (League.SILVER.label, League.GOLD.label, League.PLATINUM.label))
                argv.custom_action_param = json.dumps(dict(args, max_rounds=999))
                self.assertFalse(MPLoopRunAction()._run_locked(self.ctx, argv))
                run.assert_called_once()

    def test_each_idle_choice_and_mixed_empty_pool(self):
        from ma9_agent.mp_workflows import retryable_empty
        for event, cap in ((Event.TRIAL, 6000), (Event.WEEKEND, 3000)):
            for label, limited in (("持续运行（挂机容错）", False), (f"刷满即停（挂机容错，{cap} 分）", True)):
                self.set_option(event.value + "_运行方式", label)
                settings = resolve_series(self.ctx, self.argv(event))
                self.assertTrue(settings.live and settings.repeat)
                self.assertEqual(settings.limit, limited)
        row = dict(event_pages=[[dict(reason="fuel_unverified", fuel=[0, 4], vehicle_id="zero",
                                      required_league="小白")]], event_candidates=0, lobby=dict(league="职业"))
        self.assertTrue(retryable_empty("event_no_available_car", row))
        self.assertFalse(retryable_empty("event_no_recommended_car", row))
        self.assertFalse(retryable_empty("event_no_available_car", {}))
        self.assertTrue(retryable_empty("event_no_available_car", dict(row, mode="mp_weekend", lobby={})))
        self.assertFalse(retryable_empty("event_no_recommended_car", {}))
        self.assertFalse(retryable_empty("stopped_popup_guard", row))

    def test_rotate_before_wait_and_skip_full_on_recheck(self):
        from ma9_agent import mp_workflows as flow
        def result(score, status="stopped_target_reached"):
            return dict(status=status, stats=dict(matches_completed=0, start_operations=0,
                        blue_tokens_latest=12345, milestone_score_latest=score),
                        rounds=[dict(lobby=dict(title="test"))], completed_rounds=0)
        for stop, raced in ((False, False), (True, False), (False, True)):
            steps = []
            self.ctx.tasker.stopping = False
            def wait(delay):
                steps.append(delay)
                self.ctx.tasker.stopping = stop
            def play(_, root, settings, **kw):
                steps.append(settings.event)
                self.assertTrue(kw["rotate"])
                if settings.event == Event.TRIAL:
                    trial = result(6000)
                    if raced:
                        trial["completed_rounds"] = 1
                        trial["stats"].update(matches_completed=1, start_operations=1)
                        trial["rounds"][0].update(start_sent=True, returned=True, result_confirmed=True, settled=True)
                    return trial
                if kw["previous"]:
                    return result(3000)
                unavailable = result(100, flow.EMPTY_EVENT)
                unavailable["rounds"][0].update(mode="mp_weekend", event_candidates=0,
                                                event_pages=[[dict(vehicle_id="empty", reason="fuel_unverified",
                                                                   fuel=[0, 4])]])
                return unavailable
            def classic(*args, **kw):
                self.assertTrue(kw["rotate_on_empty"])
                steps.append("classic")
                return result(34000) if kw["minimum_score"] else result(123, flow.EMPTY_CLASSIC)
            with patch.object(flow, "MilestoneNavigation") as nav, patch.object(flow, "run_series", play), \
                    patch.object(flow, "run_batches", classic), patch("ma9_agent.runtime_config.RuntimeConfig.load"), \
                    patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                nav.return_value.hub.return_value = Event.WEEKEND, Event.TRIAL
                nav.return_value.wallet = (12345, 999999)
                nav.return_value.guard.wait.side_effect = wait
                out = flow.run_all_milestones(self.ctx, self.outputs["stats_path"].parent)
                self.assertEqual(steps, [Event.WEEKEND, Event.TRIAL, "classic"] + ([] if raced else [300])
                                 + ([] if stop else [Event.WEEKEND, "classic"]))
                self.assertEqual(out["status"], "stopped" if stop else "completed")
                self.assertEqual(len(out["events"]), 3)

    def test_repeated_read_failure_rotates_and_daily_falls_back(self):
        from ma9_agent import mp_workflows as flow
        bad = dict(status="event_intro_unverified",completed_rounds=0,
                   stats=dict(start_operations=0,matches_completed=0),
                   rounds=[dict(status="event_intro_unverified",start_attempted=False,start_sent=False)])
        for daily, fallback in ((True,True), (True,False), (False,True)):
            with (patch.object(flow,"MilestoneNavigation") as nav,
                  patch.object(flow,"run_series",return_value=bad) as series,
                  patch.object(flow,"run_batches",return_value=None) as classic,
                  patch("ma9_agent.runtime_config.RuntimeConfig.load"),
                  patch("ma9_agent.navigation.recover_navigation",return_value=True) as recover):
                nav.return_value.hub.return_value=(Event.WEEKEND,Event.TRIAL)
                nav.return_value.wallet=(10,100)
                out=flow.run_all_milestones(self.ctx,self.outputs["stats_path"].parent,daily=daily,fallback=fallback)
                self.assertEqual([c.args[2].event for c in series.call_args_list],[Event.WEEKEND]*2+[Event.TRIAL]*2)
                self.assertEqual(recover.call_count,4)
                self.assertEqual(classic.called,not (daily and fallback))
                self.assertEqual(out["status"],"fallback_ready" if daily and fallback else "stopped")
        for fields in (dict(start_attempted=True),dict(purchase_guard={}),dict(entered=True),dict(popup_outcome={})):
            veto=dict(bad,rounds=[{**bad["rounds"][0],**fields}])
            self.assertIsNone(flow.recoverable_wallet(veto,(10,100)))
        self.assertIsNone(flow.recoverable_wallet(dict(bad,stats=dict(bad["stats"],blue_tokens_latest=9)),(10,100)))

    def test_all_milestone_transitions(self):
        from ma9_agent import mp_workflows as flow

        def result(score, status="stopped_target_reached"):
            return dict(status=status, stats=dict(matches_completed=0, start_operations=0,
                        blue_tokens_latest=12345, milestone_score_latest=score),
                        rounds=[dict(lobby=dict(title="test"))], completed_rounds=0)

        for weekend, case, expected in (
            (False, "full", "completed"), (True, "full", "completed"),
            (True, "empty", "partial"), (False, "risk", "stopped_popup_guard"),
            (True, "unknown", "milestone_unverified"), (False, "lost", "milestone_unverified"),
            (True, "cycle", "event_cycle_changed"), (False, "decrease", "milestone_unverified"),
        ):
            with self.subTest(case=case, weekend=weekend), patch.object(flow, "MilestoneNavigation") as nav, \
                 patch.object(flow, "run_series") as series, patch.object(flow, "run_batches") as classic, \
                 patch("ma9_agent.runtime_config.RuntimeConfig.load"), \
                 patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                events = (Event.WEEKEND, Event.TRIAL) if weekend else (Event.TRIAL,)
                nav.return_value.hub.return_value = events
                nav.return_value.wallet = (12345, 999999)
                if case == "cycle":
                    nav.return_value.hub.side_effect = [events, (Event.TRIAL,)]
                trial = result(6000)
                if case == "empty":
                    trial = result(816, "event_no_available_car")
                    trial["rounds"][0].update(lobby=dict(title="test", league="职业"), event_candidates=0,
                                              event_pages=[[dict(vehicle_id="zero", required_league="小白",
                                                                 reason="fuel_unverified", fuel=[0, 4])]])
                if case == "risk":
                    trial = result(816, "stopped_popup_guard")
                if case == "unknown":
                    trial = result(None)
                if case == "lost":
                    trial["rounds"][0]["start_sent"] = True
                if case == "decrease":
                    trial["stats"]["blue_tokens_latest"] -= 1
                series.side_effect = ([result(3000)] if weekend else []) + [trial]
                if case == "empty":
                    series.side_effect = [result(3000)] + [trial] * 4
                classic.return_value = result(34000)
                out = flow.run_all_milestones(self.ctx, self.outputs["stats_path"].parent)
                self.assertEqual(out["status"], expected)
                self.assertEqual(classic.called, expected in ("completed", "partial"))
                if classic.called:
                    self.assertEqual([c.args[2].event for c in series.call_args_list], list(events) + ([Event.TRIAL] * 3 if case == "empty" else []))
                    if case == "empty":
                        self.assertEqual([c.args[0] for c in nav.return_value.guard.wait.call_args_list], [300, 900, 1800])
                        self.assertEqual(classic.call_count, 1)
                    self.assertTrue(all(c.args[2].limit and c.args[2].repeat and c.args[2].allow_weak
                                        for c in series.call_args_list))
                    self.assertEqual(classic.call_args.kwargs["stop_rule"], "series_full")
                    self.assertFalse(classic.call_args.kwargs["upload_race_tape_enabled"])
                    self.assertEqual(len(out["events"]), len(events) + 1)
