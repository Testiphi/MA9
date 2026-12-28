"""Conservative, read-only fast path for a clear post-race result."""
from __future__ import annotations

from dataclasses import replace

from ..popup_vision import is_modal_top_bar_dimmed, modal_close_evidence
from ..td_hud_reader import is_race_hud_alive
from ..viewport import action_layout, capture_overlay
from .evidence import Risk, Sighting
from .menu_evidence import _two_buttons, modal_token_price, navigation_modal
from .page_rois import PageRoiProvider, Rect, _RESULT_HDR_ROI
from .solo_finish import clock_mark

RESULT_PAGES = frozenset({"solo_result", "standings", "rewards", "triple_offer", "offer"})


def _own_time_banner(seen: Sighting) -> bool:
    """A solitary '隐藏' in the lower stats slot can mask the solo player's upper timer."""
    if seen.page != "solo_result" or not (layout := action_layout(seen.obs.frame)):
        return False
    area = _RESULT_HDR_ROI.project(layout, seen.obs.frame.shape)
    if not area or "获胜者" in seen.obs.text:
        return False
    words = tuple(seen.obs.evidence.region(area, .89))
    # Overlapping hub crops may add clipped fragments such as '你的用时00:'.
    labels = [word for word in words if word.text == "你的用时"
              or (word.text.startswith("你的用时") and clock_mark(word.text.removeprefix("你的用时").lstrip(":：")))]
    if len(labels) != 1 or not any(word.text == "比赛结果" and word.y < labels[0].y for word in words):
        return False
    label = labels[0]
    times = [word for word in words if clock_mark(word.text)]
    suffix = label.text.removeprefix("你的用时").lstrip(":：")
    if suffix:
        return not times and bool(clock_mark(suffix))
    return (len(times) == 1 and times[0].x > label.x
            and abs(times[0].y - label.y) < min(label.height, times[0].height) / 2)


def pending_transition(seen: Sighting, pages: tuple[str, ...]) -> Sighting | None:
    """One read-only wait for an embedded ad to finish animating after the reward tap."""
    if (seen.page != "triple_offer" or "rewards" in pages or "offer" not in pages
            or seen.read.controls or seen.read.provisional or seen.read.prefer_full_ocr
            or seen.raw.words != ("广告",) or "观看广告" not in seen.obs.text
            or not seen.facts.get("explicit_ad_overlay") or not seen.facts.get("fading")):
        return None
    amount = seen.facts.get("coins_earned")
    layout = action_layout(seen.obs.frame)
    if (not layout or not layout.is_ultrawide or type(amount) is not int or amount <= 0
            or seen.facts.get("triple_coins") != 3 * amount or not clock_mark(seen.facts.get("race_time"))
            or modal_token_price(seen.obs) or _two_buttons(seen.obs.frame, layout)):
        return None
    return replace(seen, read=replace(seen.read, provisional=True, facts={"fading": True}))


def clear_probe_regions(frame, layout, rects: tuple[Rect, ...]) -> bool:
    """The visible overlay must miss this capture's actual OCR and modal guard regions."""
    cover = capture_overlay(frame)
    if cover is None:
        return True
    left, top, right, bottom = cover
    height, width = frame.shape[:2]
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        return False
    # Keep the modal detector's brightness samples and pink X search area visible too.
    if any(left <= layout.x_to_canvas(x, anchor) < right and top <= 29 < bottom
           for x, anchor in ((38, "left"), (144, "left"), (624, "center"), (1249, "right"))):
        return False
    close = (layout.x_to_canvas(806, "center"), 73, layout.x_to_canvas(1260, "right"),
             layout.y_to_canvas(334, "center"))
    return all(right <= l or left >= r or bottom <= t or top >= b for l, t, r, b in (*rects, close))


def complete_result_probe(seen: Sighting) -> bool:
    """A crop may skip full OCR only with a result and a visible matching exit on this capture."""
    from .weekend_pages import _is_white_or_lime_cta

    if (not seen.complete or seen.obs.ocr_reused or seen.obs.reused_from is not None
            or action_layout(seen.obs.frame) is None
            or seen.spec is None or seen.spec.hazard or seen.spec.modal):
        return False
    if seen.page in ("triple_offer", "offer"):
        button = seen.read.controls.get("错失机会")
        if (not button or button.label != "错失机会" or seen.facts.get("fading")
                or any(word != "广告" for word in seen.raw.words)):
            return False
    else:
        if read_only_result(seen) is None:
            return False
        if seen.page == "solo_result":
            if _two_buttons(seen.obs.frame, action_layout(seen.obs.frame)):
                return False
            if is_modal_top_bar_dimmed(seen.obs.frame) and (not _own_time_banner(seen) or seen.obs.once(navigation_modal)):
                return False
        button = seen.read.controls["继续"]
    return _is_white_or_lime_cta(seen.obs.frame, button.point)


def result_regions(frame, provider: PageRoiProvider) -> tuple[Rect, ...]:
    """Use the existing result ROIs only when no visible obstruction is present."""
    layout = action_layout(frame)
    if (layout is None
            or is_modal_top_bar_dimmed(frame) or is_race_hud_alive(frame).alive
            or provider.needs_full_scan(frame) or modal_close_evidence(frame).candidate):
        return ()
    rects = provider.rois_for("rewards", frame)
    return rects if clear_probe_regions(frame, layout, rects) else ()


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
        if not seen.facts.get("race_time") and not _own_time_banner(seen):
            return None
    else:
        return None
    return replace(seen, read=replace(seen.read, controls={}, provisional=True))
