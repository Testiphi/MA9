"""Classic car-list navigation and verified selection."""
from __future__ import annotations

import csv
from pathlib import Path
import time
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from . import ocr_regions
from .viewport import full_frame_roi, layout_of_frame
from .mp_classic_screen import (
    MP_DETAIL_TD_ON_TAP_720P,
    MP_DETAIL_BACK_TAP_720P,
    MP_BLUEPRINT_CLOSE_TAP_720P,
    MP_SAFE_SWIPE_Y_720P,
    MPDetailStatus,
    selected_league,
    read_mp_detail_status, detail_fuel_rows,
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
from .mp_detail_match import (detail_identity, detail_score_field, position_title, _unique_model_label, performance_gate, rolling_title,
                              exact_make_reread, clipped_make_proof, list_make_candidate, model_glyph_evidence, list_glyph_hint)
from .common_popups import classify_common_popup, is_modal_top_bar_dimmed
from .models import League
from .mp_control import cancellable_sleep, click as _tap, stopping as _is_stopping, touch_swipe
from .selection_runtime import _context_layout, frame_of, ocr_roi
from .vehicle_screen import LEAGUE_CENTERS
from .vehicle_selector import PageTracker, SelectionStatus, pixel_fingerprint_2x3
from .mp_car_policy import _fuel_rank


def _same_weak_detail(frame, rows, model, rating, fuel):
    """Evidence for Back only. None permits a static reread, never input."""
    from .gauntlet_guard import Halt, Sample, require_clear
    from .mp_classic_screen import (_DETAIL_FORBIDDEN_ACTION_TOKENS, _DETAIL_PLAY_TOKENS,
                                    MP_DETAIL_PLAY_BTN_ROI_720P)
    from .mp_event_screen import _back_arrow
    from .screen_evidence import Evidence

    try:
        require_clear(Sample(frame, rows, None, None))
    except Halt:
        return False
    text = Evidence.read(rows).all_text.upper()
    if any(token in text for token in _DETAIL_FORBIDDEN_ACTION_TOKENS):
        return False
    if (not _back_arrow(frame) or selected_league(frame) is not None
            or is_modal_top_bar_dimmed(frame) or is_blueprint_modal_open(frame)
            or position_title(rows) != model or detail_identity(rows)[1] != rating):
        return False
    detail = read_mp_detail_status(frame, rows, bgr=True, require_verified_fuel=True)
    if not fuel or detail.fuel_cur != fuel:
        return False
    if detail.playable:
        return True
    # During the green button's pale pulse, the normal lit detector rejects
    # it. Only postpone Back on an otherwise complete, unchanged vehicle page.
    if (not detail.play_button_lit and not detail.blocked_by_star_up_or_unlock
            and not detail.blocked_reason and detail.touchdrive_on is not None
            and detail.play_button_text in _DETAIL_PLAY_TOKENS):
        x, y, w, h = layout_of_frame(frame).roi_xywh_to_canvas(
            MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
        b, g, r = frame[y:y+h,x:x+w].transpose(2,0,1)
        if ((b>=96)&(b<=165)&(g>=245)&(r>=205)&(r<=238)).mean()>.80:
            return None
    return False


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


def _grid_motion(frame_a: np.ndarray | None, frame_b: np.ndarray | None) -> float:
    """Mean absolute pixel delta inside the car-grid area (cross-aspect via layout)."""
    if frame_a is None or frame_b is None or frame_a.shape != frame_b.shape or frame_a.ndim != 3:
        return 255.0
    layout = layout_of_frame(frame_a)
    x0, y0, x1, y1 = layout.bounds_ltrb_to_canvas((0, 180, 1280, 680), "stretch", v_anchor="center")
    patch_a = frame_a[y0:y1, x0:x1]
    patch_b = frame_b[y0:y1, x0:x1]
    if not patch_a.size:
        return 0.0
    return float(np.abs(patch_a.astype(np.int16) - patch_b.astype(np.int16)).mean())


def _wait_list_settled(
    context: Any,
    capture_fn: Callable[[Any], np.ndarray],
    sleep: Callable[[float], None],
    *,
    appear_polls: int = 8,
    settle_polls: int = 10,
    motion_threshold: float = 2.5,
) -> np.ndarray | None:
    """Wait for the car list to reappear after detail Back and finish its auto-jump scroll.

    Exiting a vehicle detail screen triggers an ~0.8-1.0s auto-centering scroll
    after ``selected_league`` first becomes visible. Require 2 consecutive
    stationary frames before re-reading or swiping so input never collides with
    the game's own auto-jump.
    """
    prev: np.ndarray | None = None
    prev_lg: League | None = None
    for _ in range(appear_polls):
        if _is_stopping(context):
            return None
        sleep(0.30)
        cur = capture_fn(context)
        lg = selected_league(cur)
        if lg is not None:
            prev, prev_lg = cur, lg
            break
    if prev is None:
        return None
    stable = 0
    for _ in range(settle_polls):
        if _is_stopping(context):
            return None
        sleep(0.20)
        nxt = capture_fn(context)
        nxt_lg = selected_league(nxt)
        if nxt_lg is None:
            stable = 0
            prev, prev_lg = nxt, None
            continue
        if nxt_lg == prev_lg and _grid_motion(prev, nxt) < motion_threshold:
            stable += 1
            if stable >= 2:
                return nxt
        else:
            stable = 0
        prev, prev_lg = nxt, nxt_lg
    return prev


def _recover_from_blueprint_modal(
    context: Any,
    frame: np.ndarray,
    *,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    sleep: Callable[[float], None] = time.sleep,
) -> np.ndarray:
    """If a swipe accidentally opened the blueprint info modal, close it and recapture."""
    if is_blueprint_modal_open(frame, bgr=True):
        _tap(context, *layout_of_frame(frame).point_to_canvas(MP_BLUEPRINT_CLOSE_TAP_720P, "center", v_anchor="center"))
        sleep(0.75)
        return capture_fn(context)
    return frame


def _league_tab(context, tier):
    return _context_layout(context).point_to_canvas((LEAGUE_CENTERS[int(tier)], 106), "center", v_anchor="top")


def _grid_swipe(context, sleep, *, toward_end=False):
    layout = _context_layout(context)
    start, end = (layout.point_to_canvas((x, MP_SAFE_SWIPE_Y_720P), "center", v_anchor="center")
                  for x in ((1060, 220) if toward_end else (240, 1020)))
    return no_inertia_swipe(context, *start, *end, sleep=sleep)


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
        if not _tap(context, *_league_tab(context, next_league)):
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
            if not _grid_swipe(context, sleep):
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
    _tap(context, *_league_tab(context, target_league))
    sleep(0.9)
    cur_frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
    if selected_league(cur_frame) is None:
        return {"anchored": False, "via_next_tab": False, "league": target_league.label}
    prev_sig = pixel_fingerprint_2x3(cur_frame, bgr=True)
    same = 0
    for _ in range(10):
        if _is_stopping(context):
            return {"anchored": False, "via_next_tab": False, "league": target_league.label}
        _grid_swipe(context, sleep, toward_end=True)
        cur_frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
        cur_lg = selected_league(cur_frame)
        if cur_lg is None:
            break
        if cur_lg > target_league:
            _grid_swipe(context, sleep)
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


def _cn_rank_catalog_path(root: Path) -> Path:
    """Resolve CN rank CSV from either the desktop repo filename or the pure-ASCII Android asset alias."""
    primary = root / "data/sources/国服_a9mmgj_top.csv"
    if primary.is_file():
        return primary
    ascii_alias = root / "data/sources/cn_max_rank_catalog.csv"
    return ascii_alias if ascii_alias.is_file() else primary


def stock_ranks(root: Path):
    path = _cn_rank_catalog_path(root)
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return {_norm_car_key(r["title"]): int(r["rank_base"])
                for r in csv.DictReader(fh) if r.get("rank_base", "").isdigit()}


def max_rank_catalog(root: Path):
    """Use the CN full-upgrade score, never the current star tier's slash denominator."""
    with _cn_rank_catalog_path(root).open(encoding="utf-8-sig", newline="") as fh:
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
    if not _tap(context, *_context_layout(context).point_to_canvas(MP_DETAIL_TD_ON_TAP_720P, "right", v_anchor="bottom")):
        return detail
    sleep(0.45)
    frame = capture_fn(context)
    words = ocr_fn(context, frame, ocr_regions.on_frame(frame, ocr_regions.DETAIL))
    fuel = detail_fuel_rows(frame, words, lambda roi: ocr_fn(context, frame, roi))
    return read_mp_detail_status(frame, [*words, *fuel], require_verified_fuel=True)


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

    from .mp_slot_search import SlotBlocked, SlotNavigator

    toggled_owned = False
    slot_nav = None
    strat = dict(selection_strategy or {})
    if ensure_owned_filter and not is_owned_filter_enabled_visual(frame, bgr=True):
        slot_nav = SlotNavigator(context, capture_fn, ocr_fn, sleep,
                                 strat.setdefault("_slot_layouts", {}), max_pages_per_league)
        try:
            frame = slot_nav.enable_owned(frame)
        except SlotBlocked as exc:
            return dict(status=str(exc), starts_race=False, league=player_league.label,
                        star_up_skips=0, attempts=[])
        toggled_owned = True

    leagues_map: Mapping[str, Sequence[str]] = strat.get("leagues") or {}
    name_aliases: Mapping[str, str] = strat.get("name_aliases") or {}
    ordered = strat.get("cross_page_priority") is True
    from .car_slots import SlotOrder, stationary_with_wallet
    slot_map = strat.get("_car_slots") or {}
    manual = slot_map.get(player_league.label) or slot_map.get("current")
    direct = isinstance(manual, SlotOrder)
    allow_fast_reuse = not direct and not ordered and bool(strat.get("zero_swipe_fast_reuse", True))
    allow_lower_fallback = bool(strat.get("allow_lower_league_fallback", True))

    attempts: list[dict[str, Any]] = []
    star_up_skips = 0
    glyph_hints = {}
    fallback_target = None
    fallback_pool = {}
    floors = strat.get("_stock_ranks", {})
    observations = strat.get("_observations")
    card_counts = dict(
        pages=0,
        complete=0,
        fuel_known=0,
        has_oil=0,
        no_oil=0,
        fuel_unknown=0,
        below_floor=0,
        uncertain_detail=0,
        locked_or_star_up=0,
    )

    def read_cards(image, **kwargs):
        from .mp_card_screen import recheck_gold_card_rating
        from .selection_runtime import read_ocr_region

        def line(pixels, roi, model):
            return read_ocr_region(context, pixels, roi, only_rec=True, model=model)

        page = scan_mp_viewport(image, **kwargs)
        if rank_catalog:
            page["cards"] = [recheck_gold_card_rating(image, card, rank_catalog, line)
                             for card in page["cards"]]
        return page

    def count_cards(cards):
        card_counts["pages"] += 1
        for card in cards:
            if card.fully_visible:
                card_counts["complete"] += 1
                if card.fuel_status == "HAS_OIL":
                    card_counts["fuel_known"] += 1
                    card_counts["has_oil"] += 1
                elif card.fuel_status == "NO_OIL":
                    card_counts["fuel_known"] += 1
                    card_counts["no_oil"] += 1
                else:
                    card_counts["fuel_unknown"] += 1

    def observe(cards):
        count_cards(cards)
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
        # A cropped neighbour can borrow a visible car's name or fuel.
        if not card.fully_visible or card.fuel_status != "HAS_OIL":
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
                card_counts["below_floor"] += 1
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
        list_sample = None
        # Anti-stale-frame guard: verify the list hasn't shifted/reset during OCR
        if expected_league is not None or expected_sig is not None:
            fresh = capture_fn(context)
            if expected_league is not None and selected_league(fresh) != expected_league:
                return "viewport_shifted"
            if repeated_frame is not None:
                if position_probe and not clean_list(fresh, expected_league):
                    return "position_obstructed"
                if slot_model and not stationary_with_wallet(repeated_frame, fresh):
                    return "position_obstructed"
                if not _same_ordered_card(repeated_frame, fresh, card):
                    return "ordered_resample"
            elif expected_sig is not None and pixel_fingerprint_2x3(fresh, bgr=True) != expected_sig:
                return "ordered_resample" if ordered else "viewport_shifted"
            list_sample = fresh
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
            det_words = ocr_fn(context, det_frame, ocr_regions.on_frame(det_frame, ocr_regions.DETAIL))
            det = read_mp_detail_status(
                det_frame,
                det_words,
                bgr=True,
                require_verified_fuel=require_verified_fuel,
            )
            if det.fuel_cur is None and not det.blocked_reason:
                fuel = detail_fuel_rows(det_frame, det_words, lambda roi: ocr_fn(context, det_frame, roi), detail=det)
                if fuel:
                    det = read_mp_detail_status(det_frame, [*det_words, *fuel], require_verified_fuel=True)
            if det.playable:
                break
            if det.blocked_by_star_up_or_unlock and not str(det.blocked_reason or "").startswith("currency_guard:"):
                break
            from .mp_classic_screen import detail_label_state
            if (not det.blocked_reason and det.fuel_cur and det.touchdrive_on is True
                    and (detail_label_state(det_frame, det_words, det.play_button_text) == "fragment"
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
            seen = ocr_fn(context, det_frame, full_frame_roi(det_frame))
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
            pending_cap = None
            for rank_read in range(3):
                if _is_stopping(context):
                    return "stopped"
                fresh = capture_fn(context)
                full_words = ocr_fn(context, fresh, full_frame_roi(fresh))
                overlay = classify_common_popup(full_words, frame=fresh, allow_settlement=True)
                if overlay:
                    return dict(status="detail_popup_guard", starts_race=False, attempts=attempts,
                                card=card.to_dict(), popup=overlay.kind.value, popup_reason=overlay.reason)
                names, rank = detail_identity(full_words, frame=fresh)
                title = position_title(full_words) if slot_model else " ".join(t for _, _, t in sorted(names))
                initial_title = _norm_car_key(title)
                performance = performance_gate(rank_catalog, title, rank)
                # The animated score can initially show only the cap. Never infer
                # the current value from the card or accept a conflicting fraction.
                if (rank_read == 0 and not slot_model and card.rating and rank and card.rating < rank
                        and not performance["reason"] and rank == performance.get("max_rank")
                        and initial_title == performance["model"]
                        and detail_score_field(fresh, full_words) == (rank,)):
                    pending_cap = (initial_title, rank)
                    sleep(.2)
                    continue
                if pending_cap:
                    if (initial_title != pending_cap[0] or rank != card.rating
                            or detail_score_field(fresh, full_words) != (card.rating, pending_cap[1])
                            or performance.get("model") != initial_title):
                        return dict(status="position_detail_changed", starts_race=False, attempts=attempts,
                                    card=card.to_dict(), league=league_label)
                    if rank_read < 2:
                        sleep(.16)
                        continue
                    performance["cap_rechecked"] = True
                if not slot_model and performance["reason"] == "unknown_max_rank" and rank and card.rating == rank:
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
            # A user position has no presumed name. Bind it to an exact model
            # on the detail page and retain the separate Start-time guard.
            if slot_model == "*":
                slot_model = initial_title
            if (not performance or not slot_model or initial_title != slot_model
                    or performance.get("model") != slot_model or not performance.get("rating")
                    or (card.rating and performance["rating"] != card.rating)):
                return "position_detail_changed"
            if not strong:
                # A clipped make on the list can hide a low rating until the
                # detail page. Only skip a confirmed weak car after two clear,
                # matching nameplates, never on a conflict or a missing score.
                known = performance_gate(rank_catalog, card.vehicle_title, card.rating).get("model")
                if (not direct or performance["reason"] != "below_rank_floor"
                        or known not in (None, slot_model) or card.rating != performance["rating"]):
                    return "position_detail_changed"
                from .button_frames import retry_delay
                det_frame, lines, streak = fresh, full_words, 0
                for i in range(6):
                    if i:
                        sleep(retry_delay(i-1))
                        if _is_stopping(context):
                            return "stopped"
                        det_frame = capture_fn(context)
                        lines = ocr_fn(context, det_frame, full_frame_roi(det_frame))
                    proof = _same_weak_detail(det_frame, lines, slot_model, card.rating, det.fuel_cur)
                    if proof is False:
                        return "position_detail_changed"
                    streak = streak + 1 if proof is True else 0
                    if streak == 2:
                        break
                else:
                    return "position_detail_changed"
            if not direct:
                # The legacy fallback explicitly binds a model to its place.
                sleep(.24)
                if _is_stopping(context):
                    return "stopped"
                checked = capture_fn(context)
                lines = ocr_fn(context, checked, full_frame_roi(checked))
                if (classify_common_popup(lines, frame=checked, allow_settlement=False)
                        or detail_identity(lines)[1] != card.rating or position_title(lines) != slot_model):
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
                from .mp_detail_match import checked_list_title
                from .selection_runtime import read_ocr_region
                verified = checked_list_title(
                    list_sample, selected, rank_catalog,
                    lambda image, roi: read_ocr_region(context, image, roi, only_rec=True, model="english_v4"))
                if verified:
                    selected["list_title_raw"] = card.vehicle_title
                    selected["card"]["vehicle_title"] = verified
                    selected["list_title_source"] = "english_v4"
                    return selected
                seed = []
                rolling_title(full_words, selected, rank_catalog, seed, frame=fresh)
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
            card_counts["locked_or_star_up"] += 1
        elif strength.get("reason") == "below_rank_floor":
            card_counts["below_floor"] += 1
        elif (
            strength.get("reason") in ("unknown_max_rank", "rating_unverified", "fallback_identity_conflict")
            or det.blocked_reason in ("conflicting_fuel", "fuel_unverified")
            or (not det.playable and det.fuel_cur is None)
        ):
            card_counts["uncertain_detail"] += 1
        # Return to car list and wait for post-detail auto-jump scroll to settle
        # before re-recognizing or swiping (avoids colliding with game auto-scroll).
        if is_blueprint_modal_open(det_frame, bgr=True):
            close = layout_of_frame(det_frame).point_to_canvas(MP_BLUEPRINT_CLOSE_TAP_720P, "center", v_anchor="center")
            if not _tap(context, *close):
                return "stopped" if _is_stopping(context) else "viewport_shifted"
            if _wait_list_settled(context, capture_fn, sleep) is None and _is_stopping(context):
                return "stopped"
        elif selected_league(det_frame) is None:
            back = layout_of_frame(det_frame).point_to_canvas(MP_DETAIL_BACK_TAP_720P, "left", v_anchor="top")
            if not _tap(context, *back):
                return "stopped" if _is_stopping(context) else "viewport_shifted"
            if _wait_list_settled(context, capture_fn, sleep) is None and _is_stopping(context):
                return "stopped"
        return None

    hint = None if direct else strat.get("_position_hint")
    # 0. Fast 0-swipe check on current viewport when already inside player_league
    #    (skip right after toggling "Owned Only" because the filter often resets scroll)
    if allow_fast_reuse and not toggled_owned and selected_league(frame) == player_league:
        prio_list = list(leagues_map.get(player_league.label, ()))
        sig0 = pixel_fingerprint_2x3(frame, bgr=True)
        words0 = ocr_fn(context, frame, ocr_regions.on_frame(frame, ocr_regions.CAR_LIST))
        vp0 = read_cards(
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
                    if not _grid_swipe(context, sleep):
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
            words = ocr_fn(context, fresh, ocr_regions.on_frame(fresh, ocr_regions.CAR_LIST))
            if _is_stopping(context):
                return "stopped"
            view = read_cards(fresh, ocr_words=words, league_priorities=priorities,
                                    name_aliases=name_aliases, bgr=True)
            cards = view["cards"]
            if current:
                cards = filter_cards_left_of_divider(cards, view["dividers"])
            count_cards(cards)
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

    def numbered_search(target, priorities, number=None):
        nonlocal slot_nav
        from .car_slots import classic_target

        mapping = slot_map.get(target.label) or (slot_map.get("current") if target == player_league else None)
        if not ensure_owned_filter or not rank_catalog:
            return None
        if number is None:
            named = classic_target(mapping, rank_catalog, priorities, name_aliases, ordered)
            if not named:
                return None
            model, number = named
            if any(a.get("initial_detail_title") == model for a in attempts):
                return None
        else:
            model = "*"
        if not direct or slot_nav is None:
            slot_nav = SlotNavigator(context, capture_fn, ocr_fn, sleep, strat.setdefault("_slot_layouts", {}),
                                     max_pages_per_league, require_wallet=direct)
        nav = slot_nav
        start = len(nav.trace)
        try:
            card = nav.seek(target, number, total=getattr(mapping, "total", None), direct=direct)
        except SlotBlocked as exc:
            return str(exc)
        finally:
            search_log.extend(nav.trace[start:])
        if not card or not eligible_card(card, target.label, -1):
            return None
        known = performance_gate(rank_catalog, card.vehicle_title, card.rating).get("model")
        if not direct and ((known and known != model) or performance_gate(rank_catalog, model, card.rating)["reason"]):
            return None
        if direct and known and card.rating and performance_gate(rank_catalog, known, card.rating)["reason"]:
            return None
        result = _try_card(card, target.label, len(nav.trace[-1]["shifts"]), expected_league=target,
                           repeated_frame=nav.frame, position_probe=True, slot_model=model)
        if result is None:
            # A return from detail invalidates the previously sampled viewport.
            nav.landing = None
        if isinstance(result, dict) and result.get("status") == "selected_ready":
            actual = result["initial_detail_title"]
            if known and known != actual:
                return "position_detail_changed"
            result["car_slot"] = dict(ordinal=number, model=actual, league=target.label,
                                      direction=nav.trace[-1]["direction"])
        return "ordered_viewport_changed" if result == "ordered_resample" else result

    if direct:
        # No fast reuse, model priority, lower league, or implicit replacement.
        for ordinal in manual:
            if _is_stopping(context):
                chosen = "stopped"
                break
            chosen = numbered_search(player_league, (), ordinal)
            if isinstance(chosen, dict):
                return dict(chosen, slot_search=search_log)
            if chosen:
                break
        return dict(status=chosen or "no_playable_car_found", starts_race=False, league=player_league.label,
                    star_up_skips=star_up_skips, attempts=attempts, slot_search=search_log)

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
                words = ocr_fn(context, fresh, ocr_regions.on_frame(fresh, ocr_regions.CAR_LIST))
                if _is_stopping(context):
                    return "stopped"
                vp = read_cards(fresh, ocr_words=words, league_priorities=priorities,
                                      name_aliases=name_aliases, bgr=True)
                cards = vp["cards"]
                if page == 0 and anchor.get("via_next_tab"):
                    cards = filter_cards_left_of_divider(cards, vp["dividers"])
                count_cards(cards)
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
                        new_words = ocr_fn(context, updated, ocr_regions.on_frame(updated, ocr_regions.CAR_LIST))
                        if _is_stopping(context):
                            return "stopped"
                        new_view = read_cards(updated, ocr_words=new_words, league_priorities=priorities,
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
                    if not _grid_swipe(context, sleep):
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
        rejected_cards: set[tuple[str, int | None]] = set()
        page = 0
        rescans = 0
        max_rescans = 6

        while page < max_pages_per_league:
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
            words = ocr_fn(context, frame, ocr_regions.on_frame(frame, ocr_regions.CAR_LIST))
            vp = read_cards(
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
                (
                    c for c in cards
                    if eligible_card(c, target_league.label, page)
                    and (_norm_car_key(c.vehicle_title), c.rating) not in rejected_cards
                ),
                key=lambda c: _fuel_rank(c, strat, target_league.label),
                reverse=True,
            )

            rescan_after_jump = False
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
                    rescan_after_jump = True
                    break
                if isinstance(res, dict):
                    return {**res, **position, "owned_anchor": bool(anchor.get("via_next_tab")
                            and is_owned_filter_enabled_visual(frame))}
                # Card was opened in detail and rejected; list has now settled after Back.
                title_key = _norm_car_key(card.vehicle_title)
                if title_key or card.rating is not None:
                    rejected_cards.add((title_key, card.rating))
                post_frame = capture_fn(context)
                if pixel_fingerprint_2x3(post_frame, bgr=True) != page_sig:
                    rescan_after_jump = True
                    break

            if rescan_after_jump and rescans < max_rescans:
                # Re-recognize the post-detail auto-jumped viewport BEFORE swiping.
                rescans += 1
                continue

            stall = tracker.observe((), frame=frame, bgr=True)
            if stall in (SelectionStatus.PAGE_STALLED, SelectionStatus.PAGE_REVISITED):
                break
            # Swipe finger left-to-right along safe gap to scan lower-rating cars toward the left
            _grid_swipe(context, sleep)
            page += 1

        if fallback_target is None and strat.get("_car_slots"):
            chosen = numbered_search(target_league, prio_list)
            if isinstance(chosen, dict):
                return {**chosen, **position}
            if chosen is not None:
                return dict(status=chosen, starts_race=False, league=target_league.label,
                            star_up_skips=star_up_skips, attempts=attempts)

    return {
        "status": ("no_complete_cards" if card_counts["pages"] and not card_counts["complete"]
                   else "no_playable_car_found"),
        "card_counts": card_counts,
        "ordered_search": search_log,
        "starts_race": False,
        "league": player_league.label,
        "star_up_skips": star_up_skips,
        "attempts": attempts,
    }
