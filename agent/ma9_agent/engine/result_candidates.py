"""Conservative, read-only fast path for a clear post-race result."""
from __future__ import annotations

from dataclasses import replace

from ..popup_vision import is_modal_top_bar_dimmed, modal_close_evidence
from ..td_hud_reader import is_race_hud_alive
from ..viewport import action_layout, capture_overlay
from .evidence import Risk, Sighting
from .page_rois import PageRoiProvider, Rect


def result_regions(frame, provider: PageRoiProvider) -> tuple[Rect, ...]:
    """Use the existing result ROIs only when no visible obstruction is present."""
    if (action_layout(frame) is None or capture_overlay(frame) is not None
            or is_modal_top_bar_dimmed(frame) or is_race_hud_alive(frame).alive
            or provider.needs_full_scan(frame) or modal_close_evidence(frame).candidate):
        return ()
    return provider.rois_for("rewards", frame)


def read_only_result(seen: Sighting) -> Sighting | None:
    """A candidate must have positive receipt evidence and cannot authorize input."""
    if (seen.spec is None or seen.spec.modal or seen.spec.hazard or seen.read.provisional
            or seen.risk.level != Risk.CLEAR or seen.raw.level != Risk.CLEAR):
        return None
    proceed = seen.read.controls.get("继续")
    if proceed is None or proceed.label != "继续":
        return None
    if seen.page == "rewards":
        amount = seen.facts.get("coins_earned")
        if type(amount) is not int or amount <= 0:
            return None
    elif seen.page in ("standings", "solo_result"):
        if not seen.facts.get("race_time"):
            return None
    else:
        return None
    return replace(seen, read=replace(seen.read, controls={}, provisional=True))
