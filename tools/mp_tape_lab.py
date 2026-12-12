"""Offline Race Tape v2 round-trip and conditional action baselines.

Example: python tools/mp_tape_lab.py --train <session_dir> ... --test <session_dir> --out <new_dir>
No network, no simulator calls and no deployed policy writes.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from ma9_agent.mp_stats import build_race_tape_upload_payload

OPS = {"route": {"RL", "RR", "RT"}, "nitro": {"N1", "N2"}, "drift": {"D+", "D-", "TC", "36"}}
KNOWN = set.union(*OPS.values()) | {"TK"}


def require(cond, message):
    if not cond:
        raise ValueError(message)


class SavedTape:
    """Adapter for reviewed, local compact packets. No arbitrary OCR fields on the wire."""

    def __init__(self, packet):
        self.packet = packet

    def to_compact_packet(self):
        row = self.packet
        allowed = {
            "car": ("rank", "stars", "stars_max", "gold", "prio_idx"),
            "track": ("city", "name", "method"),
            "strategy": ("enabled", "matched", "status", "sha12", "planned", "fired", "missed", "takeover"),
            "result": ("status", "cycle", "rank", "time_ms", "progress", "ticks", "hud_hits"),
        }
        packet = {k: row[k] for k in ("id", "schema", "v", "mode", "splits")}
        for section, keys in allowed.items():
            packet[section] = {k: row[section][k] for k in keys if k in row[section]}
        packet["events"] = [event[:5] for event in row["events"]]
        return packet


def validate(t):
    require(t["schema"] == "ma9-race-tape-v2" and t["v"] == 2 and t["mode"] == "classic_mp", "schema")
    require(isinstance(t["id"], str) and 0 < len(t["id"]) <= 96, "id")
    require(all(type(t["strategy"].get(key)) is bool for key in ("matched", "takeover")), "strategy flags")
    require(type(t["result"].get("progress")) is int and 0 <= t["result"]["progress"] <= 100, "result")
    for name, cap, width in (("splits", 60, 4), ("events", 160, 5)):
        require(0 < len(t[name]) <= cap, name)
        prev = -1
        for v in t[name]:
            require(len(v) == width and type(v[0]) is int and 0 <= v[0] <= 600000 and v[0] >= prev, "timeline")
            require(type(v[1]) is int and 0 <= v[1] <= 100, "progress")
            n = v[2 if name == "splits" else 3]
            require(type(n) is int and 0 <= n <= 100, "nitro")
            if name == "events":
                require(v[2] in KNOWN and v[4] in ("S", "F", "G"), "event")
            elif not isinstance(v[3], str) or not 1 <= len(v[3]) <= 4:
                raise ValueError("split")
            prev = v[0]


def receive(db, wire, fold):
    """Local receiver. A repeated ID must have byte-equivalent canonical content."""
    require(len(wire) <= 65536, "wire limit")
    import io
    with gzip.GzipFile(fileobj=io.BytesIO(wire)) as f:
        raw = f.read(256 * 1024 + 1)
    require(len(raw) <= 256 * 1024, "raw limit")
    batch = json.loads(raw)
    require(batch["schema"] == "ma9-race-tape-batch-v2" and batch["v"] == 2, "batch")
    require(1 <= len(batch["tapes"]) <= 16, "batch count")
    added = 0
    with db:
        for tape in batch["tapes"]:
            validate(tape)
            payload = json.dumps(tape, sort_keys=True, ensure_ascii=False, allow_nan=False)
            prior = db.execute("select fold,payload from tapes where id=?", (tape["id"],)).fetchone()
            if prior:
                require(prior == (fold, payload), "ID conflict or split leakage")
                continue
            db.execute("insert into tapes values (?,?,?)", (tape["id"], fold, payload))
            added += 1
    return added


def accepted(t, row):
    return (row["status"] == "completed" and
            all(row.get(k) is True for k in ("entered", "race_finished", "result_confirmed", "settled", "returned")) and
            t["result"].get("cycle") == "completed" and t["result"]["status"] == "finished_race" and
            t["result"]["progress"] >= 95 and (t["result"].get("time_ms") or 0) > 0 and
            len(t["events"]) < 160 and len(t["splits"]) < 60 and not t["strategy"]["takeover"])


def samples(t):
    """Use state before the action. Next-second silence means no logged transition, not a command."""
    route = t["track"].get("name")
    track = (t["track"].get("city", "") + "/" + route) if route else None
    teacher = "strategy" if t["strategy"]["matched"] else "visual"
    group = hashlib.sha256(t["id"].encode()).hexdigest()[:16]
    events = t["events"]
    for time_ms, progress, nitro, stage in t["splits"]:
        if time_ms + 1000 > t["splits"][-1][0]:
            continue
        drift = False
        for stamp, _, op, _, _ in events:
            if stamp >= time_ms:
                break
            if op in ("D+", "D-"):
                drift = op == "D+"
        future = [e for e in events if time_ms <= e[0] < time_ms + 1000]
        for head, ops in OPS.items():
            if head == "route" and not track:
                continue
            choices = [e[2] for e in future if e[2] in ops]
            yield dict(group=group, time_ms=time_ms, track=track, teacher=teacher,
                       progress=progress, nitro=nitro, stage=stage, drift_held=drift,
                       head=head, label=choices[0] if choices else "none")


def context_key(row):
    if row["head"] == "route":
        return row["track"], row["progress"] // 5
    return row["stage"], row["nitro"] // 25, row["drift_held"]


def baseline(train, test):
    """A categorical frequency model, grouped by teacher. Never controls a car."""
    report = {}
    for head in OPS:
        for teacher in ("strategy", "visual"):
            fit, held = [[r for r in rows if r["head"] == head and r["teacher"] == teacher]
                         for rows in (train, test)]
            if not fit and not held:
                continue
            counts = defaultdict(Counter)
            for r in fit:
                counts[context_key(r)][r["label"]] += 1
            if head == "route":
                # Route choices are only comparable within the same named layout.
                trained = {r["track"] for r in fit}
                held = [r for r in held if r["track"] in trained]
            hits = predicted = positives = 0
            for r in held:
                counter = counts.get(context_key(r))
                prediction = counter.most_common(1)[0][0] if counter else "none"
                positives += int(r["label"] != "none")
                predicted += int(prediction != "none")
                hits += int(prediction != "none" and prediction == r["label"])
            report[f"{head}/{teacher}"] = dict(
                train_windows=len(fit), test_windows=len(held),
                train_races=len({r["group"] for r in fit}), test_races=len({r["group"] for r in held}),
                positive_windows=positives, predicted=predicted, exact_positive_hits=hits,
                precision=round(hits / predicted, 4) if predicted else None,
                recall=round(hits / positives, 4) if positives else None,
                table=[dict(state=list(key), counts=dict(counter)) for key, counter in counts.items()])
    return report


def run(train, test, out):
    out.mkdir(parents=True, exist_ok=False)
    require(not ({p.resolve() for p in train} & {p.resolve() for p in test}), "shared sessions")
    totals = Counter()
    rows = {"train": [], "test": []}
    db = sqlite3.connect(out / "review.sqlite3")
    try:
        db.execute("create table tapes(id text primary key,fold text,payload text)")
        for fold, paths in (("train", train), ("test", test)):
            for folder in paths:
                rounds = {r["tape_id"]: r for r in map(json.loads, (folder / "rounds.jsonl").read_bytes().splitlines())
                          if r.get("tape_id")}
                for raw in (folder / "race_tapes.jsonl").read_bytes().splitlines():
                    tape = json.loads(raw)
                    wire, size, _ = build_race_tape_upload_payload([SavedTape(tape)])
                    added = receive(db, wire, fold)
                    require(receive(db, wire, fold) == 0, "duplicate")
                    if not added:
                        continue
                    totals.update(received=1, duplicate_replays=1, raw_bytes=size, gzip_bytes=len(wire))
                    stored = json.loads(db.execute("select payload from tapes where id=?", (tape["id"],)).fetchone()[0])
                    if not accepted(stored, rounds[stored["id"]]):
                        totals["excluded"] += 1
                        continue
                    totals[fold + "_races"] += 1
                    rows[fold].extend(samples(stored))
    finally:
        db.close()
    require(rows["train"] and rows["test"], "empty fold")
    for fold, subset in rows.items():
        (out / (fold + ".jsonl")).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in subset),
                                           encoding="utf8")
    summary = dict(totals=totals, models=baseline(rows["train"], rows["test"]), deployment=False)
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf8")
    return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--train", type=Path, nargs="+", required=True)
    cli.add_argument("--test", type=Path, nargs="+", required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    print(run(args.train, args.test, args.out)["totals"])
