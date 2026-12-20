"""Player-visible star-up / unlock screenshot archiver and session milestone log.

Inspired by player workflow needs:
1. Passively captures a timestamped screenshot into ``<root>/output/升星与解锁记录/``
   whenever a car reaches ``升星就绪!`` or ``可解锁 / 新车辆已解锁`` during pack opening
   or race settlement — strictly WITHOUT clicking ``升星`` or ``解锁`` or spending coins.
2. Appends concise timestamped session events (e.g. ``领取免费包 (HH:MM:SS)``,
   ``车辆升星或可解锁 (HH:MM:SS)``) to ``<root>/debug/session_events.jsonl``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import time
from typing import Iterable

import cv2

from .popup_vision import star_notice_later
from .screen_evidence import compact, merged

ARCHIVE_SUBDIR = "output/升星与解锁记录"
SESSION_EVENTS_REL = "debug/session_events.jsonl"

_DEDUP_CACHE: dict[tuple[str, str], float] = {}
_DEDUP_WINDOW_S = 30.0


@dataclass(frozen=True, slots=True)
class StarOrUnlockObservation:
    kind: str  # "star_up_ready" | "unlock_ready"
    label_zh: str  # "升星就绪" | "车辆可解锁"
    car: str
    rating_cap: str | None = None


def _sanitize_filename_token(text: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "_", (text or "").strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned[:48] or "unknown"


def detect_star_or_unlock_banner(
    frame,
    rows: list[dict],
    vehicles: Iterable[dict] | None = None,
) -> StarOrUnlockObservation | None:
    """Detect a ``升星就绪!`` or ``可解锁`` blueprint milestone screen without authorizing spend."""
    if frame is None or getattr(frame, "shape", ())[:2] < (720, 1280):
        return None
    if getattr(frame, "shape", ()) == (720, 1280, 3):
        star = star_notice_later(frame, rows)
        if star is not None:
            _pt, identity = star
            car_raw, cap = identity
            return StarOrUnlockObservation(
                kind="star_up_ready",
                label_zh="升星就绪",
                car=car_raw or "未知车型",
                rating_cap=cap,
            )

    text = merged(rows)
    if "升星就绪" in text and ("你有足够的图纸" in text or "新车辆性能分上限" in text or "稍后查看" in text):
        car = _guess_car_name(rows, vehicles)
        return StarOrUnlockObservation(kind="star_up_ready", label_zh="升星就绪", car=car)

    if (
        ("解锁车辆" in text or "车辆已解锁" in text or "可解锁" in text or "UNLOCKCAR" in text.upper())
        and ("图纸" in text or "性能分" in text or "恭喜" in text or "稍后" in text)
        and not re.search(r"购买商品包|限时钜惠|充值|点券|[¥￥$€£]", text)
    ):
        car = _guess_car_name(rows, vehicles)
        return StarOrUnlockObservation(kind="unlock_ready", label_zh="车辆可解锁", car=car)

    return None


def _guess_car_name(rows: list[dict], vehicles: Iterable[dict] | None = None) -> str:
    if vehicles:
        from . import daily_event_screen as screen

        veh_tuple = tuple(vehicles)
        for r in rows:
            if r.get("confidence", 0.0) >= 0.78:
                cand = screen.identify(str(r.get("text", "")).upper(), veh_tuple)
                if cand:
                    return cand
    latin = [
        " ".join(str(r.get("text", "")).split())
        for r in rows
        if r.get("confidence", 0.0) >= 0.85
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\- ]{2,32}", str(r.get("text", "")).strip())
        and compact(r.get("text", "")).upper() not in {"STARUP", "UNLOCKCAR", "TOUCHDRIVE", "MAX"}
    ]
    return latin[0] if latin else "未知车型"


def record_session_event(
    root: Path | None,
    category: str,
    label: str,
    *,
    now: datetime | None = None,
    **extra,
) -> dict | None:
    """Append a structured milestone event to ``debug/session_events.jsonl``."""
    if root is None:
        return None
    ts = now or datetime.now()
    clock_str = ts.strftime("%H:%M:%S")
    entry = {
        "time": ts.isoformat(timespec="seconds"),
        "clock": clock_str,
        "category": category,
        "label": label,
        "display": f"{label} ({clock_str})",
        **extra,
    }
    try:
        target = Path(root) / SESSION_EVENTS_REL
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        return None
    return entry


def recent_session_events(root: Path | None, *, limit: int = 12) -> list[dict]:
    """Read the latest ``limit`` milestone events from ``debug/session_events.jsonl``."""
    if root is None:
        return []
    path = Path(root) / SESSION_EVENTS_REL
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    items: list[dict] = []
    for line in lines[-max(1, limit * 2) :]:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and "display" in obj:
            items.append(obj)
    return items[-limit:]


def archive_star_or_unlock(
    root: Path | None,
    frame,
    rows: list[dict],
    *,
    source: str = "",
    vehicles: Iterable[dict] | None = None,
    now_monotonic: float | None = None,
) -> Path | None:
    """Save a player-facing PNG + JSONL record when ``frame`` shows star-up or unlock readiness."""
    if root is None or frame is None:
        return None
    obs = detect_star_or_unlock_banner(frame, rows, vehicles=vehicles)
    if obs is None:
        return None

    mono = time.monotonic() if now_monotonic is None else float(now_monotonic)
    dedup_key = (obs.kind, obs.car.upper())
    last_t = _DEDUP_CACHE.get(dedup_key)
    if last_t is not None and 0 <= mono - last_t < _DEDUP_WINDOW_S:
        return None
    _DEDUP_CACHE[dedup_key] = mono

    now = datetime.now()
    folder = Path(root) / ARCHIVE_SUBDIR
    try:
        folder.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime("%Y%m%d-%H%M%S")
        car_slug = _sanitize_filename_token(obs.car)
        png_path = folder / f"{stamp}_{obs.label_zh}_{car_slug}.png"
        ok, buf = cv2.imencode(".png", frame)
        if not ok:
            return None
        png_path.write_bytes(buf.tobytes())
        rec = {
            "time": now.isoformat(timespec="seconds"),
            "kind": obs.kind,
            "label": obs.label_zh,
            "car": obs.car,
            "rating_cap": obs.rating_cap,
            "source": source,
            "screenshot": png_path.name,
        }
        with (folder / "records.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        return None

    record_session_event(
        root,
        "star_or_unlock",
        f"{obs.label_zh}: {obs.car}",
        now=now,
        detail_kind=obs.kind,
        car=obs.car,
        screenshot=str(png_path.relative_to(Path(root)).as_posix()),
        source=source,
    )
    try:
        from .webhook_notifier import RoutineSessionSnapshot, notify_star_unlock_if_enabled

        snap = RoutineSessionSnapshot.load(root, now=now)
        snap.bump(star_unlocks=1, now=now)
        snap.save(root, now=now)
        notify_star_unlock_if_enabled(root, label_zh=obs.label_zh, car=obs.car)
    except Exception:
        pass
    return png_path
