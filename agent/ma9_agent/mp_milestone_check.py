"""Live milestone prerequisite. Only hub cards and verified Back controls are actionable."""
from __future__ import annotations

from .gauntlet_guard import Halt, require_clear
from .mp_classic_screen import read_mp_lobby_status
from .mp_control import stopping
from .mp_event_runtime import EventSession, verify_anchors
from .mp_event_screen import CLASSIC_LIMIT, LIMITS
from .mp_hub import upper_entry
from .mp_workflows import MilestoneNavigation, milestone_events
from .navigation import recover_navigation
from .screen_risk import risk_words, store_grid
from .track_recognizer import mp_navigation_blocked


def _sample(nav):
    sample = nav.guard.read("milestone_check")
    require_clear(sample)
    if (sample.blue, sample.coins) != nav.wallet:
        raise Halt("event_balance_changed")
    if mp_navigation_blocked(sample.frame, sample.words):
        raise Halt("race_in_progress")
    return sample


def _upper_score(nav, events):
    """The MP1 card has no fixed title or ordinal, and shares no button with MP2."""
    guard = nav.guard
    previous = None
    for attempt in range(4):
        if attempt:
            guard.wait(.25)
        sample = _sample(nav)
        card = upper_entry(sample.words, frame=sample.frame)
        if (not card or risk_words(sample.words) or store_grid(sample.words)
                or milestone_events(sample.words, frame=sample.frame) != events or card.text != nav.hub_identity[0]):
            raise Halt("event_cycle_changed")
        if previous and abs(card.x-previous.x) <= 3 and abs(card.y-previous.y) <= 3:
            x, y = card.point
            verify_anchors(guard.capture("milestone_pre_upper"), sample.frame, [(y-19, x-73, 146, 38)])
            guard.tap((x, y-40), "milestone_upper")
            break
        previous = card
    else:
        raise Halt("event_entry_changed")

    guard.wait(2.1)
    previous = None
    for attempt in range(6):
        if attempt:
            guard.wait(.35)
        sample = _sample(nav)
        lobby = read_mp_lobby_status(sample.words, frame=sample.frame, bundle_root=getattr(nav, "root", None))
        if not lobby.on_intro_screen or lobby.league is None or lobby.milestone_score is None:
            previous = None
            continue
        key = lobby.league, lobby.rating, lobby.milestone_score
        if previous == key:
            return lobby.milestone_score
        previous = key
    raise Halt("stop_metric_unknown")


def _inspect(nav, record, check):
    events = nav.hub(identify=True)
    wallet = nav.wallet
    active = events if None in nav.closed else (*events, None)
    if not active:
        raise RuntimeError("mp_no_open_events")
    for index, event in enumerate(active):
        check()
        if event is None:
            title, limit = nav.hub_identity[0], CLASSIC_LIMIT
            score = _upper_score(nav, events)
        else:
            lobby = EventSession(event, nav.root).inspect_intro(nav.guard, wallet)
            title, limit = lobby.title, LIMITS[event]
            if title != nav.hub_identity[1][index]:
                raise Halt("event_cycle_changed")
            score = lobby.milestone_score
        check()
        if type(score) is not int or score < 0:
            raise Halt("stop_metric_unknown")
        record("milestone_check", series=event.name if event else "CLASSIC",
               score=score, limit=limit, full=score >= limit)
        if score < limit:
            # Stay on this intro. A missing car or a successful preview is not completion.
            raise RuntimeError("mp_goals_pending")
        nav.leave(event, dict(title=title, score=score, full=True, blue=wallet[0]))
        if nav.wallet != wallet or nav.hub(identify=True) != events:
            raise Halt("milestone_return_unverified")
    check()
    return wallet


def verify_open_milestones(context, root, record, check):
    """Return both verified balances, scoped to this handoff only. Never consult saved sessions."""
    check()
    try:
        if not recover_navigation(context, root, "all", checkpoint=check):
            raise Halt("milestone_hub_unverified")
        check()
        return _inspect(MilestoneNavigation(context, root, checkpoint=check), record, check)
    except Halt as exc:
        if stopping(context):
            raise RuntimeError("stopped") from exc
        record("milestone_check_blocked", reason=exc.reason)
        raise RuntimeError("mp_goals_unverified") from exc
