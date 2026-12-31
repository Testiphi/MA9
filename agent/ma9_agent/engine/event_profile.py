"""Closed, immutable event data. Profiles describe eligibility and never grant an action."""
from __future__ import annotations

from dataclasses import dataclass, fields
from functools import lru_cache
from pathlib import Path
import json
import re


def _sequence(values, name, valid, *, optional=False):
    if (type(values) is not list or not (values or optional) or len(values) > 64
            or not all(valid(v) for v in values) or len(set(values)) != len(values)):
        raise ValueError(f"Invalid {name}")
    return tuple(values)


def _label(value):
    return type(value) is str and 0 < len(value) <= 64 and value.isprintable() and not any(c.isspace() for c in value)


def _object(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError("Duplicate profile field")
    return obj


@dataclass(frozen=True, slots=True)
class EventProfile:
    event_id: str
    mode_key: str
    display_name: str
    positive_anchors: tuple[str, ...]
    negative_anchors: tuple[str, ...]
    allow_without_featured: bool
    allowed_ticket_costs: tuple[int, ...]
    picker_strategy: str
    min_rating_ratio: float
    allowed_classes: tuple[str, ...]
    allowed_stars: tuple[int, ...]
    priority_override_key: str
    completion_memo_scope: str
    yield_on_tickets_exhausted: bool
    playbook_id: str

    @classmethod
    def from_dict(cls, data):
        if type(data) is not dict or set(data) != {f.name for f in fields(cls)}:
            raise ValueError("Unknown or missing EventProfile field")
        args = data.copy()
        for key in ("event_id", "mode_key", "priority_override_key", "playbook_id"):
            if not _label(args[key]) or not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*", args[key]):
                raise ValueError(f"Invalid {key}")
        if not _label(args["display_name"]) or not re.search("[一-鿿]", args["display_name"]):
            raise ValueError("Missing Chinese display name")
        if type(args["allow_without_featured"]) is not bool or args["yield_on_tickets_exhausted"] is not True:
            raise ValueError("Invalid gallery or exhaustion policy")
        if (args["picker_strategy"] not in ("rating", "condition", "grade", "hunt")
                or args["completion_memo_scope"] not in ("mode", "title", "grade", "vehicle")):
            raise ValueError("Unknown strategy or memo scope")
        ratio = args["min_rating_ratio"]
        if type(ratio) not in (int, float) or not 0 < ratio <= 1:
            raise ValueError("Invalid rating ratio")
        args["min_rating_ratio"] = float(ratio)
        for key in ("positive_anchors", "negative_anchors"):
            args[key] = _sequence(args[key], key, _label)
        denied = args["negative_anchors"]
        if not {"充值", "排行榜", "商店"} <= set(denied) or any(
                n in p for p in args["positive_anchors"] for n in denied):
            raise ValueError("Missing or conflicting gallery exclusions")
        args["allowed_ticket_costs"] = _sequence(args["allowed_ticket_costs"], "allowed_ticket_costs",
                                               lambda x: type(x) is int and 0 <= x <= 3)
        args["allowed_classes"] = _sequence(args["allowed_classes"], "allowed_classes",
                                          lambda x: _label(x) and x in tuple("DCBAS"), optional=True)
        args["allowed_stars"] = _sequence(args["allowed_stars"], "allowed_stars",
                                        lambda x: type(x) is int and 1 <= x <= 6, optional=True)
        return cls(**args)

    @classmethod
    def load(cls, event_id):
        for profile in load_event_profiles():
            if profile.event_id == event_id:
                return profile
        raise ValueError(f"Unknown event {event_id}")


def parse_event_profiles(raw: str | bytes) -> tuple[EventProfile, ...]:
    doc = json.loads(raw, object_pairs_hook=_object)
    if (type(doc) is not dict or set(doc) != {"schema_version", "profiles"}
            or type(doc["schema_version"]) is not int or doc["schema_version"] != 1
            or type(doc["profiles"]) is not list or not doc["profiles"]):
        raise ValueError("Invalid event profile catalog")
    profiles = tuple(EventProfile.from_dict(item) for item in doc["profiles"])
    if len({p.event_id for p in profiles}) != len(profiles):
        raise ValueError("Duplicate event id")
    return profiles


def _packaged_credits() -> EventProfile:
    # Generated from event_profiles.json for Python-only distributions predating this asset.
    # The source contract test requires exact equality. Never recover from invalid data.
    return EventProfile.from_dict(dict(
        event_id="daily.credits", mode_key="daily.credits", display_name="金币争夺战",
        positive_anchors=["金币争夺战"],
        negative_anchors=["充值", "排行榜", "排名奖励", "商店", "购买", "特惠", "寻车竞赛", "巅峰赛", "专属排名赛事"],
        allow_without_featured=True, allowed_ticket_costs=[0, 1], picker_strategy="rating",
        min_rating_ratio=1, allowed_classes=[], allowed_stars=[], priority_override_key="credits",
        completion_memo_scope="mode", yield_on_tickets_exhausted=True, playbook_id="default",
    ))


@lru_cache(maxsize=1)
def load_event_profiles() -> tuple[EventProfile, ...]:
    relative = "data/sources/event_profiles.json"
    resource = Path(__file__).resolve().parents[1] / relative
    if not resource.is_file():
        from .semantic_catalog import _roots
        resource = _roots().builtin_path(relative)
        if not resource.exists():
            return (_packaged_credits(),)
    return parse_event_profiles(resource.read_bytes())
