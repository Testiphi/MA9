"""Optional trade statistics and the local white receipt control."""
from __future__ import annotations

import re
from dataclasses import replace

import cv2
import numpy as np

from ..currency_guard import has_blue_token_pixels
from ..screen_evidence import center, compact
from ..screen_risk import receipt_control_veto
from ..viewport import action_layout, capture_overlay, layout_of_frame, template_scales
from .evidence import Control, Observation

_TRADE_CAPTION_RE = re.compile(r"^交易价格[:：]?$")
_TRADE_ICON_ONLY_RE = re.compile(r"^[T£fF↑tI]$")
_FORBID_REAL_MONEY_RE = re.compile(
    r"[¥￥$€]|元|购买|充值|支付|付款|选购|礼包|商店|商城|确认|确定|是否|取消|重试|领取|账号|解锁|再抽|兑换|售价|放弃|"
    r"CONFIRM|CANCEL|PRICE|BUY|PURCHASE|PAY|SHOP|STORE"
)


def _rows_matching_words(obs: Observation, words) -> tuple:
    places = {(w.text, w.x, w.y) for w in words}
    return tuple(
        r for r in obs.rows
        if (pt := center(r.get("box"), max_width=10 ** 5, max_height=10 ** 5))
        and (compact(r.get("text")), *pt) in places
    )


def receipt_pixels(frame, patch):
    # A warm display can lower even pure white beneath the nominal blue threshold.
    # Require matching highlights on the earned cards, away from both the button
    # and the overlay. A coloured button cannot calibrate itself.
    if patch.size and int(patch[:, :, 0].max()) < 205:
        h = frame.shape[0]
        cards = frame[h//4:2*h//3:3, ::3, :3]
        white_point = np.percentile(cards, 99.5, axis=(0, 1))
        blue, green, red = white_point
        if not (110 <= blue <= green+4 and green <= red+4 and 145 <= red <= 249
                and blue >= .62*red and green >= .78*red):
            return patch
        if not all((half >= white_point-6).all(axis=2).sum() >= 20 for half in np.array_split(cards, 2, axis=1)):
            return patch
        patch = np.clip(patch * (255. / white_point), 0, 255).astype(np.uint8)
    return patch


def _is_white_continue_button(frame, button: Control | None) -> bool:
    if frame is None or button is None or button.label != "继续":
        return False
    h, w_img = frame.shape[:2]
    scale = layout_of_frame(frame).canvas_height / 720.0
    bx, by = button.point
    x0, x1 = max(0, round(bx - 48 * scale)), min(w_img, round(bx + 48 * scale))
    y0, y1 = max(0, round(by - 15 * scale)), min(h, round(by + 15 * scale))
    patch = receipt_pixels(frame, frame[y0:y1, x0:x1])
    if patch.size == 0:
        return False
    b, g, r = patch[:, :, 0].astype(int), patch[:, :, 1].astype(int), patch[:, :, 2].astype(int)
    white = (b >= 205) & (g >= 205) & (r >= 205)
    dark_ink = (b <= 115) & (g <= 115) & (r <= 115) & (abs(r - b) <= 35)
    neutral = (abs(r - g) <= 25) & (abs(g - b) <= 25)
    return float(white.mean()) >= 0.42 and float((white | dark_ink | neutral).mean()) >= 0.88


def single_card_award(obs):
    """A centered reward headline above a single rarity, part/blueprint and quantity."""
    layout = action_layout(obs.frame)
    if not layout or not obs.complete or obs.ocr_reused or obs.reused_from is not None:
        return False
    h = layout.canvas_height
    mid = (layout.active_left + layout.active_right) / 2

    def matches(pattern, top, bottom, radius):
        return [w for w in obs.evidence.words if w.score >= .65 and re.fullmatch(pattern, w.text)
                and top*h < w.y < bottom*h and abs(w.x-mid) < radius*h]

    heads = matches("你获得了这些奖励", .065, .21, .20)
    tiers = matches("(?:史诗|稀有|普通|特殊)卡牌", .13, .34, .20)
    types = matches("进口零件|图纸", .18, .45, .30)
    amounts = matches(r"[xX×][1-9]\d*", .22, .50, .30)
    return (all(len(group) == 1 for group in (heads, tiers, types, amounts))
            and heads[0].y < tiers[0].y < types[0].y < amounts[0].y
            and abs(types[0].x-amounts[0].x) < .12*h)


def settlement_caption(obs):
    """Explain only the runner's own top-edge progress line, never an in-game confirmation."""
    h = layout_of_frame(obs.frame).canvas_height
    return _rows_matching_words(obs, (w for w in obs.evidence.words
        if w.y+w.height/2 <= .075*h and re.fullmatch(r"第\d+局·正在确认结算奖励[.·]*(?:测算中)?", w.text)))


def ambiguous_garage_exit(obs):
    """League colours alone cannot authorize a tap. Require a full, clean single-card reading."""
    from ..mp_classic_screen import selected_league
    from .evidence import Risk, assess_risk

    return selected_league(obs.frame) is not None and (
        not obs.once(single_card_award) or "车辆选择" in obs.text
        or assess_risk(obs.rows, obs.frame).level != Risk.CLEAR)


def recover_receipt_continue(obs, read_line, *, exit_art=None):
    """Replace only weak fragments of the exit caption, retaining all risk evidence."""
    frame = obs.frame
    if (frame is None or (not read_line and exit_art is None) or not obs.complete
            or obs.ocr_reused or obs.reused_from is not None
            or not (obs.has("获得了这些奖励", "图纸") or obs.once(single_card_award))
            or _FORBID_REAL_MONEY_RE.search(obs.text)
            or re.search("广告|花费|消耗|补充", obs.text)):
        return obs
    height, width = frame.shape[:2]
    top = round(height * .83)
    white = cv2.inRange(frame[top:], (205,)*3, (255,)*3)
    # Fill the caption, then isolate the solid rectangle from decorative rays.
    for op, h, w in ((cv2.MORPH_CLOSE, .004, .075), (cv2.MORPH_OPEN, .08, .16)):
        kernel = np.ones((round(height*h) | 1, round(height*w) | 1), np.uint8)
        white = cv2.morphologyEx(white, op, kernel)
    faces = [(x, top+y, w, h) for x, y, w, h, area in cv2.connectedComponentsWithStats(white)[2][1:].tolist()
             if x > .6*width and .2*height < w < .5*height and h < .16*height and area > .96*w*h]
    if len(faces) != 1:
        return obs
    x, y, w, h = faces[0]
    if "蓝币" in obs.text:
        from .screen_risk import token_receipt_veto

        button = Control("继续", (x+w//2, y+h//2), (w, h))
        if token_receipt_veto(obs, button, ()):
            return obs
    cover = capture_overlay(frame)
    if (cover and cover[0] < x+w and cover[2] > x and cover[1] < y+h and cover[3] > y
            or has_blue_token_pixels(frame, faces[0], step_x=1, step_y=1, min_hits=5)[0]):
        return obs
    fragments = tuple(obs.evidence.region((x, y, x+w, y+h), 0))
    if any(word.score >= .89 or not re.fullmatch(r"继[\u4e00-\u9fff]?|续", word.text)
           or re.search("元|币|价|购|付|充|券", word.text) for word in fragments):
        return obs
    face = frame[y:y+h, x:x+w]
    a, b, iw, ih = cv2.boundingRect(cv2.inRange(face, (0,)*3, (155,)*3))
    if not (.17*w < iw < .48*w and .22*h < ih < .62*h
            and abs(2*a+iw-w) < .1*w and abs(2*b+ih-h) < .16*h):
        return obs
    if exit_art is not None:
        # The overlay reader has no line OCR. Verify the same exit independently
        # against the packaged label before deferring to the normal receipt reader.
        scale = layout_of_frame(frame).active_width / 1280.
        art = cv2.resize(exit_art, None, fx=scale, fy=scale)
        if not fragments or art.shape[0] > h or art.shape[1] > w:
            return obs
        score = cv2.minMaxLoc(cv2.matchTemplate(face, art, cv2.TM_CCOEFF_NORMED))[1]
        if score < .95:
            return obs
        label = dict(text="继续", confidence=score)
    else:
        rows = read_line(cv2.bitwise_not(face), (0, 0, w, h))
        if not rows or len(rows) != 1 or compact(rows[0]["text"]) != "继续" or rows[0]["confidence"] < .95:
            return obs
        label = rows[0]
    weak = _rows_matching_words(obs, fragments)
    kept = tuple(row for row in obs.rows if row not in weak)
    return replace(obs, rows=(*kept, dict(label, box=(x+a, y+b, iw, ih))))


def _pack_exit_clear(obs, point, box):
    """Separate only aligned actions lying wholly to the left of the guarded exit."""
    from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND, spend_text
    from .menu_evidence import positive_spend_modal

    frame = obs.frame
    h, w = frame.shape[:2]
    left, top, width, height = box
    body = []
    for row in obs.rows:
        pt = center(row.get("box"), max_width=w, max_height=h)
        if not pt:
            return False
        a, b, rw, rh = row["box"]
        if a+rw < left and b >= top and b+rh <= top+height and abs(pt[1]-point[1]) <= .055*h:
            continue
        if a+rw >= left and b+rh >= top and compact(row.get("text")) != "继续":
            return False
        body.append(row)
    receipt = replace(obs, rows=tuple(body))
    button = Control("继续", point, (width, height))
    # Pack exits have their own isolated lane. A printed price here is never
    # evidence of a trade payout on a post-race receipt.
    printed = (w for caption, value, _ in _printed_pairs(receipt, button)
               if len(caption) == 1 and "," not in value[-1].text for w in (*caption, *value))
    pairs = (*_rows_matching_words(receipt, printed), *reveal_trade_pairs(receipt))
    if any(p["box"][1]+p["box"][3] >= top or has_blue_token_pixels(frame, p["box"], step_x=1, step_y=1)[0]
           for p in pairs):
        return False
    clean = replace(receipt, rows=tuple(r for r in body if not any(r is p for p in pairs)))
    cues = clean.text + "|" + spend_text(clean.rows, frame=frame)
    return not (SPEND.search(cues) or PRICE_OR_CONFIRMATION.search(cues)
                or re.search("元|円|再抽|续购|抽取|付费|现金|USD|CNY|EUR", cues)
                or clean.once(positive_spend_modal))


def card_pack_continue(obs: Observation) -> tuple[int, int] | None:
    """Verify only the isolated white exit. Adjacent repurchase buttons are never candidates."""
    from ..popup_vision import modal_close_evidence
    from ..screen_risk import CRITICAL, spend_text, store_grid
    from .menu_evidence import _two_buttons, button_risk

    frame = obs.frame
    if (frame is None or not obs.has("获得了以下卡牌") or not obs.complete
            or obs.ocr_reused or obs.reused_from is not None):
        return None
    h, w = frame.shape[:2]
    labels = [word for word in obs.evidence.words if word.text == "继续"]
    if len(labels) != 1 or labels[0].score < .84:
        return None
    x, y = labels[0].point
    cues = obs.text + "|" + spend_text(obs.rows, frame=frame)
    layout = action_layout(frame)
    if (not layout or x < layout.x_to_canvas(970, "center") or y < .82*h or CRITICAL.search(cues)
            or re.search(r"充值|支付|付款|确认|确定|取消|是否|收银台|不足|CONFIRM|CANCEL", cues)
            or _two_buttons(frame, layout) or store_grid(obs.rows, frame=frame)
            or modal_close_evidence(frame).candidate):
        return None

    top = max(round(.72*h), y-round(.12*h))
    start = max(0, x-round(.32*h))
    strip = receipt_pixels(frame, frame[top:, start:])
    white = cv2.inRange(strip, (205,)*3, (255,)*3)
    # Join white regions separated by the ink, then measure the entire face, including both ends.
    kernel = np.ones((round(.014*h) | 1, round(.065*w) | 1), np.uint8)
    mask = cv2.morphologyEx(white, cv2.MORPH_CLOSE, kernel, borderType=cv2.BORDER_REPLICATE)
    parts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for part in parts:
        l, t, bw, bh = cv2.boundingRect(part)
        l += start
        t += top
        if not (.16*h <= bw <= .55*h and .048*h <= bh <= .18*h
                and abs(x-l-bw/2) < .17*bw and abs(y-t-bh/2) < .22*bh):
            continue
        face = strip[t-top:t-top+bh, l-start:l-start+bw]
        ink = cv2.inRange(face, (0,)*3, (115,)*3)
        if (np.mean(face.min(axis=2) >= 205) < .64
                or np.mean(ink[bh//4:3*bh//4, bw//3:2*bw//3] > 0) < .025):
            return None
        dx, dy = round(.016*w), round(.018*h)
        box = (l-dx, t-dy, bw+2*dx, bh+2*dy)
        # Check the entire right-hand lane, even when a neighbouring price lost its OCR.
        lane = strip[t-top:t-top+bh, max(0, l-start-dx):]
        blue, green, red = np.moveaxis(lane.astype(np.int16), 2, 0)
        colour = (green > 145) & ((green-red > 25) | ((red-blue > 65) & (red > 165)))
        right = white[t-top:t-top+bh, l-start+bw+dx:]
        if (l-start < dx or colour.any() or button_risk(obs, (x, y), button_rect=box)
                or has_blue_token_pixels(frame, (l-dx, t-dy, w-l+dx, bh+2*dy), step_x=1, step_y=1, min_hits=1)[0]
                or right.size and cv2.erode(right, np.ones((15, 32), np.uint8)).any()):
            return None
        return (x, y) if _pack_exit_clear(obs, (x, y), box) else None
    return None


def single_receipt_continue(obs: Observation, button: Control) -> bool:
    """Require a single white exit and no second action in the bottom action strip."""
    from .menu_evidence import _button_face

    frame = obs.frame
    if not action_layout(frame) or not _is_white_continue_button(frame, button):
        return False
    x, y = button.point
    top = round(layout_of_frame(frame).y_to_canvas(610, "bottom"))
    labels = [w for w in obs.evidence.words if w.y >= top]
    exits = [w for w in labels if w.text == "继续"]
    if len(exits) != 1 or exits[0].point != button.point:
        return False
    # A second CTA may have no OCR at all. Use its solid face regardless of hue.
    bright = (frame[top:].max(axis=2) >= 145).astype(np.uint8)
    solid = cv2.morphologyEx(bright, cv2.MORPH_OPEN, np.ones((11, 25), np.uint8))
    faces = [(a, b, w, h) for a, b, w, h, n in cv2.connectedComponentsWithStats(solid)[2][1:].tolist()
             if w >= 70 and h >= 23 and n >= .45*w*h]
    if len(faces) != 1:
        return False
    a, b, w, h = faces[0]
    if not (a <= x < a+w and b <= y-top < b+h):
        return False
    notes = [word for word in labels if word is not exits[0]]
    if any(word.x+word.width/2 > a or _button_face(frame, *word.point) is not None
           or re.search(r"领取|解锁|再抽|消费|费用|补充|元|円|^\d[\d,.]*$", word.text) for word in notes):
        return False
    return not receipt_control_veto(_rows_matching_words(obs, notes), frame)


_REVEAL_AMOUNT = re.compile(r"(?:[1-9]\d{0,4}|[1-9]\d?,\d{3})")


def _conversion_ink(frame, x, y, width, height):
    """Both the strip and the token fade in. Require magenta even during the fade."""
    patch = frame[round(y-height/2):round(y+height/2), round(x-width/2):round(x+width/2)]
    if not patch.size:
        return 0., False
    b, g, r = cv2.split(patch.astype(np.int16))
    pink = (r > 65) & (r > 3*g) & (b > g) & (r > 1.35*b)
    gold = (r > 65) & (g > 1.6*b) & (g > .55*r)
    return pink.mean(), gold.mean() > .025 and pink.any() and np.where(pink)[1].mean() < np.where(gold)[1].mean()


def reveal_trade_pairs(obs):
    """Explain only caption/value pairs on awarded blueprints, never a standalone price."""
    if (obs.frame is None or not obs.has("恭喜", "图纸", "你获得了这些奖励")
            or _FORBID_REAL_MONEY_RE.search(obs.text.upper()) or "蓝币" in obs.text):
        return ()
    words = obs.evidence.words
    layout = layout_of_frame(obs.frame)
    h = layout.canvas_height
    verified = []
    for cap in words:
        if not (.55*h < cap.y < .82*h and cap.score >= .7):
            continue
        caption = [cap]
        if cap.text in ("价格", "价格:"):
            prefix = [w for w in words if w.text == "交易" and w.score >= .8
                      and abs(w.x-cap.x) < .08*h and -.01*h < cap.y-w.y < .04*h]
            if len(prefix) != 1:
                continue
            caption += prefix
        elif not _TRADE_CAPTION_RE.fullmatch(cap.text):
            continue
        x = sum(w.x for w in caption)/len(caption)
        if not layout.active_left+.09*h < x < layout.active_right-.09*h:
            continue
        if not any(w.text == "图纸" and abs(w.x-x) < .18*h and .18*h < cap.y-w.y < .5*h for w in words):
            continue
        if _conversion_ink(obs.frame, x, cap.y, .10*h, .026*h)[0] < .32:
            continue
        below = sorted((w for w in words if abs(w.x-x) < .08*h and .012*h < w.y-cap.y < .065*h),
                       key=lambda w: w.x)
        if not below or len(below) > 2 or any(w.score < .5 for w in below):
            continue
        if len(below) == 2 and (abs(below[0].y-below[1].y) > .012*h
                                or not _TRADE_ICON_ONLY_RE.fullmatch(below[0].text)):
            continue
        if has_blue_token_pixels(obs.frame, (round(x-.09*h), round(cap.y-.02*h), round(.18*h), round(.1*h)))[0]:
            continue
        value = "".join(w.text for w in below)
        if not value or not _TRADE_ICON_ONLY_RE.fullmatch(value[0]) or not _REVEAL_AMOUNT.fullmatch(value[1:]):
            continue
        pink, gold = _conversion_ink(obs.frame, x, below[0].y, .13*h, .024*h)
        if pink > .035 and gold:
            verified.extend(caption + below)
    return _rows_matching_words(obs, verified)


def _captions(words, scale):
    for cap in words:
        if _TRADE_CAPTION_RE.fullmatch(cap.text):
            yield (cap,)
        elif re.fullmatch("价格[:：]?", cap.text):
            left = [w for w in words if w.text == "交易" and w.score >= .8
                    and 0 < cap.x-w.x <= 58*scale and abs(w.y-cap.y) <= 9*scale
                    and cap.x-w.x <= (w.width+cap.width)/2 + 12*scale]
            if len(left) == 1:
                yield left[0], cap


def _printed_pairs(obs, button):
    """Keep every fragment of a single caption and the integer directly below it."""
    frame = obs.frame
    if not _is_white_continue_button(frame, button) or _FORBID_REAL_MONEY_RE.search(obs.text.upper()):
        return
    scale = layout_of_frame(frame).canvas_height / 720.
    words = obs.evidence.words
    for caption in _captions(words, scale):
        cap = caption[-1]
        x = round((caption[0].x+cap.x)/2)
        if cap.score < .70 or not 36 <= x <= frame.shape[1]-36:
            continue
        left = max(0, round(caption[0].x-caption[0].width/2))
        top = max(0, round(cap.y-cap.height/2))
        patch = frame[top:top+round(cap.height), left:round(cap.x+cap.width/2)]
        if not patch.size or (cv2.inRange(patch, (0, 0, 155), (185, 115, 255)) > 0).mean() < .2:
            continue
        if any(abs(w.y-cap.y) <= 12*scale and 32*scale <= abs(w.x-x) <= 155*scale
               and re.search(r"\d", w.text) for w in words):
            continue
        below = sorted((w for w in words if w not in caption and abs(w.x-x) <= 48*scale
                        and 8*scale <= w.y-cap.y <= 54*scale), key=lambda w: w.x)
        if not 1 <= len(below) <= 2 or any(w.score < .50 for w in below):
            continue
        if len(below) == 2 and (not _TRADE_ICON_ONLY_RE.fullmatch(below[0].text)
                                or below[0].x >= below[1].x or abs(below[0].y-below[1].y) > 8*scale):
            continue
        amount = below[-1].text
        if len(below) == 1 and _TRADE_ICON_ONLY_RE.fullmatch(amount[:1]):
            amount = amount[1:]
        if not _REVEAL_AMOUNT.fullmatch(amount):
            continue
        roi = (x-round(60*scale), top, round(120*scale), max(w.y for w in below)-top+round(16*scale))
        if not has_blue_token_pixels(frame, roi, step_x=1, step_y=1)[0]:
            yield caption, below, x


def _red_badge(frame, x, y, scale):
    """A scaled or glared badge can lose the hollow T. Require a separate red block on the value line."""
    left, top = max(0, x-round(50*scale)), max(0, y-round(13*scale))
    patch = frame[top:y+round(14*scale), left:x+round(5*scale)]
    mask = cv2.inRange(patch, (0, 0, 155), (160, 105, 255))
    centers = [left+a+w/2 for a, b, w, h, area in cv2.connectedComponentsWithStats(mask)[2][1:]
               if 11*scale <= min(w, h) and max(w, h) <= 26*scale and area >= .55*w*h
               and abs(top+b+h/2-y) <= 4*scale and 5*scale <= x-left-a-w/2 <= 36*scale]
    return centers[0] if len(centers) == 1 else None


def _card_header(obs, x, y, *, milestone=False):
    h = obs.frame.shape[0]
    column = [w for w in obs.evidence.words if w.score >= .70 and abs(w.x-x) < .16*h
              and .18*h < y-w.y < .54*h]
    return (any(w.text in {"图纸", "进口零件"} for w in column)
            and (milestone or any(re.fullmatch(r"(特殊|稀有|史诗)卡牌|[xX×]\d+", w.text) for w in column)))


def passive_trade_pairs(obs: Observation, *, is_passive: bool, button: Control | None,
                        require_card=False, hollow=False, milestone=False) -> tuple:
    """Match printed conversions only when the icon is also present on the amount line."""
    from ..currency_guard import red_trade_icon

    if not is_passive or obs.frame is None:
        return ()
    h = layout_of_frame(obs.frame).canvas_height
    scale = h / 720.
    matched = []
    for caption, below, x in _printed_pairs(obs, button):
        if require_card and not _card_header(obs, x, caption[-1].y, milestone=milestone):
            continue
        y = round(below[0].y)
        icon = red_trade_icon(obs.frame, x, y-11, template_scales(h))
        if icon is None and not hollow:
            icon = _red_badge(obs.frame, x, y, scale)
        if icon is None or icon >= below[-1].x:
            continue
        if len(below) == 2 and abs(below[0].x-icon) > 12*scale:
            continue
        if below[0].text.startswith("£") and icon < below[0].x-below[0].width/2-5*scale:
            continue
        matched.extend((*caption, *below))
    return _rows_matching_words(obs, matched)


def receipt_offer_veto(obs):
    """An integer trade badge needs independent card, icon and button proof."""
    from ..receipt_ocr_risk import RECEIPT_OFFER, receipt_offer
    from .common_pages import _RECEIPT, _continue

    offer = RECEIPT_OFFER.search(obs.text)
    if not offer:
        return False
    if offer.group() != "£" or "交易价格" not in obs.text or not _RECEIPT.search(obs.text):
        return True
    pairs = passive_trade_pairs(obs, is_passive=True, button=_continue(obs), require_card=True, hollow=True)
    return bool(receipt_offer(obs.rows, pairs))


def receipt_stats(obs, storage, read_line, button):
    """Retain existing optional accounting evidence. Never select, withhold or alter a control."""
    from functools import partial
    from ..mp_event_rewards import _receipt_marks, _trade_strip, trade_with_currencies

    if "交易" not in obs.text or "价格" not in obs.text:
        return (), {}, ()
    scale = layout_of_frame(obs.frame).canvas_height/720.
    captions = list(_captions(obs.evidence.words, scale))
    if not captions:
        return (), {}, ()
    if len(captions) > 1 or ("表情符号" in obs.text and "£" not in obs.text):
        return (), {}, passive_trade_pairs(obs, is_passive=True, button=button, require_card="£" in obs.text)
    # A second active action makes passive wallet attribution uncertain.
    lower = obs.frame[obs.frame.shape[0]//2:]
    if cv2.erode(cv2.inRange(lower, (0, 190, 135), (110, 255, 255)), np.ones((17, 58), np.uint8)).any():
        return (), {}, ()
    caption = captions[0][-1]
    other_coins = any(abs(w.x-caption.x) > 80*scale and re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+", w.text)
                      for w in obs.evidence.words)
    if "蓝币" in obs.text and ("金币" in obs.text or other_coins):
        if (not storage or not obs.has("恭喜", "你获得了这些奖励") or not _receipt_marks(obs.frame, storage)):
            return (), {}, ()
        bundle = trade_with_currencies(obs.frame, list(obs.rows), storage.image_root,
                                       read_line=partial(read_line, obs.frame) if read_line else None)
        if not bundle or not bundle.trade:
            return (), {}, ()
        _, _, trade = bundle.trade
        coins, tokens = bundle.currencies.coins, bundle.currencies.tokens
        return (trade, coins, tokens), dict(passive_coins=coins, passive_blue=sum(tokens)), _rows_matching_words(obs, (caption,))
    pairs = passive_trade_pairs(obs, is_passive=True, button=button, require_card=True, hollow="£" in obs.text)
    if pairs:
        return (), {}, pairs
    # Legacy unprefixed strips can lack a pink background. Never use this
    # caption-only proof for a currency glyph or a fragmented caption.
    if (len(captions[0]) == 1 and "£" not in obs.text
            and not has_blue_token_pixels(obs.frame, (caption.x-60, caption.y-14, 120, 68), step_x=1, step_y=1)[0]
            and _trade_strip(obs.frame, obs.evidence, caption, min_x=48)):
        return (), {}, _rows_matching_words(obs, (caption,))
    return (), {}, ()


def verified_trade_receipt(obs, layout, root):
    """Resolve page ownership only. Mixed-currency accounting still needs its own line reader."""
    from ..popup_vision import modal_close_evidence, white_crosses
    from ..screen_evidence import merged
    from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND, spend_text, store_grid
    from ..vision import load_template
    from .common_pages import _RECEIPT, _continue, _storage, _token_titles, receipt
    from .menu_evidence import _two_buttons
    from .weekend_pages import _weekend_milestone_card

    if (not obs.has("交易", "价格") or modal_close_evidence(obs.frame).candidate
            or _two_buttons(obs.frame, layout)):
        return False
    # Include undimmed and edge crosses as vetoes, never as tap targets.
    left, bottom = round(.65*layout.canvas_width), round(.4*layout.canvas_height)
    if (any(white_crosses(obs.frame[:bottom, left:]))
            or any(w.text.upper() in {"X", "×", "✕"} and w.x >= left and w.y < bottom
                   for w in obs.evidence.words)):
        return False
    milestone = not _RECEIPT.search(obs.text)
    candidate = obs
    if not milestone and root and not _continue(obs):
        art = load_template(_storage(root).image_root, "daily_loot/prize_next.png", None)
        candidate = recover_receipt_continue(obs, None, exit_art=art)
    page = _weekend_milestone_card(obs) if milestone else receipt(candidate)
    button = page and page.controls.get("继续")
    if not button or (milestone and not single_receipt_continue(obs, button)):
        return False
    titles = _token_titles(obs)
    pairs = passive_trade_pairs(obs, is_passive=True, button=button, require_card=True,
                                hollow="£" in obs.text, milestone=milestone)
    # Scaled multi-card and milestone badges can lose the hollow center.
    # Preserve the gold bundle's existing close-only handling under glare.
    # This affects page ownership only. The bundle still needs its line reader.
    gold_bundle = titles and "金币" in obs.text and re.search(r"\d,\d{3}", obs.text)
    if (merged(pairs).count("£") < obs.text.count("£")
            and (milestone or obs.text.count("交易价格") > 1 or gold_bundle)):
        pairs = passive_trade_pairs(obs, is_passive=True, button=button, require_card=True, milestone=milestone)
    if not pairs:
        return False
    explained = (*pairs, *titles)
    rest = [row for row in obs.rows if not any(row is item for item in explained)]
    cues = merged(rest) + "|" + spend_text(rest, frame=obs.frame)
    return not (SPEND.search(cues) or PRICE_OR_CONFIRMATION.search(cues) or store_grid(rest, frame=obs.frame))
