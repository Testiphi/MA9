"""Strict opt-in modes and data-only, stage-specific route overrides."""

import json
import re
from copy import deepcopy
from types import SimpleNamespace

from .race_strategy_schema import validate_track_strategy_v2


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("特赛配置包含重复字段")
        result[key] = value
    return result


def refill_budget(args):
    enabled = getattr(args, "refill", False)
    limit = getattr(args, "refill_limit", None)
    if limit is None:
        limit = 1 if enabled else 0
    if (
        type(enabled) is not bool
        or type(limit) is not int
        or not 0 <= limit <= 5
        or enabled != bool(limit)
        or enabled
        and not (args.mode == "race" and args.rounds > 0)
    ):
        raise ValueError("特赛补票必须显式开启，且每次任务限 1 至 5 次")
    return limit


def wait_budget(args):
    minutes = getattr(args, "wait_minutes", 0)
    if (
        type(minutes) is not int
        or not 0 <= minutes <= 120
        or minutes
        and (not args.auto or args.mode != "race" or args.refill)
    ):
        raise ValueError("等待自然回油仅适用于不补票的自动推进，最多累计 120 分钟")
    return minutes * 60


def ticket_wait_budget(args):
    """Source-only opt-in. A wait can never be combined with a refill."""
    minutes = getattr(args, "ticket_wait_minutes", 0)
    if (type(minutes) is not int or not 0 <= minutes <= 120
            or minutes and (getattr(args, "auto", None) is not True or args.mode != "race"
                            or not args.rounds or getattr(args, "stage", None) is not None
                            or getattr(args, "backfill", False) or args.refill
                            or getattr(args, "refill_limit", None))):
        raise ValueError("--ticket-wait-minutes 0..120 (--mode race --auto, no --refill/--stage/--backfill)")
    return minutes * 60


def player_options(raw):
    values = json.loads(raw or '{"plan":"preview"}', object_pairs_hook=unique_fields)
    limits = {"preview": 0, "available": 0, "wait": 0, "once": 1, "five": 5}
    if (
        not isinstance(values, dict)
        or set(values) != {"plan"}
        or type(values["plan"]) is not str
        or values["plan"] not in limits
    ):
        raise ValueError("未知的特赛模式或票券授权")
    plan = values["plan"]
    race = plan != "preview"
    return SimpleNamespace(
        event="hunt",
        mode="race" if race else "inspect",
        rounds=120 if race else 0,
        preview_car=not race,
        auto=race,
        backfill=False,
        wait_minutes=60 if plan == "wait" else 0,
        stage=None,
        refill=limits[plan] > 0,
        refill_limit=limits[plan],
        stop_file=None,
        evidence=False,
    )


def load_overrides(root):
    path = root / "config" / "n74-routes.json"
    if not path.exists():
        return {}
    if path.stat().st_size > 2_000_000:
        raise ValueError("特赛路线文件过大")
    spec = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)
    if not isinstance(spec, dict) or set(spec) != {"N74"} or type(spec["N74"]) is not list:
        raise ValueError("特赛路线必须使用 N74 列表")
    result = {}
    for item in spec["N74"]:
        if not isinstance(item, dict) or set(item) != {"stage", "car", "rating", "condition", "strategy"}:
            raise ValueError("特赛路线字段不完整")
        stage, car, rating, goal = (item[k] for k in ("stage", "car", "rating", "condition"))
        if (
            type(stage) is not int
            or not 2 <= stage <= 20
            or stage % 5 == 1
            or stage in result
            or type(rating) is not int
            or not 0 < rating < 10000
            or not all(type(v) is str and v.strip() for v in (car, goal))
        ):
            raise ValueError("特赛路线必须唯一绑定非排名阶段、车名、性能分与条件")
        plan = item["strategy"]
        validate_track_strategy_v2(plan)
        if type(plan.get("event_id")) is not int or not plan["actions"]:
            raise ValueError("特赛路线缺少地图编号或驾驶动作")
        if any(a["action"] == "tap" or "target" in a for a in plan["actions"]):
            raise ValueError("特赛路线仅支持驾驶动作，不接受坐标点击")
        result[stage] = item
    return result


def eligible_override(item, goals):
    """Never sacrifice a score condition for a stunt, even with a local file."""
    if not item:
        return False
    label = item["condition"]
    if label not in goals or goals[label][0] >= goals[label][1]:
        return False
    score = r"比赛用时|时间纪录|限时|赢得比赛|名次|排名"
    if re.search(score, label):
        return True
    return all(
        a == b
        or re.search(r"漂移|水平螺旋|360|氮气|桶滚|特技|腾空时间|完美驾驶|完成比赛", k)
        and not re.search(score, k)
        for k, (a, b) in goals.items()
    )


def match_override(item, ready, goals, plan):
    if not item or not plan or (ready.car, ready.rating) != (item["car"], item["rating"]):
        return None
    if not eligible_override(item, goals):
        return None
    special = item["strategy"]
    if any(plan.get(k) != special.get(k) for k in ("city", "track", "event_id")):
        return None
    # Inherit the bound map's evidence and metadata. The file is driving data only.
    copy = deepcopy(plan)
    for key in ("actions", "nitro_policy"):
        if key in special:
            copy[key] = deepcopy(special[key])
    validate_track_strategy_v2(copy)
    return copy
