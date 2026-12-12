"""Private positive-only garage view for the local MP order editor."""
import json
from pathlib import Path

from .garage_profile import load_user_garage_scan


def choices(root, scan=None):
    catalog = json.loads((root / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
    owned = {}
    if scan:
        verified = load_user_garage_scan(scan)
        owned = {r["vehicle_id"]: r["name"] for r in verified["owned_records"]}
    cars = [dict(id=row["id"], title=row["title"], league=row["league"], grade=row["class"],
                 confirmed=owned.get(row["id"]) == row["title"]) for row in catalog]
    return cars


def render(template, cars, config, has_scan):
    data = json.dumps(dict(cars=cars, base=config, hasScan=has_scan), ensure_ascii=False).replace("<", r"\u003c")
    return template.read_text("utf8").replace("/*BOOT*/null", data)


def write_planner(root, folder):
    """Write a private snapshot beside a completed export, never overwrite a user configuration."""
    root, folder = Path(root), Path(folder)
    template = root / "tools/mp_car_planner.html"
    user_config = root / "config/mp_car_selection_strategy.json"
    base = user_config if user_config.is_file() else root / "data/sources/mp_car_selection_strategy.json"
    config = json.loads(base.read_text(encoding="utf-8-sig"))
    rows = choices(root, folder / "garage.json")
    html = render(template, rows, config, True)
    path = folder / "MA9-选车顺序.html"
    with path.open("x", encoding="utf8") as stream:
        stream.write(html)
    return sum(c["confirmed"] for c in rows)
