"""Dynamic, position-independent entry into Season Events (特殊赛事 & 周末爆冲).

Never relies on hardcoded card ordinal positions in the ``赛季赛事`` left sidebar:
1. Switches to ``赛季赛事`` if needed after two-frame confirmation.
2. Verifies the right hero panel (vehicle title + mode subtitle + lit green ``开始``/``进入`` CTA)
   before pressing ``(1100, 532)``.
3. If the right hero shows a different event, locates the matching thumbnail in the left sidebar
   by OCR text + subtitle geometry, scrolling the left sidebar vertically when needed.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
import re
from typing import Iterable

import cv2

from . import daily_event_screen as screen
from .currency_guard import PURCHASE_MODAL_ROIS_720P, has_blue_token_pixels
from .daily_loot import guard_reason as daily_guard_reason, require
from .screen_evidence import Evidence, center, compact, confidence, merged
from .screen_risk import SPEND, dialog_conflict, event_menu_warning, spend_text
from .viewport import action_layout, layout_of_frame, try_to_height_720p
from .navigation import navigation_template, route

KIND_SUBTITLES: dict[str, tuple[str, ...]] = {
    "weekend_rampage": ("周末爆冲",),
    "special_event": ("特殊赛事",),
    "domination": ("称霸模式",),
}


class SeasonBoundary(RuntimeError):
    """Transport a chart decision through the legacy season runner."""
    def __init__(self, *, ended=False):
        from .engine.chart import Fail, Finish
        from .engine.recovery import Fault
        self.decision = (Finish("closed", {"reason": "season_event_ended"}) if ended
                         else Fail(Fault.TRANSIENT, "season_tab_unconfirmed"))
        super().__init__("赛事已结束" if ended else "season_tab_unconfirmed")


def _tab_words(rows, layout):
    left, top, right, bottom = layout.bounds_ltrb_to_canvas((285, 617, 423, 715), "center", v_anchor="bottom")
    if layout.is_ultrawide:
        left, top = round(.20 * layout.canvas_width), 598
        right = round(.35 * layout.canvas_width) + layout.safe_inset_left
    for row in rows:
        if row.get("confidence", 0) < .82 or len(row.get("box") or ()) != 4:
            continue
        x, y, w, h = row["box"]
        if left <= x+w/2 <= right and top <= y+h/2 <= bottom:
            yield y+h/2, x+w/2, screen.compact(row["text"])


def season_tab_text(rows, layout):
    return "".join(t for _, _, t in sorted(_tab_words(rows, layout)))


def season_tab_point(rows, layout):
    words = sorted(_tab_words(rows, layout))
    if "".join(t for _, _, t in words) != "赛季赛事":
        return None
    # The two lines are right-aligned beside the icon, inside the same tab.
    x = sum(w[1] for w in words) / len(words)
    y = sum(w[0] for w in words) / len(words)
    return round(x - (59 if layout.is_ultrawide else 32)), round(y)


def season_label(rows, *, frame=None):
    return season_tab_text(rows, layout_of_frame(frame)) == "赛季赛事"


def neighbor_tabs(rows, layout):
    """These labels permit a passive recheck only."""
    def tab(rect):
        return screen.text_in(rows, layout.bounds_ltrb_to_canvas(rect, "center", v_anchor="bottom"), .82)
    return tab((495, 627, 640, 715)) == "每日赛事" and tab((714, 627, 858, 715)) == "多人游戏"


def season_tab_selected(frame, folder=None, layout=None, rows=None):
    """White face with a pink top rail. Unknown colours authorize no input."""
    layout = layout or layout_of_frame(frame)
    point = season_tab_point(rows, layout) if rows is not None else None
    if rows is not None and point is None:
        return None
    if point is None:
        point = ((round(.274*layout.canvas_width) + layout.safe_inset_left, 642) if layout.is_ultrawide
                 else layout.point_to_canvas((325, 666), "center", v_anchor="bottom"))
    x, y = point
    face = frame[y-24:y+23, x-53:x+53]
    rail = frame[max(0, y-82):y-24, x-53:x+53]
    if not face.size or not rail.size:
        return None
    white = (face.min(axis=2) >= 215).mean()
    b, g, r = cv2.split(rail)
    pink = ((r > 190) & (g < 110) & (b > 45)).mean(axis=1).max()
    if white > .53 and pink > .48:
        return True
    b, g, r = cv2.split(face)
    if white < .32 and (b.astype("int16") - r > 22).mean() > .5:
        return False
    return None


def season_ended(rows, layout):
    """Read only the hero timer, never the clock of a neighbouring thumbnail."""
    return any(screen.compact(row.get("text", "")).replace("：", ":") in ("00:00:00", "00:00:00:00")
               and row.get("confidence", 0) >= .85 and len(box := row.get("box") or ()) == 4
               and box[0] + box[2]/2 > layout.canvas_width*.48 and 390 <= box[1] < layout.canvas_height-115
               for row in rows)


def hero_button(canvas, rows, layout, *, domination=False):
    """Share positioning, keeping the narrower N74 colour and text proofs."""
    def area(rect):
        return layout.bounds_ltrb_to_canvas(rect, "right", v_anchor="bottom")
    if domination:
        label = screen.text_in(rows, area((1005, 498, 1195, 563)), .85)
        if label != "开始":
            return None
        low, high, minimum = (0, 222, 162), (80, 255, 255), .80
    else:
        label = screen.text_in(rows, area((1000, 495, 1198, 566)), .82)
        if label not in ("开始", "进入"):
            return None
        low, high, minimum = (0, 210, 150), (90, 255, 255), .75
    point = layout.point_to_canvas((1100, 532), "right", v_anchor="bottom")
    x, y, r, b = area((1017, 510, 1181, 551))
    if layout.is_ultrawide and not domination:
        # The wide button moves inwards. Verify the same green area around its actual label.
        hit = Evidence.for_frame(rows, canvas).unique(area((1000, 495, 1198, 566)), {label}, .82)
        if not hit:
            return None
        if max(abs(a-b) for a, b in zip(hit.point, point)) > 8:
            cx, cy = point = hit.point
            x, y, r, b = cx-82, cy-20, cx+82, cy+21
    patch = canvas[y:b, x:r]
    if patch.shape != (41, 164, 3) or float((cv2.inRange(patch, low, high) > 0).mean()) < minimum:
        return None
    return label, point


def is_mp_weekend_showdown(rows: list[dict], *, frame=None) -> bool:
    """Detect Multiplayer Right ``周末对决`` so it is never confused with Season ``周末爆冲``."""
    joined = "".join(screen.compact(r.get("text", "")) for r in rows if r.get("confidence", 0.0) >= 0.72)
    if "周末对决" not in joined:
        return False
    if "周末爆冲" in joined:
        return False
    mp_cues = ("系列赛分数", "我的排名", "排行榜", "世界系列赛", "大师系列赛", "试驾挑战")
    return any(cue in joined for cue in mp_cues) or (
        screen.text_in(rows, layout_of_frame(frame).bounds_ltrb_to_canvas((714, 627, 858, 715), "center", v_anchor="bottom"), 0.80) == "多人游戏"
        and screen.text_in(rows, layout_of_frame(frame).bounds_ltrb_to_canvas((440, 155, 650, 238), "left", v_anchor="top"), 0.80) != "周末爆冲"
    )


@dataclass(frozen=True, slots=True)
class SeasonHeroObservation:
    car: str
    subtitle: str
    cta: str
    cta_point: tuple[int, int]


def _clean_title(text: str) -> str:
    return text.upper().replace("VISI0N", "VISION").replace("0WL", "OWL").replace("SKYUINE", "SKYLINE")


def match_catalog_car(raw_title: str, vehicles: Iterable[dict], target_car: str | None = None) -> str | None:
    """Resolve an upper-left or hero vehicle title strictly against the vehicle catalog."""
    cleaned = _clean_title(raw_title)
    car = screen.identify(cleaned, tuple(vehicles))
    if not car:
        return None
    if target_car and screen.key(car) != screen.key(target_car):
        return None
    return car


def overview_area(rows, layout, rect):
    """Locate the header from its aligned progress label and percentage, independent of cutouts."""
    if layout.is_ultrawide or layout.safe_inset_left > layout.active_left:
        plain = replace(layout, safe_inset_left=0)
        scale = screen.overview_scale(rows, plain)
        area = plain.bounds_ltrb_to_canvas((45, 75, 340, round(170*scale)), "left")
        words = tuple(Evidence.read(rows).region(area, .78))
        labels = [w.x for w in words if w.text == "进程"]
        values = [w.x for w in words if w.text.endswith("%")]
        if len(labels) == len(values) == 1 and abs(labels[0]-values[0]) <= 18*scale:
            layout = replace(layout, safe_inset_left=max(0, round(labels[0] - 120*scale)))
    return screen.overview_area(rows, layout, rect)


def featured_vehicle(rows, layout, vehicles, *, overview=False, target=None):
    """Read the header without binding a vehicle or writing a resume file."""
    rect = (172, 68, 535, 152) if overview else (142, 72, 535, 160)
    area = overview_area(rows, layout, rect) if overview else layout.bounds_ltrb_to_canvas(rect, "left")
    raw = screen.text_in(rows, area, .72)
    return match_catalog_car(raw, vehicles, target_car=target)


def observe_hero(
    rows: list[dict],
    frame,
    vehicles: Iterable[dict],
    *,
    kind: str,
    target_car: str | None = None,
) -> SeasonHeroObservation | None:
    """Verify that the right hero banner matches ``kind`` (and optional ``target_car``) with a lit CTA."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None or canvas.ndim != 3 or canvas.shape[2] != 3:
        return None
    allowed_subs = KIND_SUBTITLES.get(kind, ())
    if not allowed_subs:
        return None
    # A stretched hero starts beyond the expanded sidebar. Keep its title and subtitle together.
    left = round(layout.canvas_width * .325) if layout.is_ultrawide else 440
    width = 610 if layout.is_ultrawide else 470
    sub_area = layout.bounds_ltrb_to_canvas((left, 155, left + width - 260, 238), "left", v_anchor="top")
    subtitles = [y for y, _, text in screen.region(rows, sub_area, .82) if text in allowed_subs]
    bottom = round(subtitles[0] - 12) if layout.is_ultrawide and len(subtitles) == 1 else 162
    area = layout.bounds_ltrb_to_canvas((left, 82, left + width, bottom), "left", v_anchor="top")
    raw_hero = screen.text_in(rows, area, 0.80)
    car = match_catalog_car(raw_hero, vehicles, target_car=target_car)
    if not car:
        return None
    sub = screen.text_in(rows, sub_area, 0.82)
    matched_sub = next((s for s in allowed_subs if s in sub), None)
    if not matched_sub:
        return None
    if season_ended(rows, layout):
        raise SeasonBoundary(ended=True)
    button = hero_button(canvas, rows, layout, domination=kind == "domination")
    if not button:
        return None
    return SeasonHeroObservation(car=car, subtitle=matched_sub, cta=button[0], cta_point=button[1])


def _sidebar_bounds(layout):
    """Interior of the thumbnail rail, excluding the header, hero and bottom tabs."""
    left = round(layout.x_to_canvas(42, "left"))
    right = round(layout.x_to_canvas(382, "left"))
    if layout.is_ultrawide:
        # The rail expands with the active viewport. The hero has its own anchor.
        right = round(layout.x_to_canvas(.32 * layout.active_width, "left"))
    return left, 95, right, round(layout.y_to_canvas(585, "bottom"))


def _sidebar_drag(layout):
    left, top, right, bottom = _sidebar_bounds(layout)
    x = (left + right) // 2
    # Move about one thumbnail, leaving a full heading in the overlap even
    # when the rail coasts after release.
    margin = round((bottom - top) * .26)
    return (x, top + margin), (x, bottom - margin)


def _scroll_sidebar(s, start, end):
    """Send one complete gesture on accessibility, which cannot stream drag contacts."""
    from types import SimpleNamespace
    from .engine.canvas_gestures import swipe_canvas

    ctrl = getattr(getattr(getattr(s, "ctx", None), "tasker", None), "controller", None)
    if getattr(ctrl, "supports_multitouch", True) is not False or not hasattr(ctrl, "post_swipe"):
        return s.swipe(start, end, 480)
    s.check()
    s._frame_valid = False
    s.record("swipe", start=start, end=end)
    require(swipe_canvas(SimpleNamespace(context=s.ctx), start, end, 480), "滑动失败")
    s.read(1.05)


def find_sidebar_card(
    rows: list[dict],
    vehicles: Iterable[dict],
    *,
    kind: str,
    target_car: str | None = None,
    frame=None,
    read_line=None,
) -> tuple[str, tuple[int, int]] | None:
    """Find a unique matching card in the visible left sidebar."""
    allowed_subs = KIND_SUBTITLES.get(kind, ())
    if not allowed_subs:
        return None
    veh_tuple = tuple(vehicles)
    layout = layout_of_frame(frame)
    left, top, right, bottom = _sidebar_bounds(layout)
    sub_hits: list[float] = []
    for r in rows:
        if r.get("confidence", 0.0) < 0.78:
            continue
        box = r.get("box")
        if not box or len(box) != 4:
            continue
        x, y, w, h = box
        cx, cy = x + w / 2.0, y + h / 2.0
        if not (left <= cx <= right and top <= cy <= bottom):
            continue
        txt = screen.compact(r.get("text", ""))
        for s in allowed_subs:
            same = txt == s
            if (not same and callable(read_line) and layout.canvas_height > 730
                    and len(txt) == len(s)+1 and txt[1:] == s and txt[0].isalpha()
                    and 60 <= w <= 142 and 18 <= h <= 38 and left <= x <= left+75):
                # The edge of a car logo can enter the detected subtitle line.
                # Require exact text twice within the detected line. All original
                # rows remain available to the currency and confirmation guards.
                from .ocr_regions import verified_lines
                fields = ((x-3, y-3, w+5, h+5), (x-1, y-2, w+5, h+6))
                same = verified_lines(read_line, fields) == (s, s)
            if same:
                sub_hits.append(cy)
                break

    candidates: list[tuple[str, tuple[int, int]]] = []
    for sub_cy in sub_hits:
        # A mail/alert icon can straddle the rail edge and OCR as a confident
        # "0". Use the title's left edge, not just its centre, for this column.
        area = (left, max(60, int(sub_cy - 98)), right, int(sub_cy - 10))
        raw_title = "".join(text for _, x, text in screen.region(rows, area, .75) if x >= left)
        car = match_catalog_car(raw_title, veh_tuple, target_car=target_car)
        if car:
            tap_y = max(95, min(bottom-10, int(round(sub_cy + 16))))
            candidates.append((car, ((left+right)//2, tap_y)))
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1 and target_car:
        exact = [c for c in candidates if screen.key(c[0]) == screen.key(target_car)]
        if len(exact) == 1:
            return exact[0]
    return candidates[0] if candidates and not target_car else None


def _sidebar_strip(frame):
    left, top, right, bottom = _sidebar_bounds(layout_of_frame(frame))
    return frame[top:bottom, left:right]


def _printed_flowers(frame, mark, digit):
    """The two flowers on the R34 hood can read as separate ¥ and 8 boxes.

    The same second flower reads as 福 on a fresh pass. Require byte-identical
    BGR artwork across BOTH boxes and the gap. A weak digit alone is a veto.
    """
    if (compact(mark["text"]) != "¥" or compact(digit["text"]) != "8"
            or not 0 < confidence(digit, 1.) < .25):
        return False
    x, y, w, h = mark["box"]
    if (w, h) != (26, 22) or tuple(digit["box"]) != (x+29, y-8, 28, 26):
        return False
    patch = frame[round(y)-8:round(y)+22, round(x):round(x)+57]
    return sha256(patch.tobytes()).hexdigest() == "6fc13e0bbf8d988545e6feec874472362ee071cd477d2ce2725b43186505d675"


def _adjacent_amount(frame, rows, mark):
    x, y, w, h = mark["box"]
    flower_seen = False
    for other in rows:
        if not re.search(r"\d", compact(other.get("text"))):
            continue
        box = other.get("box")
        if not center(box, max_width=frame.shape[1], max_height=frame.shape[0]):
            return True
        u, v, a, b = box
        # Count partial prices, decimals and digits on either side, regardless
        # of confidence. OCR can split a price into several fragments.
        if max(u-x-w, x-u-a) <= max(20, h, b) and max(v-y-h, y-v-b) <= 4:
            if flower_seen or not _printed_flowers(frame, mark, other):
                return True
            flower_seen = True
    return False


def _stage_art(frame, rows, mark, layout):
    from .engine.menu_evidence import _button_face, _two_buttons
    from .n74 import stage_cards
    from .popup_vision import is_modal_top_bar_dimmed

    pt = center(mark.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
    if not pt or not 0 <= confidence(mark, 1.) < .58:
        return False
    x, y, w, h = mark["box"]
    # Restrict the exception to the illustration below a stage tag, clear
    # of the header, bottom actions, hero CTA and central dialog controls.
    mid_x, mid_y = layout.point_to_canvas((640, 360), "center", v_anchor="center")
    if (max(w, h) > 64 or y < mid_y-90 or y+h > mid_y+120
            or (x < mid_x+260 and x+w > mid_x-260)
            or not any(left <= x and x+w <= left+310 for left in stage_cards(rows, frame=frame).values())
            or is_modal_top_bar_dimmed(frame) or _two_buttons(frame, layout)
            or _button_face(frame, *map(round, pt)) or _adjacent_amount(frame, rows, mark)):
        return False
    for roi in PURCHASE_MODAL_ROIS_720P.values():
        u, v, a, b = layout.roi_xywh_to_canvas(roi, "center", v_anchor="center")
        if x < u+a and x+w > u and y < v+b and y+h > v:
            return False
    return not has_blue_token_pixels(frame, (round(pt[0])-80, round(pt[1])-35, 160, 70))[0]


def _blue_button(frame, layout):
    from .engine.menu_evidence import _button_face

    for ref, anchor, vertical in (((841, 552), "center", "center"),
                                  ((1100, 532), "right", "bottom"),
                                  ((1128, 652), "right", "bottom")):
        x, y = layout.point_to_canvas(ref, anchor, v_anchor=vertical)
        face = _button_face(frame, x, y)
        if face:
            # A sliver of the next stage's illustration can cross the
            # reference point on tall screens. Require a button interior.
            l, t, w, h = face
            if (l + .15*w <= x <= l + .85*w and t + .15*h <= y <= t + .85*h
                    and has_blue_token_pixels(frame, face)[0]):
                return True
    return False


def guard_reason(frame, rows):
    """Season-only veto. Keep the original rows for every reader and action."""
    rows = list(rows)
    text = spend_text(rows, frame=frame)
    # An isolated unit is also a warning. The event name 速度纪元 is not a price.
    extra = re.search("(?<!纪)元|円|消费|付费|订阅|立即补充|跳过冷却", text)
    if extra:
        return extra.group()
    hit = SPEND.search(text)
    if hit and hit.group() not in ("¥", "$", "€"):
        return hit.group()
    layout = action_layout(frame)
    if layout and _blue_button(frame, layout):
        return "蓝币"
    symbols = re.findall(r"[¥$€£]", merged(rows))
    if not symbols:
        return daily_guard_reason(frame, rows)
    marks = [r for r in rows if compact(r.get("text")) in ("¥", "$", "€")]
    if (not layout or len(symbols) != 1 or len(marks) != 1
            or event_menu_warning(frame, rows) or dialog_conflict(rows, frame)
            or has_blue_token_pixels(frame, PURCHASE_MODAL_ROIS_720P["right_btn"],
                                     anchor="center", v_anchor="center")[0]
            or not _stage_art(frame, rows, marks[0], layout)):
        return symbols[0]
    rest = [r for r in rows if r is not marks[0]]
    hit = SPEND.search(spend_text(rest, frame=frame))
    return hit.group() if hit else daily_guard_reason(frame, rest)


def open_season_event(
    s,
    *,
    kind: str,
    target_car: str | None = None,
    inside_predicate=None,
) -> str | None:
    """Enter only after observing the selected season tab."""
    rows = getattr(s, "rows", [])
    if inside_predicate is not None and inside_predicate():
        return None
    layout = action_layout(s.frame)
    if layout is None:
        return None
    if kind == "weekend_rampage" and is_mp_weekend_showdown(rows, frame=s.frame) and not season_label(rows, frame=s.frame):
        raise RuntimeError("season_mp_showdown_mismatch: 当前页面为多人游戏『周末对决』，非赛季赛事『周末爆冲』")
    home = navigation_template(getattr(s, "bundle_root", s.root))
    if (not season_label(rows, frame=s.frame) and not neighbor_tabs(rows, layout)
            and route(s.frame, rows, "main", home) not in (("ready", "main_tabs"), ("ready", "hub"))):
        return None
    folder = s.images / "navigation/home/season"
    unconfirmed = switches = 0
    upper, lower = _sidebar_drag(layout)
    previous_action = None
    scroll_dir = -1  # -1 = swipe up (scroll down list), +1 = swipe down (scroll up list)
    reversals = 0
    prev_strip = None

    for attempt in range(26):
        if unconfirmed >= 8:
            raise SeasonBoundary()
        if attempt:
            s.read(0.42)
        require(action_layout(s.frame) == layout, "赛季入口画面尺寸变化")
        require(not event_menu_warning(s.frame, s.rows), "赛季入口有价格、确认提示或商店，未操作")
        if inside_predicate is not None and inside_predicate():
            return getattr(s, "featured_car", None)
        unconfirmed += 1
        reason = guard_reason(s.frame, s.rows)
        if reason:
            previous_action = None
            continue
        if not season_label(s.rows, frame=s.frame) or route(s.frame, s.rows, "main", home) not in (
            ("ready", "main_tabs"),
            ("ready", "hub"),
        ):
            previous_action = None
            continue
        selected = season_tab_selected(s.frame, folder, layout, s.rows)
        if selected is not True:
            if selected is False and switches < 2:
                tab_point = season_tab_point(s.rows, layout)
                candidate = ("切换赛季赛事", None, tab_point)
                if previous_action and previous_action[0] == candidate[0] and max(abs(a-b) for a,b in zip(previous_action[2], tab_point)) <= 8:
                    s.save()
                    s.tap(*tab_point, "切换赛季赛事")
                    switches += 1
                    previous_action = None
                    s.read(1.5)
                else:
                    previous_action = candidate
            else:
                previous_action = None
            continue

        unconfirmed = 0
        hero = observe_hero(s.rows, s.frame, s.vehicles, kind=kind, target_car=target_car)
        if hero is not None:
            candidate = ("进入赛季赛事", hero.car, hero.cta_point)
            if previous_action == candidate:
                s.save()
                s.tap(*hero.cta_point, f"{hero.car} {hero.subtitle}入口")
                s.read(1.8)
                for _ in range(8):
                    require(not event_menu_warning(s.frame, s.rows), "赛季赛事有价格、确认提示或商店，未操作")
                    require(not guard_reason(s.frame, s.rows), f"进入{hero.subtitle}时检测到异常提示")
                    if inside_predicate is None or inside_predicate():
                        return hero.car
                    s.read(0.55)
                raise RuntimeError(f"未确认进入 {hero.car} {hero.subtitle}，已停止")
            previous_action = candidate
            continue

        # 2. Scan visible left-sidebar cards dynamically.
        card = find_sidebar_card(s.rows, s.vehicles, kind=kind, target_car=target_car, frame=s.frame,
                                 read_line=lambda roi: s.reader.read(s.ctx, s.frame, roi, only_rec=True))
        if card is not None:
            car_name, pt = card
            candidate = ("选择赛事卡", car_name, pt)
            if (
                previous_action
                and previous_action[0] == "选择赛事卡"
                and previous_action[1] == car_name
                and abs(previous_action[2][1] - pt[1]) <= 6
            ):
                s.save()
                s.tap(*pt, f"{car_name}赛事卡")
                previous_action = None
                prev_strip = None
                s.read(1.5)
            else:
                previous_action = candidate
            continue

        # 3. Scroll the left sidebar vertically to search remaining cards without fixed positions.
        candidate = ("滚动赛事栏", str(scroll_dir), (lower if scroll_dir < 0 else upper))
        if previous_action != candidate:
            previous_action = candidate
            continue
        previous_action = None
        before_strip = _sidebar_strip(s.frame).copy()
        if prev_strip is not None and float(cv2.absdiff(before_strip, prev_strip).mean()) < 2.5:
            reversals += 1
            if reversals >= 2:
                break
            scroll_dir *= -1
            prev_strip = None
            continue
        prev_strip = before_strip
        start, end = (lower, upper) if scroll_dir < 0 else (upper, lower)
        _scroll_sidebar(s, start, end)

    if unconfirmed:
        raise SeasonBoundary()
    label_cn = KIND_SUBTITLES.get(kind, (kind,))[0]
    raise RuntimeError(f"赛季赛事中未找到匹配的{label_cn}" + (f"（{target_car}）" if target_car else ""))
