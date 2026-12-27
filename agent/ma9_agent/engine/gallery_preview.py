"""Preview a separate unselected event card while a trial description remains on screen."""
from __future__ import annotations

from .. import daily_event_screen as screen
from ..device_port import capture_page
from ..screen_evidence import compact, confidence, only
from ..viewport import action_layout, capture_overlay
from .evidence import Control, PageCatalog, PageRead, PageSpec, Risk
from .gallery_ticket import _TIME, _trial_intro_proof
from .gallery_semantics import carousel_slots, safe_card_body
from .gateway import Effect, Gateway, Verdict
from .observer import Observer
from .recovery import Fault, FaultError


def _tile(obs, directory, visited):
    """An unselected timed card with an independently matched free-trial ribbon."""
    layout = action_layout(obs.frame)
    if not layout:
        return None
    y = round(layout.y_to_canvas(575, "bottom"))
    ribbon_y = round(layout.y_to_canvas(503, "bottom"))
    for x, artwork, tile in screen.gallery_choices(obs.frame, directory, "hunt", visited, rows=obs.rows):
        if not artwork or x < 100 or x > obs.frame.shape[1] - 100:
            continue
        bounds = x-96, ribbon_y-27, x+64, ribbon_y+34
        if overlay := capture_overlay(obs.frame):
            l, t, r, b = overlay
            if l < x+96 and r > x-96 and t < y+45 and b > ribbon_y-68:
                continue
        peak = screen.template_peak(obs.frame, directory, "trial", bounds, smooth=True,
                                    fixed_centers=True, unique_above=.93)
        if not peak or peak.score < .93 or abs(peak.center[0]-x) > 37:
            continue
        labels = screen.region(obs.rows, bounds, .90)
        if (len(labels) != 1 or labels[0][2] != "免费尝试!" or abs(peak.center[1]-labels[0][0]) > 5
                or not 23 <= peak.center[0]-labels[0][1] <= 60):
            continue
        timers = [r for r in obs.rows if len(r.get("box") or ()) == 4 and confidence(r) >= .9
                  and _TIME.fullmatch(compact(r.get("text")))]
        timer = only(r for r in timers if abs(r["box"][0]+r["box"][2]/2-x) < 45
                     and 16 < peak.center[1]-r["box"][1]-r["box"][3]/2 < 50)
        if timer:
            return int(x), y, tile, compact(timer["text"])
    return None


def _proof(host, seen, directory, visited):
    if (seen.page != "daily_gallery" or seen.risk.level != Risk.OFFER or seen.spec is None
            or seen.spec.modal or seen.spec.hazard or seen.read.provisional):
        return None
    target = _tile(seen.obs, directory, visited)
    if not target:
        return None
    x, y, tile, timer = target
    intro = _trial_intro_proof(host, seen, body_x=x)
    if not intro:
        return None
    return (x, y), tile, timer, intro


def _loot_proof(host, seen, visited):
    """For loot, prove a different timed body, never the trial's own CTA or a swipe lane."""
    import cv2
    from .gallery_ticket import _clear_lane

    if (seen.page != "daily_gallery" or not seen.spec or seen.spec.hazard or seen.spec.modal
            or seen.read.provisional or seen.risk.level != Risk.OFFER
            or sorted(seen.risk.words) != ["蓝币", "购买"]):
        return None
    obs = seen.obs
    layout = action_layout(obs.frame)
    if not layout:
        return None
    centers = tuple(screen.timed_centers(obs.frame))
    if len(centers) < 3:
        return None
    for x, y in carousel_slots(obs):
        if (not any(abs(x-c) < 10 for c in centers) or not safe_card_body(obs, (x, y))
                or not _clear_lane(obs, layout, body_x=x)):
            continue
        timer = only(w for w in obs.evidence.words if w.score >= .90 and _TIME.fullmatch(w.text)
                     and abs(w.x-x) < 45 and 56 <= y-w.y <= 158)
        if not timer:
            continue
        tile = obs.frame[y-34:y+34, x-50:x+50]
        if (tile.shape[:2] != (68, 100) or float(tile.std()) < 16
                or any(old.shape == tile.shape and cv2.absdiff(old, tile).mean() < 12 for old in visited)):
            continue
        intro = _trial_intro_proof(host, seen, body_x=x)
        if intro:
            return (x, y), tile.copy(), timer.text, intro
    host.journal("stage_result", stage="control", page="daily_gallery", method="visual",
                 cause="trial_no_body", confirmed=False)
    return None


def preview_loot_from_trial(host, initial, visited):
    if len(visited) >= 3:
        return False
    return _preview(host, initial, visited, lambda seen: _loot_proof(host, seen, visited))


def preview_from_trial(port, initial):
    """Only a new card's art can be selected. No enter, claim, refill or start control exists here."""
    if (port.mode_key not in ("daily.hunt", "daily.hunt_native", "daily.condition")
            or not port._ev_dir or initial.risk.level != Risk.OFFER
            or sorted(initial.risk.words) != ["蓝币", "购买"]):
        return False
    return _preview(port.host, initial, port._inspected_tiles,
                    lambda seen: _proof(port.host, seen, port._ev_dir, port._inspected_tiles))


def _preview(host, initial, visited, inspect):
    import cv2

    first = inspect(initial)
    if not first:
        return False
    point, tile, timer, intro = first

    def read(obs):
        fresh = host.catalog.read(obs)
        candidate = inspect(fresh)
        if not candidate or action_layout(obs.frame) != action_layout(initial.obs.frame):
            return None
        pt, art, stamp, proof = candidate
        if (stamp != timer or proof[:2] != intro[:2] or len(proof[2]) != len(intro[2])
                or any(abs(a-b) > 4 for a, b in zip(proof[2], intro[2]))
                or max(abs(a-b) for a, b in zip(point, pt)) > 3
                or art.shape != tile.shape or cv2.absdiff(art, tile).mean() >= 6):
            host.journal("stage_result", stage="control", page="daily_gallery",
                         cause="trial_changed", confirmed=False)
            return None
        explained = tuple(r for r in obs.rows if "蓝币" in r.get("text", "") or "购买" in r.get("text", ""))
        if len(explained) != 2:
            return None
        return PageRead((point, timer, intro[:2]), fresh.facts,
                        {"卡片预览": Control("卡片预览", pt, (80, 60), navigates=True)}, explained)

    catalog = PageCatalog((PageSpec("trial_card_preview", read),))
    observer = Observer(lambda: capture_page(host.capture, None), host.read, catalog, host.clock, host.stopping)
    gate = Gateway(observer, host.tap, None, journal=host.journal)
    for _ in range(2):
        host.clock.sleep(.24)
        fresh = gate.look(force_full=True)
        if fresh.page != "trial_card_preview" or fresh.risk.level != Risk.CLEAR:
            return False
    if gate.tracker.streak < 2:
        return False
    host.gateway.purse.check(intro[0])
    try:
        sent = gate.press("卡片预览", Effect.OPEN)
    finally:
        host.gateway.foreign_input()
    if sent.verdict is not Verdict.SENT:
        raise FaultError(Fault.HOST, "gallery_preview_unconfirmed")
    visited.append(tile.copy())
    host.clock.sleep(1.1)
    return True
