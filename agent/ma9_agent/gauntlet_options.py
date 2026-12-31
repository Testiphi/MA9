"""Decode the Gauntlet form without letting a hidden control change another mode."""
from __future__ import annotations

from .task_options import attachment
from .user_garage_processing import select_session

SOURCE_HELP = "只读取该标签最近一次扫描。未导出则停止，选车时再核对实车。"

_FIELDS = {
    "擂台运行": ("mode", "allow_start_race", "prefer_revenge", "max_steps", "defense_only",
                "inspect_only", "prefer_sandbagger", "lineup_only", "one_race", "pause_at_three", "finish_at_three",
                "hold_for_sunday", "sandbag_mode"),
    "提交资格赛": ("allow_submit_qualification",),
    "定时下防": ("confirmed_only",),
    "金币换对手": ("allow_coin_refresh", "daily_coin_refresh_limit", "refresh_per_attack"),
    "本轮购票": ("daily_blue_tickets",),
    "顶号处理": ("phone_minutes",),
}


def finish_at_three(params):
    """Sandbag mode always requests the three-win stop, even with a default false checkbox."""
    keys = ("sandbag_mode", "finish_at_three")
    if any(key in params and type(params[key]) is not bool for key in keys):
        raise ValueError("擂台下防和三胜收手必须为布尔值")
    return any(params.get(key) is True for key in keys)


def live_daily(params):
    return (params.get("mode") == "sandbag_daily" and params.get("allow_start_race") is True
            and not any(params.get(key) for key in ("inspect_only", "lineup_only", "one_race")))


def resolve_gauntlet_options(context, base):
    if not isinstance(base, dict):
        raise ValueError("invalid gauntlet options")
    params = dict(base)

    def read(label):
        return attachment(context, "对决_配置_" + label, error="invalid gauntlet options")

    for label, keys in _FIELDS.items():
        attach = read(label)
        if label == "擂台运行" and "mode" in attach:
            for key in keys:
                params.pop(key, None)
        if label == "本轮购票" and "daily_blue_tickets" in attach:
            params["allow_ticket_fill"] = False
        for key in keys:
            if key not in attach:
                continue
            value = attach[key]
            if key == "mode":
                valid = value in ("observe_only", "sandbag_daily", "qualifier_hold")
            elif key == "max_steps":
                valid = type(value) is int and 1 <= value <= 240
            elif key == "daily_coin_refresh_limit":
                valid = type(value) is int and 0 <= value <= 5
            elif key == "phone_minutes":
                valid = type(value) is int and value in (0, 10, 30, 60)
            else:
                valid = type(value) is bool
            if not valid:
                raise ValueError("invalid gauntlet options")
            params[key] = value
    if finish_at_three(params) and params.get("sandbag_mode"):
        if params.get("mode") != "sandbag_daily":
            raise ValueError("下防打擂台仅适用于擂台日常")
        params.update(finish_at_three=True, prefer_sandbagger=True)
    # Existing script calls can still pass a fixed (label, scan_id) pair.
    # A visible MFA selection always wins over a saved/hidden child.
    selection = read("选车依据")
    source = selection.get("garage_source", params.get("garage_source"))
    if "garage_source" in selection or "garage_source" in params:
        if source not in ("legacy", "scan"):
            raise ValueError(SOURCE_HELP)
        params.pop("garage_account_label", None)
        params.pop("garage_scan_id", None)
        params["garage_source"] = source
        if source == "scan":
            label = (read("车库账号").get("account_label") if "garage_source" in selection
                     else base.get("garage_account_label"))
            if not isinstance(label, str) or not label.strip() or label.strip() == "{account_label}":
                raise ValueError(SOURCE_HELP)
            params["garage_account_label"] = label.strip()
    if params.get("hold_for_sunday") is True:
        from .gauntlet_hold import validate_clock
        if (params.get("mode") != "qualifier_hold" or params.get("allow_start_race") is not True
                or params.get("defense_only") is not True
                or any(params.get(k) for k in ("inspect_only", "lineup_only", "one_race"))):
            raise ValueError("invalid gauntlet options")
        clock = attachment(context, "对决_配置_进组时间", keys={"hold_clock"}, required=True, error="hold_time_invalid")
        params.update(hold_clock=validate_clock(clock.get("hold_clock")),
                      allow_submit_qualification=False, snipe_submit_now=False, submit_improved_defense=False,
                      confirmed_only=False, prefer_revenge=False, phone_minutes=0,
                      daily_blue_tickets=False, allow_ticket_fill=False, allow_coin_refresh=False,
                      refresh_per_attack=False, pause_at_three=False, finish_at_three=False)
    elif live_daily(params):
        params["allow_submit_qualification"] = True
    if (params.get("confirmed_only") is True or params.get("inspect_only") or params.get("lineup_only")
            or params.get("mode") == "observe_only" or params.get("allow_start_race") is False):
        params.update(allow_coin_refresh=False, refresh_per_attack=False, daily_blue_tickets=False,
                      allow_ticket_fill=False)
    return params


def bind_garage(root, params):
    """Pin the label once at execution, before navigation and across reconnects."""
    if params.get("garage_source") != "scan":
        return params
    try:
        folder, session = select_session(root, params.get("garage_account_label"))
        if session.get("export_written") is not True or not (folder / "garage.json").is_file():
            raise ValueError(SOURCE_HELP)
    except (ValueError, OSError, KeyError, AttributeError, TypeError):
        raise ValueError(SOURCE_HELP) from None
    return dict(params, garage_scan_id=session["scan_id"], garage_account_label=session["account_label"])
