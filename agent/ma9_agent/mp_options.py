"""Classic multiplayer form. Decode only controls visible in the selected branch."""
from __future__ import annotations

import re

from .models import League
from .mp_car_policy import FULL_AND_LEAGUE, parse_custom_priority_cars
from .task_options import action_object, attachment


_ADVANCED_FLAGS = {
    "同屏快选": "zero_swipe_fast_reuse",
    "低段位兜底": "allow_lower_league_fallback",
    "低分兜底": "allow_rank_fallback",
    "仅拥有筛选": "ensure_owned_filter",
    "自动TD": "auto_enable_td",
    "空中防误触": "enable_aerial_guard",
    "视觉智能兜底": "smart_drive_fallback",
}

_TARGETS = {
    "none": (),
    "target_league": ("league",),
    "target_rating": ("rating",),
    "target_milestone": ("milestone",),
    "target_rank": ("rank",),
    "league_or_rank": ("league", "rank"),
    "league_and_rank": ("league", "rank"),
    "series_full": (),
    "series_full_or_legend": (),
    FULL_AND_LEAGUE: ("league",),
}
_NUMERIC_TARGETS = {"rating": ("目标评级分", 100, 9999), "milestone": ("目标里程碑", 10, 999999),
                    "rank": ("目标排名", 1, 999999)}
_LEAGUES = tuple(item.label for item in League)
# Older, unversioned forms had a flat list. Keep the original precedence of
# the two round controls, but never transfer a permission across node labels.
_LEGACY_FIELDS = {
    "运行模式": ("allow_start_race", "resume_daily"),
    "运行局数": ("max_rounds", "idle_recovery"),
    "自定义局数": ("max_rounds",),
    "达标停止": ("stop_rule",),
    "目标段位": ("stop_target_league",),
    "目标评级分": ("stop_target_rating",),
    "目标里程碑": ("stop_target_milestone",),
    "目标排名": ("stop_target_rank",),
    "选车方案": ("car_selection_mode", "change_form", "favorite_group"),
    "用油方式": ("fuel_policy",),
    "自定义车单": ("custom_priority_cars",),
    "赛道策略": ("use_track_strategy", "strategy_source", "allowed_statuses"),
    "动态奖励": ("dynamic_reward_mode",),
    "动态奖励卡位": ("dynamic_reward_slot",),
    "动态奖励车名": ("dynamic_reward_cars",),
    "高级设置": (),
    "段位锁定": ("player_league",),
    **{key: (field,) for key, field in _ADVANCED_FLAGS.items()},
    "异常自愈上限": ("max_consecutive_errors",),
    "跑图磁带": ("record_race_tape", "upload_race_tape_enabled"),
    "磁带上传地址": ("upload_race_tape_url",),
}
MP_UNIVERSAL_CONFIG_NODES = tuple("多人_配置_" + name for name in _LEGACY_FIELDS)


def _flag(value):
    if type(value) is not bool:
        raise ValueError("invalid event choices")
    return value


def _choice(value, choices):
    if not isinstance(value, str) or value not in choices:
        raise ValueError("invalid event choices")
    return value


def _number(value, low, high):
    # Some hosts substitute a string for a pipeline integer input.
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,5}", value):
        value = int(value)
    if type(value) is not int or not low <= value <= high:
        raise ValueError("invalid event choices")
    return value


def _cars(value):
    if (not isinstance(value, str) or not parse_custom_priority_cars(value)
            or value.strip() in ("{custom_priority_cars}", "{dynamic_reward_cars}")):
        raise ValueError("invalid event choices")
    return value


def parse_favorite_group(value):
    """Accept a single host-substituted digit, never booleans or a clamped group."""
    return _number(0 if value == "0" else value, 0, 7)


def _with_group(context, params, value):
    group = params["favorite_group"] = parse_favorite_group(value)
    # ClassicHost builds its strategy from a fixed subset of options. The MFA
    # action context is shared with its selector and scoped to this invocation.
    if hasattr(context, "__dict__"):
        context.mp_favorite_group = group
    return params


def _change_policy(read, params):
    if params.get("car_selection_mode") == "rating_reverse":
        policy = read("倒序换车方式").get("fuel_policy", "smart")
        if policy not in ("smart", "auto"):
            raise ValueError("性能分倒序仅支持智能省时或每局从头重选")
    else:
        policy = _choice(read("换车方式").get("fuel_policy", "smart"), ("smart", "drain", "rotate", "advanced"))
        if policy == "advanced":
            policy = _choice(read("进阶换车方式").get("fuel_policy", "inherit"), ("inherit", "auto"))
    if policy == "inherit":
        params.pop("fuel_policy", None)
    else:
        params["fuel_policy"] = policy


def _race_options(read, params):
    rounds = read("运行局数")
    if _flag(rounds.get("use_custom_rounds", False)):
        params["max_rounds"] = _number(read("自定义局数").get("max_rounds"), 1, 9999)
    elif _flag(rounds.get("repeat_batches", False)):
        params["max_rounds"] = _number(rounds.get("max_rounds"), 20, 20)
        params["repeat_batches"] = True
        if _flag(rounds.get("idle_recovery", False)):
            params["idle_recovery"] = True
    else:
        params["max_rounds"] = _number(rounds.get("max_rounds", params.get("max_rounds", 1)), 1, 9999)

    rule = _choice(read("达标停止").get("stop_rule", "none"), _TARGETS)
    params["stop_rule"] = rule
    for target in _TARGETS[rule]:
        field = "stop_target_" + target
        if target == "league":
            params[field] = _choice(read("目标段位").get(field), _LEAGUES)
        else:
            label, low, high = _NUMERIC_TARGETS[target]
            params[field] = _number(read(label).get(field), low, high)

    track = read("赛道策略")
    if "use_track_strategy" in track:
        params["use_track_strategy"] = _flag(track["use_track_strategy"])
        if params["use_track_strategy"]:
            statuses = track.get("allowed_statuses", params.get("allowed_statuses", ["scouted", "verified_live"]))
            if statuses not in (["scouted", "verified_live"], ["verified_live"]):
                raise ValueError("invalid event choices")
            params.update(strategy_source=_choice(track.get("strategy_source", "all_261"), ("all_261",)),
                          allowed_statuses=list(statuses))

    mode = _choice(read("动态奖励").get("dynamic_reward_mode", "avoid_red_trade"),
                   ("avoid_red_trade", "by_car_name", "leftmost", "fixed_slot", "catalog"))
    params["dynamic_reward_mode"] = mode
    if mode == "fixed_slot":
        params["dynamic_reward_slot"] = _number(read("动态奖励卡位").get("dynamic_reward_slot"), 1, 5)
    elif mode == "by_car_name":
        params["dynamic_reward_cars"] = _cars(read("动态奖励车名").get("dynamic_reward_cars"))


def _advanced_options(read, params):
    if not _flag(read("高级设置").get("advanced_enabled", False)):
        return
    league = read("段位锁定").get("player_league", "")
    if league != "":
        params["player_league"] = _choice(league, _LEAGUES)
    for name, field in _ADVANCED_FLAGS.items():
        node = read(name)
        if field in node:
            params[field] = _flag(node[field])
    recovery = read("异常自愈上限")
    if "max_consecutive_errors" in recovery:
        errors = _number(recovery["max_consecutive_errors"], 0, 10)
        if errors not in (0, 1, 3, 5, 10):
            raise ValueError("invalid event choices")
        params["max_consecutive_errors"] = errors
    tape = read("跑图磁带")
    if "record_race_tape" in tape:
        params["record_race_tape"] = _flag(tape["record_race_tape"])
        if (params["allow_start_race"] and params["record_race_tape"]
                and _flag(tape.get("upload_race_tape_enabled", False))):
            url = read("磁带上传地址").get("upload_race_tape_url")
            if not isinstance(url, str) or not re.fullmatch(r"https://\S+", url):
                raise ValueError("invalid event choices")
            params.update(upload_race_tape_enabled=True, upload_race_tape_url=url)


def resolve_mp_loop_params(context, raw_custom_action_param):
    base = action_object(raw_custom_action_param)
    cache = {}

    def read(label):
        if label not in cache:
            cache[label] = attachment(context, "多人_配置_" + label)
        return cache[label]

    run = read("运行模式")
    version = run.get("mp_form_version", 1)
    if type(version) is not int or version not in (1, 2):
        raise ValueError("invalid event choices")
    if version == 1:
        params = dict(base)
        for name, keys in _LEGACY_FIELDS.items():
            data = read(name)
            params.update({key: data[key] for key in keys if key in data})
        if params.pop("change_form", False) is True:
            _change_policy(read, params)
        params.pop("repeat_batches", None)
        if params.get("allow_start_race") is not True or params.get("record_race_tape") is False:
            params.update(upload_race_tape_enabled=False, upload_race_tape_url="")
        return _with_group(context, params, params.get("favorite_group", 0))

    # Only shared defaults can outlive a branch change. This also isolates
    # preview from a saved resume token and a previous upload destination.
    params = {key: base[key] for key in (
        "max_rounds", "strategy_source", "allowed_statuses", "use_track_strategy",
        "ensure_owned_filter", "auto_enable_td", "enable_aerial_guard", "smart_drive_fallback",
        "max_consecutive_errors", "record_race_tape", "dynamic_reward_slot",
    ) if key in base}
    params.update(allow_start_race=_flag(run.get("allow_start_race", False)), stop_rule="none",
                  upload_race_tape_enabled=False, upload_race_tape_url="", dynamic_reward_mode="avoid_red_trade")
    if params["allow_start_race"]:
        _race_options(read, params)
        if params["dynamic_reward_mode"] == "catalog":
            from .mp_reward_options import interface_choices
            params["reward_choices"] = interface_choices(context)
    else:
        params["max_rounds"] = 1

    selection = read("选车方案")
    mode = _choice(selection.get("car_selection_mode", "smart_priority"),
                   ("smart_priority", "rating_reverse", "ordered_list", "custom_inline"))
    params["car_selection_mode"] = mode
    if mode == "custom_inline":
        params["custom_priority_cars"] = _cars(read("自定义车单").get("custom_priority_cars"))
    if _flag(selection.get("change_form", False)):
        _change_policy(read, params)
    else:
        # Forms predating the separate normal/reverse switching controls.
        old = read("用油方式")
        if "fuel_policy" in old:
            params["fuel_policy"] = _choice(old["fuel_policy"], ("smart", "rotate", "drain", "auto"))
    _advanced_options(read, params)
    value = selection.get("favorite_group", base.get("favorite_group", 0))
    return _with_group(context, params, value)
