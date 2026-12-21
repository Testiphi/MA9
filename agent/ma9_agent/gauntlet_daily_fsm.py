"""Gauntlet (对决 / 擂台) daily state machine fusing MA9's existing screen evidence chain.

Design principles:
  1. Reuse MA9's calibrated evidence parsers rather than duplicating heuristics:
       - ``common_popups.classify_common_popup`` (interrupts & currency guard first)
       - ``duel_home_zone.observe_home_zone`` (home Duel card & zone V/IV gate)
       - ``mea_map_layout.parse_ma9_gauntlet_screen`` + ``extract_attack_snapshot``
         (qualifier / challenge / result_cards / defense_cards / defense_rows / attack_rows)
       - ``duel_attack_session.decide_attack_action`` (BO5 win/loss/early-finish boundary)
       - ``currency_guard.inspect_gauntlet_refresh_button`` &
         ``inspect_gauntlet_refresh_confirm_modal`` (hard blue-token prevention)
       - ``race_strategy_schema.RaceStrategyCatalog`` (83-track Strategy v2 bundle)
  2. Grounded in real CN client screenshots under ``captures/reference_tablet/duel/``
     and ``captures/多人游戏_对决_*.png`` while remaining EN-compatible.
  3. Fail-closed safety defaults:
       - Zero tickets stop by default. A separate time-limited, single-use
         acceptance option can open the verified ticket offer at zero.
       - Transient glove popups (``+2/+3/+5``) are ignored in favour of the
         stable ``n/22`` counter.
       - Blue-token refresh interception terminates the current run.
       - ``allow_start_race`` and ``allow_submit_qualification`` default to
         explicit opt-in so dry-run / observation sessions never start a race.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
import re
import time
import unicodedata
from typing import Any, Callable, Iterable, Mapping

import cv2
import numpy as np

from .common_popups import (
    CommonPopupKind,
    PopupActionKind,
    PopupCategory,
    PopupDetection,
    classify_common_popup,
    is_checkbox_guide,
)
from .currency_guard import (
    CurrencyVerdict,
    GAUNTLET_REFRESH_ROIS_720P,
    SpendDecisionStatus,
    inspect_gauntlet_refresh_button,
)
from .duel_attack_session import decide_attack_action
from .duel_home_zone import observe_home_zone
from .mea_map_layout import extract_attack_snapshot, parse_ma9_gauntlet_screen
from .gauntlet_bo5 import BANNER_HINT, read_banner, result_problem
from .gauntlet_controls import (
    claim_chest, close_verified_modal, refresh_opponents, verified_race_target,
)
from .gauntlet_progress import live_progress, completion, located
from .gauntlet_guard import DailyGuard, Halt, merged as screen_text, reject_risk, require_clear
from .mp_control import stopping
from .race_strategy_schema import DEFAULT_ALLOWED_LIVE_STATUSES, RaceStrategyCatalog
from .selection_runtime import frame_of, ocr_roi
from .viewport import Anchor, VAnchor, layout_of_frame


# Daily chest glove thresholds confirmed in Gauntlet UI
GAUNTLET_CHEST_THRESHOLDS: tuple[int, ...] = (1, 5, 10, 18, 22)
DEFAULT_TARGET_GLOVES = 22
DEFAULT_SANDBAGGER_AVG_RANK_MAX = 1850
DEFAULT_OPPONENT_GLOVE_REWARDS: tuple[int, int, int] = (2, 3, 5)

# Canonical 1280x720 coordinates (scaled/calibrated for CN 16:9 UI)
GAUNTLET_COORDS_720P: dict[str, tuple[int, int]] = {
    "home_duel_card": (930, 330),
    "intro_qualification_btn": (1100, 680),
    "back_top_left": (38, 30),
    "lobby_defense_btn": (818, 684),
    "lobby_challenge_btn": (1115, 684),
    "lobby_log_btn": (555, 307),
    "lobby_daily_drawer": (269, 689),
    "qual_auto_select": (120, 658),
    "qual_play_btn": (1115, 658),
    "qual_finish_btn": (1080, 664),
    "defense_keep_home_time": (240, 675),
    "defense_submit_time": (1040, 675),
    "attack_play_btn": (1115, 658),
    "attack_finish_top_right": (1140, 96),
    "bo5_next_race_btn": (1116, 655),
    "bo5_return_lobby_btn": (210, 655),
    "attack_result_continue_btn": (1040, 675),
    "opp_refresh_btn": (1080, 142),
}

GAUNTLET_OPP_INFO_PTS_720P: tuple[tuple[int, int], ...] = (
    (256, 252),
    (660, 252),
    (1063, 252),
)

GAUNTLET_OPP_CHALLENGE_BTNS_720P: tuple[tuple[int, int], ...] = (
    (252, 536),
    (655, 536),
    (1058, 536),
)

GAUNTLET_CHALLENGE_CHESTS_720P: tuple[tuple[int, int], ...] = (
    (439, 653),
    (570, 653),
    (699, 653),
    (829, 653),
    (960, 653),
)

GAUNTLET_LOBBY_CHESTS_720P: tuple[tuple[int, int], ...] = (
    (271, 653),
    (360, 653),
    (449, 653),
    (537, 653),
    (624, 653),
)

_GAUNTLET_COORD_ANCHORS: dict[str, tuple[Anchor, VAnchor]] = {
    "home_duel_card": ("center", "center"),
    "intro_qualification_btn": ("right", "bottom"),
    "back_top_left": ("left", "top"),
    "lobby_defense_btn": ("right", "bottom"),
    "lobby_challenge_btn": ("right", "bottom"),
    "lobby_log_btn": ("center", "center"),
    "lobby_daily_drawer": ("left", "bottom"),
    "qual_auto_select": ("left", "bottom"),
    "qual_play_btn": ("right", "bottom"),
    "qual_finish_btn": ("right", "bottom"),
    "defense_keep_home_time": ("left", "bottom"),
    "defense_submit_time": ("right", "bottom"),
    "attack_play_btn": ("right", "bottom"),
    "attack_finish_top_right": ("right", "top"),
    "bo5_next_race_btn": ("right", "bottom"),
    "bo5_return_lobby_btn": ("left", "bottom"),
    "attack_result_continue_btn": ("right", "bottom"),
    "opp_refresh_btn": ("right", "top"),
}


def gauntlet_coord(name: str, frame: np.ndarray | None = None) -> tuple[int, int]:
    """Project a canonical 1280x720 Gauntlet control coordinate to ``frame``'s Expand canvas."""
    anchor, v_anchor = _GAUNTLET_COORD_ANCHORS[name]
    return layout_of_frame(frame).point_to_canvas(GAUNTLET_COORDS_720P[name], anchor, v_anchor=v_anchor)


def gauntlet_opp_info_pt(index: int, frame: np.ndarray | None = None) -> tuple[int, int]:
    return layout_of_frame(frame).point_to_canvas(
        GAUNTLET_OPP_INFO_PTS_720P[index], "center", v_anchor="center"
    )


def gauntlet_opp_challenge_pt(index: int, frame: np.ndarray | None = None) -> tuple[int, int]:
    return layout_of_frame(frame).point_to_canvas(
        GAUNTLET_OPP_CHALLENGE_BTNS_720P[index], "center", v_anchor="center"
    )


def gauntlet_challenge_chest_pt(index: int, frame: np.ndarray | None = None) -> tuple[int, int]:
    return layout_of_frame(frame).point_to_canvas(
        GAUNTLET_CHALLENGE_CHESTS_720P[index], "center", v_anchor="bottom"
    )


def gauntlet_lobby_chest_pt(index: int, frame: np.ndarray | None = None) -> tuple[int, int]:
    return layout_of_frame(frame).point_to_canvas(
        GAUNTLET_LOBBY_CHESTS_720P[index], "left", v_anchor="bottom"
    )


class GauntletScreenState(str, Enum):
    """Unified screen states across the full Gauntlet daily lifecycle."""

    POPUP_INTERRUPT = "popup_interrupt"
    HOME_DUEL_CARD = "home_duel_card"
    QUALIFICATION_INTRO = "qualification_intro"
    QUALIFICATION_SETUP = "qualification_setup"
    QUALIFICATION_RESULTS = "qualification_results"
    QUALIFICATION_FAILED_ZERO = "qualification_failed_zero"
    QUALIFICATION_RESTART_CONFIRM = "qualification_restart_confirm"
    RANKED_LOBBY = "ranked_lobby"
    REVENGE_LOG = "revenge_log"
    DEFENSE_OVERVIEW = "defense_overview"
    DEFENSE_RESULT_SUMMARY = "defense_result_summary"
    CHALLENGE_OPPONENTS = "challenge_opponents"
    OPPONENT_INFO_MODAL = "opponent_info_modal"
    ATTACK_SQUAD = "attack_squad"
    BO5_RACE_RESULT = "bo5_race_result"
    BO5_BLOCKED_RESULT = "bo5_blocked_result"
    ATTACK_RESULT_SUMMARY = "attack_result_summary"
    UNKNOWN = "unknown"


class GauntletDailyMode(str, Enum):
    """Operational mode of the Gauntlet daily state machine."""

    OBSERVE_ONLY = "observe_only"
    SANDBAG_DAILY = "sandbag_daily"
    QUALIFIER_HOLD = "qualifier_hold"


class GauntletActionKind(str, Enum):
    """Discrete state-machine decision emitted for one observation tick."""

    DISMISS_POPUP = "dismiss_popup"
    ENTER_DUEL_FROM_HOME = "enter_duel_from_home"
    ENTER_QUALIFICATION = "enter_qualification"
    RESTART_ZERO_QUALIFICATION = "restart_zero_qualification"
    CONFIRM_RESTART_QUALIFICATION = "confirm_restart_qualification"
    SETUP_DEFENSE_LINEUP = "setup_defense_lineup"
    START_QUALIFICATION_RACES = "start_qualification_races"
    SUBMIT_QUALIFICATION = "submit_qualification"
    HOLD_QUALIFICATION_BACK = "hold_qualification_back"
    KEEP_HOME_DEFENSE_TIME = "keep_home_defense_time"
    SUBMIT_DEFENSE_TIME = "submit_defense_time"
    OPEN_REVENGE_LOG = "open_revenge_log"
    TRIGGER_REVENGE = "trigger_revenge"
    CLOSE_SUBSCREEN_BACK = "close_subscreen_back"
    OPEN_CHALLENGE_OPPONENTS = "open_challenge_opponents"
    CLAIM_DAILY_CHEST = "claim_daily_chest"
    INSPECT_OPPONENT_INFO = "inspect_opponent_info"
    CLOSE_OPPONENT_INFO = "close_opponent_info"
    REFRESH_OPPONENTS = "refresh_opponents"
    CHALLENGE_OPPONENT = "challenge_opponent"
    PLAN_AND_SELECT_ATTACK_LINEUP = "plan_and_select_attack_lineup"
    START_ATTACK_RACE = "start_attack_race"
    ADVANCE_BO5_NEXT_RACE = "advance_bo5_next_race"
    FINISH_ATTACK_EARLY = "finish_attack_early"
    CONTINUE_ATTACK_SUMMARY = "continue_attack_summary"
    REREAD_BOUNDED = "reread_bounded"
    STOP_DAILY_DONE = "stop_daily_done"
    STOP_NO_TICKETS = "stop_no_tickets"
    STOP_SAVED_TICKETS = "stop_saved_tickets"
    STOP_HOLD_QUALIFIED = "stop_hold_qualified"
    STOP_DRY_RUN_READY = "stop_dry_run_ready"
    STOP_HANDOFF_CRITICAL = "stop_handoff_critical"
    STOP_SAFETY_BLOCKED = "stop_safety_blocked"
    STOP_UNKNOWN_BUDGET = "stop_unknown_budget"


@dataclass(frozen=True, slots=True)
class GauntletDailyPolicy:
    """Explicit safety and gameplay policy knobs for the Gauntlet state machine."""

    mode: GauntletDailyMode = GauntletDailyMode.OBSERVE_ONLY
    target_gloves: int = DEFAULT_TARGET_GLOVES
    prefer_revenge: bool = True
    prefer_sandbagger: bool = True
    sandbagger_avg_rank_max: int = DEFAULT_SANDBAGGER_AVG_RANK_MAX
    lineup_only: bool = False
    one_race: bool = False
    pause_at_three: bool = False
    finish_at_three: bool = False
    defense_only: bool = False
    inspect_only: bool = False
    allow_ticket_fill: bool = False
    daily_blue_tickets: bool = False
    allow_coin_refresh: bool = False
    refresh_per_attack: bool = False
    max_coin_refresh_cost: int = 200_000
    daily_coin_refresh_limit: int = 5
    control_score_after_3_wins: bool = False
    allow_start_race: bool = False
    allow_submit_qualification: bool = False
    snipe_submit_now: bool = False
    submit_improved_defense: bool = False
    allow_strategy_statuses: tuple[str, ...] = DEFAULT_ALLOWED_LIVE_STATUSES
    max_unknown_ticks: int = 4
    max_steps: int = 40
    confirmed_only: bool = False
    ranked_attack_only: bool = False

    def __post_init__(self):
        # A string mode must not silently bypass the identity-based dry-run gate.
        object.__setattr__(self, "mode", GauntletDailyMode(self.mode))
        if self.ranked_attack_only:
            if (self.mode is not GauntletDailyMode.SANDBAG_DAILY or not self.confirmed_only
                    or self.allow_ticket_fill or self.daily_blue_tickets or self.allow_coin_refresh
                    or self.refresh_per_attack or self.allow_submit_qualification or self.snipe_submit_now
                    or self.submit_improved_defense or self.defense_only or self.lineup_only
                    or self.control_score_after_3_wins or self.finish_at_three or self.pause_at_three
                    or type(self.allow_start_race) is not bool
                    or self.one_race is not self.allow_start_race or self.inspect_only is not (not self.allow_start_race)):
                raise ValueError("仅允许已进组预演或现有券进攻一场")
        if self.confirmed_only:
            # The ticket-saving schedule must not inherit spending choices
            # or bypass profile inspection through the revenge shortcut.
            for key in ("prefer_revenge", "allow_ticket_fill", "daily_blue_tickets",
                        "allow_coin_refresh", "refresh_per_attack"):
                object.__setattr__(self, key, False)


@dataclass(frozen=True, slots=True)
class OpponentProfile:
    """Parsed opponent 5-car rating snapshot from the Opponent Info modal."""

    index: int
    ranks: tuple[int, ...]
    total_rank: int
    avg_rank: float
    is_sandbagger: bool
    glove_reward: int = 0
    raw_text: str = ""
    grades: tuple[str, ...] = ()
    mea_checked: int = 0
    mea_misses: int = 0

    @property
    def low_class_count(self) -> int:
        return sum(grade in ("C", "D") for grade in self.grades)

    @property
    def confirmed_sandbagger(self) -> bool:
        return len(self.ranks) == len(self.grades) == 5 and self.low_class_count >= 3

    @property
    def likely_auto(self):
        return (len(self.ranks) == 5 and self.mea_checked >= 4 and self.mea_misses >= 3
                and all(a >= b for a, b in zip(self.ranks, self.ranks[1:])))

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "ranks": list(self.ranks), "grades": list(self.grades),
            "mea_checked": self.mea_checked, "mea_misses": self.mea_misses,
            "likely_auto": self.likely_auto,
            "low_class_count": self.low_class_count,
            "confirmed_sandbagger": self.confirmed_sandbagger,
            "count": len(self.ranks),
            "total_rank": self.total_rank,
            "avg_rank": round(self.avg_rank, 1),
            "is_sandbagger": self.is_sandbagger,
            "glove_reward": self.glove_reward,
            "raw_text": self.raw_text,
        }


@dataclass(frozen=True, slots=True)
class GauntletObservation:
    """Structured single-frame evidence produced by ``observe_gauntlet_screen``."""

    screen: GauntletScreenState
    reason: str
    evidence_sources: tuple[str, ...] = ()
    selected_zone: str | None = None
    tickets_cur: int | None = None
    tickets_max: int | None = None
    gloves_cur: int | None = None
    gloves_max: int | None = None
    popup: PopupDetection | None = None
    layout_result: dict[str, Any] | None = None
    attack_snapshot: dict[str, Any] | None = None
    ready_to_start: bool = False
    revenge_target: tuple[int, int] | None = None
    home_duel_target: tuple[int, int] | None = None
    home_layout_mode: str | None = None
    refresh_button_text: str | None = None
    opponent_profile: OpponentProfile | None = None
    bo5_race_index: int | None = None
    bo5_race_won: bool | None = None
    bo5_race_kind: str | None = None
    attack_summary_won: bool | None = None
    gp_text: str | None = None
    observed_text: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "screen": self.screen.value,
            "reason": self.reason,
            "evidence_sources": list(self.evidence_sources),
            "selected_zone": self.selected_zone,
            "tickets": [self.tickets_cur, self.tickets_max] if self.tickets_cur is not None else None,
            "gloves": [self.gloves_cur, self.gloves_max] if self.gloves_cur is not None else None,
            "popup": self.popup.to_dict() if self.popup is not None else None,
            "layout_status": self.layout_result.get("status") if self.layout_result else None,
            "layout_kind": self.layout_result.get("layout") if self.layout_result else None,
            "attack_snapshot": self.attack_snapshot,
            "ready_to_start": self.ready_to_start,
            "revenge_target": list(self.revenge_target) if self.revenge_target else None,
            "refresh_button_text": self.refresh_button_text,
            "opponent_profile": self.opponent_profile.to_dict() if self.opponent_profile else None,
            "bo5_race_index": self.bo5_race_index,
            "bo5_race_won": self.bo5_race_won,
            "bo5_race_kind": self.bo5_race_kind,
            "attack_summary_won": self.attack_summary_won,
            "gp_text": self.gp_text,
        }


@dataclass
class GauntletDailyMemory:
    """Mutable per-session state carried across state-machine ticks."""

    selected_zone: str | None = None
    revenge_checked_this_round: bool = False
    previous_opponents: set[tuple[int, ...]] = field(default_factory=set)
    inspected_opponents: dict[int, OpponentProfile] = field(default_factory=dict)
    pending_opponent_inspect_idx: int | None = None
    claimed_chest_tiers: set[int] = field(default_factory=set)
    refresh_day: str | None = None
    attack_refreshes: int = 0
    progress_rechecks: int = 0
    coin_refreshes_used_today: int = 0
    blue_token_refresh_blocked: bool = False
    bo5_wins_observed: int = 0
    bo5_races_seen: set[int] = field(default_factory=set)
    series_kind: str | None = None
    expected_result_slot: int | None = None
    attack_unknown_attempts: int = 0
    unknown_screen_streak: int = 0
    defense_configured_this_session: bool = False
    qualified_ready_to_hold: bool = False
    last_planned_tracks: list[tuple[str, str] | None] = field(default_factory=list)
    last_strategy_keys: list[str | None] = field(default_factory=list)

    def reset_opponent_scan(self) -> None:
        self.inspected_opponents.clear()
        self.pending_opponent_inspect_idx = None

    def reset_bo5_progress(self) -> None:
        self.bo5_wins_observed = 0
        self.bo5_races_seen.clear()
        self.series_kind = self.expected_result_slot = None
        self.attack_unknown_attempts = 0
        self.last_planned_tracks.clear()
        self.last_strategy_keys.clear()


@dataclass(frozen=True, slots=True)
class GauntletStepDecision:
    """One deterministic decision emitted by ``GauntletDailyStateMachine.decide``."""

    action: GauntletActionKind
    reason: str
    screen: GauntletScreenState
    target: tuple[int, int] | None = None
    terminal: bool = False
    requires_live_verification: bool = True
    starts_race: bool = False
    currency_verdict: CurrencyVerdict | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action.value,
            "reason": self.reason,
            "screen": self.screen.value,
            "target": list(self.target) if self.target else None,
            "terminal": self.terminal,
            "requires_live_verification": self.requires_live_verification,
            "starts_race": self.starts_race,
            "currency_verdict": self.currency_verdict.to_dict() if self.currency_verdict else None,
            "metadata": dict(self.metadata),
        }


# ---------------------------------------------------------------------------
# Pure field parsers grounded in MA9 CN & EN evidence
# ---------------------------------------------------------------------------

def _norm_upper(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(text))).strip().upper()


def _box_center(box: Any) -> tuple[float, float] | None:
    if isinstance(box, (list, tuple)) and len(box) == 4:
        x, y, w, h = map(float, box)
        return x + w / 2.0, y + h / 2.0
    return None


def _in_roi(word: Mapping[str, Any], roi: tuple[int, int, int, int]) -> bool:
    center = _box_center(word.get("box"))
    if center is None:
        return False
    cx, cy = center
    x, y, w, h = roi
    return x <= cx <= x + w and y <= cy <= y + h


def _find_word_center(
    words: list[dict[str, Any]],
    keywords: Iterable[str],
    *,
    roi: tuple[int, int, int, int] | None = None,
) -> tuple[int, int] | None:
    kws = [k.upper() for k in keywords]
    for w in words:
        if roi is not None and not _in_roi(w, roi):
            continue
        u = _norm_upper(w.get("text"))
        if any(k in u for k in kws):
            c = _box_center(w.get("box"))
            if c is not None:
                return int(round(c[0])), int(round(c[1]))
    return None


def parse_ticket_fraction(
    text_or_words: str | Iterable[Mapping[str, Any]],
    *,
    roi: tuple[int, int, int, int] | None = None,
) -> tuple[int, int] | None:
    """Parse Gauntlet tickets ``cur/max`` (e.g. ``0/5``, ``5/5``), fixing OCR O/I confusions."""
    if isinstance(text_or_words, str):
        candidates = [text_or_words]
    else:
        candidates = []
        for row in text_or_words:
            if not isinstance(row, Mapping):
                continue
            if roi is not None and not _in_roi(row, roi):
                continue
            candidates.append(str(row.get("text", "")))

    for raw in candidates:
        s = unicodedata.normalize("NFKC", raw).strip()
        if not s or "GP" in s.upper() or "小时" in s or ":" in s:
            continue
        fixed = re.sub(r"[Oo]", "0", s)
        fixed = re.sub(r"[lI|]", "1", fixed)
        m = re.search(r"(?<!\d)(\d{1,2})\s*/\s*(\d{1,2})(?!\d)", fixed)
        if not m:
            continue
        cur, maximum = int(m.group(1)), int(m.group(2))
        if maximum in (3, 5, 10) and 0 <= cur <= maximum:
            return cur, maximum
    return None


def parse_stable_gloves(
    text_or_words: str | Iterable[Mapping[str, Any]],
    *,
    roi: tuple[int, int, int, int] | None = None,
) -> tuple[int, int] | None:
    """Parse the stable ``n/22`` daily gloves counter, ignoring transient ``+2/+3/+5`` animations."""
    if isinstance(text_or_words, str):
        candidates = [text_or_words]
    else:
        candidates = []
        for row in text_or_words:
            if not isinstance(row, Mapping):
                continue
            if roi is not None and not _in_roi(row, roi):
                continue
            candidates.append(str(row.get("text", "")))

    found = []
    for raw in candidates:
        s = unicodedata.normalize("NFKC", raw).strip()
        if not s:
            continue
        # Explicitly reject transient "+5" animation badges
        if re.fullmatch(r"\+\s*\d+", s):
            continue
        fixed = re.sub(r"[Oo]", "0", s)
        fixed = re.sub(r"[lI|]", "1", fixed)
        m = re.search(r"(?<!\d)(\d{1,2})\s*/\s*(22)(?!\d)", fixed)
        if not m:
            continue
        cur, maximum = int(m.group(1)), int(m.group(2))
        if 0 <= cur <= 99:
            found.append((cur, maximum))
    return found[0] if len(found) == 1 else None


def parse_opponent_ranks(
    text_or_words: str | Iterable[Mapping[str, Any]],
    *,
    opponent_index: int = 0,
    glove_reward: int = 0,
    sandbagger_avg_rank_max: int = DEFAULT_SANDBAGGER_AVG_RANK_MAX,
) -> OpponentProfile:
    """Extract up to 5 vehicle ratings from an Opponent Info modal and classify sandbaggers."""
    if isinstance(text_or_words, str):
        merged = text_or_words
    else:
        merged = " ".join(str(r.get("text", "")).strip() for r in text_or_words if isinstance(r, Mapping))

    cleaned = unicodedata.normalize("NFKC", merged)
    # Remove clock strings (00:23.371) and GP values so they are never mistaken for car ratings
    cleaned = re.sub(r"\d{1,2}:\d{2}[.,]\d{2,3}", " ", cleaned)
    cleaned = re.sub(r"GP\s*[\d,]+", " ", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.replace(",", "")

    ranks: list[int] = []
    for tok in re.findall(r"(?<!\d)(\d{3,4})(?!\d)", cleaned):
        val = int(tok)
        if 250 <= val <= 6000:
            ranks.append(val)
    ranks = ranks[:5]
    total = sum(ranks)
    avg = (total / len(ranks)) if ranks else 0.0
    is_sb = len(ranks) >= 3 and avg <= float(sandbagger_avg_rank_max)
    return OpponentProfile(
        index=int(opponent_index),
        ranks=tuple(ranks),
        total_rank=total,
        avg_rank=avg,
        is_sandbagger=is_sb,
        glove_reward=int(glove_reward),
        raw_text=merged.strip(),
    )


def card_profile(words, frame=None, raw_words=()):
    """Read only the five score plaques. Never collect player IDs or GP."""
    from .gauntlet_controls import center
    from .gauntlet_guard import compact
    layout = layout_of_frame(frame)
    dx = int(round(layout.x_to_canvas(0, "center")))
    dy = int(round(layout.y_to_canvas(0, "center")))
    cy = 464 + dy
    ranks, grades = [], []
    for base_x in (152, 371, 590, 809, 1028):
        x = base_x + dx
        cells = []
        for row in words:
            pt = center(row, frame=frame)
            if pt and abs(pt[0] - x) <= 83 and abs(pt[1] - cy) <= 15:
                # The grade square sometimes overlaps the score and reads
                # as a weak "3S". Never append this digit or infer a grade.
                if (pt[0] >= x + 45 and row.get("confidence",1) < .70
                        and re.fullmatch(r"[0-9][RSABCD]", compact(row["text"]))):
                    continue
                # Tiny vertical rank legend can overlap a full score (OCR "6").
                box = row["box"]
                if (re.fullmatch(r"\d", compact(row["text"])) and box[2]<=12 and box[3]<=20
                        and abs(pt[0]-x+37)<=4 and row.get("confidence",1)<.7
                        and any((q := center(other, frame=frame)) and abs(q[1]-pt[1])<=5
                                and abs(other["box"][0]-box[0])<=6
                                and other.get("confidence",0)>=.75
                                and re.fullmatch(r"[1-5],\d{3}[RSABCD]",compact(other["text"]))
                                for other in words)):
                    continue
                cells.append((pt[0], compact(row["text"])))
        value = "".join(t for _, t in sorted(cells))
        if re.fullmatch(r"[1-5][,.]?[0-9]{3}□", value):
            value = value[:-1]
        match = re.fullmatch(r"([1-5][,.]?\d{3})([RSABCD]?)", value)
        if not match:
            # Low-class stock cars can have three digits. Never count a
            # bare, potentially truncated score as a confirmed low class.
            match = re.fullmatch(r"([3-9]\d{2})([CD])", value)
            if not match and frame is not None and re.fullmatch(r"[3-9]\d{2}□", value):
                match = re.fullmatch(r"([3-9]\d{2})()□", value)
        if not match:
            return None
        ranks.append(int(re.sub("[,.]", "", match[1])))
        grades.append(match[2])
    return _finish_profile(ranks, grades, frame, raw_words)


def _finish_profile(ranks, grades, frame, raw_words, *, badges=None):
    from .gauntlet_controls import center
    from .gauntlet_guard import compact
    layout = layout_of_frame(frame)
    dx = int(round(layout.x_to_canvas(0, "center")))
    dy = int(round(layout.y_to_canvas(0, "center")))
    cy = 464 + dy
    if (isinstance(frame, np.ndarray) and frame.ndim == 3 and frame.shape[2] == 3
            and 477 + dy <= frame.shape[0] and "" in grades):
        # Compare against two independently read plaques in this same modal.
        # Three-digit plaques end 20 pixels earlier. Keep the same inner
        # crop and two independent reference votes as four-digit plaques.
        starts = [base_x + dx - (20 if rank < 1000 else 0)
                  for base_x, rank in zip((198, 417, 636, 855, 1074), ranks)]
        if badges:
            starts = [x+(w-31)//2 for x, _, w, _ in badges]
            cy = round(sum(y+h/2 for _, y, _, h in badges)/len(badges))
        if (13 <= cy <= frame.shape[0]-13
                and all(0 <= sx + 3 and sx + 28 <= frame.shape[1] for sx in starts)):
            glyphs = [frame[cy-13:cy+13, sx+3:sx+28].astype(float).ravel() for sx in starts]
            original = tuple(grades)
            for i, grade in enumerate(original):
                if grade or glyphs[i].std() < 55:
                    continue
                votes = [g for j,g in enumerate(original) if g and glyphs[j].std() >= 55
                         and np.corrcoef(glyphs[i],glyphs[j])[0,1] >= .965]
                if len(votes)==1:
                    # A weak single letter may corroborate an identical glyph
                    # already read on another plaque, never supply a label alone.
                    for r in raw_words:
                        pt = center(r, frame=frame)
                        if (pt and .4 <= r.get("confidence",0) < .55 and compact(r["text"])==votes[0]
                                and abs(pt[1]-cy)<=12):
                            for j,x in enumerate(left+15 for left in starts):
                                if (not original[j] and abs(pt[0]-x)<=12 and glyphs[j].std()>=55
                                        and np.corrcoef(glyphs[i],glyphs[j])[0,1] >= .965):
                                    votes.append(votes[0])
                if len(votes)>=2 and len(set(votes))==1:
                    grades[i] = votes[0]
    if any(rank < 1000 and grade not in ("C","D") for rank,grade in zip(ranks,grades)):
        return None
    total = sum(ranks)
    return OpponentProfile(-1, tuple(ranks), total, total / 5,
                           total / 5 <= DEFAULT_SANDBAGGER_AVG_RANK_MAX, grades=tuple(grades))


def matchup_profile(profile, slots, data):
    from .mea_strategy import _track_tier_entries, _entry_car_name
    tracks = {(t.get("big"), t.get("small")): t for t in data.get("tracks", [])}
    checked = misses = 0
    for slot in slots:
        car = slot.get("opponent_car")
        track = tracks.get((slot.get("big"), slot.get("small")))
        if not car or not track or slot.get("state") != "matched":
            continue
        picks = {_entry_car_name(e) for tier in ("自动", "高手", "理论")
                 for e in _track_tier_entries(track, "五区", tier)} - {None, ""}
        if picks:
            checked += 1
            misses += int(car not in picks)
    return replace(profile, mea_checked=checked, mea_misses=misses)


def attack_choice(opponents, gloves, refreshes):
    """Return None to request a guarded refresh, never a payment instruction."""
    def weak(o):
        return o.confirmed_sandbagger or o.is_sandbagger
    def easiest(items):
        return min(items, key=lambda o: (o.total_rank, -o.glove_reward, o.index), default=None)
    if 19 <= gloves < 22:
        return easiest(o for o in opponents if o.glove_reward >= 22-gloves and weak(o)) or easiest(
            o for o in opponents if o.glove_reward >= 22-gloves)
    if refreshes >= 5:
        return easiest(opponents)
    five = easiest(o for o in opponents if o.glove_reward == 5 and weak(o))
    if five or refreshes < 3:
        return five
    return easiest(o for o in opponents if o.glove_reward == 3 and weak(o))


def choose_best_opponent(
    opponents: Iterable[OpponentProfile],
    *,
    prefer_sandbagger: bool = True,
) -> OpponentProfile | None:
    """Pick the best opponent: highest-glove sandbagger first, else lowest total rank."""
    opp_list = list(opponents)
    if not opp_list:
        return None
    # A verified +5 weak defense takes precedence even over an easier +2/+3.
    confirmed = [o for o in opp_list if o.confirmed_sandbagger]
    if confirmed and (prefer_sandbagger or any(o.glove_reward == 5 for o in confirmed)):
        return min(confirmed, key=lambda o: (-o.glove_reward, o.total_rank, o.index))
    if prefer_sandbagger:
        sandbaggers = [o for o in opp_list if o.is_sandbagger]
        if sandbaggers:
            sandbaggers.sort(key=lambda o: (-o.glove_reward, o.total_rank, o.index))
            return sandbaggers[0]
    valid = [o for o in opp_list if len(o.ranks) > 0 and o.total_rank > 0]
    if valid:
        valid.sort(key=lambda o: (not o.likely_auto,
                                  -(o.mea_misses if o.mea_checked >= 4 and o.mea_misses >= 3 else 0),
                                  o.total_rank, -o.glove_reward, o.index))
        return valid[0]
    return opp_list[0]


def compute_claimable_chest_tiers(
    cur_gloves: int | None,
    claimed_tiers: Iterable[int] = (),
) -> list[int]:
    """Return ordered daily chest thresholds reached by ``cur_gloves`` and not yet claimed."""
    if cur_gloves is None or cur_gloves < 1:
        return []
    claimed = set(int(t) for t in claimed_tiers)
    return [t for t in GAUNTLET_CHEST_THRESHOLDS if cur_gloves >= t and t not in claimed]


def _extract_zone_label(merged: str) -> str | None:
    compact = re.sub(r"\s+", "", merged)
    if "赛区V" in compact and "赛区IV" not in compact:
        return "五区"
    if "赛区IV" in compact:
        return "四区"
    return None


def _lineup_ready(rows):
    texts = {_norm_upper(row.get("text")) for row in rows}
    # The disabled start button also has perfectly legible text.
    return bool(texts & {"开始", "PLAY"}) and not any(
        "选择车辆" in t or "SELECT CAR" in t or "SELECT VEHICLE" in t for t in texts
    )


# ---------------------------------------------------------------------------
# Unified multi-evidence Gauntlet screen observer
# ---------------------------------------------------------------------------

def observe_gauntlet_screen(
    ocr_words: list[dict[str, Any]],
    *,
    frame: np.ndarray | None = None,
    strategy_data: dict[str, Any] | None = None,
    image_size: tuple[int, int] = (1280, 720),
    bgr: bool = True,
    min_confidence: float = 0.55,
    allow_free_refill: bool = False,
    allow_generic_close_x: bool = True,
) -> GauntletObservation:
    """Classify any Gauntlet screen by fusing MA9's calibrated evidence layers.

    Priority order:
      1. Common popups & hard currency spending guard (``classify_common_popup``)
      2. Home Duel card & zone gate (``duel_home_zone.observe_home_zone``)
      3. Calibrated 5-map layout parser (``mea_map_layout.parse_ma9_gauntlet_screen``)
      4. Dedicated CN/EN screen recognizers for intro, lobby, revenge log,
         opponents list, opponent info modal, BO5 single-race result, and restart modal.
    """
    ocr_words = [row for row in (ocr_words or ()) if isinstance(row, dict)]
    reliable = [
        row for row in ocr_words
        if isinstance(row, dict)
        and str(row.get("text", "")).strip()
        and float(row.get("confidence", 1.0)) >= min_confidence
    ]
    observed_tuple = tuple(str(r["text"]).strip() for r in reliable)
    merged = _norm_upper(" ".join(observed_tuple))
    zone = _extract_zone_label(merged)

    # 1. Popup & spending guard preemption (suppress generic close-X on known Gauntlet modals
    #    like Opponent Info where pink close-X is part of the expected screen).
    is_opp_info_modal = ("对手信息" in merged or "OPPONENT INFO" in merged) and not re.search("挑战获胜|挑战胜利|挑战失利|挑战失败|如果你现在离开挑战|将被视作", merged)
    # Passive art may contain a weak price read. Pass all rows to its verifier.
    # Ordinary actions retain the separate full-row reject_risk gate.
    popup = classify_common_popup(
        ocr_words if is_opp_info_modal or "恭喜" in merged or "欢迎来到对决模式" in merged else reliable,
        frame=frame,
        bgr=bgr,
        min_confidence=min_confidence,
        allow_generic_close_x=allow_generic_close_x and not is_opp_info_modal,
        inspect_loading_overlay=True,
        allow_settlement=False,
        allow_free_refill=allow_free_refill,
        allow_watch_ad=False,
    )
    if popup is not None:
        return GauntletObservation(
            screen=GauntletScreenState.POPUP_INTERRUPT,
            reason=f"popup:{popup.kind.value}",
            evidence_sources=("common_popups",),
            selected_zone=zone,
            popup=popup,
            observed_text=observed_tuple,
        )

    problem = result_problem(ocr_words, frame=frame)
    if problem:
        return GauntletObservation(GauntletScreenState.BO5_BLOCKED_RESULT, problem,
                                    observed_text=observed_tuple)

    # 2. Home Duel card gate (MA9 calibrated pixel + OCR evidence; 3-card & 4-card weekend layouts)
    if frame is not None and isinstance(frame, np.ndarray) and frame.ndim == 3:
        home_obs = observe_home_zone(frame, ocr=reliable)
        if home_obs.get("zone_verified"):
            ev = home_obs.get("evidence") or {}
            duel_center = ev.get("duel_card_center")
            duel_target = (
                (int(duel_center[0]), int(duel_center[1]))
                if isinstance(duel_center, (list, tuple)) and len(duel_center) == 2
                else None
            )
            return GauntletObservation(
                screen=GauntletScreenState.HOME_DUEL_CARD,
                reason="home_duel_card_verified",
                evidence_sources=("duel_home_zone",),
                selected_zone=home_obs.get("selected_zone"),
                home_duel_target=duel_target,
                home_layout_mode=ev.get("layout_mode"),
                observed_text=observed_tuple,
            )

    # 3. Opponent info modal (read 5 car ratings cleanly before falling through)
    if is_opp_info_modal:
        opp = card_profile(reliable,frame,ocr_words or ()) if frame is not None else parse_opponent_ranks(reliable)
        sources = ("ocr_opponent_info",)
        if strategy_data is not None and frame is not None:
            parsed = parse_ma9_gauntlet_screen((frame.shape[1], frame.shape[0]), reliable, strategy_data)
            if parsed.get("layout") == "opponent_preview":
                slots = parsed["slots"]
                ranks = tuple(s.get("opponent_rank") for s in slots)
                if len(ranks) == 5 and all(ranks):
                    sources += ("mea_map_layout",)
                    total = sum(ranks)
                    grades = tuple(s.get("opponent_class") or "" for s in slots)
                    if opp is not None and len(opp.grades) == 5:
                        # Missing data may be filled. Conflicting grades stay unknown.
                        grades = tuple(a if a == b else (a or b) if not (a and b) else ""
                                       for a,b in zip(opp.grades,grades))
                    opp = (OpponentProfile(-1, ranks, total, total / 5,
                           total / 5 <= DEFAULT_SANDBAGGER_AVG_RANK_MAX, grades=grades)
                           if opp is None or opp.ranks == ranks else None)
                if opp is not None:
                    opp = matchup_profile(opp, slots, strategy_data)
        return GauntletObservation(
            screen=GauntletScreenState.OPPONENT_INFO_MODAL,
            reason="opponent_info_modal_observed",
            evidence_sources=sources,
            selected_zone=zone,
            opponent_profile=opp,
            observed_text=observed_tuple,
        )

    # A profile obscures the underlying board. Its counters are not current evidence.
    vp = layout_of_frame(frame)
    tickets = parse_ticket_fraction(reliable)
    t_cur, t_max = tickets if tickets is not None else (None, None)
    reward_header_bounds = vp.bounds_ltrb_to_canvas((480, 125, 800, 225), "center", v_anchor="top")
    gloves = (parse_stable_gloves(reliable) if frame is None else
              live_progress(ocr_words, reward=any(_norm_upper(r["text"]) == "每日挑战奖励"
                                                   and located(r, reward_header_bounds, frame=frame)
                                                   for r in reliable), frame=frame))
    g_cur, g_max = gloves if gloves is not None else (None, None)

    # 4. Qualification restart confirmation dialog (CN: 重新开始 + 确认/取消)
    if (
        ("重新开始" in merged or "RESTART" in merged)
        and ("确认" in merged or "取消" in merged or "进度" in merged or "CONFIRM" in merged or "CANCEL" in merged)
        and "完成资格赛" not in merged
        and "资格赛失利" not in merged
        and "资格赛结果" not in merged
        and "00:00.000" not in merged
    ):
        return GauntletObservation(
            screen=GauntletScreenState.QUALIFICATION_RESTART_CONFIRM,
            reason="qualification_restart_confirm_dialog",
            evidence_sources=("duel_navigation_dialog",),
            selected_zone=zone,
            tickets_cur=t_cur,
            tickets_max=t_max,
            observed_text=observed_tuple,
        )

    # 5. Calibrated MA9 five-map layout parser (qualifier / challenge / result_cards / defense / rows)
    layout_result: dict[str, Any] | None = None
    if strategy_data is not None and reliable:
        w, h = (
            (int(frame.shape[1]), int(frame.shape[0]))
            if frame is not None and isinstance(frame, np.ndarray) and frame.ndim >= 2
            else image_size
        )
        parsed = parse_ma9_gauntlet_screen((w, h), reliable, strategy_data, server="cn")
        if parsed.get("status") in ("complete", "partial") and parsed.get("layout"):
            layout_result = parsed

    if layout_result is not None:
        lay = layout_result["layout"]
        if lay == "qualifier":
            ready = _lineup_ready(reliable)
            return GauntletObservation(
                screen=GauntletScreenState.QUALIFICATION_SETUP,
                reason=f"mea_layout_qualifier:{layout_result['status']}",
                evidence_sources=("mea_map_layout",),
                selected_zone=zone,
                tickets_cur=t_cur,
                tickets_max=t_max,
                layout_result=layout_result,
                ready_to_start=ready,
                observed_text=observed_tuple,
            )
        if lay == "challenge":
            snap = extract_attack_snapshot(layout_result)
            ready = _lineup_ready(reliable)
            return GauntletObservation(
                screen=GauntletScreenState.ATTACK_SQUAD,
                reason=f"mea_layout_challenge:{layout_result['status']}",
                evidence_sources=("mea_map_layout",),
                selected_zone=zone,
                tickets_cur=t_cur,
                tickets_max=t_max,
                layout_result=layout_result,
                attack_snapshot=snap,
                ready_to_start=ready,
                observed_text=observed_tuple,
            )
        if lay == "result_cards":
            is_failed_zero = ("资格赛失利" in merged) or (
                merged.count("00:00.000") >= 5 and "完成资格赛" not in merged
            )
            return GauntletObservation(
                screen=(
                    GauntletScreenState.QUALIFICATION_FAILED_ZERO
                    if is_failed_zero
                    else GauntletScreenState.QUALIFICATION_RESULTS
                ),
                reason=f"mea_layout_result_cards:{layout_result['status']}",
                evidence_sources=("mea_map_layout",),
                selected_zone=zone,
                tickets_cur=t_cur,
                tickets_max=t_max,
                layout_result=layout_result,
                observed_text=observed_tuple,
            )
        if lay == "defense_cards":
            return GauntletObservation(
                screen=GauntletScreenState.DEFENSE_OVERVIEW,
                reason=f"mea_layout_defense_cards:{layout_result['status']}",
                evidence_sources=("mea_map_layout",),
                selected_zone=zone,
                tickets_cur=t_cur,
                tickets_max=t_max,
                layout_result=layout_result,
                observed_text=observed_tuple,
            )
        if lay == "defense_rows":
            return GauntletObservation(
                screen=GauntletScreenState.DEFENSE_RESULT_SUMMARY,
                reason=f"mea_layout_defense_rows:{layout_result['status']}",
                evidence_sources=("mea_map_layout",),
                selected_zone=zone,
                layout_result=layout_result,
                observed_text=observed_tuple,
            )
        if lay == "attack_rows":
            won = ("挑战获胜" in merged or "挑战胜利" in merged) and not ("挑战失利" in merged or "挑战失败" in merged)
            return GauntletObservation(
                screen=GauntletScreenState.ATTACK_RESULT_SUMMARY,
                reason=f"mea_layout_attack_rows:{layout_result['status']}",
                evidence_sources=("mea_map_layout",),
                selected_zone=zone,
                layout_result=layout_result,
                attack_summary_won=won,
                observed_text=observed_tuple,
            )

    # 6. Fallback OCR recognizers when strategy_data is absent or screen is not a 5-map layout
    # 6a. Attack / Defense 5-row result summaries
    if "防御结果" in merged and ("保持主场时间" in merged or "提交时间" in merged):
        return GauntletObservation(
            screen=GauntletScreenState.DEFENSE_RESULT_SUMMARY,
            reason="ocr_defense_result_summary",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            observed_text=observed_tuple,
        )
    if any(k in merged for k in ("挑战获胜", "挑战失利", "挑战胜利", "挑战失败")) and (
        "继续" in merged or "总评分" in merged or "对手信息" in merged
    ):
        won = ("挑战获胜" in merged or "挑战胜利" in merged) and not ("挑战失利" in merged or "挑战失败" in merged)
        return GauntletObservation(
            screen=GauntletScreenState.ATTACK_RESULT_SUMMARY,
            reason="ocr_attack_result_summary",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            attack_summary_won=won,
            observed_text=observed_tuple,
        )

    # A solo cup shows the race button and the best time on the same line.
    # OCR order can concatenate them into a bogus "比赛00" BO5 heading.
    if ("单人奖励" in merged and "排名奖励" in merged and re.search(r"[DCBAS]级杯", merged)):
        return GauntletObservation(GauntletScreenState.UNKNOWN, "solo_cup_rewards",
                                   observed_text=observed_tuple)

    # 6b. BO5 single-race result screen ("比赛#3 获胜" + "下一场比赛" / "返回大厅")
    size = (frame.shape[1], frame.shape[0]) if frame is not None else image_size
    race_idx, race_won, race_kind = read_banner(ocr_words or (), size)
    if (
        race_idx is not None or BANNER_HINT.search(merged)
        or "下一场比赛" in merged
        or "NEXT RACE" in merged
        or ("返回大厅" in merged and ("获胜" in merged or "失利" in merged))
    ):
        return GauntletObservation(
            screen=GauntletScreenState.BO5_RACE_RESULT,
            reason="ocr_bo5_single_race_result",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            bo5_race_index=race_idx,
            bo5_race_won=race_won,
            bo5_race_kind=race_kind,
            observed_text=observed_tuple,
        )

    # 6c. Qualification results / failed zero (without strategy_data)
    if "资格赛失利" in merged or (merged.count("00:00.000") >= 5 and "重新开始" in merged):
        return GauntletObservation(
            screen=GauntletScreenState.QUALIFICATION_FAILED_ZERO,
            reason="ocr_qualification_failed_zero",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            tickets_cur=t_cur,
            tickets_max=t_max,
            observed_text=observed_tuple,
        )
    if "资格赛结果" in merged or "完成资格赛" in merged or "FINISH QUALIFICATION" in merged:
        return GauntletObservation(
            screen=GauntletScreenState.QUALIFICATION_RESULTS,
            reason="ocr_qualification_results",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            tickets_cur=t_cur,
            tickets_max=t_max,
            observed_text=observed_tuple,
        )

    # 6d. First-entry Qualification Intro ("未取得排名" + "资格赛" + "对决")
    if (
        ("未取得排名" in merged or "UNRANKED" in merged)
        and ("资格赛" in merged or "QUALIFICATION" in merged)
    ):
        return GauntletObservation(
            screen=GauntletScreenState.QUALIFICATION_INTRO,
            reason="ocr_qualification_intro",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            tickets_cur=t_cur,
            tickets_max=t_max,
            observed_text=observed_tuple,
        )

    # History contains "挑战", "对手" and GP, but no selectable opponents.
    if any(label in merged for label in ("挑战日志", "我的挑战", "被对手挑战")):
        return GauntletObservation(
            screen=GauntletScreenState.REVENGE_LOG, reason="challenge_history",
            evidence_sources=("ocr_cn_evidence",), observed_text=observed_tuple,
        )

    # 6e. Ranked Lobby ("对决" + "防御" & "挑战" buttons, GP, "每日挑战奖励")
    if (
        ("防御" in merged and "挑战" in merged)
        and ("对决" in merged or "每日挑战奖励" in merged or "GP" in merged or "奖励" in merged)
        and "自动选车" not in merged
    ):
        gp_match = re.search(r"GP\s*[\d,/\s]+", merged)
        return GauntletObservation(
            screen=GauntletScreenState.RANKED_LOBBY,
            reason="ocr_ranked_lobby",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            tickets_cur=t_cur,
            tickets_max=t_max,
            gloves_cur=g_cur,
            gloves_max=g_max,
            gp_text=gp_match.group(0).strip() if gp_match else None,
            observed_text=observed_tuple,
        )

    # 6f. Defense overview ("防御" + "提升你的主场时间")
    if "防御" in merged and ("提升你的主场时间" in merged or "提升" in merged) and "挑战" not in merged:
        return GauntletObservation(
            screen=GauntletScreenState.DEFENSE_OVERVIEW,
            reason="ocr_defense_overview",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            tickets_cur=t_cur,
            tickets_max=t_max,
            observed_text=observed_tuple,
        )

    # 6g. Revenge battle log
    if "复仇" in merged or "REVENGE" in merged or ("对战记录" in merged or "比赛日志" in merged):
        rev_pt = _find_word_center(reliable, ("复仇", "REVENGE"))
        return GauntletObservation(
            screen=GauntletScreenState.REVENGE_LOG,
            reason="ocr_revenge_log",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            tickets_cur=t_cur,
            tickets_max=t_max,
            revenge_target=rev_pt,
            observed_text=observed_tuple,
        )

    # 6h. Attack squad preview (fallback without strategy_data)
    if ("挑战" in merged or "CHALLENGE" in merged) and (
        "自动选车" in merged or "AUTO SELECT" in merged or "为该赛道选择车辆" in merged
    ):
        ready = _lineup_ready(reliable)
        return GauntletObservation(
            screen=GauntletScreenState.ATTACK_SQUAD,
            reason="ocr_attack_squad_fallback",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            tickets_cur=t_cur,
            tickets_max=t_max,
            ready_to_start=ready,
            observed_text=observed_tuple,
        )

    # 6i. Qualification setup (fallback without strategy_data)
    if ("资格赛" in merged or "QUALIFICATION" in merged) and (
        "自动选车" in merged or "AUTO SELECT" in merged or "为该赛道选择车辆" in merged
    ):
        ready = _lineup_ready(reliable)
        return GauntletObservation(
            screen=GauntletScreenState.QUALIFICATION_SETUP,
            reason="ocr_qualification_setup_fallback",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            tickets_cur=t_cur,
            tickets_max=t_max,
            ready_to_start=ready,
            observed_text=observed_tuple,
        )

    # During the progress animation only the first character of 点击继续
    # may be visible. The old counter is not an actionable opponents board.
    if "每日挑战奖励" in merged and ("点击继续" in merged or (
            g_max == 22 and "选择对手" not in merged and "刷新" not in merged
            and "防御" not in merged and "挑战1" not in merged)):
        return GauntletObservation(screen=GauntletScreenState.UNKNOWN, reason="daily_rewards_display",
                                   evidence_sources=("daily_rewards",), gloves_cur=g_cur,
                                   gloves_max=g_max, observed_text=observed_tuple)

    # 6j. Challenge 3-opponents selection screen (has refresh button and/or n/22 gloves + 挑战)
    refresh_btn_roi = vp.roi_xywh_to_canvas(GAUNTLET_REFRESH_ROIS_720P["refresh_btn"], "right", v_anchor="top")
    refresh_words = [
        str(r["text"]).strip()
        for r in reliable
        if _in_roi(r, refresh_btn_roi)
        or any(k in _norm_upper(r.get("text")) for k in ("刷新", "REFRESH", "免费刷新"))
    ]
    refresh_text = " ".join(refresh_words).strip() or None
    button_rows = [r for r in reliable if _in_roi(r, refresh_btn_roi)]
    if button_rows and sum(_norm_upper(t) == "挑战1" for t in observed_tuple) == 3:
        from .gauntlet_controls import refresh_label
        refresh_text = refresh_label(button_rows, frame)
    if frame is not None:
        # The daily home tile can say 挑战限时. Its bottom navigation is
        # never a set of opponents, even when a tab falls inside the refresh ROI.
        from .mp_hub import home_neighbor_count
        from .screen_evidence import Evidence
        bounds = layout_of_frame(frame).bounds_ltrb_to_canvas((0, 610, 1280, 720), "stretch", v_anchor="bottom")
        tabs = {w.text for w in Evidence.for_frame(reliable, frame).region(bounds, .8)}
        if tabs & {"多人", "多人游戏", "MULTIPLAYER"} and home_neighbor_count(tabs) >= 3:
            return GauntletObservation(GauntletScreenState.UNKNOWN, "home_navigation_tabs",
                                       observed_text=observed_tuple)
    if (
        ("挑战" in merged or "CHALLENGE" in merged or "OPPONENTS" in merged)
        # The racing HUD says 要挑战的对手时间 above the target time.
        and not re.search(r"挑战.{0,3}对手时间", merged)
        and (refresh_text is not None or g_cur is not None or "对手" in merged)
        and "自动选车" not in merged
    ):
        return GauntletObservation(
            screen=GauntletScreenState.CHALLENGE_OPPONENTS,
            reason="ocr_challenge_opponents",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            tickets_cur=t_cur,
            tickets_max=t_max,
            gloves_cur=g_cur,
            gloves_max=g_max,
            refresh_button_text=refresh_text,
            observed_text=observed_tuple,
        )

    # 6k. Home Duel card OCR-only fallback (when frame is None in pure OCR unit tests)
    if frame is None and "世界系列赛" in merged and "对决" in merged and zone is not None:
        return GauntletObservation(
            screen=GauntletScreenState.HOME_DUEL_CARD,
            reason="ocr_home_duel_card_fallback",
            evidence_sources=("ocr_cn_evidence",),
            selected_zone=zone,
            observed_text=observed_tuple,
        )

    return GauntletObservation(
        screen=GauntletScreenState.UNKNOWN,
        reason="unrecognized_gauntlet_screen",
        evidence_sources=(),
        selected_zone=zone,
        tickets_cur=t_cur,
        tickets_max=t_max,
        gloves_cur=g_cur,
        gloves_max=g_max,
        observed_text=observed_tuple,
    )


# ---------------------------------------------------------------------------
# Pure Gauntlet Daily State Machine
# ---------------------------------------------------------------------------

class GauntletDailyStateMachine:
    """Deterministic state machine driving the Gauntlet daily workflow."""

    def __init__(
        self,
        policy: GauntletDailyPolicy | None = None,
        *,
        strategy_catalog: RaceStrategyCatalog | None = None,
    ) -> None:
        self.policy = policy or GauntletDailyPolicy()
        self.strategy_catalog = strategy_catalog or RaceStrategyCatalog()
        self.memory = GauntletDailyMemory()

    def reset(self) -> None:
        self.memory = GauntletDailyMemory()

    def _resolve_attack_track_strategies(
        self,
        tracks: list[tuple[str, str] | None],
    ) -> list[dict[str, Any]]:
        resolved: list[dict[str, Any]] = []
        for idx, pair in enumerate(tracks, 1):
            if pair is None:
                resolved.append({"slot": idx, "track": None, "strategy_found": False, "status": None})
                continue
            city, small = pair
            doc = self.strategy_catalog.get(
                city,
                small,
                allowed_statuses=self.policy.allow_strategy_statuses, allow_leaf_fallback=False,
            )
            from .gauntlet_trial import fingerprint
            any_doc = doc or self.strategy_catalog.get(city, small, allowed_statuses=None, allow_leaf_fallback=False)
            resolved.append({
                "slot": idx,
                "track": f"{city}/{small}",
                "strategy_found": doc is not None,
                "catalog_found": any_doc is not None,
                "status_allowed": doc is not None,
                "event_id": any_doc.get("event_id") if any_doc else None,
                "strategy_hash": fingerprint(any_doc)[:12] if any_doc else None,
                "status": doc.get("status") if doc is not None else (any_doc.get("status") if any_doc else None),
                "action_count": len(doc.get("actions", [])) if doc is not None else 0,
            })
        return resolved

    def decide(
        self,
        obs: GauntletObservation,
        *,
        frame: np.ndarray | None = None,
        bgr: bool = True,
    ) -> GauntletStepDecision:
        """Compute the next deterministic action for ``obs`` without executing I/O."""
        if obs.selected_zone is not None:
            self.memory.selected_zone = obs.selected_zone

        # 1. Popup & spending guard preemption
        if obs.screen is GauntletScreenState.POPUP_INTERRUPT and obs.popup is not None:
            self.memory.unknown_screen_streak = 0
            pop = obs.popup
            if (pop.action is PopupActionKind.ABORT_SAFE
                    or pop.category in (PopupCategory.CURRENCY_SAFETY, PopupCategory.INTERRUPTION)):
                return GauntletStepDecision(
                    action=GauntletActionKind.STOP_SAFETY_BLOCKED,
                    reason=f"popup_abort_safe:{pop.reason}",
                    screen=obs.screen,
                    terminal=True,
                    currency_verdict=pop.currency_verdict,
                    metadata={"popup": pop.to_dict()},
                )
            if pop.action is PopupActionKind.HANDOFF_CALLER or pop.category is PopupCategory.SYSTEM_CRITICAL:
                return GauntletStepDecision(
                    action=GauntletActionKind.STOP_HANDOFF_CRITICAL,
                    reason=f"popup_handoff:{pop.kind.value}",
                    screen=obs.screen,
                    terminal=True,
                    metadata={"popup": pop.to_dict()},
                )
            if self.policy.mode is GauntletDailyMode.OBSERVE_ONLY:
                return GauntletStepDecision(
                    action=GauntletActionKind.STOP_DRY_RUN_READY, reason="observe_only:popup",
                    screen=obs.screen, terminal=True, metadata={"popup": pop.to_dict()})
            return GauntletStepDecision(
                action=GauntletActionKind.DISMISS_POPUP,
                reason=f"dismiss_popup:{pop.kind.value}",
                screen=obs.screen,
                target=pop.target,
                currency_verdict=pop.currency_verdict,
                metadata={"popup": pop.to_dict()},
            )

        if obs.screen is GauntletScreenState.BO5_BLOCKED_RESULT:
            return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                        obs.reason, obs.screen, terminal=True)

        # 2. Unknown screen bounded tolerance
        if obs.screen is GauntletScreenState.UNKNOWN:
            self.memory.unknown_screen_streak += 1
            if self.memory.unknown_screen_streak >= self.policy.max_unknown_ticks:
                return GauntletStepDecision(
                    action=GauntletActionKind.STOP_UNKNOWN_BUDGET,
                    reason=f"unknown_screen_budget_exhausted:{self.memory.unknown_screen_streak}",
                    screen=obs.screen,
                    terminal=True,
                )
            return GauntletStepDecision(
                action=GauntletActionKind.REREAD_BOUNDED,
                reason=f"unknown_screen_reread:{self.memory.unknown_screen_streak}/{self.policy.max_unknown_ticks}",
                screen=obs.screen,
            )

        self.memory.unknown_screen_streak = 0

        # 3. Observe-only mode never emits clickable execution actions (advisory stop)
        if self.policy.mode is GauntletDailyMode.OBSERVE_ONLY:
            meta: dict[str, Any] = {"observation": obs.to_dict()}
            if obs.attack_snapshot is not None:
                meta["strategies"] = self._resolve_attack_track_strategies(obs.attack_snapshot["tracks"])
                meta["attack_session_advice"] = decide_attack_action(
                    obs.attack_snapshot["attack_session_slots"],
                    unknown_attempts=self.memory.attack_unknown_attempts,
                )
            return GauntletStepDecision(
                action=GauntletActionKind.STOP_DRY_RUN_READY,
                reason=f"observe_only:{obs.screen.value}",
                screen=obs.screen,
                terminal=True,
                metadata=meta,
            )

        # 4. Home Duel card -> enter Duel (dynamic center supports 3-card & 4-card weekend layouts)
        if obs.screen is GauntletScreenState.HOME_DUEL_CARD:
            return GauntletStepDecision(
                action=GauntletActionKind.ENTER_DUEL_FROM_HOME,
                reason="enter_duel_from_home_card",
                screen=obs.screen,
                target=obs.home_duel_target or gauntlet_coord("home_duel_card", frame),
                metadata={
                    "selected_zone": self.memory.selected_zone,
                    "home_layout_mode": obs.home_layout_mode,
                },
            )

        # 5. Qualification Intro -> enter Qualification
        if obs.screen is GauntletScreenState.QUALIFICATION_INTRO:
            return GauntletStepDecision(
                action=GauntletActionKind.ENTER_QUALIFICATION,
                reason="enter_qualification_from_intro",
                screen=obs.screen,
                target=gauntlet_coord("intro_qualification_btn", frame),
            )

        # 6. Historical restart controls show a quantity and explicitly warn of
        # progress loss. Permission to race cannot establish that a restart is free.
        if obs.screen in (GauntletScreenState.QUALIFICATION_FAILED_ZERO,
                          GauntletScreenState.QUALIFICATION_RESTART_CONFIRM):
            return GauntletStepDecision(
                GauntletActionKind.STOP_SAFETY_BLOCKED, "qualification_restart_cost_or_progress_unverified",
                obs.screen, terminal=True)

        # 7. Qualification 5-car setup
        if obs.screen is GauntletScreenState.QUALIFICATION_SETUP:
            if not obs.ready_to_start:
                return GauntletStepDecision(
                    action=GauntletActionKind.SETUP_DEFENSE_LINEUP,
                    reason="qualification_defense_cars_incomplete",
                    screen=obs.screen,
                )
            if self.policy.allow_start_race is not True:
                return GauntletStepDecision(
                    action=GauntletActionKind.STOP_DRY_RUN_READY,
                    reason="qualification_ready_start_blocked_by_policy",
                    screen=obs.screen,
                    terminal=True,
                )
            self.memory.reset_bo5_progress()
            self.memory.series_kind = "qualification"
            self.memory.expected_result_slot = 1
            return GauntletStepDecision(
                action=GauntletActionKind.START_QUALIFICATION_RACES,
                reason="start_qualification_five_races",
                screen=obs.screen,
                target=gauntlet_coord("qual_play_btn", frame),
                starts_race=True,
                metadata={"series_kind": "qualification", "race_slot": 1, "strategies": []},
            )

        # 8. Qualification Results (5 races complete -> Hold vs Submit)
        if obs.screen is GauntletScreenState.QUALIFICATION_RESULTS:
            self.memory.qualified_ready_to_hold = True
            if self.policy.mode is GauntletDailyMode.QUALIFIER_HOLD:
                if self.policy.snipe_submit_now and self.policy.allow_submit_qualification:
                    return GauntletStepDecision(
                        action=GauntletActionKind.SUBMIT_QUALIFICATION,
                        reason="qualifier_hold_snipe_submit",
                        screen=obs.screen,
                        target=gauntlet_coord("qual_finish_btn", frame),
                    )
                return GauntletStepDecision(
                    action=GauntletActionKind.STOP_HOLD_QUALIFIED,
                    reason="qualifier_hold_preserve_unsubmitted",
                    screen=obs.screen,
                    terminal=True,
                )
            if not self.policy.allow_submit_qualification:
                return GauntletStepDecision(
                    action=GauntletActionKind.STOP_DRY_RUN_READY,
                    reason="qualification_submit_blocked_by_policy",
                    screen=obs.screen,
                    terminal=True,
                )
            return GauntletStepDecision(
                action=GauntletActionKind.SUBMIT_QUALIFICATION,
                reason="submit_sandbag_qualification_results",
                screen=obs.screen,
                target=gauntlet_coord("qual_finish_btn", frame),
            )

        # 9. Defense overview / defense result summary
        if obs.screen is GauntletScreenState.DEFENSE_OVERVIEW:
            return GauntletStepDecision(
                action=GauntletActionKind.CLOSE_SUBSCREEN_BACK,
                reason="leave_defense_overview_to_lobby",
                screen=obs.screen,
                target=gauntlet_coord("back_top_left", frame),
            )

        if obs.screen is GauntletScreenState.DEFENSE_RESULT_SUMMARY:
            if self.policy.submit_improved_defense:
                return GauntletStepDecision(
                    action=GauntletActionKind.SUBMIT_DEFENSE_TIME,
                    reason="submit_improved_defense_time",
                    screen=obs.screen,
                    target=gauntlet_coord("defense_submit_time", frame),
                )
            return GauntletStepDecision(
                action=GauntletActionKind.KEEP_HOME_DEFENSE_TIME,
                reason="keep_home_defense_time_default",
                screen=obs.screen,
                target=gauntlet_coord("defense_keep_home_time", frame),
            )

        # 10. Ranked Lobby (check chests, gloves target, 0 tickets, revenge log, or open challenge)
        if obs.screen is GauntletScreenState.RANKED_LOBBY:
            claimable = compute_claimable_chest_tiers(obs.gloves_cur, self.memory.claimed_chest_tiers)
            # The expanded CN lobby mirrors the auto-paid reward strip.
            # Never tap its preview icons or mark them claimed from progress.
            preview = (frame is not None and "重置还需" in "".join(obs.observed_text)
                       and not any(t in ("领取", "可领取", "CLAIM") for t in obs.observed_text))
            if claimable and not preview:
                tier = claimable[0]
                tier_idx = GAUNTLET_CHEST_THRESHOLDS.index(tier)
                return GauntletStepDecision(
                    action=GauntletActionKind.CLAIM_DAILY_CHEST,
                    reason=f"claim_lobby_chest_tier_{tier}",
                    screen=obs.screen,
                    target=gauntlet_lobby_chest_pt(tier_idx, frame),
                    metadata={"tier": tier, "gloves_cur": obs.gloves_cur},
                )
            if obs.gloves_cur is not None and obs.gloves_cur >= self.policy.target_gloves:
                return GauntletStepDecision(
                    action=GauntletActionKind.STOP_DAILY_DONE,
                    reason=f"daily_gloves_target_reached:{obs.gloves_cur}/{self.policy.target_gloves}",
                    screen=obs.screen,
                    terminal=True,
                )
            if obs.tickets_cur is not None and obs.tickets_cur <= 0:
                return GauntletStepDecision(
                    action=GauntletActionKind.STOP_NO_TICKETS,
                    reason=f"tickets_exhausted_0/{obs.tickets_max or 5}_never_buy_tickets",
                    screen=obs.screen,
                    terminal=True,
                )
            if self.policy.prefer_revenge and not self.memory.revenge_checked_this_round:
                self.memory.revenge_checked_this_round = True
                return GauntletStepDecision(
                    action=GauntletActionKind.OPEN_REVENGE_LOG,
                    reason="check_revenge_log_before_matching",
                    screen=obs.screen,
                    target=gauntlet_coord("lobby_log_btn", frame),
                )
            self.memory.reset_opponent_scan()
            return GauntletStepDecision(
                action=GauntletActionKind.OPEN_CHALLENGE_OPPONENTS,
                reason="enter_challenge_opponents_from_lobby",
                screen=obs.screen,
                target=gauntlet_coord("lobby_challenge_btn", frame),
            )

        # 11. Revenge Battle Log
        if obs.screen is GauntletScreenState.REVENGE_LOG:
            if obs.revenge_target is not None and not self.policy.confirmed_only:
                if self.policy.allow_start_race is not True:
                    return GauntletStepDecision(GauntletActionKind.STOP_DRY_RUN_READY,
                                                "revenge_blocked_by_policy", obs.screen, terminal=True)
                self.memory.reset_bo5_progress()
                return GauntletStepDecision(
                    action=GauntletActionKind.TRIGGER_REVENGE,
                    reason="trigger_available_revenge_match",
                    screen=obs.screen,
                    target=obs.revenge_target,
                )
            return GauntletStepDecision(
                action=GauntletActionKind.CLOSE_SUBSCREEN_BACK,
                reason="no_revenge_target_return_lobby",
                screen=obs.screen,
                target=gauntlet_coord("back_top_left", frame),
            )

        # 12. Opponent Info Modal -> record profile and close
        if obs.screen is GauntletScreenState.OPPONENT_INFO_MODAL:
            idx = self.memory.pending_opponent_inspect_idx
            # Restart on a profile: close via the normal two-frame guard.
            # Never bind these cards to a slot without a fresh inspection.
            if (idx is None and self.policy.mode is GauntletDailyMode.SANDBAG_DAILY
                    and self.policy.allow_start_race and not self.policy.inspect_only
                    and not obs.popup and obs.opponent_profile and len(obs.opponent_profile.ranks) == 5):
                return GauntletStepDecision(GauntletActionKind.CLOSE_OPPONENT_INFO,
                                            "reinspect_after_restart", obs.screen)
            if idx is None or not obs.opponent_profile or len(obs.opponent_profile.ranks) != 5:
                return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                            "opponent_profile_unverified", obs.screen, terminal=True)
            reward = DEFAULT_OPPONENT_GLOVE_REWARDS[idx] if 0 <= idx < 3 else 2
            prof = obs.opponent_profile
            recorded = OpponentProfile(
                index=idx,
                ranks=prof.ranks,
                total_rank=prof.total_rank,
                avg_rank=prof.avg_rank,
                is_sandbagger=(prof.confirmed_sandbagger or (
                    sum(g in ("B", "A", "S", "R") for g in prof.grades) < 3
                    and (sum(r <= self.policy.sandbagger_avg_rank_max for r in prof.ranks) >= 3
                         or prof.avg_rank <= self.policy.sandbagger_avg_rank_max))),
                mea_checked=prof.mea_checked, mea_misses=prof.mea_misses,
                glove_reward=reward,
                raw_text=prof.raw_text, grades=prof.grades,
            )
            self.memory.inspected_opponents[idx] = recorded
            self.memory.pending_opponent_inspect_idx = None
            return GauntletStepDecision(
                action=GauntletActionKind.CLOSE_OPPONENT_INFO,
                reason=f"recorded_opponent_{idx}_sum_{recorded.total_rank}_sb_{recorded.is_sandbagger}",
                screen=obs.screen,
                metadata={"opponent": recorded.to_dict()},
            )

        # 13. Challenge 3-Opponents selection page
        if obs.screen is GauntletScreenState.CHALLENGE_OPPONENTS:
            if self.memory.pending_opponent_inspect_idx is not None:
                return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                            "opponent_inspection_not_opened", obs.screen, terminal=True)
            claimable = compute_claimable_chest_tiers(obs.gloves_cur, self.memory.claimed_chest_tiers)
            # The CN three-ticket-button screen displays milestones paid
            # automatically on the daily rewards screen. Icons are not buttons.
            if claimable and sum(t.replace(" ", "") == "挑战1" for t in obs.observed_text) != 3:
                tier = claimable[0]
                tier_idx = GAUNTLET_CHEST_THRESHOLDS.index(tier)
                return GauntletStepDecision(
                    action=GauntletActionKind.CLAIM_DAILY_CHEST,
                    reason=f"claim_challenge_chest_tier_{tier}",
                    screen=obs.screen,
                    target=gauntlet_challenge_chest_pt(tier_idx, frame),
                    metadata={"tier": tier, "gloves_cur": obs.gloves_cur},
                )
            if obs.gloves_cur is not None and obs.gloves_cur >= self.policy.target_gloves:
                return GauntletStepDecision(
                    action=GauntletActionKind.STOP_DAILY_DONE,
                    reason=f"daily_gloves_target_reached:{obs.gloves_cur}/{self.policy.target_gloves}",
                    screen=obs.screen,
                    terminal=True,
                )
            if obs.tickets_cur is not None and obs.tickets_cur <= 0:
                return GauntletStepDecision(
                    action=GauntletActionKind.STOP_NO_TICKETS,
                    reason=f"tickets_exhausted_0/{obs.tickets_max or 5}_never_buy_tickets",
                    screen=obs.screen,
                    terminal=True,
                )

            fast = self.policy.allow_start_race and not self.policy.inspect_only
            save_tickets = fast and self.policy.confirmed_only
            five = self.memory.inspected_opponents.get(2)
            confirmed = fast and five and five.glove_reward == 5 and five.confirmed_sandbagger
            per_attack = fast and self.policy.allow_coin_refresh and self.policy.refresh_per_attack
            if per_attack or save_tickets:
                if (obs.gloves_cur is None or obs.tickets_cur is None
                        or (save_tickets and (obs.gloves_max != 22 or obs.tickets_max != 5
                                              or not 0 <= obs.gloves_cur < 22 or not 0 < obs.tickets_cur <= 5))):
                    if self.memory.progress_rechecks < 3:
                        self.memory.progress_rechecks += 1
                        return GauntletStepDecision(GauntletActionKind.REREAD_BOUNDED,
                                                    "defense_progress_recheck" if save_tickets else "refresh_progress_recheck", obs.screen)
                    return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                                "defense_progress_unverified" if save_tickets else "refresh_progress_unverified",
                                                obs.screen, terminal=True)
                self.memory.progress_rechecks = 0
                confirmed = confirmed and obs.gloves_cur < 19 and self.memory.attack_refreshes < 5
            order = (2, 1, 0) if fast else (0, 1, 2)
            if per_attack and obs.gloves_cur == 19:
                # A +2 win cannot finish the day at 19. Avoid opening an
                # irrelevant profile and keep both sufficient choices.
                order = (2, 1)
            elif per_attack and obs.gloves_cur < 19 and self.memory.attack_refreshes < 5:
                order = (2,) if self.memory.attack_refreshes < 3 else (2, 1)
            for oi in (() if confirmed else order):
                if oi not in self.memory.inspected_opponents:
                    self.memory.pending_opponent_inspect_idx = oi
                    return GauntletStepDecision(
                        action=GauntletActionKind.INSPECT_OPPONENT_INFO,
                        reason=f"inspect_opponent_{oi}_info",
                        screen=obs.screen,
                        target=gauntlet_opp_info_pt(oi, frame),
                        metadata={"opponent_index": oi},
                    )

            opps = [five] if confirmed else [self.memory.inspected_opponents[i] for i in sorted(order)]
            has_sb = any(o.confirmed_sandbagger or o.is_sandbagger for o in opps)
            repeated = any(o.ranks in self.memory.previous_opponents for o in opps)
            promising = any(o.likely_auto or (o.mea_checked >= 4 and o.mea_misses >= 3) for o in opps)
            pick = attack_choice(opps, obs.gloves_cur, self.memory.attack_refreshes) if per_attack else None
            refresh = (pick is None if per_attack else not has_sb and not repeated and not promising)
            if save_tickets:
                # A low average rating, a ranking or a guessed auto lineup
                # alone cannot authorize the orange one-ticket challenge.
                weak = [o for o in opps if o.confirmed_sandbagger]
                needed = self.policy.target_gloves - obs.gloves_cur
                if needed <= 3:
                    pick = min((o for o in weak if o.glove_reward >= needed),
                               key=lambda o: (o.total_rank, -o.glove_reward), default=None)
                else:
                    pick = choose_best_opponent(weak)
                if not pick:
                    return GauntletStepDecision(
                        GauntletActionKind.STOP_SAVED_TICKETS, "no_eligible_weak_defense", obs.screen,
                        terminal=True, metadata={"tickets_left": obs.tickets_cur, "gloves": obs.gloves_cur,
                                                 "low_class_counts": [o.low_class_count for o in opps]})
                refresh = False
            if (refresh and not self.policy.confirmed_only
                    and self.policy.prefer_sandbagger and not self.memory.blue_token_refresh_blocked
                    and (self.policy.allow_coin_refresh is True or "免费" in (obs.refresh_button_text or "")
                         or "立即刷新" not in (obs.refresh_button_text or ""))):
                verdict = inspect_gauntlet_refresh_button(
                    obs.refresh_button_text,
                    frame=frame,
                    allow_coin_refresh=self.policy.allow_coin_refresh,
                    max_coin_cost=self.policy.max_coin_refresh_cost,
                    used_coin_refreshes_today=self.memory.attack_refreshes if per_attack else self.memory.coin_refreshes_used_today,
                    daily_coin_refresh_limit=self.policy.daily_coin_refresh_limit,
                    bgr=bgr,
                )
                if verdict.status is SpendDecisionStatus.BLOCKED_BLUE_TOKEN:
                    self.memory.blue_token_refresh_blocked = True
                if verdict.status in (SpendDecisionStatus.BLOCKED_BLUE_TOKEN,
                                      SpendDecisionStatus.BLOCKED_REAL_MONEY,
                                      SpendDecisionStatus.BLOCKED_AMBIGUOUS):
                    return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                                verdict.reason, obs.screen, terminal=True,
                                                currency_verdict=verdict)
                if verdict.allowed:
                    return GauntletStepDecision(
                        action=GauntletActionKind.REFRESH_OPPONENTS,
                        reason=f"refresh_opponents_approved:{verdict.reason}",
                        screen=obs.screen,
                        target=gauntlet_coord("opp_refresh_btn", frame),
                        currency_verdict=verdict,
                    )

            # The orange opponent button itself costs one ticket.
            if self.policy.allow_start_race is not True or self.policy.inspect_only:
                return GauntletStepDecision(GauntletActionKind.STOP_DRY_RUN_READY,
                                            "opponent_challenge_blocked_by_policy", obs.screen, terminal=True)
            if obs.tickets_cur is None or self.memory.blue_token_refresh_blocked:
                return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                            "opponent_or_tickets_unverified", obs.screen, terminal=True)
            if per_attack and not pick:
                return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                            "refresh_not_authorized", obs.screen, terminal=True)
            best = pick or choose_best_opponent(opps, prefer_sandbagger=self.policy.prefer_sandbagger)
            assert best is not None
            self.memory.reset_bo5_progress()
            self.memory.revenge_checked_this_round = False
            return GauntletStepDecision(
                action=GauntletActionKind.CHALLENGE_OPPONENT,
                reason=f"challenge_opponent_{best.index}_sum_{best.total_rank}_sb_{best.is_sandbagger}",
                screen=obs.screen,
                target=gauntlet_opp_challenge_pt(best.index, frame),
                metadata={
                    "chosen_opponent": best.to_dict(),
                    "priority": ("confirmed_five_gloves" if best.glove_reward == 5 and
                                 best.confirmed_sandbagger else "normal"),
                    "blue_token_refresh_blocked": self.memory.blue_token_refresh_blocked,
                },
            )

        # 14. Attack Squad 5-map preview (fuses mea_map_layout + duel_attack_session + Strategy v2!)
        if obs.screen is GauntletScreenState.ATTACK_SQUAD:
            strategies: list[dict[str, Any]] = []
            attack_advice: dict[str, Any] | None = None
            if obs.attack_snapshot is not None:
                strategies = self._resolve_attack_track_strategies(obs.attack_snapshot["tracks"])
                attack_advice = decide_attack_action(
                    obs.attack_snapshot["attack_session_slots"],
                    unknown_attempts=self.memory.attack_unknown_attempts,
                )
                self.memory.attack_unknown_attempts = int(attack_advice["next_unknown_attempts"])

                # Respect duel_attack_session boundaries strictly
                next_adv = attack_advice["next_action"]
                if next_adv == "bounded_reread":
                    return GauntletStepDecision(
                        action=GauntletActionKind.REREAD_BOUNDED,
                        reason=f"attack_snapshot_reread:{attack_advice['reason']}",
                        screen=obs.screen,
                        metadata={"attack_advice": attack_advice},
                    )
                if next_adv == "confirm_finish":
                    return GauntletStepDecision(
                        action=GauntletActionKind.FINISH_ATTACK_EARLY,
                        reason=f"attack_early_win_finish:{attack_advice['reason']}",
                        screen=obs.screen,
                        target=gauntlet_coord("attack_finish_top_right", frame),
                        metadata={"attack_advice": attack_advice},
                    )
                if next_adv in ("request_finish_confirmation", "stop"):
                    return GauntletStepDecision(
                        action=GauntletActionKind.STOP_DRY_RUN_READY,
                        reason=f"attack_session_boundary:{attack_advice['reason']}",
                        screen=obs.screen,
                        terminal=True,
                        metadata={"attack_advice": attack_advice, "strategies": strategies},
                    )

            if not obs.ready_to_start or self.policy.lineup_only:
                return GauntletStepDecision(
                    action=GauntletActionKind.PLAN_AND_SELECT_ATTACK_LINEUP,
                    reason="attack_squad_cars_not_selected",
                    screen=obs.screen,
                    metadata={"attack_advice": attack_advice, "strategies": strategies},
                )

            if self.policy.allow_start_race is not True:
                return GauntletStepDecision(
                    action=GauntletActionKind.STOP_DRY_RUN_READY,
                    reason="attack_squad_ready_start_blocked_by_policy",
                    screen=obs.screen,
                    terminal=True,
                    metadata={"attack_advice": attack_advice, "strategies": strategies},
                )

            # Expanded card and remaining tickets do not indicate the next race.
            # Only a contiguous played prefix followed by pending slots can bind it.
            slot = None
            if attack_advice is not None:
                pending = attack_advice["unplayed_slots"]
                outcomes = obs.attack_snapshot["slot_outcomes"]
                if (not pending or pending != list(range(pending[0], 6))
                        or outcomes[pending[0] - 1:] != ["pending"] * len(pending)
                        or any(o not in ("win", "loss") for o in outcomes[:pending[0] - 1])):
                    return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                                "attack_slot_order_conflict", obs.screen, terminal=True)
                slot = pending[0]
            self.memory.reset_bo5_progress()
            self.memory.series_kind = "attack"
            self.memory.expected_result_slot = slot
            if slot is not None:
                self.memory.bo5_races_seen.update(range(1, slot))
                self.memory.bo5_wins_observed = attack_advice["wins"]
                self.memory.last_planned_tracks = list(obs.attack_snapshot["tracks"])
                self.memory.last_strategy_keys = [
                    item["track"] if item["strategy_found"] else None for item in strategies
                ]
            return GauntletStepDecision(
                action=GauntletActionKind.START_ATTACK_RACE,
                reason="start_attack_bo5_race",
                screen=obs.screen,
                target=gauntlet_coord("attack_play_btn", frame),
                starts_race=True,
                metadata={"attack_advice": attack_advice, "strategies": strategies,
                          "series_kind": "attack", "race_slot": slot},
            )

        # 15. A numbered result is the only authority for advancing a series.
        if obs.screen is GauntletScreenState.BO5_RACE_RESULT:
            index = obs.bo5_race_index
            kind = obs.bo5_race_kind
            mem = self.memory
            if (type(index) is not int or not 1 <= index <= 5 or kind not in ("attack", "qualification")
                    or (kind == "attack") != (type(obs.bo5_race_won) is bool)
                    or index in mem.bo5_races_seen
                    or mem.series_kind not in (None, kind)
                    or mem.expected_result_slot not in (None, index)):
                return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                            "bo5_result_unverified", obs.screen, terminal=True)
            if self.policy.allow_start_race is not True:
                return GauntletStepDecision(GauntletActionKind.STOP_DRY_RUN_READY,
                                            "bo5_next_blocked_by_policy", obs.screen, terminal=True)
            if index == 5 and "继续" in obs.observed_text and "下一场比赛" not in obs.observed_text:
                return GauntletStepDecision(GauntletActionKind.FINISH_ATTACK_EARLY,
                                            "continue_final_race", obs.screen,
                                            metadata={"series_kind": kind, "result_slot": 5})
            if index == 5 or not any(_norm_upper(t) in ("下一场比赛", "NEXT RACE") for t in obs.observed_text):
                return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                            "bo5_no_verified_next_race", obs.screen, terminal=True)
            mem.series_kind = kind
            mem.bo5_races_seen.add(index)
            mem.bo5_wins_observed += int(obs.bo5_race_won is True)
            if ((self.policy.pause_at_three or self.policy.finish_at_three) and kind == "attack" and mem.bo5_wins_observed == 3
                    and mem.bo5_races_seen == set(range(1, index + 1))):
                if self.policy.finish_at_three and not self.policy.pause_at_three and obs.bo5_race_won is True:
                    return GauntletStepDecision(GauntletActionKind.FINISH_ATTACK_EARLY,
                                                "verified_three_wins", obs.screen,
                                                metadata={"result_slot": index})
                return GauntletStepDecision(GauntletActionKind.STOP_DRY_RUN_READY,
                                            "three_wins_check_finish", obs.screen, terminal=True,
                                            metadata={"wins": mem.bo5_wins_observed, "race_slot": index})
            mem.expected_result_slot = index + 1
            control_idle = self.policy.control_score_after_3_wins and mem.bo5_wins_observed >= 3
            return GauntletStepDecision(
                action=GauntletActionKind.ADVANCE_BO5_NEXT_RACE,
                reason=f"advance_bo5_wins_{mem.bo5_wins_observed}_control_idle_{control_idle}",
                screen=obs.screen,
                target=gauntlet_coord("bo5_next_race_btn", frame),
                starts_race=True,
                metadata={
                    "series_kind": kind, "result_slot": index, "race_slot": index + 1,
                    "strategies": self._resolve_attack_track_strategies(mem.last_planned_tracks),
                    "bo5_wins_observed": mem.bo5_wins_observed,
                    "control_score_idle": control_idle,
                },
            )

        # 16. Attack 5-Map Summary -> continue back to lobby/opponents
        if obs.screen is GauntletScreenState.ATTACK_RESULT_SUMMARY:
            if not re.search("挑战获胜|挑战胜利|挑战失利|挑战失败", "".join(obs.observed_text)):
                return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                            "bo5_summary_without_title", obs.screen, terminal=True)
            self.memory.reset_bo5_progress()
            self.memory.reset_opponent_scan()
            return GauntletStepDecision(
                action=GauntletActionKind.CONTINUE_ATTACK_SUMMARY,
                reason=f"continue_after_attack_summary_won_{obs.attack_summary_won}",
                screen=obs.screen,
                target=gauntlet_coord("attack_result_continue_btn", frame),
                metadata={"attack_summary_won": obs.attack_summary_won},
            )

        return GauntletStepDecision(
            action=GauntletActionKind.STOP_UNKNOWN_BUDGET,
            reason=f"unhandled_screen:{obs.screen.value}",
            screen=obs.screen,
            terminal=True,
        )


# ---------------------------------------------------------------------------
# Bounded injectable runtime loop
# ---------------------------------------------------------------------------

@dataclass
class GauntletDailyRunSummary:
    """Execution summary returned by ``run_gauntlet_daily_loop``."""

    status: str
    stop_reason: str
    mode: str
    steps: int
    last_screen: str
    selected_zone: str | None
    claimed_chest_tiers: list[int]
    coin_refreshes_used: int
    blue_token_refresh_blocked: bool
    history: list[dict[str, Any]] = field(default_factory=list)
    blue_tokens_baseline: int | None = None
    blue_tokens_latest: int | None = None
    blue_token_readings: int = 0
    guard: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "stop_reason": self.stop_reason,
            "mode": self.mode,
            "steps": self.steps,
            "last_screen": self.last_screen,
            "selected_zone": self.selected_zone,
            "claimed_chest_tiers": list(self.claimed_chest_tiers),
            "coin_refreshes_used": self.coin_refreshes_used,
            "blue_token_refresh_blocked": self.blue_token_refresh_blocked,
            "blue_tokens_baseline": self.blue_tokens_baseline,
            "blue_tokens_latest": self.blue_tokens_latest,
            "blue_token_readings": self.blue_token_readings,
            "guard": self.guard,
            "history": list(self.history),
        }


def verify_bo5_result(obs, decision):
    """Check the exact numbered receipt or an explicit final result of the same series."""
    if obs.screen is GauntletScreenState.BO5_BLOCKED_RESULT:
        raise Halt(obs.reason)
    kind = decision.metadata.get("series_kind")
    slot = decision.metadata.get("race_slot")
    if obs.screen is GauntletScreenState.BO5_RACE_RESULT:
        if (obs.bo5_race_kind == kind and obs.bo5_race_index is not None
                and slot in (None, obs.bo5_race_index)):
            return
    elif slot == 5:
        text = "".join(obs.observed_text)
        if (kind == "attack" and obs.screen is GauntletScreenState.ATTACK_RESULT_SUMMARY
                and re.search("挑战获胜|挑战胜利|挑战失败|挑战失利", text)):
            return
        if (kind == "qualification" and obs.screen is GauntletScreenState.QUALIFICATION_RESULTS
                and re.search("资格赛结果|完成资格赛|FINISH QUALIFICATION", text)):
            return
    raise Halt("bo5_finish_receipt_unverified", "stop_hook_failed")


def observe_daily_sample(io, sample, strategy_data):
    """Use one observation path for the runtime and read-only replay."""
    io.check()
    obs = observe_gauntlet_screen(sample.words, frame=sample.frame, strategy_data=strategy_data, bgr=True)
    if obs.screen is GauntletScreenState.OPPONENT_INFO_MODAL and not obs.popup:
        obs = _review_profile(io, sample, obs, strategy_data)
    obs = review_attack_headers(io, sample, obs, strategy_data)
    io.check()
    return obs


def _review_profile(io, sample, obs, strategy_data):
    """Complete only missing fields. Never alter the words used by the guard."""
    from .gauntlet_controls import find_modal_pink_close_x, nearby
    from .gauntlet_plaques import corroborate_grades, grade_bank, review_scores
    from .gauntlet_guard import merged, reject_risk
    from .vision_nodes import recognition_storage

    profile = obs.opponent_profile
    if profile is None and "mea_map_layout" in obs.evidence_sources:
        return obs  # Two complete readings disagreed about a score.
    if profile is not None and "" not in profile.grades:
        return obs
    frame = sample.frame
    storage = recognition_storage(getattr(io, "context", None))
    if profile is not None and storage is None:
        return obs
    reject_risk(sample)
    scores = review_scores(io, sample)
    if not scores:
        return obs
    sources = obs.evidence_sources
    if profile is None:
        profile = _finish_profile([v for v, _, _ in scores], [g for _, g, _ in scores],
                                  frame, sample.words, badges=[b for _, _, b in scores])
        if profile is None:
            return obs
        sources += ("score_plaques",)

    reliable = [r for r in sample.words if r.get("confidence", 0) >= .55]
    slots = None
    if strategy_data:
        parsed = parse_ma9_gauntlet_screen(frame.shape[1::-1], reliable, strategy_data)
        if parsed.get("layout") == "opponent_preview":
            slots = parsed["slots"]
            for slot, rank, grade in zip(slots, profile.ranks, profile.grades):
                if slot.get("opponent_rank") not in (None, rank):
                    return obs
                if grade and slot.get("opponent_class") not in (None, "", grade):
                    return obs
            profile = matchup_profile(profile, slots, strategy_data)
    if storage is not None and "" in profile.grades and "用户ID" in merged(reliable):
        close = layout_of_frame(frame).point_to_canvas((1159, 153), "center", v_anchor="center")
        if nearby(find_modal_pink_close_x(frame), close, 12):
            grades = corroborate_grades(frame, sample.words, profile, scores, grade_bank(storage.image_root))
            direct = card_profile(reliable, frame, sample.words)
            if (grades and (not slots or len(slots) == 5 and all(
                    slot.get("opponent_class") in (None, "", grade) for slot, grade in zip(slots, grades)))
                    and (not direct or direct.ranks == profile.ranks and all(
                        not known or known == grade for known, grade in zip(direct.grades, grades)))):
                profile = replace(profile, grades=grades)
                sources += ("grade_tiles",)
    if sources == obs.evidence_sources:
        return obs
    return replace(obs, opponent_profile=profile, evidence_sources=sources)


def review_attack_headers(io, sample, obs, strategy_data):
    """Only enrich a consistent attack snapshot. Keep original words for all guards."""
    if (obs.screen is not GauntletScreenState.ATTACK_SQUAD or not obs.layout_result
            or not obs.attack_snapshot or obs.attack_snapshot.get("complete") or obs.popup):
        return obs
    replaced = []
    catalog = {(track.get("big"), track.get("small"))
               for track in (strategy_data or {}).get("tracks", ())}
    extra = io.missing_map_rows(sample, obs.layout_result, catalog=catalog, replaced=replaced)
    if not extra:
        return obs
    words = [r for r in sample.words if not any(r is old for old in replaced)]
    retry = observe_gauntlet_screen(words + extra, frame=sample.frame, strategy_data=strategy_data, bgr=True)
    snap = retry.attack_snapshot or {}
    old = obs.attack_snapshot
    if (retry.screen is obs.screen and snap.get("complete") and not retry.popup
            and retry.tickets_cur == obs.tickets_cur and retry.gloves_cur == obs.gloves_cur
            and snap["opponent_times"] == old["opponent_times"]
            and snap["slot_outcomes"] == old["slot_outcomes"]
            and all(not a or a == b for a,b in zip(old["tracks"], snap["tracks"]))):
        return retry
    return obs


def _ended_home_pair(io, sample, classify):
    """Wait out the gold button's periodic shine. No target, claim or other input."""
    from .mp_closed import ended_right_card
    from .vision import stable_control
    from .viewport import snapshot_canvas

    baseline = sample.blue, sample.coins
    expected = last = None
    for attempt in range(9):
        if attempt:
            io.wait(.25 + .13 * (attempt % 3))
            sample = io.read("ended_right_card_recheck")
            view = classify(sample)
            if view.popup or view.screen is not GauntletScreenState.UNKNOWN:
                raise Halt("已结束的赛事卡片发生变化")
        reject_risk(sample)
        if io.decrease or None in baseline or (sample.blue, sample.coins) != baseline:
            raise Halt("已结束的赛事余额发生变化")
        n = ended_right_card(sample.frame, sample.words)
        if not n:
            last = None
            continue
        if expected is not None and n != expected:
            raise Halt("已结束的赛事卡片位置变化")
        expected = n
        if last is not None:
            x = {2: 783, 3: 925, 4: 1067}[n]
            x, y = layout_of_frame(sample.frame).point_to_canvas((x, 484), "center", v_anchor="center")
            if stable_control((last, sample.frame), (y-14, x-47, 94, 28)):
                return n, attempt+1
        last = snapshot_canvas(sample.frame)
    raise Halt("未能连续确认右侧赛事已结束")


def _ranked_home_pair(first, before, second, after):
    """Accept a stable arena rank, or explicit non-participation, without entering a qualifier."""
    from .duel_home_zone import duel_home_rank
    from .vision import stable_control

    target = before.home_duel_target
    if (not target or before.popup or after.popup
            or before.screen is not GauntletScreenState.HOME_DUEL_CARD or after.screen is not before.screen
            or before.selected_zone not in ("五区", "四区") or before.selected_zone != after.selected_zone
            or before.home_layout_mode not in ("2_card", "3_card", "4_card")
            or before.home_layout_mode != after.home_layout_mode or target != after.home_duel_target
            or None in (first.blue, first.coins) or (first.blue, first.coins) != (second.blue, second.coins)):
        raise Halt("擂台入口、赛区或余额未连续确认")
    rank = duel_home_rank(first.frame, first.words, target)
    x, y = target
    if (not rank or duel_home_rank(second.frame, second.words, target) != rank
            or not stable_control((first.frame, second.frame), (y-16, x-30, 60, 32))
            or not stable_control((first.frame, second.frame), (y-182, x-54, 108, 24))):
        raise Halt("未连续确认擂台排名，未进入或提交资格赛")
    return rank


def ranked_attack_boundary(obs, decision, *, live, debit, owned_count):
    """No qualification, refresh (including free), defense changes or second BO5 leg."""
    kind, page = GauntletActionKind, GauntletScreenState
    action = decision.action
    if decision.terminal:
        return
    if action is kind.REREAD_BOUNDED:
        return
    if action is kind.ENTER_DUEL_FROM_HOME:
        if obs.screen is not page.HOME_DUEL_CARD or not obs.home_duel_target or debit:
            raise Halt("擂台入口未确认")
        return
    if action is kind.CLOSE_OPPONENT_INFO and obs.screen is page.OPPONENT_INFO_MODAL:
        return
    if action in (kind.OPEN_CHALLENGE_OPPONENTS, kind.INSPECT_OPPONENT_INFO, kind.CHALLENGE_OPPONENT):
        expected = page.RANKED_LOBBY if action is kind.OPEN_CHALLENGE_OPPONENTS else page.CHALLENGE_OPPONENTS
        if (obs.screen is not expected or type(obs.tickets_cur) is not int or not 1 <= obs.tickets_cur <= 5
                or obs.tickets_max != 5 or debit):
            raise Halt("未确认已进组和现有挑战券")
        if action is not kind.CHALLENGE_OPPONENT:
            return
        if (not live or type(owned_count) is not int or owned_count < 5
                or obs.gloves_max != 22 or type(obs.gloves_cur) is not int or not 0 <= obs.gloves_cur < 22
                or decision.metadata.get("chosen_opponent", {}).get("confirmed_sandbagger") is not True):
            raise Halt("未确认进攻条件，未扣券")
        return
    if (live and action in (kind.PLAN_AND_SELECT_ATTACK_LINEUP, kind.START_ATTACK_RACE)
            and obs.screen is page.ATTACK_SQUAD and debit and len(debit) == 2
            and type(obs.tickets_cur) is int and obs.tickets_max == 5
            and debit[0] == obs.tickets_cur + 1 and debit[1] == obs.tickets_cur
            and (action is kind.PLAN_AND_SELECT_ATTACK_LINEUP
                 or (decision.metadata.get("series_kind") == "attack"
                     and decision.metadata.get("race_slot") == 1
                     and len(decision.metadata.get("strategies") or []) == 5))):
        return
    raise Halt("仅限已进组进攻，未授权此操作")


def run_gauntlet_daily_loop(
    context: Any,
    policy: GauntletDailyPolicy | None = None,
    *,
    strategy_data: dict[str, Any] | None = None,
    strategy_catalog: RaceStrategyCatalog | None = None,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
    defense_setup_hook: Callable[[Any, GauntletObservation], bool] | None = None,
    attack_lineup_hook: Callable[[Any, GauntletObservation, GauntletStepDecision], bool] | None = None,
    owned_count: int | None = None,
    race_runner_hook: Callable[[Any, GauntletStepDecision], bool] | None = None,
    budget_root: Path | None = None,
    evidence_dir: Path | None = Path("debug/gauntlet-guards"),
    hold_window=None,
) -> GauntletDailyRunSummary:
    """Bounded Gauntlet run. Each input and each receipt belongs to this session."""
    active_policy = policy or GauntletDailyPolicy()
    ranked_only = active_policy.ranked_attack_only
    if ranked_only and (budget_root is None or hold_window is not None or defense_setup_hook is not None
                        or (active_policy.allow_start_race and not (
                            callable(race_runner_hook) and callable(attack_lineup_hook)))):
        raise ValueError("进攻需要独立记录目录和完整核验流程")
    fsm = GauntletDailyStateMachine(active_policy, strategy_catalog=strategy_catalog)
    from .gauntlet_controls import recheck_profile_art
    io = DailyGuard(context, capture_fn, ocr_fn, sleep, evidence_dir)
    history: list[dict[str, Any]] = []
    last_screen = GauntletScreenState.UNKNOWN.value
    stop_status, stop_reason = "max_steps", "max_steps_reached"
    guard = None

    def restore_huawei():
        if (budget_root is None or active_policy.mode is not GauntletDailyMode.SANDBAG_DAILY
                or not active_policy.allow_start_race or active_policy.inspect_only
                or active_policy.one_race or active_policy.lineup_only or active_policy.defense_only
                or io.decrease or sum(h["action"] == "huawei_return" for h in history) >= 2):
            raise Halt("huawei_review_required")
        from .navigation import recover_navigation
        if not recover_navigation(context, Path(budget_root).parent, "gauntlet", capture=capture_fn,
                                  ocr=ocr_fn, sleep=sleep, interrupted=True):
            raise Halt("huawei_return_unverified")
        io.check()

    def classify(sample):
        return observe_daily_sample(io, sample, strategy_data)

    completed_gloves = None
    seen_guides = set()

    def acknowledge_guide(sample, popup):
        from .gauntlet_controls import handle_guide
        if popup.kind in seen_guides:
            raise Halt("guide_return_unverified")
        current = handle_guide(io, sample, kind=popup.kind)
        seen_guides.add(popup.kind)
        for _ in range(3):
            fresh = classify_common_popup(current.words, frame=current.frame, inspect_loading_overlay=True)
            if not fresh or fresh.kind != popup.kind:
                return current
            reject_risk(current, popup=fresh)
            io.wait(.35)
            current = io.read("guide_return")
        return current

    def defer_club(sample, popup):
        from .common_popups import club_later
        from .gauntlet_controls import nearby
        previous = None
        for attempt in range(7):
            if attempt:
                io.wait(.4)
                sample = io.read("club_recheck")
                popup = classify(sample).popup
            reject_risk(sample, popup=popup)
            if not popup or popup.kind != CommonPopupKind.CLUB_MILESTONE:
                return sample
            point = club_later(sample.frame, sample.words, popup)
            if nearby(point, previous, margin=3):
                io.evidence("reward", "club_later")
                io.tap(point, "reward_continue_failed")
                io.wait(1.2)
                return io.read("club_return")
            previous = point
        raise Halt("unexpected_series_popup")

    def after_series(stage):
        nonlocal completed_gloves
        from .gauntlet_controls import reward_continue, nearby
        handled = set()
        following = None
        for _ in range(18):
            if following is None:
                io.wait(1.2)
                current = io.read(stage)
            else:
                current, following = following, None
            from .common_popups import close_level, level_header
            if level_header(current.words):
                if "season_level" in handled:
                    raise Halt("season_reward_changed")
                handled.add("season_level")
                current = close_level(io, current)
            page = classify(current)
            if page.screen in (GauntletScreenState.RANKED_LOBBY, GauntletScreenState.CHALLENGE_OPPONENTS,
                               GauntletScreenState.QUALIFICATION_RESULTS):
                return current
            if (stage == "series_return" and page.screen is GauntletScreenState.ATTACK_RESULT_SUMMARY):
                return current
            title = screen_text(current.words)
            if page.popup and page.popup.kind.value == "reward_animation":
                continue
            if page.popup and page.popup.kind == CommonPopupKind.CLUB_MILESTONE:
                if page.popup.kind not in handled:
                    handled.add(page.popup.kind)
                    following = defer_club(current, page.popup)
                else:
                    reject_risk(current, popup=page.popup)
                continue
            if is_checkbox_guide(page.popup):
                # Only the completed-reward reminder belongs to settlement.
                # It is never a gloves count or a claim receipt.
                if page.popup.kind != CommonPopupKind.ALL_REWARDS_COMPLETED:
                    raise Halt("unexpected_series_popup")
                following = acknowledge_guide(current, page.popup)
                continue
            if "你获得了这些奖励" in title and "点击任意位置跳过" in title:
                from .passive_screen import reveal_symbol_wait
                if reveal_symbol_wait(current.frame, current.words, page.popup):
                    continue
                # Wait only while a partially revealed card has no actionable
                # payment cue. Never treat an animation as a receipt.
                from .screen_risk import risk_words
                from .currency_guard import is_forbidden_purchase_visual
                if (not risk_words(current.words) and not is_forbidden_purchase_visual(current.frame)
                        and not re.search("继续|确认|支付|购买|取消|兑换|出售|商店|立即", title)
                        and "图纸" in title and "恭喜" in title):
                    continue
                reject_risk(current, popup=page.popup)
                # The moving card back can resemble a close X. Wait only.
                continue
            button = reward_continue(current)
            key = (button[0], "台币" in screen_text(current.words)) if button else None
            if button and key not in handled:
                io.wait(.35)
                again = io.read("reward_recheck")
                checked = reward_continue(again)
                if checked is None and button[0] in ("点击继续", "继续"):
                    # A daily milestone toast or card border shimmer can briefly obscure
                    # the reward caption. Drop the old target until two fresh readings agree.
                    reject_risk(again, popup=classify(again).popup)
                    again_title = screen_text(again.words)
                    if (button[0] == "点击继续" and "每日挑战奖励" in again_title) or (
                        button[0] == "继续" and "你获得了这些奖励" in again_title
                    ):
                        continue
                if not checked or checked[0] != button[0] or not nearby(checked[1], button[1]):
                    raise Halt("reward_changed")
                button = checked
                if button[0] == "点击继续" and "每日挑战奖励" in title:
                    first = live_progress(current.words, reward=True, frame=current.frame)
                    second = live_progress(again.words, reward=True, frame=again.frame)
                    if ("每日挑战奖励" not in screen_text(again.words) or not first or first != second):
                        continue
                    if first[0] >= min(22,active_policy.target_gloves):
                        completed_gloves = first[0]
                        if budget_root is not None and completed_gloves >= 22:
                            completion(budget_root, run_day, completed_gloves)
                io.evidence("reward", button[0])
                io.tap(button[1], "reward_continue_failed")
                handled.add(key)
                io.wait(2)
            elif page.popup:
                raise Halt("unexpected_series_popup")
            else:
                reject_risk(current)
        raise Halt("series_return_timeout")

    def execute(sample, obs, decision):
        nonlocal active_board, start_balance, review_pending, resume_proof, restored
        action = decision.action
        io.stage = action.value
        io.check()
        if ranked_only and action in (GauntletActionKind.ENTER_DUEL_FROM_HOME,
                                      GauntletActionKind.OPEN_CHALLENGE_OPPONENTS,
                                      GauntletActionKind.INSPECT_OPPONENT_INFO):
            io.wait(.25)
            fresh = io.read("ranked_entry_recheck")
            page = classify(fresh)
            reject_risk(fresh, popup=page.popup)
            if (page.screen is not obs.screen or page.popup is not None or io.decrease
                    or page.home_duel_target != obs.home_duel_target
                    or (obs.tickets_cur, obs.tickets_max, obs.gloves_cur, obs.gloves_max)
                    != (page.tickets_cur, page.tickets_max, page.gloves_cur, page.gloves_max)
                    or (sample.blue, sample.coins) != (fresh.blue, fresh.coins)
                    or sample.frame.shape != fresh.frame.shape):
                raise Halt("擂台入口二次核对不一致")
            if (action is GauntletActionKind.ENTER_DUEL_FROM_HOME
                    and _ranked_home_pair(sample, obs, fresh, page) == "unranked"):
                raise Halt("擂台排名变化，未进入资格赛")
            x, y = decision.target
            if not (20 <= x < fresh.frame.shape[1]-20 and 16 <= y < fresh.frame.shape[0]-16):
                raise Halt("擂台入口超出可用画布")
            patch = np.s_[y-16:y+16, x-20:x+20]
            if cv2.absdiff(fresh.frame[patch], sample.frame[patch]).mean() > 4:
                raise Halt("擂台入口尚未静止")
        if hold_window is not None and action is GauntletActionKind.ENTER_QUALIFICATION:
            from .gauntlet_hold import enter_qualification
            return enter_qualification(io, sample, obs, classify, hold_window)
        if (action in (GauntletActionKind.CHALLENGE_OPPONENT, GauntletActionKind.TRIGGER_REVENGE)
                and not callable(race_runner_hook)):
            raise Halt("race_runner_hook_not_bound", "stop_hook_required")
        if action in (GauntletActionKind.DISMISS_POPUP, GauntletActionKind.CLOSE_OPPONENT_INFO):
            return close_verified_modal(io, sample, obs, classify)
        if action is GauntletActionKind.CLOSE_SUBSCREEN_BACK and obs.reason == "challenge_history":
            from .gauntlet_controls import leave_challenge_history
            return leave_challenge_history(io, sample, classify)
        if action is GauntletActionKind.REREAD_BOUNDED:
            if (obs.screen is GauntletScreenState.ATTACK_SQUAD and budget_root is not None
                    and (active_policy.allow_start_race or active_policy.lineup_only)
                    and not active_policy.inspect_only and fsm.memory.attack_unknown_attempts == 2):
                from .gauntlet_controls import expand_unread_map
                return expand_unread_map(io, sample, obs, classify)
            io.wait(.5)
        elif action in (GauntletActionKind.SETUP_DEFENSE_LINEUP,
                        GauntletActionKind.PLAN_AND_SELECT_ATTACK_LINEUP):
            attack = action is GauntletActionKind.PLAN_AND_SELECT_ATTACK_LINEUP
            hook = attack_lineup_hook if attack else defense_setup_hook
            name = "attack_lineup" if attack else "defense_setup"
            if not callable(hook):
                raise Halt(name + "_hook_not_bound", "stop_hook_required")
            # The five-map panel may omit the zone already read on the home card.
            if attack:
                assigned = io.invoke(hook, obs, decision)
            else:
                board = obs if obs.selected_zone else replace(obs, selected_zone=fsm.memory.selected_zone)
                assigned = io.invoke(hook, board)
            if assigned is not True:
                raise Halt(name + "_hook_failed", "stop_hook_failed")
            io.wait(.8)
        elif action is GauntletActionKind.REFRESH_OPPONENTS:
            refresh_opponents(io, sample, obs, decision, active_policy, fsm.memory, classify)
            history[-1]["receipt"] = "refresh_verified"
        elif action is GauntletActionKind.CLAIM_DAILY_CHEST:
            history[-1]["receipt"] = claim_chest(io, sample, obs, decision, fsm.memory, classify)
        elif action in (GauntletActionKind.START_QUALIFICATION_RACES,
                        GauntletActionKind.START_ATTACK_RACE,
                        GauntletActionKind.ADVANCE_BO5_NEXT_RACE):
            if active_policy.allow_start_race is not True:
                raise Halt("race_start_blocked_by_policy", "stop_dry_run_ready")
            if not callable(race_runner_hook):
                raise Halt("race_runner_hook_not_bound", "stop_hook_required")
            next_race = action is GauntletActionKind.ADVANCE_BO5_NEXT_RACE
            labels = ("下一场比赛", "NEXTRACE") if next_race else ("开始", "PLAY")
            def classify_start(current):
                page = classify(current)
                if restored is not None:
                    from .gauntlet_drive_resume import verify_ready
                    verify_ready(current, page, resume_proof)
                return page
            target = verified_race_target(io, sample, obs, classify_start, labels=labels)
            if not next_race:
                start_balance = sample.blue, sample.coins
            if action is GauntletActionKind.START_ATTACK_RACE:
                from .gauntlet_drive_resume import board_identity
                active_board = board_identity(obs)
                io.squad_tickets = obs.tickets_cur
            elif action is GauntletActionKind.START_QUALIFICATION_RACES:
                from .gauntlet_drive_resume import qualifier_board
                active_board = qualifier_board(obs, sample.words)
            if restored is not None:
                from .gauntlet_drive_settings import complete_review
                from .mp_runtime import _emit_mp_gui_log
                complete_review(io, control_root, review_pending, restored, resume=resume_proof)
                history[-1]["resumed_after_settings"] = True
                _emit_mp_gui_log(context, f"擂台 · 原阵容与进度复核一致，从第 {resume_proof['index']+1} 场继续。")
                review_pending = resume_proof = restored = None
            io.race_evidence = dict(tickets_before=obs.tickets_cur, series=decision.metadata.get("series_kind"))
            if decision.metadata.get("series_kind") == "attack":
                io.race_evidence.update(tickets_on_squad=getattr(io, "squad_tickets", None),
                                        challenge_debit=getattr(io, "challenge_debit", None))
            if hold_window is not None and hold_window.remaining() <= 0:
                raise Halt("hold_result_unverified")
            io.tap(target, "race_click_failed:" + action.value)
            io.wait(1.0)
            io.stage = "race_runner"
            receipt = None
            receipt_page = None

            def verify_return(check_result=None):
                nonlocal receipt, receipt_page
                current = io.read("bo5_return")
                require_clear(current)
                returned = classify(current)
                if check_result is None:
                    verify_bo5_result(returned, decision)
                else:
                    check_result(returned)
                io.check()
                io.race_evidence.update(tickets_after=returned.tickets_cur,
                                        result_text=list(returned.observed_text))
                if returned.bo5_race_kind == "attack":
                    from .gauntlet_bo5 import attack_receipt
                    io.race_evidence.update(attack_receipt(current.words), won=returned.bo5_race_won)
                elif returned.bo5_race_kind == "qualification":
                    from .gauntlet_bo5 import qualification_receipt
                    io.race_evidence.update(qualification_receipt(current.words))
                receipt = current
                receipt_page = returned
                history[-1]["receipt"] = returned.screen.value

            try:
                accepted = io.invoke(race_runner_hook, decision, verify_return=verify_return)
            except Halt as failure:
                if failure.reason != "race_interrupt:huawei_overlay":
                    raise
                restore_huawei()
                # A return to the menu cannot certify a BO5 result or another ticket.
                raise Halt("huawei_bo5_receipt_missing") from failure
            if accepted is not True or receipt is None:
                raise Halt("race_finish_unverified", "stop_hook_failed")
            proof = None
            if control_root is not None:
                from .gauntlet_drive_resume import record_result
                proof = record_result(active_board, receipt_page, receipt.words, run_day)
                active_board = proof["board"] if proof else None
            if io.drive_blocked or io.nitro_unresponsive >= 2:
                if control_root is not None:
                    from .gauntlet_drive_settings import request_review
                    review_pending = io.drive_blocked or "silent_inputs"
                    if (proof and proof["index"] < 5 and active_board
                            and active_board["states"].count("win") < 3):
                        resume_proof = proof
                        if start_balance and None not in start_balance:
                            resume_proof.update(blue=start_balance[0], coins=start_balance[1])
                    else:
                        resume_proof = None
                    request_review(control_root, review_pending, resume=resume_proof)
                history[-1]["controls_blocked"] = io.drive_blocked or "silent_inputs"
            return receipt
        elif action is GauntletActionKind.FINISH_ATTACK_EARLY:
            if decision.reason == "verified_three_wins" and active_policy.finish_at_three:
                from .gauntlet_controls import finish_three
                finish_three(io, sample, classify, decision.metadata["result_slot"])
                returned = after_series("early_finish_reward")
                fsm.memory.reset_bo5_progress()
                fsm.memory.reset_opponent_scan()
                history[-1]["receipt"] = "three_wins_returned"
                return returned
            if decision.reason != "continue_final_race":
                raise Halt("finish_requires_verified_button")
            target = verified_race_target(io, sample, obs, classify, labels=("继续",))
            io.tap(target, "final_continue_failed")
            if budget_root is not None:
                return after_series("series_return")
            io.wait(3)
            return io.read("series_return")
        elif action is GauntletActionKind.SUBMIT_QUALIFICATION:
            if (active_policy.allow_submit_qualification is not True
                    or any(item.get("submitted") for item in history)):
                raise Halt("qualification_already_attempted")
            target = verified_race_target(io, sample, obs, classify, labels=("完成资格赛",))
            history[-1]["submitted"] = True
            io.evidence("qualification_result", "before_submit")
            io.tap(target, "qualification_submit_failed")
            io.wait(2)
            return io.read("qualification_return")
        elif action is GauntletActionKind.INSPECT_OPPONENT_INFO and budget_root is not None:
            io.tap(decision.target, "profile_open_failed")
            for attempt in range(6):
                io.wait(.75)
                current = io.read("profile_open")
                page = classify(current)
                current, page = recheck_profile_art(io, current, page, classify)
                reject_risk(current, popup=page.popup)
                # A moving caption can merge the grade into the score. Never
                # guess a digit or click again. Reuse this bounded read window.
                if (page.screen is GauntletScreenState.OPPONENT_INFO_MODAL
                        and not page.opponent_profile and not page.popup
                        and not re.search("确认|是否|取消|CONFIRM|CANCEL", screen_text(current.words))):
                    if attempt < 5:
                        continue
                    raise Halt("opponent_profile_unverified")
                if page.screen not in (GauntletScreenState.CHALLENGE_OPPONENTS, GauntletScreenState.UNKNOWN):
                    return current
                if page.popup or re.search("确认|是否|取消|CONFIRM|CANCEL", screen_text(current.words)):
                    raise Halt("unexpected_profile_prompt")
            raise Halt("opponent_inspection_not_opened")
        elif action is GauntletActionKind.CHALLENGE_OPPONENT and budget_root is not None:
            from .gauntlet_controls import challenge_ticket_target
            if (active_policy.confirmed_only and
                    decision.metadata.get("chosen_opponent", {}).get("confirmed_sandbagger") is not True):
                raise Halt("weak_defense_unverified")
            if obs.gloves_cur is None or obs.gloves_cur >= min(22,active_policy.target_gloves):
                raise Halt("challenge_progress_unverified")
            point = challenge_ticket_target(sample, obs, decision.target)
            for attempt in range(3):
                io.wait(.25)
                fresh = io.read("challenge_recheck")
                page = classify(fresh)
                reject_risk(fresh, popup=page.popup)
                expected = (obs.tickets_cur, obs.tickets_max, obs.gloves_cur)
                actual = (page.tickets_cur, page.tickets_max, page.gloves_cur)
                if page.screen is not obs.screen or any(
                        a is not None and a != e for a,e in zip(actual, expected)):
                    raise Halt("challenge_page_changed")
                if actual == expected:
                    break
            else:
                raise Halt("challenge_page_changed")
            challenge_ticket_target(fresh, page, point)
            if completion(budget_root, run_day) is not None:
                raise Halt("daily_already_complete")
            if ranked_only:
                if (io.decrease or None in (sample.blue, sample.coins)
                        or (fresh.blue, fresh.coins) != (sample.blue, sample.coins)
                        or getattr(context, "event_start_attempted", False)):
                    raise Halt("擂台余额未确认或本轮已挑战")
                # The orange challenge button spends the ticket before car selection.
                context.event_start_attempted = True
            io.tap(point, "challenge_entry_failed")
            for attempt in range(10):
                io.wait(.7)
                current = io.read("challenge_receipt")
                reject_risk(current)
                receipt = classify(current)
                if receipt.screen is GauntletScreenState.ATTACK_SQUAD:
                    if (receipt.tickets_cur == obs.tickets_cur-1 and receipt.tickets_max == obs.tickets_max):
                        if ranked_only and ((current.blue, current.coins) != (sample.blue, sample.coins) or io.decrease):
                            raise Halt("扣券后双币余额未确认")
                        io.challenge_debit = [obs.tickets_cur, receipt.tickets_cur]
                        chosen = decision.metadata.get("chosen_opponent") or {}
                        io.weak_opponent = chosen.get("confirmed_sandbagger") is True
                        io.weak_losses = 0
                        history[-1]["receipt"] = io.challenge_debit
                        return current
                elif receipt.popup:
                    break
            raise Halt("challenge_debit_unverified")
        elif action is GauntletActionKind.CONTINUE_ATTACK_SUMMARY:
            target = verified_race_target(io, sample, obs, classify, labels=("继续", "CONTINUE"))
            io.tap(target, "continue_summary_failed")
            if budget_root is not None:
                return after_series("summary_return")
            io.wait(.8)
        else:
            io.tap(decision.target, "click_failed:" + action.value)
            io.wait(.8)
        return None

    season_claimed = set()
    # Verified post-close or post-race frames may feed the next decision.
    pending = None
    review_pending = None
    control_root = active_board = start_balance = resume_proof = restored = None
    record = {}
    reviewed = False
    try:
        if hold_window is not None:
            from .gauntlet_hold import SundayWindow
            if (not isinstance(hold_window, SundayWindow) or budget_root is None
                    or active_policy.mode is not GauntletDailyMode.QUALIFIER_HOLD
                    or active_policy.allow_start_race is not True or active_policy.defense_only is not True
                    or active_policy.inspect_only or active_policy.one_race or active_policy.lineup_only
                    or active_policy.allow_submit_qualification or active_policy.snipe_submit_now
                    or active_policy.submit_improved_defense or active_policy.allow_coin_refresh
                    or active_policy.allow_ticket_fill or active_policy.daily_blue_tickets):
                raise Halt("hold_result_unverified")
            io.check()
            hold_window.remaining()
        if budget_root is not None:
            from .gauntlet_budget import Budget, game_day
            run_day = game_day()
            io.budget = Budget(budget_root)
            if (active_policy.mode in (GauntletDailyMode.SANDBAG_DAILY, GauntletDailyMode.QUALIFIER_HOLD)
                    and active_policy.allow_start_race and not (active_policy.inspect_only or active_policy.lineup_only)):
                from .gauntlet_drive_settings import review_record
                control_root = Path(budget_root).parent
                record = review_record(control_root) or {}
                review_pending, resume_proof = record.get("reason"), record.get("resume")
            if active_policy.allow_coin_refresh is True:
                fsm.memory.coin_refreshes_used_today = io.budget.used("coin")
        for step_idx in range(1, max(1, int(active_policy.max_steps)) + 1):
            io.check()
            sample = pending if pending is not None else io.read("observe")
            pending = None
            from .huawei_overlay import candidate as huawei_candidate
            if huawei_candidate(sample.frame):
                restore_huawei()
                history.append(dict(step=step_idx, action="huawei_return", reason="overlay"))
                continue
            sample = io.recheck_bo5(sample)
            obs = classify(sample)
            if hold_window is not None:
                hold_window.remaining()
                hold_window.check_resume(budget_root, obs.screen)
                if obs.screen in (GauntletScreenState.DEFENSE_RESULT_SUMMARY,
                                  GauntletScreenState.DEFENSE_OVERVIEW):
                    raise Halt("defense_only_boundary")
            if budget_root is not None and active_policy.allow_start_race and not active_policy.defense_only:
                sample, obs = recheck_profile_art(io, sample, obs, classify)
            last_screen = obs.screen.value
            if ranked_only:
                if (obs.screen is GauntletScreenState.UNKNOWN and not obs.popup
                        and not (review_pending or resume_proof or io.decrease)
                        and all(t in screen_text(sample.words) for t in ("赛事结束", "奖励已就绪", "领取", "世界系列赛"))):
                    count, reads = _ended_home_pair(io, sample, classify)
                    stop_status, stop_reason = "stop_event_ended", "right_card_ended"
                    history.append(dict(step=step_idx, action="inspect_ended_card", reason=stop_reason,
                                        screen=last_screen, starts_race=False, cards=count, reads=reads))
                    break
                if obs.popup or obs.screen not in (
                        GauntletScreenState.HOME_DUEL_CARD, GauntletScreenState.RANKED_LOBBY,
                        GauntletScreenState.CHALLENGE_OPPONENTS, GauntletScreenState.OPPONENT_INFO_MODAL,
                        GauntletScreenState.ATTACK_SQUAD):
                    raise Halt("未确认已进组擂台，保留当前进度")
                if obs.screen is GauntletScreenState.ATTACK_SQUAD and not getattr(io, "challenge_debit", None):
                    raise Halt("已有挑战进度，未接管或重开")
                if obs.screen is GauntletScreenState.OPPONENT_INFO_MODAL and fsm.memory.pending_opponent_inspect_idx is None:
                    raise Halt("对手详情未绑定本轮检查")
                if review_pending or resume_proof or io.decrease:
                    raise Halt("存在待核对的进度、操控或余额变化")
                if obs.screen is GauntletScreenState.HOME_DUEL_CARD:
                    reject_risk(sample)
                    io.wait(.25)
                    fresh = io.read("ranked_home_recheck")
                    follow = classify(fresh)
                    reject_risk(fresh, popup=follow.popup)
                    rank = _ranked_home_pair(sample, obs, fresh, follow)
                    if io.decrease:
                        raise Halt("擂台入口存在余额变化")
                    if rank == "unranked":
                        stop_status, stop_reason = "stop_unranked", "arena_not_ranked"
                        history.append(dict(step=step_idx, action="inspect_home_rank", reason=stop_reason,
                                            observation=follow.to_dict(), screen=last_screen, starts_race=False,
                                            rank=rank, reads=2))
                        break
                    sample, obs = fresh, follow
            title = screen_text(sample.words)
            if (not history and review_pending and not resume_proof and record.get("schema_version") == 1
                    and not active_policy.one_race and not active_policy.defense_only
                    and active_policy.mode is GauntletDailyMode.SANDBAG_DAILY):
                from .gauntlet_drive_resume import legacy_first_result
                resume_proof = legacy_first_result(control_root, review_pending, obs, sample.words, run_day)
            if restored is not None:
                from .gauntlet_drive_resume import verify_ready
                verify_ready(sample, obs, resume_proof)
            elif resume_proof and not active_policy.one_race:
                # A pending attack must never enter ordinary dispatch (including
                # buying, refreshing, reselecting cars or accepting a dialog).
                from .gauntlet_drive_resume import resume_series
                from .gauntlet_drive_settings import stop_message
                attack = resume_proof.get("kind") == "attack"
                if (reviewed or not callable(race_runner_hook) or io.decrease
                        or (attack and (active_policy.defense_only or active_policy.mode is not GauntletDailyMode.SANDBAG_DAILY))):
                    raise Halt(stop_message(review_pending))
                if attack and completion(budget_root, run_day) is not None:
                    stop_status, stop_reason = "stop_daily_done", "daily_already_complete"
                    break
                io.budget.daily_count()
                io.budget.refresh_count(run_day, 0)
                history.append(dict(step=step_idx, action="resume_attack_controls" if attack else "resume_qualification_controls",
                                    reason=review_pending, result_slot=resume_proof.get("index"),
                                    observation=obs.to_dict(), screen=last_screen, starts_race=False))
                pending, resume_proof, restored = resume_series(
                    io, sample, classify, control_root, review_pending, resume_proof)
                history[-1].update(changed=restored, next_slot=resume_proof["index"]+1)
                reviewed = True
                continue
            from .gauntlet_controls import winning_dialog, resume_winning_finish
            if winning_dialog(sample.words):
                if (history or budget_root is None or not active_policy.finish_at_three
                        or active_policy.mode is not GauntletDailyMode.SANDBAG_DAILY
                        or not active_policy.allow_start_race or active_policy.inspect_only
                        or active_policy.defense_only or active_policy.pause_at_three
                        or active_policy.one_race or active_policy.lineup_only):
                    raise Halt("early_finish_resume_unavailable")
                resume_winning_finish(io, sample, Path(budget_root).parent / "debug")
                history.append(dict(step=step_idx, action="resume_verified_three_wins"))
                pending = after_series("early_finish_reward")
                continue
            if obs.popup and obs.popup.kind.value == "reward_animation":
                if len(history) >= 8 and all(h["action"] == "wait_reward_animation" for h in history[-8:]):
                    raise Halt("reward_animation_timeout")
                history.append(dict(step=step_idx, action="wait_reward_animation", reason=obs.popup.reason))
                io.wait(.6)
                continue
            if (obs.popup and obs.popup.kind == CommonPopupKind.CLUB_MILESTONE
                    and active_policy.mode is GauntletDailyMode.SANDBAG_DAILY
                    and active_policy.allow_start_race and not active_policy.inspect_only):
                if history and history[-1]["action"] == "club_later":
                    raise Halt("unexpected_series_popup")
                history.append(dict(step=step_idx, action="club_later"))
                pending = defer_club(sample, obs.popup)
                continue
            if (obs.reason == "daily_rewards_display" and active_policy.mode is GauntletDailyMode.SANDBAG_DAILY
                    and active_policy.allow_start_race and not active_policy.inspect_only
                    and not active_policy.one_race and not active_policy.lineup_only
                    and not active_policy.defense_only and budget_root is not None):
                reject_risk(sample, popup=obs.popup)
                if history and history[-1]["action"] == "resume_daily_reward":
                    raise Halt("daily_reward_return_unverified")
                history.append(dict(step=step_idx, action="resume_daily_reward"))
                pending = after_series("daily_reward_return")
                continue
            if ("欢迎来到对决模式" in title and not is_checkbox_guide(obs.popup)
                    and active_policy.mode is GauntletDailyMode.SANDBAG_DAILY
                    and active_policy.allow_start_race and not active_policy.inspect_only
                    and not active_policy.one_race and not active_policy.lineup_only):
                from .gauntlet_controls import duel_welcome_close, nearby
                if CommonPopupKind.GAUNTLET_WELCOME_GUIDE in seen_guides:
                    raise Halt("guide_return_unverified")
                point = duel_welcome_close(sample)
                io.wait(.3)
                current = duel_welcome_close(io.read("welcome_recheck"))
                if "welcome" in season_claimed or not nearby(point,current):
                    raise Halt("welcome_unverified")
                season_claimed.add("welcome")
                history.append(dict(step=step_idx,action="close_welcome"))
                io.tap(current,"welcome_close_failed")
                io.wait(1)
                continue
            if (not is_checkbox_guide(obs.popup) and active_policy.mode is GauntletDailyMode.SANDBAG_DAILY
                    and active_policy.allow_start_race and not active_policy.inspect_only
                    and not active_policy.one_race and not active_policy.lineup_only
                    and ("奖励已就绪" in title or "马上领取你的奖励" in title or "你已晋升到" in title
                         or ("你获得了这些奖励" in title and "图纸" in title and "继续" in title))):
                from .gauntlet_controls import season_claim_target, nearby, reward_continue
                phase = "pack" if "你获得了这些奖励" in title else ("rank" if "马上领取你的奖励" in title else "card")
                if "你已晋升到" in title:
                    phase = "promotion"
                def claim_point(page):
                    if phase in ("pack","promotion"):
                        if phase == "promotion" and "你已晋升到" not in screen_text(page.words):
                            return None
                        return (reward_continue(page) or (None,None))[1]
                    return season_claim_target(page)
                point = claim_point(sample)
                if not point or phase in season_claimed:
                    raise Halt("season_reward_unverified")
                io.wait(.35)
                check = io.read("season_reward_check")
                current = claim_point(check)
                if not current or not nearby(point,current):
                    raise Halt("season_reward_changed")
                history.append(dict(step=step_idx,action="claim_season",phase=phase,frame=io.evidence("claim","season")))
                season_claimed.add(phase)
                io.tap(current,"season_claim_failed")
                io.wait(16 if phase == "rank" else 2)
                pending = io.read("season_claim_receipt")
                history[-1]["receipt"] = io.evidence("observe","season_return")
                continue
            if ((active_policy.lineup_only and obs.screen is not GauntletScreenState.ATTACK_SQUAD)
                    or (active_policy.one_race and not ranked_only and obs.screen is not GauntletScreenState.ATTACK_SQUAD
                        and obs.bo5_race_kind != "attack")):
                stop_status, stop_reason = "stop_dry_run_ready", "attack_breakpoint"
                break
            if active_policy.defense_only and obs.screen is GauntletScreenState.RANKED_LOBBY:
                if hold_window is not None:
                    require_clear(sample)
                io.evidence("qualified", "ranked_lobby")
                stop_status, stop_reason = "stop_daily_done", "ranked_lobby_observed"
                break
            if (active_policy.mode is not GauntletDailyMode.OBSERVE_ONLY
                    and is_checkbox_guide(obs.popup)):
                history.append({"step": step_idx, "action": "guide", "kind": obs.popup.kind.value})
                pending = acknowledge_guide(sample, obs.popup)
                continue
            # The lobby can hide progress immediately after a payout. A
            # completed reward is a veto, never a basis for a new transaction.
            if (budget_root is not None and completed_gloves is None and obs.screen in (
                    GauntletScreenState.RANKED_LOBBY, GauntletScreenState.CHALLENGE_OPPONENTS)):
                completed_gloves = completion(budget_root, run_day)
            if (completed_gloves is not None and obs.screen in (
                    GauntletScreenState.RANKED_LOBBY, GauntletScreenState.CHALLENGE_OPPONENTS)):
                reject_risk(sample, popup=obs.popup)
                stop_status = "stop_daily_done"
                stop_reason = f"daily_gloves_target_reached:{completed_gloves}/22"
                history.append(dict(step=step_idx, action=stop_status, reason=stop_reason))
                break
            # A settled series or an earlier failure can be reviewed on a free menu.
            if (review_pending and not reviewed and not active_policy.one_race
                    and (not active_policy.defense_only or obs.screen is GauntletScreenState.HOME_DUEL_CARD)
                    and obs.screen in (GauntletScreenState.HOME_DUEL_CARD,
                    GauntletScreenState.RANKED_LOBBY, GauntletScreenState.CHALLENGE_OPPONENTS)
                    and (obs.gloves_cur is None or obs.gloves_cur < 22)):
                from .gauntlet_drive_settings import review_controls
                if completion(budget_root, run_day) is not None:
                    stop_status, stop_reason = "stop_daily_done", "daily_already_complete"
                    break
                io.budget.daily_count()
                io.budget.refresh_count(run_day, obs.gloves_cur or 0)
                pending, changed = review_controls(io, sample, obs, classify, Path(budget_root).parent)
                history.append(dict(step=step_idx, action="review_touch_controls",
                                    reason=review_pending, changed=changed))
                review_pending = None
                reviewed = True
                continue
            if ((io.drive_blocked or io.nitro_unresponsive >= 2 or review_pending) and obs.screen in (
                    GauntletScreenState.RANKED_LOBBY, GauntletScreenState.CHALLENGE_OPPONENTS)
                    and (obs.gloves_cur is None or obs.gloves_cur < 22)):
                reject_risk(sample, popup=obs.popup)
                from .gauntlet_drive_settings import stop_message
                raise Halt(stop_message(io.drive_blocked or review_pending))
            if (owned_count is not None and owned_count < 5 and active_policy.allow_start_race
                    and not active_policy.inspect_only and not active_policy.defense_only and obs.screen in (
                        GauntletScreenState.RANKED_LOBBY, GauntletScreenState.CHALLENGE_OPPONENTS,
                        GauntletScreenState.REVENGE_LOG) and (obs.gloves_cur or 0) < 22):
                raise Halt("擂台进攻需要至少五辆已确认车辆，请先配置本账号车库。未刷新或扣票")
            if (active_policy.finish_at_three and active_policy.allow_start_race
                    and not fsm.memory.bo5_races_seen and fsm.memory.expected_result_slot is None
                    and obs.screen is GauntletScreenState.BO5_RACE_RESULT
                    and obs.bo5_race_kind == "attack" and obs.bo5_race_won is True
                    and obs.bo5_race_index in (2, 3)):
                from .gauntlet_bo5 import winning_prefix
                index = obs.bo5_race_index
                if winning_prefix(sample.frame, index):
                    require_clear(sample, allow_close_x=False)
                    io.wait(.3)
                    fresh = io.read("winning_prefix")
                    require_clear(fresh, allow_close_x=False)
                    page = classify(fresh)
                    if (page.screen != obs.screen or page.bo5_race_index != index
                            or page.bo5_race_kind != "attack" or page.bo5_race_won is not True
                            or not winning_prefix(fresh.frame, index)):
                        raise Halt("bo5_prefix_changed")
                    fsm.memory.bo5_races_seen.update(range(1, index))
                    fsm.memory.bo5_wins_observed = index-1
                    sample, obs = fresh, page
            if (budget_root is not None and active_policy.allow_start_race and not active_policy.inspect_only
                    and active_policy.mode is GauntletDailyMode.SANDBAG_DAILY
                    and obs.screen is GauntletScreenState.RANKED_LOBBY and obs.tickets_cur == 0
                    and obs.gloves_cur is None and active_policy.daily_blue_tickets):
                from .gauntlet_progress import expand_for_ticket, folded_progress
                # The duplicate-blueprint notice briefly covers the lobby.
                # Do not expand or quote until the ordinary lobby is stable.
                if not folded_progress(sample) and any(
                        key in title for key in ("多余的卡牌", "满级车辆的额外图纸")):
                    reject_risk(sample, popup=obs.popup)
                    if len(history)>=4 and all(h["action"]=="wait_blueprint_notice" for h in history[-4:]):
                        raise Halt("blueprint_notice_timeout")
                    history.append(dict(step=step_idx, action="wait_blueprint_notice"))
                    io.wait(.6)
                    continue
                pending = expand_for_ticket(io, sample, classify)
                history.append(dict(step=step_idx, action="expand_daily_progress"))
                continue
            if (budget_root is not None and obs.screen in (GauntletScreenState.RANKED_LOBBY,
                    GauntletScreenState.CHALLENGE_OPPONENTS) and obs.gloves_cur is not None
                    and obs.gloves_cur >= 22 and active_policy.allow_start_race):
                reject_risk(sample, popup=obs.popup)
                io.wait(.3)
                check = io.read("completed_progress_verify")
                other = classify(check)
                reject_risk(check, popup=other.popup)
                if other.screen != obs.screen or other.gloves_cur != obs.gloves_cur:
                    raise Halt("daily_progress_changed")
                completed_gloves = completion(budget_root, run_day, obs.gloves_cur)
                stop_status, stop_reason = "stop_daily_done", f"daily_gloves_target_reached:{completed_gloves}/22"
                history.append(dict(step=step_idx, action=stop_status, reason=stop_reason))
                break
            if (budget_root is not None and active_policy.refresh_per_attack and active_policy.allow_coin_refresh
                    and obs.screen is GauntletScreenState.CHALLENGE_OPPONENTS
                    and obs.gloves_cur is not None and obs.gloves_cur < 22):
                fsm.memory.refresh_day = run_day
                fsm.memory.attack_refreshes = io.budget.refresh_count(run_day, obs.gloves_cur)
            if (obs.screen == GauntletScreenState.ATTACK_SQUAD and obs.attack_snapshot
                    and list(obs.attack_snapshot.get("slot_outcomes", ())).count("win") == 3
                    and obs.attack_snapshot.get("complete") and budget_root is not None
                    and not review_pending and not restored and active_policy.finish_at_three
                    and active_policy.mode is GauntletDailyMode.SANDBAG_DAILY
                    and active_policy.allow_start_race and not active_policy.pause_at_three
                    and not (active_policy.inspect_only or active_policy.one_race
                             or active_policy.lineup_only or active_policy.defense_only)
                    and all(r["action"] == "reread_bounded" for r in history)):
                from .gauntlet_controls import finish_three, interrupted_win
                require_clear(sample, allow_close_x=False)
                index, board = interrupted_win(Path(budget_root).parent / "debug", run_day, sample, obs)
                history.append(dict(step=step_idx, action="resume_verified_three_wins"))
                finish_three(io, sample, classify, index, interrupted_board=board)
                pending = after_series("early_finish_reward")
                fsm.memory.reset_bo5_progress()
                fsm.memory.reset_opponent_scan()
                continue
            decision = fsm.decide(obs, frame=sample.frame, bgr=True)
            io.check()
            needs_controls = (decision.action in (GauntletActionKind.START_ATTACK_RACE,
                                               GauntletActionKind.START_QUALIFICATION_RACES,
                                               GauntletActionKind.ADVANCE_BO5_NEXT_RACE,
                                               GauntletActionKind.PLAN_AND_SELECT_ATTACK_LINEUP,
                                               GauntletActionKind.TRIGGER_REVENGE,
                                               GauntletActionKind.CHALLENGE_OPPONENT,
                                               GauntletActionKind.REFRESH_OPPONENTS))
            if restored is not None:
                slot = resume_proof["index"]+1
                plan = decision.metadata.get("strategies") or []
                if resume_proof["kind"] == "qualification":
                    if decision.action is not GauntletActionKind.START_QUALIFICATION_RACES:
                        raise Halt("操控复核未确认资格赛下一场")
                    fsm.memory.expected_result_slot = slot
                    fsm.memory.bo5_races_seen.update(range(1, slot))
                    decision = replace(decision, metadata=dict(decision.metadata, race_slot=slot))
                elif (decision.action is not GauntletActionKind.START_ATTACK_RACE
                        or decision.metadata.get("race_slot") != slot or len(plan) != 5
                        or not plan[slot-1].get("strategy_found")
                        or plan[slot-1].get("track") != resume_proof["board"]["tracks"][slot-1]):
                    raise Halt("操控复核未确认原轮下一场及对应赛道策略")
            elif needs_controls and (io.drive_blocked or io.nitro_unresponsive >= 2 or review_pending):
                # Without a complete receipt and original board, never guess the next slot.
                reject_risk(sample, popup=obs.popup)
                from .gauntlet_drive_settings import stop_message
                decision = GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                                stop_message(io.drive_blocked or review_pending),
                                                obs.screen, terminal=True)
            from .screen_risk import risk_record
            history.append({"step": step_idx, "observation": obs.to_dict(), **decision.to_dict(),
                            "risk": risk_record(sample.words, decision.action.value, decision.target)})
            if budget_root is not None and obs.screen in (
                    GauntletScreenState.RANKED_LOBBY, GauntletScreenState.CHALLENGE_OPPONENTS,
                    GauntletScreenState.OPPONENT_INFO_MODAL, GauntletScreenState.ATTACK_SQUAD,
                    GauntletScreenState.QUALIFICATION_RESULTS, GauntletScreenState.ATTACK_RESULT_SUMMARY):
                history[-1]["frame"] = io.evidence("observed", obs.screen.value)
            if decision.action not in (GauntletActionKind.STOP_SAFETY_BLOCKED,
                                       GauntletActionKind.STOP_HANDOFF_CRITICAL):
                reject_risk(sample, popup=obs.popup)
            if ranked_only:
                ranked_attack_boundary(obs, decision, live=active_policy.allow_start_race,
                                       debit=getattr(io, "challenge_debit", None), owned_count=owned_count)
            if active_policy.inspect_only and not ranked_only and decision.action not in (
                    GauntletActionKind.OPEN_CHALLENGE_OPPONENTS, GauntletActionKind.INSPECT_OPPONENT_INFO,
                    GauntletActionKind.CLOSE_OPPONENT_INFO, GauntletActionKind.REREAD_BOUNDED) and not decision.terminal:
                stop_status, stop_reason = "stop_dry_run_ready", "inspection_boundary"
                break
            if active_policy.defense_only and (obs.screen in (
                    GauntletScreenState.CHALLENGE_OPPONENTS, GauntletScreenState.ATTACK_SQUAD,
                    GauntletScreenState.ATTACK_RESULT_SUMMARY, GauntletScreenState.REVENGE_LOG,
                    GauntletScreenState.OPPONENT_INFO_MODAL) or obs.bo5_race_kind == "attack"):
                raise Halt("defense_only_boundary")
            if hold_window is not None and decision.action is GauntletActionKind.STOP_HOLD_QUALIFIED:
                from .gauntlet_hold import hold_and_submit
                joined = hold_and_submit(io, sample, classify, hold_window, budget_root, history[-1])
                last_screen = joined.screen.value
                stop_status, stop_reason = "stop_daily_done", "ranked_lobby_observed"
                break
            if budget_root is not None and obs.screen in (
                    GauntletScreenState.RANKED_LOBBY, GauntletScreenState.CHALLENGE_OPPONENTS):
                from .gauntlet_budget import season_buffer
                if season_buffer():
                    stop_status, stop_reason = "stop_daily_done", "season_end_buffer"
                    break
                if (obs.tickets_cur == 0 and obs.gloves_cur is None
                        and (active_policy.daily_blue_tickets or active_policy.allow_ticket_fill)):
                    raise Halt("zero_tickets_progress_unverified")
                if (active_policy.daily_blue_tickets is True and active_policy.allow_start_race is True
                        and active_policy.mode is GauntletDailyMode.SANDBAG_DAILY
                        and not active_policy.inspect_only and not active_policy.defense_only
                        and obs.screen is GauntletScreenState.RANKED_LOBBY
                        and obs.tickets_max == 5 and obs.tickets_cur is not None
                        and obs.gloves_max == 22 and obs.gloves_cur is not None
                        and 0 <= obs.gloves_cur < min(active_policy.target_gloves,22)
                        and obs.tickets_cur == 0 and io.budget.daily_count() < 5
                        and (not decision.terminal or decision.action is GauntletActionKind.STOP_NO_TICKETS)):
                    from .gauntlet_tickets import fill_daily
                    history[-1].update(action="buy_left_blue_only", reason="daily_zero_ticket_authorized")
                    pending = fill_daily(io, sample, classify)
                    history[-1]["receipt"] = io.budget.daily_count()
                    continue
            if (decision.action is GauntletActionKind.STOP_NO_TICKETS
                    and obs.gloves_max == 22 and obs.gloves_cur is not None
                    and 0 <= obs.gloves_cur < min(active_policy.target_gloves,22)
                    and active_policy.allow_ticket_fill is True and active_policy.allow_start_race is True
                    and active_policy.mode is GauntletDailyMode.SANDBAG_DAILY and budget_root is not None
                    and not io.budget.used("ticket")):
                from .gauntlet_tickets import fill_once
                history[-1]["action"] = "ticket_fill"
                pending = fill_once(io, sample, obs, classify)
                history[-1]["receipt"] = "ticket_verified"
                continue
            if decision.terminal:
                stop_status, stop_reason = decision.action.value, decision.reason
                break
            if re.search("确认|确定|是否|取消|CONFIRM|CANCEL|AREYOUSURE", screen_text(sample.words)):
                raise Halt("unexpected_confirmation")
            pending = execute(sample, obs, decision)
            io.check()
            if active_policy.lineup_only and decision.action is GauntletActionKind.PLAN_AND_SELECT_ATTACK_LINEUP:
                stop_status, stop_reason = "stop_dry_run_ready", "lineup_verified"
                break
            if (active_policy.one_race and decision.action in (
                    GauntletActionKind.ADVANCE_BO5_NEXT_RACE, GauntletActionKind.START_ATTACK_RACE)):
                stop_status, stop_reason = "stop_dry_run_ready", "race_breakpoint"
                break
    except Halt as exc:
        stop_status, stop_reason = exc.status, exc.reason
    except Exception as exc:
        # Never continue after a failed capture, recognizer, controller or hook.
        stop_status, stop_reason = "stop_runtime_error", f"{io.stage}:{type(exc).__name__}"

    if stopping(context):
        stop_status, stop_reason = "stopped", "tasker_stopping"
    if stop_status not in {"stopped", "stop_daily_done", "stop_no_tickets", "stop_saved_tickets",
                           "stop_hold_qualified", "stop_dry_run_ready"}:
        guard = io.evidence(stop_status, stop_reason)
    return GauntletDailyRunSummary(
        status=stop_status, stop_reason=stop_reason, mode=active_policy.mode.value,
        steps=len(history), last_screen=last_screen, selected_zone=fsm.memory.selected_zone,
        claimed_chest_tiers=sorted(fsm.memory.claimed_chest_tiers),
        coin_refreshes_used=fsm.memory.coin_refreshes_used_today,
        blue_token_refresh_blocked=fsm.memory.blue_token_refresh_blocked,
        blue_tokens_baseline=io.baseline, blue_tokens_latest=io.latest,
        blue_token_readings=io.readings, guard=guard, history=history,
    )
