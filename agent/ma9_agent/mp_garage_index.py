"""Private positive-only garage view for the local MP order editor."""
import csv
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from .garage_profile import load_user_garage_scan
from .duel_selection import _star_ranks, stock_floor
from .garage_stars import confirmed_cover, valid_pair
from .user_garage_processing import account_key


def read_scan_ledger(scan, verified):
    """Use the current scan receipt, never a neighbouring account's ledger."""
    path = Path(scan).with_name("observation-ledger.json")
    digest = verified.get("profile", {}).get("observation_ledger_sha256")
    if not path.is_file():
        if digest is not None:
            raise ValueError("personal garage/session/catalog binding mismatch")
        return []
    data = path.read_bytes()
    if digest is not None and hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("personal garage/session/catalog binding mismatch")
    rows = json.loads(data)
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("personal garage/session/catalog binding mismatch")
    return rows


def _detail_pair(items, profile, vid, score, listed, star_reader):
    """Only two ledger-bound, already owned and covered list rows can carry a visit."""
    if (len(items) != 2 or profile.get("coverage", {}).get("scan_mode") != "deep"
            or score is None or confirmed_cover(items[0]) != confirmed_cover(items[1])):
        return
    jobs = [o["source"]["native_job_id"] for o in items]
    readings, sources, returns = set(), [], []
    for obs in items:
        detail = obs.get("detail_star")
        if (obs.get("detail_status") != "verified" or not isinstance(detail, dict)
                or detail.get("vehicle_id") != vid or detail.get("scan_id") != profile["scan_id"]
                or detail.get("list_jobs") != jobs or not valid_pair(detail.get("stars"))
                or not confirmed_cover(obs) or obs["raw"].get("performance") != score):
            return
        frame = detail.get("source")
        if (not isinstance(frame, dict) or not frame.get("session_id") or not frame.get("request_id")
                or frame["session_id"] != obs["source"].get("session_id")):
            return
        readings.add(tuple(detail["stars"]))
        sources.append(frame)
        returns.append(detail.get("return_jobs"))
    if (len(readings) != 1 or not isinstance(returns[0], list) or len(returns[0]) != 2
            or returns[0] != returns[1] or sources[0]["session_id"] != sources[1]["session_id"]
            or sources[0]["request_id"] != sources[1]["request_id"]
            or not all(isinstance(s.get(k), str) and len(s[k]) == 64
                       for s in sources for k in ("pixel_sha256", "png_sha256"))
            or any(sources[0][k] == sources[1][k] for k in ("pixel_sha256", "png_sha256"))):
        return
    details = [s.get("native_job_id") for s in sources]
    ids = jobs + details + returns[0]
    if (not all(type(j) is int and j > 0 for j in ids) or len(set(ids)) != 6
            or listed.intersection(details + returns[0])):
        return
    pair = next(iter(readings))
    if star_reader is not None:
        review = getattr(star_reader, "review_detail", None)
        if not review or not all(review(o["source"], s) == pair for o, s in zip(items, sources)):
            return
    return pair, details


def summarize(rows, verified, ledger, *, star_reader=None, stopping=lambda: False):
    """Aggregate one validated export. Return IDs for which the detail pair added a reading."""
    profile = verified["profile"]
    bound = bool(profile.get("observation_ledger_sha256"))
    sources = {r["vehicle_id"]: [o["source"] for o in r["observations"]]
               for r in verified["owned_records"]}
    scores = defaultdict(lambda: defaultdict(set))
    stars = defaultdict(lambda: defaultdict(set))
    tiers = defaultdict(lambda: defaultdict(set))
    covers = defaultdict(set)
    details = defaultdict(list)
    listed = set()
    supplemented = set()
    for observation in ledger:
        if stopping():
            raise InterruptedError("planner cancelled")
        if not isinstance(observation, dict):
            continue
        vid, src, raw = observation.get("vehicle_id"), observation.get("source"), observation.get("raw")
        if (not isinstance(vid, str) or not isinstance(raw, dict)
                or observation.get("resolution") != "two_independent_frame_name_support"
                or not isinstance(src, dict) or type(src.get("native_job_id")) is not int
                or src["native_job_id"] <= 0 or src not in sources.get(vid, ())
                or src.get("scan_id") != profile["scan_id"] or raw.get("conflicts")
                or raw.get("owned", "owned") != "owned" or raw.get("geometry_uncertain")
                or raw.get("out_of_bounds") or not isinstance(raw.get("clipped", {}), dict)
                or any(raw.get("clipped", {}).values())):
            continue
        job = src["native_job_id"]
        listed.add(job)
        if bound and ("detail_status" in observation or "detail_star" in observation):
            details[vid].append(observation)
        values = raw.get("performance")
        if isinstance(values, list) and values and type(values[0]) is int:
            scores[vid][values[0]].add(job)
            if len(values) == 2 and type(values[1]) is int and 100 <= values[0] <= values[1]:
                tiers[vid][tuple(values)].add(job)
        # Legacy scans have no bound star field. Read their pixels only when
        # explicitly requested by the offline editor.
        pair = star_reader(src) if star_reader else (observation.get("star_band") if bound else None)
        if valid_pair(pair):
            stars[vid][tuple(pair)].add(job)
        # Retain unknown and malformed observations as vetoes. Failure to
        # read an exposed row, even once, is not proof that it was hidden.
        covers[vid].add(confirmed_cover(observation) if bound and pair is None else None)
    for row in rows:
        for field in ("score", "starCandidate", "tierStarHint", "bands", "readings", "seen"):
            row.pop(field, None)
        if not row["confirmed"]:
            continue
        vid = row["id"]
        row["seen"] = profile["vehicles"][vid].get("last_seen_at")
        readings = scores[vid]
        row["readings"] = [[v, sorted(jobs)] for v, jobs in sorted(readings.items())]
        # Leading digits can disappear in compressed frames. Keep every read
        # in the receipt, but a value below stock cannot be a current rating.
        floor = row.get("stock", 100)
        possible = [(v, jobs) for v, jobs in readings.items() if floor == 100 or v >= floor]
        if len(possible) == 1:
            value, jobs = possible[0]
            if len(jobs) >= 2 and floor <= value <= (row["top"] or 0):
                row["score"] = value
        # A banner can hide the stars. Two identical current/ceiling reads
        # and a complete, strictly increasing class curve yield a ranking
        # hint only. Never expose it as a visual or confirmed star reading.
        curve = row.get("tier_ranks", ())
        if curve and (not isinstance(curve, (list, tuple)) or len(curve) != row["cap"]
                      or not all(type(v) is int and v > 0 for v in curve)
                      or curve[-1] != row["top"] or any(a >= b for a, b in zip(curve, curve[1:]))):
            curve = ()
        tier = None
        ceilings = [(v, jobs) for (s, v), jobs in tiers[vid].items() if s == row.get("score")]
        if curve and len(ceilings) == 1:
            ceiling, jobs = ceilings[0]
            if len(jobs) >= 2 and ceiling in curve:
                tier = curve.index(ceiling) + 1
        contributed = False
        if details[vid]:
            score = None
            if len(ceilings) == 1 and len(ceilings[0][1]) >= 2:
                score = [row.get("score"), ceilings[0][0]]
            detail = _detail_pair(details[vid], profile, vid, score, listed, star_reader)
            if detail:
                pair, jobs = detail
                contributed = len(stars[vid][pair]) < 2
                stars[vid][pair].update(jobs)
        if len(stars[vid]) == 1:
            (lit, total), jobs = next(iter(stars[vid].items()))
            if (len(jobs) >= 2 and total == row["cap"] and tier in (None, lit)
                    and (not curve or row.get("score", 0) <= curve[lit-1])):
                row["starCandidate"] = lit
                if contributed:
                    supplemented.add(vid)
        elif (not stars[vid] and not details[vid] and tier is not None and len(covers[vid]) == 1
              and None not in covers[vid]):
            row["tierStarHint"] = tier
    return supplemented


def choices(root, scan=None, *, star_reader=None, star_previews=None, stopping=lambda: False):
    catalog = json.loads((root / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
    owned = {}
    if scan:
        verified = load_user_garage_scan(scan)
        owned = {r["vehicle_id"]: r for r in verified["owned_records"]}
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
        if bound.get("class", row["class"]) != row["class"]:
            bound = {}
        record = owned.get(row["id"], {})
        confirmed = record.get("name") == title and record.get("catalog_class", row["class"]) == row["class"]
        top = int(bound.get("score") or 0) or None
        cap = bound.get("stars_symbol", "").count("★") or None
        cars.append(dict(id=row["id"], title=title, league=row["league"], grade=row["class"],
                         confirmed=confirmed, terms=names.get(title, []), top=top, cap=cap))
        if confirmed:
            cars[-1].update(stock=stock_floor(bound), tier_ranks=_star_ranks(bound, cap, top))
    if scan and not stopping():
        ledger = read_scan_ledger(scan, verified)
        if ledger:
            summarize(cars, verified, ledger, star_reader=star_reader, stopping=stopping)
        if star_previews is not None:
            for row in cars:
                if stopping():
                    raise InterruptedError("planner cancelled")
                star_previews.attach(row, verified["profile"])
    for row in cars:
        for internal in ("stock", "tier_ranks", "tierStarHint"):
            row.pop(internal, None)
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


def write_planner(root, folder, *, cumulative=None, filename="MA9-选车顺序.html", stopping=lambda: False,
                  star_previews=None):
    """Write a private snapshot beside a completed export, never overwrite a user configuration."""
    root, folder = Path(root), Path(folder)
    template = root / "tools/mp_car_planner.html"
    user_config = root / "config/mp_car_selection_strategy.json"
    config = json.loads((root / "data/sources/mp_car_selection_strategy.json").read_bytes())
    if cumulative is None:
        rows = choices(root, folder / "garage.json", stopping=stopping, star_previews=star_previews)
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
