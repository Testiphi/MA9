"""MuMu 16384 garage harvest. Enter the unfiltered garage manually first.

Use the MA9 Python environment with agent and tools on PYTHONPATH.
Capture to a fresh external folder, then replay from that folder offline.
Replay uses MA9_OCR_MODELS and rapidocr_onnxruntime (tested with 1.2.3).

    python tools/harvest_live_car_thumbs.py SCRATCH/run1 --capture
    python tools/harvest_live_car_thumbs.py SCRATCH
    python tools/harvest_live_car_thumbs.py SCRATCH --write

Inspect matches.json against the PNGs before writing. For small multi-line
labels put visually verified entries in SCRATCH/review.json (a list of
file, box, words as two arrays of OCR strings, and exact catalog title).
Optional preview.png and previewB.png are the 34000 info panel at its left
and right limits. Only matching printed names contribute sticker artwork.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import time

import cv2
import numpy as np

from ma9_agent import global_garage_screen as garage
from ma9_agent.vehicle_screen import match_vehicle, normalize_vehicle_key
from replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[1]
REWARDS = ROOT / "assets/resource/image/ui/rewards"
ADB = (r"E:\Software\AndroidBuild\sdk\platform-tools\adb.exe", "-s", "127.0.0.1:16384")


def full_cards(frame):
    if frame is None or frame.shape[:2] != (900, 1600):
        raise ValueError("Expected native 1600x900 capture")
    view = cv2.resize(frame, garage.SUPPORTED_SIZE, interpolation=cv2.INTER_AREA)
    if garage.classify_page(view)["page"] != garage.PAGE_GARAGE_LIST:
        return []
    return [tuple(round(v * 1.25) for v in slot["box"])
            for slot in garage.detect_card_boxes(view)
            if 396 <= slot["box"][2] <= 402
            and not any(slot[key] for key in ("geometry_uncertain", "clipped_left", "clipped_right"))]


def capture(folder, limit):
    folder.mkdir(parents=True, exist_ok=False)
    previous = None
    repeats = 0
    for index in range(limit):
        png = subprocess.check_output([*ADB, "exec-out", "screencap", "-p"], timeout=10)
        frame = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
        boxes = full_cards(frame)
        name = f"page-{index:03}.png"
        (folder / name).write_bytes(png)
        print(name, boxes, flush=True)
        if not boxes:
            raise RuntimeError("Unconfirmed garage layout, stopped before swipe")
        grid = cv2.resize(frame[285:795], (320, 102), interpolation=cv2.INTER_AREA)
        if previous is not None and cv2.absdiff(grid, previous).mean() < 3:
            repeats += 1
            if repeats >= 2:
                break
        else:
            repeats = 0
        previous = grid
        if index + 1 < limit:
            subprocess.run([*ADB, "shell", "input", "swipe", "1340", "420", "635", "420", "470"],
                           check=True, timeout=10)
            time.sleep(.45)


def encode(image):
    ok, buf = cv2.imencode(".webp", image, [cv2.IMWRITE_WEBP_QUALITY, 78])
    if not ok:
        raise ValueError("WebP encoder failed")
    return buf.tobytes()


def stickers(folder, reader, catalog):
    result = {}
    for filename, first in (("preview.png", 213), ("previewB.png", 237)):
        if not (folder / filename).is_file():
            continue
        frame = cv2.imread(str(folder / filename))
        if frame is None or frame.shape[:2] != (900, 1600):
            raise ValueError(filename)
        for x in range(first, first + 5 * 288, 288):
            lines = [reader(frame[a:b, x-87:x+91], only_rec=True)
                     for a, b in ((537, 559), (558, 587))]
            if not all(line and line[0]["confidence"] > .65 for line in lines):
                continue
            label = normalize_vehicle_key(" ".join(line[0]["text"] for line in lines))
            if label == "techrulesat96":
                label = "techrulesat96trackversion"
            matches = [c["id"] for c in catalog if normalize_vehicle_key(c["title"]) == label]
            if len(matches) == 1:
                result[matches[0]] = frame[403:513, x-55:x+55]
    return result


def decal(image, sticker):
    canvas = image.copy()
    aa = cv2.LINE_AA
    badge = np.int32([[117, 4], [155, 4], [155, 22], [110, 22]])
    cv2.fillConvexPoly(canvas, badge, (45, 20, 26), aa)
    cv2.polylines(canvas, [badge], True, (240, 234, 220), 1, aa)
    if sticker is not None:
        tile = cv2.resize(sticker, (26, 26), interpolation=cv2.INTER_AREA)
        mask = np.zeros((26, 26), np.uint8)
        cv2.circle(mask, (13, 13), 12, 255, -1, aa)
        cv2.copyTo(tile, mask, canvas[1:27, 101:127])
        cv2.circle(canvas, (114, 14), 12, (255, 255, 255), 1, aa)
    else:
        for x in (118, 122):
            cv2.line(canvas, (x, 18), (x + 4, 8), (177, 246, 57), 2, aa)
    cv2.putText(canvas, "DC", (129, 18), cv2.FONT_HERSHEY_DUPLEX, .48, (255, 255, 255), 1, aa)
    return canvas


def identify(words, catalog):
    hits = {}
    for reading in words:
        if len(reading) != 2 or not all(normalize_vehicle_key(w["text"]) for w in reading):
            continue
        hit = match_vehicle(reading, catalog)
        if hit and hit["confidence"] >= .91 and min(w["confidence"] for w in reading) >= .7:
            key = hit["id"]
            hits[key] = max(hit["confidence"], hits.get(key, 0))
    # Short manufacturer logos sometimes score poorly in isolation.
    # Require both readers to agree on the entire normalized name.
    keys = [normalize_vehicle_key(" ".join(w["text"] for w in reading)) for reading in words]
    if len(keys) == 2 and keys[0] == keys[1] and len(keys[0]) >= 6:
        exact = [c for c in catalog if normalize_vehicle_key(c["title"]) == keys[0]]
        if len(exact) == 1:
            return exact[0]["id"], 1.
    return next(iter(hits.items())) if len(hits) == 1 else (None, 0)


def observations(lines):
    return [{"text": text, "confidence": float(score), "box": [0, i, 1, 1]}
            for i, (text, score) in enumerate(lines)]


def read_labels(frame, boxes, reader, rapid):
    patches = []
    for x, y, w, h in boxes:
        right = x + w
        patches.extend(frame[y+a:y+b, right-149:right-19] for a, b in ((142, 158), (157, 180)))
    second, _ = rapid.text_recognizer(patches)
    for i in range(0, len(patches), 2):
        first = [reader(patch, only_rec=True) for patch in patches[i:i+2]]
        yield [observations([(r[0]["text"], r[0]["confidence"]) if r else ("", 0) for r in first]),
               observations(second[i:i+2])]


def trim_arrow(body):
    # The animated upgrade marker rises from the lower right on blue cards.
    # Limit the edge blend to its chevron, leaving the wheel outline intact.
    corner = body[70:, 235:]
    blue, green, red = cv2.split(corner)
    lime = (green > 200) & (blue < 100) & (red > 105) & (red < 230)
    if lime.sum() < 55 or np.median(body[:6, -6:, 0]) < 160:
        return
    top = np.where(lime[:, 35:45])[0]
    if not len(top):
        return
    y, x = np.indices(lime.shape)
    mask = (y >= top.min() - 4 + .58 * abs(x - 40)) & (abs(x - 40) <= 36)
    mask |= cv2.dilate(lime.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    alpha = cv2.GaussianBlur(mask.astype(np.float32), (5, 5), 1)[..., None]
    background = np.median(body[65:72, -4:], axis=(0, 1))
    corner[:] = corner * (1-alpha) + background * alpha * (1 - .0045*y[..., None])


def maker_plate(card, dimmed):
    # The white-on-black manufacturer strip helps identify front-only shots.
    strip = cv2.convertScaleAbs(card[142:157, -149:-21], alpha=2 if dimmed else 1)
    dark = np.max(strip, axis=2) < 74
    columns = np.where(dark.sum(axis=0) >= 4)[0]
    if len(columns) < 8:
        return None
    plate = strip[:, columns[0]:columns[-1]+1]
    scale = min(1., 82 / plate.shape[1])
    return cv2.resize(plate, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)


def thumbnail(card):
    w = card.shape[1]
    badge = card[113:137, w-146:w-121]
    dimmed = np.median(badge[:, :, 2]) < 175
    dark_backdrop = not dimmed and np.max(card[80, 6]) < 52
    if dimmed:
        # The game darkens key-locked cards by half and covers the rear with
        # a permanent key and caption. Only the front is unobstructed.
        canvas = cv2.convertScaleAbs(card[77:175, 9:183], alpha=2)
        canvas[3:22, 3:22] = cv2.resize(cv2.convertScaleAbs(badge, alpha=2), (19, 19))
    else:
        body = card[78:204, 4:316].copy()
        trim_arrow(body)
        canvas = cv2.copyMakeBorder(body, 30, 19, 0, 0, cv2.BORDER_REPLICATE)
        canvas[:30] = cv2.GaussianBlur(canvas[:30], (51, 11), 12)
        canvas[-19:] = cv2.GaussianBlur(canvas[-19:], (41, 11), 9)
        canvas[-24:] = canvas[-24:] * np.linspace(1, .55, 24)[:, None, None]
        canvas[7:41, 7:41] = cv2.resize(badge, (34, 34))
    tile = cv2.resize(canvas, (160, 90), interpolation=cv2.INTER_AREA)
    tile = cv2.addWeighted(tile, 1.25, cv2.GaussianBlur(tile, (3, 3), .85), -.25, 0)
    if dark_backdrop:
        tile = cv2.LUT(tile, np.uint8(255 * (np.arange(256) / 255) ** .78))
    if dimmed or dark_backdrop:
        plate = maker_plate(card, dimmed)
        if plate is not None:
            y = 12 - plate.shape[0] // 2
            tile[y:y+plate.shape[0], 23:23+plate.shape[1]] = plate
    return tile


def replay(folder, write):
    from rapidocr_onnxruntime import RapidOCR

    catalog = load_json("data/generated/vehicle_catalog.json")["vehicles"]
    review_path = folder / "review.json"
    reviews = json.loads(review_path.read_text(encoding="utf-8")) if review_path.exists() else []
    pending = {(row["file"], tuple(row["box"])): row for row in reviews}
    if len(pending) != len(reviews):
        raise ValueError("Duplicate label review")
    reader = AndroidReplayOcr(os.environ["MA9_OCR_MODELS"])
    rapid = RapidOCR(use_angle_cls=False, use_text_det=False)
    best, images, rows = {}, {}, []
    for path in sorted(folder.rglob("page-*.png")):
        frame = cv2.imread(str(path))
        boxes = full_cards(frame)
        if not boxes:
            continue
        for box, words in zip(boxes, read_labels(frame, boxes, reader, rapid)):
            x, y, w, h = box
            key, score = identify(words, catalog)
            name = path.relative_to(folder).as_posix()
            review = pending.pop((name, box), None)
            if review:
                matches = [c["id"] for c in catalog if c["title"] == review["title"]]
                if (len(matches) != 1 or key not in (None, matches[0])
                        or review["words"] != [[w["text"] for w in line] for line in words]):
                    raise ValueError(f"Conflicting review for {name} {box}")
                key = matches[0]
            rows.append(dict(file=name, box=box, words=words, id=key, score=score, reviewed=bool(review)))
            rank = (y > 500 or x >= 44, bool(review), score)
            if key and rank > best.get(key, ()):
                best[key] = rank
                images[key] = thumbnail(frame[y:y+h, x:x+w])
        print(path.name, len(images), flush=True)
    if pending or not images:
        raise ValueError(f"No confirmed cards or unused reviews: {list(pending)}")
    (folder / "matches.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    if write:
        publish(images, stickers(folder, reader, catalog))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--capture", action="store_true", help="Swipe only inside the visible garage")
    group.add_argument("--write", action="store_true", help="Publish matched thumbnails from offline frames")
    parser.add_argument("--limit", type=int, default=200)
    args = parser.parse_args()
    if args.folder.resolve().is_relative_to(ROOT):
        parser.error("Use a scratch folder outside the repository")
    if args.capture:
        capture(args.folder, args.limit)
    else:
        replay(args.folder, args.write)


def load_json(relative):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def publish(images, swatches):
    required = {(c["id"], pool["kind"]) for pool in load_json("data/sources/mp_reward_pools.json")["pools"]
                for c in pool["candidates"]}
    payload = {f"{key}_blueprint.webp": encode(image) for key, image in images.items()}
    for key, kind in required:
        if kind == "decal" and key in images:
            payload[f"{key}_decal.webp"] = encode(decal(images[key], swatches.get(key)))
    sizes = {p.name: p.stat().st_size for p in REWARDS.glob("*.webp")}
    before = sum(sizes.values())
    sizes.update({name: len(blob) for name, blob in payload.items()})
    missing = {f"{key}_{kind}.webp" for key, kind in required} - sizes.keys()
    total = sum(sizes.values())
    if missing or total >= 1536 * 1024 or total - before >= 1_200_000:
        raise ValueError(f"Missing {missing}, total {total} bytes, growth {total - before}")
    for name, blob in payload.items():
        (REWARDS / name).write_bytes(blob)
    print(f"{len(images)} cars, {sum(k in images for k, _ in required)}/{len(required)} live rewards,"
          f" {len(swatches)} sticker previews, {len(sizes)} WebP, {total} bytes")


if __name__ == "__main__":
    main()
