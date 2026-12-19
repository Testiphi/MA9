"""Preflight CN references by default. Publish only a reviewed digest, offline."""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE_ROOT = Path(os.environ["MA9_STRATEGY_SOURCE_DIR"]) if os.environ.get("MA9_STRATEGY_SOURCE_DIR") else None
LEAGUES = {"青铜", "白银", "黄金", "白金", "翡翠", "钻石", "精英", "宗师", "传奇"}
if __package__ in (None, ""):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))
from tools import mea_sync_transaction as tx, import_duel_selection_data as legacy
from tools.mea_sync_audit import ZONES, TIERS, compare, changes, provenance
from tools.mea_sync_validate import check, csv_rows, decode, label, validate


def catalog_key(title: str) -> str:
    text = unicodedata.normalize("NFKD", str(title).casefold())
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", text)


def vehicle_id(title: str) -> str:
    return "car_" + tx.digest(catalog_key(title).encode("utf-8"))[:16]


def norm_key(value: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKC", str(value)).casefold() if ch.isalnum()
    )


sha_bytes = tx.digest


def build_catalog(rows, previous, overrides):
    check(previous["schema_version"] == 1, "unsupported catalog")
    previous_ids = {}
    for r in previous["vehicles"]:
        title = label(r["title"], "previous title")
        check(title not in previous_ids, f"duplicate previous title: {title}")
        check(r["id"] == vehicle_id(title), f"stable ID changed for {title}: {r['id']}")
        previous_ids[title] = r["id"]
    check(previous_ids and len(set(previous_ids.values()))==len(previous_ids), "invalid previous IDs")
    check(not (overrides.keys()-rows.keys()), f"unknown override: {sorted(overrides.keys()-rows.keys())}")
    vehicles = []
    seen_keys = set()
    for row in rows.values():
        title = row["title"].strip()
        cls = row["class"].strip()
        league = overrides.get(title, row["league"].strip())
        if cls not in set("DCBASR") or league not in LEAGUES or not row["league"].strip():
            raise ValueError(f"invalid catalog row: {title!r} class={cls!r} league={league!r}")
        k = catalog_key(title)
        if not k or k in seen_keys:
            raise ValueError(f"duplicate catalog title: {title!r}")
        seen_keys.add(k)
        vid = vehicle_id(title)
        if title in previous_ids and previous_ids[title] != vid:
            raise ValueError(f"stable ID changed for {title!r}: {previous_ids[title]} != {vid}")
        vehicles.append({"id": vid, "title": title, "class": cls, "league": league})

    # Verify zero previously known vehicles vanished unexpectedly.
    new_titles = {v["title"] for v in vehicles}
    removed = sorted(set(previous_ids) - new_titles)
    added = sorted(new_titles - set(previous_ids))
    if removed:
        raise ValueError(f"refusing to drop existing catalog vehicles: {removed}")

    catalog = {
        "schema_version": 1,
        "source": "国服_a9mmgj_top.csv",
        "vehicles": vehicles,
    }
    check(len({r["id"] for r in vehicles}) == len(vehicles), "vehicle_id collision")
    return catalog, {"previous_count":len(previous_ids), "new_count":len(vehicles),
                     "added":added, "removed":removed, "overrides":overrides}


def convert(cars_raw, gauntlet_raw, catalog):
    cars_doc, gauntlet_doc = decode(cars_raw), decode(gauntlet_raw)
    aliases, excluded, references = validate(cars_doc, gauntlet_doc, catalog, norm_key)
    by_title = {norm_key(row["title"]): row for row in catalog["vehicles"]}
    if len(by_title) != len(catalog["vehicles"]):
        raise ValueError("MA9 catalog contains ambiguous normalized titles")

    excluded_titles = {r["title"] for r in excluded}
    cars_out: list[dict] = []
    nickname_to_id: dict[str, str] = {}
    id_to_nickname: dict[str, str] = {}
    title_to_id: dict[str, str] = {}

    for row in cars_doc["cars"]:
        title = row["title"]
        matched = by_title.get(norm_key(title))
        if matched is None:
            check(title in excluded_titles, f"unmapped car: {title}")
            continue
        vid = matched["id"]
        nick = row.get("nickname")
        title_to_id[title] = vid
        if nick:
            nickname_to_id[nick] = vid
            id_to_nickname[vid] = nick
        cars_out.append(
            {
                "vehicle_id": vid,
                "title": matched["title"],
                "nickname": nick,
                "class": row.get("class") or matched["class"],
                "league": matched["league"],
                "score": row.get("score"),
                "max_speed": row.get("max_speed"),
                "acceleration": row.get("acceleration"),
                "handling": row.get("handling"),
                "nitro": row.get("nitro"),
                "zones": list(row["zones"]) if row.get("zones") else [],
                "star_rule": row.get("star_rule"),
            }
        )

    for alias, target in aliases.items():
        if target in by_title:
            nickname_to_id[alias] = by_title[target]["id"]

    tracks_strategy: list[dict] = []
    tracks_auto_v1: list[dict] = []
    tier_counts = {t: 0 for t in TIERS}

    for track in gauntlet_doc["tracks"]:
        big, small = track["大地图"], track["小地图"]
        zones_full: dict[str, dict[str, list[dict]]] = {}
        zones_auto_v1: dict[str, list[str]] = {}
        for zone in ZONES:
            zone_src = track[zone]
            tiers_out: dict[str, list[dict]] = {}
            auto_ids: list[str] = []
            seen_auto: set[str] = set()
            for tier in TIERS:
                entries_out: list[dict] = []
                for entry in zone_src[tier]:
                    c0, = entry["cars"]
                    alias = c0["name"]
                    matched = by_title[aliases.get(alias,norm_key(alias))]
                    vid = matched["id"]
                    item: dict = {
                        "vehicle_id": vid,
                        "name": alias,
                        "stars": c0.get("stars") or entry.get("stars"),
                        "oc": bool(c0.get("oc") or entry.get("oc")),
                    }
                    if entry.get("time") is not None:
                        item["time"] = entry["time"]
                    if entry.get("sc"):
                        item["sc"] = True
                        if entry.get("sc_type"):
                            item["sc_type"] = entry["sc_type"]
                    entries_out.append(item)
                    tier_counts[tier] += 1
                    if tier == "自动" and vid not in seen_auto:
                        auto_ids.append(vid)
                        seen_auto.add(vid)
                tiers_out[tier] = entries_out
            zones_full[zone] = tiers_out
            zones_auto_v1[zone] = auto_ids

        track_item: dict = {"big": big, "small": small, "zones": zones_full}
        if track.get("has_special_route"):
            track_item["has_special_route"] = True
        if track.get("special_route_note"):
            track_item["special_route_note"] = track["special_route_note"]
        tracks_strategy.append(track_item)
        tracks_auto_v1.append({"big": big, "small": small, "zones": zones_auto_v1})

    strategy_doc = {
        "schema_version": 2,
        "server": "cn",
        "source": "ma9-gauntlet-strategy-data",
        "source_sha256": {
            "cars.json": sha_bytes(cars_raw),
            "gauntlet_data.json": sha_bytes(gauntlet_raw),
        },
        "cars": cars_out,
        "nickname_to_id": nickname_to_id,
        "id_to_nickname": id_to_nickname,
        "title_to_id": title_to_id,
        "tracks": tracks_strategy,
    }
    auto_v1_doc = {
        "schema_version": 1,
        "source": "ma9-gauntlet-strategy-data",
        "source_sha256": sha_bytes(gauntlet_raw),
        "candidate_tier": "自动",
        "tracks": tracks_auto_v1,
    }
    summary = {
        "excluded": excluded, "references": references,
        "cars": len(cars_out),
        "tracks": len(tracks_strategy),
        "nicknames": len(nickname_to_id),
        "tier_entry_counts": tier_counts,
        "total_entries": sum(tier_counts.values()),
    }
    return strategy_doc, auto_v1_doc, summary



def build_mea_strategy(mea_repo, catalog):
    return convert((mea_repo/"cars.json").read_bytes(), (mea_repo/"gauntlet_data.json").read_bytes(), catalog)


def verify_snapshot(catalog, strategy, auto):
    check(strategy["schema_version"] == 2 and strategy["server"] == "cn"
          and auto["schema_version"] == 1 and auto["candidate_tier"] == "自动"
          and auto["source_sha256"] == strategy["source_sha256"]["gauntlet_data.json"],
          "inconsistent strategy/auto version or source hash")
    ids = {r["id"]:r["title"] for r in catalog["vehicles"]}
    by_id = {r["vehicle_id"]:r["title"] for r in strategy["cars"]}
    check(len(by_id)==len(strategy["cars"]) and ids==by_id, "strategy/catalog ID mismatch")
    for name,vid in strategy["title_to_id"].items():
        check(vid in ids and norm_key(ids[vid])==norm_key(name),f"unstable title mapping: {name}")
    check(set(strategy["title_to_id"].values()) == set(ids), "incomplete title mapping")
    for alias,vid in strategy["nickname_to_id"].items():
        check(vid in ids, f"unknown alias ID: {alias}")
    for r in strategy["cars"]:
        if r["nickname"]:
            check(strategy["id_to_nickname"][r["vehicle_id"]]==r["nickname"] and
                  strategy["nickname_to_id"][r["nickname"]]==r["vehicle_id"], f"nickname mismatch: {r['title']}")
    for t in strategy["tracks"]:
        check(set(t["zones"])==set(ZONES),f"invalid zones: {t['small']}")
        for z,tiers in t["zones"].items():
            check(set(tiers)==set(TIERS),f"invalid tiers: {t['small']}/{z}")
            for entries in tiers.values():
                for e in entries:
                    vid = strategy["nickname_to_id"].get(e["name"],strategy["title_to_id"].get(e["name"]))
                    check(vid in ids and vid==e["vehicle_id"],f"unknown or mismatched reference: {e}")


def by_title(rows):
    return {r["title"]:r for r in rows}


def table_changes(before, after):
    return {k:diff for k in sorted(before.keys() | after.keys())
            if (diff:=changes(before.get(k,{}),after.get(k,{})))}


def withdrawn_exclusions(removed, histories, previous, old, old_auto, current_cars, catalog):
    """Prove that removed source rows never belonged to the installed CN snapshot."""
    if not removed:
        return []
    cars, tracks = histories["cars.json"], histories["gauntlet_data.json"]
    check(cars and tracks, "cannot verify withdrawn rows without both historical inputs")
    # provenance matched both historical files to their embedded byte digests.
    # Re-encoding them for replay can change whitespace, so compare the entire
    # payload separately from the source hashes.
    replay, auto, audit = convert(tx.encode(cars), tx.encode(tracks), previous)
    for actual, installed in ((replay, old), (auto, old_auto)):
        check({k: v for k, v in actual.items() if k != "source_sha256"}
              == {k: v for k, v in installed.items() if k != "source_sha256"},
              "historical CN snapshot does not reproduce installed data")
    excluded = by_title(audit["excluded"])
    prior = by_title(cars["cars"])
    retained = {norm_key(r["title"]) for r in current_cars["cars"]}
    ids = {r["id"] for doc in (previous, catalog) for r in doc["vehicles"]}
    for title in removed:
        row = excluded.get(title)
        check(row and not row["zones"] and row["references"] == 0 and not row["aliases"]
              and prior[title].get("vehicle_id") is None and prior[title].get("star_rule") is None
              and norm_key(title) not in retained and vehicle_id(title) not in ids,
              f"upstream deleted vehicles: {title}")
    return [excluded[title] for title in removed]


def prepare(root, source, skip_csv=False):
    root,source = root.resolve(),source.resolve()
    repo = source/"repo"
    local = tx.snapshot(root)
    raw = {name:(repo/name).read_bytes() for name in ("cars.json","gauntlet_data.json")}
    csv_data = local[tx.CSV] if skip_csv else (source/"数据源"/Path(tx.CSV).name).read_bytes()
    raw["csv"] = csv_data
    previous, old, old_auto, overrides = [decode(local[k]) for k in
                                         (tx.CATALOG,tx.STRATEGY,tx.AUTO,tx.OVERRIDES)]
    rows, prev_rows = csv_rows(csv_data), csv_rows(local[tx.CSV])
    check(set(prev_rows)==set(by_title(previous["vehicles"])), "local CSV and catalog disagree")
    check(not (set(next(iter(prev_rows.values()))) - set(next(iter(rows.values())))),
          "upstream CSV lost columns")
    catalog, cat_report = build_catalog(rows, previous, overrides)
    check(len(set(norm_key(title) for title in rows))==len(rows), "duplicate normalized MA9 title")
    for key in ("stars_symbol","max_stars",*(f"star_{i}_rank" for i in range(1,7))):
        for title,prev in prev_rows.items():
            check(not prev.get(key) or rows[title].get(key), f"lost CSV value: {title}/{key}")
    strategy, auto, summary = convert(raw["cars.json"],raw["gauntlet_data.json"],catalog)
    verify_snapshot(previous, old, old_auto)
    verify_snapshot(catalog,strategy,auto)
    independent, audit = legacy.from_bytes(raw["gauntlet_data.json"],raw["cars.json"],catalog)
    check(not audit["unresolved_aliases"] and independent["tracks"]==auto["tracks"],
          "independent automatic order differs")
    sources = {}
    histories = {}
    for name in ("cars.json","gauntlet_data.json"):
        sources[name], histories[name] = provenance(repo, name, raw[name], old["source_sha256"][name])
    sources["csv"] = dict(working_sha256=sha_bytes(csv_data), embedded_sha256=sha_bytes(local[tx.CSV]),
                          format_only=prev_rows==rows and csv_data!=local[tx.CSV],
                          origin="local" if skip_csv else "数据源/国服_a9mmgj_top.csv")
    car_diff = table_changes(by_title(old["cars"]),by_title(strategy["cars"]))
    route_diff = compare(old,strategy,old_auto,auto,histories["gauntlet_data.json"],
                         decode(raw["gauntlet_data.json"]))
    output = {tx.CSV:csv_data}
    for key,doc in ((tx.CATALOG,catalog),(tx.STRATEGY,strategy),(tx.AUTO,auto)):
        blob = tx.encode(doc)
        if b"\r\n" in local[key]:
            blob = blob.replace(b"\n",b"\r\n")
        if key == tx.CATALOG:
            # Compare to the candidate with the same line endings used for application.
            cat_report["catalog_format_only"] = previous == catalog and local[key] != blob
        output[key] = local[key] if decode(local[key]) == doc else blob
    cat_report["order_changed"] = list(prev_rows) != list(rows)
    cat_report["attribute_changes"] = table_changes(by_title(previous["vehicles"]),by_title(catalog["vehicles"]))
    cat_report["mapping_anomalies"] = []
    if histories["cars.json"]:
        prev = by_title(histories["cars.json"]["cars"])
        current_cars = decode(raw["cars.json"])
        now = by_title(current_cars["cars"])
        cat_report["upstream_added"] = sorted(now.keys()-prev.keys())
        cat_report["upstream_removed"] = sorted(prev.keys()-now.keys())
        cat_report["upstream_changed"] = {k:diff for k in sorted(prev.keys() & now.keys())
                                          if (diff:=changes(prev[k],now[k]))}
        cat_report["withdrawn_exclusions"] = withdrawn_exclusions(
            cat_report["upstream_removed"], histories, previous, old, old_auto, current_cars, catalog)
    route_diff["auto"]["independent_verified"] = True
    route_diff["auto"]["metadata_only"] = (old_auto["tracks"]==auto["tracks"] and old_auto!=auto)
    policy = {f.name:sha_bytes(f.read_bytes()) for f in
              [Path(__file__),Path(legacy.__file__),*sorted(Path(__file__).parent.glob("mea_sync_*.py"))]}
    manifest = dict(schema=1, server="cn",skip_csv=skip_csv,inputs=tx.hashes(raw),
                    before=tx.hashes(local),after=tx.hashes({**local,**output}),tool=policy)
    approval = sha_bytes(json.dumps(manifest,sort_keys=True).encode())
    report = dict(manifest,status="ready",approval_sha256=approval,sources=sources,
                  catalog=cat_report, csv_changes=table_changes(prev_rows,rows),
                  car_changes=car_diff, aliases=changes(old["nickname_to_id"],strategy["nickname_to_id"]),
                  strategy=summary, comparison=route_diff)
    # Git history inspection can take seconds. Recheck the working bytes last.
    check(local == tx.snapshot(root) and
          all(raw[name]==(repo/name).read_bytes() for name in ("cars.json","gauntlet_data.json")) and
          (skip_csv or csv_data==(source/"数据源"/Path(tx.CSV).name).read_bytes()),
          "inputs changed during preflight")
    return report, output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir","--mea-root",dest="source_dir",type=Path,default=DEFAULT_SOURCE_ROOT)
    parser.add_argument("--skip-csv-sync",action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run",action="store_true",help="default; JSON to stdout only")
    modes.add_argument("--apply",metavar="APPROVAL_SHA256")
    modes.add_argument("--rollback",metavar="BACKUP_ID")
    modes.add_argument("--recover",metavar="PENDING_ID")
    args = parser.parse_args(argv)
    try:
        if args.rollback is not None or args.recover is not None:
            report = tx.restore(ROOT,args.rollback or args.recover,recover=args.recover is not None)
        elif args.source_dir is None:
            parser.error("provide --source-dir <RacePick workspace> or MA9_STRATEGY_SOURCE_DIR")
        elif args.apply is not None:
            report = tx.publish(ROOT,args.source_dir,args.skip_csv_sync,args.apply,prepare)
        else:
            report,_ = prepare(ROOT,args.source_dir,args.skip_csv_sync)
    except (ValueError,TypeError,KeyError,IndexError,AttributeError,OSError,csv.Error,OverflowError) as exc:
        blocked = dict(status="blocked",reason=f"{type(exc).__name__}: {exc}")
        if args.source_dir is not None and not (args.rollback or args.recover):
            paths = {k:ROOT/k for k in tx.LOCAL}
            paths.update({k:args.source_dir/"repo"/k for k in ("cars.json","gauntlet_data.json")})
            if not args.skip_csv_sync:
                paths["csv"] = args.source_dir/"数据源"/Path(tx.CSV).name
            blocked["observed_sha256"] = {}
            for key,path in paths.items():
                try:
                    blocked["observed_sha256"][key] = sha_bytes(path.read_bytes())
                except OSError:
                    blocked["observed_sha256"][key] = None
        print(json.dumps(blocked,ensure_ascii=False))
        return 1
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
