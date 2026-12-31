"""Shared semantic guard, session-wide rejection keys, and 1-pass ROI detail reader for Classic.

Extracted out of ``mp_car_selection.py`` so legacy car selection stays strictly shrink-only
while sharing ``engine/page_rois.py`` (`detail` anchor ROI bundle) and ``detail_fuel_italic.py``
(Y700 16:10 italic-slash ``7/7`` -> ``717`` verification) with zero ``maa`` imports.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

import re

import numpy as np

from .. import ocr_regions
from ..button_frames import play_pulse
from ..detail_fuel_italic import detail_fuel_or_italic_rows
from ..models import League
from ..mp_card_screen import _norm_car_key, is_blueprint_modal_open
from ..mp_classic_screen import (
    MPDetailStatus,
    MP_DETAIL_PLAY_BTN_ROI_720P,
    detail_label_state,
    read_mp_detail_status,
    selected_league,
)
from ..mp_detail_match import Nameplate, detail_identity, detail_score_field, performance_gate, position_title
from ..popup_recognition import PopupObservation, classify_common_popup
from ..screen_evidence import center, compact, confidence
from ..screen_risk import PRICE_OR_CONFIRMATION, risk_words, vehicle_risk_rows
from ..viewport import REF_WIDTH, full_frame_roi, layout_of_frame, template_scales
from .page_rois import DEFAULT_ROI_PROVIDER, PAGE_ROI_TABLE, UnmappedRegion


def ultrawide_td_rois(
    rows: Sequence[Mapping[str, Any]],
    play_x: int,
    frame_shape: Sequence[int],
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]] | None:
    """Anchor TouchDrive ON/OFF lime-check ROIs on OCR '开'/'关' boxes for ultrawide (20:9) frames."""
    td_boxes: dict[str, Sequence[Any]] = {}
    for row in rows:
        token = str(row.get("text", "")).strip().upper()
        box = row.get("box")
        if (token in ("开", "ON", "关", "OFF")
                and isinstance(box, (list, tuple)) and len(box) == 4
                and 700 <= float(box[0]) < play_x and float(box[1]) >= 600):
            td_boxes[token] = box
    on_box = td_boxes.get("开") or td_boxes.get("ON")
    off_box = td_boxes.get("关") or td_boxes.get("OFF")
    if on_box is None or off_box is None or float(on_box[0]) >= float(off_box[0]):
        return None
    fh, fw = int(frame_shape[0]), int(frame_shape[1])

    def _pad(box: Sequence[Any]) -> tuple[int, int, int, int]:
        rx = max(0, int(round(float(box[0]) - 14)))
        ry = max(0, int(round(float(box[1]) - 6)))
        rw = max(1, min(fw - rx, int(round(float(box[2]) + 28))))
        rh = max(1, min(fh - ry, int(round(float(box[3]) + 12))))
        return rx, ry, rw, rh

    return _pad(on_box), _pad(off_box)


def resolve_detail_td_on(
    frame: np.ndarray,
    layout: Any,
    rows: Sequence[Mapping[str, Any]],
    play_x: int,
    on_roi: tuple[int, int, int, int],
    off_roi: tuple[int, int, int, int],
    lime_fn: Callable[[np.ndarray], float],
) -> bool | None:
    """Detect TouchDrive ON/OFF across 16:9, ultrawide 20:9 (OCR-anchored), and tall 16:10 frames."""
    tx, ty, tw, th = on_roi
    ox, oy, ow, oh = off_roi
    if layout.is_ultrawide:
        uw = ultrawide_td_rois(rows, play_x, frame.shape)
        if uw is not None:
            (tx, ty, tw, th), (ox, oy, ow, oh) = uw
        else:
            # 20:9 real UI renders TD ON at x=1021..1100, TD OFF at x=1106..1180,
            # while the 1.25x Start button extends left to x=1215 (colliding with 16:9 off_roi=1212..1280).
            # Distances from the safe right edge stay constant on the 720-high canvas.
            tx, ty = layout.point_to_canvas((REF_WIDTH - 578, 640), "right", "bottom")
            ox, oy = layout.point_to_canvas((REF_WIDTH - 494, 640), "right", "bottom")
            tw, ow, th, oh = 74, 30, 40, 40
    td_on_frac = lime_fn(frame[ty : ty + th, tx : tx + tw])
    td_off_frac = lime_fn(frame[oy : oy + oh, ox : ox + ow])
    if td_on_frac >= 0.35 and td_on_frac > td_off_frac + 0.15:
        return True
    if td_off_frac >= 0.35 and td_off_frac > td_on_frac + 0.15:
        return False
    if layout.is_ultrawide and uw is None and max(td_on_frac, td_off_frac) < .05:
        # Some wide canvases retain the compact selector. Its OFF box overlaps
        # wide Start, so only accept a distinct ON patch with a dark OFF box.
        x, y, w, h = on_roi
        a, b, c, d = off_roi
        if (lime_fn(frame[y:y+h, x:x+w]) >= .45 and lime_fn(frame[b:b+d, a:a+c]) < .05):
            return True
    if layout.is_tall:
        ch_f, cw_f = frame.shape[:2]
        for sc in template_scales(layout.canvas_height)[1:]:
            sw, sh = int(round(68 * sc)), int(round(36 * sc))
            sy = max(0, int(round(ch_f - (720 - 650) * sc)))
            stx = max(0, round(layout.x_to_canvas(REF_WIDTH - (REF_WIDTH - 820) * sc, "right")))
            sox = max(0, round(layout.x_to_canvas(REF_WIDTH - (REF_WIDTH - 892) * sc, "right")))
            on_s = lime_fn(frame[sy : min(ch_f, sy + sh), stx : min(cw_f, stx + sw)])
            off_s = lime_fn(frame[sy : min(ch_f, sy + sh), sox : min(cw_f, sox + sw)])
            if on_s >= 0.35 and on_s > off_s + 0.15:
                return True
            if off_s >= 0.35 and off_s > on_s + 0.15:
                return False
    return None


def is_same_list_semantic(
    frame: np.ndarray,
    expected_league: League | None,
    *,
    is_dimmed_fn: Callable[[np.ndarray], bool] | None = None,
) -> bool:
    """Lightweight semantic list confirmation immune to 3D card animation jitter."""
    if is_dimmed_fn and is_dimmed_fn(frame):
        return False
    if expected_league is not None and selected_league(frame) != expected_league:
        return False
    if is_blueprint_modal_open(frame, bgr=True):
        return False
    return True


def is_rejected_card(card: Any, rejected_keys: set[tuple[str, int | None]]) -> bool:
    """Return True when ``card`` matches any vehicle already rejected during this session."""
    if not rejected_keys:
        return False
    title_key = _norm_car_key(getattr(card, "vehicle_title", None))
    if not title_key:
        return False
    return (title_key, getattr(card, "rating", None)) in rejected_keys


def record_rejected_card(
    card: Any,
    rejected_keys: set[tuple[str, int | None]],
    *,
    initial_title: str | None = None,
) -> None:
    """Persist rejected vehicle keys across fast-reuse, ordered search, and main sweeps."""
    rating = getattr(card, "rating", None)
    for raw in (getattr(card, "vehicle_title", None), initial_title):
        key = _norm_car_key(raw)
        if key:
            rejected_keys.add((key, rating))


def is_play_button_pulsing(frame: np.ndarray, det: MPDetailStatus) -> bool:
    """Return True when the Start button is at or passing through its bright white-lime pulse."""
    if frame is None or not hasattr(frame, "shape"):
        return False
    px, py, pw, ph = layout_of_frame(frame).roi_xywh_to_canvas(
        MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom"
    )
    cx, cy = px + pw // 2, py + ph // 2
    if play_pulse(frame, (cx, cy)):
        return True
    patch = frame[max(0, cy - 15):min(frame.shape[0], cy + 15), max(0, cx - 54):min(frame.shape[1], cx + 54)]
    if patch.size == 0:
        return False
    b, g, r = (patch[:, :, i].astype(float) for i in range(3))
    on_the_way = (b >= 26) & (b < 230) & (g >= 238) & (np.abs(r - 195 - (b - 18) * 60 / 237) <= 12)
    return bool(det.play_button_text and on_the_way.size and float(on_the_way.mean()) >= 0.35)


def read_detail_roi_words(
    context: Any,
    frame: np.ndarray,
    ocr_fn: Callable[..., list],
    *,
    read_batch: Callable[[np.ndarray, Sequence[tuple[int, int, int, int]]], list[dict]] | None = None,
) -> list[dict]:
    """Read title, stats, score, fuel, TouchDrive, Start, wallet, and modal guard in 1 ROI pass."""
    if read_batch is not None:
        rects = DEFAULT_ROI_PROVIDER.rois_for("detail", frame)
        if rects:
            try:
                return list(read_batch(frame, rects) or ())
            except UnmappedRegion:
                pass
    return list(ocr_fn(context, frame, ocr_regions.on_frame(frame, ocr_regions.DETAIL)) or ())


def poll_classic_detail(
    context: Any,
    initial_frame: np.ndarray,
    *,
    capture_fn: Callable[[Any], np.ndarray],
    ocr_fn: Callable[..., list],
    sleep: Callable[[float], None],
    require_verified_fuel: bool,
    is_stopping: Callable[[Any], bool],
    read_batch: Callable[[np.ndarray, Sequence[tuple[int, int, int, int]]], list[dict]] | None = None,
) -> tuple[np.ndarray, list[dict], MPDetailStatus, bool]:
    """Poll 3D car-detail fade-in with 1-pass ROI bundle + shared italic-slash fuel fallback."""
    from .car_picker.mp_fastnav import lock_marker
    det_frame = initial_frame
    det_words: list[dict] = []
    det = MPDetailStatus(False, None, False, None, None, None, None, False)
    quick_recheck = False
    pending_lock = None
    for wait_idx in range(7):
        if is_stopping(context):
            return det_frame, det_words, det, True
        sleep(0.40 if wait_idx == 0 else (0.14 if quick_recheck else 0.30))
        quick_recheck = False
        det_frame = capture_fn(context)
        if is_blueprint_modal_open(det_frame, bgr=True):
            break
        if selected_league(det_frame) is not None and wait_idx < 3:
            continue
        det_words = read_detail_roi_words(context, det_frame, ocr_fn, read_batch=read_batch)
        det = read_mp_detail_status(
            det_frame, det_words, bgr=True, require_verified_fuel=require_verified_fuel,
        )
        pulse = (not det.play_button_lit) and is_play_button_pulsing(det_frame, det)
        if det.fuel_cur is None and not det.blocked_reason:
            fuel = detail_fuel_or_italic_rows(
                det_frame, det_words, det, lambda roi: ocr_fn(context, det_frame, roi), pulse=pulse,
            )
            if fuel:
                det_words = [*det_words, *fuel]
                det = read_mp_detail_status(det_frame, det_words, require_verified_fuel=True)
        if det.playable:
            break
        if det.blocked_by_star_up_or_unlock:
            if not lock_marker(det.blocked_reason):
                break
            names, rating = detail_identity(det_words, frame=det_frame)
            key = (det.blocked_reason, tuple(text for _, _, text in names), rating)
            if pending_lock == key:
                break
            pending_lock, quick_recheck = key, True
            continue
        pending_lock = None
        if det.fuel_cur == 0 and det.fuel_max and det.play_button_text and not det.blocked_reason:
            break
        if (not det.blocked_reason and det.fuel_cur and det.touchdrive_on is True
                and (pulse or detail_label_state(det_frame, det_words, det.play_button_text) == "fragment"
                     or (det.play_button_lit and not det.play_button_text))):
            quick_recheck = wait_idx < 3
            continue
        if wait_idx >= 3 and (
            det.blocked_by_star_up_or_unlock
            or (det.fuel_cur is not None and det.fuel_cur == 0)
            or (det.play_button_lit and det.touchdrive_on is not None)
        ):
            break
    return det_frame, det_words, det, False


def _score_gate_for_words(
    frame: np.ndarray,
    words: Sequence[Mapping[str, Any]],
    card: Any,
    rank_catalog: Any,
    slot_model: str | None,
    detail_identity_fn: Callable[..., Any] = detail_identity,
) -> tuple[str, int | None, dict[str, Any]]:
    names, rank = detail_identity_fn(words, frame=frame)
    title = position_title(words) if slot_model else " ".join(t for _, _, t in sorted(names))
    initial_title = _norm_car_key(title)
    perf = performance_gate(rank_catalog, title, rank)
    return initial_title, rank, perf


def _is_cap_only_score(
    frame: np.ndarray,
    words: Sequence[Mapping[str, Any]],
    card: Any,
    slot_model: str | None,
    initial_title: str,
    rank: int | None,
    performance: Mapping[str, Any],
) -> bool:
    return bool(
        not slot_model and card.rating and rank and card.rating < rank
        and not performance["reason"] and rank == performance.get("max_rank")
        and initial_title == performance["model"]
        and detail_score_field(frame, words) == (rank,)
    )


def _popup_guard_payload(card: Any, overlay: Any, attempts: list[dict[str, Any]]) -> dict[str, Any]:
    return dict(
        status="detail_popup_guard", starts_race=False, attempts=attempts,
        card=card.to_dict(), popup=overlay.kind.value, popup_reason=overlay.reason,
    )


def _resolve_unknown_max(
    card: Any,
    slot_model: str | None,
    rank_catalog: Any,
    rank: int | None,
    performance: dict[str, Any],
) -> dict[str, Any]:
    if not slot_model and performance["reason"] == "unknown_max_rank" and rank and card.rating == rank:
        return performance_gate(rank_catalog, card.vehicle_title, rank)
    return performance


def _join_score(rows):
    """Join only aligned, adjacent pieces of one grouped number in the score panel."""
    pieces = sorted((r for r in rows if re.search(r"[\d,.，]", str(r.get("text")))),
                    key=lambda r: r["box"][0])
    if len(pieces) < 2:
        return rows
    token = "".join(compact(r["text"]) for r in pieces)
    if not re.fullmatch(r"\d[,.]\d{3}", token) or min(map(confidence, pieces)) < .8:
        return rows
    left, top, width, height = pieces[0]["box"]
    right = left+width
    for r in pieces[1:]:
        x, y, w, h = r["box"]
        if not -height*.4 <= x-right <= height*.6 or abs(y+h/2-top-height/2) > .4*height:
            return rows
        right = x+w
    joined = dict(text=token, box=[left, top, right-left, height], confidence=min(map(confidence, pieces)))
    return [r for r in rows if r not in pieces]+[joined]


def _detail_evidence(frame, words, card, attempts, read):
    """Guard the entire observation first. Only clean identity panels can supply missing text."""
    if overlay := classify_common_popup(words, frame=frame, allow_settlement=True):
        return words, _popup_guard_payload(card, overlay, attempts)
    if not hasattr(frame, "shape"):
        return words, None
    panel = PopupObservation(frame, words)
    det = read_mp_detail_status(frame, words)
    def blocked():
        return words, dict(status="detail_popup_guard", starts_race=False, card=card.to_dict(),
                           popup_reason="unverified_spend", attempts=attempts)
    if (panel.purchase_visual or risk_words(vehicle_risk_rows(words, frame))
            or str(det.blocked_reason).startswith(("currency_guard:", "spend_prompt", "forbidden_button:"))):
        return blocked()
    if not det.playable or panel.dimmed or panel.close_evidence.candidate:
        return words, None
    layout = layout_of_frame(frame)
    for anchor in PAGE_ROI_TABLE["detail"].rois:
        if anchor.name not in {"detail_title", "detail_score"}:
            continue
        bounds = anchor.project(layout, frame.shape)
        if not bounds:
            continue
        l, t, r, b = bounds
        def inside(row):
            point = center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
            return point and l <= point[0] < r and t <= point[1] < b
        prior = [row for row in words if inside(row)]
        title = anchor.name == "detail_title"
        if title:
            old = _norm_car_key(" ".join(s for _, _, s in sorted(detail_identity(prior, frame=frame)[0])))
            if old and old == _norm_car_key(card.vehicle_title):
                continue
        elif Nameplate.read(prior, frame=frame).conflict:
            continue
        elif detail_score_field(frame, prior) and sum(bool(re.search(r"\d", x["text"])) for x in prior) == 1:
            continue
        local = list(read((l, t, r-l, b-t)) or ())
        if risk_words(local) or PRICE_OR_CONFIRMATION.search("".join(compact(x["text"]) for x in local)):
            return blocked()
        local = [row for row in local if inside(row)]
        if title:
            new = _norm_car_key(" ".join(s for _, _, s in sorted(detail_identity(local, frame=frame)[0])))
            if not new or not new.startswith(old or "") or len(new) <= len(old or ""):
                continue
        else:
            local = _join_score(local)
            score = detail_score_field(frame, local)
            if not score or (card.rating and score[0] != card.rating):
                continue
        words = [row for row in words if not inside(row)]+local
    return words, None


def verify_classic_detail_identity(
    context: Any,
    card: Any,
    det_frame: np.ndarray,
    det_words: list[dict],
    *,
    rank_catalog: Any,
    slot_model: str | None,
    league_label: str,
    capture_fn: Callable[[Any], np.ndarray],
    ocr_fn: Callable[..., list],
    sleep: Callable[[float], None],
    is_stopping: Callable[[Any], bool],
    attempts: list[dict[str, Any]],
    detail_identity_fn: Callable[..., Any] = detail_identity,
    read_batch: Callable[[np.ndarray, Sequence[tuple[int, int, int, int]]], list[dict]] | None = None,
) -> tuple[np.ndarray, list[dict], str | None, int | None, dict[str, Any] | None, dict[str, Any] | str | None]:
    """Verify car title, rating, and popups reusing ``det_words`` before any fallback OCR."""
    fresh, full_words = det_frame, det_words
    initial_title: str | None = None
    rank: int | None = None
    performance: dict[str, Any] | None = None
    pending_cap: tuple[str, int] | None = None
    start_idx = 0
    use_full = read_batch is None

    full_words, guard = _detail_evidence(fresh, full_words, card, attempts, lambda roi: ocr_fn(context, fresh, roi))
    if guard:
        return fresh, full_words, None, None, None, guard
    if not slot_model:
        initial_title, rank, performance = _score_gate_for_words(
            fresh, full_words, card, rank_catalog, slot_model, detail_identity_fn,
        )
        cap_only = _is_cap_only_score(fresh, full_words, card, slot_model, initial_title, rank, performance)
        performance = _resolve_unknown_max(card, slot_model, rank_catalog, rank, performance)
        if rank is not None and not cap_only and performance["reason"] not in ("unknown_max_rank", "rating_unverified"):
            return fresh, full_words, initial_title, rank, performance, None
        if cap_only and rank is not None:
            pending_cap = (initial_title, rank)
            start_idx = 1
            sleep(0.2)
        elif rank is None and not initial_title:
            use_full = True

    for rank_read in range(start_idx, 3):
        if is_stopping(context):
            return fresh, full_words, initial_title, rank, performance, "stopped"
        fresh = capture_fn(context)
        full_words = (
            list(ocr_fn(context, fresh, full_frame_roi(fresh)) or ())
            if use_full else read_detail_roi_words(context, fresh, ocr_fn, read_batch=read_batch)
        )
        full_words, guard = _detail_evidence(fresh, full_words, card, attempts, lambda roi: ocr_fn(context, fresh, roi))
        if guard:
            return fresh, full_words, initial_title, rank, performance, guard
        initial_title, rank, performance = _score_gate_for_words(
            fresh, full_words, card, rank_catalog, slot_model, detail_identity_fn,
        )
        if rank_read == 0 and _is_cap_only_score(fresh, full_words, card, slot_model, initial_title, rank, performance):
            pending_cap = (initial_title, rank)
            sleep(0.2)
            continue
        if pending_cap:
            if (initial_title != pending_cap[0] or rank != card.rating
                    or detail_score_field(fresh, full_words) != (card.rating, pending_cap[1])
                    or performance.get("model") != initial_title):
                return fresh, full_words, initial_title, rank, performance, dict(
                    status="position_detail_changed", starts_race=False, attempts=attempts,
                    card=card.to_dict(), league=league_label,
                )
            if rank_read < 2:
                sleep(0.16)
                continue
            performance["cap_rechecked"] = True
        performance = _resolve_unknown_max(card, slot_model, rank_catalog, rank, performance)
        if performance["reason"] not in ("unknown_max_rank", "rating_unverified"):
            break
        use_full = True
        if rank_read < 2:
            sleep(0.12 if rank and rank >= 1000 and rank == card.rating else 0.2)
    return fresh, full_words, initial_title, rank, performance, None
