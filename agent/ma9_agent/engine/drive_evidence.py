"""Comparable route receipts for loot and ticketed races. No input or booking authority."""
from __future__ import annotations

from typing import Any

from ..td_race_adapter import compute_strategy_fingerprint


def record_event_route(journal, doc, source):
    if doc is None:
        journal("route_unavailable", reason="strategy_not_found" if source == "loading_ocr" else source)
        return
    journal("route_bound", event_id=doc.get("event_id"), track=doc.get("track"), status=doc.get("status"),
            kind="strategy", actions=len(doc.get("actions") or ()),
            strategy_sha256_12=compute_strategy_fingerprint(doc))


def drive_evidence(done: Any) -> dict:
    counts = dict(getattr(done, "touch_counts", {}))
    failures = sum(1 for item in getattr(done, "action_exceptions", ())
                   if len(item) > 1 and item[1] == "a11y_input_error")
    failures += counts.get("route_swipe_failed", 0) + counts.get("release_failed", 0)
    return dict(progress=done.accepted_progress, fired=getattr(done, "fired_actions", 0),
                planned=getattr(done, "planned_actions", 0), missed=getattr(done, "missed_actions", 0),
                strategy_sha256_12=getattr(done, "strategy_sha256_12", None), touch_counts=counts,
                input_failures=failures, takeover=getattr(done, "fallback_takeover_triggered", None))
