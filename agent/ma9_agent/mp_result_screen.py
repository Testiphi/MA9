"""Post-race evidence. No click, recapture or retry authority."""
from __future__ import annotations

from dataclasses import dataclass
import re

import cv2
import numpy as np

from .mp_stats import parse_settlement_rewards
from .viewport import action_layout, layout_of_frame
from .popup_model import CommonPopupKind, PopupActionKind
from .popup_recognition import classify_common_popup
from .screen_evidence import compact, confidence
from .screen_risk import CRITICAL, SPEND


# Pulse phases of the red double-down symbol, with a dark border.
# Keep the gap between the chevrons and the missing vertical stem.
_LOSS_MASKS = tuple(np.array([[int(c) for c in f"{row:016b}"] for row in rows], np.uint8)
                    for rows in (
    (0, 0, 0x300c, 0x381c, 0x3c3c, 0x1e7c, 0x0ff8, 0x07f0, 0x17e4, 0x3bcc,
     0x3d9c, 0x3e3c, 0x1f78, 0x0ff8, 0x07f0, 0x03e0, 0x01c0, 0, 0),
    (0, 4, 0x300c, 0x381c, 0x3e3c, 0x1f7c, 0x1ff8, 0x0ff0, 0x07e0, 0x13e0,
     0x198c, 0x1e3c, 0x0e38, 0x0770, 0x03e0, 0x0180, 0, 0, 0),
    (0, 0, 0, 0, 0, 0, 0x0620, 0x03c0, 0x11c4, 0x388c,
     0x3c1c, 0x3e3c, 0x1f78, 0x0ff8, 0x07f0, 0x03e0, 0x01c0, 0, 0)))


def _lit_loss_symbol(frame):
    x, y = layout_of_frame(frame).point_to_canvas((328, 568), "left", "bottom")
    ink_patch = frame[y:y+26, x:x+29]
    if ink_patch.shape[:2] != (26, 29):
        return False
    b, g, r = cv2.split(ink_patch.astype(np.int16))
    ink = ((r-g > 55) & (r-b > 30)).astype(np.uint8)
    return any(float(cv2.matchTemplate(ink, mask, cv2.TM_CCOEFF_NORMED).max()) >= .88
               for mask in _LOSS_MASKS)


def _verified_loss_result(frame, words, before, *, repeat=False):
    """Disambiguate a red double chevron read as yen inside the score line only."""
    layout = action_layout(frame)
    if type(before) is not int or not layout:
        return None
    labels = set()
    score = None
    for i, w in enumerate(words):
        text = w.get("text", "").strip()
        if not text or float(w.get("confidence", 0)) < .85 or len(w.get("box") or []) != 4:
            continue
        x, y, width, height = w["box"]
        x = layout.x_from_canvas(x, "right" if text == "继续" else "left")
        y = layout.y_from_canvas(y, "bottom")
        if text == "你的排名" and 30 <= x <= 55 and 557 <= y <= 578:
            labels.add("rank")
        if text == "你的用时" and 260 <= x <= 300 and 604 <= y <= 632:
            labels.add("time")
        if text == "继续" and 1010 <= x <= 1050 and 620 <= y <= 646:
            labels.add("continue")
        separator = r"[￥¥]?" if repeat else r"[￥¥]"
        match = re.fullmatch(r"评级分[：:]([1-4],?\d{3})" + separator + r"([1-9]\d?)", text)
        if match and 162 <= x <= 183 and 558 <= y <= 574 and 365 <= x+width <= 405 and height <= 38:
            after, loss = int(match[1].replace(",", "")), int(match[2])
            if after + loss != before or score is not None:
                return None
            score = i, after, loss
    if len(labels) != 3 or score is None:
        return None
    # Both red Vs must be present in the one narrow gap between the
    # white rating and the red loss. A price elsewhere is never edited.
    if not _lit_loss_symbol(frame):
        return None
    x, y = layout.point_to_canvas((910, 610), "right", "bottom")
    blue, green, red = frame[y:y+70, x:x+270].mean(axis=(0, 1))
    if blue > 55 or green < 215 or red < 155:
        return None
    i, after, loss = score
    remaining = "".join(compact(w.get("text")) for j, w in enumerate(words) if j != i).upper()
    if SPEND.search(remaining) or CRITICAL.search(remaining) or re.search("取消|BUY|PAY|CANCEL", remaining):
        return None
    normalized = list(words)
    normalized[i] = {**words[i], "text": f"评级分：{after}下降{loss}"}
    det = classify_common_popup(normalized, frame=frame, allow_settlement=True)
    if (not det or det.kind != CommonPopupKind.SETTLEMENT_CONTINUE
            or det.reason != "bottom_right_settlement_continue"
            or det.action != PopupActionKind.CLICK_TARGET or not det.target
            or not 1020 <= layout.x_from_canvas(det.target[0], "right") <= 1100
            or not 630 <= layout.y_from_canvas(det.target[1], "bottom") <= 680):
        return None
    return det, after, loss


def _finish_identity(words, *, frame=None):
    """Require the player's placement and clock, not the winner's at the top."""
    layout = layout_of_frame(frame)
    ranks, times = [], []
    for word in words:
        if len(word.get("box") or []) != 4 or word.get("confidence", 0) < .90:
            continue
        x, y, _, _ = word["box"]
        x = layout.x_from_canvas(x, "left")
        y = layout.y_from_canvas(y, "bottom")
        text = word["text"].strip()
        if 24 <= x <= 75 and 590 <= y <= 645 and re.fullmatch(r"第[1-8]", text):
            ranks.append(text)
        if 260 <= x <= 305 and 632 <= y <= 665 and re.fullmatch(r"\d\d:[0-5]\d[.:]\d{3}", text):
            times.append(text)
    if len(ranks) == len(times) == 1:
        return ranks[0], times[0]
    return None


def weak_rating_price(frame, words, popup):
    """A reason to discard a frame only. Never erase price text or approve input."""
    from .currency_guard import is_forbidden_purchase_visual
    from .screen_risk import risk_words, store_grid
    if (not popup or popup.kind != CommonPopupKind.FORBIDDEN_PURCHASE
            or popup.reason != "unverified_spend" or not _finish_identity(words, frame=frame)
            or risk_words(words) not in (("¥",), ("￥",)) or store_grid(words, frame=frame)):
        return None
    text = "".join(compact(w.get("text")) for w in words).upper()
    if (CRITICAL.search(text) or re.search("购买|支付|取消|确认|付款|价格|充值|花费|BUY|PAY|CANCEL", text)
            or is_forbidden_purchase_visual(frame)):
        return None
    layout = layout_of_frame(frame)
    rating = button = False
    score = None
    for w in words:
        if len(w.get("box") or []) != 4:
            continue
        x, y, width, height = w["box"]
        right_x = layout.x_from_canvas(x, "right")
        x = layout.x_from_canvas(x, "left")
        y = layout.y_from_canvas(y, "bottom")
        label = compact(w.get("text"))
        conf = float(w.get("confidence", 0))
        if 30 <= x <= 185 and 550 <= y <= 580 and conf >= .9 and re.fullmatch(
                r"(?:你的排名)?评级分[：:][1-4],?\d{3}", label):
            rating = True
        if 1010 <= right_x <= 1050 and 620 <= y <= 646 and conf >= .9 and label == "继续":
            button = True
        if (315 <= x <= 350 and 555 <= y <= 582 and x+width <= 405 and height <= 36
                and 0 < conf < .80 and re.fullmatch(r"[￥¥][1-9]\d?", label)):
            score = conf
    return score if rating and button else None


def rating_recheck(row, frame, words, popup):
    score = weak_rating_price(frame, words, popup)
    if score is None:
        return False
    history = row.setdefault("rating_price_confidence", [])
    if len(history) >= 6:
        return False
    history.append(round(score, 4))
    return True


def _conversion_transition(det, words):
    """Recognize a fading duplicate-card notice for passive observation only."""
    if (not det or det.kind != CommonPopupKind.FORBIDDEN_PURCHASE
            or det.reason != "unresolved_spend_overlay" or det.action != PopupActionKind.ABORT_SAFE):
        return False
    return conversion_notice(words, "蓝币")


def conversion_notice(words, currency, *, frame=None):
    """Recognize a complete automatic conversion notice only for passive waiting."""
    lines = [re.sub(r"\s+", "", str(w.get("text", ""))) for w in words]
    if currency not in ("金币", "蓝币") or not {"红币", currency, "继续"}.issubset(lines):
        return False
    if currency == "金币":
        # OCR reading order may interleave the adjacent balance with a wrapped
        # notice. Separate numeric fields from prose, without deleting unknown
        # text. Only a weak, isolated glyph inside the earned amount strip can
        # be artwork. The full raw risk and purchase checks have already run.
        from .screen_evidence import Evidence, only
        items = Evidence.for_frame(words, frame).words
        label = only(w for w in items if w.text == "红币" and w.score >= .90)
        gain = only(w for w in items if re.fullmatch(r"\+[1-9][0-9,]*", w.text) and w.score >= .90)
        if not label or not gain or label.x >= gain.x or abs(label.y - gain.y) > max(label.height, gain.height):
            return False
        glyph = only(w for w in items if re.fullmatch("[A-Za-z]", w.text) and 0 < w.score < .5
                     and label.x < w.x < gain.x and abs(w.y - gain.y) <= w.height
                     and w.height > gain.height and .75 <= w.width / w.height <= 1.35)
        if glyph and lines.count(glyph.text) == 1:
            lines.remove(glyph.text)
        lines = [line for line in lines if not re.fullmatch(r"[0-9,+]+", line)]
    caption = "".join(lines)
    notice = "你获得了满级车辆的额外图纸，或重复的独特奖励。多余的卡牌将被兑换为红币。"
    title = "你获得了这些奖励" if "你获得了这些奖励" in caption else "你获得了这些"
    if currency == "金币":
        caption = re.sub("恭喜[!！]", "", caption, count=1)
    for label in (notice, "红币", currency, "继续", title):
        if label not in caption:
            return False
        caption = caption.replace(label, "", 1)
    return not caption if currency == "金币" else bool(re.fullmatch(r"[0-9,+]*[0-9]", caption))


@dataclass(frozen=True)
class ResultObservation:
    """Result evidence is independent of a popup's name or action."""
    confirmed: bool
    values: dict
    standings: bool
    rewards: bool
    promotion: bool
    opening: bool
    token: bool

    @classmethod
    def read(cls, words, *, frame=None):
        text = "".join(compact(w.get("text")) for w in words if confidence(w, 1.) >= .7).upper()
        parsed = parse_settlement_rewards(words, frame=frame)
        standings = "你的用时" in text and "你的排名" in text
        rewards = "比赛奖励" in text or "总金币" in text
        result = (any(t in text for t in ("比赛奖励", "RACEREWARDS", "你的用时", "YOURTIME"))
                  or (parsed["race_time"] and parsed["finish_rank"]))
        values = {k: v for k, v in parsed.items() if v is not None} if result else {}
        return cls(
            confirmed=bool(values) or ("总金币" in text and "比赛奖励" in text),
            values=values, standings=standings, rewards=rewards,
            promotion="晋级奖励" in text and "晋级宝箱" in text,
            opening="你获得了这些奖励" in text and "点击任意位置跳过" in text,
            token="蓝币" in text,
        )


def clean_total_coins(frame, rows, values: dict, read_line) -> dict:
    """Re-read ``总金币`` digits past yellow coin-icon bleed (e.g. ``©4,200`` OCR'd as ``14,200``)."""
    coins = values.get("coins_earned")
    if frame is None or read_line is None or type(coins) is not int:
        return values
    from .mp_stats import _parse_int_token

    layout, (fh, fw) = layout_of_frame(frame), frame.shape[:2]
    for r in rows:
        box = r.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        bx, by, bw, bh = (int(round(v)) for v in box)
        if not (bw >= 24 and bh >= 16 and 0 <= layout.x_from_canvas(bx + bw / 2.0, "left") <= 320
                and 490 <= layout.y_from_canvas(by + bh / 2.0, "bottom") <= 625
                and _parse_int_token(str(r.get("text", "")), lo=100, hi=250_000) == coins):
            continue
        patch = frame[max(0, by):min(fh, by + bh), max(0, bx):min(fw, bx + min(bw // 3, 24))]
        if patch.size == 0:
            return values
        cols = ((patch[:, :, 2] > 180) & (patch[:, :, 1] > 150) & (patch[:, :, 0] < 80)).sum(axis=0) >= 3
        if not cols[:min(10, len(cols))].any():
            return values
        nx = bx + max(i for i, hit in enumerate(cols) if hit) + 2
        nw = min(bx + bw - nx, fw - nx)
        if nw < 16 or nx >= fw:
            return values
        crop = (nx, max(0, by), nw, min(bh, fh - max(0, by)))
        try:
            clean_rows = list(read_line(frame, crop, model="english_v4") or ())
        except TypeError:
            clean_rows = list(read_line(frame, crop) or ())
        if len(clean_rows) == 1 and float(clean_rows[0].get("confidence", 0.0)) >= 0.85:
            val = _parse_int_token(str(clean_rows[0].get("text", "")), lo=100, hi=250_000)
            if val is not None:
                return {**values, "coins_earned": val}
        return values
    return values
