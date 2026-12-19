"""Offline audit of visible garage positions. Never assign names or grant ownership.

An unresolved view can share a position with later named views. It stays
unresolved in the ledger. A discontinuity starts a separate coordinate system.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from statistics import median

import cv2
import numpy as np

from .global_garage_screen import ROW_BANDS, SPAN_FULL_MAX, SPAN_FULL_MIN
from .user_garage_tail import HINT_TEMPLATE

_TOLERANCE = 6


def _complete(observation):
    raw = observation["raw"]
    x, y, width, height = raw["card"]
    row = raw["row"]
    return (row in (0, 1) and not raw["geometry_uncertain"] and not raw["out_of_bounds"]
            and not any(raw["clipped"].values()) and SPAN_FULL_MIN <= width <= SPAN_FULL_MAX
            and 0 < x < x + width < 1280 and (y, y + height) == ROW_BANDS[row])


def _identity(observation):
    raw = observation["raw"]
    if raw["owned"] == "owned" and not raw["conflicts"]:
        return observation.get("vehicle_id")


def _locate_photo(previous, current, card, left, right):
    x, y, _, _ = card["raw"]["card"]
    photo = previous[y+35:y+156, x+left:x+right]
    if float(photo.std()) < 16:
        return None
    scores = cv2.matchTemplate(current[y+30:y+161], photo, cv2.TM_CCOEFF_NORMED)
    _, value, _, (dx, dy) = cv2.minMaxLoc(scores)
    if value < .99 or abs(dy - 5) > 2:
        return None
    scores[:, max(0, dx-10):dx+11] = -1
    if value - cv2.minMaxLoc(scores)[1] < .03:
        return None
    return {"observation": card["observation_id"], "score": round(value, 6), "shift": x + left - dx}


def _second_view(previous, current, cards, anchor, shift):
    """Independently locate a different photo on the same row as its source."""
    for other in cards:
        if other is anchor:
            continue
        x, _, width, _ = other["raw"]["card"]
        # Exclude the card border, rank, fuel and the clipped portion.
        left = max(24, 12 - (x - shift))
        right = min(width - 24, 1268 - (x - shift))
        if right - left < 160:
            continue
        hit = _locate_photo(previous, current, other, left, right)
        if hit and abs(hit["shift"] - shift) <= 3:
            return hit
    return None


def _photo_pair(before, after, previous, current, expected=None):
    """Two full, co-moving cars can bridge a missed name on alternating rows.

    Require both rows of one column, with a named observation in each
    frame and on each row. The central photo excludes the tiny name label.
    This only locates the column. No name is copied to the other frame.
    """
    rows = ([], [])
    for old in before:
        if old["raw"]["conflicts"]:
            continue
        hit = _locate_photo(previous, current, old, 45, 225)
        if not hit or abs(hit["shift"]) >= SPAN_FULL_MIN:
            continue
        if expected is not None and abs(hit["shift"] - expected) > 3:
            continue
        row = old["raw"]["row"]
        x = old["raw"]["card"][0]
        candidates = [c for c in after if c["raw"]["row"] == row
                      and abs(x - c["raw"]["card"][0] - hit["shift"]) <= 3]
        if len(candidates) != 1:
            continue
        new = candidates[0]
        if new["raw"]["conflicts"] or len({_identity(old), _identity(new)} - {None}) != 1:
            continue
        rows[row].append((old, new, dict(hit, target=new["observation_id"])))
    pairs = []
    for a, b, upper in rows[0]:
        for c, e, lower in rows[1]:
            # Duplicated OCR IDs cannot supply two independent anchors.
            names = {_identity(card) for card in (a, b, c, e)} - {None}
            if (len(names) == 2 and abs(upper["shift"] - lower["shift"]) <= 2
                    and all(abs(u["raw"]["card"][0] - v["raw"]["card"][0]) <= _TOLERANCE
                            and (_identity(u) or _identity(v)) for u, v in ((a, c), (b, e)))):
                pairs.append([upper, lower])
    if len(pairs) == 1:
        return pairs[0]


def _transition(before, after, previous, current, previous_hints, current_hints):
    """Consecutive frames need an independent second match and consistent motion."""
    def unique(cards):
        named = [_identity(c) for c in cards]
        return {key: c for key, c in zip(named, cards) if key and named.count(key) == 1}

    a, b = unique(before), unique(after)
    matches = [(c, b[k]) for k, c in a.items() if k in b]
    if not matches:
        pair = _photo_pair(before, after, previous, current)
        if pair:
            return {"anchors": [], "shift": round(median(p["shift"] for p in pair)), "photo_pair": pair}
        return {"reason": "no_common_named_card"}
    offsets = [c["raw"]["card"][0] - e["raw"]["card"][0] for c, e in matches]
    if (any(c["raw"]["row"] != e["raw"]["row"] for c, e in matches)
            or max(offsets) - min(offsets) > _TOLERANCE):
        return {"reason": "inconsistent_row_or_motion"}
    shift = round(median(offsets))
    if abs(shift) >= SPAN_FULL_MIN:
        return {"reason": "large_displacement"}
    proof = {"anchors": [c["observation_id"] for c, _ in matches], "shift": shift}
    if len(matches) == 1:
        a, b = matches[0]
        if a["observation_id"] in previous_hints and b["observation_id"] in current_hints:
            proof["placeholder_pair"] = [a["observation_id"], b["observation_id"]]
            return proof
        corroboration = _second_view(previous, current, before, matches[0][0], shift)
        if corroboration is None:
            pair = _photo_pair(before, after, previous, current, shift)
            if pair:
                return {**proof, "photo_pair": pair}
            return {"reason": "single_anchor_without_second_photo"}
        proof["photo"] = corroboration
    return proof


def _placeholder(image, top, lower):
    """Check for the actual new-model glyph below a full upper card."""
    x, _, width, _ = top["raw"]["card"]
    if any(min(x + width, a + w) - max(x, a) > _TOLERANCE
           for a, _, w, _ in lower):
        return False
    y, bottom = ROW_BANDS[1]
    roi = cv2.cvtColor(image[y:bottom, x:x+width], cv2.COLOR_BGR2GRAY)
    _, score, _, (u, _) = cv2.minMaxLoc(cv2.matchTemplate(roi, HINT_TEMPLATE, cv2.TM_CCOEFF_NORMED))
    return score >= .98 and abs(u + HINT_TEMPLATE.shape[1]/2 - width/2) <= _TOLERANCE


class SweepAudit:
    """Accumulate a small geometric index and at most one previous BGR frame."""

    def __init__(self):
        self._previous = None
        self._groups = [[]]
        self._origin = 0
        self._frames = 0
        self._transitions = []
        self._breaks = []
        self._empty_frames = []

    def add(self, ordinal, image, observations):
        full = [o for o in observations if _complete(o)]
        if not full:
            self._empty_frames.append(ordinal)
        lower = [o["raw"]["card"] for o in observations if o["raw"]["row"] == 1]
        hints = {o["observation_id"] for o in full
                 if o["raw"]["row"] == 0 and _placeholder(image, o, lower)}
        if self._previous is not None:
            previous_ordinal, prev, before, previous_hints = self._previous
            if ordinal != previous_ordinal + 1:
                proof = {"reason": "nonconsecutive_frame"}
            else:
                proof = _transition(before, full, prev, image, previous_hints, hints)
            if "reason" in proof:
                self._breaks.append({"frame": ordinal, **proof})
                self._groups.append([])
                self._origin = 0
            else:
                self._origin += proof["shift"]
                self._transitions.append({"frame": ordinal, **proof})
        self._previous = ordinal, image, full, hints
        self._frames += 1
        for o in full:
            x, _, width, _ = o["raw"]["card"]
            center = self._origin + x + width/2
            hint = o["observation_id"] in hints
            self._groups[-1].append((center, o, hint))

    @staticmethod
    def _positions(values):
        columns = []
        for center, obs, hint in sorted(values, key=lambda v: v[0]):
            if not columns or center - columns[-1][0] > _TOLERANCE:
                columns.append((center, [], []))
            columns[-1][1].append(obs)
            if hint:
                columns[-1][2].append(obs)
        return columns

    def report(self, scan_id, accepted, *, mode):
        """Summarize observed positions, without resolving a single additional card."""
        counts = Counter()
        positions = defaultdict(list)
        issues = [{"frame": n, "reason": "no_full_card"} for n in self._empty_frames]
        columns = []
        for group, readings in enumerate(self._groups, 1):
            last = None
            for center, members, hints in self._positions(readings):
                column = len(columns) + 1
                if last is not None:
                    # Regular pitch and section dividers on the 720p garage.
                    gap = center - last
                    if not (400 <= gap <= 430 or 505 <= gap <= 540):
                        issues.append({"column": column, "gap": gap, "reason": "unverified_spacing"})
                last = center
                by_row = []
                for row in (0, 1):
                    slot = [o for o in members if o["raw"]["row"] == row]
                    empty = hints if row == 1 else []
                    names = {_identity(o) for o in slot} - {None}
                    jobs = {o["source"]["native_job_id"] for o in slot if _identity(o)}
                    blank_jobs = {o["source"]["native_job_id"] for o in empty}
                    cell = {"views": [o["observation_id"] for o in slot]}
                    if empty:
                        cell["placeholder_below"] = [o["observation_id"] for o in empty]
                    if len(names) > 1 or (empty and slot):
                        status = "conflict"
                    elif not slot and len(blank_jobs) >= 2:
                        status = "placeholder"
                    elif not slot:
                        status = "unobserved"
                    elif not names:
                        status = "unassigned"
                    elif len(jobs) < 2:
                        status = "single_capture"
                    elif not names.issubset(accepted):
                        status = "not_exported"
                    else:
                        status = "named"
                        positions[next(iter(names))].append([column, row])
                    counts[status] += 1
                    if status not in ("named", "placeholder"):
                        issues.append({"column": column, "row": row, "reason": status})
                    cell["status"] = status
                    by_row.append(cell)
                columns.append({"group": group, "center": center, "rows": by_row})
        for slots in positions.values():
            if len(slots) != 1:
                issues.append({"positions": slots, "reason": "identity_in_multiple_positions"})
        return {
            "schema_version": 1, "scan_id": scan_id, "mode": mode,
            "scope": "observed_positions_only", "whole_inventory_complete": False,
            "frame_count": self._frames, "column_count": len(columns), "counts": dict(counts),
            "unique_named_vehicles": len(positions), "transition_count": len(self._transitions),
            "photo_confirmations": sum("photo" in p for p in self._transitions),
            "photo_pair_confirmations": sum("photo_pair" in p for p in self._transitions),
            "placeholder_confirmations": sum("placeholder_pair" in p for p in self._transitions),
            "breaks": self._breaks, "issues": issues, "columns": columns, "transitions": self._transitions,
        }
