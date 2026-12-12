"""Private positive-only garage view for the local MP order editor."""
import json
from pathlib import Path

from .garage_profile import load_user_garage_scan
from .user_garage_processing import account_key


def choices(root, scan=None):
    catalog = json.loads((root / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
    owned = {}
    if scan:
        verified = load_user_garage_scan(scan)
        owned = {r["vehicle_id"]: r["name"] for r in verified["owned_records"]}
    cars = [dict(id=row["id"], title=row["title"], league=row["league"], grade=row["class"],
                 confirmed=owned.get(row["id"]) == row["title"]) for row in catalog]
    return cars


def render(template, cars, config, has_scan, garage_key=None):
    data = json.dumps(dict(cars=cars, base=config, hasScan=has_scan, garageKey=garage_key),
                      ensure_ascii=False).replace("<", r"\u003c")
    return template.read_text("utf8").replace("/*BOOT*/null", data)


def cumulative_choices(root, profile):
    """Display independent positive sources only, never manual inventory as scan evidence."""
    key = account_key(profile["account_label"])
    if profile.get("account_key") != key:
        raise ValueError("garage account mismatch")
    rows = choices(root)
    for row in rows:
        info = profile["vehicles"].get(row["id"], {})
        if info.get("owned") is not True or info.get("name") != row["title"]:
            continue
        for sid, observations in info.get("observations_by_scan", {}).items():
            receipt = profile.get("scan_sources", {}).get(sid, {})
            if receipt.get("account_label") != profile["account_label"] or receipt.get("scan_id") != sid:
                continue
            jobs = {o["source"]["native_job_id"] for o in observations if o["source"]["scan_id"] == sid}
            if len(jobs) >= 2 and all(type(job) is int and job > 0 for job in jobs):
                row["confirmed"] = True
                break
    return rows


def write_planner(root, folder, *, cumulative=None, filename="MA9-选车顺序.html"):
    """Write a private snapshot beside a completed export, never overwrite a user configuration."""
    root, folder = Path(root), Path(folder)
    template = root / "tools/mp_car_planner.html"
    user_config = root / "config/mp_car_selection_strategy.json"
    config = json.loads((root / "data/sources/mp_car_selection_strategy.json").read_bytes())
    if cumulative is None:
        rows = choices(root, folder / "garage.json")
        key = account_key(json.loads((folder / "scan-session.json").read_bytes())["account_label"])
    else:
        rows = cumulative_choices(root, cumulative)
        key = cumulative["account_key"]
    if user_config.is_file():
        custom = json.loads(user_config.read_text(encoding="utf-8-sig"))
        if custom.get("garage_key") in (None, key):
            config.update({**custom, "leagues": {**config["leagues"], **custom.get("leagues", {})}})
    html = render(template, rows, config, True, key)
    path = folder / filename
    with path.open("x", encoding="utf8") as stream:
        stream.write(html)
    return sum(c["confirmed"] for c in rows)
