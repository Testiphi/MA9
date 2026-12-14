"""Reproduce the MP alias audit from local bilingual and layout exports.

Default operation checks the committed evidence against both bundles. Pass
--maps and --layouts to verify the local source hashes and native identities.
Use --apply only when intentionally rebuilding from the upstream bundles.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "data/sources/mp_track_alias_evidence.json"
BUNDLES = [ROOT / "data/generated" / filename for filename in (
    "multiplayer_strategies_v2.json", "all_261_strategies_v2.json")]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def inspect(maps, layouts, mp, previous):
    files = {}
    records = []
    pending = []
    approved = previous.get("overrides", [])
    prior_keys = {(r["city"], r["alias"]) for r in previous.get("verified", []) + approved}
    index = {(v["city_asset"], v["en_route_name"]): (c, k, v)
             for c, group in mp["tracks"].items() for k, v in group.items()}
    require(len(index) == mp["total_tracks"], "non-unique strategy keys")
    for path in sorted(maps.glob("*/submaps.json")):
        doc = read(path)
        asset = doc["city"]
        layout_file = layouts / (asset + ".json")
        files[path.parent.name] = dict(asset=asset, submaps_sha256=sha(path), layout_sha256=sha(layout_file))
        routes = read(layout_file)["routes"]
        events = {ev["event_id"]: (rt, ev) for rt in routes for ev in rt["events"]}
        for track in doc["submaps"]:
            alias, en = track["name"], track["name_en"]
            pair = index.get((asset, en))
            if not pair or not re.search(r"[\u4e00-\u9fff]", alias):
                continue
            city, key, strategy = pair
            if alias == key or (alias in strategy["aliases"] and (city, alias) not in prior_keys):
                continue
            route, source = events[track["event_id"]]
            target_route, target = events[strategy["event_id"]]
            require(route["id"] == track["id"] and source["design_tag"] == track["design_tag"]
                    and source["nitro_tag"] == track["nitro_tag"], (alias, "layout mismatch"))
            entry = dict(code=path.parent.name, city=city, alias=alias, track=key, english=en,
                         route_id=track["id"], event=source["event_id"], strategy_event=target["event_id"],
                         design=source["design_tag"], nitro=source["nitro_tag"],
                         graphs=source["graph_candidates"])
            if source["event_id"] == target["event_id"]:
                entry["proof"] = "same_event"
            else:
                entry.update(strategy_route_id=target_route["id"], strategy_design=target["design_tag"],
                             strategy_nitro=target["nitro_tag"], strategy_graphs=target["graph_candidates"])
                if (not source["graph_candidates"] or source["graph_candidates"] != target["graph_candidates"]
                        or not source["nitro_tag"] or source["nitro_tag"] != target["nitro_tag"]
                        or target["design_tag"] not in (source["design_tag"], source["design_tag"] + "_MHA")):
                    pending.append(entry)
                    continue
                entry["proof"] = "same_graph_and_nitro"
            records.append(entry)
    require(len(files) == 22 and records, "incomplete local exports")
    # A manual binding applies only to the reviewed pair of layouts. Do not
    # extend it to future variants merely because the display name matches.
    require(all(entry in pending for entry in approved), "review changed manual bindings")
    return dict(sources=["spectator-viewer/maps/<code>/submaps.json", "exports/route-layouts/<asset>.json"],
                files=files, verified=records, overrides=approved,
                held=[entry for entry in pending if entry not in approved])


def check(bundle, evidence, apply=False):
    seen = set()
    for r in evidence["verified"] + evidence["overrides"]:
        city, key, alias = r["city"], r["track"], r["alias"]
        doc = bundle["tracks"][city][key]
        require((city, alias) not in seen, alias)
        seen.add((city, alias))
        require(doc["event_id"] == r["strategy_event"] and doc["en_route_name"] == r["english"]
                and doc["city_asset"] == evidence["files"][r["code"]]["asset"], (city, alias))
        require(r in evidence["overrides"] or
                (r["proof"] == "same_event" and r["event"] == r["strategy_event"]) or
                (r["proof"] == "same_graph_and_nitro" and r["graphs"] and r["graphs"] == r["strategy_graphs"]
                 and r["nitro"] == r["strategy_nitro"]), (alias, "invalid evidence"))
        full = f"{city}/{alias}"
        require(bundle["aliases"].get(full, [city, key]) == [city, key], full)
        if apply:
            if alias not in doc["aliases"]:
                doc["aliases"].append(alias)
            bundle["aliases"][full] = [city, key]
        require(alias in doc["aliases"] and bundle["aliases"].get(full) == [city, key], full)
        require(all(k == key or (alias != k and alias not in v["aliases"])
                    for k, v in bundle["tracks"][city].items()), full)
    for r in evidence["held"]:
        require((r["city"], r["alias"]) not in seen, "ambiguous alias")
    counts = Counter()
    for city, group in bundle["tracks"].items():
        for key, doc in group.items():
            counts[doc["status"]] += 1
            for alias in doc.get("aliases", []):
                full = f"{city}/{alias}"
                if apply:
                    bundle.setdefault("aliases", {}).setdefault(full, [city, key])
                require(bundle["aliases"].get(full) == [city, key], full)
    if "status_counts" in bundle:
        if apply:
            bundle["status_counts"] = dict(counts)
        require(bundle["status_counts"] == dict(counts), "status_counts mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--maps", type=Path)
    parser.add_argument("--layouts", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    docs = list(map(read, BUNDLES))
    evidence = read(EVIDENCE) if EVIDENCE.exists() else {}
    if args.maps or args.layouts or args.apply:
        require(args.maps and args.layouts, "supply both --maps and --layouts")
        actual = inspect(args.maps, args.layouts, docs[0], evidence)
        if not args.apply:
            require(actual == evidence, "local sources differ from recorded evidence")
        evidence = actual
    require(evidence.get("verified"), "missing evidence")
    for doc in docs:
        check(doc, evidence, args.apply)
    if args.apply:
        for path, doc in zip(BUNDLES, docs):
            data = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
            path.write_text(data, encoding="utf8", newline="\r\n" if b"\r\n" in path.read_bytes() else "\n")
        EVIDENCE.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(dict(Counter(r["proof"] for r in evidence["verified"])),
          "manual", len(evidence["overrides"]), "held", len(evidence["held"]))


if __name__ == "__main__":
    main()
