"""Replay labelled close buttons, decoys and background controls without OCR or device access."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"agent"), str(ROOT/"tools")]

from ma9_agent.popup_vision import modal_close_evidence
from replay_vision_ocr import load_pinned_frame


def replay(cases):
    if not cases or len({case["sha256"] for case in cases}) != len(cases):
        raise ValueError("样本不能为空或重复")
    counts, errors = Counter(), []
    for idx, case in enumerate(cases):
        expected = case["expected"]
        if expected is not None and (not isinstance(expected, list) or len(expected) != 2
                                     or any(type(i) is not int for i in expected)):
            raise ValueError("关闭按钮标注必须是点或空值")
        candidate = case.get("candidate", True)
        if type(candidate) is not bool or (expected and not candidate):
            raise ValueError("标注与候选状态冲突")
        frame, _ = load_pinned_frame(case)
        observed = modal_close_evidence(frame)
        label = "target" if expected else "decoy" if candidate else "background"
        counts[label] += 1
        fields = []
        # A weak candidate can still veto a transition. Losing it is also a regression.
        if observed.candidate != candidate:
            fields.append("candidate")
        target = tuple(expected) if expected else None
        if observed.point != target:
            fields.append("target")
        if candidate or observed.candidate:
            if observed != modal_close_evidence(frame[:, :, ::-1], bgr=False):
                fields.append("rgb")
        if fields:
            errors.append(dict(index=idx, label=label, fields=fields, actual=observed.point))
    return dict(frames=len(cases), counts=dict(counts), errors=errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    report = replay(json.loads(args.cases.read_bytes()))
    with args.report.open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2, ensure_ascii=False)
    print(json.dumps(dict(report, errors=len(report["errors"])), ensure_ascii=False))
    return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
