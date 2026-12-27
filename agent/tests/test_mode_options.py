"""Decode real MFA selections without starting a native task, network or device."""
import json
from contextlib import contextmanager
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import build_baseline_package as builder
from ma9_agent.daily_event_options import daily_event_options, daily_loot_options
from ma9_agent.gauntlet_options import resolve_gauntlet_options
from ma9_agent.mp_event_pool import Event
from ma9_agent.mp_options import resolve_mp_loop_params
from ma9_agent.mp_workflows import SeriesSettings, resolve_series
from ma9_agent.ticket_workflows import run_ticket_task


class ClassicOptionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            builder.write_interface(root, builder.build_options())
            builder.copy_pipelines(root)
            ui = builder.read_json(root / "interface.json")
            cls.options = ui["option"]
            cls.task = next(t for t in ui["task"] if t["entry"] == "多人_通用循环入口")
            data = builder.read_json(root / "resource/pipeline/mp_universal.json")
            cls.base = data[cls.task["entry"]]["custom_action_param"]

    def setUp(self):
        self.nodes = {}
        self.allowed = set()
        self.reads = []
        self.ctx = SimpleNamespace(get_node_data=self.read)

    def read(self, key):
        self.assertIn(key, self.allowed, f"read a hidden control: {key}")
        self.reads.append(key)
        return self.nodes.get(key)

    def configure(self, indices, inputs=None):
        # Keep stale data in the backend but mark only this path as visible.
        self.allowed.clear()
        self.reads.clear()
        pending = [key for key in self.task["option"] if key.startswith("多人_")]
        while pending:
            key = pending.pop()
            spec = self.options[key]
            name = key.removeprefix("多人_")
            if "cases" in spec:
                case = spec["cases"][indices.get(name, 0)]
                pending.extend(case.get("option", ()))
                values = case.get("pipeline_override", {})  # Grade submenus only expose child options.
            else:
                item, = spec["inputs"]
                field = item["name"]
                value = (inputs or {}).get(field, {"custom_priority_cars": "ABC, DEF",
                    "dynamic_reward_cars": "E-R9", "upload_race_tape_url": "https://example.invalid/local"
                }.get(field, item["default"]))
                node, = spec["pipeline_override"]
                values = {node: dict(attach={field: value})}
            self.merge(values)
            self.allowed.update(values)

    def merge(self, overrides):
        # Native Resource.override_pipeline merges attach fields in place.
        # Replacing the whole node here would hide stale payment permissions.
        for name, data in overrides.items():
            node = self.nodes.setdefault(name, {"attach": {}})
            if "attach" in data:
                node["attach"].update(data["attach"])
            else:
                self.assertEqual((name, set(data)), ("对决_日常入口", {"timeout"}))
            if "timeout" in data:
                node["timeout"] = data["timeout"]

    def test_cases_clear_every_field_written_by_a_sibling(self):
        for option, spec in self.options.items():
            shapes = {}
            for case in spec.get("cases", ()):
                for node, data in case.get("pipeline_override", {}).items():
                    for field in ("attach", "custom_action_param"):
                        if field not in data:
                            continue
                        keys = set(data[field])
                        self.assertEqual(keys, shapes.setdefault((node, field), keys), (option, case["name"]))

    def test_duel_turning_off_paid_options_replaces_prior_native_overrides(self):
        context = SimpleNamespace(get_node_data=self.nodes.get)
        base = dict(mode="observe_only", allow_ticket_fill=True)
        def pick(key, i):
            self.merge(self.options[key]["cases"][i]["pipeline_override"])
        for key, i in [("擂台运行", 0), ("本轮购票", 1), ("金币换对手", 1), ("顶号处理", 1),
                       ("擂台选车依据", 1)]:
            pick(key, i)
        self.merge({"对决_配置_车库账号": dict(attach=dict(account_label="fixture"))})
        prior = resolve_gauntlet_options(context, base)
        self.assertTrue(prior["defense_only"] and prior["daily_blue_tickets"] and prior["allow_coin_refresh"])
        self.assertEqual(prior["garage_account_label"], "fixture")
        pick("定时下防", 2)
        limited = resolve_gauntlet_options(context, base)
        self.assertFalse(any(limited[k] for k in ("daily_blue_tickets", "allow_coin_refresh",
                                                  "refresh_per_attack", "allow_ticket_fill")))
        for key in ("定时下防", "本轮购票", "金币换对手", "顶号处理", "擂台选车依据"):
            pick(key, 0)
        for i in (2, 3, 1, 0, 1):
            pick("擂台运行", i)
            settings = resolve_gauntlet_options(context, base)
            self.assertEqual((settings["defense_only"], settings["pause_at_three"], settings["finish_at_three"]),
                             (i == 0, i == 2, i == 3))
            self.assertFalse(any(settings[k] for k in ("phone_minutes", "daily_blue_tickets", "allow_coin_refresh",
                                                       "refresh_per_attack", "allow_ticket_fill", "confirmed_only")))
            self.assertNotIn("garage_account_label", settings)
        for node, field, value in [("本轮购票", "daily_blue_tickets", "false"),
                                   ("金币换对手", "daily_coin_refresh_limit", 6),
                                   ("顶号处理", "phone_minutes", True), ("擂台运行", "allow_start_race", 1)]:
            with self.subTest(node=node), patch.dict(self.nodes, {"对决_配置_"+node: {"attach": {field: value}}}):
                with self.assertRaises(ValueError):
                    resolve_gauntlet_options(context, base)

    def test_hold_never_inherits_payment_or_schedule_and_exits_cleanly(self):
        context = SimpleNamespace(get_node_data=self.nodes.get)
        base = dict(mode="observe_only", allow_ticket_fill=True, allow_submit_qualification=True,
                    snipe_submit_now=True, submit_improved_defense=True)
        for key in ("本轮购票", "金币换对手", "顶号处理", "定时下防"):
            self.merge(self.options[key]["cases"][1]["pipeline_override"])
        run = self.options["擂台运行"]["cases"]
        self.merge(run[-1]["pipeline_override"])
        self.merge({"对决_配置_进组时间": {"attach": {"hold_clock": "23:43:37"}}})
        settings = resolve_gauntlet_options(context, base)
        self.assertEqual((settings["mode"], settings["hold_clock"]), ("qualifier_hold", "23:43:37"))
        self.assertTrue(all(settings[k] for k in ("hold_for_sunday", "defense_only", "allow_start_race")))
        self.assertFalse(any(settings[k] for k in ("phone_minutes", "daily_blue_tickets", "allow_coin_refresh",
            "refresh_per_attack", "allow_ticket_fill", "confirmed_only", "allow_submit_qualification",
            "snipe_submit_now", "submit_improved_defense", "prefer_revenge", "pause_at_three", "finish_at_three")))
        for clock in ("23:45:00", "{hold_clock}", "", None):
            self.merge({"对决_配置_进组时间": {"attach": {"hold_clock": clock}}})
            with self.assertRaisesRegex(ValueError, "hold_time_invalid"):
                resolve_gauntlet_options(context, base)
        self.merge(run[1]["pipeline_override"])
        live = resolve_gauntlet_options(context, base)
        self.assertNotIn("hold_clock", live)
        self.assertFalse(live["hold_for_sunday"])
        self.assertTrue(live["allow_submit_qualification"])
        self.assertEqual(self.nodes["对决_日常入口"]["timeout"], 108000000)

    def result(self, **change):
        return resolve_mp_loop_params(self.ctx, json.dumps(dict(self.base, **change)))

    def test_every_active_stop_reward_round_and_car_branch_after_profile_changes(self):
        expected = [(), ("league",), ("rating",), ("milestone",), ("rank",), ("league", "rank"),
                    ("league", "rank"), (), ()]
        for rounds, rule, reward, cars in product(range(3), range(9), range(5), range(4)):
            with self.subTest(rounds=rounds, rule=rule, reward=reward, cars=cars):
                self.configure({"运行模式": 1, "达标停止": rule, "动态奖励": reward, "动态奖励卡位": 4,
                                "选车方案": cars, "循环方式": rounds})
                result = self.result()
                self.assertIs(result["allow_start_race"], True)
                self.assertEqual(len(set(self.reads)), len(self.reads))
                self.assertEqual(bool(result.get("repeat_batches")), rounds != 2)
                self.assertEqual(bool(result.get("idle_recovery")), rounds == 0)
                self.assertEqual(result["max_rounds"], 15 if rounds == 2 else 20)
                self.assertEqual({k for k in result if k.startswith("stop_target_")},
                                 {"stop_target_" + t for t in expected[rule]})
                self.assertEqual("dynamic_reward_cars" in result, reward == 1)
                self.assertEqual("reward_choices" in result, reward == 4)
                self.assertEqual(result["dynamic_reward_slot"], 5 if reward == 3 else 1)
                self.assertEqual("custom_priority_cars" in result, cars == 3)
                self.assertIs(result["upload_race_tape_enabled"], False)

    def test_catalog_reward_profile_keeps_kinds_separate_and_clears_stale_ids(self):
        self.configure({"运行模式": 1, "动态奖励": 4, "优先图纸": 2, "优先图纸_C": 3,
                        "优先车贴": 3, "优先车贴_B": 2})
        self.assertEqual(self.result()["reward_choices"], {
            "blueprint": self.options["多人_优先图纸_C"]["cases"][3]["name"],
            "decal": self.options["多人_优先车贴_B"]["cases"][2]["name"]})
        self.configure({"运行模式": 1, "动态奖励": 0})
        self.assertNotIn("reward_choices", self.result())
        self.configure({"运行模式": 0, "动态奖励": 4})
        self.assertNotIn("reward_choices", self.result())
        self.configure({"运行模式": 1, "动态奖励": 4})
        self.assertEqual(self.result()["reward_choices"], {})

    def test_hidden_live_actions_and_attachment_from_an_unrelated_control(self):
        self.configure({"运行模式": 1, "循环方式": 2, "高级设置": 1, "跑图磁带": 2,
                        "动态奖励": 1, "达标停止": 6, "选车方案": 3})
        live = self.result()
        self.assertTrue(live["upload_race_tape_enabled"])
        self.assertEqual(live["upload_race_tape_url"], "https://example.invalid/local")
        self.configure({"运行模式": 0, "高级设置": 1, "跑图磁带": 2})
        self.nodes["多人_配置_选车方案"]["attach"].update(
            allow_start_race=True, resume_daily=True, max_rounds=999, repeat_batches=True,
            allow_ticket_fill=True, upload_race_tape_enabled=True, stop_rule="target_rank")
        preview = self.result(**live)
        self.assertFalse(preview["allow_start_race"] or preview["upload_race_tape_enabled"])
        self.assertEqual(preview["upload_race_tape_url"], "")
        self.assertNotIn("多人_配置_磁带上传地址", self.reads)
        self.assertEqual((preview["max_rounds"], preview["stop_rule"]), (1, "none"))
        for key in ("resume_daily", "repeat_batches", "allow_ticket_fill", "custom_priority_cars",
                    "dynamic_reward_cars", "stop_target_league", "stop_target_rank"):
            self.assertNotIn(key, preview)
        self.configure({"运行模式": 1})
        self.assertFalse(self.result()["upload_race_tape_enabled"])
        self.assertNotIn("多人_配置_跑图磁带", self.reads)

    def test_numbers_obey_mfa_bounds_and_never_treat_bools_as_counts(self):
        for field, index, low, high in (("max_rounds", 0, 1, 9999), ("stop_target_rating", 2, 100, 9999),
                                        ("stop_target_milestone", 3, 10, 999999),
                                        ("stop_target_rank", 4, 1, 999999)):
            for value in (low, high, str(high), True, low-1, high+1, 3.0, "01", "", None, "{value}"):
                with self.subTest(field=field, value=value):
                    self.configure({"运行模式": 1, "循环方式": 2, "达标停止": index}, {field: value})
                    if type(value) is int and low <= value <= high or value == str(high):
                        self.assertEqual(self.result()[field], int(value))
                    else:
                        with self.assertRaises(ValueError):
                            self.result()

    def test_reject_untyped_and_unsupported_active_controls_before_navigation(self):
        branch = {"运行模式": 1, "高级设置": 1, "跑图磁带": 2, "动态奖励": 3, "达标停止": 1, "选车方案": 3}
        for label, field, wrong in (
                ("运行模式", "mp_form_version", "2"), ("运行模式", "allow_start_race", 1),
                ("运行局数", "max_rounds", 100), ("运行局数", "repeat_batches", "true"),
                ("目标段位", "stop_target_league", "x"), ("达标停止", "stop_rule", ""),
                ("选车方案", "car_selection_mode", True), ("自定义车单", "custom_priority_cars", " ，; "),
                ("动态奖励卡位", "dynamic_reward_slot", 6), ("赛道策略", "allowed_statuses", ["draft"]),
                ("自动TD", "auto_enable_td", "false"), ("异常自愈上限", "max_consecutive_errors", 7),
                ("跑图磁带", "upload_race_tape_enabled", "true"),
                ("磁带上传地址", "upload_race_tape_url", "http://example.invalid")):
            with self.subTest(node=label, field=field):
                self.configure(branch)
                self.nodes["多人_配置_" + label]["attach"][field] = wrong
                with self.assertRaises(ValueError):
                    self.result()
        for raw in ('{"allow_start_race":false,"allow_start_race":true}', '[]', '{"n":NaN}'):
            with self.assertRaises(ValueError):
                resolve_mp_loop_params(None, raw)

    def test_legacy_field_priority_is_bounded_to_its_own_label(self):
        self.nodes.update({"多人_配置_运行模式": {"attach": {"allow_start_race": False}},
                           "多人_配置_运行局数": {"attach": {"max_rounds": 5}},
                           "多人_配置_自定义局数": {"attach": {"max_rounds": 25, "allow_start_race": True}},
                           "多人_配置_跑图磁带": {"attach": {"upload_race_tape_enabled": True}}})
        out = resolve_mp_loop_params(SimpleNamespace(get_node_data=self.nodes.get), "{}")
        self.assertEqual(out["max_rounds"], 25)
        self.assertFalse(out["allow_start_race"] or out["upload_race_tape_enabled"])


class TicketModeTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False), get_node_data=Mock(return_value=None))

    def test_loot_prerequisite_and_restart_are_separate_and_preview_is_inert(self):
        nodes = {}
        self.ctx.get_node_data = nodes.get
        def flags(n):
            opts = daily_loot_options(self.ctx, json.dumps({"rounds": n}))
            return opts.require_milestones, opts.restart_missing
        self.assertEqual(flags(-1), (False, False))
        nodes["每日车辆战利品_开始条件"] = {"attach": {"require_milestones": True}}
        self.assertEqual(flags(-1), (True, False))
        nodes["每日车辆战利品_重启"] = {"attach": {"restart_missing": True}}
        self.assertEqual(flags(1), (True, True))
        self.assertEqual(flags(0), (False, False))
        for invalid in ({"restart_missing": 1}, {"restart_missing": "false"}, {"refill": True}):
            nodes["每日车辆战利品_重启"] = {"attach": invalid}
            with self.assertRaises(ValueError):
                flags(-1)
            self.assertEqual(flags(0), (False, False))
        with self.assertRaises(ValueError):
            daily_loot_options(self.ctx, '{"rounds":1,"restart_missing":true}')

    def test_preview_reads_only_visible_fields_and_never_touches_purchase_nodes(self):
        for kind, control in (("cup", "每日杯赛_范围"), ("hunt", "每日寻车_目标")):
            self.ctx.get_node_data.reset_mock()
            result = daily_event_options(self.ctx, json.dumps({"kind": kind, "rounds": 0}))
            self.ctx.get_node_data.assert_called_once_with(control)
            self.assertFalse(any((result.refill, result.wait_recovery, result.claim_old, result.retry_close)))
        self.ctx.get_node_data.reset_mock()
        self.assertEqual(daily_loot_options(self.ctx, '{"rounds":0}').mode, "preview")
        self.ctx.get_node_data.assert_not_called()
        for raw in ('{"kind":"cup","rounds":0,"rounds":25}', '{"kind":"claim","rounds":0}'):
            with self.assertRaises(ValueError):
                daily_event_options(self.ctx, raw, entry="每日寻车_入口")
        with self.assertRaises(ValueError):
            daily_event_options(self.ctx, '{"kind":"cup","rounds":0,"rounds":25}')
        for raw in ('{"rounds":true}', '{"rounds":-2}', '{"rounds":0,"rounds":-1}', '{"rounds":5,"refill":true}'):
            with self.assertRaises(ValueError):
                daily_loot_options(self.ctx, raw)
        for n in (-1, 1, 3, 5, 10, 20, 50, 100):
            self.assertEqual(daily_loot_options(self.ctx, json.dumps(dict(rounds=n))).rounds, n)

    def test_event_modes_cannot_cross_entry_or_infer_permission_from_unknown_fields(self):
        for args in (("trial", "single", True), (Event.TRIAL, "guess", True), (Event.WEEKEND, "single", 1)):
            with self.assertRaises(ValueError):
                SeriesSettings(*args)
        with self.assertRaises(ValueError):
            resolve_series(self.ctx, SimpleNamespace(node_name="多人_试驾挑战入口",
                custom_action_param='{"event":"周末对决","event":"试驾挑战"}'))
        self.ctx.get_node_data.assert_not_called()

    def test_ticket_actions_use_their_own_runner_and_stop_before_lock_handoff(self):
        for family, entry, raw, mode in [
            ("n74", "赛季_N74入口", {"plan": "preview"}, "inspect"),
            ("daily_events", "每日杯赛_入口", {"kind": "claim", "rounds": 0}, "claim"),
            ("daily_events", "每日寻车_入口", {"kind": "hunt", "rounds": 0}, "preview"),
        ]:
            self.ctx.tasker.stopping = False
            args = SimpleNamespace(node_name=entry, custom_action_param=json.dumps(raw))
            with self.subTest(entry=entry), patch("ma9_agent.engine.bridge.gray_engine_enabled", return_value=False), \
                    patch("ma9_agent." + family + ".run", return_value=True) as run:
                self.assertFalse(run_ticket_task(self.ctx, self.root, args, "wrong_family"))
                run.assert_not_called()
                self.assertTrue(run_ticket_task(self.ctx, self.root, args, family))
                self.assertEqual(run.call_args.args[-1].mode, mode)
                self.assertEqual(run.call_args.args[2].parent, self.root / "debug" / family)
                @contextmanager
                def lock(_):
                    self.ctx.tasker.stopping = True
                    yield
                with patch("ma9_agent.mp_continuation.exclusive", lock):
                    self.assertFalse(run_ticket_task(self.ctx, self.root, args, family))
                    run.assert_called_once()
        self.ctx.tasker.stopping = False
        hunt = SimpleNamespace(node_name="每日寻车_入口", custom_action_param='{"kind":"hunt","rounds":0}')
        with patch("ma9_agent.engine.bridge.run_desktop_daily", return_value=True) as bridged_hunt:
            self.assertTrue(run_ticket_task(self.ctx, self.root, hunt, "daily_events"))
            self.assertEqual(bridged_hunt.call_args.args[-1].mode, "preview")
            with patch("ma9_agent.mp_continuation.exclusive", lock):
                self.assertFalse(run_ticket_task(self.ctx, self.root, hunt, "daily_events"))
            bridged_hunt.assert_called_once()
        # daily_loot defaults to the state-machine engine (bridge.run_desktop_daily) and respects lock handoff
        self.ctx.tasker.stopping = False
        loot_args = SimpleNamespace(node_name="每日车辆战利品_入口", custom_action_param='{"rounds": 0}')
        with patch("ma9_agent.engine.bridge.run_desktop_daily", return_value=True) as bridged_loot:
            self.assertFalse(run_ticket_task(self.ctx, self.root, loot_args, "wrong_family"))
            bridged_loot.assert_not_called()
            self.assertTrue(run_ticket_task(self.ctx, self.root, loot_args, "daily_loot"))
            self.assertEqual(bridged_loot.call_args.args[-1].mode, "preview")
            @contextmanager
            def lock_loot(_):
                self.ctx.tasker.stopping = True
                yield
            with patch("ma9_agent.mp_continuation.exclusive", lock_loot):
                self.assertFalse(run_ticket_task(self.ctx, self.root, loot_args, "daily_loot"))
                bridged_loot.assert_called_once()
        for family, entry, raw in [
            ("special_event", "赛季_特殊赛事入口", {"kind": "special", "plan": "preview"}),
            ("weekend_rampage", "赛季_周末爆冲入口", {"kind": "rampage", "rounds": 0}),
        ]:
            self.ctx.tasker.stopping = False
            args = SimpleNamespace(node_name=entry, custom_action_param=json.dumps(raw))
            with self.subTest(entry=entry), patch("ma9_agent.season_special.run_season_event", return_value=True) as run:
                self.assertFalse(run_ticket_task(self.ctx, self.root, args, "wrong_family"))
                run.assert_not_called()
                self.assertTrue(run_ticket_task(self.ctx, self.root, args, family))
                self.assertEqual(run.call_args.args[-1].mode, "inspect")
                self.assertEqual(run.call_args.args[2].parent, self.root / "debug" / family)

    def test_quick_tasks_get_a_folder_each_while_the_clock_stands_still(self):
        args = SimpleNamespace(node_name="每日车辆战利品_入口", custom_action_param='{"rounds":0}')
        with patch("ma9_agent.engine.bridge.gray_engine_enabled", return_value=False), \
                patch("ma9_agent.daily_loot.run", return_value=True) as run, \
                patch("ma9_agent.ticket_workflows.time.time_ns", return_value=1_766_000_000_000_000_000):
            for _ in range(3):
                self.assertTrue(run_ticket_task(self.ctx, self.root, args, "daily_loot"))
        folders = [call.args[2] for call in run.call_args_list]
        self.assertEqual(sorted((self.root / "debug/daily_loot").iterdir()), folders)      # One each, in order.
        self.assertTrue(all(folder.name.isdigit() for folder in folders))

    def test_a_file_in_place_of_the_log_folder_is_an_error_and_no_endless_search(self):
        (self.root / "debug").mkdir()
        (self.root / "debug/daily_loot").write_text("", encoding="utf8")
        args = SimpleNamespace(node_name="每日车辆战利品_入口", custom_action_param='{"rounds":0}')
        with patch("ma9_agent.daily_loot.run") as run, self.assertRaises(OSError):
            run_ticket_task(self.ctx, self.root, args, "daily_loot")
        run.assert_not_called()

    def test_season_special_and_rampage_options_enforce_bounds_and_isolation(self):
        from ma9_agent.season_special import season_event_options

        nodes = {}
        self.ctx.get_node_data = Mock(side_effect=nodes.get)
        # 1. Rampage preview only reads target car toggle, never purchase or rounds nodes
        out = season_event_options(self.ctx, '{"kind":"rampage","rounds":0}', entry="赛季_周末爆冲入口")
        self.ctx.get_node_data.assert_called_once_with("赛季_周末爆冲_目标")
        self.assertEqual((out.mode, out.rounds, out.refill, out.preview_car), ("inspect", 0, False, True))

        # 2. Rampage 'available' ignores stale purchase/car/rounds nodes completely
        self.ctx.get_node_data.reset_mock()
        nodes.update({
            "赛季_周末爆冲_补票": {"attach": {"refill": True}},
            "赛季_周末爆冲_局数": {"attach": {"rounds": 30}},
            "赛季_周末爆冲_目标": {"attach": {"pin": True}},
        })
        avail = season_event_options(self.ctx, '{"kind":"rampage","rounds":"available"}', entry="赛季_周末爆冲入口")
        self.ctx.get_node_data.assert_not_called()
        self.assertEqual((avail.mode, avail.rounds, avail.refill, avail.car), ("race", 15, False, None))

        # 3. Rampage 'configured' validates custom rounds 1..30 and car model
        nodes.update({
            "赛季_周末爆冲_局数": {"attach": {"rounds": "custom"}},
            "赛季_周末爆冲_自定义局数": {"attach": {"rounds": 15}},
            "赛季_周末爆冲_指定车型": {"attach": {"model": "Mazda RX-7 Spirit R"}},
        })
        live = season_event_options(self.ctx, '{"kind":"rampage","rounds":"configured"}', entry="赛季_周末爆冲入口")
        self.assertEqual((live.mode, live.rounds, live.refill, live.car), ("race", 15, True, "Mazda RX-7 Spirit R"))
        for bad_rounds in (0, 31, True, "15"):
            nodes["赛季_周末爆冲_自定义局数"] = {"attach": {"rounds": bad_rounds}}
            with self.assertRaises(ValueError):
                season_event_options(self.ctx, '{"kind":"rampage","rounds":"configured"}', entry="赛季_周末爆冲入口")

        # 4. Special event plans and stage pinning 1..25
        nodes.clear()
        se_wait = season_event_options(self.ctx, '{"kind":"special","plan":"wait"}', entry="赛季_特殊赛事入口")
        self.assertEqual((se_wait.mode, se_wait.auto, se_wait.wait_minutes, se_wait.refill), ("race", True, 60, False))
        nodes.update({
            "赛季_特殊赛事_阶段": {"attach": {"pin_stage": True}},
            "赛季_特殊赛事_指定阶段": {"attach": {"stage": 2}},
            "赛季_特殊赛事_目标": {"attach": {"pin": True}},
            "赛季_特殊赛事_指定车型": {"attach": {"model": "Nissan Skyline GT-R R34"}},
        })
        se_pin = season_event_options(self.ctx, '{"kind":"special","plan":"once"}', entry="赛季_特殊赛事入口")
        self.assertEqual((se_pin.stage, se_pin.auto, se_pin.refill, se_pin.refill_limit, se_pin.car),
                         (2, False, True, 1, "Nissan Skyline GT-R R34"))
        for bad_stage in (0, 26, True, "2"):
            nodes["赛季_特殊赛事_指定阶段"] = {"attach": {"stage": bad_stage}}
            with self.assertRaises(ValueError):
                season_event_options(self.ctx, '{"kind":"special","plan":"available"}', entry="赛季_特殊赛事入口")
        with self.assertRaises(ValueError):
            season_event_options(self.ctx, '{"kind":"special","plan":"preview"}', entry="赛季_周末爆冲入口")

    def test_daily_condition_treasure_and_free_rewards_options_and_routing(self):
        from ma9_agent.daily_condition_event import daily_condition_options
        from ma9_agent.free_rewards import free_rewards_options
        from ma9_agent.treasure_hunt import treasure_hunt_options

        nodes = {}
        self.ctx.get_node_data = Mock(side_effect=nodes.get)
        dc_prev = daily_condition_options(self.ctx, '{"rounds":0}', entry="每日条件_入口")
        self.assertEqual((dc_prev.mode, dc_prev.rounds, dc_prev.refill, dc_prev.event_keyword), ("inspect", 0, False, None))

        self.ctx.get_node_data.reset_mock()
        nodes.update({
            "每日条件_补票": {"attach": {"refill": True}},
            "每日条件_局数": {"attach": {"rounds": 60}},
            "每日条件_目标": {"attach": {"pin": True}},
        })
        dc_avail = daily_condition_options(self.ctx, '{"rounds":"available"}', entry="每日条件_入口")
        self.ctx.get_node_data.assert_not_called()
        self.assertEqual((dc_avail.mode, dc_avail.rounds, dc_avail.refill, dc_avail.event_keyword), ("race", 20, False, None))

        nodes["每日条件_关键词"] = {"attach": {"keyword": "冬至庆典"}}
        dc_cfg = daily_condition_options(self.ctx, '{"rounds":"configured"}', entry="每日条件_入口")
        self.assertEqual((dc_cfg.mode, dc_cfg.rounds, dc_cfg.refill, dc_cfg.event_keyword), ("race", 60, True, "冬至庆典"))

        th = treasure_hunt_options(self.ctx, '{"mode":"run"}', entry="赛季_狂飙寻宝入口")
        self.assertEqual((th.mode, th.daily_toss_target, th.claim_shop_free), ("run", 3, True))
        fr = free_rewards_options(self.ctx, '{"mode":"claim"}', entry="通用_免费福利入口")
        self.assertEqual(fr.mode, "claim")

        with self.assertRaises(ValueError):
            daily_condition_options(self.ctx, '{"rounds":0}', entry="赛季_狂飙寻宝入口")
        with self.assertRaises(ValueError):
            treasure_hunt_options(self.ctx, '{"mode":"unknown"}', entry="赛季_狂飙寻宝入口")
        with self.assertRaises(ValueError):
            free_rewards_options(self.ctx, '{"mode":"buy"}', entry="通用_免费福利入口")

    def test_misrouted_or_duplicate_parameters_never_start_an_event(self):
        with patch("ma9_agent.daily_events.run") as run:
            for raw in ('{"kind":"hunt","rounds":3}', '{"kind":"cup","rounds":0,"rounds":5}'):
                args = SimpleNamespace(node_name="每日杯赛_入口", custom_action_param=raw)
                self.assertFalse(run_ticket_task(self.ctx, self.root, args, "daily_events"))
            run.assert_not_called()
            self.ctx.get_node_data.assert_not_called()

    def test_basic_cycle_formal_mfa_options_and_loot_ten_rounds(self):
        from ma9_agent.basic_cycle import resolve_basic_cycle_options

        with TemporaryDirectory() as directory:
            root = Path(directory)
            builder.write_interface(root, builder.build_options())
            ui = builder.read_json(root / "interface.json")

        # 1. Verify daily_loot 10-race option decodes cleanly from MFA case index 2
        self.assertEqual(ui["version"], "v0.5.76-gui")
        self.assertEqual(ui["option"]["三项轮转顶号"]["default_case"], "等 30 分钟")
        loot_cases = ui["option"]["战利品模式"]["cases"]
        self.assertEqual([c["name"] for c in loot_cases], ["预演（不发车）", "持续运行", "10 局"])
        ten_raw = json.dumps(loot_cases[2]["pipeline_override"]["每日车辆战利品_入口"]["custom_action_param"])
        nodes = {
            "每日车辆战利品_赛道": {"attach": {"track": ""}},
            "每日车辆战利品_开始条件": {"attach": {"require_milestones": False}},
            "每日车辆战利品_重启": {"attach": {"restart_missing": False}},
        }
        ctx = SimpleNamespace(get_node_data=nodes.get)
        decoded_loot = daily_loot_options(ctx, ten_raw)
        self.assertEqual((decoded_loot.mode, decoded_loot.rounds), ("race", 10))

        # 2. Verify all formal MFA 三项轮转 cases decode without inheriting historical overrides
        mode_cases = ui["option"]["三项轮转模式"]["cases"]
        policy_cases = ui["option"]["三项轮转顶号"]["cases"]
        scopes = ui["option"]["三项轮转范围"]
        self.assertEqual(scopes["default_case"], "全三项")
        self.assertEqual([x["name"] for x in scopes["cases"]], ["全三项", "跳过多人上", "跳过多人中", "仅战利品"])
        expected_modes = [
            ("预演（不发车）", "check", None),
            ("常规一轮", "once", None),
            ("满 10 局停", "regular", 10),
            ("常规 2 小时", "regular", None),
            ("常规 8 小时", "night", None),
        ]
        for case, (name, exp_kind, exp_target) in zip(mode_cases, expected_modes, strict=True):
            self.assertEqual(case["name"], name)
            for p_case in policy_cases:
                cfg_nodes = {}
                cfg_nodes.update(case["pipeline_override"])
                cfg_nodes.update(p_case["pipeline_override"])
                ctx = SimpleNamespace(get_node_data=cfg_nodes.get)
                for scope, expected in zip(scopes["cases"], ("all","skip_classic","skip_trial","loot_only"), strict=True):
                    cfg_nodes.update(scope["pipeline_override"])
                    cfg = resolve_basic_cycle_options(ctx, '{"entry":"basic_cycle"}')
                    self.assertEqual(cfg.scope, expected)
                    self.assertEqual(cfg.kind, exp_kind)
                    self.assertEqual(cfg.target_races, exp_target)
                    self.assertEqual(cfg.policy, p_case["pipeline_override"]["三项轮转_配置_顶号"]["attach"]["policy"])
        for bad in (None, {}, {"scope": "all", "historical": True}, {"scope": ["classic"]}, {"scope": "test"}):
            cfg_nodes["三项轮转_配置_范围"] = None if bad is None else {"attach": bad}
            with self.assertRaisesRegex(ValueError, "轮转范围"):
                resolve_basic_cycle_options(ctx, '{"entry":"basic_cycle"}')

        # 3. Historical full-score overrides, invalid target_races, and wrong entry must be rejected
        for bad_mode in (
            {"kind": "test", "target_races": None},
            {"kind": "preview", "target_races": None},
            {"kind": "check", "target_races": 10},
            {"kind": "regular", "target_races": 0},
            {"kind": "regular", "target_races": 101},
        ):
            bad_nodes = {
                "三项轮转_配置_模式": {"attach": bad_mode},
                "三项轮转_配置_范围": {"attach": {"scope": "all"}},
                "三项轮转_配置_顶号": {"attach": {"policy": "stop"}},
            }
            with self.assertRaises(ValueError):
                resolve_basic_cycle_options(SimpleNamespace(get_node_data=bad_nodes.get), '{"entry":"basic_cycle"}')
        with self.assertRaises(ValueError):
            resolve_basic_cycle_options(
                SimpleNamespace(
                    get_node_data={
                        "三项轮转_配置_模式": {"attach": {"kind": "check", "target_races": None}},
                        "三项轮转_配置_范围": {"attach": {"scope": "all"}},
                        "三项轮转_配置_顶号": {"attach": {"policy": "immediate"}},
                    }.get
                ),
                '{"entry":"basic_cycle"}',
            )
