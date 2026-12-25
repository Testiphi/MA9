"""Small offline contracts for MFA labels, player-facing text and stop diagnostics."""
import ast
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "agent", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from ma9_agent import player_workflow as player
from tools import build_baseline_package as builder


def read(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


def interface_contract(ui):
    # Keep order explicit. MFA persists the selected dropdown index as well as names.
    return {
        "tasks": [(t["name"], t["entry"], t.get("option", [])) for t in ui["task"]],
        "options": [(key, opt.get("default_case"),
                     [(c["name"], c.get("option", [])) for c in opt.get("cases", [])],
                     [i["name"] for i in opt.get("inputs", [])])
                    for key, opt in ui["option"].items()],
        "presets": [(p["name"], [(t["name"], t.get("enabled")) for t in p["task"]]) for p in ui["preset"]],
    }


class PlayerInterfaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            builder.write_interface(root, builder.build_options())
            cls.ui = builder.read_json(root / "interface.json")
        cls.labels = {entry.get("label", entry["name"]) for group in ("resource", "controller", "task", "preset")
                      for entry in cls.ui[group]}
        for key, value in cls.ui["option"].items():
            cls.labels.add(value.get("label", key))
            cls.labels.update(case.get("label", case["name"]) for case in value.get("cases", []))

    def test_legacy_mfa_task_keys_option_order_and_case_indices(self):
        legacy = deepcopy(self.ui)
        by_entry = {t["entry"]: t for t in legacy["task"]}
        special_task = by_entry["赛季_特殊赛事入口"]
        rampage_task = by_entry["赛季_周末爆冲入口"]
        dc_task = by_entry["每日条件_入口"]
        th_task = by_entry["赛季_狂飙寻宝入口"]
        free_task = by_entry["通用_免费福利入口"]
        routine_task = by_entry["通用_日常收尾入口"]
        push_test_task = by_entry["通用_推送测试入口"]
        cycle_task = by_entry["多人_三项轮转入口"]
        milestones_task = by_entry["多人_全部刷满入口"]
        self.assertEqual(milestones_task["label"], "里程碑刷满")
        legacy["task"] = [
            t for t in legacy["task"]
            if t["entry"] not in {
                "赛季_特殊赛事入口",
                "赛季_周末爆冲入口",
                "每日条件_入口",
                "赛季_狂飙寻宝入口",
                "通用_免费福利入口",
                "通用_日常收尾入口",
                "通用_推送测试入口",
                "多人_三项轮转入口",
            }
        ]
        self.assertEqual((special_task["name"], special_task["entry"], special_task["label"], special_task["option"]),
                         ("特殊赛事", "赛季_特殊赛事入口", "特殊赛事",
                          ["特殊赛事模式", "特殊赛事目标", "特殊赛事阶段", "通用补划"]))
        self.assertEqual((rampage_task["name"], rampage_task["entry"], rampage_task["label"], rampage_task["option"]),
                         ("周末爆冲", "赛季_周末爆冲入口", "周末爆冲（赛季）", ["周末爆冲模式", "通用补划"]))
        self.assertEqual((dc_task["name"], dc_task["entry"], dc_task["label"], dc_task["option"]),
                         ("每日条件赛事", "每日条件_入口", "条件赛事", ["条件赛事模式", "通用补划"]))
        self.assertEqual((th_task["name"], th_task["entry"], th_task["label"], th_task["option"]),
                         ("狂飙寻宝", "赛季_狂飙寻宝入口", "狂飙寻宝", ["狂飙寻宝模式"]))
        self.assertEqual((free_task["name"], free_task["entry"], free_task["label"], free_task["option"]),
                         ("免费福利", "通用_免费福利入口", "免费福利", ["免费福利模式", "挂机推送"]))
        self.assertEqual((routine_task["name"], routine_task["entry"], routine_task["label"], routine_task["option"]),
                         ("日常收尾", "通用_日常收尾入口", "日常收尾", ["日常收尾内容", "挂机推送"]))
        self.assertEqual((push_test_task["name"], push_test_task["entry"], push_test_task["label"], push_test_task["option"]),
                         ("推送测试", "通用_推送测试入口", "推送测试", ["挂机推送"]))
        self.assertEqual((cycle_task["name"], cycle_task["entry"], cycle_task["label"], cycle_task["option"]),
                         ("三项轮转", "多人_三项轮转入口", "三项轮转", ["三项轮转模式", "三项轮转顶号", "三项轮转范围", "通用补划"]))
        self.assertEqual([p["label"] for p in legacy["preset"]], [
            "首次预演（不发车）", "每日车辆战利品", "多人挂机 · 上/中",
            "一键持续运行", "三项轮转", "自定义", "车库扫描",
            "免费福利", "日常收尾", "特殊赛事", "周末爆冲（赛季）",
            "条件赛事", "狂飙寻宝", "推送测试",
        ])
        ch_cases = legacy["option"]["游戏渠道"]["cases"]
        self.assertEqual(
            [c["name"] for c in ch_cases],
            [
                "自动", "华为", "九游", "OPPO", "TapTap", "小米",
                "Vivo", "九游官包", "应用宝", "4399", "TapTap官包",
                "B服官包", "B服共存",
            ],
        )
        del ch_cases[6:]
        first_preview = legacy["preset"][0]
        self.assertEqual(
            [(t["name"], t["enabled"]) for t in first_preview["task"]],
            [("开始唤醒", True), ("经典多人模式（全 9 段位自动循环）", True)],
        )
        self.assertEqual(first_preview["task"][1]["option"]["多人_运行模式"], "仅选车预演")
        preset_by_label = {p["label"]: p for p in legacy["preset"]}
        n74_task = by_entry["赛季_N74入口"]
        n74_legacy_preset = {
            "name": "N74称霸",
            "label": "N74称霸",
            "description": n74_task["description"],
            "task": [{"name": n74_task["name"], "enabled": True, "option": {
                "特赛模式": "预演（不发车）",
                "特赛车型范围": "全部车辆（默认）",
                "通用补划": "Yes",
            }}],
        }
        legacy["preset"] = [
            preset_by_label["一键持续运行"],
            preset_by_label["自定义"],
            preset_by_label["车库扫描"],
            n74_legacy_preset,
        ]
        for queue_preset in legacy["preset"][:2]:
            queue_preset["task"] = [
                t for t in queue_preset["task"]
                if t["name"] not in ("免费福利", "每日条件赛事", "日常收尾")
            ]
        cycle_mode = legacy["option"].pop("三项轮转模式")
        cycle_policy = legacy["option"].pop("三项轮转顶号")
        scope = legacy["option"].pop("三项轮转范围")
        self.assertEqual(scope["default_case"], "全三项")
        catalog = legacy["option"]["多人_动态奖励"]["cases"].pop()
        self.assertEqual(catalog["name"], "按车辆昵称")
        fields = ["多人_优先图纸", "多人_优先车贴"]
        self.assertEqual(catalog["option"], fields)
        self.assertNotIn("option", cycle_mode["cases"][0])
        for case in cycle_mode["cases"][1:]:
            self.assertEqual(case["option"], fields)
        vehicles = {v["id"]: v for v in json.loads(read("data/generated/vehicle_catalog.json"))["vehicles"]}
        appended = []
        for field in fields:
            top = legacy["option"].pop(field)
            appended.append(field)
            self.assertEqual(top["default_case"], "自动")
            node = field.replace("多人_", "多人_配置_")
            self.assertEqual(top["cases"][0]["pipeline_override"][node]["attach"], {"car": ""})
            seen = set()
            for group in top["cases"][1:]:
                key, = group["option"]
                appended.append(key)
                menu = legacy["option"].pop(key)
                self.assertEqual(menu["default_case"], "自动")
                for case in menu["cases"][1:]:
                    car_id = case["name"]
                    car = vehicles[car_id]
                    self.assertEqual(group["name"], car["class"] + " 级")
                    self.assertIn(car["title"], case["label"])
                    self.assertEqual(case["pipeline_override"][node]["attach"], {"car": car_id})
                    self.assertNotIn(car_id, seen)
                    seen.add(car_id)
            self.assertEqual(seen, set(vehicles))
        appended.append("三项轮转范围")
        self.assertEqual(list(self.ui["option"])[-len(appended):], appended)
        self.assertEqual((cycle_mode["label"], cycle_mode["default_case"]), ("轮转方式", "预演（不发车）"))
        self.assertEqual(
            [c["name"] for c in cycle_mode["cases"]],
            ["预演（不发车）", "常规一轮", "满 10 局停", "常规 2 小时", "常规 8 小时"],
        )
        self.assertEqual(
            [c["pipeline_override"]["三项轮转_配置_模式"]["attach"] for c in cycle_mode["cases"]],
            [
                {"kind": "check", "target_races": None},
                {"kind": "once", "target_races": None},
                {"kind": "regular", "target_races": 10},
                {"kind": "regular", "target_races": None},
                {"kind": "night", "target_races": None},
            ],
        )
        self.assertEqual((cycle_policy["label"], cycle_policy["default_case"]), ("顶号处理", "等 30 分钟"))
        self.assertEqual(cycle_policy["cases"][0]["label"], "不顶")
        self.assertEqual([c["name"] for c in cycle_policy["cases"]], ["不顶（默认）", "等 30 分钟", "等 60 分钟"])
        loot_ten = legacy["option"]["战利品模式"]["cases"].pop()
        self.assertEqual(loot_ten["name"], "10 局")
        self.assertEqual(
            loot_ten["pipeline_override"],
            {"每日车辆战利品_入口": {"custom_action_param": {"rounds": 10}}},
        )
        for added_opt in (
            "特殊赛事模式", "特殊赛事目标", "特殊赛事指定车型", "特殊赛事阶段", "特殊赛事指定阶段",
            "周末爆冲模式", "周末爆冲目标", "周末爆冲指定车型", "周末爆冲场数", "周末爆冲自定义场数", "周末爆冲补票",
            "条件赛事模式", "条件赛事目标", "条件赛事关键词", "条件赛事场数", "条件赛事补票",
            "狂飙寻宝模式", "免费福利模式",
            "日常收尾内容", "挂机推送", "推送地址", "简报间隔",
        ):
            self.assertIn(added_opt, legacy["option"])
            legacy["option"].pop(added_opt)
        goal = legacy["option"]["多人_达标停止"]["cases"].pop()
        self.assertEqual((goal["name"], goal["option"]), ("满分且达到目标段位", ["多人_目标段位"]))
        loot = next(t for t in legacy["task"] if t["entry"] == "每日车辆战利品_入口")
        self.assertEqual(loot["option"][-2:], ["战利品开始条件", "战利品重启"])
        del loot["option"][-2:]
        gate = legacy["option"].pop("战利品开始条件")
        restart = legacy["option"].pop("战利品重启")
        self.assertEqual((gate["label"], gate["default_case"]), ("开始条件", "直接开始（默认）"))
        self.assertEqual([c["name"] for c in gate["cases"]], ["直接开始（默认）", "多人里程碑刷满后"])
        self.assertEqual((restart["label"], restart["default_case"]), ("找不到赛事时重启游戏", "No"))
        self.assertEqual([c["name"] for c in restart["cases"]], ["No", "Yes"])
        duel = next(t for t in legacy["task"] if t["entry"] == "对决_日常入口")
        run = legacy["option"]["擂台运行"]
        hold = run["cases"].pop()
        self.assertEqual((hold["name"], hold["option"]), ("卡擂台（周日进组）", ["擂台进组时间"]))
        self.assertEqual(run["default_case"], "实战（下防和进攻）")
        clock = legacy["option"].pop("擂台进组时间")
        self.assertEqual(clock["label"], "进组时间（北京时间）")
        self.assertEqual(clock["description"],
                         "提前打完五场资格赛，保留成绩。周日按设定时间提交，进组后停止。不进攻、不刷新、不购票。停止任务会取消等待。")
        field, = clock["inputs"]
        self.assertEqual((field["name"], field["default"]), ("hold_clock", "23:44:00"))
        self.assertEqual(field["pattern_msg"], "可设 23:43:00 至 23:44:59。错过提交时间不补点。")
        for case in [*run["cases"], hold]:
            node = case["pipeline_override"]["对决_日常入口"]
            self.assertEqual(node["timeout"], 691200000 if case is hold else 108000000)
        self.assertEqual(duel["option"].pop(), "擂台选车依据")
        source = legacy["option"].pop("擂台选车依据")
        account = legacy["option"].pop("擂台车库账号")
        self.assertEqual(source["label"], "选车依据")
        self.assertEqual(source["default_case"], "原车库（默认）")
        self.assertEqual([(c["name"], c.get("option")) for c in source["cases"]],
                         [("原车库（默认）", None), ("指定账号的最近扫描", ["擂台车库账号"])])
        self.assertEqual(account["label"], "账号标签")
        self.assertEqual(account["description"], "只读取该标签最近一次扫描。未导出则停止，选车时再核对实车。")
        self.assertEqual([(i["name"], i["default"]) for i in account["inputs"]], [("account_label", "")])
        garage = next(t for t in legacy["task"] if t["entry"] == "用户车库_自动扫描识别并导出")
        self.assertEqual(garage["option"], ["用户车库扫描账号", "用户车库扫描方式"])
        option = legacy["option"].pop(garage["option"].pop())
        self.assertEqual((option["label"], option["default_case"]), ("扫描方式", "快速扫描（默认）"))
        self.assertEqual(option["description"],
                         "快速扫描只读车辆列表。深度扫描遇到星级被遮挡的车辆时，会尝试进入详情页补读，耗时更长。不会升级、升星或消费。")
        self.assertEqual([c["name"] for c in option["cases"]], ["快速扫描（默认）", "深度扫描"])
        for i, case in enumerate(option["cases"]):
            self.assertEqual(case["pipeline_override"], {"用户车库_扫描方式": {"attach": {"deep_scan": bool(i)}}})
        self.assertIs(builder.USER_GARAGE_PIPELINE["用户车库_扫描方式"]["attach"]["deep_scan"], False)
        contract = json.dumps(interface_contract(legacy), ensure_ascii=False, separators=(",", ":"))
        # Snapshot taken before the approved copy edits. Deliberately excludes display names.
        self.assertEqual(hashlib.sha256(contract.encode()).hexdigest(),
                         "774429f546f681a5da7ed2cbe5dc45a5426fccd425e7ebf47eed8e5e0872e1bc")

    def test_issue_templates_and_development_interface(self):
        templates = sorted((ROOT / ".github/ISSUE_TEMPLATE").glob("*.yaml"))
        self.assertTrue(templates)
        for path in templates:
            self.assertNotIn("MXX", path.read_text(encoding="utf-8"), path.name)
        self.assertNotRegex(read("assets/interface.json"), r"\bMyTask[1-3]\b")

    def test_setup_wizard_uses_visible_interface_and_editor_buttons(self):
        html = read("tools/mp_car_planner.html")
        steps = json.loads(re.search(r"const steps\s*=\s*(\[.*?\]);", html, re.S)[1])
        quoted = set(re.findall("「([^」]+)」", " ".join(value for step in steps for value in step)))
        editor = {"稍后继续", "读取 MA9", "写入 MA9", "导出车单 ↓"}
        self.assertTrue(editor <= quoted)
        self.assertTrue(editor <= set(re.findall(r"<button\b[^>]*>([^<]+)</button>", html)))
        self.assertTrue({"默认", "安卓端", "自定义", "多人上", "仅选车预演"} <= quoted)
        self.assertFalse(quoted - editor - self.labels, quoted - editor - self.labels)

    def test_player_guides_match_generated_names_and_menu_paths(self):
        guides = {
            "README.md": ("默认", "安卓端", "自定义", "多人上", "仅选车预演", "一键持续运行", "车库扫描"),
            "README.zh-CN.md": ("选车方案", "非红币最左 · 全红取最高", "按车辆昵称", "补充滑动", "通用智能驾驶", "账号冲突",
                               "特赛 · 票券预算", "自动推进 · 现有票", "现有票 · 等回油最多 60 分钟"),
            "docs/guide/gauntlet.md": ("资格赛进组", "自动进组（默认）", "下防（进组即停）", "实战（下防和进攻）",
                                       "金币刷新", "每日购票", "领取周末奖励", "卡擂台（周日进组）", "进组时间（北京时间）"),
            "docs/guide/all-milestones.md": ("里程碑刷满", "多人上", "试驾挑战（多人中）", "周末对决（多人右）",
                                            "停止条件 · 里程碑或限段", "目标段位"),
            "docs/ma9-car-slots.md": ("选车方式", "自动识别（默认）", "自定义数字顺位", "选车顺位",
                                      "使用本机顺位文件", "车辆战利品"),
            "docs/ma9-n74-20261216.md": ("N74称霸", "特赛 · 票券预算", "预演（不发车）", "现有票 · 等回油最多 60 分钟",
                                          "最多补满 1 次（≤50 蓝币）", "最多补满 5 次（≤250 蓝币）"),
        }
        for doc, names in guides.items():
            with self.subTest(doc=doc):
                body = read(doc)
                for name in names:
                    self.assertIn(name, self.labels)
                    self.assertTrue(name in body, f"{doc} 没有引用 {name}")
        paths = re.findall(r"\*\*(自定义 → [^*\n]+)\*\*", read("README.md"))
        paths.extend(re.findall(r"「(多人上 → [^」]+)」", read("README.zh-CN.md")))
        self.assertGreaterEqual(len(paths), 5)
        for path in paths:
            names = set(re.split(" → | / ", path)) - {"添加任务"}
            self.assertFalse(names - self.labels, f"{path} 中的 {names - self.labels} 与分发界面不符")

    def test_framework_retention_cannot_target_debug_root(self):
        for name, folder in (("ma9_baseline_main", "baseline"), ("global_garage_probe_main", "garage-probe"),
                             ("main", "development")):
            with self.subTest(entry=name):
                tree = ast.parse(read(f"agent/{name}.py"))
                calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                         and getattr(node.func, "attr", None) == "set_log_dir"]
                self.assertEqual([ast.unparse(c.args[0]) for c in calls], ["str(framework_logs)"])
                paths = [ast.unparse(node.value) for node in ast.walk(tree) if isinstance(node, ast.Assign)
                         and any(getattr(t, "id", None) == "framework_logs" for t in node.targets)]
                self.assertEqual(len(paths), 1)
                self.assertTrue(paths[0].endswith(f"/ 'maafw' / '{folder}'"), paths)


class StopDisplayTest(unittest.TestCase):
    def test_season_gate_and_ticket_end_are_normal_stops(self):
        from ma9_agent import n74
        token = player.current.set(dict(task="N74称霸"))
        try:
            for gate, tickets, expected in (((12, 200), False, "阶段 12 还差 12 个条件"),
                                             (None, True, "活动票不足，进度已保存"), (None, False, "本轮可用阶段已检查")):
                season = SimpleNamespace(play=lambda: None, n=0, gate=gate, no_tickets=tickets, done=188,
                                         required=None, racing=True, remaining=1)
                with (patch.object(n74, "Season", return_value=season),
                      patch("ma9_agent.mp_runtime._emit_mp_gui_log") as emit):
                    self.assertTrue(n74.run(None, None, None, SimpleNamespace(rounds=2)))
                    line = emit.call_args.args[1]
                    level = "正常停止" if gate or tickets else "完成"
                    self.assertEqual(line, f"[{level}] [N74称霸] {expected} · 本次结算 1 场")
        finally:
            player.current.reset(token)

    def test_all_registered_reasons_have_chinese_explanations(self):
        required = {"stop_no_tickets", "stop_daily_done", "stop_saved_tickets", "attack_lineup:edge_changed",
                    "attack_lineup:fingerprint_changed", "passive_screen:blueprint_reveal", "reward_changed",
                    "season_mp_showdown_mismatch", "nav_balance_decreased",
                    "unexpected_purchase_prompt_during_settle", "unexpected_purchase_prompt_in_treasure",
                    "insufficient_random_coins", "webhook_send_failed",
                    "opponent_profile_unverified", "qualification_restart_cost_or_progress_unverified",
                    "unknown_max_rank", "rating_unverified", "daily_gloves_target_reached", "account_conflict"}
        self.assertTrue(required <= player.STOP_MESSAGES.keys())
        for code, (level, message) in player.STOP_MESSAGES.items():
            with self.subTest(code=code):
                self.assertIn(level, {"完成", "正常停止", "出现异常"})
                self.assertRegex(message, r"[\u4e00-\u9fff]")
                reason = code + ":22/22" if "{count}" in message else code
                self.assertEqual(player.stop_message(reason), (level, message.format(count=22)))
                self.assertNotIn(code, player.gui_stop("擂台", reason))

    def test_season_special_and_rampage_terminal_lines_and_stop_codes(self):
        from ma9_agent import season_special

        token = player.current.set(dict(task="特殊赛事"))
        try:
            for date_stage, tickets, expected, lvl in (
                (3, False, "阶段 3 未到开放时间", "正常停止"),
                (None, True, "活动票不足，进度已保存", "正常停止"),
                (None, False, "本轮可用阶段已检查", "完成"),
            ):
                stub = SimpleNamespace(
                    play=lambda: None, n=0, gate=None, no_tickets=tickets, done=12,
                    required=None, date_locked_stage=date_stage, racing=True, remaining=0,
                    mode_label="特殊赛事",
                )
                with (patch.object(season_special, "SpecialEventSession", return_value=stub),
                      patch("ma9_agent.mp_runtime._emit_mp_gui_log") as emit):
                    self.assertTrue(season_special.run_season_event(
                        None, None, None, SimpleNamespace(kind="special", rounds=6)))
                    self.assertEqual(emit.call_args.args[1], f"[{lvl}] [特殊赛事] {expected} · 本次结算 6 场")

            wr = SimpleNamespace(
                play=lambda: None, n=0, gate=None, no_tickets=False, done=4,
                required=None, racing=True, remaining=0, mode_label="周末爆冲",
            )
            with (patch.object(season_special, "WeekendRampageSession", return_value=wr),
                  patch("ma9_agent.mp_runtime._emit_mp_gui_log") as emit):
                self.assertTrue(season_special.run_season_event(
                    None, None, None, SimpleNamespace(kind="rampage", rounds=2)))
                self.assertEqual(emit.call_args.args[1],
                                 "[完成] [周末爆冲（赛季）] 本轮条件已检查 · 本次结算 2 场")
        finally:
            player.current.reset(token)

        self.assertEqual(
            player.gui_stop("周末爆冲", "season_mp_showdown_mismatch: 周末对决"),
            "[出现异常] [周末爆冲（赛季）] 当前为多人周末对决，未进入周末爆冲",
        )
        self.assertIn("周末爆冲位于赛季赛事", player._stop_advice("season_mp_showdown_mismatch"))
        self.assertEqual(
            player.gui_stop("擂台", "attack_lineup:fingerprint_changed"),
            "[出现异常] [擂台] 选车列表画面未稳定，已停止选车",
        )
        self.assertEqual(
            player.gui_stop("擂台", "passive_screen:blueprint_reveal"),
            "[出现异常] [擂台] 停留在奖励展示页，已暂停操作",
        )
        self.assertEqual(
            player.gui_stop("擂台", "reward_changed"),
            "[出现异常] [擂台] 奖励页按钮已变化，未继续点击",
        )

    def test_wrapped_codes_and_levels(self):
        for reason, prefix in (("stop_no_tickets tickets_exhausted_0/5_never_buy_tickets", "正常停止"),
                               ("stop_daily_done daily_gloves_target_reached:22/22", "完成"),
                               ("selection_failed:rating_unverified", "出现异常"),
                               ("stop_saved_tickets", "正常停止"), ("unknown_code_123", "出现异常")):
            line = player.gui_stop("擂台", reason)
            self.assertTrue(line.startswith(f"[{prefix}] [擂台] "), line)
            self.assertNotIn(reason, line)
        self.assertIn("账号冲突", player.gui_stop("擂台", "popup_handoff:concurrent_login"))
        self.assertIn("满改分", player.gui_stop("多人上", "selection_failed:unknown_max_rank"))
        self.assertIn("22/22", player.gui_stop("擂台", "daily_gloves_target_reached:22/22"))
        self.assertEqual(player.gui_display("[战利品] 选车 | 余油 2"), "[车辆战利品] 选车 · 余油 2")
        self.assertEqual(player.gui_display("多人右 · 赛事已结束"), "[周末对决（多人右）] 赛事已结束")

    def test_raw_reason_persists_even_if_terminal_line_already_emitted(self):
        with TemporaryDirectory() as temp, patch("ma9_agent.mp_runtime._emit_mp_gui_log") as emit:
            root = Path(temp)
            (root / "debug").mkdir()
            code = "attack_lineup:edge_changed"
            state = dict(task="擂台", stage="选车", stop_reason=code)
            player.failure(SimpleNamespace(), root, state, code)
            self.assertIn("[出现异常] [擂台]", emit.call_args.args[1])
            self.assertNotIn(code, emit.call_args.args[1])
            path = root / "debug/player-stop.json"
            saved = json.loads(path.read_bytes())
            self.assertEqual((saved["reason"], saved["stop_reason"]), (code, code))
            token = player.reported_stop.set("partial")
            try:
                player.failure(SimpleNamespace(), root, state, "partial")
                self.assertEqual(json.loads(path.read_bytes())["reason"], "partial")
                emit.assert_called_once()
            finally:
                player.reported_stop.reset(token)
