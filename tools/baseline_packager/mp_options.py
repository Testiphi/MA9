"""Multiplayer universal, reward-card, and rotating-series option definitions."""
from __future__ import annotations

from .constants import CATALOG, ROOT, _REWARD_FIELDS, _REWARD_HELP, read_json

_LEAGUES = ("青铜", "白银", "黄金", "白金", "翡翠", "钻石", "精英", "宗师", "传奇")


def _reward_options() -> dict:
    """Use the same public catalogue and player nicknames as the overlay."""
    vehicles = read_json(ROOT / CATALOG)["vehicles"]
    names = read_json(ROOT / "data/sources/planner_names.json")
    options = {}
    for field in _REWARD_FIELDS:
        label = field.removeprefix("多人_")
        node = "多人_配置_" + label
        auto = {"name": "自动", "pipeline_override": {node: {"attach": {"car": ""}}}}
        groups = [auto]
        for grade in "DCBASR":
            key = field + "_" + grade
            cases = [auto]
            for car in sorted((c for c in vehicles if c["class"] == grade), key=lambda c: c["title"].casefold()):
                title = car["title"]
                aliases = names.get(title) or []
                caption = f"{aliases[0]} · {title}" if aliases else title
                cases.append({
                    "name": car["id"],
                    "label": caption,
                    "pipeline_override": {node: {"attach": {"car": car["id"]}}},
                })
            if len(cases) > 1:
                groups.append({"name": grade + " 级", "option": [key]})
                options[key] = {
                    "type": "select",
                    "label": grade + " 级" + label[-2:] + "车型",
                    "default_case": "自动",
                    "cases": cases,
                }
        options[field] = {
            "type": "select",
            "label": label,
            "description": _REWARD_HELP,
            "default_case": "自动",
            "cases": groups,
        }
    return options


def _switch_opt(
    label: str,
    description: str | None,
    node_name: str,
    key: str,
    *,
    default_yes: bool = True,
) -> dict:
    return {
        "type": "switch",
        "label": label,
        **({"description": description} if description else {}),
        "default_case": "Yes" if default_yes else "No",
        "cases": [
            {
                "name": "Yes",
                "label": "开启",
                "pipeline_override": {node_name: {"attach": {key: True}}},
            },
            {
                "name": "No",
                "label": "关闭",
                "pipeline_override": {node_name: {"attach": {key: False}}},
            },
        ],
    }


def _mp_run_and_stop_options() -> dict:
    return {
        "多人_运行模式": {
            "type": "select",
            "label": "多人上 · 运行",
            "default_case": "实机自动开赛",
            "cases": [
                {
                    "name": "实机自动开赛",
                    "option": ["多人_循环方式", "多人_达标停止", "多人_赛道策略", "多人_动态奖励"],
                    "pipeline_override": {"多人_配置_运行模式": {"attach": {"allow_start_race": True, "mp_form_version": 2}}},
                },
                {
                    "name": "仅选车预演",
                    "description": "自动选车并确认 TouchDrive，停在车辆详情页，不点击开始比赛。",
                    "pipeline_override": {"多人_配置_运行模式": {"attach": {"allow_start_race": False, "mp_form_version": 2}}},
                },
            ],
        },
        "多人_循环方式": {
            "type": "select",
            "label": "运行上限",
            "description": "挂机容错缺车时依次等 5、15、30 分钟复查。费用提示或赛果不明时仍会停止。",
            "default_case": "持续运行",
            "cases": [
                {
                    "name": "持续运行（挂机容错）",
                    "pipeline_override": {"多人_配置_运行局数": {"attach": {
                        "max_rounds": 20, "repeat_batches": True, "idle_recovery": True,
                        "use_custom_rounds": False}}},
                },
                {
                    "name": "持续运行",
                    "pipeline_override": {"多人_配置_运行局数": {"attach": {
                        "max_rounds": 20, "repeat_batches": True, "idle_recovery": False,
                        "use_custom_rounds": False}}},
                },
                {
                    "name": "自定义局数",
                    "option": ["多人_自定义局数"],
                    "pipeline_override": {"多人_配置_运行局数": {"attach": {
                        "max_rounds": 1, "repeat_batches": False, "idle_recovery": False,
                        "use_custom_rounds": True}}},
                },
            ],
        },
        "多人_自定义局数": {
            "type": "input",
            "label": "自定义局数",
            "description": "可填 1 至 9999。",
            "inputs": [{
                "name": "max_rounds",
                "label": "目标局数",
                "default": "15",
                "pipeline_type": "int",
                "verify": r"^[1-9]\d{0,3}$",
                "pattern_msg": "请输入 1~9999 的正整数局数",
            }],
            "pipeline_override": {"多人_配置_自定义局数": {"attach": {"max_rounds": "{max_rounds}"}}},
        },
        "多人_达标停止": {
            "type": "select",
            "label": "达标停止",
            "description": "开赛前和结算后都检查。选择「持续运行」和「不设分数目标」可一直刷。",
            "default_case": "刷满即停（34000 分）",
            "cases": [
                {"name": "仅按局数", "label": "不设分数目标",
                 "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "none"}}}},
                {"name": "目标段位", "option": ["多人_目标段位"],
                 "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "target_league"}}}},
                {"name": "目标评级分", "option": ["多人_目标评级分"],
                 "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "target_rating"}}}},
                {"name": "目标里程碑分", "option": ["多人_目标里程碑"],
                 "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "target_milestone"}}}},
                {"name": "目标排名(≤)", "option": ["多人_目标排名"],
                 "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "target_rank"}}}},
                {"name": "段位或排名", "option": ["多人_目标段位", "多人_目标排名"],
                 "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "league_or_rank"}}}},
                {"name": "段位且排名", "option": ["多人_目标段位", "多人_目标排名"],
                 "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "league_and_rank"}}}},
                {"name": "刷满即停（34000 分）", "label": "34000 分停",
                 "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "series_full"}}}},
                {"name": "刷满或上传奇即停", "label": "满分或传奇",
                 "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "series_full_or_legend"}}}},
                {"name": "满分且达到目标段位", "option": ["多人_目标段位"],
                 "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "series_full_and_league"}}}},
            ],
        },
        "多人_目标段位": {
            "type": "select",
            "label": "目标停止段位",
            "default_case": "传奇",
            "cases": [
                {"name": lg, "pipeline_override": {"多人_配置_目标段位": {"attach": {"stop_target_league": lg}}}}
                for lg in _LEAGUES
            ],
        },
        "多人_目标评级分": {
            "type": "input",
            "label": "目标评级分",
            "description": "达到目标评级分时停止。",
            "inputs": [{
                "name": "stop_target_rating",
                "label": "评级分下限",
                "default": "1900",
                "pipeline_type": "int",
                "verify": r"^[1-9]\d{2,3}$",
                "pattern_msg": "请输入 100~9999 的评级分整数",
            }],
            "pipeline_override": {"多人_配置_目标评级分": {"attach": {"stop_target_rating": "{stop_target_rating}"}}},
        },
        "多人_目标里程碑": {
            "type": "input",
            "label": "目标系列赛里程碑分",
            "inputs": [{
                "name": "stop_target_milestone",
                "label": "里程碑分下限",
                "default": "30000",
                "pipeline_type": "int",
                "verify": r"^[1-9]\d{1,5}$",
                "pattern_msg": "请输入 10~999999 的里程碑整数",
            }],
            "pipeline_override": {"多人_配置_目标里程碑": {"attach": {"stop_target_milestone": "{stop_target_milestone}"}}},
        },
        "多人_目标排名": {
            "type": "input",
            "label": "目标排行榜名次",
            "description": "例如填 500，进入前 500 名即停。",
            "inputs": [{
                "name": "stop_target_rank",
                "label": "排行榜名次上限",
                "default": "500",
                "pipeline_type": "int",
                "verify": r"^[1-9]\d{0,5}$",
                "pattern_msg": "请输入 1~999999 的正整数排名",
            }],
            "pipeline_override": {"多人_配置_目标排名": {"attach": {"stop_target_rank": "{stop_target_rank}"}}},
        },
    }


def _mp_car_and_reward_options() -> dict:
    def change_case(title, policy, description, branch="换车方式"):
        return {
            "name": title,
            "description": description,
            "pipeline_override": {"多人_配置_" + branch: {"attach": {"fuel_policy": policy}}},
        }

    smart = "智能省时（推荐）"
    restart = "每局从头重选"
    follow = "跟随「我的车单」设置"
    quick_tip = "挂机推荐。同屏有合适的车时，优先接着开上一辆，减少翻页。跨页查找仍按车单顺序。"
    restart_tip = "每局重新按选车方案挑车，可能连续选中同一辆。"

    return {
        "多人_换车方式": {
            "type": "select", "label": "换车方式", "default_case": smart,
            "cases": [
                change_case(smart, "smart", quick_tip),
                change_case("跑空再换（按车单）", "drain",
                            "按车单顺序，尽量用完一辆再换下一辆。每车两格油时，A → A → B → B → C → C。"),
                change_case("每局轮换（按车单）", "rotate",
                            "每跑完一局就换下一辆。每车两格油时，A → B → C → A → B → C。"),
                {**change_case("更多方式（进阶）", "advanced", "可跟随网页车单设置，也可每局从头重选。"),
                 "option": ["多人_进阶换车方式"]},
            ],
        },
        "多人_进阶换车方式": {
            "type": "select", "label": "进阶换车方式", "default_case": follow,
            "cases": [
                change_case(follow, "inherit", "使用「我的车单」网页保存的换车方式。未设置时每局从头重选。", "进阶换车方式"),
                change_case(restart, "auto", restart_tip, "进阶换车方式"),
            ],
        },
        "多人_倒序换车方式": {
            "type": "select", "label": "换车方式", "default_case": smart,
            "description": "性能分倒序不使用车单。",
            "cases": [
                change_case(smart, "smart", "挂机推荐。优先接着开当前页仍有油的上一辆车，减少翻页。", "倒序换车方式"),
                change_case(restart, "auto", restart_tip, "倒序换车方式"),
            ],
        },
        "多人_选车方案": {
            "type": "select",
            "label": "选车方案",
            "description": "默认使用内置车单。自定义请打开 MA9-我的车单.html，点「读取 MA9」，编辑后点「写入 MA9」。",
            "default_case": "智能优先选车",
            "cases": [
                {"name": "智能优先选车", "option": ["多人_换车方式"],
                 "pipeline_override": {"多人_配置_选车方案": {"attach": {"change_form": True, "car_selection_mode": "smart_priority"}}}},
                {"name": "性能分倒序", "option": ["多人_倒序换车方式"],
                 "pipeline_override": {"多人_配置_选车方案": {"attach": {"change_form": True, "car_selection_mode": "rating_reverse"}}}},
                {"name": "跨页按车单查找", "option": ["多人_换车方式"],
                 "description": "按车单顺序搜索同段最多 8 页，重新定位后复核。跳过性能分不足和无油的车辆，不使用车单外车辆。找不到时按跨段设置处理。",
                 "pipeline_override": {"多人_配置_选车方案": {"attach": {"change_form": True, "car_selection_mode": "ordered_list"}}}},
                {"name": "自定义优先车", "option": ["多人_自定义车单", "多人_换车方式"],
                 "pipeline_override": {"多人_配置_选车方案": {"attach": {"change_form": True, "car_selection_mode": "custom_inline"}}}},
            ],
        },
        "多人_自定义车单": {
            "type": "input",
            "label": "自定义优先车单",
            "description": "英文车名关键词用逗号隔开，无油时用内置车单和性能分倒序。",
            "inputs": [{
                "name": "custom_priority_cars",
                "label": "优先车型（逗号分隔）",
                "default": "",
                "pipeline_type": "string",
                "verify": r"^\S(?:.*\S)?$",
                "pattern_msg": "请填写至少一个车型关键词（如 REVUELTO, PANTHER）",
            }],
            "pipeline_override": {"多人_配置_自定义车单": {"attach": {"custom_priority_cars": "{custom_priority_cars}"}}},
        },
        "多人_赛道策略": {
            "type": "select",
            "label": "赛道跑法策略",
            "default_case": "261 图全量策略",
            "cases": [
                {"name": "261 图全量策略",
                 "pipeline_override": {"多人_配置_赛道策略": {"attach": {
                     "use_track_strategy": True, "strategy_source": "all_261",
                     "allowed_statuses": ["scouted", "verified_live"]}}}},
                {"name": "仅实机认证策略",
                 "pipeline_override": {"多人_配置_赛道策略": {"attach": {
                     "use_track_strategy": True, "strategy_source": "all_261",
                     "allowed_statuses": ["verified_live"]}}}},
                {"name": "纯视觉氮气兜底", "label": "仅通用智能驾驶",
                 "pipeline_override": {"多人_配置_赛道策略": {"attach": {
                     "use_track_strategy": False, "strategy_source": "all_261",
                     "allowed_statuses": ["scouted", "verified_live"]}}}},
            ],
        },
        "多人_动态奖励": {
            "type": "select",
            "label": "动态奖励选卡",
            "description": _REWARD_HELP,
            "default_case": "避红币最左卡",
            "cases": [
                {"name": "避红币最左卡", "label": "非红币最左 · 全红取最高",
                 "pipeline_override": {"多人_配置_动态奖励": {"attach": {"dynamic_reward_mode": "avoid_red_trade"}}}},
                {"name": "按车型名优先", "option": ["多人_动态奖励车名"],
                 "pipeline_override": {"多人_配置_动态奖励": {"attach": {"dynamic_reward_mode": "by_car_name"}}}},
                {"name": "固定最左侧",
                 "pipeline_override": {"多人_配置_动态奖励": {"attach": {"dynamic_reward_mode": "leftmost"}}}},
                {"name": "指定卡位(1~5)", "option": ["多人_动态奖励卡位"],
                 "pipeline_override": {"多人_配置_动态奖励": {"attach": {"dynamic_reward_mode": "fixed_slot"}}}},
                {"name": "按车辆昵称", "option": list(_REWARD_FIELDS),
                 "pipeline_override": {"多人_配置_动态奖励": {"attach": {"dynamic_reward_mode": "catalog"}}}},
            ],
        },
        "多人_动态奖励车名": {
            "type": "input",
            "label": "优先领奖车型名",
            "description": "英文车名关键词用逗号隔开，按顺序匹配。" + _REWARD_HELP,
            "inputs": [{
                "name": "dynamic_reward_cars",
                "label": "目标车型（逗号分隔）",
                "default": "",
                "pipeline_type": "string",
                "verify": r"^\S(?:.*\S)?$",
                "pattern_msg": "请填写至少一个车型关键词（如 GR SUPRA 2023, MC12）",
            }],
            "pipeline_override": {"多人_配置_动态奖励车名": {"attach": {"dynamic_reward_cars": "{dynamic_reward_cars}"}}},
        },
        "多人_动态奖励卡位": {
            "type": "select",
            "label": "指定动态奖励卡位",
            "description": "卡位不足时选最右边一张。",
            "default_case": "第 1 张（最左）",
            "cases": [
                {
                    "name": f"第 {idx} 张" + ("（最左）" if idx == 1 else ("（最右）" if idx == 5 else "")),
                    "pipeline_override": {"多人_配置_动态奖励卡位": {"attach": {"dynamic_reward_slot": idx}}},
                }
                for idx in range(1, 6)
            ],
        },
    }


def _mp_advanced_options() -> dict:
    return {
        "多人_高级设置": {
            "type": "switch",
            "label": "展开高级设置",
            "default_case": "No",
            "cases": [
                {"name": "No", "label": "收起（使用推荐默认值）",
                 "pipeline_override": {"多人_配置_高级设置": {"attach": {"advanced_enabled": False}}}},
                {
                    "name": "Yes",
                    "label": "展开高级选项",
                    "pipeline_override": {"多人_配置_高级设置": {"attach": {"advanced_enabled": True}}},
                    "option": [
                        "多人_段位锁定", "多人_同屏快选", "多人_低段位兜底", "多人_低分兜底",
                        "多人_仅拥有筛选", "多人_自动TD", "多人_空中防误触", "多人_视觉智能兜底",
                        "多人_异常自愈上限", "多人_跑图磁带",
                    ],
                },
            ],
        },
        "多人_段位锁定": {
            "type": "select",
            "label": "段位识别方式",
            "description": "默认自动识别，需要固定刷低段位时再锁定。",
            "default_case": "自动识别(全9段)",
            "cases": [
                {"name": "自动识别(全9段)",
                 "pipeline_override": {"多人_配置_段位锁定": {"attach": {"player_league": ""}}}},
                *[
                    {"name": f"锁定：{lg}",
                     "pipeline_override": {"多人_配置_段位锁定": {"attach": {"player_league": lg}}}}
                    for lg in _LEAGUES
                ],
            ],
        },
        "多人_同屏快选": _switch_opt(
            "同屏 0 滑快速复用", "优先在当前屏幕按车单和性能分选车。",
            "多人_配置_同屏快选", "zero_swipe_fast_reuse", default_yes=True,
        ),
        "多人_低分兜底": _switch_opt(
            "缺车时放宽性能分", "没有性能分超过满改分 90% 的可用车时放宽要求，跨页指定车单除外。",
            "多人_配置_低分兜底", "allow_rank_fallback",
        ),
        "多人_低段位兜底": _switch_opt(
            "允许跨低段位兜底选车", "当前段位无油时，继续向低段位选车。",
            "多人_配置_低段位兜底", "allow_lower_league_fallback", default_yes=True,
        ),
        "多人_仅拥有筛选": _switch_opt("自动开启「仅拥有」筛选", None, "多人_配置_仅拥有筛选", "ensure_owned_filter", default_yes=True),
        "多人_自动TD": _switch_opt("自动驾驶", None, "多人_配置_自动TD", "auto_enable_td", default_yes=True),
        "多人_空中防误触": _switch_opt("空中/跳跃防误触守卫", None, "多人_配置_空中防误触", "enable_aerial_guard", default_yes=True),
        "多人_视觉智能兜底": _switch_opt(
            "通用智能驾驶", "没有赛道策略时，按弯道和氮气条控制喷氮与漂移。",
            "多人_配置_视觉智能兜底", "smart_drive_fallback", default_yes=True,
        ),
        "多人_异常自愈上限": {
            "type": "select",
            "label": "异常重试上限",
            "description": "账号冲突或蓝币消费弹窗不重试。",
            "default_case": "3 次（推荐）",
            "cases": [
                {"name": title, "pipeline_override": {"多人_配置_异常自愈上限": {"attach": {"max_consecutive_errors": cnt}}}}
                for title, cnt in (
                    ("3 次（推荐）", 3),
                    ("0 次（遇错即停）", 0),
                    ("1 次", 1),
                    ("5 次", 5),
                    ("10 次（长挂容错）", 10),
                )
            ],
        },
        "多人_跑图磁带": {
            "type": "select",
            "label": "跑图磁带(v2)",
            "description": "默认只保存在本机。记录车辆性能、识别到的赛道、用时、进度和控制动作。",
            "default_case": "仅本地记录",
            "cases": [
                {"name": "仅本地记录",
                 "pipeline_override": {"多人_配置_跑图磁带": {"attach": {"record_race_tape": True, "upload_race_tape_enabled": False}}}},
                {"name": "关闭记录",
                 "pipeline_override": {"多人_配置_跑图磁带": {"attach": {"record_race_tape": False, "upload_race_tape_enabled": False}}}},
                {"name": "本地+HTTPS上传", "option": ["多人_磁带上传地址"],
                 "pipeline_override": {"多人_配置_跑图磁带": {"attach": {"record_race_tape": True, "upload_race_tape_enabled": True}}}},
            ],
        },
        "多人_磁带上传地址": {
            "type": "input",
            "label": "自定义上传接口（HTTPS）",
            "description": "使用 HTTPS，HTTP 仅限本机。后台队列最多 8 条，上传失败不影响本地记录。",
            "inputs": [{
                "name": "upload_race_tape_url",
                "label": "上传接口 URL",
                "default": "",
                "pipeline_type": "string",
                "verify": r"^https://\S+$",
                "pattern_msg": "请填写合法的 https:// 接口地址",
            }],
            "pipeline_override": {"多人_配置_磁带上传地址": {"attach": {"upload_race_tape_url": "{upload_race_tape_url}"}}},
        },
    }


def _build_mp_universal_options() -> dict:
    """Build MAA + reference style universal Multiplayer options using isolated config nodes."""
    return {
        **_reward_options(),
        **_mp_run_and_stop_options(),
        **_mp_car_and_reward_options(),
        **_mp_advanced_options(),
    }


def _series_options(name: str, limit: int) -> dict:
    modes = [
        ("仅选车预演", "preview"),
        (f"刷满即停（{limit} 分）", "milestone"),
        ("持续运行", "continuous"),
        ("持续运行（挂机容错）", "idle"),
        (f"刷满即停（挂机容错，{limit} 分）", "idle_limit"),
    ]
    return {
        f"{name}_运行方式": {
            "type": "select",
            "label": f"{name} · 运行",
            "default_case": modes[1][0],
            "description": "挂机容错缺车时依次等 5、15、30 分钟复查。",
            "cases": [
                {
                    "name": label,
                    **({"label": f"{limit} 分即停（容错）"} if mode == "idle_limit" else {}),
                    "pipeline_override": {f"{name}_配置_运行": {"attach": {"mode": mode}}},
                }
                for label, mode in modes
            ],
        },
        f"{name}_选车": {
            "type": "select",
            "label": "没有推荐车时",
            "default_case": "改选可用车中性能最高的",
            "description": "优先选性能分超过满改 90% 的车。只用有油且可开赛的车辆，不解锁、不升星。",
            "cases": [
                {
                    "name": label,
                    "label": "选可用车中分最高的" if weak else label,
                    "pipeline_override": {f"{name}_配置_选车": {"attach": {"allow_weak": weak}}},
                }
                for label, weak in (("停止并提示", False), ("改选可用车中性能最高的", True))
            ],
        },
    }
