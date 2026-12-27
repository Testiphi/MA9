"""Local-ROI vehicle card reader for ``engine/car_picker/``.

Combines general catalog + card-border detection (``vehicle_screen``) with
D-class Daily Car Loot artwork templates (``daily_loot/{ktm,leaf,zl1,ds}.png``),
fuel-pill verification, star-slot counting, and lock/upgrade ribbon vetoes.
Any unreadable or conflicting field sets ``uncertain=True, playable=False``.
"""
from __future__ import annotations

import csv
from pathlib import Path
import re
from typing import Any, Callable, Mapping

import cv2
import numpy as np

from ...daily_event_screen import catalog as load_vehicle_catalog, image_folder, template_peak
from ...screen_evidence import Evidence, only, words_in
from ...vehicle_screen import (
    card_patch,
    card_region,
    card_roi,
    current_score,
    detect_cards,
    read_page,
)
from ...viewport import layout_of_frame, template_scales
from .policy import DEFAULT_LOOT_TITLES, canonical_car_key
from .types import CarCandidate

_BLOCKED = re.compile(r"升星|升级|解锁|锁定|未拥有|尚未获得|钥匙|购买|补充|加油|补油|门票|不可用|缺少|广告")
_FUEL_FRACTION = re.compile(r"(\d{1,2})\s*[/／|｜Il]\s*(\d{1,2})")
_LOOT_KEYS: tuple[str, ...] = ("ktm", "leaf", "ds", "zl1")


def load_picker_catalog(root: Path) -> Mapping[str, dict[str, Any]]:
    """Load vehicle catalog enriched with max score and max stars from CN rank CSV."""
    csv_candidates = (
        Path(root) / "data/sources/cn_max_rank_catalog.csv",
        Path(root) / "data/sources/国服_a9mmgj_top.csv",
    )
    csv_path = next((p for p in csv_candidates if p.is_file()), None)
    limits: dict[tuple[str, str], tuple[int, int]] = {}
    if csv_path is not None:
        with csv_path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                stars_raw = row.get("stars") or row.get("max_stars") or ""
                max_stars = int(stars_raw) if str(stars_raw).strip().isdigit() else 0
                limits[(row["title"], row["class"])] = (int(row["score"]), max_stars)
    out: dict[str, dict[str, Any]] = {}
    for car in load_vehicle_catalog(root):
        lim = limits.get((car["title"], car["class"]))
        max_score = lim[0] if lim else int(car.get("max_rank") or 0)
        max_stars = (lim[1] if lim and lim[1] else int(car.get("max_stars") or car.get("stars") or 0)) or None
        out[str(car["id"])] = {**car, "maximum": max_score or None, "max_stars": max_stars}
    return out


def _parse_fuel_detail(text: str) -> tuple[tuple[int, int] | None, bool]:
    """Return ``((cur, cap), inferred_slash)``.

    Explicit slash variants (`/` `／` `|` `｜` `I` `l`) set ``inferred_slash=False``.
    When an italic `/` is misread as `1` (3..5 digits), accept ONLY when there is a
    unique valid ``(cur, cap)`` split satisfying ``0 <= cur <= cap <= 12`` and ``cap >= 3``.
    """
    raw = text.strip()
    match = _FUEL_FRACTION.fullmatch(raw)
    if match:
        cur, cap = int(match.group(1)), int(match.group(2))
        if 0 <= cur <= cap <= 12 and cap > 0:
            return (cur, cap), False
        return None, False
    if raw.isdigit() and 3 <= len(raw) <= 5:
        hits: set[tuple[int, int]] = set()
        for idx in range(1, len(raw) - 1):
            if raw[idx] != "1":
                continue
            left, right = raw[:idx], raw[idx + 1:]
            if not (1 <= len(left) <= 2 and 1 <= len(right) <= 2):
                continue
            if (len(left) == 2 and left[0] == "0") or (len(right) == 2 and right[0] == "0"):
                continue
            cur, cap = int(left), int(right)
            if 0 <= cur <= cap <= 12 and cap >= 3:
                hits.add((cur, cap))
        if len(hits) == 1:
            return next(iter(hits)), True
    return None, False


def _parse_fuel(text: str) -> tuple[int, int] | None:
    return _parse_fuel_detail(text)[0]


def _has_fuel_slash_ink(frame: np.ndarray, box: tuple[int, int, int, int]) -> bool:
    """Verify rendered dark-on-lime fuel text contains a slanted inner `/` component."""
    patch = card_patch(frame, box, 30, 188, 54, 28)
    if patch.size == 0:
        return False
    b, g, r = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
    dark = ((r < 90) & (g < 110) & (b < 95)).astype(np.uint8)
    if int(np.count_nonzero(dark)) < 15:
        return True  # Flat synthetic pill without rendered glyph pixels relies on lime ratio.
    _, _, stats, _ = cv2.connectedComponentsWithStats(dark)
    comps = sorted(
        (int(x), int(y), int(w), int(h), int(a))
        for x, y, w, h, a in stats[1:]
        if h >= 8 and a >= 10
    )
    if len(comps) < 3:
        return False
    for x, y, w, h, _ in comps[1:-1]:
        ys, xs = np.where(dark[y:y + h, x:x + w] > 0)
        top_mask, bot_mask = ys < h * 0.35, ys > h * 0.65
        if top_mask.any() and bot_mask.any() and float(xs[top_mask].mean() - xs[bot_mask].mean()) >= 2.0:
            return True
    return False


def _lime_ratio(patch: np.ndarray) -> float:
    if patch.size == 0:
        return 0.0
    b, g, r = np.moveaxis(patch[:, :, :3], 2, 0)
    return float(((g >= 175) & (r >= 105) & (b <= 115)).mean())


def _pink_empty_ratio(patch: np.ndarray) -> float:
    if patch.size == 0:
        return 0.0
    b, g, r = (patch[:, :, i].astype(np.int16) for i in range(3))
    return float(((r >= 185) & (g <= 85) & (b <= 155) & ((r - g) >= 120)).mean())


def is_regulated_ribbon(frame: np.ndarray, box: tuple[int, int, int, int], labels: str = "") -> bool:
    """Return True for orange ``规定车辆`` free-trial top ribbons (playable, never a warning)."""
    if "规定车辆" in labels:
        return True
    patch = card_patch(frame, box, 8, 3, 183, 22)
    if patch.size == 0:
        return False
    b, g, r = np.moveaxis(patch[:, :, :3], 2, 0)
    return float(((r >= 180) & (g >= 75) & (g <= 155) & (b <= 85)).mean()) >= 0.45


def _card_warning_ribbon(frame: np.ndarray, box: tuple[int, int, int, int]) -> bool:
    if is_regulated_ribbon(frame, box):
        return False
    patch = card_patch(frame, box, 8, 3, 183, 22)
    if patch.size == 0:
        return False
    b, g, r = np.moveaxis(patch[:, :, :3], 2, 0)
    return float(((b < 44) & (g > 174) & (r > 160)).mean()) > 0.55


def _count_card_stars(
    frame: np.ndarray,
    box: tuple[int, int, int, int],
    max_stars: int | None,
    *,
    score: int | None = None,
    max_score: int | None = None,
) -> int | None:
    if not max_stars or max_stars <= 0:
        return None
    x, y, _, h = box
    scale = h / 227.0
    fh, fw = frame.shape[:2]
    r_half = max(5, round(5 * scale))
    y0 = max(0, round(y + 12 * scale))
    y1 = min(fh, round(y + 25 * scale))
    if y1 <= y0:
        return None
    lit = 0
    min_px = max(18, round(18 * scale))
    for idx in range(max_stars):
        cx = round(x + (17 + 19 * idx) * scale)
        x0, x1 = max(0, cx - r_half), min(fw, cx + r_half + 1)
        patch = frame[y0:y1, x0:x1]
        if patch.size == 0:
            return None
        b, g, r = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
        star_px = (r >= 215) & (g >= 188) & (b <= 215) & ((r.astype(np.int16) - b.astype(np.int16)) >= 25)
        if int(np.count_nonzero(star_px)) >= min_px:
            lit += 1
    if score is not None and max_score is not None and score == max_score > 0 and lit == max_stars - 1:
        lit = max_stars
    return lit


def _read_card_fuel(
    ev: Evidence,
    frame: np.ndarray,
    box: tuple[int, int, int, int],
    read_number: Callable[[tuple[int, int, int, int]], str],
) -> tuple[tuple[int, int] | None, bool]:
    """Return ``((fuel, capacity), conflict_or_uncertain)``."""
    area = card_region(box, 6, 177, 97, 224)
    parsed_words = [(t, *_parse_fuel_detail(t)) for t, _, _ in words_in(ev, area, 0.0)]
    seen = {pair for _, pair, _ in parsed_words if pair is not None}
    if len(seen) > 1:
        return None, True
    observed = only(seen)
    obs_inferred = bool(observed is not None and all(inf for _, p, inf in parsed_words if p == observed))
    local_roi = card_roi(box, 30, 183, 45, 35)
    local, local_inferred = _parse_fuel_detail(read_number(local_roi) or "")
    if observed is not None and local is not None and observed != local:
        return None, True
    strong_obs = observed is not None and any(_parse_fuel(t) == observed for t, _, _ in words_in(ev, area, 0.70))
    if strong_obs and (not obs_inferred or local == observed or local is None):
        pair = observed
        inferred = obs_inferred and not (local == observed and not local_inferred)
    else:
        pair, inferred = local, local_inferred
    pill = card_patch(frame, box, 12, 190, 68, 24)
    lime = _lime_ratio(pill)
    if pair is not None:
        if pair[0] == 0:
            confirmed_zero = (local == pair) or (lime < 0.20)
            return (pair, False) if confirmed_zero else (None, True)
        if inferred:
            if lime < 0.35 or not _has_fuel_slash_ink(frame, box):
                return None, True
            return pair, False
        return (pair, False) if lime >= 0.25 else (None, True)
    has_digits = any(re.search(r"\d", t) for t, _, _ in parsed_words) or bool(re.search(r"\d", read_number(local_roi) or ""))
    if not has_digits and lime < 0.05 and _pink_empty_ratio(pill) >= 0.30:
        return (0, 0), False
    return None, True


def _read_card_score(
    ev: Evidence,
    box: tuple[int, int, int, int],
    max_score: int | None,
    read_number: Callable[[tuple[int, int, int, int]], str],
) -> tuple[int | None, bool]:
    area = card_region(box, 10, 28, 201, 86)
    # A stock car can show a three-digit current score beside a four-digit cap.
    # Never let a detached right-hand cap become the performance of the car.
    low = {int(m[1]) for w in ev.region(area, .8)
           if (m := re.fullmatch(r"(\d{1,3})[/／]\d[,.]?\d{3}", w.text))}
    vals = {current_score(w.text) for w in ev.region(area, 0.0)} - {None}
    if low:
        return (only(low), False) if len(low) == 1 and not vals else (None, True)
    if len(vals) > 1:
        return None, True
    observed = only(vals)
    strong = observed is not None and any(current_score(w.text) == observed for w in ev.region(area, 0.80))
    local = None if strong else current_score(read_number(card_roi(box, 24, 34, 69, 31)) or "")
    if observed is not None and local is not None and observed != local:
        return None, True
    score = observed if strong else (local if local is not None else observed)
    if score is not None and max_score and score > max_score:
        return None, True
    return score, False


def _clear_loot_garage(frame, rows, root) -> bool:
    """The alternate grid search is only for a verified Daily Car Loot list."""
    from ...screen_risk import risk_words
    from ..evidence import Observation, Risk, assess_risk
    from ..loot_pages import loot_garage

    if not layout_of_frame(frame).is_standard_16_9 or risk_words(rows):
        return False
    obs = Observation(0, 0., frame, tuple(rows))
    if not obs.word("车辆选择", (40, 60, 375, 185)) or assess_risk(rows, frame).level != Risk.CLEAR:
        return False
    return loot_garage(obs, root=root) is not None


class CardReader:
    """Reusable local-ROI vehicle card reader for horizontal 2-row garage carousels."""

    def __init__(
        self,
        root: Path,
        *,
        grade_filter: str | None = None,
        use_loot_templates: bool = False,
        tap_offset: tuple[int, int] = (180, 118),
    ):
        self.root = Path(root)
        self.images = image_folder(self.root)
        full_cat = load_picker_catalog(self.root)
        self.catalog: dict[str, dict[str, Any]] = {
            vid: info for vid, info in full_cat.items()
            if grade_filter is None or info.get("class") == grade_filter
        }
        self._by_norm_title = {canonical_car_key(info["title"]): info for info in self.catalog.values()}
        self.use_loot_templates = use_loot_templates
        self.tap_offset = tap_offset

    def _template_hits(self, frame: np.ndarray) -> dict[str, tuple[tuple[int, int], float]]:
        if not self.use_loot_templates:
            return {}
        loot_dir = self.images / "daily_loot"
        if not loot_dir.is_dir():
            return {}
        layout = layout_of_frame(frame)
        x0, y0, x1, y1 = layout.bounds_ltrb_to_canvas((0, 190, 1280, 680), "stretch", v_anchor="center")
        fh = int(frame.shape[0])
        bounds = (x0, min(190, y0), x1, max(y1, fh - 36)) if fh > 730 else (x0, y0, x1, y1)
        hits: dict[str, tuple[tuple[int, int], float]] = {}
        for key in _LOOT_KEYS:
            try:
                peak = template_peak(frame, loot_dir, key, bounds, fixed_centers=True, unique_above=0.90)
            except Exception:
                peak = None
            if peak is not None and peak.score >= 0.90:
                hits[key] = (peak.center, float(peak.scale))
        return hits

    def _number_reader(
        self,
        frame: np.ndarray,
        reread_roi: Callable[[tuple[int, int, int, int]], list[dict]] | None,
        read_line: Callable[[tuple[int, int, int, int]], list[dict]] | None,
    ) -> Callable[[tuple[int, int, int, int]], str]:
        reader = read_line or reread_roi
        if reader is None:
            return lambda _roi: ""

        def read_num(roi: tuple[int, int, int, int]) -> str:
            rows = reader(roi) or ()
            return "".join(str(r.get("text", "")).strip() for r in rows)

        return read_num

    def _read_template_only_card(
        self,
        frame: np.ndarray,
        ev: Evidence,
        key: str,
        center: tuple[int, int],
        scale: float,
        read_num: Callable[[tuple[int, int, int, int]], str],
    ) -> CarCandidate | None:
        cx, cy = center
        fh, fw = frame.shape[:2]
        if cx < round(390 * scale) or cy < round(80 * scale):
            return None
        info = self._by_norm_title.get(key)
        title = info["title"] if info else DEFAULT_LOOT_TITLES.get(key, key)
        vid = str(info["id"]) if info else key
        max_stars = (info.get("max_stars") if info else None) or (
            4 if key == "leaf" else 3 if key in ("ktm", "zl1", "ds") else None
        )
        max_score = info.get("maximum") if info else None
        dy_b0, dy_b1 = round(95 * scale), round(128 * scale)
        dx_b0, dx_b1 = round(390 * scale), round(291 * scale)
        if cy + dy_b1 > fh or cx - dx_b1 > fw or cx - dx_b0 < 0:
            return None
        badge = frame[cy + dy_b0:cy + dy_b1, cx - dx_b0:cx - dx_b1]
        has_fuel_badge = cv2.countNonZero(cv2.inRange(badge, (0, 175, 120), (130, 255, 245))) >= 120
        box = (max(0, cx - round(384 * scale)), max(0, cy - round(95 * scale)), round(454 * scale), round(227 * scale))
        stars = _count_card_stars(frame, box, max_stars)
        tap_pt = (cx - round(200 * scale), cy)
        labels = "".join(t for t, _, _ in words_in(ev, (box[0], box[1], box[0] + box[2], box[1] + box[3]), 0.0))
        if _BLOCKED.search(labels) or _card_warning_ribbon(frame, box):
            return CarCandidate(vid, title, None, max_score, 0, None, stars, max_stars, tap_pt, box,
                                playable=False, uncertain=False, reason="locked_or_upgrade")
        score, conflict = _read_card_score(ev, box, max_score, read_num)
        if has_fuel_badge:
            return CarCandidate(vid, title, score, max_score, 1, None, stars, max_stars, tap_pt, box,
                                playable=not conflict, uncertain=conflict,
                                reason="score_conflict" if conflict else "template_ready")
        # Without green fuel badge, verify explicit 0/cap before calling it empty vs uncertain.
        fuel_area = card_region(box, 6, 177, 110, 226)
        parsed = {_parse_fuel(t) for t, _, _ in words_in(ev, fuel_area, 0.70)} - {None}
        only_fuel = only(parsed)
        if only_fuel is not None and only_fuel[0] == 0:
            return CarCandidate(vid, title, score, max_score, 0, only_fuel[1], stars, max_stars, tap_pt, box,
                                playable=False, uncertain=False, reason="no_fuel")
        return CarCandidate(vid, title, score, max_score, None, None, stars, max_stars, tap_pt, box,
                            playable=False, uncertain=True, reason="fuel_unverified")

    def read_visible(
        self,
        frame: np.ndarray,
        rows: tuple[dict, ...] | list[dict],
        *,
        reread_roi: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
        read_line: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
        slot_offset: int = 0,
    ) -> tuple[CarCandidate, ...]:
        """Inspect all complete vehicle cards in ``frame`` and return ordered ``CarCandidate`` items."""
        if frame is None or not hasattr(frame, "shape"):
            return ()
        row_list = list(rows)
        ev = Evidence.for_frame(row_list, frame)
        read_num = self._number_reader(frame, reread_roi, read_line)
        tmpl_hits = self._template_hits(frame)
        used_tmpls: set[str] = set()
        boxes = detect_cards(frame)
        paired = self.use_loot_templates and not boxes and not tmpl_hits and _clear_loot_garage(frame, row_list, self.root)
        records = (read_page(frame, row_list, list(self.catalog.values()), retry_ocr=reread_roi, paired_loot=paired)
                   if boxes or paired else [])

        # Order column-major (left-to-right, top-to-bottom) matching Asphalt 9 1-based slot numbering.
        records_sorted = sorted(records, key=lambda rec: (rec["card"][0] // 40, rec["card"][1]))
        candidates: list[CarCandidate] = []
        for idx, rec in enumerate(records_sorted, start=1):
            box = tuple(rec["card"])
            x, y, w, h = box
            tap_pt = tuple(card_roi(box, self.tap_offset[0], self.tap_offset[1], 0, 0)[:2])
            slot = slot_offset + idx
            veh = rec.get("vehicle")
            matched_tmpl = next(
                (k for k, (pt, _) in tmpl_hits.items() if x <= pt[0] <= x + w and y <= pt[1] <= y + h),
                None,
            )
            if matched_tmpl:
                used_tmpls.add(matched_tmpl)
            if veh and veh.get("confidence", 0.0) >= 0.87:
                vid = str(veh["id"])
                cat_entry = self.catalog.get(vid, {})
                title = cat_entry.get("title") or veh.get("title")
                if matched_tmpl and canonical_car_key(title) != matched_tmpl:
                    candidates.append(CarCandidate(None, title, None, None, None, None, None, None, tap_pt, box,
                                                   playable=False, uncertain=True, reason="identity_conflict", slot=slot))
                    continue
            elif matched_tmpl:
                cat_entry = self._by_norm_title.get(matched_tmpl, {})
                vid = str(cat_entry.get("id") or matched_tmpl)
                title = cat_entry.get("title") or DEFAULT_LOOT_TITLES.get(matched_tmpl, matched_tmpl)
            else:
                candidates.append(CarCandidate(None, None, None, None, None, None, None, None, tap_pt, box,
                                               playable=False, uncertain=True, reason="identity_unknown", slot=slot))
                continue

            max_score = cat_entry.get("maximum")
            max_stars = cat_entry.get("max_stars")
            labels = "".join(t for t, _, _ in words_in(ev, (x, y, x + w, y + h), 0.0))
            if _BLOCKED.search(labels) or _card_warning_ribbon(frame, box):
                stars = _count_card_stars(frame, box, max_stars)
                candidates.append(CarCandidate(vid, title, None, max_score, 0, None, stars, max_stars, tap_pt, box,
                                               playable=False, uncertain=False, reason="locked_or_upgrade", slot=slot))
                continue

            fuel_pair, fuel_bad = _read_card_fuel(ev, frame, box, read_num)
            score, score_bad = _read_card_score(ev, box, max_score, read_num)
            stars = _count_card_stars(frame, box, max_stars, score=score, max_score=max_score)
            if fuel_bad or fuel_pair is None or score_bad:
                why = "score_conflict" if score_bad else "fuel_unverified"
                candidates.append(CarCandidate(vid, title, score, max_score, None, None, stars, max_stars, tap_pt, box,
                                               playable=False, uncertain=True, reason=why, slot=slot))
                continue

            fuel_cur, fuel_cap = fuel_pair
            candidates.append(CarCandidate(
                vid, title, score, max_score, fuel_cur, fuel_cap, stars, max_stars, tap_pt, box,
                playable=(fuel_cur > 0), uncertain=False,
                reason="ready" if fuel_cur > 0 else "no_fuel", slot=slot,
            ))

        # Include template-anchored D-class loot cards even when dark/blue border contrast hid detect_cards.
        for key, (center, scale) in tmpl_hits.items():
            if key not in used_tmpls:
                if extra := self._read_template_only_card(frame, ev, key, center, scale, read_num):
                    candidates.append(extra)
        if self.use_loot_templates:
            candidates.sort(key=lambda c: (c.box[0] // 40, c.box[1]))
        return tuple(candidates)
