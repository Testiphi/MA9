"""Daily events, season specials, routine sweeps, webhook push, and cycle options."""
from __future__ import annotations

from .constants import AVAILABLE_TICKETS_MODE, _REWARD_FIELDS


def _daily_event_options() -> dict:
    """Show only options relevant to the selected task. No entry requires typing by default."""
    options = {}

    def setting(node, **fields):
        return {"pipeline_override": {"每日" + node: {"attach": fields}}}

    for title, kind, counts in (("杯赛", "cup", (1, 5, 10, 25)), ("寻车", "hunt", (1, 3, 5, 10))):
        cup = kind == "cup"
        scope = "杯赛级别" if cup else "寻车目标"
        race_options = [scope, title + "场数"]
        if cup:
            race_options.extend(["杯赛补试", "杯赛旧奖励"])
        race_options.append(title + "补票")

        def mode(name, value, children, action=kind, current_title=title):
            return {
                "name": name,
                **({"option": children} if children else {}),
                "pipeline_override": {f"每日{current_title}_入口": {
                    "custom_action_param": {"kind": action, "rounds": value}}},
            }

        modes = [mode("预演（不发车）", 0, [scope]), mode("实战", "configured", race_options)]
        if cup:
            modes.append(mode("只领已结束的每日排名奖励", 0, [], "claim"))
        # Append only. MFA may have saved an earlier selection by index.
        modes.append(mode(AVAILABLE_TICKETS_MODE, "available", []))
        options[title + "模式"] = {
            "type": "select",
            "label": title + " · 运行方式",
            "default_case": modes[0]["name"],
            "description": (
                "用现有票时含补试最多 25 场。选「实战」可另设场数和补票。"
                if cup else "用现有票时最多跑 10 场。选「实战」可另设场数和补票。"
            ),
            "cases": modes,
        }
        cap = counts[-1]
        options[title + "场数"] = {
            "type": "select",
            "label": "场数上限",
            "default_case": "1 场",
            "description": "所有级别和补试共用。" if cup else "活动换车或余油不足时停止。",
            "cases": (
                [{"name": f"{n} 场", **setting(title + "_局数", rounds=n)} for n in counts]
                + [{"name": "自定义场数", "option": [title + "自定义场数"], **setting(title + "_局数", rounds="custom")}]
            ),
        }
        options[title + "自定义场数"] = {
            "type": "input",
            "label": "自定义场数",
            "inputs": [{
                "name": "rounds",
                "label": f"最多场数（1 至 {cap}）",
                "default": "1",
                "pipeline_type": "int",
                "verify": r"^([1-9]|1[0-9]|2[0-5])$" if cup else r"^([1-9]|10)$",
                "pattern_msg": f"请输入 1 至 {cap} 的整数",
            }],
            **setting(title + "_自定义局数", rounds="{rounds}"),
        }
        options[title + "补票"] = {
            "type": "select",
            "label": "活动票不足时",
            "default_case": "不足即停",
            "description": "每张 5 蓝币，最多补满一次，不买油。",
            "cases": [
                {"name": label, **setting(title + "_补票", refill=enabled)}
                for label, enabled in (("不足即停", False), ("缺票时补满一次（最多 50 蓝币）", True))
            ],
        }

    hunt_supply = options["寻车补票"]
    hunt_supply["label"] = "票或油不足时"
    hunt_supply["description"] = "等待会延后后续任务。补票每张 5 蓝币，最多补满一次，不买油。"
    for case in hunt_supply["cases"]:
        case["pipeline_override"]["每日寻车_补票"]["attach"]["wait_recovery"] = False
    hunt_supply["cases"].append({
        "name": "等自然恢复再查（最多 60 分钟）",
        **setting("寻车_补票", refill=False, wait_recovery=True),
    })

    options["杯赛级别"] = {
        "type": "select",
        "label": "赛事范围",
        "default_case": "按 D、C、B、A、S 顺序",
        "description": "预演找到第一辆可用车就停。",
        "cases": [
            {"name": f"{grade} 级杯" if grade != "cups" else "按 D、C、B、A、S 顺序", **setting("杯赛_范围", grade=grade)}
            for grade in ("cups", *"DCBAS")
        ],
    }
    options["杯赛补试"] = {
        "type": "select",
        "label": "未获胜时",
        "default_case": "惜败或赢过，再试一次",
        "description": "本期该车赢过或距第一名不超过 1.5 秒时，先跑完本级其他车，再用余票补试。每车最多补试一次。",
        "cases": [
            {"name": label, **setting("杯赛_补试", retry_close=value)}
            for label, value in (("惜败或赢过，再试一次", True), ("本轮跳过该车", False))
        ],
    }
    options["杯赛旧奖励"] = {
        "type": "select",
        "label": "已结束的每日排名奖励",
        "default_case": "保留",
        "description": "先领已结束的每日排名奖励，再跑本期赛事。",
        "cases": [
            {"name": label, **setting("杯赛_旧奖励", claim_old=enabled)}
            for label, enabled in (("保留", False), ("实战前先领", True))
        ],
    }
    options["寻车目标"] = {
        "type": "select",
        "label": "目标车辆",
        "default_case": "自动识别当期车型",
        "description": "指定车型后，活动换车就停。",
        "cases": [
            {"name": "自动识别当期车型", **setting("寻车_目标", pin=False)},
            {"name": "只跑指定车型", "option": ["寻车指定车型"], **setting("寻车_目标", pin=True)},
        ],
    }
    options["寻车指定车型"] = {
        "type": "input",
        "label": "指定车型",
        "inputs": [{
            "name": "model",
            "label": "完整英文车名（含品牌）",
            "default": "",
            "pipeline_type": "string",
            "verify": r"^\S.{1,94}\S$",
            "pattern_msg": "请填写完整车名，例如 Nissan GTR-50 Italdesign",
        }],
        **setting("寻车_指定车型", model="{model}"),
    }
    return options


def _season_and_condition_options() -> dict:
    budget_plans = (
        ("preview", "预演（不发车）", None),
        ("available", "自动推进 · 现有票", None),
        ("wait", "现有票 · 可等自然回油（累计 60 分钟）", "现有票 · 等回油最多 60 分钟"),
        ("once", "自动推进 · 最多补满1次（≤50蓝币）", "最多补满 1 次（≤50 蓝币）"),
        ("five", "自动推进 · 最多补满5次（≤250蓝币）", "最多补满 5 次（≤250 蓝币）"),
    )
    refill_pairs = (("不足即停", False), ("缺票时补满一次（最多 50 蓝币）", True))
    return {
        "特赛模式": {
            "type": "select", "label": "特赛 · 票券预算", "default_case": "预演（不发车）",
            "description": "最多跑 120 场。缺票且有油时才按预算补票，不买油。",
            "cases": [
                {"name": title, **({"label": label} if label else {}),
                 "pipeline_override": {"赛季_N74入口": {"custom_action_param": {"plan": key}}}}
                for key, title, label in budget_plans
            ],
        },
        "特殊赛事模式": {
            "type": "select", "label": "特殊赛事 · 票券预算", "default_case": "预演（不发车）",
            "description": "最多跑 120 场。缺票且有油时才按预算补票，不买油。",
            "cases": [
                {"name": title, **({"label": label} if label else {}),
                 "pipeline_override": {"赛季_特殊赛事入口": {"custom_action_param": {"kind": "special", "plan": key}}}}
                for key, title, label in budget_plans
            ],
        },
        "特殊赛事目标": {
            "type": "select", "label": "目标车辆", "default_case": "自动识别当期车型",
            "description": "指定车型后，活动换车就停。",
            "cases": [
                {"name": "自动识别当期车型", "pipeline_override": {"赛季_特殊赛事_目标": {"attach": {"pin": False}}}},
                {"name": "只跑指定车型", "option": ["特殊赛事指定车型"],
                 "pipeline_override": {"赛季_特殊赛事_目标": {"attach": {"pin": True}}}},
            ],
        },
        "特殊赛事指定车型": {
            "type": "input", "label": "指定车型",
            "inputs": [{"name": "model", "label": "完整英文车名（含品牌）", "default": "",
                        "pipeline_type": "string", "verify": r"^\S.{1,94}\S$",
                        "pattern_msg": "请填写完整车名，例如 Nissan Skyline GT-R R34"}],
            "pipeline_override": {"赛季_特殊赛事_指定车型": {"attach": {"model": "{model}"}}},
        },
        "特殊赛事阶段": {
            "type": "select", "label": "阶段范围", "default_case": "自动推进（默认）",
            "description": "默认按已解锁阶段推进和回补，跳过未开放阶段。",
            "cases": [
                {"name": "自动推进（默认）", "pipeline_override": {"赛季_特殊赛事_阶段": {"attach": {"pin_stage": False}}}},
                {"name": "只跑指定阶段", "option": ["特殊赛事指定阶段"],
                 "pipeline_override": {"赛季_特殊赛事_阶段": {"attach": {"pin_stage": True}}}},
            ],
        },
        "特殊赛事指定阶段": {
            "type": "input", "label": "指定阶段",
            "inputs": [{"name": "stage", "label": "阶段序号（1 至 25）", "default": "1",
                        "pipeline_type": "int", "verify": r"^([1-9]|1[0-9]|2[0-5])$",
                        "pattern_msg": "请输入 1 至 25 的整数"}],
            "pipeline_override": {"赛季_特殊赛事_指定阶段": {"attach": {"stage": "{stage}"}}},
        },
        "周末爆冲模式": {
            "type": "select", "label": "爆冲 · 运行方式", "default_case": "预演（不发车）",
            "description": "用现有票时最多跑 15 场。选「实战」可另设场数和补票。",
            "cases": [
                {"name": "预演（不发车）", "option": ["周末爆冲目标"],
                 "pipeline_override": {"赛季_周末爆冲入口": {"custom_action_param": {"kind": "rampage", "rounds": 0}}}},
                {"name": "实战", "option": ["周末爆冲目标", "周末爆冲场数", "周末爆冲补票"],
                 "pipeline_override": {"赛季_周末爆冲入口": {"custom_action_param": {"kind": "rampage", "rounds": "configured"}}}},
                {"name": AVAILABLE_TICKETS_MODE,
                 "pipeline_override": {"赛季_周末爆冲入口": {"custom_action_param": {"kind": "rampage", "rounds": "available"}}}},
            ],
        },
        "周末爆冲目标": {
            "type": "select", "label": "目标车辆", "default_case": "自动识别当期车型",
            "description": "指定车型后，活动换车就停。",
            "cases": [
                {"name": "自动识别当期车型", "pipeline_override": {"赛季_周末爆冲_目标": {"attach": {"pin": False}}}},
                {"name": "只跑指定车型", "option": ["周末爆冲指定车型"],
                 "pipeline_override": {"赛季_周末爆冲_目标": {"attach": {"pin": True}}}},
            ],
        },
        "周末爆冲指定车型": {
            "type": "input", "label": "指定车型",
            "inputs": [{"name": "model", "label": "完整英文车名（含品牌）", "default": "",
                        "pipeline_type": "string", "verify": r"^\S.{1,94}\S$",
                        "pattern_msg": "请填写完整车名，例如 Mazda RX-7 Spirit R"}],
            "pipeline_override": {"赛季_周末爆冲_指定车型": {"attach": {"model": "{model}"}}},
        },
        "周末爆冲场数": {
            "type": "select", "label": "场数上限", "default_case": "1 场",
            "description": "活动换车或余油不足时停止。",
            "cases": [
                {"name": f"{n} 场", "pipeline_override": {"赛季_周末爆冲_局数": {"attach": {"rounds": n}}}}
                for n in (1, 3, 5, 15, 30)
            ] + [
                {"name": "自定义场数", "option": ["周末爆冲自定义场数"],
                 "pipeline_override": {"赛季_周末爆冲_局数": {"attach": {"rounds": "custom"}}}}
            ],
        },
        "周末爆冲自定义场数": {
            "type": "input", "label": "自定义场数",
            "inputs": [{"name": "rounds", "label": "最多场数（1 至 30）", "default": "1",
                        "pipeline_type": "int", "verify": r"^([1-9]|[12][0-9]|30)$",
                        "pattern_msg": "请输入 1 至 30 的整数"}],
            "pipeline_override": {"赛季_周末爆冲_自定义局数": {"attach": {"rounds": "{rounds}"}}},
        },
        "周末爆冲补票": {
            "type": "select", "label": "活动票不足时", "default_case": "不足即停",
            "description": "每张 5 蓝币，最多补满一次，不买油。",
            "cases": [
                {"name": label, "pipeline_override": {"赛季_周末爆冲_补票": {"attach": {"refill": enabled}}}}
                for label, enabled in refill_pairs
            ],
        },
        "条件赛事模式": {
            "type": "select", "label": "条件赛 · 运行方式", "default_case": "预演（不发车）",
            "description": "自动跳过充值、杯赛、寻车和纯排行榜活动。",
            "cases": [
                {"name": "预演（不发车）", "option": ["条件赛事目标"],
                 "pipeline_override": {"每日条件_入口": {"custom_action_param": {"rounds": 0}}}},
                {"name": "实战", "option": ["条件赛事目标", "条件赛事场数", "条件赛事补票"],
                 "pipeline_override": {"每日条件_入口": {"custom_action_param": {"rounds": "configured"}}}},
                {"name": AVAILABLE_TICKETS_MODE,
                 "pipeline_override": {"每日条件_入口": {"custom_action_param": {"rounds": "available"}}}},
            ],
        },
        "条件赛事目标": {
            "type": "select", "label": "目标活动", "default_case": "自动识别当期活动",
            "description": "默认按列表顺序刷可推进的条件奖励活动。",
            "cases": [
                {"name": "自动识别当期活动", "pipeline_override": {"每日条件_目标": {"attach": {"pin": False}}}},
                {"name": "只跑指定活动", "option": ["条件赛事关键词"],
                 "pipeline_override": {"每日条件_目标": {"attach": {"pin": True}}}},
            ],
        },
        "条件赛事关键词": {
            "type": "input", "label": "活动名称",
            "inputs": [{"name": "keyword", "label": "活动标题关键词", "default": "",
                        "pipeline_type": "string", "verify": r"^\S.{0,30}\S$",
                        "pattern_msg": "请填写活动名称关键词，例如 冬至庆典"}],
            "pipeline_override": {"每日条件_关键词": {"attach": {"keyword": "{keyword}"}}},
        },
        "条件赛事场数": {
            "type": "select", "label": "场数上限", "default_case": "5 场",
            "description": "已解锁条件完成或可用车缺油时停止。",
            "cases": [
                {"name": f"{n} 场", "pipeline_override": {"每日条件_局数": {"attach": {"rounds": n}}}}
                for n in (1, 5, 10, 20, 60)
            ],
        },
        "条件赛事补票": {
            "type": "select", "label": "活动票不足时", "default_case": "不足即停",
            "description": "每张 5 蓝币，最多补满一次，不买油。",
            "cases": [
                {"name": label, "pipeline_override": {"每日条件_补票": {"attach": {"refill": enabled}}}}
                for label, enabled in refill_pairs
            ],
        },
    }


def _routine_and_cycle_options() -> dict:
    return {
        "狂飙寻宝模式": {
            "type": "select", "label": "寻宝 · 运行方式", "default_case": "每日投满 3 币",
            "description": "只用现有普通随机币，不点跳过与获取。",
            "cases": [
                {"name": "每日投满 3 币", "pipeline_override": {"赛季_狂飙寻宝入口": {"custom_action_param": {"mode": "run"}}}},
                {"name": "只读巡检，不投币", "pipeline_override": {"赛季_狂飙寻宝入口": {"custom_action_param": {"mode": "inspect"}}}},
            ],
        },
        "免费福利模式": {
            "type": "select", "label": "福利 · 运行方式", "default_case": "自动领取免费项",
            "description": "不含车手联会，无俱乐部自动跳过，升星自动截图。",
            "cases": [
                {"name": "自动领取免费项", "pipeline_override": {"通用_免费福利入口": {"custom_action_param": {"mode": "claim"}}}},
                {"name": "只读巡检，不领取", "pipeline_override": {"通用_免费福利入口": {"custom_action_param": {"mode": "inspect"}}}},
            ],
        },
        "日常收尾内容": {
            "type": "select", "label": "收尾内容", "default_case": "寻宝投币 + 免费福利",
            "cases": [
                {"name": "寻宝投币 + 免费福利",
                 "pipeline_override": {"日常_配置_串联": {"attach": {"run_treasure": True, "run_free_rewards": True, "send_digest": True}}}},
                {"name": "仅免费福利",
                 "pipeline_override": {"日常_配置_串联": {"attach": {"run_treasure": False, "run_free_rewards": True, "send_digest": True}}}},
                {"name": "仅寻宝投币",
                 "pipeline_override": {"日常_配置_串联": {"attach": {"run_treasure": True, "run_free_rewards": False, "send_digest": True}}}},
            ],
        },
        "挂机推送": {
            "type": "select", "label": "挂机推送", "default_case": "关闭",
            "description": "通过本机 Webhook 发送运行简报与异常提醒，默认关闭。",
            "cases": [
                {"name": "关闭", "pipeline_override": {"通用_配置_挂机推送": {"attach": {"enabled": False}}}},
                {"name": "开启", "option": ["推送地址", "简报间隔"],
                 "pipeline_override": {"通用_配置_挂机推送": {"attach": {"enabled": True}}}},
            ],
        },
        "推送地址": {
            "type": "input", "label": "推送地址",
            "inputs": [{"name": "webhook_url", "label": "Webhook 地址（HTTPS）", "default": "",
                        "pipeline_type": "string", "verify": r"^https://\S+$",
                        "pattern_msg": "请填写 https:// 开头的 Webhook 地址"}],
            "pipeline_override": {"通用_配置_推送地址": {"attach": {"url": "{webhook_url}"}}},
        },
        "简报间隔": {
            "type": "select", "label": "简报间隔", "default_case": "每 30 分钟",
            "cases": [
                {"name": label, "pipeline_override": {"通用_配置_挂机推送": {"attach": {"interval_minutes": mins}}}}
                for label, mins in (("每 30 分钟", 30), ("每 60 分钟", 60), ("仅收尾与异常时", 0))
            ],
        },
        "战利品模式": {
            "type": "select", "label": "运行方式", "default_case": "持续运行",
            "cases": [
                {"name": label, "pipeline_override": {"每日车辆战利品_入口": {"custom_action_param": {"rounds": n}}}}
                for label, n in (("预演（不发车）", 0), ("持续运行", -1), ("10 局", 10))
            ],
        },
        "三项轮转模式": {
            "type": "select",
            "label": "轮转方式",
            "default_case": "预演（不发车）",
            "description": "全三项默认顺序为多人上 1 → 多人中 1 → 0 票战利品 2。预演只核对，不发车。满 10 局按结算总数停机，不预留第 11 局。",
            "cases": [
                {
                    "name": label,
                    **({"option": list(_REWARD_FIELDS)} if kind != "check" else {}),
                    "pipeline_override": {"三项轮转_配置_模式": {"attach": {"kind": kind, "target_races": target_races}}},
                }
                for label, kind, target_races in (
                    ("预演（不发车）", "check", None),
                    ("常规一轮", "once", None),
                    ("满 10 局停", "regular", 10),
                    ("常规 2 小时", "regular", None),
                    ("常规 8 小时", "night", None),
                )
            ],
        },
        "三项轮转范围": {
            "type": "select",
            "label": "轮转范围",
            "default_case": "全三项",
            "description": "跳过多人上时，满 10 局和常规 2 小时优先跑多人中。确认缺油或无合适车，先跑 2 局战利品再检查。满分或掉分保护后只跑战利品。指定跳项不能解锁八小时。",
            "cases": [
                {"name": label, "pipeline_override": {"三项轮转_配置_范围": {"attach": {"scope": scope}}}}
                for label, scope in (
                    ("全三项", "all"),
                    ("跳过多人上", "skip_classic"),
                    ("跳过多人中", "skip_trial"),
                    ("仅战利品", "loot_only"),
                )
            ],
        },
        "三项轮转顶号": {
            "type": "select",
            "label": "顶号处理",
            "default_case": "等 30 分钟",
            "description": "默认等 30 分钟后复核账号状态，整轮最多重连一次。选择不顶时立即停机。",
            "cases": [
                {
                    "name": label,
                    **({"label": "不顶"} if policy == "stop" else {}),
                    "pipeline_override": {"三项轮转_配置_顶号": {"attach": {"policy": policy}}},
                }
                for label, policy in (("不顶（默认）", "stop"), ("等 30 分钟", "30m"), ("等 60 分钟", "60m"))
            ],
        },
        "战利品开始条件": {
            "type": "select", "label": "开始条件", "default_case": "直接开始（默认）",
            "description": "先检查当前开放的多人赛事，全部刷满才刷金币。未开放或已结束的赛事不计。",
            "cases": [
                {"name": label, "pipeline_override": {"每日车辆战利品_开始条件": {"attach": {"require_milestones": enabled}}}}
                for label, enabled in (("直接开始（默认）", False), ("多人里程碑刷满后", True))
            ],
        },
        "战利品重启": {
            "type": "switch", "label": "找不到赛事时重启游戏", "default_case": "No",
            "description": "重新进入每日赛事仍找不到战利品时，仅重启当前游戏一次。",
            "cases": [
                {"name": value, "pipeline_override": {"每日车辆战利品_重启": {"attach": {"restart_missing": value == "Yes"}}}}
                for value in ("No", "Yes")
            ],
        },
    }
