"""Recheck only a clipped countdown for a scroll. Keep the original risk for taps."""
from ..daily_event_screen import clipped_day_strip
from .evidence import Risk, assess_risk


def can_scroll_gallery(seen, read_line) -> bool:
    if seen.page != "daily_gallery":
        return False
    if seen.risk.level <= Risk.GLYPH:
        return True
    if (seen.risk.level != Risk.OFFER or seen.facts.get("nav_node") != "daily.gallery"
            or not callable(read_line) or seen.obs.frame is None):
        return False
    frame, rows = seen.obs.frame, seen.obs.rows
    proof = clipped_day_strip(frame, rows, read_line, scroll_only=True)
    return bool(proof and assess_risk(rows, frame, explained=(proof[0],)).level <= Risk.GLYPH)
