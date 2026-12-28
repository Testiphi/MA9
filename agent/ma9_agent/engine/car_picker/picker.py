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
from .column_memory import ColumnBookmark, EventColumnMemory, match_in_columns
from .policy import CarSelectionPolicy, LootCarPolicy, candidate_keys
from .scroll_driver import GarageScrollDriver, ViewportMemory, carousel_distance
from .slot_ranges import SlotIndexTracker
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
        column_memory: EventColumnMemory | None = None,
        event_key: str = "",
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
        self.column_memory = column_memory
        self.event_key = event_key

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
        if button_risk(fresh.obs, same.point, size=(90, 56), artwork=True):
            return False
        ok = bool(self.tap_fn(*same.point))
        self.gateway.foreign_input()
        return ok

    def _can_hand_off(self, seen: Sighting, car: Car) -> bool:
        """Only a clean, playable zero-ticket detail can seed the next launch check."""
        return (isinstance(self.policy, LootCarPolicy) and seen.complete and not seen.obs.ocr_reused
                and not seen.read.provisional and seen.raw.level == Risk.CLEAR
                and seen.facts.get("zero_ticket_verified") is True and seen.facts.get("playable") is True
                and not seen.facts.get("price") and seen.facts.get("touchdrive") is True
                and "发车" in seen.read.controls and type(car.fuel) is int and car.fuel > 0)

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
            if (seen.facts.get("touchdrive") is True and type(car.fuel) is int and car.fuel > 0
                    and (isinstance(self.policy, LootCarPolicy) or car.figures is not None
                         or seen.facts.get("playable") is True)):
                detail_facts = getattr(self.policy, "detail_facts", None)
                extra = detail_facts(candidate, car) if detail_facts is not None else {}
                handoff = self._can_hand_off(seen, car)
                if self.gateway.tracker.streak < 2 and (extra is None or not handoff):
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
                    detail_sighting=seen if handoff else None,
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
            if (found.reason == "detail_identity_mismatch" and not isinstance(self.policy, LootCarPolicy)
                    and run is not None and not reselected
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
            if self.column_memory is not None and self.event_key:
                self.column_memory.invalidate_car(keys, event_key=self.event_key)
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

    def _probe_bookmark_view(self, seen: Sighting, bm: ColumnBookmark, swipes: int, *,
                             allow_adjacent_viewport: bool = False) -> tuple[CarCandidate | None, str, ScanSummary]:
        visible = self.reader.read_visible(
            seen.obs.frame, seen.obs.rows, reread_roi=self.reread_roi, read_line=self.read_line,
        )
        if self.fuel_skipped:
            visible = [replace(c, playable=False, reason="fuel_temporarily_skipped")
                       if self.fuel_skipped.intersection(candidate_keys(c)) else c for c in visible]
        mem = ViewportMemory()
        uncertain = mem.observe(swipes, visible, is_eligible=getattr(self.policy, "is_eligible", None))
        snap = ScanSummary(swipes, self.scroller.at_origin(seen), False, False, uncertain,
                           tuple(mem.resolved), tuple(mem.fuelled), candidates_seen=mem.resolved_candidates())
        cand, zone = match_in_columns(visible, bm, allow_adjacent_viewport=allow_adjacent_viewport)
        if cand is None:
            return None, "", snap
        eligible_fn = getattr(self.policy, "is_eligible", None)
        if callable(eligible_fn) and not eligible_fn(cand):
            return None, "", snap
        action, picked, _ = self.policy.decide(visible, snap)
        if action is PolicyAction.PICK and picked is not None and bm.car_keys.intersection(candidate_keys(picked)):
            return picked, zone, snap
        return None, "", snap

    def _try_column_memory(self, run: Run | None, arrival: Sighting | None = None) -> PickerResult | None:
        """Probe remembered column and adjacent ±1 column for the same event; fall back on mismatch."""
        if self.column_memory is None or not self.event_key or getattr(self.policy, "slot_order", ()):
            return None
        bm = self.column_memory.get(self.event_key)
        if bm is None:
            return None
        drained = set(getattr(self.policy, "drained_ids", ()) or ()) | self.fuel_skipped
        if bm.car_keys.intersection(drained):
            self.column_memory.invalidate(self.event_key)
            return None
        seen = arrival or getattr(getattr(self.gateway, "tracker", None), "last", None)
        if (seen is None or seen.page not in self.scroller.garage_pages or navigation_blocked(seen)
                or not seen.complete or seen.obs.ocr_reused or seen.obs.reused_from is not None
                or seen.read.provisional or not seen.spec or seen.spec.hazard or seen.spec.modal):
            seen = self.scroller.wait_settled_garage()
        # 1) Check current settled viewport (this column + adjacent ±1 column).
        match, zone, snap = self._probe_bookmark_view(seen, bm, 0)
        landed_swipes = 0
        # 2) If not visible here and bookmark was deeper, step to remembered swipe offset.
        if match is None and bm.swipes_from_origin > 0:
            seen, _ = self.scroller.ensure_origin(arrival=seen)
            for step_idx in range(1, min(bm.swipes_from_origin, self.max_swipes) + 1):
                moved, _, at_right = self.scroller.step("next", before=seen)
                seen = self.scroller.last_settled or self.scroller.wait_settled_garage()
                landed_swipes = step_idx
                if not moved or at_right:
                    break
            match, zone, snap = self._probe_bookmark_view(seen, bm, landed_swipes)
            # 3) If still missing at landed offset, peek at most 1 adjacent column viewport.
            if match is None:
                mid_x = seen.obs.frame.shape[1] // 2
                peek_dir = "next" if bm.col_x >= mid_x else "prev"
                if not (peek_dir == "prev" and self.scroller.at_origin(seen)):
                    moved, _, _ = self.scroller.step(peek_dir, before=seen)
                    if moved:
                        seen = self.scroller.last_settled or self.scroller.wait_settled_garage()
                        landed_swipes = max(0, landed_swipes + (1 if peek_dir == "next" else -1))
                        match, zone, snap = self._probe_bookmark_view(
                            seen, bm, landed_swipes, allow_adjacent_viewport=True,
                        )
        if match is None or not self._reconfirm_and_tap_card(seen, match):
            self.column_memory.invalidate(self.event_key)
            if run is not None:
                run.log("picker_step", action="memory_miss", reason="fallback_full_scan",
                        swipes=landed_swipes, visible=0, uncertain=0, swept=False)
            return None
        if run is not None:
            run.log("picker_step", action="memory_hit", reason=zone, swipes=landed_swipes,
                    visible=len(snap.candidates_seen), uncertain=snap.uncertain_count, swept=False)
        res = self._confirm_detail_landing(match, snap)
        if res.status is PickerStatus.READY and res.candidate is not None:
            self.column_memory.remember(self.event_key, res.candidate, landed_swipes)
            return res
        self.column_memory.invalidate(self.event_key)
        return res

    def _fast_pick(self, run: Run | None, arrival: Sighting | None) -> PickerResult | None:
        if remembered := self._try_column_memory(run, arrival):
            return remembered
        if early := self._visible_priority(run, arrival):
            if (
                isinstance(early, PickerResult)
                and early.status is PickerStatus.READY
                and early.candidate
                and self.column_memory
                and self.event_key
            ):
                self.column_memory.remember(self.event_key, early.candidate, 0)
            return early
        return None

    def _scan(self, run: Run | None, arrival: Sighting | None = None) -> PickerResult:
        try:
            if fast := self._fast_pick(run, arrival):
                return fast
            seen, saw_left = self.scroller.ensure_origin(arrival=arrival)
        except FaultError as exc:
            return PickerResult(PickerStatus.UNSURE, exc.reason, fault=exc.fault)

        memory = ViewportMemory()
        slot_tracker = SlotIndexTracker() if getattr(self.policy, "slot_order", ()) else None
        swipes = offset = stalled_right = 0
        at_left, at_right = saw_left, False
        saw_right = saw_locked = saw_tail = False
        for _ in range(self.max_swipes + 3):
            if seen is None:
                try:
                    seen = self.scroller.wait_settled_garage()
                except FaultError as exc:
                    return PickerResult(PickerStatus.UNSURE, exc.reason, fault=exc.fault)

            visible = self.reader.read_visible(
                seen.obs.frame, seen.obs.rows, reread_roi=self.reread_roi, read_line=self.read_line
            )
            if slot_tracker is not None:
                visible = slot_tracker.assign(visible, at_left=at_left)
            if self.fuel_skipped:
                visible = [replace(c, playable=False, reason="fuel_temporarily_skipped")
                           if self.fuel_skipped.intersection(candidate_keys(c)) else c for c in visible]
            if self.on_page is not None:
                self.on_page(tuple(visible))
            uncertain_cnt = memory.observe(swipes, visible, is_eligible=getattr(self.policy, "is_eligible", None))
            locked_now = bool(getattr(self.reader, "last_locked_tier_reached", False))
            tail_now = bool(getattr(self.reader, "last_at_tail", False))
            saw_locked, saw_tail, saw_right = saw_locked or locked_now, saw_tail or tail_now, saw_right or at_right
            swept_to_end = bool(saw_left and (
                saw_right or saw_locked or saw_tail or (at_left and len(visible) < 4 and swipes == 0 and stalled_right >= 1)
            ))
            summary = ScanSummary(
                swipes=swipes, at_left_edge=at_left, at_right_edge=at_right or tail_now, swept_to_end=swept_to_end,
                uncertain_count=uncertain_cnt, seen_ids=tuple(memory.resolved),
                fuelled_seen_ids=tuple(sorted(memory.fuelled)), max_swipes=self.max_swipes,
                candidates_seen=memory.resolved_candidates(), locked_tier_reached=saw_locked,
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
                res = self._confirm_detail_landing(target, summary)
                if res.status is PickerStatus.READY and res.candidate and self.column_memory and self.event_key:
                    self.column_memory.remember(self.event_key, res.candidate, 0 if at_left else offset)
                return res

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
            offset = 0 if at_left else (offset + 1 if direction == "next" and moved else max(0, offset - (1 if moved else 0)))
            if direction == "next" and not moved:
                stalled_right += 1
                at_right = True
            else:
                at_right = now_right

        return PickerResult(PickerStatus.UNSURE, "picker_budget_exhausted")
