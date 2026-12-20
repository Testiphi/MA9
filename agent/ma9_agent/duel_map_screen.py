"""Read the ordered five Duel tracks from a defense or attack lineup."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from .viewport import layout_of_frame


def _score(observed: str, expected: str) -> float:
    return SequenceMatcher(None, observed.replace(" ", "").replace("櫻", "樱"), expected).ratio()


def read_five_tracks(ocr: list[dict[str, Any]], reference: dict[str, Any]) -> dict[str, Any]:
    """Match both map lines to the reference; never infer a missing line."""
    words = [row for row in ocr if row["confidence"] >= .70
             and 200 <= row["box"][1] <= 275
             and any("\u4e00" <= char <= "\u9fff" for char in row["text"])
             and row["text"] not in {"为该赛道", "选择车辆"}]
    groups: list[list[dict[str, Any]]] = []
    for row in sorted(words, key=lambda item: item["box"][0] + item["box"][2] / 2):
        center = row["box"][0] + row["box"][2] / 2
        group = next((group for group in groups
                      if abs(center - (group[0]["box"][0] + group[0]["box"][2] / 2)) < 55), None)
        if group is None:
            groups.append([row])
        else:
            group.append(row)
    tracks = []
    known = reference["tracks"]
    for group in groups:
        lines = sorted(group, key=lambda row: row["box"][1])
        if len(lines) < 2:
            continue
        big, small = lines[:2]
        ranked = sorted(((_score(big["text"], track["big"]),
                          _score(small["text"], track["small"]), track)
                         for track in known), key=lambda match: min(match[:2]) * 2 + sum(match[:2]),
                        reverse=True)
        big_score, small_score, track = ranked[0]
        if min(big_score, small_score) < .72 or big_score + small_score < 1.65:
            continue
        tracks.append({"big": track["big"], "small": track["small"],
                       "observed": [big["text"], small["text"]],
                       "confidence": round(min(big_score, small_score), 3),
                       "x": round(big["box"][0] + big["box"][2] / 2)})
    tracks.sort(key=lambda row: row["x"])
    valid = len(tracks) == 5 and len({(row["big"], row["small"]) for row in tracks}) == 5
    for index, track in enumerate(tracks, 1):
        track["slot"] = index
    return {"complete": valid, "tracks": tracks, "observed_groups": len(groups)}


def read_five_tracks_for_frame(
    ocr: list[dict[str, Any]],
    reference: dict[str, Any],
    *,
    frame: Any = None,
) -> dict[str, Any]:
    """Cross-aspect wrapper for ``read_five_tracks`` honoring Expand vertical centering."""
    dy = layout_of_frame(frame).y_to_canvas(0, "center")
    if abs(dy) < 0.5:
        return read_five_tracks(ocr, reference)
    shifted = [
        {**row, "box": [row["box"][0], row["box"][1] - dy, row["box"][2], row["box"][3]]}
        if isinstance(row.get("box"), (list, tuple)) and len(row["box"]) == 4
        else row
        for row in ocr
    ]
    return read_five_tracks(shifted, reference)


def read_defense_overview(page, region, reference, *, frame=None):
    """Read-only compact results page. Never feed this layout into lineup setup."""
    layout = layout_of_frame(frame)
    dy = layout.y_to_canvas(0, "center")

    def label(text, left, top, right, bottom, *, anchor="left", v_anchor="top"):
        bx0, by0, bx1, by1 = layout.bounds_ltrb_to_canvas((left, top, right, bottom), anchor, v_anchor=v_anchor)
        return any(r["text"].replace(" ", "") == text and r["confidence"] >= .85
                   and bx0 <= r["box"][0] <= bx1 and by0 <= r["box"][1] <= by1 for r in page)

    if not (label("防御", 60, 80, 95, 110, anchor="left", v_anchor="top")
            and label("提升你的主场时间", 770, 640, 815, 670, anchor="right", v_anchor="bottom")):
        return None

    def cell(rows, x):
        near = [r for r in rows if abs(r["box"][0] - x) <= 14]
        times = [r["text"].replace(",", ".") for r in near
                 if 227 + dy <= r["box"][1] <= 237 + dy and r["confidence"] >= .90
                 and re.fullmatch(r"\d\d:[0-5]\d[.,]\d{3}", r["text"])]
        lines = sorted((r for r in near if 191 + dy <= r["box"][1] <= 225 + dy
                        and re.search(r"[\u4e00-\u9fff]", r["text"])), key=lambda r: r["box"][1])
        if (len(times) != 1 or len(lines) != 2 or not 193 + dy <= lines[0]["box"][1] <= 204 + dy
                or not 213 + dy <= lines[1]["box"][1] <= 224 + dy
                or lines[0]["confidence"] < .90 or lines[1]["confidence"] < .70):
            return None
        return times[0], lines[0], lines[1]

    tracks = []
    for slot, base_x in enumerate((151, 385, 618, 852, 1086), 1):
        x = layout.x_to_canvas(base_x, "center")
        full, crop = cell(page, x), cell(region, x)
        if not full or not crop or full[0] != crop[0]:
            return None
        choices = [t for t in reference["tracks"]
                   if all(_score(r[1]["text"], t["big"]) == 1 and _score(r[2]["text"], t["small"]) >= .72
                          for r in (full, crop))]
        if len(choices) != 1:
            return None
        match = choices[0]
        tracks.append(dict(big=match["big"], small=match["small"], slot=slot,
                           observed=[full[1]["text"], full[2]["text"]],
                           confidence=round(min(_score(r[2]["text"], match["small"]) for r in (full, crop)), 3),
                           x=round(full[1]["box"][0] + full[1]["box"][2] / 2)))
    if len({(r["big"], r["small"]) for r in tracks}) != 5:
        return None
    return {"complete": True, "tracks": tracks, "observed_groups": 5}
