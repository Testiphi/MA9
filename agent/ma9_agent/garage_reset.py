"""Return a specific garage to its own origin without changing a player's filter."""
from __future__ import annotations

from .car_slots import stationary
from .screen_evidence import Evidence, merged
from .screen_risk import PRICE_OR_CONFIRMATION, store_grid


BLOCKED = "garage_reset_unverified"


def seek_origin(sample, *, at_origin, observe, rewind, same, limit, force_first=False, stall_limit=None):
    """A swipe count is never a position. Mode callbacks own all guards and IO.

    Observe again before accepting an anchor. If the second frame disagrees,
    discard the old position. Never catch a stop, wallet or popup veto here.
    """
    stalled = 0
    for steps in range(limit + 1):
        if (steps or not force_first) and at_origin(sample):
            fresh = observe()
            if at_origin(fresh) and same(sample, fresh):
                return fresh, steps
            sample = fresh
            stalled = 0
        if stall_limit and stalled >= stall_limit:
            break
        if steps < limit:
            fresh = rewind(sample, steps + 1)
            if stall_limit:
                stalled = stalled + 1 if same(sample, fresh) else 0
            sample = fresh
    return None


def _center(rect):
    x, y, w, h = rect
    return x + w // 2, y + h // 2


def verify_list_risk(session, *, blocked=BLOCKED):
    from .daily_loot import guard_reason

    session.check()
    if (PRICE_OR_CONFIRMATION.search(merged(session.rows)) or store_grid(session.rows)
            or guard_reason(session.frame, session.rows)):
        raise RuntimeError(blocked)


def _daily_list(session, balance):
    from .daily_loot import read_balances
    from .global_garage_prepare_executor import observe_filter_control

    session.guard()
    verify_list_risk(session)
    rows = Evidence.read(session.rows)
    wallet = read_balances(session.frame, session.rows)
    if (not session.garage_visible() or not rows.unique((75, 70, 275, 119), {"车辆选择"}, .85)
            or "选择参与此赛事的车辆" not in rows.all_text
            or not wallet or wallet != balance or not observe_filter_control(session.frame)[0]):
        raise RuntimeError(BLOCKED)
    # The controller is allowed to reuse its screen buffer on the next capture.
    return session.frame.copy()


def _panel(session, balance):
    from .global_garage_prepare_executor import observe_done_control, observe_owned_control
    from .global_garage_prepare_observation import observe
    from .global_garage_prepare_plan import FILTER_PANEL, OFF, ON
    from .mp_stats import parse_top_bar_currencies

    session.guard()
    verify_list_risk(session)
    frame, words = session.frame, session.rows
    # The panel can hide the top bar. A visible conflicting amount is still a veto.
    amounts = parse_top_bar_currencies(words, frame=frame)
    if amounts["blue_tokens"] not in (None, balance[0]) or amounts["coins"] not in (None, balance[1]):
        raise RuntimeError(BLOCKED)
    rows = Evidence.read(words)
    if not rows.unique((45, 72, 258, 126), {"筛选条件"}, .85):
        return None
    panel = observe(frame, words, session_id="daily_filter", frame_id=session.n).observation
    if (panel.page != FILTER_PANEL or panel.owned_filter not in (ON, OFF)
            or panel.other_filters_clear is not True
            or observe_owned_control(frame, words)[0] != panel.owned_filter
            or not observe_done_control(frame, words)[0]):
        raise RuntimeError(BLOCKED)
    return panel.owned_filter


def reapply_daily_filter(session, balance, at_origin):
    """Fallback for an already verified event selection list, never for a detail.

    Apply the unchanged panel once. Do not toggle ownership, reset a custom
    sort or assume the game actually scrolled. Refuse unrecognised layouts.
    """
    from .global_garage_prepare_executor import DONE_BUTTON_ROI, FILTER_BUTTON_ROI

    first = _daily_list(session, balance)
    session.read(.28)
    second = _daily_list(session, balance)
    if not stationary(first, second):
        raise RuntimeError(BLOCKED)
    first_at_head, second_at_head = at_origin(first), at_origin(second)
    if first_at_head != second_at_head:
        raise RuntimeError(BLOCKED)
    if first_at_head:
        return
    if getattr(session, "garage_filter_used", False):
        raise RuntimeError(BLOCKED)
    session.garage_filter_used = True
    session.tap(*_center(FILTER_BUTTON_ROI), "garage_filter_open")
    previous = None
    for _ in range(5):
        session.read(.35)
        owned = _panel(session, balance)
        if previous is not None:
            if previous != owned:
                raise RuntimeError(BLOCKED)
            session.tap(*_center(DONE_BUTTON_ROI), "garage_filter_apply")
            break
        previous = owned
    else:
        raise RuntimeError(BLOCKED)

    first = None
    for _ in range(7):
        session.read(.4)
        if not session.garage_visible():
            session.guard()
            verify_list_risk(session)
            first = None
            continue
        fresh = _daily_list(session, balance)
        if at_origin(fresh):
            if first is not None and stationary(first, fresh):
                session.record("garage_filter_origin", owned=owned)
                return
            first = fresh
        else:
            first = None
    raise RuntimeError(BLOCKED)
