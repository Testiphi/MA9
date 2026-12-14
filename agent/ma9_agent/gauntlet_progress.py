"""Read only the live daily counter. A saved completion can only stop work."""
import re
from pathlib import Path

import cv2

from .screen_evidence import center, compact, confidence
from .gauntlet_guard import Halt

BOARD = (85, 625, 260, 695)
REWARD = (195, 345, 330, 420)
COUNTER = re.compile(r"(0|[1-9]|1[0-9]|2[0-6])/22")


def located(row, bounds):
    p = center(row.get("box"))
    return p and bounds[0] <= p[0] < bounds[2] and bounds[1] <= p[1] < bounds[3]


def live_progress(rows, *, reward=False):
    # Even a faint competing read is a veto. Never correct letters into spend evidence.
    candidates = [r for r in rows if "/22" in compact(r.get("text"))]
    if len(candidates) != 1:
        return None
    row = candidates[0]
    if confidence(row) < .90 or not located(row, REWARD if reward else BOARD):
        return None
    match = COUNTER.fullmatch(compact(row.get("text")))
    return (int(match[1]), 22) if match else None


def recover_counter(io, frame, rows, *, reward):
    """Recover missing/split glyphs, never overwrite a whole or conflicting fraction."""
    bounds = REWARD if reward else BOARD
    for row in rows:
        label = compact(row.get("text"))
        if "/22" in label and (label != "/22" or not located(row, bounds)):
            return rows
    x,y,right,bottom = (203,361,310,410) if reward else (151,639,241,681)
    if not frame[y:bottom,x:right].any():
        return rows
    readings = []
    for factor in (3, 4):
        io.check()
        crop = cv2.resize(frame[y:bottom,x:right], None, fx=factor, fy=factor,
                          interpolation=cv2.INTER_CUBIC)
        words = io.ocr_fn(io.context, crop, (0,0,crop.shape[1],crop.shape[0]))
        io.check()
        hits = [r for r in words if compact(r.get("text"))]
        if len(hits) != 1 or confidence(hits[0]) < .93:
            return rows
        value = compact(hits[0]["text"])
        if not COUNTER.fullmatch(value):
            return rows
        readings.append(value)
    if readings[0] != readings[1]:
        return rows
    for row in rows:
        label = compact(row.get("text"))
        if (located(row, bounds) and re.fullmatch("[0-9]{1,2}", label)
                and label != readings[0].split("/")[0] and label != "22"):
            return rows
    kept = [r for r in rows if compact(r.get("text")) != "/22"]
    return [*kept, dict(text=readings[0], confidence=.93, source="two_scale_progress",
                        box=[x,y,right-x,bottom-y])]


def completion(root, day, count=None):
    from .gauntlet_budget import game_day
    if game_day() != day:
        raise Halt("daily_reset_during_run")
    path = Path(root) / "gauntlet-progress" / (day + ".done")
    if count is not None and 22 <= count <= 26 and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="ascii") as stream:
            stream.write(str(count))
    if path.exists():
        value = path.read_text(encoding="ascii")
        if not re.fullmatch("2[2-6]", value):
            raise Halt("daily_completion_unverified")
        return int(value)
    return None
