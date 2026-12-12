"""Bounded, guarded return to Home for the standalone MFA popup task."""
from __future__ import annotations

import time

import cv2

from .common_popups import (
    CommonPopupKind as Kind, PASS_UNLOCK_CHECK, PopupActionKind, classify_common_popup,
    dismiss_common_popups,
)
from .mp_control import cancellable_sleep, click, stopping
from .mp_runtime import _verified_interrupt_target
from .selection_runtime import frame_of, ocr_roi
from .td_hud_reader import is_race_hud_alive


def run_popup_tool(context, *, capture_fn=frame_of, ocr_fn=ocr_roi, sleep=time.sleep, limit=16):
    """Never start a race, dismiss a login conflict, or infer Home from a clean OCR."""
    sleep = cancellable_sleep(context, sleep)
    history = []
    retries = 0
    unknown = 0

    def finish(reason):
        return dict(success=reason == "home", reason=reason, handled=len(history), actions=history)

    def hit(node, image):
        if stopping(context):
            return False
        return bool(getattr(context.run_recognition("通用弹窗_" + node, image), "hit", False))

    def read():
        if stopping(context):
            return None, [], None
        frame = capture_fn(context)
        if stopping(context) or is_race_hud_alive(frame, bgr=True).alive:
            return None, [], None
        words = ocr_fn(context, frame, (0, 0, 1280, 720))
        det = classify_common_popup(words, frame=frame, allow_settlement=True, inspect_loading_overlay=True)
        return frame, words, det

    def navigation(frame, words):
        if stopping(context):
            return "unknown", None
        ad = context.run_recognition("通用弹窗_关闭广告", frame)
        if getattr(ad, "hit", False):
            box = getattr(getattr(ad, "best_result", None), "box", None)
            if box and len(box) == 4:
                x, y = round(box[0]+box[2]/2), round(box[1]+box[3]/2)
                if 1000 <= x <= 1160 and 70 <= y <= 180:
                    return "close_ad", (x, y)
            return "unknown", None
        if hit("车库外观领取", frame):
            for item in words:
                box = item.get("box")
                if (str(item.get("text", "")).strip() == "立即领取" and item.get("confidence", 0) >= .9
                        and box and len(box) == 4):
                    x, y = round(box[0]+box[2]/2), round(box[1]+box[3]/2)
                    if 900 <= x <= 1020 and 545 <= y <= 595:
                        return "garage_claim", (x, y)
            return "unverified_claim", None
        if hit("已到主页", frame):
            return "home", None
        if hit("逐级返回", frame):
            return "back", (40, 30)
        return "unknown", None

    for _ in range(limit):
        frame, words, det = read()
        if stopping(context):
            return finish("stopped")
        if frame is None:
            return finish("race_in_progress")
        text = "".join(str(w.get("text", "")) for w in words).upper()
        if any(signal in text for signal in ("正在等待其他玩家", "正在载入比赛", "寻找对手",
                                             "WAITING FOR OTHER PLAYERS", "SEARCHING FOR OPPONENTS")):
            return finish("race_in_progress")
        if det and det.kind in (Kind.CONNECTION_ERROR, Kind.SERVER_ERROR):
            if retries >= 2:
                return finish("retry_exhausted")
            target = _verified_interrupt_target(context, frame, words, det.kind,
                                                capture_fn=capture_fn, ocr_fn=ocr_fn)
            if not target:
                return finish("network_unverified")
            action = det.kind.value
            retries += 1
        elif det:
            if det.kind in (Kind.CONCURRENT_LOGIN, Kind.DISCONNECTED_RESULT, Kind.IN_RACE_PAUSE_MENU,
                            Kind.SETTLEMENT_CONTINUE, Kind.REFILL_MODAL):
                return finish(det.kind.value)
            if det.action == PopupActionKind.ABORT_SAFE and det.reason != PASS_UNLOCK_CHECK:
                return finish("spend_guard")
            out = dismiss_common_popups(context, max_rounds=1, stop_on_spend=True, allow_settlement=True,
                                        expected_kind=det.kind, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep)
            if stopping(context):
                return finish("stopped")
            if out.aborted or out.handoff_kind or out.handled_count != 1:
                return finish("popup_changed_or_blocked")
            history.append(det.kind.value)
            continue
        else:
            action, target = navigation(frame, words)
            if action == "unknown":
                unknown += 1
                if unknown >= 3:
                    return finish("unknown")
                sleep(.4)
                continue
            if action == "unverified_claim":
                return finish(action)
            sleep(.2)
            fresh, second, overlay = read()
            if stopping(context):
                return finish("stopped")
            if fresh is None or overlay or navigation(fresh, second) != (action, target):
                return finish("page_changed")
            if action == "home":
                return finish("home")
            if stopping(context):
                return finish("stopped")
            last = capture_fn(context)
            x, y = target
            if (is_race_hud_alive(last, bgr=True).alive or last.shape != fresh.shape
                    or cv2.absdiff(last, fresh)[y-24:y+24, x-35:x+35].mean() > 2):
                return finish("page_changed")
        if not click(context, *target):
            return finish("stopped" if stopping(context) else "click_failed")
        history.append(action)
        unknown = 0
        sleep(1.2 if det else .7)
    return finish("step_limit")
