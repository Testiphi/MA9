"""Offline comparison only. Never substitute external IDs for MA9 selection keys."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re
import unicodedata


def key(title):
    return re.sub("[^a-z0-9]", "", unicodedata.normalize("NFKD", title).lower())


def compare(vehicles, items):
    by_title = defaultdict(list)
    for item in items:
        if item["category"] == "blueprint":
            by_title[key(item["name"].partition("·")[0])].append(item)
    counts = Counter(key(v["title"]) for v in vehicles)
    for car in vehicles:
        name = key(car["title"])
        hits = by_title.get(name, [])
        unique = bool(name) and counts[name] == len(hits) == 1
        yield (car["id"], car["title"], "candidate" if unique else "ambiguous" if hits else "missing",
               hits[0]["car_id"] if unique else "", hits[0]["name"] if unique else "")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("items", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    catalog = Path(__file__).resolve().parents[1] / "data/generated/vehicle_catalog.json"
    cars, items = (p.read_bytes() for p in (catalog, args.items))
    rows = list(compare(json.loads(cars)["vehicles"], json.loads(items)["items"]))
    with args.output.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["MA9 ID", "车型", "匹配状态", "外部候选 ID", "图纸名称"])
        writer.writerows(rows)
    print(Counter(row[2] for row in rows))
    print("catalog, items SHA256", *(hashlib.sha256(data).hexdigest() for data in (cars, items)))


if __name__ == "__main__":
    main()
