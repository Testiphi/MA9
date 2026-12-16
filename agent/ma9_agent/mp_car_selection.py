"""Classic car-list navigation and verified selection."""
from __future__ import annotations

import csv
from pathlib import Path
import time
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from .mp_classic_screen import (
    MP_DETAIL_TD_ON_TAP_720P,
    MP_DETAIL_BACK_TAP_720P,
    MP_OWNED_TOGGLE_TAP_720P,
    MP_BLUEPRINT_CLOSE_TAP_720P,
    MP_SAFE_SWIPE_Y_720P,
    MPDetailStatus,
    selected_league,
    read_mp_detail_status,
)
from .mp_card_screen import (
    MPCardVisual,
    _norm_car_key,
    scan_mp_viewport,
    filter_cards_left_of_divider,
    is_owned_filter_enabled_visual,
    is_blueprint_modal_open,
    _same_ordered_card,
)
from .mp_detail_match import (detail_identity, _unique_model_label, performance_gate, rolling_title,
                              exact_make_reread, clipped_make_proof, list_make_candidate, model_glyph_evidence, list_glyph_hint)
from .common_popups import classify_common_popup, is_modal_top_bar_dimmed
from .models import League
from .mp_control import cancellable_sleep, click as _tap, stopping as _is_stopping, touch_swipe
from .selection_runtime import frame_of, ocr_roi
from .vehicle_screen import LEAGUE_CENTERS
from .vehicle_selector import PageTracker, SelectionStatus, pixel_fingerprint_2x3
from .mp_car_policy import _fuel_rank


# ---------------------------------------------------------------------------
# Zero-inertia touch drag & smart 9-league selection loop
# ---------------------------------------------------------------------------

def no_inertia_swipe(
    context_or_controller: Any,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    *,
    duration_ms: int = 340,
    end_hold_ms: int = 110,
    after_s: float = 0.35,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Perform a low-inertia swipe safe inside both MaaFramework AgentServer and direct controllers.

    Use individual touch contacts on Maa controllers so Stop interrupts a drag.
    Keep direct-action support for legacy controllers without touch movement.
    """
    sleep = cancellable_sleep(context_or_controller, sleep)
    ctrl = getattr(getattr(context_or_controller, "tasker", None), "controller", None)
    if callable(getattr(ctrl, "post_touch_move", None)):
        ok = touch_swipe(context_or_controller, (x1, y1), (x2, y2), duration_ms,
                         end_hold_ms=end_hold_ms, sleep=sleep)
        if ok:
            sleep(after_s)
        return ok
    if hasattr(context_or_controller, "run_action_direct"):
        from maa.pipeline import JActionType, JSwipe

        if _is_stopping(context_or_controller):
            return False
        detail = context_or_controller.run_action_direct(
            JActionType.Swipe,
            JSwipe(
                begin=(int(x1), int(y1), 1, 1),
                end=[(int(x2), int(y2), 1, 1)],
                duration=[int(duration_ms)],
                end_hold=[int(end_hold_ms)],
            ),
        )
        ok = detail is None or bool(getattr(detail, "success", True))
        if after_s > 0:
            sleep(after_s)
        return ok

    controller = (
        context_or_controller.tasker.controller
        if hasattr(context_or_controller, "tasker")
        else context_or_controller
    )
    if _is_stopping(context_or_controller):
        return False
    ok = bool(
        controller.post_swipe(int(x1), int(y1), int(x2), int(y2), int(duration_ms))
        .wait()
        .succeeded
    )
    if after_s > 0:
        sleep(after_s)
    return ok


def _recover_from_blueprint_modal(
    context: Any,
    frame: np.ndarray,
    *,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    sleep: Callable[[float], None] = time.sleep,
) -> np.ndarray:
    """If a swipe accidentally opened the blueprint info modal, close it and recapture."""
    if is_blueprint_modal_open(frame, bgr=True):
        _tap(context, *MP_BLUEPRINT_CLOSE_TAP_720P)
        sleep(0.75)
        return capture_fn(context)
    return frame


def anchor_league_right_end(
    context: Any,
    target_league: League,
    *,
    confirm_tab: bool = False,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Jump to the high-rating right edge of ``target_league`` (supports all 9 leagues)."""
    sleep = cancellable_sleep(context, sleep)
    anchored_via_next = False

    if target_league < League.LEGEND:
        next_league = League(int(target_league) + 1)
        if not _tap(context, LEAGUE_CENTERS[int(next_league)], 106):
            return {"anchored": False, "via_next_tab": False, "league": target_league.label}
        sleep(0.9)
        frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
        if confirm_tab:
            # On a long jump the old tab can remain selected mid-animation.
            # Never use that transient viewport as page zero of a new sweep.
            for _ in range(6):
                if _is_stopping(context):
                    return {"anchored": False, "via_next_tab": False, "league": target_league.label}
                if selected_league(frame) == next_league:
                    break
                sleep(.2)
                frame = capture_fn(context)
            if selected_league(frame) != next_league:
                return {"anchored": False, "via_next_tab": False, "league": target_league.label}
        # Swipe finger left-to-right along the safe row gap to step back into target_league's highest cars
        for _ in range(4):
            if _is_stopping(context):
                return {"anchored": False, "via_next_tab": False, "league": target_league.label}
            cur = selected_league(frame)
            if cur == target_league:
                anchored_via_next = True
                break
            if cur is None:
                break
            if not no_inertia_swipe(context, 240, MP_SAFE_SWIPE_Y_720P, 1020, MP_SAFE_SWIPE_Y_720P, sleep=sleep):
                return {"anchored": False, "via_next_tab": False, "league": target_league.label}
            frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
            if selected_league(frame) == target_league:
                anchored_via_next = True
                break
        if anchored_via_next:
            return {"anchored": True, "via_next_tab": True, "league": target_league.label}
        if confirm_tab:
            return {"anchored": False, "via_next_tab": False, "league": target_league.label}

    # Fallback / LEGEND: click target tab then scroll right until viewport stabilizes
    if _is_stopping(context):
        return {"anchored": False, "via_next_tab": False, "league": target_league.label}
    _tap(context, LEAGUE_CENTERS[int(target_league)], 106)
    sleep(0.9)
    cur_frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
    if selected_league(cur_frame) is None:
        return {"anchored": False, "via_next_tab": False, "league": target_league.label}
    prev_sig = pixel_fingerprint_2x3(cur_frame, bgr=True)
    same = 0
    for _ in range(10):
        if _is_stopping(context):
            return {"anchored": False, "via_next_tab": False, "league": target_league.label}
        no_inertia_swipe(context, 1060, MP_SAFE_SWIPE_Y_720P, 220, MP_SAFE_SWIPE_Y_720P, sleep=sleep)
        cur_frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
        cur_lg = selected_league(cur_frame)
        if cur_lg is None:
            break
        if cur_lg > target_league:
            no_inertia_swipe(context, 240, MP_SAFE_SWIPE_Y_720P, 1020, MP_SAFE_SWIPE_Y_720P, sleep=sleep)
            return {"anchored": True, "via_next_tab": True, "league": target_league.label}
        cur_sig = pixel_fingerprint_2x3(cur_frame, bgr=True)
        if cur_sig == prev_sig:
            same += 1
            if same >= 2:
                break
        else:
            same = 0
            prev_sig = cur_sig
    return {"anchored": True, "via_next_tab": False, "league": target_league.label}


def stock_ranks(root: Path):
    path = root / "data/sources/国服_a9mmgj_top.csv"
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return {_norm_car_key(r["title"]): int(r["rank_base"])
                for r in csv.DictReader(fh) if r.get("rank_base", "").isdigit()}


def max_rank_catalog(root: Path):
    """Use the CN full-upgrade score, never the current star tier's slash denominator."""
    with (root / "data/sources/国服_a9mmgj_top.csv").open(encoding="utf-8-sig", newline="") as fh:
        return [(_norm_car_key(r["title"]), int(r["score"]), len(r["stars_symbol"]))
                for r in csv.DictReader(fh)]


def ensure_touchdrive_on_detail(
    context: Any,
    detail: MPDetailStatus,
    *,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
) -> MPDetailStatus:
    """If TouchDrive is explicitly OFF on the detail screen, tap ON and re-verify."""
    if detail.touchdrive_on is not False:
        return detail
    if not _tap(context, *MP_DETAIL_TD_ON_TAP_720P):
        return detail
    sleep(0.45)
    frame = capture_fn(context)
    words = ocr_fn(context, frame, (450, 580, 810, 130))
    return read_mp_detail_status(frame, words, bgr=True)


def select_mp_car_smart(
    context: Any,
    player_league: League,
    *,
    ensure_owned_filter: bool = True,
    auto_enable_td: bool = True,
    require_verified_fuel: bool = False,
    max_pages_per_league: int = 8,
    rank_catalog=None,
    selection_strategy: Mapping[str, Any] | None = None,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Select the best playable car with fuel across ``player_league`` down to BRONZE.

    Selection order per league:
      1. Optional fast reuse on the current viewport.
      2. Configured priority order, then descending current rating.
      3. Lower league fallback if allowed. Prefer >90%, then re-locate a known lower-rated car.

    Stops cleanly on the verified car detail screen (TouchDrive ON, fuel > 0,
    PLAY button confirmed, NOT Star-Up/Unlock). Never clicks Start Race.
    """
    sleep = cancellable_sleep(context, sleep)
    frame = capture_fn(context)
    if selected_league(frame) is None:
        return {
            "status": "not_on_car_list",
            "starts_race": False,
            "league": player_league.label,
            "star_up_skips": 0,
            "attempts": [],
        }

    toggled_owned = False
    if ensure_owned_filter and not is_owned_filter_enabled_visual(frame, bgr=True):
        pre_sig = pixel_fingerprint_2x3(frame, bgr=True)
        _tap(context, *MP_OWNED_TOGGLE_TAP_720P)
        toggled_owned = True
        # Wait for the game's async "Owned Only" filter refresh (which often resets
        # horizontal scroll all the way back to Bronze after ~0.8-1.5s) to settle
        # before capturing or OCRing any car cards.
        grid_changed = False
        stable_after_change = 0
        prev_sig = pre_sig
        for tick_idx in range(10):
            if _is_stopping(context):
                return {
                    "status": "stopped",
                    "starts_race": False,
                    "league": player_league.label,
                    "star_up_skips": 0,
                    "attempts": [],
                }
            sleep(0.35)
            frame = capture_fn(context)
            cur_sig = pixel_fingerprint_2x3(frame, bgr=True)
            if cur_sig != pre_sig:
                grid_changed = True
            if grid_changed:
                if cur_sig == prev_sig:
                    stable_after_change += 1
                    if stable_after_change >= 2 and is_owned_filter_enabled_visual(frame, bgr=True):
                        break
                else:
                    stable_after_change = 0
            elif tick_idx >= 3 and is_owned_filter_enabled_visual(frame, bgr=True):
                break
            prev_sig = cur_sig

    strat = dict(selection_strategy or {})
    leagues_map: Mapping[str, Sequence[str]] = strat.get("leagues") or {}
    name_aliases: Mapping[str, str] = strat.get("name_aliases") or {}
    ordered = strat.get("cross_page_priority") is True
    allow_fast_reuse = not ordered and bool(strat.get("zero_swipe_fast_reuse", True))
    allow_lower_fallback = bool(strat.get("allow_lower_league_fallback", True))

    attempts: list[dict[str, Any]] = []
    star_up_skips = 0
    glyph_hints = {}
    fallback_target = None
    fallback_pool = {}
    floors = strat.get("_stock_ranks", {})
    observations = strat.get("_observations")

    def observe(cards):
        if observations is None or not rank_catalog:
            return
        for c in cards:
            if not c.fully_visible or c.is_event_free_try or not c.vehicle_title:
                continue
            info = performance_gate(rank_catalog, c.vehicle_title, c.rating)
            model = info.get("model")
            if (not model or model != _norm_car_key(c.vehicle_title)
                    or info["reason"] not in (None, "below_rank_floor")
                    or not plausible(info)):
                continue
            observations[model] = dict(rating=c.rating, source="list", owned=None)

    def plausible(info):
        rating, maximum = info["rating"], info["max_rank"]
        base = floors.get(info["model"])
        return bool(base and base <= rating <= maximum and (rating >= 1000 or rating+1000 > maximum))


    def glyph_hint(card):
        if not card.vehicle_title or not card.rating or card.rating < 1000:
            return None
        if card.vehicle_title not in glyph_hints:
            glyph_hints[card.vehicle_title] = list_glyph_hint(card.vehicle_title, rank_catalog)
        return glyph_hints[card.vehicle_title]

    def eligible_card(card, league, page):
        # Negative prefilter only. Never authorize a race on list OCR.
        if card.fuel_status != "HAS_OIL":
            return False
        skip = strat.get("_refill_skip")
        if skip and (card.rating == skip["rating"] or
                     (skip["title"] and _norm_car_key(card.vehicle_title) == skip["title"])):
            return False
        if fallback_target and not (card.fully_visible and not card.is_event_free_try
                and card.rating == fallback_target[0]
                and _norm_car_key(card.vehicle_title) == fallback_target[1]):
            return False
        if rank_catalog and card.vehicle_title and card.rating:
            info = performance_gate(rank_catalog, card.vehicle_title, card.rating)
            if info["reason"] == "unknown_max_rank" and (hinted := glyph_hint(card)):
                info = performance_gate(rank_catalog, hinted, card.rating)
                info["list_glyph_hint"] = True
            if info["reason"] == "below_rank_floor":
                if (not ordered and page >= 0 and card.fully_visible and not card.is_event_free_try
                        and info["model"] == _norm_car_key(card.vehicle_title)
                        and plausible(info) and strat.get("allow_rank_fallback", True) is True):
                    if fallback_target:
                        return True
                    fallback_pool[(card.rating, info["model"], league)] = None
                attempts.append(dict(league=league, page=page, card=card.to_dict(),
                                     strength=dict(reason="below_rank_floor", source="list"),
                                     performance=info))
                return False
        return True

    def _try_card(
        card: MPCardVisual,
        league_label: str,
        page_idx: int,
        *,
        expected_league: League | None = None,
        expected_sig: tuple[int, ...] | None = None,
        repeated_frame: np.ndarray | None = None,
        position_probe: bool = False,
        slot_model: str | None = None,
    ) -> dict[str, Any] | str | None:
        nonlocal star_up_skips
        if _is_stopping(context):
            return "stopped"
        # Anti-stale-frame guard: verify the list hasn't shifted/reset during OCR
        if expected_league is not None or expected_sig is not None:
            fresh = capture_fn(context)
            if expected_league is not None and selected_league(fresh) != expected_league:
                return "viewport_shifted"
            if repeated_frame is not None:
                if position_probe and not clean_list(fresh, expected_league):
                    return "position_obstructed"
                if not _same_ordered_card(repeated_frame, fresh, card):
                    return "ordered_resample"
            elif expected_sig is not None and pixel_fingerprint_2x3(fresh, bgr=True) != expected_sig:
                return "ordered_resample" if ordered else "viewport_shifted"
        if not _tap(context, *card.safe_target):
            if _is_stopping(context):
                return "stopped"
            return "card_click_failed" if position_probe else "viewport_shifted"
        det_frame = frame
        det = MPDetailStatus(False, None, False, None, None, None, None, False)
        # Fast-poll while the 3D vehicle detail screen fades in (up to ~2.2s)
        quick_recheck = False
        for wait_idx in range(7):
            if _is_stopping(context):
                return "stopped"
            sleep(0.40 if wait_idx == 0 else (.14 if quick_recheck else .30))
            quick_recheck = False
            det_frame = capture_fn(context)
            if is_blueprint_modal_open(det_frame, bgr=True):
                break
            if selected_league(det_frame) is not None and wait_idx < 3:
                continue
            det_words = ocr_fn(context, det_frame, (450, 580, 810, 130))
            det = read_mp_detail_status(
                det_frame,
                det_words,
                bgr=True,
                require_verified_fuel=require_verified_fuel,
            )
            if det.playable:
                break
            if det.blocked_by_star_up_or_unlock and not str(det.blocked_reason or "").startswith("currency_guard:"):
                break
            from .button_frames import label_state
            from .mp_classic_screen import _DETAIL_PLAY_TOKENS
            if (not det.blocked_reason and det.fuel_cur and det.touchdrive_on is True
                    and (label_state(det.play_button_text, _DETAIL_PLAY_TOKENS) == "fragment"
                         or (det.play_button_lit and not det.play_button_text))):
                quick_recheck = wait_idx < 2
                continue
            if wait_idx >= 3 and (
                det.blocked_by_star_up_or_unlock
                or (det.fuel_cur is not None and det.fuel_cur == 0)
                or (det.play_button_lit and det.touchdrive_on is not None)
            ):
                break
        # The bottom crop cannot distinguish a refill dialog from an empty
        # tank. Never send Back through a dimmed dialog.
        if slot_model and (not det.playable or not det.fuel_cur):
            return "position_detail_changed"
        if not det.playable and is_modal_top_bar_dimmed(det_frame) and not is_blueprint_modal_open(det_frame):
            if _is_stopping(context):
                return "stopped"
            seen = ocr_fn(context, det_frame, (0, 0, 1280, 720))
            overlay = classify_common_popup(seen, frame=det_frame, allow_settlement=True)
            if overlay:
                return dict(status="detail_popup_guard", starts_race=False, attempts=attempts,
                            card=card.to_dict(), popup=overlay.kind.value, popup_reason=overlay.reason)
        # Keep the report schema while leaving unobserved stars unknown.
        strength = dict(lit=None, total=None, reason=None, source="current_rank")
        strong = det.playable
        performance = None
        initial_title = None
        if det.playable and rank_catalog is not None:
            for rank_read in range(3):
                if _is_stopping(context):
                    return "stopped"
                fresh = capture_fn(context)
                full_words = ocr_fn(context, fresh, (0, 0, 1280, 720))
                overlay = classify_common_popup(full_words, frame=fresh, allow_settlement=True)
                if overlay:
                    return dict(status="detail_popup_guard", starts_race=False, attempts=attempts,
                                card=card.to_dict(), popup=overlay.kind.value, popup_reason=overlay.reason)
                names, rank = detail_identity(full_words)
                title = " ".join(t for _, _, t in sorted(names))
                initial_title = _norm_car_key(title)
                performance = performance_gate(rank_catalog, title, rank)
                if performance["reason"] == "unknown_max_rank" and rank and card.rating == rank:
                    performance = performance_gate(rank_catalog, card.vehicle_title, rank)
                if performance["reason"] not in ("unknown_max_rank", "rating_unverified"):
                    break
                # No sleep after the last failed read. A complete score on both
                # surfaces permits faster resampling of a moving label only.
                if rank_read < 2:
                    sleep(.12 if rank and rank >= 1000 and rank == card.rating else .2)
            if fallback_target:
                if (performance["reason"] == "below_rank_floor" and
                        (rank, initial_title, league_label) == fallback_target and
                        performance["model"] == initial_title and plausible(performance)):
                    performance.update(reason=None, rank_fallback=True, preferred_min=performance["min_rank"],
                                       min_rank=floors[initial_title])
                else:
                    strong = False
                    strength = dict(strength, reason="fallback_identity_conflict")
            if performance["reason"]:
                strong = False
                strength = dict(strength, reason=performance["reason"])
        if slot_model:
            # Never use a list guess or a suffix match as the detail identity.
            if (not strong or not performance or initial_title != slot_model
                    or performance.get("model") != slot_model or performance.get("rating") != card.rating):
                return "position_detail_changed"
            sleep(.24)
            if _is_stopping(context):
                return "stopped"
            checked = capture_fn(context)
            lines = ocr_fn(context, checked, (0, 0, 1280, 720))
            names, rank = detail_identity(lines)
            if (classify_common_popup(lines, frame=checked, allow_settlement=False)
                    or rank != card.rating or _norm_car_key(" ".join(t for _, _, t in sorted(names))) != slot_model):
                return "position_detail_changed"
        if det.playable and strong and auto_enable_td and det.touchdrive_on is False:
            det = ensure_touchdrive_on_detail(
                context,
                det,
                capture_fn=capture_fn,
                ocr_fn=ocr_fn,
                sleep=sleep,
            )
        attempts.append(
            {
                "league": league_label,
                "page": page_idx,
                "card": card.to_dict(),
                "detail": det.to_dict(),
                "strength": strength,
                "initial_detail_title": initial_title,
                "performance": performance,
            }
        )
        if det.playable and strong:
            selected = {
                "status": "selected_ready",
                "initial_detail_title": initial_title,
                "starts_race": False,
                "league": league_label,
                "page": page_idx,
                "card": card.to_dict(),
                "detail": det.to_dict(),
                "strength": strength,
                "performance": performance,
                "star_up_skips": star_up_skips,
                "attempts": attempts,
            }
            if performance and initial_title != _norm_car_key(card.vehicle_title):
                seed = []
                rolling_title(full_words, selected, rank_catalog, seed)
                if seed:
                    selected["_title_seed"] = seed
                if clipped_make_proof(full_words, selected, rank_catalog):
                    selected["_edge_seed"] = True
                if exact_make_reread(full_words, selected, rank_catalog):
                    selected["_make_seed"] = True
                if model_glyph_evidence(full_words, selected, rank_catalog):
                    selected["_model_seed"] = True
            return selected
        if det.blocked_by_star_up_or_unlock:
            star_up_skips += 1
        # Return to car list and poll until car-list league bar is settled (avoid swallowed taps)
        if is_blueprint_modal_open(det_frame, bgr=True):
            if not _tap(context, *MP_BLUEPRINT_CLOSE_TAP_720P):
                return "stopped" if _is_stopping(context) else "viewport_shifted"
            for _ in range(6):
                if _is_stopping(context):
                    return "stopped"
                sleep(0.30)
                if selected_league(capture_fn(context)) is not None:
                    sleep(0.20)
                    break
        elif selected_league(det_frame) is None:
            if not _tap(context, *MP_DETAIL_BACK_TAP_720P):
                return "stopped" if _is_stopping(context) else "viewport_shifted"
            for _ in range(6):
                if _is_stopping(context):
                    return "stopped"
                sleep(0.30)
                if selected_league(capture_fn(context)) is not None:
                    sleep(0.20)
                    break
        return None

    hint = strat.get("_position_hint")
    # 0. Fast 0-swipe check on current viewport when already inside player_league
    #    (skip right after toggling "Owned Only" because the filter often resets scroll)
    if allow_fast_reuse and not toggled_owned and selected_league(frame) == player_league:
        prio_list = list(leagues_map.get(player_league.label, ()))
        sig0 = pixel_fingerprint_2x3(frame, bgr=True)
        words0 = ocr_fn(context, frame, (0, 190, 1280, 480))
        vp0 = scan_mp_viewport(
            frame,
            ocr_words=words0,
            league_priorities=prio_list,
            name_aliases=name_aliases,
            bgr=True,
        )
        cards0 = filter_cards_left_of_divider(vp0["cards"], vp0["dividers"])
        observe(cards0)
        fast_candidates = sorted(
            (c for c in cards0 if eligible_card(c, player_league.label, -1)),
            key=lambda c: _fuel_rank(c, strat, player_league.label),
            reverse=True,
        )
        for card in fast_candidates:
            res = _try_card(
                card,
                player_league.label,
                -1,
                expected_league=player_league,
                expected_sig=sig0,
            )
            if res == "stopped":
                return {
                    "status": "stopped",
                    "starts_race": False,
                    "league": player_league.label,
                    "star_up_skips": star_up_skips,
                    "attempts": attempts,
                }
            if res == "viewport_shifted":
                break
            if isinstance(res, dict):
                perf = res.get("performance") or {}
                if (hint and hint["league"] == player_league.label and is_owned_filter_enabled_visual(frame)
                        and perf.get("model") == hint["model"] and perf.get("rating") == hint["rating"]):
                    res["position_probe"] = dict(page=hint["page"], swipes=0, hit="current")
                    res["owned_anchor"] = True
                return res

    search_log = []

    def clean_list(image, expected=None):
        return (not _is_stopping(context) and selected_league(image) == (player_league if expected is None else expected)
                and is_owned_filter_enabled_visual(image) and not is_modal_top_bar_dimmed(image)
                and not is_blueprint_modal_open(image, bgr=True))

    def locate_previous(hint, priorities, trace):
        # The current viewport may have survived settlement. Otherwise establish
        # the same right edge as the original search before counting drags.
        for stage in ("current", "offset", "settled"):
            current = stage == "current"
            if current and (not ordered or not strat.get("zero_swipe_fast_reuse", True)
                            or toggled_owned or not clean_list(frame)):
                continue
            if _is_stopping(context):
                return "stopped"
            if stage == "offset":
                before = capture_fn(context)
                if (selected_league(before) is None or is_modal_top_bar_dimmed(before)
                        or is_blueprint_modal_open(before, bgr=True)):
                    return "position_obstructed"
                anchor = anchor_league_right_end(context, player_league, capture_fn=capture_fn,
                                                 sleep=sleep, confirm_tab=True)
                if not anchor.get("anchored") or not anchor.get("via_next_tab"):
                    return None
                for _ in range(hint["page"]):
                    if _is_stopping(context):
                        return "stopped"
                    if not clean_list(capture_fn(context)):
                        return None
                    if not no_inertia_swipe(context, 240, MP_SAFE_SWIPE_Y_720P, 1020,
                                            MP_SAFE_SWIPE_Y_720P, sleep=sleep):
                        return "stopped" if _is_stopping(context) else "ordered_swipe_failed"
                    trace["swipes"] += 1
            if stage == "settled":
                # The first list OCR may see labels before the card borders
                # have settled. Re-read this viewport once without more input.
                sleep(.25)
                if _is_stopping(context):
                    return "stopped"
            fresh = capture_fn(context)
            if not clean_list(fresh):
                return None
            words = ocr_fn(context, fresh, (0, 190, 1280, 480))
            if _is_stopping(context):
                return "stopped"
            view = scan_mp_viewport(fresh, ocr_words=words, league_priorities=priorities,
                                    name_aliases=name_aliases, bgr=True)
            cards = view["cards"]
            if current:
                cards = filter_cards_left_of_divider(cards, view["dividers"])
            matches = [c for c in cards if c.fully_visible and c.rating in (None, hint["rating"])
                       and (performance_gate(rank_catalog, c.vehicle_title, c.rating).get("model") == hint["model"]
                            or _unique_model_label(c.vehicle_title, hint["model"], rank_catalog)
                            or (c.rating == hint["rating"] and c.rating is not None
                                and (list_make_candidate(c.vehicle_title, hint["model"], rank_catalog)
                                     or glyph_hint(c) == hint["model"])))]
            sample = dict(stage=stage, cards=len(cards), matches=len(matches))
            trace.setdefault("samples", []).append(sample)
            if len(matches) != 1:
                if not matches:
                    continue
                return None
            car = matches[0]
            sample.update(fuel=car.fuel_status, trial=car.is_event_free_try, priority=car.priority_index)
            if (car.is_event_free_try or car.fuel_status != "HAS_OIL"
                    or (ordered and car.priority_index != 0)
                    or any(c.priority_index is not None and c.fuel_status == "HAS_OIL"
                           and (car.priority_index is None or c.priority_index < car.priority_index) for c in cards)):
                return None
            result = _try_card(car, player_league.label, hint["page"],
                               expected_league=player_league, repeated_frame=fresh, position_probe=True)
            if result == "ordered_resample":
                sample["unstable"] = True
                if not current:
                    continue
                return None
            if result == "viewport_shifted":
                return None
            if isinstance(result, dict) and result["status"] == "selected_ready":
                perf = result["performance"]
                if perf["model"] != hint["model"] or perf["rating"] != hint["rating"]:
                    return "position_detail_changed"
                trace["hit"] = "current" if current else "offset"
                result["owned_anchor"] = True
            return result
        return None

    position = {}
    if (hint and rank_catalog and ensure_owned_filter and hint["league"] == player_league.label
            and 0 < hint["page"] < max_pages_per_league and is_owned_filter_enabled_visual(frame)):
        trace = dict(page=hint["page"], swipes=0, hit="miss")
        position["position_probe"] = trace
        previous = locate_previous(hint, leagues_map.get(player_league.label, ()), trace)
        if isinstance(previous, dict):
            return {**previous, **position}
        if previous or _is_stopping(context):
            return dict(status=previous or "stopped", starts_race=False, attempts=attempts, **position)
        # Do not anchor over an overlay after a failed probe.
        probe = capture_fn(context)
        if (selected_league(probe) is None or not is_owned_filter_enabled_visual(probe)
                or is_modal_top_bar_dimmed(probe)
                or is_blueprint_modal_open(probe, bgr=True)):
            return dict(status="position_obstructed", starts_race=False, attempts=attempts, **position)

    def numbered_search(target, priorities):
        from .car_slots import classic_card, classic_target, displacement
        hints = strat.get("_car_slots") or {}
        mapping = hints.get(target.label) or (hints.get("current") if target == player_league else None)
        hint = classic_target(mapping, rank_catalog, priorities, name_aliases, ordered)
        if not hint or not ensure_owned_filter:
            return None
        model, number = hint
        if any(a.get("initial_detail_title") == model for a in attempts):
            return None
        before = capture_fn(context)
        if (selected_league(before) is None or not clean_list(before, selected_league(before))
                or classify_common_popup(ocr_fn(context, before, (0, 0, 1280, 720)),
                                         frame=before, allow_settlement=False)):
            return "position_obstructed"
        if not _tap(context, LEAGUE_CENTERS[int(target)], 106):
            return "stopped" if _is_stopping(context) else "card_click_failed"
        sleep(1.15)
        offset = 0
        goal = 210 + 463*((number-1)//2)
        prior = None
        for page in range(max_pages_per_league*2):
            current = capture_fn(context)
            if not clean_list(current, target):
                return "position_obstructed"
            words = ocr_fn(context, current, (0, 0, 1280, 720))
            if classify_common_popup(words, frame=current, allow_settlement=False):
                return "position_obstructed"
            view = scan_mp_viewport(current, ocr_words=words, league_priorities=priorities,
                                    name_aliases=name_aliases, bgr=True)
            if prior is None:
                # Only an aligned leading divider is a valid origin. A
                # missing column or a late league switch cannot shift the index.
                if (not any(c.fully_visible and abs(c.box[0]-210) <= 7 for c in view["cards"])
                        or any((current[y:b, 97:181].max(axis=2) < 130).mean() < .94
                               for y, b in ((231, 359), (470, 645)))):
                    return None
            else:
                delta = displacement(prior, current)
                if not delta or delta < 35:
                    return None
                offset += delta
            if any(330 <= d <= goal-offset+450 for d in view["dividers"]):
                return None
            if goal-offset <= 819:
                card = classic_card(view, number, offset)
                if not card or not eligible_card(card, target.label, -1):
                    return None
                known = performance_gate(rank_catalog, card.vehicle_title, card.rating).get("model")
                if (known and known != model) or performance_gate(rank_catalog, model, card.rating)["reason"]:
                    return None
                result = _try_card(card, target.label, page, expected_league=target, repeated_frame=current,
                                   position_probe=True, slot_model=model)
                if isinstance(result, dict):
                    result["car_slot"] = dict(ordinal=number, model=model)
                return "ordered_viewport_changed" if result == "ordered_resample" else result
            prior = current.copy()
            if not no_inertia_swipe(context, 944, MP_SAFE_SWIPE_Y_720P, 481, MP_SAFE_SWIPE_Y_720P,
                                    end_hold_ms=240, sleep=sleep):
                return "stopped" if _is_stopping(context) else "ordered_swipe_failed"
        return None

    def ordered_search(target, priorities):
        # Track priority indices, never coordinates. A new pass anchors and
        # re-reads the list before trying a previously observed candidate.
        rejected = set()
        best = None
        for sweep in range(min(len(priorities) + 1, 5)):
            if _is_stopping(context):
                return "stopped"
            anchor = anchor_league_right_end(context, target, capture_fn=capture_fn, sleep=sleep, confirm_tab=True)
            if anchor.get("anchored") is False:
                return "stopped" if _is_stopping(context) else "ordered_anchor_unconfirmed"
            tracker = PageTracker(repeat_limit=2)
            seen = set()
            restart_after_detail = False
            for page in range(max_pages_per_league):
                if _is_stopping(context):
                    return "stopped"
                fresh = capture_fn(context)
                if selected_league(fresh) != target:
                    break
                sig = pixel_fingerprint_2x3(fresh, bgr=True)
                words = ocr_fn(context, fresh, (0, 190, 1280, 480))
                if _is_stopping(context):
                    return "stopped"
                vp = scan_mp_viewport(fresh, ocr_words=words, league_priorities=priorities,
                                      name_aliases=name_aliases, bgr=True)
                cards = vp["cards"]
                if page == 0 and anchor.get("via_next_tab"):
                    cards = filter_cards_left_of_divider(cards, vp["dividers"])
                candidates = sorted((c for c in cards if eligible_card(c, target.label, page)
                                     and c.priority_index is not None and c.priority_index not in rejected),
                                    key=lambda c: c.rank_sort_key(), reverse=True)
                seen.update(c.priority_index for c in candidates)
                search_log.append(dict(league=target.label, sweep=sweep, page=page,
                                       priorities=[c.priority_index for c in candidates]))
                for car in candidates:
                    idx = car.priority_index
                    if idx in rejected:
                        continue
                    first = next((i for i in range(len(priorities)) if i not in rejected), None)
                    if idx != first and (best is None or idx > best):
                        break
                    result = _try_card(car, target.label, page, expected_league=target, expected_sig=sig)
                    # A six-pixel fingerprint may change during card animation.
                    # Re-read the same candidate before any input. A submitted
                    # click, failed click or league change must never retry.
                    for retry in range(2):
                        if result != "ordered_resample":
                            break
                        search_log[-1]["resamples"] = retry + 1
                        sleep(.22)
                        if _is_stopping(context):
                            return "stopped"
                        updated = capture_fn(context)
                        if selected_league(updated) != target:
                            return "ordered_viewport_changed"
                        new_words = ocr_fn(context, updated, (0, 190, 1280, 480))
                        if _is_stopping(context):
                            return "stopped"
                        new_view = scan_mp_viewport(updated, ocr_words=new_words, league_priorities=priorities,
                                                    name_aliases=name_aliases, bgr=True)
                        visible = new_view["cards"]
                        if page == 0 and anchor.get("via_next_tab"):
                            visible = filter_cards_left_of_divider(visible, new_view["dividers"])
                        matches = [c for c in visible if c.priority_index == idx]
                        if (len(matches) != 1 or not _norm_car_key(car.vehicle_title)
                                or _norm_car_key(matches[0].vehicle_title) != _norm_car_key(car.vehicle_title)
                                or matches[0].rating != car.rating or not eligible_card(matches[0], target.label, page)):
                            return "ordered_viewport_changed"
                        result = _try_card(matches[0], target.label, page,
                                           expected_league=target, repeated_frame=updated)
                    if result == "ordered_resample":
                        return "ordered_viewport_changed"
                    if result == "viewport_shifted":
                        return "ordered_viewport_changed"
                    if result is not None:
                        if isinstance(result, dict):
                            result["owned_anchor"] = bool(anchor.get("via_next_tab") and
                                                          is_owned_filter_enabled_visual(fresh))
                        return result
                    rejected.add(idx)
                    best = None
                    # A detail rejection can recenter the list. Drop every
                    # coordinate, keep only rejected indices and re-anchor.
                    if _is_stopping(context):
                        return "stopped"
                    if selected_league(capture_fn(context)) != target:
                        return "ordered_viewport_changed"
                    restart_after_detail = True
                    search_log[-1]["rejected_index"] = idx
                    break
                if restart_after_detail:
                    break
                if tracker.observe((), frame=fresh, bgr=True) in (
                        SelectionStatus.PAGE_STALLED, SelectionStatus.PAGE_REVISITED):
                    break
                if page + 1 < max_pages_per_league:
                    before = capture_fn(context)
                    if selected_league(before) != target:
                        return "ordered_viewport_changed"
                    if not no_inertia_swipe(context, 240, MP_SAFE_SWIPE_Y_720P, 1020,
                                            MP_SAFE_SWIPE_Y_720P, sleep=sleep):
                        return "stopped" if _is_stopping(context) else "ordered_swipe_failed"
            if restart_after_detail:
                if len(rejected) == len(priorities):
                    return None
                continue
            remaining = seen - rejected
            if best is not None and best not in remaining:
                return "ordered_relocation_failed"
            if not remaining:
                return None
            best = min(remaining)
        return "ordered_search_limit"

    min_rank = 0 if allow_lower_fallback else int(player_league)
    def passes():
        for rank_idx in range(int(player_league), min_rank - 1, -1):
            yield League(rank_idx), None
        # Re-anchor and re-read. Never use old coordinates or another session's ownership.
        for candidate in sorted(fallback_pool, key=lambda key: -key[0])[:3]:
            yield League.from_label(candidate[2]), candidate

    for target_league, fallback_target in passes():
        if _is_stopping(context):
            return {
                "status": "stopped",
                "starts_race": False,
                "league": player_league.label,
                "star_up_skips": star_up_skips,
                "attempts": attempts,
            }
        prio_list = list(leagues_map.get(target_league.label, ()))
        if ordered:
            if not prio_list:
                continue
            chosen = ordered_search(target_league, prio_list)
            if chosen is None and strat.get("_car_slots"):
                chosen = numbered_search(target_league, prio_list)
            if isinstance(chosen, dict):
                return {**chosen, "ordered_search": search_log, **position}
            if chosen is not None:
                return dict(status=chosen, starts_race=False, league=target_league.label,
                            star_up_skips=star_up_skips, attempts=attempts, ordered_search=search_log)
            if selected_league(capture_fn(context)) is None:
                return dict(status="not_on_car_list", starts_race=False, league=target_league.label,
                            star_up_skips=star_up_skips, attempts=attempts, ordered_search=search_log)
            continue
        anchor = anchor_league_right_end(context, target_league, capture_fn=capture_fn, sleep=sleep)
        tracker = PageTracker(repeat_limit=2)

        for page in range(max_pages_per_league):
            if _is_stopping(context):
                return {
                    "status": "stopped",
                    "starts_race": False,
                    "league": player_league.label,
                    "star_up_skips": star_up_skips,
                    "attempts": attempts,
                }
            frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
            cur_lg = selected_league(frame)
            if cur_lg != target_league:
                break
            page_sig = pixel_fingerprint_2x3(frame, bgr=True)
            words = ocr_fn(context, frame, (0, 190, 1280, 480))
            vp = scan_mp_viewport(
                frame,
                ocr_words=words,
                league_priorities=prio_list,
                name_aliases=name_aliases,
                bgr=True,
            )
            cards: list[MPCardVisual] = vp["cards"]
            if page == 0 and anchor.get("via_next_tab"):
                cards = filter_cards_left_of_divider(cards, vp["dividers"])

            observe(cards)
            oil_cards = sorted(
                (c for c in cards if eligible_card(c, target_league.label, page)),
                key=lambda c: _fuel_rank(c, strat, target_league.label),
                reverse=True,
            )

            for card in oil_cards:
                res = _try_card(
                    card,
                    target_league.label,
                    page,
                    expected_league=cur_lg,
                    expected_sig=page_sig,
                )
                if res == "stopped":
                    return {
                        "status": "stopped",
                        "starts_race": False,
                        "league": player_league.label,
                        "star_up_skips": star_up_skips,
                        "attempts": attempts,
                    }
                if res == "viewport_shifted":
                    break
                if isinstance(res, dict):
                    return {**res, **position, "owned_anchor": bool(anchor.get("via_next_tab")
                            and is_owned_filter_enabled_visual(frame))}

            stall = tracker.observe((), frame=frame, bgr=True)
            if stall in (SelectionStatus.PAGE_STALLED, SelectionStatus.PAGE_REVISITED):
                break
            # Swipe finger left-to-right along safe gap to scan lower-rating cars toward the left
            no_inertia_swipe(context, 240, MP_SAFE_SWIPE_Y_720P, 1020, MP_SAFE_SWIPE_Y_720P, sleep=sleep)

        if fallback_target is None and strat.get("_car_slots"):
            chosen = numbered_search(target_league, prio_list)
            if isinstance(chosen, dict):
                return {**chosen, **position}
            if chosen is not None:
                return dict(status=chosen, starts_race=False, league=target_league.label,
                            star_up_skips=star_up_skips, attempts=attempts)

    return {
        "status": "no_playable_car_found",
        "ordered_search": search_log,
        "starts_race": False,
        "league": player_league.label,
        "star_up_skips": star_up_skips,
        "attempts": attempts,
    }
