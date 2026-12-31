"""Bounded verified popup actions and backwards-compatible recognition exports."""
from __future__ import annotations

from .vision_nodes import has_recognizer, recognize

from dataclasses import dataclass, field
import time
import re
from typing import Any, Callable

import cv2
import numpy as np

from .ma9_log import log as event_log
from .mp_control import cancellable_sleep, click, stopping, touch_swipe
from .popup_model import (
    CommonPopupKind, PopupActionKind, PopupCategory, PopupDetection,
    POPUP_COORDS_720P, POPUP_CATALOG, POPUP_PRIORITY_ORDER, PopupSpec,
)
from .popup_vision import (
    DAILY_AD_CHECK, PASS_UNLOCK_CHECK, DYNAMIC_REWARD_CARD_XS_720P, DYNAMIC_REWARD_CARD_Y_720P,
    _daily_ad_layout, _find_word_center, _normalize_frame_720p_rgb, _refill_cross, _refill_proof,
    find_modal_pink_close_x, is_in_race_pause_menu_visual, is_modal_top_bar_dimmed, never_show_label,
    is_season_carousel_confirm_lit, is_season_carousel_visual, is_syndicate_hazard_full_visual,
    is_yellow_promo_visual, pick_dynamic_reward_card,
)
from .popup_recognition import classify_common_popup
from .selection_runtime import frame_of, ocr_roi
from .track_recognizer import mp_navigation_blocked
from .viewport import full_frame_roi, layout_of_frame, ocr_bounds_for_frame, try_to_height_720p

def club_later(frame, words, popup):
    """The club milestone first appears with a flare and no controls. Never tap a fallback."""
    from .currency_guard import is_forbidden_purchase_visual
    from .screen_evidence import Evidence, only
    from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, reminder_conflict, risk_words, store_grid
    canvas, layout = try_to_height_720p(frame)
    if (not popup or popup.kind != CommonPopupKind.CLUB_MILESTONE
            or popup.action != PopupActionKind.CLICK_TARGET or canvas is None):
        return
    rows = Evidence.for_frame(words, canvas)
    if (not rows.unique(layout.bounds_ltrb_to_canvas((529, 71, 742, 110), "center", v_anchor="top"), {"你的俱乐部达成了"}, .9)
            or not rows.unique(layout.bounds_ltrb_to_canvas((544, 110, 739, 156), "center", v_anchor="top"), {"该里程碑!", "该里程碑"}, .9)
            or risk_words(words) or reminder_conflict(rows) or CRITICAL.search(rows.all_text)
            or PRICE_OR_CONFIRMATION.search(rows.all_text) or store_grid(words, frame=canvas)
            or is_forbidden_purchase_visual(canvas) or "不再提示" in rows.all_text):
        return
    controls = list(rows.region(layout.bounds_ltrb_to_canvas((0, 540, 1280, 720), "stretch", v_anchor="bottom"), 0))
    later = only(w for w in controls if w.text == "稍后领取")
    leave = only(w for w in controls if w.text == "前往领奖")
    later_box = layout.bounds_ltrb_to_canvas((426, 582, 481, 616), "center", v_anchor="bottom")
    leave_box = layout.bounds_ltrb_to_canvas((800, 582, 854, 616), "center", v_anchor="bottom")
    if (len(controls) != 2 or not later or not leave or min(later.score, leave.score) < .92
            or not later.inside(later_box) or not leave.inside(leave_box)
            or later.point != popup.target or rows.all_text.count("领取") != 1):
        return
    wx, wy, ww, wh = layout.roi_xywh_to_canvas((310, 568, 280, 59), "center", v_anchor="bottom")
    gx, gy, gw, gh = layout.roi_xywh_to_canvas((683, 568, 283, 59), "center", v_anchor="bottom")
    white = canvas[wy:wy + wh, wx:wx + ww]
    b, g, r = canvas[gy:gy + gh, gx:gx + gw].transpose(2, 0, 1)
    if (white.min(axis=2) >= 225).mean() >= .80 and ((b < 145) & (g > 205) & (r > 120)).mean() >= .78:
        return later.point

def navigation_wait(frame, words, popup):
    """Wait-only evidence. Never mark a suspicious frame clean or supply a target."""
    from .screen_evidence import center, compact, confidence
    from .screen_risk import hub_price_recheck, risk_words
    if popup:
        if (popup.kind == CommonPopupKind.FORBIDDEN_PURCHASE and popup.reason == "unverified_spend"
                and hub_price_recheck(words, frame)):
            return "recheck_price"
        if (popup.kind == CommonPopupKind.FORBIDDEN_PURCHASE
                and popup.reason == "forbidden_purchase_no_safe_dismiss" and popup.currency_verdict):
            from .currency_guard import SpendDecisionStatus
            verdict = popup.currency_verdict
            evidence = verdict.evidence
            if (verdict.status is SpendDecisionStatus.BLOCKED_REAL_MONEY
                    and verdict.detected_cost is None and evidence.get("has_currency_symbol")
                    and not any(evidence.get(key) for key in ("visual_hit", "matched_keywords",
                                "right_blue_token_hit", "right_looks_like_price", "left_is_cancel"))
                    and hub_price_recheck(words, frame, paired_only=True)):
                return "recheck_price"
        return None
    layout = layout_of_frame(frame)
    mw, mh = ocr_bounds_for_frame(frame)
    nl, nt, nr, nb = layout.bounds_ltrb_to_canvas((410, 584, 880, 695), "center", v_anchor="bottom")
    if any(confidence(r) >= .8 and (p := center(r.get("box"), max_width=mw, max_height=mh))
           and nl <= p[0] <= nr and nt <= p[1] <= nb
           and re.fullmatch(r"(?:你离开时)?所有(?:车辆|车)的?(?:汽油|油量)(?:已|已经)(?:加满|回满|恢复满)!?",
                            compact(r.get("text"))) for r in words):
        from .currency_guard import is_forbidden_purchase_visual
        if not risk_words(words) and not is_forbidden_purchase_visual(frame):
            return "bottom_notice"
    return None


def hub_reference(frame, words, *, allow_glint=False):
    """Bind passive reviews to one readable hub and both visible balances."""
    from .currency_guard import is_forbidden_purchase_visual
    from .mp_hub import read_hub
    from .mp_closed import season_cards
    from .mp_stats import parse_top_bar_currencies
    from .screen_evidence import merged
    from .screen_risk import CRITICAL, store_grid
    hub = read_hub(words, frame=frame)
    ended = season_cards(frame, words)
    text = merged(words)
    from .screen_risk import reward_neighbor_reference
    neighbor = reward_neighbor_reference(words, frame, allow_glint=allow_glint) if not hub else None
    if (not (hub or ended or neighbor) or store_grid(words, frame=frame) or CRITICAL.search(text) or is_forbidden_purchase_visual(frame)
            or re.search("确认|取消|是否|确定|价格|售价|兑换|CONFIRM|CANCEL|PRICE", text)):
        return None
    balances = parse_top_bar_currencies(words, frame=frame)
    if None in balances.values():
        return None
    if neighbor:
        return "trial_reward_neighbor", neighbor, balances
    if ended:
        return "season", tuple(c.x for c in ended), "赛区IV" in text, balances
    return hub.left.text, hub.arena.text, hub.centers, hub.world, balances


def same_hub_glint(frame, words, initial):
    """Only postpone a pending price review. A glint never counts as a clean read."""
    from .screen_risk import risk_words
    return bool(initial and initial[0] == "trial_reward_neighbor" and not risk_words(words)
                and not classify_common_popup(words, frame=frame, allow_settlement=True)
                and hub_reference(frame, words, allow_glint=True) == initial)


def recheck_hub(context, frame, words, *, capture_fn, ocr_fn, sleep):
    """Hold all input until two fresh, clean observations of the same hub."""
    from .screen_risk import review_delay, risk_words
    initial = hub_reference(frame, words)
    if not initial or stopping(context):
        return None
    clean = 0
    for attempt in range(6):
        sleep(review_delay(.35, attempt))
        if stopping(context):
            return None
        fresh = capture_fn(context)
        if stopping(context):
            return None
        rows = ocr_fn(context, fresh, full_frame_roi(fresh))
        if stopping(context) or mp_navigation_blocked(fresh, rows):
            return None
        observed = hub_reference(fresh, rows)
        if observed is None and same_hub_glint(fresh, rows, initial):
            clean = 0
            continue
        if observed != initial:
            return None
        popup = classify_common_popup(rows, frame=fresh, allow_settlement=True)
        if navigation_wait(fresh, rows, popup):
            clean = 0
            continue
        if popup or risk_words(rows):
            return None
        clean += 1
        if clean == 2:
            return fresh, rows


def close_verified_refill(context, frame, words, *, capture_fn, ocr_fn, sleep):
    """Only dismiss a verified refill selector. No refill, ad, cancel or purchase input."""
    proof = _refill_proof(frame, words)
    if not proof or stopping(context):
        return "refill_unverified"
    sleep(.2)
    if stopping(context):
        return "tasker_stopping"
    second = capture_fn(context)
    if stopping(context):
        return "tasker_stopping"
    read = ocr_fn(context, second, full_frame_roi(second))
    det = classify_common_popup(read, frame=second, allow_settlement=True)
    if (stopping(context) or not det or det.kind != CommonPopupKind.REFILL_MODAL
            or _refill_proof(second, read) != proof):
        return "refill_changed"
    fresh = capture_fn(context)
    x, y = proof[1]
    c_fresh, layout = try_to_height_720p(fresh)
    c_second, _ = try_to_height_720p(second)
    if c_fresh is None or c_second is None or c_fresh.shape != c_second.shape:
        return "refill_changed"
    mx, my, mw, mh = layout.roi_xywh_to_canvas((200, 115, 1010, 475), "center", v_anchor="center")
    ch, cw = c_fresh.shape[:2]
    y0, y1 = max(0, y - 30), min(ch, y + 30)
    x0, x1 = max(0, x - 30), min(cw, x + 30)
    if (stopping(context) or _refill_cross(c_fresh) != (x, y)
            or cv2.absdiff(c_fresh[my:my + mh, mx:mx + mw], c_second[my:my + mh, mx:mx + mw]).mean() > 2
            or cv2.absdiff(c_fresh[y0:y1, x0:x1], c_second[y0:y1, x0:x1]).mean() > 1):
        return "refill_changed"
    if stopping(context) or not click(context, x, y):
        return "refill_close_failed"
    sleep(.8)
    if stopping(context):
        return "tasker_stopping"
    after = capture_fn(context)
    if stopping(context) or _refill_cross(after) or mp_navigation_blocked(after):
        return "refill_close_unconfirmed"
    observed = ocr_fn(context, after, full_frame_roi(after))
    if stopping(context) or classify_common_popup(observed, frame=after, allow_settlement=True):
        return "refill_close_unconfirmed"
    return None


def _close_league_offer(context, frame, words, capture_fn, ocr_fn, sleep):
    from .popup_vision import league_offer_proof, league_offer_text, league_offer_layout
    from .viewport import snapshot_canvas
    from .vision_nodes import recognition_storage

    storage = recognition_storage(context) or getattr(context, "storage", None)
    first = snapshot_canvas(frame)
    if first is None or stopping(context):
        return "daily_ad_changed"
    panel = league_offer_proof(first, storage)
    if not panel or not league_offer_text(words, first, panel):
        return "daily_ad_unverified_art"
    sleep(.25)
    if stopping(context):
        return "tasker_stopping"
    second = snapshot_canvas(capture_fn(context))
    if second is None or second.shape != first.shape or league_offer_proof(second, storage) != panel:
        return "daily_ad_changed"
    labels = ocr_fn(context, second, full_frame_roi(second))
    current = classify_common_popup(labels, frame=second, allow_settlement=True)
    if (stopping(context) or not current or current.reason != DAILY_AD_CHECK
            or not league_offer_text(labels, second, panel)):
        return "daily_ad_changed"
    last = capture_fn(context)
    if (stopping(context) or getattr(last, "shape", None) != first.shape
            or league_offer_proof(last, storage) != panel):
        return "daily_ad_changed"
    for rect in ((154,72,972,576), (1065,95,40,40)):
        x, y, w, h = panel.roi(rect)
        initial = first[y:y+h,x:x+w]
        if any(cv2.absdiff(initial, img[y:y+h,x:x+w]).mean() > 1 for img in (second, last)):
            return "daily_ad_changed"
    if stopping(context) or not click(context, *panel.project(1085,115)):
        return "daily_ad_close_failed"
    sleep(.8)
    if stopping(context):
        return "tasker_stopping"
    return "daily_ad_still_visible" if league_offer_layout(capture_fn(context)) else None


def close_verified_daily_ad(context, frame, *, capture_fn, ocr_fn, sleep, first_words=None):
    """Recognition only. Never invoke the pipeline action or use the offer button."""
    from .popup_vision import daily_offer_layout
    from .viewport import action_layout

    geometry = action_layout(frame)
    panel = daily_offer_layout(frame)
    if panel is None and first_words and any("联赛礼包" in str(w.get("text")) for w in first_words):
        return _close_league_offer(context, frame, first_words, capture_fn, ocr_fn, sleep)

    def cross(image, *, initial=False):
        if (stopping(context) or panel is None or geometry is None or action_layout(image) != geometry
                or (not initial and daily_offer_layout(image) != panel)):
            return None
        reference = panel.reference(image)
        layout = layout_of_frame(reference)
        result = recognize(context, "通用弹窗_关闭广告", reference)
        best = getattr(result, "best_result", None)
        box = getattr(best, "box", None)
        if (not getattr(result, "hit", False) or getattr(best, "score", 0) < .93
                or not box or tuple(box[2:]) != (39, 39)):
            return None
        x, y = int(box[0]) + 19, int(box[1]) + 19
        rx, ry = layout.point_to_canvas((1080, 118), "center", v_anchor="center")
        if abs(x - rx) > 2 or abs(y - ry) > 2:
            return None
        return (x, y) if panel.scale == 1. else panel.project(x, y)

    if not has_recognizer(context):
        return "daily_ad_no_recognition"
    from .popup_vision import daily_ad_artifacts, verify_offer_art
    from .vision_nodes import recognition_storage
    from .viewport import snapshot_canvas

    target = cross(frame, initial=True)
    if not target or stopping(context):
        return "daily_ad_no_cross"
    if first_words is None:
        first_words = ocr_fn(context, frame, full_frame_roi(frame))
    regions = daily_ad_artifacts(first_words, frame)
    storage = recognition_storage(context)
    if not verify_offer_art(frame, regions, storage):
        return "daily_ad_unverified_art"
    sleep(.2)
    if stopping(context):
        return "tasker_stopping"
    second = capture_fn(context)
    if stopping(context) or cross(second) != target or stopping(context):
        return "daily_ad_changed"
    words = ocr_fn(context, second, full_frame_roi(second))
    current = classify_common_popup(words, frame=second, allow_settlement=True)
    if stopping(context) or not current or current.reason != DAILY_AD_CHECK:
        return "daily_ad_changed"
    if daily_ad_artifacts(words, second) != regions or not verify_offer_art(second, regions, storage):
        return "daily_ad_changed"
    # Some capture backends reuse an ndarray. Freeze before the third capture.
    c_second = snapshot_canvas(second)
    fresh = capture_fn(context)
    c_fresh, _ = try_to_height_720p(fresh)
    if c_fresh is None or c_second is None or c_fresh.shape != c_second.shape:
        return "daily_ad_changed"
    bx, by, bw, bh = panel.roi((154, 72, 972, 576))
    px, py, pw, ph = panel.roi((1061, 99, 39, 39))
    if (stopping(context) or cross(c_fresh) != target or not verify_offer_art(c_fresh, regions, storage)
            or cv2.absdiff(c_fresh[by:by + bh, bx:bx + bw], c_second[by:by + bh, bx:bx + bw]).mean() > 1
            or cv2.absdiff(c_fresh[py:py + ph, px:px + pw], c_second[py:py + ph, px:px + pw]).mean() > 1
            or stopping(context)):
        return "daily_ad_changed"
    if not click(context, *target):
        return "daily_ad_close_failed"
    sleep(.8)
    if stopping(context):
        return "tasker_stopping"
    return "daily_ad_still_visible" if _daily_ad_layout(capture_fn(context)) else None


def level_header(words, *, frame=None):
    from .screen_evidence import Evidence
    layout = layout_of_frame(frame)
    bounds = layout.bounds_ltrb_to_canvas((450, 112, 841, 190), "center", v_anchor="center")
    header = sorted(Evidence.for_frame(words, frame).region(bounds, .9), key=lambda w: w.x)
    value = re.fullmatch(r"级别(\d{1,3})现已解锁", "".join(w.text for w in header))
    return int(value[1]) if value else None


def pass_toast(frame, words):
    """Wait for the mission banner to uncover the pass controls. No input."""
    return bool(_pass_toast_level(None, frame, words))


def _pass_toast_level(context, frame, words):
    from .currency_guard import is_forbidden_purchase_visual
    from .screen_evidence import Evidence
    from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, reminder_conflict, risk_words, store_grid
    layout = layout_of_frame(frame)
    rows = Evidence.for_frame(words, frame)
    # With three digits the level suffix wraps. OCR can merge the thin 一
    # into the line break. A partial first line alone is not a pass banner.
    suffix_bounds = layout.bounds_ltrb_to_canvas((1140, 618, 1250, 663), "right", v_anchor="bottom")
    prog_bounds = layout.bounds_ltrb_to_canvas((892, 565, 1164, 651), "right", v_anchor="bottom")
    done_bounds = layout.bounds_ltrb_to_canvas((208, 638, 348, 695), "left", v_anchor="bottom")
    suffix = rows.unique(suffix_bounds, {"一级别", "级别"}, .9)
    progress = any(re.fullmatch(r"还差\d+点传奇点数就能达到(?:下一级)?", w.text)
                   or (suffix and 18 <= suffix.y-w.y <= 45
                       and re.fullmatch(r"还差\d+点传奇点数就能达到下", w.text))
                   for w in rows.region(prog_bounds, .88))
    if not progress or not rows.unique(done_bounds, {"已完成√", "已完成"}, .85):
        return None
    # A mission toast can obscure the control row while the locked card is
    # already present. This sample may only wait. The next unobscured frame
    # starts a new control pair and must prove the entire page again.
    risks = risk_words(words)
    if risks == ("蓝币",):
        art = _pass_token_art(context, frame, words)
        if not art or art[0]["confidence"] < .90:
            return None
        risks = risk_words(art[1])
    if (not risks and not CRITICAL.search(rows.all_text)
            and not PRICE_OR_CONFIRMATION.search(rows.all_text) and not reminder_conflict(rows)
            and not store_grid(words, frame=frame) and not is_forbidden_purchase_visual(frame)):
        return _pass_level(context, frame, words)


def close_level(io, sample):
    """Share the multiplayer close-only verifier across duel return paths."""
    from .gauntlet_guard import Halt
    level = level_header(sample.words, frame=sample.frame)
    for _ in range(9):
        io.check()
        if not level or level_header(sample.words, frame=sample.frame) != level:
            raise Halt("season_reward_changed")
        if pass_toast(sample.frame, sample.words):
            io.wait(.55)
            sample = io.read("pass_notice")
            continue
        det = classify_common_popup(sample.words, frame=sample.frame, allow_settlement=True)
        det = pass_close_candidate(io.context, sample.frame, sample.words, det)
        if not det or det.reason != PASS_UNLOCK_CHECK:
            raise Halt("popup:unverified_spend")
        io.evidence("observe", "pass_unlock")
        failure = close_verified_pass_unlock(io.context, sample.frame, det,
                    first_words=sample.words,
                    capture_fn=lambda _: io.capture("pass_verify"), ocr_fn=io.ocr_fn, sleep=io.wait)
        if failure:
            raise Halt("popup:" + failure)
        return io.read("pass_return")
    raise Halt("season_reward_unverified")


def _pass_level(context, frame, words):
    """Re-read a weak or extra digit between the two verified yellow captions only."""
    import unicodedata
    level = level_header(words, frame=frame)
    if (level and level < 100) or context is None:
        return level
    from .screen_evidence import Evidence, compact
    from .selection_runtime import read_ocr_region
    layout = layout_of_frame(frame)
    area = layout.bounds_ltrb_to_canvas((450, 112, 841, 190), "center", v_anchor="center")
    header = sorted(Evidence.for_frame(words, frame).region(area, 0), key=lambda w: w.x)
    if len(header) != 3:
        return None
    left, digits, right = header
    # An OCR box can straddle the last yellow stroke and the white digits.
    # Only the overlap may account for one weak leading glyph. The digit
    # crop still has to contain exactly two shapes and agree in both models.
    overlap = left.x + left.width / 2 - (digits.x - digits.width / 2)
    joined = (digits.score < .90 and len(digits.text) == 3 and digits.text[1:].isascii()
              and digits.text[1:].isdigit() and unicodedata.category(digits.text[0]) in {"Lu", "Pe"}
              and digits.width / 6 <= overlap <= digits.width / 2)
    if (left.text != "级别" or right.text != "现已解锁" or min(left.score, right.score) < .90
            or digits.score < .6 or not (joined or re.fullmatch(r"\d{2,3}", digits.text))):
        return None
    # The white level counter is bounded by yellow words. Count its glyphs
    # before resolving a leading stroke merged into either OCR result.
    from .vision import control_pixels
    x, y, width, height = layout.roi_xywh_to_canvas((490, 112, 338, 70), "center", v_anchor="center")
    crop = control_pixels(frame, frame[y:y+height, x:x+width])
    white = cv2.inRange(crop, (160,160,160), (255,255,255))
    shapes = sorted((int(l), int(t), int(w), int(h))
                    for l,t,w,h,n in cv2.connectedComponentsWithStats(white)[2][1:] if n >= 45)
    if len(shapes) == 3:
        return level if level and level >= 100 else None
    if (len(shapes) != 2 or any(not (12 <= w <= 38 and 40 <= h <= 55) for l,t,w,h in shapes)
            or abs(shapes[0][1]-shapes[1][1]) > 3):
        return None
    l, t, _, h = shapes[0]
    r, _, w, _ = shapes[1]
    if not 32 <= r-l <= 49 or abs(digits.x-x-(l+r+w)//2) > 7 or abs(digits.y-y-t-h//2) > 7:
        return None
    if joined:
        # The leading ink must belong to the yellow caption. White text
        # before the two digits, even a small extra stroke, defeats this proof.
        start = round(digits.x - digits.width / 2 - x)
        if not 0 <= start < l or white[t:t+h, start:l].any():
            return None
        blue, green, red = cv2.split(crop[t:t+h, start:l])
        if np.mean((red > 180) & (green > 130) & (blue < 105)) < .05:
            return None
    roi = (x+l-8, y+t-8, r+w-l+13, h+11)
    values = []
    for model in ("", "english_v4"):
        lines = read_ocr_region(context, frame, roi, only_rec=True, model=model)
        if len(lines) != 1 or lines[0].get("confidence", 0) < .95:
            return None
        values.append(compact(lines[0].get("text")))
    observed = digits.text[1:] if joined else digits.text
    if (values[0] == values[1] and re.fullmatch(r"\d{2}", values[0])
            and observed in (values[0], "1"+values[0])):
        return int(values[0])


def _pass_controls(frame, words, *, context=None, centered=False):
    """Prove the control row for this layout. Only the header X is actionable."""
    from .screen_evidence import Evidence, compact, only
    from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, reminder_conflict, risk_words, store_grid
    from .viewport import action_layout
    layout = action_layout(frame)
    if not layout or not is_modal_top_bar_dimmed(frame):
        return False
    ev = Evidence.for_frame(words, frame)
    if (sum(bool(compact(r.get("text"))) for r in words) != len(ev.words)
            or CRITICAL.search(ev.all_text) or PRICE_OR_CONFIRMATION.search(ev.all_text)
            or reminder_conflict(ev) or risk_words(words) != (() if centered else ("购买",))
            or store_grid(words, frame=frame)
            or any(re.search(r"\d[.]\d{1,2}(?!\d)", w.text) for w in ev.words)
            or ev.all_text.count("购买") != (0 if centered else 1) or ev.all_text.count("领取") != 1):
        return False
    if centered:
        from .currency_guard import is_forbidden_purchase_visual
        from .vision import control_pixels
        band = layout.bounds_ltrb_to_canvas((167, 509, 1114, 606), "center", v_anchor="center")
        if (is_forbidden_purchase_visual(frame) or len(list(ev.region(band, 0))) != 1
                or re.search("动态奖励|门票|补充|再抽|重试|激活|账号|登录|授权|协议|同意", ev.all_text)):
            return False
        # A missing OCR line must never turn the two-button offer into this layout.
        for x in (381, 640, 899):
            l, t, r, b = layout.bounds_ltrb_to_canvas((x-120, 531, x+120, 586), "center", v_anchor="center")
            blue, green, red = cv2.split(control_pixels(frame, frame[t:b, l:r]))
            gold = ((red > 180) & (green > 120) & (blue < 105)).mean()
            if (x == 640 and gold < .80) or (x != 640 and gold > .10):
                return False
    controls = ((640, "领取"),) if centered else ((381, "领取"), (899, "购买赛季通行证"))
    for x, text in controls:
        area = layout.bounds_ltrb_to_canvas((x-142, 509, x+143, 606), "center", v_anchor="center")
        button = only(ev.region(area, 0))
        cx, cy = layout.point_to_canvas((x, 558), "center", v_anchor="center")
        if (not button or button.score < .92 or button.text != text or not button.inside(area)
                or abs(button.x-cx) > 16 or abs(button.y-cy) > 12):
            return False
    return _pass_level(context, frame, words)


_PASS_TOKEN_CARD = "0378f27c91b1a7dddfd0ed0b08c3b3f485bc73afa98d830a871c02fd1be744e2"


def _pass_token_art(context, frame, words):
    """Prove the locked reward artwork independently of any controls below it."""
    from .screen_evidence import Evidence, compact
    from .viewport import action_layout
    from .vision import load_template, match_template
    from .vision_nodes import recognition_storage
    layout = action_layout(frame)
    badges = [w for w in words if compact(w.get("text")) == "蓝币"]
    if (not layout or len(badges) != 1 or badges[0].get("confidence", 0) < .80
            or len(badges[0].get("box") or ()) != 4):
        return None
    badge, = badges
    remaining = [w for w in words if w is not badge]
    if sum(bool(compact(r.get("text"))) for r in words) != len(Evidence.for_frame(words, frame).words):
        return None
    storage = recognition_storage(context)
    if storage is None:
        return None
    roi = layout.roi_xywh_to_canvas((875, 199, 248, 234), "center", v_anchor="center")
    hit, _, box = match_template(frame, storage.image_root, "daily_events/pass_token_card.png",
                                 roi, .985, unique=True, digest=_PASS_TOKEN_CARD)
    if not hit:
        return None
    x, y, width, height = box
    # The outer border shimmers. Verify the static icon and the white ribbon
    # separately so a good icon cannot conceal an edited caption or vice versa.
    ref = load_template(storage.image_root, "daily_events/pass_token_card.png", _PASS_TOKEN_CARD)
    if ref is None or ref.shape != (160, 163, 3):
        return None
    observed = cv2.resize(frame[y:y+height, x:x+width], (163,160), interpolation=cv2.INTER_AREA)
    for area in (np.s_[0:24,117:163], np.s_[33:143,12:143]):
        if not cv2.matchTemplate(observed[area], ref[area], cv2.TM_CCOEFF_NORMED).item() >= .98:
            return None
    bx, by, bw, bh = badge["box"]
    # Tiny white ribbon at the upper right of the illustration, not a balance
    # or an offer. Never ignore a number next to this label, even a weak one.
    if not (.70*width <= bx-x and bx+bw-x <= 1.07*width and .16*width <= bw <= .33*width
            and -.08*height <= by-y and by+bh-y <= .15*height and .06*height <= bh):
        return None
    for word in remaining:
        if not compact(word.get("text")):
            continue
        l, t, w, h = word["box"]
        if l+w > x and l < x+width+24 and t+h > by-4 and t < by+bh+4:
            return None
    return badge, remaining, box


def pass_close_candidate(context, frame, words, det):
    """Resolve the control layout or one locked reward title, strictly for the X.

    Keep the full safety classification and OCR evidence for every other
    consumer. A price, amount on the same line, or any other veto survives.
    """
    if (not det or det.reason != "unverified_season_pass"
            or det.kind != CommonPopupKind.FORBIDDEN_PURCHASE
            or det.action != PopupActionKind.ABORT_SAFE):
        return det
    from dataclasses import replace
    from .screen_evidence import compact
    from .viewport import action_layout
    layout = action_layout(frame)
    badges = [w for w in words if compact(w.get("text")) == "蓝币"]
    if layout and not badges:
        level = _pass_controls(frame, words, context=context, centered=True)
        target = find_modal_pink_close_x(frame) if level else None
        l, t, r, b = layout.bounds_ltrb_to_canvas((1104,128,1132,156), "center", v_anchor="center")
        if target and l <= target[0] < r and t <= target[1] < b:
            return replace(det, target=target, reason=PASS_UNLOCK_CHECK,
                           metadata={**det.metadata, "pass_centered": True, "pass_level": level})
        return det
    art = _pass_token_art(context, frame, words)
    if not art:
        return det
    badge, remaining, box = art
    level = _pass_controls(frame, remaining, context=context)
    if not level:
        return det
    candidate = classify_common_popup(remaining, frame=frame, allow_settlement=True)
    if not candidate or candidate.reason != PASS_UNLOCK_CHECK or not candidate.target:
        return det
    if badge["confidence"] < .90 or badge["box"][1]-box[1] < -.065*box[3]:
        # The animated edge can enlarge the detector rectangle. This frame
        # stays ABORT_SAFE, has no target and can never count as a good read.
        return replace(det, target=None, metadata={**det.metadata, "pass_ribbon_wait": (level, box)})
    return replace(det, target=candidate.target, reason=PASS_UNLOCK_CHECK,
                   metadata={**det.metadata, "pass_reward_art": box, "pass_level": level})


def _uncover_pass(context, frame, level, capture_fn, ocr_fn, sleep):
    """Wait only while the same mission banner covers the controls. No input."""
    cross = find_modal_pink_close_x(frame)
    for _ in range(8):
        if not cross or stopping(context):
            return
        sleep(.45)
        if stopping(context):
            return
        fresh = capture_fn(context)
        if stopping(context) or find_modal_pink_close_x(fresh) != cross:
            return
        labels = ocr_fn(context, fresh, full_frame_roi(fresh))
        current = classify_common_popup(labels, frame=fresh, allow_settlement=True)
        if (current and current.reason == "unverified_season_pass"
                and _pass_toast_level(context, fresh, labels) == level):
            continue
        current = pass_close_candidate(context, fresh, labels, current)
        if not current or current.reason != PASS_UNLOCK_CHECK or current.target != cross:
            return
        observed = current.metadata.get("pass_level") or _pass_controls(fresh, labels, context=context)
        if observed == level:
            return fresh, labels, current
        return


def review_pass_sample(context, frame, words, det, *, capture_fn, ocr_fn, sleep):
    """Discard obscured controls. Only a fresh, fully proven sample may start a pair."""
    if (det and det.reason == "unverified_season_pass" and not stopping(context)
            and has_recognizer(context)):
        level = _pass_toast_level(context, frame, words)
        if level:
            sample = _uncover_pass(context, frame, level, capture_fn, ocr_fn, sleep)
            return sample or (frame, words, det)
    det = pass_close_candidate(context, frame, words, det)
    wait = det and det.metadata.get("pass_ribbon_wait")
    if not wait or stopping(context) or not has_recognizer(context):
        return frame, words, det
    from .viewport import snapshot_canvas
    from .vision import stable_control
    level, box = wait
    base = snapshot_canvas(frame)
    if base is None or not _pass_templates(context, base):
        return frame, words, det
    sleep(.32)
    if stopping(context):
        return frame, words, det
    fresh = capture_fn(context)
    if stopping(context):
        return frame, words, det
    labels = ocr_fn(context, fresh, full_frame_roi(fresh))
    current = classify_common_popup(labels, frame=fresh, allow_settlement=True)
    current = pass_close_candidate(context, fresh, labels, current)
    if (current and current.reason == PASS_UNLOCK_CHECK and current.target
            and current.metadata.get("pass_level") == level and current.metadata.get("pass_reward_art") == box
            and stable_control((base, fresh), (box[1], box[0], box[2], box[3]))
            and stable_control((base, fresh), (current.target[1]-22, current.target[0]-22, 44, 44))):
        return fresh, labels, current
    return frame, words, det


def _pass_templates(context, image, *, centered=False):
    # Recognition only. The four templates are prefix, suffix, free label and X.
    if stopping(context):
        return False
    try:
        if centered:
            # Reuse the same four digest-pinned images. Only the label moves.
            # The single-button gold background is brighter, so smooth that
            # caption with the usual 3x3 filter at the original threshold.
            from .vision import match_template
            from .vision_nodes import recognition_storage, VisionNodes, projected_roi
            storage = recognition_storage(context)
            if not storage:
                return False
            vision = VisionNodes(storage.image_root.parent)
            parts = vision.rules["nodes"]["多人结算_通行证升级关闭"]["all_of"]
            names = ("pass_level_prefix", "pass_level_suffix", "pass_claim", "pass_level_close")
            if len(parts) != len(names):
                return False
            layout = layout_of_frame(image)
            for name, part in zip(names, parts):
                key, = part["template"]
                digest = vision.rules["images"][key]
                if not digest or not key.endswith("/"+name+".png"):
                    return False
                roi = projected_roi(part, layout)
                if name == "pass_claim":
                    roi = layout.roi_xywh_to_canvas((470,505,340,110), "center", v_anchor="center")
                if not match_template(image, storage.image_root, key, roi, max(.90, part["threshold"]),
                                      digest=digest, unique=True, fixed_centers=True, smooth=name == "pass_claim")[0]:
                    return False
            return True
        return bool(getattr(recognize(context, "多人结算_通行证升级关闭", image), "hit", False))
    except Exception:
        return False


def close_verified_pass_unlock(context, frame, det, *, capture_fn, ocr_fn, sleep, first_words=None):
    """Verify all four anchors on consecutive frames. Send at most one X."""
    if not has_recognizer(context) or det.reason != PASS_UNLOCK_CHECK or not det.target:
        return "pass_proof_missing"

    from .viewport import snapshot_canvas
    from .vision import stable_control

    art = det.metadata.get("pass_reward_art")
    centered = bool(det.metadata.get("pass_centered"))
    if first_words is None:
        return "pass_controls_unverified"
    if art or centered:
        raw = classify_common_popup(first_words, frame=frame, allow_settlement=True)
        first = pass_close_candidate(context, frame, first_words, raw)
        if (not first or first.reason != PASS_UNLOCK_CHECK or first.target != det.target
                or bool(first.metadata.get("pass_centered")) != centered or first.metadata.get("pass_reward_art") != art):
            return "pass_controls_unverified"
        level = first.metadata.get("pass_level")
    else:
        level = _pass_controls(frame, first_words, context=context)
    if not level:
        return "pass_controls_unverified"
    if not _pass_templates(context, frame, centered=centered) or stopping(context):
        return "pass_templates_missing"
    x, y = det.target
    if centered:
        cx, cy = layout_of_frame(frame).point_to_canvas((640,558), "center", v_anchor="center")
    previous = snapshot_canvas(frame)
    consecutive = 1
    for sample in range(3):
        sleep(.18 if consecutive else .32)
        if stopping(context):
            return "tasker_stopping"
        fresh = capture_fn(context)
        if stopping(context):
            return "tasker_stopping"
        words = ocr_fn(context, fresh, full_frame_roi(fresh))
        current = classify_common_popup(words, frame=fresh, allow_settlement=True)
        current = pass_close_candidate(context, fresh, words, current)
        if (not current or previous is None or not _pass_templates(context, fresh, centered=centered)
                or (centered and not stable_control((previous, fresh), (cy-22, cx-104, 208, 44)))
                or (art and not stable_control((previous, fresh), (art[1], art[0], art[2], art[3])))
                or not stable_control((previous, fresh), (y-22, x-22, 44, 44))):
            return "pass_screen_changed"
        if sample == 0 and art and current.metadata.get("pass_ribbon_wait") == (level, art):
            consecutive = 0
            previous = snapshot_canvas(fresh)
            continue
        if (current.reason != PASS_UNLOCK_CHECK or not current.target
                or bool(current.metadata.get("pass_centered")) != centered
                or current.metadata.get("pass_reward_art") != art
                or any(abs(a-b) > 3 for a, b in zip(current.target, det.target))):
            return "pass_screen_changed"
        current_level = current.metadata.get("pass_level") if art or centered else _pass_controls(fresh, words, context=context)
        if current_level != level:
            return "pass_screen_changed"
        consecutive += 1
        if consecutive == (3 if centered else 2):
            break
        previous = snapshot_canvas(fresh)
    else:
        return "pass_screen_changed"
    if stopping(context) or not click(context, *current.target):
        return "pass_close_failed"
    sleep(0.8)
    if stopping(context):
        return "tasker_stopping"
    after = capture_fn(context)
    if (find_modal_pink_close_x(after) == current.target or _pass_templates(context, after)
            or (centered and _pass_templates(context, after, centered=True))):
        return "pass_close_unconfirmed"
    return None




def _wait_job(job: Any) -> bool:
    if job is None:
        return True
    wait_fn = getattr(job, "wait", None)
    if callable(wait_fn):
        res = wait_fn()
        return bool(getattr(res, "succeeded", True))
    return bool(getattr(job, "succeeded", True))


@dataclass
class PopupDismissOutcome:
    """Summary returned by ``dismiss_common_popups``."""

    handled_count: int
    aborted: bool
    handoff_kind: str | None
    stop_reason: str
    detections: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "handled_count": self.handled_count,
            "aborted": self.aborted,
            "handoff_kind": self.handoff_kind,
            "stop_reason": self.stop_reason,
            "detections": list(self.detections),
        }


def is_checkbox_guide(det: PopupDetection | None) -> bool:
    """A reminder is distinct from a selectable reward or a plain continue."""
    return bool(det and (
        det.kind == CommonPopupKind.GAMEPLAY_MECHANIC_TIP
        or det.kind in (CommonPopupKind.ALL_REWARDS_COMPLETED, CommonPopupKind.GAUNTLET_WELCOME_GUIDE,
                        CommonPopupKind.WELCOME_CLUB) and (
            det.checkbox_target is not None or any(map(never_show_label, det.observed_text)))
    ))


def guide_controls(kind, frame, words):
    """A completed reward reminder can be acknowledged but can never start a race."""
    from .popup_vision import mechanic_controls

    reminder = kind in (CommonPopupKind.ALL_REWARDS_COMPLETED, CommonPopupKind.GAUNTLET_WELCOME_GUIDE,
                        CommonPopupKind.WELCOME_CLUB)
    controls = mechanic_controls(frame, words, allow_close=reminder)
    if reminder:
        if controls and controls[3].upper() in ("继续", "确定", "知道了", "CONTINUE", "GOTIT", "OK", "×"):
            return controls
    elif kind == CommonPopupKind.GAMEPLAY_MECHANIC_TIP:
        return controls


def stable_guide_controls(first, second, resample):
    """Small OCR movement permits one more look, never a click on a moving pair."""
    if not first or not second:
        return None
    if first == second:
        return second
    if first[1] != second[1] or first[3] != second[3]:
        return None
    if any(abs(a-b) > 3 for a,b in zip(first[0] + first[2], second[0] + second[2])):
        return None
    return second if resample() == second else None


def check_guide_controls(read, press, wait, stopped):
    """Resolve two fresh observations and make at most one checkbox transition."""
    def resample():
        wait(.2)
        return None if stopped() else read()

    first = read()
    controls = first and stable_guide_controls(first, read(), resample)
    if not controls:
        return "tip_changed_or_guarded"
    box, checked, target, label = controls
    if stopped():
        return "tasker_stopping"
    if not checked:
        if not press(box, True):
            return "selection_click_failed"
        for _ in range(3):
            wait(.35)
            if stopped():
                return "tasker_stopping"
            fresh = read()
            if not fresh or fresh[3] != label:
                return "tip_checkbox_unverified"
            if any(abs(a-b) > 5 for a, b in zip(box + target, fresh[0] + fresh[2])):
                return "tip_changed_or_guarded"
            if fresh[1]:
                target = fresh[2]
                break
        else:
            return "tip_checkbox_unverified"
    if stopped():
        return "tasker_stopping"
    return None if press(target, False) else "confirm_click_failed"


def _confirm_mechanic(context, *, capture_fn, ocr_fn, sleep, kind=CommonPopupKind.GAMEPLAY_MECHANIC_TIP):
    from .popup_vision import reminder_fading

    opening = True

    def read():
        nonlocal opening
        while True:
            if stopping(context):
                return None
            frame = capture_fn(context)
            if stopping(context):
                return None
            words = ocr_fn(context, frame, full_frame_roi(frame))
            fresh = classify_common_popup(words, frame=frame, inspect_loading_overlay=True)
            if stopping(context) or not fresh or fresh.kind != kind:
                return None
            controls = guide_controls(kind, frame, words)
            # Ignore at most one entrance flash. It cannot be one of the
            # two agreeing samples or a post-click verification.
            first, opening = opening, False
            if controls or not first or not reminder_fading(frame, words):
                return controls
            sleep(.35)

    return check_guide_controls(read, lambda pt, _: click(context, *pt), sleep, lambda: stopping(context))


def recheck_star_notice(det, read):
    """Require the same car, new rating and left button in two additional full frames."""
    if (not det or det.kind != CommonPopupKind.STAR_UP_OR_UNLOCK_CAR
            or det.action != PopupActionKind.CHECK_AND_CONFIRM or not det.metadata.get("star_notice")):
        return None
    previous = None
    for _ in range(6):
        sample = read()
        if not sample:
            return None
        frame, words = sample
        fresh = classify_common_popup(words, frame=frame, inspect_loading_overlay=True)
        if (not fresh or fresh.kind != det.kind or fresh.action != det.action
                or fresh.metadata != det.metadata):
            return None
        if fresh.target and previous and all(abs(a-b) <= 3 for a,b in zip(previous, fresh.target)):
            return fresh.target
        previous = fresh.target


def confirm_popup(context: Any, det: PopupDetection, *, capture_fn, ocr_fn, sleep,
                  dynamic_reward_picker=None) -> str | None:
    """Return a failure reason. Never confirm a stale or unlit reward."""
    sleep = cancellable_sleep(context, sleep)
    if det.kind == CommonPopupKind.STAR_UP_OR_UNLOCK_CAR:
        last_sample = []
        def capture_notice():
            sleep(.25)
            if stopping(context):
                return None
            frame = capture_fn(context)
            if not stopping(context):
                words = ocr_fn(context, frame, full_frame_roi(frame))
                last_sample[:] = [(frame, words)]
                return frame, words
        point = recheck_star_notice(det, capture_notice)
        if stopping(context):
            return "tasker_stopping"
        if not point:
            return "reward_screen_changed_or_guarded"
        if last_sample:
            try:
                from runtime_action import find_project_root
                from .milestone_archive import archive_star_or_unlock
                archive_star_or_unlock(find_project_root(), last_sample[0][0], last_sample[0][1], source="popup_guard")
            except Exception:
                pass
        return None if click(context, *point) else "confirm_click_failed"
    if is_checkbox_guide(det):
        return _confirm_mechanic(context, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep, kind=det.kind)
    if det.reason == "settlement_dynamic_reward_pick_one":
        # Only the match worker can prove entry, finish and declining the
        # multiplier. Never act on a generic popup's positional hint.
        return "reward_requires_settlement"
    if det.checkbox_target is not None:
        if not click(context, *det.checkbox_target):
            return "selection_click_failed"
        sleep(0.35)
    if stopping(context):
        return "tasker_stopping"
    target = det.target
    if det.checkbox_target is not None:
        frame = capture_fn(context)
        if stopping(context):
            return "tasker_stopping"
        words = ocr_fn(context, frame, full_frame_roi(frame))
        fresh = classify_common_popup(words, frame=frame, allow_settlement=True)
        if not fresh or fresh.kind != det.kind or fresh.action != det.action or fresh.target != target:
            return "tip_changed_or_guarded"
    if target is None or not click(context, *target):
        return "confirm_click_failed"
    return None


def _receipt_identity(image, rows, det):
    from .gauntlet_guard import Halt
    from .mp_event_rewards import rating_offer, reward_layout, settlement_button
    from .screen_evidence import merged
    from .screen_risk import RECEIPT_OFFER, receipt_control_veto, reward_prompt_veto, risk_words, spend_text
    if RECEIPT_OFFER.search(merged(rows)):
        return None
    reason = det.reason
    if det.metadata.get("hall_reward"):
        return det.metadata["hall_reward"]
    if reason == "settlement_league_rank_change_confirm":
        text = merged(rows) + "|" + spend_text(rows, frame=image)
        if risk_words(rows) or "交易" in text or "价格" in text or reward_prompt_veto(rows, image, det.target):
            return None
        return merged(rows)
    if reason == "settlement_congrats_free_rewards":
        if set(risk_words(rows)) - {"蓝币"} or reward_prompt_veto(rows, image, det.target):
            return None
        try:
            return reward_layout(rows, frame=image) if settlement_button(image, rows, det.target) == "showcase" else None
        except Halt as exc:
            if exc.reason == "event_reward_layout_unverified":
                from .engine.screen_risk import showcase_identity
                return showcase_identity(image, rows, det.target)
        return None
    decline = reason == "settlement_miss_out_skip_ad"
    if receipt_control_veto(rows, image, decline_ad=decline):
        return None
    offer = rating_offer(rows, frame=image)
    if decline:
        try:
            if settlement_button(image, rows, det.target) == "skip_ad":
                return ("skip_ad", offer)
        except Halt:
            return None
    elif not offer and reason in ("bottom_right_settlement_continue", "fullscreen_settlement_tap_continue"):
        from .engine.menu_evidence import GIFT_TITLE, Observation, gift_letter
        if GIFT_TITLE.search(merged(rows)):
            gift = gift_letter(Observation(0, 0., image, tuple(rows)))
            return merged(rows) if gift and gift.controls["继续"].point == det.target else None
        return merged(rows) or None
    return None


def recheck_dismissal(context, frame, words, det, *, capture_fn, ocr_fn, sleep,
                      allow_settlement=False, allow_generic_close_x=True, dynamic_reward_picker=None):
    receipt = det.kind == CommonPopupKind.SETTLEMENT_CONTINUE and det.action == PopupActionKind.CLICK_TARGET
    if (not receipt and det.action != PopupActionKind.CLICK_CLOSE_X
            and det.kind != CommonPopupKind.CHECK_IT_LATER_UNLOCK):
        return True
    from .currency_guard import is_forbidden_purchase_visual
    from .screen_evidence import merged
    from .screen_risk import PRICE_OR_CONFIRMATION, risk_words, spend_text, store_grid
    from .viewport import snapshot_canvas
    from .vision import changed_fraction, stable_control
    def proof(image, rows):
        if (image is None or is_forbidden_purchase_visual(image) or store_grid(rows, frame=image)
                or mp_navigation_blocked(image, rows)):
            return None
        if receipt:
            return _receipt_identity(image, rows, det)
        text = merged(rows) + "|" + spend_text(rows, frame=image)
        if risk_words(rows) or "交易" in text or PRICE_OR_CONFIRMATION.search(text):
            return None
        return ()

    if stopping(context) or not det.target:
        return False
    previous = proof(frame, words)
    if previous is None:
        return False
    first = snapshot_canvas(frame)
    if first is None:
        return False
    hall = bool(det.metadata.get("hall_reward"))
    sleep(.45 if hall else .22)
    if stopping(context):
        return False
    fresh = capture_fn(context)
    x, y = det.target
    if stopping(context) or not stable_control((first, fresh), (y-18, x-24, 48, 36)):
        return False
    if det.reason == "settlement_miss_out_skip_ad" and changed_fraction(
            first[y-20:y+20, x-80:x+80], fresh[y-20:y+20, x-80:x+80]) > .04:
        return False
    observed = ocr_fn(context, fresh, full_frame_roi(fresh))
    if stopping(context) or proof(fresh, observed) != previous:
        return False
    check = classify_common_popup(observed, frame=fresh, allow_settlement=allow_settlement and not hall,
                                  allow_generic_close_x=allow_generic_close_x,
                                  dynamic_reward_picker=dynamic_reward_picker)
    return bool(check and check.action == det.action and check.kind == det.kind
                and check.reason == det.reason and check.target == det.target
                and check.metadata == det.metadata and not stopping(context))


def dismiss_common_popups(
    context: Any,
    *,
    max_rounds: int = 3,
    carousel_max_swipes: int = 12,
    stop_on_spend: bool = False,
    expected_kind: CommonPopupKind | None = None,
    allow_generic_close_x: bool = True,
    allow_settlement: bool = False,
    allow_free_refill: bool = False,
    allow_watch_ad: bool = False,
    dynamic_reward_picker: Callable[[list[dict[str, Any]]], int | None] | None = None,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
) -> PopupDismissOutcome:
    """Detect and safely dismiss up to ``max_rounds`` recurring popups.

    Stops immediately without clicking on ``ABORT_SAFE`` (e.g., an uncloseable
    purchase prompt) or ``HANDOFF_CALLER`` (e.g., concurrent login or server
    error) so callers can enforce their own recovery boundaries.
    """
    sleep = cancellable_sleep(context, sleep)
    handled = 0
    detections: list[dict[str, Any]] = []
    confirmed_guides = set()
    guide_waits = 0

    retries = 0
    remaining = max(1, int(max_rounds))
    while remaining:
        if getattr(getattr(context, "tasker", None), "stopping", False):
            return PopupDismissOutcome(
                handled_count=handled,
                aborted=False,
                handoff_kind=None,
                stop_reason="tasker_stopping",
                detections=detections,
            )
        frame = capture_fn(context)
        words = ocr_fn(context, frame, full_frame_roi(frame))
        det = classify_common_popup(
            words,
            frame=frame,
            bgr=True,
            allow_generic_close_x=allow_generic_close_x,
            allow_settlement=allow_settlement,
            allow_free_refill=allow_free_refill,
            allow_watch_ad=allow_watch_ad,
            dynamic_reward_picker=dynamic_reward_picker,
        )
        if stopping(context):
            return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
        if expected_kind is None and stop_on_spend and allow_settlement:
            wait = navigation_wait(frame, words, det)
            if wait == "recheck_price":
                detections.append(dict(kind=wait, action="no_input", retry=retries+1))
                pair = recheck_hub(context, frame, words, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep)
                if stopping(context):
                    return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
                if pair is None:
                    return PopupDismissOutcome(handled, True, wait, wait + "_timeout", detections)
                return PopupDismissOutcome(handled, False, None, "clean" if not handled else "dismissed_all", detections)
            if wait:
                retries += 1
                detections.append(dict(kind=wait, action="no_input", retry=retries))
                if retries > 6:
                    return PopupDismissOutcome(handled, True, wait, wait + "_timeout", detections)
                sleep(.35)
                continue
        remaining -= 1
        if det is None:
            return PopupDismissOutcome(
                handled_count=handled,
                aborted=False,
                handoff_kind=None,
                stop_reason="clean" if handled == 0 else "dismissed_all",
                detections=detections,
            )

        detections.append(det.to_dict())
        if expected_kind is not None and det.kind != expected_kind:
            return PopupDismissOutcome(handled, True, det.kind.value, "popup_changed", detections)
        event_log("PUP", 1, "popup", kind=det.kind.value, action=det.action.value)

        if stop_on_spend and det.reason == DAILY_AD_CHECK:
            reason = close_verified_daily_ad(context, frame, first_words=words, capture_fn=capture_fn,
                                             ocr_fn=ocr_fn, sleep=sleep)
            detections[-1]["daily_ad_close"] = reason or "verified_x_only"
            if reason:
                return PopupDismissOutcome(handled, True, det.kind.value, reason, detections)
            handled += 1
            continue
        if stop_on_spend and allow_settlement:
            frame, words, det = review_pass_sample(context, frame, words, det, capture_fn=capture_fn,
                                                   ocr_fn=ocr_fn, sleep=sleep)
        if stop_on_spend and det.reason == PASS_UNLOCK_CHECK:
            reason = close_verified_pass_unlock(context, frame, det, capture_fn=capture_fn,
                                                first_words=words,
                                                ocr_fn=ocr_fn, sleep=sleep)
            if stopping(context):
                return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
            detections[-1]["pass_close"] = reason or "verified_x_only"
            if reason:
                return PopupDismissOutcome(handled, True, det.kind.value, reason, detections)
            handled += 1
            continue

        if det.kind == CommonPopupKind.REFILL_MODAL and (stop_on_spend or det.action == PopupActionKind.CLICK_CLOSE_X):
            if any(d.get("refill_close") for d in detections[:-1]):
                return PopupDismissOutcome(handled, True, det.kind.value, "refill_repeated", detections)
            reason = close_verified_refill(context, frame, words, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep)
            detections[-1]["refill_close"] = reason or "verified_x_only"
            if reason:
                return PopupDismissOutcome(handled, True, det.kind.value, reason, detections)
            handled += 1
            continue
        if stop_on_spend and det.kind == CommonPopupKind.FORBIDDEN_PURCHASE:
            event_log("CGD", 1, "blocked", kind=det.kind.value)
            return PopupDismissOutcome(handled, True, det.kind.value, "spend_guard", detections)

        if det.action is PopupActionKind.ABORT_SAFE:
            return PopupDismissOutcome(
                handled_count=handled,
                aborted=True,
                handoff_kind=det.kind.value,
                stop_reason=f"abort_safe:{det.reason}",
                detections=detections,
            )

        if det.action is PopupActionKind.HANDOFF_CALLER:
            return PopupDismissOutcome(
                handled_count=handled,
                aborted=False,
                handoff_kind=det.kind.value,
                stop_reason=f"handoff:{det.kind.value}",
                detections=detections,
            )

        if det.kind in confirmed_guides:
            # The acknowledgement can take several frames to disappear.
            # Do not toggle again, or use a missing label to fall back to X.
            if guide_waits >= 3:
                return PopupDismissOutcome(handled, True, det.kind.value, "popup_changed", detections)
            guide_waits += 1
            remaining += 1
            sleep(.35)
            continue

        if det.action in (PopupActionKind.CLICK_TARGET, PopupActionKind.CLICK_CLOSE_X):
            if det.target is None:
                return PopupDismissOutcome(
                    handled_count=handled,
                    aborted=True,
                    handoff_kind=det.kind.value,
                    stop_reason="missing_click_target",
                    detections=detections,
                )
            if not recheck_dismissal(context, frame, words, det, capture_fn=capture_fn,
                                     ocr_fn=ocr_fn, sleep=sleep, allow_settlement=allow_settlement,
                                     allow_generic_close_x=allow_generic_close_x,
                                     dynamic_reward_picker=dynamic_reward_picker):
                if stopping(context):
                    return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
                reason = "hall_reward_changed" if det.metadata.get("hall_reward") else "popup_changed"
                return PopupDismissOutcome(handled, True, det.kind.value, reason, detections)
            if det.kind == CommonPopupKind.CLUB_MILESTONE:
                point = club_later(frame, words, det)
                if not point:
                    return PopupDismissOutcome(handled, True, det.kind.value, "popup_changed", detections)
                sleep(.35)
                if stopping(context):
                    return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
                current = capture_fn(context)
                rows = ocr_fn(context, current, full_frame_roi(current))
                checked = club_later(current, rows, classify_common_popup(rows, frame=current))
                if stopping(context):
                    return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
                if not checked or max(abs(x-y) for x,y in zip(point, checked)) > 3:
                    return PopupDismissOutcome(handled, True, det.kind.value, "popup_changed", detections)
                confirmed_guides.add(det.kind)
            ok = click(context, *det.target)
            if not ok:
                return PopupDismissOutcome(
                    handled_count=handled,
                    aborted=True,
                    handoff_kind=det.kind.value,
                    stop_reason="click_failed",
                    detections=detections,
                )
            handled += 1
            sleep(0.75)
            continue

        if det.action is PopupActionKind.CHECK_AND_CONFIRM:
            if (det.kind == CommonPopupKind.STAR_UP_OR_UNLOCK_CAR
                    and any(d["kind"] == det.kind.value for d in detections[:-1])):
                return PopupDismissOutcome(handled, True, det.kind.value, "popup_changed", detections)
            reason = confirm_popup(context, det, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep,
                                   dynamic_reward_picker=dynamic_reward_picker)
            if stopping(context):
                return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
            if reason:
                return PopupDismissOutcome(handled, True, det.kind.value, reason, detections)
            if is_checkbox_guide(det):
                confirmed_guides.add(det.kind)
                guide_waits = 0
            handled += 1
            sleep(0.8)
            continue

        if det.action is PopupActionKind.SWIPE_TO_END_AND_CONFIRM:
            car_layout = layout_of_frame(frame)
            x1, y1 = car_layout.point_to_canvas(POPUP_COORDS_720P["carousel_swipe_from"], "center", v_anchor="center")
            x2, y2 = car_layout.point_to_canvas(POPUP_COORDS_720P["carousel_swipe_to"], "center", v_anchor="center")
            confirm_xy = det.target or car_layout.point_to_canvas(
                POPUP_COORDS_720P["carousel_confirm"], "center", v_anchor="center"
            )
            confirmed = False
            cur_frame = frame
            for step in range(max(1, int(carousel_max_swipes))):
                if getattr(getattr(context, "tasker", None), "stopping", False):
                    return PopupDismissOutcome(
                        handled_count=handled,
                        aborted=False,
                        handoff_kind=None,
                        stop_reason="tasker_stopping",
                        detections=detections,
                    )
                if step > 0:
                    words = ocr_fn(context, cur_frame, full_frame_roi(cur_frame))
                    fresh = classify_common_popup(words, frame=cur_frame, allow_settlement=True)
                    if fresh is None:
                        # Re-enter the outer loop without tapping a different page.
                        confirmed = True
                        break
                    if fresh.kind != det.kind or fresh.action != det.action:
                        detections.append(fresh.to_dict())
                        return PopupDismissOutcome(handled, True, fresh.kind.value,
                                                   "carousel_changed_or_guarded", detections)
                if is_season_carousel_confirm_lit(cur_frame, bgr=True):
                    if not click(context, *confirm_xy):
                        break
                    sleep(0.8)
                    confirmed = True
                    break
                if callable(getattr(context.tasker.controller, "post_touch_move", None)):
                    if not touch_swipe(context, (x1, y1), (x2, y2), 220, sleep=sleep):
                        break
                else:
                    from .settlement_watch import dispatching
                    if stopping(context):
                        break
                    with dispatching("swipe"):
                        if hasattr(context, "run_action_direct"):
                            from maa.pipeline import JActionType, JSwipe
                            context.run_action_direct(
                                JActionType.Swipe,
                                JSwipe(begin=(x1, y1, 1, 1), end=[(x2, y2, 1, 1)], duration=[220]),
                            )
                        else:
                            _wait_job(context.tasker.controller.post_swipe(x1, y1, x2, y2, 220))
                sleep(0.45)
                cur_frame = capture_fn(context)
            handled += 1
            if not confirmed:
                return PopupDismissOutcome(
                    handled_count=handled,
                    aborted=True,
                    handoff_kind=det.kind.value,
                    stop_reason="carousel_swipe_budget_exhausted",
                    detections=detections,
                )
            continue

        break

    return PopupDismissOutcome(
        handled_count=handled,
        aborted=False,
        handoff_kind=None,
        stop_reason="max_rounds_reached",
        detections=detections,
    )
