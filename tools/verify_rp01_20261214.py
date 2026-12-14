"""Read-only check of the 2026-12-14 CN handoff, before or after MA9 publication."""
from collections import Counter
from decimal import Decimal
from pathlib import Path
import argparse
import json
import re
import sys
import zipfile

if __package__ in (None, ""):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.sync_mea_strategy import ROOT, TIERS, ZONES, check, decode, prepare, tx, verify_snapshot

APPROVAL = "c71bdeb9a89e4fce91639168510b7d78f9b1438f8f5a769689fb87c4511cc419"
MANIFEST = "5951788ba356ce8dae4e6017d42685436b0991beaa64054fb8db22f83fca63ad"


def groups(doc):
    return {(t["big"], t["small"], z, tier): t["zones"][z][tier]
            for t in doc["tracks"] for z in ZONES for tier in TIERS}


def audit(source, backup_id=None):
    raw = (source/"本地归档/RP-01-20261214/manifest.json").read_bytes()
    check(tx.digest(raw) == MANIFEST, "upstream manifest changed; review again")
    receipt = decode(raw)
    files = receipt["files"]
    paths = [source/"数据源"/Path(tx.CSV).name, source/"repo/cars.json",
             source/"repo/gauntlet_data.json", source/"repo/car_display_nicknames.json",
             source/"repo/car_search_aliases.json", ROOT/tx.OVERRIDES]
    inputs = [p.read_bytes() for p in paths]
    for i, blob in enumerate(inputs):
        check(tx.digest(blob) == files[i]["sha256"], f"handoff file changed: {paths[i]}")
    freeze = source/"本地归档/release-rt-20261213/data-freeze.zip"
    check(tx.digest(freeze.read_bytes()) == files[20]["sha256"], "freeze checksum")
    with zipfile.ZipFile(freeze) as z:
        for i in (1,2):
            check(z.read("runtime/"+paths[i].name) == inputs[i], f"freeze mismatch: {paths[i]}")

    live = tx.snapshot(ROOT)
    if backup_id is None:
        report, candidate = prepare(ROOT, source)
        before, after = live, {**live, **candidate}
    else:
        check(re.fullmatch("[a-f0-9]{32}",backup_id), "invalid backup ID")
        backup = tx.inside(ROOT, tx.STORE+"/"+backup_id)
        report = decode((backup/"manifest.json").read_bytes())
        check(report["id"] == backup_id and (backup/"state").read_bytes()==b"applied", "backup state")
        before = {k:(backup/Path(k).name).read_bytes() for k in tx.LOCAL}
        after = live
    check(report["approval_sha256"] == APPROVAL, "approval changed; review again")
    check(tx.hashes(before) == report["before"] and tx.hashes(after) == report["after"], "file set mismatch")
    check([tx.digest(before[k]) for k in tx.OUTPUTS] == [f["sha256"] for f in files[6:10]], "old baseline")
    check({k for k in tx.LOCAL if before[k]!=after[k]} == {tx.STRATEGY,tx.AUTO}, "unexpected writes")
    old, new = (decode(d[tx.STRATEGY]) for d in (before,after))
    auto = decode(after[tx.AUTO])
    verify_snapshot(decode(after[tx.CATALOG]), new, auto)
    check(new["source_sha256"] == {paths[i].name:tx.digest(inputs[i]) for i in (1,2)}, "source hashes")
    check(len(new["cars"])==354 and old["cars"]==new["cars"] and len(decode(inputs[5]))==6, "catalog")
    excluded = {r["title"] for r in report["strategy"]["excluded"] if not r["zones"] and not r["references"]}
    check(len(excluded)==22 and excluded=={r["title"] for r in receipt["extensions"]}, "extensions")
    left, right = groups(old), groups(new)
    check(left.keys()==right.keys() and len(right)==664, "track keys")
    delta = {k:(v,right[k]) for k,v in left.items() if v!=right[k]}
    expected = {tuple(g["group"]):(g["MA9"],g["RacePick"]) for g in receipt["groups"]}
    check(len(delta)==35 and delta==expected, "ordered group mismatches")
    check(report["comparison"]["operations"]==dict(added=6,removed=9,time=29,changed=29,reordered=8),
          "diff totals")
    check(decode(before[tx.AUTO])["tracks"] == auto["tracks"], "auto changed")
    check(len(auto["tracks"])==83 and sum(len(t["zones"][z]) for t in auto["tracks"] for z in ZONES)==622,
          "auto count")
    # Check both the exact decimal spelling and value. Never reformat a published time.
    def times(blob):
        return re.findall(rb'"time"\s*:\s*([0-9.eE+-]+)',blob)
    values = times(inputs[2])
    check(len(values)==2937 and values==times(after[tx.STRATEGY]), "time precision/order")
    data = json.loads(inputs[2],parse_float=Decimal)
    view = groups(json.loads(after[tx.STRATEGY],parse_float=Decimal))
    routes = Counter()
    for track, mapped in zip(data["tracks"], new["tracks"], strict=True):
        pair = (track["大地图"],track["小地图"])
        check(pair==(mapped["big"],mapped["small"]) and
              track["has_special_route"]==mapped.get("has_special_route",False) and
              track.get("special_route_note")==mapped.get("special_route_note"), str(pair))
        for zone in ZONES:
            for tier in TIERS:
                key = (*pair,zone,tier)
                for entry, row in zip(track[zone][tier],view[key],strict=True):
                    car, = entry["cars"]
                    check(car["name"]==row["name"] and car.get("stars")==row["stars"]
                          and car.get("oc",False)==row["oc"] and entry.get("time")==row.get("time")
                          and bool(entry.get("sc"))==bool(row.get("sc"))
                          and entry.get("sc_type")==row.get("sc_type"), str(key))
                    if row.get("sc"):
                        routes[row["sc_type"]]+=1
    counts = {tier:sum(len(v) for k,v in right.items() if k[-1]==tier) for tier in TIERS}
    check(counts=={k:v[1] for k,v in receipt["counts_MA9_RP"].items()} and sum(counts.values())==4802,
          "tier totals")
    check(sum(routes.values())==209 and len(routes)==9, "route counts")
    check(tx.snapshot(ROOT)==live, "MA9 changed during check")
    check(all(p.read_bytes()==b for p,b in zip(paths,inputs)), "inputs changed during check")
    return dict(status="verified", phase="installed" if backup_id else "preflight",
                backup_id=backup_id, approval_sha256=APPROVAL, manifest_sha256=MANIFEST,
                versions={k:receipt[k] for k in ("server","cn","freeze","release","app")},
                inputs={p.name:tx.digest(b) for p,b in zip(paths,inputs)},
                before=tx.hashes(before), after=tx.hashes(after),tool=report["tool"],
                counts=counts, changed_groups=len(delta), times=len(values), routes=dict(routes),
                auto_groups=166, auto_candidates=622, excluded=sorted(excluded))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir",type=Path,required=True)
    parser.add_argument("--backup-id")
    args=parser.parse_args()
    print(json.dumps(audit(args.source_dir,args.backup_id),ensure_ascii=False,indent=2))
