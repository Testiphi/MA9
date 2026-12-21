"""Replay labelled, hash-pinned ticket observations with both OCR engines.

Each fixture contains a project-relative path, sha256, detail (bool) and
expected (0..10 or null for no ticket field). No runtime actions are loaded.
Reports contain no OCR text, account identifiers or screenshots.
"""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "tools")]

from ma9_agent import daily_event_screen as screen
from ma9_agent.viewport import full_frame_roi
from replay_vision_ocr import engines, load_pinned_frame


def load_case(case):
    expected = case["expected"]
    if (type(case["detail"]) is not bool or
            (expected is not None and (type(expected) is not int or not 0 <= expected <= 10))):
        raise ValueError("缺少明确的人工标签")
    return load_pinned_frame(case)


def read_fields(frame, layout, directory, detail):
    name, box = (("detail_tickets", (988,146,1110,214)) if detail else
                 ("tickets", (1030,68,1153,152)))
    rect = layout.bounds_ltrb_to_canvas(box, "right", v_anchor="top")
    icon = screen.match(frame, directory, name, rect, .85)
    return screen.meter_fields(frame, icon) if icon else None


def replay(cases, readers, *, full=False):
    directory = ROOT / "assets/resource/image/daily_events"
    metrics, exceptions, crops = {}, [], set()
    calls = Counter()
    durations = {}
    for i, case in enumerate(cases):
        frame, layout = load_case(case)
        expected = case["expected"]
        fields = read_fields(frame, layout, directory, case["detail"])
        if fields:
            x, y, w, h = fields[0]
            crops.add(sha256(frame[y:y+h, x:x+w].tobytes()).hexdigest())
        if bool(fields) != (expected is not None):
            exceptions.append(dict(index=i, reason="field_location"))
        for name, reader in zip(("desktop", "android"), readers):
            for j, roi in enumerate(fields or ()):
                start = perf_counter()
                rows = reader(frame, roi, only_rec=True)
                key = f"{name}_line_{j}"
                durations.setdefault(key, []).append((perf_counter()-start)*1000)
                text = str(expected) + ("/10" if j else "/10+")
                if (len(rows) == 1 and screen.compact(rows[0]["text"]) == text
                        and tuple(rows[0]["box"]) == roi and rows[0]["confidence"] >= .97):
                    calls[key] += 1
                else:
                    exceptions.append(dict(index=i, reason=key))

            if not full:
                continue
            start = perf_counter()
            observed = reader(frame, full_frame_roi(frame))
            durations.setdefault(name + "_full", []).append((perf_counter()-start)*1000)

            def local(roi, *, line=False):
                calls[name + "_extra"] += 1
                return reader(frame, roi, only_rec=line)

            value = screen.tickets(frame, observed, directory, case["detail"],
                                   reread=local, read_line=lambda roi: local(roi, line=True))
            if value == expected:
                calls[name + "_verdict"] += 1
            else:
                exceptions.append(dict(index=i, reason=name + "_verdict", expected=expected, value=value))
    metrics["frames"] = len(cases)
    metrics["positive"] = sum(c["expected"] is not None for c in cases)
    metrics["different_field_images"] = len(crops)
    metrics["labels"] = dict(Counter(str(c["expected"]) for c in cases))
    metrics["checks"] = dict(calls)
    metrics["median_ms"] = {k: round(median(v), 3) for k, v in durations.items()}
    metrics["exceptions"] = exceptions
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--portable", type=Path, required=True)
    parser.add_argument("--mobile", type=Path, default=ROOT / "android/app/src/main/assets/ma9_bundle")
    parser.add_argument("--full", action="store_true", help="另跑原图整屏识别与实际业务判定")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    cases = json.loads(args.fixtures.read_bytes())
    if not cases or len({c["sha256"] for c in cases}) != len(cases):
        raise ValueError("样本集为空或有重复原图")
    readers = engines((args.portable / "resource").resolve(), args.mobile / "ocr")
    report = replay(cases, readers, full=args.full)
    if args.report:
        with args.report.open("x", encoding="utf8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False))
    return int(bool(report["exceptions"]))


if __name__ == "__main__":
    raise SystemExit(main())
