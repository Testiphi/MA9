"""Run the state machine engine against one connected emulator.

Without --live no race is started. Every job ends before its Start button.
Without a choice of jobs it plays the trial series until its score is full or
its cars are empty, and then car loot. Classic only runs with --classic.

    python tools/run_engine.py --address 127.0.0.1:16384
    python tools/run_engine.py --address 127.0.0.1:16384 --series weekend trial --daily loot cups hunt
    python tools/run_engine.py --address 127.0.0.1:16384 --hours 24 --live

When a start could not be accounted for, everything stays locked. Look at the
game first. Only when no race is running, repeat the command with the number
from the message:

    python tools/run_engine.py --address 127.0.0.1:16384 --hours 24 --live --resolve-start 12
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
ENTRY, ACTION = "引擎_入口", "ma9_engine_run"


def parse(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--adb", type=Path, default=Path(os.environ.get("MA9_ADB_PATH", "adb")))
    parser.add_argument("--address", required=True)
    parser.add_argument("--daily", nargs="*", default=[], choices=("loot", "cups", "hunt"), metavar="EVENT")
    parser.add_argument("--series", nargs="*", default=[], choices=("trial", "weekend"), metavar="SERIES",
                        help="trial and weekend, in the order they should be played")
    parser.add_argument("--strong-cars-only", action="store_true",
                        help="in a series, wait for fuel instead of using a car below 90%% of its maximum")
    parser.add_argument("--classic", action="store_true", help="also play the classic series, after all others")
    parser.add_argument("--rating", type=int, help="stop classic at this rating")
    parser.add_argument("--milestone", type=int, help="stop classic at this score")
    parser.add_argument("--conflict", default="30m", choices=("30m", "60m", "immediate", "stop"),
                        help="how long to wait before signing in again when another device took the account over")
    parser.add_argument("--retry-refused", action="store_true",
                        help="try again after the server refused a match (now enabled by default)")
    parser.add_argument("--stop-on-refused", action="store_true",
                        help="halt immediately on the first refused match instead of backing off")
    parser.add_argument("--allow-rating-loss", action="store_true",
                        help="go on with a series after its rating or league fell")
    parser.add_argument("--resolve-start", type=int, metavar="ID",
                        help="a person checked that no race of this start is running")
    parser.add_argument("--hours", type=float, default=1.0)
    parser.add_argument("--state-dir", type=Path,
                        help="isolated folder for lock, engine ledger and MAA logs (for multi-device testing)")
    parser.add_argument("--live", action="store_true", help="really start races")
    args = parser.parse_args(argv)
    if not args.classic and (args.rating is not None or args.milestone is not None):
        parser.error("--rating and --milestone belong to --classic")
    if not args.classic and not args.daily and not args.series:
        args.series, args.daily = ["trial"], ["loot"]
    if not 0 < args.hours <= 24 * 14:
        parser.error("--hours must be between 0 and 336")
    return args


def options(args: argparse.Namespace) -> dict:
    """What the Agent receives. ``preview`` is always explicit."""
    goal = {k: v for k, v in (("rating", args.rating), ("milestone", args.milestone)) if v is not None}
    return dict(classic=goal if args.classic else None, daily=list(args.daily),
                series={name: dict(allow_weak=not args.strong_cars_only) for name in args.series},
                hours=args.hours, preview=not args.live, conflict=args.conflict,
                retry_refused=not args.stop_on_refused,
                protect_rating=not args.allow_rating_loss,
                **({} if args.resolve_start is None else dict(resolve_start=args.resolve_start)))


def main() -> int:
    args = parse()
    from maa.custom_action import CustomAction
    from maa.resource import Resource
    from maa.tasker import Tasker

    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "agent"))
    os.environ["MA9_PROJECT_ROOT"] = str(ROOT)
    from ma9_agent.engine.host import run_campaign
    from ma9_agent.engine.ledger import LedgerError, StartBlocked
    from ma9_agent.mp_continuation import Refused, exclusive
    from tools.desktop_device import desktop_controller, load_desktop_resource

    state_dir = args.state_dir.resolve() if args.state_dir else None
    lock_dir = state_dir or (ROOT / "debug")
    engine_dir = (state_dir / "engine") if state_dir else None
    maa_log_dir = (state_dir / "live_maa") if state_dir else (ROOT / "debug/live_maa")
    lock_dir.mkdir(parents=True, exist_ok=True)

    class _EngineRun(CustomAction):
        def run(self, context, argv):
            try:
                with exclusive(lock_dir):
                    report = run_campaign(context, ROOT, json.loads(argv.custom_action_param or "{}"),
                                          log=lambda line: print(line, flush=True), folder=engine_dir)
            except (Refused, ValueError, LedgerError, StartBlocked) as error:
                print(f"engine_refused: {error}", flush=True)
                return False
            print(json.dumps(dict(event="report", status=report.status, reason=report.reason, rounds=report.rounds),
                             ensure_ascii=False), flush=True)
            return report.status in ("finished", "deadline", "stopped")

    Tasker.set_log_dir(str(maa_log_dir))
    resource = Resource()
    load_desktop_resource(resource, ROOT / "assets/resource")
    if not resource.register_custom_action(ACTION, _EngineRun()):
        raise RuntimeError("register custom action failed")
    controller = desktop_controller(args.adb, args.address)
    controller.set_screenshot_target_short_side(720)
    if not controller.post_connection().wait().succeeded:
        raise RuntimeError("ADB connection failed")
    raw_res = getattr(controller, "resolution", None)
    if raw_res and len(raw_res) == 2 and raw_res[0] > raw_res[1] and (raw_res[0] / raw_res[1]) < (16 / 9 - 0.03):
        # 16:10 / 3:2 / 4:3 tablets use Expand width=1280 (e.g. 3040x1904 -> native 1280x802, no double scaling).
        controller.set_screenshot_target_long_side(1280)
    tasker = Tasker()
    if not tasker.bind(resource, controller):
        raise RuntimeError("tasker bind failed")
    try:
        node = {ENTRY: dict(recognition="DirectHit", action="Custom", custom_action=ACTION,
                            custom_action_param=options(args), timeout=0)}
        print(f"{'LIVE' if args.live else 'PREVIEW'} {json.dumps(options(args), ensure_ascii=False)}", flush=True)
        job = tasker.post_task(ENTRY, node)
        try:
            while not job.done:
                time.sleep(.5)
        except KeyboardInterrupt:
            print("stopping", flush=True)
            tasker.post_stop().wait()
        return 0 if job.succeeded else 1
    finally:
        if tasker.running:
            tasker.post_stop().wait()


if __name__ == "__main__":
    raise SystemExit(main())
