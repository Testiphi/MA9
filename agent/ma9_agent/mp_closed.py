"""Closed multiplayer cards stay on the hub until claimed; they are not race entries."""
from __future__ import annotations

from dataclasses import dataclass

from .gauntlet_guard import Halt, require_clear
from .mp_event_pool import Event
from .mp_hub import _hub_context, columns, read_hub, selected_tab_fractions
from .viewport import action_layout
from .screen_evidence import Evidence

LABEL = {None: "多人上", Event.TRIAL: "多人中", Event.WEEKEND: "多人右"}


@dataclass(frozen=True)
class ClosedCard:
    slot: Event | None
    x: int
    claim: tuple[int, int] | None

    @property
    def claim_key(self):
        return {None: "season_upper", Event.TRIAL: "season_trial"}.get(self.slot)


def _gold_button(frame, point):
    x, y = point
    from .vision import control_pixels
    if not (100 <= x <= frame.shape[1]-100 and 16 <= y <= frame.shape[0]-16):
        return False
    b, g, r = control_pixels(frame, frame[y-16:y+16, x-100:x+100]).transpose(2, 0, 1)
    return ((b < 65) & (g > 175) & (r > 220)).mean() >= .78


def _placement(rows, x, y):
    import re
    def number(text):
        if re.fullmatch(r"[1-9](?:\d{0,6}|\d{0,2}(?:,\d{3}){1,2})", text):
            return int(text.replace(",", ""))
    return rows.value((x-58, y-15, x+59, y+16), number, .90)


def league_award(frame, words, *, kind="league"):
    """Only the gold, free final-placement reward (league or top-rank tier), including a resumed results page."""
    from .common_popups import classify_common_popup, CommonPopupKind
    from .gauntlet_guard import Sample, reject_risk
    from .screen_evidence import only
    from .screen_risk import PRICE_OR_CONFIRMATION, risk_words
    titles, subtitles = (
        ({"排名奖励"}, {"排行榜名列前茅的奖励"})
        if kind == "rank"
        else ({"联赛奖励"}, {"联赛最终排名的奖励"})
    )
    view = action_layout(frame)
    if not view:
        return
    rows = Evidence.for_frame(words, frame)
    rect = view.bounds_ltrb_to_canvas
    if (not rows.unique(rect((210, 24, 407, 78), "left"), titles, .94)
            or not rows.unique(rect((231, 130, 460, 178), "left"), subtitles, .94)
            or not rows.unique(rect((66, 606, 170, 647), "left", v_anchor="bottom"), {"评级分"}, .93)
            or not rows.unique(rect((250, 606, 394, 647), "left", v_anchor="bottom"), {"排名"}, .93)):
        return
    rating = _placement(rows, *view.point_to_canvas((116, 663), "left", "bottom"))
    rank = _placement(rows, *view.point_to_canvas((372, 663), "left", "bottom"))
    button = only(rows.region(rect((860, 585, 1280, 720), "right", v_anchor="bottom"), 0))
    if (not rating or not rank or not button or button.score < .95 or button.text != "领取"
            or not button.inside(rect((1092, 630, 1166, 676), "right", v_anchor="bottom"))
            or not _gold_button(frame, button.point)
            or rows.all_text.count("领取") != 1 or PRICE_OR_CONFIRMATION.search(rows.all_text)
            or risk_words(words) or any(k in rows.all_text for k in ("升星", "升级", "解锁", "再抽", "商店"))):
        return
    pop = classify_common_popup(words, frame=frame, allow_settlement=True)
    if not pop or pop.kind != CommonPopupKind.SETTLEMENT_CONTINUE or pop.target != button.point:
        return
    reject_risk(Sample(frame, words, None, None), popup=pop)
    return button.point, (rating, rank)


def _pulsing_closed_badge(frame, point, *, require_glint=False):
    """A highlighted reward can certify an adjacent boundary, never a click."""
    from .vision import control_pixels, gold_reflection
    x, y = point
    if not (128 <= x <= frame.shape[1]-128 and 26 <= y <= frame.shape[0]-26):
        return False
    b, g, r = control_pixels(frame, frame[y-26:y+26,x-128:x+128]).astype("int16").transpose(2,0,1)
    # During the pulse saturated gold fades towards white. Require the same
    # warm ramp, bounded on all four sides by the purple card body.
    gold = (r >= 248) & (g >= 207) & (b < 212) & (r-g >= 5) & (g-b >= 33) & (abs(6*g-b-1290) <= 41)
    violet = (b > 72) & (r > 54) & (b-g > 42) & (r-g > 32)
    if min(violet[:2,24:-24].mean(),violet[-2:,24:-24].mean(),
           violet[10:42,3:8].mean(),violet[10:42,-8:-3].mean()) <= .74:
        return False
    inner = gold[11:41,28:228]
    if not require_glint:
        return inner.mean() >= .82
    # An oblique reflection sometimes wipes out both characters of 领取.
    # Only a read-only follow-up may discard such a frame and wait again.
    import numpy as np
    gleam = ((r >= 249) & (g >= 244) & (b >= 220) & (r >= g) & (g >= b))[11:41,28:228]
    # Measure the warm ramp on both sides of the text. The two dark
    # characters themselves have variable area as the highlight moves.
    warm = ((r >= 248) & (g >= 207) & (r >= g) & (g >= b)
            & (abs(6*g-b-1290) <= 41))[11:41,28:228]
    if (warm.mean() < .85
            or min(warm[:,:68].mean(), warm[:,-68:].mean()) < .97):
        return False
    # The shine can spread across both shoulders. A blank white rectangle
    # lacks both the remaining yellow tint and the strokes in the middle.
    band = np.s_[11:41,28:228]
    tint = g[band] > b[band]
    if (gold_reflection(b[band], g[band], r[band])
            and min(tint[:,:68].mean(), tint[:,-68:].mean()) >= .97
            and (~warm[:,68:-68]).mean() > .05):
        return True
    if inner.mean() < .67:
        return False
    centers = []
    for strip in (gleam[:7], gleam[11:18], gleam[-7:]):
        if not .055 < strip.mean() < .25:
            return False
        centers.append(np.nonzero(strip)[1].mean())
    return all(4 < right-left < 15 for left, right in zip(centers, centers[1:]))


def ended_right_card(frame, words, *, allow_pulse=False):
    """Read-only boundary for a final card replaced by a season reward, never a claim."""
    tab, neighbor = selected_tab_fractions(frame)
    if tab < .80 or neighbor > .35:
        return None
    return _right_card_layout(frame, words, allow_pulse=allow_pulse)


def _right_card_layout(frame, words, *, allow_pulse, obscured_tab=False, follow_up=False):
    """Card geometry alone. Does not verify which tab is selected."""
    from .mp_event_pool import UPPER_TITLES
    from .mp_hub import _countdown
    from .screen_evidence import words_in
    from .screen_risk import PRICE_OR_CONFIRMATION, risk_words, store_grid

    if not action_layout(frame) or risk_words(words) or store_grid(words, frame=frame):
        return None
    rows, dx, dy, bottom = _hub_context(words, frame)
    missing = follow_up and "领取" not in rows.all_text
    if (any(rows.all_text.count(t) != 1 for t in ("赛事结束", "奖励已就绪"))
            or (not missing and rows.all_text.count("领取") != 1)
            or PRICE_OR_CONFIRMATION.search(rows.all_text)
            or (not obscured_tab and not rows.unique(
                (664+dx, 612+bottom, 915+dx, 710+bottom), {"多人", "多人游戏"}, .85))):
        return None
    world = rows.unique((140+dx, 430+dy, 580+dx, 480+dy), {"世界系列赛"}, .92)
    if not world:
        return None
    for centers in ((497,783), (355,640,925), (211,497,783,1067)):
        if abs(world.x-centers[0]-dx) < 19:
            break
    else:
        return None
    x, left = centers[-1]+dx, centers[0]+dx
    if (not rows.unique((left-50, 388+dy, left+51, 439+dy), set(UPPER_TITLES), .90)
            or not _countdown(words_in(rows, (left-54, 64+dy, left+55, 125+dy), .90))
            or not rows.unique((x-42, 64+dy, x+43, 125+dy), {"赛事结束"}, .92)
            or not rows.unique((x-49, 463+dy, x+50, 503+dy), {"奖励已就绪"}, .92)):
        return None
    button = rows.unique((x-18, 507+dy, x+19, 549+dy), {"领取"}, .95)
    if missing:
        if not _pulsing_closed_badge(frame, (x,527+dy), require_glint=True):
            return None
        # A diagonal shine may cover just one half of 领取. Only a pending
        # review can discard such a frame. This is never a button target.
        fragments = list(rows.region((x-118,505+dy,x+119,550+dy), 0))
        if fragments:
            if len(fragments) != 1:
                return None
            fragment = fragments[0]
            offset = {"领":-10, "取":10}.get(fragment.text)
            if (offset is None or fragment.score < .90 or abs(fragment.x-x-offset) > 4
                    or abs(fragment.y-527-dy) > 4 or not 14 <= fragment.width <= 26
                    or not 14 <= fragment.height <= 27):
                return None
            button = fragment
    elif not button or not (_gold_button(frame, button.point)
                            or (allow_pulse and _pulsing_closed_badge(frame, button.point))
                            or (follow_up and _pulsing_closed_badge(frame, button.point, require_glint=True))):
        return None
    if (any(w != button for w in rows.region((x-118, 505+dy, x+119, 550+dy), 0))
            or any(w.text.startswith(("赛区", "对决", "擂台")) for w in rows.region(
                (x-125, 75+dy, x+126, 493+dy), 0))):
        return None
    # Return a layout key only. Never expose the button coordinates to an action.
    return len(centers)


def season_cards(frame, words, *, allow_pulse=False):
    """When season results hide both series titles, bind each claim to its own column.

    This is layout evidence only. Never expose an ended card as a race entry.
    """
    from .mp_event_screen import _countdown
    from .screen_evidence import words_in
    if not action_layout(frame):
        return ()
    rows, dx, dy, bottom = _hub_context(words, frame)
    if ("奖励已就绪" not in rows.all_text or "周末" in rows.all_text
            or not rows.unique((665+dx, 605+bottom, 908+dx, 720+bottom), {"多人", "多人游戏"}, .85)):
        return ()
    tab, club = selected_tab_fractions(frame)
    if tab < .80 or club > .35:
        return ()
    arena = rows.unique((30+dx, 355+dy, 1250+dx, 492+dy), {"对决", "擂台"}, .90)
    if (not arena or abs(arena.x-925-dx) > 24 or abs(arena.y-415-dy) > 16
            or not _countdown(words_in(rows, (870+dx, 64+dy, 981+dx, 126+dy), .90))
            or not rows.unique((878+dx, 430+dy, 971+dx, 480+dy), {"赛区V", "赛区IV"}, .90)):
        return ()
    cards = []
    for slot, x in columns(arena.x, dx).items():
        area = (x-125, 64+dy, x+126, 565+dy)
        local = list(rows.region(area, 0))
        end = rows.unique((x-42, 65+dy, x+43, 125+dy), {"赛事结束"}, .90)
        if not end:
            # After a claim the other column can already show the new season.
            title = "世界系列赛" if slot is None else "大师系列赛"
            if (not rows.unique((x-48, 430+dy, x+49, 485+dy), {title}, .90)
                    or any(w.text in {"领取", "赛事结束", "奖励已就绪"} for w in local)):
                return ()
            continue
        button = rows.unique((x-20, 507+dy, x+21, 548+dy), {"领取"}, .95)
        if (not button or not rows.unique((x-48, 464+dy, x+49, 504+dy), {"奖励已就绪"}, .90)
                or any(w != end and w.y < 125+dy and any(k in w.text for k in ("小时", "分", "天")) for w in local)
                or any(w != button and 504+dy <= w.y <= 550+dy for w in local)
                or not (_gold_button(frame, button.point)
                        or (allow_pulse and _pulsing_closed_badge(frame, button.point)))):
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
        self.stage = ""
        self.collected = set()
        self.placement = self.award = None

    def observe(self, frame, words, result):
        from .common_popups import hub_reference
        from .gauntlet_guard import Sample
        from .screen_risk import PRICE_OR_CONFIRMATION, risk_words
        from .screen_evidence import merged
        if result[0] in ("recheck_price", "bottom_notice", "animation"):
            return result
        text = merged(words)
        if "联赛奖励" in text or "排名奖励" in text:
            claim_key = "rank_claim" if "排名奖励" in text else "league_claim"
            offer = league_award(frame, words, kind="rank" if claim_key == "rank_claim" else "league")
            if not offer:
                return "unknown", None
            point, receipt = offer
            if ((self.placement and self.placement != receipt[1])
                    or (self.award and self.award != receipt)
                    or (self.before and not self.pending)):
                raise Halt("event_screen_changed")
            self.award = receipt
            return claim_key, point
        if self.award and result[0] == "showcase":
            return result
        cards = season_cards(frame, words)
        if not cards and not self.pending:
            if self.before or "奖励已就绪" in text:
                return "unknown", None
            return result
        if not cards and result[0] not in ("ready", "tab"):
            return "unknown", None
        reference = hub_reference(frame, words)
        if not reference:
            return "unknown", None
        if PRICE_OR_CONFIRMATION.search(text) or risk_words(words):
            raise Halt("popup:unverified_spend")
        require_clear(Sample(frame, words, None, None))
        if self.pending:
            if any(card.claim_key == self.pending for card in cards):
                return "animation", None
            if (not cards and not read_hub(words, frame=frame)) or (self.before and any(
                    reference[-1][key] < value for key, value in self.before[-1].items())):
                raise Halt("popup:unverified_spend")
            self.pending = self.before = None
            self.stage = ""
            self.placement = self.award = None
        if not cards:
            return result
        if self.before and reference != self.before:
            raise Halt("popup:unverified_spend")
        if any(card.claim_key in self.collected for card in cards):
            raise Halt("导航页面循环")
        self.before = reference
        card = cards[0]
        evidence, _, dy, _ = _hub_context(words, frame)
        rank = _placement(evidence, card.x, 381+dy)
        if self.placement and self.placement != rank:
            return "unknown", None
        self.placement = rank
        return card.claim_key, card.claim

    def sent(self, key):
        if key in ("league_claim", "rank_claim"):
            self.pending = self.pending or key  # resumed at the final-placement page
            self.stage = key
            return
        self.pending = key
        self.stage = key
        self.collected.add(key)


def closed_cards(words, *, frame=None):
    """Require column identity independently of the ended label. Never bind the duel card."""
    if frame is not None and not action_layout(frame):
        return {}
    rows, dx, dy, base = _hub_context(words, frame)
    arena = rows.unique((860+dx, 365+dy, 1150+dx, 467+dy), {"对决", "擂台"}, .90)
    if not arena or not rows.unique((665+dx, 605+base, 908+dx, 720+base), {"多人", "多人游戏"}, .85):
        return {}
    centers = columns(arena.x, dx)
    cards = {}
    for slot, x in centers.items():
        def label(names, top, bottom, width=48):
            return rows.unique((x-width, top+dy, x+width, bottom+dy), names, .90)
        if not label({"赛事结束"}, 65, 125):
            continue
        if any("小时" in w.text or "分" in w.text or "天" in w.text for w in rows.region((x-100, 65+dy, x+100, 125+dy), 0)):
            continue
        if slot is Event.WEEKEND:
            identity = label({slot.value}, 155, 305)
        elif slot is Event.TRIAL:
            identity = label({slot.value}, 155, 439)
        else:
            identity = read_hub(rows, frame=frame)
        if not identity:
            continue
        ready = label({"奖励已就绪"}, 464, 504)
        button = label({"领取"}, 507, 548, 20)
        cards[slot] = ClosedCard(slot, x, button.point if ready and button else None)
    if frame is not None:
        for card in season_cards(frame, words, allow_pulse=True):
            cards.setdefault(card.slot, card)
    return cards


def claim_weekend(nav, events):
    """Only one click, then require a stable three-card hub and non-decreasing balances."""
    from .mp_workflows import milestone_events
    guard = nav.guard
    before = nav.wallet
    if Event.WEEKEND not in nav.closed or not before or Event.WEEKEND in events:
        raise Halt("周末奖励状态未确认")
    from .vision import stable_control
    from .viewport import snapshot_canvas
    previous = previous_frame = None
    for attempt in range(2):
        if attempt:
            guard.wait(.35)
        sample = guard.read("weekend_reward_check")
        require_clear(sample)
        cards = closed_cards(sample.words, frame=sample.frame)
        card = cards.get(Event.WEEKEND)
        if (not card or not card.claim or set(cards) != nav.closed
                or milestone_events(sample.words, frame=sample.frame) != events or (sample.blue, sample.coins) != before):
            raise Halt("周末奖励或余额发生变化，未领取")
        if not _gold_button(sample.frame, card.claim):
            raise Halt("周末领取按钮未确认")
        x, y = card.claim
        if previous and (max(abs(old-new) for old, new in zip(previous, card.claim)) > 3
                         or not stable_control((previous_frame, sample.frame), (y-16, x-100, 200, 32))):
            raise Halt("周末领取按钮位置变化")
        previous, previous_frame = card.claim, snapshot_canvas(sample.frame)
    guard.check()
    guard.tap(previous, "claim_weekend_reward")
    stable = None
    for _ in range(12):
        guard.wait(.55)
        sample = guard.read("weekend_reward_return")
        require_clear(sample)
        rows, dx, dy, _ = _hub_context(sample.words, sample.frame)
        if (not action_layout(sample.frame)
                or not rows.unique((890+dx, 365+dy, 960+dx, 466+dy), {"对决", "擂台"}, .90)
                or "周末" in rows.all_text or milestone_events(sample.words, frame=sample.frame) != events
                or set(closed_cards(sample.words, frame=sample.frame)) != nav.closed - {Event.WEEKEND}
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
