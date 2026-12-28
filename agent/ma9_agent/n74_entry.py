"""Entry from a verified home screen only. Never click the SP600 offer."""

import re

import cv2

from . import daily_event_screen as screen
from .daily_loot import guard_reason, read_balances, require
from .navigation import navigation_template, route
from .season_entry import SeasonBoundary, season_ended, season_tab_point, hero_button, neighbor_tabs, season_label, season_tab_selected, season_tab_text
from .viewport import action_layout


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

    layout = action_layout(frame)
    if (layout is None or not layout.is_standard_16_9 or not season_label(rows, frame=frame) or risk_words(rows)
            or store_grid(rows) or huawei_overlay.candidate(frame)):
        return None
    obs = PopupObservation(frame, rows)
    if (obs.blocked or obs.spend_overlay or obs.explicit_spend or obs.account() or obs.no_close
            or re.search(r"同意|授权|登录|并行存取|账号|帐号|验证码|取消|是否|确认|确定|继续|价格|售价|兑换|"
                         r"不再|重试|暂停|退出|CANCEL|CONFIRM|PRICE|LOGIN|ACCOUNT|SIGNIN|RETRY", obs.all_text)):
        return None
    popup = classify_common_popup(rows, frame=frame, allow_settlement=False)
    if (not popup or popup.reason != "forbidden_purchase_no_safe_dismiss" or popup.target is not None
            or obs.close_evidence.artwork_center != (1088, 300)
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

    layout = action_layout(frame)
    if layout is None:
        return None

    def label(rect, anchor="left"):
        area = layout.bounds_ltrb_to_canvas(rect, anchor, v_anchor="top")
        return screen.text_in(rows, area, 0.85).upper().replace("VISI0N", "VISION").replace("0WL", "OWL")

    right = round(layout.canvas_width * .325) if layout.is_ultrawide else 400
    hero = label((right+46, 86, right+490, 171))
    cards = [
        y
        for y in (74, 279)
        if label((45, y, right, y + 68)) == "HYUNDAINVISION74"
        and label((40, y + 70, right-145, y + 120)) == "称霸模式"
    ]
    if len(cards) != 1:
        return None
    if hero in ("ASPARKOWLSP600", "OWLSP600"):
        # Only the named N74 thumbnail may be selected. The other panel's
        # start button must never be used to discover the event identity.
        return "N74赛事卡", layout.point_to_canvas((212, cards[0] + 104), "left", v_anchor="top")
    if hero != "HYUNDAINVISION74" or label((445, 192, right+(355 if layout.is_ultrawide else 209), 242)) != "称霸模式":
        return None
    if season_ended(rows, layout):
        raise SeasonBoundary(ended=True)
    if (not re.fullmatch("章节[1-4]", label((1047, 156, 1212, 197), "right"))
            or label((1031, 201, 1206, 236), "right") != "我的排名"):
        return None
    button = hero_button(frame, rows, layout, domination=True)
    if button:
        return "N74章节入口", button[1]


def _n74_selected(s, folder, layout, switches):
    selected = season_tab_selected(s.frame, folder, layout, s.rows)
    if (selected is None and not switches and layout.is_standard_16_9
            and season_label(s.rows, frame=s.frame)):
        # Legacy N74 may already be open with the top rail obscured. Never
        # use a label crop to authorize actions after switching tabs.
        roi = layout.bounds_ltrb_to_canvas((310, 637, 398, 709), "center", v_anchor="bottom")
        if screen.match(s.frame, folder, "selected", roi, .93, fixed_centers=True):
            return True
    return selected


def open_from_home(s):
    rows = getattr(s, "rows", [])
    layout = action_layout(getattr(s, "frame", None))
    if layout is None:
        return False
    # Neighbouring tabs justify waiting, never a tap.
    if (not season_label(rows, frame=s.frame)
            and (season_tab_text(rows, layout) not in ("", "赛赛事", "赛季事") or not neighbor_tabs(rows, layout))):
        return False
    home = navigation_template(getattr(s, "bundle_root", s.root))
    folder = s.images / "navigation/home/season"
    unconfirmed = switches = 0
    previous = wallet = None
    sent = set()
    clocks = []
    for attempt in range(16):
        if unconfirmed >= 8:
            break
        if attempt:
            s.read(0.42)
        require(action_layout(s.frame) == layout, "赛季入口画面尺寸变化")
        unconfirmed += 1
        reason = guard_reason(s.frame, s.rows)
        if reason:
            previous = None
            tick = None
            if (reason == "forbidden_purchase_no_safe_dismiss" and "N74赛事卡" not in sent
                    and layout.is_standard_16_9 and _n74_selected(s, folder, layout, switches)):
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
        if not season_label(s.rows, frame=s.frame) or route(s.frame, s.rows, "main", home) not in (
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
        selected = _n74_selected(s, folder, layout, switches)
        if selected is True:
            unconfirmed = 0
            action = panel(s.rows, s.frame)
        elif selected is False and switches < 2:
            action = "切换赛季赛事", season_tab_point(s.rows, layout)
        if not action or action != previous or action[0] in sent:
            previous = action
            continue
        key, point = action
        s.save()
        s.tap(*point, key)
        if key == "切换赛季赛事":
            switches += 1
        else:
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
    detail = "（season_tab_unconfirmed）" if unconfirmed else ""
    raise RuntimeError("主页未连续确认 N VISION 74 称霸模式，请核对赛季赛事" + detail)
