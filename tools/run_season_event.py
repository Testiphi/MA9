"""Run a Season Special Event (特殊赛事) or Weekend Rampage (周末爆冲) from Home or in-event pages."""
from __future__ import annotations

import argparse
from pathlib import Path

if __package__:
    from .run_daily_events import ROOT, run_device
else:
    from run_daily_events import ROOT, run_device
from ma9_agent.n74_options import refill_budget, ticket_wait_budget, wait_budget
from ma9_agent.season_special import run_season_event


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument(
        "--kind",
        choices=("special", "rampage"),
        default="special",
        help="special = 特殊赛事 (multi-stage linear); rampage = 周末爆冲 (single-stage)",
    )
    parser.add_argument(
        "--car",
        default=None,
        help="Optional catalog car name filter (e.g. 'Nissan Skyline GT-R R34' or 'Mazda RX-7 Spirit R')",
    )
    parser.add_argument("--mode", choices=("inspect", "race"), default="inspect")
    parser.add_argument("--rounds", type=int, default=0)
    parser.add_argument(
        "--refill",
        action="store_true",
        help="Allow ticket refills only when explicitly authorized (default False: existing tickets only)",
    )
    parser.add_argument("--refill-limit", type=int, choices=range(1, 6), help="Requires --refill")
    parser.add_argument(
        "--auto",
        action="store_true",
        help="In Special Event race mode, automatically backfill earlier unlocked stages when gated",
    )
    parser.add_argument("--stage", type=int, choices=range(1, 31))
    parser.add_argument("--stop-file", type=Path)
    parser.add_argument("--evidence", action="store_true")
    parser.add_argument(
        "--preview-car",
        action="store_true",
        help="Also verify the assigned car, fuel, and ticket cost in inspect mode",
    )
    parser.add_argument("--wait-minutes", type=int, default=0)
    parser.add_argument("--ticket-wait-minutes", type=int, default=0)
    args = parser.parse_args()
    args.backfill = False

    try:
        args.refill_limit = refill_budget(args)
        wait_budget(args)
        ticket_wait_budget(args)
    except ValueError as exc:
        parser.error(str(exc))

    if args.kind == "rampage" and args.stage not in (None, 1):
        parser.error("周末爆冲为单阶段赛事，无需指定 --stage > 1")
    if args.preview_car and args.mode != "inspect":
        parser.error("--preview-car 仅用于 inspect 模式")
    if (
        not 0 <= args.rounds <= 120
        or (args.mode == "race") != bool(args.rounds)
        or (args.refill and not args.rounds)
    ):
        parser.error("实机开赛请使用 --mode race --rounds 1..120；inspect 模式不会消耗票油或补票。")

    sub = "weekend_rampage" if args.kind == "rampage" else "special_event"
    args.log_dir = ROOT / "debug" / sub
    args.event = "hunt"  # reuse single-car HuntResources fuel/ticket invariant tracker
    return run_device(args, run_season_event)


if __name__ == "__main__":
    raise SystemExit(main())
