"""Pure comparisons for the CN strategy importer, plus optional read-only Git provenance."""
from collections import Counter
import hashlib
import json
import subprocess

ZONES = ("五区", "四区")
TIERS = ("理论", "高手", "普通", "自动")
FIELDS = ("time", "stars", "oc", "sc", "sc_type")


def provenance(repo, name, blob, previous):
    def git(*args):
        try:
            return subprocess.check_output(["git", "--no-optional-locks", "-C", str(repo), *args],
                                           stderr=subprocess.DEVNULL, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return b""

    def variants(raw):
        lf = raw.replace(b"\r\n", b"\n")
        return [lf, lf.replace(b"\n", b"\r\n")]

    info = {"file": name, "working_sha256": hashlib.sha256(blob).hexdigest(),
            "embedded_sha256": previous, "working_commit": None, "embedded_commit": None}
    # Only attribute a revision when its bytes (possibly checked out as CRLF) actually match.
    if not (repo/".git").exists():
        return info, None
    history = git("log", "-80", "--format=%H", "--", name).decode("ascii").splitlines()
    historical = None
    for rev in history:
        raw = git("show", rev + ":" + name)
        if not raw:
            continue
        if rev == history[0] and blob in variants(raw):
            info["working_commit"] = rev
        for data in variants(raw):
            if hashlib.sha256(data).hexdigest() == previous:
                info["embedded_commit"] = rev
                historical = json.loads(data)
                break
        if historical is not None:
            break
    info["format_only"] = (historical == json.loads(blob) and previous != info["working_sha256"]
                           if historical is not None else None)
    return info, historical


def changes(before, after):
    return {k: [before.get(k), after.get(k)] for k in sorted(before.keys() | after.keys())
            if before.get(k) != after.get(k)}


def compare_entries(old, new):
    """Match exact occurrences first, then closest same-ID variants, preserving multiplicity."""
    def signature(row):
        return (row["vehicle_id"], row.get("time"), row.get("stars"), bool(row.get("oc")),
                bool(row.get("sc")), row.get("sc_type"))
    left, right = list(map(signature, old)), list(map(signature, new))
    pending = set(range(len(new)))
    pairs = {}
    for i, item in enumerate(left):
        j = next((j for j in sorted(pending) if item == right[j]), None)
        if j is not None:
            pending.remove(j)
            pairs[i] = j
    for i,item in enumerate(left):
        if i in pairs:
            continue
        options = [j for j in pending if right[j][0] == item[0]]
        if options:
            j = min(options, key=lambda j: (sum(a != b for a,b in zip(item[2:],right[j][2:])),
                                            item[1] != right[j][1], abs(i-j), j))
            pairs[i] = j
            pending.remove(j)
    result = []
    for i, row in enumerate(old):
        if i not in pairs:
            result.append(dict(kind="removed", position=i+1, before=row))
            continue
        j = pairs[i]
        fields = [k for k,a,b in zip(FIELDS,left[i][1:],right[j][1:]) if a != b]
        if fields or row["name"] != new[j]["name"]:
            result.append(dict(kind="changed" if fields else "alias", fields=fields,
                               positions=[i+1,j+1], before=row, after=new[j]))
    result.extend(dict(kind="added",position=j+1,after=new[j]) for j in sorted(pending))
    order = [pairs[i] for i in sorted(pairs)]
    if order != sorted(order):
        result.append(dict(kind="reordered",before=old,after=new))
    return result


def indexed(doc):
    tracks = {(r["big"],r["small"]): r for r in doc["tracks"]}
    if len(tracks) != len(doc["tracks"]) or not tracks:
        raise ValueError("duplicate or empty track set")
    return tracks


def compare(old, new, old_auto, new_auto, historical, source):
    new_raw = {(r['大地图'],r['小地图']):r for r in source['tracks']}
    a,b,c,d = map(indexed, (old,new,old_auto,new_auto))
    if not a.keys() <= b.keys() or a.keys() != c.keys() or b.keys() != d.keys():
        raise ValueError(f"missing track or incompatible auto index: {sorted(a.keys()-b.keys())}")
    baseline = {(r["大地图"],r["小地图"]):r for r in historical["tracks"]} if historical else {}
    diff, auto, routes, formatting = [], [], [], []
    counts = dict.fromkeys(TIERS,0)
    notes = []
    stats = Counter()
    for pair,row in b.items():
        previous = a.get(pair, {})
        key = dict(big=pair[0], small=pair[1])
        before_note = baseline.get(pair,previous).get("special_route_note")
        if before_note != new_raw[pair].get("special_route_note"):
            notes.append(dict(key,before=before_note,after=new_raw[pair].get("special_route_note")))
        if bool(previous.get("has_special_route")) != bool(row.get("has_special_route")):
            routes.append(dict(key,before=bool(previous.get("has_special_route")),
                               after=bool(row.get("has_special_route"))))
        for z in ZONES:
            left = previous.get("zones",{}).get(z, {})
            right = row["zones"][z]
            for tier in TIERS:
                ops = compare_entries(left.get(tier,[]), right[tier])
                if ops:
                    diff.append(dict(key,zone=z,tier=tier,operations=ops))
                    if any(op["kind"] != "alias" for op in ops):
                        counts[tier] += 1
                    for op in ops:
                        stats[op["kind"]] += 1
                        stats.update(op.get("fields",[]))
                elif pair in baseline and baseline[pair][z][tier] != new_raw[pair][z][tier]:
                    formatting.append(dict(key,zone=z,tier=tier))
            before = c[pair]["zones"][z] if pair in c else []
            after = d[pair]["zones"][z]
            for tiers, ids in ((left,before),(right,after)):
                ordered = list(dict.fromkeys(e["vehicle_id"] for e in tiers.get("自动",[])))
                if ordered != ids:
                    raise ValueError(f"auto first-occurrence order mismatch: {pair}/{z}")
            if before != after:
                auto.append(dict(key, zone=z, before=before, after=after))
    return dict(changed_groups=counts, operations=dict(stats), details=diff, route_flags=routes, route_notes=notes,
                raw_only_groups=formatting if historical else None,
                new_tracks=sorted(b.keys()-a.keys()), track_order_changed=list(a)!=list(b),
                auto=dict(checked=len(b)*2, changes=auto,
                          entries=sum(len(r["zones"][z]["自动"]) for r in b.values() for z in ZONES),
                          unique_per_group_total=sum(len(r["zones"][z]) for r in d.values() for z in ZONES)))
