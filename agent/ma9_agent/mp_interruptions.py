"""Recognize MP interruptions and the explicit controls they expose."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
import re

import cv2
import numpy as np

from .popup_model import CommonPopupKind, PopupDetection
from .popup_recognition import classify_common_popup
from .popup_vision import (
    find_modal_pink_close_x,
    is_in_race_pause_menu_visual, is_modal_top_bar_dimmed,
)
from .popup_vision import mechanic_controls_visible
from .mp_loading import passive_match_wait
from .screen_evidence import center, compact, confidence, merged, only
from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND, spend_text, store_grid
from .viewport import action_layout
from .td_hud_reader import is_race_hud_alive


def _interruption(frame, words):
    # A loading caption can remain visible behind a server dialog. Do not
    # enable normal reward/guide actions on this path.
    return classify_common_popup(words, frame=frame, allow_generic_close_x=False,
                                 inspect_loading_overlay=True)


def _blocked_control(frame, words):
    # A dialog can be visually correct while a faint second line is a
    # confirmation, purchase or account-conflict prompt. Retain both orders.
    cues = merged(words) + "|" + spend_text(words, frame=frame)
    return bool(SPEND.search(cues) or PRICE_OR_CONFIRMATION.search(cues) or store_grid(words, frame=frame)
                or re.search("PAY|并行存取|其他设备|另一台设备|异地登录|重新登录|[账帐]号|顶号|LOGGEDINELSEWHERE", cues))


def _explicit_control(frame, words, kind):
    """Return only a labelled retry/resume button, never a fallback coordinate."""
    layout = action_layout(frame)
    if layout is None or is_race_hud_alive(frame, bgr=True).alive or _blocked_control(frame, words):
        return None
    text = merged(words)
    if kind == CommonPopupKind.SERVER_ERROR:
        if not any(name in text for name in (
                "服务器错误", "服务器繁忙", "无法在服务器上执行操作", "未能找到对手", "未找到对手",
                "SERVERERROR", "SERVERBUSY", "NOOPPONENTSWEREFOUND", "NOOPPONENTSFOUND")):
            return None
        return _match_error_x(frame)
    if kind == CommonPopupKind.CONNECTION_ERROR:
        if (not is_modal_top_bar_dimmed(frame)
                or not re.search(r"连接失败|连接错误|连接中断|无法连接|CONNECTIONERROR|CONNECTIONFAILED", text)):
            return None
        labels = {"重试", "RETRY", "重新连接", "RECONNECT"}
        bounds = layout.bounds_ltrb_to_canvas((440, 405, 840, 606), "center", v_anchor="center")
    elif kind == CommonPopupKind.IN_RACE_PAUSE_MENU:
        if not is_in_race_pause_menu_visual(frame) or not any(t in text for t in ("退出比赛", "QUIT")):
            return None
        labels = {"继续比赛", "返回游戏", "恢复游戏", "RESUME"}
        bounds = layout.bounds_ltrb_to_canvas((960, 175, 1220, 258), "right", v_anchor="center")
    else:
        return None
    item = only(w for w in words if compact(w.get("text")).upper() in labels)
    if item is None or confidence(item) < .85:
        return None
    point = center(item.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
    if not point:
        return None
    x, y = map(round, point)
    if bounds[0] <= x <= bounds[2] and bounds[1] <= y <= bounds[3]:
        return x, y
    return None


def _match_error_x(frame):
    # Only the observed error (3) layout. Never use the generic fallback point.
    layout = action_layout(frame)
    if layout is None:
        return None
    x, y, right, bottom = layout.bounds_ltrb_to_canvas((1030, 211, 1130, 278), "center", v_anchor="center")
    b, g, r = cv2.split(frame[y:bottom, x:right])
    if np.count_nonzero((r > 185) & (g < 75) & (b < 155)) < 800:
        return None
    pt = find_modal_pink_close_x(frame)
    l, t, r, b = layout.bounds_ltrb_to_canvas((1068, 233, 1098, 259), "center", v_anchor="center")
    if pt and l <= pt[0] <= r and t <= pt[1] <= b and not is_race_hud_alive(frame, bgr=True).alive:
        return pt
    return None


_BRACKET_TRANS = str.maketrans("（[【{）]】}", "(((())))")
_SERVER_OP_CODE = re.compile(
    r"(?:无法在服务器上执行操作|(?:UNABLE|COULDNOT|CANNOT|FAILED)TOEXECUTEOPERATIONONSERVER)\((\d{1,5})\)[。.]?"
)
_SERVER_OP_GENERIC = re.compile(
    r"无法在服务器上执行操作[。.]?|"
    r"(?:UNABLE|COULDNOT|CANNOT|FAILED)TOEXECUTEOPERATIONONSERVER\.?"
)
_SERVER_BUSY = re.compile(r"服务器繁忙(?:[，,。.]?请稍后(?:再|重)试[。.]?)?|SERVER(?:IS)?BUSY\.?")
_NO_OPPONENTS_LINE = re.compile(
    r"未(?:能)?找到对手(?:[，,。.]?请稍后(?:再|重)试[。.]?)?|NOOPPONENTS(?:WERE)?FOUND\.?"
)


def server_error_code(items) -> str | None:
    """Extract an explicit server-error / refusal code from OCR lines or rows.

    Bare titles such as ``服务器错误`` without an explicit body line return ``None``.
    """
    raw_lines = [
        item.get("text", "") if isinstance(item, dict) else str(item)
        for item in items
        if (item.get("confidence", 1.0) if isinstance(item, dict) else 1.0) >= 0.55
    ]
    lines = [re.sub(r"\s+", "", line).translate(_BRACKET_TRANS).upper() for line in raw_lines if str(line).strip()]
    candidates = [*lines, *(a + b for a, b in zip(lines, lines[1:]))]
    for line in candidates:
        if m := _SERVER_OP_CODE.fullmatch(line):
            return f"server_{m.group(1)}"
    for line in lines:
        if _SERVER_OP_GENERIC.fullmatch(line):
            return "server_operation_failed"
        if _SERVER_BUSY.fullmatch(line):
            return "server_busy"
        if _NO_OPPONENTS_LINE.fullmatch(line):
            return "no_opponents"
    return None


def _rejection_code(det):
    return server_error_code(det.observed_text)


QUEUE_EMPTY = "no_opponents_low_population"
_EMPTY_NOTICE = (
    ("未找到对手", 267, 244, 156),
    ("未找到对手。请稍后重试。", 633, 357, 274),
    ("免责声明:由于游戏在此时段在线人数较低,可能需要花费更多时间才能找到对手。游戏向", 640, 396, 936),
    ("更广范围受众开放后将会大幅改善该体验。", 634, 435, 432),
)


def empty_queue_notice(frame, words, *, settled=False):
    """The four-line rejection shown before race entry. Never a retry control."""
    from .currency_guard import is_forbidden_purchase_visual
    from .screen_risk import risk_words
    layout = action_layout(frame)
    if (not layout or layout.canvas_width != 1280 or layout.canvas_height not in (720, 802)
            or not _match_error_x(frame) or not is_modal_top_bar_dimmed(frame)
            or is_forbidden_purchase_visual(frame) or store_grid(words, frame=frame)
            or risk_words(words) != ("花费",)):
        return False
    dy = layout.extra_height // 2
    # The appearance animation briefly lightens the whole panel. It can
    # request fresh samples, but only the fully darkened panel can close.
    if settled:
        for y, x, h, w, bgr in ((221, 380, 41, 620, (35, 20, 10)),
                               (293, 171, 40, 932, (89, 48, 17)),
                               (475, 157, 25, 898, (92, 47, 16))):
            mean = frame[y+dy:y+dy+h, x:x+w, :3].mean(axis=(0, 1))
            if np.max(np.abs(mean - bgr)) > 18:
                return False
    remaining = {text: (x, y, width) for text, x, y, width in _EMPTY_NOTICE}
    explanation = None
    close_seen = False
    for word in words:
        pt = center(word.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        if not pt:
            return False
        x, y = pt[0], pt[1] - dy
        text = compact(word.get("text"))
        if not (150 <= x <= 1130 and 208 <= y <= 512):
            continue
        if (not close_seen and text in ("+", "X", "×") and 1068 <= x <= 1103
                and 229 <= y <= 260 and max(word["box"][2:]) <= 46):
            close_seen = True
            continue
        if text not in remaining or confidence(word) < .97:
            return False
        cx, cy, width = remaining.pop(text)
        if (abs(x-cx) > 9 or abs(y-cy) > 6 or abs(word["box"][2]-width) > 14
                or not 20 <= word["box"][3] <= 42):
            return False
        if text == _EMPTY_NOTICE[2][0]:
            explanation = word
    # Only the exact disclaimer says "花费更多时间". Retain every other
    # character, even weak OCR outside the dialog, for all normal vetoes.
    if remaining or explanation is None or CRITICAL.search(merged(words)):
        return False
    return not _blocked_control(frame, [w for w in words if w is not explanation])


class Probe(Enum):
    NONE = auto()
    TUTORIAL = auto()
    STABLE_MODAL = auto()
    ERROR_LAYOUT = auto()


class MatchProbe:
    """Cheap visual candidates before entry. Never run OCR on a moving flyover."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.previous = None
        self.previous_layout = None
        self.last_probe = None

    def inspect(self, frame, now, *, tutorial):
        layout = action_layout(frame)
        if layout is None or is_race_hud_alive(frame, bgr=True).alive:
            self.reset()
            return Probe.NONE
        if _match_error_x(frame):
            self.reset()
            return Probe.ERROR_LAYOUT
        if tutorial and mechanic_controls_visible(frame):
            self.reset()
            return Probe.TUTORIAL
        x, y, r, b = layout.bounds_ltrb_to_canvas((250, 200, 1030, 450), "center", v_anchor="center")
        panel = frame[y:b:4, x:r:4]
        old = self.previous if self.previous_layout == layout else None
        self.previous_layout = layout
        self.previous = panel.copy()
        if (old is not None and old.shape == panel.shape and panel.size
                and (self.last_probe is None or now - self.last_probe >= 3)
                and cv2.absdiff(old, panel).mean() < 3 and is_modal_top_bar_dimmed(frame)):
            self.last_probe = now
            return Probe.STABLE_MODAL
        return Probe.NONE


class Response(Enum):
    OBSERVE = auto()
    STOP = auto()
    VERIFY_REJECTION = auto()
    VERIFY_CONTROL = auto()
    VERIFY_REFILL = auto()


@dataclass(frozen=True)
class Interruption:
    response: Response
    popup: PopupDetection | None
    reason: str | None = None
    evidence: dict = field(default_factory=dict)


_STOP = {
    CommonPopupKind.CONCURRENT_LOGIN: "account_conflict",
    CommonPopupKind.DISCONNECTED_RESULT: "disconnected_result",
    CommonPopupKind.SERVER_ERROR: "server_result_unknown",
    CommonPopupKind.REFILL_MODAL: "stopped_popup_guard",
}


def recognize_interruption(frame, words, *, stage, probe=None, read_score=None, classic=False):
    """Resolve the scene and the overlay together. Nothing here authorizes an input."""
    if stage not in ("matching", "race"):
        raise ValueError(stage)
    if stage == "race":
        text = merged(words)
        if not (CRITICAL.search(text) or is_in_race_pause_menu_visual(frame) or re.search(
                r"网络|连接|断开|断线|登录|顶号|服务器|暂停|继续比赛|恢复游戏|退出比赛|重试|"
                r"NETWORK|CONNECTION|DISCONNECT|LOGIN|SERVER|PAUSE|RESUME|RETRY|QUIT", text)):
            return Interruption(Response.OBSERVE, None)
    error_layout = probe is Probe.ERROR_LAYOUT
    det = _interruption(frame, words)
    kind = det.kind if det else None
    if kind == CommonPopupKind.FORBIDDEN_PURCHASE:
        grid = {}
        if stage == "matching" and not error_layout:
            wait = passive_match_wait(frame, words, det, read_score, grid)
            if wait:
                return Interruption(Response.OBSERVE, det, wait, grid)
        return Interruption(Response.STOP, det, "stopped_popup_guard", grid)
    if det and det.reason == "unverified_interruption":
        return Interruption(Response.STOP, det, "stopped_popup_guard")
    if stage == "matching":
        if error_layout and det is None and empty_queue_notice(frame, words):
            return Interruption(Response.VERIFY_REJECTION, None, QUEUE_EMPTY)
        if error_layout and kind == CommonPopupKind.SERVER_ERROR:
            code = _rejection_code(det)
            if code:
                return Interruption(Response.VERIFY_REJECTION, det, code)
        if kind == CommonPopupKind.REFILL_MODAL and classic:
            return Interruption(Response.VERIFY_REFILL, det)
        if kind == CommonPopupKind.IN_RACE_PAUSE_MENU:
            return Interruption(Response.STOP, det, "entry_unconfirmed")
    if kind in _STOP:
        return Interruption(Response.STOP, det, _STOP[kind])
    if kind in (CommonPopupKind.CONNECTION_ERROR, CommonPopupKind.IN_RACE_PAUSE_MENU):
        return Interruption(Response.VERIFY_CONTROL, det)
    if error_layout:
        return Interruption(Response.STOP, det, "stopped_popup_guard")
    return Interruption(Response.OBSERVE, det)


def confirmed_rejection(frame, words, code):
    if not code or not _match_error_x(frame):
        return False
    det = _interruption(frame, words)
    if code == QUEUE_EMPTY:
        return det is None and empty_queue_notice(frame, words, settled=True)
    if not det or det.kind != CommonPopupKind.SERVER_ERROR or _rejection_code(det) != code:
        return False
    return not _blocked_control(frame, words)
