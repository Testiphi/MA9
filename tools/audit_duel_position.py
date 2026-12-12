"""Model Duel list traversal for one local export. No device access or personal output."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.duel_position import DuelPositionIndex, ReverseProbe, load_position_index
from ma9_agent.duel_selection import CLASS_ORDER


def model(index: DuelPositionIndex, *, stride=4, max_pages=25):
    """Four full cards per screen. Exclude unmeasured cars, count fallback work."""
    if stride not in (2, 4) or not 1 <= max_pages <= 50:
        raise ValueError("unsupported test layout or budget")
    groups = {
        grade: sorted((v for v, car in index.cars.items() if car.grade == grade and car.current),
                      key=lambda v: -index.cars[v].current)
        for grade in CLASS_ORDER
    }
    totals = Counter()

    def regular(ordinal, remaining):
        # Zero-based ordinal, four cars on the first screen.
        gestures = max(0, (ordinal - 4) // stride + 1)
        return min(gestures, max(0, remaining - 1)), int(gestures < remaining)

    for grade, group in groups.items():
        for ordinal, vid in enumerate(group):
            totals["measured"] += 1
            expected_swipes, expected_hit = regular(ordinal, max_pages)
            totals["regular_swipes"] += expected_swipes
            totals["regular_hits"] += expected_hit
            info = index.estimate(vid, grade, max_pages)
            if info["direction"] == "forward":
                totals["guided_swipes"] += expected_swipes
                totals["guided_hits"] += expected_hit
                continue
            totals["reverse_candidates"] += 1
            probe = ReverseProbe(index, grade, vid, info)
            sequence = group + groups[info["anchor"]]
            for step in range(info["reverse_budget"]):
                left = max(0, len(group) - step * stride)
                cards = [{"vehicle": {"id": key}, "class": index.cars[key].grade,
                          "performance": [index.cars[key].current]}
                         for key in sequence[left:left + 4]]
                result = probe.inspect(cards, [])
                if result == "target_visible":
                    totals["guided_hits"] += 1
                    totals["reverse_hits"] += 1
                    break
                if result != "reverse" or step + 1 == info["reverse_budget"]:
                    totals["fallbacks"] += 1
                    cost, hit = regular(ordinal, max_pages - step - 1)
                    totals["guided_swipes"] += cost
                    totals["guided_hits"] += hit
                    break
                totals["guided_swipes"] += 1
    return dict(model_only=True, cards_per_page=4, stride=stride, max_pages=max_pages,
                owned=len(index.cars), excluded_unknown=len(index.cars) - totals["measured"],
                **totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("garage", type=Path, help="garage.json of a single exported scan")
    args = parser.parse_args()
    catalog = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
    index = load_position_index(ROOT, catalog, garage_path=args.garage)
    print(json.dumps([model(index, stride=s) for s in (4, 2)], indent=2))
