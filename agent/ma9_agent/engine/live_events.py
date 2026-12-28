"""Pure-data live event rotation rules (`data/sources/live_events.json`).

Strictly declarative: only exact/substring tokens, event identities, sibling
pair groups, and prescribed-car labels. Never executes code or user regexes,
and never relaxes ranked-event exclusions or spending gates.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Mapping

LIVE_EVENTS_REL = "data/sources/live_events.json"
MANDATORY_EXCLUDED_TOKENS: frozenset[str] = frozenset({
    "巅峰赛", "寻车", "暴动", "排名赛", "专属排名",
})
_FORBIDDEN_EVENT_TOKENS: tuple[str, ...] = (
    "巅峰赛", "寻车", "暴动", "排名赛", "专属排名", "擂台",
)
_ALLOWED_TOP_KEYS: frozenset[str] = frozenset({
    "schema_version", "updated_at", "condition_events",
    "condition_keywords", "excluded_title_tokens",
})
_ALLOWED_EVENT_KEYS: frozenset[str] = frozenset({
    "id", "identity", "prefix", "require_token", "suffix",
    "pair_group", "direct_prescribed_car", "enabled",
})
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


@dataclass(frozen=True)
class LiveEventRule:
    id: str
    identity: str
    prefix: str = ""
    require_token: str = ""
    suffix: str = ""
    pair_group: str = ""
    direct_prescribed_car: str | None = None
    enabled: bool = True


@dataclass(frozen=True)
class LiveEventsRules:
    events: tuple[LiveEventRule, ...]
    condition_keywords: tuple[str, ...]
    excluded_title_tokens: tuple[str, ...]

    def active_events(self) -> tuple[LiveEventRule, ...]:
        return tuple(ev for ev in self.events if ev.enabled)

    def resolve_title(self, normalized_upper: str) -> str:
        """Resolve a folded uppercase condition header against pure-data rules."""
        if not normalized_upper or any(tok in normalized_upper for tok in self.excluded_title_tokens):
            return ""
        prefixed = False
        for ev in self.active_events():
            if normalized_upper == ev.identity:
                return ev.identity
            if ev.prefix and normalized_upper.startswith(ev.prefix):
                prefixed = True
                if ((not ev.require_token or ev.require_token in normalized_upper)
                        and (not ev.suffix or normalized_upper.endswith(ev.suffix))):
                    return ev.identity
        if prefixed:
            return ""  # A shared prefix without suffix/token match never authorizes launch.
        return normalized_upper

    def matches_gallery_prefix(self, normalized_upper: str) -> bool:
        if not normalized_upper or any(tok in normalized_upper for tok in self.excluded_title_tokens):
            return False
        return any(ev.prefix and normalized_upper.startswith(ev.prefix) for ev in self.active_events())

    def is_known_identity(self, identity: str) -> bool:
        return any(ev.identity == identity for ev in self.active_events())

    def has_condition_keyword(self, identity: str) -> bool:
        return any(kw in identity for kw in self.condition_keywords)

    def pair_siblings(self, identity: str) -> frozenset[str]:
        active = self.active_events()
        group = next((ev.pair_group for ev in active if ev.identity == identity and ev.pair_group), "")
        if not group:
            return frozenset()
        return frozenset(ev.identity for ev in active if ev.pair_group == group)

    def tag(self, identity: str) -> str:
        return next((ev.id for ev in self.active_events() if ev.identity == identity), "condition")

    def direct_prescribed_car(self, identity: str) -> str | None:
        return next((ev.direct_prescribed_car for ev in self.active_events()
                     if ev.identity == identity and ev.direct_prescribed_car), None)


DEFAULT_LIVE_EVENTS = LiveEventsRules(
    events=(
        LiveEventRule(
            id="ps_trial",
            identity="LEGOTECHNICBUGATTICHIRONPURSPORT:试驾赛事",
            prefix="LEGOTECHNICBUGATTI",
            require_token="CHIRONPURSPORT",
            suffix="试驾赛事",
            pair_group="lego_chiron_ps",
            direct_prescribed_car="LEGO Technic Bugatti Chiron Pur Sport",
            enabled=True,
        ),
        LiveEventRule(
            id="ps_debut",
            identity="LEGOTECHNICBUGATTICHIRONPURSPORT:惊艳亮相",
            prefix="LEGOTECHNICBUGATTI",
            require_token="CHIRONPURSPORT",
            suffix="惊艳亮相",
            pair_group="lego_chiron_ps",
            direct_prescribed_car=None,
            enabled=True,
        ),
    ),
    condition_keywords=("试驾赛事", "惊艳亮相", "条件赛", "庆典", "狂欢", "派对"),
    excluded_title_tokens=("巅峰赛", "寻车", "暴动", "排名赛", "专属排名"),
)


def _check_str(val: Any, name: str, *, max_len: int, allow_empty: bool = False) -> str:
    if not isinstance(val, str):
        raise ValueError(f"live_events {name} must be a string")
    text = val.strip()
    if (not allow_empty and not text) or len(text) > max_len or "\x00" in text:
        raise ValueError(f"live_events {name} invalid or exceeds length {max_len}")
    return text


def _validate_event_entry(raw: Any, seen_ids: set[str], seen_identities: set[str]) -> LiveEventRule:
    if not isinstance(raw, dict):
        raise ValueError("live_events condition_events entry must be an object")
    extra = set(raw) - _ALLOWED_EVENT_KEYS
    if extra:
        raise ValueError(f"live_events unexpected event keys: {sorted(extra)}")
    ev_id = _check_str(raw.get("id"), "id", max_len=48)
    if not _SLUG_RE.fullmatch(ev_id) or ev_id in seen_ids:
        raise ValueError(f"live_events invalid or duplicate id: {ev_id!r}")
    seen_ids.add(ev_id)
    identity = _check_str(raw.get("identity"), "identity", max_len=96).upper().replace("：", ":")
    if identity in seen_identities or any(tok in identity for tok in _FORBIDDEN_EVENT_TOKENS):
        raise ValueError(f"live_events forbidden or duplicate identity: {identity!r}")
    seen_identities.add(identity)
    prefix = _check_str(raw.get("prefix", ""), "prefix", max_len=64, allow_empty=True).upper()
    req = _check_str(raw.get("require_token", ""), "require_token", max_len=64, allow_empty=True).upper()
    suffix = _check_str(raw.get("suffix", ""), "suffix", max_len=32, allow_empty=True).upper()
    group = _check_str(raw.get("pair_group", ""), "pair_group", max_len=48, allow_empty=True)
    if group and not _SLUG_RE.fullmatch(group):
        raise ValueError(f"live_events invalid pair_group: {group!r}")
    car_raw = raw.get("direct_prescribed_car")
    car = None if car_raw is None else _check_str(car_raw, "direct_prescribed_car", max_len=80)
    enabled = raw.get("enabled", True)
    if type(enabled) is not bool:
        raise ValueError(f"live_events enabled must be bool for {ev_id}")
    return LiveEventRule(ev_id, identity, prefix, req, suffix, group, car, enabled)


def parse_live_events(doc: Mapping[str, Any]) -> LiveEventsRules:
    """Validate and parse a pure-data ``live_events.json`` document fail-closed."""
    if not isinstance(doc, Mapping) or doc.get("schema_version") != 1:
        raise ValueError("live_events schema_version must be 1")
    extra_top = set(doc) - _ALLOWED_TOP_KEYS
    if extra_top:
        raise ValueError(f"live_events unexpected top-level keys: {sorted(extra_top)}")
    if "updated_at" in doc:
        _check_str(doc.get("updated_at"), "updated_at", max_len=32)
    raw_events = doc.get("condition_events")
    if not isinstance(raw_events, list) or len(raw_events) > 64:
        raise ValueError("live_events condition_events must be a list of <= 64 entries")
    seen_ids: set[str] = set()
    seen_identities: set[str] = set()
    events = tuple(_validate_event_entry(item, seen_ids, seen_identities) for item in raw_events)

    raw_kws = doc.get("condition_keywords")
    if not isinstance(raw_kws, list) or not (1 <= len(raw_kws) <= 32):
        raise ValueError("live_events condition_keywords must have 1..32 entries")
    kws = tuple(_check_str(k, "condition_keywords[]", max_len=24).upper() for k in raw_kws)
    if any(tok in kw for kw in kws for tok in _FORBIDDEN_EVENT_TOKENS):
        raise ValueError("live_events condition_keywords cannot match excluded/ranked events")

    raw_excl = doc.get("excluded_title_tokens")
    if not isinstance(raw_excl, list) or not (len(MANDATORY_EXCLUDED_TOKENS) <= len(raw_excl) <= 48):
        raise ValueError("live_events excluded_title_tokens invalid length")
    excl = tuple(_check_str(t, "excluded_title_tokens[]", max_len=24).upper() for t in raw_excl)
    if not MANDATORY_EXCLUDED_TOKENS.issubset(set(excl)):
        missing = sorted(MANDATORY_EXCLUDED_TOKENS - set(excl))
        raise ValueError(f"live_events missing mandatory excluded_title_tokens: {missing}")

    return LiveEventsRules(events=events, condition_keywords=kws, excluded_title_tokens=excl)


def validate_live_events_schema(doc: Mapping[str, Any]) -> None:
    """Schema validator hook called by ``resource_pack.validate_resource_payload``."""
    parse_live_events(doc)


def load_live_events(bundle_root: str | Path, data_root: str | Path | None = None) -> LiveEventsRules:
    """Resolve ``data/sources/live_events.json`` through ``ResourceResolver``, falling back safely."""
    from .resource_pack import ResourceResolver

    try:
        path = ResourceResolver(bundle_root, data_root).resolve_resource(LIVE_EVENTS_REL)
        if not path.is_file():
            return DEFAULT_LIVE_EVENTS
        doc = json.loads(path.read_text(encoding="utf-8"))
        return parse_live_events(doc)
    except (OSError, ValueError):
        return DEFAULT_LIVE_EVENTS


__all__ = [
    "DEFAULT_LIVE_EVENTS", "LIVE_EVENTS_REL", "MANDATORY_EXCLUDED_TOKENS",
    "LiveEventRule", "LiveEventsRules", "load_live_events",
    "parse_live_events", "validate_live_events_schema",
]
