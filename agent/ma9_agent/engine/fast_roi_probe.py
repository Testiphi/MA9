"""Plan one bounded, guarded OCR pass over likely pages after a transition."""
from __future__ import annotations

from typing import Any

from ..popup_vision import is_modal_top_bar_dimmed, modal_close_evidence
from ..screen_risk import PRICE_OR_CONFIRMATION
from ..viewport import action_layout, capture_overlay
from .evidence import Risk, Sighting
from .menu_evidence import modal_token_price
from .page_rois import PageRoiProvider, Rect, roi_union_pixels

MAX_PROBE_PIXEL_RATIO = 0.48
_DIMMED_PROBE_PAGES = frozenset({"triple_offer", "offer"})


def retry_full_on_miss(page: str, frame: Any) -> bool:
    """A missed phone card or series caption must not break consecutive page proofs."""
    if page not in ("hub", "series"):
        return False
    layout = action_layout(frame)
    return bool(layout and layout.is_ultrawide)


def probe_has_prompt(seen: Sighting) -> bool:
    """A confirmation or token amount can grade below OFFER even on a paid dialog."""
    if seen.raw.level < Risk.ASK:
        return False
    if any(PRICE_OR_CONFIRMATION.search(word) for word in seen.raw.words):
        return True
    return modal_token_price(seen.obs)


def _outer_rects(groups: tuple[tuple[Rect, ...], ...]) -> tuple[Rect, ...]:
    unique = tuple(dict.fromkeys(rect for group in groups for rect in group))
    return tuple(
        rect for rect in unique
        if not any(other != rect and other[0] <= rect[0] and other[1] <= rect[1]
                   and other[2] >= rect[2] and other[3] >= rect[3] for other in unique)
    )


def visible_probe_pages(pages: tuple[str, ...], frame: Any, provider: PageRoiProvider) -> tuple[str, ...]:
    """Check the current pixels again even when the preceding probe gave us a page hint."""
    # action_layout also verifies a three-channel uint8 capture and its actual canvas size.
    if (action_layout(frame) is None or capture_overlay(frame) is not None
            or provider.needs_full_scan(frame) or modal_close_evidence(frame, bgr=True).point is not None):
        return ()
    dimmed = is_modal_top_bar_dimmed(frame, bgr=True)
    return tuple(p for p in dict.fromkeys(pages)
                 if (not dimmed or p in _DIMMED_PROBE_PAGES) and provider.has_page(p))


def probe_plan_for(
    pages: tuple[str, ...], frame: Any, provider: PageRoiProvider,
) -> tuple[tuple[str, ...], tuple[Rect, ...]]:
    """Keep whole page plans, including modal guards. Drop lower priorities before any crop."""
    allowed = visible_probe_pages(pages, frame, provider)
    if not allowed:
        return (), ()
    plans = {page: rects for page in allowed if (rects := provider.rois_for(page, frame))}
    h, w = frame.shape[:2]
    while plans:
        rects = _outer_rects(tuple(plans.values()))
        ratio = roi_union_pixels(rects, frame.shape) / (h * w)
        if ratio <= MAX_PROBE_PIXEL_RATIO or (len(plans) == 1 and ratio < 0.65):
            return tuple(plans), rects
        plans.popitem()
    return (), ()
