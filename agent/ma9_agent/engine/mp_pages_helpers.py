"""Independent checks for ended multiplayer cards and free-start badges."""
from pathlib import Path
import re

from ..currency_guard import has_blue_token_pixels
from ..daily_event_screen import _scaled_template
from ..screen_evidence import compact, confidence, only
from ..viewport import capture_overlay
from .menu_evidence import navigation_modal


def _ended_hub(obs, layout):
    """A season reward replaces the title. Never turn its claim button into a series entry."""
    from ..mp_hub import _countdown
    from . import common_pages as home, mp_pages as mp
    from .evidence import Control, PageRead, Risk, assess_risk

    if not obs.complete or "世界系列赛" in obs.text:
        return None
    band = layout.bounds_ltrb_to_canvas((60, 60, 1220, 590), "stretch", v_anchor="center")
    words = tuple(obs.evidence.region(band, .85))
    ended = [w for w in words if re.search("赛事结束|奖励已就绪", w.text)]
    if not ended:
        return None
    active = home._active_home_tab(obs.frame)
    # The Android export toast can cover the labels but leave the white tab tops exposed.
    if active is None and any(w.score >= .90 and w.text.startswith("已保存到下载/MA9/")
                              and w.y > layout.canvas_height - 85 for w in obs.evidence.words):
        active = home._active_home_tab(obs.frame, exposed_height=7)
    if (active != "home.multiplayer"
            or re.search("车辆选择|选择参与此赛事的车辆|TOUCHDRIVE|比赛结果|比赛奖励|结算|确定|取消", obs.text)
            or obs.once(navigation_modal) or assess_risk(obs.rows, obs.frame).level != Risk.CLEAR
            or obs.once(home._popup) or obs.once(home._result).confirmed or mp.garage(obs)):
        return None
    badge = any(re.search("菜鸟|青铜|白银|黄金|白金|传奇|精英|大师|新秀|职业|联赛", w.text)
                and any(w is not e and abs(w.x - e.x) <= 140 for e in ended) for w in words)
    duel = any(w.text == "对决" and any(v.text.startswith("赛区") and abs(v.x - w.x) <= 140 for v in words)
               for w in words)
    cards = {mp.CLASSIC: "closed"}
    for event in mp.Event:
        rot = mp._rotating_card(obs, event)
        # With no World title locate_entry lacks its left anchor. Require the Trial's own live clock.
        if rot is None and event is mp.Event.TRIAL:
            trial = only(w for w in words if w.text == "试驾系列赛" and w.score >= .90)
            if (trial and not mp.card_unavailable(obs.rows, trial.x, frame=obs.frame)
                    and _countdown((w.text, *w.point) for w in words if w.score >= .90
                                   and abs(w.x - trial.x) <= 45 and trial.y - w.y >= 300)):
                rot = Control(trial.text, trial.point, (160, 40))
        cards[event.value] = rot if isinstance(rot, Control) else "closed"
    if not (badge or duel or mp.duel_controls(obs) or any(isinstance(c, Control) for c in cards.values())):
        return None
    cards["试驾系列赛"] = cards[mp.Event.TRIAL.value]
    closed = tuple(name for name, card in cards.items() if card == "closed")
    controls = home._home_tab_controls(obs, exclude=("多人",))
    controls.update({k: c for k, c in cards.items() if isinstance(c, Control)})
    return PageRead(("赛事结束", ended[0].point[0] // 12, True), dict(mp._mp_wallet(obs), closed=closed), controls)


def _zero_digit(frame, images: Path, peak) -> bool:
    """Check the digit at the scale and offset of the badge. Its ticket icon alone is ambiguous."""
    import cv2

    x, y, width, height = peak.box
    template = _scaled_template(images / "daily_loot", "start_zero", peak.scale)
    left = round(width * .66)
    digit = frame[y:y + height, x + left:x + width]
    expected = template[:, left:]
    if digit.shape != expected.shape or not digit.size:
        return False
    gray = cv2.cvtColor(digit, cv2.COLOR_BGR2GRAY)
    model = cv2.cvtColor(expected, cv2.COLOR_BGR2GRAY)
    # A zero has one enclosed counter. Bright sweeps and missing ink must wait for a new frame.
    if gray.std() < 26 or cv2.matchTemplate(gray, model, cv2.TM_CCOEFF_NORMED).item() < .89:
        return False
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    contours, links = cv2.findContours(ink, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    holes = [c for i, c in enumerate(contours) if links[0, i, 3] >= 0 and cv2.contourArea(c) > ink.size*.035]
    return len(holes) == 1 and cv2.matchTemplate(digit, expected, cv2.TM_CCOEFF_NORMED).item() >= .89


def _zero_fields(frame, peak, read_line):
    """Independently read the label and ticket digit, using the measured badge scale."""
    x, y, w, h = peak.box
    label = (x-round(.94*w), y+round(.12*h), round(.94*w), round(.72*h))
    number = (x+round(.66*w), y+round(.20*h), round(.32*w), round(.51*h))
    if not read_line:
        return True  # Reader-less catalogs describe clean offline reference images only.
    word = only(read_line(frame, label) or ())
    if not word or confidence(word) < .90 or compact(word.get("text")) != "开始":
        return False
    try:
        digit = only(read_line(frame, number, model="english_v4") or ())
    except TypeError:
        digit = only(read_line(frame, number) or ())
    return bool(digit and compact(digit.get("text")) == "0" and confidence(digit) >= .85
                and tuple(digit.get("box") or ()) == number and tuple(word.get("box") or ()) == label)


def _zero_safe(obs, peak):
    if obs.once(navigation_modal):
        return False
    x, y, w, h = peak.box
    left, top = x-round(1.8*w), y-round(.25*h)
    right, bottom = x+round(1.85*w), y+round(1.25*h)
    if (box := capture_overlay(obs.frame)) and box[0] < right and box[2] > left and box[1] < bottom and box[3] > top:
        return False
    if any(re.search(r"[1-9¥￥$€£]|广告|支付|消耗|购买|蓝币", word.text)
           for word in obs.evidence.region((left, top, right, bottom), 0)):
        return False
    return not has_blue_token_pixels(obs.frame, (left, top, right-left, bottom-top),
                                     step_x=3, step_y=3, min_hits=5)[0]
