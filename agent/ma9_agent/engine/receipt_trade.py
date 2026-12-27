"""Passive post-race trade-coin conversion pair matcher for ``receipt`` pages.

Handles 1..N overflow blueprint / style-part / collectible cards across 16:9,
20:9, 16:10, and 3:2 viewports where Asphalt 9 converts maxed duplicates into
red-T trade coins (`交易价格:` + `[T] 29`, often OCR'd as `£29`), while strictly
blocking any active purchase/confirmation screen, real currency (`¥/￥/$/€/元`),
colored action buttons, or orphan `£` numbers lacking a verified pink trade pill.
"""
from __future__ import annotations

import re

from ..screen_evidence import center, compact, only
from ..viewport import layout_of_frame
from .evidence import Control, Observation

_TRADE_CAPTION_RE = re.compile(r"^交易价格[:：]?$")
_TRADE_MERGED_VAL_RE = re.compile(r"^[T£fF↑tI]?[1-9]\d{0,4}$")
_TRADE_ICON_ONLY_RE = re.compile(r"^[T£fF↑tI]$")
_TRADE_DIGITS_ONLY_RE = re.compile(r"^[1-9]\d{0,4}$")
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
    import numpy as np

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


def _has_pink_trade_pill(frame, cx: float, cy: float, scale: float) -> bool:
    h, w_img = frame.shape[:2]
    x0, x1 = max(0, round(cx - 38 * scale)), min(w_img, round(cx + 38 * scale))
    y0, y1 = max(0, round(cy - 10 * scale)), min(h, round(cy + 10 * scale))
    pink = frame[y0:y1, x0:x1]
    if pink.size == 0:
        return False
    pb, pg, pr = pink[:, :, 0].astype(int), pink[:, :, 1].astype(int), pink[:, :, 2].astype(int)
    hit = (pb < 168) & (pr > 150) & (pg < 120) & ((pr - pg) > 75)
    return float(hit.mean()) >= 0.35


def _has_red_trade_badge_below(frame, cx: float, cy: float, scale: float) -> bool:
    h, w_img = frame.shape[:2]
    x0, x1 = max(0, round(cx - 42 * scale)), min(w_img, round(cx + 16 * scale))
    y0, y1 = max(0, round(cy + 14 * scale)), min(h, round(cy + 52 * scale))
    sub = frame[y0:y1, x0:x1]
    if sub.size == 0:
        return False
    sb, sg, sr = sub[:, :, 0].astype(int), sub[:, :, 1].astype(int), sub[:, :, 2].astype(int)
    red_t = (sr > 155) & (sg < 95) & (sb < 165) & ((sr - sg) > 80)
    return int(red_t.sum()) >= max(16, round(16 * scale)) and int(red_t.any(axis=1).sum()) >= max(4, round(4 * scale))


def style_part_trade_strip(frame, rows, caption) -> bool:
    """Passive body-kit / style-part card: pink brand tab + white model banner + pink caption + red T + amount."""
    import numpy as np
    from ..currency_guard import red_trade_icon
    from ..viewport import action_layout, template_scales

    layout = action_layout(frame)
    if not layout or caption.score < .90:
        return False
    scales = template_scales(layout.canvas_height)
    x, y = caption.point
    if not 48 <= x <= layout.canvas_width - 48:
        return False
    cy = layout.y_to_canvas(360, "center")
    scale = min(scales, key=lambda s: abs(y - cy - 144 * s))
    if abs(y - cy - 144 * scale) > 8:
        return False
    value = only(w for w in rows.words if w.score >= .85 and re.fullmatch(r"[TfF↑]?[1-9][0-9]{0,3}", w.text)
                 and abs(w.x - x) <= 16 * scale and abs(w.y - (cy + 168 * scale)) <= 8 * scale)
    icon = red_trade_icon(frame, x, round(y + 24 * scale) - 11, scales) if value else None
    if icon is None or (not value.text.isdigit() and abs(value.x - value.width / 2 + 10 - icon) > 9):
        return False
    left_edge = x - 95 * scale
    brand = only(w for w in rows.words if w.score >= .88 and re.fullmatch(r"[A-Z0-9&.-]{2,18}", w.text)
                 and abs((w.x - w.width / 2) - left_edge) <= 16 * scale
                 and abs(w.y - (cy + 78 * scale)) <= 12 * scale)
    model = only(w for w in rows.words if w.score >= .88 and re.fullmatch(r"[A-Z0-9&./-]{2,24}", w.text)
                 and abs((w.x - w.width / 2) - left_edge) <= 16 * scale
                 and abs(w.y - (cy + 106 * scale)) <= 12 * scale)
    if not brand or not model:
        return False
    h, w_img = frame.shape[:2]
    pink = frame[max(0, round(y - 8 * scale)):min(h, round(y + 8 * scale)),
                 max(0, round(x - 36 * scale)):min(w_img, round(x + 36 * scale))]
    bp = frame[max(0, round(brand.y - 8 * scale)):min(h, round(brand.y + 8 * scale)),
               max(0, round(brand.x - brand.width / 2)):min(w_img, round(brand.x + brand.width / 2))]
    mp = frame[max(0, round(model.y - 10 * scale)):min(h, round(model.y + 10 * scale)),
               max(0, round(model.x - model.width / 2)):min(w_img, round(model.x + model.width / 2))]
    if not (pink.size and bp.size and mp.size):
        return False
    pb, pg, pr = pink[:, :, 0].astype(np.int16), pink[:, :, 1].astype(np.int16), pink[:, :, 2].astype(np.int16)
    bb, bg, br = bp[:, :, 0].astype(np.int16), bp[:, :, 1].astype(np.int16), bp[:, :, 2].astype(np.int16)
    return (float(((pb < 160) & (pr > 150) & (pg < 120) & (pr - pg > 78)).mean()) >= .45
            and float(((bb < 150) & (br > 170) & (bg < 110)).mean()) >= .30
            and float((mp.min(axis=2) > 205).mean()) >= .35)


def passive_trade_pairs(obs: Observation, *, is_passive: bool, button: Control | None) -> tuple:
    """Match 1..N verified `(pink '交易价格:' pill + paired red-T value)` pairs on passive receipts."""
    frame = obs.frame
    if frame is None or not is_passive or not _is_white_continue_button(frame, button):
        return ()
    if "蓝币" in obs.text:
        from .receipt_mixed import blueprint_row
        if not obs.once(blueprint_row):
            return ()
    if _FORBID_REAL_MONEY_RE.search(obs.text.upper()):
        return ()
    layout = layout_of_frame(frame)
    scale = layout.canvas_height / 720.0
    words = obs.evidence.words
    matched_words = []
    for cap in words:
        if cap.score < 0.70 or not _TRADE_CAPTION_RE.fullmatch(cap.text):
            continue
        if not (36 <= cap.x <= layout.canvas_width - 36):
            continue
        if not _has_pink_trade_pill(frame, cap.x, cap.y, scale):
            continue
        if not _has_red_trade_badge_below(frame, cap.x, cap.y, scale):
            continue
        if any(
            w is not cap and abs(w.y - cap.y) <= 12 * scale and 32 * scale <= abs(w.x - cap.x) <= 155 * scale
            and re.search(r"\d", w.text)
            for w in words
        ):
            continue
        below = [
            w for w in words
            if w is not cap and w.score >= 0.50
            and abs(w.x - cap.x) <= 42 * scale
            and 8 * scale <= (w.y - cap.y) <= 54 * scale
        ]
        if not below or any(re.search(r"[¥￥$€元.]", w.text) for w in below):
            continue
        merged = [w for w in below if _TRADE_MERGED_VAL_RE.fullmatch(w.text)]
        icons = [w for w in below if _TRADE_ICON_ONLY_RE.fullmatch(w.text)]
        digits = [w for w in below if _TRADE_DIGITS_ONLY_RE.fullmatch(w.text)]
        if len(merged) == 1 and not icons:
            matched_words.extend((cap, merged[0]))
        elif len(icons) == 1 and len(digits) == 1 and icons[0].x < digits[0].x:
            matched_words.extend((cap, icons[0], digits[0]))
    return _rows_matching_words(obs, matched_words)
