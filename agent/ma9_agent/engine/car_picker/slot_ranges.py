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

_DASH_RE = re.compile(r"\s*[-－–—~～]\s*")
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
    norm = _DASH_RE.sub("-", norm.strip())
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
            lo, hi = int(pieces[0]), int(pieces[1])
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
        elif _POS_INT_RE.fullmatch(tok):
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
    """Assigns global 1-based column-major slot indices across horizontal garage viewports."""

    def __init__(self) -> None:
        self._by_key: dict[str, int] = {}
        self._last_max: int = 0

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
            return list(visible)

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
