"""Page-agnostic motion policy contract (`PageMotionPolicy`) and diff word/stroke reconciler.

Core core-layer reconciliation (`unexplained`) compares changed cells between a
complete witness frame and a fresh partial reading without naming any game page
or hardcoded 720p UI rectangle. Domain-specific page policies implement
``PageMotionPolicy`` and plug into ``Observer`` / ``Gateway``.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping, Protocol

from ..screen_evidence import compact, confidence
from .closeup import one_place
from .diff_motion import (
    NOISE,
    Cells,
    _CLOCK,
    _cell_place,
    _clock_split_boxes,
    _clock_tick_digit,
    _is_crop_edge_jitter,
    _is_icon_glyph,
    _is_pure_symbol,
    _merged_existing_word,
    _overlap,
    changed_cells,
    new_strokes,
)
from .evidence import Risk, Sighting, assess_risk


class PageMotionPolicy(Protocol):
    """Injectable page-level ROI, carryover, and self-motion policy."""

    def decision_rois(self, page: str | None) -> tuple[tuple[str, tuple[int, int, int, int], str, str], ...]: ...
    def preserved_rows(self, seen: Sighting, frame: Any, places: Any) -> list[dict]: ...
    def mute_diff_regions(self, seen: Sighting, frame: Any) -> list[tuple[int, int, int, int]]: ...
    def discover_self_motion(self, proof: Any, *, starting: bool = True,
                             changed_fn: Callable[..., Cells] = changed_cells) -> tuple[Cells, Cells]: ...
    def effective_self_moving(self, before: Sighting, moving: Cells, self_moving: Cells,
                              proof_frames: tuple[Sighting, ...]) -> Cells: ...
    def explain_word(self, row: Mapping[str, Any], before: Sighting, after_frame: Any, *,
                     moving_places: Any, self_moving_places: Any, proof_frames: tuple[Sighting, ...]) -> str | None: ...


def reconcile_changed_frame(
    before: Sighting,
    after: Sighting,
    cells: Cells,
    strokes=new_strokes,
    moving: Cells = Cells(),
    size: int = 0,
    *,
    allow_icon_jitter: bool = False,
    proof_frames: tuple[Sighting, ...] = (),
    self_moving: Cells = Cells(),
    backdrop_moving: Cells = Cells(),
    motion_policy: PageMotionPolicy,
) -> str | None:
    """Return ``'words'`` or ``'strokes'`` when ``after`` has unaccounted changes in ``cells``."""
    places = [_cell_place(cell, after.obs.frame.shape) for cell in cells]
    moving_places = [_cell_place(cell, after.obs.frame.shape) for cell in moving] if moving else ()
    eff_self_moving = motion_policy.effective_self_moving(before, moving, self_moving, proof_frames)
    self_moving_places = [_cell_place(cell, after.obs.frame.shape) for cell in eff_self_moving] if eff_self_moving else ()
    words = [r for r in after.obs.rows if r.get("box") and not 0 <= confidence(r, 1.0) < NOISE
             and any(_overlap(place, r["box"]) for place in places)]

    text = lambda row: _CLOCK.sub("#", compact(row.get("text")).upper())
    known_boxes, clock_boxes = [], []
    accounted = 0
    for row in words:
        if any(text(row) == text(old) for old in before.obs.rows if old.get("box") and one_place(row, old)):
            accounted += 1
            raw = compact(row.get("text"))
            if _CLOCK.search(raw):
                cboxes, sboxes = _clock_split_boxes(row["box"], raw)
                clock_boxes.extend(cboxes)
                known_boxes.extend(sboxes)
            else:
                known_boxes.append(row["box"])
        elif _merged_existing_word(row, before.obs.rows, text):
            accounted += 1
            known_boxes.append(row["box"])
        elif (kind := motion_policy.explain_word(
            row, before, after.obs.frame,
            moving_places=moving_places, self_moving_places=self_moving_places, proof_frames=proof_frames,
        )) is not None:
            accounted += 1
            (clock_boxes if kind == "clock" else known_boxes).append(row["box"])
        elif _clock_tick_digit(row, before.obs.rows, words):
            accounted += 1
        elif _is_icon_glyph(raw := compact(row.get("text"))) and (
            (moving_places and any(_overlap(place, row["box"]) for place in moving_places))
            or (allow_icon_jitter and (
                _is_pure_symbol(raw)
                or any(old.get("box") and one_place(row, old) and _is_icon_glyph(compact(old.get("text")))
                       for old in before.obs.rows)))
        ):
            accounted += 1
        elif allow_icon_jitter and assess_risk([row]).level == Risk.CLEAR and any(
            old.get("box") and one_place(row, old)
            and _is_crop_edge_jitter(raw.upper(), compact(old.get("text")).upper())
            for old in before.obs.rows
        ):
            accounted += 1
    if accounted < len(words):
        return "words"
    stroke_cells = cells - moving - backdrop_moving
    if strokes is new_strokes:
        measured = strokes(before.obs.frame, after.obs.frame, stroke_cells, known_boxes, clocks=clock_boxes)
    else:
        measured = strokes(before.obs.frame, after.obs.frame, stroke_cells, known_boxes)
    return "strokes" if measured > size else None


__all__ = ["PageMotionPolicy", "reconcile_changed_frame"]
