"""Entry from a verified home screen only. Never click the SP600 offer."""

import re

import cv2

from . import daily_event_screen as screen
from .daily_loot import guard_reason, read_balances, require
from .navigation import navigation_template, route


def season_label(rows, *, frame=None):
    from .viewport import layout_of_frame
    rect = layout_of_frame(frame).bounds_ltrb_to_canvas((285, 627, 423, 715), "center", v_anchor="bottom")
    return screen.text_in(rows, rect, 0.82) == "赛季赛事"


def _season_clock(frame, rows):
    """Read only the known home countdown overlapping the price detector.

    The pink spot is a tail light. Neither it nor the yellow season CTA
    is ever a target. A single reading cannot grant even a card tap.
    """
    from . import huawei_overlay
    from .common_popups import classify_common_popup
    from .currency_guard import PURCHASE_MODAL_ROIS_720P, SpendDecisionStatus
    from .popup_recognition import PopupObservation
    from .popup_vision import _join_roi_text
    from .screen_risk import risk_words, store_grid

    if (frame.shape != (720, 1280, 3) or not season_label(rows) or risk_words(rows)
            or store_grid(rows) or huawei_overlay.candidate(frame)):
        return None
    obs = PopupObservation(frame, rows)
    if (obs.blocked or obs.spend_overlay or obs.explicit_spend or obs.account() or obs.no_close
            or re.search(r"同意|授权|登录|并行存取|账号|帐号|验证码|取消|是否|确认|确定|继续|价格|售价|兑换|"
                         r"不再|重试|暂停|退出|CANCEL|CONFIRM|PRICE|LOGIN|ACCOUNT|SIGNIN|RETRY", obs.all_text)):
        return None
    popup = classify_common_popup(rows, frame=frame, allow_settlement=False)
    if (not popup or popup.reason != "forbidden_purchase_close_x" or popup.target != (1088, 300)
            or not popup.currency_verdict
            or popup.currency_verdict.status != SpendDecisionStatus.BLOCKED_PRICE_BUTTON
            or {k for k, v in popup.currency_verdict.evidence.items() if v} != {"right_looks_like_price"}):
        return None
    parts = {k: _join_roi_text(rows, box) for k, box in PURCHASE_MODAL_ROIS_720P.items()}
    clock = parts["right_btn"]
    if (not re.fullmatch(r"00:([01]\d|2[0-3]):[0-5]\d:[0-5]\d", clock)
            or parts["left_btn"] or parts["body"] not in ("", "-")
            or not re.fullmatch(r"下一奖励[:：]\d+", parts["title"])):
        return None
    for rect, expected in (
        ((490, 627, 655, 713), "每日赛事"), ((710, 627, 880, 713), "多人游戏"),
        ((452, 75, 775, 136), "速度纪元"), ((70, 504, 394, 601), "更多赛事"),
        ((54, 279, 405, 347), "HYUNDAINVISION74"), ((24, 350, 251, 396), "称霸模式"),
        ((741, 457, 955, 493), "赛事结束倒计时:"), ((630, 495, 934, 549), clock),
        ((950, 455, 1198, 550), "进入"),
    ):
        if screen.text_in(rows, rect, .89) != expected:
            return None
    if (screen.text_in(rows, (50, 275, 405, 474), 0).lstrip("-") != "HYUNDAINVISION74称霸模式"
            or screen.text_in(rows, (630, 450, 1195, 580), 0) != "赛事结束倒计时:进入" + clock):
        return None
    light = cv2.inRange(frame[289:312, 1079:1096], (35, 0, 185), (155, 75, 255))
    yellow = cv2.inRange(frame[485:520, 961:1017], (0, 200, 225), (40, 255, 255))
    red = cv2.inRange(frame[493:547, 715:924], (0, 0, 170), (100, 100, 255))
    white = cv2.inRange(frame[493:547, 642:715], (188, 188, 188), (255, 255, 255))
    if (not 160 <= cv2.countNonZero(light) <= 215 or cv2.countNonZero(yellow) < .94 * yellow.size
            or cv2.countNonZero(red) < 1100 or cv2.countNonZero(white) < 700):
        return None
    _, hours, minutes, seconds = map(int, clock.split(":"))
    return hours * 3600 + minutes * 60 + seconds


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
    rows = getattr(s, "rows", [])
    if not season_label(rows):
        # A moving glint can hide part or all of the season tab label.
        # The neighbouring tabs only permit waiting. Every action below
        # still needs the full label twice and the original safety checks.
        if (screen.text_in(rows, (285, 627, 423, 715), .82) not in ("", "赛赛事", "赛季事")
                or screen.text_in(rows, (495, 627, 640, 715), .82) != "每日赛事"
                or screen.text_in(rows, (714, 627, 858, 715), .82) != "多人游戏"):
            return False
    home = navigation_template(getattr(s, "bundle_root", s.root))
    folder = s.images / "navigation/home/season"
    roi = (310, 637, 398, 709)
    previous = wallet = None
    sent = set()
    clocks = []
    for attempt in range(16):
        if attempt:
            s.read(0.42)
        reason = guard_reason(s.frame, s.rows)
        if reason:
            previous = None
            tick = None
            if (reason == "forbidden_purchase_close_x" and "N74赛事卡" not in sent
                    and screen.match(s.frame, folder, "selected", roi, .93)):
                tick = _season_clock(s.frame, s.rows)
            balance = read_balances(s.frame, s.rows) if tick else None
            if not balance:
                clocks.clear()
                continue
            require(wallet is None or wallet == balance, "赛季入口余额变化")
            wallet = balance
            if clocks and not 0 <= clocks[-1] - tick <= 4:
                clocks.clear()
            clocks = (clocks + [tick])[-3:]
            if len(clocks) == 3 and 1 <= clocks[0] - tick <= 6:
                s.save()
                s.tap(212, 383, "N74赛事卡")
                sent.add("N74赛事卡")
                s.read(1.6)
            continue
        clocks.clear()
        # Multiplayer is also a home tab. Its own hub recognition takes
        # precedence in navigation even when the season tab is visible.
        if not season_label(s.rows) or route(s.frame, s.rows, "main", home) not in (
            ("ready", "main_tabs"), ("ready", "hub")
        ):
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
