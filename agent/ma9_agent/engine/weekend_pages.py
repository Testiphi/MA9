"""Declarative ``PagePack("weekend_rewards")`` for post-race reward cards & triple overlays.

Covers ``series.weekend`` (多人右·周末对决) and shared multiplayer post-race screens:
1. ``triple_offer``: Post-race X3 coin-multiplier overlay (both slide-in fade frames
   where ``继续`` has not yet morphed to ``错失机会`` and ready ``错失机会`` frames),
   with an opt-in claim only for a verified ad-free multiplier.
2. ``weekend_reward_card``: Post-race ranking/league/milestone/promotion-chest claim
   cards (``排名奖励`` / ``联赛奖励`` / ``晋级宝箱`` / ``里程碑奖励`` / ``周末奖励``)
   with gold/white CTA pixel proof and card-level ``蓝币``/``交易价格`` verification.
3. Read-only helpers for ended Weekend hub claim detection and 16:10 tablet
   ``晋级奖励`` fallback where ``蓝币`` OCR confidence dips to 0.85..0.89.
"""
from __future__ import annotations

from functools import partial
from pathlib import Path
import re
from typing import Any

import cv2
import numpy as np

from ..currency_guard import has_blue_token_pixels
from ..mp_closed import _placement, closed_cards
from ..mp_event_pool import Event
from ..mp_event_screen import TRIAL_TIERS
from ..mp_result_screen import clean_total_coins
from ..screen_evidence import center, compact, confidence, only
from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND, store_grid
from ..viewport import action_layout, capture_overlay, layout_of_frame
from ..vision import control_pixels
from .common_pages import CONTINUE_AREA, RIGHT_BOTTOM, _back, _continue, _hud, _result, _rows_of, _tabs, _wallet
from .evidence import Control, Observation, PageRead, PageSpec, Risk, assess_risk, purchase_visual
from .menu_evidence import _button_face, button_risk
from .page_pack import PagePack
from .receipt_trade import passive_trade_pairs

_TRIPLE_HEADLINE = re.compile(r"立刻获得三倍|获得三倍|三倍金币|3倍金币|三倍奖励|3倍奖励|TRIPLECOINS|3XCOINS")
_TRIPLE_TOKEN = re.compile(r"^[X×]3》?$|^[3]X$|^[3三]倍$")
_TRIPLE_AMOUNT = re.compile(r"^[Q@C》>0O]?([1-9]\d{0,2},\d{3}|[1-9]\d{3,6})$")
_TRIPLE_FORBID = re.compile(
    r"退出比赛|放弃比赛|确认退出|购买|充值|支付|付款|点券|蓝币|代币|补油|补票|礼包|商店|商城|"
    r"确认|取消|是否|异地登录|并行存取|另一台设备|其他设备|[¥￥$€]|"
    r"BUY|PURCHASE|PAY|CONFIRM|CANCEL|SHOP|STORE|REFILL|TOKEN"
)
_DECLINE_LABELS = frozenset({"错失机会", "放弃", "MISS OUT", "NO THANKS"})
_AD_CUE = re.compile(r"广告|廣告|观看|觀看|视频|視頻|播放|影音|AD|WATCH|VIDEO|PLAY|SPONSOR|[▶▷►▸]", re.I)
_FORBID_CARD = re.compile(
    r"购买|充值|支付|付款|选购|礼包|商店|商城|开包|再抽|确认|确定|是否|取消|重试|账号|"
    r"升星|升级|解锁|刷新|兑换|广告|观看|售价|放弃|补油|补票|门票|点券|"
    r"[¥￥$€]|BUY|PURCHASE|PAY|SHOP|STORE|CONFIRM|CANCEL|PRICE"
)
_LEAGUES = (*TRIAL_TIERS, "青铜", "白银", "黄金", "白金", "铂金", "钻石", "传奇")
_XP_GLINT_MARKS = frozenset({"£", "¥", "$", "€"})


def _is_gold_cta(frame, point: tuple[int, int]) -> bool:
    if frame is None or not hasattr(frame, "shape"):
        return False
    h, w = frame.shape[:2]
    scale = layout_of_frame(frame).canvas_height / 720.0
    dx, dy = max(24, round(92 * scale)), max(10, round(15 * scale))
    x, y = round(point[0]), round(point[1])
    if x < dx or x + dx > w or y < dy or y + dy > h:
        return False
    b, g, r = control_pixels(frame, frame[y - dy:y + dy, x - dx:x + dx]).transpose(2, 0, 1)
    return float(((b < 70) & (g > 170) & (r > 215)).mean()) >= 0.70


def _is_white_or_lime_cta(frame, point: tuple[int, int]) -> bool:
    if frame is None or not hasattr(frame, "shape"):
        return False
    h, w = frame.shape[:2]
    scale = layout_of_frame(frame).canvas_height / 720.0
    dx, dy = max(24, round(72 * scale)), max(10, round(16 * scale))
    x, y = round(point[0]), round(point[1])
    if x < dx or x + dx > w or y < dy or y + dy > h:
        return False
    patch = frame[y - dy:y + dy, x - dx:x + dx]
    b, g, r = control_pixels(frame, patch).transpose(2, 0, 1)
    white = float(((b >= 195) & (g >= 200) & (r >= 200)).mean()) >= 0.50
    lime = float(((b < 110) & (g > 175) & (r > 115)).mean()) >= 0.50
    return white or lime


def _xp_crest_glint_present(obs: Observation) -> bool:
    """Detect a lone weak currency glyph inside the top-right XP crest (wait-only)."""
    if obs.frame is None or "名人堂每日经验上限" not in obs.text:
        return False
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas
    slot = area((957, 55, 1021, 122), "right", v_anchor="top")
    band = area((888, 45, 1080, 123), "right", v_anchor="top")
    if any(re.search(r"\d", w.text) for w in obs.evidence.region(band, 0.0)):
        return False
    glints = [
        w for w in obs.evidence.region(slot, 0.0)
        if w.text in _XP_GLINT_MARKS and 0.0 < w.score < 0.25
        and min(w.width, w.height) >= 20 and 0.70 * w.height <= w.width <= 1.35 * w.height
    ]
    return len(glints) == 1


def _parse_triple_coins(obs: Observation) -> int | None:
    if obs.frame is None:
        return None
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((605, 465, 905, 620), "center", v_anchor="center")
    vals = []
    for word in obs.evidence.region(area, 0.80):
        m = _TRIPLE_AMOUNT.fullmatch(word.text)
        if m:
            vals.append(int(m.group(1).replace(",", "")))
    return vals[0] if len(set(vals)) == 1 else None


def _decline_clean(obs: Observation, btn: Control, *, check_ad_distance: bool = False) -> bool:
    if obs.frame is None:
        return False
    x, y = round(btn.point[0]), round(btn.point[1])
    w, h = btn.size
    box = capture_overlay(obs.frame)
    if box and box[0] < x + w // 2 + 12 and box[2] > x - w // 2 - 12 and box[1] < y + h // 2 + 12 and box[3] > y - h // 2 - 12:
        return False
    if has_blue_token_pixels(obs.frame, (max(0, x - w // 2), max(0, y - h // 2), w, h), min_hits=5)[0]:
        return False
    for word in obs.evidence.words:
        txt = compact(word.text).upper()
        if check_ad_distance and any(k in txt for k in ("观看广告", "看广告", "免费", "WATCHAD")):
            if abs(word.x - x) <= 90 and abs(word.y - y) <= 45:
                return False
        if abs(word.x - x) <= w / 2 + 14 and abs(word.y - y) <= h / 2 + 10:
            if txt not in {s.replace(" ", "") for s in _DECLINE_LABELS}:
                if re.search(r"\d|[¥￥$€£]|广告|观看|免费|购买|蓝币|点券|支付|确认|取消", txt):
                    return False
    return True


def clean_triple_decline(obs: Observation, *, allow_center_modal: bool = False) -> Control | None:
    """Locate a clean ``错失机会`` or ``放弃`` decline control, never an ad CTA or bottom-bar nav."""
    if (obs.frame is None or obs.once(_hud) or obs.once(_tabs) >= 3
            or purchase_visual(obs.frame) or store_grid(obs.rows, frame=obs.frame)
            or _TRIPLE_FORBID.search(obs.text.upper())):
        return None
    btn = _continue(obs, *_DECLINE_LABELS)
    if btn is not None and _decline_clean(obs, btn):
        return btn
    if allow_center_modal:
        cand = obs.button(_DECLINE_LABELS, (260, 460, 1020, 704), anchor="center", v_anchor="bottom", threshold=0.88)
        if cand is not None and _decline_clean(obs, cand, check_ad_distance=True):
            return cand
    return None


def _play_triangle(frame):
    """A play glyph may have no OCR row, including an outline inside a circle."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    for level in (90, 180):
        mask = cv2.threshold(gray, level, 255, cv2.THRESH_BINARY)[1]
        for contour in cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
            _, _, w, h = cv2.boundingRect(contour)
            if not (7 <= h <= .14 * len(gray) and .5*h <= w <= 1.4*h):
                continue
            poly = cv2.approxPolyDP(contour, .055 * cv2.arcLength(contour, True), True)
            if len(poly) == 3:
                a, b, tip = sorted(poly[:, 0].tolist())
                if b[0]-a[0] < .22*w and abs(tip[1]-(a[1]+b[1])/2) < .22*h:
                    return True
    return False


def clean_triple_free_claim(obs: Observation) -> Control | None:
    """Prove the printed offer independently of the per-round permission."""
    frame = obs.frame
    if (not obs.complete or obs.ocr_reused or obs.reused_from is not None or not action_layout(frame)
            or _AD_CUE.search(obs.text) or _TRIPLE_FORBID.search(obs.text)
            or purchase_visual(frame) or store_grid(obs.rows, frame=frame)
            or assess_risk(obs.rows, frame).level != Risk.CLEAR or not _parse_triple_coins(obs)):
        return None
    # A price with no usable box cannot be proven outside the claim button.
    height, width = frame.shape[:2]
    if any(not compact(row.get("text")) or confidence(row) < 0
           or not center(row.get("box"), max_width=width, max_height=height) for row in obs.rows):
        return None
    words = obs.evidence.words
    if _AD_CUE.search("".join(w.text for w in sorted(words, key=lambda w: (w.y, w.x)))):
        return None
    word = only(w for w in words if w.text == "免费")
    if not word or not .92 <= word.score <= 1:
        return None
    if not _TRIPLE_HEADLINE.search(obs.text) and not any(
            _TRIPLE_TOKEN.fullmatch(w.text.upper()) and w.score >= .75 for w in words):
        return None
    face = _button_face(frame, *word.point)
    if (not face or button_risk(obs, word.point, button_rect=face)
            or has_blue_token_pixels(frame, face, step_x=1, step_y=1, min_hits=1)[0]):
        return None
    x, y, w, h = face
    if (abs(word.x-x-w/2) > .18*h or abs(word.y-y-h/2) > .18*h
            or word.width > w or word.height > h or word.y < .5*frame.shape[0]
            or any(other is not word and abs(other.x-x-w/2) < (w+other.width)/2+.12*h
                   and abs(other.y-y-h/2) < (h+other.height)/2+.12*h for other in words)):
        return None
    patch = frame[y:y+h, x:x+w]
    blue, green, red = np.moveaxis(patch, 2, 0)
    bright = (blue < 125) & (green >= 175) & ((red >= 215) | ((green >= 195) & (red >= 90)))
    if patch.min(axis=2).mean() >= 175 or bright.mean() < .85 or _play_triangle(frame):
        return None
    # Even a missed price or icon leaves extra ink outside the centered caption.
    margin = round(.1*h)
    ink = (~bright).astype(np.uint8)
    ink[max(0, (h-word.height)//2-margin):(h+word.height)//2+margin,
        max(0, (w-word.width)//2-margin):(w+word.width)//2+margin] = 0
    if cv2.erode(ink, np.ones((2, 2), np.uint8)).any():
        return None
    # Gateway's CONTINUE policy uses the claim action. The only printed caption accepted above is 免费.
    return Control("领取", word.point, (w, h))


def triple_offer(obs: Observation, *, read_line=None) -> PageRead | None:
    """Post-race X3 coin-multiplier overlay (embedded card or modal; fading-in or ready)."""
    if obs.once(_hud) or obs.once(_tabs) >= 3:
        return None
    upper = obs.text.upper()
    has_headline = bool(_TRIPLE_HEADLINE.search(upper))
    has_token = False
    if not has_headline and obs.frame is not None:
        center_area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((450, 180, 920, 600), "center", v_anchor="center")
        has_token = any(_TRIPLE_TOKEN.fullmatch(w.text.upper()) and w.score >= 0.75
                        for w in obs.evidence.region(center_area, 0.75))
    has_cta_cue = any(k in obs.text for k in ("观看广告", "免费", "错失机会", "放弃"))
    if not (has_headline or (has_token and has_cta_cue)):
        return None
    result_seen = obs.once(_result)
    has_race_ctx = bool(
        result_seen.rewards or result_seen.confirmed
        or any(k in obs.text for k in ("比赛奖励", "总金币", "你的用时", "排名"))
        or ("观看广告" in obs.text and any(k in obs.text for k in ("错失机会", "放弃")))
        or (has_headline and ("观看广告" in obs.text or "免费" in obs.text))
    )
    if not has_race_ctx:
        return None
    explicit_ad = bool(
        has_headline and ("观看广告" in obs.text or "免费" in obs.text)
        and obs.frame is not None and not purchase_visual(obs.frame)
        and not store_grid(obs.rows, frame=obs.frame) and not _TRIPLE_FORBID.search(upper)
    )
    refuse = clean_triple_decline(obs, allow_center_modal=explicit_ad)
    back_ctrl = _back(obs).get("返回") if (refuse is None and explicit_ad) else None
    triple_coins = _parse_triple_coins(obs)
    values = clean_total_coins(obs.frame, obs.rows, result_seen.values, read_line)
    ad_free = "免费" in obs.text and not _AD_CUE.search(obs.text)
    facts = dict(
        values,
        offer_kind="triple",
        multiplier=3,
        triple_coins=triple_coins,
        ad_free=ad_free,
        explicit_ad_overlay=explicit_ad,
        decline_label=refuse.label if refuse is not None else None,
        fading=(refuse is None),
    )
    controls = {"错失机会": refuse} if refuse is not None else ({"返回": back_ctrl} if back_ctrl is not None else {})
    if refuse and ad_free and (claim := obs.once(clean_triple_free_claim)):
        controls["免费三倍"] = claim
    ident = ("triple", "ready" if refuse else "fading", values.get("coins_earned"), triple_coins)
    return PageRead(ident, facts, controls, provisional=_xp_crest_glint_present(obs),
                    prefer_full_ocr="免费三倍" in controls)


def triple_offer_decision(run, now):
    """Unified triple-ad dismissal shared by settlement and navigation charts."""
    from .chart_spec import Press, Wait
    from .gateway import Effect
    from .pass_free_refill import enabled

    controls = now.read.controls if now.read is not None else {}
    memo = getattr(run, "memo", None)
    port = getattr(memo, "port", None)
    if ("免费三倍" in controls and "错失机会" in controls and enabled(port) is True
            and not getattr(getattr(run, "purse", None), "blue_dropped", True)
            and not getattr(memo, "_triple_free_claimed", False) and not now.read.provisional
            and now.obs.once(clean_triple_free_claim) == controls["免费三倍"]):
        # Observer marks ROI reads complete too. Request the full page before granting a claim.
        observer = getattr(getattr(port, "host", None), "observer", None)
        if getattr(observer, "last_roi_mode", None) == "roi":
            return Wait("verify_triple_full_frame")

        def mark_claimed(_facts, _sent):
            memo._triple_free_claimed = True

        return Press("免费三倍", Effect.CONTINUE, on_dispatch=mark_claimed)
    if "错失机会" in controls:
        return Press("错失机会", Effect.DISMISS)
    if (now.facts.get("explicit_ad_overlay") and "返回" in controls
            and now.obs.complete and not now.obs.ocr_reused and now.obs.reused_from is None):
        tries = int(getattr(run, "_triple_back_tries", 0))
        last_back = float(getattr(run, "_triple_back_at", float("-inf")))
        now_at = getattr(now.obs, "at", run.clock.monotonic())
        if tries < 2 and run.watched >= 4.5 and run.streak >= 3 and (now_at - last_back) >= 2.0:
            def _mark_back(_facts, _sent):
                run._triple_back_tries = tries + 1
                run._triple_back_at = run.clock.monotonic()

            return Press("返回", Effect.BACK, on_dispatch=_mark_back)
    return Wait("triple_offer_fading")


def _verified_blue_card_rows(obs: Observation, *, min_label_score: float = 0.84) -> tuple[tuple, int | None]:
    """Verify earned blue-token card(s) by blue card pixels + matching amount below ``蓝币``."""
    if obs.frame is None:
        return (), None
    layout = layout_of_frame(obs.frame)
    scale = layout.canvas_height / 720.0
    words = obs.evidence.words
    ribbons = [w for w in words if w.text == "蓝币"]
    if not ribbons:
        return (), None
    adj_y, adj_x = round(16 * scale), round(60 * scale)
    amounts: list[int] = []
    for ribbon in ribbons:
        if ribbon.score < min_label_score:
            return (), None
        if any(w is not ribbon and abs(w.y - ribbon.y) <= adj_y
               and abs(w.x - ribbon.x) < (w.width + ribbon.width) / 2 + adj_x for w in words):
            return (), None
        amount = only(
            w for w in words
            if w.score >= 0.90 and re.fullmatch(r"[1-9]\d{0,3}", w.text)
            and -115 * scale <= w.x - ribbon.x <= 25 * scale
            and 115 * scale <= w.y - ribbon.y <= 265 * scale
        )
        if not amount:
            return (), None
        y0 = max(0, round(ribbon.y + 18 * scale))
        y1 = min(obs.frame.shape[0], round(amount.y - 18 * scale))
        x0 = max(0, round(amount.x - 42 * scale))
        x1 = min(obs.frame.shape[1], round(amount.x + 42 * scale))
        if y1 - y0 < 24 or x1 - x0 < 36:
            return (), None
        patch = obs.frame[y0:y1, x0:x1]
        b, r = patch[:, :, 0].astype(int), patch[:, :, 2].astype(int)
        if float((((b - r) > 35) & (b > 80)).mean()) < 0.55:
            return (), None
        amounts.append(int(amount.text))
    return _rows_of(obs, ribbons), sum(amounts)


def _placement_reward_card(obs: Observation) -> PageRead | None:
    """Final placement claim card: ``排名奖励`` (weekend/global rank) or ``联赛奖励``."""
    if PRICE_OR_CONFIRMATION.search(obs.text):
        return None
    kind = "rank_reward" if "排名奖励" in obs.text else ("league_reward" if "联赛奖励" in obs.text else None)
    if kind is None:
        return None
    view = action_layout(obs.frame)
    if view is None:
        return None
    rect = view.bounds_ltrb_to_canvas
    rows = obs.evidence
    titles, subtitles = (
        ({"排名奖励"}, {"排行榜名列前茅的奖励"})
        if kind == "rank_reward"
        else ({"联赛奖励"}, {"联赛最终排名的奖励"})
    )
    if (not rows.unique(rect((210, 24, 420, 82), "left"), titles, 0.90)
            or not rows.unique(rect((220, 128, 480, 185), "left"), subtitles, 0.90)
            or not rows.unique(rect((62, 600, 175, 650), "left", v_anchor="bottom"), {"评级分"}, 0.90)
            or not rows.unique(rect((245, 600, 398, 650), "left", v_anchor="bottom"), {"排名"}, 0.90)):
        return None
    rating = _placement(rows, *view.point_to_canvas((116, 663), "left", "bottom"))
    rank = _placement(rows, *view.point_to_canvas((372, 663), "left", "bottom"))
    button = _continue(obs, "领取")
    if (not rating or not rank or not button or obs.text.count("领取") != 1
            or not _is_gold_cta(obs.frame, button.point)):
        return None
    facts = dict(card_kind=kind, rating=rating, rank=rank, button="领取")
    return PageRead((kind, rating, rank), facts, {"领取": button})


def _promotion_chest_card(obs: Observation) -> PageRead | None:
    """League promotion chest claim card (``晋级奖励`` + ``晋级宝箱`` + gold ``领取``)."""
    if "晋级奖励" not in obs.text or "晋级宝箱" not in obs.text or PRICE_OR_CONFIRMATION.search(obs.text):
        return None
    layout = layout_of_frame(obs.frame)
    area = layout.bounds_ltrb_to_canvas
    rows = obs.evidence
    if (not rows.unique(area((205, 18, 430, 82), "left", v_anchor="top"), {"晋级奖励"}, 0.90)
            or not rows.unique(area((195, 122, 620, 200), "left", v_anchor="top"), {"在系列赛中晋级新联赛的奖励"}, 0.90)
            or not rows.unique(area((530, 420, 750, 520), "center", v_anchor="center"), {"晋级宝箱"}, 0.90)):
        return None
    league = next((tier for tier in _LEAGUES if f"{tier}联赛" in obs.text), None)
    button = _continue(obs, "领取")
    if not league or not button or obs.text.count("领取") != 1 or not _is_gold_cta(obs.frame, button.point):
        return None
    facts = dict(card_kind="promotion_chest", league=league, button="领取")
    return PageRead(("promotion_chest", league), facts, {"领取": button})


def _weekend_milestone_card(obs: Observation) -> PageRead | None:
    """Weekend / series post-race milestone reward claim card (``里程碑奖励`` / ``周末奖励``)."""
    text = obs.text
    if any(skip in text for skip in ("你获得了这些奖励", "赛季完赛奖励", "名人堂", "开始", "车辆选择")):
        return None
    has_title = (
        "里程碑奖励" in text or "周末奖励" in text or "系列赛奖励" in text
        or (("周末对决" in text or "周末系列赛" in text) and ("奖励" in text or "里程碑" in text))
    )
    if not has_title:
        return None
    button = _continue(obs, "领取", "继续")
    if button is None:
        return None
    if button.label == "领取":
        if text.count("领取") != 1 or not _is_gold_cta(obs.frame, button.point):
            return None
    elif not _is_white_or_lime_cta(obs.frame, button.point):
        return None
    explained: list[dict] = []
    blue_award: int | None = None
    if "蓝币" in text:
        token_rows, blue_award = _verified_blue_card_rows(obs, min_label_score=0.84)
        if not token_rows:
            return None
        explained.extend(token_rows)
    if "交易价格" in text:
        trade_rows = passive_trade_pairs(obs, is_passive=(button.label == "继续"), button=button)
        if not trade_rows:
            return None
        trade_ids = {id(r) for r in trade_rows}
        rest_text = "".join(compact(r.get("text")) for r in obs.rows if id(r) not in trade_ids)
        if PRICE_OR_CONFIRMATION.search(rest_text):
            return None
        explained.extend(trade_rows)
    elif PRICE_OR_CONFIRMATION.search(text):
        return None
    coin_award = _extract_coin_card_amount(obs)
    facts = dict(
        card_kind="weekend_milestone",
        series=Event.WEEKEND.value if ("周末" in text) else None,
        blue_award=blue_award,
        coin_award=coin_award,
        button=button.label,
    )
    return PageRead(("weekend_milestone", button.label, blue_award, coin_award), facts,
                    {button.label: button}, tuple(explained))


def _extract_coin_card_amount(obs: Observation) -> int | None:
    if "金币" not in obs.text or obs.frame is None:
        return None
    scale = layout_of_frame(obs.frame).canvas_height / 720.0
    words = obs.evidence.words
    coins = [w for w in words if w.text == "金币" and w.score >= 0.85]
    if len(coins) != 1:
        return None
    coin = coins[0]
    amt = only(
        w for w in words
        if w.score >= 0.88 and re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3}){0,2}", w.text)
        and -120 * scale <= w.x - coin.x <= 40 * scale
        and 115 * scale <= w.y - coin.y <= 265 * scale
    )
    return int(amt.text.replace(",", "")) if amt else None


def weekend_reward_card(obs: Observation, *, root: Path | None = None, read_line=None) -> PageRead | None:
    """Post-race Weekend / Series reward claim card (placement, chest, or milestone)."""
    del root, read_line
    if (obs.frame is None or obs.once(_hud) or obs.once(_tabs) >= 3
            or obs.once(_result).rewards or obs.once(_result).standings
            or "TOUCHDRIVE" in obs.text or "结束倒计时" in obs.text):
        return None
    if _FORBID_CARD.search(obs.text.upper()):
        return None
    return _placement_reward_card(obs) or _promotion_chest_card(obs) or _weekend_milestone_card(obs)


def tablet_promotion_card(obs: Observation) -> PageRead | None:
    """Fallback for 16:10 Y700 ``晋级奖励`` where ``蓝币`` OCR score dips to 0.84..0.89."""
    if (obs.frame is None or "晋级奖励" not in obs.text or "晋级宝箱" in obs.text
            or PRICE_OR_CONFIRMATION.search(obs.text) or _FORBID_CARD.search(obs.text.upper())):
        return None
    layout = layout_of_frame(obs.frame)
    area = layout.bounds_ltrb_to_canvas
    rows = obs.evidence
    league = only(tier for tier in TRIAL_TIERS if f"{tier}联赛" in obs.text)
    if (not league
            or not rows.unique(area((205, 18, 430, 86), "left", v_anchor="top"), {"晋级奖励"}, 0.90)
            or not rows.unique(area((205, 68, 430, 130), "left", v_anchor="top"), {f"{league}联赛"}, 0.90)
            or not rows.unique(area((195, 122, 620, 200), "left", v_anchor="top"), {"在系列赛中晋级新联赛的奖励"}, 0.90)):
        return None
    button = _continue(obs, "领取")
    if button is None or obs.text.count("领取") != 1 or not _is_gold_cta(obs.frame, button.point):
        return None
    token_rows, amount = _verified_blue_card_rows(obs, min_label_score=0.84)
    if not token_rows or amount is None:
        return None
    return PageRead(
        (league, amount),
        dict(league=league, blue_award=amount),
        {"领取": Control("领取", button.point, button.size)},
        token_rows,
    )


def detect_weekend_hub_claim(obs: Observation) -> dict[str, Any] | None:
    """Read-only check for an ended ``周末对决`` hub claim card across 16:9/16:10/3:2/20:9."""
    if obs.frame is None or obs.once(_tabs) < 3:
        return None
    if PRICE_OR_CONFIRMATION.search(obs.text) or SPEND.search(obs.text.upper()):
        return None
    cards = closed_cards(list(obs.rows), frame=obs.frame)
    card = cards.get(Event.WEEKEND)
    if card is None or card.claim is None or not _is_gold_cta(obs.frame, card.claim):
        return None
    return {"ready": True, "point": card.claim, "column_x": card.x}


def weekend_hub_claim(obs: Observation) -> PageRead | None:
    """Optional ``PageSpec`` for an explicit ended-weekend hub reward claim flow."""
    hit = detect_weekend_hub_claim(obs)
    if hit is None:
        return None
    point = hit["point"]
    return PageRead(
        ("weekend_hub_claim", point[0] // 12, point[1] // 12),
        dict(obs.once(_wallet), weekend_claim_ready=True, claim_point=point),
        {"领取": Control("领取", point, (160, 44))},
    )


def build_weekend_rewards_page_pack(root: Path | None = None, read_line=None) -> PagePack:
    """Composable ``PagePack`` for post-race triple overlays and Weekend/Series reward cards."""
    pages = (
        PageSpec(
            "triple_offer",
            partial(triple_offer, read_line=read_line) if read_line is not None else triple_offer,
            covers=frozenset({"rewards", "solo_result", "offer", "menu"}),
            rotating=True,
        ),
        PageSpec(
            "weekend_reward_card",
            partial(weekend_reward_card, root=root, read_line=read_line),
            covers=frozenset({"receipt", "menu"}),
            rotating=True,
        ),
    )
    return PagePack(
        "weekend_rewards",
        pages,
        "Post-race X3 coin-multiplier overlay and Weekend/Series reward claim cards",
    )


def build_weekend_hub_claim_page_pack() -> PagePack:
    """Standalone opt-in ``PagePack`` for explicit ended-weekend hub claim workflows."""
    return PagePack(
        "weekend_hub_claim",
        (PageSpec("weekend_hub_claim", weekend_hub_claim, covers=frozenset({"hub", "home", "menu"}), rotating=True),),
        "Ended Weekend series hub claim card",
    )


__all__ = [
    "build_weekend_hub_claim_page_pack",
    "build_weekend_rewards_page_pack",
    "clean_triple_decline",
    "clean_triple_free_claim",
    "detect_weekend_hub_claim",
    "tablet_promotion_card",
    "triple_offer",
    "triple_offer_decision",
    "weekend_hub_claim",
    "weekend_reward_card",
]
