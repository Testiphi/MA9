"""Compare two packaged OCR engines on the SAME pinned Gauntlet captures.

Single observations only. A guard asking for another frame cannot act. Emit
case numbers and aggregate matches only, never usernames, IDs, balances or OCR.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "tools")]

from ma9_agent.account_conflict import account_conflict_from_ocr
from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort, StoragePaths
from ma9_agent.gauntlet_daily_fsm import observe_daily_sample
from ma9_agent.gauntlet_guard import DailyGuard, Halt, reject_risk
from ma9_agent.screen_risk import PRICE_OR_CONFIRMATION, risk_words, spend_text
from ma9_agent.selection_runtime import ocr_roi
from ma9_agent.viewport import capture_canvas
from replay_vision_ocr import engines, load_pinned_frame


def _deny(*args, **kwargs):
    raise AssertionError("离线回放禁止设备操作")


def _next_frame(*args, **kwargs):
    raise Halt("new_capture_required")


def observe(reader, frame, strategy, storage=None):
    port = CallableDevicePort(capture_fn=_deny, ocr_fn=reader, tap_fn=_deny, swipe_fn=_deny, sleep_fn=_deny)
    io = DailyGuard(AndroidContextBridge(port, storage=storage), _next_frame, ocr_roi, _deny, None)
    io.tap = _deny
    try:
        sample = io.read("offline", frame=frame)
        obs = observe_daily_sample(io, sample, strategy)
    except Halt:
        return dict(wait=True)
    try:
        reject_risk(sample, popup=obs.popup)
    except Halt:
        blocked = True
    else:
        blocked = False
    rows = sample.words
    alerts = bool(risk_words(rows) or PRICE_OR_CONFIRMATION.search(spend_text(rows, frame=sample.frame)))
    profile = obs.opponent_profile
    return dict(wait=False, page=obs.screen.value, risk=alerts, blocked=blocked,
                popup=obs.popup.kind.value if obs.popup else None,
                conflict=account_conflict_from_ocr(rows)["detected"], ready=obs.ready_to_start,
                tickets=(obs.tickets_cur, obs.tickets_max), gloves=(obs.gloves_cur, obs.gloves_max),
                rank=tuple(profile.ranks) if profile else None, grade=tuple(profile.grades) if profile else None,
                win=obs.bo5_race_won, blue=sample.blue, coins=sample.coins)


def difference(a, b):
    for k in sorted(a.keys() | b.keys()):
        x, y = a.get(k), b.get(k)
        if x == y:
            continue
        if k in ("blue", "coins", "grade", "rank", "tickets", "gloves"):
            empty = x is None or y is None or isinstance(x, tuple) and isinstance(y, tuple) and (
                len(x) != len(y) or not any(p != q and p not in (None, "") and q not in (None, "")
                                           for p, q in zip(x, y)))
            yield k + ("_unread" if empty else "_conflict")
        else:
            yield k


def label_status(actual, expected):
    if actual == expected:
        return "correct"
    if actual is None or any(v in (None, "") for v in actual) and not any(
            v not in (None, "") and v != e for v, e in zip(actual, expected)):
        return "unread"
    return "wrong"


def compare(cases, readers, strategy=None, storages=(None, None)):
    counts, labels = Counter(), {name: {} for name in ("desktop", "android")}
    differences, errors = {}, {}
    if not cases or len({case["sha256"] for case in cases}) != len(cases) or len(readers) != 2 or len(storages) != 2:
        raise ValueError("需要两个识别后端与无重复的原图清单")
    for i, case in enumerate(cases):
        canvas, _ = load_pinned_frame(case)
        frame, _ = capture_canvas(canvas)
        results = [observe(reader, frame, strategy, storage) for reader, storage in zip(readers, storages)]
        for k in difference(*results):
            differences.setdefault(k, []).append(i)
        for name, result in zip(labels, results):
            counts[name + "_wait"] += int(result["wait"])
            for key, expected in case.get("expected", {}).items():
                if key not in ("tickets", "gloves", "rank", "grade") or not isinstance(expected, list):
                    raise ValueError("标注只允许票数、进度和五车评分与等级")
                status = label_status(result.get(key), tuple(expected))
                labels[name].setdefault(key, Counter())[status] += 1
                if status != "correct":
                    errors.setdefault(f"{name}_{key}_{status}", []).append(i)
    counts["frames"] = len(cases)
    counts["different"] = len({n for indices in differences.values() for n in indices})
    return dict(counts=counts, labels=labels, differences=differences, mismatches=errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portable", required=True, type=Path)
    parser.add_argument("--mobile", type=Path, default=ROOT / "android/app/src/main/assets/ma9_bundle")
    parser.add_argument("--captures", required=True, type=Path)
    parser.add_argument("--strategy", type=Path, default=ROOT / "data/generated/duel_mea_strategy.json")
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("请选择未使用的报告文件名")
    readers = engines((args.portable / "resource").resolve(), args.mobile / "ocr")
    storages = (StoragePaths.desktop(args.portable.resolve()),
                StoragePaths.android(args.mobile, args.report.parent))
    result = compare(json.loads(args.captures.read_bytes()), readers, json.loads(args.strategy.read_bytes()), storages)
    with args.report.open("x", encoding="utf8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    print(json.dumps(result["counts"], ensure_ascii=False))
    if (any(k.endswith("_wrong") for k in result["mismatches"])
            or any(k.endswith("_conflict") or k in ("ready", "conflict", "win") for k in result["differences"])):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
