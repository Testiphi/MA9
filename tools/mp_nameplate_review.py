"""Conservative replay of scrolling nameplates. No device access or permission to start."""
from __future__ import annotations

from pathlib import Path
import re
import sys
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from ma9_agent.mp_runtime import _norm_car_key, detail_identity, performance_gate


def _read(frame):
    names, rank = detail_identity(frame)
    brands = [_norm_car_key(t) for y, _, t in names if 105 <= y < 132]
    fragments = [_norm_car_key(t) for y, _, t in names if 132 <= y <= 162]
    if len(brands) != 1 or not brands[0] or not fragments or not all(fragments):
        return None
    # Handle a thousands digit and a three-digit tail only if both are
    # directly adjacent in the current-rating box. Never read the maximum.
    parts = []
    for item in frame:
        x, y, w, h = item.get("box") or (0, 0, 0, 0)
        value = unicodedata.normalize("NFKC", item.get("text", "")).strip()
        if 840 < x+w/2 < 1050 and 125 < y+h/2 < 161 and any(c.isdigit() for c in value):
            if item.get("confidence", 0) < .9:
                return None
            parts.append((x, x+w, y+h/2, value))
    split = False
    if len(parts) == 2 and not rank:
        a, b = sorted(parts)
        if (not re.fullmatch(r"[1-5][.,]?", a[3]) or not re.fullmatch(r",\d{3}", b[3])
                or not -8 <= b[0]-a[1] <= 6 or abs(a[2]-b[2]) > 5):
            return None
        rank = int(a[3][0]+b[3][1:])
        split = True
    elif len(parts) != 1 or not re.fullmatch(r"[1-5],?\d{3}(?:/[1-5],?\d{3})?", parts[0][3]):
        return None
    if not rank:
        return None
    return brands[0], rank, fragments, split


def replay_nameplate(catalog, card_title, frames, strength, list_rating=None):
    """Require unique full catalog coverage across separate reads, without fuzzy matching."""
    if not 2 <= len(frames) <= 4 or len({id(f) for f in frames}) < 2:
        return None
    samples = [_read(f) for f in frames]
    if None in samples or len({s[:2] for s in samples}) != 1:
        return None
    brand, rank = samples[0][:2]
    if list_rating is not None and rank != list_rating:
        return None
    split_count = sum(s[3] for s in samples)
    if split_count and split_count < 2 and list_rating is None:
        return None
    fragments = {fragment for s in samples for fragment in s[2]}
    if len(fragments) < 2 or len({tuple(s[2]) for s in samples}) < 2:
        return None
    def covered(model):
        if not model.startswith(brand + " "):
            return False
        text = model[len(brand)+1:]
        if not all(part in text for part in fragments):
            return False
        # A repeated fragment is ambiguous evidence. Require a unique
        # prefix/suffix pair with at least three overlapping characters.
        return any(text.startswith(left) and text.endswith(right)
                   and len(left) >= 5 and len(right) >= 5 and left != right
                   and len(left) + len(right) >= len(text) + 3
                   and text.count(left) == text.count(right) == 1
                   for left in fragments for right in fragments)
    candidates = [title for title, _, _ in catalog if covered(title)]
    if len(candidates) != 1 or candidates[0] != _norm_car_key(card_title):
        return None
    gate = performance_gate(catalog, candidates[0], rank, strength)
    if gate["reason"] or strength.get("reason"):
        return None
    return dict(gate, split_reads=split_count, evidence="offline_replay_only", executable=False)
