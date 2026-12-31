"""Passive solo evidence and optional ordering on top of the native eligibility rules."""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from datetime import datetime, timezone
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re
import unicodedata

from ..screen_evidence import words_in
from .car_picker import CardReader, PickerStatus, PolicyAction, canonical_car_key

_REASONS = {"pass_locked": "通行证专属寻车未解锁", "garage_ineligible": "当前车库无符合条件已解锁车辆",
            "reward_exhausted": "当期目标奖励已拿满"}
_log = logging.getLogger(__name__)


class _LocalMemo:
    """Process-only fallback. Midnight UTC is the 08:00 Beijing game reset."""
    def __init__(self):
        self.events, self.owned, self.active = {}, {}, None

    def record_event_memo(self, mode, event_key, status, reason=""):
        self.events[mode, event_key] = (datetime.now(timezone.utc).date(), status, reason)

    def should_skip_event(self, mode, event_key):
        day, status, reason = self.events.get((mode, event_key), (None, "", ""))
        if day != datetime.now(timezone.utc).date() or status not in _REASONS:
            return False, ""
        return True, reason or _REASONS[status]

    def mark_pass_active(self, evidence=""):
        self.active = True
        self.events = {k: v for k, v in self.events.items() if v[1] != "pass_locked"}

    def mark_pass_inactive_today(self, evidence=""):
        self.active = False

    def record_owned_vehicle(self, **facts):
        self.owned[facts["vehicle_id"] or facts["title"]] = facts


@lru_cache(maxsize=8)
def _local(scope):
    return _LocalMemo()


def _store(port=None):
    try:
        from ma9_agent.engine.account_memo import get_account_memo_store
    except ImportError:
        host = getattr(port, "host", None)
        root = getattr(host, "data_root", None) or getattr(port, "root", None) or os.getenv("MA9_DATA_DIR")
        if root or port is None:
            return _local(root)
        if not hasattr(port, "_solo_local"):
            port._solo_local = _LocalMemo()
        return port._solo_local
    return get_account_memo_store()


def _call(port, method, *args, **kwargs):
    try:
        return getattr(_store(port), method)(*args, **kwargs)
    except Exception:
        _log.warning("单人赛事记忆暂不可用，继续原流程", exc_info=True)


def record_event_memo(mode, event_key, status, reason="", *, port=None):
    if not event_key or status not in _REASONS or getattr(port, "preview", False):
        return
    _call(port, "record_event_memo", mode, event_key, status, reason or _REASONS[status])
    if mode == "hunt" and status == "pass_locked":
        _call(port, "mark_pass_inactive_today", "hunt_pass_locked")


def should_skip_solo_event(mode, event_key, *, port=None, journal=None):
    if not event_key or getattr(port, "preview", False):
        return False
    result = _call(port, "should_skip_event", mode, event_key)
    if not isinstance(result, tuple) or len(result) != 2 or result[0] is not True:
        return False
    reason = str(result[1])
    if reason.startswith("[记忆跳过]"):
        reason = reason.removeprefix("[记忆跳过]").split("，", 1)[-1].strip()
    title = {"loot": "每日车辆战利品", "credits": "每日金币赛"}.get(mode, event_key)
    if mode == "cups":
        title = event_key[-1].upper() + "级杯赛"
    message = f"[记忆跳过] {title} 今日已确认{_REASONS.get(reason, reason)}（08:00/车库更新自动重探）"
    emit = journal or getattr(getattr(port, "host", None), "journal", None)
    if emit:
        emit("solo_memo_skip", message=message, mode=mode, event_key=event_key)
        if callable(getattr(emit, "log", None)):
            emit.log(message)
    _log.info("%s", message)
    return True


def observe_finish(port, memo, outcome):
    if (outcome.kind == "finished" and outcome.result == "round" and not memo.preview
            and memo.result.get("free_triple") is True):
        _call(port, "mark_pass_active", "free_triple")


def observe_vehicle(port, vehicle_id="", title="", tier="", stars=None, score=None, tank=None):
    if type(tank) is int and tank >= 7:
        _call(port, "mark_pass_active", "fuel_ge_7")
    if vehicle_id or title:
        _call(port, "record_owned_vehicle", vehicle_id=vehicle_id or "", title=title or "",
              car_class=tier or "", stars=stars, rank=score, max_fuel_seen=tank)


def _unowned(card, evidence):
    if card.reason != "locked_or_upgrade" or card.uncertain or card.playable or card.capacity:
        return False
    x, y, w, h = card.box
    if x < 0 or not (card.title or card.vehicle_id):
        return False
    text = "".join(t for t, _, _ in words_in(evidence, (x, y, x+w, y+h), .85))
    return bool(re.search("未拥有|尚未获得|未解锁|尚未解锁", text))


class SoloCards(CardReader):
    # The shared "locked_or_upgrade" includes upgrade, fuel and payment prompts.
    # Retain stronger evidence separately without changing the tap veto or card facts.
    unowned_only = None
    owned_cards = None

    def _candidates(self, frame, ev, *args):
        cards = super()._candidates(frame, ev, *args)
        if self.owned_cards is None:
            self.owned_cards = {}
        for c in cards:
            if not c.uncertain and not c.regulated and (c.playable or c.reason == "no_fuel"):
                self.owned_cards[c.vehicle_id or c.title] = c
        if self.unowned_only is not False:
            self.unowned_only = bool(cards) and all(_unowned(c, ev) for c in cards)
        return cards


def record_owned_cards(port, cards, selected=None):
    """Merge confirmed owned cards from a garage scan without navigating or selecting."""
    skip = selected and (selected.vehicle_id or selected.title)
    unique = {}
    for c in cards:
        key = c.vehicle_id or c.title
        if (key and key != skip and not c.uncertain and not c.regulated
                and (c.playable or c.reason in ("no_fuel", "empty"))
                and type(c.fuel) is int and type(c.capacity) is int and c.capacity > 0 and 0 <= c.fuel <= c.capacity):
            unique[key] = c
    for c in unique.values():
        observe_vehicle(port, c.vehicle_id, c.title, c.tier, c.stars, c.score, c.capacity)
    return len(unique)


def observe_pick(port, mode, key, picked, reader):
    scan = picked.summary
    cards = scan.candidates_seen if scan else ()
    if (picked.status is PickerStatus.EMPTY and scan and scan.swept_to_end and not scan.uncertain_count
            and not scan.fuelled_seen_ids and cards and getattr(reader, "unowned_only", False) is True
            and all(not c.playable and not c.uncertain and c.reason == "locked_or_upgrade" for c in cards)):
        record_event_memo(mode, key, "garage_ineligible", port=port)
    selected = picked.candidate if picked.status is PickerStatus.READY else None
    seen = getattr(reader, "owned_cards", None)
    record_owned_cards(port, (*seen.values(), *cards) if isinstance(seen, dict) else cards, selected)
    if selected and not selected.regulated:
        observe_vehicle(port, selected.vehicle_id, selected.title, selected.tier, selected.stars,
                        getattr(picked.car, "score", None) or selected.score,
                        getattr(picked.car, "tank", None) or selected.capacity)
    elif not selected and picked.status is PickerStatus.READY:
        f = picked.facts
        observe_vehicle(port, f.get("vehicle_id"), f.get("vehicle_title"), score=f.get("score"), tank=f.get("tank"))


def _dict(value):
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _read(path):
    try:
        return _dict(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        return {}


def _options(options, data_dir):
    if options.get("car_priority_overrides") is not None:
        return _dict(options["car_priority_overrides"])
    try:
        from ma9_agent.engine.bridge_priority_options import get_active_car_priority_overrides
        if active := _dict(get_active_car_priority_overrides()):
            return active
    except (ImportError, ValueError, OSError):
        pass
    if env := os.getenv("MA9_CAR_PRIORITY_JSON"):
        return _dict(env)
    root = data_dir or os.getenv("MA9_DATA_DIR")
    return _read(Path(root) / "state/car_priority_overrides.json") if isinstance(root, (str, os.PathLike)) else {}


def _name(value):
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKC", value).casefold()
    if re.search(r"[\u3400-\u9fff]", value):
        return "".join(c for c in value if c.isalnum())
    return canonical_car_key(value)


@lru_cache(maxsize=6)
def _aliases(root):
    data = root / "data"
    names = {}
    rows = _read(data / "generated/vehicle_catalog.json").get("vehicles")
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        title, vid = _name(row.get("title")), _name(row.get("id"))
        if vid and title:
            names[vid] = names[title] = vid
    for file in ("vehicle_name_aliases", "planner_names", "vehicle_cn_nicknames"):
        rows = _read(data / "sources" / (file + ".json"))
        for source, targets in rows.items():
            if isinstance(targets, dict):
                targets = targets.get("aliases", [])
            if isinstance(targets, str):
                targets, source = [source], targets
            if isinstance(targets, list) and (key := _name(source)):
                for alias in targets:
                    if a := _name(alias):
                        names.setdefault(a, names.get(key, key))
    return names


@dataclass(frozen=True)
class SoloPriority:
    ordered: tuple[str, ...]
    wait: bool
    aliases: dict

    def key(self, value):
        name = _name(value)
        return self.aliases.get(name, name)

    def rank(self, car):
        keys = {self.key(car.vehicle_id), self.key(car.title)}
        return next((i for i, key in enumerate(self.ordered) if key in keys), None)

    def dry(self, car, policy):
        return (self.rank(car) is not None and not car.uncertain and car.fuel == 0
                and car.reason in ("no_fuel", "empty", "") and not car.playable
                and replace(policy, drained_ids=frozenset()).is_eligible(replace(car, playable=True, fuel=1)))

    def decide(self, base, visible, scan, fallback):
        resolved = {}
        for c in (*scan.candidates_seen, *visible):
            if (rank := self.rank(c)) is not None and not c.uncertain:
                resolved[rank] = c
        for index in range(len(self.ordered)):
            c = resolved.get(index)
            if c is None and not scan.swept_to_end:
                return PolicyAction.SCROLL_NEXT, None, "seeking_priority"
            if c and base.is_eligible(c):
                if c in visible:
                    return PolicyAction.PICK, c, "selected_ready"
                return PolicyAction.SCROLL_PREV, None, "seeking_priority"
        if self.wait and any(self.dry(c, base) for c in resolved.values()):
            if not scan.swept_to_end:
                return PolicyAction.SCROLL_NEXT, None, "seeking_priority"
            return PolicyAction.EMPTY, None, "no_car_with_fuel"
        if self.wait and scan.swept_to_end and not scan.rewinds:
            _log.warning("赛事池未找到可用指定车，回退自动选车")
        action, target, why = fallback(visible, scan)
        if (scan.swept_to_end and not scan.at_left_edge and action in (PolicyAction.EMPTY, PolicyAction.UNSURE)
                and any(base.is_eligible(c) for c in scan.candidates_seen)):
            return PolicyAction.SCROLL_PREV, None, "seeking_priority"
        return action, target, why


def solo_priority(mode, options, *, tier="", data_dir=None, root=None):
    config = _options(options, data_dir).get(mode, {})
    if mode == "cups":
        config = _dict(config).get(tier.upper(), {})
    if isinstance(config, list):
        config = {"ordered_titles": config}
    config = _dict(config)
    entries = [v for k in ("ordered_ids", "ordered_titles") if isinstance(config.get(k), (list, tuple))
               for v in config[k] if isinstance(v, str) and v.strip()]
    if not entries:
        return None
    aliases = _aliases(Path(root) if isinstance(root, (str, os.PathLike)) else Path(__file__).resolve().parents[3])
    keys = tuple(dict.fromkeys(aliases.get(k, k) for value in entries if (k := _name(value))))
    return SoloPriority(keys, config.get("empty_fuel_behavior") == "wait_selected", aliases) if keys else None


def selected_event_key(port, run, mode, grade):
    if mode == "cups":
        return "cup_" + grade.lower() if grade in ("D", "C", "B", "A", "S") else ""
    if mode == "hunt":
        return "" if port.hunt_session.ranked else hunt_identity(port, port.hunt_session.title)
    return getattr(getattr(run, "memo", None), "event_identity", "")


def remember_reward_notice(memo):
    if memo.preview or not memo.hub_seen or not memo.event_identity:
        return
    grade = getattr(memo, "grade", "")
    if grade and not memo.farming_packs:
        record_event_memo("cups", "cup_" + grade.lower(), "reward_exhausted", port=memo.port)
    elif not grade:
        record_event_memo("condition", memo.event_identity, "reward_exhausted", port=memo.port)


def hunt_identity(port, title):
    from .gallery_navigation import hunt_key
    rotation = getattr(port, "hunt_rotation", None)
    key = hunt_key(title, None, gallery=False) if title else ""
    if rotation and rotation.active_key:
        if key and rotation.active_key.split(":")[-1] != key:
            return ""
        return rotation.active_key
    selected = getattr(port, "_solo_hunt_key", "")
    return selected if selected.split(":")[-1] == key else key


@lru_cache(maxsize=8)
def _ordered_type(kind):
    # CarPicker dispatches on concrete policy types. Preserve their rechecks, detail
    # constraints, dataclass replacement and all native fallback decisions.
    @dataclass(frozen=True, kw_only=True)
    class Ordered(kind):
        solo: SoloPriority

        def decide(self, visible, summary):
            return self.solo.decide(self, visible, summary, super().decide)

        def outside_d_grade(self, visible, swipes):
            return False

    return Ordered


def ordered_policy(policy, mode, port, tier=""):
    host = port.host
    priority = solo_priority(mode, port.options, tier=tier, data_dir=getattr(host, "data_root", None),
                             root=getattr(port, "_catalog_root", None) or getattr(host, "root", None))
    if not priority or policy.slot_order:
        return policy
    return _ordered_type(type(policy))(solo=priority, **{f.name: getattr(policy, f.name) for f in fields(policy) if f.init})


def remember_hunt(memo, outcome):
    port = memo.port
    session = getattr(port, "hunt_session", None)
    if memo.preview or outcome.kind != "finished" or not session or session.ranked:
        return
    reason = session.stopped or outcome.facts.get("reason")
    title = memo.car_title or session.title or outcome.facts.get("car_title")
    key = hunt_identity(port, title)
    if reason == "pass_required" and title and outcome.state == "pass_exit":
        record_event_memo("hunt", key, "pass_locked", port=port)
    elif reason in ("hunt_car_maxed", "hunt_blueprint_maxed", "hunt_packs_completed", "no_more_rewards"):
        if not session.efficiency.finite_only or session.report.get("hunt_blueprint_maxed"):
            record_event_memo("hunt", key, "reward_exhausted", port=port)
    elif reason == "no_more_obtainable_rewards" and session.plan and session.plan.stop:
        record_event_memo("hunt", key, "reward_exhausted", port=port)
