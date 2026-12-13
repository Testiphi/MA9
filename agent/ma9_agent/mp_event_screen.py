"""CN multiplayer event identity and progress. No device access or input."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re
import unicodedata

import cv2
import numpy as np

from .mp_event_pool import Event


CLASSIC_LIMIT = 34000
LIMITS = {Event.TRIAL: 6000, Event.WEEKEND: 3000}
SERIES = {Event.TRIAL: "大师系列赛", Event.WEEKEND: "周末系列赛"}
TRIAL_TIERS = ("小白", "菜鸟", "职业", "精英", "大师")
# The CN trial league info panel. Never use the moving tab highlight as player rank.
TRIAL_RATINGS = (1000, 1050, 1150, 1450, 1750)
_CLOCK = re.compile(r"(?:(\d{1,2})天(\d{1,2})小时|(\d{1,2})小时(\d{1,2})分(?:钟)?)")
_CLOSED = re.compile("暂未开放|未开放|已结束|即将开始|尚未开始|解锁赛事|不可用|距离开始|敬请期待")


def words_in(rows, area, threshold=.85):
    """Only use OCR box centres in the specified 720p region."""
    left, top, right, bottom = area
    for row in rows:
        box = row.get("box")
        if (not box or len(box) != 4 or not .0 <= threshold <= row.get("confidence", 0) <= 1
                or not all(isinstance(n, (int, float)) for n in box)):
            continue
        x, y, w, h = box
        cx, cy = x + w / 2, y + h / 2
        if (0 <= x < x+w <= 1280 and 0 <= y < y+h <= 720
                and left <= cx < right and top <= cy < bottom):
            text = "".join(unicodedata.normalize("NFKC", str(row.get("text", ""))).split())
            if text:
                yield text, round(cx), round(cy)


def only(items):
    values = list(items)
    return values[0] if len(values) == 1 else None


def _countdown(words):
    def valid(text):
        match = _CLOCK.fullmatch(text)
        if not match:
            return False
        days, hours, h, m = map(int, (v or 0 for v in match.groups()))
        return hours < 24 and m < 60 and days + hours + h + m > 0
    return only(t for t, _, _ in words if valid(t))


def _number(rows, area, *, low=0, high=500000, threshold=.82):
    values = set()
    for t, _, _ in words_in(rows, area, threshold):
        if re.fullmatch(r"(?:\d{1,3}(?:[,\.]\d{3})+|\d{1,7})", t):
            value = int(t.replace(",", "").replace(".", ""))
            if low <= value <= high:
                values.add(value)
    return only(values)


def _closed(rows):
    return any(_CLOSED.search(t) for t, _, _ in words_in(rows, (0, 0, 1280, 720), 0))


@dataclass(frozen=True)
class Entry:
    event: Event
    title: str
    remaining: str
    point: tuple[int, int]


def locate_entry(rows, event: Event) -> Entry | None:
    """Locate a series by its subtitle and independent badge/title, never by ordinal."""
    if _closed(rows):
        return None
    bottom = {t for t, _, _ in words_in(rows, (0, 605, 1280, 720))}
    if "多人" not in bottom and "多人游戏" not in bottom:
        return None
    # Ranked cards insert a second, numeric row just above the title.
    titles = list(words_in(rows, (30, 393, 1250, 437), .9))
    classic = only(x for t, x, _ in titles if t == "经典系列赛")
    arena = only(x for t, x, _ in titles if t in ("对决", "擂台"))
    series = only(x for t, x, _ in words_in(rows, (30, 437, 1250, 489), .9) if t == SERIES[event])
    if None in (classic, arena, series) or not classic + 160 < series < arena - 160:
        return None
    title = only(item for item in titles if abs(item[1]-series) <= 38)
    if not title:
        return None
    name, x, y = title
    badges = list(words_in(rows, (30, 145, 1250, 323)))
    if event is Event.WEEKEND:
        badge = only(bx for t, bx, _ in badges if t == event.value)
        if (badge is None or abs(badge-series) > 36 or name == Event.TRIAL.value
                or not re.fullmatch("[一-鿿]{2,12}", name)):
            return None
    elif name != event.value or any(t == Event.WEEKEND.value and abs(bx-x) < 90 for t, bx, _ in badges):
        return None
    remaining = _countdown(words_in(rows, (x-56, 65, x+56, 131)))
    return Entry(event, name, remaining, (x, y)) if remaining else None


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
    if first and score is None and _single_zero(frame):
        score = 0
    if not first and (rank is None or rating is None):
        return None
    league = None
    if event is Event.TRIAL:
        initial = any(t == "从这个联赛" for t, _, _ in words_in(rows, (110, 275, 360, 332)))
        if first != initial:
            return None
        badge = only({t for t, _, _ in words_in(rows, (60, 274, 315, 355), .7) if t in TRIAL_TIERS})
        estimate = next((name for name, minimum in reversed(tuple(zip(TRIAL_TIERS, TRIAL_RATINGS)))
                         if rating is not None and rating >= minimum), TRIAL_TIERS[0])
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


def loading_paint(frame, words, point, car_score):
    """A red vehicle panel misread as a close button. This can only permit passive waiting."""
    if (not car_score or not point or not (780 <= point[0] <= 975 and 170 <= point[1] <= 315)
            or _number(words, (1050, 221, 1180, 295), threshold=.65) != car_score):
        return False
    x, y = point
    panel = frame[y-20:y+20, x-20:x+20]
    b, g, r = cv2.split(panel.astype(np.int16))
    if (r - np.maximum(g, b) > 64).mean() < .70 or (panel.min(axis=2) > 173).any():
        return False
    return (any(t == "VS" for t, _, _ in words_in(words, (593, 297, 733, 405), .90))
            and any(re.fullmatch(r"[1-9]圈", t) for t, _, _ in words_in(words, (95, 123, 259, 180), .85)))
