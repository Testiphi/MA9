"""Read the ordered Car Hunt reward strip, then return to its verified left edge.

Only horizontal drags inside a clear part of a complete objective card are allowed.
No card or control coordinates from the resulting board authorize a later tap.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ..screen_evidence import compact
from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND, dialog_conflict, event_menu_warning
from ..viewport import action_layout, capture_overlay
from .evidence import Risk, Tracker, assess_risk
from .gallery_ticket import _stable_gallery

if TYPE_CHECKING:
    from .daily_event_host import DailyEventHost
    from .hunt_objectives import HuntObjective, HuntView

_MAX_STEPS = 12
_MAX_DRAGS = 30


class _Incomplete(Exception):
    """No further input is allowed on an uncertain board."""


def _recover_progress(obs, card, layout, read_line):
    """Verify a fraction merged with the rotating arrow on a complete green badge."""
    from .hunt_objectives import _green_counter, _progress_words
    from .hunt_objectives_geometry import Panel, progress_tone

    if (card.done is not None or card.total is not None or card.locked or not callable(read_line)
            or card.reward not in ("blueprint", "key") or card.kind in ("other", "unknown")):
        return card
    x, y, w, h = card.box
    if x < layout.active_left or x+w > layout.active_right:
        return card
    panel = Panel(x, y, x+w, y+h)
    if progress_tone(obs.frame, panel) != "green":
        return card
    field = panel.rect(.34, .617, .66, .757)
    overlay = capture_overlay(obs.frame)
    l, t, r, b = field
    if overlay and overlay[0] < r and overlay[2] > l and overlay[1] < b and overlay[3] > t:
        return card
    words = _progress_words(obs.evidence, panel)
    if len(words) != 1:
        return card
    word = words[0]
    match = re.fullmatch(r"([^\W\d_])([0-9]{1,3}/[0-9]{1,3})", word.text)
    if (not match or word.text[0].isnumeric() or word.text[0] in "元币价购付充券" or word.x-word.width/2 > x+.43*w
            or SPEND.search(word.text.upper()) or PRICE_OR_CONFIRMATION.search(word.text)):
        return card
    # Both icon-free crops must independently reproduce every visible digit.
    pair = _green_counter(obs.frame, (), panel, read_line)
    if not pair or not 0 <= pair[0] < pair[1] <= 50 or match[2] != f"{pair[0]}/{pair[1]}":
        return card
    return replace(card, done=pair[0], total=pair[1], met=False)


def _read_view(port, title, obs):
    from .hunt_objectives import read_hunt_objectives

    view = read_hunt_objectives(obs.frame, obs.rows, port._vehicles, expected_title=title,
                                read_line=port.host.read_line, read_part=port.host.read_part)
    if not view:
        return None
    layout = action_layout(obs.frame)
    return replace(view, cards=tuple(_recover_progress(obs, c, layout, port.host.read_line) for c in view.cards))


def _strip_edges(seen, view, layout):
    """A game-inset strip may end at the HUD gutters even on a capture with no cutout."""
    from .hunt_objectives_geometry import locate_panels

    if not layout.is_ultrawide or (view.left_edge and view.right_edge):
        return view
    controls = seen.read.controls
    if "返回" not in controls or "主页" not in controls:
        return view
    left, y = controls["返回"].point
    right, top = controls["主页"].point
    if (not 0 < left-layout.active_left < .10*layout.active_width
            or not 0 < layout.active_right-right < .10*layout.active_width
            or max(y, top) > .14*layout.canvas_height or abs(top-y) > .04*layout.canvas_height):
        return view
    hud = replace(layout, safe_inset_left=left, safe_inset_right=layout.canvas_width-right)
    # Reuse both border tests and the adjacent sliver veto. Never change input coordinates.
    panels, start, end = locate_panels(seen.obs.frame, hud)
    if tuple((p.left, p.top, p.width, p.height) for p in panels) != tuple(c.box for c in view.cards):
        return view
    return replace(view, left_edge=view.left_edge or start, right_edge=view.right_edge or end)


def _strip_sighting(seen, view):
    """Compare the verified whole cards, independent of the hub OCR crop."""
    key = seen.read.identity
    if (len(key) >= 3 and key[0] == "hunt_hub" and "hunt_badges" in seen.facts
            and key[2] == tuple(sorted(seen.facts["hunt_badges"].items()))):
        identity = (*key[:2], _keys(view.cards), *key[3:], seen.facts.get("ticket_cost"))
        return replace(seen, read=replace(seen.read, identity=identity))
    return seen


def _identity(card):
    """Coordinates move. Progress cannot change during a read-only scan."""
    if (card.locked is True and card.kind == "car_timed" and card.car and card.target_ms
            and card.reward in ("key", "unknown")):
        # A gated prize scrolls its own label behind the edge of the card.
        # The red lock, exact car and target must match. It is never a goal.
        return ("locked", card.kind, card.car, card.target_ms)
    label = compact(card.label) if card.kind in ("other", "unknown") else ""
    return (card.reward, card.kind, card.car, card.target_ms, card.amount, card.total, card.locked,
            card.done, card.met, label)


def _keys(cards):
    return tuple(_identity(card) for card in cards)


def _check_view(view, title, layout):
    if (not view or view.title != title or view.pass_locked is not False or not view.cards
            or type(view.left_edge) is not bool or type(view.right_edge) is not bool):
        raise _Incomplete("unverified_objectives")
    last = None
    for card in view.cards:
        box = card.box
        if len(box) != 4 or any(type(n) is not int for n in box):
            raise _Incomplete("invalid_card")
        x, y, w, h = box
        if (w < .22*layout.canvas_height or not w <= h <= 1.35*w or abs(card.cx-x-w/2) > 2
                or x < layout.active_left or x+w > layout.active_right
                or y < layout.canvas_height*.26 or y+h > layout.canvas_height*.90):
            raise _Incomplete("invalid_geometry")
        if last:
            a, b, cw, ch = last.box
            if (not .01*w <= x-a-cw <= .46*w or abs(w-cw) > .05*w or abs(y-b) > .025*h
                    or abs(y+h-b-ch) > .025*h):
                raise _Incomplete("missing_card")
        last = card


def _stable(old, fresh):
    if old.left_edge != fresh.left_edge or old.right_edge != fresh.right_edge or _keys(old.cards) != _keys(fresh.cards):
        return False
    return all(max(abs(a-b) for a, b in zip(before.box, after.box)) <= 3
               for before, after in zip(old.cards, fresh.cards))


def _still_visible(card, shift, layout):
    x, _, w, _ = card.box
    # A complete card safely inside the next viewport cannot simply disappear.
    margin = max(.04*w, .025*layout.canvas_height)
    return layout.active_left + margin <= x+shift and x+w+shift <= layout.active_right - .04*w


def _overlap(before, after, direction, layout):
    """Return the sole ordered suffix/prefix match that also explains the measured motion."""
    if _stable(before, after):
        raise _Incomplete("strip_did_not_move")
    old, new = before.cards[::direction], after.cards[::direction]
    width = old[0].box[2]
    matches = []
    for count in range(1, min(len(old), len(new))+1):
        prior, current = old[-count:], new[:count]
        if _keys(prior) != _keys(current) or all(c.locked or c.kind == "unknown" for c in prior):
            continue
        motion = [b.cx-a.cx for a, b in zip(prior, current)]
        shift = sum(motion)/len(motion)
        if not .025*width <= -direction*shift <= 1.85*width or max(motion)-min(motion) > .025*width:
            continue
        if any(max(abs(a-b) for a, b in zip(p.box[1:], q.box[1:])) > .035*width
               for p, q in zip(prior, current)):
            continue
        if any(_still_visible(c, shift, layout) for c in old[:-count]):
            continue
        if any(_still_visible(c, -shift, layout) for c in new[count:]):
            continue
        matches.append(count)
    if len(matches) != 1:
        raise _Incomplete("uncertain_overlap")
    return matches[0]


def _clear_lane(seen, left, right, y, pad):
    """Veto overlays, labelled controls, and even unlabelled bright buttons across this exact path."""
    import cv2

    l, t, r, b = left-pad, y-pad, right+pad, y+pad
    frame = seen.obs.frame
    overlay = capture_overlay(frame)
    if overlay and overlay[0] < r and overlay[2] > l and overlay[1] < b and overlay[3] > t:
        return False
    for control in seen.read.controls.values():
        x0, y0, w, h = control.box
        if x0 < r and x0+w > l and y0 < b and y0+h > t:
            return False
    for word in seen.obs.evidence.words:
        if l-word.width/2 <= word.x <= r+word.width/2 and t-word.height/2 <= word.y <= b+word.height/2:
            return False
    patch = frame[t:b, l:r]
    if not patch.size or patch.shape[:2] != (b-t, r-l):
        return False
    bright = cv2.bitwise_not(cv2.inRange(patch, (0, 0, 0), (155, 155, 155)))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(6, pad), max(3, pad//2)))
    return cv2.countNonZero(bright) <= bright.size*.04 and not cv2.erode(bright, kernel).any()


def _lane_fractions(*cards):
    return (.955,) if any(c.reward == "pack" for c in cards) else (.955, .79)


def _wide_lane(seen, cards, l, r, direction):
    anchor = next((c for c in cards[::-direction] if not c.locked and c.kind != "unknown"), None)
    if anchor is None:
        return None
    ax, _, aw, _ = anchor.box
    room = (ax-l if direction == 1 else r-ax-aw) - .09*aw

    def priority(pair):
        a, b = pair
        return abs((a.cx+b.cx)/2 - (l+r)/2), sum(c.reward == "pack" for c in pair)

    for a, b in sorted(zip(cards, cards[1:]), key=priority):
        if a.locked or b.locked:
            continue
        x, y, w, h = a.box
        bx, by, bw, bh = b.box
        pad = max(5, round(min(h, bh)*.018))
        span = int(min(room, 1.60*min(w, bw)))
        lo = round((a.cx+b.cx-span)/2)
        hi = lo + span
        if (span <= .78*max(w, bw) or lo-pad <= l or hi+pad >= r
                or not x+.11*w <= lo <= x+.89*w or not bx+.11*bw <= hi <= bx+.89*bw):
            continue
        for fraction in _lane_fractions(a, b):
            cy = y+round(h*fraction)
            if abs(cy-(by+round(bh*fraction))) <= pad//2 and _clear_lane(seen, lo, hi, cy, pad):
                pair = ((hi, cy), (lo, cy))
                return pair if direction == 1 else pair[::-1]


def _plan(seen, view, layout, direction):
    """Prefer adjacent dark strips, falling back to a single unobstructed card."""
    # Visible edge cards can extend beyond the reward strip's touch target.
    inset = round(.07 * layout.active_width)
    l = max(layout.active_left + inset, layout.safe_inset_left)
    r = min(layout.active_right - inset, layout.canvas_width-layout.safe_inset_right)
    if back := seen.read.controls.get("返回"):
        x, _, w, _ = back.box
        l = max(l, x+w)
    if home := seen.read.controls.get("主页"):
        r = min(r, home.box[0])
    if pair := _wide_lane(seen, view.cards, l, r, direction):
        return pair
    cards = sorted(view.cards, key=lambda c: (c.met is True, abs(c.cx - (l+r)/2)))
    for card in cards:
        if card.locked:
            continue
        x, y, w, h = card.box
        pad = max(5, round(h*.018))
        left, right = x+round(w*.11), x+round(w*.89)
        if left-pad <= l or right+pad >= r:
            continue
        for fraction in _lane_fractions(card):
            cy = y+round(h*fraction)
            if _clear_lane(seen, left, right, cy, pad):
                pair = ((right, cy), (left, cy))
                return pair if direction == 1 else pair[::-1]
    raise _Incomplete("obstructed_lane")


@dataclass
class _Sweep:
    port: DailyEventHost
    title: str
    layout: object = None
    last_seq: int = -1
    drags: int = 0

    def _observe(self):
        host = self.port.host
        seen = host.gateway.look(force_ocr=True)
        obs, facts = seen.obs, seen.facts
        if (seen.page != "daily_hunt_hub" or facts.get("car_title") != self.title
                or facts.get("pass_locked") is not False or facts.get("ranking_tab")
                or not facts.get("ready") or "选车" not in seen.read.controls
                or "单人奖励" not in obs.text or "排名奖励" in obs.text or "排行榜" in obs.text):
            raise _Incomplete("wrong_hub")
        if (not obs.complete or obs.ocr_reused or obs.reused_from is not None or obs.seq <= self.last_seq
                or seen.read.provisional or seen.spec is None or seen.spec.modal or seen.spec.hazard
                or seen.risk.level != Risk.CLEAR or seen.raw.level != Risk.CLEAR
                or assess_risk(obs.rows, obs.frame).level != Risk.CLEAR
                or dialog_conflict(obs.rows, obs.frame) or event_menu_warning(obs.frame, obs.rows)):
            raise _Incomplete("unsafe_hub")
        layout = action_layout(obs.frame)
        if layout is None or self.layout is not None and self.layout != layout:
            raise _Incomplete("layout_changed")
        self.layout, self.last_seq = layout, obs.seq
        host.gateway.purse.monitor(facts)
        view = _read_view(self.port, self.title, obs)
        _check_view(view, self.title, layout)
        return seen, _strip_edges(seen, view, layout)

    def settled(self):
        host = self.port.host
        last, previous = self._observe()
        for _ in range(3):
            host.clock.sleep(.2)
            seen, view = self._observe()
            if _stable(previous, view) and _stable_gallery(_strip_sighting(last, previous), _strip_sighting(seen, view)):
                return seen, view
            last, previous = seen, view
        raise _Incomplete("unstable_strip")

    def drag(self, seen, view, direction, *, planner=_plan):
        host = self.port.host
        if self.drags >= _MAX_DRAGS:
            raise _Incomplete("scan_limit")
        start, end = planner(seen, view, self.layout, direction)
        host.observer.check()
        obs = seen.obs
        done = obs.done if obs.done is not None else obs.at
        now = host.clock.monotonic()
        if (host.ledger.current is not None or host.ledger.veto() or not host.input_guard.is_ready()
                or done-obs.at > host.gateway.STALE or now-obs.at > Tracker.MAX_SPAN
                or now-(obs.ocr_done if obs.ocr_done is not None else done) > Tracker.GAP):
            raise _Incomplete("stale_input")
        self.drags += 1
        try:
            if not self.port._swipe_canvas(start, end, 380):
                raise _Incomplete("swipe_unconfirmed")
        finally:
            host.gateway.foreign_input()
        host.clock.sleep(.30)
        return self.settled()

    def traverse(self, seen, view, direction):
        cards = list(view.cards[::direction])
        for step in range(_MAX_STEPS + 1):
            at_edge = view.right_edge if direction == 1 else view.left_edge
            if at_edge:
                return seen, view, tuple(cards)
            if step == _MAX_STEPS:
                break
            previous = view
            seen, view = self.drag(seen, view, direction)
            overlap = _overlap(previous, view, direction, self.layout)
            for i, other in enumerate(view.cards[::direction][:overlap]):
                if cards[i-overlap].locked and cards[i-overlap].reward == "unknown" and other.reward == "key":
                    cards[i-overlap] = other
            cards.extend(view.cards[::direction][overlap:])
        raise _Incomplete("edge_not_found")


def read_hunt_board(port: DailyEventHost, title: str) -> tuple[tuple[HuntObjective, ...], bool]:
    """Return a board only after opposite passes agree. Callers must reacquire the hub before any tap."""
    if port.mode_key not in ("daily.hunt", "daily.hunt_native") or not isinstance(title, str) or not title.strip():
        return (), False
    sweep = _Sweep(port, title)
    try:
        seen, view = sweep.settled()
        if not view.left_edge:
            seen, view, _ = sweep.traverse(seen, view, -1)
        seen, view, forward = sweep.traverse(seen, view, 1)
        _, _, reverse = sweep.traverse(seen, view, -1)
        if _keys(forward) != _keys(reverse[::-1]):
            raise _Incomplete("return_disagrees")
        port.host.journal("hunt_sweep", complete=True, cards=len(forward), drags=sweep.drags)
        return forward, True
    except _Incomplete as exc:
        port.host.journal("hunt_sweep", complete=False, reason=str(exc), drags=sweep.drags)
        return (), False
    finally:
        port.host.gateway.foreign_input()
