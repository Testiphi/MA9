"""Evidence for an overflow blueprint followed by earned credits and tokens.

The popup is centered inside the safe display. Its cards, fixed heading and
bottom control have different anchors. Never rescale the capture, OCR away
a price or infer a tap target from an illustration.
"""
from __future__ import annotations

import re

from ..mp_event_rewards import CREDIT_ART, TOKEN_ART, MilestoneCurrencies, TradeBundle
from ..screen_evidence import center, compact, confidence, only
from ..screen_risk import reward_prompt_veto, risk_words, spend_text, store_grid
from ..viewport import action_layout, capture_overlay, layout_of_frame
from .menu_evidence import _TOKEN_PRICE, _two_buttons, button_risk
from .receipt_trade import _FORBID_REAL_MONEY_RE, _has_pink_trade_pill, _is_white_continue_button, receipt_pixels


def blueprint_row(obs):
    """Printed quantities and red trade values alone are not a currency bundle."""
    if not obs.has("图纸", "交易价格") or re.search(r"\d,\d{3}", obs.text):
        return False
    words = obs.evidence.words
    if sum("交易价格" in word.text for word in words) < 2:
        return False
    return not any(w.text in ("金币", "蓝币") and any(
        re.fullmatch(r"[1-9]\d*", n.text) and 115 < n.y-w.y < 335 and abs(n.x-w.x) < 145
        for n in words) for w in words)


def needs_bundle(obs):
    """Choose a payout reader independently of the bottom action."""
    if obs.once(blueprint_row) or "交易价格" in obs.text and not re.search(r"蓝币|金币|\d,\d{3}", obs.text):
        return False  # Blueprint multipliers and trade values are not a currency bundle.
    if obs.has("交易价格", "蓝币") and layout_of_frame(obs.frame).is_ultrawide:
        return True
    has_gold = "金币" in obs.text or re.search(r"\d,\d{3}", obs.text)
    if not has_gold:
        return False
    if "交易价格" in obs.text or obs.has("图纸", "蓝币"):
        return True
    return "图纸" in obs.text and sum(
        bool(re.fullmatch(r"[T£]?\d+(?:,\d{3})?", w.text)) for w in obs.evidence.words
    ) >= 3


def _action_strip(frame, button, scale):
    """Veto an unlabelled second action or a price glyph beside Continue."""
    import cv2

    x, y = button.point
    # The outer edge can meet a diagonal stripe. Verify the interior, including
    # both margins beside the text, independently of the surrounding artwork.
    w, h = round(74*scale), round(27*scale)
    a, b = round(42*scale), round(20*scale)
    plate = receipt_pixels(frame, frame[y-h:y+h, x-w:x+w])
    if plate.shape[:2] != (2*h, 2*w):
        return False
    white = cv2.inRange(plate, (196, 196, 196), (255, 255, 255))
    white[h-b:h+b, w-a:w+a] = 255
    if (not white.size or cv2.countNonZero(white) < .94*white.size
            or any(cv2.countNonZero(edge) < .87*edge.size for edge in (white[:, :w-a], white[:, w+a:]))):
        return False
    face = frame[y-h:y+h, max(0, x-round(98*scale)):x+round(98*scale)]
    if cv2.countNonZero(cv2.inRange(face, (0, 135, 0), (100, 255, 255))) >= 28:
        return False
    # Detect button-sized alternatives on the same baseline. A reflection,
    # clipped card or diagonal trim elsewhere on the footer is not an action.
    pad = round(48*scale)
    foot = frame[y-pad:y+pad, :max(0, x-round(108*scale))]
    if not foot.size:
        return False
    lit = cv2.inRange(foot.max(axis=2), 122, 255)
    blocks = cv2.connectedComponentsWithStats(lit)[2][1:].tolist()
    return not any(ww >= 90*scale and hh >= 27*scale and 1.6*hh <= ww <= 7*hh
                   and abs(top+hh/2-pad) <= 22*scale and n >= .57*ww*hh
                   for _, top, ww, hh, n in blocks)


def receipt_action_conflict(obs) -> bool:
    """Check the action even if OCR dropped enough cards to miss the mixed-row reader."""
    layout = action_layout(obs.frame)
    lines = spend_text(obs.rows, frame=obs.frame)
    return bool((layout and _two_buttons(obs.frame, layout)) or _TOKEN_PRICE.search(lines)
                or re.search(r"(?:使用|补充|购买|扣除|消耗|花费|支付|兑换|充值)(?:蓝币|代币)|"
                             r"(?:蓝币|代币)(?:购买|支付|补充)|订单金额|支付金额|立即支付", lines))


def _navigation_rows(obs, layout, button):
    """A clipped card may explain a trade caption only for leaving, never for accounting."""
    heading = obs.word({"你获得了这些奖励", "获得了这些奖励", "名人堂", "赛季完赛奖励", "晋级宝箱"},
                       (350, 25, 930, 160), anchor="center", threshold=.85)
    if not heading:
        return None
    scale = max(layout.active_width/1280, layout.canvas_height/720)
    rows = []
    for row in obs.rows:
        text = compact(row.get("text"))
        if not text:
            continue
        pt = center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        if pt is None:
            return None
        # A clipped or colon-less caption fails the normal prompt test. Only the
        # pink trade ribbon above the footer can resolve this particular ambiguity.
        if (re.fullmatch(r"(?:交易|易)?价格:?", text) and heading.y < pt[1] < button.point[1]-48
                and _has_pink_trade_pill(obs.frame, *pt, scale)):
            continue
        rows.append(row)
    return rows


def single_continue(obs, button, *, navigation_only=False) -> bool:
    """Require a single labelled, unobstructed white action on a passive receipt."""
    from ..currency_guard import is_forbidden_purchase_visual

    frame, words = obs.frame, obs.evidence.words
    layout = action_layout(frame)
    if not layout or not obs.complete or obs.ocr_reused or obs.reused_from is not None:
        return False
    if (not button or obs.once(receipt_action_conflict)
            or re.search(r"花费|消耗|使用蓝币|补油|买票|补票|付费|购买|观看广告", obs.text)):
        return False
    rows = _navigation_rows(obs, layout, button) if navigation_only else obs.rows
    if (not rows or (not navigation_only and len(rows) != len(words))
            or not _is_white_continue_button(frame, button) or obs.text.count("继续") != 1
            or re.search(r"[+✚]|下一步|跳过|返回|关闭|刷新|SALE|USD|EUR|CNY|JPY|GOLD|CREDIT", obs.text)
            or _FORBID_REAL_MONEY_RE.search(obs.text) or reward_prompt_veto(rows, frame, button.point)
            or store_grid(obs.rows, frame=frame)
            or is_forbidden_purchase_visual(frame) or button_risk(obs, button.point, size=button.size)):
        return False
    x, y = button.point
    scale = max(layout.active_width/1280, layout.canvas_height/720)
    overlay = capture_overlay(frame)
    if overlay and (overlay[0] < x+108*scale and overlay[2] > x-108*scale
                    and overlay[1] < y+52*scale and overlay[3] > y-52*scale):
        return False
    for word in words:
        if word.text == "继续":
            continue
        covered = (overlay and overlay[0] <= word.x <= overlay[2] and overlay[1] <= word.y <= overlay[3])
        if covered and navigation_only and re.fullmatch(r"[A-Z0-9]{1,3}", word.text.upper()):
            continue  # A distant floating switch can be read as M9, MS or just 9.
        if word.y >= y-48 or (covered and not navigation_only and word.text != "M9"):
            return False
    return _action_strip(frame, button, scale)


def amounts_clear(obs):
    """Ambiguous card amounts prevent crediting them, never leaving the screen."""
    layout = layout_of_frame(obs.frame)
    scale = layout.active_width / 1280
    words = obs.evidence.words
    amounts = (w for w in words if w.y > layout.canvas_height/2+60
               and re.fullmatch(r"[T£]?[1-9]\d*(?:,\d{3})?", w.text))
    return all(_clear_amount(obs.frame, w, scale) for w in amounts)


def _peak(frame, art, anchor, scales, minimum, *, smooth=False):
    """Match just one named illustration in a local window around its text."""
    import cv2
    from ..vision import AmbiguousTemplate, best_template_peak

    if art is None:
        return False
    x, y = anchor
    h, w = art.shape[:2]
    dx, dy = round(w * max(scales) / 2) + 10, round(h * max(scales) / 2) + 10
    samples = ((s, cv2.resize(art, None, fx=s, fy=s)) for s in scales)
    try:
        peak = best_template_peak(frame, (x-dx, y-dy, x+dx, y+dy), art, samples,
                                  unique_above=minimum, include_edge=True, smooth=smooth)
    except AmbiguousTemplate:
        return False
    return (peak is not None and peak.score >= minimum
            and abs(peak.center[0]-x) <= 6 and abs(peak.center[1]-y) <= 5)


def _marks(frame, images, greeting, heading, button, scale):
    from ..vision import load_template

    prize = load_template(images, "daily_loot/prize.png", None)
    next_art = load_template(images, "daily_loot/prize_next.png", None)
    if prize is None or next_art is None:
        return False
    # The two lines keep their glyph size while the gap between them changes.
    return (_peak(frame, prize[5:46, 42:143], greeting.point, (.95, 1.), .93, smooth=True)
            and _peak(frame, prize[50:], heading.point, (.95, 1.), .93, smooth=True)
            and _peak(frame, next_art, button.point, (scale,), .93))


def _trade_icon(frame, caption, value, scale) -> bool:
    """Normalize the measured *badge* only, then require the complete hollow T."""
    import cv2
    from ..currency_guard import _hollow_trade_center

    x, y = caption.point
    if not _has_pink_trade_pill(frame, x, y, scale):
        return False
    left = x - round(42 * scale)
    top = value.point[1] - round(12 * scale)
    patch = frame[top:top+round(24*scale), left:x+round(4*scale)]
    if left < 0 or not patch.size:
        return False
    red = cv2.inRange(patch, (0, 0, 171), (149, 99, 255))
    parts = cv2.connectedComponentsWithStats(red)[2][1:]
    if len(parts) != 1 or cv2.connectedComponents(cv2.bitwise_not(red))[0] != 3:
        return False
    l, t, w, h, n = map(int, parts[0])
    if (min(l, t) <= 0 or t+h >= red.shape[0] or l+w >= red.shape[1]
            or not 15*scale <= min(w, h) <= max(w, h) <= 19.5*scale
            or abs(w-h) > 2 or not .73 <= n / (w*h) <= .90
            or abs(t+h/2-12*scale) > 3
            or abs(left+l+w/2-value.x+6.5*len(value.text.removeprefix("T"))*scale) > 6):
        return False
    # Preserve the original connected rim and hole before area-sampling the
    # binary mask onto the same 15-pixel grid as currency_guard.red_trade_icon.
    badge = cv2.resize(red[t:t+h, l:l+w], (15, 15), interpolation=cv2.INTER_AREA)
    mask = cv2.threshold(badge, 127, 255, cv2.THRESH_BINARY)[1]
    return _hollow_trade_center(cv2.copyMakeBorder(mask, 2, 2, 2, 2, cv2.BORDER_CONSTANT)) is not None


def _clear_amount(frame, amount, scale):
    """The printed amount must stand alone between the card's edges."""
    import cv2

    x, y = amount.point
    span, pad = round(120*scale), round(24*scale)
    band = frame[y-pad:y+pad, max(0, x-span):x+span]
    # Gold trade numerals can be brighter in red than in green. A lime
    # purchase affordance has the opposite ordering, even against a glare.
    b, g, r = cv2.split(band)
    if ((g >= 168) & (b <= 100) & (g > r)).sum() >= 28:
        return False
    half, end = round(amount.width/2)+3, round(90*scale)
    for strip in (frame[y-pad:y+pad, max(0, x-end):x-half], frame[y-pad:y+pad, x+half:x+end]):
        if not strip.size or cv2.countNonZero(cv2.inRange(strip, (178, 178, 178), (255, 255, 255))) >= 28:
            return False
    return True


def _card_art(frame, images, name, amount, scale) -> bool:
    """Read the icon independently of the label and printed amount."""
    import cv2
    from ..vision import load_template

    source = CREDIT_ART if name.text == "金币" else TOKEN_ART
    art = load_template(images, *source)
    anchor = (round(amount.x+4*scale), round(amount.y-123*scale))
    if not _peak(frame, art, anchor, (scale,), .94):
        return False
    # Both vertical cyan edges must still enclose label, picture and amount.
    x, y = amount.point
    for side in (-1, 1):
        edge = x+round(side*106*scale)
        strip = frame[y-round(245*scale):y+round(28*scale), edge-8:edge+8]
        if not strip.size or cv2.inRange(strip, (150, 110, 0), (255, 255, 100)).any(axis=1).mean() < .72:
            return False
    return True


def _edge_mark(frame, word, middle):
    """Only allow the bezel handle and the MA9 floating switch off the cards."""
    import cv2

    x, y = word.point
    if (word.text.isdigit() and len(word.text) == 1 and abs(x-middle) < 45
            and word.y-word.height/2 <= 3 and y <= 14 and word.width <= 42):
        cap = frame[:28, x-30:x+30]
        gray = cv2.inRange(cap, (115, 105, 95), (185, 165, 155))
        return .45 <= cv2.countNonZero(gray) / gray.size <= .95
    if word.text == "M9" and frame.shape[1]-x < 90 and 50 < y < frame.shape[0]-160:
        ring = frame[y-45:y+45, x-45:x+45]
        mask = cv2.inRange(ring, (75, 125, 0), (190, 235, 60))
        return any(64 <= w <= 90 and 64 <= h <= 90 and .06 < n/(w*h) < .28
                   for _, _, w, h, n in cv2.connectedComponentsWithStats(mask)[2][1:])
    return False


def _extras(obs, known, caption, middle, sx, sy):
    """Every other word must be on the clipped blueprint or a verified edge mark."""
    occupied = set()
    for word in obs.evidence.words:
        if word in known:
            continue
        if _edge_mark(obs.frame, word, middle):
            slot = "bezel" if word.text.isdigit() else "switch"
        elif (re.fullmatch(r"(?=[A-Z0-9.&/-]*[A-Z]{2})[A-Z0-9.&/-]{2,26}", word.text.upper())
              and -96*sx <= word.x-caption.x <= 52*sx):
            slot = only(offset for offset in (-106, 80, 107)
                        if abs(word.y-obs.frame.shape[0]/2-offset*sy) <= 12)
        else:
            return False
        if slot is None or slot in occupied:
            return False
        occupied.add(slot)
    return True


def _confirmed(frame, reader, word):
    """Re-read the complete word with margin, retaining any attached sign."""
    import cv2

    x, y = word.point
    w, h = round(word.width)+8, round(word.height)+4
    roi = x-w//2, y-h//2, w, h
    if min(roi) < 0 or roi[0]+w > frame.shape[1] or roi[1]+h > frame.shape[0]:
        return False
    patch = frame[roi[1]:roi[1]+h, roi[0]:roi[0]+w]
    if word.text in ("蓝币", "金币", "图纸"):
        if not .28 <= (patch.min(axis=2) > 180).mean() <= .88:
            return False
    elif word.text[0] in "xX×":
        flag = cv2.inRange(patch, (0, 170, 120), (100, 255, 255))
        if not .35 <= cv2.countNonZero(flag)/flag.size <= .92:
            return False
    elif (patch.min(axis=2) > 180).mean() < .01:
        return False
    line = only(reader(frame, roi) or ())
    return bool(line and tuple(line.get("box") or ()) == roi and confidence(line) >= .90
                and compact(line.get("text")) == word.text)


def wide_trade_bundle(obs, images, button, read_line):
    """Confirm the three-card carousel. No pixel or row here supplies a control."""
    import cv2

    layout = action_layout(obs.frame)
    if not layout or not layout.is_ultrawide or read_line is None:
        return None
    if risk_words(obs.rows) != ("蓝币",) or obs.text.count("交易价格:") != 1:
        return None
    left = max(layout.active_left, layout.safe_inset_left)
    right = min(layout.active_right, layout.canvas_width-layout.safe_inset_right)
    middle, cy = (left+right)/2, layout.canvas_height/2
    # Horizontal pitch uses the playable width. The center-relative heights
    # follow the outer canvas. Confirm both transforms against every field.
    sx, sy = (right-left)/1280, layout.active_width/1280
    scale = (sx + sy) / 2
    words = obs.evidence.words

    def field(pattern, x, y, dx=10, dy=8, minimum=.90):
        return only(w for w in words if w.score >= minimum and re.fullmatch(pattern, w.text)
                    and abs(w.x-x) <= dx and abs(w.y-y) <= dy)

    greeting = field("恭喜!?", middle-12, 52, 12, 12, .80)
    heading = field("你获得了这些奖励", middle, 96, 10, 12)
    caption = only(w for w in words if w.text == "交易价格:")
    control = only(w for w in words if w.text == "继续")
    if (not greeting or not heading or not caption or not control or caption.score < .90
            or abs(caption.y-cy-144*sy) > 8 or caption.x < left+45*scale
            or abs(button.point[0]-right+124*scale) > 14 or abs(button.point[1]-2*cy+62*scale) > 10):
        return None
    x = caption.x
    trade = field(r"T?[1-9][0-9]{0,3}", x, cy+168*sy, 14)
    rarity = field("(特殊|稀有|史诗)卡牌", x, cy-168*sy, 15)
    kind = field("图纸", x+84*sx, cy-136*sy)
    quantity = field(r"[xX×][1-9][0-9]?", x+76*sx, cy-111*sy)
    gold = field("金币", x+(283+80)*sx, cy-136*sy, minimum=.94)
    blue = field("蓝币", x+(566+80)*sx, cy-136*sy, minimum=.94)
    coins = field(r"[1-9][0-9]{0,2},[0-9]{3}", x+283*sx, cy+95*sy, minimum=.95)
    tokens = field(r"[1-9][0-9]{0,2}", x+566*sx, cy+95*sy, minimum=.95)
    fields = (caption, trade, rarity, kind, quantity, gold, blue, coins, tokens)
    if not all(fields) or not _extras(obs, (*fields, greeting, heading, control), caption, middle, sx, sy):
        return None
    frame = obs.frame
    body = frame[round(cy-95*sy):button.point[1]-55, round(x+124*sx):button.point[0]+32]
    white = cv2.inRange(body, (190, 190, 190), (255, 255, 255))
    if (cv2.erode(white, cv2.getStructuringElement(cv2.MORPH_RECT, (60, 20))).any()
            or not _marks(frame, images, greeting, heading, button, scale)
            or not _trade_icon(frame, caption, trade, scale)
            or not _card_art(frame, images, gold, coins, scale)
            or not _card_art(frame, images, blue, tokens, scale)
            or not all(_confirmed(frame, read_line, word) for word in fields)):
        return None
    amounts = MilestoneCurrencies(int(coins.text.replace(",", "")), (int(tokens.text),))
    return TradeBundle((*caption.point, trade.text.removeprefix("T")), amounts)
