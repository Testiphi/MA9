"""Bounded verified popup actions and backwards-compatible recognition exports."""
from __future__ import annotations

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
    find_modal_pink_close_x, is_in_race_pause_menu_visual, is_modal_top_bar_dimmed,
    is_season_carousel_confirm_lit, is_season_carousel_visual, is_syndicate_hazard_full_visual,
    is_yellow_promo_visual, pick_dynamic_reward_card,
)
from .popup_recognition import classify_common_popup
from .selection_runtime import frame_of, ocr_roi
from .track_recognizer import mp_navigation_blocked


def navigation_wait(frame, words, popup):
    """Wait-only evidence. Never mark a suspicious frame clean or supply a target."""
    from .screen_evidence import center, compact, confidence
    from .screen_risk import hub_price_recheck, risk_words
    if popup:
        if (popup.kind == CommonPopupKind.FORBIDDEN_PURCHASE and popup.reason == "unverified_spend"
                and hub_price_recheck(words, frame)):
            return "recheck_price"
        return None
    if any(confidence(r) >= .8 and (p := center(r.get("box")))
           and 410 <= p[0] <= 880 and 584 <= p[1] <= 695
           and re.fullmatch(r"(?:你离开时)?所有(?:车辆|车)的?(?:汽油|油量)(?:已|已经)(?:加满|回满|恢复满)!?",
                            compact(r.get("text"))) for r in words):
        from .currency_guard import is_forbidden_purchase_visual
        if not risk_words(words) and not is_forbidden_purchase_visual(frame):
            return "bottom_notice"
    return None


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
    read = ocr_fn(context, second, (0, 0, 1280, 720))
    det = classify_common_popup(read, frame=second, allow_settlement=True)
    if (stopping(context) or not det or det.kind != CommonPopupKind.REFILL_MODAL
            or _refill_proof(second, read) != proof):
        return "refill_changed"
    fresh = capture_fn(context)
    x, y = proof[1]
    if (stopping(context) or _refill_cross(fresh) != (x, y)
            or cv2.absdiff(fresh[115:590, 200:1210], second[115:590, 200:1210]).mean() > 2
            or cv2.absdiff(fresh[y-30:y+30, x-30:x+30], second[y-30:y+30, x-30:x+30]).mean() > 1):
        return "refill_changed"
    if stopping(context) or not click(context, x, y):
        return "refill_close_failed"
    sleep(.8)
    if stopping(context):
        return "tasker_stopping"
    after = capture_fn(context)
    if stopping(context) or _refill_cross(after) or mp_navigation_blocked(after):
        return "refill_close_unconfirmed"
    observed = ocr_fn(context, after, (0, 0, 1280, 720))
    if stopping(context) or classify_common_popup(observed, frame=after, allow_settlement=True):
        return "refill_close_unconfirmed"
    return None




def close_verified_daily_ad(context, frame, *, capture_fn, ocr_fn, sleep):
    """Recognition only. Never invoke the pipeline action or use the offer button."""
    def cross(image):
        if stopping(context) or not _daily_ad_layout(image):
            return None
        result = context.run_recognition("通用弹窗_关闭广告", image)
        best = getattr(result, "best_result", None)
        box = getattr(best, "box", None)
        if (not getattr(result, "hit", False) or getattr(best, "score", 0) < .93
                or not box or tuple(box[2:]) != (39, 39)):
            return None
        x, y = int(box[0]) + 19, int(box[1]) + 19
        return (x, y) if abs(x - 1080) <= 2 and abs(y - 118) <= 2 else None

    if not callable(getattr(context, "run_recognition", None)):
        return "daily_ad_no_recognition"
    target = cross(frame)
    if not target or stopping(context):
        return "daily_ad_no_cross"
    sleep(.2)
    if stopping(context):
        return "tasker_stopping"
    second = capture_fn(context)
    if stopping(context) or cross(second) != target or stopping(context):
        return "daily_ad_changed"
    words = ocr_fn(context, second, (0, 0, 1280, 720))
    current = classify_common_popup(words, frame=second, allow_settlement=True)
    if stopping(context) or not current or current.reason != DAILY_AD_CHECK:
        return "daily_ad_changed"
    fresh = capture_fn(context)
    if (stopping(context) or not _daily_ad_layout(fresh)
            or cv2.absdiff(fresh[72:648, 154:1126], second[72:648, 154:1126]).mean() > 1
            or cv2.absdiff(fresh[99:138, 1061:1100], second[99:138, 1061:1100]).mean() > 1
            or cross(fresh) != target or stopping(context)):
        return "daily_ad_changed"
    if not click(context, *target):
        return "daily_ad_close_failed"
    sleep(.8)
    if stopping(context):
        return "tasker_stopping"
    return "daily_ad_still_visible" if _daily_ad_layout(capture_fn(context)) else None




def close_verified_pass_unlock(context, frame, det, *, capture_fn, ocr_fn, sleep):
    """Check all four native templates twice via recognition only. Return failure or None."""
    recognize = getattr(context, "run_recognition", None)
    if not callable(recognize) or det.reason != PASS_UNLOCK_CHECK or not det.target:
        return "pass_proof_missing"

    def proven(image):
        if stopping(context):
            return False
        # The pipeline node is an AND of level prefix, unlocked suffix, free
        # claim label and X. Do not run its action or its next nodes.
        try:
            return bool(getattr(recognize("多人结算_通行证升级关闭", image), "hit", False))
        except Exception:
            return False

    if not proven(frame) or stopping(context):
        return "pass_templates_missing"
    sleep(0.18)
    if stopping(context):
        return "tasker_stopping"
    fresh = capture_fn(context)
    if stopping(context):
        return "tasker_stopping"
    words = ocr_fn(context, fresh, (0, 0, 1280, 720))
    current = classify_common_popup(words, frame=fresh, allow_settlement=True)
    if (not current or current.reason != PASS_UNLOCK_CHECK or not current.target
            or any(abs(a - b) > 3 for a, b in zip(current.target, det.target)) or not proven(fresh)):
        return "pass_screen_changed"
    if stopping(context) or not click(context, *current.target):
        return "pass_close_failed"
    sleep(0.8)
    if stopping(context):
        return "tasker_stopping"
    after = capture_fn(context)
    if find_modal_pink_close_x(after) == current.target or proven(after):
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


def _confirm_mechanic(context, *, capture_fn, ocr_fn, sleep):
    """One checkbox transition at most. Never reuse the old confirmation target."""
    from .popup_vision import mechanic_controls

    def read():
        if stopping(context):
            return None
        frame = capture_fn(context)
        if stopping(context):
            return None
        words = ocr_fn(context, frame, (0, 0, 1280, 720))
        fresh = classify_common_popup(words, frame=frame, inspect_loading_overlay=True)
        if stopping(context) or not fresh or fresh.kind != CommonPopupKind.GAMEPLAY_MECHANIC_TIP:
            return None
        return mechanic_controls(frame, words)

    controls = read()
    if not controls or read() != controls:
        return "tip_changed_or_guarded"
    box, checked, target, label = controls
    if not checked:
        if not click(context, *box):
            return "selection_click_failed"
        sleep(.35)
        fresh = read()
        if not fresh or not fresh[1] or fresh[3] != label:
            return "tip_checkbox_unverified"
        if any(abs(a-b) > 5 for a, b in zip(box + target, fresh[0] + fresh[2])):
            return "tip_changed_or_guarded"
        target = fresh[2]
    if stopping(context):
        return "tasker_stopping"
    return None if click(context, *target) else "confirm_click_failed"


def confirm_popup(context: Any, det: PopupDetection, *, capture_fn, ocr_fn, sleep,
                  dynamic_reward_picker=None) -> str | None:
    """Return a failure reason. Never confirm a stale or unlit reward."""
    sleep = cancellable_sleep(context, sleep)
    if det.kind == CommonPopupKind.GAMEPLAY_MECHANIC_TIP:
        return _confirm_mechanic(context, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep)
    if det.checkbox_target is not None:
        if not click(context, *det.checkbox_target):
            return "selection_click_failed"
        sleep(0.35)
    if stopping(context):
        return "tasker_stopping"
    target = det.target
    if det.reason == "settlement_dynamic_reward_pick_one":
        if det.checkbox_target is None:
            return "missing_reward_choice"
        for _ in range(4):
            if stopping(context):
                return "tasker_stopping"
            frame = capture_fn(context)
            words = ocr_fn(context, frame, (0, 0, 1280, 720))
            fresh = classify_common_popup(words, frame=frame, allow_settlement=True,
                                          dynamic_reward_picker=dynamic_reward_picker)
            if fresh is None or fresh.reason != det.reason or fresh.action != det.action:
                return "reward_screen_changed_or_guarded"
            target = _find_word_center(words, ("确认", "CONFIRM", "CLAIM", "领取"), roi=(450, 540, 380, 140))
            if target:
                x, y = target
                r, g, b = _normalize_frame_720p_rgb(frame)[y-22:y+22, x-76:x+76].transpose(2, 0, 1)
                if np.mean((g > 180) & (r > 110) & (b < 120)) >= 0.30:
                    break
            sleep(0.20)
        else:
            return "reward_confirm_unlit"
    elif det.checkbox_target is not None:
        frame = capture_fn(context)
        if stopping(context):
            return "tasker_stopping"
        words = ocr_fn(context, frame, (0, 0, 1280, 720))
        fresh = classify_common_popup(words, frame=frame, allow_settlement=True)
        if not fresh or fresh.kind != det.kind or fresh.action != det.action or fresh.target != target:
            return "tip_changed_or_guarded"
    if target is None or not click(context, *target):
        return "confirm_click_failed"
    return None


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
        words = ocr_fn(context, frame, (0, 0, 1280, 720))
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
            reason = close_verified_daily_ad(context, frame, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep)
            detections[-1]["daily_ad_close"] = reason or "verified_x_only"
            if reason:
                return PopupDismissOutcome(handled, True, det.kind.value, reason, detections)
            handled += 1
            continue
        if stop_on_spend and det.reason == PASS_UNLOCK_CHECK:
            reason = close_verified_pass_unlock(context, frame, det, capture_fn=capture_fn,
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

        if det.action in (PopupActionKind.CLICK_TARGET, PopupActionKind.CLICK_CLOSE_X):
            if det.target is None:
                return PopupDismissOutcome(
                    handled_count=handled,
                    aborted=True,
                    handoff_kind=det.kind.value,
                    stop_reason="missing_click_target",
                    detections=detections,
                )
            if det.metadata.get("hall_reward"):
                sleep(.45)
                if stopping(context):
                    return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
                fresh_frame = capture_fn(context)
                fresh_words = ocr_fn(context, fresh_frame, (0, 0, 1280, 720))
                fresh = classify_common_popup(fresh_words, frame=fresh_frame)
                if stopping(context):
                    return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
                if not fresh or fresh.metadata != det.metadata or fresh.target != det.target:
                    return PopupDismissOutcome(handled, True, det.kind.value, "hall_reward_changed", detections)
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
            reason = confirm_popup(context, det, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep,
                                   dynamic_reward_picker=dynamic_reward_picker)
            if stopping(context):
                return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
            if reason:
                return PopupDismissOutcome(handled, True, det.kind.value, reason, detections)
            handled += 1
            sleep(0.8)
            continue

        if det.action is PopupActionKind.SWIPE_TO_END_AND_CONFIRM:
            x1, y1 = POPUP_COORDS_720P["carousel_swipe_from"]
            x2, y2 = POPUP_COORDS_720P["carousel_swipe_to"]
            confirm_xy = det.target or POPUP_COORDS_720P["carousel_confirm"]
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
                    words = ocr_fn(context, cur_frame, (0, 0, 1280, 720))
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
                elif hasattr(context, "run_action_direct"):
                    from maa.pipeline import JActionType, JSwipe
                    if stopping(context):
                        break
                    context.run_action_direct(
                        JActionType.Swipe,
                        JSwipe(begin=(x1, y1, 1, 1), end=[(x2, y2, 1, 1)], duration=[220]),
                    )
                else:
                    if stopping(context):
                        break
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
