"""Single free claim on the season rollover notice. No store or pass unlock actions."""
from __future__ import annotations

import re

import cv2
import numpy as np

from .common_popups import CommonPopupKind, PopupActionKind, classify_common_popup
from .currency_guard import SpendDecisionStatus
from .gauntlet_guard import Sample, reject_risk
from .mp_stats import parse_top_bar_currencies
from .popup_vision import season_banner_art
from .viewport import action_layout, layout_of_frame, snapshot_canvas
from .screen_evidence import Evidence, center, compact, confidence, only
from .screen_risk import PRICE_OR_CONFIRMATION, reminder_conflict, risk_words


_COPY = "奖励等您领取,来看看有什么新内容吧!记得购买全新传奇通行证,充分体验各种福利,领取专属奖励。"
_TITLE = re.compile(r"[一-鿿A-Za-z0-9·]{2,18}:第[一二三四五六七八九十0-9]{1,3}赛季已结束!")


def banner_reference(frame, words):
    """Bind a progress notice and the following unobstructed menu to the same balances."""
    if not season_banner_art(frame, words):
        return
    evidence = Evidence.read(words)
    if (risk_words(words) or reminder_conflict(evidence) or PRICE_OR_CONFIRMATION.search(evidence.all_text)
            or re.search("不再提示|付费|升级|领取|登录|更新|商店|消费|定价|激活|提交|出售|扣除", evidence.all_text)):
        return
    values = parse_top_bar_currencies(words, frame=frame)
    if (None not in values.values() and values == parse_top_bar_currencies(reversed(words), frame=frame)):
        return values["blue_tokens"], values["coins"]


def pack_notice(frame, words, popup):
    """A blue progress overlay can only delay input. Never clear or click the blocked modal."""
    if (not popup or popup.kind != CommonPopupKind.FORBIDDEN_PURCHASE or popup.target
            or popup.reason != "forbidden_purchase_no_safe_dismiss" or not popup.currency_verdict):
        return False
    verdict = popup.currency_verdict
    cues = verdict.evidence
    if (verdict.status != SpendDecisionStatus.BLOCKED_BLUE_TOKEN or verdict.detected_cost is not None
            or not cues.get("right_blue_token_hit")
            or any(cues.get(k) for k in ("matched_keywords", "has_currency_symbol", "visual_hit",
                                         "left_is_cancel", "right_looks_like_price"))):
        return False
    layout = action_layout(frame)
    if not layout:
        return False
    rows = Evidence.for_frame(words, frame)
    def footer(left, top, right, bottom):
        return layout.bounds_ltrb_to_canvas((left, top, right, bottom), "center", v_anchor="bottom")
    return bool(rows.unique(footer(251, 578, 380, 650), {"开启卡牌包:20/20个"}, .92)
                and rows.unique(footer(208, 638, 348, 695), {"已完成√", "已完成"}, .85)
                and any(re.fullmatch(r"还差\d+点传奇点数就能达到", w.text)
                        for w in rows.region(footer(897, 570, 1155, 642), .88))
                and banner_reference(frame, words))


def _single_button(frame):
    layout = action_layout(frame)
    if not layout:
        return False
    dx, dy = layout.point_to_canvas((0, 0), "center", "center")
    frame = frame[dy:, dx:]
    for y, ratio in ((104, .78), (614, .94)):
        b, _, r = frame[y:y+2, 134:1145].transpose(2, 0, 1)
        if np.mean((b < 98) & (r > 120)) < ratio:
            return False
    b, g, r = frame[490:558, 496:779].transpose(2, 0, 1)
    if np.mean((b < 110) & (g > 165) & (r > 200)) < .89:
        return False
    for x in (258, 830):
        if np.mean(frame[490:558, x:x+172].max(axis=2) < 112) < .78:
            return False
    return True


def season_claim(frame, words):
    """Return the OCR claim and a private multi-frame binding, never authorize a generic dismissal."""
    if not _single_button(frame):
        return
    raw = classify_common_popup(words, frame=frame, allow_settlement=True)
    if (not raw or raw.kind != CommonPopupKind.FORBIDDEN_PURCHASE
            or raw.reason != "unresolved_spend_overlay" or raw.target or raw.currency_verdict):
        return
    # The promotional sentence is a fixed, single, full-width line of fine print.
    # No substring replacements. Keep all other detections, including weak words.
    caption = only(row for row in words if compact(row.get("text")) == _COPY)
    if not caption or confidence(caption) < .96 or not center(caption.get("box")):
        return
    layout = layout_of_frame(frame)
    def panel(left, top, right, bottom):
        return layout.bounds_ltrb_to_canvas((left, top, right, bottom), "center", v_anchor="center")
    x, y, width, height = caption["box"]
    x, y = layout.x_from_canvas(x, "center"), layout.y_from_canvas(y, "center")
    if not (212 <= x <= 248 and 428 <= y <= 441 and 774 <= width <= 842 and 16 <= height <= 32):
        return
    remainder = [r for r in words if r is not caption]
    evidence = Evidence.for_frame(remainder, frame)
    if (risk_words(remainder) or reminder_conflict(evidence) or PRICE_OR_CONFIRMATION.search(evidence.all_text)
            or re.search("不再提示|升星|补充|解锁|升级|付费|广告|更新|商店|买|换购|开通|激活|绑卡|扣除|"
                         "立即|半价|折|刷新|跳过|重试|已断开|稍后|UPDATE|SHOP|ACTIVATE", evidence.all_text)
            or any(60 < w.y < layout.y_to_canvas(609, "center") and not w.inside(panel(135, 241, 1145, 609))
                   and not w.inside(panel(550, 140, 730, 235)) and re.search(r"\d{2,}|%", w.text)
                   for w in evidence.words)):
        return
    body = list(evidence.region(panel(135, 241, 1145, 609), 0))
    if len(body) != 3:
        return
    title, welcome, claim = sorted(body, key=lambda w: w.y)
    if (min(w.score for w in body) < .90 or not _TITLE.fullmatch(title.text)
            or not title.inside(panel(565, 287, 707, 332))
            or welcome.text != "欢迎来到新赛季!" or not welcome.inside(panel(607, 337, 676, 383))
            or claim.text != "领取" or not claim.inside(panel(615, 510, 666, 540))
            or evidence.all_text.count("领取") != 1):
        return
    clean = classify_common_popup(remainder, frame=frame, allow_settlement=True)
    if (not clean or clean.kind != CommonPopupKind.PRIME_PASS_OVER
            or clean.action != PopupActionKind.CLICK_TARGET or clean.target != claim.point):
        return
    reject_risk(Sample(frame, remainder, None, None), popup=clean)
    # Only the dimmed background bar is exposure-corrected, for the balance
    # parser. Both cost classifiers and the action use the original pixels.
    x = round(layout.x_to_canvas(638, "right"))
    if x < 0 or frame[:64, x:x+46].max() > 95:
        return
    bar = snapshot_canvas(frame)
    bar[:64] = cv2.convertScaleAbs(frame[:64], alpha=4.)
    values = parse_top_bar_currencies(words, frame=bar)
    if (values != parse_top_bar_currencies(reversed(words), frame=bar)
            or any(type(values.get(k)) is not int for k in ("blue_tokens", "coins"))):
        return
    return claim.point, (title.text, values["blue_tokens"], values["coins"])
