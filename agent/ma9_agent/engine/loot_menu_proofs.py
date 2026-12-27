"""Local proofs for two passive labels. They cannot authorize a start or change balances."""
from __future__ import annotations

import re

from .. import daily_event_screen as screen
from ..ocr_regions import verified_lines
from ..popup_vision import is_modal_top_bar_dimmed
from ..screen_evidence import compact, confidence, only
from ..screen_risk import dialog_conflict, event_menu_warning, price_near
from ..viewport import action_layout, capture_overlay
from ..vision import AmbiguousTemplate
from .evidence import Risk, assess_risk
from .gallery_ticket import _timer
from .purse import balance_of


def _covered(frame, l, t, r, b):
    box = capture_overlay(frame)
    return bool(box and l < box[2] and t < box[3] and r > box[0] and b > box[1])


def ticket_pictogram(obs, directory, point):
    """Only the image of the tilted ticket beside a live timer can explain a weak '$0'."""
    import cv2

    frame, rows = obs.frame, obs.rows
    if (not point or not obs.complete or obs.ocr_reused or obs.reused_from is not None
            or dialog_conflict(rows, frame) or event_menu_warning(frame, rows)):
        return None
    mark = only(r for r in rows if compact(r.get("text")) == "$0")
    if (not mark or not 0 < confidence(mark) < .70 or len(mark.get("box") or ()) != 4
            or price_near(rows, mark, frame=frame)
            or assess_risk(rows, frame, explained=(mark,)).level != Risk.CLEAR):
        return None
    clock = _timer(frame, rows, mark["box"])
    if not clock:
        return None
    x, y, w, h = clock
    if abs(point[0]-x-.66*w) > .32*h or not 2.1*h < point[1]-y < 4.3*h:
        return None
    area = x+w-h//2, y-h//2, x+w+2*h, y+h+h//2
    if _covered(frame, *area):
        return None
    try:
        peaks = [screen.template_peak(frame, directory, key, area, smooth=True, unique_above=.85)
                 for key in ("promo_loot_zero", "promo_free_ticket")]
    except AmbiguousTemplate:
        return None
    badge, icon = peaks
    if (not badge or not icon or badge.box != icon.box or badge.score < .92 or icon.score < .88
            or not screen._single_zero(frame, badge)):
        return None
    l, t, width, height = badge.box
    a, b, rw, rh = mark["box"]
    if (not l <= a < l+width*.4 or a+rw > l+width or not t-2 <= b <= t+height*.25
            or b+rh > t+height+2 or not .55*width <= rw <= width):
        return None
    # Compare only the icon, excluding the numeral. A price string alone cannot pass.
    end = round(.58*width)
    patch = frame[t:t+height, l:l+end, :3].min(axis=2)
    for key in ("promo_loot_zero", "promo_free_ticket"):
        ref = cv2.resize(screen._template(directory, key), (width, height))[:, :end, :3].min(axis=2)
        if cv2.matchTemplate(patch, ref, cv2.TM_CCOEFF_NORMED)[0, 0] < .92:
            return None
    return mark


def passive_pass_note(obs, wallet, read_line):
    """Recover split OCR only in the zero-cost hub beside a verified personal best and Race button."""
    frame, rows = obs.frame, obs.rows
    layout = action_layout(frame)
    if (not layout or not balance_of(wallet) or not callable(read_line) or not obs.complete
            or obs.ocr_reused or obs.reused_from is not None or is_modal_top_bar_dimmed(frame, bgr=True)
            or event_menu_warning(frame, rows) or dialog_conflict(rows, frame)
            or not obs.word("每日车辆战利品", (20, 60, 680, 215), anchor="stretch")
            or not obs.word("单人奖励", (570, 140, 1250, 265), anchor="right")
            or not obs.word("俱乐部奖励", (570, 140, 1250, 265), anchor="right")
            or not obs.word({"最佳用时纪录", "最佳用时记录"}, (20, 582, 310, 688), v_anchor="bottom")):
        return None
    note = only(r for r in rows if compact(r.get("text")).startswith("在活动期间购买"))
    tail = only(r for r in rows if compact(r.get("text")) == "即可自动领取")
    sub = only(r for r in rows if "匹配的所有条件" in compact(r.get("text")))
    if (not all(r and confidence(r) >= .90 and len(r.get("box") or ()) == 4 for r in (note, tail, sub))
            or not re.fullmatch("在活动期间购买(?:至尊(?:通(?:行证?)?)?)?,?[民目]?", compact(note["text"]))
            or assess_risk(rows, frame, explained=(note,)).level != Risk.CLEAR):
        return None
    x, y, w, h = note["box"]
    a, b, u, v = tail["box"]
    i, j, m, n = sub["box"]
    if (not layout.active_left+150 < x < a < a+u < layout.active_left+layout.active_width*.62
            or not layout.canvas_height-110 < b < j < layout.canvas_height-12
            or abs(b-y) > 8 or not 14 <= v <= 36 or abs(a-x-w) > 5*v or abs(i-x) > 1.5*v
            or not 120 <= m <= 280 or not 14 <= n <= 42 or _covered(frame, x, min(y,b), a+u, j+n)):
        return None
    if any(r is not note and len(r.get("box") or ()) == 4 and
           x < r["box"][0] < a and abs(r["box"][1]-y) < .5*h and
           not re.fullmatch(r"[至尊通行证,]+", compact(r.get("text"))) for r in rows):
        return None
    # A clipped first character on the second line is recovered only by reading the full panel.
    if i > x:
        m += i-x
        i = x
    top = verified_lines(lambda roi: read_line(frame, roi), [(x,b,a+u-x,v), (x,b+1,a+u-x,v-2)])
    bottom = verified_lines(lambda roi: read_line(frame, roi), [
        (i+1, j+round(n*.16), m-2, round(n*.68)), (i, j+round(n*.1), m, round(n*.75))])
    if (top and bottom and all(compact(t) == "在活动期间购买至尊通行证,即可自动领取" for t in top)
            and all(compact(t).rstrip("。.") == "与你车辆匹配的所有条件" for t in bottom)):
        return note
    return None
