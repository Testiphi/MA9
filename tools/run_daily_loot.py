"""Foreground MaaFramework test entry for the daily car loot task."""
import argparse
import sys
import time
from pathlib import Path

from maa.controller import AdbController
from maa.custom_action import CustomAction
from maa.resource import Resource
from maa.tasker import Tasker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from ma9_agent.daily_loot import run


def package_override(ui, entry, rounds, track):
    """Honor the package's auto-map policy. Never discard an explicit track restriction."""
    if "战利品模式" in ui["option"]:
        if rounds not in (0, 1, 3, 5, 10, 20, 50, 100):
            raise ValueError("Unsupported finite diagnostic race count")
        params = {"rounds": rounds}
    else:
        params, = [case["pipeline_override"][entry]["custom_action_param"]
                   for case in ui["option"]["战利品局数"]["cases"]
                   if case["pipeline_override"][entry]["custom_action_param"]["rounds"] == rounds]
    override = {entry: {"custom_action_param": params}}
    if "战利品赛道" in ui["option"]:
        from copy import deepcopy
        legacy = deepcopy(ui["option"]["战利品赛道"]["pipeline_override"])
        if entry in legacy:
            raise RuntimeError("Track override would overwrite race count")
        legacy["每日车辆战利品_赛道"]["attach"]["track"] = track or "自动识别"
        override.update(legacy)
    elif track:
        raise ValueError("当前包按加载页自动识图，无法指定赛道，未运行")
    return override


def package_task(root, args, log, task, resource, device):
    """Exercise the actual portable executable and the selected GUI case."""
    import json
    import hashlib
    import subprocess
    from maa.agent_client import AgentClient

    files = json.loads((root/"baseline_manifest.json").read_text("utf8"))["files"]
    binary = "agent/ma9-agent/ma9-agent.exe"
    if hashlib.sha256((root/binary).read_bytes()).hexdigest() != files[binary]:
        raise RuntimeError("package executable mismatch")
    ui = json.loads((root/"interface.json").read_text("utf8"))
    entry, = [t["entry"] for t in ui["task"] if t["name"] == "每日车辆战利品"]
    rounds = args.rounds if args.mode == "race" else 0
    override = package_override(ui, entry, rounds, args.track)
    client = AgentClient.create_tcp()
    with (log/"packaged-agent.log").open("ab") as output:
        process = subprocess.Popen([str(root/binary), client.identifier], cwd=root,
                                   stdout=output, stderr=subprocess.STDOUT)
        try:
            if not (client.bind(resource) and client.register_sink(resource,device,task) and client.connect()):
                raise RuntimeError("agent connection failed")
            job = task.post_task(entry, override)
            deadline = time.monotonic()+90+rounds*300
            while not job.done:
                if (log/"STOP").exists() or time.monotonic()>deadline or process.poll() is not None:
                    task.post_stop().wait()
                    return 2
                time.sleep(.2)
            print(entry, "success", job.succeeded, flush=True)
            return 0 if job.succeeded else 1
        finally:
            if task.running:
                task.post_stop().wait()
            client.disconnect()
            try:
                process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--adb", required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--mode", choices=["inspect", "find", "preview", "race"], default="inspect")
    parser.add_argument("--rounds", type=int, default=1, choices=range(1, 101))
    parser.add_argument("--track")
    parser.add_argument("--auto-navigate", action="store_true",
                        help="Use the player workflow to return to daily events before selecting loot")
    parser.add_argument("--esc-stop",action="store_true",help="Stop this foreground source run on Esc (Windows)")
    parser.add_argument("--cars", nargs="+", choices=["ds","ktm","zl1","leaf"])
    parser.add_argument("--car-order", help="Only these positions, in order, e.g. 3,1,5")
    parser.add_argument("--car-slot", type=int, help="1-based fallback for one --cars target")
    parser.add_argument("--package", type=Path)
    parser.add_argument("--rail-left31",action="store_true")
    parser.add_argument("--manual-23028",action="store_true")
    parser.add_argument("--compare-rail",choices=["ABBA","BAAB"])
    args = parser.parse_args()
    if args.car_order is not None:
        if args.package or args.cars or args.car_slot is not None or args.mode not in ("preview", "race"):
            parser.error("--car-order requires a source preview/race without another car selection")
        from ma9_agent.car_slots import slot_order
        try:
            slot_order(args.car_order)
        except ValueError as exc:
            parser.error(str(exc))
    if args.car_slot is not None and (args.package or args.mode not in ("preview", "race")
                                       or len(args.cars or ()) != 1 or not 1 <= args.car_slot <= 200):
        parser.error("--car-slot requires a single source preview/race car and a number from 1 to 200")
    if args.compare_rail and (args.package or args.manual_23028 or args.cars!=["ktm"] or args.track!="喧闹铁路" or args.mode!="race" or args.rounds!=4):
        parser.error("Comparison requires four source races on KTM Railroad Bustle")
    if args.manual_23028 and (args.package or args.cars!=["ktm"] or args.mode!="race" or args.track!="喧闹铁路"):
        parser.error("Manual replay requires source race, KTM only, 喧闹铁路")
    if args.rail_left31 and (args.package or args.cars!=["leaf"] or args.mode!="race" or args.track!="喧闹铁路"):
        parser.error("Rail trial requires source race, LEAF only, 喧闹铁路")
    if args.package and (args.mode not in ("race","preview") or args.cars):
        parser.error("Package uses its own garage and preview/race modes")
    if args.mode == "race" and not args.track and args.package and "战利品模式" not in (args.package/"interface.json").read_text("utf8"):
        parser.error("Specify today's track explicitly")
    log = ROOT / "debug" / "daily_loot" / str(time.time_ns())
    log.mkdir(parents=True)
    print(log, flush=True)
    Tasker.set_log_dir(str(log))
    resource = Resource()

    class Daily(CustomAction):
        def run(self, context, argv):
            try:
                from ma9_agent.mp_continuation import exclusive
                with exclusive(ROOT / "debug"):
                    return run(context, ROOT, log, args)
            except Exception:
                import traceback
                traceback.print_exc()
                return False

    bundle = args.package.resolve()/"resource" if args.package else ROOT/"assets/resource"
    if not resource.post_bundle(bundle).wait().succeeded:
        raise RuntimeError("resource load failed")
    if not args.package:
        if not resource.register_custom_action("ma9_daily_loot", Daily()):
            raise RuntimeError("register failed")
        if not resource.override_pipeline({"DailyLoot": dict(recognition="DirectHit", action="Custom",
                                                            custom_action="ma9_daily_loot")}):
            raise RuntimeError("pipeline failed")
    mumu = Path(args.adb).resolve().parent.parent
    if args.address == "127.0.0.1:16384" and mumu.name == "MuMuPlayer":
        device = AdbController(args.adb, args.address, screencap_methods=64,
                               config={"extras":{"mumu":{"enable":True,"index":0,"path":mumu.as_posix()}}})
    else:
        device = AdbController(args.adb, args.address)
    device.set_screenshot_target_short_side(720)
    if not device.post_connection().wait().succeeded:
        raise RuntimeError("connection failed")
    task = Tasker()
    if not task.bind(resource, device):
        raise RuntimeError("bind failed")
    if args.package:
        return package_task(args.package.resolve(), args, log, task, resource, device)
    if args.esc_stop:
        import ctypes
        escape = ctypes.windll.user32.GetAsyncKeyState
        if escape(27) & 0x8000:
            return 2
    job = task.post_task("DailyLoot")
    try:
        while not job.done:
            if args.esc_stop and escape(27) & 0x8000:
                (log / "STOP").touch()
            if (log / "STOP").exists():
                task.post_stop().wait()
                return 2
            time.sleep(.025 if args.esc_stop else .1)
    except KeyboardInterrupt:
        task.post_stop().wait()
        return 2
    return 0 if job.succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
