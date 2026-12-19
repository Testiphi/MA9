"""Inspect or claim verified zero-spend free rewards (Shop free packs, Daily Goals, Club Milestone, Pass)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

from maa.controller import AdbController
from maa.custom_action import CustomAction
from maa.resource import Resource
from maa.tasker import Tasker
from maa.toolkit import Toolkit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.device_port import MaaDeviceAdapter
from ma9_agent.free_rewards import FreeRewardsSession
from ma9_agent.mp_continuation import exclusive
from ma9_agent.nav_index import NavExplorer
from ma9_agent.selection_runtime import ocr_roi


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--adb", help="Path to adb.exe (auto-detected if omitted)")
    p.add_argument("--address", default="127.0.0.1:16384")
    p.add_argument("--mode", choices=["inspect", "claim"], default="inspect")
    p.add_argument(
        "--targets",
        default="shop,daily_goals,club,pass",
        help="Comma-separated subset of: shop,daily_goals,club,pass",
    )
    args = p.parse_args()
    targets = tuple(t.strip() for t in args.targets.split(",") if t.strip())
    unknown = set(targets) - {"shop", "daily_goals", "club", "pass"}
    if not targets or unknown:
        p.error(f"Invalid --targets: {sorted(unknown)}")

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

    Tasker.set_log_dir(str(ROOT / "debug/maafw/free_rewards"))
    res = Resource()
    res.post_bundle(str(ROOT / "assets/resource")).wait()
    res.override_pipeline(
        {"free_rewards_entry": {"recognition": "DirectHit", "action": "Custom", "custom_action": "ma9_free_rewards_cli"}}
    )

    out_report: dict = {}

    class FreeRewardsCliAction(CustomAction):
        def run(self, context, argv) -> bool:
            del argv
            port = MaaDeviceAdapter(context)
            explorer = NavExplorer(port, ROOT)
            session = FreeRewardsSession(explorer, mode=args.mode, targets=targets)
            with exclusive(ROOT / "debug"):
                rep = session.run()
                out_report.update(rep.to_dict())
                log_dir = ROOT / "debug/free_rewards"
                log_dir.mkdir(parents=True, exist_ok=True)
                (log_dir / f"{time.time_ns()}.json").write_text(
                    json.dumps(out_report, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            return True

    res.register_custom_action("ma9_free_rewards_cli", FreeRewardsCliAction())
    tasker = Tasker()
    tasker.bind(res, ctrl)
    ok = tasker.post_task("free_rewards_entry").wait().succeeded
    print(json.dumps(out_report, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
