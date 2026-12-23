"""Multiplayer execution, guarded inputs and lifecycle checkpoints."""

from __future__ import annotations

from .mp_hub import read_hub, upper_entry
from .viewport import action_layout, full_frame_roi, layout_of_frame
from .vision import changed_fraction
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
    promotion_recheck, league_preview_transition, trial_placement_window, trial_preview_wait,
)
from .huawei_overlay import candidate as huawei_candidate
from .navigation import _home_icon, navigation_template, recover_navigation
from .ma9_log import log as event_log

from pathlib import Path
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
from .gauntlet_guard import Halt as GuardHalt
from .mp_event_runtime import EventSession, stop_message
from .training_tape import TrainingTape
from .mp_event_screen import CLASSIC_LIMIT
from .mp_observation import FrameReader
from .account_conflict import AccountConflictInterruption
from .settlement_watch import (
    ResultConnection, ResultInterrupted, SettlementTimeout, SettlementWindow, multiplayer_stop,
)
from . import ocr_regions
from .mp_stats import (
    MPSessionStats,
    RaceTapeRecord,
    append_race_tape,
    parse_top_bar_currencies,
    enqueue_upload, atomic_json, append_event, build_race_tape_upload_payload, save_guard_frame,
)
from .race_strategy_schema import RaceStrategyCatalog
from .selection_runtime import frame_of, ocr_roi
from .td_hud_reader import TDHudReader, is_race_hud_alive, resolve_progress_template_path
from .td_race_adapter import run_td_strategy_race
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
        # Replace ASCII "/" with fullwidth "／" in focus text so MFAAvalonia does not
        # treat strings like "第 1/10 局" as relative file paths.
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
    # Tabs can be visible before the grid has slid into place. Wait passively
    # for the same tab, both rows and wallet, then run the normal selection checks.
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
    """Navigate from the game Home / Multiplayer Hub to Classic Series Intro (stopping at Intro!).

    Works across both 3-card weekday and 4-card weekend hub layouts without skipping
    the Intro screen so league, rating, milestone score, and currencies are always read.
    """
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

        # Only the World Series column can enter MP1, including on a four-card weekend.
        from .mp_hub import reward_neighbor_pending, stable_neighbor_entry
        upper = upper_entry(cur_words, frame=cur_frame)
        pending = reward_neighbor_pending(cur_words, cur_frame)
        if upper or pending:
            # Reflow is a veto. During a pulse, retry observations only.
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
                return a.text == b.text and abs(a.x-b.x) <= 5 and abs(a.y-b.y) <= 5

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

        # 2. If on another Home tab, click the bottom "多人 / 多人游戏" tab and wait for Hub to appear
        layout = layout_of_frame(cur_frame)
        mp_tab_xy = _find_box(cur_words, ("多人", "MULTIPLAYER"), y_lo=layout.canvas_height-110,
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


def _attempt_self_heal_to_mp(
    context: Any,
    *,
    evidence: dict | None = None,
    dynamic_reward_picker: Callable[[list[dict[str, Any]]], int | None] | None = None,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Bounded recovery, with no implicit network retries or blind pipeline launch."""
    sleep = cancellable_sleep(context, sleep)
    for _ in range(4):
        if _is_stopping(context):
            return False
        frame = capture_fn(context)
        if mp_navigation_blocked(frame):
            # Never tap top-left Back (Pause button!) while mid-race; let race finish naturally
            sleep(2.0)
            continue
        if selected_league(frame) is not None:
            return True
        pop_out = dismiss_common_popups(
            context,
            max_rounds=3,
            stop_on_spend=True,
            allow_settlement=True,
            allow_free_refill=False,
            allow_watch_ad=False,
            dynamic_reward_picker=dynamic_reward_picker,
            capture_fn=capture_fn,
            ocr_fn=ocr_fn,
            sleep=sleep,
        )
        if pop_out.aborted or pop_out.handoff_kind or pop_out.stop_reason == "max_rounds_reached" or _is_stopping(context):
            if evidence is not None:
                evidence["recovery_guard"] = pop_out.to_dict()
            return False
        frame = capture_fn(context)
        if selected_league(frame) is not None:
            return True
        words = ocr_fn(context, frame, full_frame_roi(frame))
        if mp_navigation_blocked(frame, words):
            return False
        if read_mp_lobby_status(words, frame=frame).on_intro_screen:
            return True
        # Try clean OCR Home/Hub -> Classic Intro navigation before falling back to Back taps
        nav_frame, _nav_words, nav_lobby = _navigate_home_to_classic_intro(
            context,
            words,
            capture_fn=capture_fn,
            ocr_fn=ocr_fn,
            sleep=sleep,
        )
        if nav_lobby.on_intro_screen or selected_league(nav_frame) is not None:
            return True
        # Unknown screens can have a pause button at the Back coordinate.
        sleep(1.0)
    return False


def _next_loss_frame(context, reference, *, capture_fn, sleep):
    """Sample through a chevron pulse, never through a changed result panel."""
    layout = action_layout(reference)
    if layout is None or not layout.is_standard_16_9:
        return None
    reference = reference.copy()
    for _ in range(7):
        if _is_stopping(context):
            return None
        frame = capture_fn(context)
        if _is_stopping(context) or action_layout(frame) != layout or mp_navigation_blocked(frame):
            return None
        for x, y, w, h in ((45, 569, 282, 25), (358, 570, 26, 23), (279, 614, 163, 60),
                           (910, 610, 270, 70)):
            roi = np.s_[y:y+h, x:x+w]
            if cv2.absdiff(frame[roi], reference[roi]).mean() > 3:
                return None
        if _lit_loss_symbol(frame):
            return frame
        sleep(.09)
    return None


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


class _MPStop(Exception):
    pass


class _MatchInterrupted(Exception):
    """Leave the pre-race reader before any popup input."""


class _MPBlocked(Exception):
    """Interrupt a reader without submitting another Start."""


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
    if not point or max(abs(a-b) for a,b in zip(first, point)) > 6:
        return None
    x, y = point
    anchor = "right" if kind == CommonPopupKind.IN_RACE_PAUSE_MENU else "center"
    l, t, r, b = layout.bounds_ltrb_to_canvas((150, 150, 1240, 660), anchor, v_anchor="center")
    # A controller may return the same mutable buffer on the next capture.
    button = second[y-30:y+30, x-90:x+90].copy()
    panel = second[t:b, l:r].copy()
    fresh = capture_fn(context)
    if (_is_stopping(context) or action_layout(fresh) != layout
            or _explicit_control(fresh, read, kind) != point):
        return None
    if (cv2.absdiff(button, fresh[y-30:y+30, x-90:x+90]).mean() > 2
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


def run_mp_repeatable_loop(
    context: Any,
    root: Path,
    strategy_catalog: RaceStrategyCatalog,
    *,
    max_rounds: int = 1,
    allow_start_race: bool = False,
    allowed_statuses: tuple[str, ...] = ("scouted", "verified_live"),
    use_track_strategy: bool = True,
    player_league_override: League | None = None,
    ensure_owned_filter: bool = True,
    auto_enable_td: bool = True,
    wait_for_icons: bool = False,
    enable_aerial_guard: bool = True,
    smart_drive_fallback: bool = True,
    track_detect_timeout_s: float = 55.0,
    max_race_duration_s: float = 220.0,
    max_consecutive_errors: int = 3,
    dismiss_attempts: int = 5,
    selection_strategy: Mapping[str, Any] | None = None,
    car_selection_mode: str = "smart_priority",
    custom_priority_cars: str | Sequence[str] | None = None,
    zero_swipe_fast_reuse: bool | None = None,
    allow_lower_league_fallback: bool | None = None,
    allow_rank_fallback: bool | None = None,
    stop_rule: str = "none",
    stop_target_league: League | str | None = None,
    stop_target_rating: int | None = None,
    stop_target_milestone: int | None = None,
    stop_target_rank: int | None = None,
    dynamic_reward_mode: str = "avoid_red_trade",
    dynamic_reward_slot: int = 1,
    dynamic_reward_cars: str | Sequence[str] | None = None,
    reward_choices: Mapping[str, str] | None = None,
    record_race_tape: bool = True,
    upload_race_tape_enabled: bool = False,
    upload_race_tape_url: str | None = None,
    emit_gui_log: bool = True,
    unmatched_log_path: Path | None = None,
    stats_path: Path | None = None,
    race_tape_path: Path | None = None,
    daily_binding: str | None = None,
    continuation: dict | None = None,
    track_active: bool = False,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
    race_runner_fn: Callable[..., Any] | None = None,
    series: EventSession | None = None,
    allowed_player_leagues: tuple[League, ...] | None = None,
    idle_recovery: bool = False,
    rotate_on_empty: bool = False,
    minimum_score: int | None = None,
    coin_run=None,
    workflow_offset: int | None = None,
    workflow_blue: int | None = None,
    after_race=None,
) -> dict[str, Any]:
    """Repeatable all-9-league Classic Multiplayer loop with 261-track Strategy v2 + fallback.

    Default ``allow_start_race=False`` stops safely on the verified detail screen
    (TouchDrive ON, fuel > 0, PLAY confirmed, NOT Star-Up/Unlock/Refill).
    When ``allow_start_race=True``, executes matchmaking track recognition across
    all 261 tracks, runs TouchDrive Strategy v2 (or visual smart-drive fallback
    while logging unrecognized CN track names for alias backfill), safely clears
    post-race settlement popups without ever spending blue tokens, evaluates
    optional league/rating/milestone/rank auto-stop rules, records live session
    statistics + anonymized race tapes, emits GUI progress logs, and self-heals
    transient glitches across multi-round runs.
    """
    root, data_root = session_roots(context, root)
    mobile = root != data_root
    rotation = getattr(context, "basic_cycle", None)
    single_guarded = mobile or rotation is not None
    if single_guarded:
        if (max_rounds != 1 or upload_race_tape_enabled or continuation or track_active
                or daily_binding or workflow_offset is not None or idle_recovery or rotate_on_empty):
            raise ValueError("安卓多人仅开放单局本地记录")
        for output in (unmatched_log_path, stats_path, race_tape_path):
            if output is not None and not Path(output).resolve().is_relative_to(data_root.resolve()):
                raise ValueError("多人记录必须写入宿主数据目录")
        max_consecutive_errors = 0
    debug = data_root / "debug"
    if series is not None:
        if continuation or daily_binding or track_active or player_league_override is not None or upload_race_tape_enabled:
            raise ValueError("event sessions cannot inherit classic bindings or uploads")
        debug = debug / series.mode
    extra_tracks = load_multiplayer_extra_tracks(root / "data/sources/multiplayer_tracks.json")
    recognizer = TrackRecognizer(strategy_catalog, extra_tracks=extra_tracks)
    log_path = unmatched_log_path or (debug / "mp_unmatched_tracks.jsonl")
    live_stats_path = stats_path or (debug / "mp_session_stats.json")
    tape_path = race_tape_path or (debug / "race_tapes/mp_tapes.jsonl")
    local_strategy = data_root / "config/mp_car_selection_strategy.json"
    base_car_strategy = (
        dict(selection_strategy)
        if selection_strategy is not None
        else load_mp_car_selection_strategy(local_strategy if mobile and local_strategy.is_file() else root)
    )
    car_strategy = build_effective_car_strategy(
        base_car_strategy,
        car_selection_mode=car_selection_mode,
        custom_priority_cars=custom_priority_cars,
        zero_swipe_fast_reuse=zero_swipe_fast_reuse,
        allow_lower_league_fallback=allow_lower_league_fallback,
    )
    configure_fuel_policy(car_strategy)
    ranks = max_rank_catalog(root)
    garage_sightings = {}
    if not series:
        from .mp_car_selection import stock_ranks
        from .car_slots import interface_slots, read_slots, LeagueOrders
        slots = interface_slots(context, scope="classic")
        if slots is None:
            slots = {league.label: cfg for league in League
                     if (cfg := read_slots(data_root, "classic." + league.label))}
        elif slots and not isinstance(slots, LeagueOrders):
            slots = {"current": slots}
        car_strategy["_car_slots"] = slots
        car_strategy["_slot_layouts"] = {}
        if allow_rank_fallback is not None:
            car_strategy["allow_rank_fallback"] = allow_rank_fallback
        car_strategy["_stock_ranks"] = stock_ranks(root)
        car_strategy["_observations"] = garage_sightings
    reward_picker = build_dynamic_reward_picker(
        dynamic_reward_mode,
        dynamic_reward_slot,
        preferred_cars=dynamic_reward_cars,
    )
    if reward_choices:
        from .mp_reward_options import CatalogPicker
        reward_picker = CatalogPicker(root, reward_choices)
    target_league_enum = _coerce_league(stop_target_league)

    stats = MPSessionStats(coin_run=coin_run)
    if workflow_blue is not None:
        stats.observe_currencies(blue_tokens=workflow_blue, stage="workflow_entry")
    session = live_stats_path.parent / "sessions" / stats.session_id
    events = session / "events.jsonl"
    rounds: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    target = max(1, int(max_rounds))
    budget = max(0, int(max_consecutive_errors)) if allow_start_race else 0
    idle_recovery = bool(idle_recovery and allow_start_race and workflow_offset is not None
                         and not (daily_binding or continuation))
    from .mp_workflows import IDLE_DELAYS, retryable_empty
    idle_delays = IDLE_DELAYS if idle_recovery and not rotate_on_empty else ()
    waits = 0
    max_attempts = target + 2 * budget + len(idle_delays)
    if continuation:
        max_attempts = min(max_attempts, continuation["attempt_limit"])
    errors = 0
    sleep = cancellable_sleep(context, sleep)
    receipt_overlay = ReceiptOverlay(context, sleep)
    network = (CommonPopupKind.SERVER_ERROR.value, CommonPopupKind.CONNECTION_ERROR.value)
    rule = str(stop_rule or "none").strip().lower()
    if rule == FULL_AND_LEAGUE and target_league_enum is None:
        raise ValueError("invalid event choices")

    from .mp_workflows import RunDisplay
    display = RunDisplay.from_options(series, target, workflow_offset, rule, stop_target_milestone, target_league_enum)

    # Session-local only. Never import another account's progress by looking
    # up the most recent file or treating an emulator port as player identity.
    progress_path = session / "progress.json"

    def checkpoint(phase, *, reason=None):
        if not allow_start_race:
            return True
        current = rounds[-1] if rounds else {}
        snapshot = dict(
            version=1, session_id=stats.session_id, phase=phase, reason=reason,
            mode=series.mode if series else "classic_mp",
            target=target, completed=stats.matches_completed,
            remaining=target - stats.matches_completed, starts=stats.start_operations,
            attempt=len(rounds), attempt_limit=max_attempts,
            consecutive_errors=errors, error_limit=budget,
            start_attempted=current.get("start_attempted", False),
            result_confirmed=current.get("result_confirmed", False),
            returned=current.get("returned", False),
            stop_rule=rule, stop_reason=current.get("stop_reason"),
            fuel_policy=car_strategy["fuel_policy"], leagues=car_strategy["leagues"],
            binding=daily_binding, parent_session=(continuation or {}).get("parent"),
            blue_tokens_latest=stats.blue_tokens_latest,
        )
        if phase == "waiting":
            snapshot.update(current["recheck"])
        return persist("progress", atomic_json, progress_path, snapshot) is not None

    def check():
        if _is_stopping(context):
            raise _MPStop

    observations = FrameReader(capture_fn, ocr_fn, check)
    checked_ocr = observations.read
    huawei_balance = None

    def capture_panel(ctx):
        frame = observations.capture(ctx)
        if huawei_candidate(frame):
            raise _MPBlocked("huawei_overlay")
        return frame

    def checked_capture(ctx):
        from .mp_hub import settled_hub_capture
        frame = capture_panel(ctx)
        if rotation is not None and rounds and not rounds[-1].get("start_attempted"):
            frame = settled_hub_capture(frame, lambda:capture_panel(ctx), sleep)
            if frame is None:
                rounds[-1]["hub_capture_timeout"] = True
                raise _MPBlocked("event_entry_changed")
        return frame

    def page_capture(ctx):
        return capture_page(checked_capture, ctx)

    io = dict(capture_fn=page_capture, ocr_fn=checked_ocr, sleep=sleep)
    controls = None
    if allow_start_race and auto_enable_td and race_runner_fn is None:
        from .drive_recovery import DriveSession
        controls = DriveSession(context, data_root, display.event, checked_capture, checked_ocr, sleep, check)

    def persist(label, func, *args):
        try:
            return func(*args)
        except Exception as exc:
            problem = dict(operation=label, error=type(exc).__name__, attempt=len(rounds))
            diagnostics.append(problem)
            print(f"[MP] {label}: {type(exc).__name__}", flush=True)
            return None

    last_popup = None

    def event(name, **fields):
        nonlocal last_popup
        if name == "popup":
            last_popup = fields["kind"]
        if allow_start_race:
            track = (rounds[-1].get("recognized_track") or {}) if rounds else {}
            snapshot = stats.to_dict()
            snapshot.update(**display.snapshot(stats.matches_completed),
                            phase=fields.get("status", name), popup=last_popup,
                            track=track.get("canonical_key") if track.get("in_strategy_catalog") else None)
            persist("status", atomic_json, live_stats_path.parent / "mp_status.json", snapshot)
        event_log("MPR", 1, "checkpoint", stage=name, attempt=len(rounds))
        persist("event", append_event, events, dict(event=name, attempt=len(rounds),
                ts=time.strftime("%Y-%m-%dT%H:%M:%S"), **fields))

    def log(message):
        from .player_workflow import gui_line
        _emit_mp_gui_log(context, gui_line(display.event, message), enabled=emit_gui_log)

    def balance(stage, frame, words):
        samples = []
        coin_values = []
        for index in range(4):
            if index:
                sleep(0.12)
                frame = checked_capture(context)
                top = ocr_regions.on_frame(frame, ocr_regions.CURRENCY)
                words = checked_ocr(context, frame, top)
            cur = parse_top_bar_currencies(words, frame=frame)
            value = cur["blue_tokens"]
            samples.append(value)
            coin_values.append(cur["coins"])
            if value is not None and samples[-2:] == [value, value]:
                jump = stats.blue_tokens_latest is not None and abs(value - stats.blue_tokens_latest) >= 1000
                if (not jump and value >= 1000) or samples[-3:] == [value] * 3:
                    # A rolling coin counter may lag a stable token balance.
                    # Keep the original four-frame budget, never defer a debit.
                    if (stage == "post_race" and coin_values[-2] != coin_values[-1]
                            and stats.blue_tokens_latest is not None and value >= stats.blue_tokens_latest):
                        continue
                    break
        coins = coin_values[-1] if coin_values[-1] == coin_values[-2] else None
        stats.observe_currencies(coins=coins, readings=samples, stage=stage)
        if single_guarded:
            checkpoint_blue = stats.balance_snapshots[-1]["blue_tokens"]
            if (type(checkpoint_blue) is not int or type(coins) is not int
                    or coins < stats.coins_start or checkpoint_blue < stats.blue_tokens_start):
                raise _MPBlocked("event_balance_unverified")
        if controls and controls.returning is not None and stage in ("intro", "detail"):
            controls.returned(stats.balance_snapshots[-1]["blue_tokens"], coins)
            event("drive_settings_returned", stage=stage)
        nonlocal huawei_balance
        if stage == "intro" and huawei_balance is not None:
            if stats.balance_snapshots[-1]["blue_tokens"] != huawei_balance:
                raise _MPBlocked("huawei_balance_unverified")
            huawei_balance = None
        event("balance", snapshot=stats.balance_snapshots[-1])
        return bool(stats.balance_changes and stats.balance_changes[-1] < 0)

    def observe(lobby):
        stats.observe_lobby(league=lobby.league.label if lobby.league is not None else None,
                            rating=lobby.rating, milestone_score=lobby.milestone_score,
                            rank_position=lobby.rank_position)
        return check_mp_stop_condition(
            stop_rule=rule, league=lobby.league, rating=lobby.rating,
            milestone_score=lobby.milestone_score, rank_position=lobby.rank_position,
            target_league=target_league_enum, target_rating=stop_target_rating,
            target_milestone=stop_target_milestone, target_rank=stop_target_rank,
        )

    def recover(reason, point=None):
        nonlocal errors
        check()
        if errors >= budget or len(rounds) >= max_attempts:
            return False
        errors += 1
        stats.record_restart(reason)
        if not checkpoint("recovering", reason=reason):
            return False
        check()
        event("recovery", reason=reason, consecutive=errors)
        if point:
            current = checked_capture(context)
            observed = checked_ocr(context, current, full_frame_roi(current))
            kind = CommonPopupKind(row["popup_outcome"]["handoff_kind"])
            verified = _verified_interrupt_target(context, current, observed, kind,
                                                  capture_fn=checked_capture, ocr_fn=checked_ocr)
            if not verified:
                row["recovery_guard"] = "network_overlay_changed"
                return False
            if not _tap(context, *verified):
                return False
            sleep(1.2)
        ok = _attempt_self_heal_to_mp(context, evidence=row, dynamic_reward_picker=reward_picker, **io)
        row["recovered"] = ok
        check()
        return ok

    def wait_for_list():
        expected = stats.blue_tokens_latest
        if expected is None:
            return False
        if series:
            series.back_from_empty_list(expected_blue=expected)
            lobby, sample = series._intro(allow_hub=False)
            if sample.blue != expected or lobby.milestone_score != series.last_score:
                raise GuardHalt("event_state_changed")
        delay = idle_delays[waits]
        row["recheck"] = dict(retry=waits + 1, retry_at=time.time() + delay)
        if not checkpoint("waiting", reason=row["status"]):
            return False
        log(f"无符合条件车辆，{delay // 60} 分钟后复查（{waits + 1}/{len(idle_delays)}），可随时停止")
        sleep(delay)
        check()
        if series:
            current, sample = series._intro(allow_hub=False)
            if (current.title, current.milestone_score, current.rating, current.league, sample.blue) != (
                    lobby.title, lobby.milestone_score, lobby.rating, lobby.league, expected):
                raise GuardHalt("event_state_changed")
            return True
        previous = None
        for _ in range(2):
            sleep(.3)
            frame = checked_capture(context)
            words = checked_ocr(context, frame, full_frame_roi(frame))
            league = selected_league(frame)
            if (league is None or (previous is not None and league != previous)
                    or mp_navigation_blocked(frame, words) or classify_common_popup(words, frame=frame)
                    or parse_top_bar_currencies(words, frame=frame)["blue_tokens"] != expected):
                log("等待后无法确认原选车页及余额，已停止，请检查游戏画面")
                return False
            previous = league
        check()
        return True

    def observed_lobby(labels, image):
        from .selection_runtime import read_ocr_region

        def read_score(pixels, roi, model):
            check()
            return read_ocr_region(context, pixels, roi, only_rec=True, model=model)

        return read_mp_lobby_status(labels, frame=image, bundle_root=root, read_score=read_score)

    def guard_stop(check_name):
        """Keep the stable status for callers and the failed check for diagnosis."""
        row["guard_check"] = check_name
        return "stopped_popup_guard"

    def prepare():
        frame = checked_capture(context)
        if len(rounds) == 1 and observations.native:
            # Model initialization and full-screen OCR are both synchronous. Split
            # them with a Stop checkpoint and retain this first sample for audit.
            first = checked_ocr(context, frame, ocr_regions.on_frame(frame, ocr_regions.TOKEN_ROI))
            event("entry_sample", **parse_top_bar_currencies(first, frame=frame))
            frame = checked_capture(context)
            frame = _return_via_home(context, root, frame, **io)
            check()
        elif len(rounds) > 1 and (rounds[-2].get("reselect_unreadable_card") or car_strategy.get("_refill_skip")):
            frame = _return_via_home(context, root, frame, **io)
            check()
        if mp_navigation_blocked(frame):
            return "race_in_progress"
        if selected_league(frame) is None:
            # A blank animation frame between result and rewards is not a clean lobby.
            transitioning = False
            for _ in range(9):
                pop = dismiss_common_popups(context, max_rounds=dismiss_attempts, allow_settlement=True, stop_on_spend=True,
                                            dynamic_reward_picker=reward_picker, **io)
                stats.record_popups_dismissed(pop.handled_count)
                for detection in pop.detections:
                    event("popup", kind=detection.get("kind"))
                    if detection.get("pass_close"):
                        event("season_pass", outcome=detection["pass_close"], target=detection["target"])
                check()
                if pop.aborted or pop.handoff_kind or pop.stop_reason == "max_rounds_reached":
                    row["popup_outcome"] = pop.to_dict()
                    if not pop.aborted and pop.handoff_kind in network and pop.detections:
                        point = pop.detections[-1].get("target")
                        if point:
                            row["network_target"] = point
                            return "network_error"
                    return guard_stop("entry_popups")
                # The popup classifier just read this clean frame. Never reuse it after a tap.
                frame = observations.clean_frame(context)
                transitioning = transitioning or bool(pop.handled_count)
                if not transitioning or selected_league(frame) is not None:
                    break
                if not pop.handled_count:
                    current = checked_ocr(context, frame, full_frame_roi(frame))
                    if read_mp_lobby_status(current, frame=frame).on_intro_screen:
                        break
                    if any(k in str(w.get("text")) for w in current for k in ("多人", "经典系列赛", "TOUCHDRIVE")):
                        break
                sleep(0.45)
            else:
                return "popup_budget_exhausted"
        # Always probe again after a round/recovery. A selected tab is not a player rank.
        for step in range(3):
            listed = selected_league(frame)
            if listed is not None:
                # Back shares its location with Pause. A transient tab hit
                # during the intro wipe is not evidence of an open list.
                from .screen_evidence import merged
                from .screen_risk import PRICE_OR_CONFIRMATION, risk_words, store_grid
                for sample_index in range(2):
                    if sample_index:
                        sleep(.30)
                        frame = checked_capture(context)
                    labels = checked_ocr(context, frame, full_frame_roi(frame))
                    if mp_navigation_blocked(frame, labels):
                        return "race_in_progress"
                    if (risk_words(labels) or PRICE_OR_CONFIRMATION.search(merged(labels))
                            or store_grid(labels, frame=frame)
                            or classify_common_popup(labels, frame=frame, allow_settlement=True)):
                        return guard_stop("entry_changed")
                if selected_league(frame) != listed:
                    continue
                check()
                row["initial_list_league"] = listed.label
                if not _tap(context, *layout_of_frame(frame).point_to_canvas(MP_DETAIL_BACK_TAP_720P, "left")):
                    return "intro_back_failed"
                for _ in range(12):
                    sleep(0.35)
                    frame = checked_capture(context)
                    if selected_league(frame) is None:
                        words = checked_ocr(context, frame, full_frame_roi(frame))
                        if read_mp_lobby_status(words, frame=frame).on_intro_screen:
                            break
                else:
                    return "intro_probe_failed"
            words = checked_ocr(context, frame, full_frame_roi(frame))
            lobby = observed_lobby(words, frame)
            if idle_recovery and not lobby.on_intro_screen and step == 0:
                log("尚未确认多人上介绍页，先等待画面稳定，最多 6 秒")
                for intro_delay in (.6, 1.1, 1.8, 2.5):
                    if mp_navigation_blocked(frame, words):
                        return "race_in_progress"
                    frame, words, clear = _intro_observation(context, frame, words, **io)
                    if not clear:
                        return guard_stop("entry_not_clear")
                    sleep(intro_delay)
                    frame = checked_capture(context)
                    words = checked_ocr(context, frame, full_frame_roi(frame))
                    if mp_navigation_blocked(frame, words):
                        return "race_in_progress"
                    frame, words, clear = _intro_observation(context, frame, words, **io)
                    if not clear:
                        return guard_stop("entry_not_clear")
                    lobby = observed_lobby(words, frame)
                    if lobby.on_intro_screen:
                        break
            if not lobby.on_intro_screen:
                detail = read_mp_detail_status(frame, words)
                if detail.touchdrive_on is not None and detail.fuel_cur is not None:
                    if not _tap(context, *layout_of_frame(frame).point_to_canvas(MP_DETAIL_BACK_TAP_720P, "left")):
                        return "detail_back_failed"
                    for _ in range(10):
                        sleep(0.35)
                        frame = checked_capture(context)
                        if selected_league(frame) is not None:
                            break
                        probe = checked_ocr(context, frame, full_frame_roi(frame))
                        if classify_common_popup(probe, frame=frame, allow_settlement=True):
                            return guard_stop("entry_interrupted")
                        if read_mp_lobby_status(probe, frame=frame).on_intro_screen:
                            break
                    else:
                        return "detail_back_timeout"
                    continue
                frame, words, lobby = _navigate_home_to_classic_intro(context, words, **io)
                if not lobby.on_intro_screen:
                    if selected_league(frame) is not None:
                        continue
                    row["intro_navigation_failure"] = lobby.league_source
                    return "intro_navigation_failed"
            required = {"target_rank": lobby.rank_position, "target_rating": lobby.rating,
                        FULL_AND_LEAGUE: lobby.milestone_score,
                        "series_full": lobby.milestone_score,
                        "series_full_or_legend": True if lobby.league == League.LEGEND else lobby.milestone_score,
                        "target_milestone": lobby.milestone_score, "league_or_rank": lobby.rank_position,
                        "league_and_rank": lobby.rank_position}
            if lobby.league is None or required.get(rule, True) is None:
                if step < 2:
                    sleep(0.35)
                    frame = checked_capture(context)
                    continue
                return "league_unknown" if lobby.league is None else "stop_metric_unknown"
            if allowed_player_leagues is not None and lobby.league not in allowed_player_leagues:
                return "league_not_supported"
            if minimum_score is not None and (lobby.milestone_score is None or lobby.milestone_score < minimum_score):
                return "event_score_regressed"
            row.update(lobby=lobby.to_dict(), player_league=lobby.league.label)
            hit, reason = observe(lobby)
            if balance("intro", frame, words):
                return "balance_decreased"
            skip = car_strategy.get("_refill_skip")
            if skip and (stats.balance_snapshots[-1]["blue_tokens"] != skip["balance"]
                         or lobby.league.label != skip["league"]):
                return "refill_state_changed"
            if continuation and stats.matches_completed == 0 and (
                    lobby.league.label != continuation["league"] or lobby.rating != continuation["rating"]
                    or stats.balance_snapshots[-1]["blue_tokens"] != continuation["balance"]):
                return "resume_mismatch"
            pilot = getattr(context, "mp_single_trial", None) if mobile else None
            trial = (pilot is not None and pilot.event == "classic" and rule == "series_full"
                     and target == 1 and hit and lobby.milestone_score == pilot.limit)
            if pilot is not None and not trial:
                return "stop_metric_unknown"
            if hit and rule != FULL_AND_LEAGUE and not trial:
                row["stop_reason"] = reason
                return "stopped_target_reached"
            # Recheck after slow OCR. Detail and Intro share identical Start coordinates.
            fresh = checked_capture(context)
            fresh_words = checked_ocr(context, fresh, full_frame_roi(fresh))
            refreshed = observed_lobby(fresh_words, fresh)
            if (not refreshed.on_intro_screen or refreshed.league != lobby.league
                    or (rule in FULL_SCORE_RULES
                        and refreshed.milestone_score != lobby.milestone_score)
                    or read_mp_detail_status(fresh, fresh_words).touchdrive_on is not None
                    or classify_common_popup(fresh_words, frame=fresh, allow_settlement=True)):
                return "intro_changed"
            hit, reason = observe(refreshed)
            if rotation is not None and (
                    not lobby.rating or lobby.rating != refreshed.rating):
                return context.basic_cycle.stop_event("classic", "赛前评级未确认")
            if trial and (not hit or lobby.rating != refreshed.rating):
                return "intro_changed"
            if hit and not trial:
                row["stop_reason"] = reason
                return "stopped_target_reached"
            entered, frame = _enter_car_list_from_intro(context, intro_frame=fresh, capture_fn=page_capture, sleep=sleep)
            if not entered or selected_league(frame) is None:
                return "car_list_entry_failed"
            row["list_league"] = selected_league(frame).label
            return None
        return "intro_probe_failed"

    def dismiss_refill(frame, words, stage):
        if row.get("refill_close"):
            return guard_stop("refill_repeated")
        failure = close_verified_refill(context, frame, words, **io)
        check()
        row["refill_close"] = failure or "verified_x_only"
        event("refill_close", stage=stage, outcome=row["refill_close"])
        if failure:
            return guard_stop("refill_close")
        stats.record_popups_dismissed()
        if row["start_attempted"]:
            # A dismissed dialog is not evidence that the server rejected Start.
            return "result_unknown"
        card = row["selection"]["card"]
        balance_before = stats.balance_snapshots[-1]["blue_tokens"] if stats.balance_snapshots else None
        if (not card.get("rating") or balance_before is None or car_strategy.get("_refill_skip")
                or pending_rejection is not None or not allow_start_race or errors >= budget
                or len(rounds) >= max_attempts):
            return "refill_closed"
        car_strategy.pop("_position_hint", None)
        car_strategy.pop("_fuel_hint", None)
        car_strategy["_refill_skip"] = dict(title=_norm_car_key(card.get("vehicle_title")),
                                            rating=card["rating"], league=row["player_league"],
                                            balance=balance_before)
        log("已关闭补充弹窗，重新核对段位和余额后换车")
        return "refill_reselect"

    def verified_refusal(frame, words, point):
        try:
            return settlement_button(frame, words, point) == "skip_ad"
        except GuardHalt:
            return False

    def settle(window):
        from .mp_dynamic_reward import panel_ocr_image, wait_panel_glint
        from .mp_event_rewards import _promotion_proof, classic_reward_ready
        from .mp_promotion_cards import PromotionPages
        from .vision_nodes import recognition_storage
        reward_storage = getattr(context, "storage", None) or recognition_storage(context)
        from .screen_evidence import merged
        nonlocal errors

        prior_wallet = dict(stats.balance_snapshots[-1]) if stats.balance_snapshots else {}
        currency_award = None
        settlement_guides = set()
        popup_attempts = 0
        chest_continue = False
        pages = PromotionPages()
        rating_pending = rating_clean = None
        conversion = None
        for observation in range(152):
            # A late result can first reach the lobby on frame 30 (or 48).
            # Give the existing stable-return checks up to eight passive frames.
            limit = 48 if (row.get("promotion_chest") or row.get("series_reward_opening")) else 30
            # Seeing a dimmed preview never extends ordinary input authority.
            # The trial has no classic chest. Its normal receipt checks resume
            # only after the preview itself passed all three frames and closed.
            preview_wait = row.get("promotion_preview_reads") and not (
                row.get("league_preview_closed") if series else row.get("promotion_claimed"))
            placement_wait = bool(series and not conversion and trial_placement_window(row))
            # A verified ranked preview can close at the end of the ordinary
            # input budget. Only the adjacent tier's earned chain may follow.
            ranked_receipt = bool(series and not conversion and ranked_trial_receipt(row))
            passive = observation >= limit or bool(row.get("promotion_claimed") or preview_wait or ranked_receipt)
            if row.get("promotion_claimed"):
                # Three earned chests can animate for over twenty seconds.
                # Keep normal input deadlines. The final eight reads are passive.
                if observation >= 144 and not window.returning:
                    break
            elif preview_wait:
                if observation >= 48 and not window.returning:
                    break
            elif placement_wait or ranked_receipt:
                if observation >= 64 and not window.returning:
                    break
            elif passive and (observation >= limit + 8 or not row["result_confirmed"]
                              or (not window.returning and not popup_attempts)):
                break
            row["settlement_observations"] = observation + 1
            sleep(0.60 if window.returning else 0.32)
            window.poll()
            window.stage = "reward" if row["result_confirmed"] else "result"
            frame = checked_capture(context)
            if is_race_hud_alive(frame, bgr=True).alive:
                window.hold("race_hud")
                continue
            # A weak glyph on a proven trade strip discards that entire frame.
            # Only the next fresh view can benefit from same-page contrast.
            image = (panel_ocr_image(frame, reward_storage)
                     if row.get("trade_glint_reads") and not row.get("dynamic_reward_claimed") else frame)
            words = checked_ocr(context, image, full_frame_roi(frame))
            if window.inspect_page(frame, words):
                rating_clean = None
                continue
            det = classify_common_popup(words, frame=frame, allow_settlement=True,
                                        dynamic_reward_picker=reward_picker)
            if (row["result_confirmed"] and not conversion and not passive
                    and rating_recheck(row, frame, words, det)):
                rating_pending, rating_clean = _finish_identity(words, frame=frame), None
                window.hold("rating_price")
                event("rating_price_recheck", confidence=row["rating_price_confidence"][-1])
                if len(row["rating_price_confidence"]) == 1:
                    log("评级变化疑似被读成价格，暂停操作并重新识别")
                continue
            if rating_pending:
                if (not det or det.kind != CommonPopupKind.SETTLEMENT_CONTINUE
                        or det.reason != "bottom_right_settlement_continue"
                        or not det.target or _finish_identity(words, frame=frame) != rating_pending
                        or settlement_button(frame, words, det.target) != "standings"):
                    if det:
                        row["popup_outcome"] = det.to_dict()
                    return guard_stop("rating_identity")
                if rating_clean != det.target:
                    rating_clean = det.target
                    window.hold("rating_pair")
                    continue
                rating_pending = None
            if (row["result_confirmed"] and not conversion
                    and window.wait_artwork(frame, words, det, allow_badge=not passive)):
                reason = window.waiting
                row[reason + "_rechecks"] = window.waits[reason]
                event(reason + "_recheck", retry=window.waits[reason])
                continue
            # A free, already-earned reveal has its own explicit footer. Never
            # turn an ad, a choice or the passive conversion notice into Skip.
            if (not conversion and "点击任意位置跳过" in merged(words)
                    and (not det or det.kind == CommonPopupKind.REWARD_ANIMATION)
                    and (not passive or (row.get("promotion_claimed") and observation < 144))
                    and _promotion_proof(row) and not row.get("purchase_guard")
                    and (classic_reward_ready(row) or row.get("event_last_continue") == "skip_ad")):
                target = pages.reveal.observe(observation, frame, words, capture=lambda: checked_capture(context))
                if target:
                    check()
                    if not _tap(context, *target):
                        return "settlement_click_failed"
                    row["animation_skips"] = row.get("animation_skips", 0) + 1
                    if series:
                        # A verified reveal consumes the observation before
                        # ResultObservation.read below. Keep the same bounded
                        # opening window as a reveal allowed to play through.
                        row["series_reward_opening"] = True
                    event("reward_animation_skipped", target=target)
                    continue
            if (not det and rating_offer(words, frame=frame)) or (det and det.kind == CommonPopupKind.REWARD_ANIMATION):
                window.hold("animation")
                continue
            if not det and "点击任意位置跳过" in merged(words):
                from .passive_screen import reward_reveal
                if reward_reveal(frame, words):
                    window.hold("reveal")
                    continue
            if (chest_continue and row["result_confirmed"] and stats.blue_tokens_latest is not None
                    and _conversion_transition(det, words)):
                conversion = det
                row["conversion_wait"] = 0
                event("promotion_conversion_wait")

            chest_continue = False
            if conversion:
                # After this guard the rest of settlement is strictly read-only.
                # A persistent prompt, new popup or missing balance cannot count.
                window.stage = "conversion"
                row["conversion_wait"] += 1
                if (row["conversion_wait"] > 6 or (det and not _conversion_transition(det, words))
                        or mp_navigation_blocked(frame, words)):
                    row["popup_outcome"] = (det or conversion).to_dict()
                    return guard_stop("conversion_transition")
                if det or not (series.returned(frame, words) if series
                               else read_mp_lobby_status(words, frame=frame).on_intro_screen):
                    window.hold("conversion")
                    continue
            if (not conversion and det and observation < 48
                    and (not series or ("赛季完赛奖励" in merged(words) and not placement_wait))):
                if league_preview_transition(frame, words, det, row):
                    row["promotion_preview_reads"] = row.get("promotion_preview_reads", 0) + 1
                    event("promotion_preview_wait", read=row["promotion_preview_reads"])
                    window.hold("promotion_preview")
                    continue
            if not passive and not conversion and det:
                carousel = league_carousel_state(frame, words, det, row)
                if carousel == "blocked":
                    row.update(popup_outcome=det.to_dict(), popup_failure="league_carousel_unverified")
                    return guard_stop("league_carousel")
                if carousel:
                    row["league_intro_reads"] = row.get("league_intro_reads", 0) + 1
                    event("league_intro_wait", read=row["league_intro_reads"], phase=carousel)
                    window.hold("league_intro")
                    continue
            if (not conversion and det and observation < limit
                    and not row.get("promotion_claimed")):
                if ("赛季完赛奖励" in merged(words) and (not series or not placement_wait)
                        and det.reason == "settlement_congrats_free_rewards"):
                    window.stage = "promotion"
                    target = league_preview_target(context, row, frame, words, det, **io)
                    if target is None:
                        row.update(popup_outcome=det.to_dict(), popup_failure="league_preview_unverified")
                        return guard_stop("league_preview")
                    check()
                    if not _tap(context, *target):
                        return "settlement_click_failed"
                    row["league_preview_closed"] = True
                    event("league_preview_closed", target=target)
                    stats.record_popups_dismissed()
                    sleep(.85)
                    continue
            # The placement chests may arrive after the normal input deadline.
            # A bounded reveal window authorizes only the next proved tier or
            # a distinct verified receipt, never a generic popup or a skip.
            if not series and not conversion and observation < 144 and det:
                title = merged(words)
                claim = ("晋级宝箱" in title or "晋级奖励" in title
                         or (row.get("promotion_observed") and "领取" in title))
                receipt = (row.get("promotion_claimed") and det.reason == "settlement_congrats_free_rewards")
                waiting = row.get("promotion_claimed") and det.reason == "reward_spend_overlay"
                if waiting or ((claim or receipt) and det.kind == CommonPopupKind.SETTLEMENT_CONTINUE):
                    window.stage = "promotion"
                    target, receipt_proof = None, {}
                    if not claim:
                        target = classic_receipt_target(context, row, frame, words, det,
                                                        evidence=receipt_proof, pages=pages, **io)
                    elif det.kind == CommonPopupKind.SETTLEMENT_CONTINUE:
                        target = classic_chest_target(context, row, frame, words, det, **io)
                    if target is None:
                        if (row.get("promotion_rechecks", 0) < 12
                                and promotion_recheck(frame, words, det, row)):
                            row["promotion_rechecks"] = row.get("promotion_rechecks", 0) + 1
                            window.hold("promotion_control")
                            event("promotion_recheck", retry=row["promotion_rechecks"])
                            sleep(.42)
                            continue
                        row.update(popup_outcome=det.to_dict(), popup_failure="promotion_unverified")
                        return guard_stop("promotion")
                    check()
                    if not _tap(context, *target):
                        return "settlement_click_failed"
                    if claim:
                        league = next_classic_chest_league(row)
                        row.setdefault("promotion_claims", []).append(league)
                        row.update(promotion_observed=True, promotion_claimed=True)
                        event("promotion_claimed", league=league, target=target)
                    else:
                        kind = ("parts" if "进口零件" in title and "升级" in title else
                                "coins" if "金币" in title and "图纸" not in title else "cards")
                        row["promotion_receipt"] = kind
                        row.setdefault("promotion_receipts", []).append(kind)
                        pages.remember(frame)
                        if "diamond_page" in receipt_proof:
                            row.setdefault("diamond_pages", []).append(receipt_proof["diamond_page"])
                        chest_continue = True
                        event("promotion_receipt", page=kind, target=target, **receipt_proof)
                    stats.record_popups_dismissed()
                    sleep(.85)
                    continue
            if (not series and not conversion and det and classic_reward_ready(row)
                    and not row.get("promotion_observed") and det.reason == "settlement_congrats_free_rewards"):
                # During the passive window only this independently proved, earned
                # receipt may advance. No extra generic popup or retry allowance.
                receipt = {}
                target = classic_pack_target(context, row, frame, words, det, evidence=receipt, **io)
                if target is None:
                    row.update(popup_outcome=det.to_dict(), popup_failure="pack_unverified")
                    return guard_stop("pack")
                currency_award = receipt.get("currencies")
                if currency_award:
                    race_coins = (row.get("settlement_rewards") or {}).get("coins_earned")
                    if (prior_wallet.get("stage") != "detail" or any(type(v) is not int or v < 0 for v in
                            (race_coins,prior_wallet.get("blue_tokens"),prior_wallet.get("coins")))):
                        return "event_balance_unverified"
                    row["milestone_currencies"] = dict(coins=currency_award.coins, blue=sum(currency_award.tokens))
                check()
                if not _tap(context, *target):
                    return "settlement_click_failed"
                row["milestone_pack_closed"] = True
                chest_continue = True
                event("milestone_pack_closed", target=target)
                stats.record_popups_dismissed()
                sleep(1.2)
                continue
            if series and not conversion and (not passive or placement_wait or (ranked_receipt and observation < 64)):
                if placement_wait and not row.get("event_promotion") and trial_preview_wait(frame, words, det):
                    window.hold("trial_preview")
                    continue
                # Keep the normal earned-animation check inside its original budget.
                # A late ranked receipt can advance only the claim and final pages.
                if series.promotion_reward(row, frame, words, det,
                                           allow_skip=not ranked_receipt or observation < limit):
                    event("trial_promotion_reward", **row["event_promotion"])
                    stats.record_popups_dismissed()
                    continue
                if row.get("event_promotion"):
                    window.stage = "promotion"
                    page = series.advance_promotion_receipt(row, frame, words, det)
                    if page:
                        if page != "waiting":
                            event("trial_promotion_receipt", page=page, coins=row.get("trial_coins"))
                            stats.record_popups_dismissed()
                        if page == "waiting":
                            window.hold("trial_receipt")
                        continue
            if passive and det:
                row["popup_outcome"] = det.to_dict()
                return guard_stop("passive_limit")
            if (det and det.reason in ("unverified_spend","reward_spend_overlay") and row["race_finished"]
                    and row["result_confirmed"] and row.get("trade_glint_reads", 0) < 5):
                if (not series and classic_reward_ready(row)
                        and not row.get("dynamic_reward_claimed")
                        and wait_panel_glint(frame,words,det,reward_storage)):
                    row["trade_glint_reads"] = row.get("trade_glint_reads", 0) + 1
                    window.hold("trade_glint")
                    event("trade_glint_wait", count=row["trade_glint_reads"])
                    continue
            if det and det.reason == "reward_spend_overlay" and row["race_finished"]:
                summary = row["race_summary"]
                confirmed = row["result_confirmed"] and summary.get("stop_reason") == "screen:result"
                # The HUD can vanish at the finish line before the results UI
                # renders. Only the settlement OCR below may confirm a result.
                identity = _finish_identity(words, frame=frame) if (
                    row["entered"] and summary.get("stop_reason") == "hud_absent_after_race"
                    and (summary.get("accepted_progress") or 0) >= 99) else None
                before = (row.get("lobby") or {}).get("rating")
                first = None
                if confirmed or identity:
                    lit = frame if _lit_loss_symbol(frame) else _next_loss_frame(
                        context, frame, capture_fn=checked_capture, sleep=sleep)
                    if lit is not None:
                        first = _verified_loss_result(lit, words, before)
                        if first and lit is not frame:
                            fresh_words = checked_ocr(context, lit, full_frame_roi(lit))
                            verified = _verified_loss_result(lit, fresh_words, before, repeat=True)
                            if (not verified or verified[1:] != first[1:]
                                    or (identity and _finish_identity(fresh_words, frame=lit) != identity)):
                                first = None
                if first:
                    sleep(.25)
                    second_frame = _next_loss_frame(context, lit, capture_fn=checked_capture, sleep=sleep)
                    if second_frame is None:
                        row["popup_outcome"] = det.to_dict()
                        return guard_stop("rating_loss")
                    second_words = checked_ocr(context, second_frame, full_frame_roi(second_frame))
                    second = _verified_loss_result(second_frame, second_words, before, repeat=True)
                    if (second and first[1:] == second[1:]
                            and (confirmed or _finish_identity(second_words, frame=second_frame) == identity)
                            and not is_race_hud_alive(second_frame, bgr=True).alive):
                        last = _next_loss_frame(context, second_frame, capture_fn=checked_capture, sleep=sleep)
                        if last is None or not _verified_loss_result(last, second_words, before, repeat=True):
                            row["popup_outcome"] = det.to_dict()
                            return guard_stop("rating_loss")
                        frame, words, det = second_frame, second_words, second[0]
                        event("rating_loss_verified", before=before, after=second[1], loss=second[2])
            if det:
                if popup_attempts >= 30:
                    return "settlement_timeout"
                popup_attempts += 1
                event("popup", kind=det.kind.value)

            if det and det.kind == CommonPopupKind.REFILL_MODAL:
                if series:
                    row["popup_outcome"] = det.to_dict()
                    return guard_stop("refill")
                outcome = dismiss_refill(frame, words, "settlement")
                if outcome == "result_unknown" and row["result_confirmed"]:
                    continue
                return outcome
            if det and det.reason == DAILY_AD_CHECK:
                window.stage = "ad"
                failure = close_verified_daily_ad(context, frame, first_words=words, **io)
                event("daily_ad", outcome=failure or "verified_x_only")
                check()
                if failure:
                    row.update(popup_outcome=det.to_dict(), popup_failure=failure)
                    return guard_stop("daily_ad")
                stats.record_popups_dismissed()
                continue
            frame, words, det = review_pass_sample(context, frame, words, det, **io)
            if det and det.reason == PASS_UNLOCK_CHECK:
                window.stage = "pass"
                failure = close_verified_pass_unlock(
                    context, frame, det, first_words=words, **io)
                event("season_pass", outcome=failure or "verified_x_only", target=det.target)
                check()
                if failure:
                    row.update(popup_outcome=det.to_dict(), popup_failure=failure)
                    return guard_stop("season_pass")
                stats.record_popups_dismissed()
                continue
            if det and det.kind == CommonPopupKind.SEASON_UPDATE_CAROUSEL:
                pop = dismiss_common_popups(context, max_rounds=1, allow_settlement=True,
                                            stop_on_spend=True, expected_kind=det.kind, **io)
                check()
                if pop.aborted or pop.handoff_kind or pop.handled_count != 1:
                    row["popup_outcome"] = pop.to_dict()
                    return guard_stop("season_update")
                stats.record_popups_dismissed()
                continue
            if det and det.kind == CommonPopupKind.IN_RACE_PAUSE_MENU:
                # Only the active driver can resume and reacquire the HUD.
                return guard_stop("pause_menu")
            if det and (det.action in (PopupActionKind.ABORT_SAFE, PopupActionKind.HANDOFF_CALLER)
                        or det.kind in (CommonPopupKind.FORBIDDEN_PURCHASE, CommonPopupKind.REFILL_MODAL,
                                        CommonPopupKind.DISCONNECTED_RESULT)):
                row["popup_outcome"] = det.to_dict()
                if det.action == PopupActionKind.HANDOFF_CALLER and det.kind.value in network and det.target:
                    if errors >= budget:
                        return "network_retry_exhausted"
                    point = _verified_interrupt_target(context, frame, words, det.kind,
                                                       capture_fn=checked_capture, ocr_fn=checked_ocr)
                    if not point:
                        return guard_stop("network_target")
                    errors += 1
                    stats.record_restart(f"settlement:{det.kind.value}")
                    event("settlement_network", consecutive=errors)
                    if not _tap(context, *point):
                        return "network_click_failed"
                    sleep(1.2)
                    continue
                return guard_stop("popup_policy")
            result = ResultObservation.read(words, frame=frame)
            if series and row["result_confirmed"] and result.opening and not det:
                # A multi-card reveal can outlast the normal settlement budget.
                # An unproved animation does not renew the extended limit.
                row["series_reward_opening"] = True
                window.hold("opening")
                continue
            if row["result_confirmed"] and result.promotion and not row.get("promotion_observed"):
                row["promotion_observed"] = True
                event("promotion_observed")
            if result.rewards and not row.get("reward_animation_waited"):
                row["reward_animation_waited"] = True
                window.hold("reward_animation")
                sleep(0.65)
                continue
            if result.confirmed:
                first_result = not row["result_confirmed"]
                row["result_confirmed"] = True
                if "settlement_ocr" not in row["result_evidence"]:
                    row["result_evidence"].append("settlement_ocr")
                if first_result and not checkpoint("result_seen"):
                    return "progress_write_failed"
            row["settlement_rewards"].update(result.values)
            if det:
                if det.kind == CommonPopupKind.STAR_UP_OR_UNLOCK_CAR and (series or row.get("star_deferred")):
                    return guard_stop("star_notice")
                if det.kind in settlement_guides:
                    window.hold("guide_exit")
                    continue
                if det.action == PopupActionKind.CHECK_AND_CONFIRM:
                    if det.reason == "settlement_dynamic_reward_pick_one":
                        window.stage = "choice"
                        from .mp_dynamic_reward import confirm_dynamic
                        if (not classic_reward_ready(row) or row.get("dynamic_reward_claimed")
                                or not reward_storage):
                            return guard_stop("dynamic_reward")
                        picked_card = {}
                        failure = confirm_dynamic(context, det, dynamic_reward_picker=reward_picker,
                                                  receipt=picked_card, storage=reward_storage, **io)
                        if not failure:
                            row["dynamic_reward_claimed"] = True
                            row["dynamic_card"] = picked_card
                            event("dynamic_reward_claimed", card=picked_card["point"], selection=picked_card)
                    else:
                        failure = confirm_popup(context, det, dynamic_reward_picker=reward_picker, **io)
                    if failure:
                        row["popup_failure"] = failure
                        return guard_stop("popup_confirm")
                    if det.kind == CommonPopupKind.STAR_UP_OR_UNLOCK_CAR:
                        row["star_deferred"] = True
                    elif is_checkbox_guide(det):
                        settlement_guides.add(det.kind)
                elif det.action in (PopupActionKind.CLICK_TARGET, PopupActionKind.CLICK_CLOSE_X) and det.target:
                    if not recheck_dismissal(context, frame, words, det, **io, allow_settlement=True,
                                             dynamic_reward_picker=reward_picker):
                        row["popup_failure"] = "popup_changed"
                        return guard_stop("dismissal")
                    if not series and det.kind == CommonPopupKind.SETTLEMENT_CONTINUE and (
                            rating_offer(words, frame=frame) or det.reason == "settlement_miss_out_skip_ad"):
                        offer = rating_offer(words, frame=frame)
                        flag = "ad_declined" if offer else "multiplier_declined"
                        if row.get(flag) or not verified_refusal(frame, words, det.target):
                            continue
                        first_layout = action_layout(frame)
                        x, y = det.target
                        refusal = frame[y-20:y+20, x-80:x+80].copy()
                        fresh = checked_capture(context)
                        if first_layout is None or action_layout(fresh) != first_layout:
                            continue
                        read = checked_ocr(context, fresh, full_frame_roi(fresh))
                        proof = classify_common_popup(read, frame=fresh, allow_settlement=True)
                        if (not proof or proof.kind != det.kind or proof.target != det.target
                                or proof.reason != det.reason or rating_offer(read, frame=fresh) != offer
                                or changed_fraction(refusal, fresh[y-20:y+20, x-80:x+80]) > .04
                                or not verified_refusal(fresh, read, det.target)):
                            continue
                        row[flag] = True
                    if series and det.kind == CommonPopupKind.SETTLEMENT_CONTINUE:
                        if not series.ready_to_continue(row, frame, words, det.target):
                            window.hold("continue_control")
                            continue
                    if not _tap(context, *det.target):
                        return "settlement_click_failed"
                    chest_continue = bool(
                        (row.get("promotion_chest")
                         or (det.reason == "settlement_congrats_free_rewards" and "交易价格" in merged(words)))
                        and det.kind == CommonPopupKind.SETTLEMENT_CONTINUE
                    )
                else:
                    return "settlement_action_unknown"
                stats.record_popups_dismissed()
                if (det.reason == "settlement_congrats_free_rewards" and row["result_confirmed"]
                        and result.token):
                    # The title fades before the token card. A capture 374 ms
                    # after Continue still showed the card without its title.
                    # Wait for the transition, then apply the full guard again.
                    event("token_reward_exit_wait")
                    sleep(1.2)
                    check()
                if det.kind == CommonPopupKind.SETTLEMENT_CONTINUE and result.standings:
                    # Give a submitted standings transition time to settle. The
                    # next observation still runs the complete popup guard.
                    sleep(2.4)
                continue
            if series:
                lobby = series.returned(frame, words)
                page = "intro" if lobby else None
            else:
                lobby = observed_lobby(words, frame)
                listed = selected_league(frame)
                page = "intro" if lobby.on_intro_screen else ("list" if listed is not None else None)
            if not page:
                window.hold("unrecognized_transition")
                # Unrecognised transitions remain passive, even if a lobby was visible.
                if (not passive and row.get("promotion_observed") and not row.get("promotion_chest")
                        and result.opening):
                    row["promotion_chest"] = True
                    event("promotion_chest")
                continue
            # The lobby may reappear while the earned chest is still loading.
            # It cannot settle the race before the first receipt arrives.
            if ("同步中" in merged(words)
                    or (row.get("promotion_claimed") and not row.get("promotion_receipt"))
                    or (ranked_receipt and not row.get("event_promotion"))
                    or (row.get("event_promotion") and not row.get("trial_token_closed"))):
                window.hold("pending_receipt")
                continue
            # A late milestone can cover the intro within a fraction of a second.
            # Verify again before and after the currency-only crops, including on
            # the final round when no subsequent prepare() will see the overlay.
            identity = ((page, lobby.league, lobby.rating, lobby.milestone_score)
                        if page == "intro" else (page, listed))
            if not window.returned(identity, required=2):
                event("return_candidate", page=page)
                sleep(0.65)
                continue
            window.stage = "wallet"
            if balance("post_race", frame, words):
                return "balance_decreased"
            if row.get("promotion_claimed"):
                wallet = stats.balance_snapshots[-1]
                if page != "intro" or not row.get("promotion_receipt"):
                    return "result_unknown"
                if (wallet["blue_tokens"] is None or wallet["coins"] is None or stats.coins_start is None
                        or wallet["coins"] < stats.coins_start):
                    return "event_balance_unverified"
            if conversion and stats.balance_snapshots[-1]["blue_tokens"] is None:
                row["popup_outcome"] = conversion.to_dict()
                return guard_stop("conversion_balance")
            sleep(0.35)
            fresh = checked_capture(context)
            fresh_words = checked_ocr(context, fresh, full_frame_roi(fresh))
            overlay = classify_common_popup(fresh_words, frame=fresh, allow_settlement=True,
                                            dynamic_reward_picker=reward_picker)
            if conversion and (overlay or mp_navigation_blocked(fresh, fresh_words)):
                row["popup_outcome"] = (overlay or conversion).to_dict()
                return guard_stop("conversion_return")
            # Mission banners can also arrive during the final wallet read.
            # A verified popup invalidates the candidate and re-enters settlement.
            _, _, overlay = review_pass_sample(context, fresh, fresh_words, overlay, **io)
            if overlay and overlay.reason in (PASS_UNLOCK_CHECK, DAILY_AD_CHECK):
                window.hold("late_popup")
                continue
            if overlay and (overlay.action in (PopupActionKind.ABORT_SAFE, PopupActionKind.HANDOFF_CALLER)
                            or overlay.kind in (CommonPopupKind.FORBIDDEN_PURCHASE, CommonPopupKind.REFILL_MODAL)):
                row["popup_outcome"] = overlay.to_dict()
                return guard_stop("late_popup")
            if series:
                latest = series.returned(fresh, fresh_words)
                stable = bool(latest and latest == lobby and stats.balance_snapshots[-1]["blue_tokens"] is not None)
            else:
                prior_lobby = lobby
                lobby = observed_lobby(fresh_words, fresh)
                stable = lobby.on_intro_screen if page == "intro" else selected_league(fresh) == listed
                if rule == FULL_AND_LEAGUE and page == "intro":
                    stable = (stable and lobby.league is not None and lobby.milestone_score is not None
                              and (lobby.league, lobby.milestone_score)
                              == (prior_lobby.league, prior_lobby.milestone_score))
            if overlay or not stable or "同步中" in merged(fresh_words) or is_race_hud_alive(fresh, bgr=True).alive:
                event("return_interrupted", page=page)
                window.hold("return_interrupted")
                continue
            if rotation is not None and page == "intro":
                last_wallet = stats.balance_snapshots[-1]
                final_wallet = parse_top_bar_currencies(fresh_words, frame=fresh)
                if any(value is None or value != last_wallet.get(k) for k, value in final_wallet.items()):
                    window.hold("wallet_changing")
                    event("return_balance_unstable")
                    continue
            if ranked_receipt:
                if page != "intro" or not verified_trial_payout(
                        row, lobby, prior_wallet, stats.balance_snapshots[-1],
                        parse_top_bar_currencies(fresh_words, frame=fresh)):
                    return "event_balance_unverified"
                row["trial_promotion_verified"] = True
            if currency_award:
                if page != "intro" or not all(currency_award.matches(
                        prior_wallet["blue_tokens"], prior_wallet["coins"], race_coins,
                        wallet.get("blue_tokens"), wallet.get("coins"))
                        for wallet in (stats.balance_snapshots[-1], parse_top_bar_currencies(fresh_words,frame=fresh))):
                    return "event_balance_unverified"
                row["milestone_currencies"]["verified"] = True
            # Require a fresh pair on the actual intro. A list return or a
            # retained stats.rating_latest never proves a post-match rating.
            prior = latest if series else prior_lobby
            row["post_rating_verified"] = bool(
                page == "intro" and lobby.rating and lobby.league is not None
                and lobby.milestone_score is not None
                and (lobby.league, lobby.rating, lobby.milestone_score)
                == (prior.league, prior.rating, prior.milestone_score))
            if series:
                series.observe(lobby, stats, row)
                row["post_lobby"] = lobby.to_dict()
            elif lobby.on_intro_screen:
                hit, reason = observe(lobby)
                row["post_lobby"] = lobby.to_dict()
                if hit:
                    row["stop_reason"] = reason
            window.check()
            row.update(returned=True, return_page=page, settled=row["result_confirmed"])
            return "completed" if row["settled"] else "result_unknown"
        return "settlement_timeout"

    def detail_check(sel, key):
        if series:
            row[key], frame, words = series.verify()
            row["selection"]["strength"] = series.observed_stars()
            return None, frame, words
        # During the button's pulse even a readable PLAY can be dark. Observe
        # again without clicking. Do not retry a guard, rating or fuel conflict.
        previous = None
        from .button_frames import play_pulse, label_state, retry_delay
        from .mp_classic_screen import _DETAIL_PLAY_TOKENS, detail_fuel_rows
        from .mp_detail_match import (clipped_rating_retry, clipped_pair, rolling_title, miniature_model,
                                      exact_make_reread, repeated_model_proof, clipped_make_proof, split_score_read)
        from .selection_runtime import read_ocr_region
        coverage = sel.setdefault("_title_seed", [])
        glyph_pending = False
        require_pair = False
        previous_score = None
        score_retries = 0
        recovered = None
        limit = 12 if rotation is not None else 8
        scroll_deadline = time.monotonic() + 20
        index = -1
        while index + 1 < limit:
            index += 1
            frame = checked_capture(context)
            words = checked_ocr(context, frame, full_frame_roi(frame))
            det = classify_common_popup(words, frame=frame, allow_settlement=True)
            if det and det.kind == CommonPopupKind.REFILL_MODAL:
                return dismiss_refill(frame, words, key), frame, words
            if det:
                row["popup_outcome"] = det.to_dict()
                return guard_stop("detail_popup"), frame, words
            pulse = play_pulse(frame, layout_of_frame(frame).point_to_canvas(
                MP_DETAIL_START_RACE_TAP_720P, "right", v_anchor="bottom"))
            supplemental = detail_fuel_rows(frame, words, lambda roi: checked_ocr(context, frame, roi),
                                            pulse=pulse)
            if supplemental:
                words = [*words, *supplemental]
            joined = split_score_read(words, sel)
            observed = joined or words
            if joined:
                failure, evidence = _verify_detail(frame, words, sel, name_rows=joined)
            else:
                failure, evidence = _verify_detail(frame, words, sel)
            score_confirmed = previous_score == evidence.get("rating")
            previous_score = evidence.get("rating") if not failure or failure == "vehicle_changed" else None
            if joined:
                evidence["split_score"] = True
            if supplemental:
                evidence["fuel_reread"] = True
            row[key] = evidence
            glyph_verified, glyph_pending = (repeated_model_proof(
                observed, sel, ranks, evidence, previous=glyph_pending, frame=None if joined else frame)
                if failure == "vehicle_changed" else (False, False))
            if glyph_pending:
                event("verify_model_again", stage=key)
            if failure in ("vehicle_changed", "unsafe_detail") or (
                    failure is None and not evidence.get("model_and_rating_match")):
                complete = rolling_title(observed, sel, ranks, coverage, frame=frame)
                # Only two different, overlapping exact slices establish
                # motion. Allow a second scroll past the Start-button sweep.
                # A frozen partial name keeps the original timeout.
                if rotation is not None and coverage and coverage[3] >= 2:
                    limit = max(limit, 32)
                    # Fast OCR can exhaust 32 samples before the name wraps.
                    # Budget by elapsed time only while seeing the same moving
                    # plate. Cap reads even for a stalled clock.
                    if index+1 == limit and limit < 80 and time.monotonic() < scroll_deadline:
                        limit += 1
                if (failure == "vehicle_changed" and sel.get("_edge_seed")
                        and clipped_make_proof(observed, sel, ranks)):
                    evidence.update(title_match=True, repeated_edge_make=True)
                    failure = None
                elif failure == "vehicle_changed" and glyph_verified:
                    failure = None
                elif (failure == "vehicle_changed" and sel.get("_make_seed")
                        and exact_make_reread(observed, sel, ranks)):
                    evidence.update(title_match=True, repeated_make_match=True)
                    failure = None
                elif complete and failure in (None, "vehicle_changed"):
                    evidence.update(title_match=True, model_and_rating_match=True, scrolling_frames=coverage[3])
                    failure = None
                elif (rotation is not None and failure is None and evidence.get("title_match")
                      and not joined and not evidence.get("model_and_rating_match")):
                    def title_line(roi):
                        check()
                        return read_ocr_region(context, frame, roi, model="english_v4", only_rec=True)

                    full = miniature_model(frame, words, sel, ranks, title_line)
                    if full:
                        evidence.update(model_and_rating_match=True, miniature_model=full)
                        require_pair = True
            else:
                coverage.clear()
            decision = resolve_detail(failure, evidence, observed, sel, ranks, previous, index,
                                      limit=limit, frame=frame)
            if (decision.failure == "rating_changed" and not evidence.get("title_match")
                    and clipped_pair(sel, evidence) and index <= 5 and score_retries < 2):
                score_retries += 1
                require_pair = True
                previous = recovered = None
                event("title_and_score_retry", stage=key)
                sleep(retry_delay(index))
                continue
            if (decision.failure == "rating_changed" and index <= 5 and score_retries < 2
                    and clipped_rating_retry(frame, words, sel, evidence,
                                             lambda image, roi: checked_ocr(context, image, roi))):
                score_retries += 1
                require_pair = True
                previous = recovered = None
                event("clipped_rating_retry", stage=key, observed=evidence["rating"],
                      expected=sel["card"]["rating"])
                sleep(retry_delay(index))
                continue
            if (rotation is not None and decision.wait is None and not decision.failure
                    and not evidence.get("model_and_rating_match")):
                # A partial marquee can be adequate for browsing. The cycle
                # requires a complete model and the independent matching rank.
                if index + 1 == limit:
                    return "vehicle_unverified", frame, words
                require_pair = True
                previous = recovered = None
                event("full_model_retry", stage=key)
                sleep(retry_delay(index))
                continue
            if joined and not decision.failure and not score_confirmed:
                if index + 1 == limit:
                    return "rating_unverified", frame, words
                event("split_score_confirm", stage=key)
                sleep(.12)
                continue
            if decision.wait == "button_fragment" or (decision.wait == "play_unlit" and pulse):
                require_pair = True
            if decision.wait is None:
                if require_pair and not decision.failure:
                    if label_state(evidence["play_button_text"], _DETAIL_PLAY_TOKENS) != "complete":
                        return "unsafe_detail", frame, words
                    proof = (evidence["play_button_text"], evidence["rating"],
                             evidence["fuel_cur"], evidence["fuel_max"])
                    if recovered != proof:
                        if recovered or index + 1 == limit:
                            return "unsafe_detail", frame, words
                        recovered = proof
                        sleep(retry_delay(index))
                        continue
                    if score_retries:
                        evidence["clipped_rating_retries"] = score_retries
                    evidence["button_recovered_after"] = index
                return decision.failure, frame, words
            recovered = None
            previous = decision.fragment
            event(decision.wait, stage=key, reason=decision.failure)
            moving = coverage or (joined and previous_score) or sel.get("_edge_seed")
            sleep(min(decision.delay, .16) if moving and decision.wait == "identity_retry" else decision.delay)

    def final_detail_check(sel, frame, words):
        """Both the cycle preview and the race verify the wallet and an independent frame."""
        if balance("detail", frame, words):
            return "balance_decreased", frame, words
        if series and stats.balance_snapshots[-1]["blue_tokens"] != series.amounts[0]:
            return "event_balance_unverified", frame, words
        return detail_check(sel, "final_detail")

    def exclude_uncertain(sel, key, failure, frame, words):
        from .mp_detail_match import clipped_pair
        if (series or not allow_start_race or pending_rejection or errors >= budget
                or len(rounds) >= max_attempts or car_strategy.get("_refill_skip")
                or failure not in ("vehicle_changed", "rating_changed") or not stats.balance_snapshots):
            return failure
        detail, card = row[key], sel["card"]
        rating = card.get("rating")
        amount = stats.balance_snapshots[-1]["blue_tokens"]
        if (amount is None or not rating or not card.get("vehicle_title") or not sel.get("initial_detail_title")
                or detail.get("blocked_reason") or not detail.get("fuel_cur")
                or detail.get("touchdrive_on") is not True or detail.get("title_match")
                or not (clipped_pair(sel, detail) or rating == detail.get("rating") == sel["performance"]["rating"])
                or not _home_icon(frame, navigation_template(root))):
            return failure
        car_strategy["_refill_skip"] = dict(title=_norm_car_key(card["vehicle_title"]),
                                           rating=rating, balance=amount, league=row["player_league"])
        event("unverified_car_excluded", reason=failure, stage=key)
        row["excluded_reason"] = failure
        return "detail_reselect"

    pending_rejection = None
    probe = MatchProbe()
    matching_guides = set()

    def interrupt_screen(frame, stage, candidate=None):
        nonlocal errors, purchase_frame
        check()
        words = checked_ocr(context, frame, full_frame_roi(frame))
        verdict = recognize_interruption(
            frame, words, stage=stage, probe=candidate, classic=not series,
            read_score=series.confirmed_loading_score if series and stage == "matching" else None,
        )
        check()
        if stage == "matching" and is_checkbox_guide(verdict.popup):
            if purchase_frame is not None:
                return "passive_only"
            if not row.get("start_sent") or verdict.popup.kind in matching_guides:
                return guard_stop("mechanic_tip")
            failure = confirm_popup(context, verdict.popup, **io)
            check()
            if failure:
                event("mechanic_tip_blocked", reason=failure)
                return guard_stop("mechanic_tip")
            row["mechanic_tip"] = True
            matching_guides.add(verdict.popup.kind)
            event("mechanic_tip")
            sleep(1.25)
            check()
            return "wait_hud"
        if stage == "race":
            from .screen_evidence import merged
            from .screen_risk import CRITICAL
            from .currency_guard import is_forbidden_purchase_visual
            import re
            text = merged(words)
            if is_forbidden_purchase_visual(frame) or re.search(
                    r"购买|支付|充值|确认消费|确认花费|付款|BUY|PAYNOW|PURCHASE", text):
                return guard_stop("purchase")
            if verdict.response is Response.OBSERVE and not CRITICAL.search(text):
                blocked = connection.observe(words, frame)
                if connection.waits:
                    row["result_connection"] = connection.evidence()
                if blocked:
                    return blocked
                obs = ResultObservation.read(words, frame=frame)
                if obs.standings and obs.values.get("race_time"):
                    return "receipt:time:" + str(obs.values["race_time"])
                if obs.rewards and obs.confirmed:
                    return "receipt:rewards"
            elif connection.waits:
                if verdict.response is Response.STOP and verdict.reason in ("account_conflict", "disconnected_result"):
                    return verdict.reason
                return ResultConnection.UNKNOWN
        if verdict.response is Response.OBSERVE:
            if verdict.reason:
                event(verdict.reason, **verdict.evidence)
            return None
        if verdict.response is Response.VERIFY_REJECTION:
            if purchase_frame is not None:
                return guard_stop("purchase")
            raise _MatchInterrupted(frame, verdict.reason)
        det = verdict.popup
        if not det:
            return guard_stop("interruption")
        kind = det.kind
        if kind == CommonPopupKind.FORBIDDEN_PURCHASE:
            if stage == "race":
                return None
            if purchase_frame is not None:
                return "passive_only" if stage == "matching" else None
            row["purchase_guard"] = dict(stage=stage, reason=det.reason)
            if verdict.evidence:
                row["purchase_guard"]["loading_grid"] = verdict.evidence
            event("purchase_guard", **row["purchase_guard"])
            if row["start_sent"]:
                purchase_frame = frame.copy()
                row["purchase_guard"]["deferred"] = True
                log("发车后检测到消费风险，仅保留比赛驾驶，赛果页停机")
                return "passive_only" if stage == "matching" else None
        event("popup", kind=kind.value, stage=stage)
        row["interruption"] = dict(stage=stage, kind=kind.value)
        if verdict.response is Response.STOP:
            return verdict.reason
        if purchase_frame is not None:
            return "passive_only" if stage == "matching" else None
        if verdict.response is Response.VERIFY_REFILL:
            return dismiss_refill(frame, words, stage)
        if verdict.response is not Response.VERIFY_CONTROL:
            return guard_stop("interrupt_policy")
        if errors >= budget:
            return "network_retry_exhausted"
        point = _verified_interrupt_target(context, frame, words, kind, capture_fn=checked_capture,
                                           ocr_fn=checked_ocr)
        check()
        if not point or not _tap(context, *point):
            return guard_stop("interrupt_target")
        errors += 1
        stats.record_popups_dismissed()
        event("interruption_input", kind=kind.value, stage=stage, consecutive=errors)
        log("已点继续比赛，等待比赛画面恢复" if stage == "race" and kind == CommonPopupKind.IN_RACE_PAUSE_MENU
            else "已重试当前连接，未重新发车")
        sleep(1.2)
        check()
        return "wait_hud"

    def match_capture(ctx):
        # Once driving, the adapter must release touches and finalize the
        # incomplete tape before navigation takes ownership.
        frame = observations.capture(ctx) if row["entered"] else checked_capture(ctx)
        # A verified track banner ends the pre-entry transaction. The loading
        # grid is read-only until HUD entry; player art is not a purchase modal.
        if row["entered"] or row.get("track_loading"):
            return frame
        if locate_mp_banner(frame) is not None:
            row["track_loading"] = True
            return frame
        candidate = probe.inspect(frame, time.monotonic(), tutorial=True)
        if candidate is Probe.NONE:
            return frame
        outcome = interrupt_screen(frame, "matching", candidate)
        if outcome == "passive_only":
            return np.zeros_like(frame)
        if not outcome:
            return frame
        if outcome != "wait_hud":
            raise _MPBlocked(outcome)
        probe.reset()
        return checked_capture(ctx)

    def handle_match_error(frame, code):
        nonlocal pending_rejection
        event("popup", kind="match_error_candidate")
        if code == QUEUE_EMPTY:
            # The first rejection often overlaps a fuel-return animation.
            # Do not close from it or turn this attempt into a new race.
            if not row.get("start_sent") or row.get("entered") or row.get("track_loading"):
                return guard_stop("matching_state")
            sleep(.75)
            frame = checked_capture(context)
        point = _verify_match_error(context, frame, checked_capture, checked_ocr, code)
        check()
        if code == QUEUE_EMPTY and point:
            row["rejection_frame"] = persist("guard_frame", save_guard_frame, session,
                                             row["round"], code, observations.frame)
            if not row["rejection_frame"]:
                return guard_stop("rejection_evidence")
            check()
        if not point or not _tap(context, *point):
            return guard_stop("rejection_close")
        row["match_error"] = code
        log("本次匹配未成功，正在核对返回页面，不补发本次请求")
        sleep(1.2)
        if series:
            sample = series.after_rejection()
            if balance("match_rejected", sample.frame, sample.words):
                return "balance_decreased"
            if stats.balance_snapshots[-1]["blue_tokens"] != sample.blue:
                return "event_balance_unverified"
            pending_rejection = (row["lobby"].get("rating"), sample.blue,
                                 row["selection"]["performance"]["model"],
                                 row["final_detail"]["fuel_cur"], row["selection"]["league"])
            event("match_rejected", code=code)
            # An unranked account has no before/after rating to compare.
            return "event_match_interrupted" if series.lobby.unranked else "match_rejected"
        for _ in range(8):
            current = checked_capture(context)
            if selected_league(current) is not None:
                break
            sleep(.3)
        else:
            return "entry_unconfirmed"
        if selected_league(current).label != row["selection"]["league"]:
            return "entry_unconfirmed"
        current = _return_via_home(context, root, current, **io)
        if selected_league(current) is not None:
            return "entry_unconfirmed"
        _navigate_home_to_classic_intro(context, [], **io)
        before = row["lobby"].get("rating")
        tokens = stats.blue_tokens_latest
        for _ in range(2):
            current = checked_capture(context)
            words = checked_ocr(context, current, full_frame_roi(current))
            if classify_common_popup(words, frame=current, allow_settlement=True):
                return guard_stop("rejection_return")
            lobby = read_mp_lobby_status(words, frame=current, bundle_root=root)
            if (not lobby.on_intro_screen or lobby.league is None or lobby.league.label != row["player_league"]
                    or before is None or lobby.rating != before or tokens is None
                    or parse_top_bar_currencies(words, frame=current)["blue_tokens"] != tokens):
                return "entry_unconfirmed"
        if balance("match_rejected", current, words):
            return "balance_decreased"
        if stats.balance_snapshots[-1]["blue_tokens"] != tokens:
            return "entry_unconfirmed"
        pending_rejection = (before, tokens, row["selection"]["performance"]["model"],
                             row["final_detail"]["fuel_cur"], row["selection"]["league"])
        event("match_rejected", code=3 if code == "server_3" else code)
        return "match_rejected"

    def play():
        nonlocal errors, pending_rejection, training_tape
        probe.reset()
        matching_guides.clear()
        if controls:
            prior = stats.balance_snapshots[-1] if stats.balance_snapshots else {}
            if controls.review(stats.blue_tokens_latest, prior.get("coins")):
                car_strategy.pop("_position_hint", None)
                row["review_touch_controls"] = controls.returning[1]
                event("drive_settings_verified", changed=controls.returning[1])
        if not series:
            issue = prepare()
            check()
            if issue:
                return issue
            league = player_league_override
            if league is None:
                league = League.from_label(row["player_league"])
            row["league"] = league.label
        start = time.monotonic()
        marks["select"] = start
        if series:
            sel = series.prepare(context, row, stats, balance, log, **io)
            if sel is None:
                return "stopped_target_reached"
        else:
            # A cycle preview must collect the same fuel evidence as a live
            # selection. An unreadable initial tank cannot seed a later pair.
            sel = select_mp_car_smart(context, league, rank_catalog=ranks, ensure_owned_filter=ensure_owned_filter,
                                      auto_enable_td=auto_enable_td,
                                      require_verified_fuel=allow_start_race or rotation is not None,
                                      selection_strategy=car_strategy, **io)
        if garage_sightings:
            try:
                atomic_json(live_stats_path.parent / "mp_garage_observations.json",
                            dict(session_id=stats.session_id, scope="unbound_partial", vehicles=garage_sightings))
            except OSError:
                log("车库辅助记录未保存，继续使用现场识别")
        car_strategy.pop("_position_hint", None)
        row["selection"] = {k: v for k, v in sel.items()
                            if k not in ("attempts", "_title_seed", "_make_seed", "_model_seed", "_edge_seed")}
        marks["selected"] = time.monotonic()
        row["selection"]["elapsed_s"] = round(marks["selected"] - start, 2)
        row["selection"]["strength_skips"] = [
            dict(league=item["league"], rating=item["card"].get("rating"),
                 priority_index=item["card"].get("priority_index"), performance=item.get("performance"), **item["strength"])
            for item in sel.get("attempts", []) if (item.get("strength") or {}).get("reason")
        ]
        check()
        if sel["status"] == "stopped":
            raise _MPStop
        if sel["status"] == "detail_popup_guard" and sel.get("popup") == CommonPopupKind.REFILL_MODAL.value:
            fresh = checked_capture(context)
            read = checked_ocr(context, fresh, full_frame_roi(fresh))
            current = classify_common_popup(read, frame=fresh, allow_settlement=True)
            if not current or current.kind != CommonPopupKind.REFILL_MODAL:
                return guard_stop("refill_changed")
            return dismiss_refill(fresh, read, "selection")
        if sel["status"] != "selected_ready":
            return "selection_failed:" + sel["status"]
        row["lower_league_fallback"] = sel["league"] != row["league"]
        performance = sel["performance"]
        if performance.get("rank_fallback"):
            log("没有达标车辆，已重新定位有油车并核对原厂分和当前性能分")
        log(f"第 {display.count(stats.matches_completed + 1)} 局，{sel['league']}，"
            f"当前分 {performance['rating']}，国服满改 {performance['max_rank']}，最低 {performance['min_rank']}")
        check()
        if allow_start_race and race_runner_fn is None:
            # Measure the same capture path before either of the two final
            # identity/fuel checks. Never use a timing sample to authorize Start.
            from .td_race_adapter import DriveCaptureError, check_drive_capture

            def capture_report(name, **fields):
                row["capture_preflight"] = fields
                event(name, **fields)

            try:
                check_drive_capture(context, checked_capture, capture_report)
            except DriveCaptureError as exc:
                log(str(exc))
                return "drive_capture_unverified"
            check()
        failure, frame, words = detail_check(sel, "detail_check")
        if failure == "stopped_popup_guard":
            return failure
        if not allow_start_race:
            if not failure and rotation is not None and rotation.preview:
                failure, frame, words = final_detail_check(sel, frame, words)
                if not failure and series:
                    series.before_start()
                if not failure:
                    row["preview_final_verified"] = True
            row["start_blocker"] = failure
            if failure and (rotation is not None or failure != "vehicle_unverified"):
                return failure
            return "dry_run_ready"
        if failure == "vehicle_changed" and not errors and pending_rejection is None:
            # A noisy card is not evidence for Start. Discard the selection and
            # allow one full lobby/list scan only if the detail itself is stable.
            names, rank = detail_identity(words)
            name = _norm_car_key(" ".join(t for _, _, t in sorted(names)))
            card = sel["card"]
            if (name == sel.get("initial_detail_title") == performance["model"]
                    and rank == performance["rating"] == card.get("rating")
                    and performance_gate(ranks, card.get("vehicle_title"), rank)["reason"] == "unknown_max_rank"
                    and errors < budget and len(rounds) < max_attempts):
                row["reselect_unreadable_card"] = True
        if failure:
            return exclude_uncertain(sel, "detail_check", failure, frame, words)
        failure, frame, words = final_detail_check(sel, frame, words)
        if failure:
            return exclude_uncertain(sel, "final_detail", failure, frame, words)
        initial_rating = row["detail_check"]["rating"]
        final_rating = row["final_detail"]["rating"]
        if initial_rating and final_rating and initial_rating != final_rating:
            return "rating_changed"
        row["car_rating"] = sel["card"].get("rating") or final_rating or initial_rating
        if pending_rejection is not None:
            evidence = (row["lobby"].get("rating"), stats.blue_tokens_latest, performance["model"],
                        row["final_detail"]["fuel_cur"], sel["league"])
            if (None in evidence or pending_rejection != evidence
                    or stats.balance_snapshots[-1]["blue_tokens"] != pending_rejection[1]):
                return "match_state_changed"
            pending_rejection = None
        check()
        if single_guarded:
            fuel = row["final_detail"].get("fuel_cur")
            if (type(fuel) is not int or fuel <= 0 or fuel != row["detail_check"].get("fuel_cur")
                    or not stats.balance_complete or stats.blue_tokens_spent != 0):
                return "fuel_or_wallet_unverified"
        if rotation is not None:
            denied = rotation.authorize_mp("trial" if series else "classic", row, stats.to_dict())
            if denied:
                return denied
        row["start_attempted"] = True
        if not checkpoint("start_pending"):
            return "progress_write_failed"
        check()
        if series:
            try:
                series.before_start()
            except GuardHalt:
                # Keep the reservation consumed. No Start dispatch has occurred.
                row["pre_input_blocked"] = True
                raise
        event("start_attempt")
        if single_guarded:
            if getattr(context, "event_start_attempted", False):
                return "duplicate_start_blocked"
            pilot = getattr(context, "mp_single_trial", None)
            if pilot is not None and (rotation is None or not rotation.protected):
                return "preview_only"
        start_point = layout_of_frame(frame).point_to_canvas(MP_DETAIL_START_RACE_TAP_720P, "right", v_anchor="bottom")
        if rotation is not None and rotation.expired():
            row["start_attempted"] = False
            rotation.cancel_expired_start()
            return "cycle_deadline" if checkpoint("cycle_deadline") else "progress_write_failed"
        if single_guarded:
            context.event_start_attempted = True
        pressed = (_tap(context, *start_point) if rotation is None else
                   rotation.send_start(lambda: _tap(context, *start_point)))
        if not pressed:
            return "start_click_failed"
        stats.start_operations += 1
        row["start_sent"] = True
        marks["sent"] = time.monotonic()
        event("start_sent")
        if not checkpoint("start_sent"):
            return "progress_write_failed"
        check()
        sleep(1.0)
        rec = recognize_mp_track_before_race(context, recognizer, timeout_s=track_detect_timeout_s,
                                            capture_fn=match_capture, ocr_fn=checked_ocr, sleep=sleep)
        check()
        if rec.method == "stopped":
            raise _MPStop
        row["recognized_track"] = rec.to_dict()
        doc, decision = strategy_decision(strategy_catalog, rec, use_track_strategy, allowed_statuses)
        row.update(strategy_matched=doc is not None, strategy_decision=decision)
        if doc:
            from .gauntlet_trial import trial_strategy
            model = (sel.get("performance") or {}).get("model") or ""
            trial = {}
            doc = trial_strategy(data_root, doc, trial, multiplayer_model=model)
            if trial:
                row["strategy_trial"] = trial
                log(f"试跑 {trial['trial']} · {trial['trial_hash']}")
        if use_track_strategy and doc is None:
            persist("unmatched", record_unmatched_mp_track, log_path, rec)
        log(f"赛道 {rec.canonical_key if doc else '未绑定'}，{decision}")
        check()
        def entered_race():
            marks["entered"] = time.monotonic()
            row["entered"] = True
            event("race_entered")

        if race_runner_fn:
            summary = race_runner_fn(context, doc, rec)
        else:
            reader = TDHudReader(resolve_progress_template_path(root),
                                 detect_icons=wait_for_icons or enable_aerial_guard or smart_drive_fallback,
                                 detect_minimap=smart_drive_fallback)
            if record_race_tape:
                training_tape = TrainingTape(doc, wait_for_icons=wait_for_icons,
                                             enable_aerial_guard=enable_aerial_guard,
                                             smart_drive_fallback=smart_drive_fallback)
            drive_io = (controls.watch(match_capture, training_tape, row.setdefault("drive_check", {}))
                        if controls else {"capture_fn": match_capture})
            summary = run_td_strategy_race(
                context, doc, hud_reader=reader, wait_for_icons=wait_for_icons,
                training_tape=training_tape,
                enable_aerial_guard=enable_aerial_guard, smart_drive_fallback=smart_drive_fallback,
                max_duration_s=max_race_duration_s, start_timeout_s=75.0, on_enter=entered_race,
                **drive_io,
                verify_settlement=True, on_hud_gap=lambda frame: receipt_overlay.gap(
                    frame, lambda: checked_capture(context), lambda clean: interrupt_screen(clean, "race")),
            )
        marks["exit"] = time.monotonic()
        rs = summary.to_dict() if hasattr(summary, "to_dict") else dict(summary)
        row["race_summary"] = rs
        row["entered"] = bool(rs.get("race_started", (rs.get("accepted_progress") or 0) > 0))
        row["race_finished"] = row["entered"] and rs.get("status") == "finished_race"
        if row["race_finished"] and rs.get("stop_reason") == "screen:result":
            if row.get("result_connection"):
                event("result_connection_recovered", **row.pop("result_connection"))
            row["result_confirmed"] = True
            row["result_evidence"].append("result_screen")
            if not checkpoint("result_seen"):
                return "progress_write_failed"
        event("race_exit", entered=row["entered"], status=rs.get("status"), reason=rs.get("stop_reason"))
        if rs.get("status") == "stopped":
            raise _MPStop
        check()
        if rs.get("status") == "interrupt" and rs.get("stop_reason") in ResultConnection.STOPS:
            return rs["stop_reason"]
        if rs.get("status") == "interrupt" and rs.get("stop_reason") == "huawei_overlay":
            return "huawei_overlay"
        if not row["entered"]:
            return guard_stop("race_entry") if purchase_frame is not None else "entry_unconfirmed"
        if rs.get("status") == "interrupt" and rs.get("stop_reason") in (
                "stopped_popup_guard", "network_retry_exhausted", "account_conflict",
                "server_result_unknown", "disconnected_result", "hud_not_restored"):
            return rs["stop_reason"]
        if not row["race_finished"]:
            return "race_" + str(rs.get("status") or "unknown")
        if purchase_frame is not None:
            event("deferred_purchase_stop", result_confirmed=row["result_confirmed"])
            return guard_stop("deferred_purchase")
        receipt_overlay.hide()
        # Per-page frame limits still apply. Nested verification cannot start a new clock.
        with SettlementWindow(180) as window:
            try:
                return settle(window)
            except AccountConflictInterruption:
                return "account_conflict"
            except ResultInterrupted as exc:
                return str(exc)
            except SettlementTimeout:
                return ResultConnection.UNKNOWN if window.awaiting_result else "settlement_timeout"
            finally:
                row["settlement_trace"] = window.snapshot()

    def tape():
        card_info = row["selection"]["card"]
        rs_dict = row["race_summary"]
        rec = row["recognized_track"]
        tape_rec = RaceTapeRecord(
            schema_version=2,
            timestamp=time.strftime("%Y-%m-%dT%H:%M:%S"),
            mode=series.mode if series else "classic_mp",
            league=row["selection"]["league"],
            car_rating=row.get("car_rating"),
            car_stars=row["selection"]["strength"]["lit"],
            car_gold_max=card_info.get("gold_max"),
            city=rec.get("city"),
            track=rec.get("track") if rec.get("in_strategy_catalog") else None,
            strategy_matched=row["strategy_matched"],
            strategy_status=rs_dict.get("strategy_status"),
            accepted_progress=int(rs_dict.get("accepted_progress") or 0),
            fired_actions=int(rs_dict.get("fired_actions") or 0),
            missed_actions=int(rs_dict.get("missed_actions") or 0),
            race_elapsed_s=float(rs_dict.get("elapsed_s") or 0.0),
            finish_rank=row["settlement_rewards"].get("finish_rank"),
            race_time=row["settlement_rewards"].get("race_time"),
            touch_counts=dict(rs_dict.get("touch_counts") or {}),
            status=str(rs_dict.get("status") or "unknown"),
            cycle_status=row["status"],
            car_stars_total=row["selection"]["strength"]["total"],
            car_priority_index=card_info.get("priority_index"),
            lobby_rating=row["lobby"]["rating"],
            track_raw_ocr=None,
            track_match_method=rec.get("method"),
            strategy_sha256_12=rs_dict.get("strategy_sha256_12"),
            planned_actions=int(rs_dict.get("planned_actions") or 0),
            fallback_takeover=bool(rs_dict.get("fallback_takeover_triggered") or False),
            use_track_strategy=bool(use_track_strategy),
            ticks=int(rs_dict.get("ticks") or 0),
            hud_liveness_hits=int(rs_dict.get("hud_liveness_hits") or 0),
            stop_reason=rs_dict.get("stop_reason"),
            progress_splits=list(rs_dict.get("progress_splits") or []),
            control_events=list(rs_dict.get("control_events") or []),
        )
        row["tape_id"] = tape_rec.resolved_tape_id()
        persist("session_tape", append_race_tape, session / "race_tapes.jsonl", tape_rec)
        persist("latest_tape", append_race_tape, tape_path, tape_rec)
        if upload_race_tape_enabled is True and upload_race_tape_url and not _is_stopping(context):
            row["upload"] = persist("upload", enqueue_upload, upload_race_tape_url, tape_rec, events)
            event("upload", status=row["upload"], tape=row["tape_id"])
        wire, raw, _ = build_race_tape_upload_payload(tape_rec)
        row.update(batch_bytes=raw, gzip_bytes=len(wire))

    def account():
        if row["start_sent"] and not row["result_confirmed"]:
            stats.results_unknown += 1
        if row["start_sent"] and not row["returned"]:
            stats.observe_currencies(stage="post_race_missing", readings=[])
        if not row["entered"]:
            return
        stats.matches_started += 1
        stats.matches_finished += int(row["race_finished"])
        stats.results_confirmed += int(row["result_confirmed"])
        sel = row["selection"]
        card = sel["card"]
        rs = row["race_summary"] or {}
        track = row["recognized_track"]
        rewards = row["settlement_rewards"]
        takeover = bool(rs.get("fallback_takeover_triggered"))
        sources = {e[4] for e in rs.get("control_events", []) if len(e) >= 5 and e[2] != "TK"}
        stats.banners_recognized += int(bool(track.get("matched") and track.get("city") and track.get("track")))
        stats.strategies_executed += int(row["strategy_matched"] and "S" in sources and rs.get("fired_actions", 0) > 0)
        stats.strategy_takeovers += int(row["strategy_matched"] and takeover)
        stats.visual_fallbacks += int("F" in sources)
        stats.record_match_result(
            completed=row["status"] == "completed", car_label=card.get("vehicle_title") or str(card.get("rating")),
            used_priority_car=card.get("priority_index") is not None, track_key=track.get("canonical_key"),
            strategy_matched=row["strategy_matched"], fired_actions=int(rs.get("fired_actions") or 0),
            settlement_coins=rewards.get("coins_earned"), finish_rank=rewards.get("finish_rank"),
            selection_elapsed_s=sel["elapsed_s"], race_elapsed_s=float(rs.get("elapsed_s") or 0),
            cycle_elapsed_s=time.monotonic() - t0,
            error_reason=None if row["status"] == "completed" else row["status"],
        )
        if record_race_tape and rs:
            persist("tape", tape)

    def finish(status):
        if _is_stopping(context):
            status = "stopped"
        if status == "completed" and stats.matches_completed != target:
            status = "attempts_exhausted"
        checkpoint("finished" if status in ("completed", "stopped_target_reached") else "blocked",
                   reason=status)
        out = dict(status=status, completed_rounds=stats.matches_completed, max_rounds=target,
                   attempts=len(rounds), max_attempts=max_attempts, start_limit=target,
                   starts_race=bool(stats.start_operations), allow_start_race=allow_start_race,
                   stats=stats.to_dict(), rounds=rounds, diagnostics=diagnostics)
        if rounds and rounds[-1].get("stop_reason"):
            out["stop_reason"] = rounds[-1]["stop_reason"]
        event("finish", status=status, completed=stats.matches_completed)
        persist("summary", atomic_json, session / "summary.json", out)
        label = {
            "drive_capture_unverified": "截图无法满足驾驶时限，未开赛",
            "unsafe_detail": "车辆详情不满足开赛条件", "vehicle_changed": "车型复核不一致",
            "rating_changed": "性能分变化", "fuel_changed": "油量变化",
            "below_rank_floor": "当前性能分未超过国服满改分的 90%",
            "entry_unconfirmed": "未能确认入赛，请检查游戏画面",
            "disconnected_result": "比赛连接已断开，请核对结果，未重新发车",
            "server_result_unknown": "服务器未确认本局状态，未重新发车",
            "result_session_reset": "等待成绩时退回启动页，未重新发车",
            "result_wait_risk": "等待成绩时检测到风险，未操作",
            "result_identity_changed": "连接恢复前后成绩不符，未重新发车",
            "hud_not_restored": "恢复后未看到比赛画面，请核对本局状态",
            "selection_failed:card_click_failed": "选车操作未确认，请检查当前车辆详情",
            "selection_failed:detail_popup_guard": "选车详情出现风险提示，未发车，请核对画面和余额",
            "match_rejected": "匹配失败，已返回多人上。未确认入赛，本次发车仍计入上限",
            "match_state_changed": "服务器错误后评级、余额、车辆或油量变化，请核对后再开赛",
            "progress_write_failed": "无法保存进度，已停止开赛。请检查磁盘和写入权限",
            "stopped_popup_guard": "已保护停止，请核对弹窗和余额，勿直接重开",
            "race_in_progress": "检测到比赛进行中，未发送返回或开赛操作",
            "resume_mismatch": "续跑信息发生变化，请检查游戏账号和余额",
            "huawei_overlay": "华为推广中断了本局，未确认成绩",
            "huawei_returned": "已恢复导航，发车额度或续跑条件不足，未追加发车",
            "huawei_balance_unverified": "华为推广返回后余额未核实，已停止",
            "huawei_recovery_failed": "华为推广或主导航未核实，已停止",
            "race_unconfirmed": "比赛画面丢失，未确认赛果，已停止且不会重新发车",
            "settlement_timeout": "未确认结算返回，请检查当前画面，勿重复开赛",
            "result_unknown": "比赛结果未确认",
            "stop_metric_unknown": "无法读清停止条件所需的分数或排名，请检查赛事介绍页",
            "refill_closed": "已关闭补充弹窗，请检查剩余油量或门票",
            "refill_state_changed": "关闭补充弹窗后段位或余额未能核对，请检查游戏",
            "selection_failed:ordered_anchor_unconfirmed": "未看到段位切换，请等列表停稳后重试",
            "selection_failed:ordered_viewport_changed": "列表发生变化，已停止选车，请等画面稳定后重试",
            "selection_failed:ordered_relocation_failed": "未能再次找到候选车，请检查车辆和油量",
        }.get(status)
        if series:
            label = stop_message(status, series.event) or label
        from .player_workflow import current, gui_line, reported_stop, stop_message as player_message
        level, label = player_message(status, default=label)
        detail = ""
        if status == "stopped_target_reached" and out.get("stop_reason"):
            detail = str(out["stop_reason"])
        if status == "stopped_target_reached" and not stats.start_operations:
            wallet = stats.balance_snapshots[-1] if stats.balance_snapshots else {}
            blue = wallet.get("blue_tokens") if wallet.get("stage") == "intro" else None
            suffix = f"，蓝币余额 {blue:,}" if blue is not None else ""
            detail = (detail + " · " if detail else "") + f"本批未发车{suffix}"
        elif allow_start_race:
            if status == "completed" and workflow_offset is not None:
                label = "本批已结算"
            totals = f"本次完成 {display.count(stats.matches_completed)} 局，{stats.format_summary_line()}"
            detail = (detail + " · " if detail else "") + totals
        elif status != "dry_run_ready":
            detail = "预演未完成，未开赛"
        _emit_mp_gui_log(context, gui_line(display.event, label, detail, level=level), enabled=emit_gui_log)
        if emit_gui_log and current.get() is not None:
            reported_stop.set(status)
        return out

    if allow_start_race and track_active:
        from .mp_continuation import point_to_session
        if not persist("active_session", point_to_session, live_stats_path.parent, stats.session_id):
            return finish("progress_write_failed")
    event("begin", target=target, live=allow_start_race)
    action = f"实机开赛，{display.goal}" if allow_start_race else "选车预演，不发车"
    log(f"{action} · 禁止自动消费")
    while len(rounds) < max_attempts and stats.start_operations < target:
        purchase_frame = None
        training_tape = None
        if _is_stopping(context):
            return finish("stopped")
        t0 = time.monotonic()
        marks = {"begin": t0}
        connection = ResultConnection()
        row = dict(round=len(rounds) + 1, status="attempting",
                   manual_league=player_league_override.label if player_league_override is not None else None,
                   start_attempted=False, start_sent=False, entered=False, race_finished=False,
                   result_confirmed=False, result_evidence=[], settled=False, returned=False,
                   settlement_rewards={}, strategy_matched=False, race_summary=None)
        rounds.append(row)
        observations.reset()
        retry = False
        try:
            if not checkpoint("preparing"):
                return finish("progress_write_failed")
            check()
            try:
                try:
                    status = play()
                finally:
                    receipt_overlay.restore()
            except _MatchInterrupted as exc:
                try:
                    status = handle_match_error(*exc.args)
                except GuardHalt as guard:
                    row["event_guard"] = status = guard.reason
            except _MPBlocked as exc:
                status = exc.args[0]
            except GuardHalt as exc:
                if not series and not controls:
                    raise
                row["event_guard"] = exc.reason
                status = exc.reason
            row["status"] = status
            check()
            if status.startswith("selection_failed:") or status in {
                "unsafe_detail", "fuel_changed", "rating_changed", "vehicle_changed", "vehicle_unverified",
                "below_rank_floor", "unknown_max_rank", "rating_unverified",
            }:
                stats.selection_failures += 1
            if status == "huawei_overlay":
                trace = row["huawei_recovery"] = {}
                prior = stats.blue_tokens_latest
                possible = (purchase_frame is None and not row.get("purchase_guard")
                            and pending_rejection is None and "conversion_wait" not in row)
                if possible and checkpoint("recovering", reason=status):
                    log("检测到疑似华为启动推广，核对渠道并恢复主导航")
                    restored = recover_navigation(context, root, series.event if series else "classic",
                        capture=capture_fn, ocr=ocr_fn, sleep=sleep, report=trace, interrupted=True)
                    check()
                    if restored:
                        stats.record_restart("huawei_overlay")
                        event("huawei_return", ads=trace["huawei_closed"], starts=stats.start_operations)
                        if (errors < budget and stats.start_operations < target and len(rounds) < max_attempts
                                and not continuation and (prior is not None or not stats.start_operations)):
                            huawei_balance = prior
                            car_strategy.pop("_position_hint", None)
                            errors += 1
                            retry = True
                            log("已恢复导航，核对赛事和余额后继续剩余任务，原发车仍计入上限")
                        else:
                            status = "huawei_returned"
                    else:
                        status = "huawei_recovery_failed"
                else:
                    status = "stopped_popup_guard"
            elif status == "completed":
                errors = 0
                car_strategy.pop("_refill_skip", None)
            elif (waits < len(idle_delays) and retryable_empty(status, row)
                  and len(rounds) < max_attempts and not row["start_attempted"]
                  and not any(k in row for k in ("purchase_guard", "popup_outcome", "stop_reason"))):
                try:
                    retry = row["list_rechecked"] = wait_for_list()
                except GuardHalt as exc:
                    status = row["status"] = exc.reason
                waits += 1
            elif status in ("refill_reselect", "detail_reselect") and not row["start_attempted"]:
                errors += 1
                retry = True
            elif status == "vehicle_changed" and row.get("reselect_unreadable_card") and not row["start_attempted"]:
                errors += 1
                retry = True
                event("reselect_unreadable_card")
                check()
            elif (status == "match_rejected" and row.get("match_error") != QUEUE_EMPTY
                  and errors < budget and stats.start_operations < target
                  and len(rounds) < max_attempts):
                errors += 1
                retry = True
                delay = min(60, 5 * 2 ** min(errors - 1, 4)) if idle_recovery else 2
                if idle_recovery:
                    log(f"已确认匹配失败并返回，{delay} 秒后重试（{errors}/{budget}）")
                sleep(delay)
                check()
            elif status in {"network_error", "intro_probe_failed", "intro_navigation_failed",
                            "car_list_entry_failed", "intro_changed", "selection_failed:not_on_car_list"}:
                if len(rounds) >= max_attempts:
                    status = "attempts_exhausted"
                elif errors < budget and not row["start_attempted"]:
                    retry = recover(status, row.get("network_target"))
                    if not retry:
                        status = "stopped_popup_guard" if row.get("recovery_guard") else "recovery_failed"
        except _MPStop:
            status = row["status"] = "stopped"
        except Exception as exc:
            status = row["status"] = "stopped" if _is_stopping(context) else "runtime_error"
            import traceback
            row["error_type"] = type(exc).__name__
            row["error_frames"] = [f"{Path(f.filename).name}:{f.lineno}:{f.name}"
                                   for f in traceback.extract_tb(exc.__traceback__)[-6:]]
            event("exception", error=type(exc).__name__, frames=row["error_frames"])
        # Keep the evidence from this attempt, never request a post-stop screenshot.
        intro_failed = row.get("status") == "intro_navigation_failed"
        if (not _is_stopping(context) and observations.frame is not None
                and ("purchase_guard" in row or "event_guard" in row or intro_failed or status in ResultConnection.STOPS or status in {
                    "stopped_popup_guard", "unsafe_detail", "vehicle_changed",
                    "selection_failed:detail_popup_guard", "event_entry_changed",
                    "vehicle_unverified", "rating_changed", "fuel_changed", "account_conflict",
                    "attempts_exhausted", "settlement_timeout", "selection_failed:detail_popup_guard",
                    "selection_failed:position_obstructed",
                })):
            reason = "purchase_guard" if "purchase_guard" in row else (row["status"] if intro_failed else status)
            row["guard_frame"] = persist("guard_frame", save_guard_frame, session,
                                         row["round"], reason,
                                         purchase_frame if purchase_frame is not None else observations.frame)
        marks["returned"] = time.monotonic()
        row["elapsed_s"] = round(marks["returned"] - t0, 3)
        if row["status"] == "completed":
            row["phases_s"] = stats.record_completed_phases(marks)
            if not series:
                advance_fuel_order(car_strategy, row)
        account()
        if row["status"] == "completed" and not checkpoint("settled"):
            status = "progress_write_failed"
        if (controls and status == "completed" and row["settled"] and row["returned"]
                and row["result_confirmed"] and not row.get("purchase_guard")):
            try:
                controls.settled((row.get("recognized_track") or {}).get("canonical_key"))
                if controls.io.drive_blocked:
                    event("drive_controls_blocked", reason=controls.io.drive_blocked)
            except (GuardHalt, OSError) as exc:
                row["event_guard"] = str(exc)
                status = "操控复核记录未能保存，请检查游戏操作设置"
        if training_tape is not None:
            # Never add local training contents to v2 telemetry or the live stats.
            row["local_training"] = persist(
                "local_training", training_tape.save, context,
                live_stats_path.parent if stats_path else data_root / "debug",
                stats.session_id, series.mode if series else "classic_mp", row,
                root / "data/generated/vehicle_catalog.json")
            training_tape = None
        if not retry and status not in ("completed", "dry_run_ready", "stopped", "stopped_target_reached"):
            row["guard_detail"] = multiplayer_stop(row, status)
        persist("round", append_event, session / "rounds.jsonl", row)
        if allow_start_race:
            persist("stats", stats.save, live_stats_path)
        if retry:
            continue
        if status != "completed":
            return finish(status)
        log(f"本次完成 {display.count(stats.matches_completed)} 局，{stats.format_summary_line()}")
        if row.get("stop_reason"):
            return finish("stopped_target_reached")
        if after_race and not _is_stopping(context):
            if (diagnostics or stats.start_operations != stats.matches_completed
                    or not row["settled"] or not row["returned"] or not row["result_confirmed"]
                    or row.get("purchase_guard") or type(stats.blue_tokens_latest) is not int):
                return finish("arena_checkpoint_unverified")
            after_race(stats.blue_tokens_latest)
        if stats.matches_completed >= target:
            return finish("completed")
    return finish("attempts_exhausted")
