#!/usr/bin/env python3
"""Generate Clean-Room procedural WebP mini-cards for ``data/sources/mp_reward_pools.json``.

Zero third-party copyrighted game textures: renders deterministic grade-colored metallic cards
with a sleek procedural automotive silhouette and blueprint/decal motif (< 150 KB total).
"""
from __future__ import annotations

import json
from pathlib import Path
import zlib

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
POOLS_PATH = REPO_ROOT / "data/sources/mp_reward_pools.json"
OUT_DIR = REPO_ROOT / "assets/resource/image/ui/rewards"

# BGR palette per vehicle class
GRADE_COLORS = {
    "D": ((196, 130, 56), (92, 54, 20)),
    "C": ((190, 88, 138), (82, 34, 62)),
    "B": ((228, 162, 42), (96, 62, 16)),
    "A": ((124, 96, 224), (56, 36, 98)),
    "S": ((64, 184, 245), (34, 78, 118)),
    "R": ((86, 212, 152), (30, 88, 64)),
}


def render_card(car_id: str, grade: str, kind: str) -> np.ndarray:
    w, h = 112, 64
    hi, lo = GRADE_COLORS.get(grade.upper(), GRADE_COLORS["B"])
    seed = zlib.crc32(f"{car_id}:{kind}".encode("utf-8")) & 0xFFFFFFFF
    img = np.zeros((h, w, 3), dtype=np.uint8)
    # Smooth diagonal dark-metal gradient
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    t = np.clip((xx / w) * 0.65 + (1.0 - yy / h) * 0.35, 0.0, 1.0)
    for c in range(3):
        base = lo[c] * (1.0 - t) + hi[c] * t * 0.55
        img[:, :, c] = np.clip(base, 10, 245).astype(np.uint8)

    # Subtle blueprint grid or decal racing stripes
    if kind == "blueprint":
        for gx in range(12, w, 14):
            cv2.line(img, (gx, 0), (gx, h), (min(255, hi[0] + 28), min(255, hi[1] + 28), min(255, hi[2] + 28)), 1)
        for gy in range(12, h, 14):
            cv2.line(img, (0, gy), (w, gy), (min(255, hi[0] + 20), min(255, hi[1] + 20), min(255, hi[2] + 20)), 1)
    else:
        shift = int(seed % 14) - 7
        pts = np.array([[w - 38 + shift, 0], [w - 22 + shift, 0], [w - 46 + shift, h], [w - 62 + shift, h]], np.int32)
        cv2.fillConvexPoly(img, pts, (min(255, hi[0] + 45), min(255, hi[1] + 45), min(255, hi[2] + 45)), cv2.LINE_AA)

    # Sleek clean-room hypercar silhouette (slight deterministic camber/nose variation per car_id)
    nose_dy = int((seed % 5) - 2)
    wing_dy = int(((seed >> 4) % 5) - 2)
    body = np.array([
        [14, 46],
        [20, 36 + wing_dy],
        [34, 33],
        [49, 24],
        [72, 24],
        [87, 34],
        [100, 39 + nose_dy],
        [102, 47],
        [14, 47],
    ], np.int32)
    cv2.fillPoly(img, [body], (22, 26, 36), cv2.LINE_AA)
    cv2.polylines(img, [body], True, hi, 1, cv2.LINE_AA)
    cabin = np.array([[47, 32], [54, 26], [70, 26], [78, 32]], np.int32)
    cv2.fillConvexPoly(img, cabin, (min(255, hi[0] + 55), min(255, hi[1] + 55), min(255, hi[2] + 55)), cv2.LINE_AA)
    # Wheels
    for wx in (31, 84):
        cv2.circle(img, (wx, 47), 8, (14, 16, 22), -1, cv2.LINE_AA)
        cv2.circle(img, (wx, 47), 4, hi, 1, cv2.LINE_AA)

    # Top-left grade badge pill
    cv2.rectangle(img, (5, 5), (25, 22), hi, -1)
    cv2.putText(img, grade.upper()[:1], (10, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (14, 18, 28), 2, cv2.LINE_AA)

    # Top-right kind tag (BP / DC)
    tag = "BP" if kind == "blueprint" else "DC"
    cv2.rectangle(img, (w - 29, 5), (w - 5, 21), (18, 24, 38), -1)
    cv2.rectangle(img, (w - 29, 5), (w - 5, 21), hi, 1)
    cv2.putText(img, tag, (w - 26, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (235, 242, 255), 1, cv2.LINE_AA)
    return img


def main() -> int:
    doc = json.loads(POOLS_PATH.read_text(encoding="utf-8"))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    generated = 0
    total_bytes = 0
    seen: set[str] = set()
    for pool in doc.get("pools", []):
        kind = str(pool.get("kind") or "blueprint")
        for cand in pool.get("candidates", []):
            cid = str(cand["id"])
            grade = str(cand.get("grade") or "B")
            fname = f"{cid}_{kind}.webp"
            if fname in seen:
                continue
            seen.add(fname)
            card = render_card(cid, grade, kind)
            ok, buf = cv2.imencode(".webp", card, [int(cv2.IMWRITE_WEBP_QUALITY), 82])
            if not ok:
                raise RuntimeError(f"failed to encode {fname}")
            out_path = OUT_DIR / fname
            out_path.write_bytes(buf.tobytes())
            generated += 1
            total_bytes += out_path.stat().st_size
    print(f"Generated {generated} Clean-Room WebP thumbnails ({total_bytes} bytes = {total_bytes/1024:.1f} KB)")
    assert total_bytes < 150 * 1024, f"total thumbnail bytes exceeded 150 KB: {total_bytes}"
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
