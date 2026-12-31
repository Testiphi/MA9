"""Classic car-list navigation and verified selection."""
from __future__ import annotations

from contextlib import suppress
import csv
from pathlib import Path
import time
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from . import car_thumb_cache as thumbs, ocr_regions
from .detail_fuel_italic import detail_fuel_or_italic_rows
from .engine.car_picker.picker import favorite_control, favorite_heart
from .engine.car_picker.mp_memo_adapter import classic_session
from .engine.classic_detail_reader import (
    is_play_button_pulsing,
    is_rejected_card,
    is_same_list_semantic,
    poll_classic_detail,
    read_detail_roi_words,
    record_rejected_card,
    verify_classic_detail_identity,
)
from .viewport import full_frame_roi, layout_of_frame
from .mp_classic_screen import (
    MP_DETAIL_TD_ON_TAP_720P,
    league_tab_point,
    MP_SAFE_SWIPE_Y_720P,
    MPDetailStatus,
    selected_league,
    read_mp_detail_status, detail_fuel_rows,
)
from .mp_slot_screen import scan_classic_viewport as scan_mp_viewport
from .mp_card_screen import (
    MPCardVisual,
    _norm_car_key,
    filter_cards_left_of_divider,
    is_owned_filter_enabled_visual,
    is_blueprint_modal_open,
    _same_ordered_card,
)
from .mp_detail_match import (detail_identity, detail_score_field, position_title, _unique_model_label, performance_gate, rolling_title,
                              exact_make_reread, clipped_make_proof, list_make_candidate, model_glyph_evidence)
from .common_popups import classify_common_popup, is_modal_top_bar_dimmed
from .popup_vision import find_modal_pink_close_x
from .models import League
from .mp_control import cancellable_sleep, click as _tap, stopping as _is_stopping, touch_swipe
from .selection_runtime import _context_layout, frame_of, ocr_roi
from .screen_evidence import back_arrow_point, merged
from .vehicle_selector import PageTracker, SelectionStatus, pixel_fingerprint_2x3
from .mp_car_policy import ClassicRankScan, _fuel_rank
from .mp_options import parse_favorite_group
from .mp_car_exclusions import CarExclusions, same_weak_detail


def queue_car_thumb(storage, frame, card, vehicle_id=None):
    """Keep only a detached, unobscured tile while the capture buffer is live."""
    with suppress(Exception):
        cid = vehicle_id or card.vehicle_id
        root = thumbs._data_path(storage)
        if root is None or not getattr(card, "fully_visible", True) or not thumbs._CAR_ID.fullmatch(cid or ""):
            return
        path = root / f"cache/car_thumbs/{cid}.webp"
        with thumbs._lock:
            if path in thumbs._hits or path in thumbs._pending or len(thumbs._pending) >= 12:
                return
            tile = thumbs._pixels(frame, card.box)
            if tile is None:
                return
            h, w = tile.shape[:2]
            future = thumbs._writer.submit(thumbs.maybe_cache_car_thumb, root, cid, tile.copy(), (0, 0, w, h))
            thumbs._pending.add(path)
        future.add_done_callback(lambda _: thumbs._pending.discard(path))


def _same_weak_detail(frame, rows, model, rating, fuel):
    return same_weak_detail(frame, rows, model, rating, fuel, is_dimmed=is_modal_top_bar_dimmed)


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
    end_hold_ms: int = 0,
    after_s: float = 0.35,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Perform a low-inertia swipe safe inside both MaaFramework AgentServer and direct controllers.

    Use individual touch contacts on Maa controllers so Stop interrupts a drag.
    Keep direct-action support for legacy controllers without touch movement.
    """
    sleep = cancellable_sleep(context_or_controller, sleep)
    ctrl = getattr(getattr(context_or_controller, "tasker", None), "controller", None)
    if callable(getattr(ctrl, "post_touch_move", None)) and getattr(ctrl, "supports_multitouch", True):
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

    controller = ctrl or context_or_controller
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
    """Require two still frames after the post-detail auto-scroll."""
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
    return None


def _recover_from_blueprint_modal(
    context: Any,
    frame: np.ndarray,
    *,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn=ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
) -> np.ndarray:
    """Never infer a close target from a pink patch or from the card's old position."""
    from .engine.common_pages import blueprint_panel
    from .engine.evidence import Observation

    if _is_stopping(context) or selected_league(frame) is not None or not find_modal_pink_close_x(frame):
        return frame
    rows = ocr_fn(context, frame, full_frame_roi(frame))
    panel = blueprint_panel(Observation(1, 0., frame, tuple(rows)))
    if panel and (close := panel.controls.get("关闭")) and _tap(context, *close.point):
        sleep(0.75)
        return capture_fn(context)
    return frame


def _return_to_list(context, frame, capture_fn, sleep, ocr_fn=ocr_roi, *, attempts=2):
    for attempt in range(attempts):
        if _is_stopping(context):
            return False
        if attempt:
            frame = capture_fn(context)
        if is_blueprint_modal_open(frame, bgr=True) or find_modal_pink_close_x(frame):
            _recover_from_blueprint_modal(context, frame, capture_fn=capture_fn, sleep=sleep, ocr_fn=ocr_fn)
            point = None
        elif selected_league(frame) is None:
            point = back_arrow_point(frame)
        else:
            point = None  # A moving list is never a second Back target.
        if point:
            _tap(context, *point)
        if _wait_list_settled(context, capture_fn, sleep) is not None:
            return True
    return False


def _grid_swipe(context, sleep, *, toward_end=False):
    layout = _context_layout(context)
    start, end = (layout.point_to_canvas((x, 441 if layout.is_ultrawide else MP_SAFE_SWIPE_Y_720P), "center", v_anchor="center")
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
    frame = capture_fn(context)
    if _is_stopping(context) or selected_league(frame) is None:
        return {"anchored": False, "via_next_tab": False, "league": target_league.label}
    anchored_via_next = False

    if target_league < League.LEGEND:
        next_league = League(int(target_league) + 1)
        if not _tap(context, *league_tab_point(frame, next_league)):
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
    if _is_stopping(context) or selected_league(frame) is None or not _tap(context, *league_tab_point(frame, target_league)):
        return {"anchored": False, "via_next_tab": False, "league": target_league.label}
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
            return {"anchored": False, "via_next_tab": False, "league": target_league.label}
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
    read_detail_batch: Callable[[np.ndarray, Sequence[tuple[int, int, int, int]]], list[dict]] | None = None,
) -> MPDetailStatus:
    """If TouchDrive is explicitly OFF on the detail screen, tap ON and re-verify."""
    if detail.touchdrive_on is not False:
        return detail
    if not _tap(context, *_context_layout(context).point_to_canvas(MP_DETAIL_TD_ON_TAP_720P, "right", v_anchor="bottom")):
        return detail
    sleep(0.45)
    frame = capture_fn(context)
    words = read_detail_roi_words(context, frame, ocr_fn, read_batch=read_detail_batch)
    cur = read_mp_detail_status(frame, words, require_verified_fuel=True)
    if cur.fuel_cur is None and not cur.blocked_reason:
        pulse = (not cur.play_button_lit) and is_play_button_pulsing(frame, cur)
        fuel = detail_fuel_or_italic_rows(frame, words, cur, lambda roi: ocr_fn(context, frame, roi), pulse=pulse)
        if fuel:
            cur = read_mp_detail_status(frame, [*words, *fuel], require_verified_fuel=True)
    return cur


def _switch_favorite_group(context, frame, group, capture, read, sleep):
    if _is_stopping(context) or is_modal_top_bar_dimmed(frame) or is_blueprint_modal_open(frame):
        return None
    rows = read(frame)
    if classify_common_popup(rows, frame=frame):
        return None
    point, active = favorite_control(frame, rows, group)
    expanded = not point
    if expanded:
        heart = favorite_heart(frame)
        if not heart or not _tap(context, *heart):
            return None
        sleep(.35)
        if _is_stopping(context):
            return None
        menu = capture(context)
        rows = read(menu)
        if classify_common_popup(rows, frame=menu) or is_blueprint_modal_open(menu):
            return None
        point, active = favorite_control(menu, rows, group, expanded=True)
    if not point or (not active and not _tap(context, *point)):
        return None
    # Empty groups may remove the league underline entirely. Only accept that
    # state with an explicit empty message and the selected group still visible.
    previous = None
    for _ in range(7):
        sleep(.2)
        if _is_stopping(context):
            return None
        fresh = capture(context)
        if _grid_motion(previous, fresh) < 2.5 and not is_modal_top_bar_dimmed(fresh):
            rows = read(fresh)
            if classify_common_popup(rows, frame=fresh) or is_blueprint_modal_open(fresh):
                return None
            text = merged(rows)
            empty = any(t in text for t in ("暂无车辆", "没有车辆", "无符合", "没有符合", "没有可用", "NOCARS"))
            if (selected_league(fresh) is not None or empty) and favorite_control(fresh, rows, group, after_menu=expanded)[1]:
                return fresh
        previous = fresh
    return None


@classic_session
def select_mp_car_smart(
    context: Any,
    player_league: League,
    *,
    favorite_group: int | None = None,
    ensure_owned_filter: bool = True,
    auto_enable_td: bool = True,
    require_verified_fuel: bool = False,
    max_pages_per_league: int = 8,
    rank_catalog=None,
    selection_strategy: Mapping[str, Any] | None = None,
    rank_fallback_policy: str | None = None,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
    detail_sink: dict[str, Any] | None = None,
    read_detail_batch: Callable[[np.ndarray, Sequence[tuple[int, int, int, int]]], list[dict]] | None = None,
) -> dict[str, Any]:
    """Choose a verified, fuelled car and stop at detail without pressing Start."""
    sleep = cancellable_sleep(context, sleep)
    frame = capture_fn(context)
    if selected_league(frame) is None:
        return dict(status="not_on_car_list", starts_race=False, league=player_league.label,
                    star_up_skips=0, attempts=[])

    from .mp_slot_search import SlotBlocked, SlotNavigator

    toggled_owned = False
    slot_nav = None
    strat = dict(selection_strategy or {})
    if favorite_group is None:
        favorite_group = strat.get("favorite_group", getattr(context, "__dict__", {}).get("mp_favorite_group", 0))
    group = parse_favorite_group(favorite_group)
    if group:
        frame = _switch_favorite_group(context, frame, group, capture_fn,
                                       lambda f: ocr_fn(context, f, full_frame_roi(f)), sleep)
        if frame is None:
            return dict(status="stopped" if _is_stopping(context) else "favorite_group_unconfirmed",
                        favorite_group=group, starts_race=False, attempts=[], league=player_league.label)
    elif ensure_owned_filter and not is_owned_filter_enabled_visual(frame, bgr=True):
        slot_nav = SlotNavigator(context, capture_fn, ocr_fn, sleep,
                                 strat.setdefault("_slot_layouts", {}), max_pages_per_league)
        try:
            frame = slot_nav.enable_owned(frame)
        except SlotBlocked as exc:
            return dict(status=str(exc), starts_race=False, league=player_league.label,
                        star_up_skips=0, attempts=[])
        toggled_owned = True

    leagues_map: Mapping[str, Sequence[str]] = strat.get("leagues") or {}
    exclusions = CarExclusions(strat, player_league.label, rank_catalog)
    name_aliases: Mapping[str, str] = strat.get("name_aliases") or {}
    ordered = strat.get("cross_page_priority") is True
    from .car_slots import SlotOrder, stationary_with_wallet
    slot_map = strat.get("_car_slots") or {}
    manual = slot_map.get(player_league.label) or slot_map.get("current")
    direct = isinstance(manual, SlotOrder)
    from .engine.car_picker import mp_fastnav as nav_fast
    session_skip_set = nav_fast.current_pick.get().session_skip_set
    allow_fast_reuse = not direct and bool(strat.get("zero_swipe_fast_reuse", True))
    allow_lower_fallback = bool(strat.get("allow_lower_league_fallback", True))

    attempts: list[dict[str, Any]] = []
    rejected_keys: set[tuple[str, int | None]] = set()
    star_up_skips = 0
    scan = ClassicRankScan(strat, rank_catalog, exclusions, player_league.label, rank_fallback_policy)
    fallback_target = None
    observations = strat.get("_observations")
    card_counts = scan.counts

    def read_cards(image, *, shift=None, **kwargs):
        from .mp_card_screen import recheck_gold_card_rating
        from .selection_runtime import read_ocr_region

        page = scan_mp_viewport(image, **kwargs)
        if rank_catalog:
            line = lambda pixels, roi, model: read_ocr_region(context, pixels, roi, only_rec=True, model=model)
            page["cards"] = [recheck_gold_card_rating(image, card, rank_catalog, line)
                             for card in page["cards"]]
        nav_fast.observe_legacy(image, page["cards"], selected_league(image), scan, session_skip_set,
                                track=not group, shift=shift, rows=kwargs.get("ocr_words", ()))
        for card in page["cards"]:
            queue_car_thumb(root or context, image, card)
        return page

    def count_cards(cards, league, *, observe_frame=None):
        scan.observe(cards, league)
        if observe_frame is None or observations is None or not rank_catalog:
            return
        for c in cards:
            if not c.fully_visible or c.is_event_free_try or not c.vehicle_title:
                continue
            info = performance_gate(rank_catalog, c.vehicle_title, c.rating)
            model = info.get("model")
            if (not model or model != _norm_car_key(c.vehicle_title)
                    or info["reason"] not in (None, "below_rank_floor")
                    or not scan.plausible(info)):
                continue
            observations[model] = dict(rating=c.rating, source="list", owned=None)
            # Classic OCR supplies names only. Never wait for the catalogue or guess on a collision.
            with suppress(Exception):
                if not c.vehicle_id and titles and titles.done():
                    if model not in thumb_ids:
                        key = _key(model)
                        thumb_ids[model] = [cid for cid, name in titles.result().items() if name == key]
                    if len(thumb_ids[model]) == 1:
                        queue_car_thumb(root or context, observe_frame, c, thumb_ids[model][0])

    def eligible_card(card, league, page):
        # A cropped neighbour can borrow a visible car's name or fuel.
        if (not card.fully_visible or card.fuel_status != "HAS_OIL" or nav_fast.car_key(card) in session_skip_set
                or exclusions.excludes(league, card.vehicle_title)):
            return False
        skip = strat.get("_refill_skip")
        if skip and (card.rating == skip["rating"] or
                     (skip["title"] and _norm_car_key(card.vehicle_title) == skip["title"])):
            return False
        if fallback_target and (card.is_event_free_try or card.rating != fallback_target[0]
                                or not card.vehicle_title or not scan.can_fallback()):
            return False
        if rank_catalog and card.vehicle_title and card.rating:
            info = scan.performance(card)
            if exclusions.excludes(league, info.get("model")):
                return False
            if fallback_target:
                return (info["reason"] == "below_rank_floor" and scan.plausible(info)
                        and (card.rating, info["model"], league) == fallback_target)
            if info["reason"] == "below_rank_floor":
                if page >= 0 and not card.is_event_free_try and scan.plausible(info):
                    scan.pool[(card.rating, info["model"], league)] = None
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
        repeated_frame: np.ndarray | None = None,
        position_probe: bool = False,
        slot_model: str | None = None,
    ) -> dict[str, Any] | str | None:
        nonlocal star_up_skips
        if nav_fast.car_key(card) in session_skip_set or exclusions.excludes(league_label, card.vehicle_title, slot_model):
            return None
        if _is_stopping(context):
            return "stopped"
        list_sample = None
        if expected_league is not None or repeated_frame is not None:
            if repeated_frame is not None and not position_probe:
                repeated_frame = repeated_frame.copy()
                sleep(.075)
            fresh = capture_fn(context)
            if selected_league(fresh) is None or not is_same_list_semantic(fresh, expected_league, is_dimmed_fn=nav_fast.obscured):
                return "position_obstructed" if position_probe else "viewport_shifted"
            if group:
                rows = ocr_fn(context, fresh, full_frame_roi(fresh))
                if (is_modal_top_bar_dimmed(fresh) or classify_common_popup(rows, frame=fresh)
                        or not favorite_control(fresh, rows, group, after_menu=True)[1]):
                    return "favorite_group_unconfirmed"
            if repeated_frame is not None:
                if position_probe and not clean_list(fresh, expected_league):
                    return "position_obstructed"
                if slot_model and not stationary_with_wallet(repeated_frame, fresh):
                    return "position_obstructed"
                reread = lambda f: read_cards(f, ocr_words=ocr_fn(context, f, ocr_regions.on_frame(f, ocr_regions.CAR_LIST)),
                                              name_aliases=name_aliases, bgr=True)
                if not (_same_ordered_card(repeated_frame, fresh, card) if position_probe or slot_model else
                        nav_fast.stable_card(repeated_frame, fresh, card, reread)):
                    return "ordered_resample"
            list_sample = fresh
        if _is_stopping(context):
            return "stopped"
        if nav_fast.car_key(card) in session_skip_set:
            return None
        if not _tap(context, *card.safe_target):
            if _is_stopping(context):
                return "stopped"
            return "card_click_failed" if position_probe else "viewport_shifted"
        det_frame, det_words, det, stopped = poll_classic_detail(
            context, frame, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep, is_stopping=_is_stopping,
            require_verified_fuel=require_verified_fuel, read_batch=read_detail_batch)
        if stopped:
            return "stopped"
        if (not det.playable and hint and not slot_model and hint["league"] == league_label
                and (position_probe or (page_idx == -1 and card.rating == hint["rating"]
                     and _norm_car_key(card.vehicle_title) == hint["model"]))):
            from .mp_event_runtime import reread_classic_league
            capture = lambda: capture_fn(context)
            read = lambda f: ocr_fn(context, f, full_frame_roi(f))
            stopping = lambda: _is_stopping(context)
            stale, det_frame, det_words, det = probe_classic_detail(
                det_frame, det_words, det, hint["rating"], capture=capture, read=read, sleep=sleep, stopping=stopping)
            if stopping():
                return "stopped"
            if stale:
                positions.invalidate("classic:" + league_label)
                if isinstance(selection_strategy, dict):
                    selection_strategy.pop("_position_hint", None)
                # One Back per verified page. A direct return to the lobby has no garage underline.
                if _return_to_list(context, det_frame, capture_fn, sleep, ocr_fn, attempts=1) and not stopping():
                    garage = capture()
                    if (selected_league(garage) is None or is_modal_top_bar_dimmed(garage)
                            or is_blueprint_modal_open(garage) or classify_common_popup(read(garage), frame=garage)
                            or not (back := back_arrow_point(garage)) or not _tap(context, *back)):
                        return dict(status="detail_back_failed", starts_race=False, attempts=attempts)
                bundle = getattr(getattr(capture_fn, "__self__", None), "root", None)
                league = reread_classic_league(capture, read, sleep, stopping, bundle)
                # Restart through the campaign's pre-launch navigation retry. The new
                # round must run the lobby goal, allowed-league and rating guards again.
                status = "classic_league_recheck" if league is not None else "detail_back_failed"
                return dict(status="stopped" if stopping() else status, starts_race=False, attempts=attempts,
                            previous_league=league_label, league=league.label if league is not None else None)
        if not det.playable and is_modal_top_bar_dimmed(det_frame):
            after = _recover_from_blueprint_modal(context, det_frame, capture_fn=capture_fn,
                                                  ocr_fn=ocr_fn, sleep=sleep)
            if after is not det_frame:
                # A closed panel invalidates both the sampled grid and any slot offset.
                return "position_obstructed" if position_probe else "viewport_shifted"
        if slot_model and (not det.playable or not det.fuel_cur):
            return "position_detail_changed"
        if not det.playable and is_modal_top_bar_dimmed(det_frame) and not is_blueprint_modal_open(det_frame):
            if _is_stopping(context):
                return "stopped"
            seen = det_words or ocr_fn(context, det_frame, full_frame_roi(det_frame))
            overlay = classify_common_popup(seen, frame=det_frame, allow_settlement=True)
            if overlay:
                return dict(status="detail_popup_guard", starts_race=False, attempts=attempts,
                            card=card.to_dict(), popup=overlay.kind.value, popup_reason=overlay.reason)
        strength = dict(lit=None, total=None, reason=None, source="current_rank")
        strong = det.playable
        performance = None
        initial_title = None
        fresh, full_words = det_frame, det_words
        if det.playable and rank_catalog is not None:
            fresh, full_words, initial_title, rank, performance, early = verify_classic_detail_identity(
                context, card, det_frame, det_words, rank_catalog=rank_catalog, slot_model=slot_model,
                league_label=league_label, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep,
                is_stopping=_is_stopping, attempts=attempts, detail_identity_fn=detail_identity,
                read_batch=read_detail_batch,
            )
            if early is not None:
                return early
            if fallback_target:
                clipped = _norm_car_key(card.vehicle_title) != initial_title
                names, _ = detail_identity(full_words, frame=fresh)
                if (performance["reason"] == "below_rank_floor" and
                        (not clipped or len({y for y, _, _ in names}) >= 2) and
                        (rank, initial_title, league_label) == fallback_target and
                        performance["model"] == initial_title and scan.plausible(performance)):
                    performance.update(reason=None, rank_fallback=True, preferred_min=performance["min_rank"],
                                       min_rank=scan.floors[initial_title])
                else:
                    strong = False
                    strength = dict(strength, reason="fallback_identity_conflict")
            elif performance["reason"]:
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
        model = (performance or {}).get("model")
        mismatch = nav_fast.wrong_classic(card, initial_title or nav_fast.plate(full_words, fresh), model, scan)
        if mismatch:
            strong, strength = False, dict(strength, reason="detail_identity_mismatch")
        elif det.fuel_cur == 0 or nav_fast.lock_marker(det.blocked_reason):
            session_skip_set.add(nav_fast.car_key(card))
        if det.playable and (reason := exclusions.detail_reason(
                league_label, initial_title, model, full_words, fresh, rank_catalog, slot=bool(slot_model))):
            strong, strength = False, dict(strength, reason=reason)
        td_toggled = False
        if det.playable and strong and auto_enable_td and det.touchdrive_on is False:
            td_toggled = True
            det = ensure_touchdrive_on_detail(context, det, capture_fn=capture_fn, ocr_fn=ocr_fn,
                                            sleep=sleep, read_detail_batch=read_detail_batch)
            if det.playable and exclusions.active(league_label):
                if _is_stopping(context):
                    return "stopped"
                det_frame = capture_fn(context)
                words = read_detail_roi_words(context, det_frame, ocr_fn, read_batch=read_detail_batch)
                if (reason := exclusions.detail_reason(
                        league_label, None, model, words, det_frame, rank_catalog, slot=bool(slot_model))):
                    return dict(status=reason, starts_race=False, attempts=attempts, league=league_label)
                fresh, full_words = det_frame, words
        attempt = dict(league=league_label, page=page_idx, card=card.to_dict(), detail=det.to_dict(),
                       strength=strength, initial_detail_title=initial_title, performance=performance)
        attempts.append(attempt)
        if det.playable and strong:
            if detail_sink is not None and (not td_toggled or exclusions.active(league_label)):
                detail_sink["frame"] = fresh
                detail_sink["rows"] = tuple(full_words)
            selected = dict(attempt, status="selected_ready", starts_race=False, star_up_skips=star_up_skips,
                            attempts=attempts, card=card.to_dict())
            if fallback_target and initial_title != _norm_car_key(card.vehicle_title):
                # Only the exact detail nameplate + score above can expand a clipped list title.
                selected["list_title_raw"] = card.vehicle_title
                selected["card"]["vehicle_title"] = initial_title
                selected["list_title_source"] = "verified_detail"
            elif performance and initial_title != _norm_car_key(card.vehicle_title):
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
        if mismatch:
            card_counts["uncertain_detail"] += 1
        else:
            record_rejected_card(card, rejected_keys, initial_title=initial_title)
        if det.blocked_by_star_up_or_unlock:
            star_up_skips += 1
            card_counts["locked_or_star_up"] += 1
        elif strength.get("reason") == "below_rank_floor":
            card_counts["below_floor"] += 1
        elif (
            strength.get("reason") in ("unknown_max_rank", "rating_unverified", "fallback_identity_conflict", "disabled_identity_unverified")
            or det.blocked_reason in ("conflicting_fuel", "fuel_unverified")
            or (not det.playable and det.fuel_cur is None)
        ):
            card_counts["uncertain_detail"] += 1
        if is_blueprint_modal_open(det_frame, bgr=True) or selected_league(det_frame) is None:
            if not _return_to_list(context, det_frame, capture_fn, sleep, ocr_fn):
                return dict(status="stopped" if _is_stopping(context) else "detail_back_failed",
                            starts_race=False, league=league_label, attempts=attempts, star_up_skips=star_up_skips)
        return None

    from .engine.car_picker.column_memory import EventColumnMemory, probe_classic_detail
    root = getattr(getattr(capture_fn, "__self__", context), "data_root", None)
    titles, thumb_ids = None, {}
    with suppress(Exception):
        from .mp_reward_options import _key, _titles
        titles = thumbs._writer.submit(_titles, context.storage.bundle_root)
    positions = EventColumnMemory(data_root=root if not (direct or group) and strat.get("fuel_policy") != "rotate" else None)
    hint = None if direct or group else strat.get("_position_hint") or positions.classic(player_league.label)
    # A previous low-rank winner must go through both passes again before opening detail.
    if hint and (exclusions.excludes(player_league.label, hint["model"]) or
                 rank_catalog and performance_gate(rank_catalog, hint["model"], hint["rating"])["reason"] == "below_rank_floor"):
        hint = None
    # A favorite group is a separate, single-screen garage. Never reuse full-list positions.
    current = selected_league(frame)
    if group or (allow_fast_reuse and current == player_league):
        for attempt in range(5):
            if current != player_league and not (group and allow_lower_fallback and current is not None and current < player_league):
                break
            label = current.label
            priorities = exclusions.priorities(label, leagues_map.get(label, ()))
            words = ocr_fn(context, frame, ocr_regions.on_frame(frame, ocr_regions.CAR_LIST))
            view = read_cards(frame, ocr_words=words, league_priorities=priorities, name_aliases=name_aliases, bgr=True)
            cards = filter_cards_left_of_divider(view["cards"], view["dividers"])
            count_cards(cards, label, observe_frame=frame)
            candidates = sorted((c for c in cards if eligible_card(c, label, -1)
                                 and (not ordered or c.priority_index == 0)
                                 and not is_rejected_card(c, rejected_keys)),
                                key=lambda c: _fuel_rank(c, strat, label), reverse=True)
            if not candidates:
                if attempt or group or ordered or not rank_catalog:
                    break
                frame = nav_fast.jump_legacy(context, capture_fn, ocr_fn, sleep, current, scan)
                if frame is None:
                    frame = capture_fn(context)
                    break
                current = selected_league(frame)
                continue
            res = _try_card(candidates[0], label, -1, expected_league=current, repeated_frame=frame)
            if res == "stopped" or (group and isinstance(res, str) and res != "ordered_resample"):
                return dict(status=res, starts_race=False, league=label, star_up_skips=star_up_skips, attempts=attempts)
            if isinstance(res, dict):
                perf = res.get("performance") or {}
                if (hint and hint["league"] == label and is_owned_filter_enabled_visual(frame)
                        and perf.get("model") == hint["model"] and perf.get("rating") == hint["rating"]):
                    res["position_probe"] = dict(page=hint["page"], swipes=0, hit="current")
                    res["owned_anchor"] = True
                return dict(res, favorite_group=group) if group else res
            frame = capture_fn(context)
            current = selected_league(frame)
        if group:
            from .mp_runtime import _emit_mp_gui_log
            message = f"爱心车组 #{group} 当前无符合本段位的有油车辆，请在游戏内向该车组添加车辆或将助手车组切回「不限」"
            _emit_mp_gui_log(context, message)
            return dict(status="no_playable_car_found", favorite_group=group, message=message, starts_race=False,
                        league=player_league.label, attempts=attempts, card_counts=card_counts if card_counts["complete"] else None)

    search_log = []

    def clean_list(image, expected=None):
        return (not _is_stopping(context) and selected_league(image) == (player_league if expected is None else expected)
                and is_owned_filter_enabled_visual(image) and not is_modal_top_bar_dimmed(image)
                and not is_blueprint_modal_open(image, bgr=True))

    def locate_previous(hint, priorities, trace):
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
            count_cards(cards, player_league.label)
            matches = [c for c in cards if c.fully_visible and c.rating in (None, hint["rating"])
                       and not is_rejected_card(c, rejected_keys)
                       and (performance_gate(rank_catalog, c.vehicle_title, c.rating).get("model") == hint["model"]
                            or _unique_model_label(c.vehicle_title, hint["model"], rank_catalog)
                            or (c.rating == hint["rating"] and c.rating is not None
                                and (list_make_candidate(c.vehicle_title, hint["model"], rank_catalog)
                                     or scan.glyph_hint(c) == hint["model"])))]
            sample = dict(stage=stage, cards=len(cards), matches=len(matches))
            trace.setdefault("samples", []).append(sample)
            if len(matches) != 1:
                if not matches:
                    continue
                return None
            car = matches[0]
            sample.update(fuel=car.fuel_status, trial=car.is_event_free_try, priority=car.priority_index)
            if (car.is_event_free_try or car.fuel_status != "HAS_OIL"
                    or exclusions.excludes(player_league.label, car.vehicle_title)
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
        previous = locate_previous(hint, exclusions.priorities(
            player_league.label, leagues_map.get(player_league.label, ())), trace)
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
            candidates = exclusions.slot_catalog(target.label, rank_catalog)
            named = classic_target(mapping, candidates, priorities, name_aliases, ordered)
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
        if exclusions.excludes(target.label, known):
            return None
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
                current_tab = selected_league(fresh)
                if current_tab != target:
                    scan.incomplete |= page == 0 or current_tab is None or current_tab >= target
                    break
                retried = False
                while True:
                    words = ocr_fn(context, fresh, ocr_regions.on_frame(fresh, ocr_regions.CAR_LIST))
                    if _is_stopping(context):
                        return "stopped"
                    vp = read_cards(fresh, ocr_words=words, league_priorities=priorities,
                                    name_aliases=name_aliases, bgr=True)
                    cards = vp["cards"]
                    if page == 0 and anchor.get("via_next_tab"):
                        cards = filter_cards_left_of_divider(cards, vp["dividers"])
                    count_cards(cards, target.label)
                    candidates = sorted(
                        (c for c in cards if eligible_card(c, target.label, page)
                         and c.priority_index is not None and c.priority_index not in rejected
                         and not is_rejected_card(c, rejected_keys)),
                        key=lambda c: c.rank_sort_key(),
                        reverse=True,
                    )
                    seen.update(c.priority_index for c in candidates)
                    search_log.append(dict(league=target.label, sweep=sweep, page=page,
                                           priorities=[c.priority_index for c in candidates]))
                    picked_any = False
                    for car in candidates:
                        idx = car.priority_index
                        first = next((i for i in range(len(priorities)) if i not in rejected), None)
                        if idx != first and (best is None or idx > best):
                            break
                        result = _try_card(car, target.label, page, expected_league=target, repeated_frame=fresh)
                        if result == "ordered_resample" and not retried:
                            retried = picked_any = True
                            fresh = capture_fn(context)
                            break
                        if result in ("ordered_resample", "viewport_shifted"):
                            return "ordered_viewport_changed"
                        if result is not None:
                            if isinstance(result, dict):
                                result["owned_anchor"] = bool(anchor.get("via_next_tab") and
                                                              is_owned_filter_enabled_visual(fresh))
                            return result
                        rejected.add(idx)
                        best = None
                        search_log[-1]["rejected_index"] = idx
                        if _is_stopping(context):
                            return "stopped"
                        post = capture_fn(context)
                        if not is_same_list_semantic(post, target, is_dimmed_fn=nav_fast.obscured):
                            return "ordered_viewport_changed"
                        picked_any = True
                        fresh = post
                        break
                    if not picked_any:
                        break
                    if len(rejected) == len(priorities):
                        return None
                    # Re-read current page once with fresh coordinates to consume any remaining
                    # next-priority candidate without re-anchoring the entire league.
                    next_first = next((i for i in range(len(priorities)) if i not in rejected), None)
                    if next_first is None:
                        return None
                    if next_first in seen and all(c.priority_index != next_first for c in candidates):
                        restart_after_detail = True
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
        for candidate in sorted(scan.pool, key=lambda key: -key[0]):
            if not scan.can_fallback():
                break
            yield League.from_label(candidate[2]), candidate

    for target_league, fallback_target in passes():
        if _is_stopping(context):
            return dict(status="stopped", starts_race=False, league=player_league.label,
                        star_up_skips=star_up_skips, attempts=attempts)
        prio_list = exclusions.priorities(target_league.label, leagues_map.get(target_league.label, ()))
        if ordered and fallback_target is None:
            if not prio_list and (scan.policy == "strict_90" or not scan.floors):
                continue
            chosen = ordered_search(target_league, prio_list)
            if chosen is None and prio_list and strat.get("_car_slots"):
                chosen = numbered_search(target_league, prio_list)
            if isinstance(chosen, dict):
                return positions.classic(player_league.label, {**chosen, "ordered_search": search_log, **position})
            if chosen == "ordered_anchor_unconfirmed" and allow_lower_fallback and int(target_league) > min_rank:
                scan.incomplete = True
                if selected_league(capture_fn(context)) is not None:
                    continue
            if chosen is not None:
                return dict(status=chosen, starts_race=False, league=target_league.label,
                            star_up_skips=star_up_skips, attempts=attempts, ordered_search=search_log)
            if selected_league(capture_fn(context)) is None:
                return dict(status="not_on_car_list", starts_race=False, league=target_league.label,
                            star_up_skips=star_up_skips, attempts=attempts, ordered_search=search_log)
            continue
        anchor = anchor_league_right_end(context, target_league, capture_fn=capture_fn, sleep=sleep)
        scan.incomplete |= anchor.get("anchored") is False
        tracker = PageTracker(repeat_limit=2)
        local_nameless: set[tuple[int, int | None]] = set()
        page = 0
        league_retries = 0

        while page < max_pages_per_league:
            if _is_stopping(context):
                return dict(status="stopped", starts_race=False, league=player_league.label,
                            star_up_skips=star_up_skips, attempts=attempts)
            frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
            cur_lg = selected_league(frame)
            if cur_lg != target_league or not is_same_list_semantic(frame, target_league, is_dimmed_fn=nav_fast.obscured):
                scan.incomplete |= page == 0 or cur_lg is None or cur_lg >= target_league
                break
            words = ocr_fn(context, frame, ocr_regions.on_frame(frame, ocr_regions.CAR_LIST))
            vp = read_cards(frame, ocr_words=words, league_priorities=prio_list, name_aliases=name_aliases,
                            shift=-2 if page and not league_retries else None, bgr=True)
            cards: list[MPCardVisual] = vp["cards"]
            if page == 0 and anchor.get("via_next_tab"):
                cards = filter_cards_left_of_divider(cards, vp["dividers"])

            count_cards(cards, target_league.label, observe_frame=frame)
            oil_cards = sorted(
                (
                    c for c in cards
                    if eligible_card(c, target_league.label, page)
                    and not is_rejected_card(c, rejected_keys)
                    and (page, c.rating) not in local_nameless
                ),
                key=lambda c: _fuel_rank(c, strat, target_league.label),
                reverse=True,
            )

            league_lost = False
            rejected_on_page = False
            for card in oil_cards:
                res = _try_card(card, target_league.label, page, expected_league=cur_lg, repeated_frame=frame)
                if res == "stopped":
                    return dict(status="stopped", starts_race=False, league=player_league.label,
                                star_up_skips=star_up_skips, attempts=attempts)
                if res in ("viewport_shifted", "ordered_resample"):
                    league_lost = True
                    break
                if isinstance(res, dict):
                    res["owned_anchor"] = bool(anchor.get("via_next_tab") and is_owned_filter_enabled_visual(frame))
                    return positions.classic(player_league.label, {**res, **position})
                rejected_on_page = True
                if not _norm_car_key(card.vehicle_title) and card.rating is not None:
                    local_nameless.add((page, card.rating))
                break  # Rebuild candidates after every detail return.

            if league_lost or rejected_on_page:
                league_retries += 1
                if league_retries <= 2 and (not league_lost or is_same_list_semantic(
                        capture_fn(context), target_league, is_dimmed_fn=nav_fast.obscured)):
                    continue
                if league_lost:
                    scan.incomplete = True
                    break

            stall = tracker.observe((), frame=frame, bgr=True)
            if stall in (SelectionStatus.PAGE_STALLED, SelectionStatus.PAGE_REVISITED):
                break
            # Swipe finger left-to-right along safe gap to scan lower-rating cars toward the left
            if page + 1 < max_pages_per_league and not _grid_swipe(context, sleep):
                scan.incomplete = True
                break
            page += 1
            league_retries = 0

        if fallback_target is None and strat.get("_car_slots"):
            chosen = numbered_search(target_league, prio_list)
            if isinstance(chosen, dict):
                return {**chosen, **position}
            if chosen is not None:
                return dict(status=chosen, starts_race=False, league=target_league.label,
                            star_up_skips=star_up_skips, attempts=attempts)

    status = "no_complete_cards" if card_counts["pages"] and not card_counts["complete"] else "no_playable_car_found"
    return dict(status=status, card_counts=card_counts, dry_cars=scan.dry_cars(), ordered_search=search_log, starts_race=False,
                league=player_league.label, star_up_skips=star_up_skips, attempts=attempts)
