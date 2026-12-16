"""Run the ticketed daily-event action in the foreground (source checkout)."""
import argparse
from pathlib import Path
import sys
import time
import traceback

from maa.controller import AdbController
from maa.custom_action import CustomAction
from maa.resource import Resource
from maa.tasker import Tasker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"agent"))
from ma9_agent.daily_events import run
from ma9_agent.mp_continuation import exclusive


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--adb", required=True)
    p.add_argument("--address", required=True)
    p.add_argument("--event", choices=["hunt", "cups", *"DCBAS"], required=True)
    p.add_argument("--car-slot", type=int, help="1-based fallback, column first, single target only")
    p.add_argument("--mode", choices=["inspect", "find", "preview", "race", "claim"], default="inspect")
    p.add_argument("--rounds", type=int, choices=range(1, 26))
    p.add_argument("--refill", action="store_true", help="Buy one refill only if short (maximum 50 blue tokens)")
    p.add_argument("--wait-recovery", action="store_true",
                   help="Hunt only: wait up to 60 minutes in total for natural tickets or fuel, never refill")
    p.add_argument("--claim-old", action="store_true", help="Check old daily rankings before a cup race task")
    p.add_argument("--retry-close", action="store_true", help="One retry per cup car after a close loss or previous win, within the race limit")
    p.add_argument("--hunt-car", help="Require this exact car for a hunt, even after a rotation")
    p.add_argument("--skip-car", action="append", default=[], help="Skip an exact cup model already attempted in this run")
    p.add_argument("--stop-file", type=Path)
    p.add_argument("--evidence", action="store_true", help="Keep local settlement samples")
    p.add_argument("--log-dir", type=Path, default=ROOT/"debug/daily_events")
    args = p.parse_args()
    if args.car_slot is not None and (not 1 <= args.car_slot <= 200 or args.event == "cups"
                                      or args.mode not in ("preview", "race")):
        p.error("--car-slot requires 1-200, preview/race and one event")
    if (args.mode == "race") != (args.rounds is not None):
        p.error("Use --mode race with an explicit --rounds bound")
    if args.refill and not args.rounds:
        p.error("Ticket refills require --mode race")
    if args.wait_recovery and (args.event != "hunt" or args.mode != "race" or args.refill):
        p.error("--wait-recovery requires --event hunt --mode race without --refill")
    if args.mode == "claim" and args.event != "cups":
        p.error("Old daily ranking rewards require --event cups --mode claim")
    if args.claim_old and (args.mode != "race" or args.event == "hunt"):
        p.error("--claim-old requires a cup race task")
    if args.retry_close and (args.mode != "race" or args.event == "hunt"):
        p.error("--retry-close requires a cup race task")
    if args.hunt_car is not None and args.event != "hunt":
        p.error("--hunt-car requires --event hunt")
    args.rounds = args.rounds or 0
    return run_device(args, run)


def run_device(args, run_action):
    log = args.log_dir/str(time.time_ns())
    log.mkdir(parents=True)
    print(log, flush=True)
    def stopped():
        return (log/"STOP").exists() or (args.stop_file and args.stop_file.exists())

    class Action(CustomAction):
        def run(self, context, argv):
            try:
                with exclusive(ROOT/"debug"):
                    return run_action(context, ROOT, log, args)
            except Exception:
                traceback.print_exc()
                return False

    if stopped():
        return 2
    Tasker.set_log_dir(str(log))
    resource = Resource()
    if not resource.post_bundle(ROOT/"assets/resource").wait().succeeded:
        raise RuntimeError("resource load failed")
    if not resource.register_custom_action("ma9_daily_events", Action()):
        raise RuntimeError("action registration failed")
    entry = "DailyEventProbe"
    if not resource.override_pipeline({entry: dict(recognition="DirectHit", action="Custom",
                                                    custom_action="ma9_daily_events")}):
        raise RuntimeError("pipeline failed")
    if stopped():
        return 2
    mumu = Path(args.adb).resolve().parent.parent
    kwargs = {}
    if args.address == "127.0.0.1:16384" and mumu.name == "MuMuPlayer":
        kwargs = dict(screencap_methods=64, config={"extras": {"mumu": {
            "enable": True, "index": 0, "path": mumu.as_posix()}}})
    device = AdbController(args.adb, args.address, **kwargs)
    device.set_screenshot_target_short_side(720)
    task = Tasker()
    if not device.post_connection().wait().succeeded or not task.bind(resource, device):
        raise RuntimeError("device binding failed")
    if stopped():
        return 2
    job = task.post_task(entry)
    try:
        while not job.done:
            if stopped():
                task.post_stop().wait()
                return 2
            time.sleep(.02)
    except KeyboardInterrupt:
        task.post_stop().wait()
        return 2
    return 0 if job.succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
