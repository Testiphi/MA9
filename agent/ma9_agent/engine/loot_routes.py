"""Validate the seven daily routes. Loading OCR takes precedence over the calendar fallback."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ..loot_replay import daily_replay
from . import event_runtime as events


@dataclass(frozen=True)
class LootRoute:
    doc: Mapping[str, Any]
    replay: Any = None

    def evidence(self) -> dict[str, Any]:
        gestures = self.replay.gestures if self.replay is not None else self.doc["actions"]
        return dict(event_id=self.doc["event_id"], kind="replay" if self.replay else "strategy",
                    actions=len(gestures), track=self.doc["track"], status=self.doc["status"])


class _LocalStrategy(dict):
    """Preserve provenance without adding fields to the closed strategy schema."""


def weekly_routes(catalog, rules) -> dict[tuple[str, str], Mapping[str, Any]]:
    """The calendar specifies the permitted set, never a fallback when the map is unreadable."""
    week = rules.get("week")
    if catalog is None or not isinstance(week, (list, tuple)) or len(week) != 7:
        return {}
    routes = {}
    ids = set()
    for item in week:
        if not isinstance(item, (tuple, list)) or len(item) != 3:
            return {}
        city, track, event_id = item
        if (not isinstance(city, str) or not isinstance(track, str) or type(event_id) is not int
                or event_id in ids or (city, track) in routes):
            return {}
        doc = catalog.get(city, track, allowed_statuses=("verified_live", "scouted"), allow_leaf_fallback=False)
        if (not isinstance(doc, Mapping) or doc.get("city") != city or doc.get("track") != track
                or doc.get("event_id") != event_id or doc.get("status") not in ("verified_live", "scouted")
                or not doc.get("actions")):
            return {}
        key = f"{city}/{track}"
        if key in getattr(catalog, "bundle", {}).get("local_route_keys", ()):
            doc = _LocalStrategy(doc)
        routes[city, track] = doc
        ids.add(event_id)
    return routes


def _book_route(host, doc, car, selection, source, rules):
    payload = events.route_payload(host, events.loot(host), doc, selection.get("vehicle_title"), car["rating"])
    if not payload:
        return None
    if strategy := events.strategy(doc, payload):
        return LootRoute(strategy)
    if "loot" not in payload:
        return None
    from .route_share import _merge_loot_rules, decode_share_code, encode_share_code
    import json

    try:
        decoded = decode_share_code(encode_share_code(payload))
        merged = json.loads(_merge_loot_rules(rules, decoded))
        entry = merged["routes"][str(doc["event_id"])]
        if not decoded.variant_key:
            entry.pop("variants", None)
        replay = daily_replay(doc, car, source, rules=merged)
        if replay and replay.route == decoded.route_id:
            return LootRoute(doc, replay)
    except (ValueError, KeyError, TypeError):
        return None


def route_for_car(doc, selection, source, rules, *, host=None) -> LootRoute:
    if isinstance(doc, _LocalStrategy) and f"{doc['city']}/{doc['track']}" not in rules.get("local_route_keys", ()):
        return LootRoute(doc)
    car = {
        "vehicle_title": str(selection.get("vehicle_title") or "").upper().replace("-", " "),
        "grade": "D",
        "rating": selection.get("score"),
    }
    if host is not None and f"{doc['city']}/{doc['track']}" not in rules.get("local_route_keys", ()):
        if matched := _book_route(host, doc, car, selection, source, rules):
            return matched
    return LootRoute(doc, daily_replay(doc, car, source, rules=rules))
