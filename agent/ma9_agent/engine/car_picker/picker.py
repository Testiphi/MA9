"""Verify garage selections and detail landings. Only the chart can start a race."""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable
import re

from ma9_agent.engine import menu_evidence
from ...screen_risk import risk_words
from ..chart import Run
from ..evidence import Car, Risk, Sighting
from ..gateway import Effect, Gateway
from ..menu_evidence import button_risk, navigation_blocked
from ..recovery import Fault, FaultError
from . import scroll_driver, mp_fastnav
from .card_reader import CardReader
from .credits import CreditsCarPolicy
from .column_memory import ColumnBookmark, EventColumnMemory, match_in_columns, seek_bookmark
from .mp_memo_adapter import trial_pass_exit, record_owned, trial_session
from .policy import (DEFAULT_LOOT_PRIORITY, CarSelectionPolicy, DailyEventCarPolicy, LootCarPolicy, TrialCarPolicy,
                     candidate_keys, canonical_car_key, comparison_card, exclude_cards, picker_counts, picker_diagnostics)
from .scroll_driver import (GarageScrollDriver, ViewportMemory, card_contact_blocked, carousel_distance,
                            favorite_control, favorite_heart, main_card_point, owned_view, stationary_garage)
from .slot_ranges import SlotIndexTracker, survey_decision
from .types import CarCandidate, PickerResult, PickerStatus, PolicyAction, ScanSummary, SwipeOpenedDetail


class CarPicker:
    def __init__(
        self, gateway: Gateway, clock: Any, reader: CardReader, scroller: GarageScrollDriver,
        policy: CarSelectionPolicy, *, tap_fn: Callable[[int, int], bool],
        reread_roi: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
        read_line: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
        switch_td_on: Callable[[], bool] | None = None, fuel_popup: Callable[[CarCandidate, Sighting], str | None] | None = None,
        fuel_skipped: set[str] | None = None, max_swipes: int = 8,
        on_page: Callable[[tuple[CarCandidate, ...]], None] | None = None,
        column_memory: EventColumnMemory | None = None, event_key: str = "", journal=None,
    ):
        self.gateway, self.clock, self.tap_fn = gateway, clock, tap_fn
        self.reader, self.scroller, self.policy = reader, scroller, policy
        self.reread_roi, self.read_line = reread_roi, read_line
        self.switch_td_on, self.fuel_popup = switch_td_on, fuel_popup
        self.fuel_skipped = set() if fuel_skipped is None else fuel_skipped
        if isinstance(policy, TrialCarPolicy):
            self.fuel_skipped.update({canonical_car_key(key) for key in self.fuel_skipped})
        self.max_swipes, self.on_page = max_swipes, on_page
        self.column_memory, self.event_key = column_memory, event_key
        self.counts, self.journal = {}, journal
        self.at_bound, self.tap_skipped, self.blocked_skipped, self.dry = set(), set(), set(), set()
        self.detail_pages = frozenset({"detail"})

    def _update_moves(self):
        moves = getattr(self.scroller, "moves", None)
        if isinstance(moves, dict):
            self.counts.update(swipes=moves["next"], rewinds=moves["prev"])

    def _log(self, run, action, reason, visible, summary):
        self.counts = picker_counts(self.policy, visible, summary)
        self._update_moves()
        if log := (run.log if run is not None else self.journal):
            log("picker_step", action=action, **picker_diagnostics(reason, self.counts),
                    visible=len(visible), swept=summary.swept_to_end)

    def _reconfirm_and_tap_card(self, before: Sighting, candidate: CarCandidate, *,
                                discovery=False, same_column=False) -> bool:
        """A discovery frame alone can never authorize a tap, even if its pixels are unchanged."""
        fresh, reused = scroll_driver.landing_frame(self, before, discovery=discovery, same_column=same_column)
        if issue := scroll_driver.ticket_issue(fresh):
            raise issue
        if (fresh.page not in self.scroller.garage_pages or navigation_blocked(fresh)
                or max(fresh.risk.level, fresh.raw.level) >= Risk.OFFER
                or fresh.facts.get("price") or (same_column and fresh.risk.level != Risk.CLEAR)
                or not fresh.complete or fresh.obs.ocr_reused or fresh.obs.reused_from is not None or fresh.read.provisional
                or carousel_distance(before.obs.frame, fresh.obs.frame) >= 3.0
                or owned_view(before.obs.frame) != owned_view(fresh.obs.frame)):
            return False
        scope = {"recheck": candidate} if isinstance(self.policy, LootCarPolicy) else {}
        rechecked = self.reader.read_visible(fresh.obs.frame, fresh.obs.rows,
            reread_roi=None if reused else self.reread_roi, read_line=None if reused else self.read_line, **scope)
        # On pixel reuse, fill only missing fuel evidence. Never retry a positive mismatch.
        if reused and (not rechecked or all(c.uncertain and c.reason == "fuel_unverified"
                                           and candidate_keys(c) & candidate_keys(candidate) for c in rechecked)):
            rechecked = self.reader.read_visible(fresh.obs.frame, fresh.obs.rows, reread_roi=self.reread_roi,
                                                 read_line=self.read_line, **scope)
        if self.column_memory:
            self.column_memory.observe(self.event_key, self._exclude(rechecked))
        target_keys = candidate_keys(candidate)
        matches = getattr(self.policy, "matches_recheck", None)
        comparison = comparison_card(self.policy, candidate)
        probe = isinstance(self.policy, TrialCarPolicy) and self.policy.can_probe(candidate)
        if probe and not self._clean(fresh):
            return False
        same = next((c for c in rechecked if (probe or not c.uncertain and c.playable
                     and type(c.fuel) is int and c.fuel >= 1) and c.reason != "locked_or_upgrade"
                     and (matches is None or matches(comparison, c))
                     and ((target_keys and candidate_keys(c) & target_keys)
                          or max(abs(c.point[0]-candidate.point[0]), abs(c.point[1]-candidate.point[1])) <= 12)), None)
        if same is None or max(abs(same.point[0] - candidate.point[0]), abs(same.point[1] - candidate.point[1])) > 14:
            return False
        grid = any(c is not same and c.box == same.box for c in rechecked)
        point = main_card_point(fresh.obs.frame, same, grid=grid)
        previous = main_card_point(before.obs.frame, candidate, grid=grid)
        if not point or not previous or max(abs(a-b) for a, b in zip(previous, point)) > 14:
            return False
        card_tap_fn = getattr(menu_evidence, "vehicle_card_tap_risk", None)
        garage = fresh.page in {"garage", "loot_garage", "daily_event_garage"}
        if button_risk is not menu_evidence.button_risk or not card_tap_fn and not garage:
            unsafe = button_risk(fresh.obs, point, size=(90, 56), artwork=True)
        elif card_tap_fn:
            ov = scroll_driver.capture_overlay(fresh.obs.frame)
            unsafe = (ov and menu_evidence.card_overlay_risk(ov, same.box, point)
                      or card_tap_fn(fresh, same, point, size=(90, 56)))
        else:
            unsafe = (not (same.vehicle_id or same.title) or risk_words(fresh.obs.rows)
                      or card_contact_blocked(fresh, same, point))
        if unsafe:
            return False
        from ...mp_car_selection import queue_car_thumb
        queue_car_thumb(self.reader, fresh.obs.frame, same)
        ok = bool(self.tap_fn(*point))
        self.gateway.foreign_input()
        return ok

    @staticmethod
    def _clean(seen):
        return (seen.spec and not navigation_blocked(seen) and seen.raw.level == seen.risk.level == Risk.CLEAR
                and seen.complete and not seen.obs.ocr_reused and seen.obs.reused_from is None and not seen.read.provisional)

    def _can_hand_off(self, seen: Sighting, car: Car) -> bool:
        facts, price = seen.facts, seen.facts.get("price")
        if (seen.page not in self.detail_pages or not self._clean(seen) or facts.get("blocked")
                or facts.get("touchdrive") is not True or facts.get("playable") is not True
                or type(car.fuel) is not int or car.fuel < 1):
            return False
        if isinstance(self.policy, DailyEventCarPolicy):
            return type(price) is int and price in (1, 2) and "票券发车" in seen.read.controls
        return (isinstance(self.policy, LootCarPolicy) and facts.get("zero_ticket_verified") is True
                and not price and "发车" in seen.read.controls)

    def _confirm_detail_landing(self, candidate: CarCandidate, summary: ScanSummary) -> PickerResult:
        td_switched, retried, parked, previous_detail, last_diag = False, False, [], None, {}
        for attempt in range(22):
            self.clock.sleep(.18 if attempt else .28)
            full = attempt >= 3 or getattr(self.policy, "full_detail_read", False)
            seen = self.gateway.look(force_ocr=True, force_full=True) if full else self.gateway.look()
            if isinstance(self.policy, TrialCarPolicy) and (exit_key := trial_pass_exit(self.policy, candidate, seen)):
                return PickerResult(PickerStatus.UNSURE, "locked_or_upgrade", candidate, summary=summary,
                                    facts={"pass_exit": exit_key})
            if seen.page in self.detail_pages and (navigation_blocked(seen)
                    or max(seen.risk.level, getattr(seen, "raw", seen.risk).level) >= Risk.OFFER):
                return PickerResult(PickerStatus.UNSURE, "detail_spend_risk", fault=Fault.SPENDING)
            if not (isinstance(self.policy, LootCarPolicy) and self.fuel_popup) and (issue := scroll_driver.ticket_issue(seen)):
                return PickerResult(PickerStatus.UNSURE, issue.reason, fault=issue.fault, facts={"ticket_prompt": True})
            if self.fuel_popup and (action := self.fuel_popup(candidate, seen)) is not None:
                if action == "refueled":
                    parked, previous_detail = [], None
                    continue
                if action == "skip":
                    return PickerResult(PickerStatus.UNSURE, "fuel_temporarily_skipped", candidate, summary=summary)
                return PickerResult(PickerStatus.UNSURE, "fuel_unconfirmed", fault=Fault.HOST)
            if seen.page is not None and seen.spec is not None and seen.spec.hazard:
                return PickerResult(PickerStatus.UNSURE, f"detail_hazard:{seen.page}", fault=Fault.SPENDING)
            if seen.page not in self.detail_pages:
                previous_detail = None
                last_diag = {"page": seen.page, "streak": self.gateway.tracker.streak, "risk": seen.risk.level.name}
                if seen.page is None or seen.page not in self.scroller.garage_pages:
                    parked.clear()
                    continue
                if navigation_blocked(seen) or max(seen.risk.level, seen.raw.level) >= Risk.OFFER:
                    return PickerResult(PickerStatus.UNSURE, "garage_overlay:offer", fault=Fault.SPENDING)
                if stationary_garage(parked, seen):
                    if retried or candidate.uncertain:
                        return PickerResult(PickerStatus.UNSURE, "tap_skipped", candidate, summary=summary)
                    if not self._reconfirm_and_tap_card(seen, candidate, discovery=True):
                        return PickerResult(PickerStatus.UNSURE, "car_not_ready", candidate, summary=summary)
                    retried = True
                    parked.clear()
                continue
            parked.clear()
            if not isinstance(self.policy, LootCarPolicy) and mp_fastnav.detail_conflict(candidate, seen):
                return PickerResult(PickerStatus.UNSURE, "detail_identity_mismatch", candidate=candidate, summary=summary)
            if "blue_tokens" in seen.facts or "coins" in seen.facts:
                self.gateway.purse.read(seen.facts)
            car = Car.of(seen.facts)
            if (blocked := seen.facts.get("blocked")) or type(car.fuel) is int and car.fuel == 0:
                state = (seen.page, blocked, car)
                frames = 3 if not blocked and self.fuel_popup and isinstance(self.policy, TrialCarPolicy) else 2
                confirmed = previous_detail == state and self.gateway.tracker.streak >= frames
                clean = self._clean(seen)
                previous_detail = state if clean else None
                if clean and (confirmed or frames == 2 and not blocked and mp_fastnav.detail_dry(seen, car)):
                    if blocked and not (blocked is True or blocked in ("locked_or_upgrade", "car_unavailable_in_league")
                            or re.fullmatch(r"forbidden_button:(升星|解锁|需要图纸|缺少图纸|缺少钥匙|段位不可用|未解锁|STAR ?UP|UNLOCK|LOCKED|BLUEPRINT)", str(blocked))):
                        return PickerResult(PickerStatus.UNSURE, f"detail_blocked:{blocked}")
                    reason = "locked_or_upgrade" if blocked else "no_fuel"
                    return PickerResult(PickerStatus.UNSURE, reason, candidate, car, summary)
                continue
            previous_detail = None
            if seen.facts.get("touchdrive") is False and not td_switched and self.switch_td_on is not None:
                td_switched = True
                if not self.switch_td_on():
                    return PickerResult(PickerStatus.UNSURE, "touchdrive_switch_failed")
                self.gateway.foreign_input()
                continue
            last_diag = dict(page=seen.page, streak=self.gateway.tracker.streak, td=seen.facts.get("touchdrive"),
                             fuel=car.fuel, tank=car.tank, score=car.score, has_figures=car.figures is not None,
                             risk=seen.risk.level.name)
            if (seen.facts.get("touchdrive") is True and type(car.fuel) is int and car.fuel > 0
                    and (not candidate.uncertain or self._clean(seen) and not seen.facts.get("price") and seen.facts.get("playable"))
                    and (isinstance(self.policy, LootCarPolicy) or car.figures is not None
                         or seen.facts.get("playable") is True)):
                detail_facts = getattr(self.policy, "detail_facts", None)
                extra = detail_facts(comparison_card(self.policy, candidate, car), car) if detail_facts else {}
                handoff = self._can_hand_off(seen, car)
                if self.gateway.tracker.streak < 2 and (extra is None or not handoff):
                    continue
                if extra is None:
                    return PickerResult(PickerStatus.UNSURE, "detail_identity_mismatch", candidate=candidate, summary=summary)
                if isinstance(self.policy, TrialCarPolicy):
                    record_owned(self.policy.verified(candidate, car), self.policy.rule.root)
                facts = dict(extra, vehicle_id=candidate.vehicle_id, vehicle_title=candidate.title,
                             score=car.score or candidate.score, fuel=car.fuel, tank=car.tank, swipes=summary.swipes)
                return PickerResult(PickerStatus.READY, "selected_ready", candidate=candidate, car=car,
                                    summary=summary, facts=facts, detail_sighting=seen if handoff else None)
        tag = (f"page={last_diag.get('page')},streak={last_diag.get('streak')},td={last_diag.get('td')},"
               f"fuel={last_diag.get('fuel')}/{last_diag.get('tank')},fig={last_diag.get('has_figures')}")
        return PickerResult(PickerStatus.UNSURE, f"detail_not_confirmed:{tag}",
                            candidate=candidate, summary=summary, facts=last_diag)

    @trial_session
    def pick(self, run: Run | None = None, *, arrival: Sighting | None = None) -> PickerResult:
        """Scan garage cards with ``policy`` and open the chosen car's ``detail`` page."""
        for skipped in (self.at_bound, self.tap_skipped, self.blocked_skipped, self.dry):
            skipped.clear()
        backs, reselected = 0, False
        self.counts.clear()
        if isinstance(getattr(self.scroller, "moves", None), dict):
            self.scroller.moves.update(prev=0, next=0)
        attempts = max(9, self.max_swipes + 1)  # Leave room for four returns and four missed selections.
        for attempt in range(attempts):
            # A pass offer invalidates this survey. Only the rescan can prove the free pool is dry.
            self._trial_pages = []
            initial = not attempt and isinstance(self.policy, DailyEventCarPolicy)
            found = initial and mp_fastnav.direct_detail(self, arrival or getattr(self.gateway.tracker, "last", None))
            found = found or self._scan(run, arrival if not attempt else None)
            # A transient garage can turn into detail during the pre-tap recheck.
            if (initial and found.reason in ("car_not_ready", "garage_unexpected_page:detail")
                    and not self.at_bound and not (found.summary and (found.summary.swipes or found.summary.rewinds))):
                found = mp_fastnav.direct_detail(self, getattr(self.gateway.tracker, "last", None)) or found
            if not found.facts.get("pass_exit"):
                for page in self._trial_pages:
                    self.on_page(page)
            self._update_moves()
            if self.column_memory and found.status is PickerStatus.READY and found.candidate and found.car:
                self.column_memory.observe(self.event_key, [replace(found.candidate, fuel=found.car.fuel,
                                                                    capacity=found.car.tank)])
            found = replace(found, facts={**found.facts, "picker_counts": dict(self.counts)})
            if found.detail_sighting is not None and isinstance(run, Run) and isinstance(self.policy, DailyEventCarPolicy):
                run.carry_sighting(found.detail_sighting)
            if self.tap_skipped and (found.status is PickerStatus.EMPTY or found.reason == "max_swipes_exceeded"):
                return replace(found, status=PickerStatus.UNSURE, reason="car_not_ready")
            if self.at_bound:
                return found
            if (found.reason == "detail_identity_mismatch" and not isinstance(self.policy, LootCarPolicy)
                    and run is not None and not reselected and backs < 4
                    and not getattr(run.memo, "reselected", False)):
                if not self.gateway.press("返回", Effect.BACK).dispatched:
                    return found
                backs += 1
                if found.candidate and found.candidate.uncertain:
                    self.tap_skipped.update(candidate_keys(found.candidate))
                reselected = True
                run.memo.reselected = True
                mp_fastnav.wait_return(self)
                continue
            if not found.candidate or found.reason not in (
                    "fuel_temporarily_skipped", "no_fuel", "locked_or_upgrade", "tap_skipped"):
                return found
            keys = candidate_keys(found.candidate)
            if not keys or keys & (self.fuel_skipped | self.tap_skipped | self.blocked_skipped):
                return PickerResult(PickerStatus.UNSURE, "fuel_skip_identity", fault=Fault.HOST)
            if found.reason == "tap_skipped":
                self.tap_skipped.update(keys)
                if attempt + 1 == attempts:
                    return replace(found, reason="car_not_ready")
                continue
            if backs >= 4:
                return PickerResult(PickerStatus.UNSURE, "fuel_skip_budget")
            backs += 1
            if isinstance(self.policy, TrialCarPolicy):
                mp_fastnav.skip_trial(found)
            if found.reason == "locked_or_upgrade":
                self.blocked_skipped.update(keys)
            else:
                self.fuel_skipped.update(keys)
            if found.reason == "no_fuel":
                self.dry.update(keys)
                if self.column_memory:
                    dry = replace(found.candidate, fuel=0, capacity=found.car.tank or found.candidate.capacity,
                                  playable=False, uncertain=False, reason="no_fuel")
                    self.column_memory.remember(self.event_key, dry, found.summary.swipes)
            elif self.column_memory and self.event_key:
                self.column_memory.invalidate_car(keys, event_key=self.event_key)
            if found.facts.get("pass_exit") == "X":
                if not self.gateway.press("X", Effect.DISMISS).dispatched:
                    return PickerResult(PickerStatus.UNSURE, "pass_close_unconfirmed")
                self.clock.sleep(.5)
                after = self.gateway.look(force_ocr=True, force_full=True)
                if after.page in self.scroller.garage_pages:
                    continue
                if after.page not in self.detail_pages or not self._clean(after):
                    return PickerResult(PickerStatus.UNSURE, "pass_return_unconfirmed")
            if not self.gateway.press("返回", Effect.BACK).dispatched:
                return PickerResult(PickerStatus.UNSURE, "fuel_return_unconfirmed", fault=Fault.HOST)
            mp_fastnav.wait_return(self)
        return PickerResult(PickerStatus.UNSURE, "fuel_skip_budget", fault=Fault.HOST)

    def _exclude(self, cards):
        return exclude_cards(cards, self.dry, self.blocked_skipped, self.tap_skipped, self.fuel_skipped)

    def _visible_priority(self, run, arrival=None):
        """Use the arrival frame for discovery. A fresh frame must still authorize the tap."""
        daily = isinstance(self.policy, DailyEventCarPolicy)
        if not (daily or isinstance(self.policy, LootCarPolicy)) or self.policy.slot_order or self.fuel_skipped:
            return None
        seen = arrival or getattr(self.gateway.tracker, "last", None) or self.scroller.wait_settled_garage()
        if (seen.page not in self.scroller.garage_pages or not self._clean(seen) or seen.facts.get("price")
                or not daily and seen.page != "loot_garage"):
            return None
        visible = self.reader.read_visible(seen.obs.frame, seen.obs.rows) if daily else self.reader.read_visible(
            seen.obs.frame, seen.obs.rows, priority_only=True, read_line=self.read_line or self.reread_roi)
        if daily and not visible:
            return self._survey(run, seen, self.scroller.at_origin(seen), initial=(), discovery=True)
        memory = ViewportMemory()
        count = memory.observe(0, visible, is_eligible=self.policy.is_eligible)
        snapshot = ScanSummary(0, False, False, False, count, tuple(memory.resolved), tuple(memory.fuelled),
                               candidates_seen=memory.resolved_candidates())
        action, target, reason = self.policy.decide(visible, snapshot)
        accept = self.policy.is_eligible if daily else self.policy.preferred
        if action != PolicyAction.PICK or not target or not accept(target):
            return None
        if not self._reconfirm_and_tap_card(seen, target, discovery=True, same_column=daily):
            return PickerResult(PickerStatus.UNSURE, "car_not_ready", summary=snapshot) if daily else None
        if self.column_memory:
            self.column_memory.viewport(seen.obs.frame, self.reader)
        self._log(run, "pick", "selected_ready", visible, snapshot)
        return self._confirm_detail_landing(target, snapshot)

    def _probe_bookmark_view(self, seen: Sighting, bm: ColumnBookmark, swipes: int, *,
                             allow_adjacent_viewport: bool = False):
        if isinstance(self.policy, DailyEventCarPolicy):
            visible = self.reader.read_visible(seen.obs.frame, seen.obs.rows)
            if not visible or any(c.uncertain for c in visible):
                visible = self._visible(seen)
        elif isinstance(self.policy, LootCarPolicy) and not allow_adjacent_viewport and isinstance(self.reader, CardReader):
            visible = self.reader.read_visible(seen.obs.frame, seen.obs.rows, reread_roi=self.reread_roi,
                                               read_line=self.read_line, focus_column=bm.col_x)
        else:
            visible = self._visible(seen) if isinstance(self.policy, TrialCarPolicy) else self.reader.read_visible(
                seen.obs.frame, seen.obs.rows, reread_roi=self.reread_roi, read_line=self.read_line)
        visible = tuple(self._exclude(visible))
        mem = ViewportMemory()
        uncertain = mem.observe(swipes, visible, is_eligible=getattr(self.policy, "is_eligible", None))
        snap = ScanSummary(swipes, self.scroller.at_origin(seen), False, False, uncertain,
                           tuple(mem.resolved), tuple(mem.fuelled), candidates_seen=mem.resolved_candidates())
        if self.column_memory.observe(self.event_key, visible):
            bm = self.column_memory.target(self.event_key, self.policy, self.fuel_skipped) or bm
        cand, zone = match_in_columns(visible, bm, allow_adjacent_viewport=allow_adjacent_viewport)
        if cand is None or not self.policy.is_eligible(cand) or seen.facts.get("price") or navigation_blocked(seen):
            return None, "", snap, bm
        if (bm.survey_complete and abs(cand.point[1]-bm.row_y) <= 14
                and not uncertain and self._clean(seen) and type(cand.fuel) is int and cand.fuel > 0
                and cand.playable and (not bm.candidate or cand.score == bm.candidate.score)):
            snap = replace(snap, swept_to_end=True)
        decision = replace(snap, seen_ids=snap.seen_ids + self.column_memory.cooling(self.event_key))
        action, picked, _ = self.policy.decide(visible, decision)
        if action is PolicyAction.PICK and picked is not None and bm.car_keys.intersection(candidate_keys(picked)):
            return picked, zone, snap, bm
        return None, "", snap, bm

    def _try_column_memory(self, run: Run | None, arrival: Sighting | None = None) -> PickerResult | None:
        """Probe remembered column and adjacent ±1 column for the same event; fall back on mismatch."""
        if isinstance(self.policy, TrialCarPolicy) and self.policy.rule:
            return None
        if not self.column_memory or getattr(self.policy, "slot_order", ()) or not self.column_memory.get(self.event_key):
            return None
        seen = arrival or getattr(getattr(self.gateway, "tracker", None), "last", None)
        if seen is None or seen.page not in self.scroller.garage_pages or not self._clean(seen):
            seen = self.scroller.wait_settled_garage()
        self.column_memory.viewport(seen.obs.frame, self.reader)
        bm = self.column_memory.target(self.event_key, self.policy, self.fuel_skipped)
        if not bm:
            return None
        limit = min(3, self.max_swipes) if isinstance(self.policy, LootCarPolicy) else self.max_swipes
        result = seek_bookmark(self.column_memory, self.scroller, seen, bm, self._probe_bookmark_view, limit)
        if isinstance(result, SwipeOpenedDetail):
            return result
        seen, match, zone, snap, bm, landed_swipes = result
        same = zone == "same_col"
        if match is None or not self._reconfirm_and_tap_card(seen, match, discovery=not same, same_column=same):
            self._log(run, "memory_miss", "car_not_ready", snap.candidates_seen, snap)
            return None
        self._log(run, "memory_hit", "selected_ready", snap.candidates_seen, snap)
        res = self._confirm_detail_landing(match, snap)
        if res.status is PickerStatus.READY and res.candidate is not None:
            self.column_memory.remember(self.event_key, res.candidate, landed_swipes, survey_complete=bm.survey_complete)
        return res

    def _fast_pick(self, run: Run | None, arrival: Sighting | None) -> PickerResult | None:
        if remembered := self._try_column_memory(run, arrival):
            return remembered
        if self.column_memory and self.column_memory.get(self.event_key):
            return None
        early = self._visible_priority(run, arrival)
        if early and early.status is PickerStatus.READY and self.column_memory and self.event_key:
            self.column_memory.save_survey(self.event_key, self.policy, early.candidate, 0, early.summary,
                                           {candidate_keys(c): 0 for c in early.summary.candidates_seen})
        return early

    def _visible(self, seen):
        from ...mp_car_selection import queue_car_thumb
        trial = isinstance(self.policy, TrialCarPolicy)
        cards = self.reader.read_visible(seen.obs.frame, seen.obs.rows, reread_roi=self.reread_roi,
                                         read_line=self.read_line)
        for card in cards:
            queue_car_thumb(self.reader, seen.obs.frame, card)
            if trial:
                record_owned(card, self.policy.rule.root)
        if isinstance(self.policy, LootCarPolicy) and not self.policy.slot_order:
            higher = ("B", "A", "S") if getattr(self.policy, "allow_cross_grade", False) else ("C", "B", "A", "S")
            return tuple(replace(c, playable=False, uncertain=False, reason="higher_grade")
                         if c.tier in higher else c for c in cards)
        if trial:
            mp_fastnav.trial_page(self, cards)
            return tuple(self.policy.scope_card(c) for c in cards)
        return cards

    def _begin(self, run, arrival):
        if arrival and (issue := scroll_driver.ticket_issue(arrival)):
            raise issue
        retrying = self.tap_skipped or self.blocked_skipped or self.dry
        if isinstance(self.policy, TrialCarPolicy) and not getattr(self.policy, "slot_order", ()):
            seen = self.scroller.wait_settled_garage()
            fast, seen, visible = mp_fastnav.trial_fast(self, run, seen)
            if fast:
                return fast
            if not retrying and (remembered := self._try_column_memory(run, seen)):
                return remembered
            if self.scroller.last_settled and self.scroller.last_settled is not seen:
                seen = self.scroller.last_settled
                visible = self._visible(seen)
            origin = getattr(self.reader, "last_at_origin", False) or self.scroller.at_origin(seen)
            short = getattr(self.reader, "last_active_tier", None) == "小白" and self.reader.last_at_tail
            if origin or short:
                return self._survey(run, seen, True, initial=visible, direct=not self.policy.rule and (short or not self.column_memory))
            arrival = seen
        elif not retrying and (fast := self._fast_pick(run, arrival)):
            return fast
        origin = self.scroller.ensure_origin(arrival=arrival)
        if isinstance(origin, SwipeOpenedDetail):
            return origin
        seen, left = origin
        if getattr(self.policy, "slot_order", ()):
            left = left and self.scroller.at_origin(seen)
        return self._survey(run, seen, left, discovery=arrival is not None and seen is arrival)

    def _scan(self, run: Run | None, arrival: Sighting | None = None) -> PickerResult:
        try:
            found = self._begin(run, arrival)
            if isinstance(found, SwipeOpenedDetail):
                if self.at_bound or navigation_blocked(found.seen) or found.seen.risk.level >= Risk.OFFER:
                    return PickerResult(PickerStatus.UNSURE, "detail_back_failed")
                self.at_bound.add(found.direction)
                try:
                    if not self.gateway.press("返回", Effect.BACK).dispatched:
                        return PickerResult(PickerStatus.UNSURE, "detail_back_failed")
                    self.clock.sleep(.35)
                    seen = self.scroller.wait_settled_garage()
                except FaultError as exc:
                    return PickerResult(PickerStatus.UNSURE, "detail_back_failed", fault=exc.fault)
                if seen.page not in self.scroller.garage_pages or navigation_blocked(seen):
                    return PickerResult(PickerStatus.UNSURE, "detail_back_failed")
                found = self._survey(run, seen, self.scroller.at_origin(seen), direct=True, recovered=True)
            return found
        except FaultError as exc:
            self._update_moves()
            if log := (run.log if run is not None else self.journal):
                log("picker_step", action="unsure", **picker_diagnostics(exc.reason, self.counts))
            return PickerResult(PickerStatus.UNSURE, exc.reason, fault=exc.fault)

    def _remember_cards(self, visible, seen, probes, positions, offset):
        for card in visible:
            if isinstance(self.policy, TrialCarPolicy) and card.vehicle_id:
                probes.pop(card.vehicle_id, None)
                if self.policy.can_probe(card) and self._clean(seen) and (point := main_card_point(seen.obs.frame, card)):
                    if not menu_evidence.vehicle_card_tap_risk(seen, card, point):
                        probes[card.vehicle_id] = card
            if not card.uncertain:
                positions[candidate_keys(card)] = offset

    def _first_page(self, seen, initial, anchored, recovered):
        if getattr(self.policy, "slot_order", ()) and (not anchored or not self._clean(seen)):
            return PickerResult(PickerStatus.UNSURE, "slot_origin_unconfirmed")
        cards = self._visible(seen) if initial is None else initial
        if initial is not None and not cards and isinstance(self.policy, LootCarPolicy):
            return PickerResult(PickerStatus.UNSURE, "garage_cards_unreadable")
        return scroll_driver.settled_first_page(self, seen, cards, anchored, recovered)

    def _survey(self, run, seen, saw_left, *, initial=None, direct=False, recovered=False, discovery=False):
        first = self._first_page(seen, initial, saw_left, recovered)
        if not isinstance(first, tuple):
            return first
        seen, initial, saw_left, swipes = first
        memory, positions, probes = ViewportMemory(), {}, {}
        slots = SlotIndexTracker() if getattr(self.policy, "slot_order", ()) else None
        rewinds, offset, at_left, at_right = 0, 0, saw_left, False
        swept = locked = bound = False
        rewind_limit = max(3, self.max_swipes + 1)
        for _ in range(self.max_swipes + rewind_limit + 3):
            seen = seen or self.scroller.wait_settled_garage()
            visible = tuple(self._exclude(self._visible(seen) if initial is None else initial))
            if self.column_memory:
                self.column_memory.viewport(seen.obs.frame, self.reader)
                self.column_memory.observe(self.event_key, visible)
            initial = None
            if slots is not None:
                visible = slots.assign([c for c in visible if c.box[0] >= 0], at_left=at_left)
                if not visible or any(c.slot is None for c in visible):
                    return PickerResult(PickerStatus.UNSURE, "slot_origin_unconfirmed")
            if self.on_page is not None:
                report = self._trial_pages.append if isinstance(self.policy, TrialCarPolicy) else self.on_page
                report(tuple(visible))
            outside = isinstance(self.policy, LootCarPolicy) and self.policy.outside_d_grade(visible, swipes)
            grade_confirmed = any(c.reason == "higher_grade" for c in visible)
            if isinstance(self.policy, LootCarPolicy) and not self.policy.slot_order:
                bound = bound or outside or swipes >= 3
            if outside and all(c.reason == "higher_grade" for c in visible):
                visible = ()  # Out-of-scope cards are neither fallback targets nor unresolved D cars.
            uncertain = memory.observe(swipes, visible, is_eligible=getattr(self.policy, "is_eligible", None))
            self._remember_cards(visible, seen, probes, positions, offset)
            locked = locked or getattr(self.reader, "last_locked_tier_reached", False)
            tail = getattr(self.reader, "last_at_tail", False)
            swept = swept or saw_left and (at_right or locked or tail or grade_confirmed)
            summary = ScanSummary(swipes, at_left, at_right or tail, swept, uncertain,
                                  tuple(memory.resolved), tuple(sorted(memory.fuelled)), self.max_swipes,
                                  memory.resolved_candidates(), locked, getattr(self.reader, "last_active_tier", None),
                                  rewinds, bound or recovered)
            # Limit the ranking to this screen without manufacturing an end-of-list proof.
            decision = replace(summary, at_right_edge=True) if direct and slots is None and not getattr(self.policy, "rule", None) else summary
            action, target, reason = survey_decision(self.policy, visible, decision)
            if direct and slots is None and not recovered and action is not PolicyAction.PICK:
                action, target, reason = self.policy.decide(visible, summary)
            if slots is None and swept and probes and not recovered and reason == "uncertain_cards_seen":
                action, target, reason = self.policy.probe_choice(probes.values(), visible, at_left)
            note = ("swipe_opened_detail_recovered" if recovered else "short_list_origin" if direct
                    else "d_grade_bound_reached" if bound else reason)
            if action is PolicyAction.PICK and target is not None:
                if not self._reconfirm_and_tap_card(seen, target, discovery=discovery):
                    return PickerResult(PickerStatus.UNSURE, "car_not_ready", summary=summary)
                self._log(run, "pick", "probe_fuel" if target.uncertain else "selected_ready", visible, summary)
                res = self._confirm_detail_landing(target, summary)
                if target.uncertain and res.status is PickerStatus.READY:
                    res = replace(res, candidate=self.policy.verified(target, res.car))
                if (res.status is PickerStatus.READY and res.candidate and self.column_memory and self.event_key
                        and not recovered and slots is None):
                    self.column_memory.save_survey(self.event_key, self.policy, res.candidate, offset, summary, positions)
                return res
            self._log(run, action.value, note, visible, summary)
            if not visible and not memory.resolved and not grade_confirmed:
                return PickerResult(PickerStatus.UNSURE, "garage_cards_unreadable", summary=summary)
            if action is PolicyAction.EMPTY:
                if (uncertain and reason != "wait_selected") or not swept or recovered:
                    why = "uncertain_cards_seen" if uncertain else "scan_not_at_end"
                    return PickerResult(PickerStatus.UNSURE, why, summary=summary)
                if self.column_memory and self.event_key and slots is None:
                    self.column_memory.save_survey(self.event_key, self.policy, None, offset, summary, positions)
                return PickerResult(PickerStatus.EMPTY, reason, summary=summary)
            if action is PolicyAction.UNSURE or recovered:
                return PickerResult(PickerStatus.UNSURE, reason, summary=summary)
            discovery = direct = False
            direction = "next" if action is PolicyAction.SCROLL_NEXT else "prev"
            if (direction == "next" and swipes >= self.max_swipes or direction == "prev" and rewinds >= rewind_limit):
                break
            fast = direction == "next" and isinstance(self.policy, CreditsCarPolicy)
            step = (self.scroller.seek_step(direction, wide=True, before=seen) if fast
                    else self.scroller.step(direction, before=seen))
            if isinstance(step, SwipeOpenedDetail):
                return step
            moved, at_left, at_right = step
            seen = self.scroller.last_settled
            swipes += int(direction == "next")
            rewinds += int(direction == "prev")
            if slots and at_left:
                at_left = seen is not None and self.scroller.at_origin(seen)
            saw_left = saw_left or at_left
            offset = 0 if at_left else max(0, offset + (1 if direction == "next" else -1) * moved)
            at_right = at_right or (direction == "next" and not moved)
        return PickerResult(PickerStatus.UNSURE, "max_swipes_exceeded")
