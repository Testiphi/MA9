"""Run a bounded, zero-spend random/guided navigation walk and build debug/nav_index/latest_index.json."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from maa.controller import AdbController
from maa.custom_action import CustomAction
from maa.resource import Resource
from maa.tasker import Tasker
from maa.toolkit import Toolkit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.device_port import MaaDeviceAdapter
from ma9_agent.mp_continuation import exclusive
from ma9_agent.nav_index import NavExplorer


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--adb", help="Path to adb.exe (auto-detected if omitted)")
    p.add_argument("--address", default="127.0.0.1:16384")
    p.add_argument("--steps", type=int, default=8)
    p.add_argument("--seed", type=int, default=1219)
    args = p.parse_args()

    devs = Toolkit.find_adb_devices()
    dev = next((d for d in devs if args.address in d.address), devs[0] if devs else None)
    if dev is None and not args.adb:
        raise SystemExit("No ADB device found; pass --adb and --address")

    adb_path = Path(args.adb) if args.adb else dev.adb_path
    ctrl = AdbController(
        adb_path=adb_path,
        address=args.address,
        screencap_methods=dev.screencap_methods if dev else 0,
        input_methods=dev.input_methods if dev else 0,
        config=dev.config if dev else {},
    )
    if not ctrl.post_connection().wait().succeeded:
        raise SystemExit(f"Failed to connect ADB at {args.address}")

    Tasker.set_log_dir(str(ROOT / "debug/maafw/nav_walk"))
    res = Resource()
    res.post_bundle(str(ROOT / "assets/resource")).wait()
    res.override_pipeline(
        {"nav_walk_entry": {"recognition": "DirectHit", "action": "Custom", "custom_action": "ma9_nav_walk_cli"}}
    )

    result_box: dict = {}

    class WalkAction(CustomAction):
        def run(self, context, argv) -> bool:
            del argv
            port = MaaDeviceAdapter(context)
            explorer = NavExplorer(port, ROOT)
            with exclusive(ROOT / "debug"):
                result_box.update(explorer.random_walk(steps=args.steps, seed=args.seed))
            return True

    res.register_custom_action("ma9_nav_walk_cli", WalkAction())
    tasker = Tasker()
    tasker.bind(res, ctrl)
    ok = tasker.post_task("nav_walk_entry").wait().succeeded
    print(json.dumps(result_box, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
