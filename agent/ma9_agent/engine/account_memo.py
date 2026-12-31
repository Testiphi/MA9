"""Account hints only. An absent or unverified negative always permits a fresh check."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from threading import RLock

from .account_memo_boundaries import (
    beijing, compute_game_day_key, compute_weekly_maint_epoch, lookup_vehicle,
    normalize_event_key, normalize_league_key, read_json, resolve_account_memo_path, write_json,
)

_LOCK = RLock()
_REASONS = {
    "pass_locked": "通行证未激活",
    "garage_ineligible": "车库暂无符合条件的车辆",
    "reward_exhausted": "可领取奖励已耗尽",
}


def _profile(enabled=False):
    return dict(status="unknown", game_day_key="", weekly_maint_epoch="",
                ui_pass_toggle_snapshot=enabled, evidence="")


def _default(at):
    return dict(schema_version=1, updated_at=at.isoformat(timespec="seconds"),
                game_day_key=compute_game_day_key(at), weekly_maint_epoch=compute_weekly_maint_epoch(at),
                garage_anchor=dict(total_cars=0, last_seen_at=""), pass_profile=_profile(),
                owned_vehicles={}, mp_league_has_90pct={}, event_memo={})


def _period(data):
    return {k: data[k] for k in ("game_day_key", "weekly_maint_epoch")}


def _stamp(data, at):
    return dict(**_period(data), recorded_at=at.isoformat(timespec="seconds"),
                garage_total_at_record=data["garage_anchor"]["total_cars"])


def _natural(value):
    return value if type(value) is int and value >= 0 else 0


def _compatible(raw):
    return isinstance(raw, dict) and type(raw.get("schema_version")) is int and raw["schema_version"] == 1


def _entries(raw, field):
    items = raw.get(field)
    if isinstance(items, dict):
        for key, row in items.items():
            if isinstance(key, str) and key and isinstance(row, dict):
                yield key, row


def _event_id(mode, event_key):
    mode, key = normalize_event_key(mode), normalize_event_key(event_key)
    return f"{mode}::{key}" if mode and key and "::" not in mode else ""


def _validated(raw, at):
    data = _default(at)
    if not _compatible(raw):
        return data
    current = _period(data)

    def fresh(row):
        return all(row.get(k) == v for k, v in current.items())

    if isinstance(raw.get("updated_at"), str):
        data["updated_at"] = raw["updated_at"]
    anchor = raw.get("garage_anchor")
    if isinstance(anchor, dict) and _natural(anchor.get("total_cars")):
        data["garage_anchor"].update(anchor)
    total = data["garage_anchor"]["total_cars"]
    profile = raw.get("pass_profile")
    if isinstance(profile, dict):
        enabled = profile.get("ui_pass_toggle_snapshot") is True
        if profile.get("status") in ("active", "inactive_today") and fresh(profile):
            data["pass_profile"].update(profile)
        data["pass_profile"]["ui_pass_toggle_snapshot"] = enabled
    for vid, row in _entries(raw, "owned_vehicles"):
        if row.get("id") == vid:
            data["owned_vehicles"][vid] = row
    for league, row in _entries(raw, "mp_league_has_90pct"):
        count = row.get("owned_above_90pct")
        if not fresh(row) or type(count) is not int:
            continue
        yes = row.get("has_90pct") is True and count > 0
        no = row.get("has_90pct") is False and row.get("swept") is True and count == 0
        previous = _natural(row.get("garage_total_at_record"))
        if yes or (no and not 0 < previous < total):
            data["mp_league_has_90pct"][league] = row
    for key, row in _entries(raw, "event_memo"):
        status = row.get("status")
        if not fresh(row) or not isinstance(status, str) or status not in _REASONS:
            continue
        if key != _event_id(row.get("mode"), row.get("event_key")):
            continue
        if status == "garage_ineligible" and 0 < _natural(row.get("garage_total_at_record")) < total:
            continue
        data["event_memo"][key] = row
    return data


def _remove_events(data, status):
    events = data["event_memo"]
    keys = [key for key, row in events.items() if row["status"] == status]
    for key in keys:
        del events[key]
    return len(keys)


def _progress(data):
    leagues = data["mp_league_has_90pct"]
    keys = [key for key, row in leagues.items() if not row["has_90pct"]]
    for key in keys:
        del leagues[key]
    return len(keys) + _remove_events(data, "garage_ineligible")


def _pass(data, status, evidence):
    data["pass_profile"].update(**_period(data), status=status, evidence=evidence)
    if status == "active":
        _remove_events(data, "pass_locked")


def _enrich(old, new):
    row = {**old, **new}
    for key in ("stars", "rank", "max_fuel_seen"):
        row[key] = max(_natural(old.get(key)), _natural(new.get(key)))
    for key in ("title", "class"):
        row[key] = new.get(key) or old.get(key) or ""
    return row


class AccountMemoStore:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else resolve_account_memo_path()

    @contextmanager
    def _transaction(self, now):
        # Reload inside the shared lock so external UI clears and other instances are visible.
        with _LOCK:
            at = beijing(now)
            raw = read_json(self.path)
            data = _validated(raw, at)
            initial = raw if _compatible(raw) else deepcopy(data)
            yield data, at
            if data != initial:
                data["updated_at"] = at.isoformat(timespec="seconds")
                write_json(self.path, data)

    def observe_garage_total_cars(self, total_cars: int, now=None) -> bool:
        if not _natural(total_cars):
            return False
        with self._transaction(now) as (data, at):
            anchor = data["garage_anchor"]
            increased = 0 < anchor["total_cars"] < total_cars
            anchor.update(total_cars=total_cars, last_seen_at=at.isoformat(timespec="seconds"))
            if increased:
                _progress(data)
            return increased

    def notify_vehicle_progressed(self, reason: str = "unlock", vehicle_id: str | None = None, now=None) -> int:
        with self._transaction(now) as (data, _):
            return _progress(data)

    def sync_ui_pass_toggle(self, enabled: bool, now=None) -> bool:
        with self._transaction(now) as (data, _):
            profile = data["pass_profile"]
            changed = profile["ui_pass_toggle_snapshot"] != enabled
            profile["ui_pass_toggle_snapshot"] = enabled
            if enabled:
                changed = bool(_remove_events(data, "pass_locked")) or changed
                if profile["status"] == "inactive_today":
                    data["pass_profile"] = _profile(True)
                    changed = True
            return changed

    def mark_pass_active(self, evidence: str = "fuel_ge_7", now=None):
        with self._transaction(now) as (data, _):
            _pass(data, "active", evidence)

    def mark_pass_inactive_today(self, evidence: str = "buy_pass_gate", now=None):
        with self._transaction(now) as (data, _):
            _pass(data, "inactive_today", evidence)

    def record_owned_vehicle(self, vehicle_id: str = "", title: str = "", car_class: str = "",
                             stars: int | None = None, rank: int | None = None,
                             max_fuel_seen: int | None = None, now=None) -> dict | None:
        vid, car = lookup_vehicle(vehicle_id.strip(), title.strip())
        with self._transaction(now) as (data, at):
            if _natural(max_fuel_seen) >= 7:
                _pass(data, "active", "fuel_ge_7")
            if not vid:
                return None
            owned = data["owned_vehicles"]
            row = {"id": vid, "title": car.get("title") or title.strip(),
                   "class": car.get("class") or car_class, "stars": stars, "rank": rank,
                   "max_fuel_seen": max_fuel_seen, "last_seen_at": at.isoformat(timespec="seconds")}
            owned[vid] = _enrich(owned.get(vid, {}), row)
            return deepcopy(owned[vid])

    def get_owned_vehicle_ids(self) -> set[str]:
        with self._transaction(None) as (data, _):
            return set(data["owned_vehicles"])

    def get_mp_league_has_90pct(self, league: str, now=None) -> bool | None:
        with self._transaction(now) as (data, _):
            return data["mp_league_has_90pct"].get(normalize_league_key(league), {}).get("has_90pct")

    def record_mp_league_sweep(self, league: str, swept: bool, owned_above_90pct: int, now=None) -> None:
        key = normalize_league_key(league)
        if not key or type(owned_above_90pct) is not int or owned_above_90pct < 0:
            return
        if not owned_above_90pct and swept is not True:
            return
        with self._transaction(now) as (data, at):
            data["mp_league_has_90pct"][key] = dict(
                **_stamp(data, at), swept=swept is True, owned_above_90pct=owned_above_90pct,
                has_90pct=owned_above_90pct > 0)

    def record_event_memo(self, mode: str, event_key: str, status: str, reason: str = "", now=None) -> None:
        key = _event_id(mode, event_key)
        if not key or status not in _REASONS:
            return
        with self._transaction(now) as (data, at):
            data["event_memo"][key] = dict(**_stamp(data, at), mode=normalize_event_key(mode),
                                           event_key=normalize_event_key(event_key), status=status, reason=reason)

    def get_event_memo(self, mode: str, event_key: str, now=None) -> dict | None:
        with self._transaction(now) as (data, _):
            return deepcopy(data["event_memo"].get(_event_id(mode, event_key)))

    def should_skip_event(self, mode: str, event_key: str, now=None) -> tuple[bool, str]:
        row = self.get_event_memo(mode, event_key, now)
        if not row:
            return False, ""
        return True, f"[记忆跳过] {mode} / {event_key}，{row.get('reason') or _REASONS[row['status']]}"

    def clear_negative_memos(self, clear_owned: bool = False, now=None) -> dict:
        with self._transaction(now) as (data, _):
            data.update(event_memo={}, mp_league_has_90pct={}, pass_profile=_profile())
            if clear_owned:
                data["owned_vehicles"].clear()
        return deepcopy(data)

    def export_snapshot(self) -> dict:
        with self._transaction(None) as (data, _):
            return deepcopy(data)

    def import_snapshot(self, payload: dict, merge_owned: bool = True):
        if not _compatible(payload):
            return
        with self._transaction(None) as (data, at):
            incoming = _validated(deepcopy(payload), at)
            if merge_owned:
                owned = incoming["owned_vehicles"]
                for vid, row in data["owned_vehicles"].items():
                    owned[vid] = _enrich(owned.get(vid, {}), row)
                if data["garage_anchor"]["total_cars"] > incoming["garage_anchor"]["total_cars"]:
                    incoming["garage_anchor"] = data["garage_anchor"]
                    _progress(incoming)
            data.update(incoming)


@lru_cache(maxsize=16)
def _store(path: Path) -> AccountMemoStore:
    return AccountMemoStore(path)


def get_account_memo_store(path: str | Path | None = None) -> AccountMemoStore:
    return _store((Path(path) if path is not None else resolve_account_memo_path()).absolute())
