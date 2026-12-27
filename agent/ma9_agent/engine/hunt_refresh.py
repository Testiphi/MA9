"""Refresh an already proved hunt strip after one reconciled race of the same task.

The first scan still goes both ways. After a race the pinned order allows one
pass from either end, with a measured, overlapping window after every drag.
No layout, counters, or evidence survive a task or a lost sign-in.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..screen_evidence import compact
from ..viewport import action_layout
from .hunt_sweep import _Incomplete, _Sweep, _clear_lane, _identity, _overlap, _plan
from .ledger import BOOKED
from .recovery import game_day

if TYPE_CHECKING:
    from .daily_event_host import DailyEventHost
    from .hunt_objectives import HuntObjective


def _positive(value):
    return type(value) is int and value > 0


def _target(card):
    """Immutable identity of a slot. A rolling locked key caption is never an active goal."""
    if card.locked is True and card.reward in ("key", "unknown"):
        if (card.kind == "car_timed" and isinstance(card.car, str) and card.car.strip()
                and _positive(card.target_ms)):
            return ("locked", card.kind, card.car, card.target_ms)
        raise _Incomplete("unknown_lock")
    if (card.locked is not False or card.reward not in ("blueprint", "pack", "key")
            or card.kind not in ("car_timed", "car_finish", "timed", "finish", "spin", "drift")):
        raise _Incomplete("unknown_target")
    timed = card.kind in ("car_timed", "timed")
    specific = card.kind in ("car_timed", "car_finish")
    stunt = card.kind in ("spin", "drift")
    valid_car = isinstance(card.car, str) and card.car.strip() if specific else card.car is None
    valid_clock = _positive(card.target_ms) if timed else card.target_ms is None
    valid_amount = _positive(card.amount) if stunt else card.amount is None
    if not (valid_car and valid_clock and valid_amount):
        raise _Incomplete("invalid_target")
    if card.reward == "pack":
        if (card.done is not None or card.total is not None
                or (type(card.met) is not bool and not (timed and card.met is None))):
            raise _Incomplete("pack_unreadable")
    elif (not _positive(card.total) or type(card.done) is not int or not 0 <= card.done <= card.total
          or card.met is not (card.done == card.total)):
        raise _Incomplete("counter_unreadable")
    # The parser represents both a win and a finish by the same kind.
    label = compact(card.label) if card.kind in ("finish", "car_finish") else ""
    return (card.reward, card.kind, card.car, card.target_ms, card.amount, card.total, label)


def _targets(cards):
    return tuple(_target(c) for c in cards)


def _same_task(port, title):
    state = getattr(port, "hunt_session", None)
    return (state is not None and state.ranked is False and isinstance(title, str) and title.strip() and state.title == title
            and port.mode_key in ("daily.hunt", "daily.hunt_native") and not port.preview)


@dataclass(frozen=True)
class _Board:
    task: object
    title: str
    session: str
    day: str
    layout: object
    cards: tuple
    targets: tuple
    last_id: int
    receipts: int


def _save(port, title, cards, layout):
    host = port.host
    if not _same_task(port, title) or not isinstance(cards, tuple) or not cards or layout is None:
        raise _Incomplete("missing_board")
    if host.ledger.current is not None or not host.gateway.purse.session:
        raise _Incomplete("unsettled_start")
    port._hunt_refresh_board = _Board(
        port.hunt_session, title, host.gateway.purse.session, game_day(host.clock.wall()), layout, cards,
        _targets(cards), max(host.ledger.entries, default=0), len(port.reconciliations),
    )


def remember_hunt_board(port: DailyEventHost, title: str, cards: tuple[HuntObjective, ...]) -> bool:
    """Called only after read_hunt_board returned complete and the task installed its cards."""
    port._hunt_refresh_board = None
    if not _same_task(port, title) or port.hunt_session.cards is not cards:
        return False
    try:
        _save(port, title, cards, action_layout(getattr(port.host, "shown", None)))
    except _Incomplete:
        return False
    return True


def _check_receipt(port, title, previous, board):
    """Only the single newly booked start, with the host's matching ticket receipt, can refresh a board."""
    host = port.host
    if (not isinstance(board, _Board) or not _same_task(port, title) or board.task is not port.hunt_session
            or board.title != title or previous is not board.cards or port.hunt_session.cards is not previous
            or board.session != host.gateway.purse.session or board.day != game_day(host.clock.wall())
            or board.layout != action_layout(host.shown) or _targets(previous) != board.targets):
        raise _Incomplete("stale_board")
    latest = max(host.ledger.entries, default=0)
    if (host.ledger.current is not None or latest != board.last_id+1
            or len(port.reconciliations) != board.receipts+1):
        raise _Incomplete("missing_round")
    entry, rec = host.ledger.entries[latest], port.reconciliations[-1]
    facts = entry.facts
    before, after = (rec.blue_before, rec.coins_before), (rec.blue_after, rec.coins_after)
    if (entry.phase != BOOKED or entry.job != port.mode_key or entry.id != latest
            or facts.get("session") != board.session or facts.get("event_identity") != title
            or facts.get("delivered") is not True or rec.ok is not True or rec.mode != port.mode_key
            or type(rec.ticket_cost) is not int or rec.ticket_cost not in (1, 2) or facts.get("price") != rec.ticket_cost
            or type(rec.tickets_before) is not int or facts.get("tickets") != rec.tickets_before
            or any(type(n) is not int or n < 0 for n in (*before, *after))
            or tuple(facts.get("before") or ()) != before or tuple(facts.get("after") or ()) != after
            or after != host.gateway.purse.known):
        raise _Incomplete("receipt_disagrees")
    return after


def _wide_plan(seen, view, layout, direction):
    """Join the dark lanes on two adjacent panels, keeping a non-locked overlap in the viewport."""
    left = max(layout.active_left, layout.safe_inset_left)
    right = min(layout.active_right, layout.canvas_width-layout.safe_inset_right)
    active = [c for c in view.cards if not c.locked]
    if not active:
        raise _Incomplete("no_active_anchor")
    anchor = active[-1] if direction == 1 else active[0]
    ax, _, aw, _ = anchor.box
    room = (ax-left if direction == 1 else right-ax-aw) - aw*.09
    for a, b in zip(view.cards, view.cards[1:]):
        if a.locked or b.locked:
            continue
        x, y, w, h = a.box
        bx, by, bw, bh = b.box
        pad = max(5, round(min(h, bh)*.018))
        # Stay below the overlap limit even with moderate inertia on release.
        lo, hi = x+round(.24*w), bx+round(.76*bw)
        if lo-pad < left or hi+pad >= right or hi-lo > min(room, 1.62*min(w, bw)):
            continue
        for fraction in (.955, .79):
            cy = y+round(h*fraction)
            if abs(cy-(by+round(bh*fraction))) > pad//2:
                continue
            if _clear_lane(seen, lo, hi, cy, pad):
                points = ((hi, cy), (lo, cy))
                return points if direction == 1 else points[::-1]
    return _plan(seen, view, layout, direction)


class _Refresh(_Sweep):
    """Every frame still goes through the full hunt hub, wallet and motion checks."""

    def __init__(self, port, board, after):
        super().__init__(port, board.title, layout=board.layout, balance=after, last_seq=port.host.observer.seq)
        self.board = board
        self.fresh = {}

    def _observe(self):
        seen, view = super()._observe()
        host = self.port.host
        if (seen.facts.get("event_kind") != "hunt" or seen.facts.get("rank_status") is not None
                or self.board.task is not self.port.hunt_session or self.board.session != host.gateway.purse.session
                or self.board.day != game_day(host.clock.wall()) or host.ledger.current is not None
                or max(host.ledger.entries, default=0) != self.board.last_id+1):
            raise _Incomplete("event_changed")
        return seen, view

    def _record(self, view, start):
        targets = _targets(view.cards)
        length, size = len(targets), len(self.board.cards)
        if start is None:
            hits = [i for i in range(size-length+1) if self.board.targets[i:i+length] == targets
                    and (not view.left_edge or i == 0) and (not view.right_edge or i+length == size)]
            if len(hits) != 1:
                raise _Incomplete("ambiguous_position")
            start = hits[0]
        if (start < 0 or start+length > size or self.board.targets[start:start+length] != targets
                or view.left_edge and start != 0 or view.right_edge and start+length != size):
            raise _Incomplete("order_changed")
        for index, card in enumerate(view.cards, start):
            previous = self.board.cards[index]
            if any(abs(a-b) > previous.box[2]*.035 for a, b in zip(previous.box[1:], card.box[1:])):
                raise _Incomplete("card_resized")
            if not card.locked and card.done is not None and card.done < previous.done:
                raise _Incomplete("counter_decreased")
            if index in self.fresh and _identity(self.fresh[index]) != _identity(card):
                raise _Incomplete("progress_changed_during_read")
            self.fresh[index] = card
        return start

    def read(self):
        seen, view = self.settled()
        start = self._record(view, None)
        left, right = view.left_edge, view.right_edge
        size = len(self.board.cards)
        # From the middle visit the nearer end first. No return trip is needed after the far edge.
        direction = 1 if start > size-start-len(view.cards) else -1
        while not (left and right):
            if self.drags >= 12:
                raise _Incomplete("refresh_limit")
            if view.left_edge or view.right_edge:
                direction = 1 if view.left_edge else -1
            previous = view
            seen, view = self.drag(seen, view, direction, planner=_wide_plan)
            shared = _overlap(previous, view, direction, self.layout)
            anchors = previous.cards[::direction][-shared:]
            if not any(not c.locked for c in anchors):
                raise _Incomplete("no_active_overlap")
            start += len(previous.cards)-shared if direction == 1 else shared-len(view.cards)
            self._record(view, start)
            left, right = left or view.left_edge, right or view.right_edge
        if len(self.fresh) != size:
            raise _Incomplete("missing_slots")
        return tuple(self.fresh[i] for i in range(size))


def refresh_hunt_board(port: DailyEventHost, title: str,
                       previous_cards: tuple[HuntObjective, ...]) -> tuple[tuple[HuntObjective, ...], bool]:
    """Consume this round's proof once. Failure stops the scan immediately, even after a refused input."""
    board = getattr(port, "_hunt_refresh_board", None)
    port._hunt_refresh_board = None
    host, task = port.host, None
    try:
        after = _check_receipt(port, title, previous_cards, board)
        task = _Refresh(port, board, after)
        cards = task.read()
        _save(port, title, cards, task.layout)
        host.journal("hunt_refresh", complete=True, cards=len(cards), drags=task.drags)
        return cards, True
    except _Incomplete as exc:
        host.journal("hunt_refresh", complete=False, reason=str(exc), drags=task.drags if task else 0)
        return (), False
    finally:
        if task is not None:
            host.gateway.foreign_input()
