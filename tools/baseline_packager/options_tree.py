"""Full option-tree assembly combining multiplayer, event, garage, duel, and channel controls."""
from __future__ import annotations

from .constants import AVAILABLE_TICKETS_MODE, DEFENSE_OPTION, ROTATING_SERIES
from .event_options import (
    _daily_event_options,
    _routine_and_cycle_options,
    _season_and_condition_options,
)
from .mp_options import _build_mp_universal_options, _reward_options, _series_options

_ACCOUNT_INPUT = {
    "name": "account_label",
    "label": "账号标签",
    "default": "",
    "pipeline_type": "string",
    "verify": r"^\S(?:.*\S)?$",
    "pattern_msg": "请填写账号标签",
}
_SOURCE_ROOT_INPUT = {
    "name": "source_root",
    "label": "来源包目录（MA9 目录）",
    "default": "",
    "pipeline_type": "string",
    "verify": r"^\S(?:.*\S)?$",
    "pattern_msg": "请选择原扫描所属 MA9 包目录",
}
_SCAN_ID_INPUT = {
    "name": "scan_id",
    "label": "扫描编号（32位小写十六进制）",
    "default": "",
    "pipeline_type": "string",
    "verify": r"^[0-9a-f]{32}$",
    "pattern_msg": "请填写日志中的32位扫描编号，不能填序号1",
}


def _user_garage_options() -> dict:
    options: dict = {
        "用户车库扫描账号": {
            "type": "input",
            "label": "账号标签",
            "description": "多账号请分别设置标签，正常结束后会识别本次保存图并导出文件。",
            "inputs": [dict(_ACCOUNT_INPUT, default="我的车库")],
            "pipeline_override": {
                "用户车库_自动扫描识别并导出": {"custom_action_param": {"account_label": "{account_label}"}}
            },
        },
        "用户车库扫描方式": {
            "type": "select",
            "label": "扫描方式",
            "default_case": "快速扫描（默认）",
            "description": "快速扫描只读车辆列表。深度扫描遇到星级被遮挡的车辆时，会尝试进入详情页补读，耗时更长。不会升级、升星或消费。",
            "cases": [
                {"name": label, "pipeline_override": {"用户车库_扫描方式": {"attach": {"deep_scan": enabled}}}}
                for label, enabled in (("快速扫描（默认）", False), ("深度扫描", True))
            ],
        },
        "用户车库处理方式": {
            "type": "select",
            "label": "处理方式",
            "description": "扫描已自动到尾但识别中断时，选续识别以复用本包缓存。采集中断只能处理部分保存图。",
            "default_case": "处理可靠保存图（部分车库）",
            "cases": [
                {"name": "处理可靠保存图（部分车库）", "option": ["来源_partial_saved_prefix"]},
                {"name": "自动到尾后续识别（无需重扫）", "option": ["来源_resume_automatic_tail"]},
                {"name": "正常结束且我已确认到尾", "option": ["来源_normal_confirmed"]},
            ],
        },
    }

    for mode, confirmed_end in (
        ("partial_saved_prefix", False),
        ("resume_automatic_tail", False),
        ("normal_confirmed", True),
    ):
        options[f"来源_{mode}"] = {
            "type": "select",
            "label": "扫描来源",
            "default_case": "本包扫描",
            "cases": [
                {"name": "本包扫描", "option": [f"记录_{mode}_current_package"]},
                {"name": "指定来源包（复用旧扫描）", "option": [f"记录_{mode}_specified_package"]},
            ],
        }
        for source_mode in ("current_package", "specified_package"):
            options[f"记录_{mode}_{source_mode}"] = {
                "type": "select",
                "label": "扫描记录",
                "default_case": "该账号最新扫描",
                "cases": [
                    {"name": "该账号最新扫描", "option": [f"参数_{mode}_{source_mode}_latest"]},
                    {"name": "指定扫描编号", "option": [f"参数_{mode}_{source_mode}_specified"]},
                ],
            }
            for selection in ("latest", "specified"):
                inputs = [dict(_ACCOUNT_INPUT)]
                param: dict = {
                    "account_label": "{account_label}",
                    "mode": mode,
                    "selection": selection,
                    "source_mode": source_mode,
                    "confirmed_end": confirmed_end,
                }
                if source_mode == "specified_package":
                    inputs.append(dict(_SOURCE_ROOT_INPUT))
                    param["source_root"] = "{source_root}"
                if selection == "specified":
                    inputs.append(dict(_SCAN_ID_INPUT))
                    param["scan_id"] = "{scan_id}"
                options[f"参数_{mode}_{source_mode}_{selection}"] = {
                    "type": "input",
                    "label": "要处理的车库",
                    "description": "填写原扫描使用的账号标签。最新扫描由程序定位，无需填写扫描编号。",
                    "inputs": inputs,
                    "pipeline_override": {"用户车库_处理保存扫描并导出": {"custom_action_param": param}},
                }

    options["用户车库累计来源"] = {
        "type": "select",
        "label": "已导出车库来源",
        "description": "只累计同账号已导出的可靠正项和原来源，不重新识别或扫描；账号标签是用户声明，累计不认证全库完整。",
        "default_case": "本包扫描",
        "cases": [
            {"name": "本包扫描", "option": ["累计记录_current_package"]},
            {"name": "指定来源包（复用旧扫描）", "option": ["累计记录_specified_package"]},
        ],
    }
    for source_mode in ("current_package", "specified_package"):
        options[f"累计记录_{source_mode}"] = {
            "type": "select",
            "label": "已导出扫描记录",
            "default_case": "该账号最新扫描",
            "cases": [
                {"name": "该账号最新扫描", "option": [f"累计参数_{source_mode}_latest"]},
                {"name": "指定扫描编号", "option": [f"累计参数_{source_mode}_specified"]},
            ],
        }
        for selection in ("latest", "specified"):
            inputs = [dict(_ACCOUNT_INPUT)]
            param = {
                "account_label": "{account_label}",
                "selection": selection,
                "source_mode": source_mode,
            }
            if source_mode == "specified_package":
                inputs.append(dict(_SOURCE_ROOT_INPUT))
                param["source_root"] = "{source_root}"
            if selection == "specified":
                inputs.append(dict(_SCAN_ID_INPUT))
                param["scan_id"] = "{scan_id}"
            options[f"累计参数_{source_mode}_{selection}"] = {
                "type": "input",
                "label": "要累计的已导出车库",
                "inputs": inputs,
                "pipeline_override": {"用户车库_累计已导出车库": {"custom_action_param": param}},
            }
    return options


def _duel_base_select_options() -> dict:
    # MaaFramework merges attach objects by field, including on the same
    # Resource. A disabled choice must explicitly undo the previous case.
    duel_defaults = dict(
        allow_start_race=False, prefer_revenge=True, prefer_sandbagger=True,
        max_steps=40, defense_only=False, inspect_only=False, lineup_only=False,
        pause_at_three=False, finish_at_three=False, hold_for_sunday=False,
    )
    table = {
        "擂台运行": {
            "只读检查": {"mode": "observe_only"},
            "下防（进组即停）": {"mode": "sandbag_daily", "allow_start_race": True, "defense_only": True, "max_steps": 40},
            "仅查看对手（不挑战）": {"mode": "sandbag_daily", "inspect_only": True, "prefer_revenge": False, "prefer_sandbagger": False},
            "实战（下防和进攻）": {"mode": "sandbag_daily", "allow_start_race": True, "prefer_revenge": False, "max_steps": 240},
            "实战（三胜提前核验）": {"mode": "sandbag_daily", "allow_start_race": True, "prefer_revenge": False, "max_steps": 240, "pause_at_three": True},
            "实战（三胜自动完成）": {"mode": "sandbag_daily", "allow_start_race": True, "prefer_revenge": False, "max_steps": 240, "finish_at_three": True},
            "进攻配车后停": {"mode": "sandbag_daily", "lineup_only": True},
            "卡擂台（周日进组）": {"mode": "qualifier_hold", "allow_start_race": True, "defense_only": True, "prefer_revenge": False, "hold_for_sunday": True},
        },
        "提交资格赛": {"不提交": {"allow_submit_qualification": False}, "完成后进组": {"allow_submit_qualification": True}},
        "顶号处理": {"停止任务": {"phone_minutes": 0}, **{f"{m}分钟后重连": {"phone_minutes": m} for m in (10, 30, 60)}},
        "定时下防": {
            "关闭": {"scheduled": False, "confirmed_only": False},
            "按时执行": {"scheduled": True, "confirmed_only": False},
            "到点只打明确下防（保票）": {"scheduled": True, "confirmed_only": True},
        },
        "下防小时": {f"{h:02d} 时": {"hour": h} for h in range(24)},
        "下防分钟": {f"{m:02d} 分": {"minute": m} for m in range(60)},
        "金币换对手": {
            "关闭": {"allow_coin_refresh": False, "refresh_per_attack": False, "daily_coin_refresh_limit": 5},
            "每票最多刷新 5 次": {"allow_coin_refresh": True, "refresh_per_attack": True, "daily_coin_refresh_limit": 5},
        },
        "本轮购票": {
            "关闭": {"daily_blue_tickets": False},
            "零票买1张，仅左侧蓝币（逐档核价），每日最多5张": {"daily_blue_tickets": True},
        },
    }
    options: dict = {}
    for label, cases in table.items():
        if label == "擂台运行":
            cases = {name: {**duel_defaults, **params} for name, params in cases.items()}
        options[label] = {
            "type": "select",
            "default_case": next(iter(cases)),
            "cases": [
                {"name": name, "pipeline_override": {"对决_配置_" + label: {"attach": params}}}
                for name, params in cases.items()
            ],
        }
    return options


def _duel_and_channel_options() -> dict:
    options = _duel_base_select_options()
    options["下防小时"]["default_case"] = "20 时"
    options["定时下防"]["label"] = "定时下防与进攻"
    options["定时下防"]["description"] = "按电脑时间执行一次。保票只打至少 3 辆 C 或 D 级车的对手，不刷新、不购票。"
    options["金币换对手"]["label"] = "金币刷新"
    options["金币换对手"]["description"] = "优先找下防，每次刷新最多花 20 万金币。"
    options["擂台运行"]["default_case"] = "实战（下防和进攻）"
    options["擂台进组时间"] = {
        "type": "input",
        "label": "进组时间（北京时间）",
        "description": "提前打完五场资格赛，保留成绩。周日按设定时间提交，进组后停止。不进攻、不刷新、不购票。停止任务会取消等待。",
        "inputs": [{
            "name": "hold_clock",
            "label": "进组时间（北京时间）",
            "default": "23:44:00",
            "pipeline_type": "string",
            "verify": r"^23:4[34]:[0-5][0-9]$",
            "pattern_msg": "可设 23:43:00 至 23:44:59。错过提交时间不补点。",
        }],
        "pipeline_override": {"对决_配置_进组时间": {"attach": {"hold_clock": "{hold_clock}"}}},
    }
    for case in options["擂台运行"]["cases"]:
        hold = case["name"] == "卡擂台（周日进组）"
        if hold:
            case["option"] = ["擂台进组时间"]
        # A single running custom action can span the week. Reset the old
        # timeout explicitly on the same native Resource after a mode change.
        case["pipeline_override"]["对决_日常入口"] = {"timeout": 691200000 if hold else 108000000}
    options["顶号处理"]["label"] = "账号冲突"
    options["顶号处理"]["description"] = "等待后仍有账号冲突时重连一次，可能使手机掉线。"
    options["提交资格赛"]["label"] = "资格赛进组"
    options["提交资格赛"]["cases"][0]["label"] = "自动进组（默认）"
    options["本轮购票"]["label"] = "每日购票"
    options["本轮购票"]["cases"][1]["label"] = "无券时买 1 张（每天最多 5 张）"
    options["本轮购票"]["description"] = "只用左侧蓝币，前三张分别为 40、50、60，之后每张最多 100，报价不明就停。"
    options["擂台选车依据"] = {
        "type": "select",
        "label": "选车依据",
        "default_case": "原车库（默认）",
        "cases": [
            {"name": "原车库（默认）", "pipeline_override": {"对决_配置_选车依据": {"attach": {"garage_source": "legacy"}}}},
            {"name": "指定账号的最近扫描", "option": ["擂台车库账号"],
             "pipeline_override": {"对决_配置_选车依据": {"attach": {"garage_source": "scan"}}}},
        ],
    }
    options["擂台车库账号"] = {
        "type": "input",
        "label": "账号标签",
        "inputs": [dict(_ACCOUNT_INPUT)],
        "description": "只读取该标签最近一次扫描。未导出则停止，选车时再核对实车。",
        "pipeline_override": {"对决_配置_车库账号": {"attach": {"account_label": "{account_label}"}}},
    }
    options[DEFENSE_OPTION] = {
        "type": "select",
        "cases": [
            {
                "name": label,
                "pipeline_override": {
                    "对决_防守自动规划入口": {"custom_action_param": {"class": cls, "mode": "plan", "strategy": "weakest_current", "max_pages": 25}},
                    "对决_防守自动配置入口": {"custom_action_param": {"class": cls, "mode": "apply", "strategy": "weakest_current", "max_pages": 25}},
                },
            }
            for cls, label in (("D", "D 级（默认）"), ("C", "C 级"), ("B", "B 级"), ("A", "A 级"), ("S", "S 级"), ("R", "R 级"))
        ],
    }
    options["游戏渠道"] = {
        "type": "select",
        "default_case": "自动",
        "cases": [
            {"name": channel, "pipeline_override": {"国服_开始唤醒": {"custom_action_param": {"channel": channel}}}}
            for channel in (
                "自动", "华为", "九游", "OPPO", "TapTap", "小米",
                "Vivo", "九游官包", "应用宝", "4399", "TapTap官包",
                "B服官包", "B服共存", "仅检测",
            )
        ],
    }
    return options


def build_options() -> dict:
    options: dict = _build_mp_universal_options()
    options["刷满之后"] = {
        "type": "select",
        "label": "刷满之后",
        "default_case": "结束任务",
        "cases": [
            {"name": "结束任务", "pipeline_override": {"多人_全部刷满入口": {"custom_action_param": {"mode": "all_milestones"}}}},
            {"name": "循环车辆战利品", "pipeline_override": {"多人_全部刷满入口": {"custom_action_param": {"mode": "all_then_loot"}}}},
        ],
    }
    options.update(_daily_event_options())
    options.update(_season_and_condition_options())
    options.update(_routine_and_cycle_options())
    options.update(_user_garage_options())
    options.update(_duel_and_channel_options())
    options["多人_运行模式"]["cases"].reverse()  # retain preview at legacy index zero
    for name, limit in ROTATING_SERIES.items():
        options.update(_series_options(name, limit))
    return options


__all__ = [
    "AVAILABLE_TICKETS_MODE",
    "_build_mp_universal_options",
    "_daily_event_options",
    "_reward_options",
    "_series_options",
    "build_options",
]
