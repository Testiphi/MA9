"""Check the actual swipe lane and dialog geometry. A swipe never grants a tap."""
from dataclasses import dataclass

import cv2
import numpy as np

from ..screen_risk import CRITICAL, dialog_conflict, event_menu_warning
from ..viewport import layout_of_frame
from .canvas_gestures import correction, horizontal_shift, settled_frame, swipe_canvas
from ..daily_event_screen import clipped_day_strip
from .evidence import Risk, assess_risk
from .gallery_ticket import reviewed_scroll


def can_scroll_gallery(seen, read_line) -> bool:
    if seen.page != "daily_gallery" or seen.facts.get("guide"):
        return False
    from ..popup_vision import is_modal_top_bar_dimmed
    from ..viewport import action_layout, capture_overlay
    from .evidence import purchase_visual
    from .menu_evidence import _two_buttons

    frame = seen.obs.frame
    layout = action_layout(frame) if frame is not None else None
    if (not layout or purchase_visual(frame) or _two_buttons(frame, layout) or CRITICAL.search(seen.obs.text)
            or getattr(getattr(seen, "spec", None), "modal", False) or getattr(getattr(seen, "spec", None), "hazard", False)):
        return False
    cover = capture_overlay(frame)
    x0, y = layout.point_to_canvas((280, 585), "center", v_anchor="bottom")
    x1, _ = layout.point_to_canvas((1000, 585), "center", v_anchor="bottom")
    if cover and cover[0] < x1+26 and cover[2] > x0-26 and cover[1] < y+26 and cover[3] > y-26:
        return False
    if seen.risk.level <= Risk.OFFER and not is_modal_top_bar_dimmed(frame, bgr=True):
        return True
    if event_menu_warning(frame, seen.obs.rows) or dialog_conflict(seen.obs.rows, frame):
        return False
    if (seen.risk.level != Risk.OFFER or seen.facts.get("nav_node") != "daily.gallery"
            or not callable(read_line) or seen.obs.frame is None):
        return False
    frame, rows = seen.obs.frame, seen.obs.rows
    proof = clipped_day_strip(frame, rows, read_line, scroll_only=True)
    return bool(proof and assess_risk(rows, frame, explained=(proof[0],)).level <= Risk.GLYPH)


def _gallery_strip(frame: np.ndarray) -> np.ndarray | None:
    if frame is None or not hasattr(frame, "shape") or frame.ndim != 3:
        return None
    layout = layout_of_frame(frame)
    x0, y0, x1, y1 = layout.bounds_ltrb_to_canvas((100, 532, 1180, 619), "stretch", v_anchor="bottom")
    patch = frame[max(0, y0):min(frame.shape[0], y1), max(0, x0):min(frame.shape[1], x1)]
    return patch.copy() if patch.size else None


def _price_regions(seen) -> list[dict]:
    """Locate the reason for a blocked swipe without writing OCR text, an amount or pixels."""
    regions = []
    for row in getattr(seen.obs, "rows", ()):
        value = str(row.get("text", ""))
        box = row.get("box", ())
        if len(box) == 4 and any(s in value for s in ("¥", "￥", "$", "£", "€", "元", "円")):
            regions.append(dict(box=list(map(int, box)), digits=sum(c.isdigit() for c in value),
                                length=len(value), score=round(float(row.get("confidence", 0)), 3)))
    return regions[:6]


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

    def scroll(self, host, seen, duration_ms: int) -> bool:
        self.blocked = ""
        for attempt in range(3):
            spec = getattr(seen, "spec", None)
            if (seen.risk.level >= Risk.DIALOG or (spec and (spec.hazard or spec.modal))
                    or (seen.obs.frame is not None and CRITICAL.search(seen.obs.text))):
                self.blocked = "gallery_risk"
                return False
            if seen.page == "daily_gallery":
                break
            if attempt == 2 or seen.page not in (None, "menu"):
                self.blocked = "gallery_left"
                return False
            host.clock.sleep(.35)
            seen = host.gateway.look(force_full=True)
            if seen.page == "daily_gallery" and ("blue_tokens" in seen.facts or "coins" in seen.facts):
                host.gateway.purse.read(seen.facts)
        clear = can_scroll_gallery(seen, getattr(host, "read_line", None))
        reviewed = None if clear else reviewed_scroll(host, seen)
        if not clear and reviewed is None:
            self.blocked = "gallery_risk" if seen.risk.level > Risk.GLYPH else "gallery_uncertain"
            host.journal("gallery_blocked", page=seen.page, risk=seen.risk.level.name,
                         regions=_price_regions(seen), risk_band=_risk_band(seen), reason=self.blocked)
            return False
        if reviewed is not None:
            seen = reviewed
            host.journal("gallery_intro_review" if "购买" in seen.risk.words else "gallery_ticket_review", confirmed=True)
        before = _gallery_strip(seen.obs.frame)
        layout = layout_of_frame(seen.obs.frame)
        left = layout.point_to_canvas((280, 585), "center", v_anchor="bottom")
        right = layout.point_to_canvas((1000, 585), "center", v_anchor="bottom")
        p1, p2 = (right, left) if self.direction > 0 else (left, right)
        for turn in range(2):
            ok = swipe_canvas(host, p1, p2, duration_ms)
            host.journal("gallery_swipe", start=p1, end=p2, sent=ok, timer_check=seen.risk.level > Risk.GLYPH)
            host.gateway.foreign_input()
            if not ok:
                self.blocked = "gallery_input_unconfirmed"
                return False
            frame = settled_frame(host.observer, host.clock, _gallery_strip, threshold=2.2)
            if frame is None:
                return True  # No settled screen to authorize a correction or declare an edge.
            after = _gallery_strip(frame)
            shift = horizontal_shift(before, after, p1[0] - p2[0])
            trim = correction(frame, p1, p2, shift)
            if turn or not trim:
                break
            check = host.gateway.look(force_full=True)
            if (not check.complete or check.obs.ocr_reused or check.read.provisional
                    or not can_scroll_gallery(check, getattr(host, "read_line", None))):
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
