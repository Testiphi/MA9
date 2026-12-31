"""Independent checks for ended multiplayer cards and free-start badges."""
from pathlib import Path
import re

from ..currency_guard import has_blue_token_pixels
from ..daily_event_screen import _scaled_template
from ..screen_evidence import compact, confidence, only
from ..viewport import capture_overlay
from .menu_evidence import _button_face, button_risk, navigation_modal


_OTHER_PAGE = re.compile("每日赛事|赛季赛事|传奇通行证|商店|限时商品|通行证奖励|赛季奖励|[DCBAS]级杯|生涯|俱乐部赛事")
_LEAGUES = {"精英", "大师", "新秀", "职业"}
_SHIELDS = _LEAGUES | {"菜鸟", "青铜", "白银", "黄金", "白金", "传奇"}


def _mp_column(words, ended):
    """Require a league or rated shield in the same column as the ended banner."""
    column = {w.text for w in words if abs(w.x - ended.x) <= 120}
    shields = {text.removesuffix("联赛") for text in column} & _SHIELDS
    league = any(text.endswith("联赛") for text in column) and not shields.isdisjoint(_LEAGUES)
    return league or bool(shields and any(re.fullmatch(r"[1-9]\d{3,4}", text) for text in column))


def _card_face_risk(obs, layout, point):
    """Bound the entire contact, including a measured button extending past the title."""
    x, y = point
    dx, dy = round(layout.active_width * .11), round(layout.canvas_height * .055)
    l, t, r, b = x-dx, y-dy, x+dx, y+dy
    if face := _button_face(obs.frame, x, y):
        u, v, w, h = face
        l, t, r, b = min(l, u), min(t, v), max(r, u+w), max(b, v+h)
    rect = l, t, r-l, b-t
    # Explicit XYWH avoids the compact size cap and runs token_icon on the union.
    return (button_risk(obs, point, button_rect=rect)
            or has_blue_token_pixels(obs.frame, rect, step_x=2, step_y=2, min_hits=4)[0]
            or any(re.search(r"\d|[¥￥$€£]", w.text) for w in obs.evidence.region((l, t, r, b), 0)))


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
    tab_top = layout.y_to_canvas(595, "bottom")
    if (home._active_home_tab(obs.frame) != "home.multiplayer"
            or any(w.y <= tab_top and _OTHER_PAGE.search(w.text) for w in obs.evidence.words)
            or re.search("车辆选择|选择参与此赛事的车辆|TOUCHDRIVE|比赛结果|比赛奖励|结算|确定|取消", obs.text)
            or obs.once(navigation_modal) or assess_risk(obs.rows, obs.frame).level != Risk.CLEAR
            or obs.once(home._popup) or obs.once(home._result).confirmed or mp.garage(obs)):
        return None
    duel = any(w.text == "对决" and any(v.text.startswith("赛区") and abs(v.x - w.x) <= 140 for v in words)
               for w in words)
    if not (duel or mp.duel_controls(obs) or any(_mp_column(words, e) for e in ended)):
        return None
    titles = layout.bounds_ltrb_to_canvas((60, 380, 1220, 500), "stretch", v_anchor="center")
    bottom = layout.y_to_canvas(605, "bottom")
    radius = round(layout.active_width * .12)
    cards = {mp.CLASSIC: "closed"}
    for event in mp.Event:
        rot = mp._rotating_card(obs, event)
        # With no World title locate_entry lacks its left anchor. Require the Trial's own live clock.
        if rot is None and event is mp.Event.TRIAL:
            trial = only(w for w in obs.evidence.region(titles, .90) if w.text == "试驾系列赛")
            if (trial and not mp.card_unavailable(obs.rows, trial.x, frame=obs.frame)
                    and _countdown((w.text, *w.point) for w in words if w.score >= .90
                                   and abs(w.x - trial.x) <= 45 and trial.y - w.y >= 300)):
                rot = Control(trial.text, trial.point, (160, 40))
        cards[event.value] = "closed"
        if not isinstance(rot, Control) or any(
                w.y <= bottom and abs(w.x - rot.point[0]) <= radius and mp._CLOSED.search(w.text)
                for w in obs.evidence.words):
            continue
        if _card_face_risk(obs, layout, rot.point):
            return None
        cards[event.value] = rot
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
