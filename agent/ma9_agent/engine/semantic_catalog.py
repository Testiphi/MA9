"""Immutable event vocabulary. Only literal labels, never OCR patterns or input policy."""
from __future__ import annotations

from collections.abc import Sequence, Set
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
import sys
import unicodedata

from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND
from .resource_pack import ResourceResolver

EVENT_SEMANTICS_REL = "data/sources/event_semantics.json"
_NEGATIVE = ("paid_tokens", "excluded_titles", "excluded_prefixes", "excluded_suffixes",
             "excluded_descriptions", "unavailable")
_LABELS = ("cup_titles", "hunt_titles", "upper_titles", "trial_titles", "upper_subtitles",
           "trial_subtitles", "weekend_titles", "arena_titles", "upper_aliases", "trial_aliases", "weekend_aliases")
_KEYS = {"schema_version", "rotations", "brand_fixes", "tabs", *_NEGATIVE, *_LABELS}


def _roots():
    here = Path(__file__).resolve()
    if getattr(sys, "frozen", False):
        return ResourceResolver(Path(sys.executable).resolve().parents[2])
    # Chaquopy unpacks Python under files/chaquopy. AssetBundleExtractor publishes
    # the immutable racing data separately from the user-writable rule packs.
    for path in here.parents:
        if path.name == "files" and (path.parent / "no_backup/ma9_bundle").is_dir():
            return ResourceResolver(path.parent / "no_backup/ma9_bundle", path / "ma9_data")
    return ResourceResolver(here.parents[3])


_DEFAULT = _roots()
_ACTIVE = ContextVar("event_resources", default=_DEFAULT)


@dataclass(frozen=True, slots=True)
class EventSemantics:
    cup_titles: tuple
    hunt_titles: tuple
    paid_tokens: tuple
    excluded_titles: tuple
    excluded_prefixes: tuple
    excluded_suffixes: tuple
    excluded_descriptions: tuple
    brand_fixes: tuple
    rotations: tuple
    upper_titles: tuple
    upper_subtitles: tuple
    trial_titles: tuple
    trial_subtitles: tuple
    weekend_titles: tuple
    arena_titles: tuple
    upper_aliases: tuple
    trial_aliases: tuple
    weekend_aliases: tuple
    tabs: tuple
    unavailable: tuple

    @property
    def grades(self):
        return "".join(t[0] for t in self.cup_titles)

    @property
    def hunt_prefix(self):
        return "(?:" + "|".join(map(re.escape, self.hunt_titles)) + ")"

    @property
    def trial_labels(self):
        return frozenset((*self.trial_titles, *self.trial_subtitles))

    @property
    def tab_hints(self):
        return frozenset((*self.tabs[0], *(group[0] for group in self.tabs[1:])))

    @property
    def preview_markers(self):
        upper = set(self.upper_titles).intersection(self.upper_aliases)
        subtitles = set(self.trial_subtitles).difference(self.trial_titles)
        return (*self.upper_subtitles, *upper, *subtitles, *self.weekend_titles[1:])

    @property
    def goal_names(self):
        return (*self.trial_aliases, *self.trial_labels, *self.weekend_aliases, self.weekend_titles[0])

    def card_unavailable(self, text):
        return any(word in text for word in self.unavailable)

    def excluded(self, title, desc=""):
        t, d = (_compact(s or "") for s in (title, desc))
        return (not t or any(k in t or k in d for k in self.paid_tokens)
                or any(k in t for k in self.excluded_titles) or t in self.cup_titles
                or t.startswith(self.hunt_titles + self.excluded_prefixes) or t.endswith(self.excluded_suffixes)
                or any(k in d for k in self.hunt_titles + self.excluded_descriptions))


def _compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _array(values, minimum=1, maximum=64):
    if not isinstance(values, list) or not minimum <= len(values) <= maximum:
        raise ValueError("invalid event semantics array")
    return values


def _label(value, *, negative=False):
    if (not isinstance(value, str) or not 1 <= len(value) <= 48 or value != _compact(value)
            or not re.fullmatch(r"[一-鿿A-Za-z0-9·+\-]+", value) or value.isdigit()):
        raise ValueError("invalid event label")
    if not negative and (SPEND.search(value.upper()) or PRICE_OR_CONFIRMATION.search(value.upper())):
        raise ValueError("payment token in event label")
    return value


def _labels(raw, *, negative=False):
    labels = tuple(_label(v, negative=negative) for v in _array(raw))
    if len(set(labels)) != len(labels):
        raise ValueError("duplicate event label")
    return labels


def _distinct(groups):
    used = set()
    for group in groups:
        if used.intersection(group):
            raise ValueError("ambiguous event or tab")
        used.update(group)


def _rotation(group):
    rows = []
    for row in _array(group, 5, 5):
        track, *cars = _array(row, 4, 4)
        if (cars.count(None) > 1 or not all(isinstance(c, str) and 1 <= len(c) <= 96 and c == c.strip()
                and c.isprintable() and not SPEND.search(c.upper()) for c in cars if c is not None)):
            raise ValueError("invalid cup rotation")
        rows.append((_label(track), *cars))
    return tuple(rows)


def _parse(doc):
    if (not isinstance(doc, dict) or doc.keys() != _KEYS or type(doc["schema_version"]) is not int
            or doc["schema_version"] != 1):
        raise ValueError("invalid event_semantics schema")
    fields = {k: _labels(doc[k], negative=k in _NEGATIVE) for k in (*_LABELS, *_NEGATIVE)}
    cups = fields["cup_titles"]
    if len(cups) != 5 or any(not re.fullmatch(r"[A-Z]级杯", title) for title in cups):
        raise ValueError("invalid cup titles")
    tabs = tuple(_labels(group) for group in _array(doc["tabs"], 6, 6))
    _distinct(tabs)
    fixes = []
    for pair in _array(doc["brand_fixes"]):
        src, dst = _array(pair, 2, 2)
        if (not all(isinstance(s, str) and re.fullmatch(r"[a-z0-9][a-z0-9 ]{2,47}", s) for s in pair)
                or src == dst or src in dict(fixes) or any(SPEND.search(s.upper()) for s in pair)):
            raise ValueError("invalid brand correction")
        fixes.append((src, dst))
    rotations = tuple(_rotation(group) for group in _array(doc["rotations"]))
    if len(set(rotations)) != len(rotations):
        raise ValueError("duplicate cup rotation")
    rules = EventSemantics(**fields, tabs=tabs, brand_fixes=tuple(fixes), rotations=rotations)
    _distinct((rules.upper_titles + rules.upper_subtitles + rules.upper_aliases,
               (*rules.trial_labels, *rules.trial_aliases), rules.arena_titles,
               rules.weekend_titles + rules.weekend_aliases, rules.hunt_titles, rules.cup_titles))
    return rules


@lru_cache(maxsize=1)
def _builtin():
    return _parse(json.loads(_DEFAULT.builtin_path(EVENT_SEMANTICS_REL).read_bytes()))


def parse_event_semantics(doc):
    """Validate a complete snapshot against the installation's non-removable safeguards."""
    rules = _parse(doc)
    base = _builtin()
    if any(getattr(base, k)[0] != getattr(rules, k)[0] for k in ("trial_titles", "weekend_titles", "upper_titles")):
        raise ValueError("canonical event identity changed")
    if rules.cup_titles != base.cup_titles:
        raise ValueError("cup order must match the rotation columns")
    if any(a[0] != b[0] or not set(a) <= set(b) for a, b in zip(base.tabs, rules.tabs)):
        raise ValueError("missing or reordered tab group")
    for key in (*_NEGATIVE, *_LABELS):
        if not set(getattr(base, key)) <= set(getattr(rules, key)):
            raise ValueError(f"missing protected labels in {key}")
    blocked = rules.paid_tokens + rules.excluded_titles + rules.excluded_prefixes + rules.excluded_suffixes + rules.unavailable
    for labels in [*(getattr(rules, k) for k in _LABELS), *rules.tabs]:
        if any(term in label for label in labels for term in blocked):
            raise ValueError("excluded title registered as an event")
    return rules


def validate_event_semantics_schema(doc):
    parse_event_semantics(doc)


def _load(resolver):
    builtin = resolver.builtin_path(EVENT_SEMANTICS_REL)
    path = resolver.resolve_resource(EVENT_SEMANTICS_REL)
    for candidate in dict.fromkeys((path, builtin)):
        try:
            return parse_event_semantics(json.loads(candidate.read_bytes()))
        except (OSError, ValueError, RecursionError):
            continue
    return _builtin()


def load_event_semantics(bundle_root, data_root=None):
    return _load(ResourceResolver(bundle_root, data_root))


@contextmanager
def event_resources(bundle_root, data_root=None):
    """Bind an isolated host or offline replay without changing other concurrent sessions."""
    token = _ACTIVE.set(ResourceResolver(bundle_root, data_root))
    try:
        yield catalog()
    finally:
        _ACTIVE.reset(token)


def _stamp(path):
    try:
        s = path.lstat()
        return s.st_mtime_ns, s.st_ctime_ns, s.st_size, s.st_ino
    except OSError:
        return None


@lru_cache(maxsize=8)
def _snapshot(resolver, generation):
    return _load(resolver)


def catalog():
    """Invalidate after installation, removal or disk corruption, including same-version packs."""
    resolver = _ACTIVE.get()
    folder = resolver.data_root / "overrides"
    if not folder.exists():
        if resolver == _DEFAULT:
            return _builtin()
        return _snapshot(resolver, _stamp(resolver.builtin_path(EVENT_SEMANTICS_REL)))
    return _snapshot(resolver, (_stamp(folder), _stamp(folder / "manifest.json"), _stamp(folder / EVENT_SEMANTICS_REL)))


def is_excluded_daily_title(title: str, desc: str = "") -> bool:
    return catalog().excluded(title, desc)


def home_neighbor_count(others):
    return sum(not set(group).isdisjoint(others) for group in catalog().tabs[1:])


def screen_attribute(name):
    fields = {"HUNT_TITLES": "hunt_titles", "HUNT_PREFIX": "hunt_prefix", "ROTATIONS": "rotations"}
    if name not in fields:
        raise AttributeError(name)
    return getattr(catalog(), fields[name])


@dataclass(frozen=True, slots=True, eq=False)
class SeriesNames(Set):
    """Read-only membership view for callers retaining a from-import across a pack swap."""
    _from_iterable = frozenset

    key: str

    def __iter__(self):
        return iter(getattr(catalog(), self.key))

    def __len__(self):
        return len(getattr(catalog(), self.key))

    def __contains__(self, name):
        return name in getattr(catalog(), self.key)


class UpperTitles(Sequence):
    def __getitem__(self, index):
        return catalog().upper_titles[index]

    def __len__(self):
        return len(catalog().upper_titles)

    def __iter__(self):
        return iter(catalog().upper_titles)

    def __eq__(self, other):
        return catalog().upper_titles == other
