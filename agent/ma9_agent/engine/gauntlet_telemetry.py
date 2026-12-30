"""Best-effort personal Gauntlet results. No device calls or race permissions."""
from __future__ import annotations

import json
from pathlib import Path
from queue import Queue
from statistics import median
from tempfile import NamedTemporaryFile
from threading import Lock, Thread
from time import time

_jobs = Queue(maxsize=32)
_start = Lock()
_writes = Lock()
_worker = None
_LINE = 2048


def _consume():
    while True:
        fn, args = _jobs.get()
        try:
            fn(*args)
        except Exception:
            pass  # Bad samples and disk failures have no bearing on a race.
        finally:
            _jobs.task_done()


def enqueue(fn, *args):
    """No disk access, waiting for capacity or joining the writer on settlement."""
    global _worker
    try:
        with _start:
            if _worker is None or not _worker.is_alive():
                _worker = Thread(target=_consume, name="gauntlet-results", daemon=True)
                _worker.start()
        _jobs.put_nowait((fn, args))
    except Exception:
        pass


def _key(value):
    if isinstance(value, (list, tuple)) and len(value) == 2:
        value = "/".join(value)
    if isinstance(value, str) and 0 < len(value.strip()) <= 160:
        value.encode("utf-8")  # Reject lone surrogates before compaction.
        return value.strip().replace("櫻", "樱")


def _rating(car):
    for key in ("performance_score", "rating", "score", "current", "rank"):
        value = car.get(key)
        if type(value) is int and 0 < value <= 99999:
            return value


def _sample(row):
    if not isinstance(row, dict):
        return
    track = _key(row.get("track_id"))
    car = _key(row.get("vehicle_id") or row.get("car_id"))
    ms = row.get("race_time_ms")
    won = row.get("won")
    if not track or (won is not None and type(won) is not bool):
        return
    if ms is not None and not (type(ms) is int and 0 < ms <= 180000):
        return
    status = row.get("status", "finished")
    if not isinstance(status, str) or not status.isascii():
        return
    failure = status.lower() in ("timeout", "wreck", "crash", "dnf", "retired", "abandoned") or any(
        row.get(k) is True for k in ("timeout", "timed_out", "wrecked", "dnf", "retired"))
    valid = row.get("valid_score", ms is not None)
    wreck = row.get("wreck_or_outlier", False)
    if type(valid) is not bool or type(wreck) is not bool or (ms is None and not (failure or wreck)):
        return
    timestamp = row.get("recorded_at")
    if type(timestamp) is not int or not 0 <= timestamp < 10**12:
        timestamp = None
    return dict(track_id=track, vehicle_id=car, performance_score=_rating(row),
                race_time_ms=ms, won=won, valid_score=valid and not failure and ms is not None,
                wreck_or_outlier=wreck or failure, status=status[:24], race_id=_key(row.get("race_id")),
                kind=_key(row.get("kind")), recorded_at=timestamp)


def _clean(rows):
    for row in rows:
        try:
            sample = _sample(row)
            if sample:
                yield sample
        except (TypeError, ValueError, AttributeError):
            continue


def _times(rows):
    return [r["race_time_ms"] for r in rows if r["valid_score"] and not r["wreck_or_outlier"]]


class GauntletTelemetryStore:
    """One bounded JSONL per player. Only atomically published versions are visible."""

    def __init__(self, path, *, max_records=2000):
        self.path = Path(path)
        self.max_records = max(1, min(int(max_records), 10000))

    def read(self):
        try:
            return self._read()
        except OSError:
            return []

    def _read(self):
        rows = []
        try:
            with self.path.open("rb") as stream:
                start = max(0, stream.seek(0, 2) - self.max_records * _LINE)
                stream.seek(start)
                for line in stream:
                    if len(line) > _LINE:
                        continue
                    try:
                        sample = _sample(json.loads(line.decode("utf-8")))
                        if sample:
                            rows.append(sample)
                    except (TypeError, ValueError, RecursionError):
                        continue
        except FileNotFoundError:
            return []
        return rows[-self.max_records:]

    def append(self, result):
        sample = _sample(result)
        if not sample:
            return False
        with _writes:
            rows = self._read()
            if sample["race_id"] and any(r["race_id"] == sample["race_id"] for r in rows):
                return False
            times = _times(r for r in rows if r["track_id"] == sample["track_id"]
                           and r["vehicle_id"] == sample["vehicle_id"])
            if sample["vehicle_id"] and sample["valid_score"] and len(times) >= 3:
                sample["wreck_or_outlier"] |= sample["race_time_ms"] > 1.30 * median(times)
            sample["recorded_at"] = int(time())
            rows.append(sample)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = NamedTemporaryFile(dir=self.path.parent, delete=False)
            path = Path(temp.name)
            try:
                with temp:
                    for row in rows[-self.max_records:]:
                        line = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
                        if len(line) > _LINE:
                            raise ValueError("oversize sample")
                        temp.write(line)
                path.replace(self.path)
            finally:
                path.unlink(missing_ok=True)
        return True


def _stats(rows):
    times = sorted(_times(rows))
    baseline = median(times) if len(times) >= 3 else None
    slow = sum(t > 1.30 * baseline for t in times) if baseline else 0
    if slow:
        times = times[:len(times)-slow]
    count = len(rows)
    wrecks = slow + sum(r["wreck_or_outlier"] for r in rows)
    p75 = None
    if times:
        i, quarter = divmod(3*(len(times)-1), 4)
        p75 = times[i] + (times[min(i+1, len(times)-1)] - times[i]) * quarter / 4
    return dict(samples=count, median_ms=median(times) if times else None, p75_ms=p75,
                consistency_rate=len(times)/count if count else None, wreck_rate=wrecks/count if count else None)


def recommend_gauntlet_cars(track_id, candidate_cars, records):
    """Rank by estimated time cost. A clean loss counts as a score; a DNF never does.

    Three prior-equivalent runs shrink sparse measurements toward static performance.
    No personal timings means the order depends on vehicle performance alone, except
    that repeatedly failing cars still incur a penalty.
    """
    track = _key(track_id)
    groups, ratings = {}, {}
    for row in _clean(records):
        if row["vehicle_id"] and row["performance_score"]:
            ratings[row["vehicle_id"]] = row["performance_score"]
        if row["track_id"] == track and row["vehicle_id"]:
            groups.setdefault(row["vehicle_id"], []).append(row)
    ranked = []
    for car in candidate_cars:
        if isinstance(car, str):
            car = {"id": car}
        vid = _key(car.get("vehicle_id") or car.get("id") or car.get("car_id"))
        if vid:
            ranked.append(dict(vehicle_id=vid, performance_score=_rating(car) or ratings.get(vid),
                               **_stats(groups.get(vid, []))))
    if not ranked:
        return []
    top = max(r["performance_score"] or 0 for r in ranked) or 1
    reference = median([r["median_ms"] for r in ranked if r["samples"] >= 3 and r["median_ms"]] or [1])
    for r in ranked:
        n, mid, tail = r["samples"], r["median_ms"], r["p75_ms"]
        static = 1 + .20 * (1 - (r["performance_score"] or 0)/top)
        weight = n / (n+3) if n >= 3 else 0
        pace = (.55*mid + .45*tail)/reference if mid else 1
        penalty = .35*(1-(r["consistency_rate"] or 0)) + .55*(r["wreck_rate"] or 0)
        r["cost"] = (1-weight)*static + weight*(pace + penalty)
        reason = f"性能分 {r['performance_score'] or '未知'}"
        if not weight:
            reason += f"，样本不足（{n} 局），按静态性能排序"
        else:
            timing = f"中位 {mid/1000:.3f}s，P75 {tail/1000:.3f}s" if mid else "无稳定完赛时间"
            reason += (f"，{n} 局，{timing}，稳定出分率 {r['consistency_rate']:.0%}，"
                       f"翻车率 {r['wreck_rate']:.0%}")
        r["reason"] = reason
    return sorted(ranked, key=lambda r: (r["cost"], -(r["performance_score"] or 0), r["vehicle_id"]))
