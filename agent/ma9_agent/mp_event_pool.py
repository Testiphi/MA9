"""Read-only multiplayer event previews. No controller, coordinates or launch authority."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Callable

from .mp_control import stopping
from .engine.semantic_catalog import SeriesNames, UpperTitles, catalog

UPPER_TITLES = UpperTitles()
TRIAL_TITLES, TRIAL_SUBTITLES = SeriesNames("trial_titles"), SeriesNames("trial_subtitles")


class Event(Enum):
    TRIAL = catalog().trial_titles[0]
    WEEKEND = catalog().weekend_titles[0]

    @classmethod
    def _missing_(cls, value):
        rules = catalog()
        if value in (*rules.trial_aliases, *rules.trial_labels):
            return cls.TRIAL
        if value in rules.weekend_aliases:
            return cls.WEEKEND


def canonical_goal(goal):
    rules = catalog()
    if goal in rules.upper_aliases:
        return "classic"
    return Event(goal) if goal in rules.goal_names else goal


def hub_title(rows, event: Event):
    """Return OCR evidence only. A visible title does not establish availability."""
    from .screen_evidence import Evidence, only
    rules = catalog()
    rows = tuple(rows)
    evidence = Evidence.read(rows)
    if any(label in evidence.all_text for label in rules.preview_markers):
        from .mp_event_screen import locate_entry
        entry = locate_entry(evidence, event)
        hit = entry and only(w for w in evidence.words if w.text == entry.title and w.point == entry.point)
        return (round(hit.x-hit.width/2), round(hit.y-hit.height/2), hit.width, hit.height) if hit else None
    # Legacy, subtitle-free preview captures.
    titles = {rules.upper_titles[0], *rules.arena_titles, *(e.value for e in Event)}
    found = {}
    for row in rows:
        name = "".join(row["text"].split())
        if name not in titles:
            continue
        x, y, w, h = row["box"]
        if (name in found or not .9 <= row["confidence"] <= 1
                or not (0 <= x < x+w <= 1280 and 0 <= y < y+h <= 720)):
            return None
        found[name] = (x, y, w, h)
    if not {rules.upper_titles[0], event.value} <= found.keys() or len(found.keys() & rules.arena_titles) != 1:
        return None
    boxes = sorted(found.values())
    if any(a[0]+a[2] > b[0] for a, b in zip(boxes, boxes[1:])):
        return None
    if max(y for _, y, _, _ in boxes) >= min(y+h for _, y, _, h in boxes):
        return None
    return found[event.value]


class Access(Enum):
    OWNED = "owned"
    REGULATED = "verified_event_fixed_performance"
    FREE = "verified_free_trial"
    GOLD = "verified_free_gold_trial"
    LOCKED = "locked"
    UNOWNED = "unowned"
    PURCHASE = "purchase_required"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Scope:
    event: Event
    account: str
    cycle: str
    league: str
    revision: str  # includes pool, sort and trial entitlement changes
    classes: frozenset[str]


@dataclass(frozen=True)
class Policy:
    scope: Scope
    allow_weak: bool = False
    allow_trials: bool = True


@dataclass(frozen=True)
class Car:
    vehicle_id: str
    title: str
    variant: str
    grade: str
    score: int
    maximum: int  # authoritative catalog, never the card's current star cap
    access: Access
    fuel: int | None
    identity_confirmed: bool
    selectable: bool
    stars: int | None = None


@dataclass(frozen=True)
class Observation:
    scope: Scope
    frame_id: str
    page: str
    cars: tuple[Car, ...]
    event_open: bool
    cost_clear: bool  # includes ticket check and absence of blocking dialogs
    first: bool = False
    last: bool = False


class Blocked(Exception):
    def __init__(self, reason, frame=None):
        super().__init__(reason)
        self.frame = frame


def _read(context, capture, policy, page, seen):
    if stopping(context):
        raise Blocked("stopped")
    frame = capture()
    if stopping(context):
        raise Blocked("stopped", frame)
    if frame.cost_clear is not True:
        raise Blocked("cost_or_interruption", frame)
    if frame.scope != policy.scope or frame.page != page or frame.event_open is not True:
        raise Blocked("event_changed", frame)
    if not frame.frame_id.strip() or frame.frame_id in seen:
        raise Blocked("stale_frame", frame)
    seen.add(frame.frame_id)
    return frame


def _eligible(car, policy):
    allowed = {Access.OWNED, Access.REGULATED}
    if policy.allow_trials is True:
        allowed.update((Access.FREE, Access.GOLD))
    return (car.identity_confirmed is True and car.selectable is True
            and car.vehicle_id.strip() and car.title.strip()
            and car.grade in policy.scope.classes and car.access in allowed
            and type(car.fuel) is int and car.fuel > 0
            and type(car.score) is int and type(car.maximum) is int
            and 0 < car.score <= car.maximum)


@dataclass(frozen=True)
class Preview:
    policy: Policy
    frames: tuple[Observation, ...]
    ranked: tuple[Car, ...]
    fallback: bool


def order_eligible(candidates, *, allow_weak: bool):
    """Order previously screened live listings or verified offline observations."""
    candidates = list(candidates)
    preferred = [c for c in candidates if c.score * 10 > c.maximum * 9]
    if not preferred and allow_weak is not True:
        candidates = []
    ranked = sorted(preferred or candidates, key=lambda c: (-c.score, -c.fuel, c.vehicle_id))
    return tuple(ranked), bool(ranked and not preferred)


def rank_candidates(cars, policy: Policy):
    return order_eligible((c for c in cars if _eligible(c, policy)), allow_weak=policy.allow_weak)


def preview(context, policy: Policy, capture: Callable[[], Observation], *, limit=12):
    """Consume consecutive viewports from an offline reader. Discard partial scans."""
    scope = policy.scope
    if (not isinstance(scope.event, Event) or not scope.classes
            or not all(s.strip() for s in (scope.account, scope.cycle, scope.league,
                                           scope.revision, *scope.classes))):
        raise Blocked("unknown_scope")
    seen, frames, pool = set(), [], {}
    for index in range(limit):
        frame = _read(context, capture, policy, "pool", seen)
        if frame.first is not (index == 0) or not frame.cars:
            raise Blocked("incomplete_pool", frame)
        frames.append(frame)
        ids = set()
        for car in frame.cars:
            if stopping(context):
                raise Blocked("stopped", frame)
            key = car.vehicle_id
            if not key.strip():
                continue
            if key in ids or pool.setdefault(key, car) != car:
                raise Blocked("conflicting_car", frame)
            ids.add(key)
        if frame.last is True:
            break
    else:
        raise Blocked("scan_limit", frames[-1] if frames else None)

    ranked, fallback = rank_candidates(pool.values(), policy)
    if stopping(context):
        raise Blocked("stopped", frame)
    return Preview(policy, tuple(frames), ranked, fallback)


def verify_detail(context, plan: Preview, capture: Callable[[], Observation]):
    """Corroborate the top suggestion with two independent detail observations."""
    if not plan.ranked:
        raise Blocked("no_candidate")
    seen = {f.frame_id for f in plan.frames}
    evidence = []
    for _ in range(2):
        frame = _read(context, capture, plan.policy, "detail", seen)
        if frame.cars != plan.ranked[:1]:
            raise Blocked("detail_changed", frame)
        evidence.append(frame)
    return tuple(evidence)


def _wide_intro(ev, layout, rating, league, anchors):
    """Clipped introductions still need spatial evidence independent of the title."""
    width, height = layout.canvas_width, layout.canvas_height
    head = {w.text for w in ev.region((0, height*.067, width*.52, height*.38), .83)}
    footer = {w.text for w in ev.region((0, height*.76, width, height*.985), .83)}
    title = bool(head & {"经典系列赛", "世界系列赛", "CLASSICSERIES"})
    clipped = bool(head & {"典系列赛", "经典系列", "界系列赛", "世界系列"})
    score = any("评级分" in w.text or "段位分" in w.text
                for w in ev.region((0, height*.35, width*.45, height*.60), .80))
    choice = bool(footer & {"选车", "选择车辆", "奖励"})
    if title and (anchors or choice or score or "开始" in footer):
        return True
    if clipped and anchors >= 2 and (score or choice):
        return True
    return rating is not None and choice and (score or league is not None)
