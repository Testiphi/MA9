"""Read a daily-event loading banner before choosing its driving strategy."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import numpy as np

from .. import daily_event_screen as screen
from ..td_hud_reader import is_race_hud_alive
from ..track_recognizer import TrackRecognizer, canonical_city_of
from ..viewport import bind_capture, capture_overlay, layout_of_frame
from .closeup import add_rows

# The event card covers the left side. The loading title and its context sit
# to its right, anchored to the middle of the screen across phone and tablet.
_LOADING_COPY = (395, 75, 555, 340)
_CUP_GRADES = frozenset(screen.GRADES)


def loading_text_roi(frame: np.ndarray) -> tuple[int, int, int, int]:
    layout = layout_of_frame(frame)
    return layout.roi_xywh_to_canvas(_LOADING_COPY, "center", v_anchor="top")


def _retry_banner(frame: np.ndarray, roi: tuple[int, int, int, int]) -> np.ndarray:
    """Change detector scale while retaining the origin for OCR boxes and overlay exclusion."""
    x, y, w, h = roi
    banner = np.zeros_like(frame[:y+h, :x+w])
    banner[y:, x:] = frame[y:y+h, x:x+w]
    return bind_capture(banner, overlay=capture_overlay(frame))


def _loading_observation(
    frame: np.ndarray,
    rows: list[dict],
    recognizer: TrackRecognizer,
    grade: str | None,
    ev_dir: Path | None,
) -> tuple[tuple[str, str] | None, bool]:
    """Return one exact catalog match and an independent conflict flag."""
    left, top, width, height = loading_text_roi(frame)
    lines = []
    for row in sorted(rows, key=lambda row: (row["box"][1], row["box"][0])):
        if not .80 <= row.get("confidence", 0.0) <= 1.0:
            continue
        x, y, w, h = row["box"]
        if not (left <= x + w / 2 < left + width and top <= y + h / 2 < top + height):
            return None, True
        lines.append(str(row["text"]).replace("櫻", "樱"))
    cities = {city for line in lines if (city := canonical_city_of(line))}
    sequences = [(line,) for line in lines]
    sequences.extend((f"{left} {right}",) for left, right in zip(lines, lines[1:]))
    if grade in _CUP_GRADES and ev_dir is not None and any(screen.compact(line) == "城市穿梭" for line in lines):
        if city := screen.cup_loading_city(frame, rows, ev_dir, grade):
            cities.add(city)
            lines.insert(0, city)
    if len(cities) > 1:
        return None, True
    if cities:
        city = next(iter(cities))
        sequences.extend((city, *sequence) for sequence in tuple(sequences))
    sequences.append(tuple(lines))
    hits: set[tuple[str, str]] = set()
    for sequence in sequences:
        hit = recognizer.recognize_from_lines(sequence)
        if hit.in_strategy_catalog and hit.method.startswith("exact_") and hit.city and hit.track:
            hits.add((hit.city, hit.track))
    if len(hits) > 1:
        return None, True
    pair = next(iter(hits)) if hits else None
    if pair is not None and cities and cities != {pair[0]}:
        return None, True
    return pair, False


def read_loading_track(
    host: Any,
    recognizer: TrackRecognizer,
    entered: Callable[[], None],
    *,
    grade: str | None = None,
    ev_dir: Path | None = None,
) -> tuple[str, str] | None:
    """Return a catalog identity only after two consecutive matching captures.

    A weak crop gets one local re-read at a different scale on the same capture.
    Conflicting evidence rejects the capture. A retry never counts as a second vote.
    """
    deadline = host.clock.monotonic() + 20.0
    previous = None
    while host.clock.monotonic() < deadline:
        frame = host.capture()
        hud = is_race_hud_alive(frame, bgr=True)
        if getattr(hud, "entry_signal", hud.alive):
            entered()
            return None
        roi = loading_text_roi(frame)
        rows = host.read_part(frame, roi)
        pair, conflict = _loading_observation(frame, rows, recognizer, grade, ev_dir)
        if pair is None and not conflict:
            rows = add_rows(rows, host.read(_retry_banner(frame, roi)))
            pair, _ = _loading_observation(frame, rows, recognizer, grade, ev_dir)
        if pair is not None and pair == previous:
            entered()
            return pair
        previous = pair
        host.clock.sleep(.14 if pair is not None else .24)
    return None
