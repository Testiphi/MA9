"""Decode independent MFA options without starting a framework or agent server."""
from __future__ import annotations

from types import SimpleNamespace

from .task_options import action_object, attachment


def daily_event_options(context, raw, *, entry=None):
    params = action_object(raw, error="每日赛事选项无效")
    kind, rounds = params.get("kind"), params.get("rounds", 0)
    if entry is not None and entry != ("每日寻车_入口" if kind == "hunt" else "每日杯赛_入口"):
        raise ValueError("每日赛事选项无效")
    if (params == {"kind": "claim", "rounds": 0} and type(params["rounds"]) is int):
        return SimpleNamespace(event="cups", rounds=0, refill=False, mode="claim")
    if set(params) - {"kind", "rounds"} or kind not in ("hunt", "cup"):
        raise ValueError("每日赛事选项无效")

    if rounds == "available":
        # MFA retains hidden child values when switching modes. No saved
        # purchase, claim, vehicle or grade override belongs to this preset.
        cup = kind == "cup"
        return SimpleNamespace(event="cups" if cup else "hunt", rounds=25 if cup else 10,
                               refill=False, mode="race", claim_old=False, retry_close=cup,
                               hunt_car=None, available_only=True, wait_recovery=False)

    def option(name, key, default):
        data = attachment(context, name, keys=(key,), error="每日赛事选项无效")
        return data.get(key, default)

    prefix = "每日寻车" if kind == "hunt" else "每日杯赛"
    maximum = 10 if kind == "hunt" else 25
    if rounds == "configured":
        rounds = option(prefix+"_局数", "rounds", None)
        if rounds == "custom":
            rounds = option(prefix+"_自定义局数", "rounds", None)
        if type(rounds) is not int or not 1 <= rounds <= maximum:
            raise ValueError(f"请设置 1 至 {maximum} 场的实战上限")
    elif type(rounds) is not int or rounds not in (
            (0, 1, 3, 5, 10) if kind == "hunt" else (0, 1, 5, 10, 25)):
        raise ValueError("每日赛事选项无效")

    event = "hunt" if kind == "hunt" else option("每日杯赛_范围", "grade", "D")
    # Preview keeps the visible event/vehicle branch only. Do not even read
    # stale purchase, claim or retry controls from a previous live run.
    supply = attachment(context, prefix+"_补票", keys=("refill", "wait_recovery") if kind == "hunt" else ("refill",),
                        error="每日赛事授权或赛事范围无效") if rounds else {}
    refill = supply.get("refill", False)
    wait = kind == "hunt" and supply.get("wait_recovery", False)
    claim = rounds > 0 and kind == "cup" and option("每日杯赛_旧奖励", "claim_old", False)
    retry = rounds > 0 and kind == "cup" and option("每日杯赛_补试", "retry_close", False)
    pin = kind == "hunt" and option("每日寻车_目标", "pin", False)
    if (any(type(value) is not bool for value in (refill, wait, claim, retry, pin)) or (refill and wait)
            or (kind == "cup" and event not in ("cups", *"DCBAS"))):
        raise ValueError("每日赛事授权或赛事范围无效")
    car = option("每日寻车_指定车型", "model", None) if pin else None
    if pin and (not isinstance(car, str) or not car.strip() or car.strip() == "{model}"):
        raise ValueError("请填写寻车活动的完整英文车名")
    return SimpleNamespace(event=event, rounds=rounds, refill=refill and rounds > 0,
                           wait_recovery=wait and rounds > 0,
                           mode="race" if rounds else "preview", claim_old=claim and rounds > 0,
                           retry_close=retry and rounds > 0, hunt_car=car)


def daily_loot_options(context, raw):
    params = action_object(raw, error="每日赛事选项无效")
    rounds = params.get("rounds", 0)
    if (set(params) - {"rounds"} or type(rounds) is not int
            or rounds not in (-1, 0, 1, 3, 5, 10, 20, 50, 100)):
        raise ValueError("每日赛事选项无效")
    # Previous diagnostic packages still have an optional track restriction.
    data = attachment(context, "每日车辆战利品_赛道", keys=("track",), error="每日赛事选项无效") if rounds else {}
    track = data.get("track", "")
    if not isinstance(track, str):
        raise ValueError("每日赛事选项无效")

    def live_flag(node, field):
        if not rounds:
            return False
        data = attachment(context, "每日车辆战利品_" + node, keys=(field,), error="每日赛事选项无效")
        value = data.get(field, False)
        if type(value) is not bool:
            raise ValueError("每日赛事选项无效")
        return value

    return SimpleNamespace(mode="race" if rounds else "preview", track=track.strip() or "自动识别",
                           rounds=rounds or 1, auto_navigate=True,
                           require_milestones=live_flag("开始条件", "require_milestones"),
                           restart_missing=live_flag("重启", "restart_missing"))
