"""Plan one bounded, guarded OCR pass over likely pages after a transition."""
from __future__ import annotations

from typing import Any

from ..popup_vision import modal_close_evidence
from ..screen_risk import PRICE_OR_CONFIRMATION
from ..viewport import action_layout, capture_overlay
from .evidence import Risk, Sighting
from .menu_evidence import modal_token_price
from .page_rois import PageRoiProvider, Rect, roi_union_pixels
from .result_candidates import RESULT_PAGES, complete_result_probe

MAX_PROBE_PIXEL_RATIO = 0.48
GUARDED_HINTS = frozenset({"loot_hub", "reveal", "receipt", "shop_packs", "pass_rewards", "club_hub", "duel_lobby"})


def retry_full_on_miss(page: str, frame: Any) -> bool:
    """A missed phone card or series caption must not break consecutive page proofs."""
    if page not in ("hub", "series"):
        return False
    layout = action_layout(frame)
    return bool(layout and layout.is_ultrawide)


def probe_has_prompt(seen: Sighting) -> bool:
    """Reject incomplete settlement evidence and prompts that may grade below OFFER."""
    if seen.page in RESULT_PAGES and not complete_result_probe(seen):
        return True
    if seen.raw.level < Risk.ASK:
        return False
    if any(PRICE_OR_CONFIRMATION.search(word) for word in seen.raw.words):
        # Only the passive trade caption at the left of the loot shelf may persist.
        if seen.page != "loot_hub" or set(seen.raw.words) != {"兑换"}:
            return True
        layout = action_layout(seen.obs.frame)
        hits = [w for w in seen.obs.evidence.words if "兑换" in w.text]
        if not layout or len(hits) != 1 or not (.15 < hits[0].x / layout.canvas_width < .21
                                                and .75 < hits[0].y / layout.canvas_height < .82):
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
    layout = action_layout(frame)
    if layout is None or provider.needs_full_scan(frame):
        return ()
    close = modal_close_evidence(frame, bgr=True)
    if close.point is not None or (close.candidate and close.artwork_center is None):
        return ()
    # A result-only pass before Continue needs no card-reveal footer. A miss still
    # gets a full read of this capture, with the normal modal and purchase guards.
    result_only = ("rewards" in pages and "triple_offer" in pages
                   and "standings" not in pages and RESULT_PAGES.issuperset(pages))
    if "loot_hub" in pages or (RESULT_PAGES.intersection(pages) and not result_only):
        pages = (*pages, "reveal", "receipt")
    allowed = tuple(p for p in dict.fromkeys(pages) if provider.has_page(p))
    # read_roi_batch masks the overlap only. The recognizer still has to find its
    # exact control and the gateway rejects a covered tap on this same capture.
    if cover := capture_overlay(frame):
        l, t, r, b = cover
        if not (0 <= l < r <= layout.canvas_width and 0 <= t < b <= layout.canvas_height):
            return ()
    return allowed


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
