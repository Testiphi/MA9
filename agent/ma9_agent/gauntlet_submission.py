"""Shared qualification timing and server responses. No generic popup or restart clicks."""
from __future__ import annotations

import re

from .currency_guard import has_blue_token_pixels, is_forbidden_purchase_visual
from .gauntlet_controls import center, credible, inside
from .gauntlet_guard import DailyGuard, Halt, Sample, compact, merged
from .popup_vision import find_modal_pink_close_x, is_modal_top_bar_dimmed
from .screen_risk import SPEND, spend_text, store_grid
from .viewport import action_layout, capture_overlay

_COUNTDOWN = re.compile(r"(?:倒计时:?)?[○〇ＯO]?((?:\d{1,2}小时)?(?:\d{1,2}分)?\d{1,2}秒)")
_ERROR = re.compile(r"无法在服务器上执行操作(?:[(（]\d{1,5}[)）\]])?|服务器繁忙|服务器错误|连接超时|请稍后再试")
_OVER = re.compile(r"赛季已结束|你未能获得赛季资格")
_SYNC = re.compile(r"正在与服务器同步|同步中|正在同步|正在连接服务器|请稍候")
_ACCOUNT = re.compile(r"并行存取|异地登录|其他设备|另一台设备|登录|切换[账帐]号|切换区服|验证码")
_DANGER = re.compile(r"放弃|重开|重新挑战|确认|重新开始|花费|消耗|扣除|补充|价格|售价|支付|是否|取消|解锁|充[值钱]|订阅")
EXPIRED = "qualification_season_ended"


class QualificationGuard(DailyGuard):
    """This port only handles a free qualifier. Ranked ticket and paid operations keep their own guard."""

    def observe(self, frame, words, stage, *, expected_blue=None):
        if expected_blue is not None:
            raise Halt("hold_result_unverified")
        self.latest = None
        try:
            return super().observe(frame, words, stage)
        except Halt as exc:
            if exc.reason != "blue_tokens_conflicting":
                raise
            self.check()
            return Sample(self.frame, words, None, None)

    def read_return(self):
        """Read the modal first on Android. Only a full board can authorize a finish click."""
        stage = "qualification_return"
        frame = self.capture(stage)
        layout = action_layout(frame)
        if self.mobile_td and layout and is_modal_top_bar_dimmed(frame, bgr=True):
            roi = layout.roi_xywh_to_canvas((100, 130, 1080, 460), "center", v_anchor="center")
            rows = self.ocr_fn(self.context, frame, roi)
            self.check()
            sample = Sample(frame, list(rows), None, None)
            kind, point = response(sample)
            if kind:
                return sample, kind, point
        current = self.read(stage, frame=frame)
        return current, *response(current)


def event_seconds(sample, screen):
    """Use only the event countdown, never a ticket refill clock, a lap or another activity."""
    from .gauntlet_daily_fsm import GauntletScreenState as Screen

    if screen not in (Screen.HOME_DUEL_CARD, Screen.QUALIFICATION_INTRO, Screen.QUALIFICATION_SETUP):
        return None
    layout = action_layout(sample.frame)
    if not layout:
        return None
    located = [(compact(row.get("text")), center(row, frame=sample.frame)) for row in sample.words if credible(row)]
    located = [(s, pt) for s, pt in located if pt]
    found = []
    for label, (x, y) in located:
        hit = _COUNTDOWN.fullmatch(label)
        if not hit or y > layout.y_to_canvas(194, "top"):
            continue
        if screen is Screen.HOME_DUEL_CARD:
            if not any(t == "对决" and abs(px-x) < 65 and py > y+150 for t, (px, py) in located):
                continue
        elif (x > layout.x_to_canvas(580, "left") or not (
                label.startswith("倒计时") or any(t.rstrip(":") == "倒计时" and abs(py-y) < 52 and -35 < x-px < 200
                                                 for t, (px, py) in located))):
            continue
        h, m, s = (int(v or 0) for v in re.fullmatch(r"(?:(\d+)小时)?(?:(\d+)分)?(\d+)秒", hit[1]).groups())
        if m < 60 and s < 60 and h < 48:
            found.append(3600*h + 60*m + s)
    return found[0] if len(found) == 1 else None


def _uncovered(frame, point, w, h):
    box = capture_overlay(frame)
    x, y = point
    return not box or box[0] >= x+w or box[2] <= x-w or box[1] >= y+h or box[3] <= y-h


def recovered_finish(sample, original, expected):
    """Use the original pair plus one fresh, fully checked board after the server refused it."""
    from hashlib import sha256
    import json
    from .gauntlet_mobile_defense_pages import defense_scoreboard
    from .gauntlet_controls import nearby

    times = defense_scoreboard(sample)
    point = next(center(r, frame=sample.frame) for r in sample.words if compact(r.get("text")) == "完成资格赛")
    if (sha256(json.dumps(times).encode()).hexdigest() != expected or not nearby(original, point)
            or not _uncovered(sample.frame, point, 135, 45)):
        raise Halt("hold_result_unverified")
    return point


def _has_spend_or_danger(frame, rows, layout) -> bool:
    # A dimmed retry quote on the board can be split into two boxes behind the error.
    # Only disregard the exact left-hand caption. Keep every price and the whole modal.
    left = layout.roi_xywh_to_canvas((45, 610, 300, 105), "left", v_anchor="bottom")
    prompts = merged([r for r in rows if compact(r.get("text")) not in ("重新开始", "重新开始1")
                      or not inside(center(r, frame=frame), left)])
    return bool(
        SPEND.search(spend_text(rows, frame=frame))
        or _DANGER.search(prompts)
        or store_grid(rows, frame=frame)
        or is_forbidden_purchase_visual(frame, bgr=True)
    )


def response(sample):
    """Resolve the foreground before classifying the still-readable scoreboard behind it."""
    frame, rows = sample.frame, sample.words
    text = merged(rows)
    if _ACCOUNT.search(text):
        raise Halt("account_or_network_interruption", "stop_handoff_critical")
    layout = action_layout(frame)
    if not layout:
        raise Halt("invalid_frame")
    panel = layout.roi_xywh_to_canvas((125, 138, 1030, 435), "center", v_anchor="center")
    middle = [(compact(r.get("text")), center(r, frame=frame)) for r in rows
              if credible(r) and inside(center(r, frame=frame), panel)]
    message = "".join(s for s, _ in middle)
    if _OVER.search(message):
        return "ended", None
    close = layout.roi_xywh_to_canvas((950, 148, 255, 170), "center", v_anchor="center")
    if not (_ERROR.search(text) or _SYNC.search(text)):
        if not is_modal_top_bar_dimmed(frame, bgr=True):
            return None, None
        point = find_modal_pink_close_x(frame, bgr=True)
        if not (inside(point, close) and _uncovered(frame, point, 38, 38)):
            return None, None
        if _has_spend_or_danger(frame, rows, layout):
            raise Halt("spend_or_refill_prompt")
        from .engine.menu_evidence import _two_buttons
        if _two_buttons(frame, layout):
            return None, None
        return "error", point
    if _has_spend_or_danger(frame, rows, layout):
        raise Halt("spend_or_refill_prompt")
    # Sync can last tens of seconds during the Sunday rush. Never tap through it.
    if not _ERROR.search(message):
        return "wait", None
    from .engine.menu_evidence import _two_buttons
    if not is_modal_top_bar_dimmed(frame, bgr=True) or _two_buttons(frame, layout):
        return "wait", None
    point = find_modal_pink_close_x(frame, bgr=True)
    if inside(point, close) and _uncovered(frame, point, 38, 38):
        return "error", point
    area = layout.roi_xywh_to_canvas((455, 400, 370, 160), "center", v_anchor="center")
    buttons = [p for label, p in middle if label in ("确定", "关闭", "知道了", "OK") and inside(p, area)]
    if len(buttons) != 1 or not _uncovered(frame, buttons[0], 132, 48):
        return "wait", None
    x, y = buttons[0]
    if any(inside(center(row, frame=frame), (x-132, y-48, 264, 96))
           and compact(row.get("text")) not in ("确定", "关闭", "知道了", "OK") for row in rows):
        raise Halt("hold_submit_unverified")
    patch = frame[y-19:y+19, x-94:x+94]
    if (patch.shape == (38, 188, 3) and (patch.min(axis=2) > 190).mean() >= .65
            and not has_blue_token_pixels(frame, (x-132, y-48, 264, 96))[0]):
        return "error", buttons[0]
    return "wait", None
