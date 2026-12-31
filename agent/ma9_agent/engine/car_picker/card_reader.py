"""Local-ROI vehicle card reader for ``engine/car_picker/``.

Combines general catalog + card-border detection (``vehicle_screen``) with
D-class Daily Car Loot artwork templates (``daily_loot/{ktm,leaf,zl1,ds}.png``),
fuel-pill verification, star-slot counting, and lock/upgrade ribbon vetoes.
Any unreadable or conflicting field sets ``uncertain=True, playable=False``.
"""
from __future__ import annotations

import csv
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
import re
from typing import Any, Callable, Mapping

import cv2
import numpy as np

from ...daily_event_screen import catalog as load_vehicle_catalog, image_folder, template_peak
from ...fuel_ocr import merged_fraction
from ...screen_evidence import Evidence, only, words_in
from ...screen_risk import SPEND
from ...vehicle_screen import (
    card_patch, card_region, card_roi, column_pitch, current_score,
    detect_cards, event_card_boxes, fuel_fraction, read_card_records, score_parts,
)
from ...viewport import layout_of_frame, template_scales
from ...vision import AmbiguousTemplate
from .policy import DEFAULT_LOOT_TITLES, canonical_car_key
from .types import CarCandidate

_BLOCKED = re.compile(r"升星|升级|解锁|锁定|未拥有|尚未获得|钥匙|购买|补充|加油|补油|门票|不可用|缺少|广告")
_LOOT_KEYS: tuple[str, ...] = ("ktm", "leaf", "ds", "zl1")


def _pending_fuel(card: CarCandidate) -> CarCandidate:
    return replace(card, fuel=None, capacity=None, playable=False, uncertain=True, reason="fuel_unverified")


def _explicit_fuel(ev, box, pair):
    area = card_region(box, 6, 177, 97, 224)
    return any(fuel_fraction(t) == pair for t, _, _ in words_in(ev, area, .90))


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
    """Parse a fraction or an unambiguous italic slash misread as 1."""
    raw = "".join(text.split())
    if re.fullmatch(r"(?:19|20)\d\d(?:[/／](?:0?[1-9]|1[0-2]))?", raw):
        return None, False
    if pair := fuel_fraction(re.sub(r"(?<=\d)[|｜Il](?=\d)", "/", raw)):
        return pair, False
    # A bare digit sequence is never sufficient without the independent slash-ink check.
    inferred = merged_fraction(raw)
    return inferred, inferred is not None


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
        return False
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
        b, g, r = np.moveaxis(patch[:, :, :3].astype(np.int16), 2, 0)
        star_px = (r >= 142) & (g >= 125) & (r-b >= 25) & (g-b >= 12) & (g*4 >= 3*r)
        if int(np.count_nonzero(star_px)) >= min_px:
            lit += 1
    if score is not None and max_score is not None and score == max_score > 0 and lit == max_stars - 1:
        lit = max_stars
    return lit


def _icon_fraction(word, frame, box, read_number):
    """The detector can include the fuel can as a letter before the fraction."""
    roi = card_roi(box, 30, 183, 45, 35)
    if (word.score < .70 or word.x - word.width / 2 >= roi[0]
            or not word.text[0].isalpha() or not re.fullmatch(r"[0-9]+[/／][0-9]+", word.text[1:])):
        return None
    pair = fuel_fraction(word.text[1:])
    if (not pair or _lime_ratio(card_patch(frame, box, 12, 190, 68, 24)) < .35
            or not _has_fuel_slash_ink(frame, box)):
        return None
    local = read_number(roi)
    return pair if getattr(local, "confidence", 0) >= .90 and fuel_fraction(local) == pair else None


def _read_card_fuel(
    ev: Evidence,
    frame: np.ndarray,
    box: tuple[int, int, int, int],
    read_number: Callable[[tuple[int, int, int, int]], str],
) -> tuple[tuple[int, int] | None, bool]:
    """Return ``((fuel, capacity), conflict_or_uncertain)``."""
    area = card_region(box, 6, 177, 97, 224)
    words = [w for w in ev.region(area, 0) if re.search(r"\d", w.text)]
    values = {_parse_fuel(w.text) for w in words}
    if values == {None} and len(words) == 1:
        if pair := _icon_fraction(words[0], frame, box, read_number):
            return pair, False
    if len(values) > 1 or None in values:
        return None, True
    observed = only(values)
    if observed and _explicit_fuel(ev, box, observed):
        return observed, False
    text = read_number(card_roi(box, 30, 183, 45, 35)) or ""
    local, inferred = _parse_fuel_detail(text)
    if observed and re.search(r"\d", text) and local != observed:
        return None, True
    if fuel_fraction(text) and (local == observed or getattr(text, "confidence", 0) >= .90):
        return local, False
    pair = observed or local
    pill = card_patch(frame, box, 12, 190, 68, 24)
    if pair and (inferred or any(_parse_fuel_detail(w.text)[1] for w in words)):
        if (local == observed or any(w.score >= .70 for w in words) or getattr(text, "confidence", 0) >= .90):
            if _lime_ratio(pill) >= .35 and _has_fuel_slash_ink(frame, box):
                return pair, False
    if not words and not re.search(r"\d", text) and _lime_ratio(pill) < .05 and _pink_empty_ratio(pill) >= .30:
        return (0, 0), False
    return None, True


class _Number(str):
    """Local numeric read retaining confidence for single-source fuel verification."""
    confidence: float


def _blueprints(ev, box):
    return any((m := re.fullmatch(r"(\d{1,4})[/／](\d{1,4})", w.text)) and int(m[1]) < int(m[2]) >= 10
               for w in ev.region(card_region(box, 295, 175, 450, 225), .70))


def _locked(ev, frame, box, labels, pair):
    return bool(_BLOCKED.search(labels) or SPEND.search(labels.upper())
                or (not pair or not pair[1]) and (_blueprints(ev, box) or _card_warning_ribbon(frame, box)))


def _read_card_score(
    ev: Evidence, box: tuple[int, int, int, int], max_score: int | None,
    read_number: Callable[[tuple[int, int, int, int]], str],
) -> tuple[int | None, bool]:
    area = card_region(box, 10, 28, 201, 86)
    words = list(ev.region(area, 0))
    current_roi = card_roi(box, 24, 34, 69, 31)
    # Join only a slash-bearing cap on the same baseline. Never promote the cap.
    caps = [w for w in words if w.text.startswith(("/", "／")) and re.search(r"\d", w.text)]
    if caps:
        values = [w for w in words if score_parts(w.text)]
        if len(caps) != 1 or len(values) > 1:
            return None, True
        cap = caps[0]
        if values and (values[0].x >= cap.x or abs(values[0].y-cap.y) > box[3]*.08):
            return None, True
        value = values[0].text if values else read_number(current_roi)
        if values and values[0].score < .80 and score_parts(read_number(current_roi)) != score_parts(value):
            return None, True
        pair = score_parts((value or "") + cap.text)
        if not pair or (max_score and pair[0] > max_score):
            return None, True
        return pair[0], False
    low = {int(m[1]) for w in words if w.score >= .8
           if (m := re.fullmatch(r"(\d{1,2})[/／]\d[,.]?\d{3}", w.text))}
    def rating(word):
        # A bare three-digit read is credible only inside the current-score pill.
        if current_roi[0] <= word.x < current_roi[0]+current_roi[2] and (parts := score_parts(word.text)):
            return parts[0]
        return current_score(word.text)

    vals = {rating(w) for w in words} - {None}
    if low:
        return (only(low), False) if len(low) == 1 and not vals else (None, True)
    if len(vals) > 1:
        return None, True
    observed = only(vals)
    strong = observed is not None and any(w.score >= .80 and rating(w) == observed for w in words)
    local = None if strong else (score_parts(read_number(current_roi)) or (None,))[0]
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

    if risk_words(rows):
        return False
    obs = Observation(0, 0., frame, tuple(rows))
    if not obs.word("车辆选择", (20, 45, 570, 208), anchor="stretch") or assess_risk(rows, frame).level != Risk.CLEAR:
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
        event_grid: bool = False,
        tap_offset: tuple[int, int] = (154, 138),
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
        self.event_grid = event_grid
        # card_roi scales these local offsets by the measured card height.
        # Keep even a custom reader on the car body, away from the blueprint and fuel pill.
        tx, ty = tap_offset
        self.tap_offset = (min(168, max(140, tx)), min(150, max(125, ty)))

    def _template_hits(self, frame: np.ndarray, boxes=(), *, focus=None) -> dict[str, tuple[tuple[int, int], float]] | None:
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
        # On a measured grid the blueprints occupy only the right section of each card.
        # Keep the full-strip fallback when the border detector did not find a complete row.
        regions = [(x+int(w*.60), y, x+w, y+int(h*.9)) for x, y, w, h in boxes]
        if not regions or len(regions) < 2:
            regions = [bounds]
        for key in _LOOT_KEYS:
            # Still search the entire grid for the target, including duplicates.
            # Other models can contradict a recheck only inside the intended card.
            areas = regions if focus is None or key == focus[0] else (regions[focus[1]],)
            try:
                peaks = (template_peak(frame, loot_dir, key, area, fixed_centers=True, unique_above=.90)
                         for area in areas)
                winners = [p for p in peaks if p and p.score >= .90]
                if focus is not None and len(winners) > 1:
                    return None
                peak = only(winners)
            except AmbiguousTemplate:
                if focus is not None:
                    return None
                peak = None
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

        @lru_cache(maxsize=32)  # One frame only, including a failed priority-score retry.
        def read_num(roi: tuple[int, int, int, int]) -> str:
            rows = reader(roi) or ()
            value = _Number("".join(str(r.get("text", "")).strip() for r in rows))
            value.confidence = min((float(r.get("confidence", 0)) for r in rows), default=0)
            return value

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
        max_stars = info.get("max_stars") if info else None
        max_score = info.get("maximum") if info else None
        if cy + round(128 * scale) > fh or cx > fw or cx - round(390 * scale) < 0:
            return None
        box = (max(0, cx - round(384 * scale)), max(0, cy - round(95 * scale)), round(454 * scale), round(227 * scale))
        stars = _count_card_stars(frame, box, max_stars)
        tap_pt = card_roi(box, *self.tap_offset, 0, 0)[:2]
        labels = "".join(t for t, _, _ in words_in(ev, (box[0], box[1], box[0] + box[2], box[1] + box[3]), 0.0))
        pair, fuel_bad = _read_card_fuel(ev, frame, box, read_num)
        if _locked(ev, frame, box, labels, pair):
            return CarCandidate(vid, title, None, max_score, 0, None, stars, max_stars, tap_pt, box,
                                playable=False, uncertain=False, reason="locked_or_upgrade")
        score, conflict = _read_card_score(ev, box, max_score, read_num)
        if conflict or fuel_bad or pair is None:
            return CarCandidate(vid, title, score, max_score, None, None, stars, max_stars, tap_pt, box,
                                playable=False, uncertain=True, reason="score_conflict" if conflict else "fuel_unverified")
        fuel, cap = pair
        return CarCandidate(vid, title, score, max_score, fuel, cap, stars, max_stars, tap_pt, box,
                            playable=fuel > 0, uncertain=False, reason="ready" if fuel else "no_fuel")

    def read_visible(
        self,
        frame: np.ndarray,
        rows: tuple[dict, ...] | list[dict],
        *,
        reread_roi: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
        read_line: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
        slot_offset: int = 0,
        priority_only: bool = False,
        recheck: CarCandidate | None = None,
        focus_column: int | None = None,
    ) -> tuple[CarCandidate, ...]:
        """Read the grid, or just the same card if the new frame independently locates its box."""
        if frame is None or not hasattr(frame, "shape"):
            return ()
        if self.use_loot_templates:
            from ..menu_evidence import menu_pixels
            frame = menu_pixels(frame)
        row_list = list(rows)
        ev = Evidence.for_frame(row_list, frame)
        boxes = detect_cards(frame)
        if self.event_grid and not boxes:
            boxes = event_card_boxes(frame, row_list)
        if self.use_loot_templates and focus_column is not None and boxes:
            # A bookmark is a search hint only. Same/adjacent cards still need live evidence.
            boxes = [b for b in boxes if abs(b[0] + b[2] // 2 - focus_column) <= b[2] * 1.85]
            if not boxes:
                return ()
        focus = None
        if self.use_loot_templates and recheck is not None and len(boxes) >= 2:
            key = canonical_car_key(recheck.title)
            if key in _LOOT_KEYS and boxes.count(recheck.box) == 1:
                focus = key, boxes.index(recheck.box)
        tmpl_hits = self._template_hits(frame, boxes, focus=focus)
        if tmpl_hits is None:
            return ()
        if focus is not None:
            target, index = focus
            x, y, w, h = boxes[index]
            if any(k != target or not (x <= px < x+w and y <= py < y+h)
                   for k, ((px, py), _) in tmpl_hits.items()):
                return ()
            slot_offset += sum((bx // 40, by) < (x // 40, y) for bx, by, _, _ in boxes)
            boxes = [boxes[index]]
        paired = self.use_loot_templates and not boxes and not tmpl_hits and _clear_loot_garage(frame, row_list, self.root)
        # Include a clipped column only as lock evidence, never as a tap or slot.
        if pitch := column_pitch(boxes):
            boxes = boxes + [b for x, y, w, h in boxes if pitch-.60*w < x < pitch-.23*w
                             and _blueprints(ev, b := (x-pitch, y, w, h))]
        def records(retry):
            return read_card_records(frame, row_list, list(self.catalog.values()), retry, boxes=boxes,
                                     paired_loot=paired, retry_fuel=False) if boxes or paired else ()

        read_num = self._number_reader(frame, reread_roi, read_line)
        # Evaluate the entire screen before asking ONNX to read individual crops. A
        # verified priority candidate makes retries on unrelated cards unnecessary.
        if self.use_loot_templates:
            first = records(None)
            fast = self._candidates(frame, ev, first, tmpl_hits, lambda roi: "", slot_offset)
            if not reread_roi and not read_line:
                return fast
            if ready := self._ready_priority(frame, ev, fast, read_num):
                return ready
            if priority_only or not any(c.uncertain or c.playable and (c.score is None or
                       not _explicit_fuel(ev, c.box, (c.fuel, c.capacity))) for c in fast):
                return fast
        return self._candidates(frame, ev, records(reread_roi), tmpl_hits, read_num, slot_offset)

    @staticmethod
    def _ready_priority(frame, ev, candidates, read_num):
        """Only the priority car's missing numbers can justify a local read before name retries."""
        cards = list(candidates)
        for i, c in enumerate(cards):
            if c.reason not in ("ready", "fuel_unverified") or canonical_car_key(c.title) not in _LOOT_KEYS:
                continue
            if c.uncertain or not _explicit_fuel(ev, c.box, (c.fuel, c.capacity)):
                pair, bad = _read_card_fuel(ev, frame, c.box, read_num)
                if bad or not pair or not pair[0]:
                    continue
                local = read_num(card_roi(c.box, 30, 183, 45, 35))
                if fuel_fraction(local) != pair:
                    continue
                c = replace(c, fuel=pair[0], capacity=pair[1], playable=True, uncertain=False, reason="ready")
            score, conflict = _read_card_score(ev, c.box, c.max_score, read_num)
            if conflict:
                cards[i] = replace(c, playable=False, uncertain=True, reason="score_conflict")
                continue
            if score is None:
                continue
            stars = _count_card_stars(frame, c.box, c.max_stars, score=score, max_score=c.max_score)
            cards[i] = replace(c, score=score, stars=stars)
            return tuple(v if j == i or not v.playable or _explicit_fuel(ev, v.box, (v.fuel, v.capacity))
                         else _pending_fuel(v) for j, v in enumerate(cards))
        return ()

    def _candidates(self, frame, ev, records, tmpl_hits, read_num, slot_offset):
        used_tmpls: set[str] = set()
        # Order column-major (left-to-right, top-to-bottom) matching Asphalt 9 1-based slot numbering.
        records_sorted = sorted(records, key=lambda r: (r["card"][0] < 0, r["card"][0] // 40, r["card"][1]))
        candidates: list[CarCandidate] = []
        for idx, rec in enumerate(records_sorted, start=1):
            box = tuple(rec["card"])
            x, y, w, h = box
            tap_pt = tuple(card_roi(box, self.tap_offset[0], self.tap_offset[1], 0, 0)[:2])
            veh = rec.get("vehicle")
            if x < 0:
                candidates.append(CarCandidate((veh or {}).get("id"), (veh or {}).get("title"), None, None, 0, None,
                                               None, None, (0, 0), box, False, False, "locked_or_upgrade"))
                continue
            labels = "".join(t for t, _, _ in words_in(ev, (x, y, x + w, y + h), 0.0))
            slot = slot_offset + idx
            matched_tmpl = next((k for k, (pt, _) in tmpl_hits.items()
                                 if x <= pt[0] <= x + w and y <= pt[1] <= y + h), None)
            if matched_tmpl:
                used_tmpls.add(matched_tmpl)
            fuel_pair, fuel_bad = _read_card_fuel(ev, frame, box, read_num)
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
                score = _read_card_score(ev, box, None, lambda _: "")[0] if self.use_loot_templates else None
                locked = _locked(ev, frame, box, labels, fuel_pair)
                candidates.append(CarCandidate(None, None, score, None, None, None, None, None, tap_pt, box, False,
                                               not locked, "locked_or_upgrade" if locked else "identity_unknown", slot))
                continue

            max_score = cat_entry.get("maximum")
            max_stars = cat_entry.get("max_stars")
            if _locked(ev, frame, box, labels, fuel_pair):
                stars = _count_card_stars(frame, box, max_stars)
                candidates.append(CarCandidate(vid, title, None, max_score, 0, None, stars, max_stars, tap_pt, box,
                                               playable=False, uncertain=False, reason="locked_or_upgrade", slot=slot))
                continue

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
                reason="ready" if fuel_cur > 0 else "no_fuel", slot=slot, tier=cat_entry.get("class"),
            ))

        # Include template-anchored D-class loot cards even when dark/blue border contrast hid detect_cards.
        for key, (center, scale) in tmpl_hits.items():
            if key not in used_tmpls:
                if extra := self._read_template_only_card(frame, ev, key, center, scale, read_num):
                    candidates.append(extra)
        if self.use_loot_templates:
            candidates.sort(key=lambda c: (c.box[0] // 40, c.box[1]))
        from .mp_memo_adapter import record_owned
        for card in candidates:
            if not card.uncertain and card.reason in ("ready", "no_fuel"):
                labels = "".join(t for t, _, _ in words_in(ev, (card.box[0], card.box[1],
                                 card.box[0]+card.box[2], card.box[1]+card.box[3]), 0.0))
                if "试驾" not in labels and not is_regulated_ribbon(frame, card.box, labels):
                    record_owned(card, self.root)
        return tuple(candidates)
