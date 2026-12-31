"""Channel-specific inventory for Android scans, sharing the v1 memo lock and format."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from .engine import account_memo as legacy
from .engine.account_memo_boundaries import beijing, read_json, resolve_account_memo_path, write_json


def _meta(raw):
    raw = raw if isinstance(raw, dict) else {}
    count = legacy._natural(raw.get("scanned_count"))
    hint = legacy._natural(raw.get("garage_total_hint"))
    return dict(scanned_count=count, garage_total_hint=hint,
                whole_inventory_complete=bool(hint and count == hint and raw.get("whole_inventory_complete") is True),
                last_scan_at=str(raw.get("last_scan_at") or ""))


def _save(path, data):
    write_json(path, data)
    if read_json(path) != data:
        raise OSError("account memo write unconfirmed")


class AccountMemoStore(legacy.AccountMemoStore):
    """The unqualified profile keeps its original path. Never infer a channel for legacy cars."""

    def __init__(self, path=None, *, channel_package="", account_anchor=""):
        super().__init__(path)
        self.channel_package = channel_package.strip()
        self.account_anchor = account_anchor.strip()
        if self.channel_package or self.account_anchor:
            key = json.dumps([self.channel_package, self.account_anchor]).encode()
            self.path = self.path.with_name(f"{self.path.stem}.{sha256(key).hexdigest()}.json")

    @contextmanager
    def _transaction(self, now):
        with legacy._LOCK:
            at = beijing(now)
            raw = read_json(self.path)
            if self.path.exists() and not legacy._compatible(raw):
                raise ValueError("unreadable account memo")
            data = legacy._validated(raw, at)
            # v1 preserves extension fields under an observed garage anchor.
            anchor = data["garage_anchor"]
            prior = raw.get("garage_anchor")
            if isinstance(prior, dict) and prior.get("scan_id"):
                anchor["scan_id"] = prior["scan_id"]
            data["scan_meta"] = _meta(anchor.pop("scan_meta", raw.get("scan_meta")))
            summary = data["scan_meta"]
            if summary["garage_total_hint"] != anchor["total_cars"] or len(data["owned_vehicles"]) != summary["scanned_count"]:
                summary["whole_inventory_complete"] = False
            before = deepcopy(data)
            yield data, at
            if before != data:
                disk = deepcopy(data)
                if disk["garage_anchor"]["total_cars"]:
                    disk["garage_anchor"]["scan_meta"] = disk.pop("scan_meta")
                disk["updated_at"] = at.isoformat(timespec="seconds")
                _save(self.path, disk)

    @property
    def scan_meta(self):
        return self.export_snapshot()["scan_meta"]

    def observe_garage_total_cars(self, total_cars, now=None):
        if not legacy._natural(total_cars):
            return False
        with self._transaction(now) as (data, at):
            known = data["garage_anchor"]["total_cars"]
            previous = max(known, len(data["owned_vehicles"]))
            # Legacy partial lists provide a lower bound only. Never compare their
            # size as a full counter when learning a larger total for the first time.
            jump = abs(previous - total_cars) if known else previous - total_cars
            if previous and jump >= max(5, max(previous, total_cars) * .25):
                archive = self.path.with_name(f"{self.path.stem}.previous.{uuid4().hex}.json")
                _save(archive, data)
                data.clear()
                data.update(legacy._default(at), scan_meta=_meta({}))
            increased = 0 < data["garage_anchor"]["total_cars"] < total_cars
            if increased:
                legacy._progress(data)
            data["garage_anchor"].update(total_cars=total_cars, last_seen_at=at.isoformat(timespec="seconds"))
            if data["scan_meta"]["garage_total_hint"] != total_cars:
                data["scan_meta"].update(garage_total_hint=total_cars, whole_inventory_complete=False)
            return increased

    def scan_update(self, scan_id, confirmed_count, total_hint, *, car=None, frames=(), complete=False, now=None):
        """Commit a new confirmation and its progress in one replace. Reject stale writers."""
        with self._transaction(now) as (data, at):
            anchor = data["garage_anchor"]
            if (car or complete) and (anchor.get("scan_id") != scan_id or
                                    total_hint and anchor["total_cars"] != total_hint):
                raise ValueError("account changed during scan")
            anchor["scan_id"] = scan_id
            stamp = at.isoformat(timespec="seconds")
            if car:
                vid = car["id"]
                if not vid or len(set(frames)) < 2:
                    raise ValueError("missing independent evidence")
                owned = data["owned_vehicles"]
                proof = dict(car, source="garage_scan", frames=list(frames), last_seen_at=stamp)
                owned[vid] = legacy._enrich(owned.get(vid, {}), proof)
            if complete:
                fresh = {vid for vid, row in data["owned_vehicles"].items()
                         if len({f for f in row.get("frames", []) if f.startswith(scan_id + ":")}) >= 2}
                complete = len(fresh) == len(data["owned_vehicles"]) == total_hint
            data["scan_meta"] = _meta(dict(scanned_count=confirmed_count, garage_total_hint=total_hint,
                                           whole_inventory_complete=complete, last_scan_at=stamp))
            return deepcopy(data["scan_meta"])


def get_account_memo_store(path: str | Path | None = None, *, channel_package="", account_anchor=""):
    return AccountMemoStore(path, channel_package=channel_package, account_anchor=account_anchor)
