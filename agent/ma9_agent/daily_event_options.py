"""Decode independent MFA options without starting a framework or agent server."""
from __future__ import annotations

import json


def daily_event_options(context, raw):
    from types import SimpleNamespace
    params = json.loads(raw or "{}")
    if not isinstance(params, dict):
        raise ValueError("每日赛事选项无效")
    if (params == {"kind": "claim", "rounds": 0} and type(params["rounds"]) is int):
        return SimpleNamespace(event="cups", rounds=0, refill=False, mode="claim")
    kind, rounds = params.get("kind"), params.get("rounds", 0)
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
        return ((context.get_node_data(name) or {}).get("attach") or {}).get(key, default)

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
    supply = (context.get_node_data(prefix+"_补票") or {}).get("attach") or {}
    refill = supply.get("refill", False)
    wait = kind == "hunt" and supply.get("wait_recovery", False)
    claim = kind == "cup" and option("每日杯赛_旧奖励", "claim_old", False)
    retry = kind == "cup" and option("每日杯赛_补试", "retry_close", False)
    pin = kind == "hunt" and option("每日寻车_目标", "pin", False)
    if (any(type(value) is not bool for value in (refill, wait, claim, retry, pin)) or (refill and wait)
            or (kind == "cup" and event not in ("cups", *"DCBAS"))):
        raise ValueError("每日赛事授权或赛事范围无效")
    car = option("每日寻车_指定车型", "model", None) if pin else None
    if pin and (not isinstance(car, str) or not car.strip()):
        raise ValueError("请填写寻车活动的完整英文车名")
    return SimpleNamespace(event=event, rounds=rounds, refill=refill and rounds > 0,
                           wait_recovery=wait and rounds > 0,
                           mode="race" if rounds else "preview", claim_old=claim and rounds > 0,
                           retry_close=retry and rounds > 0, hunt_car=car)
