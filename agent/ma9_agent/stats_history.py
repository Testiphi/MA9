"""Display-only race totals. The writer receives scalar observations, never account objects."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from threading import Lock
import time

_ZONE = timezone(timedelta(hours=8))
_LOCK = Lock()
# Reference only for missing loot receipts. Never assume variable multiplayer payouts.
_REFERENCE = {"daily.loot": 4200}
_FIELDS = ("rounds", "runtime_s", "coins", "estimated_coins", "estimated_rounds", "unknown_rounds")


def _path(root):
    return Path(root) / "stats" / "stats_history.json"


def _load(path):
    try:
        days = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(days, dict) or any(not isinstance(row, dict) for row in days.values()):
        raise ValueError("战绩记录格式错误")
    return days


def _totals(rows):
    result = {key: sum(row.get(key, 0) for row in rows) for key in _FIELDS}
    result["runtime_s"] = round(result["runtime_s"], 3)
    result["est"] = result["estimated_rounds"] > 0
    display = result["coins"] + result["estimated_coins"]
    result["coins_display"] = ("≈" if result["est"] else "") + f"{display:,}"
    return result


def _date(timestamp):
    return datetime.fromtimestamp(timestamp, _ZONE).date()


def record_stats(data_root, mode, rounds, runtime_s, *, now=None):
    """Each pair is (finish epoch, measured gain or None). Split elapsed time at local midnight."""
    end = time.time() if now is None else now
    path = _path(data_root)
    with _LOCK:
        days = _load(path)
        changed = {}

        def bucket(day):
            key = day.isoformat()
            return changed.setdefault(key, days.setdefault(key, {}))

        cursor = end - max(0, runtime_s)
        while cursor < end:
            day = _date(cursor)
            midnight = datetime.combine(day + timedelta(days=1), datetime.min.time(), _ZONE).timestamp()
            stop = min(end, midnight)
            row = bucket(day)
            row["runtime_s"] = row.get("runtime_s", 0) + (stop - cursor)
            cursor = stop
        for finished, gain in rounds:
            row = bucket(_date(finished))
            row["rounds"] = row.get("rounds", 0) + 1
            if type(gain) is int:
                row["coins"] = row.get("coins", 0) + gain
            elif mode in _REFERENCE:
                row["estimated_coins"] = row.get("estimated_coins", 0) + _REFERENCE[mode]
                row["estimated_rounds"] = row.get("estimated_rounds", 0) + 1
            else:
                row["unknown_rounds"] = row.get("unknown_rounds", 0) + 1
        for key, row in changed.items():
            days[key] = _totals([row])
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(days, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        temp.replace(path)


def get_stats_summary_json(data_root, *, now=None):
    today = _date(time.time() if now is None else now)
    monday = (today - timedelta(days=today.weekday())).isoformat()
    key = today.isoformat()
    try:
        with _LOCK:
            days = _load(_path(data_root))
        summary = dict(date=key, today=_totals([days.get(key, {})]),
                       week=_totals([row for d, row in days.items() if monday <= d <= key]),
                       total=_totals(list(days.values())), days=days)
    except (ValueError, OSError, TypeError):
        summary = dict(error="无法读取战绩记录")
    return json.dumps(summary, ensure_ascii=False)
