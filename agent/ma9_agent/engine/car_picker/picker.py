"""Reusable ``CarPicker`` executor for ``Chart`` selection states.

Iron rule: ``CarPicker`` NEVER dispatches a race start and NEVER taps a Start
button. It only selects an eligible card on a garage page, verifies landing on
``detail``, switches TouchDrive ON if OFF, and returns the ``Car`` fingerprint
so the ``Chart``'s ``launch`` state can dispatch ``发车`` through ``Engine._start``.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable

from ..chart import Run
from ..evidence import Car, Risk, Sighting
from ..gateway import Effect, Gateway
from ..menu_evidence import button_risk, navigation_blocked
from ..recovery import Fault, FaultError
from .card_reader import CardReader
from .policy import CarSelectionPolicy, LootCarPolicy, candidate_keys
from .scroll_driver import GarageScrollDriver, ViewportMemory, carousel_distance
from .types import CarCandidate, PickerResult, PickerStatus, PolicyAction, ScanSummary


class CarPicker:
    """Generic 4-layer car picker composing ``CardReader`` + ``GarageScrollDriver`` + ``CarSelectionPolicy``."""

    def __init__(
        self,
        gateway: Gateway,
        clock: Any,
        reader: CardReader,
        scroller: GarageScrollDriver,
        policy: CarSelectionPolicy,
        *,
        tap_fn: Callable[[int, int], bool],
        reread_roi: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
        read_line: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
        switch_td_on: Callable[[], bool] | None = None,
        fuel_popup: Callable[[CarCandidate, Sighting], str | None] | None = None,
        fuel_skipped: set[str] | None = None,
        max_swipes: int = 8,
        on_page: Callable[[tuple[CarCandidate, ...]], None] | None = None,
    ):
        self.gateway = gateway
        self.clock = clock
        self.reader = reader
        self.scroller = scroller
        self.policy = policy
        self.tap_fn = tap_fn
        self.reread_roi = reread_roi
        self.read_line = read_line
        self.switch_td_on = switch_td_on
        self.fuel_popup = fuel_popup
        self.fuel_skipped = set() if fuel_skipped is None else fuel_skipped
        self.max_swipes = max_swipes
        self.on_page = on_page

    def _reconfirm_and_tap_card(self, before: Sighting, candidate: CarCandidate) -> bool:
        """Re-observe one fresh stationary garage frame before tapping the card body."""
        self.clock.sleep(0.18)
        fresh = self.gateway.look()
        if (fresh.page not in self.scroller.garage_pages or navigation_blocked(fresh)
                or carousel_distance(before.obs.frame, fresh.obs.frame) >= 3.0):
            return False
        scope = {"recheck": candidate} if isinstance(self.policy, LootCarPolicy) else {}
        rechecked = self.reader.read_visible(
            fresh.obs.frame, fresh.obs.rows, reread_roi=self.reread_roi, read_line=self.read_line, **scope
        )
        target_keys = candidate_keys(candidate)
        matches = getattr(self.policy, "matches_recheck", None)
        same = next(
            (
                c for c in rechecked
                if not c.uncertain and c.playable
                and (matches is None or matches(candidate, c))
                and ((target_keys and (candidate_keys(c) & target_keys))
                     or max(abs(c.point[0] - candidate.point[0]), abs(c.point[1] - candidate.point[1])) <= 12)
            ),
            None,
        )
        if same is None or max(abs(same.point[0] - candidate.point[0]), abs(same.point[1] - candidate.point[1])) > 14:
            return False
        if fresh.risk.level > Risk.GLYPH and button_risk(fresh.obs, same.point):
            return False
        ok = bool(self.tap_fn(*same.point))
        self.gateway.foreign_input()
        return ok

    def _can_hand_off(self, seen: Sighting, candidate: CarCandidate, car: Car) -> bool:
        """A verified match can proceed to the launch chart, which obtains independent start evidence."""
        return (isinstance(self.policy, LootCarPolicy) and seen.complete and not seen.obs.ocr_reused
                and not seen.read.provisional and seen.raw.level == Risk.CLEAR
                and seen.facts.get("zero_ticket_verified") is True and seen.facts.get("playable") is True
                and "发车" in seen.read.controls and car.score is not None and car.score == candidate.score)

    def _confirm_detail_landing(self, candidate: CarCandidate, summary: ScanSummary) -> PickerResult:
        """Wait for ``detail``, switch TouchDrive ON if OFF, and verify ``Car`` identity."""
        td_switched = False
        last_diag: dict[str, Any] = {}
        for attempt in range(22):
            self.clock.sleep(0.30 if attempt else 0.55)
            full = attempt >= 3 or getattr(self.policy, "full_detail_read", False)
            seen = self.gateway.look(force_ocr=True, force_full=True) if full else self.gateway.look()
            if self.fuel_popup is not None:
                action = self.fuel_popup(candidate, seen)
                if action == "refueled":
                    continue  # The original detail, identity, oil and TD gates must still pass.
                if action == "skip":
                    return PickerResult(PickerStatus.UNSURE, "fuel_temporarily_skipped", candidate, summary=summary)
                if action is not None:
                    return PickerResult(PickerStatus.UNSURE, "fuel_unconfirmed", fault=Fault.HOST)
            if seen.page is None:
                last_diag = {"page": None, "streak": self.gateway.tracker.streak, "risk": seen.risk.level.name}
                continue
            if seen.spec is not None and seen.spec.hazard:
                return PickerResult(PickerStatus.UNSURE, f"detail_hazard:{seen.page}", fault=Fault.SPENDING)
            if seen.page != "detail":
                last_diag = {"page": seen.page, "streak": self.gateway.tracker.streak, "risk": seen.risk.level.name}
                continue
            if "blue_tokens" in seen.facts or "coins" in seen.facts:
                self.gateway.purse.read(seen.facts)
            if navigation_blocked(seen):
                return PickerResult(PickerStatus.UNSURE, "detail_spend_risk", fault=Fault.SPENDING)
            if seen.facts.get("blocked"):
                if self.gateway.tracker.streak < 2:
                    continue
                return PickerResult(PickerStatus.UNSURE, f"detail_blocked:{seen.facts['blocked']}")
            if seen.facts.get("touchdrive") is False and not td_switched and self.switch_td_on is not None:
                td_switched = True
                if not self.switch_td_on():
                    return PickerResult(PickerStatus.UNSURE, "touchdrive_switch_failed")
                self.gateway.foreign_input()
                continue
            car = Car.of(seen.facts)
            last_diag = {
                "page": seen.page,
                "streak": self.gateway.tracker.streak,
                "td": seen.facts.get("touchdrive"),
                "fuel": car.fuel,
                "tank": car.tank,
                "score": car.score,
                "has_figures": car.figures is not None,
                "risk": seen.risk.level.name,
            }
            if (seen.facts.get("touchdrive") is True and (car.figures is not None or seen.facts.get("playable") is True)
                    and type(car.fuel) is int and car.fuel > 0):
                detail_facts = getattr(self.policy, "detail_facts", None)
                extra = detail_facts(candidate, car) if detail_facts is not None else {}
                if self.gateway.tracker.streak < 2 and (extra is None or not self._can_hand_off(seen, candidate, car)):
                    continue
                if extra is None:
                    return PickerResult(PickerStatus.UNSURE, "detail_identity_mismatch", candidate=candidate,
                                        summary=summary)
                facts = {
                    **extra,
                    "vehicle_id": candidate.vehicle_id,
                    "vehicle_title": candidate.title,
                    "score": car.score or candidate.score,
                    "fuel": car.fuel,
                    "tank": car.tank,
                    "swipes": summary.swipes,
                }
                return PickerResult(
                    PickerStatus.READY,
                    "selected_ready",
                    candidate=candidate,
                    car=car,
                    summary=summary,
                    facts=facts,
                )
        tag = (f"page={last_diag.get('page')},streak={last_diag.get('streak')},td={last_diag.get('td')},"
               f"fuel={last_diag.get('fuel')}/{last_diag.get('tank')},fig={last_diag.get('has_figures')}")
        return PickerResult(
            PickerStatus.UNSURE,
            f"detail_not_confirmed:{tag}",
            candidate=candidate,
            summary=summary,
            facts=last_diag,
        )

    def pick(self, run: Run | None = None, *, arrival: Sighting | None = None) -> PickerResult:
        """Scan garage cards with ``policy`` and open the chosen car's ``detail`` page."""
        reselected = False
        for attempt in range(self.max_swipes + 1):
            found = self._scan(run, arrival if not attempt else None)
            if (found.reason == "detail_identity_mismatch" and run is not None and not reselected
                    and not getattr(run.memo, "reselected", False)):
                if not self.gateway.press("返回", Effect.BACK).dispatched:
                    return found
                reselected = True
                run.memo.reselected = True
                self.clock.sleep(.8)
                continue
            if found.reason != "fuel_temporarily_skipped" or found.candidate is None:
                return found
            keys = candidate_keys(found.candidate)
            if not keys or self.fuel_skipped.intersection(keys):
                return PickerResult(PickerStatus.UNSURE, "fuel_skip_identity", fault=Fault.HOST)
            self.fuel_skipped.update(keys)
            if not self.gateway.press("返回", Effect.BACK).dispatched:
                return PickerResult(PickerStatus.UNSURE, "fuel_return_unconfirmed", fault=Fault.HOST)
            self.clock.sleep(.8)
        return PickerResult(PickerStatus.UNSURE, "fuel_skip_budget", fault=Fault.HOST)

    def _visible_priority(self, run, arrival=None):
        """Use the arrival frame for discovery. A fresh frame must still authorize the tap."""
        if not isinstance(self.policy, LootCarPolicy) or self.policy.slot_order or self.fuel_skipped:
            return None
        seen = arrival or getattr(getattr(self.gateway, "tracker", None), "last", None)
        if seen is None:
            # Chart transitions deliberately reset the tracker. Inspect the first
            # stationary view before rewinding past the currently selected car.
            seen = self.scroller.wait_settled_garage()
        if (not seen or seen.page != "loot_garage" or navigation_blocked(seen)
                or not seen.complete or seen.obs.ocr_reused or seen.obs.reused_from is not None
                or seen.read.provisional or not seen.spec or seen.spec.hazard or seen.spec.modal):
            return None
        visible = self.reader.read_visible(seen.obs.frame, seen.obs.rows, priority_only=True,
                                           read_line=self.read_line or self.reread_roi)
        memory = ViewportMemory()
        count = memory.observe(0, visible, is_eligible=self.policy.is_eligible)
        snapshot = ScanSummary(0, False, False, False, count, tuple(memory.resolved), tuple(memory.fuelled),
                               candidates_seen=memory.resolved_candidates())
        action, target, reason = self.policy.decide(visible, snapshot)
        if action != PolicyAction.PICK or not target or not self.policy.preferred(target):
            return None
        if not self._reconfirm_and_tap_card(seen, target):
            return None
        if run is not None:
            run.log("picker_step", action="pick", reason=reason, swipes=0, visible=len(visible),
                    uncertain=count, swept=False)
        return self._confirm_detail_landing(target, snapshot)

    def _scan(self, run: Run | None, arrival: Sighting | None = None) -> PickerResult:
        try:
            if early := self._visible_priority(run, arrival):
                return early
            seen, saw_left = self.scroller.ensure_origin(arrival=arrival)
        except FaultError as exc:
            return PickerResult(PickerStatus.UNSURE, exc.reason, fault=exc.fault)

        memory = ViewportMemory()
        swipes = 0
        at_left, at_right = saw_left, False
        saw_right = saw_locked = saw_tail = False
        stalled_right = 0
        for _ in range(self.max_swipes + 3):
            if seen is None:
                try:
                    seen = self.scroller.wait_settled_garage()
                except FaultError as exc:
                    return PickerResult(PickerStatus.UNSURE, exc.reason, fault=exc.fault)

            visible = self.reader.read_visible(
                seen.obs.frame, seen.obs.rows, reread_roi=self.reread_roi, read_line=self.read_line
            )
            if self.fuel_skipped:
                visible = [replace(c, playable=False, reason="fuel_temporarily_skipped")
                           if self.fuel_skipped.intersection(candidate_keys(c)) else c for c in visible]
            if self.on_page is not None:
                self.on_page(tuple(visible))
            uncertain_cnt = memory.observe(
                swipes, visible, is_eligible=getattr(self.policy, "is_eligible", None)
            )
            locked_now = bool(getattr(self.reader, "last_locked_tier_reached", False))
            tail_now = bool(getattr(self.reader, "last_at_tail", False))
            saw_locked = saw_locked or locked_now
            saw_tail = saw_tail or tail_now
            saw_right = saw_right or at_right
            swept_to_end = bool(
                saw_left and (
                    saw_right or saw_locked or saw_tail
                    or (at_left and len(visible) < 4 and swipes == 0 and stalled_right >= 1)
                )
            )
            summary = ScanSummary(
                swipes=swipes,
                at_left_edge=at_left,
                at_right_edge=at_right or tail_now,
                swept_to_end=swept_to_end,
                uncertain_count=uncertain_cnt,
                seen_ids=tuple(memory.resolved),
                fuelled_seen_ids=tuple(sorted(memory.fuelled)),
                max_swipes=self.max_swipes,
                candidates_seen=memory.resolved_candidates(),
                locked_tier_reached=saw_locked,
                active_tier=getattr(self.reader, "last_active_tier", None),
            )
            action, target, reason = self.policy.decide(visible, summary)
            if run is not None:
                run.log("picker_step", action=action.value, reason=reason, swipes=swipes,
                        visible=len(visible), uncertain=uncertain_cnt, swept=swept_to_end)

            if action is PolicyAction.PICK and target is not None:
                if not self._reconfirm_and_tap_card(seen, target):
                    seen = None
                    continue
                return self._confirm_detail_landing(target, summary)

            if action is PolicyAction.EMPTY:
                if not (summary.swept_to_end or summary.at_right_edge or summary.locked_tier_reached):
                    return PickerResult(PickerStatus.UNSURE, "empty_invariant_unmet", summary=summary)
                return PickerResult(PickerStatus.EMPTY, reason, summary=summary)

            if action is PolicyAction.UNSURE:
                return PickerResult(PickerStatus.UNSURE, reason, summary=summary)

            direction = "next" if action is PolicyAction.SCROLL_NEXT else "prev"
            try:
                moved, now_left, now_right = self.scroller.step(direction, before=seen)
            except FaultError as exc:
                return PickerResult(PickerStatus.UNSURE, exc.reason, summary=summary, fault=exc.fault)
            seen = self.scroller.last_settled
            swipes += 1
            at_left = now_left
            saw_left = saw_left or at_left
            if direction == "next" and not moved:
                stalled_right += 1
                at_right = True
            else:
                at_right = now_right

        return PickerResult(PickerStatus.UNSURE, "picker_budget_exhausted")
