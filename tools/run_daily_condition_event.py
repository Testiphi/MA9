"""Standalone CLI runner for reusable Condition-Reward Daily Events (每日条件赛事, e.g. 冬至庆典)."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace

from maa.custom_action import CustomAction
from maa.resource import Resource
from maa.tasker import Tasker

if __package__:
    from .desktop_device import desktop_controller, load_desktop_resource
else:
    from desktop_device import desktop_controller, load_desktop_resource

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.daily_condition_event import run_daily_condition_event
from ma9_agent.mp_continuation import exclusive


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--adb", help="Path to adb.exe (auto-detected if omitted)")
    p.add_argument("--address", default=os.getenv("MA9_ADB_ADDRESS"))
    p.add_argument("--mode", choices=["inspect", "race"], default="inspect")
    p.add_argument("--rounds", type=int, default=0)
    p.add_argument("--keyword", default=None, help="Optional Chinese event title keyword (e.g. 冬至庆典)")
    args = p.parse_args()
    if not (args.address or "").strip():
        p.error("pass --address or set MA9_ADB_ADDRESS")

    ctrl = desktop_controller(args.adb, args.address)
    if not ctrl.post_connection().wait().succeeded:
        raise SystemExit(f"Failed to connect ADB at {args.address}")

    Tasker.set_log_dir(str(ROOT / "debug/maafw/daily_condition"))
    res = Resource()
    load_desktop_resource(res, ROOT / "assets/resource")
    res.override_pipeline(
        {"dc_entry": {"recognition": "DirectHit", "action": "Custom", "custom_action": "ma9_dc_cli"}}
    )

    rounds = args.rounds if args.mode == "race" else 0
    if args.mode == "race" and rounds <= 0:
        rounds = 5
    opts = SimpleNamespace(
        kind="daily_condition",
        event="hunt",
        mode=args.mode,
        rounds=rounds,
        preview_car=args.mode != "race",
        auto=False,
        backfill=False,
        wait_minutes=0,
        stage=None,
        refill=False,
        refill_limit=0,
        car=None,
        event_keyword=args.keyword,
        stop_file=None,
        evidence=False,
    )

    class DailyConditionCliAction(CustomAction):
        def run(self, context, argv) -> bool:
            del argv
            log = ROOT / "debug/daily_condition" / str(time.time_ns())
            log.mkdir(parents=True, exist_ok=True)
            with exclusive(ROOT / "debug"):
                return bool(run_daily_condition_event(context, ROOT, log, opts))

    res.register_custom_action("ma9_dc_cli", DailyConditionCliAction())
    tasker = Tasker()
    tasker.bind(res, ctrl)
    ok = tasker.post_task("dc_entry").wait().succeeded
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
