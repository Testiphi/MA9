"""Run the state machine engine against one connected emulator.

Without --live no race is started. Every job ends before its Start button.

    python tools/run_engine.py --address 127.0.0.1:16384
    python tools/run_engine.py --address 127.0.0.1:16384 --series weekend trial
    python tools/run_engine.py --address 127.0.0.1:16384 --daily loot cups hunt --hours 24 --live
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
    parser.add_argument("--no-classic", action="store_true")
    parser.add_argument("--rating", type=int)
    parser.add_argument("--milestone", type=int)
    parser.add_argument("--hours", type=float, default=1.0)
    parser.add_argument("--live", action="store_true", help="really start races")
    args = parser.parse_args(argv)
    if args.no_classic and not args.daily and not args.series:
        parser.error("nothing to run")
    if not 0 < args.hours <= 24 * 14:
        parser.error("--hours must be between 0 and 336")
    return args


def options(args: argparse.Namespace) -> dict:
    """What the Agent receives. ``preview`` is always explicit."""
    goal = {k: v for k, v in (("rating", args.rating), ("milestone", args.milestone)) if v is not None}
    return dict(classic=None if args.no_classic else goal, daily=list(args.daily),
                series={name: dict(allow_weak=not args.strong_cars_only) for name in args.series},
                hours=args.hours, preview=not args.live)


def main() -> int:
    args = parse()
    from maa.agent_client import AgentClient
    from maa.resource import Resource
    from maa.tasker import Tasker

    sys.path.insert(0, str(ROOT))
    from tools.desktop_device import desktop_controller, load_desktop_resource

    debug = ROOT / "debug"
    debug.mkdir(exist_ok=True)
    Tasker.set_log_dir(str(debug / "live_maa"))
    resource = Resource()
    load_desktop_resource(resource, ROOT / "assets/resource")
    controller = desktop_controller(args.adb, args.address)
    controller.set_screenshot_target_short_side(720)
    if not controller.post_connection().wait().succeeded:
        raise RuntimeError("ADB connection failed")
    tasker = Tasker()
    if not tasker.bind(resource, controller):
        raise RuntimeError("tasker bind failed")
    client = AgentClient.create_tcp()
    process = subprocess.Popen([sys.executable, "-X", "utf8", str(ROOT / "agent/engine_main.py"), client.identifier],
                               cwd=ROOT)
    try:
        if not client.bind(resource) or not client.connect():
            raise RuntimeError("agent connect failed")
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
        client.disconnect()
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()


if __name__ == "__main__":
    raise SystemExit(main())
