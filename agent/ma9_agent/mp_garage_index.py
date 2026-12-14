"""Private positive-only garage view for the local MP order editor."""
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

from .garage_profile import load_user_garage_scan
from .user_garage_processing import account_key


def summarize(rows, verified, ledger, *, star_reader=None, stopping=lambda: False):
    """Only aggregate observations bound to a single validated export."""
    profile = verified["profile"]
    sources = {r["vehicle_id"]: [o["source"] for o in r["observations"]]
               for r in verified["owned_records"]}
    scores = defaultdict(lambda: defaultdict(set))
    stars = defaultdict(lambda: defaultdict(set))
    for observation in ledger:
        if stopping():
            raise InterruptedError("planner cancelled")
        vid, src = observation.get("vehicle_id"), observation.get("source")
        if (observation.get("resolution") != "two_independent_frame_name_support"
                or src not in sources.get(vid, ()) or src["scan_id"] != profile["scan_id"]):
            continue
        job = src["native_job_id"]
        values = observation["raw"].get("performance")
        if isinstance(values, list) and values and type(values[0]) is int:
            scores[vid][values[0]].add(job)
        if star_reader:
            pair = star_reader(src)
            if pair:
                stars[vid][pair].add(job)
    for row in rows:
        if not row["confirmed"]:
            continue
        vid = row["id"]
        row["seen"] = profile["vehicles"][vid].get("last_seen_at")
        readings = scores[vid]
        row["readings"] = [[v, sorted(jobs)] for v, jobs in sorted(readings.items())]
        if len(readings) == 1:
            value, jobs = next(iter(readings.items()))
            if len(jobs) >= 2 and 100 <= value <= (row["top"] or 0):
                row["score"] = value
        if len(stars[vid]) == 1:
            (lit, total), jobs = next(iter(stars[vid].items()))
            if len(jobs) >= 2 and total == row["cap"]:
                row["starCandidate"] = lit


def choices(root, scan=None, *, star_reader=None, stopping=lambda: False):
    catalog = json.loads((root / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
    owned = {}
    if scan:
        verified = load_user_garage_scan(scan)
        owned = {r["vehicle_id"]: r["name"] for r in verified["owned_records"]}
    source = root / "data/sources"
    names = json.loads((source / "planner_names.json").read_bytes())
    with (source / "国服_a9mmgj_top.csv").open(encoding="utf-8-sig", newline="") as stream:
        records = list(csv.DictReader(stream))
    counts = Counter(r["title"] for r in records)
    bounds = {r["title"]: r for r in records if counts[r["title"]] == 1}
    cars = []
    for row in catalog:
        title = row["title"]
        bound = bounds.get(title, {})
        cars.append(dict(id=row["id"], title=title, league=row["league"], grade=row["class"],
                         confirmed=owned.get(row["id"]) == title, terms=names.get(title, []),
                         top=int(bound.get("score") or 0) or None,
                         cap=bound.get("stars_symbol", "").count("★") or None))
    if scan:
        ledger = Path(scan).with_name("observation-ledger.json")
        if ledger.is_file() and not stopping():
            summarize(cars, verified, json.loads(ledger.read_bytes()),
                      star_reader=star_reader, stopping=stopping)
    return cars


def racepick_pool(path):
    """Embed only CN protocol fields. A broken reference must not block editing."""
    try:
        doc = json.loads(path.read_bytes())
        if doc["server"] != "cn":
            return {"error": "擂台数据服别不符，请使用国服数据。"}
        rows = doc["cars"]
        ids = Counter(c["vehicle_id"] for c in rows)
        names = Counter(c.get("nickname") for c in rows)
        order = dict.fromkeys(c["vehicle_id"] for zone in ("五区", "四区")
                              for c in rows if zone in c["zones"])
        rank = {vid: i for i, vid in enumerate(order)}
        pool = {}
        for car in rows:
            vid, nick = car["vehicle_id"], car.get("nickname")
            if ids[vid] != 1:
                pool[vid] = False
                continue
            if not {"五区", "四区"}.intersection(car["zones"]):
                pool[vid] = None
                continue
            if (not nick or nick.strip() != nick or any(ch in nick for ch in ",，、;；|:\r\n")
                    or names[nick] != 1
                    or doc["id_to_nickname"].get(vid) != nick
                    or doc["nickname_to_id"].get(nick) != vid):
                pool[vid] = False
                continue
            rule = car.get("star_rule") or {}
            low, high = rule.get("min", 1), rule.get("max", 6)
            if type(low) is not int or type(high) is not int or not 1 <= low <= high <= 6:
                pool[vid] = False
                continue
            pool[vid] = dict(nick=nick, rank=rank[vid], low=low, high=high, zone4=rule.get("zone4Max"))
        return {"pool": pool}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"error": "国服擂台数据缺失或损坏，请更新车单页面。"}


def render(template, cars, config, has_scan, garage_key=None):
    rp = racepick_pool(template.parent.parent / "data/generated/duel_mea_strategy.json")
    data = json.dumps(dict(cars=cars, base=config, hasScan=has_scan, garageKey=garage_key, racepick=rp),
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


def write_planner(root, folder, *, cumulative=None, filename="MA9-选车顺序.html", stopping=lambda: False):
    """Write a private snapshot beside a completed export, never overwrite a user configuration."""
    root, folder = Path(root), Path(folder)
    template = root / "tools/mp_car_planner.html"
    user_config = root / "config/mp_car_selection_strategy.json"
    config = json.loads((root / "data/sources/mp_car_selection_strategy.json").read_bytes())
    if cumulative is None:
        rows = choices(root, folder / "garage.json", stopping=stopping)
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
    if stopping():
        raise InterruptedError("planner cancelled")
    with path.open("x", encoding="utf8") as stream:
        stream.write(html)
    return sum(c["confirmed"] for c in rows)
