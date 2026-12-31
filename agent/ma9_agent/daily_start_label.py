"""Strict fail-closed Start-button ticket label verification for Daily Events.

Strips only the template-verified ticket cost digit (including a merged ! for 1) from the green Start button
label — supporting both a single merged OCR box (e.g. ``开始今2``) and a tight
same-row split pair (left ``开始`` with an optional ticket glyph + right-adjacent single digit
``str(expected_cost)`` when ``expected_cost in (1, 2)``).

Any other digit, multi-digit price, currency symbol, or spending keyword inside
the Start button area strictly vetoes and returns ``None``.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from .screen_evidence import center, compact, confidence
from .screen_risk import PRICE_OR_CONFIRMATION, SPEND

# Exclamation is a possible digit 1, never a second icon before another digit.
TICKET_ICON = r"[^\d¥￥$€£元円!！]"
_PAID_LABEL = re.compile(rf"开始{TICKET_ICON}?([12!！])")
# Preserve narrow legacy recognition for zero tickets or a missing cost digit.
_PLAIN_LABEL = re.compile(r"开始[今令又AY🎫😂😄]?(0)?")
_CURRENCY_GLYPH = re.compile(r"[¥￥$€£元円]")
_BTN_VETO = re.compile(
    r"跳过|升级|升星|解锁|补充|补油|补票|加油|兑换|购买|蓝币|点券|支付|付款|花费|消耗|"
    r"PAY|SKIP|UNLOCK|UPGRADE|REFILL|BUY|PURCHASE|TOKEN"
)


def start_label_bounds(layout) -> tuple[float, float, float, float]:
    return layout.bounds_ltrb_to_canvas((1030, 609, 1195, 686), "right", v_anchor="bottom")


def _split_digit_matches_start(
    start_box: tuple[float, float, float, float],
    digit_box: tuple[float, float, float, float],
    scale: float,
) -> bool:
    """Confirm the single ticket digit sits tightly right-adjacent on the same row as Start."""
    sx, sy, sw, sh = start_box
    dx, dy, dw, dh = digit_box
    start_cx, start_cy = sx + sw / 2.0, sy + sh / 2.0
    digit_cx, digit_cy = dx + dw / 2.0, dy + dh / 2.0
    if digit_cx <= start_cx:
        return False
    if dx < sx + sw * 0.55 or dx + dw <= sx + sw - 4.0 * scale:
        return False
    if dx - (sx + sw) > 65.0 * scale:
        return False
    if abs(digit_cy - start_cy) > max(sh, dh) * 0.55:
        return False
    return dw <= 36.0 * scale and dh <= 46.0 * scale


def verified_start_rows(layout, rows: Sequence[Mapping[str, Any]], expected_cost: int) -> list[dict] | None:
    """Remove only the verified ticket digit from a Start label matching ``expected_cost``."""
    if type(expected_cost) is not int or expected_cost not in (0, 1, 2):
        return None
    bx0, by0, bx1, by1 = (
        layout.bounds_ltrb_to_canvas((972, 598, 1215, 690), "right", v_anchor="bottom")
        if layout.is_ultrawide else start_label_bounds(layout)
    )
    scale = float(getattr(layout, "canvas_height", 720)) / 720.0
    clean: list[dict] = []
    start_box: tuple[float, float, float, float] | None = None
    start_has_digit = start_has_icon = requires_split = False
    split_digit_box: tuple[float, float, float, float] | None = None
    extra_button_tokens: list[tuple[str, tuple[float, float, float, float]]] = []

    for word in rows:
        x, y, w, h = word["box"]
        text = compact(word["text"])
        if bx0 < x + w / 2.0 < bx1 and by0 < y + h / 2.0 < by1:
            upper = text.upper()
            if (_CURRENCY_GLYPH.search(text) or _BTN_VETO.search(upper)
                    or PRICE_OR_CONFIRMATION.search(upper) or SPEND.search(upper)):
                return None
            paid = _PAID_LABEL.fullmatch(text) if expected_cost else None
            label = paid or _PLAIN_LABEL.fullmatch(text)
            split = expected_cost and re.fullmatch(rf"开始{TICKET_ICON}?", text)
            if (label or split) and confidence(word) >= (.50 if paid or split else .65):
                if start_box is not None:
                    return None
                requires_split = not paid and (not label or confidence(word) < .65)
                digit = label[1] if label else None
                if digit in ("!", "！"):
                    digit = "1"
                if digit is not None and digit != str(expected_cost):
                    return None
                start_box = (float(x), float(y), float(w), float(h))
                start_has_digit = digit is not None
                start_has_icon = len(text) > 2 + int(start_has_digit)
                clean.append(dict(word, text="开始"))
                continue
            if re.search(r"\d", text) or text in ("!", "！"):
                digit = "1" if text in ("!", "！") else text
                if (expected_cost not in (1, 2) or digit != str(expected_cost)
                        or float(word.get("confidence", 0)) < 0.50 or split_digit_box is not None):
                    return None
                split_digit_box = (float(x), float(y), float(w), float(h))
                continue
            if text:
                extra_button_tokens.append((text, (float(x), float(y), float(w), float(h))))
        clean.append(word)

    if start_box is None or (requires_split and split_digit_box is None):
        return None
    if split_digit_box is not None:
        if start_has_digit or not _split_digit_matches_start(start_box, split_digit_box, scale):
            return None
        # Only permit at most one single-char misread ticket icon strictly between Start and digit.
        if len(extra_button_tokens) + int(start_has_icon) > 1:
            return None
        if extra_button_tokens:
            tok, (tx, _, tw, _) = extra_button_tokens[0]
            tcx = tx + tw / 2.0
            if not re.fullmatch(TICKET_ICON, tok) or not (
                    start_box[0] + start_box[2] * 0.5 <= tcx <= split_digit_box[0] + split_digit_box[2]):
                return None
    elif extra_button_tokens and start_has_digit:
        return None
    return clean


def is_ticket_icon_noise(icon: tuple[int, int], fields, row: Mapping[str, Any], text: str) -> bool:
    """True only for a single-digit OCR artifact on the ticket icon or low-conf Pass badge left of it."""
    if not re.fullmatch(r"[0-9]", text):
        return False
    x, y = icon
    bx, by, w, h = row["box"]
    if (bx + w <= fields[0][0] and abs(bx + w / 2.0 - x) <= 4 and abs(by + h / 2.0 - y) <= 5
            and 12 <= w <= 44 and 12 <= h <= 44):
        return True
    return (bx + w <= x - 18 and float(row.get("confidence", 0)) < 0.25
            and abs(by + h / 2.0 - y) <= 10 and w <= 32 and h <= 32)


def unsafe_button_text(text):
    upper = text.upper()
    return bool(_CURRENCY_GLYPH.search(text) or _BTN_VETO.search(upper) or SPEND.search(upper)
                or PRICE_OR_CONFIRMATION.search(upper) or re.search(r"消费|付费|USD|CNY|EUR", upper)
                or re.sub(r"\D", "", text) not in ("", "0", "1", "2"))


def blocked_fuel_rows(obs, layout, read_part):
    """Two matching local fractions can report fuel without clearing any button veto."""
    from .detail_fuel_italic import fuel_crops
    from .mp_classic_screen import _fuel_box, _parse_fuel_pair
    from .screen_risk import risk_words

    if not read_part:
        return []
    x, y, w, h = _fuel_box(layout)
    prior = [word.text for word in obs.evidence.region((x, y, x+w+1, y+h+1), 0)
             if re.search(r"\d", word.text) and not re.search(r"小时|分|秒|补充", word.text)]
    if len(prior) > 1 or prior and prior[0].startswith("0"):
        return []
    previous = None
    for roi in fuel_crops(layout):
        rows = list(read_part(obs.frame, roi) or ())
        if len(rows) != 1 or risk_words(rows):
            return []
        row = rows[0]
        point = center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        l, t, width, height = roi
        if not point or not (l <= point[0] < l+width and t <= point[1] < t+height):
            return []
        cur, cap = _parse_fuel_pair(rows)
        if (cur is None or confidence(row) < .90 or compact(row["text"]) != f"{cur}/{cap}"
                or prior and not re.fullmatch(fr"{cur}[0-9]?{cap}", prior[0])
                or previous and (previous[:2] != (cur, cap)
                                 or max(abs(a-b) for a, b in zip(point, previous[2])) > 8)):
            return []
        previous = (cur, cap, point)
    return [row]


__all__ = ["TICKET_ICON", "is_ticket_icon_noise", "start_label_bounds", "verified_start_rows"]
