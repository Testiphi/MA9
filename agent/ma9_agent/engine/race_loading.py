"""Read a daily-event loading banner before choosing its driving strategy."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import numpy as np

from .. import daily_event_screen as screen
from ..td_hud_reader import is_race_hud_alive
from ..track_recognizer import TrackRecognizer, canonical_city_of
from ..viewport import capture_overlay, layout_of_frame

# The event card covers the left side. The loading title and its context sit
# to its right, anchored to the middle of the screen across phone and tablet.
# A wrapped three-line event title pushes the track below the second line.
_LOADING_COPY = (395, 75, 555, 405)
_LOOT_TITLE = (375, 211, 568, 202)
_CUP_GRADES = frozenset(screen.GRADES)


class TicketPrompt(Exception):
    """A possible refill prompt must go through the chart's full modal confirmation."""


def loading_text_roi(frame: np.ndarray, *, loot=False) -> tuple[int, int, int, int]:
    layout = layout_of_frame(frame)
    return layout.roi_xywh_to_canvas(_LOOT_TITLE if loot else _LOADING_COPY, "center", v_anchor="top")


def _loading_observation(
    frame: np.ndarray,
    rows: list[dict],
    recognizer: TrackRecognizer,
    grade: str | None,
    ev_dir: Path | None,
    *, loot=False, minimum=.80,
) -> tuple[tuple[str, str] | None, bool]:
    """Return one exact catalog match and an independent conflict flag."""
    left, top, width, height = loading_text_roi(frame, loot=loot)
    overlay = capture_overlay(frame)
    lines = []
    for row in sorted(rows, key=lambda row: (row["box"][1], row["box"][0])):
        if not minimum <= row.get("confidence", 0.0) <= 1.0:
            continue
        x, y, w, h = row["box"]
        if not (left <= x + w / 2 < left + width and top <= y + h / 2 < top + height):
            return None, True
        if overlay and overlay[0] < x+w and overlay[2] > x and overlay[1] < y+h and overlay[3] > y:
            continue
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
    loot: bool = False,
    report: dict | None = None,
) -> tuple[str, str] | None:
    """One strong exact local match is enough. Lower-confidence conflicts still veto that frame."""
    started = host.clock.monotonic()
    deadline = started + (6.0 if loot else 20.0)
    attempts, conflict, hud_seen = 0, False, False
    def finish(pair=None):
        if report is not None:
            report.update(attempts=attempts, elapsed_ms=round((host.clock.monotonic()-started)*1000),
                          confirmed=pair is not None, method="roi_ocr")
            if not pair:
                report["cause"] = "map_conflict" if conflict else "early_hud" if hud_seen else "map_missing"
        return pair

    while host.clock.monotonic() < deadline:
        frame = host.capture()
        hud = is_race_hud_alive(frame, bgr=True)
        if getattr(hud, "entry_signal", hud.alive):
            entered()
            hud_seen = True
            return finish()
        roi = loading_text_roi(frame, loot=loot)
        rows = host.read_part(frame, roi)
        attempts += 1
        if not loot and "补充票券" in "".join(screen.compact(r.get("text", "")) for r in rows):
            return_to_chart = getattr(host, "identify", None)
            if return_to_chart and return_to_chart(frame).facts.get("reason") == "event_tickets_empty":
                raise TicketPrompt
        pair, disputed = _loading_observation(frame, rows, recognizer, grade, ev_dir, loot=loot)
        conflict |= disputed
        if pair and not disputed:
            high, ambiguous = _loading_observation(frame, rows, recognizer, grade, ev_dir, loot=loot, minimum=.86)
            if high == pair and not ambiguous:
                entered()
                return finish(pair)
        host.clock.sleep(.08 if loot else .16)
    return finish()
