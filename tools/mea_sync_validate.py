"""Validation for the CN export. No filesystem access."""
import csv
import io
import json
import math
from collections import defaultdict
from .mea_sync_audit import ZONES, TIERS


def check(condition, message):
    if not condition:
        raise ValueError(message)


def decode(blob):
    def unique(items):
        result = {}
        for key,value in items:
            check(key not in result, f"duplicate JSON key: {key}")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError(f"invalid number: {value}")
    return json.loads(blob.decode("utf-8-sig"), object_pairs_hook=unique, parse_constant=invalid)


def label(value, context):
    check(isinstance(value, str) and value and value.strip() == value, f"invalid label {context}: {value!r}")
    return value


def csv_rows(raw):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    names = reader.fieldnames or []
    check(len(names)==len(set(names)) and
          {"title","class","score","league","stars_symbol","max_speed","acceleration","handling","nitro"} <= set(names),
          "missing or duplicate CSV fields")
    rows = {}
    for row in reader:
        check(None not in row and None not in row.values(), f"CSV width: line {reader.line_num}")
        title = label(row["title"], "CSV title")
        check(title not in rows, f"duplicate CSV title: {title}")
        check(row["score"].isascii() and row["score"].isdigit() and
              1 <= row["stars_symbol"].count("★") <= 6, f"invalid CSV rank/stars: {title}")
        for field in ("score","max_speed","acceleration","handling","nitro"):
            value = float(row[field])
            check(math.isfinite(value) and value > 0 and (field != "score" or value.is_integer()),
                  f"invalid {title} {field}")
        rows[title] = row
    check(rows, "empty CSV")
    return rows


def validate(cars, data, catalog, norm):
    check(data["_version"] == 2 and data.get("server","cn") == "cn" and
          cars.get("server","cn") == "cn", "unsupported source version/server")
    by_title = {norm(r["title"]):r for r in catalog["vehicles"]}
    titles, aliases, alias_keys, declared = {}, {}, {}, {}
    for r in cars["cars"]:
        title = label(r["title"], "cars.title")
        k = norm(title)
        check(k and k not in titles, f"duplicate car: {title}")
        titles[k] = r
        check(r["class"] in set("DCBASR"), f"invalid class: {title}")
        if k in by_title:
            check(r.get("vehicle_id", by_title[k]["id"]) == by_title[k]["id"],
                  f"upstream stable ID conflict: {title}")
            check(r["class"] == by_title[k]["class"], f"class conflict: {title}")
        for field in ("score","max_speed","acceleration","handling","nitro"):
            v = r[field]
            check(type(v) in (int,float) and 0 < v < 100000 and (field!="score" or type(v) is int),
                  f"invalid {title} {field}")
        zones = r.get("zones",[])
        check(isinstance(zones,list) and len(set(zones))==len(zones) and set(zones)<=set(ZONES),
              f"invalid zones: {title}")
        rule = r.get("star_rule")
        if zones or rule is not None:
            check(isinstance(rule,dict) and "min" in rule and set(rule)<={"min","max","zone4Max","default"}
                  and all(type(x) is int and 1<=x<=6 for x in rule.values())
                  and rule["min"] <= rule.get("default",rule["min"]) <= rule.get("max",6)
                  and rule["min"] <= rule.get("zone4Max",rule.get("max",6)) <= rule.get("max",6),
                  f"invalid star_rule: {title}")
        if zones:
            label(r.get("nickname"), f"zoned nickname: {title}")
        if r.get("nickname") is not None:
            nick = label(r["nickname"], title)
            check(nick not in declared, f"duplicate nickname: {nick}")
            declared[nick] = title

    for nick, title in [*declared.items(),*cars["_nickname_map"].items()]:
        key = norm(label(nick, "alias"))
        k = norm(label(title, nick))
        check(k in titles, f"unknown alias target: {nick} -> {title}")
        check(key and alias_keys.get(key,k)==k and (key not in titles or key==k),
              f"ambiguous nickname: {nick} -> {title}")
        aliases[nick] = k
        alias_keys[key] = k
    check(not (by_title.keys()-titles.keys()), f"cars missing from export: {sorted(by_title.keys()-titles.keys())}")
    refs = defaultdict(list)
    seen = set()
    check(isinstance(data["tracks"],list) and data["tracks"],"empty track list")
    for t in data["tracks"]:
        pair = (label(t["大地图"],"city"),label(t["小地图"],"track"))
        track = "/".join(pair)
        check(track not in seen, f"duplicate track: {track}")
        seen.add(track)
        check(type(t["has_special_route"]) is bool, f"missing special route flag: {track}")
        check(set(t) <= {"大地图","小地图","has_special_route","special_route_note",*ZONES},
              f"unexpected map fields: {track}")
        if "special_route_note" in t:
            label(t["special_route_note"],track)
        for z in ZONES:
            check(set(t[z]) == set(TIERS), f"missing or extra tier: {track}/{z}")
            for tier in TIERS:
                entries = t[z][tier]
                check(isinstance(entries,list), f"invalid tier: {track}/{z}/{tier}")
                for i,e in enumerate(entries,1):
                    at = f"{track}/{z}/{tier}/{i}"
                    check(isinstance(e["cars"],list) and len(e["cars"])==1, f"expected single car: {at}")
                    car, = e["cars"]
                    check(set(e) <= {"cars","stars","oc","sc","sc_type","time"} and
                          set(car) <= {"name","stars","oc"}, f"unsupported entry fields: {at}")
                    name = label(car["name"],at)
                    k = aliases.get(name,norm(name))
                    check(k in titles, f"unknown reference: {at} {name}")
                    refs[k].append(at)
                    r = titles[k]
                    check(k in by_title and z in r.get("zones",[]),
                          f"referenced car missing catalog or zone: {at} {name} -> {r['title']}")
                    check(r.get("nickname")==name,
                          f"noncanonical alias would change planner identity: {at} {name} -> {r.get('nickname')}")
                    for field in ("stars","oc"):
                        values = [obj[field] for obj in (e,car) if obj.get(field) is not None]
                        for v in values:
                            check((type(v) is int and 1<=v<=6 if field=="stars" else type(v) is bool)
                                  and v == values[0], f"invalid or conflicting {field}: {at}")
                    if tier in TIERS[:2] or e.get("time") is not None:
                        check(type(e.get("time")) in (int,float) and 0 < e["time"] < 100000,
                              f"missing or invalid time: {at}")
                    check(e.get("sc") is None or type(e["sc"]) is bool, f"invalid sc: {at}")
                    if e.get("sc"):
                        check(t["has_special_route"], f"special route disabled: {at}")
                        label(e["sc_type"],at)
                    else:
                        check(e.get("sc_type") is None, f"orphan sc_type: {at}")
    excluded = []
    for k,r in titles.items():
        if k not in by_title:
            check(not r.get("zones") and not refs[k], f"zoned car missing catalog: {r['title']}")
            excluded.append(dict(title=r["title"],zones=[],references=0,
                                 aliases=[a for a,b in aliases.items() if b==k],
                                 reason="not_in_cn_csv_unzoned_unreferenced"))
    return aliases, excluded, {r["title"]:len(refs[k]) for k,r in titles.items()}
