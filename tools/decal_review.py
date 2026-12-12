"""Build an offline preference preview from manually labelled reward screenshots.

The labels describe one observed series. No device control or claim actions.
"""
import argparse
import base64
import json
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def extract(frame):
    if frame.shape != (900, 1600, 3):
        raise ValueError("expected 1600x900")
    stripe = (frame[356].min(1) > 165).astype("uint8")
    contours = cv2.findContours(stripe[None, :], cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    cards = []
    for x, _, width, _ in sorted(cv2.boundingRect(c) for c in contours):
        if not 182 <= width <= 188 or x < 2 or x + 186 >= 1600:
            continue
        if np.mean(frame[586, x+3:x+181].min(1) > 165) < .98:
            continue
        b, g, r = cv2.split(frame[587:625, x:x+185])
        red = np.count_nonzero((r > 175) & (g < 65) & (b > 30) & (b < 125))
        if 0 < red < 400:
            raise ValueError("uncertain trade badge")
        cards.append((frame[355:624, x:x+185], bool(red >= 400)))
    if not cards:
        raise ValueError("missing complete cards")
    return cards


def same(a, b):
    # Check artwork and nameplate separately, tolerating a small horizontal shift.
    if a[1] != b[1]:
        return False
    for y, h, threshold in [(46, 103, .70), (180, 50, .94)]:
        template = a[0][y:y+h, 5:180]
        target = b[0][y:y+h]
        if cv2.matchTemplate(target, template, cv2.TM_CCOEFF_NORMED).max() < threshold:
            return False
    return True


def stitch(pages):
    result = []
    for page in pages:
        if not result:
            result.extend(page)
            continue
        overlaps = [n for n in range(1, min(len(page), len(result)) + 1)
                    if all(same(a, b) for a, b in zip(result[-n:], page[:n]))]
        if len(overlaps) != 1:
            raise ValueError("ambiguous or missing overlap")
        result.extend(page[overlaps[0]:])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels", type=Path, help="JSON list of [exact catalog title, decal type]")
    parser.add_argument("output", type=Path)
    parser.add_argument("frames", nargs="+", type=Path)
    args = parser.parse_args()
    labels = json.loads(args.labels.read_bytes())
    pages = [extract(cv2.imdecode(np.frombuffer(p.read_bytes(), np.uint8), cv2.IMREAD_COLOR))
             for p in args.frames]
    cards = stitch(pages)
    catalog = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
    names = json.loads((ROOT / "data/sources/planner_names.json").read_bytes())
    rows = []
    for (title, kind), (crop, badge) in zip(labels, cards, strict=True):
        car, = [c for c in catalog if c["title"] == title]
        image = base64.b64encode(cv2.imencode(".png", crop)[1]).decode()
        rows.append(dict(id=car["id"], title=title, kind=kind, badge=badge,
                         terms=names.get(title, []), image="data:image/png;base64," + image))
    template = Path(__file__).with_suffix(".html").read_text("utf8")
    data = json.dumps(rows, ensure_ascii=False).replace("<", r"\u003c")
    with args.output.open("x", encoding="utf8") as out:
        out.write(template.replace("/*CARDS*/null", data))
    print(len(cards), "cards,", sum(r["badge"] for r in rows), "trade markers")


if __name__ == "__main__":
    main()
