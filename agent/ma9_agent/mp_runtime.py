"""Multiplayer execution, guarded inputs and lifecycle checkpoints."""

from __future__ import annotations

from .mp_hub import read_hub, upper_entry
from .viewport import action_layout, full_frame_roi, layout_of_frame
from .device_port import ReceiptOverlay, capture_page, session_roots
from .mp_classic_screen import (
    CLASSIC_RATING_THRESHOLDS, MP_INTRO_RATING_ROI_720P, MP_INTRO_BOTTOM_ROI_720P,
    MP_DETAIL_FUEL_ROI_720P, MP_DETAIL_PLAY_BTN_ROI_720P, MP_DETAIL_TD_ON_ROI_720P,
    MP_DETAIL_TD_OFF_ROI_720P, MP_DETAIL_TD_ON_TAP_720P, MP_DETAIL_BACK_TAP_720P,
    MP_OWNED_TOGGLE_ROI_720P, MP_OWNED_TOGGLE_TAP_720P, MP_BLUEPRINT_CLOSE_ROI_720P,
    MP_BLUEPRINT_CLOSE_TAP_720P, MP_SAFE_SWIPE_Y_720P, parse_league_from_text,
    infer_league_from_rating, MPLobbyStatus, read_mp_lobby_status, MPDetailStatus,
    mp_car_list_league, selected_league, read_mp_detail_status,
)
from .mp_card_screen import (
    MPCardVisual, _norm_car_key, match_priority_car_index, find_league_dividers, scan_mp_viewport,
    filter_cards_left_of_divider, is_owned_filter_enabled_visual, is_blueprint_modal_open,
    _same_ordered_card,
)
from .mp_detail_match import (
    detail_identity, detail_star_check, _unique_model_label, _clipped_card_match,
    _repeated_detail_zero_match, _missing_card_rank_match, _scroll_fragment, _scroll_pair,
    _verify_detail, performance_gate, resolve_detail,
)
from .mp_result_screen import (
    ResultObservation, _LOSS_MASKS, _lit_loss_symbol, _verified_loss_result, _finish_identity, _conversion_transition, rating_recheck,
)
from .mp_interruptions import (
    MatchProbe, Probe, Response, QUEUE_EMPTY, confirmed_rejection, recognize_interruption,
    _interruption, _explicit_control, _match_error_x,
)
from .mp_event_rewards import (
    rating_offer, settlement_button, classic_chest_target,
    classic_pack_target, classic_receipt_target, next_classic_chest_league,
    league_carousel_state, league_preview_target, ranked_trial_receipt, verified_trial_payout,
    promotion_step, promotion_recheck, league_preview_transition, trial_placement_window, trial_preview_wait,
)
from .huawei_overlay import candidate as huawei_candidate
from .navigation import _home_icon, navigation_template, recover_navigation
from .ma9_log import log as event_log

import time
from typing import Any, Callable, Mapping, Sequence

import cv2
import numpy as np

from .common_popups import (
    PASS_UNLOCK_CHECK, CommonPopupKind, PopupActionKind, classify_common_popup,
    DAILY_AD_CHECK, close_verified_daily_ad, close_verified_pass_unlock, close_verified_refill, confirm_popup,
    review_pass_sample,
    dismiss_common_popups, find_modal_pink_close_x, is_checkbox_guide, navigation_wait, recheck_dismissal, recheck_hub,
    is_modal_top_bar_dimmed, is_in_race_pause_menu_visual,
)
from .currency_guard import has_blue_token_pixels
from .models import League, Rect
from .mp_control import cancellable_sleep, click as _tap, stopping as _is_stopping, touch_swipe
from .mp_event_runtime import EventSession, stop_message
from .mp_event_screen import CLASSIC_LIMIT
from .mp_observation import FrameReader
from . import ocr_regions
from .mp_stats import (
    MPSessionStats,
    RaceTapeRecord,
    append_race_tape,
    parse_top_bar_currencies,
    enqueue_upload, atomic_json, append_event, build_race_tape_upload_payload, save_guard_frame,
)
from .selection_runtime import frame_of, ocr_roi
from .track_recognizer import (
    TrackRecognizer,
    locate_mp_banner,
    mp_navigation_blocked,
    load_multiplayer_extra_tracks,
    recognize_mp_track_before_race,
    record_unmatched_mp_track,
)
from .vehicle_screen import (
    LEAGUE_CENTERS,
    detect_cards,
    normalize,
    parse_fuel,
    selected_league as _raw_selected_league,
)
from .vehicle_selector import PageTracker, SelectionStatus, pixel_fingerprint_2x3
from .mp_car_policy import (
    FULL_AND_LEAGUE,
    FULL_SCORE_RULES,
    load_mp_car_selection_strategy,
    parse_custom_priority_cars,
    build_effective_car_strategy,
    configure_fuel_policy,
    _remember_position,
    _fuel_rank,
    advance_fuel_order,
    build_dynamic_reward_picker,
    _coerce_league,
    check_mp_stop_condition,
)
from .mp_car_selection import (
    no_inertia_swipe,
    _recover_from_blueprint_modal,
    anchor_league_right_end,
    max_rank_catalog,
    ensure_touchdrive_on_detail,
    select_mp_car_smart,
)


def _emit_mp_gui_log(context: Any, text: str, *, enabled: bool = True) -> None:
    """Emit a live Chinese status line to stdout and MFAAvalonia's focus log pane."""
    if not enabled or not text:
        return
    from .device_port import AndroidContextBridge
    from .player_workflow import gui_display
    text = gui_display(text)
    print(text, flush=True)
    if _is_stopping(context):
        return
    if isinstance(context, AndroidContextBridge):
        context.emit_gui_log(text)
        return
    if not hasattr(context, "run_action"):
        return
    try:
        entry = "MA9MPProgressLog"
        gui_text = str(text).replace("/", "／")
        context.run_action(
            entry,
            box=(0, 0, 0, 0),
            pipeline_override={
                entry: {
                    "action": "DoNothing",
                    "pre_delay": 0,
                    "post_delay": 0,
                    "pre_wait_freezes": 0,
                    "post_wait_freezes": 0,
                    "next": [],
                    "focus": {
                        "Node.Action.Starting": {
                            "content": gui_text,
                            "display": "log",
                            "trace": False,
                        }
                    },
                }
            },
        )
    except Exception:
        pass


MP_INTRO_START_TAP_720P: tuple[int, int] = (1110, 650)
MP_DETAIL_START_RACE_TAP_720P: tuple[int, int] = (1110, 650)
MP_SETTLEMENT_CONTINUE_TAP_720P: tuple[int, int] = (1090, 655)


def _enter_car_list_from_intro(
    context: Any,
    *,
    intro_frame=None,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[bool, np.ndarray]:
    """Tap Intro '开始' and wait cleanly up to ~15s for Car List to load without spam-tapping."""
    sleep = cancellable_sleep(context, sleep)
    point = layout_of_frame(intro_frame).point_to_canvas(MP_INTRO_START_TAP_720P, "right", v_anchor="bottom")
    if not _tap(context, *point):
        return False, capture_fn(context)
    frame = capture_fn(context)
    from .car_slots import stationary_with_wallet
    previous = tier = None
    for _ in range(60):
        if _is_stopping(context):
            return False, frame
        sleep(0.25)
        if _is_stopping(context):
            return False, frame
        frame = capture_fn(context)
        current = selected_league(frame)
        if current is not None and current == tier and stationary_with_wallet(previous, frame):
            return True, frame
        tier, previous = current, frame.copy() if current is not None else None
    return False, frame


def _return_via_home(context, root, frame, *, capture_fn, ocr_fn, sleep):
    """Exit a nested page only via the verified white home icon, never a blind Back."""
    template = navigation_template(root)
    for _ in range(2):
        if not _home_icon(frame, template) or _is_stopping(context):
            return frame
        words = ocr_fn(context, frame, full_frame_roi(frame))
        lobby = read_mp_lobby_status(words, frame=frame, bundle_root=root)
        if (lobby.on_intro_screen and lobby.league is not None
                or mp_navigation_blocked(frame, words)
                or classify_common_popup(words, frame=frame, allow_settlement=True)
                or _is_stopping(context)):
            return frame
        frame = capture_fn(context)
    if _home_icon(frame, template) and not mp_navigation_blocked(frame):
        if _tap(context, *layout_of_frame(frame).point_to_canvas((1250, 30), "right")):
            for _ in range(10):
                sleep(.25)
                if _is_stopping(context):
                    break
                frame = capture_fn(context)
                if not _home_icon(frame, template):
                    sleep(.6)
                    if not _is_stopping(context):
                        frame = capture_fn(context)
                    break
    return frame


def _intro_observation(context, frame, words, *, capture_fn, ocr_fn, sleep):
    """Discard obscured hub reads, including during in-task recovery."""
    for retry in range(7):
        if _is_stopping(context) or mp_navigation_blocked(frame, words):
            break
        popup = classify_common_popup(words, frame=frame, allow_settlement=True)
        wait = navigation_wait(frame, words, popup)
        if wait == "recheck_price":
            pair = recheck_hub(context, frame, words, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep)
            if pair and not _is_stopping(context):
                return pair[0], pair[1], True
            break
        if not wait:
            return frame, words, popup is None and not _is_stopping(context)
        if retry == 6:
            break
        sleep(.35)
        if _is_stopping(context):
            break
        frame = capture_fn(context)
        words = ocr_fn(context, frame, full_frame_roi(frame))
    return frame, words, False


def _navigate_home_to_classic_intro(
    context: Any,
    words: Sequence[Mapping[str, Any]],
    *,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[np.ndarray, list[dict[str, Any]], MPLobbyStatus]:
    """Navigate from the game Home / Multiplayer Hub to Classic Series Intro (stopping at Intro!)."""
    def _find_box(word_list: Sequence[Mapping[str, Any]], kws: Sequence[str], *, y_lo: float = 0, y_hi: float = 720, x_hi: float = 1280) -> tuple[int, int] | None:
        for row in word_list:
            txt = str(row.get("text", "")).strip()
            if not txt or not any(k in txt for k in kws):
                continue
            box = row.get("box")
            if isinstance(box, (list, tuple)) and len(box) == 4:
                cx = float(box[0]) + float(box[2]) / 2.0
                cy = float(box[1]) + float(box[3]) / 2.0
                if y_lo <= cy <= y_hi and cx <= x_hi:
                    return int(round(cx)), int(round(cy))
        return None

    sleep = cancellable_sleep(context, sleep)
    cur_frame = capture_fn(context)
    cur_words = ocr_fn(context, cur_frame, full_frame_roi(cur_frame)) if not _is_stopping(context) else []
    for _step in range(3):
        if _is_stopping(context):
            break
        cur_frame, cur_words, clear = _intro_observation(
            context, cur_frame, cur_words, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep)
        if not clear:
            return cur_frame, cur_words, MPLobbyStatus(False, None, "guard")
        if selected_league(cur_frame) is not None:
            return cur_frame, cur_words, MPLobbyStatus(False, None, "car_list_already", None, None, None)
        lobby = read_mp_lobby_status(cur_words, frame=cur_frame)
        if lobby.on_intro_screen:
            return cur_frame, cur_words, lobby

        from .mp_hub import reward_neighbor_pending, stable_neighbor_entry
        upper = upper_entry(cur_words, frame=cur_frame)
        pending = reward_neighbor_pending(cur_words, cur_frame)
        if upper or pending:
            from .screen_risk import risk_words, store_grid
            if risk_words(cur_words) or store_grid(cur_words, frame=cur_frame):
                return cur_frame, cur_words, MPLobbyStatus(False, None, "guard")

            from .button_frames import retry_delay
            hub_attempt = 0

            def observe_hub():
                nonlocal cur_frame, cur_words, hub_attempt
                sleep(retry_delay(hub_attempt))
                hub_attempt += 1
                if _is_stopping(context):
                    return None
                cur_frame = capture_fn(context)
                cur_words = ocr_fn(context, cur_frame, full_frame_roi(cur_frame))
                cur_frame, cur_words, clean = _intro_observation(
                    context, cur_frame, cur_words, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep)
                if (not clean or risk_words(cur_words) or store_grid(cur_words, frame=cur_frame)
                        or _is_stopping(context)):
                    return None
                return cur_frame, cur_words

            def same_world(a, b):
                return a.text == b.text and abs(a.x - b.x) <= 5 and abs(a.y - b.y) <= 5

            if pending:
                second = stable_neighbor_entry(cur_frame, cur_words, observe_hub, upper_entry, same_world)
            else:
                fresh = observe_hub()
                second = upper_entry(cur_words, frame=cur_frame) if fresh else None
                if second and not same_world(upper, second):
                    second = None
            if not second:
                return cur_frame, cur_words, MPLobbyStatus(False, None, "hub_changed")
            if not _tap(context, round(second.x), round(second.y) - 40):
                break
            for _ in range(16):
                if _is_stopping(context):
                    break
                sleep(0.50)
                cur_frame = capture_fn(context)
                if selected_league(cur_frame) is not None:
                    return cur_frame, cur_words, MPLobbyStatus(False, None, "car_list_entered", None, None, None)
                cur_words = ocr_fn(context, cur_frame, full_frame_roi(cur_frame))
                lobby = read_mp_lobby_status(cur_words, frame=cur_frame)
                if lobby.on_intro_screen:
                    return cur_frame, cur_words, lobby
            continue

        if read_hub(cur_words, frame=cur_frame):
            return cur_frame, cur_words, MPLobbyStatus(False, None, "upper_unavailable")

        layout = layout_of_frame(cur_frame)
        mp_tab_xy = _find_box(cur_words, ("多人", "MULTIPLAYER"), y_lo=layout.canvas_height - 110,
                              y_hi=layout.canvas_height, x_hi=layout.active_right)
        if mp_tab_xy is not None:
            if not _tap(context, mp_tab_xy[0], mp_tab_xy[1]):
                break
            for _ in range(6):
                if _is_stopping(context):
                    break
                sleep(0.50)
                cur_frame = capture_fn(context)
                if selected_league(cur_frame) is not None:
                    return cur_frame, cur_words, MPLobbyStatus(False, None, "car_list_entered", None, None, None)
                cur_words = ocr_fn(context, cur_frame, full_frame_roi(cur_frame))
                if (
                    read_mp_lobby_status(cur_words, frame=cur_frame).on_intro_screen
                    or upper_entry(cur_words, frame=cur_frame) is not None
                ):
                    break
            continue
        break

    return cur_frame, cur_words, read_mp_lobby_status(cur_words, frame=cur_frame)


def strategy_decision(catalog, rec, enabled, allowed):
    if not enabled:
        return None, "disabled"
    if not rec.city:
        return None, "city_unknown"
    if not rec.matched or not rec.track:
        return None, "track_unknown"
    if rec.method == "known_city_unlisted_track":
        return None, "alias_unresolved"
    doc = catalog.get(rec.city, rec.track, allowed_statuses=None, allow_leaf_fallback=False)
    if doc is None:
        return None, "strategy_missing"
    if doc.get("status") not in allowed:
        return None, "status_excluded"
    return doc, "matched"


def _verified_interrupt_target(context, frame, words, kind, *, capture_fn, ocr_fn):
    layout = action_layout(frame)
    if layout is None:
        return None
    det = _interruption(frame, words)
    if not det or det.kind != kind:
        return None
    first = _explicit_control(frame, words, kind)
    if first is None or _is_stopping(context):
        return None
    second = capture_fn(context)
    if _is_stopping(context) or action_layout(second) != layout:
        return None
    read = ocr_fn(context, second, full_frame_roi(second))
    det = _interruption(second, read)
    if not det or det.kind != kind or _is_stopping(context):
        return None
    point = _explicit_control(second, read, kind)
    if not point or max(abs(a - b) for a, b in zip(first, point)) > 6:
        return None
    x, y = point
    anchor = "right" if kind == CommonPopupKind.IN_RACE_PAUSE_MENU else "center"
    l, t, r, b = layout.bounds_ltrb_to_canvas((150, 150, 1240, 660), anchor, v_anchor="center")
    button = second[y - 30:y + 30, x - 90:x + 90].copy()
    panel = second[t:b, l:r].copy()
    fresh = capture_fn(context)
    if (_is_stopping(context) or action_layout(fresh) != layout
            or _explicit_control(fresh, read, kind) != point):
        return None
    if (cv2.absdiff(button, fresh[y - 30:y + 30, x - 90:x + 90]).mean() > 2
            or cv2.absdiff(panel, fresh[t:b, l:r]).mean() > 3):
        return None
    return point


def _verify_match_error(context, frame, capture_fn, ocr_fn, code="server_3"):
    layout = action_layout(frame)
    if layout is None:
        return None
    l, t, r, b = layout.bounds_ltrb_to_canvas((150, 208, 1130, 512), "center", v_anchor="center")
    for _ in range(2):
        if _is_stopping(context) or not _match_error_x(frame):
            return None
        words = ocr_fn(context, frame, full_frame_roi(frame))
        if _is_stopping(context) or not confirmed_rejection(frame, words, code):
            return None
        previous = frame[t:b, l:r].copy()
        frame = capture_fn(context)
        if (_is_stopping(context) or action_layout(frame) != layout
                or cv2.absdiff(previous, frame[t:b, l:r]).mean() >= 1):
            return None
    if code == QUEUE_EMPTY:
        words = ocr_fn(context, frame, full_frame_roi(frame))
        if _is_stopping(context) or not confirmed_rejection(frame, words, code):
            return None
    return _match_error_x(frame)
