"""Create a private, offline car-order editor from the catalog and an optional verified garage export."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from ma9_agent.garage_profile import load_user_garage_scan


def load_choices(scan=None):
    catalog = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
    owned = {}
    if scan:
        verified = load_user_garage_scan(scan)
        owned = {r["vehicle_id"]: r["name"] for r in verified["owned_records"]}
    cars = [dict(id=row["id"], title=row["title"], league=row["league"], grade=row["class"],
                 confirmed=owned.get(row["id"]) == row["title"]) for row in catalog]
    return cars


def prioritize(config, cars, ids, *, require_owned):
    config = deepcopy(config)
    index = {row["id"]: row for row in cars}
    grouped = {}
    for key in dict.fromkeys(ids):
        car = index.get(key)
        if not car or (require_owned and not car["confirmed"]):
            raise ValueError("Car missing from the selected catalog or verified positive observations")
        grouped.setdefault(car["league"], []).append(car["title"])
    for league, names in grouped.items():
        old = config["leagues"].get(league, [])
        config["leagues"][league] = names + [k for k in old if k not in names]
    return config


def render(cars, config, has_scan):
    data = json.dumps(dict(cars=cars, base=config, hasScan=has_scan), ensure_ascii=False).replace("<", r"\u003c")
    return Path(__file__).with_suffix(".html").read_text("utf8").replace("/*BOOT*/null", data)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--garage", type=Path, help="Bound garage.json with sibling session and catalog")
    cli.add_argument("--config", type=Path, default=ROOT / "data/sources/mp_car_selection_strategy.json")
    cli.add_argument("--prefer", action="append", default=[], metavar="VEHICLE_ID")
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args()
    started = time.perf_counter()
    cars = load_choices(args.garage)
    cfg = prioritize(json.loads(args.config.read_bytes()), cars, args.prefer, require_owned=bool(args.garage))
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / "MA9-选车顺序.html").write_text(render(cars, cfg, bool(args.garage)), encoding="utf8")
    if args.prefer:
        (args.out / "mp_car_selection_strategy.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf8")
    print(dict(catalog=len(cars), confirmed=sum(c["confirmed"] for c in cars),
               elapsed_ms=round((time.perf_counter() - started) * 1000, 2)))


if __name__ == "__main__":
    main()
