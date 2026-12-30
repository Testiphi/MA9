"""Read an event-ticket dialog without sending input or granting a payment.

Only a verified full-refill offer can carry a left-hand location. A caller
must obtain separate permission before spending. The right side is read-only.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
import unicodedata
from typing import Literal, Mapping

from .event_ticket_panel_visual import (
    blue_price, free_text, left_ink, meter_badge, pass_tile, ribbon, right_style, ticket_header,
)
from .ocr_regions import verified_lines
from .screen_evidence import Evidence, compact, confidence, only
from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND, spend_text, store_grid

Point = tuple[int, int]


@dataclass(frozen=True)
class TicketPanel:
    tickets: int | None = None
    left: Literal["paid", "free_full", "unknown"] = "unknown"
    price: int | None = None
    left_point: Point | None = None
    right: Literal["free_one", "ad", "ad_disabled", "unknown"] = "unknown"
    right_point: Point | None = None
    close_point: Point | None = None
    free_full_remaining: int | None = None
    free_single_remaining: int | None = None


_VETO = re.compile(
    r"油量|油箱|燃油|补油|满油|加油|燃料|资格赛|通行证|买票|购买|充值|支付|订阅|付费|售价|续费|兑换|出售|"
    r"账号|隐私|登录|密码|授权|重试|连接失败|升级|解锁|放弃|二次验证|不足|领取奖励|看视频|"
    r"再抽|开包|同意|允许|选购|扣款|刷新|现金|回收|赠送|折扣|限购|补满油|"
    r"FUEL|PASS|CASH|PAY|SALE|SHOP|STORE|USD|EUR|CNY|JPY|REFRESH|ACCEPT|ALLOW|UPGRADE|UNLOCK"
)
_METER = re.compile(r"([0-9]|10)/10")
_TIMER = re.compile(r"(?:([0-9]{1,2})分)?([0-9]{1,2})秒")
_NEXT = re.compile(r"下次免费补充:?(?:[0-9]{1,2}小时)?(?:[0-9]{1,2}分)?(?:[0-9]{1,2}秒)?")
_CAP = re.compile(r"剩余:?([0-9]{1,3})/([1-9][0-9]{0,2})\??")
_BLUE = frozenset({"A", "Á", "▲", "△"})


def _pass_rows(frame, ev, panel):
    """Only a separate, unambiguous center tile can explain its own two purchase words."""
    words = tuple(ev.region(panel.box(-197, 62, 197, 194), 0))
    title = only(w for w in words if w.text == "每日免费补充" and w.score >= .94
                 and w.inside(panel.box(-12, 73, 12, 101)))
    if not title or not pass_tile(frame, panel):
        return ()
    body = sorted((w for w in words if w != title), key=lambda w: w.y)
    if [w.text for w in body] != ["购买", "传奇通行证"]:
        return ()
    buy, item = body
    if (min(buy.score, item.score) < .93 or not buy.inside(panel.box(-74, 116, -45, 145))
            or not item.inside(panel.box(-37, 146, -7, 174))
            or abs((buy.x-buy.width/2)-(item.x-item.width/2)) > 12*panel.scale
            or any(w.x-w.width/2 < panel.cx-185*panel.scale or w.x+w.width/2 > panel.cx+185*panel.scale
                   or w.height > 44*panel.scale for w in body)):
        return ()
    return buy, item


def _inspect(frame, rows, images, *, notice=False):
    """Never hide split, weak, misplaced or secondary spending cues."""
    rows = tuple(rows or ())
    if not rows or any(not isinstance(r, Mapping) for r in rows):
        return None
    ev = Evidence.for_frame(rows, frame)
    if len(ev.words) != len(rows) or ev.all_text.count("补充票券") != 1:
        return None
    head = ticket_header(frame, ev, images)
    if not head or store_grid(rows, frame=frame):
        return None
    three = not notice and ribbon(frame, head, -1, three=True) is not None
    inert = _pass_rows(frame, ev, head) if three else ()
    ad = [w for w in ev.words if w.text == "观看广告"]
    offset = 376 if three else 177
    if ad and (notice or len(ad) != 1 or not ad[0].inside(head.box(offset-45, 104, offset+45, 185))):
        return None
    rest = [row for row, word in zip(rows, ev.words) if word not in inert and word not in ad]
    cues = "".join(compact(row.get("text")).upper() for row in rest) + "|" + spend_text(rest, frame=frame)
    if CRITICAL.search(cues) or PRICE_OR_CONFIRMATION.search(cues) or _VETO.search(cues):
        return None
    if any(re.search(r"金币|红币|钻石|人民币|抵扣|[+✚]", w.text)
           for w in ev.region(head.box(-565, -218, 565, 218), 0)):
        return None
    if SPEND.search(cues):
        return None
    return ev, head, three


def _center(ev, panel, pattern, bounds, minimum=.90):
    word = only(ev.region(panel.box(*bounds), 0))
    return word if word and word.score >= minimum and re.fullmatch(pattern, word.text) else None


def _meter(frame, ev, panel):
    words = tuple(ev.region(panel.box(-560, -65, 560, 4), 0))
    # The white ticket emblem is verified separately before any offer.
    words = tuple(w for w in words if not (
        w.text in _BLUE and w.inside(panel.box(-54, -46, -25, -14))
        and max(w.width, w.height) <= 54*panel.scale or meter_badge(frame, panel, w)))
    if not words:
        return None, True
    word = only(words)
    if not word or not word.inside(panel.box(0, -54, 115, -10)):
        return None, False
    match = _METER.fullmatch(word.text)
    if not match or (match[1] == "10" and word.score < .92):
        return None, False
    return (int(match[1]) if word.score >= .92 else None), True


def _prompt(word, panel, reader):
    expected = "你想立即补满吗?"
    if word.text == expected:
        return True
    # A lost character may request two complete local reads, never admit
    # a substitute question, extra text or a guessed reading.
    if (not callable(reader) or word.text not in {expected[:i]+expected[i+1:] for i in range(len(expected))}
            or abs(word.x-panel.cx+126*panel.scale) > 12*panel.scale):
        return False
    fields = []
    for w, h in ((173, 30), (172, 35)):
        width, height = round(w*panel.scale), round(h*panel.scale)
        fields.append((round(panel.cx-126*panel.scale-width/2),
                       round(panel.cy+36*panel.scale-height/2), width, height))
    return verified_lines(reader, fields) == (expected, expected)


def _body(frame, ev, panel, reader=None):
    """Confirm the live ticket countdown independently of either offer."""
    import cv2

    if not panel.meter(frame) or panel.covered(frame, -563, -137, 563, 58):
        return None
    wait = _center(ev, panel, "补充等待时间", (-231, -133, -21, -68))
    timer = _center(ev, panel, _TIMER, (-21, -133, 224, -68))
    if not wait or not timer or abs(wait.y-timer.y) > 7*panel.scale:
        return None
    clock = _TIMER.fullmatch(timer.text)
    if int(clock[2]) >= 60 or int(clock[1] or 0) >= 60:
        return None
    strip = panel.patch(frame, -14, -114, 182, -80)
    pink = cv2.inRange(strip, (20, 0, 179), (154, 83, 255))
    if cv2.countNonZero(pink) < .48*pink.size:
        return None
    question = only(w for w in ev.region(panel.box(-220, 13, 102, 58), .85) if _prompt(w, panel, reader))
    prompt = tuple(ev.region(panel.box(-560, 4, 560, 62), 0))
    if not question or len(prompt) > 2 or any(
            w != question and not (_NEXT.fullmatch(w.text) and w.x > question.x+120*panel.scale)
            for w in prompt):
        return None
    if any(w not in (wait, timer) for w in ev.region(panel.box(-560, -137, 560, -65), 0)):
        return None
    return int(clock[1] or 0)*60+int(clock[2])


def _slot(frame, ev, panel, side, caption, three):
    slot = ribbon(frame, panel, side, three=three)
    if not slot:
        return None
    left, top, right, _ = slot.bounds
    label = only(ev.region((left, top, right, top+slot.height), 0))
    if (not label or label.text != caption or label.score < .92
            or label.x-label.width/2 < left or label.x+label.width/2 > right or label.height > 1.4*slot.height
            or abs(label.x-slot.center[0]) > 9*slot.scale
            or abs(label.y-top-slot.height/2) > 5*slot.scale):
        return None
    return slot, label


def _body_words(ev, slot):
    l, t, r, b = slot.bounds
    words = tuple(ev.region((l, t+slot.height, r, b), 0))
    if any(w.x-w.width/2 < l or w.x+w.width/2 > r or w.y-w.height/2 < t+slot.height
           or w.y+w.height/2 > b or abs(w.y-slot.center[1]) > 7*slot.scale for w in words):
        return ()
    return words


def _own_side(ev, panel, slot, known):
    """No unexplained label, amount, CTA or text crossing into this slot."""
    l, t, r, b = panel.box(-564, 62, 0, 217)
    r = min(r, slot.bounds[2]+round(6*slot.scale))
    for w in ev.words:
        if w in known or w.y+w.height/2 <= t or w.y-w.height/2 >= b:
            continue
        if w.x+w.width/2 > l and w.x-w.width/2 < r:
            return False
    return True


def _line(reader, roi, expected):
    line = only(reader(roi) or ())
    return bool(line and tuple(line.get("box") or ()) == roi and confidence(line) >= .97
                and compact(line.get("text")) == expected)


def _left(frame, ev, panel, result, reader, seconds, three):
    found = _slot(frame, ev, panel, -1, "所有票券", three)
    if (not found or ev.all_text.count("所有票券") != 1 or not callable(reader) or result.tickets == 10
            or panel.covered(frame, -563, 60, -197 if three else 0, 218)):
        return result
    slot, label = found
    words = _body_words(ev, slot)
    text = only(w for w in words if w.text not in _BLUE and not (
        len(w.text) == 1 and w.score < .50 and unicodedata.category(w.text) == "So"))
    if (not text or text.score < .90 or len(words) > 2
            or not _own_side(ev, panel, slot, (label, *words))):
        return result
    pieces = left_ink(frame, slot)
    if not pieces or not _line(reader, slot.roi(100, 28, caption=True), "所有票券"):
        return result
    # Both crops include the entire offer, including any symbol to the left.
    reads = verified_lines(reader, (slot.roi(134, 38), slot.roi(142, 40)))
    if not reads:
        return result
    free = re.fullmatch(r"免费补充([12])", text.text)
    if free:
        if (len(words) == 1 and abs(text.x-slot.center[0]) <= 8*slot.scale
                and reads == (text.text, text.text) and free_text(slot, pieces)
                and (text.score >= .96 or _line(reader, slot.roi(136, 40), text.text))):
            return replace(result, left="free_full", left_point=slot.center, free_full_remaining=int(free[1]))
        return result
    match = re.fullmatch(r"([AÁ▲△]?)([1-9][0-9]?)", text.text)
    if not match or text.score < .96 or seconds < 12 or reads != (match[2], match[2]):
        return result
    price = int(match[2])
    if not 5 <= price <= 50 or price % 5:
        return result
    icon = blue_price(frame, panel, slot, pieces, match[2])
    if not icon or (match[1] and len(words) != 1):
        return result
    if any(w != text and max(abs(w.x-icon[0]), abs(w.y-icon[1])) > 6*slot.scale for w in words):
        return result
    digits = pieces[1:]
    center = (digits[0][0]+digits[-1][0]+digits[-1][2])/2
    # A detector can include the token in a digits-only word. Its box must
    # cover the entire verified emblem and every digit to use the group center.
    grouped = (len(words) == 1 and text.x-text.width/2 <= pieces[0][0]+2*slot.scale
               and text.x+text.width/2 >= digits[-1][0]+digits[-1][2]-2*slot.scale)
    expected = slot.center[0] if grouped else center
    if abs(text.x-expected) > 9*slot.scale:
        return result
    return replace(result, left="paid", left_point=slot.center, price=price)


def _right(frame, ev, panel, result, three):
    """Read the optional single-ticket alternative without exposing a target."""
    found = _slot(frame, ev, panel, 1, "1张票券", three)
    if not found or panel.covered(frame, 0, 62, 563, 218):
        return result
    slot, _ = found
    words = _body_words(ev, slot)
    word = only(w for w in words if w.text in ("免费", "观看广告"))
    if (not word or word.text not in ("免费", "观看广告") or word.score < .92
            or abs(word.x-slot.center[0]) > 18*slot.scale):
        return result
    style = right_style(frame, slot, word.text == "观看广告")
    if len(words) > 1 and (len(words) != 2 or style not in {"ad", "ad_disabled"} or any(
            len(w.text) != 1 or w.score >= .5 or w.text.isdigit()
            or abs(w.x-slot.center[0]+51*slot.scale) > 7*slot.scale
            for w in words if w != word)):
        return result
    tail = tuple(ev.region(panel.box(0, 186, 563, 218), 0))
    count = None
    if tail:
        value = only(tail)
        m = value and _CAP.fullmatch(value.text)
        if (style != "free_one" or not m or value.score < .90 or int(m[1]) > int(m[2])
                or not value.inside(panel.box(180, 186, 350, 216))):
            return result
        count = int(m[1])
    return replace(result, right=style, free_single_remaining=count)


def _pass_header(frame, rows, reader, images):
    """An independent daily benefit, never the ordinary purchase/ticket prompt."""
    from pathlib import Path

    from .event_ticket_panel_visual import Header, _mark
    from .popup_recognition import PopupObservation
    from .popup_vision import white_crosses
    from .viewport import action_layout

    ev, layout = Evidence.for_frame(rows, frame), action_layout(frame)
    popup = PopupObservation(frame, rows)
    title = only(w for w in ev.words if w.text in {"每日免费补充", "通行证免费补充"})
    if (not title or title.score < .97 or not callable(reader) or not layout
            or "补充票券" in ev.all_text or not popup.dimmed or popup.purchase_visual
            or store_grid(rows, frame=frame) or _VETO.search(ev.all_text.replace(title.text, "", 1))):
        return None
    h = frame.shape[0]
    cross = only(white_crosses(frame[:h//2, layout.active_left:layout.active_right]))
    if not cross:
        return None
    x, y, width, height = cross
    x, y = x+layout.active_left+width//2, y+height//2
    scale = (x-title.x)/568
    if (not .85 <= scale <= 1.38 or abs(y-title.y) > 12*scale
            or abs(h/2-y-179*scale) > 15*scale):
        return None
    images = images or Path(__file__).resolve().parents[2] / "assets/resource/image"
    icon = _mark(frame, images, "refill_close", (x-52, y-52, x+53, y+53),
                 (1., scale, round(scale, 2)), .98)
    if not icon or abs(icon.scale-scale) > .04 or max(abs(x-icon.center[0]), abs(y-icon.center[1])) > 5:
        return None
    panel = Header(round(icon.center[0]-520*icon.scale), round(icon.center[1]+179*icon.scale),
                   icon.scale, icon.center, images)
    l, t, r, b = panel.box(-563, -217, 563, 218)
    if (l < layout.active_left or r > layout.active_right or t < 0 or b > h
            or abs(panel.cy-h/2) > 15*scale or any(
                w != title and not (w.text in {"X", "×", "✕"} and abs(w.x-x) < 12*scale)
                for w in ev.region(panel.box(-563, -217, 563, -137), 0))):
        return None
    for pad in (130, 140):
        x0, y0, x1, y1 = panel.box(-48-pad, -205, -48+pad, -147)
        if not _line(reader, (x0, y0, x1-x0, y1-y0), title.text):
            return None
    return ev, panel, False


def _pass_full(frame, rows, ev, panel, result, reader, three):
    """Only one full-ticket plate with a literal free label. No numeric or advertising tile."""
    from .engine.pass_free_refill import clear_panel, pure_button

    if three or not reader or result.tickets is None or result.tickets >= 10:
        return None
    found = _slot(frame, ev, panel, -1, "所有票券", False)
    if not found:
        return None
    slot, caption = found
    word = only(_body_words(ev, slot))
    if (not word or word.text != "免费" or word.score < .97 or not left_ink(frame, slot)
            or not _own_side(ev, panel, slot, (caption, word))
            or any(w not in (caption, word) for w in ev.region(panel.box(-563, 62, 563, 218), 0))):
        return None
    if (not pure_button(frame, rows, slot.center, allow_pass_free_refill=True)
            or not clear_panel(frame, panel.box(-563, -217, 563, 218),
                               panel.box(-563, 100, 563, 216), slot.center)
            or not _line(reader, slot.roi(100, 28, caption=True), "所有票券")
            or not all(_line(reader, slot.roi(w, h), "免费") for w, h in ((134, 38), (142, 40)))):
        return None
    return replace(result, left="free_full", left_point=slot.center)


def read_ticket_panel(frame, rows, read_line=None, *, images=None,
                      allow_pass_free_refill=False) -> TicketPanel | None:
    """Read one normalized capture. A left point requires independent, local line evidence.

    The images directory contains daily_events. The line reader accepts a
    canvas xywh crop and must return OCR rows in that same geometry.
    A missing balance or meter value is not a price or an authorization.
    """
    if allow_pass_free_refill is True:
        rows = tuple(rows or ())
        proof = _pass_header(frame, rows, read_line, images)
    else:
        proof = _inspect(frame, rows, images)
    if not proof:
        return None
    ev, panel, three = proof
    if "票券已满" in ev.all_text:
        return None
    tickets, unambiguous = _meter(frame, ev, panel)
    result = TicketPanel(tickets=tickets, close_point=panel.close)

    def lines(roi):
        values = read_line(roi)
        if not isinstance(values, (list, tuple)) or len(values) != 1 or not isinstance(values[0], Mapping):
            return ()
        return values if isinstance(values[0].get("box"), (tuple, list)) else ()

    reader = lines if callable(read_line) else None
    seconds = _body(frame, ev, panel, reader)
    if not unambiguous or seconds is None:
        return result
    if allow_pass_free_refill is True:
        return _pass_full(frame, rows, ev, panel, result, reader, three)
    result = _left(frame, ev, panel, result, reader, seconds, three)
    return _right(frame, ev, panel, result, three)


def read_full_notice(frame, rows, *, images=None) -> Point | None:
    """The complete non-interactive full-ticket notice. Never a refill receipt for accounting."""
    proof = _inspect(frame, rows, images, notice=True)
    if not proof:
        return None
    ev, panel, _ = proof
    if panel.covered(frame, -565, -138, 565, 216) or not panel.meter(frame, full=True):
        return None
    meter = _center(ev, panel, "10/10", (-43, -134, 178, -40), .92)
    if not meter:
        return None
    body = tuple(ev.region(panel.box(-565, -138, 565, 217), 0))
    message = [w for w in body if w != meter]
    if not message or any(w.score < .83 or not w.inside(panel.box(-239, 14, 215, 123)) for w in message):
        return None
    text = "".join(w.text for w in sorted(message, key=lambda w: (w.y, w.x)))
    return panel.close if text == "太棒了!你的票券已满。比赛等你来战。开始比赛吧!" else None
