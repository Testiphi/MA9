"""Hands-free D/C/B/A/S open-cup rotation helper for ``daily.cups`` (``cups_all``)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .chart import Fail, Finish, Outcome
from .recovery import Fault

ALL_CUP_GRADES: tuple[str, ...] = ("D", "C", "B", "A", "S")
_GLOBAL_STOP_REASONS = frozenset({"insufficient_tickets", "refill_unavailable"})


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

    @property
    def retired(self) -> frozenset[str]:
        return frozenset(self.completed | self.exhausted | self.closed)

    def accepts(self, grade: str | None) -> bool:
        return bool(grade and grade in ALL_CUP_GRADES and grade not in self.retired)

    def _sync_report(self) -> None:
        self.report.update(
            completed_cup_grades=sorted(self.completed),
            exhausted_cup_grades=sorted(self.exhausted), closed_cup_grades=sorted(self.closed),
            played_cup_grades=sorted(self.played),
        )

    def record(self, memo: Any, outcome: Outcome) -> bool:
        if outcome.kind != "finished":
            return False
        facts = outcome.facts if isinstance(outcome.facts, Mapping) else {}
        grade = str(getattr(memo, "grade", None) or facts.get("grade") or "").strip().upper()
        reason = facts.get("reason")
        if outcome.result == "round":
            if grade in ALL_CUP_GRADES:
                self.played.add(grade)
            return False
        if outcome.result not in ("goal", "empty", "closed") or reason in _GLOBAL_STOP_REASONS:
            return False
        if reason in ("all_open_cups_finished", "no_open_cups"):
            return False
        if grade in ALL_CUP_GRADES:
            {"goal": self.completed, "closed": self.closed, "empty": self.exhausted}[outcome.result].add(grade)
            return len(self.retired) < len(ALL_CUP_GRADES)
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
        if outcome.kind == "finished" and outcome.result != "round" and len(self.retired) >= len(ALL_CUP_GRADES):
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
        from .. import daily_event_screen as screen

        active = [g for g in ALL_CUP_GRADES if self.accepts(g)]
        for grade in active:
            hit = next(screen.gallery_choices(frame, ev_dir, grade, inspected, allow_slots=False, rows=rows), None)
            if hit is not None:
                return hit
        if allow_slots and active:
            return next(screen.gallery_choices(frame, ev_dir, active[0], inspected, allow_slots=True, rows=rows), None)
        return None

    def exhausted_search(self, *, confirmed=False) -> Finish | Fail:
        if (not confirmed and len(self.retired) < len(ALL_CUP_GRADES)) or self.played - self.retired:
            return Fail(Fault.TRANSIENT, "gallery_search_unconfirmed")
        self._sync_report()
        if self.completed or self.exhausted:
            result = "empty" if self.exhausted else "goal"
            return Finish(
                result,
                {
                    "reason": "all_open_cups_finished",
                    "completed_cup_grades": sorted(self.completed),
                    "exhausted_cup_grades": sorted(self.exhausted), "closed_cup_grades": sorted(self.closed),
                    "played_cup_grades": sorted(self.played),
                },
            )
        return Finish("closed", {"reason": "no_open_cups"})


__all__ = ["ALL_CUP_GRADES", "CupsRotation"]
