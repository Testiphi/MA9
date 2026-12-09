"""Sync CN car catalog & full Gauntlet strategy data from a local data export directory.

Read-only with respect to the source directory. Produces:
1. Updated ``data/sources/国服_a9mmgj_top.csv`` & ``data/generated/vehicle_catalog.json``
   (preserving every existing ``car_<sha256>`` ID and ``vehicle_league_overrides.json``).
2. ``data/generated/duel_mea_strategy.json`` — complete 83-track × 2-zone × 4-tier
   (理论/高手/普通/自动) Gauntlet strategy snapshot with MA9 stable ``vehicle_id``
   mappings, car stats (speed/accel/handling/nitro), ``zones``, and ``star_rule``.
3. Refreshed ``data/generated/duel_auto_candidates.json`` (schema v1) for full
   backward compatibility with existing MA9 modules.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE_ROOT = Path(os.environ["MA9_STRATEGY_SOURCE_DIR"]) if os.environ.get("MA9_STRATEGY_SOURCE_DIR") else None
LEAGUES = {"青铜", "白银", "黄金", "白金", "翡翠", "钻石", "精英", "宗师", "传奇"}
ZONES = ("五区", "四区")
TIERS = ("理论", "高手", "普通", "自动")


def catalog_key(title: str) -> str:
    text = unicodedata.normalize("NFKD", str(title).casefold())
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", text)


def vehicle_id(title: str) -> str:
    return "car_" + hashlib.sha256(catalog_key(title).encode("utf-8")).hexdigest()[:16]


def norm_key(value: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKC", str(value)).casefold() if ch.isalnum()
    )


def sha_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def sync_vehicle_catalog(mea_csv: Path | None) -> tuple[dict, dict]:
    source_csv = ROOT / "data/sources/国服_a9mmgj_top.csv"
    catalog_path = ROOT / "data/generated/vehicle_catalog.json"
    overrides_path = ROOT / "data/sources/vehicle_league_overrides.json"

    previous = json.loads(catalog_path.read_text(encoding="utf-8"))
    previous_ids = {row["title"]: row["id"] for row in previous["vehicles"]}

    if mea_csv is not None and mea_csv.is_file():
        shutil.copy2(mea_csv, source_csv)

    with source_csv.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))

    overrides = (
        json.loads(overrides_path.read_text(encoding="utf-8"))
        if overrides_path.is_file()
        else {}
    )
    vehicles = []
    seen_keys: set[str] = set()
    for row in rows:
        title = row["title"].strip()
        cls = row["class"].strip()
        league = overrides.get(title, row["league"].strip())
        if cls not in set("DCBASR") or league not in LEAGUES:
            raise ValueError(f"invalid catalog row: {title!r} class={cls!r} league={league!r}")
        k = catalog_key(title)
        if k in seen_keys:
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
    catalog_path.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return catalog, {"previous_count": len(previous_ids), "new_count": len(vehicles), "added": added}


def build_mea_strategy(mea_repo: Path, catalog: dict) -> tuple[dict, dict, dict]:
    cars_path = mea_repo / "cars.json"
    gauntlet_path = mea_repo / "gauntlet_data.json"
    cars_raw = cars_path.read_bytes()
    gauntlet_raw = gauntlet_path.read_bytes()
    cars_doc = json.loads(cars_raw.decode("utf-8-sig"))
    gauntlet_doc = json.loads(gauntlet_raw.decode("utf-8-sig"))

    by_title = {norm_key(row["title"]): row for row in catalog["vehicles"]}
    if len(by_title) != len(catalog["vehicles"]):
        raise ValueError("MA9 catalog contains ambiguous normalized titles")

    nickname_map: dict[str, str] = dict(cars_doc.get("_nickname_map", {}))
    cars_out: list[dict] = []
    nickname_to_id: dict[str, str] = {}
    id_to_nickname: dict[str, str] = {}
    title_to_id: dict[str, str] = {}
    unresolved_cars: list[str] = []

    for row in cars_doc["cars"]:
        title = row["title"]
        matched = by_title.get(norm_key(title))
        if matched is None:
            unresolved_cars.append(title)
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

    for alias, target_title in nickname_map.items():
        matched = by_title.get(norm_key(target_title))
        if matched is not None:
            nickname_to_id.setdefault(alias, matched["id"])

    if unresolved_cars:
        raise ValueError(f"MEA cars missing from MA9 catalog: {unresolved_cars}")

    unresolved_aliases: set[str] = set()
    tracks_strategy: list[dict] = []
    tracks_auto_v1: list[dict] = []
    seen_tracks: set[tuple[str, str]] = set()
    tier_counts = {t: 0 for t in TIERS}

    for track in gauntlet_doc["tracks"]:
        big, small = track["大地图"], track["小地图"]
        pair = (big, small)
        if pair in seen_tracks:
            raise ValueError(f"duplicate MEA track: {big}/{small}")
        seen_tracks.add(pair)

        zones_full: dict[str, dict[str, list[dict]]] = {}
        zones_auto_v1: dict[str, list[str]] = {}
        for zone in ZONES:
            zone_src = track.get(zone, {})
            tiers_out: dict[str, list[dict]] = {}
            auto_ids: list[str] = []
            seen_auto: set[str] = set()
            for tier in TIERS:
                entries_out: list[dict] = []
                for entry in zone_src.get(tier, []):
                    cars_list = entry.get("cars") or []
                    if len(cars_list) != 1:
                        raise ValueError(f"expected single car entry in {big}/{small}/{zone}/{tier}: {entry}")
                    c0 = cars_list[0]
                    alias = c0["name"]
                    target_title = nickname_map.get(alias, alias)
                    matched = by_title.get(norm_key(target_title))
                    if matched is None:
                        unresolved_aliases.add(alias)
                        continue
                    vid = matched["id"]
                    item: dict = {
                        "vehicle_id": vid,
                        "name": alias,
                        "stars": c0.get("stars"),
                        "oc": bool(c0.get("oc", False)),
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
        tracks_strategy.append(track_item)
        tracks_auto_v1.append({"big": big, "small": small, "zones": zones_auto_v1})

    if unresolved_aliases:
        raise ValueError(f"unresolved MEA car aliases: {sorted(unresolved_aliases)}")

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
        "cars": len(cars_out),
        "tracks": len(tracks_strategy),
        "nicknames": len(nickname_to_id),
        "tier_entry_counts": tier_counts,
        "total_entries": sum(tier_counts.values()),
    }
    return strategy_doc, auto_v1_doc, summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", "--mea-root", dest="source_dir", type=Path, default=DEFAULT_SOURCE_ROOT,
                        help="Local directory containing repo/{cars.json,gauntlet_data.json} (or set MA9_STRATEGY_SOURCE_DIR)")
    parser.add_argument("--skip-csv-sync", action="store_true")
    args = parser.parse_args(argv)
    if args.source_dir is None:
        parser.error("Provide --source-dir or set MA9_STRATEGY_SOURCE_DIR")

    mea_root = args.source_dir.resolve()
    mea_repo = mea_root / "repo"
    mea_csv = None if args.skip_csv_sync else (mea_root / "数据源/国服_a9mmgj_top.csv")

    catalog, cat_report = sync_vehicle_catalog(mea_csv)
    strategy_doc, auto_v1_doc, summary = build_mea_strategy(mea_repo, catalog)

    strategy_out = ROOT / "data/generated/duel_mea_strategy.json"
    auto_out = ROOT / "data/generated/duel_auto_candidates.json"
    strategy_out.write_text(
        json.dumps(strategy_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    auto_out.write_text(
        json.dumps(auto_v1_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "catalog": cat_report,
                "strategy_output": str(strategy_out),
                "auto_v1_output": str(auto_out),
                **summary,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
