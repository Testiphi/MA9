"""Session-local hints for the two ends of a descending Duel class list.

No image coordinates or action permission are stored here. The personal scan
can be incomplete and the game may since have upgraded or unlocked a car.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .duel_selection import CLASS_ORDER, duel_limits
from .garage_profile import load_profile, load_user_garage_scan, owned_vehicle_ids
from .garage_stars import valid_pair
from .mp_garage_index import read_scan_ledger, summarize


@dataclass(frozen=True)
class CarRank:
    grade: str
    top: int | None
    current: int | None
    stars: int | None = None
    band_stars: int | None = None
    tier_hint: int | None = None

    @property
    def estimate_stars(self):
        """A scan hint may guide a reference-time lookup, never a hard vehicle gate."""
        return self.stars or self.band_stars or self.tier_hint


@dataclass(frozen=True)
class DuelPositionIndex:
    cars: dict[str, CarRank]
    star_caps: dict[str, int] = field(default_factory=dict)

    def star_maps(self, live=None):
        """Keep configured/session measurements and estimates separate."""
        confirmed, hints = {}, {}
        for vid, row in self.cars.items():
            cap = self.star_caps.get(vid, 6)
            for value in ((live or {}).get(vid), row.stars):
                if type(value) is int and 1 <= value <= cap:
                    confirmed[vid] = value
                    break
            else:
                hint = row.band_stars or row.tier_hint
                if type(hint) is int and 1 <= hint <= cap:
                    hints[vid] = hint
        return confirmed, hints

    def checked_stars(self, vid, lit, slots):
        if vid in self.cars and valid_pair((lit, slots)) and self.star_caps.get(vid, slots) == slots:
            return lit

    def estimate(self, target_id: str, grade: str, max_pages: int) -> dict:
        target = self.cars.get(target_id)
        info = dict(anchor=grade, direction="forward", reason="no_rank", reverse_budget=0)
        if not target or target.grade != grade or not target.top:
            return info
        same = [r for r in self.cars.values() if r.grade == grade]
        reference = target.current or target.top
        # A maximum is an upper bound only. Count only measured stronger cars
        # when deciding whether the opposite end is worth probing.
        ahead = sum(r.current is not None and r.current > reference for r in same)
        nominal = sum((r.current or r.top or 0) > reference for r in same)
        info.update(class_size=len(same), measured_ahead=ahead, estimated_ordinal=nominal + 1,
                    target_score=target.current, rank_ceiling=target.top, reason="class_head")
        next_index = CLASS_ORDER.index(grade) + 1
        if next_index == len(CLASS_ORDER) or max_pages < 4:
            return info
        adjacent = CLASS_ORDER[next_index]
        if not any(r.grade == adjacent for r in self.cars.values()):
            return info
        # Compare both ends in four-card screens. A swipe may expose only
        # one new column (two cards), so budget for that smaller stride too.
        tail = len(same) - ahead
        from_tail = (tail + 3) // 4 + 1
        if from_tail >= ahead // 4 + 1 or from_tail > min(6, max_pages // 2):
            return info
        return dict(info, anchor=adjacent, direction="reverse", reason="near_class_tail",
                    reverse_budget=min((tail + 1) // 2 + 1, max_pages // 2))


def load_position_index(root: Path, catalog: list[dict], *, garage_path: Path | None = None,
                        account_label=None, scan_id=None, stopping=lambda: False) -> DuelPositionIndex:
    """Use exactly one selected export or the legacy ownership file. Never merge."""
    if scan_id is not None or account_label is not None:
        if garage_path is not None or not scan_id or not account_label:
            raise ValueError("provide one explicit account_label and scan_id")
        from .user_garage_processing import select_session
        folder, _ = select_session(root, account_label, scan_id)
        garage_path = folder / "garage.json"
    path = Path(garage_path) if garage_path is not None else root / "config/garage.json"
    if stopping():
        raise InterruptedError("stopped")
    if not path.is_file():
        if garage_path is not None:
            raise ValueError("missing selected Duel garage")
        return DuelPositionIndex({})
    profile = load_profile(path)
    verified = None
    if profile.get("scan_id") or scan_id:
        verified = load_user_garage_scan(path)
        profile = verified["profile"]
        if scan_id and (profile["scan_id"] != scan_id or profile["account_label"] != account_label.strip()):
            raise ValueError("Duel scan binding changed")
    owned = owned_vehicle_ids(profile)
    limits = duel_limits(root, include_base=True)
    rows = []
    bound_classes = ({r["vehicle_id"]: r["catalog_class"] for r in verified["owned_records"]}
                     if verified else {})
    for vehicle in catalog:
        if stopping():
            raise InterruptedError("stopped")
        vid, title, grade = vehicle["id"], vehicle["title"], vehicle["class"]
        if vid not in owned:
            continue
        if (profile["vehicles"][vid].get("name", title) != title
                or bound_classes.get(vid, grade) != grade):
            raise ValueError("Duel garage catalog identity mismatch")
        limit = limits.get(title)
        top = limit[0] if limit and limit[2] == grade else None
        # A scan proves ownership. Only the configured legacy source can
        # carry manual stars. Ignore unverified extra fields on an export.
        stars = None if verified else profile["vehicles"][vid].get("stars")
        cap = limit[1] if top else None
        rows.append(dict(id=vid, grade=grade, top=top, confirmed=True, cap=cap,
                         tier_ranks=limit[3] if top else (), stock=limit[4] if top else 100,
                         stars=stars if type(stars) is int and 1 <= stars <= (cap or 6) else None))
    if verified:
        # Same two independent jobs and conflict rejection as the offline editor.
        # Parse once per hook assembly, never once per page or once per slot.
        if stopping():
            raise InterruptedError("stopped")
        summarize(rows, verified, read_scan_ledger(path, verified), stopping=stopping)
    return DuelPositionIndex(
        {r["id"]: CarRank(r["grade"], r["top"], r.get("score"), r["stars"],
                          r.get("starCandidate"), r.get("tierStarHint")) for r in rows},
        {r["id"]: r["cap"] for r in rows if r["cap"]})


@dataclass
class ReverseProbe:
    """Validate one fresh ordered fingerprint at a time. No device operations."""

    index: DuelPositionIndex
    grade: str
    target_id: str
    info: dict
    seen: set[tuple] = field(default_factory=set)
    previous: tuple | None = None

    def inspect(self, cards, clipped) -> str:
        if not cards or len(cards) < 2:
            return "insufficient_anchors"
        fingerprint = tuple(c["vehicle"]["id"] for c in cards)
        if len(set(fingerprint)) != len(cards) or fingerprint in self.seen:
            return "repeated_fingerprint"
        ranks = []
        for card, vid in zip(cards, fingerprint):
            saved = self.index.cars.get(vid)
            raw = card.get("performance")
            score = raw[0] if raw else None
            if (not saved or saved.grade != card["class"]
                    or saved.grade not in (self.grade, self.info["anchor"])
                    or card.get("prefix_of_longer_title") or card.get("inventory_only")
                    or card.get("clipped")):
                return "unexpected_card"
            if (type(score) is not int or not saved.top or not 1000 <= score <= saved.top
                    or (saved.current is not None and score != saved.current)):
                return "score_changed"
            ranks.append((CLASS_ORDER.index(saved.grade), -score))
        if ranks != sorted(ranks):
            return "order_changed"
        if self.previous and (ranks[0] >= self.previous[0] or ranks[-1] > self.previous[-1]):
            return "no_reverse_progress"
        if self.target_id in fingerprint:
            return "target_visible"
        if any(c["vehicle"]["id"] == self.target_id for c in clipped):
            return "target_clipped"
        if any(c["class"] == self.grade for c in cards):
            target = self.info["target_score"]
            if target is None or -ranks[0][1] >= target:
                return "target_range_crossed"
        elif self.previous is not None:
            return "boundary_not_reached"
        self.seen.add(fingerprint)
        self.previous = ranks
        return "reverse"
