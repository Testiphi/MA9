"""Page changes and passive trade strips in earned promotion chests."""
from __future__ import annotations

import re

import cv2

from .currency_guard import is_forbidden_purchase_visual, red_trade_icon
from .popup_model import CommonPopupKind, PopupActionKind
from .reward_controls import EarnedReveal
from .screen_evidence import Evidence, only
from .screen_risk import PRICE_OR_CONFIRMATION, risk_words, store_grid
from .viewport import action_layout, template_scales


class PromotionPages:
    """Keep only small thumbnails for this race. A glow is not a new receipt."""
    def __init__(self):
        self.closed = []
        self.reveal = EarnedReveal()

    @staticmethod
    def _strip(frame):
        area = action_layout(frame).bounds_ltrb_to_canvas
        l, t, r, b = area((112, 250, 1056, 487), "center", v_anchor="center")
        return cv2.resize(frame[t:b, l:r], (32, 8), interpolation=cv2.INTER_AREA)

    def remember(self, frame):
        self.closed.append(self._strip(frame))
        self.reveal = EarnedReveal()

    def distinct(self, frame):
        strip = self._strip(frame)
        return all((cv2.absdiff(strip, old).mean(axis=2) > 30).mean() >= .15 for old in self.closed)


def diamond_page(row):
    """A second cards page is valid only immediately after the first verified one."""
    lobby = row.get("lobby") or {}
    if (row.get("promotion_claims") != ["钻石"] or row.get("promotion_observed") is not True
            or row.get("league_preview_closed") is not True or row.get("purchase_guard")
            or lobby.get("league_source") != "rating_threshold" or lobby.get("league") != "翡翠"
            or row.get("player_league") != "翡翠" or lobby.get("title")):
        return None
    if not row.get("promotion_receipts") and not row.get("promotion_receipt") and not row.get("diamond_pages"):
        return 1
    if (row.get("promotion_receipts") == ["cards"] and row.get("promotion_receipt") == "cards"
            and row.get("diamond_pages") == [1]):
        return 2
    return None


def mixed_strips(frame, labels, page):
    """Verify three fixed slots, including the non-maxed blueprint and both T stamps."""
    layout = action_layout(frame)
    if not layout or page not in (1, 2):
        return None
    ev = Evidence.for_frame(labels, frame)
    if (ev.all_text.count("交易价格:") != 2 or ev.all_text.count("图纸") != 3
            or ev.all_text.count("继续") != 1 or ev.all_text.count("你获得了这些奖励") != 1):
        return None
    captions = [w for w in ev.words if w.text == "交易价格:" and w.score >= .95]
    if len(captions) != 2:
        return None
    scales = template_scales(frame.shape[0])
    cx, cy = layout.point_to_canvas((640,360),"center",v_anchor="center")
    scale = min(scales, key=lambda s: abs(captions[0].y-cy-144*s))
    # The first page has one progress bar at the left and two 40s.
    # The second has two stacks of three and the progress bar at the right.
    amounts = (0,40,40) if page == 1 else (120,120,0)
    result = []
    for index, amount in enumerate(amounts):
        x = cx + (index-2)*283*scale

        def field(dx, dy, pattern, score, tol=13):
            return only(w for w in ev.words if abs(w.x-x-dx*scale) <= tol*scale
                        and abs(w.y-cy-dy*scale) <= 9*scale
                        and w.score >= score and re.fullmatch(pattern,w.text))

        if (not field(0,-168,"(?:史诗|稀有)卡牌",.93) or not field(84,-136,"图纸",.90)
                or not field(76,-111,"[Xx×]" + ("3" if amount == 120 else "1"),.70)):
            return None
        if not amount:
            bar = field(16,157,r"[0-9]{1,2}/[1-9][0-9]?",.94)
            if not bar:
                return None
            cur, total = map(int,bar.text.split("/"))
            if cur >= total:
                return None
            continue
        tag = field(0,144,"交易价格:",.95,8)
        value = field(4,168,"[T£]?"+str(amount),.70)
        if not tag or not value:
            return None
        area = (x-66*scale, cy+132*scale, x+66*scale, cy+185*scale)
        if any(w not in (tag, value) for w in ev.region(area, 0)):
            return None
        tx,ty = tag.point
        top = round(ty+24*scale)-11
        icon = red_trade_icon(frame,tx,top,scales)
        if icon is None or abs(value.y-ty-24*scale) > 4:
            return None
        if "£" in value.text and (not 0 < value.score < .90
                                  or abs(value.x-value.width/2+11*scale-icon) > 6):
            return None
        result.append((tx,ty,icon,top,str(amount)))
    return result


def weak_overlay(frame, labels, popup, page):
    """The disputed frame cannot be used to tap. Bind a fresh read to these exact slots."""
    if (page != 1 or not popup or popup.kind != CommonPopupKind.FORBIDDEN_PURCHASE
            or popup.action != PopupActionKind.ABORT_SAFE or popup.reason != "reward_spend_overlay"
            or risk_words(labels) != ("£",) or store_grid(labels,frame=frame)
            or is_forbidden_purchase_visual(frame)):
        return None
    ev = Evidence.for_frame(labels,frame)
    rest = ev.all_text.replace("交易价格:", "")
    suspect = only(w for w in ev.words if w.text == "£40" and .70 <= w.score < .90)
    if (not suspect or PRICE_OR_CONFIRMATION.search(rest)
            or sum(bool(str(w.get("text") or "").strip()) for w in labels) != len(ev.words)
            or re.search("升级|升星|抽取|解锁|跳过|刷新|领取|商店|消费|付费",rest)):
        return None
    marks = mixed_strips(frame, labels, page)
    if (marks and _native_amount_boxes(frame, marks) and
            any(abs(suspect.x-tx) <= 14 and abs(suspect.y-top-11) <= 4
                and abs(suspect.x-suspect.width/2+11-icon) <= 6 for tx,_,icon,top,_ in marks)):
        return marks
    return None


def _native_amount_boxes(image, marks):
    # This numeral crop applies only to the unscaled, centred receipt.
    layout = action_layout(image)
    return bool(layout and all(abs(layout.y_from_canvas(y, "center")-504) <= 3
                               and layout.active_left <= icon-12 and icon+37 <= layout.active_right
                               and 0 <= top <= layout.canvas_height-23 for _, y, icon, top, _ in marks))


def review_amounts(image, strips, read_line):
    """Check raw amounts first. Enhance only the two number lines for separate page OCR."""
    if len(strips) != 2 or not _native_amount_boxes(image, strips):
        return None
    alt = image.copy()
    for _, _, icon, top, expected in strips:
        roi = (icon+8,top,28,22)
        glyph = only(read_line(image,roi))
        if (expected != "40" or not glyph or glyph.get("text") != expected
                or glyph.get("confidence",0) < .95 or tuple(glyph.get("box") or ()) != roi):
            return None
        patch = alt[top:top+23,icon-12:icon+37]
        gray = cv2.cvtColor(patch,cv2.COLOR_BGR2GRAY)
        patch[:] = cv2.cvtColor(cv2.convertScaleAbs(gray,alpha=1.4),cv2.COLOR_GRAY2BGR)
    return alt
