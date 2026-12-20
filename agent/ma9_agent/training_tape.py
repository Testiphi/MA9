"""Local-only, per-race training data. No controller, network or background worker."""
from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import datetime, timezone
import hashlib
import json
import time
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from uuid import uuid4
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED

import numpy as np

from .training_hud import RECOGNIZER_VERSION, decode, summarize
from .mp_control import stopping
from .vehicle_screen import normalize_vehicle_key


# x, y, width, height, stride on the existing 720p BGR frame. Green preserves
# white digit edges against both the red clock and dark speed backing.
REGIONS = {
    "speed_clock": (1064, 8, 202, 84, 1),
    "position_progress": (160, 8, 96, 80, 1),
    "clock": (1093, 98, 162, 32, 1),
    "minimap": (36, 160, 200, 112, 2),
}
SAMPLE_BYTES = sum(w * h // (step * step) for _, _, w, h, step in REGIONS.values())
MAX_TICKS = 5000
MAX_SAMPLES = 512
QUOTA = 128 * 1024**2
BATCH_SIZE = 64
BATCH_BYTES = 2 * 1024**2
KEEP_EVERY = 8
MIN_FREE = 2 * 1024**3


def _encode(value):
    if is_dataclass(value):
        return {f.name: getattr(value, f.name) for f in fields(value)}
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(type(value).__name__)


def _json(value):
    return json.dumps(value, default=_encode, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _pick(source, *keys):
    return {key: (source or {}).get(key) for key in keys}


def _resolve_model(meta, catalog):
    """Classic usually supplies a catalog model, but no stable vehicle id."""
    car = meta["car"]
    if car["vehicle_id"] or not catalog:
        return
    key = normalize_vehicle_key(meta["performance"]["model"] or car["vehicle_title"] or "")
    if not key:
        return
    try:
        entries = json.loads(catalog.read_bytes())["vehicles"]
        choices = [v for v in entries if normalize_vehicle_key(v["title"]) == key]
        if len(choices) == 1:
            vehicle = choices[0]
            car.update(vehicle_id=vehicle["id"], grade=vehicle["class"], id_source="exact_catalog_model")
    except (OSError, ValueError, TypeError, KeyError):
        # Optional enrichment must not discard the observation.
        return


def _program():
    # Snapshot at module load. A working tree may change before the race ends.
    folder = Path(__file__).resolve().parent
    frozen = getattr(sys, "frozen", False)
    root = Path(sys.executable).resolve().parents[2] if frozen else folder.parent.parent
    version = fingerprint = None
    for path in (root / "interface.json", root / "assets/interface.json"):
        try:
            text = path.read_text(encoding="utf-8-sig")
            try:
                version = json.loads(text)["version"]
            except ValueError:
                # Source interface is JSON with comments. Ignore commented keys.
                match = re.search(r'^\s*"version"\s*:\s*"([^"]+)"', text, re.MULTILINE)
                if not match:
                    continue
                version = match.group(1)
            break
        except (OSError, KeyError, ValueError, TypeError):
            continue
    try:
        if frozen:
            # PyInstaller has no loose Python sources. Use the same build-time digest.
            manifest = json.loads((root / "global_garage_coverage_manifest.json").read_bytes())
            value = manifest["driver_sha256_16"]
            if re.fullmatch("[0-9a-f]{16}", value):
                fingerprint = value
        else:
            digest = hashlib.sha256()
            for name in ("race_controller", "td_race_adapter", "mp_control", "td_hud_reader",
                         "training_hud", "training_tape", "td_route_retry"):
                digest.update((folder / (name + ".py")).read_bytes())
            fingerprint = digest.hexdigest()[:16]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return dict(version=version, driver_sha256_16=fingerprint, recognizer=RECOGNIZER_VERSION)


_PROGRAM = _program()


class TrainingTape:
    """Bounded RAM only until the caller has released all touch contacts."""

    def __init__(self, strategy, *, keep_images=None, **settings):
        self.keep_images = os.getenv("MA9_TRAINING_IMAGES") == "1" if keep_images is None else keep_images
        self.input_config = None
        self.events = []
        self.inputs_dropped = 0
        self.tick = 0
        self.origin_ns = None
        self.strategy = strategy
        self.settings = settings
        self.started = datetime.now(timezone.utc).isoformat()
        self.rows = []
        self.samples = []
        self.last_sample = -250
        self.dropped = 0
        self.error = None

    def submitted(self, op, contact):
        # Timestamp just before the API call. Never let diagnostics prevent release.
        try:
            if len(self.events) < MAX_TICKS * 4:
                self.events.append((self.tick, op, contact, time.perf_counter_ns()))
            else:
                self.inputs_dropped += 1
        except Exception:
            self.inputs_dropped += 1

    def _inputs(self, context):
        events, last = [], {}
        for tick, op, contact, ns in self.events:
            if stopping(context):
                break
            us = (ns - self.origin_ns) // 1000
            key = (tick, contact)
            gap = None
            if op == "click":
                if key in last:
                    gap = us - last.pop(key)
                else:
                    last[key] = us
            events.append([tick, op, contact, us, gap])
        return events

    def record(self, tick, ms, reading, command, held_before, held_after, counts,
               frame, capture_us, decision_us, apply_us, takeover):
        if self.error or len(self.rows) >= MAX_TICKS:
            self.dropped += 1
            return
        try:
            sample = None
            if (ms - self.last_sample >= 250 and len(self.samples) < MAX_SAMPLES
                    and reading.hud_liveness.alive and reading.progress_result.raw_progress is not None
                    and frame.shape == (720, 1280, 3) and frame.dtype == np.uint8):
                # Copy only the small ROIs. A NumPy view would pin the full frame.
                sample = len(self.samples)
                self.samples.append(b"".join(
                    np.ascontiguousarray(frame[y:y+h:step, x:x+w:step, 2 if key == "position_progress" else 1]).tobytes()
                    for key, (x, y, w, h, step) in REGIONS.items()))
                self.last_sample = ms
            self.rows.append(dict(
                tick=tick, ms=ms, capture_us=capture_us, decision_us=decision_us, apply_us=apply_us,
                raw=reading.progress_result, accepted=reading.accepted_progress,
                accepted_now=reading.progress_accepted_now, controller_progress=reading.progress_for_controller,
                hud=reading.hud_snapshot, liveness=reading.hud_liveness, icons=reading.icons,
                minimap=reading.minimap, nitro_debug=reading.nitro.debug_info,
                command=command, takeover=takeover, drift_before=held_before,
                drift_after=held_after, touches=counts.copy(), sample=sample))
        except Exception as exc:
            # An optional sensor or collector failure must not change any input.
            self.error = type(exc).__name__
            self.dropped += 1

    def metadata(self, session, mode, row):
        sel = row.get("selection") or {}
        summary = row.get("race_summary") or {}
        confirmed = all(row.get(k) is True for k in ("entered", "race_finished", "result_confirmed",
                                                     "settled", "returned"))
        complete = (confirmed and row.get("status") == "completed" and bool(self.rows)
                    and not self.dropped and not self.inputs_dropped and not self.error)
        return dict(
            schema="ma9-local-training", version=3, revision=1, program=_PROGRAM, input_config=self.input_config,
            inputs_dropped=self.inputs_dropped, started_utc=self.started,
            session=session, mode=mode, attempt=row["round"], tape_id=row.get("tape_id"),
            settings=self.settings, rows=len(self.rows), dropped=self.dropped, error=self.error,
            complete=complete, cycle=row.get("status"), observations=len(self.samples),
            samples=len(self.samples[::KEEP_EVERY]) if self.keep_images else 0,
            hud_format=dict(regions=REGIONS, channel="G", overrides={"position_progress": "R"}, dtype="uint8", sample_bytes=SAMPLE_BYTES,
                            min_interval_ms=250, limit=MAX_SAMPLES),
            car=_pick(sel.get("card"), "vehicle_id", "vehicle_title", "grade", "rating", "access", "gold_max"),
            strength=_pick(sel.get("strength"), "lit", "total"),
            performance=_pick(sel.get("performance"), "model", "rating", "max_rank"),
            fuel=_pick(row.get("final_detail"), "fuel_cur", "fuel_max"),
            track=_pick(row.get("recognized_track"), "city", "track", "method", "matched", "in_strategy_catalog"),
            strategy_matched=row.get("strategy_matched"), strategy_decision=row.get("strategy_decision"),
            strategy_trial=row.get("strategy_trial"),
            before=_pick(row.get("lobby"), "title", "league", "rating", "milestone_score"),
            after=_pick(row.get("post_lobby"), "title", "league", "rating", "milestone_score"),
            result=_pick(row.get("settlement_rewards"), "finish_rank", "race_time"),
            evidence=row.get("result_evidence"), confirmed=confirmed,
            race=_pick(summary, "status", "stop_reason", "ticks", "elapsed_s", "accepted_progress",
                       "strategy_sha256_12", "planned_actions", "fired_actions", "missed_actions",
                       "fallback_takeover_triggered", "touch_counts", "hud_liveness_hits"))

    def save(self, context, base: Path, session, mode, row, catalog=None):
        if stopping(context):
            return "stopped"
        if self.error:
            return "collector_error:" + self.error
        if not self.rows:
            return "empty"
        if shutil.disk_usage(base).free < MIN_FREE:
            return "low_disk_space"
        meta = self.metadata(session, mode, row)
        _resolve_model(meta, catalog)
        points, ticks = [], []
        for row in self.rows:
            if stopping(context):
                return "stopped"
            index = row["sample"]
            if index is not None:
                points.append(dict(tick=row["tick"], ms=row["ms"],
                                   progress=row["accepted"] if row["accepted_now"] else None,
                                   **decode(self.samples[index])))
            # Keep the original observation index even without an image.
            ticks.append(json.loads(_json(row)))
        analysis = summarize(points)
        payload = _json(dict(meta=meta, strategy=self.strategy, ticks=_columns(ticks),
                             inputs=self._inputs(context), metrics=_columns(points), splits=analysis["splits"]))
        if stopping(context):
            return "stopped"
        images = self.samples[::KEEP_EVERY] if self.keep_images else []
        return _publish(context, base, payload, images)


def _columns(rows):
    """Transpose stable dictionaries. Lists and variable objects remain intact."""
    if rows and rows[0] and isinstance(rows[0], dict) and all(
            isinstance(r, dict) and r.keys() == rows[0].keys() for r in rows):
        return {k: _columns([r[k] for r in rows]) for k in rows[0]}
    return rows


def _rows(columns):
    if not isinstance(columns, dict):
        return columns
    values = [_rows(v) for v in columns.values()]
    return [dict(zip(columns, row)) for row in zip(*values, strict=True)]


def read_batch(path):
    """Yield one decoded race at a time, without loading any optional images."""
    with ZipFile(path) as archive:
        for name in archive.namelist():
            if not name.endswith(".json"):
                continue
            race = json.loads(archive.read(name))
            race["ticks"] = _rows(race["ticks"])
            points = _rows(race["metrics"])
            race["metrics"] = dict(points=points, splits=race.pop("splits"),
                                   speed_curve=[[p["game_ms"], p["kmh"]] for p in points
                                                if p["game_ms"] is not None and p["kmh"] is not None])
            race.setdefault("inputs", [])
            race["member"] = name
            yield race


def _owned(path):
    try:
        with ZipFile(path) as z:
            return (z.comment == path.stem.encode("ascii") and bool(z.filelist)
                    and all(re.fullmatch(r"[a-f0-9]{32}\.(json|bin)", i.filename) for i in z.filelist))
    except (OSError, BadZipFile):
        return False


def _lock(file):
    # Nonblocking OS lock, released on close even after a process crash.
    if os.name == "nt":
        import msvcrt
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _write_race(context, draft, key, payload, images, *, append):
    with ZipFile(draft, "a" if append else "x", ZIP_DEFLATED, compresslevel=9) as z:
        z.comment = draft.stem.encode("ascii")
        z.writestr(key + ".json", payload)
        if images:
            with z.open(key + ".bin", "w") as stream:
                for image in images:
                    if stopping(context):
                        return False
                    stream.write(image)
    return True


def _publish(context, base, payload, images):
    root = base / "training_tapes" / "batches-v3"
    if root.resolve() != root.absolute():
        return "unsafe_path"
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".writer.lock").open("a+b") as lock:
        try:
            _lock(lock)
        except OSError:
            return "busy"
        batches = []
        for path in root.glob("ma9-v3-*.zip"):
            if stopping(context):
                return "stopped"
            if (re.fullmatch(r"ma9-v3-(text|images)-[a-f0-9]{32}\.zip", path.name)
                    and not path.is_symlink() and path.is_file()):
                stat = path.stat()
                batches.append((stat.st_mtime_ns, path, stat.st_size))
        batches.sort()
        prefix = "ma9-v3-images-" if images else "ma9-v3-text-"
        active = None
        if batches:
            _, last, size = batches[-1]
            if last.name.startswith(prefix) and size < BATCH_BYTES and _owned(last):
                with ZipFile(last) as archive:
                    if sum(n.endswith(".json") for n in archive.namelist()) < BATCH_SIZE:
                        active = last
        target = active or root / (prefix + uuid4().hex + ".zip")
        with tempfile.TemporaryDirectory(dir=root, prefix=".writing-") as tmp:
            draft = Path(tmp) / target.name
            if active:
                shutil.copyfile(active, draft)
            key = uuid4().hex
            if not _write_race(context, draft, key, payload, images, append=active is not None):
                return "stopped"
            total = draft.stat().st_size + sum(s for _, p, s in batches if p != active)
            victims = []
            for stamp, path, size in batches:
                if total <= QUOTA:
                    break
                if stopping(context):
                    return "stopped"
                if path != active and _owned(path):
                    victims.append((stamp, path))
                    total -= size
            if total > QUOTA:
                return "quota"
            for stamp, path in victims:
                if stopping(context):
                    return "stopped"
                if path.stat().st_mtime_ns != stamp:
                    return "busy"
                path.unlink()
            if stopping(context):
                return "stopped"
            if active:
                try:
                    os.replace(draft, target)
                    return target.relative_to(base).as_posix()
                except PermissionError as exc:
                    # Windows readers may hold the previous ZIP open without
                    # FILE_SHARE_DELETE. Leave it untouched and publish only the
                    # new race, still under the writer lock and original quota.
                    if getattr(exc, "winerror", None) not in (5, 32, 33):
                        raise
                    target = root / (prefix + uuid4().hex + ".zip")
                    draft = Path(tmp) / target.name
                    if stopping(context) or not _write_race(context, draft, key, payload, images, append=False):
                        return "stopped"
                    existing = sum(size for _, path, size in batches if path.exists())
                    if existing + draft.stat().st_size > QUOTA:
                        return "quota"
                    if stopping(context):
                        return "stopped"
            if os.name == "nt":
                draft.rename(target)
            else:
                try:
                    os.link(draft, target)
                except PermissionError:
                    # Android SELinux (untrusted_app) blocks hardlink syscalls inside app sandboxes;
                    # O_CREAT|O_EXCL preserves os.link's atomic non-overwriting guarantee under the writer lock.
                    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    os.close(fd)
                    os.replace(draft, target)
        return target.relative_to(base).as_posix()
