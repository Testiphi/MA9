"""Foreground desktop exercise of the same cycle as the overlay, with no full-score override."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))


def run_cycle(context, root, log, args):
    from ma9_agent.android_host import AndroidHostSession
    from ma9_agent.basic_cycle import BasicCycle, scope_for_exclusions
    from ma9_agent.webhook_notifier import WebhookConfig

    if args.mode not in ("check", "once", "regular"):
        raise ValueError("桌面验证只接受预演、常规一轮、常规两小时")
    placement = getattr(args, "trial_placement_once", False) is True
    excluded = tuple(getattr(args, "skip_mp", ()) or ())
    if any(key not in ("classic", "trial") for key in excluded) or (placement and "trial" in excluded):
        raise ValueError("已跳过的多人项目不可申请定级")
    if placement and args.mode != "once":
        raise ValueError("首次定级只能配合显式单轮验收")
    if placement and (root / "debug/basic_cycle/trial_placement_used.json").exists():
        raise ValueError("本次首次定级授权已使用")
    if WebhookConfig.load(root, context).enabled:
        raise ValueError("本地验证不使用外部推送")
    def stop():
        return (log / "STOP").exists() or bool(args.stop_file and args.stop_file.exists())

    host = AndroidHostSession(root, root, desktop_context=context, stop_fn=stop, log_fn=print)
    # One process owns one worker. FINISH is a graceful boundary, STOP is immediate.
    reconnect_used = False
    # Exclusions apply to the fresh checks and carry forward through every lap.
    # They confer no start permission and cannot resume an earlier worker.
    scope = scope_for_exclusions(excluded)
    check_stops = {}
    preview = None
    target_races = getattr(args, "target_races", None)
    for kind in (["check"] if args.mode == "check" else ["check", args.mode]):
        policy = "stop" if reconnect_used else args.account_conflict_policy
        cycle = BasicCycle(root, kind, policy, scope=scope,
                           target_races=None if kind == "check" else target_races)
        cycle.finish_fn = (log / "FINISH").is_file
        cycle.desktop_dispatch = True
        print(f"[三项轮转] {kind} · {cycle.log.name}", flush=True)
        context.basic_cycle = cycle
        emergency = False
        close_reason = None
        try:
            if placement and kind == "once":
                cycle.allow_trial_placement_once(preview)
                check_stops.pop("trial", None)
            for event, reason in check_stops.items():
                cycle.stop_event(event, reason)
            while not host.port.stopping():
                if cycle.poll_finish():
                    close_reason = "finish_requested"
                    print("[三项轮转] [在途收尾] 已在任务边界停止", flush=True)
                    return True
                job = json.loads(cycle.take_json())
                if job.get("done"):
                    print(job["summary"], flush=True)
                    break
                if "wait" in job:
                    time.sleep(min(1., job["wait"]))
                    continue
                params = job["params"]
                print(f"[三项轮转] 第{job['lap']}轮 · {job['task_id']} · {params.get('event','')} · {params['mode']}",
                      flush=True)
                from ma9_agent.android_host_ext import cycle_rating_result
                result = cycle_rating_result(host.run_task(job["task_id"], params))
                print(result.summary, flush=True)
                if not result.ok or result.status not in ("completed", "skipped"):
                    reason = str(result.stop_reason or result.status or "safety_stopped")
                    cycle.record("safety_stop", status=result.status, reason=reason)
                    cycle.emergency_stop(reason)
                    emergency = True
                    close_reason = reason
                    return False
                hint = cycle.accept_json(result.to_json())
                if hint:
                    print(hint, flush=True)
            if host.port.stopping():
                cycle.emergency_stop("user_stop")
                emergency = True
                close_reason = "user_stop"
                return False
            if kind == "check":
                check_stops = {k: v for k, v in cycle.blocked.items() if k not in excluded}
                preview = cycle
            reconnect_used = reconnect_used or cycle.reconnect_used
        finally:
            cycle.close(stop_reason=close_reason, emergency=emergency)
            context.basic_cycle = None
    return True


def main():
    if __package__:
        from .run_daily_events import run_device
    else:
        from run_daily_events import run_device

    parser = argparse.ArgumentParser(description="多人上 → 多人中 → 车辆战利品，常规满分跳过")
    parser.add_argument("--adb", required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--mode", choices=["check", "once", "regular"], default="check",
                        help="仅预演 / 预演后常规一轮 / 预演后两小时")
    parser.add_argument("--target-races", type=int, default=None,
                        help="按已结算总数停机（如 10 表示满 10 局即停，不预留第 11 局）")
    parser.add_argument("--account-conflict-policy", choices=["stop", "30m", "60m"], default="30m")
    parser.add_argument("--skip-mp", action="append", choices=("classic", "trial"), default=[],
                        help="整轮跳过指定多人项目，预演和实车都不下发，可重复指定。此类长测不解锁整夜模式")
    parser.add_argument("--trial-placement-once", action="store_true",
                        help="仅限明确授权的电脑单轮验收，预演核对后允许未排名试驾首次定级 1 局")
    parser.add_argument("--stop-file", type=Path)
    args = parser.parse_args()
    args.log_dir = ROOT / "debug" / "desktop_cycle"
    return run_device(args, run_cycle)


if __name__ == "__main__":
    raise SystemExit(main())
