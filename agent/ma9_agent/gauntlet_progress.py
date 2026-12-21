"""Read only the live daily counter. A saved completion can only stop work."""
import math
import re
from pathlib import Path

import cv2

from .screen_evidence import center, compact, confidence
from .gauntlet_counters import glove_field, glove_rows, review_gloves
from .gauntlet_guard import Halt
from .viewport import layout_of_frame, ocr_bounds_for_frame, try_to_height_720p

BOARD = (85, 625, 260, 695)
REWARD = (195, 345, 330, 420)
COUNTER = re.compile(r"(0|[1-9]|1[0-9]|2[0-6])/22")


def located(row, bounds, *, frame=None):
    fw, fh = ocr_bounds_for_frame(frame)
    max_w = max(fw, int(math.ceil(bounds[2])))
    max_h = max(fh, int(math.ceil(bounds[3])))
    p = center(row.get("box"), max_width=max_w, max_height=max_h)
    return p and bounds[0] <= p[0] < bounds[2] and bounds[1] <= p[1] < bounds[3]


def _counter_region(frame, reward):
    layout = layout_of_frame(frame)
    field = glove_field(frame, reward=reward)
    if field and layout.canvas_height > 730:
        # The card can scale around its center while the HUD stays edge anchored.
        # Only follow the unique icon and its contiguous digit run, never a wider OCR search.
        icon, ink = field
        x, y, _, h = icon
        return (x, y, ink[-1][0]+ink[-1][2], y+h), field
    rect = (layout.bounds_ltrb_to_canvas(REWARD, "center", v_anchor="center") if reward else
            layout.bounds_ltrb_to_canvas(BOARD, "left", v_anchor="bottom"))
    return rect, field


def live_progress(rows, *, reward=False, frame=None):
    # Even a faint competing read is a veto. Never correct letters into spend evidence.
    candidates = [r for r in rows if "/22" in compact(r.get("text"))]
    if len(candidates) != 1:
        return None
    row = candidates[0]
    bounds, field = _counter_region(frame, reward)
    label = compact(row.get("text"))
    match = COUNTER.fullmatch(label)
    if not match or confidence(row) < .90 or not located(row, bounds, frame=frame):
        return None
    if not field and frame is not None and row.get("source") != "two_scale_progress":
        # An occluded icon cannot disprove a detached digit just before the fraction.
        x, y, _, h = row["box"]
        for other in rows:
            if other is row or not re.fullmatch(r"[0-9]{1,2}", compact(other.get("text"))):
                continue
            if not located(other, bounds, frame=frame):
                continue
            l, t, w, height = other["box"]
            if x-h <= l < x and x-h/2 <= l+w <= x+h and abs(t+height/2-y-h/2) < h/2:
                return None
    if field:
        # A high score on the suffix alone does not prove that the numerator is complete.
        parts = glove_rows(rows, field)
        if len(field[1]) != len(label) or row not in parts:
            return None
        if any(r is not row and re.fullmatch(r"[0-9]{1,2}", compact(r.get("text"))) for r in parts):
            return None
    return int(match[1]), 22


def recover_counter(io, frame, rows, *, reward):
    """Recover missing/split glyphs, never overwrite a whole or conflicting fraction."""
    layout = layout_of_frame(frame)
    bounds, field = _counter_region(frame, reward)
    fractions = [row for row in rows if "/22" in compact(row.get("text"))]
    if len(fractions) > 1:
        return rows
    weak = None
    if fractions:
        row = fractions[0]
        label = compact(row.get("text"))
        if not located(row, bounds, frame=frame):
            return rows
        if label != "/22":
            if not COUNTER.fullmatch(label) or not .70 <= confidence(row) < .90:
                if field:
                    return review_gloves(io, frame, rows, field, row, COUNTER)
                return rows
            weak = label
    if reward:
        x, y, right, bottom = layout.bounds_ltrb_to_canvas((203, 361, 310, 410), "center", v_anchor="center")
    else:
        header_bounds = layout.bounds_ltrb_to_canvas((155, 535, 340, 600), "left", v_anchor="bottom")
        if any(located(r, header_bounds, frame=frame) and compact(r.get("text")) == "每日挑战奖励"
               for r in rows):
            x, y, right, bottom = layout.bounds_ltrb_to_canvas((76, 630, 162, 666), "left", v_anchor="bottom")
        else:
            x, y, right, bottom = layout.bounds_ltrb_to_canvas((151, 639, 241, 681), "left", v_anchor="bottom")
    if not frame[y:bottom, x:right].any():
        return rows
    readings = []
    for factor in (3, 4):
        io.check()
        crop = cv2.resize(frame[y:bottom, x:right], None, fx=factor, fy=factor,
                          interpolation=cv2.INTER_CUBIC)
        words = io.ocr_fn(io.context, crop, (0, 0, crop.shape[1], crop.shape[0]))
        io.check()
        hits = [r for r in words if compact(r.get("text"))]
        if len(hits) == 2:
            # A speck inside the fraction box is not a second counter.
            main, dot = sorted(hits, key=lambda r: -confidence(r))
            if (compact(dot.get("text")) == "." and confidence(dot) < .3
                    and len(dot.get("box", [])) == len(main.get("box", [])) == 4):
                x0, y0, w0, h0 = main["box"]
                u, v, w, h = dot["box"]
                if x0 <= u and y0 <= v and u+w <= x0+w0 and v+h <= y0+h0 and h <= 3*factor:
                    hits = [main]
        if len(hits) != 1 or confidence(hits[0]) < .93:
            return rows
        value = compact(hits[0]["text"])
        if not COUNTER.fullmatch(value):
            return rows
        readings.append(value)
    if readings[0] != readings[1] or (weak and readings[0] != weak):
        return rows
    for row in rows:
        label = compact(row.get("text"))
        if (located(row, bounds, frame=frame) and re.fullmatch("[0-9]{1,2}", label)
                and label != readings[0].split("/")[0] and label != "22"):
            return rows
    kept = [r for r in rows if r not in fractions]
    return [*kept, dict(text=readings[0], confidence=.93, source="two_scale_progress",
                        box=[x, y, right-x, bottom-y])]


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


def folded_progress(sample):
    """Only the bottom-left upwards chevron with the collapsed daily label."""
    rows = sample.words
    canvas, layout = try_to_height_720p(sample.frame)
    if canvas is None or layout is None:
        return False
    label_bounds = layout.bounds_ltrb_to_canvas((180, 671, 315, 714), "left", v_anchor="bottom")
    if not any(compact(r.get("text")) in ("每日挑战奖励", "入每日挑战奖励") and confidence(r) >= .9
               and located(r, label_bounds, frame=canvas) for r in rows):
        return False
    if any("/22" in compact(r.get("text")) for r in rows):
        return False
    cx, cy, cw, ch = layout.roi_xywh_to_canvas((162, 681, 28, 20), "left", v_anchor="bottom")
    patch = canvas[cy:cy + ch, cx:cx + cw]
    if patch.shape != (20, 28, 3):
        return False
    ink = patch.min(axis=2) > 165
    return (all(ink[4+i:7+i, 12-i:16-i].any() and ink[4+i:7+i, 12+i:16+i].any()
                for i in (0, 3, 6, 8)) and not ink[11:16, 12:16].any())


def expand_for_ticket(io, sample, classify):
    from .gauntlet_guard import require_clear
    def verify(s):
        require_clear(s)
        obs = classify(s)
        if (obs.screen.value != "ranked_lobby" or (obs.tickets_cur, obs.tickets_max) != (0, 5)
                or s.blue is None or s.coins is None or not folded_progress(s)
                or (s.blue, s.coins) != (sample.blue, sample.coins)):
            raise Halt("zero_tickets_progress_unverified")
    verify(sample)
    io.wait(.3)
    verify(io.read("daily_folded_verify"))
    tap_pt = layout_of_frame(sample.frame).point_to_canvas((234, 691), "left", v_anchor="bottom")
    io.tap(tap_pt, "daily_progress_expand_failed")
    for _ in range(5):
        io.wait(.5)
        fresh = io.read("daily_expanded")
        require_clear(fresh)
        if (fresh.blue, fresh.coins) != (sample.blue, sample.coins):
            raise Halt("daily_progress_balance_changed")
        if classify(fresh).screen.value == "ranked_lobby" and live_progress(fresh.words, frame=fresh.frame):
            return fresh
    raise Halt("daily_progress_unconfirmed")
