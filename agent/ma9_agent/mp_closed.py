"""Closed multiplayer cards stay on the hub until claimed; they are not race entries."""
from __future__ import annotations

from dataclasses import dataclass

from .gauntlet_guard import Halt, require_clear
from .mp_event_pool import Event, UPPER_TITLES
from .screen_evidence import Evidence

LABEL = {None: "多人上", Event.TRIAL: "多人中", Event.WEEKEND: "多人右"}


@dataclass(frozen=True)
class ClosedCard:
    slot: Event | None
    x: int
    claim: tuple[int, int] | None


def closed_cards(words):
    """Require column identity independently of the ended label. Never bind the duel card."""
    rows = Evidence.read(words)
    arena = rows.unique((860, 365, 1150, 467), {"对决", "擂台"}, .90)
    if not arena or not rows.unique((665, 605, 908, 720), {"多人", "多人游戏"}, .85):
        return {}
    if abs(arena.x - 1067) <= 34:
        centers = {None: 211, Event.TRIAL: 497, Event.WEEKEND: 783}
    elif abs(arena.x - 925) <= 34:
        centers = {None: 355, Event.TRIAL: 640}
    else:
        return {}
    cards = {}
    for slot, x in centers.items():
        def label(names, top, bottom, width=48):
            return rows.unique((x-width, top, x+width, bottom), names, .90)
        if not label({"赛事结束"}, 65, 125):
            continue
        if any("小时" in w.text or "分" in w.text or "天" in w.text for w in rows.region((x-100, 65, x+100, 125), 0)):
            continue
        if slot is Event.WEEKEND:
            identity = label({slot.value}, 155, 305)
        elif slot is Event.TRIAL:
            identity = label({slot.value}, 155, 439)
        else:
            identity = label(UPPER_TITLES, 355, 442)
        if not identity:
            continue
        ready = label({"奖励已就绪"}, 464, 504)
        button = label({"领取"}, 507, 548, 20)
        cards[slot] = ClosedCard(slot, x, button.point if ready and button else None)
    return cards


def claim_weekend(nav, events):
    """Only one click, then require a stable three-card hub and non-decreasing balances."""
    from .mp_workflows import milestone_events
    guard = nav.guard
    before = nav.wallet
    if Event.WEEKEND not in nav.closed or not before or Event.WEEKEND in events:
        raise Halt("周末奖励状态未确认")
    previous = None
    for attempt in range(2):
        if attempt:
            guard.wait(.35)
        sample = guard.read("weekend_reward_check")
        require_clear(sample)
        cards = closed_cards(sample.words)
        card = cards.get(Event.WEEKEND)
        if (not card or not card.claim or set(cards) != nav.closed
                or milestone_events(sample.words) != events or (sample.blue, sample.coins) != before):
            raise Halt("周末奖励或余额发生变化，未领取")
        x, y = card.claim
        b, g, r = sample.frame[y-16:y+16, x-100:x+100].transpose(2, 0, 1)
        if ((b < 65) & (g > 175) & (r > 220)).mean() < .78:
            raise Halt("周末领取按钮未确认")
        if previous and max(abs(old-new) for old, new in zip(previous, card.claim)) > 3:
            raise Halt("周末领取按钮位置变化")
        previous = card.claim
    guard.check()
    guard.tap(previous, "claim_weekend_reward")
    stable = None
    for _ in range(12):
        guard.wait(.55)
        sample = guard.read("weekend_reward_return")
        require_clear(sample)
        rows = Evidence.read(sample.words)
        if (not rows.unique((890, 365, 960, 466), {"对决", "擂台"}, .90)
                or "周末" in rows.all_text or milestone_events(sample.words) != events
                or set(closed_cards(sample.words)) != nav.closed - {Event.WEEKEND}
                or None in (sample.blue, sample.coins)):
            stable = None
            continue
        pair = (sample.blue, sample.coins)
        if pair[0] < before[0] or pair[1] < before[1]:
            raise Halt("领取后余额异常")
        if pair == stable:
            nav.wallet = pair
            nav.closed = nav.closed - {Event.WEEKEND}
            return
        stable = pair
    raise Halt("已点击周末领取，未确认返回，停止且不重复点击")
