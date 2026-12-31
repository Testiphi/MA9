"""Apply literal event rules only to verified event, car and track evidence."""
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
import re
import unicodedata
from ..vehicle_screen import normalize_vehicle_key as key

from . import event_playbooks as ep
from .semantic_catalog import _ACTIVE
from ..race_strategy_schema import validate_track_strategy_v2


def roots(owner=None):
    default = _ACTIVE.get()
    bundle = getattr(owner, "bundle_root", None)
    if not isinstance(bundle, (str, Path)):
        bundle = None
    data = getattr(owner, "root", None) if bundle else getattr(owner, "data_root", None)
    bundle = bundle or getattr(owner, "root", None)
    if not isinstance(bundle, (str, Path)):
        return default.bundle_root, default.data_root
    return bundle, data if isinstance(data, (str, Path)) else None


def lookup(owner, mode, title, stage=None):
    if not title:
        return None
    return ep.match_event_playbook(ep.load_resolved_playbooks(*roots(owner)), mode, title, stage)


def hunt(owner, title):
    return lookup(owner, "hunt", f"寻车赛事：{title}") if title else None


def daily(port):
    if getattr(port, "condition_rotation", None):
        return lookup(port.host, "daily_conditional", port.condition_rotation.current)
    if getattr(port, "hunt_session", None) and not port.hunt_session.ranked:
        return hunt(port.host, port.hunt_session.title or port.hunt_car)


def season(session):
    mode = "weekend_rampage" if getattr(session, "season_kind", None) == "weekend_rampage" else "season_special"
    title = getattr(session, "featured_car", None) or getattr(session, "event", None)
    return lookup(session, mode, title, getattr(session, "level", None))


def loot(host):
    return lookup(host, "daily_loot", "每日车辆战利品")


def priorities(book, owner):
    policy = ep.resolve_playbook_car_policy(book)
    aliases = ep.load_resolved_vehicle_aliases(*roots(owner))
    names = {ep._fold(k): v for k, v in aliases.items()}
    return tuple(names.get(ep._fold(c), c) for c in policy["priority_cars"])


def apply_policy(policy, book, owner, *, loot_mode=False):
    """Keep explicit slots, mandatory mission targets and the host's final eligibility check."""
    if not book or policy.slot_order:
        return policy
    from .car_picker import canonical_car_key as key
    cfg = ep.resolve_playbook_car_policy(book)
    targets = priorities(book, owner)
    attr = "priority_ids" if loot_mode else "priority_cars"
    original = getattr(policy, attr)
    if not policy.allow_any_fallback:
        allowed = {key(n) for n in original}
        targets = tuple(n for n in targets if key(n) in allowed)
    fallback = cfg["allow_fallback"]
    order = tuple(dict.fromkeys((*targets, *(original if fallback else ()))))
    if loot_mode:
        order = tuple(key(n) for n in order)
    extra = {} if loot_mode else dict(strict_priority_order=cfg["strict_priority"])
    return replace(policy, **{attr: order}, **extra, min_score=max(policy.min_score, cfg["min_score"]),
                   allow_any_fallback=fallback and policy.allow_any_fallback,
                   required_keys=None if fallback else frozenset(key(n) for n in targets))


def route_payload(owner, book, doc, car, rating):
    if not book or not doc or not book["routes"]:
        return None
    identity = {k: doc.get(k) for k in ("city", "track", "event_id")}
    payload = ep.resolve_playbook_route(book, **identity, car=car, rating=rating,
                                        aliases=ep.load_resolved_vehicle_aliases(*roots(owner)))
    if payload and all(payload.get(k) == value for k, value in identity.items() if k in payload):
        return payload


def strategy(doc, payload):
    if not payload or payload["kind"] != "strategy_v2":
        return None
    variant = dict(doc, **payload["strategy"])
    notes = {a["id"]: a["note"] for a in doc.get("actions", ()) if "id" in a and "note" in a}
    variant["actions"] = [dict(a, note=notes[a["id"]]) if a.get("id") in notes and "note" not in a else a
                          for a in variant["actions"]]
    if variant.get("status") not in (None, "verified_live", "scouted"):
        return None
    try:
        validate_track_strategy_v2(variant)
    except ValueError:
        return None
    return variant


def hunt_strategy(doc, car, rating, owner=None, title=None):
    payload = route_payload(owner, hunt(owner, title or car), doc, car, rating)
    return strategy(doc, payload) or doc


def legacy_hunt_cars(session):
    book = hunt(session, session.event)
    if not book:
        return [session.event]
    names = priorities(book, session)
    fallback = (session.event,) if book["car_policy"]["allow_fallback"] else ()
    return list(dict.fromkeys((*names, *fallback)))


def ready_allowed(book, owner, ready):
    if not book:
        return True
    car = dict(title=ready.car, score=ready.rating)
    return ep.select_playbook_car(book, [car], ep.load_resolved_vehicle_aliases(*roots(owner))) is not None


def season_card(session, cards):
    book = season(session)
    if not book:
        return cards[0] if cards else None
    names = priorities(book, session)
    cfg = ep.resolve_playbook_car_policy(book)
    ranked = []
    for card in cards:
        name = identify(card.title, session.vehicles) or card.title
        score = getattr(card, "score", None)
        if type(score) is int and score < cfg["min_score"]:
            continue
        if name in names or cfg["allow_fallback"]:
            rank = (names.index(name) if cfg["strict_priority"] else 0) if name in names else len(names)
            ranked.append((rank, -(score or 0), card))
    return min(ranked, key=lambda x: x[:2])[2] if ranked else None


class VehicleCatalog(tuple):
    """Keep the resolver roots with the immutable catalog, never cache an installed alias table."""

    def __new__(cls, rows, bundle_root=None, data_root=None):
        obj = super().__new__(cls, rows)
        obj.bundle_root, obj.root = bundle_root, data_root
        return obj


def alias_name(text, vehicles):
    if not text:
        return text
    from .semantic_catalog import _stamp
    bundle, data = roots(vehicles)
    folder = Path(data or bundle) / "overrides"
    generation = (_stamp(Path(bundle) / ep.ALIASES_REL), _stamp(folder), _stamp(folder / "manifest.json"),
                  _stamp(folder / ep.ALIASES_REL))
    return _aliases(bundle, data, generation).get(ep._fold(text), text)


@lru_cache(maxsize=8)
def _aliases(bundle, data, generation):
    return {ep._fold(k): v for k, v in ep.load_resolved_vehicle_aliases(bundle, data).items()}


def corroborated_heading(name, captions, vehicles):
    a, b = [identify(caption, vehicles) for caption in captions]
    observed = key(name)
    if a and a == b and any(observed == key(a)[:i]+"i"+key(a)[i:] for i in range(len(key(a)))):
        return a


def plate_matches(car, name, token):
    parts = car.split()
    return (name.startswith(key(parts[0])) and token in name
            and any(t.lower().split("-")[0] == token for t in parts[1:]))


GTR50 = "Nissan GTR-50 Italdesign"


def compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def region(rows, rect, minimum=.70):
    left, top, right, bottom = rect
    found = []
    for row in rows:
        if len(row.get("box") or []) != 4 or row.get("confidence", 0) < minimum:
            continue
        x, y, w, h = row["box"]
        if left <= x+w/2 < right and top <= y+h/2 < bottom:
            found.append((y+h/2, x, compact(row["text"])))
    return sorted(found)


def text_in(rows, rect, minimum=.70):
    return "".join(t for _, _, t in region(rows, rect, minimum))


def vehicle_key(title):
    name = key(title)
    # The full GTR-50 name also appears with the design credit spelled out.
    # Do not use a bare GT-R, a model year, or an event date as an alias.
    return key(GTR50) if name == "nissangtr50byitaldesign" else name


def identify(title, vehicles, grade=None):
    """No fuzzy matching, particularly for LE/LEGO variants and short model codes."""
    name = vehicle_key(alias_name(title, vehicles)).replace("o", "0")
    matches = [
        v["title"] for v in vehicles
        if (not grade or v["class"] == grade)
        and name in {
            key(v["title"]).replace("o", "0"),
            key(compact(v["title"])).replace("o", "0"),
        }
    ]
    return matches[0] if name and len(matches) == 1 else None
