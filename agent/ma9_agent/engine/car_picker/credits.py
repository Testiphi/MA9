"""Rating-based search for the daily credit event. Only live cards can be selected."""
from dataclasses import dataclass

from .policy import DailyEventCarPolicy
from .types import PolicyAction


@dataclass(frozen=True, kw_only=True)
class CreditsCarPolicy(DailyEventCarPolicy):
    # A 295-car two-row garage spans ~148 columns, even without unowned cards.
    survey_limit = 192
    top_rating: int

    def _decide_general(self, visible, eligible_visible, summary):
        # All four goals are reachable. There is no need to see the last column.
        best = max(eligible_visible, key=lambda c: (c.score, c.fuel), default=None)
        if best and best.score >= self.top_rating:
            return PolicyAction.PICK, best, "highest_score"
        if not (summary.at_right_edge or summary.swept_to_end or summary.rewinds
                or summary.swipes >= summary.max_swipes):
            return PolicyAction.SCROLL_NEXT, None, "survey_highest"

        # Wide jumps can skip columns. Walk back one column at a time until the
        # best observed score (or a better one) is physically available again.
        previous = max((c.score for c in summary.candidates_seen if self.is_eligible(c)), default=0)
        if best and best.score >= previous:
            return PolicyAction.PICK, best, "highest_score"
        if not summary.at_left_edge:
            return PolicyAction.SCROLL_PREV, None, "rewind"
        # A partial search is not evidence of fuel exhaustion.
        return PolicyAction.UNSURE, None, "scan_not_at_end"
