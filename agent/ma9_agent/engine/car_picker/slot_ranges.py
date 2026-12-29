"""Pure car-slot range parser, multi-viewport slot tracker, and slot-order policy helper.

Zero ``cv2`` / ``numpy`` / ``maa`` dependencies. Parity-aligned with Kotlin
``CarSlotRangeParser.kt`` for single/range car-slot specs such as ``1-20`` or
``1-5, 7, 10-12``.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Any, Callable, Sequence
import unicodedata

from .types import CarCandidate, PolicyAction, ScanSummary

DEFAULT_MAX_PER_RANGE = 200
DEFAULT_MAX_TOTAL = 500

_DASH_RE = re.compile(r"\s*[-－‐‑‒–—−~～]\s*")
_SEP_RE = re.compile(r"[,，、;；\s]+")
_POS_INT_RE = re.compile(r"^[1-9][0-9]*$")


@dataclass(frozen=True)
class SlotSpecParseResult:
    slots: tuple[int, ...]
    ignored: tuple[str, ...]
    truncated: bool
    summary_zh: str


def _normalize_text(text: str) -> str:
    # Convert fullwidth digits and separators into clean ASCII while keeping dash intent.
    norm = unicodedata.normalize("NFKC", str(text or ""))
    norm = _DASH_RE.sub("-", " ".join(norm.split()))
    return norm


def _collapse_runs(slots: Sequence[int]) -> list[str]:
    if not slots:
        return []
    parts: list[str] = []
    start = prev = int(slots[0])
    for cur_raw in slots[1:]:
        cur = int(cur_raw)
        if cur == prev + 1:
            prev = cur
            continue
        parts.append(f"{start}~{prev}" if prev > start else str(start))
        start = prev = cur
    parts.append(f"{start}~{prev}" if prev > start else str(start))
    return parts


def format_slot_summary_zh(slots: Sequence[int], *, empty_hint: str = "留空=自动挑选有油可用车") -> str:
    if not slots:
        return empty_hint
    groups = _collapse_runs(slots)
    shown = ", ".join(groups[:8])
    if len(groups) > 8:
        shown += ", ..."
    return f"已解析 {len(slots)} 个顺位：{shown}"


def format_compact_slot_spec(slots: Sequence[int]) -> str:
    if not slots:
        return ""
    return ",".join(part.replace("~", "-") for part in _collapse_runs(slots))


def parse_car_slot_spec_detailed(
    text: Any,
    *,
    max_per_range: int = DEFAULT_MAX_PER_RANGE,
    max_total: int = DEFAULT_MAX_TOTAL,
    max_slot: int | None = None,
    empty_hint: str = "留空=自动挑选有油可用车",
) -> SlotSpecParseResult:
    """Leniently parse positive 1-based slot numbers & ranges with order-preserving dedup."""
    if text is None:
        return SlotSpecParseResult((), (), False, empty_hint)
    if isinstance(text, (list, tuple)):
        out: list[int] = []
        seen: set[int] = set()
        ignored: list[str] = []
        truncated = False
        upper = max_total if max_slot is None else max_slot
        for item in text:
            if type(item) is int and 1 <= item <= upper:
                if item not in seen:
                    if len(out) >= max_total:
                        truncated = True
                        break
                    seen.add(item)
                    out.append(item)
            else:
                ignored.append(str(item))
        tup = tuple(out)
        return SlotSpecParseResult(tup, tuple(ignored), truncated, format_slot_summary_zh(tup, empty_hint=empty_hint))

    norm = _normalize_text(str(text))
    if not norm:
        return SlotSpecParseResult((), (), False, empty_hint)
    upper = max_total if max_slot is None else max_slot
    digits = len(str(upper))
    out = []
    seen = set()
    ignored = []
    truncated = False
    for raw_tok in _SEP_RE.split(norm):
        tok = raw_tok.strip()
        if not tok:
            continue
        if "-" in tok:
            pieces = tok.split("-")
            if len(pieces) != 2 or not _POS_INT_RE.fullmatch(pieces[0]) or not _POS_INT_RE.fullmatch(pieces[1]):
                ignored.append(tok)
                continue
            if len(pieces[0]) > digits:
                ignored.append(tok)
                continue
            lo = int(pieces[0])
            hi = upper + 1 if len(pieces[1]) > digits else int(pieces[1])
            if lo > hi or lo > upper:
                ignored.append(tok)
                continue
            capped_hi = min(hi, upper, lo + max_per_range - 1)
            if capped_hi < hi:
                truncated = True
            for val in range(lo, capped_hi + 1):
                if val not in seen:
                    if len(out) >= max_total:
                        truncated = True
                        break
                    seen.add(val)
                    out.append(val)
        elif len(tok) <= digits and _POS_INT_RE.fullmatch(tok):
            val = int(tok)
            if val > upper:
                ignored.append(tok)
                continue
            if val not in seen:
                if len(out) >= max_total:
                    truncated = True
                    continue
                seen.add(val)
                out.append(val)
        else:
            ignored.append(tok)
    tup = tuple(out)
    return SlotSpecParseResult(tup, tuple(ignored), truncated, format_slot_summary_zh(tup, empty_hint=empty_hint))


def parse_car_slot_spec(
    text: Any,
    *,
    max_per_range: int = DEFAULT_MAX_PER_RANGE,
    max_total: int = DEFAULT_MAX_TOTAL,
    max_slot: int | None = None,
) -> tuple[int, ...]:
    """Return expanded, deduplicated, order-preserving 1-based slot numbers."""
    return parse_car_slot_spec_detailed(
        text,
        max_per_range=max_per_range,
        max_total=max_total,
        max_slot=max_slot,
    ).slots


def _slot_identity_keys(cand: CarCandidate) -> tuple[str, ...]:
    keys: list[str] = []
    for raw in (cand.vehicle_id, cand.title):
        if raw:
            cleaned = re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", raw).casefold())
            if cleaned:
                keys.append(cleaned)
    return tuple(dict.fromkeys(keys))


class SlotIndexTracker:
    """Assigns global 1-based column-major slot indices across horizontal garage viewports.

    When real 2-row garage bounding boxes are available, clusters cards by physical
    vertical column and top/bottom row so half-exposed edge columns (missing top or
    bottom card, or clipped unidentifiable edge cards on 20:9 widescreens) never shift
    odd/even row parity or drift slots 9/10/11 across horizontal swipes.
    """

    def __init__(self) -> None:
        self._by_key: dict[str, int] = {}
        self._last_max: int = 0
        self._last_complete_col: int = -1
        self._row_split_y: float | None = None
        self._col_pitch: float | None = None

    @staticmethod
    def _has_grid_geometry(visible: Sequence[CarCandidate]) -> bool:
        boxes = [c.box for c in visible]
        if not boxes or any(not b or len(b) != 4 or b[2] < 60 or b[3] < 60 for b in boxes):
            return False
        distinct_x = len({int(b[0]) // 80 for b in boxes}) >= 2
        ys = [int(b[1]) for b in boxes]
        distinct_y = (max(ys) - min(ys)) >= 80
        return distinct_x or distinct_y

    def _row_of(self, box: tuple[int, int, int, int], visible: Sequence[CarCandidate]) -> int:
        ys = [int(c.box[1]) for c in visible]
        if max(ys) - min(ys) >= 80:
            self._row_split_y = (min(ys) + max(ys)) / 2.0
        split = self._row_split_y if self._row_split_y is not None else float(box[3]) * 1.45
        return 0 if float(box[1]) < split else 1

    def _cluster_columns(self, visible: Sequence[CarCandidate]) -> list[tuple[float, list[tuple[int, int, CarCandidate]]]]:
        heights = sorted(int(c.box[3]) for c in visible)
        card_h = heights[len(heights) // 2]
        col_tol = max(90.0, card_h * 0.55)
        items = [(i, self._row_of(c.box, visible), c) for i, c in enumerate(visible)]
        items.sort(key=lambda t: (t[2].box[0], t[1]))
        cols: list[tuple[float, list[tuple[int, int, CarCandidate]]]] = []
        for item in items:
            bx = float(item[2].box[0])
            if cols and abs(bx - cols[-1][0]) <= col_tol and all(r != item[1] for _, r, _ in cols[-1][1]):
                cols[-1][1].append(item)
            else:
                cols.append((bx, [item]))
        return cols

    def _relative_col_offsets(self, cols: list[tuple[float, list[tuple[int, int, CarCandidate]]]], card_h: int) -> list[int]:
        dxs = [cols[i][0] - cols[i - 1][0] for i in range(1, len(cols))]
        normal_dxs = [dx for dx in dxs if 1.60 * card_h <= dx <= 2.65 * card_h]
        if normal_dxs:
            normal_dxs.sort()
            self._col_pitch = normal_dxs[len(normal_dxs) // 2]
        pitch = self._col_pitch
        offsets = [0]
        for i in range(1, len(cols)):
            dx = cols[i][0] - cols[i - 1][0]
            if pitch and 0.65 * pitch <= dx <= 3.35 * pitch:
                step = max(1, int(round(dx / pitch)))
            else:
                step = 1
            offsets.append(offsets[-1] + step)
        return offsets

    def _assign_grid(self, visible: Sequence[CarCandidate], *, at_left: bool) -> list[CarCandidate]:
        heights = sorted(int(c.box[3]) for c in visible)
        card_h = heights[len(heights) // 2]
        cols = self._cluster_columns(visible)
        rel_cols = self._relative_col_offsets(cols, card_h)

        if at_left:
            col_base = 0
        else:
            votes: dict[int, int] = {}
            for rel_c, (_, entries) in zip(rel_cols, cols):
                for _, row, c in entries:
                    for k in _slot_identity_keys(c):
                        known = self._by_key.get(k)
                        if known is not None and (known - 1) % 2 == row:
                            cand_base = (known - 1) // 2 - rel_c
                            if cand_base >= 0:
                                votes[cand_base] = votes.get(cand_base, 0) + 1
            if votes:
                top_votes = max(votes.values())
                winners = [b for b, cnt in votes.items() if cnt == top_votes]
                col_base = winners[0] if len(winners) == 1 else max(0, self._last_complete_col + 1)
            else:
                col_base = max(0, self._last_complete_col + 1)

        assigned: list[CarCandidate | None] = [None] * len(visible)
        full_w_min = int(round(card_h * 1.70))
        for rel_c, (_, entries) in zip(rel_cols, cols):
            gcol = col_base + rel_c
            col_has_id = False
            col_is_full = len(entries) >= 2
            for orig_idx, row, c in entries:
                slot = 2 * gcol + row + 1
                assigned[orig_idx] = replace(c, slot=slot)
                keys = _slot_identity_keys(c)
                if keys:
                    col_has_id = True
                    for k in keys:
                        self._by_key[k] = slot
                if int(c.box[2]) >= full_w_min:
                    col_is_full = True
            if col_is_full or col_has_id:
                self._last_complete_col = max(self._last_complete_col, gcol)
                self._last_max = max(self._last_max, 2 * gcol + 2)
        return [c for c in assigned if c is not None]

    def assign(self, visible: Sequence[CarCandidate], *, at_left: bool) -> list[CarCandidate]:
        if not visible:
            return []
        existing_slots = [c.slot for c in visible if c.slot is not None]
        if not at_left and len(existing_slots) == len(visible) and min(existing_slots) > 1:
            # Caller/test already assigned global non-origin slot numbers -> record & preserve.
            for c in visible:
                for k in _slot_identity_keys(c):
                    self._by_key[k] = int(c.slot)
                self._last_max = max(self._last_max, int(c.slot))
                self._last_complete_col = max(self._last_complete_col, (int(c.slot) - 1) // 2)
            return list(visible)

        if self._has_grid_geometry(visible):
            return self._assign_grid(visible, at_left=at_left)

        if at_left:
            base = 0
        else:
            offsets = {
                self._by_key[k] - idx
                for idx, c in enumerate(visible, start=1)
                for k in _slot_identity_keys(c)
                if k in self._by_key
            }
            if len(offsets) == 1:
                cand_base = next(iter(offsets))
                base = cand_base if cand_base >= 0 else self._last_max
            else:
                base = self._last_max

        out: list[CarCandidate] = []
        for idx, c in enumerate(visible, start=1):
            slot = base + idx
            out.append(replace(c, slot=slot))
            for k in _slot_identity_keys(c):
                self._by_key[k] = slot
        self._last_max = max(self._last_max, base + len(visible))
        self._last_complete_col = max(self._last_complete_col, (self._last_max - 1) // 2)
        return out


def decide_by_slot_order(
    slot_order: Sequence[int],
    visible: Sequence[CarCandidate],
    summary: ScanSummary,
    *,
    is_eligible: Callable[[CarCandidate], bool],
    prefer: Callable[[CarCandidate], bool] | None = None,
) -> tuple[PolicyAction, CarCandidate | None, str]:
    """Select the first eligible car matching ``slot_order`` priority across viewports."""
    by_slot_vis = {c.slot: c for c in visible if c.slot is not None}
    seen_by_slot: dict[int, CarCandidate] = {}
    for c in (*summary.candidates_seen, *visible):
        if c.slot is not None:
            seen_by_slot[c.slot] = c

    visible_ordered = [s for s in slot_order if s in by_slot_vis]
    if prefer is not None:
        visible_ordered = sorted(visible_ordered, key=lambda s: not prefer(by_slot_vis[s]))

    swept = bool(summary.swept_to_end or summary.at_right_edge)
    for target_slot in visible_ordered:
        cand = by_slot_vis[target_slot]
        if not is_eligible(cand):
            continue
        if prefer is None:
            idx = slot_order.index(target_slot)
            earlier = slot_order[:idx]
            has_earlier_fuelled = any(
                s in seen_by_slot and s not in by_slot_vis and is_eligible(seen_by_slot[s])
                for s in earlier
            )
            has_earlier_unseen = (not swept) and any(s not in seen_by_slot for s in earlier)
            if has_earlier_fuelled and not summary.at_left_edge and summary.swipes < summary.max_swipes:
                return PolicyAction.SCROLL_PREV, None, f"rewind_slot_{target_slot}"
            if has_earlier_unseen and summary.swipes < summary.max_swipes:
                return PolicyAction.SCROLL_NEXT, None, "seek_earlier_slot"
        return PolicyAction.PICK, cand, f"slot_{target_slot}_ready"

    # Rewind left if an eligible configured slot was passed on an earlier viewport.
    if not summary.at_left_edge and summary.swipes < summary.max_swipes:
        for s in slot_order:
            past = seen_by_slot.get(s)
            if past is not None and s not in by_slot_vis and is_eligible(past):
                return PolicyAction.SCROLL_PREV, None, f"rewind_slot_{s}"

    if swept:
        return PolicyAction.EMPTY, None, "no_car_with_fuel"
    if summary.swipes >= summary.max_swipes:
        return PolicyAction.UNSURE, None, "max_swipes_exceeded"
    return PolicyAction.SCROLL_NEXT, None, "seek_slot"


__all__ = [
    "DEFAULT_MAX_PER_RANGE",
    "DEFAULT_MAX_TOTAL",
    "SlotIndexTracker",
    "SlotSpecParseResult",
    "decide_by_slot_order",
    "format_compact_slot_spec",
    "format_slot_summary_zh",
    "parse_car_slot_spec",
    "parse_car_slot_spec_detailed",
]
