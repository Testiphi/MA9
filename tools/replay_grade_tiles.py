"""Audit grade patterns on pinned local screenshots. No controller, no OCR, no names in reports."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "tools")]
from ma9_agent.gauntlet_plaques import grade_bank, grade_tile, plaques, tile_ink
from replay_vision_ocr import load_pinned_frame


def fixed_occlusions(tile):
    for y, x in ((7, 15), (15, 15), (17, 8), (6, 8), (18, 22), (23, 15)):
        for radius in (3, 5):
            for color in (20, 245):
                yield cv2.circle(tile.copy(), (x, y), radius, (color,)*3, -1)


def random_occlusions(tile, rng):
    for i in range(200):
        x, y = map(int, rng.integers(4, 28, size=2))
        r, ink = int(rng.integers(1, 10)), (int(rng.choice([20, 245, 126])),)*3
        sample = tile.copy()
        if i % 3 == 0:
            cv2.circle(sample, (x, y), r, ink, -1)
        elif i % 3 == 1:
            cv2.rectangle(sample, (x-r, y-r), (x+r, y+r), ink, -1)
        else:
            cv2.line(sample, (x, y), tuple(map(int, rng.integers(2, 30, size=2))), ink, r)
        yield sample


def other_fonts():
    for font in (cv2.FONT_HERSHEY_SIMPLEX, cv2.FONT_HERSHEY_DUPLEX,
                 cv2.FONT_HERSHEY_COMPLEX, cv2.FONT_HERSHEY_TRIPLEX):
        for char in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ+?*-$!#/":
            for thickness in (1, 2, 3):
                (w, h), _ = cv2.getTextSize(char, font, .9, thickness)
                for mode in (cv2.LINE_AA, cv2.LINE_8):
                    tile = np.full((32, 32, 3), 245, np.uint8)
                    cv2.putText(tile, char, ((32-w)//2, (32+h)//2), font, .9, (20,)*3, thickness, mode)
                    yield char, tile


def audit(cases, bank):
    if not cases or not bank or len({c["sha256"] for c in cases}) != len(cases):
        raise ValueError("样本重复或缺少识别资源")
    stats = {}
    seen, source = {}, set()
    rng = np.random.default_rng(59072)

    def record(key, truth, tile):
        found = grade_tile(tile, (0, 0, tile.shape[1], tile.shape[0]), bank)
        name = "correct" if found == truth else "unread" if found is None else "wrong"
        stats.setdefault(key, Counter())[name] += 1

    for i, case in enumerate(cases):
        grades = case.get("expected", {}).get("grade")
        if grades is None:
            continue
        frame = load_pinned_frame(case)[0]
        boxes = plaques(frame)
        if len(grades) != 5 or len(boxes) != 5 or any(g not in bank for g in grades):
            raise ValueError(f"第 {i} 张未核实全部五个位置")
        for grade, (_, (x, y, w, h)) in zip(grades, boxes):
            tile = frame[y:y+h, x:x+w]
            record("original", grade, tile)
            key = (tile.shape, tile.tobytes())
            if key in seen:
                if seen[key] != grade:
                    raise ValueError("同一图像含有相反等级标注")
                continue
            seen[key] = grade
            if np.array_equal(tile_ink(tile)[3:29, 4:28], bank[grade]):
                source.add(grade)
                record("reference_pixels", grade, tile)
            else:
                record("different_pixels", grade, tile)
            for scale in ((802/720)**.5, 802/720, 960/720):
                for mode in (cv2.INTER_LINEAR, cv2.INTER_CUBIC):
                    record("scaled_tiles", grade, cv2.resize(tile, None, fx=scale, fy=scale, interpolation=mode))
            for sample in fixed_occlusions(tile):
                record("fixed_occlusion", grade, sample)
            for sample in random_occlusions(tile, rng):
                record("random_occlusion", grade, sample)
    if not seen:
        raise ValueError("清单缺少等级标注")
    for char, sample in other_fonts():
        record("other_fonts", char, sample)
    return dict(distinct_tiles=len(seen), matched_reference_letters=sorted(source), checks=stats)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--captures", required=True, type=Path)
    cli.add_argument("--images", type=Path, default=ROOT / "assets/resource/image")
    cli.add_argument("--report", required=True, type=Path)
    args = cli.parse_args()
    result = audit(json.loads(args.captures.read_bytes()), grade_bank(args.images.resolve()))
    with args.report.open("x", encoding="utf8") as f:
        json.dump(result, f, indent=2)
    print(result)
    if any(c["wrong"] for c in result["checks"].values()) or result["checks"]["original"]["unread"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
