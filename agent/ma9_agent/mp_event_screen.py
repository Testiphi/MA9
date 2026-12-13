"""CN multiplayer event identity and progress. No device access or input."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re

import cv2
import numpy as np

from .mp_event_pool import Event
from .screen_evidence import Evidence, only, words_in


CLASSIC_LIMIT = 34000
LIMITS = {Event.TRIAL: 6000, Event.WEEKEND: 3000}
SERIES = {Event.TRIAL: "大师系列赛", Event.WEEKEND: "周末系列赛"}
TRIAL_TIERS = ("小白", "菜鸟", "职业", "精英", "大师")
# The CN trial league info panel. Never use the moving tab highlight as player rank.
TRIAL_RATINGS = (1000, 1050, 1150, 1450, 1750)
_CLOCK = re.compile(r"(?:(\d{1,2})天(\d{1,2})小时|(\d{1,2})小时(\d{1,2})分(?:钟)?)")
_CLOSED = re.compile("暂未开放|未开放|已结束|即将开始|尚未开始|解锁赛事|不可用|距离开始|敬请期待")


def _countdown(words):
    def valid(text):
        match = _CLOCK.fullmatch(text)
        if not match:
            return False
        days, hours, h, m = map(int, (v or 0 for v in match.groups()))
        return hours < 24 and m < 60 and days + hours + h + m > 0
    return only(t for t, _, _ in words if valid(t))


def _number(rows, area, *, low=0, high=500000, threshold=.82):
    def parse(text):
        if re.fullmatch(r"(?:\d{1,3}(?:[,\.]\d{3})+|\d{1,7})", text):
            value = int(text.replace(",", "").replace(".", ""))
            if low <= value <= high:
                return value
        return None
    return Evidence.read(rows).value(area, parse, threshold)


def _closed(rows):
    return bool(_CLOSED.search(Evidence.read(rows).all_text))


@dataclass(frozen=True)
class Entry:
    event: Event
    title: str
    remaining: str
    point: tuple[int, int]
    subtitle: tuple[int, int]
    timer: tuple[int, int]

    @property
    def panels(self):
        return [(y-height//2, x-width//2, width, height)
                for (x, y), width, height in ((self.point, 136, 35), (self.subtitle, 88, 20), (self.timer, 88, 18))]


def locate_entry(rows, event: Event) -> Entry | None:
    """Locate a series by its subtitle and independent badge/title, never by ordinal."""
    rows = Evidence.read(rows)
    if _closed(rows):
        return None
    bottom = {t for t, _, _ in words_in(rows, (0, 605, 1280, 720))}
    if "多人" not in bottom and "多人游戏" not in bottom:
        return None
    # Derive the title line from the two outer cards. A numeric rank above
    # the title, or a different number of columns, cannot shift the target.
    strip = (30, 355, 1250, 476)
    classic = rows.unique(strip, {"经典系列赛"}, .90)
    arena = rows.unique(strip, {"对决", "擂台"}, .90)
    if not classic or not arena or abs(classic.y-arena.y) > 25:
        return None
    line = (classic.y + arena.y) / 2
    series = rows.unique((30, line+20, 1250, line+62), {SERIES[event]}, .90)
    if not series or not classic.x + 160 < series.x < arena.x - 160:
        return None
    title = only(w for w in rows.region((series.x-38, line-18, series.x+39, line+19), .90))
    if not title or not 19 <= series.y-title.y <= 55:
        return None
    # Conflicting event evidence is a veto even if the second read is weak.
    name, x = title.text, title.x
    if any(w.text in SERIES.values() and w.text != series.text
           for w in rows.region((x-90, line+20, x+91, line+62), 0)):
        return None
    badges = list(rows.region((30, 145, 1250, 323), 0))
    if event is Event.WEEKEND:
        badge = only(w for w in badges if w.text == event.value)
        if (badge is None or badge.score < .85 or abs(badge.x-series.x) > 36
                or name in {Event.TRIAL.value, "对决", "擂台", "经典系列赛"}
                or not re.fullmatch("[一-鿿]{2,12}", name)):
            return None
    elif name != event.value or any(w.text == Event.WEEKEND.value and abs(w.x-x) < 90 for w in badges):
        return None
    clock = only(w for w in rows.region((x-56, 65, x+56, 131), 0) if _CLOCK.fullmatch(w.text))
    if not clock or clock.score < .85 or not _countdown([(clock.text, *clock.point)]):
        return None
    return Entry(event, name, clock.text, title.point, series.point, clock.point)


def rank_dashes(frame):
    """The unranked marker is two short white dashes, not the numeral 1 in the label below."""
    if frame is None:
        return False
    mask = (frame[550:590, 72:200].min(axis=2) > 170).astype(np.uint8)
    stats = cv2.connectedComponentsWithStats(mask)[2][1:]
    boxes = sorted((x, y, w, h) for x, y, w, h, pixels in stats if pixels >= 6)
    return (len(boxes) == 2 and all(7 <= w <= 13 and 2 <= h <= 6 and 19 <= y <= 25
                                   for _, y, w, h in boxes)
            and 6 <= boxes[0][0] <= 12 and 11 <= boxes[1][0] - boxes[0][0] <= 18)


def _single_zero(frame):
    """Recognize a solitary hollow zero on the first-run score tile, never a blank tile."""
    mask = (frame[550:591, 300:475].min(axis=2) > 160).astype(np.uint8)
    contours, _ = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    boxes = sorted(cv2.boundingRect(c) for c in contours if cv2.contourArea(c) > 3)
    return (len(boxes) == 2 and 250 <= mask.sum() <= 337 and all(
        abs(a-b) <= 2 for box, reference in zip(boxes, ((15, 9, 18, 29), (19, 11, 11, 24)))
        for a, b in zip(box, reference)))


@dataclass(frozen=True)
class EventLobby:
    event: Event
    title: str
    remaining: str
    league: str | None
    rating: int | None
    rank_position: int | None
    milestone_score: int | None
    unranked: bool

    def to_dict(self):
        return {**asdict(self), "event": self.event.value, "on_intro_screen": True}

    @property
    def label(self):
        return "未排名" if self.unranked else self.league or self.event.value


def read_event_lobby(rows, frame, event: Event) -> EventLobby | None:
    """A missing rating is allowed on the first race. Missing series score is never zero."""
    rows = Evidence.read(rows)
    if _closed(rows):
        return None
    series = only(t for t, _, _ in words_in(rows, (45, 169, 466, 211)) if "系列赛" in t)
    title = only(t for t, _, _ in words_in(rows, (45, 116, 456, 169))
                 if re.fullmatch("[一-鿿]{2,12}", t))
    if (series != SERIES[event] or not title or title == "经典系列赛"
            or (title == Event.TRIAL.value) != (event is Event.TRIAL)):
        return None
    header = list(words_in(rows, (50, 78, 407, 119)))
    remaining = _countdown(header)
    if not remaining or not any("结束倒计时" in t for t, _, _ in header):
        return None
    for text, left, right in (("排行榜", 80, 275), ("里程碑", 315, 500), ("奖励", 553, 742),
                              ("开始", 1010, 1220)):
        if [t for t, _, _ in words_in(rows, (left, 625, right, 684))] != [text]:
            return None
    if not any(t == "系列赛分数" for t, _, _ in words_in(rows, (298, 591, 535, 621))):
        return None
    score = _number(rows, (300, 543, 525, 590))
    rank = _number(rows, (70, 543, 287, 590), low=1, high=5000000)
    rating = _number(rows, (115, 278, 355, 330), low=100, high=9999)
    first = bool(rank_dashes(frame))
    if first and (rank is not None or rating is not None or score not in (None, 0)):
        return None
    if (first and score is None and _single_zero(frame)
            and all(w.text == "0" or (w.score < .82 and not any(ch.isdigit() for ch in w.text))
                    for w in rows.region((300, 543, 525, 590), 0))):
        score = 0
    if not first and (rank is None or rating is None):
        return None
    league = None
    if event is Event.TRIAL:
        initial = any(t == "从这个联赛" for t, _, _ in words_in(rows, (110, 275, 360, 332)))
        if first != initial:
            return None
        badges = [w for w in rows.region((60, 274, 315, 355), 0) if w.text in TRIAL_TIERS]
        if len({w.text for w in badges}) > 1:
            return None
        badge = only({w.text for w in badges if w.score >= .7})
        estimate = next((name for name, minimum in reversed(tuple(zip(TRIAL_TIERS, TRIAL_RATINGS)))
                         if rating is not None and rating >= minimum), TRIAL_TIERS[0])
        # The introduction may not show a legible badge. A disagreement
        # must never elevate the inferred tier or expand the candidate pool.
        if any(w.text != estimate for w in badges):
            return None
        league = badge or estimate
    return EventLobby(event, title, remaining, league, rating, rank, score, first)


def slipstream_art(frame):
    """Two magenta panels of the CN slipstream guide and its separate green button."""
    if frame.shape != (720, 1280, 3):
        return False
    for panel in (frame[78:133, 12:82], frame[211:291, 964:1019]):
        b, g, r = cv2.split(panel)
        if ((r > 155) & (b < 150) & (g < 89)).mean() < .87:
            return False
    b, g, r = cv2.split(frame[609:681, 1067:1244])
    return ((b < 100) & (g > 184) & (r > 130)).mean() > .72


def slipstream_start(frame, words):
    words = Evidence.read(words)
    if not slipstream_art(frame):
        return None
    title = only(t for t, _, _ in words_in(words, (123, 160, 405, 320), .9) if "不甘落后" in t)
    check = only(t for t, _, _ in words_in(words, (105, 589, 267, 700), .9) if t == "不再提示")
    tip = any("滑流" in t for t, _, _ in words_in(words, (736, 357, 1070, 555), .9))
    label = only(words_in(words, (1045, 580, 1270, 712), 0))
    if (title and check and tip and label and label[0] == "开始"
            and label == only(words_in(words, (1122, 621, 1194, 672), .92))):
        return label[1:]
    return None


def loading_paint(frame, words, point, car_score, lap_area, *, evidence=None):
    """Geometric checks on the loading grid. Successful proof is strictly passive."""
    words = Evidence.read(words)
    info = evidence if evidence is not None else {}
    rating = _number(words, (1050, 221, 1180, 295), threshold=.65)
    info.update(
        own_score=bool(car_score and rating == car_score),
        in_panel=bool(point and 780 <= point[0] <= 975 and 170 <= point[1] <= 315),
        vs=bool(words.unique((593, 297, 733, 405), {"VS"}, .90)),
        laps=bool(only(t for t, _, _ in words_in(words, lap_area, .85) if re.fullmatch(r"[1-9]圈", t))),
    )
    if not info["in_panel"]:
        return False
    x, y = point
    panel = frame[y-20:y+20, x-20:x+20]
    b, g, r = cv2.split(panel.astype(np.int16))
    red = float((r - np.maximum(g, b) > 64).mean())
    white = int((panel.min(axis=2) > 173).sum())
    info.update(red_fraction=round(red, 4), white_pixels=white)
    return info["own_score"] and info["vs"] and info["laps"] and red >= .70 and not white


def _same_entry(left, right):
    return bool(left and right and left.title == right.title and left.remaining == right.remaining
                and left.event is right.event
                and all(abs(a-b) <= 10 for l, r in zip(left.panels, right.panels) for a, b in zip(l, r)))


def _intro_button(frame):
    """Three flat navigation buttons, no detail controls and a bright intro start."""
    for x in (80, 312, 547):
        if (frame[632:669, x:x+193].min(axis=2) > 194).mean() < .72:
            return False
    b, g, r = cv2.split(frame[634:667, 1010:1210])
    return ((b < 115) & (g > 180) & (r > 140)).mean() > .50


def _tail(frame, boxes):
    right = max(x+w for x, _, w, _ in boxes)
    return right < 1210 and (frame[199:652, right+6:].max(axis=2) < 90).mean() > .985


def _same_view(left, right):
    return (cv2.absdiff(left[195:658], right[195:658]).mean(axis=2) > 42).mean() < .045


def _back_arrow(frame):
    corner = frame[:48, :58]
    return ((corner.min(axis=2) > 215).mean() > .90 and all(
        (corner[y:y+4, x:x+4].max(axis=2) < 100).mean() > .20
        for x, y in ((32, 28), (42, 16), (42, 40))))


def _same_body(left, right, old, new):
    x, y, _, _ = old
    u, v, _, _ = new
    a = left[y+80:y+169, x+24:x+262]
    b = right[v+80:v+169, u+24:u+262]
    return y == v and float(cv2.absdiff(a, b).mean()) < 16
