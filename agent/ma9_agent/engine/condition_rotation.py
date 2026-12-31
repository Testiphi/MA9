"""Condition races share the carousel but never a ticket authority or a completed flag."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import re

import cv2

from .. import daily_event_screen as screen
from ..screen_evidence import compact
from ..screen_probe import fresh_read
from ..viewport import capture_overlay, layout_of_frame
from .car_picker import PickerResult, PickerStatus
from .canvas_gestures import settled_frame
from .chart import Fail, Finish, Go, Press, Wait
from .daily_condition_parser import CarTimedStopLoss, condition_header, is_excluded_condition_title, read_header_text
from .daily_event_pages import match_gallery_daily_entry
from .evidence import Car, Control, Risk
from .gallery_semantics import safe_card_body
from .gateway import Effect
from .live_events import DEFAULT_LIVE_EVENTS, LiveEventsRules
from .menu_evidence import button_risk, navigation_blocked
from .classic_selection import switch_detail_touchdrive_on
from .recovery import Fault
from .solo_memo_and_priority import should_skip_solo_event, observe_vehicle

from . import event_runtime as events

TRIAL, DEBUT = (next((ev.identity for ev in DEFAULT_LIVE_EVENTS.events if ev.suffix == suffix), "")
                for suffix in ("试驾赛事", "惊艳亮相"))


def event_title(text: str, rules: LiveEventsRules = DEFAULT_LIVE_EVENTS) -> str:
    """Fold whitespace and punctuation without truncating distinct event suffixes."""
    title = condition_header(text).upper().replace("：", ":")
    if is_excluded_condition_title(title):
        return ""
    return rules.resolve_title(title)


def _gallery_title(obs):
    bounds = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((38, 174, 1020, 280), "left", v_anchor="top")
    return read_header_text(obs.rows, bounds, .75).upper()


def _selectable(seen, control):
    return (seen.page == "daily_gallery" and fresh_read(seen)
            and not seen.facts.get("guide") and not navigation_blocked(seen)
            and not button_risk(seen.obs, control.point, size=control.size, artwork=control.label == "预览"))


@dataclass
class ConditionRotation:
    """One task's carousel and per-event reward tracking. The active event may still have work."""
    completed: set[str]
    exhausted: set[str]
    keyword: str = ""
    rules: LiveEventsRules = DEFAULT_LIVE_EVENTS
    played: set[str] = field(default_factory=set)
    closed: set[str] = field(default_factory=set)
    report: dict = field(default_factory=dict)
    checked_sibling: bool = False
    plans: dict = field(default_factory=dict)
    depleted: dict[str, set[str]] = field(default_factory=dict)
    current: str = ""
    parked: str = ""
    pending: str = ""
    scanned: bool = False
    prefer_neighbour: bool = False

    def accepts(self, identity: str) -> bool:
        return bool(identity and identity != self.parked and identity not in self.completed | self.exhausted | self.closed
                    and (not self.keyword or self.keyword in identity))

    def visit(self, memo, now):
        if not now.facts.get("title"):
            return Wait("condition_title_unreadable")
        identity = event_title(now.facts.get("title"), self.rules)
        if (not identity or not self.accepts(identity) or should_skip_solo_event("condition", identity, port=memo.port)
                or self.pending and self.pending != identity
                or memo.surveyed and memo.event_identity != identity):
            self.pending = ""
            memo.surveyed = None
            self.prefer_neighbour = True
            return Press("返回", Effect.BACK, then="approach")
        self.pending = ""
        if identity not in self.plans:
            self.plans[identity] = memo.stop_loss if not self.plans else CarTimedStopLoss()
        memo.stop_loss = self.plans[identity]
        self.current = memo.event_identity = identity
        return None

    def record(self, memo, outcome):
        """Only an observed goal or an empty garage retires a card. Never retire it for a global ticket shortage."""
        identity = memo.event_identity
        if not identity or outcome.kind != "finished":
            return False
        reason = outcome.facts.get("reason")
        siblings = self.rules.pair_siblings(identity)
        if outcome.result == "round":
            self.played.add(identity)
            if (not self.keyword and not self.checked_sibling and siblings and not self.parked
                    and siblings - (self.played | self.completed | self.exhausted)):
                self.checked_sibling = True
                self.parked = identity
                self.prefer_neighbour = True
            elif identity != self.parked:
                self.parked = ""
            return False
        if outcome.result not in ("empty", "goal", "closed") or reason in ("tickets_exhausted", "insufficient_tickets", "refill_unavailable"):
            return False
        if (outcome.result == "empty" and memo.plan and memo.plan.priority_cars and not memo.plan.general_pending
                and reason == "no_car_with_fuel" and not outcome.facts.get("waiting_selected")
                and getattr(memo, "board_visible", False)):
            # One visible car may be drained while a different car has goals beyond the viewport.
            self.depleted.setdefault(identity, set()).update(memo.plan.priority_cars)
            return True
        {"goal": self.completed, "empty": self.exhausted, "closed": self.closed}[outcome.result].add(identity)
        self.parked = ""
        self.prefer_neighbour = True
        if reason == "no_more_obtainable_rewards":
            self.report["condition_stop_reason"] = reason
        return not self.keyword and (bool(siblings) or self.scanned or outcome.result == "goal")

    def available(self, identity, cards):
        skipped = self.depleted.get(identity, set())
        return tuple(c for c in cards if not c.car or c.car not in skipped)

    def advance(self, memo, outcome, journal):
        more = self.record(memo, outcome)
        self.report.update(completed_condition_events=sorted(self.completed),
                           exhausted_condition_events=sorted(self.exhausted),
                           played_condition_events=sorted(self.played))
        if memo.event_identity:
            journal("condition_card", target=self.tag(memo.event_identity), result=outcome.result,
                    zero_reward_streak=memo.stop_loss.zero_reward_streak)
        if more:
            memo.port._inspected_tiles.clear()
            memo.port._sweep.reset()
        return more

    def tag(self, identity):
        return self.rules.tag(identity)

    def _enter(self, obs, port=None):
        raw = _gallery_title(obs)
        title = event_title(raw, self.rules)
        if title:
            if (not self.accepts(title) or should_skip_solo_event("condition", title, port=port)
                    or not self.keyword and not self.rules.is_known_identity(title)
                    and not self.rules.has_condition_keyword(title) and not title.startswith("独家赛事:")):
                return None
        elif self.prefer_neighbour or not (self.rules.matches_gallery_prefix(raw) and "巅峰" not in obs.text
                  and "排名" not in obs.text and not is_excluded_condition_title(raw)):
            return None
        directory = getattr(port, "_ev_dir", None)
        ctrl = match_gallery_daily_entry(obs, images=directory.parent if directory else None)
        if ctrl:
            return ctrl, title
        return None

    def _preview(self, port, obs):
        if port._ev_dir is None:
            return None
        frame = obs.frame
        layout = layout_of_frame(frame)
        y = round(layout.y_to_canvas(575, "bottom"))
        entry = obs.button({"进入"}, (25, 622, 1255, 710), anchor="stretch", v_anchor="bottom")
        current = entry.point[0] if entry else None
        timers = [(w.x, w.y, w.text) for w in obs.evidence.words
                  if w.score >= .80 and re.fullmatch(r"\d{1,2}天\d{1,2}小时", w.text)]
        title_clocks = {text for _, py, text in timers if py < y - 250}
        choices = []
        for x, trial, tile in screen.gallery_choices(frame, port._ev_dir, "condition", port._inspected_tiles,
                                                     allow_slots=port._sweep.edges > 0, rows=obs.rows):
            if not port._sweep.can_preview(x) or current and abs(x-current) < 100:
                continue
            if not safe_card_body(obs, (x, y)) or button_risk(obs, (x, y), size=(86, 56), artwork=True):
                port._sweep.unconfirmed = True
                continue
            # Prefer an adjacent trial after returning from a sibling. A slot never authorizes entry.
            same_clock = any(abs(px-x) < 56 and 44 <= y-py <= 131 and text in title_clocks
                             for px, py, text in timers)
            near = abs(current-x) if current and self.prefer_neighbour else 0
            choices.append(((not trial, not same_clock, near, x), x, tile))
        if not choices:
            return None
        _, x, tile = min(choices, key=lambda v: v[0])
        return Control("预览", (int(x), y), (86, 56), navigates=True), tile

    def _next(self, port, seen):
        if seen.page != "daily_gallery" or navigation_blocked(seen) or seen.facts.get("guide"):
            return None
        if active := self._enter(seen.obs, port):
            control, title = active
            if _selectable(seen, control):
                return control, title, None
            port._sweep.unconfirmed = True
        if tile := self._preview(port, seen.obs):
            control, art = tile
            if _selectable(seen, control):
                return control, "", art
            port._sweep.unconfirmed = True
        return None

    def seek(self, port, seen):
        host = port.host
        self.scanned = True
        if move := self._next(port, seen):
            control, title, image = move
            host.clock.sleep(.18)
            fresh = host.gateway.look(force_ocr=True, force_full=True)
            check = self._next(port, fresh)
            if not check or fresh.obs.seq <= seen.obs.seq or not control.same(check[0]) or check[1] != title:
                port._sweep.unconfirmed = True
                return True  # Observe the new position again before any input.
            if image is not None and (check[2] is None or image.shape != check[2].shape
                                      or cv2.absdiff(image, check[2]).mean() >= 12):
                return True
            ok = bool(host.tap(*check[0].point))
            host.gateway.foreign_input()
            if not ok:
                port.last_error_facts = {"phase": "gallery_input_unconfirmed"}
                return False
            if image is not None:
                port._sweep.preview_slots.append((control.point[0], ""))
                port._inspected_tiles.append(image.copy())
                self.prefer_neighbour = False
            else:
                self.pending = check[1] or title
                self.prefer_neighbour = False
            host.journal("condition_gallery", action="preview" if image is not None else "enter")
            host.clock.sleep(1.1)
            return True
        moved = port._sweep.scroll(host, seen, 520)
        if port._sweep.blocked:
            port.last_error_facts = {"phase": port._sweep.blocked}
        return moved

    def exhausted_search(self, port):
        if not port._sweep.complete or port._sweep.unconfirmed or port._sweep.blocked:
            return Fail(Fault.TRANSIENT, "gallery_search_unconfirmed")
        if self.parked:
            self.parked = ""
            port._inspected_tiles.clear()
            port._sweep.reset()
            return Go("approach")
        if self.played - (self.completed | self.exhausted | self.closed):
            return Fail(Fault.TRANSIENT, "gallery_search_unconfirmed")
        if self.completed or self.exhausted:
            counts = {"completed_events": len(self.completed), "exhausted_events": len(self.exhausted)}
            if not self.exhausted and "condition_stop_reason" in self.report:
                counts["reason"] = self.report["condition_stop_reason"]
            return Finish("empty" if self.exhausted else "goal", counts)
        return Finish("closed", {"reason": "condition_not_found"})


def _board_strip(frame):
    layout = layout_of_frame(frame)
    a, b, c, d = layout.bounds_ltrb_to_canvas((86, 302, 1194, 587), "stretch", v_anchor="center")
    return cv2.resize(frame[b:d, a:c], (192, 48), interpolation=cv2.INTER_AREA)


def _board_view(seen, identity, rules: LiveEventsRules = DEFAULT_LIVE_EVENTS):
    """A sweep can read only the middle of the unchanged rewards panel."""
    if (seen.page != "condition_event_hub" or event_title(seen.facts.get("title"), rules) != identity
            or not seen.complete or seen.obs.ocr_reused or navigation_blocked(seen)
            or seen.facts.get("pass_locked") or "选车" not in seen.read.controls):
        return None
    frame = seen.obs.frame
    layout = layout_of_frame(frame)
    left = layout.point_to_canvas((315, 374), "center", v_anchor="center")
    right = layout.point_to_canvas((863, 374), "center", v_anchor="center")
    if ((box := capture_overlay(frame)) and box[0] < right[0]+30 and box[2] > left[0]-30
            and box[1] < left[1]+32 and box[3] > left[1]-32):
        return None
    return left, right, _board_strip(frame)


def inspect_condition_board(run):
    """A completed viewport is not a completed event. Stop scanning on the first usable goal."""
    memo, cards = run.memo, {}
    port, identity = memo.port, memo.event_identity
    rules = port.condition_rotation.rules
    host = port.host
    seen = host.gateway.look(force_full=True)
    for direction in (1, -1):
        stationary = 0
        for _ in range(18):
            view = _board_view(seen, identity, rules)
            if view is None:
                return Go("hub")  # Re-enter the regular modal and account handlers.
            for card in port.condition_rotation.available(identity, seen.facts.get("cards", ())):
                cards[card.label] = card
            if any(c.actionable and not memo.stop_loss.is_blocked(c.car) for c in cards.values()):
                memo.surveyed = port.condition_rotation.available(identity, seen.facts["cards"])
                return Go("hub")
            if stationary >= 2:
                break
            left, right, before = view
            start, end = (right, left) if direction > 0 else (left, right)
            ok = port._swipe_canvas(start, end, 535)
            host.gateway.foreign_input()
            if not ok:
                return Fail(Fault.INPUT, "condition_swipe_failed")
            if settled_frame(host.gateway.observer, host.clock, _board_strip) is None:
                return Go("hub")
            seen = host.gateway.look(force_full=True)
            after = _board_view(seen, identity, rules)
            if after is None:
                return Go("hub")
            moved = cv2.absdiff(before, after[2]).mean() >= 3.
            stationary = 0 if moved else stationary+1
            run.log("condition_gallery", action="scroll_next" if direction > 0 else "scroll_prev", sent=True)
        else:
            return Fail(Fault.TRANSIENT, "condition_scroll_unsettled")
    if port.condition_rotation.depleted.get(identity):
        return Finish("empty", {"reason": "all_matching_cars_drained"})
    if not cards:
        return Fail(Fault.TRANSIENT, "condition_cards_unreadable")
    memo.surveyed = tuple(cards.values())
    return Go("hub")


def condition_open(run, facts, decision, balance):
    """One dispatched Open may already take a prescribed trial straight to the HUD."""
    memo = run.memo
    if not isinstance(decision, Press) or decision.control != "选车":
        return decision
    identity = memo.event_identity

    def opened(checked, sent):
        if sent and identity and checked.get("title") == facts.get("title"):
            cost = checked.get("ticket_cost")
            if cost is None:
                cost = facts.get("ticket_cost")
            memo.opening = (identity, run.purse.session, balance, cost, checked.get("tickets"))

    return replace(decision, on_dispatch=opened)


def condition_in_race(run, now):
    """Account for an observed direct start. Never send a second input to reconstruct one."""
    from .ledger import PRESSED

    memo = run.memo
    opening = getattr(memo, "opening", None)
    if (not opening or memo.preview or not memo.hub_seen or run.launched or run.race or run.permit
            or not fresh_read(now) or now.risk.level > Risk.NOUN or now.raw.level > Risk.NOUN):
        return Wait("condition_direct_unconfirmed")
    identity, session, before, cost, tickets = opening
    if not identity or identity != memo.event_identity or session != run.purse.session:
        return Wait("condition_identity_changed")
    if type(cost) is not int or cost not in (1, 2):
        cost = getattr(memo, "detail", {}).get("price")
    if type(cost) is not int or cost not in (1, 2):
        cost = None  # A missing counter is not proof of a one-ticket debit.
    ledger = memo.port.host.ledger
    run.purse.check(before)
    permit = ledger.reserve(run.job, session=session, before=before, event_identity=identity,
                            price=cost, tickets=tickets, direct_condition=True)
    ledger.arm(permit)
    run.permit, run.start, run.launched = permit, permit.entry.id, True
    run.saw(PRESSED, observed_after_open=True)
    memo.join_running = now.page == "race"
    run.log("condition_direct_start", page=now.page, ticket_cost=cost)
    return Go("drive")


def direct_condition_car(run, now):
    """The trial skips the garage. Only a rule-declared prescribed car may bypass the picker."""
    memo = run.memo
    rot = getattr(memo.port, "condition_rotation", None)
    rules = rot.rules if rot is not None else DEFAULT_LIVE_EVENTS
    book = events.lookup(getattr(memo.port, "host", None), "daily_conditional", memo.event_identity)
    prescribed_car = (book["match"].get("direct_prescribed_car") if book else
                      rules.direct_prescribed_car(memo.event_identity))
    from .daily_event_flow_helpers import ticket_shortage
    if empty := ticket_shortage(run, now, "price"):
        return empty
    if not memo.hub_seen or not prescribed_car:
        return Press("返回", Effect.BACK, then="approach")
    if "规定车辆" not in now.obs.text or navigation_blocked(now):
        return Wait("condition_detail_obscured")
    if getattr(memo, "opening", None) and fresh_read(now) and now.risk.level <= Risk.NOUN:
        memo.detail = dict(now.facts)
    car = Car.of(now.facts)
    if book and (floor := book["car_policy"]["min_score"]) and (type(car.score) is not int or car.score < floor):
        return Finish("empty", {"reason": "score_below_threshold"})
    if car.fuel == 0:
        return Finish("empty", {"reason": "no_car_with_fuel"})
    if now.facts.get("touchdrive") is False:
        if not switch_detail_touchdrive_on(memo.port.host):
            return Fail(Fault.TRANSIENT, "touchdrive_unconfirmed")
        return Wait("touchdrive_changed")
    if now.facts.get("playable") is not True or "票券发车" not in now.read.controls:
        return Wait("waiting_for_prescribed_car")
    if type(car.fuel) is not int or car.fuel <= 0:
        return Wait("condition_fuel_unreadable")
    observe_vehicle(memo.port, tank=car.tank)  # A prescribed loaner alone does not prove ownership.
    facts = {"vehicle_title": prescribed_car, "score": car.score, "fuel": car.fuel, "tank": car.tank}
    memo.selection = PickerResult(PickerStatus.READY, "prescribed", car=car, facts=facts)
    memo.port._last_car_facts = facts
    run.log("choice", choice="ready", reason="prescribed", score=car.score, fuel=car.fuel)
    return Go("launch")
