"""Two optional catalogue choices shared by single multiplayer and rotation."""
from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

from .task_options import attachment

KINDS = {"blueprint":"图纸", "decal":"车贴"}
MAX_REWARD_CHOICES = 96


def _check_car_id(value):
    if not isinstance(value, str) or not re.fullmatch("car_[0-9a-f]{16}", value):
        raise ValueError("动态奖励车型编号无效")
    return value


def checked_choices(values):
    """Validate blueprint/decal choices: single ``car_<16hex>`` string OR ordered priority list."""
    if values is None:
        return {}
    if not isinstance(values, dict) or set(values).difference(KINDS):
        raise ValueError("动态奖励设置无效")
    chosen = {}
    for kind, value in values.items():
        if value == "" or value == []:
            continue
        if isinstance(value, str):
            chosen[kind] = _check_car_id(value)
        elif isinstance(value, (list, tuple)):
            if len(value) > MAX_REWARD_CHOICES:
                raise ValueError("动态奖励候选列表过长")
            ordered = []
            seen = set()
            for item in value:
                cid = _check_car_id(item)
                if cid not in seen:
                    seen.add(cid)
                    ordered.append(cid)
            if ordered:
                chosen[kind] = ordered
        else:
            raise ValueError("动态奖励车型编号无效")
    return chosen


def sanitize_reward_choices(values, valid_ids=None) -> dict[str, str | list[str]]:
    """Ignore stale selections when reading saved options at runtime."""
    if not isinstance(values, Mapping):
        return {}

    def valid(item):
        if not isinstance(item, str) or not re.fullmatch("car_[0-9a-f]{16}", item):
            return False
        try:
            return valid_ids is None or item in valid_ids
        except (TypeError, ValueError):
            return False

    chosen = {}
    for kind, value in values.items():
        if kind not in KINDS:
            continue
        if isinstance(value, str) and valid(value):
            chosen[kind] = value
        elif isinstance(value, (list, tuple)):
            ordered = dict.fromkeys(item for item in value if valid(item))
            if ordered:
                chosen[kind] = list(ordered)[:MAX_REWARD_CHOICES]
    return chosen


def interface_choices(context):
    return checked_choices({
        kind:attachment(context,"多人_配置_优先"+label,keys=("car",),
                        error="动态奖励车型设置无效").get("car","")
        for kind,label in KINDS.items()
    })


def _key(title):
    """Keep localised names. Punctuation, case and accents are not model identity."""
    text = unicodedata.normalize("NFKD", (title or "").replace("™", "")).upper()
    return "".join(c for c in text if c.isalnum())


# Exact maker/model pairs only. The 34,000 decal #1 prints TECHRULES + AT96
# for the A-class Track Version, never the S-class Dragon Boat Edition.
_CARD_SHORT_ALIASES = {
    (_key(maker), _key(model)): _key(title)
    for maker, model, title in (
        ("Techrules", "AT96", "Techrules AT96 Track Version"),
        ("Aston Martin", "Valhalla", "Aston Martin Valhalla Concept Car"),
        ("Formula E", "Gen 2", "Formula E Gen 2 Asphalt Edition"),
        ("Mercedes-AMG", "GT Black Series", "Mercedes-Benz Mercedes-AMG GT Black Series"),
        ("Mercedes-Benz", "GT Black Series", "Mercedes-Benz Mercedes-AMG GT Black Series"),
        ("Porsche", "911 50 Years Design", "Porsche 911 50 Years Porsche Design"),
        ("Donkervoort", "D8 GTO", "Donkervoort D8 GTO Individual Series"),
        ("DS", "E-Tense Performance", "DS Automobiles DS E-Tense Performance"),
        ("Dodge", "Charger SRT Hellcat Redeye", "Dodge Charger SRT Hellcat Redeye Widebody"),
        ("Lamborghini", "Reventón", "Lamborghini Reventon Roadster"),
        ("Lexus", "Electrified Sport", "Lexus Electrified Sport Concept"),
        ("Nissan", "GT-R Neon", "Nissan GT-R Neon Edition"),
        ("Formula E", "Gen 3 EVO", "Formula E Gen 3 EVO Championship Edition"),
        ("Pininfarina", "Battista", "Automobili Pininfarina Battista"),
    )
}


def _titles(root, data_root=None):
    from .engine.semantic_catalog import _ACTIVE, _stamp
    from .engine.resource_pack import ResourceResolver

    active = _ACTIVE.get()
    if Path(root).resolve() == active.bundle_root:
        if data_root is None or Path(data_root).resolve() == active.bundle_root:
            data_root = active.data_root
    path = ResourceResolver(root, data_root).resolve_resource("data/generated/vehicle_catalog.json")
    return _read_titles(path, _stamp(path))


@lru_cache(maxsize=4)
def _read_titles(path, generation):
    doc = json.loads(path.read_bytes())
    return {v["id"]: _key(v["title"]) for v in doc["vehicles"]}


def vehicle_line(text):
    return bool(re.search("[A-Z0-9]{2}", text.upper()) or re.fullmatch("[一-龥]{2,25}|[A-Za-z0-9]", text))


def verified_model(maker, model, storage):
    """A single letter or localised label needs a unique printed make and model pair."""
    if re.search("[A-Z0-9]{2}", model.upper()) and model.isascii():
        return model
    root = getattr(storage, "bundle_root", None)
    make, label = _key(maker), _key(model)
    if not root or not make or not label:
        return ""
    full = _CARD_SHORT_ALIASES.get((make, label), make + label)
    return model if sum(name == full for name in _titles(root, getattr(storage, "data_root", None)).values()) == 1 else ""


class CatalogPicker:
    """Resolve nicknames to catalogue IDs in the UI. Compare real labels at runtime."""
    def __init__(self, root, choices, *, strict: bool = True, data_root=None):
        self.titles = _titles(root, data_root)
        self.choices = checked_choices(choices) if strict else sanitize_reward_choices(choices, self.titles)
        self._ordered = {
            kind: ((val,) if isinstance(val, str) else tuple(val))
            for kind, val in self.choices.items()
        }
        if any(cid not in self.titles for ids in self._ordered.values() for cid in ids):
            raise ValueError("动态奖励车型已不在车辆目录中，请重新选择")

    def __call__(self, _candidates):
        # The initial popup does not establish a complete or stationary row.
        return None

    def _matches(self, target_id, label, maker):
        full = self.titles[target_id]
        maker_key = _key(maker)
        if maker_key + label == full or label == full:
            return True
        if maker_key and _CARD_SHORT_ALIASES.get((maker_key, label)) == full:
            return True
        # Trust a model without its maker only if no other vehicle has the
        # same suffix. In particular GT must never mean a GT3 or CLK-GTR.
        return bool(
            not maker and len(label) >= 5 and full.endswith(label)
            and sum(name.endswith(label) for name in self.titles.values()) == 1
        )

    def rank(self, model, maker="", kind="blueprint"):
        targets = self._ordered.get(kind)
        if not targets:
            return 1
        label = _key(model)
        if not label:
            return max(1, len(targets))
        for idx, target_id in enumerate(targets):
            if self._matches(target_id, label, maker):
                return idx
        return max(1, len(targets))
