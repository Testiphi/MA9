"""Hands-free D/C/B/A/S open-cup rotation helper for ``daily.cups`` (``cups_all``)."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Any, Callable, Mapping

from .car_picker.column_memory import _MINUTES
from .chart import Fail, Finish, Outcome
from .recovery import Fault

ALL_CUP_GRADES: tuple[str, ...] = ("D", "C", "B", "A", "S")
_GLOBAL_STOP_REASONS = frozenset({"tickets_exhausted", "insufficient_tickets", "refill_unavailable"})


def _ordered_grades(grades):
    selected = {str(g).strip().upper() for g in grades}
    ordered = tuple(g for g in ALL_CUP_GRADES if g in selected)
    if not ordered:
        raise ValueError("未选择有效杯赛级别")
    return ordered


def selected_grades(options):
    grades = options.get("cup_grades")
    return _ordered_grades(grades) if isinstance(grades, (list, tuple, set, frozenset)) and grades else ()


def farm_packs(port):
    return (getattr(port, "options", None) or {}).get("cups_continue_for_packs") is True


def cup_picker(port, grade, pending, slots, drained):
    from .car_picker import DailyEventCarPolicy
    from .solo_memo_and_priority import SoloCards as CardReader

    packs = not pending and farm_packs(port)
    if packs and grade not in ALL_CUP_GRADES:
        raise ValueError("刷包前须确认杯赛级别")
    policy = DailyEventCarPolicy(priority_cars=pending, slot_order=slots, drained_ids=drained,
                                 allow_any_fallback=packs, prefer_highest_score=packs, strict_priority_order=False)
    return policy, CardReader(port._catalog_root, grade_filter=grade if grade in ALL_CUP_GRADES else None, event_grid=True)


def cup_goals(run, now, grade):
    """Keep ticket grants tied to the observed grade. Pack-only rounds never buy tickets."""
    from .chart import Wait
    from .daily_event_refill import prepare_if_allowed
    from .evidence import Risk

    memo, facts = run.memo, now.facts
    if grade not in ALL_CUP_GRADES:
        return Wait("cups_goals_unreadable")
    if getattr(getattr(now, "risk", None), "level", Risk.CLEAR) >= Risk.OFFER:
        return Wait("cups_overlay")
    run.purse.monitor(facts)
    cost, tickets = facts.get("ticket_cost"), facts.get("tickets")
    if cost is not None and (type(cost) is not int or cost != 1):
        return Fail(Fault.SPENDING, "unexpected_cup_ticket_cost")
    if type(tickets) is int and tickets < 1 and getattr(memo.port, "ticket_refiller", None) is None:
        from .daily_event_flow_helpers import ticket_shortage
        return ticket_shortage(run, now) or Wait("cups_tickets_unreadable")
    if not facts.get("goals"):
        return Wait("cups_goals_unreadable")
    goals = tuple(facts["goals"])
    pending = tuple(g.car for g in goals if g.pending and not getattr(g, "locked", False)
                    and g.car in facts.get("pending_cars", (g.car,)) and g.car not in memo.skipped_cars)
    if not pending and not farm_packs(memo.port):
        if (len(goals) == 3 and all(not g.pending and g.total > 0 and g.done == g.total for g in goals)
                and not getattr(memo, "preview", False)):
            from .solo_memo_and_priority import record_event_memo
            record_event_memo("cups", "cup_" + grade.lower(), "reward_exhausted", port=memo.port)
        return Finish("goal", dict(reason="cup_goals_completed", grade=grade))
    if not pending and (type(tickets) is not int or not 0 <= tickets <= 10 or cost is None):
        return Wait("cups_tickets_unreadable")
    if type(tickets) is int and tickets < 1:
        ref = getattr(memo.port, "ticket_refiller", None)
        free_only = ref is not None and getattr(ref, "scope", ())[3:4] == ("free",)
        if ((not pending and not free_only) or memo.target_grade not in (grade, "cups")
                or not prepare_if_allowed(run, now, grade, grade)):
            return Finish("empty", dict(reason="insufficient_tickets", grade=grade, tickets=tickets, ticket_cost=1))
    memo.event_identity = memo.grade = grade
    memo.before_goals, memo.pending_cars = goals, pending
    memo.farming_packs = not pending
    memo.rotation_track, memo.ticket_cost = facts.get("rotation_track"), 1
    if type(tickets) is int:
        memo.tickets_before = tickets
    return None


def cup_preview(frame, directory, grade, inspected, allow_slots, rows):
    """Generic timer hits can land on the selected poster. Only preview shield-like bodies."""
    from .. import daily_event_screen as screen
    from .evidence import Observation
    from .gallery_semantics import footer_faces, loot_clock

    obs = Observation(0, 0., frame, tuple(rows))
    for choice in screen.gallery_choices(frame, directory, grade, inspected, allow_slots=allow_slots, rows=rows):
        x, matched, tile = choice
        if any(l <= x < l+w for gold in (False, True) for l, _, w, _ in footer_faces(frame, gold=gold)):
            continue
        if matched:
            return choice
        # Faded class shields still have a silver field on both sides of the letter.
        silver = (tile.min(axis=2) > 140) & (tile.max(axis=2)-tile.min(axis=2) < 40)
        mid = silver.shape[1]//2
        if loot_clock(obs, x) and min(silver[:, :mid].mean(), silver[:, mid:].mean()) > .32:
            return choice
    return None


def safe_cup_entry(obs, button):
    """A neighbouring gold claim can glow green. Bind the face to the actual Enter word."""
    from .gallery_semantics import footer_faces
    from .menu_evidence import button_risk

    face = None
    if "领取" in obs.text:
        x, y = button.point
        matches = [box for box in footer_faces(obs.frame)
                   if box[0] <= x < box[0]+box[2] and box[1] <= y < box[1]+box[3]]
        if len(matches) != 1:
            return False
        face = matches[0]
    return not button_risk(obs, button.point, label=button.label, button_rect=face)


def cup_panels(obs):
    """Bind each of the three win conditions to a complete physical reward card."""
    from ..viewport import action_layout
    from .hunt_objectives_geometry import locate_panels

    layout = action_layout(obs.frame)
    if not layout or not layout.is_ultrawide:
        return ()
    panels, _, _ = locate_panels(obs.frame, layout)
    left = max(0, layout.active_left + layout.safe_inset_left)
    right = min(layout.canvas_width, layout.active_right - layout.safe_inset_right)
    if len(panels) < 3 or not 0 <= panels[0].left - left <= .75*panels[0].width or panels[2].right > right:
        return ()
    return panels[:3]


def pending_cup_cars(obs, goals):
    from .. import daily_event_screen as screen
    from ..n74_cards import badge
    from ..viewport import layout_of_frame

    panels = obs.once(cup_panels)
    layout = layout_of_frame(obs.frame)
    centers = [p.cx for p in panels] or [screen.cup_column(layout, x)[0] for x in (224, 523, 822)]
    return tuple(g.car for g, x in zip(goals, centers) if g.pending and badge(obs.frame, x) != "red")


def cup_earned_card(obs, directory, panel):
    """Bind a paid-out token reward to its own tick, fraction and matching amount."""
    from .. import daily_event_screen as screen
    from ..viewport import action_layout
    from .hunt_objectives_geometry import progress_tone

    if progress_tone(obs.frame, panel) != "complete":
        return None
    amount = screen.text_in(obs.rows, panel.rect(.28, .48, .72, .62), .83)
    caption = screen.text_in(obs.rows, panel.rect(.15, .016, .85, .16), .8)
    if not re.fullmatch(r"[1-9]\d{0,2}", amount) or caption != amount+"蓝币":
        return None
    counter = panel.rect(.34, .62, .66, .76)
    count = screen.text_in(obs.rows, counter, 0)
    match = re.fullmatch(r"[/√✓✔Vv]?([1-9]\d?)/\1", count)
    if not match or int(match[1]) > 50 or screen.text_in(obs.rows, counter, .8) != count:
        return None
    threshold = .88 if action_layout(obs.frame).is_ultrawide else .92
    if screen.match(obs.frame, directory, "earned_token", panel.rect(.2, .06, .8, .55), threshold):
        return int(match[1]), int(amount)
    return None


def cup_pass_note(obs, read_line):
    """Recheck a blurred pass name through the full static footnote proof."""
    from ..screen_risk import auto_claim_footnote_rows
    from ..screen_evidence import compact, confidence, only

    if not callable(read_line):
        return []
    candidates = [row for row in obs.rows if confidence(row) >= .85 and re.fullmatch(
        r"在活动期间购买至(?![元币价购付充券])[\u4e00-\u9fff]通行证,?", compact(row.get("text")))]
    if len(candidates) != 1:
        return []
    note = candidates[0]
    if len(note.get("box") or ()) != 4 or "至尊通行证" in compact(note["text"]):
        return []
    x, y, w, h = note["box"]
    for pad in (round(h*.08), round(h*.16)):
        roi = x-pad, y-pad, w+2*pad, h+2*pad
        if pad <= 0 or min(x, y) < pad or x+w+pad > obs.frame.shape[1] or y+h+pad > obs.frame.shape[0]:
            return []
        line = only(read_line(obs.frame, roi) or ())
        if (not line or confidence(line) < .90 or tuple(line.get("box") or ()) != roi
                or not re.fullmatch("在活动期间购买至尊通行证,?", compact(line.get("text")))):
            return []
    normalized = dict(note, text=line["text"])
    rows = [normalized if r is note else r for r in obs.rows]
    return [note] if normalized not in auto_claim_footnote_rows(rows, obs.frame) else []


def aligned_cup_goals(obs, directory, vehicles, grade, reread):
    """Keep prize, counter and rule in the same column even when card pitch changes."""
    from .. import daily_event_screen as screen
    from ..screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND
    from .daily_condition_parser import read_header_text

    def model(rows, area):
        raw = screen.text_in(rows, area, 0).upper()
        if CRITICAL.search(raw) or PRICE_OR_CONFIRMATION.search(raw) or SPEND.search(raw):
            return None
        rule = re.fullmatch(r"使用该车辆赢得比赛:?(.+)", read_header_text(rows, area, .75))
        return rule[1] if rule else None

    goals = []
    for panel in obs.once(cup_panels):
        area = panel.rect(.005, .78, .995, .98)
        name = model(obs.rows, area)
        car = screen.identify(name, vehicles, grade) if name else None
        if name and not car and reread and not screen.identify(name, vehicles):
            x, y, right, bottom = area
            local = model(reread((x, y, right-x, bottom-y)), area)
            if local and screen.vehicle_key(local) == screen.vehicle_key(re.sub(r"[\u3400-\u9fff]", "", name)):
                car = screen.identify(local, vehicles, grade)
        if not car or any(g.car == car for g in goals):
            return ()
        earned = cup_earned_card(obs, directory, panel)
        if earned:
            goals.append(screen.Goal(car, earned[0], earned[0], earned[1]))
            continue
        if not screen.match(obs.frame, directory, "token", panel.rect(.2, .06, .8, .55), .88):
            return ()
        counter = panel.rect(.22, .62, .78, .79)
        pair = screen.fraction(obs.rows, counter)
        amount = screen.text_in(obs.rows, panel.rect(.28, .48, .72, .62), .83)
        if (not pair or not 0 <= pair[0] < pair[1] <= 50 or not re.fullmatch(r"[1-9]\d{0,2}", amount)
                or any(re.search(r"\d", w.text) and w.text != f"{pair[0]}/{pair[1]}"
                       and not (w.score < .3 and w.text.isdecimal() and w.x < panel.cx-.05*panel.width
                                and w.width < .08*panel.width)
                       for w in obs.evidence.region(counter, 0))):
            return ()
        goals.append(screen.Goal(car, *pair, int(amount)))
    return tuple(goals)


@dataclass
class CupsRotation:
    """Tracks completed/exhausted cup grades across one ``cups_all`` sweep.

    Retires a cup grade only on an observed cup-level completion/exhaustion
    (all goals done, pass-locked, all pending cars skipped, or class garage
    out of fuel). Never retries other cups on a global ticket shortage.
    """

    completed: set[str] = field(default_factory=set)
    exhausted: set[str] = field(default_factory=set)
    played: set[str] = field(default_factory=set)
    report: dict[str, Any] = field(default_factory=dict)

    closed: set[str] = field(default_factory=set)
    cooling: dict[str, int] = field(default_factory=dict)

    target_grades: tuple[str, ...] = ALL_CUP_GRADES
    remembered: set[str] = field(default_factory=set)

    def __post_init__(self):
        self.target_grades = _ordered_grades(self.target_grades)

    @property
    def excluded(self):
        return self.retired | (frozenset(ALL_CUP_GRADES) - set(self.target_grades))

    @property
    def retired(self) -> frozenset[str]:
        return frozenset(self.completed | self.exhausted | self.closed | self.remembered).intersection(self.target_grades)

    def accepts(self, grade: str | None) -> bool:
        return bool(grade and grade in self.target_grades and grade not in self.retired)

    def _sync_report(self) -> None:
        for name in ("completed", "exhausted", "closed", "played"):
            self.report[name + "_cup_grades"] = [g for g in self.target_grades if g in getattr(self, name)]

    def record(self, memo: Any, outcome: Outcome) -> bool:
        if outcome.kind != "finished":
            return False
        facts = outcome.facts if isinstance(outcome.facts, Mapping) else {}
        grade = str(getattr(memo, "grade", None) or facts.get("grade") or "").strip().upper()
        reason = facts.get("reason")
        if outcome.result == "round":
            if grade in self.target_grades:
                self.played.add(grade)
            return False
        if outcome.result not in ("goal", "empty", "closed") or reason in _GLOBAL_STOP_REASONS:
            return False
        if reason in ("all_open_cups_finished", "no_open_cups"):
            return False
        if grade in self.target_grades:
            if outcome.result == "empty":
                if reason != "no_car_with_fuel":
                    return False
                ready = facts.get("next_fuel_ready_at")
                self.cooling[grade] = int(ready or time.time() + 60 * _MINUTES[grade])
            {"goal": self.completed, "closed": self.closed, "empty": self.exhausted}[outcome.result].add(grade)
            return len(self.retired) < len(self.target_grades)
        return False

    def advance(self, memo: Any, outcome: Outcome, journal: Callable[..., Any]) -> bool:
        more = self.record(memo, outcome)
        self._sync_report()
        facts = outcome.facts if isinstance(outcome.facts, Mapping) else {}
        grade = getattr(memo, "grade", None) or facts.get("grade")
        if grade:
            journal(
                "cups_chain",
                grade=grade,
                result=outcome.result,
                reason=facts.get("reason"),
                more=more,
            )
        if more:
            memo.port._inspected_tiles.clear()
            memo.port._sweep.reset()
        return more

    def finalize(self, outcome: Outcome) -> Outcome:
        if outcome.kind == "finished" and outcome.result != "round" and len(self.retired) >= len(self.target_grades):
            facts = outcome.facts if isinstance(outcome.facts, Mapping) else {}
            reason = facts.get("reason")
            if reason not in _GLOBAL_STOP_REASONS and reason not in ("all_open_cups_finished", "no_open_cups"):
                done = self.exhausted_search()
                return Outcome("finished", done.result, outcome.state, facts=done.facts)
        return outcome

    def preview_tile(
        self, frame: Any, ev_dir: Any, inspected: list[Any], *, allow_slots: bool, rows: list[Any],
    ) -> Any:
        """Scan un-retired D/C/B/A/S cup templates directly; never query a nonexistent ``cup_cups`` template."""
        active = [g for g in self.target_grades if self.accepts(g)]
        for grade in active:
            hit = cup_preview(frame, ev_dir, grade, inspected, False, rows)
            if hit is not None:
                return hit
        if allow_slots and active and self.target_grades == ALL_CUP_GRADES:
            return cup_preview(frame, ev_dir, active[0], inspected, True, rows)
        return None

    def exhausted_search(self, *, confirmed=False) -> Finish | Fail:
        active = set(self.target_grades) - self.retired
        if active and (not confirmed or self.played & active):
            return Fail(Fault.TRANSIENT, "gallery_search_unconfirmed")
        self._sync_report()
        if self.retired & (self.completed | self.exhausted):
            result = "empty" if self.retired & self.exhausted else "goal"
            facts = dict(self.report, reason="all_open_cups_finished")
            times = [self.cooling[g] for g in self.target_grades if g in self.cooling]
            if times:
                facts["next_fuel_ready_at"] = min(times)
            return Finish(result, facts)
        return Finish("closed", {"reason": "no_open_cups"})


__all__ = ["ALL_CUP_GRADES", "CupsRotation"]
