"""CN multiplayer event identity and progress. No device access or input."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re

import cv2
import numpy as np

from .mp_event_pool import Event, TRIAL_SUBTITLES, TRIAL_TITLES
from .viewport import action_layout, layout_of_frame
from .vision import changed_fraction, control_pixels
from .mp_hub import _CLOCK, _countdown, _hub_context, card_unavailable, read_hub
from .screen_evidence import Evidence, back_arrow as _back_arrow, only, words_in, score_integer


CLASSIC_LIMIT = 34000
LIMITS = {Event.TRIAL: 6000, Event.WEEKEND: 3000}
SERIES = {Event.TRIAL: "大师系列赛", Event.WEEKEND: "周末系列赛"}
SUBTITLES = {Event.TRIAL: TRIAL_SUBTITLES, Event.WEEKEND: {SERIES[Event.WEEKEND]}}
TRIAL_TIERS = ("小白", "菜鸟", "职业", "精英", "大师")
# The CN trial league info panel. Never use the moving tab highlight as player rank.
TRIAL_RATINGS = (1000, 1050, 1150, 1450, 1750)
_CLOSED = re.compile("暂未开放|未开放|已结束|即将开始|尚未开始|解锁赛事|不可用|距离开始|敬请期待")


def _number(rows, area, *, low=0, high=500000, threshold=.82):
    def parse(text):
        return score_integer(text, lo=low, hi=high)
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


def locate_entry(rows, event: Event, frame=None) -> Entry | None:
    """Locate a series by its subtitle and independent badge/title, never by ordinal."""
    original = rows
    rows, dx, dy_mid, dy_bot = _hub_context(rows, frame)
    if event is Event.TRIAL and "赛事结束" in rows.all_text:
        from .mp_hub import active_pair_before_reward
        pair = active_pair_before_reward(original, frame)
        if pair:
            _, title, series, clock = pair
            return Entry(event, title.text, clock.text, title.point, series.point, clock.point)
    if _closed(rows):
        return None
    bottom = {t for t, _, _ in words_in(rows, (0, 605 + dy_bot, 1280 + max(0, dx * 2), 720 + dy_bot))}
    if "多人" not in bottom and "多人游戏" not in bottom:
        return None
    # Derive the title line from the two outer cards. A numeric rank above
    # the title, or a different number of columns, cannot shift the target.
    hub = read_hub(rows, frame=frame)
    if not hub or event not in hub.centers or card_unavailable(rows, hub.centers[event], frame=frame):
        return None
    classic, arena = hub.left, hub.arena
    line = (classic.y + arena.y) / 2
    series = rows.unique((30 + dx, line + 20, 1250 + dx, line + 62), SUBTITLES[event], .90)
    if (not series or not classic.x + 160 < series.x < arena.x - 160
            or hub.world and abs(series.x - hub.centers[event]) > 45):
        return None
    title = only(w for w in rows.region((series.x - 38, line - 18, series.x + 39, line + 19), .90))
    if not title or not 19 <= series.y - title.y <= 55:
        return None
    # Conflicting event evidence is a veto even if the second read is weak.
    name, x = title.text, title.x
    if any(w.text in {*TRIAL_SUBTITLES, *SERIES.values()} and w.text != series.text
           for w in rows.region((x - 90, line + 20, x + 91, line + 62), 0)):
        return None
    badges = list(rows.region((30 + dx, 145 + dy_mid, 1250 + dx, 323 + dy_mid), 0))
    if event is Event.WEEKEND:
        badge = only(w for w in badges if w.text == event.value)
        if (badge is None or badge.score < .85 or abs(badge.x - series.x) > 36
                or name in {*TRIAL_TITLES, "对决", "擂台", *SERIES.values()}
                or not re.fullmatch("[一-鿿]{2,12}", name)):
            return None
    elif name not in TRIAL_TITLES or any(w.text == Event.WEEKEND.value and abs(w.x - x) < 90 for w in badges):
        return None
    clock = only(w for w in rows.region((x - 56, 65 + dy_mid, x + 56, 131 + dy_mid), 0) if _CLOCK.fullmatch(w.text))
    if not clock or clock.score < .85 or not _countdown([(clock.text, *clock.point)]):
        return None
    return Entry(event, name, clock.text, title.point, series.point, clock.point)


def _canvas_720p(frame):
    if frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[2] < 3:
        return None
    if frame.shape[0] == 720:
        return frame
    try:
        from .viewport import to_height_720p

        return to_height_720p(frame)[0]
    except ValueError:
        return None


def rank_dashes(frame, *, offset_x: int = 0):
    """The unranked marker is two short white dashes, not the numeral 1 in the label below."""
    canvas = _canvas_720p(frame)
    if canvas is None:
        return False
    x0 = max(0, (56 if offset_x > 0 else 72) + int(offset_x))
    x1 = min(canvas.shape[1], 200 + int(offset_x))
    if x1 - x0 < 40:
        return False
    dy = layout_of_frame(canvas).extra_height
    y_top = (530 if offset_x > 0 else 550) + dy
    mask = (canvas[y_top:590+dy, x0:x1].min(axis=2) > 170).astype(np.uint8)
    stats = cv2.connectedComponentsWithStats(mask)[2][1:]
    boxes = sorted((x, y, w, h) for x, y, w, h, pixels in stats if pixels >= 6)
    return (len(boxes) == 2 and all(7 <= w <= 13 and 2 <= h <= 6 and (15 <= y <= 45 if offset_x > 0 else 19 <= y <= 25)
                                   for _, y, w, h in boxes)
            and abs(boxes[0][1] - boxes[1][1]) <= 2
            and (6 <= boxes[0][0] <= 12 or offset_x > 0 and 4 <= boxes[0][0] <= 36)
            and 11 <= boxes[1][0] - boxes[0][0] <= 18)


def _single_zero(frame, *, offset_x: int = 0):
    """Recognize a solitary hollow zero on the first-run score tile, never a blank tile."""
    canvas = _canvas_720p(frame)
    if canvas is None:
        return False
    x0 = max(0, 300 + int(offset_x))
    x1 = min(canvas.shape[1], 475 + int(offset_x))
    if x1 - x0 < 50:
        return False
    dy = layout_of_frame(canvas).extra_height
    mask = (canvas[550+dy:591+dy, x0:x1].min(axis=2) > 160).astype(np.uint8)
    contours, _ = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    boxes = sorted(cv2.boundingRect(c) for c in contours if cv2.contourArea(c) > 3)
    if len(boxes) != 2 or not (240 <= mask.sum() <= 350):
        return False
    if offset_x == 0:
        return all(
            abs(a - b) <= 2
            for box, reference in zip(boxes, ((15, 9, 18, 29), (19, 11, 11, 24)))
            for a, b in zip(box, reference)
        )
    outer, inner = boxes
    return (
        abs(outer[1] - 9) <= 3
        and abs(outer[2] - 18) <= 3
        and abs(outer[3] - 29) <= 3
        and abs(inner[0] - outer[0] - 4) <= 2
        and abs(inner[1] - 11) <= 3
        and abs(inner[2] - 11) <= 3
        and abs(inner[3] - 24) <= 3
    )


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


def _lobby_tabs(rows, layout, is_wide, dx, dy):
    start_l, start_r = (1010, 1220)
    if is_wide:
        right_edge = min(layout.active_right, layout.canvas_width - layout.safe_inset_right)
        start_l, start_r = right_edge - 340, right_edge - 20
    tab_specs = (
        (("排行榜", 45 + dx, 335 + dx), ("里程碑", 280 + dx, 585 + dx),
         ("奖励", 518 + dx, 860 + dx), ("开始", start_l, start_r))
        if is_wide else
        (("排行榜", 80 + dx, 275 + dx), ("里程碑", 315 + dx, 500 + dx),
         ("奖励", 553 + dx, 742 + dx), ("开始", start_l, start_r))
    )
    tab_top, tab_bottom = (615, 695) if is_wide else (625, 684)
    for text, left, right in tab_specs:
        labels = [t for t, _, _ in words_in(rows, (left, tab_top + dy, right, tab_bottom + dy))]
        if is_wide:
            # The padded horizontal bands overlap at their edges and can include the score caption.
            labels = [s for s in labels if s not in {"排行榜", "里程碑", "奖励", "系列赛分数"} or s == text]
        if labels != [text]:
            return False
    return True


def read_event_lobby(rows, frame, event: Event) -> EventLobby | None:
    """A missing rating is allowed on the first race. Missing series score is never zero."""
    from .mp_classic_screen import _scale_ocr_rows_to_canvas

    if not isinstance(rows, Evidence):
        scaled, layout = _scale_ocr_rows_to_canvas(
            [r for r in (rows or ()) if isinstance(r, dict) or hasattr(r, "get")], frame)
        rows = Evidence.read(scaled, max_width=layout.canvas_width, max_height=layout.canvas_height)
    else:
        layout = layout_of_frame(frame)
    if _closed(rows):
        return None
    canvas_w, dy = layout.canvas_width, layout.extra_height
    is_wide = bool((layout and layout.is_ultrawide) or canvas_w > 1280)
    dx = 0
    if is_wide:
        score_lbls = [w.x for w in rows.words if w.text == "系列赛分数" and 565 + dy <= w.y <= 638 + dy]
        if score_lbls:
            dx = max(0, min(260, int(round(score_lbls[0] - 408))))
        else:
            dx = max(0, layout.active_left, layout.safe_inset_left)

    series_y = (165, 265) if is_wide else (169, 211)
    title_y = (112, 212) if is_wide else (116, 169)
    header_y = (72, 152) if is_wide else (78, 119)
    series_labels = frozenset({"世界系列赛", *SERIES.values()})
    band = list(words_in(rows, (45 + dx, series_y[0], 466 + dx, series_y[1])))
    series = only(t for t, _, _ in band if t in series_labels)
    if not series and not any(t in series_labels for t, _, _ in band):
        series = only(t for t, _, _ in band if t in TRIAL_SUBTITLES)
    title = only(
        t.rstrip("!！") for t, _, _ in words_in(rows, (45 + dx, title_y[0], 456 + dx, title_y[1]))
        if re.fullmatch(r"[一-鿿]{2,12}[!！]?", t)
        and t != series and (not t.endswith(("!", "！")) or t[:-1] in TRIAL_TITLES)
        and t != "结束倒计时"  # A split countdown caption may share the wide title band.
        and (t not in series_labels if event is Event.WEEKEND else "系列赛" not in t)
    )
    if (series not in SUBTITLES[event] or not title
            or (title in TRIAL_TITLES) != (event is Event.TRIAL)):
        return None
    header = list(words_in(rows, (50 + dx, header_y[0], 407 + dx, header_y[1])))
    remaining = _countdown([(re.sub(r"^结束倒计时[:：]?", "", t), x, y) for t, x, y in header])
    if not remaining or not any("结束倒计时" in t for t, _, _ in header):
        return None
    if not _lobby_tabs(rows, layout, is_wide, dx, dy):
        return None
    score_top, score_bottom = (565, 638) if is_wide else (591, 621)
    score_area = (298 + dx, score_top + dy, 535 + dx, score_bottom + dy)
    if not any(t == "系列赛分数" for t, _, _ in words_in(rows, score_area)):
        return None
    score = _number(rows, (300 + dx, (525 if is_wide else 543) + dy, 525 + dx, 590 + dy))
    rank = _number(rows, (70 + dx, (525 if is_wide else 543) + dy, 287 + dx, 590 + dy), low=1, high=5000000)
    rating = _number(rows, (115 + dx, 270 if is_wide else 278, 355 + dx, 415 if is_wide else 330), low=100, high=9999)
    intro = (110 + dx, 270 if is_wide else 275, 360 + dx, 415 if is_wide else 332)
    initial = event is Event.TRIAL and any(t == "从这个联赛" for t, _, _ in words_in(rows, intro))
    first = bool(rank_dashes(frame, offset_x=dx) or (is_wide and initial))
    if first and (rank is not None or rating is not None or score not in (None, 0)):
        return None
    if (first and score is None and _single_zero(frame, offset_x=dx)
            and all(w.text == "0" or (w.score < .82 and not any(ch.isdigit() for ch in w.text))
                    for w in rows.region((300 + dx, 543 + dy, 525 + dx, 590 + dy), 0))):
        score = 0
    league = None
    if event is Event.TRIAL:
        if first != initial:
            return None
        area = (60 + dx, 270 if is_wide else 274, 315 + dx, 415 if is_wide else 355)
        badges = [w for w in rows.region(area, 0) if w.text in TRIAL_TIERS]
        if len({w.text for w in badges}) > 1:
            return None
        badge = only({w.text for w in badges if w.score >= .7})
        estimate = next((name for name, minimum in reversed(tuple(zip(TRIAL_TIERS, TRIAL_RATINGS)))
                         if rating is not None and rating >= minimum), TRIAL_TIERS[0])
        # The introduction may not show a legible badge. A disagreement
        # must never elevate the inferred tier or expand the candidate pool.
        if rating is not None and any(w.text != estimate for w in badges):
            return None
        if not first and rating is None and not badge:
            return None
        league = badge or estimate
    return EventLobby(event, title, remaining, league, rating, rank, score, first)


def loading_paint(frame, words, point, car_score, lap_area, *, evidence=None, crop_verified=False):
    """Geometric checks on the loading grid. Successful proof is strictly passive."""
    words = Evidence.read(words)
    info = evidence if evidence is not None else {}
    area = (1050, 221, 1180, 295)
    rating = _number(words, area, threshold=.65)
    # The class badge can degrade the full-frame OCR. A high-confidence
    # badge-free crop already matched the selected car. Require agreement
    # with the full frame, including rejection of any conflicting number.
    if rating is None and crop_verified and car_score:
        rating = _number(words, area, threshold=0)
        info["score_crop_agrees"] = rating == car_score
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
    layout = layout_of_frame(frame)
    for x in (80, 312, 547):
        l, t, r, b = layout.bounds_ltrb_to_canvas((x, 632, x+193, 669), "left", v_anchor="bottom")
        if (control_pixels(frame, frame[t:b, l:r]).min(axis=2) > 194).mean() < .72:
            return False
    l, t, r, b = layout.bounds_ltrb_to_canvas((1010, 634, 1210, 667), "right", v_anchor="bottom")
    b, g, r = cv2.split(frame[t:b, l:r])
    return ((b < 115) & (g > 180) & (r > 140)).mean() > .50


def _tail(frame, boxes):
    right = max(x+w for x, _, w, _ in boxes)
    layout = layout_of_frame(frame)
    dy = layout.extra_height // 2
    if layout.is_ultrawide:
        if right >= layout.active_right - 14:
            return False
        r0 = float((frame[199+dy:430+dy, right+6:layout.active_right].max(axis=2) < 90).mean())
        r1 = float((frame[435+dy:652+dy, right+6:layout.active_right].max(axis=2) < 90).mean())
        return max(r0, r1) > .985 and min(r0, r1) > .70
    return (right < layout.active_right - 70
            and (frame[199+dy:652+dy, right+6:layout.active_right].max(axis=2) < 90).mean() > .985)


def _same_view(left, right):
    layout = action_layout(left)
    if layout is None or action_layout(right) != layout:
        return False
    dy = layout.extra_height // 2
    return changed_fraction(left[195+dy:658+dy], right[195+dy:658+dy], 42) < .045


def _same_body(left, right, old, new):
    x, y, _, _ = old
    u, v, _, _ = new
    a = left[y+80:y+169, x+24:x+262]
    b = right[v+80:v+169, u+24:u+262]
    return y == v and float(cv2.absdiff(a, b).mean()) < 16
