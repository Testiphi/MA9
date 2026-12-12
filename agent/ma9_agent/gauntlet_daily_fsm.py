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
       - ``0/5`` tickets or ``>= 22`` stable gloves immediately stops cleanly
         without ever purchasing tickets.
       - Transient glove popups (``+2/+3/+5``) are ignored in favour of the
         stable ``n/22`` counter.
       - Blue-token refresh interception is sticky for the current day.
       - ``allow_start_race`` and ``allow_submit_qualification`` default to
         explicit opt-in so dry-run / observation sessions never start a race.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import re
import time
import unicodedata
from typing import Any, Callable, Iterable, Mapping

import numpy as np

from .common_popups import (
    PopupActionKind,
    PopupCategory,
    PopupDetection,
    classify_common_popup,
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
from .gauntlet_controls import (
    claim_chest, close_verified_modal, credible, refresh_opponents, verified_race_target,
)
from .gauntlet_guard import DailyGuard, Halt, merged as screen_text, reject_risk, require_clear
from .mp_control import stopping
from .race_strategy_schema import DEFAULT_ALLOWED_LIVE_STATUSES, RaceStrategyCatalog
from .selection_runtime import frame_of, ocr_roi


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
    "qual_restart_zero_btn": (970, 665),
    "qual_restart_confirm_btn": (635, 558),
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
    allow_coin_refresh: bool = False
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

    def __post_init__(self):
        # A string mode must not silently bypass the identity-based dry-run gate.
        object.__setattr__(self, "mode", GauntletDailyMode(self.mode))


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "ranks": list(self.ranks),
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
    inspected_opponents: dict[int, OpponentProfile] = field(default_factory=dict)
    pending_opponent_inspect_idx: int | None = None
    claimed_chest_tiers: set[int] = field(default_factory=set)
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
            return cur, maximum
    return None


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


def choose_best_opponent(
    opponents: Iterable[OpponentProfile],
    *,
    prefer_sandbagger: bool = True,
) -> OpponentProfile | None:
    """Pick the best opponent: highest-glove sandbagger first, else lowest total rank."""
    opp_list = list(opponents)
    if not opp_list:
        return None
    if prefer_sandbagger:
        sandbaggers = [o for o in opp_list if o.is_sandbagger]
        if sandbaggers:
            sandbaggers.sort(key=lambda o: (-o.glove_reward, o.total_rank, o.index))
            return sandbaggers[0]
    valid = [o for o in opp_list if len(o.ranks) > 0 and o.total_rank > 0]
    if valid:
        valid.sort(key=lambda o: (o.total_rank, -o.glove_reward, o.index))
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


_BO5_BANNER = re.compile(
    r"(?:比赛|\bRACE)\s*#?\s*(\d*)\s*(获胜|胜利|失利|失败|已完成|WON|VICTORY|LOST|DEFEAT|COMPLETED)"
)


def _parse_bo5_race_banner(words) -> tuple[int | None, bool | None, str | None]:
    """A result must identify one race and one outcome. A button is not a result."""
    def matches(rows):
        return set(_BO5_BANNER.findall(_norm_upper(" ".join(str(r.get("text", "")) for r in rows))))

    all_reads = matches(words)
    if len(all_reads) == 1 and matches(r for r in words if credible(r)) == all_reads:
        number, outcome = all_reads.pop()
        if number in {"1", "2", "3", "4", "5"}:
            if outcome in ("已完成", "COMPLETED"):
                return int(number), None, "qualification"
            return int(number), outcome in ("获胜", "胜利", "WON", "VICTORY"), "attack"
    return None, None, None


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
) -> GauntletObservation:
    """Classify any Gauntlet screen by fusing MA9's calibrated evidence layers.

    Priority order:
      1. Common popups & hard currency spending guard (``classify_common_popup``)
      2. Home Duel card & zone gate (``duel_home_zone.observe_home_zone``)
      3. Calibrated 5-map layout parser (``mea_map_layout.parse_ma9_gauntlet_screen``)
      4. Dedicated CN/EN screen recognizers for intro, lobby, revenge log,
         opponents list, opponent info modal, BO5 single-race result, and restart modal.
    """
    reliable = [
        row for row in (ocr_words or ())
        if isinstance(row, dict)
        and str(row.get("text", "")).strip()
        and float(row.get("confidence", 1.0)) >= min_confidence
    ]
    observed_tuple = tuple(str(r["text"]).strip() for r in reliable)
    merged = _norm_upper(" ".join(observed_tuple))
    zone = _extract_zone_label(merged)

    # 1. Popup & spending guard preemption (suppress generic close-X on known Gauntlet modals
    #    like Opponent Info where pink close-X is part of the expected screen).
    is_opp_info_modal = ("对手信息" in merged or "OPPONENT INFO" in merged) and not ("挑战获胜" in merged or "挑战失利" in merged)
    popup = classify_common_popup(
        reliable,
        frame=frame,
        bgr=bgr,
        min_confidence=min_confidence,
        allow_generic_close_x=not is_opp_info_modal,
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

    # 2. Home Duel card gate (MA9 calibrated pixel + OCR evidence; 3-card & 4-card weekend layouts)
    if frame is not None and isinstance(frame, np.ndarray) and frame.shape == (720, 1280, 3):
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

    # Extract common top/bottom counters early so every screen carries them
    tickets = parse_ticket_fraction(reliable)
    t_cur, t_max = tickets if tickets is not None else (None, None)
    gloves = parse_stable_gloves(reliable)
    g_cur, g_max = gloves if gloves is not None else (None, None)

    # 3. Opponent info modal (read 5 car ratings cleanly before falling through)
    if is_opp_info_modal:
        opp = parse_opponent_ranks(reliable)
        return GauntletObservation(
            screen=GauntletScreenState.OPPONENT_INFO_MODAL,
            reason="opponent_info_modal_observed",
            evidence_sources=("ocr_opponent_info",),
            selected_zone=zone,
            tickets_cur=t_cur,
            tickets_max=t_max,
            gloves_cur=g_cur,
            gloves_max=g_max,
            opponent_profile=opp,
            observed_text=observed_tuple,
        )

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
            ready = ("开始" in merged or "PLAY" in merged) and "为该赛道选择车辆" not in merged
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
            ready = ("开始" in merged or "PLAY" in merged) and "为该赛道选择车辆" not in merged and "选择车辆" not in merged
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

    # 6b. BO5 single-race result screen ("比赛#3 获胜" + "下一场比赛" / "返回大厅")
    race_idx, race_won, race_kind = _parse_bo5_race_banner(ocr_words or ())
    if (
        _BO5_BANNER.search(merged)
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
        ready = ("开始" in merged or "PLAY" in merged) and "为该赛道选择车辆" not in merged and "选择车辆" not in merged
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
        ready = ("开始" in merged or "PLAY" in merged) and "为该赛道选择车辆" not in merged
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

    # 6j. Challenge 3-opponents selection screen (has refresh button and/or n/22 gloves + 挑战)
    refresh_words = [
        str(r["text"]).strip()
        for r in reliable
        if _in_roi(r, GAUNTLET_REFRESH_ROIS_720P["refresh_btn"])
        or any(k in _norm_upper(r.get("text")) for k in ("刷新", "REFRESH", "免费刷新"))
    ]
    refresh_text = " ".join(refresh_words).strip() or None
    if (
        ("挑战" in merged or "CHALLENGE" in merged or "OPPONENTS" in merged)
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
            any_doc = doc or self.strategy_catalog.get(city, small, allowed_statuses=None, allow_leaf_fallback=False)
            resolved.append({
                "slot": idx,
                "track": f"{city}/{small}",
                "strategy_found": doc is not None,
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
                target=obs.home_duel_target or GAUNTLET_COORDS_720P["home_duel_card"],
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
                target=GAUNTLET_COORDS_720P["intro_qualification_btn"],
            )

        # 6. Zero-progress failed qualification -> restart
        if obs.screen is GauntletScreenState.QUALIFICATION_FAILED_ZERO:
            if self.policy.allow_start_race is not True:
                return GauntletStepDecision(GauntletActionKind.STOP_DRY_RUN_READY,
                                            "restart_blocked_by_policy", obs.screen, terminal=True)
            return GauntletStepDecision(
                action=GauntletActionKind.RESTART_ZERO_QUALIFICATION,
                reason="restart_zero_progress_qualification",
                screen=obs.screen,
                target=GAUNTLET_COORDS_720P["qual_restart_zero_btn"],
            )

        if obs.screen is GauntletScreenState.QUALIFICATION_RESTART_CONFIRM:
            if self.policy.allow_start_race is not True:
                return GauntletStepDecision(GauntletActionKind.STOP_DRY_RUN_READY,
                                            "restart_blocked_by_policy", obs.screen, terminal=True)
            return GauntletStepDecision(
                action=GauntletActionKind.CONFIRM_RESTART_QUALIFICATION,
                reason="confirm_restart_qualification_dialog",
                screen=obs.screen,
                target=GAUNTLET_COORDS_720P["qual_restart_confirm_btn"],
            )

        # 7. Qualification 5-car setup
        if obs.screen is GauntletScreenState.QUALIFICATION_SETUP:
            if not obs.ready_to_start:
                return GauntletStepDecision(
                    action=GauntletActionKind.SETUP_DEFENSE_LINEUP,
                    reason="qualification_defense_cars_incomplete",
                    screen=obs.screen,
                )
            if not self.policy.allow_start_race:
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
                target=GAUNTLET_COORDS_720P["qual_play_btn"],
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
                        target=GAUNTLET_COORDS_720P["qual_finish_btn"],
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
                target=GAUNTLET_COORDS_720P["qual_finish_btn"],
            )

        # 9. Defense overview / defense result summary
        if obs.screen is GauntletScreenState.DEFENSE_OVERVIEW:
            return GauntletStepDecision(
                action=GauntletActionKind.CLOSE_SUBSCREEN_BACK,
                reason="leave_defense_overview_to_lobby",
                screen=obs.screen,
                target=GAUNTLET_COORDS_720P["back_top_left"],
            )

        if obs.screen is GauntletScreenState.DEFENSE_RESULT_SUMMARY:
            if self.policy.submit_improved_defense:
                return GauntletStepDecision(
                    action=GauntletActionKind.SUBMIT_DEFENSE_TIME,
                    reason="submit_improved_defense_time",
                    screen=obs.screen,
                    target=GAUNTLET_COORDS_720P["defense_submit_time"],
                )
            return GauntletStepDecision(
                action=GauntletActionKind.KEEP_HOME_DEFENSE_TIME,
                reason="keep_home_defense_time_default",
                screen=obs.screen,
                target=GAUNTLET_COORDS_720P["defense_keep_home_time"],
            )

        # 10. Ranked Lobby (check chests, gloves target, 0 tickets, revenge log, or open challenge)
        if obs.screen is GauntletScreenState.RANKED_LOBBY:
            claimable = compute_claimable_chest_tiers(obs.gloves_cur, self.memory.claimed_chest_tiers)
            if claimable:
                tier = claimable[0]
                tier_idx = GAUNTLET_CHEST_THRESHOLDS.index(tier)
                return GauntletStepDecision(
                    action=GauntletActionKind.CLAIM_DAILY_CHEST,
                    reason=f"claim_lobby_chest_tier_{tier}",
                    screen=obs.screen,
                    target=GAUNTLET_LOBBY_CHESTS_720P[tier_idx],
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
                    target=GAUNTLET_COORDS_720P["lobby_log_btn"],
                )
            self.memory.reset_opponent_scan()
            return GauntletStepDecision(
                action=GauntletActionKind.OPEN_CHALLENGE_OPPONENTS,
                reason="enter_challenge_opponents_from_lobby",
                screen=obs.screen,
                target=GAUNTLET_COORDS_720P["lobby_challenge_btn"],
            )

        # 11. Revenge Battle Log
        if obs.screen is GauntletScreenState.REVENGE_LOG:
            if obs.revenge_target is not None:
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
                target=GAUNTLET_COORDS_720P["back_top_left"],
            )

        # 12. Opponent Info Modal -> record profile and close
        if obs.screen is GauntletScreenState.OPPONENT_INFO_MODAL:
            idx = self.memory.pending_opponent_inspect_idx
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
                is_sandbagger=(len(prof.ranks) >= 3 and prof.avg_rank <= float(self.policy.sandbagger_avg_rank_max)),
                glove_reward=reward,
                raw_text=prof.raw_text,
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
            if claimable:
                tier = claimable[0]
                tier_idx = GAUNTLET_CHEST_THRESHOLDS.index(tier)
                return GauntletStepDecision(
                    action=GauntletActionKind.CLAIM_DAILY_CHEST,
                    reason=f"claim_challenge_chest_tier_{tier}",
                    screen=obs.screen,
                    target=GAUNTLET_CHALLENGE_CHESTS_720P[tier_idx],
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

            # Inspect all 3 opponents sequentially before deciding refresh vs challenge
            for oi in range(3):
                if oi not in self.memory.inspected_opponents:
                    self.memory.pending_opponent_inspect_idx = oi
                    return GauntletStepDecision(
                        action=GauntletActionKind.INSPECT_OPPONENT_INFO,
                        reason=f"inspect_opponent_{oi}_info",
                        screen=obs.screen,
                        target=GAUNTLET_OPP_INFO_PTS_720P[oi],
                        metadata={"opponent_index": oi},
                    )

            opps = [self.memory.inspected_opponents[i] for i in range(3)]
            has_sb = any(o.is_sandbagger for o in opps)
            if not has_sb and self.policy.prefer_sandbagger and not self.memory.blue_token_refresh_blocked:
                verdict = inspect_gauntlet_refresh_button(
                    obs.refresh_button_text,
                    frame=frame,
                    allow_coin_refresh=self.policy.allow_coin_refresh,
                    max_coin_cost=self.policy.max_coin_refresh_cost,
                    used_coin_refreshes_today=self.memory.coin_refreshes_used_today,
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
                        target=GAUNTLET_COORDS_720P["opp_refresh_btn"],
                        currency_verdict=verdict,
                    )

            # The orange opponent button itself costs one ticket.
            if self.policy.allow_start_race is not True:
                return GauntletStepDecision(GauntletActionKind.STOP_DRY_RUN_READY,
                                            "opponent_challenge_blocked_by_policy", obs.screen, terminal=True)
            if obs.tickets_cur is None or self.memory.blue_token_refresh_blocked:
                return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                            "opponent_or_tickets_unverified", obs.screen, terminal=True)
            best = choose_best_opponent(opps, prefer_sandbagger=self.policy.prefer_sandbagger)
            assert best is not None
            self.memory.reset_bo5_progress()
            self.memory.revenge_checked_this_round = False
            return GauntletStepDecision(
                action=GauntletActionKind.CHALLENGE_OPPONENT,
                reason=f"challenge_opponent_{best.index}_sum_{best.total_rank}_sb_{best.is_sandbagger}",
                screen=obs.screen,
                target=GAUNTLET_OPP_CHALLENGE_BTNS_720P[best.index],
                metadata={
                    "chosen_opponent": best.to_dict(),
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
                        target=GAUNTLET_COORDS_720P["attack_finish_top_right"],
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

            if not obs.ready_to_start:
                return GauntletStepDecision(
                    action=GauntletActionKind.PLAN_AND_SELECT_ATTACK_LINEUP,
                    reason="attack_squad_cars_not_selected",
                    screen=obs.screen,
                    metadata={"attack_advice": attack_advice, "strategies": strategies},
                )

            if not self.policy.allow_start_race:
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
                target=GAUNTLET_COORDS_720P["attack_play_btn"],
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
            if index == 5 or not any(_norm_upper(t) in ("下一场比赛", "NEXT RACE") for t in obs.observed_text):
                return GauntletStepDecision(GauntletActionKind.STOP_SAFETY_BLOCKED,
                                            "bo5_no_verified_next_race", obs.screen, terminal=True)
            mem.series_kind = kind
            mem.bo5_races_seen.add(index)
            mem.bo5_wins_observed += int(obs.bo5_race_won is True)
            mem.expected_result_slot = index + 1
            control_idle = self.policy.control_score_after_3_wins and mem.bo5_wins_observed >= 3
            return GauntletStepDecision(
                action=GauntletActionKind.ADVANCE_BO5_NEXT_RACE,
                reason=f"advance_bo5_wins_{mem.bo5_wins_observed}_control_idle_{control_idle}",
                screen=obs.screen,
                target=GAUNTLET_COORDS_720P["bo5_next_race_btn"],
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
            self.memory.reset_bo5_progress()
            self.memory.reset_opponent_scan()
            return GauntletStepDecision(
                action=GauntletActionKind.CONTINUE_ATTACK_SUMMARY,
                reason=f"continue_after_attack_summary_won_{obs.attack_summary_won}",
                screen=obs.screen,
                target=GAUNTLET_COORDS_720P["attack_result_continue_btn"],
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
    race_runner_hook: Callable[[Any, GauntletStepDecision], bool] | None = None,
    evidence_dir: Path | None = Path("debug/gauntlet-guards"),
) -> GauntletDailyRunSummary:
    """Bounded Gauntlet run. Each input and each receipt belongs to this session."""
    active_policy = policy or GauntletDailyPolicy()
    fsm = GauntletDailyStateMachine(active_policy, strategy_catalog=strategy_catalog)
    io = DailyGuard(context, capture_fn, ocr_fn, sleep, evidence_dir)
    history: list[dict[str, Any]] = []
    last_screen = GauntletScreenState.UNKNOWN.value
    stop_status, stop_reason = "max_steps", "max_steps_reached"
    guard = None

    def classify(sample):
        io.check()
        obs = observe_gauntlet_screen(sample.words, frame=sample.frame,
                                      strategy_data=strategy_data, bgr=True)
        io.check()
        return obs

    def execute(sample, obs, decision):
        action = decision.action
        io.stage = action.value
        io.check()
        if action in (GauntletActionKind.DISMISS_POPUP, GauntletActionKind.CLOSE_OPPONENT_INFO):
            return close_verified_modal(io, sample, obs, classify)
        if action is GauntletActionKind.REREAD_BOUNDED:
            io.wait(.5)
        elif action in (GauntletActionKind.SETUP_DEFENSE_LINEUP,
                        GauntletActionKind.PLAN_AND_SELECT_ATTACK_LINEUP):
            attack = action is GauntletActionKind.PLAN_AND_SELECT_ATTACK_LINEUP
            hook = attack_lineup_hook if attack else defense_setup_hook
            name = "attack_lineup" if attack else "defense_setup"
            if not callable(hook):
                raise Halt(name + "_hook_not_bound", "stop_hook_required")
            io.check()
            assigned = hook(context, obs, decision) if attack else hook(context, obs)
            io.check()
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
            target = verified_race_target(io, sample, obs, classify, labels=labels)
            io.tap(target, "race_click_failed:" + action.value)
            io.wait(1.0)
            io.stage = "race_runner"
            if io.invoke(race_runner_hook, decision) is not True:
                raise Halt("race_finish_unverified", "stop_hook_failed")
            # Even a successful custom runner cannot authorise the next input.
            receipt = io.read("bo5_return")
            require_clear(receipt)
            returned = classify(receipt)
            verify_bo5_result(returned, decision)
            history[-1]["receipt"] = returned.screen.value
            return receipt
        elif action is GauntletActionKind.CONTINUE_ATTACK_SUMMARY:
            target = verified_race_target(io, sample, obs, classify, labels=("继续", "CONTINUE"))
            io.tap(target, "continue_summary_failed")
            io.wait(.8)
        else:
            io.tap(decision.target, "click_failed:" + action.value)
            io.wait(.8)
        return None

    # Verified post-close or post-race frames may feed the next decision.
    pending = None
    try:
        for step_idx in range(1, max(1, int(active_policy.max_steps)) + 1):
            io.check()
            sample = pending if pending is not None else io.read("observe")
            pending = None
            obs = classify(sample)
            last_screen = obs.screen.value
            decision = fsm.decide(obs, frame=sample.frame, bgr=True)
            io.check()
            history.append({"step": step_idx, **decision.to_dict()})
            if decision.action not in (GauntletActionKind.STOP_SAFETY_BLOCKED,
                                       GauntletActionKind.STOP_HANDOFF_CRITICAL):
                reject_risk(sample, popup=obs.popup)
            if decision.terminal:
                stop_status, stop_reason = decision.action.value, decision.reason
                break
            if (obs.screen is not GauntletScreenState.QUALIFICATION_RESTART_CONFIRM
                    and re.search("确认|是否|取消|CONFIRM|CANCEL", screen_text(sample.words))):
                raise Halt("unexpected_confirmation")
            pending = execute(sample, obs, decision)
            io.check()
    except Halt as exc:
        stop_status, stop_reason = exc.status, exc.reason
    except Exception as exc:
        # Never continue after a failed capture, recognizer, controller or hook.
        stop_status, stop_reason = "stop_runtime_error", f"{io.stage}:{type(exc).__name__}"

    if stopping(context):
        stop_status, stop_reason = "stopped", "tasker_stopping"
    if stop_status not in {"stopped", "stop_daily_done", "stop_no_tickets",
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
