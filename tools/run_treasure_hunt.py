"""Inspect or run daily Treasure Hunt (狂飙寻宝) automation: claim mission coins, toss 3 coins, claim rewards."""
from __future__ import annotations

import argparse
import os
import json
from pathlib import Path
import sys
import time

from maa.custom_action import CustomAction
from maa.resource import Resource
from maa.tasker import Tasker

if __package__:
    from .desktop_device import desktop_controller, load_desktop_resource
else:
    from desktop_device import desktop_controller, load_desktop_resource

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.device_port import MaaDeviceAdapter
from ma9_agent.mp_continuation import exclusive
from ma9_agent.nav_index import NavExplorer
from ma9_agent.treasure_hunt import TreasureHuntSession


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--adb", help="Path to adb.exe (auto-detected if omitted)")
    p.add_argument("--address", default=os.getenv("MA9_ADB_ADDRESS"))
    p.add_argument("--mode", choices=["inspect", "run"], default="run")
    p.add_argument("--toss-target", type=int, default=3, help="Daily coin toss target (default: 3)")
    p.add_argument("--no-shop-free", action="store_true", help="Skip checking Shop daily free random coin")
    args = p.parse_args()
    if not (args.address or "").strip():
        p.error("pass --address or set MA9_ADB_ADDRESS")

    ctrl = desktop_controller(args.adb, args.address)
    if not ctrl.post_connection().wait().succeeded:
        raise SystemExit(f"Failed to connect ADB at {args.address}")

    Tasker.set_log_dir(str(ROOT / "debug/maafw/treasure_hunt"))
    res = Resource()
    load_desktop_resource(res, ROOT / "assets/resource")
    res.override_pipeline(
        {"treasure_hunt_entry": {"recognition": "DirectHit", "action": "Custom", "custom_action": "ma9_treasure_hunt_cli"}}
    )

    out_report: dict = {}

    class TreasureHuntCliAction(CustomAction):
        def run(self, context, argv) -> bool:
            del argv
            port = MaaDeviceAdapter(context)
            explorer = NavExplorer(port, ROOT)
            session = TreasureHuntSession(
                explorer,
                mode=args.mode,
                daily_toss_target=args.toss_target,
                claim_shop_free=not args.no_shop_free,
            )
            with exclusive(ROOT / "debug"):
                rep = session.run()
                out_report.update(rep.to_dict())
                log_dir = ROOT / "debug/treasure_hunt"
                log_dir.mkdir(parents=True, exist_ok=True)
                (log_dir / f"{time.time_ns()}.json").write_text(
                    json.dumps(out_report, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            return True

    res.register_custom_action("ma9_treasure_hunt_cli", TreasureHuntCliAction())
    tasker = Tasker()
    tasker.bind(res, ctrl)
    ok = tasker.post_task("treasure_hunt_entry").wait().succeeded
    print(json.dumps(out_report, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
