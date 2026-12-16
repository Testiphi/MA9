"""Entry from a verified home screen only. Never click the SP600 offer."""

import re

import cv2

from . import daily_event_screen as screen
from .daily_loot import guard_reason, read_balances, require
from .navigation import navigation_template, route


def season_label(rows):
    return screen.text_in(rows, (285, 627, 423, 715), 0.82) == "赛季赛事"


def panel(rows, frame):
    """Left thumbnails and right hero are independent. Only the hero owns Start."""

    def label(rect):
        return screen.text_in(rows, rect, 0.85).upper().replace("VISI0N", "VISION").replace("0WL", "OWL")

    hero = label((446, 86, 890, 171))
    cards = [
        y
        for y in (74, 279)
        if label((45, y, 400, y + 68)) == "HYUNDAINVISION74"
        and label((40, y + 70, 255, y + 120)) == "称霸模式"
    ]
    if len(cards) != 1:
        return None
    if hero in ("ASPARKOWLSP600", "OWLSP600"):
        # Only the named N74 thumbnail may be selected. The other panel's
        # start button must never be used to discover the event identity.
        return "N74赛事卡", (212, cards[0] + 104)
    if hero != "HYUNDAINVISION74" or label((445, 192, 609, 242)) != "称霸模式":
        return None
    if (
        not re.fullmatch("章节[1-4]", label((1047, 156, 1212, 197)))
        or label((1031, 201, 1206, 236)) != "我的排名"
        or label((1005, 498, 1195, 563)) != "开始"
    ):
        return None
    green = cv2.inRange(frame[510:551, 1017:1181], (0, 222, 162), (80, 255, 255))
    if (green > 0).mean() >= 0.80:
        return "N74章节入口", (1100, 532)


def open_from_home(s):
    if not season_label(getattr(s, "rows", [])):
        return False
    home = navigation_template(s.root)
    folder = s.images / "navigation/home/season"
    roi = (310, 637, 398, 709)
    previous = wallet = None
    sent = set()
    for attempt in range(16):
        if attempt:
            s.read(0.42)
        if guard_reason(s.frame, s.rows):
            previous = None
            continue
        if not season_label(s.rows) or route(s.frame, s.rows, "main", home) != ("ready", "main_tabs"):
            previous = None
            continue
        balance = read_balances(s.frame, s.rows)
        if not balance:
            previous = None
            continue
        if wallet is not None:
            require(wallet == balance, "赛季入口余额变化")
        wallet = balance
        action = None
        if screen.match(s.frame, folder, "selected", roi, 0.93):
            action = panel(s.rows, s.frame)
        elif any(
            screen.match(s.frame, folder, file.stem, roi, 0.92) for file in folder.glob("unselected_*.png")
        ):
            action = "切换赛季赛事", (325, 666)
        if not action or action != previous or action[0] in sent:
            previous = action
            continue
        key, point = action
        s.save()
        s.tap(*point, key)
        sent.add(key)
        previous = None
        s.read(1.6)
        if key == "N74章节入口":
            for _ in range(7):
                if s.title74() and "章节" in s.text and read_balances(s.frame, s.rows) == wallet:
                    s.overview()
                    return True
                s.read(0.55)
            raise RuntimeError("未确认进入 N74 章节，已停止")
    raise RuntimeError("主页未连续确认 N VISION 74 称霸模式，请核对赛季赛事")
