"""Read-only identity and first-result evidence for a selected Car Hunt Riot."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal, Mapping

from .. import daily_event_screen as screen
from ..ocr_regions import ink_components
from ..screen_evidence import Evidence, back_arrow_point, confidence, only
from ..screen_risk import CRITICAL, event_menu_warning, spend_text
from ..viewport import capture_overlay, layout_of_frame
from .evidence import Observation, Risk, assess_risk

_HUNT_RULES = tuple(p + "活动规则" for p in screen.HUNT_TITLES)
_HUNT_PACKS = tuple(p + "包" for p in screen.HUNT_TITLES)


@dataclass(frozen=True)
class HuntRank:
    car_title: str
    status: Literal["new", "done", "unknown"]
    explained: tuple[Mapping, ...] = ()


def _blocked(frame, rows):
    if frame is None or event_menu_warning(frame, rows):
        return True
    text = spend_text(rows, frame=frame)
    return bool(CRITICAL.search(text) or re.search("解锁通行证|补充票券|补满票券|补充活动票|已结束|已截止", text)
                or assess_risk(rows, frame).level >= Risk.OFFER)


def _left(word):
    return word.x - word.width / 2


def _line(words):
    """Only deduplicate a Latin glyph when neighbouring OCR boxes overlap it."""
    parts = []
    previous = None
    for word in sorted(words, key=_left):
        text = word.text
        if previous is not None:
            overlap = _left(previous) + previous.width - _left(word)
            unit = min(previous.height, word.height)
            if overlap > unit or _left(word) <= _left(previous):
                return ""
            if (.35 * unit <= overlap and min(previous.score, word.score) >= .9
                    and text[0] == previous.text[-1] and re.fullmatch("[A-Za-z]", text[0])
                    and not text.startswith(text[0] * 2)):
                text = text[1:]
        parts.append(text)
        previous = word
    return "".join(parts)


def _heading(ev, layout, *, gallery, ranking, vehicles, car_name):
    # Use the existing event-title band below the top-up clock. Cropped
    # fragments above it still participate in whole-observation risk checks.
    area = layout.bounds_ltrb_to_canvas(
        (45, 148, 810, 270) if gallery else (37, 118, 978, 171),
        "left", v_anchor="center" if gallery else "top",
    )
    if gallery:
        _, top, _, bottom = screen.event_heading_bounds(layout, True)
        area = (*area[:3], max(area[3], bottom))
    words = sorted(ev.region(area, .7), key=lambda w: w.y)
    if gallery:
        # A countdown and its ticket badge can share the top of the title crop.
        # Split ticket icons and clipped clocks need not be legible when the
        # event prefix is already inside the title band. Keep all risk rows.
        anchored = any(w.y >= top and w.text.startswith(("巅峰赛事", *screen.HUNT_TITLES)) for w in words)
        words = [w for w in words if w.y >= top or not anchored and not re.fullmatch(
            r"\d+天\d+小时|\d+小时\d+分|\d+分\d+秒|A?\d|A|今[12]", w.text)]
    if not words:
        return None
    first = words[0]
    if gallery and vehicles:
        # A wrapped model suffix may sit just below the title band.
        tail = area[0], area[3], area[2], first.y + 1.55 * first.height
        words.extend(sorted((w for w in ev.region(tail, .7) if .7 * first.height <= w.height <= 1.55 * first.height
                             and re.fullmatch(r"[A-Za-z0-9 .'/&()-]+", w.text)), key=lambda w: w.y))
    if len(words) > 9 or any(w.score < .8 for w in words):
        return None
    lines = [[]]
    for word in words:
        if lines[-1] and abs(word.y - lines[-1][0].y) > .4 * first.height:
            lines.append([])
        lines[-1].append(word)
    if len(lines) > (2 if gallery else 1):
        return None
    if len(lines) == 2:
        a, b = (min(line, key=_left) for line in lines)
        if (not .7 * a.height <= b.y - a.y <= 1.55 * a.height
                or abs(_left(a) - _left(b)) > .55 * a.height):
            return None
    text = [_line(line) for line in lines]
    if not all(text):
        return None
    prefix = "巅峰赛事:" if ranking else screen.HUNT_PREFIX + ":?"
    match = re.fullmatch(prefix + r"([^\u3400-\u9fff]+)", "".join(text))
    if not match or not re.search("[A-Za-z]", match[1]):
        return None
    name = screen.identify(match[1], vehicles) if vehicles else match[1]
    if not name or (car_name and screen.vehicle_key(car_name) != screen.vehicle_key(name)):
        return None
    return name


def _gallery_name(rows, frame, ranking, vehicles, car_name):
    layout = layout_of_frame(frame)
    ev = Evidence.for_frame(rows, frame)
    subtitle = layout.bounds_ltrb_to_canvas((45, 242, 815, 358), "left", v_anchor="center")
    if ranking:
        if ev.unique(subtitle, {"寻车竞赛"}, .85) is None or any(p in ev.all_text for p in _HUNT_RULES):
            return None
    elif "巅峰赛事" in ev.all_text or "寻车竞赛" in ev.all_text:
        return None
    return _heading(ev, layout, gallery=True, ranking=ranking, vehicles=vehicles, car_name=car_name)


def hunt_gallery_title(obs: Observation, *, ranking=False, car_name=None, vehicles=(),
                       read_line=None, read_part=None) -> str | None:
    """Identify the selected gallery heading. No entry, ticket or spending permission."""
    if (obs.frame is None or not obs.complete or obs.ocr_reused
            or not any(p in obs.text for p in ("巅峰赛事", *screen.HUNT_TITLES))
            or not obs.word("精选奖励", (978, 138, 1265, 295), anchor="right", v_anchor="center")
            or _blocked(obs.frame, obs.rows) or "排名奖励" in obs.text):
        return None
    if ranking != ("巅峰赛事" in obs.text):
        return None
    if ranking and any(p in obs.text for p in _HUNT_RULES):
        return None
    name = _gallery_name(obs.rows, obs.frame, ranking, vehicles, None)
    if name:
        return name if not car_name or screen.vehicle_key(name) == screen.vehicle_key(car_name) else None
    if not callable(read_part):
        return None
    original = _heading(obs.evidence, layout_of_frame(obs.frame), gallery=True,
                        ranking=ranking, vehicles=vehicles, car_name=None)
    # A narrow gallery OCR pass can cut off a long model name or the subtitle.
    layout = layout_of_frame(obs.frame)
    roi = layout.roi_xywh_to_canvas((62, 152, 760, 258), "left", v_anchor="center")
    rows = read_part(obs.frame, roi)
    if not rows or _blocked(obs.frame, rows):
        return None
    checked = _gallery_name(rows, obs.frame, ranking, vehicles, car_name)
    if original and checked and screen.vehicle_key(original) != screen.vehicle_key(checked):
        return None
    return checked


def _prize_rows(obs, layout, read_line):
    """Corroborate each existing per-row exception with a tier and a hunt pack."""
    line = (lambda roi: read_line(obs.frame, roi)) if callable(read_line) else None
    kept = screen.ranked_reward_labels(obs.rows, layout, read_line=line)
    keep = {id(r) for r in kept}
    tiers = layout.bounds_ltrb_to_canvas((45, 232, 245, 615), "left", v_anchor="center")
    packs = layout.bounds_ltrb_to_canvas((640, 235, 886, 620), "right", v_anchor="center")
    explained = []
    for row in obs.rows:
        if id(row) in keep or confidence(row) < .85:
            continue
        x, y, w, h = row["box"]
        amounts = list(obs.evidence.region((x-9, y-36, x+w+65, y+3), 0))
        amount = only(amounts)
        if (not amount or amount.score < .85 or not re.fullmatch(r"[1-9]\d{0,2}枚", amount.text)
                or abs(_left(amount)-x) > 8 or not 15 <= y+h/2-amount.y <= 37):
            continue
        if not only(t for t in obs.evidence.region(tiers, .85)
                    if abs(t.y-amount.y) <= 22 and re.fullmatch(r"前(?:[1-9]\d?|100)%", t.text)):
            continue
        if not only(p for p in obs.evidence.region(packs, .85)
                    if abs(p.y-amount.y) <= 17 and p.text in _HUNT_PACKS):
            continue
        if len(list(obs.evidence.region((x-7, y+3, x+w+55, y+h+2), 0))) == 1:
            explained.append(row)
    return tuple(explained)


def _empty_columns(frame, area, labels):
    """The OCR engine often omits dashes. Require all six strokes on the same baseline."""
    x, y, right, bottom = area
    patch = frame[y:bottom, x:right, :3]
    if not patch.size:
        return False
    ink = patch.min(axis=2)
    strokes = ink_components(ink > 160, x, y)
    if len(strokes) != 6 or max(b[1] for b in strokes) - min(b[1] for b in strokes) > 2:
        return False
    remaining = ink > 125
    for sx, sy, w, h, _ in strokes:
        remaining[max(0, sy-y-1):sy-y+h+1, max(0, sx-x-1):sx-x+w+1] = False
    if remaining.any():
        return False
    for i, label in enumerate(labels):
        left, other = strokes[2*i:2*i+2]
        if (abs(left[0]-_left(label)) > 9 or abs(left[1]+left[3]/2-label.y-28) > 8
                or not 2 <= other[0]-left[0]-left[2] <= 8
                or abs(left[2]-other[2]) > 2 or abs(left[3]-other[3]) > 1):
            return False
        for _, _, w, h, n in (left, other):
            if not (7 <= w <= 14 and 2 <= h <= 6 and w >= 2*h and n >= .75*w*h):
                return False
    return True


def _footer(obs, layout):
    caption = layout.bounds_ltrb_to_canvas((320, 614, 851, 659), "left", v_anchor="bottom")
    labels = sorted(obs.evidence.region(caption, 0), key=_left)
    if ([w.text for w in labels] != ["名次", "时间", "顶尖排名"]
            or any(w.score < .85 for w in labels) or max(w.y for w in labels)-min(w.y for w in labels) > 6):
        return "unknown"
    if any(not 40 <= _left(b)-_left(a) <= 250 for a, b in zip(labels, labels[1:])):
        return "unknown"
    area = layout.bounds_ltrb_to_canvas((320, 659, 851, 707), "left", v_anchor="bottom")
    overlay = capture_overlay(obs.frame)
    if overlay and overlay[0] < area[2] and overlay[2] > area[0] and overlay[1] < area[3] and overlay[3] > caption[1]:
        return "unknown"
    words = sorted(obs.evidence.region(area, 0), key=_left)
    if any(w.text != "--" for w in words):
        rank = only(w for w in words if abs(_left(w)-_left(labels[0])) < 23 and w.score >= .85
                    and re.fullmatch(r"[1-9]\d{0,2}(?:,?\d{3}){0,2}", w.text))
        timer = only(w for w in words if abs(_left(w)-_left(labels[1])) < 25 and w.score >= .85
                     and re.fullmatch(r"\d\d:[0-5]\d[.:]\d{3}", w.text) and re.search("[1-9]", w.text))
        return "done" if rank and timer and not _empty_columns(obs.frame, area, labels) else "unknown"
    if len(words) > 3 or any(not any(abs(_left(w)-_left(label)) < 10 for label in labels) for w in words):
        return "unknown"
    return "new" if _empty_columns(obs.frame, area, labels) else "unknown"


def hunt_rank_hub(obs: Observation, *, car_name=None, vehicles=(), read_line=None,
                  read_part=None) -> HuntRank | None:
    """Read a hunt ranking. Only 'new' is positive evidence of an unused entry."""
    if (obs.frame is None or "巅峰赛事" not in obs.text or "精选奖励" in obs.text
            or "单人奖励" in obs.text or "车辆选择" in obs.text or "TOUCHDRIVE" in obs.text
            or not obs.word("排名奖励", (930, 154, 1230, 251), anchor="right")
            or not obs.word("排行榜", (45, 613, 317, 712), anchor="left", v_anchor="bottom")
            or not back_arrow_point(obs.frame)):
        return None
    layout = layout_of_frame(obs.frame)
    name = _heading(obs.evidence, layout, gallery=False, ranking=True, vehicles=vehicles, car_name=car_name)
    if not name:
        return None
    if (not obs.complete or obs.ocr_reused or _blocked(obs.frame, obs.rows)
            or any(not row.get("text") or len(row.get("box") or ()) != 4 or confidence(row) < 0
                   for row in obs.rows)):
        return HuntRank(name, "unknown")
    status = _footer(obs, layout)
    if status == "unknown":
        return HuntRank(name, status)
    if status == "done":
        # This is a read-only stop. Keep every currency word in the risk
        # channel even if the selected prize tier can no longer be explained.
        return HuntRank(name, "done")
    explained = _prize_rows(obs, layout, read_line)
    if assess_risk(obs.rows, obs.frame, explained=explained).level > Risk.GLYPH:
        return HuntRank(name, "unknown")
    packs = layout.bounds_ltrb_to_canvas((620, 230, 890, 622), "right", v_anchor="center")
    if status == "new" and not explained and not any(
            word.text in _HUNT_PACKS for word in obs.evidence.region(packs, .85)):
        return HuntRank(name, "unknown")
    return HuntRank(name, status, explained)
