"""Dynamic, position-independent entry into Season Events (特殊赛事 & 周末爆冲).

Never relies on hardcoded card ordinal positions in the ``赛季赛事`` left sidebar:
1. Switches to ``赛季赛事`` if needed after two-frame confirmation and wallet checks.
2. Verifies the right hero panel (vehicle title + mode subtitle + lit green ``开始``/``进入`` CTA)
   before pressing ``(1100, 532)``.
3. If the right hero shows a different event, locates the matching thumbnail in the left sidebar
   by OCR text + subtitle geometry, scrolling the left sidebar vertically when needed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import cv2

from . import daily_event_screen as screen
from .daily_loot import guard_reason, read_balances, require
from .n74_entry import season_label
from .viewport import layout_of_frame, try_to_height_720p
from .navigation import navigation_template, route

KIND_SUBTITLES: dict[str, tuple[str, ...]] = {
    "weekend_rampage": ("周末爆冲",),
    "special_event": ("特殊赛事",),
    "domination": ("称霸模式",),
}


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
        and screen.text_in(rows, (440, 155, 650, 238), 0.80) != "周末爆冲"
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
    raw_hero = screen.text_in(rows, layout.bounds_ltrb_to_canvas((440, 82, 910, 162), "left", v_anchor="top"), 0.80)
    car = match_catalog_car(raw_hero, vehicles, target_car=target_car)
    if not car:
        return None
    sub = screen.text_in(rows, layout.bounds_ltrb_to_canvas((440, 155, 650, 238), "left", v_anchor="top"), 0.82)
    matched_sub = next((s for s in allowed_subs if s in sub), None)
    if not matched_sub:
        return None
    def cta_area(rect):
        return layout.bounds_ltrb_to_canvas(rect, "right", v_anchor="bottom")
    cta = screen.text_in(rows, cta_area((1000, 495, 1198, 566)), 0.82)
    if cta not in ("开始", "进入"):
        return None
    left, top, right, bottom = cta_area((1017, 510, 1181, 551))
    green = cv2.inRange(canvas[top:bottom, left:right], (0, 210, 150), (90, 255, 255))
    if float((green > 0).mean()) < 0.75:
        return None
    return SeasonHeroObservation(car=car, subtitle=matched_sub, cta=cta, cta_point=layout.point_to_canvas((1100, 532), "right", v_anchor="bottom"))


def find_sidebar_card(
    rows: list[dict],
    vehicles: Iterable[dict],
    *,
    kind: str,
    target_car: str | None = None,
    frame=None,
) -> tuple[str, tuple[int, int]] | None:
    """Locate a visible card in the ``赛季赛事`` left sidebar ``x in [35, 405], y in [65, 590]``."""
    allowed_subs = KIND_SUBTITLES.get(kind, ())
    if not allowed_subs:
        return None
    veh_tuple = tuple(vehicles)
    layout = layout_of_frame(frame)
    left, top, right, bottom = layout.bounds_ltrb_to_canvas((35, 95, 395, 585), "left", v_anchor="top")
    bottom = round(layout.y_to_canvas(585, "bottom"))
    sub_hits: list[tuple[float, str]] = []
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
            if txt == s:
                sub_hits.append((cy, s))
                break

    candidates: list[tuple[str, tuple[int, int]]] = []
    for sub_cy, _sub in sub_hits:
        # Card title lines sit 25..95 px above the mode subtitle within the same left card.
        raw_title = screen.text_in(rows, (left+5, max(60, int(sub_cy - 98)), right+10, int(sub_cy - 10)), 0.75)
        car = match_catalog_car(raw_title, veh_tuple, target_car=target_car)
        if car:
            tap_y = max(95, min(bottom-10, int(round(sub_cy + 16))))
            candidates.append((car, (left+177, tap_y)))
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1 and target_car:
        exact = [c for c in candidates if screen.key(c[0]) == screen.key(target_car)]
        if len(exact) == 1:
            return exact[0]
    return candidates[0] if candidates and not target_car else None


def _sidebar_strip(frame):
    layout = layout_of_frame(frame)
    return frame[75:round(layout.y_to_canvas(585, "bottom")), round(layout.x_to_canvas(42)):round(layout.x_to_canvas(402))]


def open_season_event(
    s,
    *,
    kind: str,
    target_car: str | None = None,
    inside_predicate=None,
) -> str | None:
    """Enter a ``赛季赛事`` event from the Home screen if ``s`` is currently on Home.

    Returns the matched catalog car name when entered from Home, or ``None`` if ``s`` is
    already inside the event page (leaving ``s`` to verify its in-event screen directly).
    """
    rows = getattr(s, "rows", [])
    if inside_predicate is not None and inside_predicate():
        return None
    layout = layout_of_frame(s.frame)
    def tabs(rect):
        return layout.bounds_ltrb_to_canvas(rect, "center", v_anchor="bottom")
    if kind == "weekend_rampage" and is_mp_weekend_showdown(rows, frame=s.frame) and not season_label(rows, frame=s.frame):
        raise RuntimeError("season_mp_showdown_mismatch: 当前页面为多人游戏『周末对决』，非赛季赛事『周末爆冲』")
    home = navigation_template(getattr(s, "bundle_root", s.root))
    if not season_label(rows, frame=s.frame):
        on_home_tabs = (
            screen.text_in(rows, tabs((495, 627, 640, 715)), 0.82) == "每日赛事"
            and screen.text_in(rows, tabs((714, 627, 858, 715)), 0.82) == "多人游戏"
        ) or (
            getattr(s, "frame", None) is not None
            and route(s.frame, rows, "main", home) in (("ready", "main_tabs"), ("ready", "hub"))
        )
        if not on_home_tabs:
            return None
    folder = s.images / "navigation/home/season"
    roi = tabs((310, 637, 398, 709))
    tab_point = layout.point_to_canvas((325, 666), "center", v_anchor="bottom")
    upper = layout.point_to_canvas((210, 160), "left", v_anchor="top")
    lower = layout.point_to_canvas((210, 520), "left", v_anchor="bottom")
    wallet = None
    previous_action = None
    scroll_dir = -1  # -1 = swipe up (scroll down list), +1 = swipe down (scroll up list)
    reversals = 0
    prev_strip = None
    switched_tab = False

    for attempt in range(26):
        if attempt:
            s.read(0.42)
        if inside_predicate is not None and inside_predicate():
            require(wallet is None or read_balances(s.frame, s.rows) == wallet, "赛季入口余额变化")
            return getattr(s, "featured_car", None)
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
        balance = read_balances(s.frame, s.rows)
        if not balance:
            previous_action = None
            continue
        require(wallet is None or wallet == balance, "赛季入口余额变化")
        wallet = balance

        if not screen.match(s.frame, folder, "selected", roi, 0.93):
            if not switched_tab and any(
                screen.match(s.frame, folder, file.stem, roi, 0.92)
                for file in folder.glob("unselected_*.png")
            ):
                candidate = ("切换赛季赛事", None, tab_point)
                if candidate == previous_action:
                    s.save()
                    s.tap(*tab_point, "切换赛季赛事")
                    switched_tab = True
                    previous_action = None
                    s.read(1.5)
                else:
                    previous_action = candidate
            continue

        # 1. Check if the right hero banner already matches the target event.
        hero = observe_hero(s.rows, s.frame, s.vehicles, kind=kind, target_car=target_car)
        if hero is not None:
            candidate = ("进入赛季赛事", hero.car, hero.cta_point)
            if previous_action == candidate:
                s.save()
                s.tap(*hero.cta_point, f"{hero.car} {hero.subtitle}入口")
                s.read(1.8)
                for _ in range(8):
                    require(not guard_reason(s.frame, s.rows) or (inside_predicate and inside_predicate()),
                            f"进入{hero.subtitle}时检测到异常提示")
                    if (inside_predicate is None or inside_predicate()) and read_balances(s.frame, s.rows) == wallet:
                        return hero.car
                    s.read(0.55)
                raise RuntimeError(f"未确认进入 {hero.car} {hero.subtitle}，已停止")
            previous_action = candidate
            continue

        # 2. Scan visible left-sidebar cards dynamically.
        card = find_sidebar_card(s.rows, s.vehicles, kind=kind, target_car=target_car, frame=s.frame)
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
        candidate = ("滚动赛事栏", str(scroll_dir), (210, 350))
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
        if scroll_dir < 0:
            s.swipe(lower, upper, 480)
        else:
            s.swipe(upper, lower, 480)

    label_cn = KIND_SUBTITLES.get(kind, (kind,))[0]
    raise RuntimeError(f"赛季赛事中未找到匹配的{label_cn}" + (f"（{target_car}）" if target_car else ""))
