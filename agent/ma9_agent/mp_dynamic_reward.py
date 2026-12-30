"""Reobserve multiplayer milestone choice and confirmation on both hosts."""
from __future__ import annotations

from dataclasses import dataclass, replace
import re

import cv2
import numpy as np

from .car_thumb_cache import queue_reward_thumb
from .currency_guard import is_forbidden_purchase_visual
from .mp_control import click, stopping, touch_swipe
from .mp_reward_options import CatalogPicker, _key
from .popup_model import CommonPopupKind, PopupActionKind
from .screen_evidence import Evidence, compact, only
from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND, TRADE_CAPTION, risk_words, spend_text, store_grid
from .viewport import action_layout, full_frame_roi, layout_of_frame, snapshot_canvas, template_scales
from .vision import load_template, stable_control
from .mp_reward_strip import (Card, Carousel, Strip, measure_strip, quantity_proof,
                              red_ink, reward_kind, signature, trade_caption)


CHOICE = "settlement_dynamic_reward_pick_one"
_TITLE = "从这组奖励中选一个"
_DENY = re.compile("取消|另购|商店|立即|升级|升星|付费|抽取|再抽|领取|刷新|解锁|折扣|售价|兑换|确定|是否|购买")


def _green(patch):
    if not patch.size:
        return 0.
    b, g, r = cv2.split(patch[:, :, :3])
    return float(((b < 120) & (g > 180) & (r > 110)).mean())


def _trade_art(frame, center, cy, scales):
    """Small red caption above a hollow T. Different from the large prize-page T."""
    # Use separate connected components. A coloured price pill alone cannot pass.
    crop = frame[cy-14:cy+28, center-38:center+38, :3]
    if crop.shape != (42, 76, 3):
        return False
    # The unselected neighbours dim as soon as one card is enlarged.
    dimmed = cy <= layout_of_frame(frame).y_to_canvas(498, "center")
    mask = cv2.inRange(crop, (0,0,120 if dimmed else 171), (149,99,255))
    # Match the width of the caption template. The upper corners and the
    # card's own bottom border rim (crop rows 0..6, strictly above the pill at
    # y=8..21) can contain animated paint. Keep whole components, including
    # every mark on the amount line, so clipping cannot turn a price into a
    # hollow T.
    half = round(28 * max(scales))
    groups = sorted((g for g in cv2.connectedComponentsWithStats(mask)[2][1:].tolist()
                     if g[4] > 18
                     and g[1] + g[3] > round(6 * max(scales))
                     and (g[1] + g[3] > 14 or (g[0] < 38 + half and g[0] + g[2] > 38 - half))),
                    key=lambda g: g[1])
    if len(groups) != 2:
        return False
    a, b, w, h, n = groups[0]
    i, j, iw, ih, count = groups[1]
    if not any(abs(w-45*s) <= 3 and abs(h-12*s) <= 2.5
               and abs(iw-9*s) <= 1.7 and abs(ih-9*s) <= 1.7 for s in scales):
        return False
    if (abs(a+w/2-38) > 5 or abs(b+h/2-14) > 3 or not .75 < n/(w*h) < .99
            or abs(i+iw/2-31) > 4 or not 0 <= j-b-h <= 4 or not .54 <= count/(iw*ih) < .96):
        return False
    icon = cv2.resize(mask[j:j+ih,i:i+iw], (9,9), interpolation=cv2.INTER_NEAREST)
    return bool(icon[:2].mean() > 118 and icon[-2:].mean() > 130
                and np.any((icon[2:4,1:8] == 0).sum(axis=1) >= 4)
                and (icon[3:7,3:6] == 0).any())


def _question_art(frame, storage):
    if not storage:
        return False
    ref = load_template(storage.image_root, "navigation/loop/dynamic_question.png",
                        "54342c995cb165c0438c70a7ecf876a038198a0d233f7b2fdac7e81e6d035188")
    if ref is None:
        return False
    cy = frame.shape[0] // 2
    patch = frame[cy-183:cy-83, 484:796, 1]
    return any(cv2.matchTemplate(patch, cv2.resize(ref[:, :, 1], None, fx=s, fy=s),
                                 cv2.TM_CCOEFF_NORMED).max() >= .92 for s in template_scales(frame.shape[0]))


def _static_labels(frame, words, *, storage=None):
    layout = action_layout(frame)
    if not layout:
        return None
    rows = Evidence.for_frame(words, frame)
    text = rows.all_text
    if (sum(bool(compact(w.get("text"))) for w in words) != len(rows.words)
            or text.count("确认") != 1 or text.count("动态奖励") != 1
            or CRITICAL.search(text) or _DENY.search(text)
            or is_forbidden_purchase_visual(frame) or store_grid(words, frame=frame)):
        return None
    area = layout.bounds_ltrb_to_canvas
    title = rows.unique(area((40,65,253,155), "left", v_anchor="top"), {"动态奖励"}, .93)
    button = rows.unique(area((515,551,765,665), "center", v_anchor="bottom"), {"确认"}, .95)
    if not title or not button:
        return None
    question = area((453,171,826,275), "center", v_anchor="center")
    if not rows.unique(question, {_TITLE}, .93):
        # The detector may split a line into overlapping boxes. Require the
        # actual instruction in that same image, without a second OCR pass.
        if not any("从这组奖励" in w.text for w in rows.region(question, .85)):
            return None
        if not _question_art(frame, storage):
            return None
    return rows, button


@dataclass(frozen=True)
class Choice:
    """Transcript for the historic single-frame replay. Never used for input."""
    label: str
    quantity: int
    lit: bool


def _header_glint(frame, word):
    """A tiny, isolated weak OCR glyph inside the dimmed voucher diamond."""
    if (word.text!="€" or not 0 < word.score < .30 or max(word.width,word.height)>12
            or abs(word.x-509)>4 or abs(word.y-29)>4):
        return False
    b,g,r = cv2.split(frame[9:50,488:530].astype(np.int16))
    ink = ((r-b>22)&(g>28)).astype(np.uint8)
    pieces = cv2.connectedComponentsWithStats(ink)[2][1:].tolist()
    centered = [(w,h,n) for x,y,w,h,n in pieces if abs(x+w/2-21)<3 and abs(y+h/2-21)<3]
    return (len(centered)==2 and any(21<=w<=26 and abs(w-h)<=1 and .32<=n/(w*h)<=.55
                                    for w,h,n in centered)
            and any(4<=w<=9 and 3<=h<=8 and 8<=n<=40 for w,h,n in centered))


def _price_free(rows, words, allowed, frame):
    other = [r for r in words if not any(w in allowed for w in Evidence.for_frame([r],frame).words)]
    return (len(other)+len(allowed)==len(rows.words)
            and not PRICE_OR_CONFIRMATION.search(spend_text(other,frame=frame))
            and not PRICE_OR_CONFIRMATION.search(Evidence.for_frame(other,frame).all_text))


def _captions(frame, rows, strip, storage, selected=None):
    """Pair each caption with both its artwork and its hollow T. No OCR aliases."""
    marks = {}
    tags = set()
    for i,x in enumerate(strip.centers):
        dimmed = selected is not None and i != selected
        # Selection scales each card about its own centre, including the
        # conversion caption. Never borrow a mark from the neighbour.
        scale = strip.scale * (1.06 if selected == i else 1.)
        y = strip.y(136 if dimmed else (147 if selected == i else 141))
        if not red_ink(frame,x,y,strip.scale):
            continue
        if (not _trade_art(frame,x,y,[scale])
                or not trade_caption(frame,x,y,scale,storage,dimmed=dimmed)):
            return None
        marks[x] = y
        tag = only(w for w in rows.words if abs(w.x-x)<=10 and abs(w.y-y)<=4
                   and TRADE_CAPTION.fullmatch(w.text))
        if tag:
            tags.add(tag)
    return marks,tags


def _panel_controls(frame, words, storage, picked):
    """Validate the same control layout for a clean read or a read-only wait."""
    static = _static_labels(frame, words, storage=storage)
    if not static:
        return None
    rows, button = static
    strip = picked.strip if picked else measure_strip(frame)
    if not strip or frame.shape[1] != strip.width or abs(frame.shape[0]/2-strip.cy) > 1:
        return None
    selected = picked.selected if picked else None
    if picked and (type(selected) is not int or not 0 <= selected < len(strip.centers)
                   or len(picked.cards) != len(strip.centers)):
        return None
    x = strip.centers[selected if picked else 0]
    if _selected(frame, (x, strip.y(50)), button.point, strip.scale) is not bool(picked):
        return None
    proof = _captions(frame, rows, strip, storage, selected)
    if not proof:
        return None
    marks, tags = proof
    if picked and any((x in marks) != card.red for x, card in zip(strip.centers, picked.cards)):
        return None
    if not _price_free(rows, words, tags | {button}, frame):
        return None
    return rows, button, strip, marks


def wait_panel_glint(frame, words, popup, storage, *, picked=None):
    """Quarantine the entire observation. Never convert a price into a button."""
    if not popup or popup.reason not in ("unverified_spend","reward_spend_overlay"):
        return False
    risks = risk_words(words)
    if not risks or not set(risks) <= {"£","€"}:
        return False
    controls = _panel_controls(frame, words, storage, picked)
    if not controls:
        return False
    rows, _, _, marks = controls
    if not marks:
        return False
    flagged = [w for w in rows.words if SPEND.search(w.text)]
    if (len(flagged)!=len(risks) or len(flagged)>2 or len(set(risks))!=len(risks)
            or SPEND.search(re.sub("[€£]","",rows.all_text))):
        return False
    return all(_header_glint(frame,w) or (
        re.fullmatch("£[1-9][0-9]{0,2}",w.text) and 0<w.score<.85
        and any(abs(x-w.x)<=10 and 9<=w.y-y<=17 for x,y in marks.items()))
        for w in flagged)


@dataclass(frozen=True)
class Panel:
    strip: Strip
    cards: tuple[Card, ...]
    button: tuple[int,int]
    marks: tuple
    selected: int | None = None


def _trade_number(frame, rows, x, y, scale):
    # A label misread as 140, F40 or a price is not evidence for a maximum.
    w = only(w for w in rows.words if abs(w.x-x)<=10*scale and 8*scale<=w.y-y<=19*scale)
    if w and w.score>=.85 and re.fullmatch("T?[1-9][0-9]{0,3}",w.text):
        digits = w.text.lstrip("T")
        # Count the width of the white digit ink, not that of an OCR box
        # that sometimes includes the hollow T and variable padding.
        d = round(25*scale)
        patch = frame[y+round(8*scale):y+round(18*scale),x-d:x+d]
        cols = np.flatnonzero((patch.min(axis=2)>117).sum(axis=0)>=2)
        if cols.size and abs((cols[-1]-cols[0]+1)/scale-7*len(digits)) <= 3:
            return int(digits)
    return None


def read_panel(frame, words, det, storage, *, picked=None):
    """Measure this frame in canvas coordinates. Never tap a cropped end card."""
    if (not det or det.reason != CHOICE or det.kind != CommonPopupKind.SETTLEMENT_CONTINUE
            or det.action != PopupActionKind.CHECK_AND_CONFIRM or risk_words(words)
            or SPEND.search(spend_text(words, frame=frame))):
        return None
    controls = _panel_controls(frame, words, storage, picked)
    if not controls:
        return None
    rows, button, strip, marks = controls
    if det.target!=button.point or SPEND.search(rows.all_text):
        return None
    selected = picked.selected if picked else None
    cards = []
    for i,cx in enumerate(strip.centers):
        red = cx in marks
        y = marks.get(cx)
        kind = reward_kind(frame, cx, strip, rows, storage)
        if not kind or (picked and picked.cards[i].kind != kind):
            return None
        number = _trade_number(frame,rows,cx,y,strip.scale) if red else None
        model,count,maker = quantity_proof(frame,cx,strip,rows,storage,lit=i==selected,kind=kind)
        if picked and i==selected:
            old = picked.cards[i]
            if (model!=old.model or (old.identifying_maker and maker!=old.maker) or count!=old.quantity or
                    (old.red and (not number or old.amount!=number))):
                return None
        cards.append(Card(cx,model,count,red,number,signature(frame,cx,strip),maker,kind))
    return Panel(strip,tuple(cards),button.point,tuple(marks.items()),selected)


def cache_visible_rewards(frame, strip, cards, storage, picker):
    """Use the picker rules across the entire catalogue, independent of preferences."""
    try:
        if storage is None:
            return
        if not isinstance(picker, CatalogPicker):
            picker = CatalogPicker(storage.bundle_root, {})
        for card in cards:
            label = _key(card.model)
            if not label or not card.quantity:
                continue
            car_id = only(cid for cid in picker.titles if picker._matches(cid, label, card.maker))
            if car_id is None:
                continue
            # measure_strip fits the 155-unit bright body, centred 2.5 units
            # right of the tap point. End below the model, above the trade caption.
            left = card.x - round(75 * strip.scale)
            right = card.x + round(80 * strip.scale)
            top = strip.y(-75)
            box = (left, top, right - left, strip.y(136) - top)
            queue_reward_thumb(storage, car_id, card.kind, frame, box)
    except Exception:
        # An optional cache must never turn a verified choice into a fallback.
        pass


def _selected(frame, point, button, scale):
    """An enabled button needs a unique ticked frame around the exact chosen card."""
    x,y = point
    u,v = button
    patch = frame[v-21:v+21,u-96:u+96]
    if _green(patch) < .70:
        return False if patch.size and patch.mean() < 70 else None
    b,g,r = cv2.split(frame[:,:,:3])
    mask = ((b < 120) & (g > 170) & (r > 110)).astype(np.uint8)
    # Subpixel resampling can disconnect a one-pixel rim at the corners.
    # Fit the box on a closed mask, but prove all four sides and the tick
    # against the original pixels. Interior card art is not part of the rim.
    joined = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    edges = [rect for rect in cv2.connectedComponentsWithStats(joined)[2][1:].tolist()
             if abs(rect[2]-198*scale) <= 12 and abs(rect[3]-253*scale) <= 14]
    if len(edges) != 1:
        return None
    left, top, w, h, _ = edges[0]
    box = mask[top:top+h, left:left+w]
    sides = (box[:4], box[-4:], box[:, :4].T, box[:, -4:].T)
    if (abs(left+w/2-x) > 10 or abs(top+h/2-y) > 18
            or any(edge.max(axis=0).mean() < .90 for edge in sides)
            or box[-26:-3, -32:-3].mean() < .55):
        return None
    rim = box.copy()
    rim[4:-4, 4:-4] = 0
    rim[-26:, -32:] = box[-26:, -32:]
    if rim.sum() < 900*scale:
        return None
    return True


def _choice(frame, words, det, storage=None):
    """Read a first-page transcript for old one-frame captures only."""
    if (not det or det.kind != CommonPopupKind.SETTLEMENT_CONTINUE or det.reason != CHOICE
            or det.action != PopupActionKind.CHECK_AND_CONFIRM or not det.checkbox_target or not det.target):
        return None
    raw = spend_text(words, frame=frame)
    if risk_words(words) or SPEND.search(raw):
        return None
    labels = _static_labels(frame, words, storage=storage)
    if not labels:
        return None
    rows, button = labels
    if det.target != button.point or SPEND.search(rows.all_text):
        return None
    cards = det.metadata.get("dynamic_reward_candidates") or []
    index = only(i for i,c in enumerate(cards) if c["center"] == det.checkbox_target)
    if len(cards) != 5 or index is None:
        return None
    layout = action_layout(frame)
    scales = template_scales(layout.canvas_height)
    cy = layout.y_to_canvas(360, "center")
    x,y = det.checkbox_target
    # Differentiate the selected car from its neighbours even if the button lights early.
    # Use the projected card anchor. The last-moment checks never stretch pixels.
    scale = min(scales, key=lambda s: abs(y-cy-50*s))
    lit = _selected(frame, (x,y), button.point, scale)
    if lit is None:
        return None
    # Keep every price and confirmation veto except the proven earned control
    # and independently verified red trade strips on the other cards.
    allowed = {button}
    for card in cards:
        cx, _ = card["center"]
        if not card["has_red_trade_badge"]:
            continue
        tag = only(w for w in rows.words if abs(w.x-cx) <= 12 and abs(w.y-cy-140*scale) < 12
                   and TRADE_CAPTION.fullmatch(w.text))
        value = only(w for w in rows.words if tag and abs(w.x-cx) <= 13 and 9 <= w.y-tag.y <= 17
                     and re.fullmatch(r"[T□]?[1-9][0-9]{0,3}", w.text))
        if tag and value and _trade_art(frame, cx, round(tag.y), scales):
            allowed.add(tag)
    if not _price_free(rows, words, allowed, frame):
        return None
    quantity = only(w for w in rows.words if abs(w.x-x-49*scale) <= 18 and abs(w.y-cy+28*scale) <= 17
                    and w.score >= .8 and re.fullmatch("[Xx×][1-9][0-9]?", w.text))
    model = only(w for w in rows.words if abs(w.x-x) <= 60*scale and abs(w.y-cy-124*scale) < 9
                 and w.score >= .84 and re.search("[A-Z0-9]{2}",w.text))
    if not model or not quantity:
        return None
    return Choice(model.text, int(quantity.text[1:]), lit)


def panel_ocr_image(frame, storage, selected=None):
    """One full-page OCR. Only increase contrast under proven conversion captions."""
    if selected is not None:
        return frame
    strip = measure_strip(frame)
    if not strip or is_forbidden_purchase_visual(frame):
        return frame
    result = frame
    y,s = strip.y(141),strip.scale
    for x in strip.centers:
        if not (_trade_art(frame,x,y,[s]) and trade_caption(frame,x,y,s,storage)):
            continue
        if result is frame:
            result = frame.copy()
        patch = result[y+round(7*s):y+round(22*s),x-round(22*s):x+round(24*s)]
        gray = cv2.cvtColor(patch,cv2.COLOR_BGR2GRAY)
        patch[:] = cv2.cvtColor(cv2.convertScaleAbs(gray,alpha=1.4),cv2.COLOR_GRAY2BGR)
    return result


def _same_panel(before, after, *, names=True):
    if (before is None or before.selected!=after.selected
            or before.strip.scale!=after.strip.scale or len(before.cards)!=len(after.cards)
            or max(abs(a-b) for a,b in zip(before.button,after.button))>3):
        return False
    all_red = all(c.red for c in after.cards)
    for i,(a,b) in enumerate(zip(before.cards,after.cards)):
        if abs(a.x-b.x)>3 or not a.same_art(b):
            return False
        if after.selected is not None and i!=after.selected:
            continue
        if not all_red and a.red:
            continue
        if a.quantity != b.quantity or a.amount != b.amount:
            return False
        if names and not a.same_label(b):
            return False
    return True


def _steady_panel(frames, panel):
    strip = panel.strip
    s = strip.scale
    u,v = panel.button
    last = frames[-1]
    if not action_layout(last) or is_forbidden_purchase_visual(last):
        return False
    rects = [(v-25,u-110,220,50),(strip.y(-154),502,282,57),(54,76,151,60)]
    for c in panel.cards:
        rects.append((strip.y(-47),c.x-round(65*s),round(130*s),round(187*s)))
    for x,y in panel.marks:
        lit = panel.selected is not None and x == strip.centers[panel.selected]
        if not _trade_art(last,x,y,[s * 1.06 if lit else s]):
            return False
        rects.append((y-7,x-24,48,29))
    index = panel.selected
    if index is not None:
        rects.append((strip.y(138),panel.cards[index].x+round(43*s),round(53*s),round(31*s)))
    return (_selected(last, (strip.centers[index or 0],strip.y(50)),panel.button,s) is (index is not None)
            and all(stable_control(frames,rect) for rect in rects))


def confirm_dynamic(context, det, *, capture_fn, ocr_fn, sleep, dynamic_reward_picker=None,
                    receipt=None, storage=None):
    """At most one selection. Confirm only a freshly verified tick on that card."""
    from .common_popups import classify_common_popup

    picker = dynamic_reward_picker
    if not det or det.reason != CHOICE:
        return "reward_screen_changed_or_guarded"

    def classify(frame, picked):
        image = panel_ocr_image(frame, storage, picked)
        words = ocr_fn(context, image, full_frame_roi(frame))
        return words, classify_common_popup(words, frame=frame, allow_settlement=True,
                                            dynamic_reward_picker=picker)

    def observe(picked):
        prior = saved = None
        for _ in range(10):
            if stopping(context):
                return None
            sleep(.26)
            frame = capture_fn(context)
            if stopping(context) or not action_layout(frame) or is_forbidden_purchase_visual(frame):
                return None
            words, fresh = classify(frame, picked)
            if wait_panel_glint(frame, words, fresh, storage, picked=picked):
                prior = saved = None
                continue
            if not fresh or fresh.reason!=CHOICE or risk_words(words):
                return None
            panel = read_panel(frame,words,fresh,storage,picked=picked)
            if not panel:
                text = Evidence.for_frame(words, frame).all_text
                if (SPEND.search(spend_text(words, frame=frame)) or CRITICAL.search(text)
                        or _DENY.search(text) or PRICE_OR_CONFIRMATION.search(text.replace("确认", "", 1))):
                    # One lagging pre-selection screen may still be on display.
                    # It must be the exact same verified inactive page.
                    old = read_panel(frame, words, fresh, storage) if picked else None
                    if not old or not _same_panel(replace(picked, selected=None), old):
                        return None
                prior = saved = None
                continue
            if _same_panel(prior, panel, names=False):
                current = snapshot_canvas(frame)
                if saved is None or current is None or stopping(context):
                    return None
                last = capture_fn(context)
                if _steady_panel([saved,current,last],panel) and not stopping(context):
                    if not _same_panel(prior, panel):
                        # Only the lettering varied. Require agreement with the third view.
                        words, fresh = classify(last, picked)
                        third = read_panel(last, words, fresh, storage, picked=picked)
                        if not third or not (_same_panel(prior, third) or _same_panel(panel, third)):
                            return None
                        panel = third
                    if picked is None:
                        cache_visible_rewards(last, panel.strip, panel.cards, storage, picker)
                    return panel
                prior = saved = None
                continue
            prior,saved = panel,snapshot_canvas(frame)
        return None

    book = Carousel()
    for step in range(11):
        page = observe(None)
        if page is None:
            return "reward_choice_unverified"
        action = book.update(page.cards,page.strip,picker)
        if stopping(context):
            return "tasker_stopping"
        if type(action) is int:
            break
        if action not in ("left","right") or step == 10:
            return "reward_scroll_" + str(action)
        # Both endpoints are empty separators, well above the confirmation.
        # Keep at least two cards in view. A missing overlap aborts this pick.
        n = len(page.cards)
        a, b = page.strip.gap(n-2),page.strip.gap(max(0,n-4))
        if action == "left":
            a,b = b,a
        if not touch_swipe(context,a,b,695,end_hold_ms=285,sleep=sleep,pace_after_stall=True):
            return "reward_scroll_failed"
        sleep(.72)

    chosen = page.cards[action]
    point = chosen.x,page.strip.y(50)
    if not click(context,*point):
        return "selection_click_failed"
    sleep(.47)
    # The enlarged card, label, quantity, tick and active button must all
    # agree with the last window. A failed confirmation never retries a tap.
    active = observe(replace(page,selected=action))
    if not active:
        return "reward_confirm_unlit"
    if stopping(context):
        return "tasker_stopping"
    if not click(context,*active.button):
        return "confirm_click_failed"
    if receipt is not None:
        receipt.update(model=chosen.model,quantity=chosen.quantity,kind=chosen.kind,point=point,
                       position=book.target+1,observed_cards=len(book.cards),swipes=step)
        if chosen.identifying_maker:
            receipt["maker"] = chosen.identifying_maker
        if chosen.red:
            receipt["trade_amount"] = chosen.amount
    sleep(.47)
    return None
