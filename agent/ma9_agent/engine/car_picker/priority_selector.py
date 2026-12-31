"""Resolve user rules once per pick. Ambiguous fragments never resolve to an arbitrary model."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import unicodedata

from .types import PolicyAction

LEAGUES = dict(zip(("青铜", "白银", "黄金", "白金", "传奇"), ("bronze", "silver", "gold", "platinum", "legend")))
ROOT = Path(__file__).resolve().parents[4]
trial_context = ContextVar("mp_trial_rule", default=None)


def _key(value):
    text = unicodedata.normalize("NFKD", (value or "").replace("™", "")).casefold()
    return "".join(c for c in text if c.isalnum())


def _json(path):
    try:
        return _mapping(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError):
        return {}


def _mapping(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, Mapping) else {}


def load_car_priority_overrides(car_priority_overrides=None, data_dir=None):
    if car_priority_overrides is not None:
        return _mapping(car_priority_overrides)
    try:
        from ..bridge_priority_options import get_active_car_priority_overrides
    except ImportError:
        active = {}
    else:
        active = _mapping(get_active_car_priority_overrides())
    directory = data_dir or os.getenv("MA9_DATA_DIR")
    return (active or _mapping(os.getenv("MA9_CAR_PRIORITY_JSON"))
            or (_json(Path(directory) / "state/car_priority_overrides.json") if directory else {}))


@lru_cache(maxsize=4)
def _catalog(root):
    data = Path(root) / "data"
    if not (data / "generated/vehicle_catalog.json").is_file():
        data = ROOT / "data"
    rows = _json(data / "generated/vehicle_catalog.json").get("vehicles", ())
    models = {r["id"]: r for r in rows}
    exact = {_key(v): k for k, r in models.items() for v in (k, r["title"])}
    aliases = defaultdict(set)
    for file in ("vehicle_name_aliases", "planner_names", "vehicle_cn_nicknames"):
        doc = _json(data / f"sources/{file}.json")
        for name, values in _mapping(doc.get("vehicles", doc)).items():
            if isinstance(values, str):
                name, values = values, [name]
            ident = exact.get(_key(name))
            if isinstance(values, Mapping):
                ident = ident or values.get("id")
                values = [v for field in ("aliases", "nicknames", "search_tokens", "cn_nicknames")
                          if isinstance(values.get(field), list) for v in values[field]]
            if ident in models and isinstance(values, list):
                for token in values:
                    if isinstance(token, str) and len(_key(token)) >= 2:
                        aliases[_key(token)].add(ident)
    for name, title in {"电驴": "DS Automobiles DS E-Tense", "DS E-Tense": "DS Automobiles DS E-Tense",
                        "莲花": "Lotus Elise Sprint 220", "KTM": "KTM X-Bow GTX"}.items():
        if _key(title) in exact:
            aliases[_key(name)] = {exact[_key(title)]}
    exact.update({k: next(iter(ids)) for k, ids in aliases.items() if len(ids) == 1 and k not in exact})
    return models, exact


@lru_cache(maxsize=2048)
def _resolve(key, root):
    models, exact = _catalog(root)
    if key in exact:
        return exact[key]  # Never fuzzy-match a known variant.
    if len(key) >= 5 and not key.startswith("car"):
        matches = [cid for cid, row in models.items() if key in _key(row["title"])
                   and ("lego" in key) == ("lego" in _key(row["title"]))]
        endings = [cid for cid in matches if _key(models[cid]["title"]).endswith(key)]
        if len(endings) == 1:
            return endings[0]
        if len(matches) == 1:
            return matches[0]
    return key


def exact_vehicle(value, root=ROOT):
    models, aliases = _catalog(root or ROOT)
    return models.get(aliases.get(_key(value)), {})


def vehicle_info(value, root=ROOT):
    root = root or ROOT
    return _catalog(root)[0].get(_resolve(_key(value), root), {})


@dataclass(frozen=True)
class PriorityRule:
    ordered: tuple = ()
    blocked: tuple = ()
    empty_fuel_behavior: str = "fallback_auto"
    root: Path = ROOT

    def __bool__(self):
        return bool(self.ordered or self.blocked)


def parse_rule(rule, root=None):
    if isinstance(rule, PriorityRule):
        return rule
    rule = _mapping(rule)
    root = Path(root or ROOT)

    def targets(*fields):
        names = (v for field in fields if isinstance(rule.get(field), (list, tuple))
                 for v in rule[field] if isinstance(v, str) and _key(v))
        return tuple(dict.fromkeys(_resolve(_key(v), root) for v in names))

    return PriorityRule(targets("ordered_ids", "ordered_titles", "preferred_ids", "preferred_titles"),
                        targets("blacklisted_ids", "blacklisted_titles"),
                        "wait_selected" if rule.get("empty_fuel_behavior") == "wait_selected" else "fallback_auto", root)


def priority_rule(mode, section="", car_priority_overrides=None, *, data_dir=None, root=None):
    options = load_car_priority_overrides(car_priority_overrides, data_dir)
    value = _mapping(options.get(mode))
    if section:
        key = LEAGUES.get(section, section.lower()) if mode == "mp1" else section.upper()
        value = value.get(key, value.get(section, {}))
    return parse_rule(value, root)


def _keys(card, rule):
    values = (card,) if isinstance(card, str) else (getattr(card, "vehicle_id", ""), getattr(card, "title", ""))
    if len(values) == 2 and values[0] in _catalog(rule.root)[0]:
        return {values[0]}
    return {_resolve(_key(v), rule.root) for v in values if v}


def match_priority_rank(card_title_or_id, rule) -> int | None:
    rule = parse_rule(rule)
    if rule.ordered:
        keys = _keys(card_title_or_id, rule)
        return next((i for i, key in enumerate(rule.ordered) if key in keys), None)
    return None


def is_blacklisted(card_title_or_id, rule) -> bool:
    rule = parse_rule(rule)
    return bool(rule.blocked and _keys(card_title_or_id, rule).intersection(rule.blocked))


def trial_rule():
    active = trial_context.get()
    return active if active is not None else priority_rule("mp2_trial")


def selected_dry(policy, pool):
    return [c for c in pool if policy._within_league(c) and not c.uncertain and not is_blacklisted(c, policy.rule)
            and match_priority_rank(c, policy.rule) is not None and c.fuel == 0 and c.reason == "no_fuel"]


def trial_pool(policy, pool):
    rule = policy.rule
    allowed = [c for c in pool if policy._within_league(c) and not is_blacklisted(c, rule)]
    preferred = [(match_priority_rank(c, rule), c) for c in allowed]
    ready = [(rank, c) for rank, c in preferred if rank is not None and policy.is_eligible(c)]
    if ready:
        return [min(ready, key=lambda item: item[0])[1]], False
    if rule.empty_fuel_behavior == "wait_selected":
        if selected_dry(policy, allowed) or any(
                rank is not None and c.reason == "fuel_temporarily_skipped" for rank, c in preferred):
            return [], True
    if any(policy.is_eligible(c) for c in allowed):
        return allowed, False
    if any(policy.is_eligible(c) for c in pool):
        logging.getLogger(__name__).warning("有油可用的试驾车全部被拉黑，本轮按原策略保底选车")
    return pool, False


@dataclass(frozen=True)
class MpCarPolicy:
    """Decide on owned, non-trial cars. The caller must relocate and verify any earlier choice."""
    rule: PriorityRule
    has_90pct: bool | None

    def __post_init__(self):
        object.__setattr__(self, "rule", parse_rule(self.rule))

    def decide(self, visible, summary):
        ready = [c for c in visible if c.playable and not c.uncertain and not c.regulated and (c.fuel or 0) > 0]
        if not self.rule.ordered:
            mains = [c for c in ready if c.max_score and c.score and 9*c.max_score < 10*c.score <= 10*c.max_score]
            if mains and not summary.swipes:
                return PolicyAction.PICK, max(mains, key=lambda c: c.score), "visible_main"
            if self.has_90pct is False and ready:
                return PolicyAction.PICK, max(ready, key=lambda c: c.score or 0), "low_garage"
            return None
        seen = {c.vehicle_id or c.title: c for c in (*summary.candidates_seen, *visible)
                if not c.uncertain and not c.regulated}
        dry = False
        for i in range(len(self.rule.ordered)):
            group = [c for c in seen.values() if match_priority_rank(c, self.rule) == i]
            for c in group:
                if c.playable and (c.fuel or 0) > 0:
                    action = PolicyAction.PICK if c in ready else PolicyAction.SCROLL_PREV
                    return action, c, "priority"
                if c.fuel == 0 and c.reason == "no_fuel":
                    dry = True
            if not group and not summary.swept_to_end:
                return PolicyAction.SCROLL_NEXT, None, "seeking_priority"
        if self.rule.empty_fuel_behavior == "wait_selected":
            if dry:
                return PolicyAction.EMPTY, None, "wait_selected"
            if not summary.swept_to_end:
                return PolicyAction.SCROLL_NEXT, None, "seeking_priority"
        return None
