"""Read the Duel home card's complete zone label without game input."""
from __future__ import annotations

import math
import time
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any

import numpy as np

from .mp_hub import hub_canvas, read_hub, selected_tab_fractions
from .selection_runtime import frame_of, ocr_roi
from .viewport import action_layout, full_frame_roi, layout_of_frame, snapshot_canvas
from .vision import stable_control

HOME_ROI = (70, 350, 1140, 360)
ZONE_LABELS = {"赛区V": "五区", "赛区IV": "四区"}
MAX_ERRORS = 10

# Support both weekday 3-card layout (classic x≈226..484, duel x≈798..1056)
# and weekend 4-card layout (classic x≈82..340, weekend series inserted, duel x≈939..1197).
_LEFT_ANCHOR_BOUNDS = (80, 420, 480, 485)
_RIGHT_ANCHOR_BOUNDS = (800, 380, 1196, 445)
_ZONE_LINE_BOUNDS = (850, 430, 1190, 485)
_DUEL_ZONE_MAX_DX = 140.0


def _text(value: Any) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split()) if isinstance(value, str) else ""


def _box(
    value: Any,
    *,
    max_width: int = 1280,
    max_height: int = 720,
) -> tuple[float, float, float, float] | None:
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        return None
    if any(isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) for v in value):
        return None
    x, y, w, h = map(float, value)
    return (x, y, w, h) if w > 0 and h > 0 and 0 <= x < x+w <= max_width and 0 <= y < y+h <= max_height else None


def _in(box: tuple[float, float, float, float], bounds: tuple[int, int, int, int]) -> bool:
    x, y, w, h = box
    left, top, right, bottom = bounds
    return left <= x and top <= y and x+w <= right and y+h <= bottom


def _result(status: str, reason: str, zone: str | None, evidence: dict[str, Any]) -> dict[str, Any]:
    return {"status": status, "reason": reason, "zone_verified": status == "verified",
            "selected_zone": zone if status == "verified" else None,
            "evidence": evidence, "read_only": True,
            "selection_attempted": False, "starts_race": False}


def _join_zone(rows, layout):
    """Join only a single adjacent suffix on the same baseline as the zone prefix."""
    prefixes, suffixes = [], []
    roman = {"4": "IV", "5": "V", "IV": "IV", "V": "V"}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        text = _text(row.get("text"))
        score = row.get("confidence")
        if type(score) not in (float, int) or not (.75 if text in roman else .90) <= score <= 1:
            continue
        box = _box(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        if box and text == "赛区":
            prefixes.append((row, box))
        elif box and text in roman:
            suffixes.append((row, box, roman[text]))
    if len(prefixes) != 1:
        return rows
    prefix, (x, y, w, h) = prefixes[0]
    matches = [(row, box, numeral) for row, box, numeral in suffixes
               if -.25*h <= box[0]-x-w <= .75*h and abs(box[1]+box[3]/2-y-h/2) <= .4*h
               and .5*h <= box[3] <= 1.5*h and box[2] <= 1.8*h]
    if len(matches) != 1:
        return rows
    suffix, (a, b, width, height), numeral = matches[0]
    joined = dict(prefix, text="赛区"+numeral, confidence=min(prefix["confidence"], suffix["confidence"]),
                  box=[x, min(y, b), a+width-x, max(y+h, b+height)-min(y, b)])
    return [joined if row is prefix else row for row in rows if row is not suffix]


def observe_home_zone(frame: Any, *, ocr: Iterable[Any]) -> dict[str, Any]:
    """Require left/right card anchors, white selected tab, and one complete zone line.

    Coordinates refer to the isotropic Expand canvas (1280xH or Wx720); OCR boxes
    are absolute. Repeated rows at the same physical box are harmless. Another
    qualified zone line anywhere in the right card is a conflict, including an
    unsupported one.
    """
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3:
        return _result("rejected", "unsupported_size", None, {})
    fh, fw = frame.shape[:2]
    if fw < 900 or fh < 540 or fw <= fh:
        return _result("rejected", "unsupported_size", None, {})
    try:
        canvas, rows = hub_canvas(frame, list(ocr))
    except (TypeError, ValueError):
        return _result("rejected", "invalid_ocr", None, {})
    layout = action_layout(canvas)
    if not layout:
        return _result("rejected", "unsupported_size", None, {})
    # The selected 多人游戏 tile has a broad white interior in both frozen
    # native samples; the neighboring club tile is dark. No OCR text alone
    # can pass the page gate.
    white_fraction, neighbor = selected_tab_fractions(canvas)
    evidence: dict[str, Any] = {"selected_tab_white_fraction": round(white_fraction, 4),
                                "neighbor_white_fraction": round(neighbor, 4), "rows": []}
    if white_fraction < .65 or neighbor > .55 or white_fraction-neighbor < .30:
        return _result("rejected", "multiplayer_tab_not_selected", None, evidence)
    from .screen_evidence import Evidence, only

    original = rows
    rows = _join_zone(original, layout)
    panel = Evidence.for_frame(rows, canvas)
    hub = read_hub(panel, canvas)
    if white_fraction < .80 or neighbor > .35:
        # A passing sheen can obscure part of the selected tab. Require its
        # full caption and the complete multiplayer hub in that case.
        center, height = layout.canvas_width / 2, layout.canvas_height
        band = (center+.04*height, .86*height, center+.32*height, .99*height)
        caption = "".join(word.text for word in sorted(panel.region(band, .90), key=lambda word: word.y))
        if not hub or not hub.world or caption != "多人游戏":
            return _result("rejected", "multiplayer_tab_not_selected", None, evidence)
    if hub and hub.world:
        # Expanded cards can straddle both legacy crop edges. Verify the whole column instead.
        world = only(w for w in panel.words if w.text == "世界系列赛")
        zones = {w for w in panel.words if w.text.startswith("赛区") or
                 (w.text in {"V", "IV", "VI", "V1"} and abs(w.x-hub.arena.x) <= _DUEL_ZONE_MAX_DX)}
        zone = only(zones)
        threshold = .75 if rows is not original else .90
        if (not world or not zone or zone.text not in ZONE_LABELS or world.score < .9 or zone.score < threshold
                or abs(zone.x-hub.arena.x) > 24 or not 21 <= zone.y-hub.arena.y <= 55):
            return _result("rejected", "zone_missing_or_conflicting", None, evidence)
        evidence.update(left_anchor=True, right_anchor=True, layout_mode=f"{len(hub.centers)+1}_card",
                        classic_card_center=list(world.point), duel_card_center=list(hub.arena.point),
                        zone_lines=[zone.text])
        return _result("verified", "home_zone_verified", ZONE_LABELS[zone.text], evidence)
    return _boxed_zone(rows, layout, evidence)


def _boxed_zone(rows, layout, evidence):
    """Keep the strict full-box gate for partial three/four-card observations."""
    left_bounds = layout.bounds_ltrb_to_canvas(_LEFT_ANCHOR_BOUNDS, "center", v_anchor="center")
    right_bounds = layout.bounds_ltrb_to_canvas(_RIGHT_ANCHOR_BOUNDS, "center", v_anchor="center")
    zone_bounds = layout.bounds_ltrb_to_canvas(_ZONE_LINE_BOUNDS, "center", v_anchor="center")
    four_card_x = layout.x_to_canvas(1000.0, "center")
    seen: set[tuple[str, tuple[float, float, float, float]]] = set()
    left = right = False
    left_box: tuple[float, float, float, float] | None = None
    right_box: tuple[float, float, float, float] | None = None
    zone_entries: list[tuple[str, tuple[float, float, float, float]]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        raw_score = row.get("confidence")
        box = _box(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        if (isinstance(raw_score, bool) or not isinstance(raw_score, (int, float))
                or not math.isfinite(raw_score) or raw_score < .85 or raw_score > 1 or box is None):
            continue
        label = _text(row.get("text"))
        if not label or (label, box) in seen:
            continue
        seen.add((label, box))
        if label == "世界系列赛" and _in(box, left_bounds):
            left = True
            if left_box is None:
                left_box = box
            evidence["rows"].append({"role": "left", "text": label, "box": list(box)})
        elif label == "对决" and _in(box, right_bounds):
            right = True
            if right_box is None:
                right_box = box
            evidence["rows"].append({"role": "right", "text": label, "box": list(box)})
        elif _in(box, zone_bounds) and (label.startswith("赛区") or label in ("V", "IV", "VI", "V1")):
            zone_entries.append((label, box))
            evidence["rows"].append({"role": "zone", "text": label, "box": list(box)})
    zone_lines = [label for label, _ in zone_entries]
    if left_box is not None:
        left_cx = left_box[0] + left_box[2] / 2.0
        left_cy = left_box[1] + left_box[3] / 2.0
        evidence["classic_card_center"] = [int(round(left_cx)), int(round(left_cy))]
    if right_box is not None:
        right_cx = right_box[0] + right_box[2] / 2.0
        right_cy = right_box[1] + right_box[3] / 2.0
        evidence["duel_card_center"] = [int(round(right_cx)), int(round(right_cy))]
        evidence["layout_mode"] = "4_card" if right_cx >= four_card_x else "3_card"
    evidence.update(left_anchor=left, right_anchor=right, zone_lines=zone_lines)
    if not left or not right or right_box is None:
        return _result("rejected", "home_card_anchors_missing", None, evidence)
    right_cx = right_box[0] + right_box[2] / 2.0
    aligned_zones = [
        label for label, zbox in zone_entries
        if abs((zbox[0] + zbox[2] / 2.0) - right_cx) <= _DUEL_ZONE_MAX_DX
    ]
    if len(aligned_zones) != len(zone_entries) or len(set(aligned_zones)) != 1 or not aligned_zones:
        return _result("rejected", "zone_missing_or_conflicting", None, evidence)
    label = aligned_zones[0]
    if label not in ZONE_LABELS:
        return _result("rejected", "zone_label_invalid", None, evidence)
    return _result("verified", "home_zone_verified", ZONE_LABELS[label], evidence)


def duel_home_rank(frame, rows, target):
    """Read the arena card alone. A neighbor's rank never establishes arena eligibility."""
    return home_badge(frame, rows, target)[0]


def home_badge(frame, rows, target):
    import re
    from .screen_evidence import Evidence, only
    from .screen_risk import PRICE_OR_CONFIRMATION, risk_words

    frame, rows = hub_canvas(frame, rows)
    if not target or risk_words(rows):
        return None, None
    ev = Evidence.for_frame(_join_zone(rows, layout_of_frame(frame)), frame)
    if PRICE_OR_CONFIRMATION.search(ev.all_text):
        return None, None
    hub = read_hub(ev, frame)
    if not hub or hub.arena.point != tuple(target):
        return None, None
    x, y = target
    pitch = (hub.arena.x-hub.left.x) / len(hub.centers)
    expanded = .60*pitch > 171 + 16
    cy = y - (round(.60*pitch) if expanded else 171)
    badge = only(ev.region((x-119, cy-31, x+120, y-142), 0))
    if (not badge or badge.score < .90 or abs(badge.x-x) > 27
            or abs(badge.y-cy) > 16):
        return None, None
    cy = round(badge.y) if expanded else y-170
    if badge.text in ("未取得排名", "UNRANKED"):
        return "unranked", cy
    if re.fullmatch(r"第[1-9][0-9]{0,5}名", badge.text):
        return badge.text, cy
    return None, None


def read_stable_home_zone(context: Any, *, attempts: int = 20,
                          timeout: float = 30.0, interval: float = .3) -> dict[str, Any]:
    if type(attempts) is not int or not 2 <= attempts <= 120:
        raise ValueError("attempts must be a plain integer in 2..120")
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or not 0 < timeout <= 30):
        raise ValueError("timeout must be finite and in (0, 30]")
    if (isinstance(interval, bool) or not isinstance(interval, (int, float))
            or not math.isfinite(interval) or not 0 <= interval <= 1):
        raise ValueError("interval must be finite and in [0, 1]")
    started = time.monotonic()
    deadline = started + timeout
    previous = last_frame = None
    latest = None
    errors: list[str] = []
    samples = 0
    for index in range(attempts):
        if time.monotonic() >= deadline:
            break
        samples += 1
        try:
            frame = frame_of(context)
            frame, rows = hub_canvas(frame, ocr_roi(context, frame, full_frame_roi(frame)))
            latest = observe_home_zone(frame, ocr=rows)
            zone = latest["selected_zone"] if latest["zone_verified"] else None
            evidence = latest["evidence"]
            target = evidence.get("duel_card_center")
            key = (zone, layout_of_frame(frame), evidence.get("layout_mode"), target)
            if zone is not None and target and key == previous and stable_control(
                    (last_frame, frame), (target[1]-16, target[0]-42, 84, 32)):
                return {**latest, "stable": True, "samples": samples, "latest": latest,
                        "errors": errors, "elapsed_seconds": round(time.monotonic()-started, 3),
                        "source": "runtime_capture"}
            previous = key
            last_frame = snapshot_canvas(frame) if zone else None
        except Exception as error:  # a failed frame breaks the consecutive pair
            previous = None
            if len(errors) < MAX_ERRORS:
                errors.append(f"{type(error).__name__}: {error}")
        if index + 1 < attempts:
            time.sleep(interval)
    return {"status": "unverified", "reason": "home_zone_unstable",
            "zone_verified": False, "stable": False, "selected_zone": None,
            "samples": samples, "latest": latest, "errors": errors,
            "elapsed_seconds": round(time.monotonic()-started, 3),
            "source": "runtime_capture", "read_only": True,
            "selection_attempted": False, "starts_race": False}
