"""Read a single visible strip of daily Car Hunt goals. No navigation or input."""
from __future__ import annotations

from dataclasses import dataclass, replace
import re

from .. import daily_event_screen as screen
from ..screen_evidence import Evidence, compact, confidence
from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND, auto_claim_footnote_rows
from ..viewport import action_layout, capture_overlay
from .daily_condition_parser import parse_daily_counter, read_header_text, required_car
from .hunt_objectives_geometry import Panel, locate_panels, progress_tone


@dataclass(frozen=True)
class HuntObjective:
    """A finite blueprint/key count and the last run's repeatable pack badge are distinct."""

    kind: str = "general"
    car: str | None = None
    target_ms: int | None = None  # Legacy constructor only. Never read from the card.
    done: int | None = None
    total: int | None = None
    label: str = ""
    reward: str = "unknown"
    met: bool | None = None
    cx: int = 0
    locked: bool = False
    amount: int | None = None
    box: tuple[int, int, int, int] = (0, 0, 0, 0)

    tone: str | None = None

    @property
    def repeat(self):
        return self.reward == "pack"

    @property
    def required_car(self):
        return self.car


@dataclass(frozen=True)
class HuntView:
    title: str
    cards: tuple[HuntObjective, ...]
    left_edge: bool
    right_edge: bool
    pass_locked: bool = False


_PASS = re.compile(r"购买(?:赛季|至尊|传奇)?通行证|解锁通行证")
_EXCLUDE = re.compile(r"精选奖励|车辆选择|TOUCHDRIVE|补充票券|补满票券|补充活动票|购买票券|活动规则|排名奖励")
_COUNTER = re.compile(r"[:/√✓✔Vv]?[0-9]{1,3}/[0-9]{1,3}")


def _read(frame, rect, reader):
    if not callable(reader):
        return ()
    left, top, right, bottom = rect
    return tuple(reader(frame, (left, top, right - left, bottom - top)) or ())


def _title_candidates(words, rect, vehicles):
    """The timer and recharge meter can touch the header ROI from above."""
    readings = set()
    for y, x, text in screen.region(list(words), rect, .76):
        if not re.match(screen.HUNT_PREFIX + r"(?!包)", text) or x > rect[0] + (rect[2] - rect[0]) * .45:
            continue
        baseline = rect[0], y - 14, rect[2], y + 14
        match = re.fullmatch(screen.HUNT_PREFIX + r":?([^\u3400-\u9fff]+)", read_header_text(words, baseline, .76))
        if match and (title := screen.identify(match[1], vehicles)):
            readings.add(title)
    return readings


def read_hunt_title(frame, rows, vehicles, *, expected_title=None, read_part=None) -> str | None:
    """Require a unique exact catalog vehicle after the event prefix, also on split OCR baselines."""
    layout = action_layout(frame)
    if layout is None:
        return None
    rows, vehicles = tuple(rows or ()), tuple(vehicles or ())
    rect = (layout.active_left, round(.134 * layout.canvas_height),
            layout.active_right - round(.15 * layout.active_width), round(.241 * layout.canvas_height))
    readings = _title_candidates(rows, rect, vehicles)
    if not readings:
        title = screen.event_title(list(rows), vehicles, frame=frame)
        if title and screen.identify(title, vehicles):
            readings.add(title)
        elif read_part:
            readings = _title_candidates(_read(frame, rect, read_part), rect, vehicles)
    if len(readings) != 1:
        return None
    title = readings.pop()
    if expected_title is not None and (not isinstance(expected_title, str)
                                       or screen.identify(expected_title, vehicles) != title):
        return None
    return title


def _caption(label, vehicles):
    car = required_car(label, vehicles)
    return HuntObjective("car" if car else "general", car=car, label=label)


def _caption_text(rows, rect):
    """Overlapping OCR tiles sometimes report a complete line and its last digit again."""
    words = [r for r in rows if screen.region([r], rect, .75)]
    unique = []
    for word in sorted(words, key=lambda r: -r["box"][2]):
        x, y, w, h = word["box"]
        text = screen.compact(word["text"])
        for other in unique:
            a, b, width, height = other["box"]
            if abs((y + h / 2) - (b + height / 2)) > .38 * height:
                continue
            overlap = min(x + w, a + width) - max(x, a)
            line = screen.compact(other["text"])
            if overlap >= .82 * w and text in line:
                break
            if (overlap >= .4*w and x+w > a+width and text.isdecimal() and line.endswith(text)
                    and not any(SPEND.search(r["text"]) or PRICE_OR_CONFIRMATION.search(r["text"]) for r in words)):
                # A second ROI cuts across the last glyph. Only an independent whole-card
                # read can distinguish a duplicated suffix from a genuine repeated digit.
                return ""
        else:
            unique.append(word)
    return read_header_text(unique, rect, .75)


def _description(frame, rows, panel, vehicles, read_part):
    rect = panel.rect(.005, .755, .995, .97)
    def parse(words):
        text = _caption_text(words, rect)
        return _caption(text, vehicles)

    current = parse(rows)
    if (current.label and ("使用" not in current.label or current.car) or not read_part
            or SPEND.search(current.label.upper()) or PRICE_OR_CONFIRMATION.search(current.label)):
        return current
    # The fast hunt ROI ends partway through some two-line captions. Re-read
    # only this card, never inherit a suffix from a neighbour.
    local = parse(_read(frame, rect, read_part))
    return local if local.car else current


def _reward(frame, rows, panel, read_part):
    rect = panel.rect(.15, .016, .89, .235)
    def labels(words):
        found = set()
        for word in Evidence.for_frame(words, frame).region(rect, .62):
            text = word.text
            if re.fullmatch(r"[图困][纸紙]", text):
                found.add("blueprint")
            elif word.score < .71:
                continue
            elif re.fullmatch(screen.HUNT_PREFIX + r"包[+十]?", text):
                found.add("pack")
            elif text == "车钥匙":
                found.add("key")
        return found

    found = labels(rows)
    if not found:
        found = labels(_read(frame, rect, read_part))
    return found.pop() if len(found) == 1 else "unknown"


def _progress_words(evidence, panel):
    """Only the arrow to the left of a clear fraction can produce a stray glyph."""
    words = tuple(evidence.region(panel.rect(.34, .617, .66, .757), 0))
    if len(words) == 2:
        arrow, count = sorted(words, key=lambda w: w.x)
        if (count.score >= .85 and re.fullmatch(r"\d{1,2}/\d{1,2}", count.text)
                and arrow.score < .20 and re.fullmatch(r"[0-9]", arrow.text)
                and arrow.x <= panel.left + .45*panel.width and arrow.width < .08*panel.width
                and abs(arrow.y-count.y) < .5*count.height):
            return (count,)
    return words


def _green_counter(frame, rows, panel: Panel, read_line):
    """The last run earned a finite reward, but the card has not inverted to complete.

    Keep the rotating arrow out of both number crops. Its OCR glyph can look
    like an extra leading digit. Only a matching visible fraction can prove it.
    """
    field = panel.rect(.34, .617, .66, .757)
    cover = capture_overlay(frame)
    if cover and cover[0] < field[2] and cover[2] > field[0] and cover[1] < field[3] and cover[3] > field[1]:
        return None
    printed = set()
    words = _progress_words(Evidence.for_frame(rows, frame), panel)
    for word in words:
        text = word.text
        if SPEND.search(text.upper()) or PRICE_OR_CONFIRMATION.search(text):
            return None
        if re.search(r"[0-9/]", text):
            if (callable(read_line) and len(words) == 1 and word.x-word.width/2 <= panel.left+.43*panel.width
                    and not text[0].isnumeric() and text[0] not in "元币价购付充券"
                    and re.fullmatch(r"[^\W\d_][0-9]{1,2}/[0-9]{1,2}", text)):
                # One fused arrow is recoverable only with two agreeing icon-free reads.
                text = text[1:]
            elif not _COUNTER.fullmatch(text):
                return None
            printed.add(text)
    if not callable(read_line):
        strong = screen.region(list(rows), field, .97)
        if len(strong) != 1:
            return None
        value = strong[0][2]
    else:
        crops = []
        for bounds in ((.454, .654, .601, .738), (.458, .662, .600, .730)):
            x, y, r, b = panel.rect(*bounds)
            crops.append((x, y, r - x, b - y))
        readings = []
        for roi in crops:
            lines = read_line(frame, roi)
            if (not lines or len(lines) != 1 or tuple(lines[0].get("box") or ()) != roi
                    or confidence(lines[0]) < .90):
                return None
            readings.append(compact(lines[0].get("text")))
        if crops[0] == crops[1] or readings[0] != readings[1]:
            return None
        value = readings[0]
    if not re.fullmatch(r"(?:0|[1-9]\d?)/[1-9]\d?", value):
        return None
    done, total = map(int, value.split("/"))
    if not 0 <= done < total <= 50:
        return None
    for text in printed:
        if text == value:
            continue
        if text[0] not in ":/√✓✔02356" or text[1:] != value:
            return None
        # An ordinary, valid but different numerator may not be shortened.
        if text[0] in "2356" and int(text.split("/")[0]) <= total:
            return None
    return done, total


def _counter(frame, rows, panel, tone, read_line, read_part):
    """Only a supported fraction on a matching physical badge can update finite progress."""
    if tone == "green":
        return _green_counter(frame, rows, panel, read_line)
    if tone not in ("complete", "blue", "red"):
        return None
    rect = panel.rect(.34, .617, .66, .757)
    def pairs(words):
        result = set()
        for y, _, text in screen.region(list(words), rect, .75):
            if SPEND.search(text.upper()) or PRICE_OR_CONFIRMATION.search(text):
                result.add(None)
            elif _COUNTER.fullmatch(text):
                pair = parse_daily_counter(text, frame, None, panel.cx, (rect[1], rect[3]), counter_y=y)
                result.add(pair)
            elif "/" in text and re.search(r"\d", text):
                result.add(None)  # A competing incomplete number is not permission to replace it.
        return result

    counts = pairs(rows)
    if not counts:
        counts = pairs(_read(frame, panel.rect(.408, .656, .613, .742), read_line))
    if not counts:
        counts = pairs(_read(frame, rect, read_part))
    if len(counts) != 1:
        return None
    pair = counts.pop()
    return pair if pair and 0 <= pair[0] <= pair[1] <= 50 and (pair[0] == pair[1]) == (tone == "complete") else None


def _completed_print(frame, rows, panel, tone):
    """A quantity over the vehicle art and a checked full counter survive the title flare."""
    evidence = Evidence.for_frame(rows, frame)
    if any(SPEND.search(w.text.upper()) or PRICE_OR_CONFIRMATION.search(w.text)
           for w in evidence.region(panel.rect(.15, .016, .89, .235), 0)):
        return None
    quantities = evidence.region(panel.rect(.52, .06, .87, .19), .85)
    if not any(re.fullmatch(r"[xX×][1-9]\d?", w.text) for w in quantities):
        return None
    counts = tuple(evidence.region(panel.rect(.34, .617, .66, .757), 0))
    if len(counts) != 1 or counts[0].score < .80:
        return None
    match = re.fullmatch(r"([√✓✔Vv]?)([1-9]\d?)/\2", counts[0].text)
    if not match or int(match[2]) > 50 or (tone == "green" and not match[1]):
        return None
    return int(match[2])


def _objective(frame, rows, vehicles, panel: Panel, read_line, read_part):
    condition = _description(frame, rows, panel, vehicles, read_part)
    tone = progress_tone(frame, panel)
    condition = replace(condition, tone=tone)
    reward = _reward(frame, rows, panel, read_part)
    done = total = met = None
    if (tone in ("complete", "green") and reward in ("unknown", "blueprint")
            and (count := _completed_print(frame, rows, panel, tone))):
        return replace(condition, reward="blueprint", done=count, total=count, met=True, cx=panel.cx,
                       locked=False, box=(panel.left, panel.top, panel.width, panel.height))
    if reward == "key" and tone == "complete":
        done = total = 1
        met = True
    elif reward == "pack":
        if tone in ("green", "blue"):
            met = tone == "green"
    elif reward in ("blueprint", "key"):
        pair = _counter(frame, rows, panel, tone, read_line, read_part)
        if pair:
            done, total = pair
            met = done == total
    return replace(condition, reward=reward, done=done, total=total, met=met, cx=panel.cx,
                   locked=(tone == "red"), box=(panel.left, panel.top, panel.width, panel.height))


def read_hunt_objectives(frame, rows, vehicles, *, expected_title=None, read_line=None, read_part=None) -> HuntView | None:
    """Read one normalized captured canvas. Readers take (frame, canvas_xywh) and return canvas rows."""
    layout = action_layout(frame)
    if layout is None:
        return None
    rows, vehicles = tuple(rows or ()), tuple(vehicles or ())
    text = "".join(screen.compact(str(r.get("text", ""))) for r in rows)
    if not vehicles or _EXCLUDE.search(text.upper()):
        return None
    title = read_hunt_title(frame, rows, vehicles, expected_title=expected_title, read_part=read_part)
    if not title:
        return None
    panels, left, right = locate_panels(frame, layout)
    if not panels:
        return None
    cards = tuple(_objective(frame, rows, vehicles, p, read_line, read_part) for p in panels)
    if all(c.reward == "unknown" for c in cards):
        return None
    clean = auto_claim_footnote_rows(list(rows), frame)
    locked = bool(_PASS.search("".join(screen.compact(str(r.get("text", ""))) for r in clean)))
    return HuntView(title, cards, left, right, locked)


def visible_badges(obs, vehicles):
    """Partial hub reads cannot establish that all finite rewards have been taken."""
    view = read_hunt_objectives(obs.frame, obs.rows, vehicles)
    if view:
        badges = {i: c.locked or not c.repeat and c.done is not None and c.done == c.total
                  for i, c in enumerate(view.cards)}
        return badges, any(c.reward == "key" and not c.locked and c.met for c in view.cards)
    return {i: False for i, w in enumerate(obs.evidence.words)
            if re.fullmatch(screen.HUNT_PREFIX + r"包[+十]?", w.text)}, False


def gallery_blueprint_maxed(obs):
    """Called only after two matching hunt titles. Bind the green check to the featured blueprint."""
    import cv2
    import numpy as np
    h, w = obs.frame.shape[:2]
    words = [t for t in obs.evidence.words if t.score >= .75 and t.x > .60*w and t.y < .65*h]
    headers = [t for t in words if t.text == "精选奖励"]
    prints = [t for t in words if t.text == "图纸" and any(a.y < t.y for a in headers)]
    if len(prints) != 1:
        return False
    p = prints[0]
    crop = obs.frame[round(p.y-.04*h):round(p.y+.22*h), max(0, round(p.x-.11*h)):round(p.x+.11*h)]
    if not crop.size:
        return False
    green = cv2.inRange(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV), (35, 90, 130), (90, 255, 255))
    for contour in cv2.findContours(green, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, width, height = cv2.boundingRect(contour)
        if not (.015*h < width < .09*h and .45*width < height < 1.2*width):
            continue
        ink = green[y:y+height, x:x+width]
        if ink.mean() > 145:
            ink = cv2.inRange(crop[y:y+height, x:x+width], (190, 190, 190), (255, 255, 255))
        if .88 < width/height < 1.14:
            # Remove the circular progress rim; only strokes inside it can form a check.
            yy, xx = np.ogrid[:height, :width]
            ink = ink * ((xx/width-.5)**2 + (yy/height-.5)**2 < .40**2)
        rows, cols = ink.nonzero()
        if len(rows) < .07*width*height:
            continue
        cols = cols-cols.min()
        width, height = cols.max()+1, rows.max()-rows.min()+1
        if width < .015*h or height < .012*h:
            continue
        left, mid, right = (rows[(cols >= a*width) & (cols < b*width)]
                            for a, b in ((.04, .23), (.27, .47), (.7, .94)))
        if all(len(part) for part in (left, mid, right)) and mid.mean() > left.mean()+.08*height > right.mean()+.16*height:
            return True
    return False
