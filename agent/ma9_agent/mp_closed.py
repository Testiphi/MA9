"""Closed multiplayer cards stay on the hub until claimed; they are not race entries."""
from __future__ import annotations

from dataclasses import dataclass

from .gauntlet_guard import Halt, require_clear
from .mp_event_pool import Event
from .mp_hub import columns, read_hub
from .screen_evidence import Evidence

LABEL = {None: "多人上", Event.TRIAL: "多人中", Event.WEEKEND: "多人右"}


@dataclass(frozen=True)
class ClosedCard:
    slot: Event | None
    x: int
    claim: tuple[int, int] | None


def _gold_button(frame, point):
    x, y = point
    b, g, r = frame[y-16:y+16, x-100:x+100].transpose(2, 0, 1)
    return ((b < 65) & (g > 175) & (r > 220)).mean() >= .78


def _placement(rows, x, y):
    import re
    def number(text):
        if re.fullmatch(r"[1-9](?:\d{0,6}|\d{0,2}(?:,\d{3}){1,2})", text):
            return int(text.replace(",", ""))
    return rows.value((x-58, y-15, x+59, y+16), number, .90)


def league_award(frame, words):
    """Only the gold, free final-placement reward, including a resumed results page."""
    from .common_popups import classify_common_popup, CommonPopupKind
    from .gauntlet_guard import Sample, reject_risk
    from .screen_evidence import only
    from .screen_risk import PRICE_OR_CONFIRMATION, risk_words
    rows = Evidence.read(words)
    if (not rows.unique((210, 24, 407, 78), {"联赛奖励"}, .94)
            or not rows.unique((231, 130, 460, 178), {"联赛最终排名的奖励"}, .94)
            or not rows.unique((66, 606, 170, 647), {"评级分"}, .93)
            or not rows.unique((250, 606, 394, 647), {"排名"}, .93)):
        return
    rating, rank = _placement(rows, 116, 663), _placement(rows, 372, 663)
    button = only(rows.region((860, 585, 1280, 720), 0))
    if (not rating or not rank or not button or button.score < .95 or button.text != "领取"
            or not button.inside((1092, 630, 1166, 676)) or not _gold_button(frame, button.point)
            or rows.all_text.count("领取") != 1 or PRICE_OR_CONFIRMATION.search(rows.all_text)
            or risk_words(words) or any(k in rows.all_text for k in ("升星", "升级", "解锁", "再抽", "商店"))):
        return
    pop = classify_common_popup(words, frame=frame, allow_settlement=True)
    if not pop or pop.kind != CommonPopupKind.SETTLEMENT_CONTINUE or pop.target != button.point:
        return
    reject_risk(Sample(frame, words, None, None), popup=pop)
    return button.point, (rating, rank)


def season_cards(frame, words):
    """When season results hide both series titles, bind each claim to its own column.

    This is layout evidence only. Never expose an ended card as a race entry.
    """
    from .mp_event_screen import _countdown
    from .screen_evidence import words_in
    rows = Evidence.read(words)
    if ("奖励已就绪" not in rows.all_text or "周末" in rows.all_text
            or getattr(frame, "shape", ()) != (720, 1280, 3)
            or not rows.unique((665, 605, 908, 720), {"多人", "多人游戏"}, .85)
            or (frame[630:685, 690:810].min(axis=2) >= 220).mean() < .80
            or (frame[630:685, 875:1010].min(axis=2) >= 220).mean() > .35):
        return ()
    arena = rows.unique((30, 355, 1250, 492), {"对决", "擂台"}, .90)
    if (not arena or abs(arena.x-925) > 24 or abs(arena.y-415) > 16
            or not _countdown(words_in(rows, (870, 64, 981, 126), .90))
            or not rows.unique((878, 430, 971, 480), {"赛区V", "赛区IV"}, .90)):
        return ()
    cards = []
    for slot, x in columns(arena.x).items():
        area = (x-125, 64, x+126, 565)
        local = list(rows.region(area, 0))
        end = rows.unique((x-42, 65, x+43, 125), {"赛事结束"}, .90)
        if not end:
            # After a claim the other column can already show the new season.
            title = "世界系列赛" if slot is None else "大师系列赛"
            if (not rows.unique((x-48, 430, x+49, 485), {title}, .90)
                    or any(w.text in {"领取", "赛事结束", "奖励已就绪"} for w in local)):
                return ()
            continue
        button = rows.unique((x-20, 507, x+21, 548), {"领取"}, .95)
        if (not button or not rows.unique((x-48, 464, x+49, 504), {"奖励已就绪"}, .90)
                or any(w != end and w.y < 125 and any(k in w.text for k in ("小时", "分", "天")) for w in local)
                or any(w != button and 504 <= w.y <= 550 for w in local)
                or not _gold_button(frame, button.point)):
            return ()
        cards.append(ClosedCard(slot, x, button.point))
    if any(rows.all_text.count(label) != len(cards) for label in ("赛事结束", "奖励已就绪", "领取")):
        return ()
    return tuple(cards)


class SeasonCollection:
    """Own at most one free claim per ended left/middle card on a live entry."""
    def __init__(self):
        self.before = None
        self.pending = None
        self.collected = set()
        self.placement = self.award = None

    def observe(self, frame, words, result):
        from .common_popups import hub_reference
        from .gauntlet_guard import Sample
        from .screen_risk import PRICE_OR_CONFIRMATION, risk_words
        from .screen_evidence import merged
        if result[0] in ("recheck_price", "bottom_notice", "animation"):
            return result
        if "联赛奖励" in merged(words):
            offer = league_award(frame, words)
            if not offer:
                return "unknown", None
            point, receipt = offer
            if ((self.placement and self.placement != receipt[1])
                    or (self.award and self.award != receipt)
                    or (self.before and not self.pending)):
                raise Halt("event_screen_changed")
            self.award = receipt
            return "league_claim", point
        if self.award and result[0] == "showcase":
            return result
        cards = season_cards(frame, words)
        if not cards and not self.pending:
            if self.before or "奖励已就绪" in merged(words):
                return "unknown", None
            return result
        if not cards and result[0] not in ("ready", "tab"):
            return "unknown", None
        reference = hub_reference(frame, words)
        if not reference:
            return "unknown", None
        if PRICE_OR_CONFIRMATION.search(merged(words)) or risk_words(words):
            raise Halt("popup:unverified_spend")
        require_clear(Sample(frame, words, None, None))
        if self.pending:
            if any(card.x == self.pending for card in cards):
                return "animation", None
            if (not cards and not read_hub(words)) or (self.before and any(
                    reference[-1][key] < value for key, value in self.before[-1].items())):
                raise Halt("popup:unverified_spend")
            self.pending = self.before = None
            self.placement = self.award = None
        if not cards:
            return result
        if self.before and reference != self.before:
            raise Halt("popup:unverified_spend")
        if any(card.x in self.collected for card in cards):
            raise Halt("导航页面循环")
        self.before = reference
        card = cards[0]
        rank = _placement(Evidence.read(words), card.x, 381)
        if self.placement and self.placement != rank:
            return "unknown", None
        self.placement = rank
        return "season_upper" if card.slot is None else "season_trial", card.claim

    def sent(self, key):
        if key == "league_claim":
            self.pending = self.pending or -1  # resumed at the final-placement page
            return
        self.pending = 355 if key == "season_upper" else 640
        self.collected.add(self.pending)


def closed_cards(words):
    """Require column identity independently of the ended label. Never bind the duel card."""
    rows = Evidence.read(words)
    arena = rows.unique((860, 365, 1150, 467), {"对决", "擂台"}, .90)
    if not arena or not rows.unique((665, 605, 908, 720), {"多人", "多人游戏"}, .85):
        return {}
    centers = columns(arena.x)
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
            identity = read_hub(rows)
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
        if not _gold_button(sample.frame, card.claim):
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
