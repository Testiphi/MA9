"""Check pinned safety and navigation cues, with no capture, input or OCR dump.

A missing cue is a regression. Extra risk words are reported separately for
review. An empty expected list is a control, not proof that a click is safe.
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
from ma9_agent.screen_evidence import compact
from ma9_agent.screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND, spend_text
from ma9_agent.viewport import full_frame_roi
from replay_vision_ocr import engines, load_pinned_frame


def observation(frame, rows, expected):
    text = spend_text(rows, frame=frame)
    risks = {match.group() for rule in (SPEND, PRICE_OR_CONFIRMATION, CRITICAL)
             for match in rule.finditer(text)}
    missing = [i for i, token in enumerate(expected) if compact(token).upper() not in text]
    conflict = bool(account_conflict_from_ocr(rows)["detected"])
    return missing, risks, conflict


def replay(cases, readers):
    if not cases or len({c["sha256"] for c in cases}) != len(cases):
        raise ValueError("样本集为空或有重复原图")
    if len(readers) != 2:
        raise ValueError("需要桌面和安卓两个识别器")
    checks = Counter()
    differences, misses, conflicts = [], [], []
    for index, case in enumerate(cases):
        expected = case["expected"]
        if not isinstance(expected, list) or any(not isinstance(t,str) or not compact(t) for t in expected):
            raise ValueError("样本标签无效")
        if len(set(expected)) != len(expected):
            raise ValueError("同一画面不能重复计数")
        frame, _ = load_pinned_frame(case)
        seen = []
        for host, read in zip(("desktop", "android"), readers):
            rows = read(frame, full_frame_roi(frame))
            lost, cues, conflict = observation(frame, rows, expected)
            checks[host] += len(expected) - len(lost)
            if lost:
                misses.append(dict(index=index, host=host, labels=lost))
            if conflict != bool(case.get("conflict", False)):
                conflicts.append(dict(index=index, host=host))
            seen.append(cues)
        if seen[0] != seen[1]:
            differences.append(dict(index=index, desktop_only=len(seen[0]-seen[1]),
                                    android_only=len(seen[1]-seen[0])))
    return dict(frames=len(cases), labelled=sum(bool(c["expected"]) for c in cases),
                expected=sum(len(c["expected"]) for c in cases), checks=dict(checks),
                missing=misses, risk_differences=differences, conflict_errors=conflicts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--portable", type=Path, required=True)
    parser.add_argument("--mobile", type=Path, default=ROOT / "android/app/src/main/assets/ma9_bundle")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("请选择未使用的报告文件名")
    cases = json.loads(args.fixtures.read_bytes())
    readers = engines((args.portable / "resource").resolve(), args.mobile / "ocr")
    result = replay(cases, readers)
    with args.report.open("x", encoding="utf8") as fp:
        json.dump(result, fp, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False))
    return int(bool(result["missing"] or result["conflict_errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
