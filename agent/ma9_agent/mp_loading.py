"""Resolve a colour-only currency alert against the multiplayer loading screen.

No action or race-entry authority. Missing or contradictory evidence means stop.
"""
import re
import unicodedata

from .common_popups import CommonPopupKind
from .currency_guard import PURCHASE_MODAL_ROIS_720P
from .mp_event_screen import loading_paint, words_in
from .track_recognizer import detect_mp_match_phase, locate_mp_banner


_OVERLAY = re.compile(
    r"购买|消耗|点券|充值|支付|蓝币|花费|补油|礼包|加油|确认|取消|确定|补充|使用|"
    r"广告|金币|价格|错误|断线|断开|登录|重试|连接失败|连接中断|暂停|"
    r"[￥¥€£$]|BUY|PAY|PURCHASE|SPEND|REFILL|VOUCHER|CONFIRM|CANCEL|TOKEN|"
    r"WATCHAD|ERROR|DISCONNECT|LOGIN|RETRY|PAUSE"
)


def _overlay(words):
    # Confidence filters apply to positive evidence only.
    text = "".join(str(w.get("text", "")) for w in words)
    if _OVERLAY.search("".join(unicodedata.normalize("NFKC", text).upper().split())):
        return True
    x, y, w, h = PURCHASE_MODAL_ROIS_720P["right_btn"]
    # Additional check for faint price digits on the button's text baseline.
    # The original currency verdict still covers the entire button.
    return any(re.fullmatch(r"\d+([.,]\d+)*", t)
               for t, _, _ in words_in(words, (x, y+h/4, x+w, y+3*h/4), 0))


def _grid_columns(words):
    """Count distinct opponent slots, never duplicate a column across rows."""
    columns = set()
    for word in words:
        for text, cx, cy in words_in([word], (55, 475, 1225, 642), .80):
            _, _, w, h = word["box"]
            if not (re.fullmatch(r"[1-5],\d{3}", text) and 40 <= w <= 100 and 14 <= h <= 36):
                continue
            if min(abs(cy-y) for y in (500, 618)) > 20:
                continue
            col = round((cx-105)/305)
            if 0 <= col < 4 and abs(cx-(105+305*col)) <= 32:
                columns.add(col)
    return len(columns)


def passive_match_wait(frame, words, det, read_score, diagnostics):
    """Classify the underlying screen only when a suspected purchase blocks matching."""
    if det.kind != CommonPopupKind.FORBIDDEN_PURCHASE:
        return None
    if det.reason == "unresolved_spend_overlay":
        # The regular search page labels its cancel control. Never press it.
        other = [w for w in words if str(w.get("text", "")).strip().upper() not in ("取消", "CANCEL")]
        if (len(other) + 1 == len(words) and not _overlay(other)
                and detect_mp_match_phase(other, frame=frame) == "searching_players"):
            return "searching_players"
        return None
    if loading_grid_colour_only(frame, words, det, read_score=read_score, diagnostics=diagnostics):
        return "loading_grid_wait"
    return None


def loading_grid_colour_only(frame, words, det, *, event_car_score=None, diagnostics=None,
                             read_score=None):
    """True permits passive observation of this frame only."""
    if det.kind != CommonPopupKind.FORBIDDEN_PURCHASE or not det.currency_verdict:
        return False
    proof = det.currency_verdict.evidence
    info = diagnostics if diagnostics is not None else {}
    info.update(target=det.target, blue_pixels=proof.get("right_blue_token_px"), veto="currency")
    if (not proof.get("right_blue_token_hit") or any(proof.get(key) for key in (
            "visual_hit", "matched_keywords", "has_currency_symbol", "left_is_cancel", "right_looks_like_price"))):
        return False
    info["veto"] = "overlay"
    if _overlay(words):
        return False
    lap = locate_mp_banner(frame)
    info.update(lap=lap, veto="banner")
    if not lap:
        return False
    x, y, w, h = lap
    info["veto"] = "target"
    if det.reason == "forbidden_purchase_close_x":
        if read_score is not None:
            event_car_score = read_score(frame)
        info["score_verified"] = bool(event_car_score)
        if not loading_paint(frame, words, det.target, event_car_score, (x, y, x+w, y+h)):
            return False
    elif det.target is not None or det.reason != "forbidden_purchase_no_safe_dismiss":
        return False
    footer = any(t.upper().startswith(("正在载入比赛", "LOADINGRACE"))
                 for t, _, _ in words_in(words, (975, 636, 1250, 705), .8))
    columns = _grid_columns(words)
    info.update(footer=footer, columns=columns, veto=None if footer and columns >= 3 else "grid")
    return info["veto"] is None
