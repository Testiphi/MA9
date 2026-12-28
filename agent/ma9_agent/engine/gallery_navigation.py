"""Check the actual swipe lane and dialog geometry. A swipe never grants a tap."""
from dataclasses import dataclass

import cv2
import numpy as np

from ..viewport import action_layout, capture_overlay, layout_of_frame
from .canvas_gestures import correction, horizontal_drag, horizontal_shift, settled_frame, swipe_canvas, swipe_veto


def can_scroll_gallery(seen, read_line=None) -> bool:
    """A long drag on a known gallery does not select or buy a card."""
    return (seen.page == "daily_gallery" and not seen.facts.get("guide")
            and swipe_veto(seen) is None)


def _gallery_strip(frame: np.ndarray) -> np.ndarray | None:
    if frame is None or not hasattr(frame, "shape") or frame.ndim != 3:
        return None
    layout = layout_of_frame(frame)
    x0, y0, x1, y1 = layout.bounds_ltrb_to_canvas((100, 532, 1180, 619), "stretch", v_anchor="bottom")
    patch = frame[max(0, y0):min(frame.shape[0], y1), max(0, x0):min(frame.shape[1], x1)]
    return patch.copy() if patch.size else None


def _risk_band(seen) -> str:
    """Coarse placement of matched cues only. No text, amounts, or coordinates leave the device."""
    frame = seen.obs.frame
    if frame is None or not hasattr(frame, "shape") or not seen.risk.words:
        return "unlocated"
    layout = layout_of_frame(frame)
    bands = set()
    for row in seen.obs.rows:
        box = row.get("box") or ()
        if len(box) != 4 or not any(word and word in str(row.get("text", "")) for word in seen.risk.words):
            continue
        y = box[1] + box[3] / 2
        if y < layout.y_to_canvas(140, "top"):
            bands.add("header")
        elif y < layout.y_to_canvas(455, "bottom"):
            bands.add("description")
        elif y < layout.y_to_canvas(525, "bottom"):
            bands.add("tile_timer")
        else:
            bands.add("tile_body")
    return next(iter(bands)) if len(bands) == 1 else ("multiple" if bands else "unlocated")


@dataclass
class GallerySweep:
    direction: int = -1
    edges: int = 0
    blocked: str = ""

    def scroll(self, host, seen, duration_ms: int, *, stop_at=None) -> bool:
        self.blocked = ""
        for attempt in range(3):
            veto = swipe_veto(seen)
            if veto in ("session", "payment", "overlay"):
                self.blocked = "gallery_risk"
                host.journal("gallery_blocked", page=seen.page, risk=seen.risk.level.name,
                             risk_band=_risk_band(seen), reason=self.blocked)
                return False
            if seen.page == "daily_gallery":
                if veto == "layout":
                    self.blocked = "gallery_left"
                    return False
                break
            if attempt == 2 or seen.page not in (None, "menu"):
                self.blocked = "gallery_left"
                return False
            host.clock.sleep(.35)
            seen = host.gateway.look(force_full=True)
            if seen.page == "daily_gallery" and ("blue_tokens" in seen.facts or "coins" in seen.facts):
                host.gateway.purse.read(seen.facts)
        if seen.facts.get("guide") or (stop_at and stop_at(seen)):
            return True  # Hand the control back to the chart for independent confirmation.
        frame = seen.obs.frame
        layout = action_layout(frame)
        left = layout.point_to_canvas((280, 585), "center", v_anchor="bottom")
        right = layout.point_to_canvas((1000, 585), "center", v_anchor="bottom")
        start, end = (right, left) if self.direction > 0 else (left, right)
        drag = horizontal_drag(frame, start, end, duration_ms, gallery=True)
        if not drag:
            # Only an actual obstruction can exhaust the usable swipe lanes.
            self.blocked = "gallery_uncertain"
            host.journal("gallery_blocked", page=seen.page, risk=seen.risk.level.name,
                         risk_band=_risk_band(seen), reason=self.blocked)
            return False
        before = _gallery_strip(frame)
        p1, p2, duration_ms = drag
        for turn in range(2):
            try:
                ok = swipe_canvas(host, p1, p2, duration_ms)
            finally:
                host.gateway.foreign_input()
            host.journal("gallery_swipe", start=p1, end=p2, sent=ok)
            if not ok:
                self.blocked = "gallery_input_unconfirmed"
                return False
            frame = settled_frame(host.observer, host.clock, _gallery_strip, threshold=2.2)
            if frame is None or action_layout(frame) != layout:
                return True
            after = _gallery_strip(frame)
            if turn or capture_overlay(frame) != capture_overlay(seen.obs.frame):
                break
            shift = horizontal_shift(before, after, p1[0] - p2[0])
            trim = correction(frame, p1, p2, shift)
            if not trim:
                break
            check = host.gateway.look(force_full=True)
            # Found the card during correction? Stop moving. The next chart visit rechecks it.
            if ((stop_at and stop_at(check)) or not check.complete or check.obs.ocr_reused
                    or check.obs.reused_from is not None or check.read.provisional
                    or not can_scroll_gallery(check) or action_layout(check.obs.frame) != layout
                    or capture_overlay(check.obs.frame) != capture_overlay(frame)):
                return True
            current = _gallery_strip(check.obs.frame)
            if current is None or current.shape != after.shape or cv2.absdiff(current, after).mean() >= 2.2:
                return True
            p1, p2, duration_ms = trim
        host.observer.invalidate_cache()
        if before is not None and after is not None and before.shape == after.shape:
            if float(cv2.absdiff(before, after).mean()) < 2.2:
                self.direction *= -1
                self.edges += 1
                if self.edges >= 2:
                    self.edges = 0
                    return False
        return True
