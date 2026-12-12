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
from ma9_agent.mp_garage_index import choices, render as render_index
from ma9_agent.user_garage_processing import account_key


def load_choices(scan=None):
    return choices(ROOT, scan)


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
    return render_index(Path(__file__).with_suffix(".html"), cars, config, has_scan)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--garage", type=Path, help="Bound garage.json with sibling session and catalog")
    cli.add_argument("--frames-root", type=Path, help="Trusted local evidence directory for offline star review")
    cli.add_argument("--config", type=Path, default=ROOT / "data/sources/mp_car_selection_strategy.json")
    cli.add_argument("--prefer", action="append", default=[], metavar="VEHICLE_ID")
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args()
    started = time.perf_counter()
    reader = key = None
    if args.frames_root:
        if not args.garage:
            cli.error("--frames-root requires --garage")
        from garage_star_review import SavedBands
        reader = SavedBands(args.frames_root)
    if args.garage:
        key = account_key(json.loads(args.garage.read_bytes())["account_label"])
    base = json.loads(args.config.read_bytes())
    if key and base.get("garage_key") not in (None, key):
        cli.error("garage account mismatch")
    cars = choices(ROOT, args.garage, star_reader=reader)
    if reader:
        vehicles = json.loads(args.garage.read_bytes())["vehicles"]
        for car in cars:
            if "starCandidate" in car:
                refs = (o["source"] for o in vehicles[car["id"]]["observations"])
                car["bands"] = [reader.previews[k] for s in refs
                                if (k := (s["frame_ordinal"], s["card_index"])) in reader.previews][:2]
    cfg = prioritize(base, cars, args.prefer, require_owned=bool(args.garage))
    if key:
        cfg["garage_key"] = key
    args.out.mkdir(parents=True, exist_ok=False)
    html = render_index(Path(__file__).with_suffix(".html"), cars, cfg, bool(args.garage), key)
    (args.out / "MA9-选车顺序.html").write_text(html, encoding="utf8")
    if args.prefer:
        (args.out / "mp_car_selection_strategy.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf8")
    print(dict(catalog=len(cars), confirmed=sum(c["confirmed"] for c in cars),
               elapsed_ms=round((time.perf_counter() - started) * 1000, 2)))


if __name__ == "__main__":
    main()
