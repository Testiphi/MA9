"""Shared lifecycle for ticket-based actions. Each mode owns its option decoder and runner."""
from __future__ import annotations

import time

from .daily_event_options import daily_event_options, daily_loot_options
from .mp_control import stopping

_ENTRIES = {
    "赛季_N74入口": ("n74", "特赛核验"),
    "赛季_特殊赛事入口": ("special_event", "特殊赛事核验"),
    "赛季_周末爆冲入口": ("weekend_rampage", "周末爆冲核验"),
    "每日条件_入口": ("daily_condition", "条件赛事核验"),
    "赛季_狂飙寻宝入口": ("treasure_hunt", "狂飙寻宝核验"),
    "通用_免费福利入口": ("free_rewards", "免费福利核验"),
    "通用_日常收尾入口": ("daily_routine", "日常收尾核验"),
    "每日杯赛_入口": ("daily_events", "每日赛事核验"),
    "每日寻车_入口": ("daily_events", "每日赛事核验"),
    "每日车辆战利品_入口": ("daily_loot", "车辆战利品"),
}


def _resolve(context, entry, raw):
    if entry == "赛季_N74入口":
        from .n74 import run
        from .n74_options import player_options
        return run, player_options(raw), "核对 N VISION 74"
    if entry in ("赛季_特殊赛事入口", "赛季_周末爆冲入口"):
        from .season_special import run_season_event, season_event_options
        options = season_event_options(context, raw, entry=entry)
        message = "定位周末爆冲" if entry == "赛季_周末爆冲入口" else "定位特殊赛事"
        return run_season_event, options, message
    if entry == "每日条件_入口":
        from .daily_condition_event import daily_condition_options, run_daily_condition_event
        return run_daily_condition_event, daily_condition_options(context, raw, entry=entry), "定位每日条件赛事"
    if entry == "赛季_狂飙寻宝入口":
        from .treasure_hunt import run_treasure_hunt_task, treasure_hunt_options
        return run_treasure_hunt_task, treasure_hunt_options(context, raw, entry=entry), "定位狂飙寻宝"
    if entry == "通用_免费福利入口":
        from .free_rewards import free_rewards_options, run_free_rewards_task
        return run_free_rewards_task, free_rewards_options(context, raw, entry=entry), "核对免费福利"
    if entry == "通用_日常收尾入口":
        from .daily_routine import routine_options, run_daily_routine_ticket_task
        return run_daily_routine_ticket_task, routine_options(context, raw), "赛后寻宝与免费福利收尾"
    if entry == "每日车辆战利品_入口":
        from .daily_loot import run
        return run, daily_loot_options(context, raw), None
    from .daily_events import run
    options = daily_event_options(context, raw, entry=entry)
    message = ("领取已结束排名奖励" if options.mode == "claim" else
               "定位寻车赛事" if options.event == "hunt" else "定位杯赛")
    return run, options, message


def _new_folder(parent):
    """A folder named after the time. The clock of Windows may stand still between two quick tasks."""
    parent.mkdir(parents=True, exist_ok=True)
    stamp = time.time_ns()
    while True:
        try:
            (parent / str(stamp)).mkdir()
            return parent / str(stamp)
        except FileExistsError:
            stamp += 1


def run_ticket_task(context, root, argv, family):
    from .mp_continuation import exclusive
    from .player_workflow import stage

    entry = getattr(argv, "node_name", None)
    if stopping(context) or entry not in _ENTRIES or _ENTRIES[entry][0] != family:
        return False
    log = _new_folder(root / "debug" / family)
    try:
        run, options, message = _resolve(context, entry, argv.custom_action_param)
        if stopping(context):
            return False
        if message:
            stage(message, evidence=str(log.relative_to(root)))
        with exclusive(root / "debug"):
            from .engine.bridge import gray_engine_enabled, run_desktop_daily
            if (family in ("daily_loot", "daily_events")
                    and getattr(options, "mode", "") in ("preview", "race")
                    and not any(getattr(options, flag, False) for flag in (
                        "refill", "claim_old", "retry_close", "wait_recovery", "available_only",
                    ))
                    and gray_engine_enabled(root, mode=family)):
                return not stopping(context) and run_desktop_daily(context, root, family, options)
            if (family == "daily_loot" and options.mode == "race" and options.rounds == 10
                    and options.track == "自动识别" and not options.require_milestones and not options.restart_missing):
                from .android_host import AndroidHostSession
                from .mp_runtime import _emit_mp_gui_log
                if stopping(context):
                    return False
                host = AndroidHostSession(root, root, desktop_context=context, stop_fn=lambda: stopping(context),
                                          log_fn=lambda msg: _emit_mp_gui_log(context, msg))
                result = host.run_desktop_loot_ten()
                if not result.ok or result.status not in ("completed", "skipped"):
                    raise RuntimeError(result.stop_reason or result.status)
                stage(result.summary, evidence="debug/desktop_runs")
                return True
            return not stopping(context) and run(context, root, log, options)
    except Exception as exc:
        stage(_ENTRIES[entry][1], reason=str(exc), evidence=str(log.relative_to(root)))
        (log / "stop.txt").write_text(str(exc), encoding="utf8")
        return False
