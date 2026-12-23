"""Shared cycle policy, availability classification, stop taxonomy, and deduplicated accounting.

Zero-``maa`` importable so formal desktop MFA, Android Chaquopy, and offline audits share
the exact same decision logic.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any, Mapping

from .mp_event_screen import TRIAL_TIERS
from .mp_stats import atomic_json

# Termination categories shared across desktop MFA and Android BasicCycle.
STOP_TARGET_REACHED = "target_reached"
STOP_GRACEFUL_FINISH = "graceful_finish"
STOP_EMERGENCY = "emergency_stop"

STOP_CATEGORY_LABELS: dict[str, str] = {
    STOP_TARGET_REACHED: "达标",
    STOP_GRACEFUL_FINISH: "在途收尾",
    STOP_EMERGENCY: "急停",
}

# Explicit race lifecycle states.
RACE_STATE_IDLE = "idle"
RACE_STATE_RESERVED = "reserved"
RACE_STATE_START_SENT = "start_sent"
RACE_STATE_ENTERED = "entered"
RACE_STATE_SETTLED = "settled"
RACE_STATE_RETURNED = "returned"
RACE_STATE_SUSPECTED_START = "suspected_start"

# Availability classification when no race starts.
AVAIL_CONFIRMED_NO_FUEL = "confirmed_no_fuel"
AVAIL_NO_SUITABLE_CAR = "no_suitable_car"
AVAIL_RECOGNITION_UNCERTAIN = "recognition_uncertain"

AVAIL_LABELS: dict[str, str] = {
    AVAIL_CONFIRMED_NO_FUEL: "确定缺油",
    AVAIL_NO_SUITABLE_CAR: "无合适车",
    AVAIL_RECOGNITION_UNCERTAIN: "识别不明",
}

# Shared bounded natural-fuel recovery schedules (existing fuel only, never refill).
CYCLE_FUEL_WAIT_S = 180
MAX_CYCLE_FUEL_WAITS = 6
IDLE_DELAYS: tuple[int, ...] = (300, 900, 1800)

UNCERTAIN_EVENT_CARD_REASONS: frozenset[str] = frozenset(
    {
        "identity_unknown",
        "league_unverified",
        "conflicting_fuel",
        "conflicting_score",
        "score_unverified",
    }
)

UNCERTAIN_DETAIL_REASONS: frozenset[str] = frozenset(
    {
        "unknown_max_rank",
        "rating_unverified",
        "fallback_identity_conflict",
        "conflicting_fuel",
        "fuel_unverified",
        "score_unverified",
    }
)

UNCERTAIN_SELECTION_STATUSES: frozenset[str] = frozenset(
    {
        "no_complete_cards",
        "selection_failed:no_complete_cards",
        "unknown_max_rank",
        "rating_unverified",
        "league_unknown",
        "stop_metric_unknown",
        "event_score_unverified",
        "event_detail_unverified",
        "event_positions_unverified",
        "event_head_unverified",
        "event_list_gap",
        "event_list_stalled",
        "event_list_limit",
        "vehicle_unverified",
        "fuel_or_wallet_unverified",
        "event_balance_unverified",
        "event_fuel_conflict",
        "event_score_conflict",
    }
)

EMPTY_EVENT_STATUSES: frozenset[str] = frozenset(
    {"event_no_available_car", "event_no_recommended_car"}
)

EMPTY_CLASSIC_STATUSES: frozenset[str] = frozenset(
    {"selection_failed:no_playable_car_found", "no_playable_car_found"}
)


@dataclass(frozen=True)
class AvailabilityVerdict:
    """Explicit classification of a non-start selection outcome.

    - ``confirmed_no_fuel``: may switch car / switch item / wait for natural fuel recovery.
    - ``no_suitable_car``: may switch item; do not blindly wait for fuel recovery.
    - ``recognition_uncertain``: MUST stop for review; never auto-wait or skip as no-fuel.
    """

    kind: str
    wait_eligible: bool
    switch_item_eligible: bool
    stop_for_review: bool
    detail: str
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return AVAIL_LABELS.get(self.kind, self.kind)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "label": self.label,
            "wait_eligible": self.wait_eligible,
            "switch_item_eligible": self.switch_item_eligible,
            "stop_for_review": self.stop_for_review,
            "detail": self.detail,
            "counts": dict(self.counts),
        }


def _event_card_state(card: Mapping[str, Any], trial: bool, league: Any) -> str:
    """Return a reason for exclusion, never an authorization to select a car."""
    reason = card.get("reason")
    if reason == "locked_or_upgrade":
        return "ineligible"
    if trial:
        required = card.get("required_league")
        if required not in TRIAL_TIERS or league not in TRIAL_TIERS:
            return "uncertain"
        if TRIAL_TIERS.index(required) > TRIAL_TIERS.index(league):
            return "ineligible" if reason in ("higher_league", "no_fuel_indicator") else "uncertain"
    fuel = card.get("fuel")
    if (not isinstance(fuel, (list, tuple)) or len(fuel) != 2
            or not all(type(n) is int for n in fuel) or not 1 <= fuel[1] <= 12
            or not 0 <= fuel[0] <= fuel[1]):
        return "uncertain"
    if reason in ("fuel_unverified", "no_fuel_indicator") and fuel[0] == 0:
        return "confirmed_zero_fuel"
    score, maximum = card.get("score"), card.get("maximum")
    if (reason is not None or not fuel[0] or type(score) is not int
            or type(maximum) is not int or not 0 < score <= maximum):
        return "uncertain"
    return "above_floor" if score * 10 > maximum * 9 else "below_floor"


def _event_availability(event: str, code: str, data: Mapping[str, Any]) -> AvailabilityVerdict:
    """Reconcile overlapping pages and the actual selection scope before switching tasks."""
    counts = dict(pages=0, cards=0, eligible_cards=0, ineligible=0, confirmed_zero_fuel=0,
                  outside_slots=0, uncertain=0)

    def stop(detail: str) -> AvailabilityVerdict:
        counts["uncertain"] += 1
        return AvailabilityVerdict(AVAIL_RECOGNITION_UNCERTAIN, False, False, True, detail, counts)

    pages = data.get("event_pages")
    trial = event == "trial"
    lobby = data.get("lobby")
    league = lobby.get("league") if isinstance(lobby, Mapping) else None
    if (event not in ("trial", "weekend") or (trial and league not in TRIAL_TIERS)
            or not isinstance(pages, list) or not pages):
        return stop("车池巡检缺少页面或段位证据")
    counts["pages"] = len(pages)
    seen = {}
    for page in pages:
        if not isinstance(page, list) or not page:
            return stop("车池巡检页面不完整")
        for card in page:
            counts["cards"] += 1
            vehicle = card.get("vehicle_id") if isinstance(card, Mapping) else None
            if not isinstance(vehicle, str) or not vehicle.strip() or "reason" not in card:
                return stop("车卡身份或状态缺失")
            state = _event_card_state(card, trial, league)
            if state == "uncertain":
                return stop("车卡身份、准入、燃油或性能分未核实")
            proof = (state, card.get("required_league"), card.get("fuel"), card.get("score"),
                     card.get("maximum"), card.get("fixed"))
            if seen.setdefault(vehicle, proof) != proof:
                return stop("翻页时同一车辆的准入、燃油或性能分不一致")

    candidates = data.get("event_candidates")
    fueled = sum(p[0] in ("above_floor", "below_floor") for p in seen.values())
    if type(candidates) is not int or candidates != fueled:
        return stop("车池可用数与逐车凭据不符")
    included = set(seen)
    if "event_slot_order" in data:
        from .car_slots import series_positions, slot_order
        try:
            slots = slot_order(data["event_slot_order"])
            positions = series_positions(pages, trial)
        except (KeyError, TypeError, ValueError, IndexError, ArithmeticError):
            return stop("指定车位与车池位置未核实")
        if set(positions) != included:
            return stop("指定车位缺少完整定位")
        included = {car for car, slot in positions.items() if slot in slots}
        counts["outside_slots"] = len(seen) - len(included)

    states = [seen[vehicle][0] for vehicle in included]
    counts["eligible_cards"] = states.count("above_floor") + states.count("below_floor")
    counts["ineligible"] = states.count("ineligible")
    counts["confirmed_zero_fuel"] = empty = states.count("confirmed_zero_fuel")
    if code == "event_no_recommended_car":
        if "above_floor" in states or "below_floor" not in states:
            return stop("性能分门槛与车池证据不符")
        detail = "有油候选车均未达性能分要求"
    elif counts["eligible_cards"]:
        return stop("仍有可用燃油，选车结果与车池证据不符")
    elif empty:
        return AvailabilityVerdict(AVAIL_CONFIRMED_NO_FUEL, True, True, False,
                                   f"确认 {empty} 辆候选车已空油", counts)
    else:
        detail = "指定车位无符合条件的车辆" if "event_slot_order" in data else "本期无符合参赛条件的车辆"
    return AvailabilityVerdict(AVAIL_NO_SUITABLE_CAR, False, True, False, detail, counts)


def classify_selection_outcome(
    event: str,
    status: str | None,
    row: Mapping[str, Any] | None = None,
) -> AvailabilityVerdict | None:
    """Classify non-start selection results into confirmed_no_fuel / no_suitable_car / recognition_uncertain.

    Returns ``None`` for statuses that are not car-availability outcomes (e.g. completed,
    stopped_target_reached, stopped_popup_guard, account_conflict).
    """
    code = str(status or "").strip()
    if not code:
        return None
    if code in UNCERTAIN_SELECTION_STATUSES:
        return AvailabilityVerdict(
            kind=AVAIL_RECOGNITION_UNCERTAIN,
            wait_eligible=False,
            switch_item_eligible=False,
            stop_for_review=True,
            detail=f"选车或赛前信息未核实（{code}）",
            counts={"uncertain": 1},
        )

    data = dict(row or {})

    if code in EMPTY_EVENT_STATUSES:
        return _event_availability(event, code, data)

    if code in EMPTY_CLASSIC_STATUSES:
        selection = data.get("selection") if isinstance(data.get("selection"), Mapping) else {}
        card_counts = (
            selection.get("card_counts")
            if isinstance(selection.get("card_counts"), Mapping)
            else data.get("card_counts")
        )
        attempts = selection.get("attempts") if isinstance(selection.get("attempts"), list) else data.get("attempts")
        attempts = attempts if isinstance(attempts, list) else []

        below_floor_attempts = 0
        uncertain_attempts = 0
        locked_attempts = 0
        zero_fuel_detail_attempts = 0

        for attempt in attempts:
            if not isinstance(attempt, Mapping):
                continue
            strength = attempt.get("strength") if isinstance(attempt.get("strength"), Mapping) else {}
            perf = attempt.get("performance") if isinstance(attempt.get("performance"), Mapping) else {}
            detail = attempt.get("detail") if isinstance(attempt.get("detail"), Mapping) else {}
            s_reason = strength.get("reason")
            p_reason = perf.get("reason")
            if s_reason == "below_rank_floor" or p_reason == "below_rank_floor":
                below_floor_attempts += 1
            elif s_reason in UNCERTAIN_DETAIL_REASONS or p_reason in UNCERTAIN_DETAIL_REASONS:
                uncertain_attempts += 1
            if detail:
                if detail.get("blocked_by_star_up_or_unlock"):
                    locked_attempts += 1
                elif detail.get("fuel_cur") == 0:
                    zero_fuel_detail_attempts += 1
                elif detail.get("blocked_reason") in ("conflicting_fuel", "fuel_unverified"):
                    uncertain_attempts += 1
                elif detail.get("playable") is False and detail.get("fuel_cur") is None and not detail.get("blocked_by_star_up_or_unlock"):
                    uncertain_attempts += 1

        if isinstance(card_counts, Mapping):
            pages = int(card_counts.get("pages", 0))
            complete = int(card_counts.get("complete", 0))
            fuel_known = int(card_counts.get("fuel_known", 0))
            has_explicit_no_oil = "no_oil" in card_counts
            no_oil = int(card_counts.get("no_oil", 0)) if has_explicit_no_oil else 0
            fuel_unknown = (
                int(card_counts.get("fuel_unknown", 0))
                if "fuel_unknown" in card_counts
                else max(0, complete - fuel_known)
            )
            below_floor = max(below_floor_attempts, int(card_counts.get("below_floor", 0)))
            uncertain_total = max(uncertain_attempts, int(card_counts.get("uncertain_detail", 0))) + fuel_unknown
            counts = {
                "pages": pages,
                "complete": complete,
                "fuel_known": fuel_known,
                "confirmed_zero_fuel": no_oil + zero_fuel_detail_attempts,
                "below_floor": below_floor,
                "ineligible": locked_attempts + below_floor,
                "uncertain": uncertain_total,
            }
            if complete == 0 or uncertain_total > 0:
                return AvailabilityVerdict(
                    kind=AVAIL_RECOGNITION_UNCERTAIN,
                    wait_eligible=False,
                    switch_item_eligible=False,
                    stop_for_review=True,
                    detail=(
                        f"选车页识别不明（未知油量 {fuel_unknown}，详情未核实 {max(uncertain_attempts, int(card_counts.get('uncertain_detail', 0)))}）"
                        if complete > 0
                        else "未扫描到完整车卡"
                    ),
                    counts=counts,
                )
            if (no_oil + zero_fuel_detail_attempts) > 0 or (
                not has_explicit_no_oil and fuel_known == complete and below_floor == 0 and locked_attempts == 0
            ):
                confirmed_cnt = no_oil + zero_fuel_detail_attempts if has_explicit_no_oil else complete
                return AvailabilityVerdict(
                    kind=AVAIL_CONFIRMED_NO_FUEL,
                    wait_eligible=True,
                    switch_item_eligible=True,
                    stop_for_review=False,
                    detail=f"确认 {confirmed_cnt} 辆候选车已空油",
                    counts=counts,
                )
            return AvailabilityVerdict(
                kind=AVAIL_NO_SUITABLE_CAR,
                wait_eligible=False,
                switch_item_eligible=True,
                stop_for_review=False,
                detail=f"无合适可用车（低于性能分门限 {below_floor} 辆，锁定/升星 {locked_attempts} 辆）",
                counts=counts,
            )

        if uncertain_attempts > 0:
            return AvailabilityVerdict(
                kind=AVAIL_RECOGNITION_UNCERTAIN,
                wait_eligible=False,
                switch_item_eligible=False,
                stop_for_review=True,
                detail=f"详情页存在 {uncertain_attempts} 次识别不明，已停止等待复核",
                counts={"uncertain": uncertain_attempts},
            )
        if below_floor_attempts > 0 and zero_fuel_detail_attempts == 0:
            return AvailabilityVerdict(
                kind=AVAIL_NO_SUITABLE_CAR,
                wait_eligible=False,
                switch_item_eligible=True,
                stop_for_review=False,
                detail=f"无合适可用车（低于性能分门限 {below_floor_attempts} 辆）",
                counts={"below_floor": below_floor_attempts},
            )
        return AvailabilityVerdict(
            kind=AVAIL_CONFIRMED_NO_FUEL,
            wait_eligible=True,
            switch_item_eligible=True,
            stop_for_review=False,
            detail="候选车暂无可用燃油",
            counts={"confirmed_zero_fuel": zero_fuel_detail_attempts},
        )

    return None


def race_lifecycle_state(row: Mapping[str, Any] | None) -> str:
    """Derive explicit race lifecycle state from a round record."""
    if not isinstance(row, Mapping):
        return RACE_STATE_IDLE
    attempted = row.get("start_attempted") is True
    sent = row.get("start_sent") is True
    entered = row.get("entered") is True
    settled = row.get("settled") is True
    returned = row.get("returned") is True
    if sent and entered and settled and returned:
        return RACE_STATE_RETURNED
    if sent and entered and settled:
        return RACE_STATE_SETTLED
    if sent and entered:
        return RACE_STATE_ENTERED
    if sent:
        return RACE_STATE_START_SENT
    if attempted:
        return RACE_STATE_SUSPECTED_START
    return RACE_STATE_IDLE


def forbids_resend(row: Mapping[str, Any] | None) -> bool:
    """Return True whenever a launch was attempted or sent without confirmed settlement & return."""
    state = race_lifecycle_state(row)
    return state in (
        RACE_STATE_RESERVED,
        RACE_STATE_SUSPECTED_START,
        RACE_STATE_START_SENT,
        RACE_STATE_ENTERED,
        RACE_STATE_SETTLED,
    )


@dataclass
class ReconnectBudget:
    """Whole-run account-conflict reconnect budget shared across all tasks in one run."""

    policy: str
    limit: int = 1
    used: int = 0

    def active_policy(self) -> str:
        return "stop" if self.used >= self.limit else self.policy

    def consume(self, count: int = 1) -> None:
        if type(count) is int and count > 0:
            self.used += count

    @property
    def exhausted(self) -> bool:
        return self.used >= self.limit


@dataclass
class ReceiptEntry:
    key: str
    session: str
    round_index: int
    gain: int
    source: str = "live"
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def receipt_id(self) -> str:
        return f"{self.key}:{self.session}:{self.round_index}"


class ReceiptLedger:
    """Idempotent deduplicated settlement ledger keyed by (event, session, round_index)."""

    def __init__(self, entries: Mapping[str, dict[str, Any]] | None = None) -> None:
        self._entries: dict[str, dict[str, Any]] = dict(entries or {})

    @staticmethod
    def make_id(key: str, session: str, round_index: int) -> str:
        if not isinstance(key, str) or not key.strip():
            raise ValueError("回执项目标识无效")
        if not isinstance(session, str) or not session.strip():
            raise ValueError("回执会话编号无效")
        if type(round_index) is not int or round_index < 1:
            raise ValueError("回执局号无效")
        return f"{key.strip()}:{session.strip()}:{round_index}"

    def contains(self, key: str, session: str, round_index: int) -> bool:
        return self.make_id(key, session, round_index) in self._entries

    def record_once(
        self,
        key: str,
        session: str,
        round_index: int,
        gain: int,
        *,
        source: str = "live",
        extra: Mapping[str, Any] | None = None,
    ) -> bool:
        if type(gain) is not int or gain < 0:
            raise ValueError("回执金币收益无效")
        rid = self.make_id(key, session, round_index)
        if rid in self._entries:
            return False
        entry = ReceiptEntry(
            key=key.strip(),
            session=session.strip(),
            round_index=round_index,
            gain=gain,
            source=str(source or "live"),
            extra=dict(extra or {}),
        )
        self._entries[rid] = asdict(entry)
        return True

    @property
    def total_races(self) -> int:
        return len(self._entries)

    @property
    def total_coins(self) -> int:
        return sum(int(item["gain"]) for item in self._entries.values())

    def keys(self) -> list[str]:
        return sorted(self._entries)

    def snapshot(self) -> dict[str, Any]:
        return {
            "total_races": self.total_races,
            "total_coins": self.total_coins,
            "entries": dict(self._entries),
        }

    def save(self, path: Path) -> None:
        atomic_json(path, self.snapshot())

    @classmethod
    def load(cls, path: Path) -> "ReceiptLedger":
        if not path.is_file():
            return cls()
        raw = json.loads(path.read_bytes())
        entries = raw.get("entries") if isinstance(raw, dict) else None
        if not isinstance(entries, dict):
            raise ValueError("去重账本格式损坏")
        return cls(entries)
