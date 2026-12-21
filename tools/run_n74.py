"""Run N Vision 74 from game home, chapter selection or a condition stage."""

import argparse
from pathlib import Path

if __package__:
    from .run_daily_events import ROOT, run_device
else:
    from run_daily_events import ROOT, run_device
from ma9_agent.n74 import run
from ma9_agent.n74_options import refill_budget, ticket_wait_budget, wait_budget


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--mode", choices=("inspect", "race"), default="inspect")
    parser.add_argument("--rounds", type=int, default=0)
    parser.add_argument(
        "--refill",
        action="store_true",
        help="Allow ticket refills only, up to 50 tokens each (default one)",
    )
    parser.add_argument("--refill-limit", type=int, choices=range(1, 6), help="Requires --refill")
    parser.add_argument(
        "--auto", action="store_true", help="When gated, prioritize available multi-goal stages"
    )
    parser.add_argument("--stop-file", type=Path)
    parser.add_argument("--evidence", action="store_true")
    parser.add_argument(
        "--preview-car", action="store_true", help="Also check the assigned car and fuel in inspect mode"
    )
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="Prioritize chapter one until 90 conditions, then continue from 7",
    )
    parser.add_argument("--stage", type=int, choices=[i for i in range(2, 21) if i % 5 != 1])
    parser.add_argument(
        "--wait-minutes",
        type=int,
        default=0,
        help="At a locked stage, wait for confirmed fuel timers (0..120 total, no purchases)",
    )
    parser.add_argument("--ticket-wait-minutes", type=int, default=0, metavar="0..120")
    args = parser.parse_args()
    try:
        args.refill_limit = refill_budget(args)
        wait_budget(args)
        ticket_wait_budget(args)
    except ValueError as exc:
        parser.error(str(exc))
    if args.auto and (args.mode != "race" or args.backfill):
        parser.error("--auto requires race mode without --backfill")
    if args.preview_car and args.mode != "inspect":
        parser.error("--preview-car is for inspect mode only")
    if args.backfill and (args.stage or args.mode != "race"):
        parser.error("--backfill requires race mode without --stage")
    if (
        not 0 <= args.rounds <= 120
        or (args.mode == "race") != bool(args.rounds)
        or args.refill
        and not args.rounds
    ):
        parser.error("Use --mode race --rounds 1..120 for live races. Inspection cannot refill.")
    args.log_dir = ROOT / "debug/n74"
    args.event = "hunt"  # use the single-car resource guard
    return run_device(args, run)


if __name__ == "__main__":
    raise SystemExit(main())
