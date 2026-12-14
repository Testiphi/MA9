"""Resolve a colour-only currency alert against the multiplayer loading screen.

No action or race-entry authority. Missing or contradictory evidence means stop.
"""
import re

from .popup_model import CommonPopupKind
from .currency_guard import PURCHASE_MODAL_ROIS_720P
from .mp_event_screen import loading_paint
from .screen_evidence import Evidence, words_in
from .screen_risk import CRITICAL, SPEND
from .track_recognizer import detect_mp_match_phase, locate_mp_banner


_OVERLAY = re.compile(
    r"确认|取消|确定|补充|使用|金币|价格|错误|断开|登录|重试|暂停|"
    r"PAY|CONFIRM|CANCEL|ERROR|LOGIN|RETRY|PAUSE"
)


def _opponent_artwork(frame, token):
    """A single ambiguous glyph must occupy the icon strip of a complete grid.

    Check repeated score borders on both sides of the suspected modal and
    the adjacent shields. A single emblem or a price-like string cannot
    identify a loading page.
    """
    if (len(token.text) != 1 or token.score >= .5 or not 8 <= token.width <= 20
            or not 8 <= token.height <= 21):
        return False
    # Derive slot locations from the score panels, not individual badge designs.
    columns = (55, 359, 663, 967)
    if not any(token.inside((x+60, 565, x+82, 585)) for x in columns[:3]):
        return False
    for row, count in ((500, 4), (618, 3)):
        for x in columns[:count]:
            for y in (row-13, row+12):
                border = frame[y, x:x+82]
                if (border.min(1) > 145).mean() < .92:
                    return False
            if (frame[row-10:row+10, x+18:x+76].max(2) < 110).mean() < .35:
                return False
    for x in columns[:3]:
        tile = frame[568:576, x+40:x+50].astype("int16")
        if ((tile[:, :, :2].min(2) - tile[:, :, 2]) > 55).mean() < .7:
            return False
    return True


def _overlay(words, *, grid_frame=None, diagnostics=None):
    words = Evidence.read(words)
    if any(pattern.search(words.all_text) for pattern in (SPEND, CRITICAL, _OVERLAY)):
        return True
    x, y, w, h = PURCHASE_MODAL_ROIS_720P["right_btn"]
    # Additional check for faint price digits on the button's text baseline.
    # The original currency verdict still covers the entire button.
    digits = [w for w in words.region((x, y+h/4, x+w, y+3*h/4), 0)
              if re.fullmatch(r"\d+([.,]\d+)*", w.text)]
    if len(digits) == 1 and grid_frame is not None and _opponent_artwork(grid_frame, digits[0]):
        if diagnostics is not None:
            diagnostics["grid_artwork"] = digits[0].point
        return False
    return bool(digits)


def _grid_columns(words):
    """Count distinct opponent slots, never duplicate a column across rows."""
    columns = set()
    for word in Evidence.read(words).region((55, 475, 1225, 642), .80):
        if not (re.fullmatch(r"[1-5],\d{3}", word.text) and 40 <= word.width <= 100 and 14 <= word.height <= 36):
            continue
        if min(abs(word.y-y) for y in (500, 618)) > 20:
            continue
        col = round((word.x-105)/305)
        if 0 <= col < 4 and abs(word.x-(105+305*col)) <= 32:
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
    words = Evidence.read(words)
    proof = det.currency_verdict.evidence
    info = diagnostics if diagnostics is not None else {}
    info.update(target=det.target, blue_pixels=proof.get("right_blue_token_px"), veto="currency")
    if (not proof.get("right_blue_token_hit") or any(proof.get(key) for key in (
            "visual_hit", "matched_keywords", "has_currency_symbol", "left_is_cancel", "right_looks_like_price"))):
        return False
    info["veto"] = "overlay"
    if _overlay(words, grid_frame=frame if det.reason == "forbidden_purchase_close_x" else None,
                diagnostics=info):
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
        if not loading_paint(frame, words, det.target, event_car_score, (x, y, x+w, y+h),
                             evidence=info, crop_verified=read_score is not None):
            return False
    elif det.target is not None or det.reason != "forbidden_purchase_no_safe_dismiss":
        return False
    footer = any(t.upper().startswith(("正在载入比赛", "LOADINGRACE"))
                 for t, _, _ in words_in(words, (975, 636, 1250, 705), .8))
    columns = _grid_columns(words)
    info.update(footer=footer, columns=columns, veto=None if footer and columns >= 3 else "grid")
    return info["veto"] is None
