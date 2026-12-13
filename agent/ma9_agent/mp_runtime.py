"""All-9-league Multiplayer status reader, visual card scanner, and smart car selector.

Complements MA9's existing ``vehicle_screen`` / ``selection_runtime`` modules to
enable repeatable Multiplayer runs across all 9 leagues (青铜..传奇, including
Emerald / 翡翠) with:
  1. Bilingual CN/EN league & intro status reading (league name + rating
     thresholds + rank position + milestone score).
  2. Sub-millisecond pixel car-card scanner (complete & right-edge clickable
     cards, lime-green fuel pill status, gold-maxed background, free-try event
     border, star count, vertical league divider detection).
  3. Detail-screen safety verification: PLAY button pixel + OCR check, hard
     Star-Up / Unlock / Blueprint-Buy / Blue-Token-Refill block, and automatic
     TouchDrive ON verification/toggling.
  4. Zero-inertia swipe + right-end high-rank anchoring (via next league tab)
     + 0-swipe fast reuse + graceful lower-league fallback.
"""

from __future__ import annotations

from .ma9_log import log as event_log

from dataclasses import dataclass, field
import csv
import json
from pathlib import Path
import re
import time
import unicodedata
from typing import Any, Callable, Iterable, Mapping, Sequence

import cv2
import numpy as np

from .common_popups import (
    PASS_UNLOCK_CHECK, CommonPopupKind, PopupActionKind, classify_common_popup,
    DAILY_AD_CHECK, close_verified_daily_ad, close_verified_pass_unlock, close_verified_refill, confirm_popup,
    dismiss_common_popups, find_modal_pink_close_x,
    is_modal_top_bar_dimmed, is_in_race_pause_menu_visual,
)
from .currency_guard import has_blue_token_pixels
from .models import League, Rect
from .mp_control import cancellable_sleep, click as _tap, stopping as _is_stopping, touch_swipe
from .gauntlet_guard import Halt as GuardHalt
from .mp_event_runtime import EventSession, stop_message
from .mp_event_screen import CLASSIC_LIMIT, loading_paint, slipstream_art
from .mp_stats import (
    MPSessionStats,
    RaceTapeRecord,
    append_race_tape,
    parse_settlement_rewards,
    parse_top_bar_currencies,
    enqueue_upload, atomic_json, append_event, build_race_tape_upload_payload, save_guard_frame,
)
from .race_strategy_schema import RaceStrategyCatalog
from .selection_runtime import frame_of, ocr_roi
from .td_hud_reader import TDHudReader, is_race_hud_alive, resolve_progress_template_path
from .td_race_adapter import run_td_strategy_race
from .track_recognizer import (
    TrackRecognizer,
    is_mp_track_banner_lit,
    mp_navigation_blocked,
    load_multiplayer_extra_tracks,
    recognize_mp_track_before_race,
    record_unmatched_mp_track,
)
from .vehicle_screen import (
    LEAGUE_CENTERS,
    detect_cards,
    normalize,
    parse_fuel,
    selected_league as _raw_selected_league,
)
from .vehicle_selector import PageTracker, SelectionStatus, pixel_fingerprint_2x3


# ---------------------------------------------------------------------------
# All-9-league text & rating parsers (CN + EN)
# ---------------------------------------------------------------------------

# Rating thresholds verified on CN/Global Classic World Series (e.g. 1,504 -> 翡翠)
CLASSIC_RATING_THRESHOLDS: tuple[tuple[int, League], ...] = (
    (2400, League.LEGEND),
    (2100, League.MASTER),
    (1850, League.ELITE),
    (1650, League.DIAMOND),
    (1450, League.EMERALD),
    (1300, League.PLATINUM),
    (1200, League.GOLD),
    (1100, League.SILVER),
    (1000, League.BRONZE),
)

_LEAGUE_TEXT_RULES: tuple[tuple[tuple[str, ...], League], ...] = (
    (("GRANDMASTER", "GRAND MASTER", "宗师"), League.MASTER),
    (("LEGEND", "传奇"), League.LEGEND),
    (("精英",), League.ELITE),
    (("MASTER",), League.ELITE),
    (("DIAMOND", "钻石"), League.DIAMOND),
    (("EMERALD", "翡翠"), League.EMERALD),
    (("PLATINUM", "白金", "铂金"), League.PLATINUM),
    (("GOLD", "黄金"), League.GOLD),
    (("SILVER", "白银"), League.SILVER),
    (("BRONZE", "青铜"), League.BRONZE),
)

# 1280x720 ROIs calibrated on live CN Multiplayer screenshots
MP_INTRO_RATING_ROI_720P: tuple[int, int, int, int] = (50, 275, 250, 90)
MP_INTRO_BOTTOM_ROI_720P: tuple[int, int, int, int] = (60, 540, 480, 95)
MP_DETAIL_FUEL_ROI_720P: tuple[int, int, int, int] = (460, 623, 260, 70)
MP_DETAIL_PLAY_BTN_ROI_720P: tuple[int, int, int, int] = (980, 615, 260, 75)
MP_DETAIL_TD_ON_ROI_720P: tuple[int, int, int, int] = (820, 650, 68, 36)
MP_DETAIL_TD_OFF_ROI_720P: tuple[int, int, int, int] = (892, 650, 68, 36)
MP_DETAIL_TD_ON_TAP_720P: tuple[int, int] = (854, 668)
MP_DETAIL_BACK_TAP_720P: tuple[int, int] = (40, 30)
MP_OWNED_TOGGLE_ROI_720P: tuple[int, int, int, int] = (1105, 83, 49, 48)
MP_OWNED_TOGGLE_TAP_720P: tuple[int, int] = (1130, 107)
# Top-right pink close X on the accidental "从哪里能获得图纸?" modal
MP_BLUEPRINT_CLOSE_ROI_720P: tuple[int, int, int, int] = (1145, 50, 65, 65)
MP_BLUEPRINT_CLOSE_TAP_720P: tuple[int, int] = (1176, 84)
# Horizontal dark gap between Row 0 (y=195..422) and Row 1 (y=432..659) — avoids blueprint cards
MP_SAFE_SWIPE_Y_720P: int = 427

# Forbidden action keywords on detail PLAY button (hard bottom-line block)
_DETAIL_FORBIDDEN_ACTION_TOKENS: tuple[str, ...] = (
    "升星",
    "解锁",
    "购买",
    "补充燃油",
    "需要图纸",
    "缺少图纸",
    "缺少钥匙",
    "段位不可用",
    "未解锁",
    "跳过",
    "STAR UP",
    "STARUP",
    "UNLOCK",
    "BUY",
    "SKIP",
    "REFILL",
    "LOCKED",
    "BLUEPRINT",
)
_DETAIL_PLAY_TOKENS: tuple[str, ...] = ("开始", "PLAY", "比赛", "RACE")


def parse_league_from_text(text: str | None) -> League | None:
    """Parse any of the 9 Classic Multiplayer leagues from CN or EN OCR text."""
    if not text:
        return None
    norm = unicodedata.normalize("NFKC", str(text)).upper().strip()
    if not norm:
        return None
    for keywords, league in _LEAGUE_TEXT_RULES:
        if any(k in norm for k in keywords):
            return league
    return None


def infer_league_from_rating(rating: int | None) -> League | None:
    """Infer Classic Multiplayer league from numeric rating (e.g. 1504 -> EMERALD)."""
    if rating is None or not (800 <= int(rating) <= 5000):
        return None
    val = int(rating)
    for threshold, league in CLASSIC_RATING_THRESHOLDS:
        if val >= threshold:
            return league
    return League.BRONZE


def _parse_comma_int(text: str, *, lo: int, hi: int) -> int | None:
    for m in re.finditer(r"\d[\d,.]*", unicodedata.normalize("NFKC", text)):
        raw = m.group(0).replace(",", "").replace(".", "")
        if not raw.isdigit():
            continue
        val = int(raw)
        if lo <= val <= hi:
            return val
    return None


@dataclass(frozen=True, slots=True)
class MPLobbyStatus:
    """Structured reading of the Classic Multiplayer series intro page."""

    on_intro_screen: bool
    league: League | None
    league_source: str
    rating: int | None = None
    rank_position: int | None = None
    milestone_score: int | None = None
    observed_text: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "on_intro_screen": self.on_intro_screen,
            "league": self.league.label if self.league is not None else None,
            "league_index": int(self.league) if self.league is not None else None,
            "league_source": self.league_source,
            "rating": self.rating,
            "rank_position": self.rank_position,
            "milestone_score": self.milestone_score,
            "observed_text": list(self.observed_text),
        }


def _diamond_shield(frame):
    """Blue-minus-green spatial signature of the small intro shield at 720p."""
    if frame is None or frame.shape != (720, 1280, 3):
        return False
    patch = frame[288:344, 70:119].astype(np.float32)
    observed = cv2.resize(patch[:, :, 0] - patch[:, :, 1], (7, 8), interpolation=cv2.INTER_AREA)
    expected = np.array([
        [1,1,3,21,6,1,1], [1,12,35,48,43,21,4], [14,25,46,23,33,40,27],
        [11,38,50,51,55,58,36], [1,29,40,34,33,35,7], [1,20,46,42,35,42,7],
        [1,5,14,36,22,10,3], [2,1,1,9,5,2,2]], dtype=np.float32)
    return bool(np.abs(observed-expected).mean() < 6
                and cv2.matchTemplate(observed, expected, cv2.TM_CCOEFF_NORMED)[0, 0] > .94)


def read_mp_lobby_status(ocr_words: Iterable[Mapping[str, Any]], *, frame=None) -> MPLobbyStatus:
    """Read league, rating, rank position, and milestone score from Classic Series intro OCR."""
    rows = [
        r for r in (ocr_words or ())
        if isinstance(r, Mapping) and str(r.get("text", "")).strip()
        and float(r.get("confidence", 1.0)) >= 0.55
    ]
    texts = tuple(str(r["text"]).strip() for r in rows)
    merged = " ".join(texts)

    intro_anchors = sum(
        1 for kw in ("排行榜", "里程碑", "奖励", "我的评级分", "系列赛分数", "RANKING", "MILESTONES", "REWARDS")
        if kw in merged.upper()
    )
    # Rankings, rewards and even a rating can belong to a different series.
    # Ignore Classic tiles in the hub. Two clipped lines occur during animation.
    header = " ".join(str(r["text"]).upper() for r in rows
                      if not isinstance(r.get("box"), (list, tuple)) or len(r["box"]) != 4
                      or (r["box"][0] < 560 and 60 <= r["box"][1] < 310))
    classic = ("经典系列赛" in header or "体验经典多人" in header
               or "CLASSIC SERIES" in header
               or ("典系列赛" in header and "典多人游戏" in header))
    on_intro = intro_anchors >= 2 and classic

    rating: int | None = None
    rank_pos: int | None = None
    milestone: int | None = None
    ocr_league: League | None = None

    for r in rows:
        txt = str(r["text"]).strip()
        box = r.get("box")
        has_box = isinstance(box, (list, tuple)) and len(box) == 4
        cx = (float(box[0]) + float(box[2]) / 2.0) if has_box else -1.0
        cy = (float(box[1]) + float(box[3]) / 2.0) if has_box else -1.0

        # Rating region: mid-left (x=50..320, y=270..370)
        if not has_box or (50 <= cx <= 320 and 270 <= cy <= 370):
            lg = parse_league_from_text(txt)
            if lg is not None and ocr_league is None:
                ocr_league = lg
            if rating is None:
                cand = _parse_comma_int(txt, lo=900, hi=4500)
                if cand is not None:
                    rating = cand

        # Giant league shield backdrop: upper-mid/right (x=520..1120, y=75..340)
        # Reliable even under league demotion protection (e.g. 1,423 rating still in Emerald).
        if has_box and 520 <= cx <= 1120 and 75 <= cy <= 340 and ocr_league is None:
            lg = parse_league_from_text(txt)
            if lg is not None:
                ocr_league = lg

        # Bottom-left rank position (x=50..290, y=540..615)
        if has_box and 50 <= cx <= 290 and 540 <= cy <= 615 and rank_pos is None:
            rank_pos = _parse_comma_int(txt, lo=1, hi=5_000_000)

        # Bottom-mid milestone score (x=290..530, y=540..615)
        if has_box and 290 <= cx <= 530 and 540 <= cy <= 615 and milestone is None:
            milestone = _parse_comma_int(txt, lo=0, hi=500_000)

    inferred = infer_league_from_rating(rating)
    if ocr_league is not None:
        league, source = ocr_league, "ocr_badge"
    elif on_intro and inferred == League.EMERALD and _diamond_shield(frame):
        league, source = League.DIAMOND, "diamond_shield"
    elif inferred is not None:
        league, source = inferred, "rating_threshold"
    else:
        league, source = None, "unknown"

    return MPLobbyStatus(
        on_intro_screen=on_intro,
        league=league,
        league_source=source,
        rating=rating,
        rank_position=rank_pos,
        milestone_score=milestone,
        observed_text=texts[:24],
    )


# ---------------------------------------------------------------------------
# Detail screen safety & TouchDrive status reader
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class MPDetailStatus:
    """Verified status of a Multiplayer vehicle detail screen."""

    play_button_lit: bool
    play_button_text: str | None
    blocked_by_star_up_or_unlock: bool
    blocked_reason: str | None
    fuel_cur: int | None
    fuel_max: int | None
    touchdrive_on: bool | None
    playable: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "play_button_lit": self.play_button_lit,
            "play_button_text": self.play_button_text,
            "blocked_by_star_up_or_unlock": self.blocked_by_star_up_or_unlock,
            "blocked_reason": self.blocked_reason,
            "fuel_cur": self.fuel_cur,
            "fuel_max": self.fuel_max,
            "touchdrive_on": self.touchdrive_on,
            "playable": self.playable,
        }


def mp_car_list_league(frame: np.ndarray, *, bgr: bool = True) -> League | None:
    """Hardened Multiplayer car-list league detector immune to 3D confetti/result false hits.

    Requires BOTH the calibrated pink league-tab underline (``_raw_selected_league``) AND
    the dark-navy 9-league header strip (``dark_bar_frac >= 0.55``) AND absence of a giant
    bottom-right neon-lime ``开始/继续`` button (which appears on Intro, Detail, and Result
    screens, never on the Car List).
    """
    f = normalize(frame)
    if not bgr:
        f = f[:, :, ::-1]
    lg = _raw_selected_league(f)
    if lg is None:
        return None
    bar = f[85:128, 535:1025]
    dark_bar_frac = float(np.mean((bar[:, :, 2] <= 55) & (bar[:, :, 1] <= 75) & (bar[:, :, 0] <= 110)))
    if dark_bar_frac < 0.55:
        return None
    px, py, pw, ph = MP_DETAIL_PLAY_BTN_ROI_720P
    if _lime_pixel_fraction(f[py : py + ph, px : px + pw]) >= 0.45:
        return None
    return lg


selected_league = mp_car_list_league


def _lime_pixel_fraction(patch_bgr: np.ndarray) -> float:
    if patch_bgr.size == 0:
        return 0.0
    b = patch_bgr[:, :, 0]
    g = patch_bgr[:, :, 1]
    r = patch_bgr[:, :, 2]
    mask = (g >= 180) & (r >= 110) & (b <= 95) & (g.astype(np.int16) - b.astype(np.int16) >= 95)
    return float(np.mean(mask))


def _parse_fuel_pair(ocr_words: Iterable[Mapping[str, Any]]) -> tuple[int | None, int | None]:
    for item in ocr_words:
        txt = str(item.get("text", ""))
        m = re.search(r"(\d+)\s*[/／]\s*(\d+)", txt)
        if m:
            cur, mx = int(m.group(1)), int(m.group(2))
            if 0 <= cur <= mx and 1 <= mx <= 12:
                return cur, mx
    return None, None


def read_mp_detail_status(
    frame: np.ndarray,
    ocr_words: Iterable[Mapping[str, Any]] = (),
    *,
    bgr: bool = True,
    require_verified_fuel: bool = False,
) -> MPDetailStatus:
    """Verify PLAY button, fuel, TouchDrive ON/OFF, and Star-Up/Unlock/Refill guards."""
    f = normalize(frame)
    if not bgr:
        f = f[:, :, ::-1]

    px, py, pw, ph = MP_DETAIL_PLAY_BTN_ROI_720P
    lime_frac = _lime_pixel_fraction(f[py : py + ph, px : px + pw])
    play_lit = lime_frac >= 0.45

    tx, ty, tw, th = MP_DETAIL_TD_ON_ROI_720P
    ox, oy, ow, oh = MP_DETAIL_TD_OFF_ROI_720P
    td_on_frac = _lime_pixel_fraction(f[ty : ty + th, tx : tx + tw])
    td_off_frac = _lime_pixel_fraction(f[oy : oy + oh, ox : ox + ow])
    if td_on_frac >= 0.35 and td_on_frac > td_off_frac + 0.15:
        td_on: bool | None = True
    elif td_off_frac >= 0.35 and td_off_frac > td_on_frac + 0.15:
        td_on = False
    else:
        td_on = None

    rows = [
        r for r in (ocr_words or ())
        if isinstance(r, Mapping) and str(r.get("text", "")).strip()
        and float(r.get("confidence", 1.0)) >= 0.55
    ]

    # Separate fuel ROI rows and PLAY button ROI rows when boxes are present
    fuel_rows = []
    btn_texts: list[str] = []
    all_texts: list[str] = []
    fx, fy, fw, fh = MP_DETAIL_FUEL_ROI_720P
    for r in rows:
        txt = str(r["text"]).strip()
        all_texts.append(txt)
        box = r.get("box")
        if isinstance(box, (list, tuple)) and len(box) == 4:
            cx = float(box[0]) + float(box[2]) / 2.0
            cy = float(box[1]) + float(box[3]) / 2.0
            if fx <= cx <= fx + fw and fy <= cy <= fy + fh:
                fuel_rows.append(r)
            if px - 20 <= cx <= px + pw + 20 and py - 20 <= cy <= py + ph + 20:
                btn_texts.append(txt)
        else:
            fuel_rows.append(r)
            btn_texts.append(txt)

    fuel_cur, fuel_max = _parse_fuel_pair(fuel_rows)
    if fuel_cur is None and not require_verified_fuel:
        fuel_cur, fuel_max = _parse_fuel_pair(rows)

    btn_joined = " ".join(btn_texts).strip()
    btn_upper = btn_joined.upper()
    all_upper = " ".join(all_texts).upper()

    blocked = False
    blocked_reason: str | None = None

    # 1. Explicit OCR forbidden actions (Star-Up / Unlock / Buy / Refill / Skip / League unavailable)
    for tok in _DETAIL_FORBIDDEN_ACTION_TOKENS:
        if tok in btn_upper:
            blocked = True
            blocked_reason = f"forbidden_button:{tok}"
            break
    if not blocked and any(tok in all_upper for tok in ("段位不可用", "缺少图纸", "缺少钥匙")):
        blocked = True
        blocked_reason = "car_unavailable_in_league"

    # 2. Hard blue-token / price guard on the PLAY button slot:
    #    - Never fire raw blue-pixel detection on a confirmed "开始"/"PLAY" button (without digits)
    #      or a lit lime-green PLAY button (the 3D garage & card cross-fade behind the button are blue).
    #    - If the button text is a bare price without PLAY text, or a non-PLAY non-lime button shows
    #      a dense blue-token icon (>=8 strided hits inside inner button box), hard-block it.
    has_explicit_play_text = any(tok in btn_upper for tok in _DETAIL_PLAY_TOKENS) and not re.search(r"\d", btn_upper)
    if not blocked and not has_explicit_play_text:
        if btn_upper and re.search(r"\d+", btn_upper):
            blocked = True
            blocked_reason = "currency_guard:price_on_play_button"
        elif not play_lit:
            inner_btn_roi = (1000, 622, 210, 56)
            blue_hit, _ = has_blue_token_pixels(f, inner_btn_roi, bgr=True, min_hits=8)
            if blue_hit:
                blocked = True
                blocked_reason = "currency_guard:blue_token_on_play_button"

    play_text_ok = (not btn_joined) or has_explicit_play_text
    fuel_ok = (
        (fuel_cur is not None and fuel_cur > 0)
        if require_verified_fuel
        else (fuel_cur is None or fuel_cur > 0)
    )
    playable = bool(play_lit and play_text_ok and not blocked and fuel_ok)

    return MPDetailStatus(
        play_button_lit=play_lit,
        play_button_text=btn_joined or None,
        blocked_by_star_up_or_unlock=blocked,
        blocked_reason=blocked_reason,
        fuel_cur=fuel_cur,
        fuel_max=fuel_max,
        touchdrive_on=td_on,
        playable=playable,
    )


# ---------------------------------------------------------------------------
# Visual car-list card scanner & league divider detector (1280x720)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class MPCardVisual:
    """Visual features of one car card on the Multiplayer car selection grid."""

    row: int
    box: tuple[int, int, int, int]
    fully_visible: bool
    fuel_status: str  # "HAS_OIL" | "NO_OIL" | "UNKNOWN"
    fuel_lime_px: int
    gold_max: bool
    is_event_free_try: bool
    stars_lit: int
    stars_total: int
    rating: int | None
    safe_target: tuple[int, int]
    vehicle_id: str | None = None
    vehicle_title: str | None = None
    priority_index: int | None = None

    @property
    def is_full_star(self) -> bool:
        """True when gold-maxed or all visible star slots (>=3) are lit."""
        return bool(self.gold_max or (self.stars_total >= 3 and self.stars_lit >= self.stars_total))

    def rank_sort_key(self) -> tuple[int, int, int, int, int]:
        """Sort descending: HAS_OIL -> custom priority -> current rating -> rightmost."""
        has_prio = 1 if self.priority_index is not None else 0
        prio_score = -int(self.priority_index) if self.priority_index is not None else -10_000
        return (
            1 if self.fuel_status == "HAS_OIL" else 0,
            has_prio,
            prio_score,
            self.rating if self.rating is not None else 0,
            self.box[0],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "row": self.row,
            "box": list(self.box),
            "fully_visible": self.fully_visible,
            "fuel_status": self.fuel_status,
            "fuel_lime_px": self.fuel_lime_px,
            "gold_max": self.gold_max,
            "is_full_star": self.is_full_star,
            "is_event_free_try": self.is_event_free_try,
            "stars_lit": self.stars_lit,
            "stars_total": self.stars_total,
            "rating": self.rating,
            "safe_target": list(self.safe_target),
            "vehicle_id": self.vehicle_id,
            "vehicle_title": self.vehicle_title,
            "priority_index": self.priority_index,
        }


def _norm_car_key(text: str | None, aliases: Mapping[str, str] | None = None) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFKD", str(text))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[™®©]", "", s).upper()
    s = re.sub(r"[^A-Z0-9]+", " ", s).strip()
    if aliases:
        for src, dst in aliases.items():
            src_u = re.sub(r"[^A-Z0-9]+", " ", str(src).upper()).strip()
            dst_u = re.sub(r"[^A-Z0-9]+", " ", str(dst).upper()).strip()
            if src_u and src_u in s:
                s = s.replace(src_u, dst_u)
    return re.sub(r"\s+", " ", s).strip()


def load_mp_car_selection_strategy(path_or_root: str | Path | None = None) -> dict[str, Any]:
    """Load user-customizable per-league car priority config (with current rating fallback).

    When ``path_or_root`` is a directory, prefers user overrides in
    ``config/mp_car_selection_strategy.json`` over the bundled
    ``data/sources/mp_car_selection_strategy.json``.
    """
    default_doc: dict[str, Any] = {
        "schema_version": 1,
        "fallback_mode": "rating_reverse",
        "allow_lower_league_fallback": True,
        "zero_swipe_fast_reuse": True,
        "leagues": {},
        "name_aliases": {},
    }
    if path_or_root is None:
        return default_doc
    p = Path(path_or_root)
    if p.is_dir():
        user_override = p / "config/mp_car_selection_strategy.json"
        p = user_override if user_override.is_file() else (p / "data/sources/mp_car_selection_strategy.json")
    if not p.is_file():
        return default_doc
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {**default_doc, **raw}
    except Exception:
        pass
    return default_doc


def parse_custom_priority_cars(raw: str | Sequence[str] | None) -> list[str]:
    """Parse user-entered car names separated by commas, semicolons, or newlines."""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[,，;；\r\n]+", raw)
    else:
        parts = [str(item) for item in raw]
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        cleaned = re.sub(r"\s+", " ", str(part).strip())
        key = cleaned.upper()
        if cleaned and key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


def build_effective_car_strategy(
    base_strategy: Mapping[str, Any],
    *,
    car_selection_mode: str = "smart_priority",
    custom_priority_cars: str | Sequence[str] | None = None,
    zero_swipe_fast_reuse: bool | None = None,
    allow_lower_league_fallback: bool | None = None,
) -> dict[str, Any]:
    """Build runtime car-selection strategy dict from base config + GUI overrides."""
    eff = dict(base_strategy)
    base_leagues = eff.get("leagues") if isinstance(eff.get("leagues"), Mapping) else {}
    mode = str(car_selection_mode or "smart_priority").strip().lower()
    if mode == "ordered_list":
        eff["cross_page_priority"] = True
    if mode in ("full_star_reverse", "rating_reverse"):
        eff["cross_page_priority"] = False
        eff["leagues"] = {}
    elif mode == "custom_inline":
        custom = parse_custom_priority_cars(custom_priority_cars)
        if custom:
            merged_leagues: dict[str, list[str]] = {}
            for lg in League:
                existing = list(base_leagues.get(lg.label, ()))
                seen_u = {c.upper() for c in custom}
                merged_leagues[lg.label] = [*custom, *(c for c in existing if c.upper() not in seen_u)]
            eff["leagues"] = merged_leagues
        else:
            eff["leagues"] = {str(k): list(v) for k, v in base_leagues.items()}
    else:
        eff["leagues"] = {str(k): list(v) for k, v in base_leagues.items()}

    if zero_swipe_fast_reuse is not None:
        eff["zero_swipe_fast_reuse"] = bool(zero_swipe_fast_reuse)
    if allow_lower_league_fallback is not None:
        eff["allow_lower_league_fallback"] = bool(allow_lower_league_fallback)
    return eff


def configure_fuel_policy(strategy: dict, override: str | None = None) -> None:
    """Operate on the private per-run strategy, never the saved order."""
    policy = override or strategy.get("fuel_policy", "auto")
    if policy not in ("auto", "smart", "drain", "rotate"):
        raise ValueError("unknown multiplayer fuel policy")
    if policy in ("drain", "rotate"):
        if not any(strategy["leagues"].values()):
            raise ValueError("按车单用油需要至少一个非空段位车单，请关闭性能分倒序或改用默认用油方式")
        strategy["cross_page_priority"] = True
    strategy["fuel_policy"] = policy
    strategy.pop("_fuel_hint", None)
    strategy.pop("_position_hint", None)


def _remember_position(strategy, row):
    """One settled race, one relative offset. Never persist input coordinates."""
    strategy.pop("_position_hint", None)
    if (strategy.get("fuel_policy") not in ("drain", "smart") or row.get("status") != "completed"
            or not all(row.get(k) is True for k in ("settled", "returned", "result_confirmed"))):
        return
    sel = row["selection"]
    page = sel.get("page")
    if page == -1 and sel.get("position_probe", {}).get("hit") == "current":
        page = sel["position_probe"]["page"]
    fuel = row["final_detail"].get("fuel_cur")
    perf = sel.get("performance") or {}
    if (type(page) is not int or page < 1 or not sel.get("owned_anchor")
            or type(fuel) is not int or fuel <= 1 or not perf.get("model")
            or type(perf.get("rating")) is not int or sel["card"].get("is_event_free_try")
            or sel["league"] != row.get("player_league")
            or sel["league"] != (row.get("post_lobby") or {}).get("league")):
        return
    strategy["_position_hint"] = dict(league=sel["league"], page=page,
                                      model=perf["model"], rating=perf["rating"])


def _fuel_rank(card, strategy, league):
    """Break scheduling ties using one settled race, never infer live fuel."""
    hint = strategy.get("_fuel_hint") or {}
    adjustment = 0
    if (strategy.get("fuel_policy") == "smart" and hint.get("league") == league
            and card.fuel_status == "HAS_OIL" and card.rating == hint.get("rating")
            and _norm_car_key(card.vehicle_title) in (hint["model"], hint.get("card_title"))):
        adjustment = -1 if hint["last_unit"] else 1
    # A reusable fallback must not outrank a newly visible priority car.
    return (int(adjustment >= 0), int(card.priority_index is not None),
            adjustment, card.rank_sort_key())


def advance_fuel_order(strategy: dict, row: dict) -> None:
    """Advance only a completed round, using the actually selected league and slot."""
    _remember_position(strategy, row)
    policy = strategy.get("fuel_policy", "auto")
    if policy == "auto" or row.get("status") != "completed":
        return
    selected = row["selection"]
    league = selected["league"]
    if policy == "smart":
        strategy.pop("_fuel_hint", None)
        fuel = row["final_detail"].get("fuel_cur")
        capacity = row["final_detail"].get("fuel_max")
        performance = selected.get("performance") or {}
        model = performance.get("model")
        rating = performance.get("rating")
        if (not all(row.get(k) is True for k in ("settled", "returned", "result_confirmed"))
                or type(fuel) is not int or type(capacity) is not int or not 1 <= fuel <= capacity
                or type(rating) is not int or not model or selected["card"].get("is_event_free_try")
                or strategy.get("cross_page_priority")):
            return
        hint = dict(league=league, model=model, rating=rating, last_unit=fuel == 1)
        card_title = _norm_car_key(selected["card"].get("vehicle_title"))
        if len(card_title) >= 8 and model.endswith(card_title):
            hint["card_title"] = card_title
        strategy["_fuel_hint"] = hint
        row["fuel_order"] = dict(policy=policy, before=fuel, **hint)
        return
    order = strategy["leagues"].get(league, [])
    index = selected["card"].get("priority_index")
    if type(index) is not int or not 0 <= index < len(order):
        return
    # A positive reading is only a scheduling hint. Check real fuel next round.
    move = policy == "rotate" or row["final_detail"].get("fuel_cur") == 1
    offset = index + int(move)
    next_order = order[offset:] + order[:offset]
    # A saved catalog title and a built-in shorthand may name the same car.
    # Keep its other matching entries at the back, preserving variant guards.
    if move:
        model = (selected.get("performance") or {}).get("model") or selected["card"].get("vehicle_title")
        if model:
            next_order.sort(key=lambda name: match_priority_car_index(
                model, [name], aliases=strategy.get("name_aliases")) is not None)
    strategy["leagues"][league] = next_order
    row["fuel_order"] = dict(policy=policy, league=league, used=order[index], next=next_order[0])


def build_dynamic_reward_picker(
    mode: str = "avoid_red_trade",
    slot: int = 1,
    preferred_cars: str | Sequence[str] | None = None,
) -> Callable[[list[dict[str, Any]]], int | None] | None:
    """Return a ``dynamic_reward_picker`` callback for milestone dynamic-reward screens."""
    norm = str(mode or "avoid_red_trade").strip().lower()
    if norm == "leftmost":
        return lambda _candidates: 0
    if norm == "fixed_slot":
        idx = max(0, min(4, int(slot) - 1))
        return lambda candidates: min(idx, max(0, len(candidates) - 1)) if candidates else 0
    if norm == "by_car_name":
        wanted = [_norm_car_key(c) for c in parse_custom_priority_cars(preferred_cars)]
        wanted = [w for w in wanted if w]
        if not wanted:
            return None

        def _pick_by_name(candidates: list[dict[str, Any]]) -> int | None:
            if not candidates:
                return None
            # Pass 1: preferred car name WITHOUT red trade-coin badge (in user priority order)
            # Pass 2: preferred car name even if red trade-coin badge
            for require_non_red in (True, False):
                for target in wanted:
                    t_compact = target.replace(" ", "")
                    for c in candidates:
                        if require_non_red and c.get("has_red_trade_badge"):
                            continue
                        joined = _norm_car_key(" ".join(str(t) for t in (c.get("texts") or ())))
                        if joined and (target in joined or t_compact in joined.replace(" ", "")):
                            return int(c["index"])
            # Fallback to default rule (leftmost non-red card, else leftmost)
            return None

        return _pick_by_name
    return None


def _coerce_league(value: League | str | None) -> League | None:
    if value is None or isinstance(value, League):
        return value
    text = str(value).strip()
    if not text:
        return None
    parsed = parse_league_from_text(text)
    if parsed is not None:
        return parsed
    try:
        return League.from_label(text)
    except Exception:
        return None


def check_mp_stop_condition(
    *,
    stop_rule: str = "none",
    league: League | str | None = None,
    rating: int | None = None,
    milestone_score: int | None = None,
    rank_position: int | None = None,
    target_league: League | str | None = None,
    target_rating: int | None = None,
    target_milestone: int | None = None,
    target_rank: int | None = None,
) -> tuple[bool, str | None]:
    """Evaluate Multiplayer auto-stop target rules against live Intro readings."""
    rule = str(stop_rule or "none").strip().lower()
    if rule in ("", "none"):
        return False, None

    cur_lg = _coerce_league(league)
    if rule in ("series_full", "series_full_or_legend"):
        if milestone_score is not None and milestone_score >= CLASSIC_LIMIT:
            return True, f"经典系列赛分数已达 {CLASSIC_LIMIT}"
        if rule == "series_full_or_legend" and cur_lg == League.LEGEND:
            return True, "已达到传奇联赛"
        return False, None
    tgt_lg = _coerce_league(target_league)
    lg_hit = cur_lg is not None and tgt_lg is not None and int(cur_lg) >= int(tgt_lg)
    rating_hit = (
        rating is not None
        and target_rating is not None
        and int(target_rating) > 0
        and int(rating) >= int(target_rating)
    )
    milestone_hit = (
        milestone_score is not None
        and target_milestone is not None
        and int(target_milestone) > 0
        and int(milestone_score) >= int(target_milestone)
    )
    rank_hit = (
        rank_position is not None
        and target_rank is not None
        and int(target_rank) > 0
        and int(rank_position) <= int(target_rank)
    )

    if rule == "target_league" and lg_hit and cur_lg is not None and tgt_lg is not None:
        return True, f"段位达标（当前 {cur_lg.label} >= 目标 {tgt_lg.label}）"
    if rule == "target_rating" and rating_hit:
        return True, f"评级分达标（当前 {int(rating):,} >= 目标 {int(target_rating):,}）"
    if rule == "target_milestone" and milestone_hit:
        return True, f"里程碑分达标（当前 {int(milestone_score):,} >= 目标 {int(target_milestone):,}）"
    if rule == "target_rank" and rank_hit:
        return True, f"排行榜排名达标（当前 #{int(rank_position):,} <= 目标 #{int(target_rank):,}）"
    if rule == "league_or_rank":
        if lg_hit and cur_lg is not None and tgt_lg is not None:
            return True, f"段位达标（当前 {cur_lg.label} >= 目标 {tgt_lg.label}）"
        if rank_hit:
            return True, f"排行榜排名达标（当前 #{int(rank_position):,} <= 目标 #{int(target_rank):,}）"
    if rule == "league_and_rank" and lg_hit and rank_hit and cur_lg is not None and tgt_lg is not None:
        return (
            True,
            f"段位与排名双达标（{cur_lg.label} >= {tgt_lg.label} 且 #{int(rank_position):,} <= #{int(target_rank):,}）",
        )
    return False, None


def _emit_mp_gui_log(context: Any, text: str, *, enabled: bool = True) -> None:
    """Emit a live Chinese status line to stdout and MFAAvalonia's focus log pane."""
    if not enabled or not text:
        return
    print(text, flush=True)
    if _is_stopping(context) or not hasattr(context, "run_action"):
        return
    try:
        entry = "MA9MPProgressLog"
        # Replace ASCII "/" with fullwidth "／" in focus text so MFAAvalonia does not
        # treat strings like "第 1/10 局" as relative file paths.
        gui_text = str(text).replace("/", "／")
        context.run_action(
            entry,
            box=(0, 0, 0, 0),
            pipeline_override={
                entry: {
                    "action": "DoNothing",
                    "pre_delay": 0,
                    "post_delay": 0,
                    "pre_wait_freezes": 0,
                    "post_wait_freezes": 0,
                    "next": [],
                    "focus": {
                        "Node.Action.Starting": {
                            "content": gui_text,
                            "display": "log",
                            "trace": False,
                        }
                    },
                }
            },
        )
    except Exception:
        pass


def match_priority_car_index(
    card_title: str | None,
    league_priorities: Sequence[str],
    *,
    aliases: Mapping[str, str] | None = None,
) -> int | None:
    """Return 0-based priority index if ``card_title`` matches an entry in ``league_priorities``."""
    norm_title = _norm_car_key(card_title, aliases)
    if not norm_title or not league_priorities:
        return None
    title_compact = norm_title.replace(" ", "")
    title_is_lego = "LEGO" in norm_title or "TECHNIC" in norm_title

    for idx, entry in enumerate(league_priorities):
        norm_entry = _norm_car_key(entry, aliases)
        if not norm_entry:
            continue
        entry_is_lego = "LEGO" in norm_entry or "TECHNIC" in norm_entry
        if entry_is_lego != title_is_lego:
            continue
        match_entry = (
            re.sub(r"\b(?:LEGO|TECHNIC)\b", " ", norm_entry).strip()
            if entry_is_lego
            else norm_entry
        )
        match_entry = re.sub(r"\s+", " ", match_entry).strip()
        entry_compact = match_entry.replace(" ", "")
        # Require exact token-boundary match for very short codes (<=3 chars like S7, D8, 9X8, B95, FP1, 21C)
        if len(entry_compact) <= 3:
            tokens = set(norm_title.split())
            if match_entry in tokens or re.search(rf"\b{re.escape(match_entry)}\b", norm_title):
                return idx
        elif entry_compact and entry_compact in title_compact:
            return idx
    return None


def _parse_card_title_from_ocr(
    ocr_words: Iterable[Mapping[str, Any]],
    card_box: tuple[int, int, int, int],
) -> str | None:
    x, y, w, h = card_box
    # Nameplate sits on the right-side blueprint/class sub-card: x in [x+265..x+455], y in [y+95..y+190]
    tx0, ty0, tx1, ty1 = x + 255, y + 95, min(1280, x + w), y + 190
    hits: list[tuple[float, str]] = []
    for item in ocr_words:
        box = item.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        cx = float(box[0]) + float(box[2]) / 2.0
        cy = float(box[1]) + float(box[3]) / 2.0
        if not (tx0 <= cx <= tx1 and ty0 <= cy <= ty1):
            continue
        txt = unicodedata.normalize("NFKC", str(item.get("text", ""))).strip()
        if not txt or txt in ("D", "C", "B", "A", "S", "R", "最高", "图纸"):
            continue
        if re.fullmatch(r"\d+\s*/\s*\d+", txt):
            continue
        hits.append((cy, txt))
    if not hits:
        return None
    hits.sort(key=lambda pair: pair[0])
    return " ".join(txt for _, txt in hits)


def find_league_dividers(frame: np.ndarray, *, bgr: bool = True) -> list[int]:
    """Detect x-positions of vertical dotted league dividers between rank sections."""
    f = normalize(frame)
    if not bgr:
        f = f[:, :, ::-1]
    band = f[200:640]  # 440px tall across both card rows
    b = band[:, :, 0]
    g = band[:, :, 1]
    r = band[:, :, 2]
    dark = (r < 45) & (g < 65) & (b < 95)
    white = (r > 220) & (g > 220) & (b > 220)

    candidates: list[int] = []
    for x in range(40, 1240, 4):
        dark_frac = float(np.mean(dark[:, x]))
        white_cnt = int(np.sum(white[:, x]))
        if dark_frac >= 0.55 and white_cnt >= 10:
            # Verify narrow dark channel around x (not inside a blue car card)
            left_x = max(0, x - 20)
            right_x = min(1279, x + 20)
            if float(np.mean(dark[:, left_x:right_x])) >= 0.45:
                candidates.append(x)

    # Cluster adjacent hits within 30px into divider centers
    dividers: list[int] = []
    for x in candidates:
        if not dividers or (x - dividers[-1]) > 36:
            dividers.append(x)
        else:
            dividers[-1] = (dividers[-1] + x) // 2
    return dividers


def _detect_visible_card_boxes(frame_bgr: np.ndarray) -> list[tuple[int, int, int, int, bool]]:
    """Detect both complete cards and right-edge clickable cards (>=340px visible)."""
    full_boxes = detect_cards(frame_bgr)
    results: list[tuple[int, int, int, int, bool]] = [(x, y, w, h, True) for x, y, w, h in full_boxes]

    # Also detect a right-edge partially clipped card whose car body + fuel + rating are visible
    arr = frame_bgr.astype(np.int16)
    for top in (195, 432):
        difference = np.linalg.norm(arr[top] - arr[top - 7], axis=1)
        mask = (difference > 70).astype(np.uint8)
        mask = cv2.morphologyEx(mask[None, :], cv2.MORPH_CLOSE, np.ones((1, 5), np.uint8))[0]
        boundaries = np.diff(np.r_[0, mask, 0].astype(np.int8))
        for left, right in zip(np.flatnonzero(boundaries == 1), np.flatnonzero(boundaries == -1)):
            left_i, right_i = int(left), int(right)
            width = right_i - left_i
            if right_i < 1276 or not (340 <= width < 446) or left_i < 2:
                continue
            inside = arr[top + 225, left_i + 50 : min(1275, right_i - 20)]
            outside = arr[top + 232, left_i + 50 : min(1275, right_i - 20)]
            if inside.size == 0 or float(np.median(np.linalg.norm(inside - outside, axis=1))) < 45:
                continue
            if not any(ry == top and abs(rx - left_i) < 40 for rx, ry, _, _, _ in results):
                results.append((left_i, top, width, 227, False))
    results.sort(key=lambda item: (item[1], item[0]))
    return results


def _count_card_stars(frame_bgr: np.ndarray, left: int, top: int) -> tuple[int, int]:
    lit = slots = 0
    for idx in range(6):
        sx, sy = left + 18 + 20 * idx, top + 18
        if not (4 <= sx < 1276 and 4 <= sy < 716):
            break
        patch = frame_bgr[sy - 4 : sy + 5, sx - 4 : sx + 5]
        r = patch[:, :, 2].astype(np.int16)
        g = patch[:, :, 1].astype(np.int16)
        b = patch[:, :, 0].astype(np.int16)
        gold_px = int(np.sum((r >= 200) & (g >= 160) & (b <= 120)))
        gray_px = int(np.sum((r >= 100) & (r <= 175) & (np.abs(r - g) < 20) & (np.abs(g - b) < 25)))
        if gold_px >= 6:
            lit += 1
            slots += 1
        elif gray_px >= 6:
            slots += 1
    return lit, slots


def _parse_card_rating_from_ocr(
    ocr_words: Iterable[Mapping[str, Any]],
    card_box: tuple[int, int, int, int],
) -> int | None:
    x, y, w, h = card_box
    # Rating box sits at top-left of card: (x+10..x+195, y+30..y+80)
    rx0, ry0, rx1, ry1 = x + 10, y + 30, min(1280, x + 200), y + 85
    for item in ocr_words:
        box = item.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        cx = float(box[0]) + float(box[2]) / 2.0
        cy = float(box[1]) + float(box[3]) / 2.0
        if not (rx0 <= cx <= rx1 and ry0 <= cy <= ry1):
            continue
        txt = unicodedata.normalize("NFKC", str(item.get("text", "")))
        # Current rating appears before '/' if present (e.g. "3,561/3,601" -> 3561)
        head = txt.split("/")[0].split("／")[0]
        val = _parse_comma_int(head, lo=500, hi=6000)
        if val is not None:
            return val
    return None


def scan_mp_viewport(
    frame: np.ndarray,
    *,
    ocr_words: Iterable[Mapping[str, Any]] = (),
    league_priorities: Sequence[str] = (),
    name_aliases: Mapping[str, str] | None = None,
    bgr: bool = True,
) -> dict[str, Any]:
    """Scan the current Multiplayer car-selection viewport for league, dividers, and cards."""
    f = normalize(frame)
    if not bgr:
        f = f[:, :, ::-1]

    league = selected_league(f)
    dividers = find_league_dividers(f, bgr=True)
    raw_boxes = _detect_visible_card_boxes(f)
    ocr_list = list(ocr_words or ())

    cards: list[MPCardVisual] = []
    for x, y, w, h, full in raw_boxes:
        row = 0 if y < 300 else 1
        pill = f[y + 185 : y + 215, x + 10 : min(1280, x + 85)]
        b, g, r = pill[:, :, 0], pill[:, :, 1], pill[:, :, 2]
        lime_px = int(np.sum((g >= 180) & (r >= 110) & (b <= 90)))
        if lime_px >= 350:
            fuel_status = "HAS_OIL"
        elif lime_px <= 120:
            fuel_status = "NO_OIL"
        else:
            fuel_status = "UNKNOWN"

        top_strip = f[y + 8 : y + 16, x + 150 : min(1280, x + 250)]
        gold_max = bool(
            top_strip.size > 0
            and top_strip[:, :, 2].mean() >= 190
            and top_strip[:, :, 1].mean() >= 135
            and top_strip[:, :, 0].mean() <= 80
        )

        edge = f[y + 2 : y + 6, x + 50 : min(1280, x + 200)]
        is_event_free_try = bool(
            edge.size > 0
            and edge[:, :, 2].mean() >= 180
            and edge[:, :, 1].mean() <= 60
            and 40 <= edge[:, :, 0].mean() <= 120
        )

        stars_lit, stars_total = _count_card_stars(f, x, y)
        rating = _parse_card_rating_from_ocr(ocr_list, (x, y, w, h)) if ocr_list else None
        title = _parse_card_title_from_ocr(ocr_list, (x, y, w, h)) if ocr_list else None
        prio_idx = (
            match_priority_car_index(title, league_priorities, aliases=name_aliases)
            if (title and league_priorities)
            else None
        )
        tap_x = min(1240, x + min(130, max(45, w // 3)))
        tap_y = y + 125

        cards.append(
            MPCardVisual(
                row=row,
                box=(x, y, w, h),
                fully_visible=full,
                fuel_status=fuel_status,
                fuel_lime_px=lime_px,
                gold_max=gold_max,
                is_event_free_try=is_event_free_try,
                stars_lit=stars_lit,
                stars_total=stars_total,
                rating=rating,
                safe_target=(tap_x, tap_y),
                vehicle_title=title,
                priority_index=prio_idx,
            )
        )

    return {
        "selected_league": league.label if league is not None else None,
        "selected_league_enum": league,
        "dividers": dividers,
        "cards": cards,
    }


def filter_cards_left_of_divider(
    cards: Sequence[MPCardVisual],
    dividers: Sequence[int],
    *,
    min_divider_x: int = 360,
    margin_x: int = 20,
) -> list[MPCardVisual]:
    """Keep only cards strictly left of the first right-side league divider."""
    right_div = next((d for d in sorted(dividers) if d >= min_divider_x), None)
    if right_div is None:
        return list(cards)
    return [c for c in cards if (c.box[0] + c.box[2] // 2) <= (right_div - margin_x)]


def is_owned_filter_enabled_visual(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Check whether the top-right 'owned only' car toggle is active (dark bg vs white bg)."""
    f = normalize(frame)
    if not bgr:
        f = f[:, :, ::-1]
    x, y, w, h = MP_OWNED_TOGGLE_ROI_720P
    patch = f[y : y + h, x : x + w]
    # When OFF: broad bright white tile (mean luminance > 170).
    # When ON: dark navy interior with white car outline (mean luminance < 130).
    white_frac = float(np.mean(np.all(patch >= 220, axis=2)))
    return white_frac < 0.45


# ---------------------------------------------------------------------------
# Zero-inertia touch drag & smart 9-league selection loop
# ---------------------------------------------------------------------------

def no_inertia_swipe(
    context_or_controller: Any,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    *,
    duration_ms: int = 340,
    end_hold_ms: int = 110,
    after_s: float = 0.35,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Perform a low-inertia swipe safe inside both MaaFramework AgentServer and direct controllers.

    Use individual touch contacts on Maa controllers so Stop interrupts a drag.
    Keep direct-action support for legacy controllers without touch movement.
    """
    sleep = cancellable_sleep(context_or_controller, sleep)
    ctrl = getattr(getattr(context_or_controller, "tasker", None), "controller", None)
    if callable(getattr(ctrl, "post_touch_move", None)):
        ok = touch_swipe(context_or_controller, (x1, y1), (x2, y2), duration_ms,
                         end_hold_ms=end_hold_ms, sleep=sleep)
        if ok:
            sleep(after_s)
        return ok
    if hasattr(context_or_controller, "run_action_direct"):
        from maa.pipeline import JActionType, JSwipe

        if _is_stopping(context_or_controller):
            return False
        detail = context_or_controller.run_action_direct(
            JActionType.Swipe,
            JSwipe(
                begin=(int(x1), int(y1), 1, 1),
                end=[(int(x2), int(y2), 1, 1)],
                duration=[int(duration_ms)],
                end_hold=[int(end_hold_ms)],
            ),
        )
        ok = detail is None or bool(getattr(detail, "success", True))
        if after_s > 0:
            sleep(after_s)
        return ok

    controller = (
        context_or_controller.tasker.controller
        if hasattr(context_or_controller, "tasker")
        else context_or_controller
    )
    if _is_stopping(context_or_controller):
        return False
    ok = bool(
        controller.post_swipe(int(x1), int(y1), int(x2), int(y2), int(duration_ms))
        .wait()
        .succeeded
    )
    if after_s > 0:
        sleep(after_s)
    return ok


def is_blueprint_modal_open(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Detect the accidental '从哪里能获得图纸?' modal via its top-right pink close triangle."""
    f = normalize(frame)
    if not bgr:
        f = f[:, :, ::-1]
    if selected_league(f) is not None:
        return False
    x, y, w, h = MP_BLUEPRINT_CLOSE_ROI_720P
    patch = f[y : y + h, x : x + w]
    r = patch[:, :, 2].astype(np.int16)
    g = patch[:, :, 1].astype(np.int16)
    b = patch[:, :, 0].astype(np.int16)
    pink_frac = float(np.mean((r >= 195) & (g <= 70) & (b >= 45) & (b <= 135)))
    white_frac = float(np.mean((r >= 225) & (g >= 225) & (b >= 225)))
    return pink_frac >= 0.35 and white_frac >= 0.02


def _recover_from_blueprint_modal(
    context: Any,
    frame: np.ndarray,
    *,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    sleep: Callable[[float], None] = time.sleep,
) -> np.ndarray:
    """If a swipe accidentally opened the blueprint info modal, close it and recapture."""
    if is_blueprint_modal_open(frame, bgr=True):
        _tap(context, *MP_BLUEPRINT_CLOSE_TAP_720P)
        sleep(0.75)
        return capture_fn(context)
    return frame


def anchor_league_right_end(
    context: Any,
    target_league: League,
    *,
    confirm_tab: bool = False,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Jump to the high-rating right edge of ``target_league`` (supports all 9 leagues)."""
    sleep = cancellable_sleep(context, sleep)
    anchored_via_next = False

    if target_league < League.LEGEND:
        next_league = League(int(target_league) + 1)
        if not _tap(context, LEAGUE_CENTERS[int(next_league)], 106):
            return {"anchored": False, "via_next_tab": False, "league": target_league.label}
        sleep(0.9)
        frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
        if confirm_tab:
            # On a long jump the old tab can remain selected mid-animation.
            # Never use that transient viewport as page zero of a new sweep.
            for _ in range(6):
                if _is_stopping(context):
                    return {"anchored": False, "via_next_tab": False, "league": target_league.label}
                if selected_league(frame) == next_league:
                    break
                sleep(.2)
                frame = capture_fn(context)
            if selected_league(frame) != next_league:
                return {"anchored": False, "via_next_tab": False, "league": target_league.label}
        # Swipe finger left-to-right along the safe row gap to step back into target_league's highest cars
        for _ in range(4):
            if _is_stopping(context):
                return {"anchored": False, "via_next_tab": False, "league": target_league.label}
            cur = selected_league(frame)
            if cur == target_league:
                anchored_via_next = True
                break
            if cur is None:
                break
            if not no_inertia_swipe(context, 240, MP_SAFE_SWIPE_Y_720P, 1020, MP_SAFE_SWIPE_Y_720P, sleep=sleep):
                return {"anchored": False, "via_next_tab": False, "league": target_league.label}
            frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
            if selected_league(frame) == target_league:
                anchored_via_next = True
                break
        if anchored_via_next:
            return {"anchored": True, "via_next_tab": True, "league": target_league.label}
        if confirm_tab:
            return {"anchored": False, "via_next_tab": False, "league": target_league.label}

    # Fallback / LEGEND: click target tab then scroll right until viewport stabilizes
    if _is_stopping(context):
        return {"anchored": False, "via_next_tab": False, "league": target_league.label}
    _tap(context, LEAGUE_CENTERS[int(target_league)], 106)
    sleep(0.9)
    cur_frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
    if selected_league(cur_frame) is None:
        return {"anchored": False, "via_next_tab": False, "league": target_league.label}
    prev_sig = pixel_fingerprint_2x3(cur_frame, bgr=True)
    same = 0
    for _ in range(10):
        if _is_stopping(context):
            return {"anchored": False, "via_next_tab": False, "league": target_league.label}
        no_inertia_swipe(context, 1060, MP_SAFE_SWIPE_Y_720P, 220, MP_SAFE_SWIPE_Y_720P, sleep=sleep)
        cur_frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
        cur_lg = selected_league(cur_frame)
        if cur_lg is None:
            break
        if cur_lg > target_league:
            no_inertia_swipe(context, 240, MP_SAFE_SWIPE_Y_720P, 1020, MP_SAFE_SWIPE_Y_720P, sleep=sleep)
            return {"anchored": True, "via_next_tab": True, "league": target_league.label}
        cur_sig = pixel_fingerprint_2x3(cur_frame, bgr=True)
        if cur_sig == prev_sig:
            same += 1
            if same >= 2:
                break
        else:
            same = 0
            prev_sig = cur_sig
    return {"anchored": True, "via_next_tab": False, "league": target_league.label}


def max_rank_catalog(root: Path):
    """Use the CN full-upgrade score, never the current star tier's slash denominator."""
    with (root / "data/sources/国服_a9mmgj_top.csv").open(encoding="utf-8-sig", newline="") as fh:
        return [(_norm_car_key(r["title"]), int(r["score"]), len(r["stars_symbol"]))
                for r in csv.DictReader(fh)]


def performance_gate(catalog, title, rating, strength=None, *, list_only=False):
    """MP only. Legacy star arguments never determine eligibility."""
    del strength, list_only
    key = _norm_car_key(title)
    matches = [item for item in catalog if key and item[0] == key]
    if not matches and len(key) >= 5:
        matches = [item for item in catalog if item[0].endswith(" " + key)
                   and ("LEGO" in item[0]) == ("LEGO" in key)]
    if len(matches) != 1:
        return dict(reason="unknown_max_rank")
    name, maximum, _ = matches[0]
    evidence = dict(model=name, max_rank=maximum, min_rank=9 * maximum // 10 + 1, rating=rating)
    if type(rating) is not int or not 0 < rating <= maximum:
        return dict(evidence, reason="rating_unverified")
    return dict(evidence, ratio=round(rating / maximum, 5),
                reason="below_rank_floor" if rating * 10 <= 9 * maximum else None)


def detail_identity(words):
    names, ratings = [], set()
    for word in words:
        x, y, w, h = word.get("box") or (0, 0, 0, 0)
        text = unicodedata.normalize("NFKC", str(word.get("text", "")))
        if 840 < x + w / 2 < 1050 and 108 < y + h / 2 < 175 and word.get("confidence", 1) >= .65:
            value = _parse_comma_int(text.split("/")[0], lo=500, hi=6000)
            if value:
                ratings.add(value)
        if 150 < x + w / 2 < 480 and 100 < y + h / 2 < 164 and word.get("confidence", 1) >= .65:
            names.append((y + h / 2, x, text))
    return names, next(iter(ratings)) if len(ratings) == 1 else None


def detail_star_check(frame: np.ndarray, strategy: Mapping[str, Any]) -> dict[str, Any]:
    """Standalone diagnostic only. Multiplayer selection does not call this reader."""
    frame = normalize(frame)
    states = []
    for x in (181, 205, 228, 252, 275, 299):
        b, g, r = np.moveaxis(frame[92:101, x-4:x+5].astype(np.int16), 2, 0)
        gold = np.count_nonzero((r > 195) & (g > 155) & (b < 158))
        gray = np.count_nonzero((r > 85) & (r < 175) & (abs(g-r) < 24) & (abs(b-g) < 30))
        states.append("L" if gold >= 42 else "G" if gray >= 42 else "?" if max(gold, gray) >= 15 else "-")
    pattern = "".join(states)
    lit = pattern.count("L")
    slots = lit + pattern.count("G")
    minimum = max(1, min(6, int(strategy.get("min_stars", 3))))
    missing = max(0, min(1, int(strategy.get("max_missing_stars", 1))))
    required = max(minimum, slots - missing)
    if slots < 3 or not re.fullmatch("L*G*-*", pattern):
        reason = "stars_unverified"
    elif lit < required:
        reason = "below_star_floor"
    else:
        reason = None
    return dict(lit=lit, total=slots, required=required, reason=reason)


def ensure_touchdrive_on_detail(
    context: Any,
    detail: MPDetailStatus,
    *,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
) -> MPDetailStatus:
    """If TouchDrive is explicitly OFF on the detail screen, tap ON and re-verify."""
    if detail.touchdrive_on is not False:
        return detail
    if not _tap(context, *MP_DETAIL_TD_ON_TAP_720P):
        return detail
    sleep(0.45)
    frame = capture_fn(context)
    words = ocr_fn(context, frame, (450, 580, 810, 130))
    return read_mp_detail_status(frame, words, bgr=True)


def _unique_model_label(label, title, catalog):
    """Only the manufacturer may be noisy. Reject any shared model or variant."""
    make, _, model = title.partition(" ")
    raw_make, _, raw_model = _norm_car_key(label).partition(" ")
    return bool(len(make) >= 6 and len(model) >= 5 and raw_model == model
                and "LEGO" not in title and "LEGO" not in raw_make
                and len(raw_make) == len(make)
                and sum(a != b for a, b in zip(raw_make, make)) <= 2
                and [t for t, _, _ in catalog if model in t] == [title])


def _same_ordered_card(before, after, card):
    """On a repeated OCR match, independently verify the complete card and tap area."""
    if before is None or not card.fully_visible or before.shape != (720, 1280, 3) or after.shape != before.shape:
        return False
    x, y, w, h = card.box
    tx, ty = card.safe_target
    if (w < 430 or h < 220 or x < 0 or y < 0 or x+w > 1280 or y+h > 720
            or not (x+40 <= tx < x+w-40 and y+35 <= ty < y+h-35)):
        return False
    if (x, y, w, h, True) not in _detect_visible_card_boxes(after):
        return False
    # Animated highlights on neighboring cards can flip the six page pixels.
    # Require aligned content at identity, rank, fuel and touch regions.
    for left, top, width, height, minimum in (
            (x, y, w, h, .99), (x+280, y+34, 150, 150, .985),
            (x+5, y+25, 120, 55, .995), (x+5, y+184, 90, 35, .995),
            (tx-40, ty-35, 80, 70, .995)):
        a = before[top:top+height, left:left+width]
        b = after[top:top+height, left:left+width]
        if a.std(axis=(0, 1)).max() < 8 or not cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0] >= minimum:
            return False
    return True


def select_mp_car_smart(
    context: Any,
    player_league: League,
    *,
    ensure_owned_filter: bool = True,
    auto_enable_td: bool = True,
    require_verified_fuel: bool = False,
    max_pages_per_league: int = 8,
    rank_catalog=None,
    selection_strategy: Mapping[str, Any] | None = None,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Select the best playable car with fuel across ``player_league`` down to BRONZE.

    Selection order per league:
      1. Optional fast reuse on the current viewport.
      2. Configured priority order, then descending current rating.
      3. Lower league fallback if allowed. Live rank must exceed 90% of CN maximum.

    Stops cleanly on the verified car detail screen (TouchDrive ON, fuel > 0,
    PLAY button confirmed, NOT Star-Up/Unlock). Never clicks Start Race.
    """
    sleep = cancellable_sleep(context, sleep)
    frame = capture_fn(context)
    if selected_league(frame) is None:
        return {
            "status": "not_on_car_list",
            "starts_race": False,
            "league": player_league.label,
            "star_up_skips": 0,
            "attempts": [],
        }

    toggled_owned = False
    if ensure_owned_filter and not is_owned_filter_enabled_visual(frame, bgr=True):
        pre_sig = pixel_fingerprint_2x3(frame, bgr=True)
        _tap(context, *MP_OWNED_TOGGLE_TAP_720P)
        toggled_owned = True
        # Wait for the game's async "Owned Only" filter refresh (which often resets
        # horizontal scroll all the way back to Bronze after ~0.8-1.5s) to settle
        # before capturing or OCRing any car cards.
        grid_changed = False
        stable_after_change = 0
        prev_sig = pre_sig
        for tick_idx in range(10):
            if _is_stopping(context):
                return {
                    "status": "stopped",
                    "starts_race": False,
                    "league": player_league.label,
                    "star_up_skips": 0,
                    "attempts": [],
                }
            sleep(0.35)
            frame = capture_fn(context)
            cur_sig = pixel_fingerprint_2x3(frame, bgr=True)
            if cur_sig != pre_sig:
                grid_changed = True
            if grid_changed:
                if cur_sig == prev_sig:
                    stable_after_change += 1
                    if stable_after_change >= 2 and is_owned_filter_enabled_visual(frame, bgr=True):
                        break
                else:
                    stable_after_change = 0
            elif tick_idx >= 3 and is_owned_filter_enabled_visual(frame, bgr=True):
                break
            prev_sig = cur_sig

    strat = dict(selection_strategy or {})
    leagues_map: Mapping[str, Sequence[str]] = strat.get("leagues") or {}
    name_aliases: Mapping[str, str] = strat.get("name_aliases") or {}
    ordered = strat.get("cross_page_priority") is True
    allow_fast_reuse = not ordered and bool(strat.get("zero_swipe_fast_reuse", True))
    allow_lower_fallback = bool(strat.get("allow_lower_league_fallback", True))

    attempts: list[dict[str, Any]] = []
    star_up_skips = 0

    def eligible_card(card, league, page):
        # Negative prefilter only. Never authorize a race on list OCR.
        if card.fuel_status != "HAS_OIL":
            return False
        skip = strat.get("_refill_skip")
        if skip and (card.rating == skip["rating"] or
                     (skip["title"] and _norm_car_key(card.vehicle_title) == skip["title"])):
            return False
        if rank_catalog and card.vehicle_title and card.rating:
            info = performance_gate(rank_catalog, card.vehicle_title, card.rating)
            if info["reason"] == "below_rank_floor":
                attempts.append(dict(league=league, page=page, card=card.to_dict(),
                                     strength=dict(reason="below_rank_floor", source="list"),
                                     performance=info))
                return False
        return True

    def _try_card(
        card: MPCardVisual,
        league_label: str,
        page_idx: int,
        *,
        expected_league: League | None = None,
        expected_sig: tuple[int, ...] | None = None,
        repeated_frame: np.ndarray | None = None,
        position_probe: bool = False,
    ) -> dict[str, Any] | str | None:
        nonlocal star_up_skips
        if _is_stopping(context):
            return "stopped"
        # Anti-stale-frame guard: verify the list hasn't shifted/reset during OCR
        if expected_league is not None or expected_sig is not None:
            fresh = capture_fn(context)
            if expected_league is not None and selected_league(fresh) != expected_league:
                return "viewport_shifted"
            if repeated_frame is not None:
                if position_probe and not clean_list(fresh):
                    return "position_obstructed"
                if not _same_ordered_card(repeated_frame, fresh, card):
                    return "ordered_resample"
            elif expected_sig is not None and pixel_fingerprint_2x3(fresh, bgr=True) != expected_sig:
                return "ordered_resample" if ordered else "viewport_shifted"
        if not _tap(context, *card.safe_target):
            if _is_stopping(context):
                return "stopped"
            return "card_click_failed" if position_probe else "viewport_shifted"
        det_frame = frame
        det = MPDetailStatus(False, None, False, None, None, None, None, False)
        # Fast-poll while the 3D vehicle detail screen fades in (up to ~2.2s)
        for wait_idx in range(7):
            if _is_stopping(context):
                return "stopped"
            sleep(0.40 if wait_idx == 0 else 0.30)
            det_frame = capture_fn(context)
            if is_blueprint_modal_open(det_frame, bgr=True):
                break
            if selected_league(det_frame) is not None and wait_idx < 3:
                continue
            det_words = ocr_fn(context, det_frame, (450, 580, 810, 130))
            det = read_mp_detail_status(
                det_frame,
                det_words,
                bgr=True,
                require_verified_fuel=require_verified_fuel,
            )
            if det.playable:
                break
            if det.blocked_by_star_up_or_unlock and not str(det.blocked_reason or "").startswith("currency_guard:"):
                break
            if wait_idx >= 3 and (
                det.blocked_by_star_up_or_unlock
                or (det.fuel_cur is not None and det.fuel_cur == 0)
                or (det.play_button_lit and det.touchdrive_on is not None)
            ):
                break
        # The bottom crop cannot distinguish a refill dialog from an empty
        # tank. Never send Back through a dimmed dialog.
        if not det.playable and is_modal_top_bar_dimmed(det_frame) and not is_blueprint_modal_open(det_frame):
            if _is_stopping(context):
                return "stopped"
            seen = ocr_fn(context, det_frame, (0, 0, 1280, 720))
            overlay = classify_common_popup(seen, frame=det_frame, allow_settlement=True)
            if overlay:
                return dict(status="detail_popup_guard", starts_race=False, attempts=attempts,
                            card=card.to_dict(), popup=overlay.kind.value)
        # Keep the report schema while leaving unobserved stars unknown.
        strength = dict(lit=None, total=None, reason=None, source="current_rank")
        strong = det.playable
        performance = None
        initial_title = None
        if det.playable and rank_catalog is not None:
            for _ in range(3):
                if _is_stopping(context):
                    return "stopped"
                fresh = capture_fn(context)
                full_words = ocr_fn(context, fresh, (0, 0, 1280, 720))
                overlay = classify_common_popup(full_words, frame=fresh, allow_settlement=True)
                if overlay:
                    return dict(status="detail_popup_guard", starts_race=False, attempts=attempts,
                                card=card.to_dict(), popup=overlay.kind.value)
                names, rank = detail_identity(full_words)
                title = " ".join(t for _, _, t in sorted(names))
                initial_title = _norm_car_key(title)
                performance = performance_gate(rank_catalog, title, rank)
                if performance["reason"] == "unknown_max_rank" and rank and card.rating == rank:
                    performance = performance_gate(rank_catalog, card.vehicle_title, rank)
                if performance["reason"] not in ("unknown_max_rank", "rating_unverified"):
                    break
                sleep(0.2)
            if performance["reason"]:
                strong = False
                strength = dict(strength, reason=performance["reason"])
        if det.playable and strong and auto_enable_td and det.touchdrive_on is False:
            det = ensure_touchdrive_on_detail(
                context,
                det,
                capture_fn=capture_fn,
                ocr_fn=ocr_fn,
                sleep=sleep,
            )
        attempts.append(
            {
                "league": league_label,
                "page": page_idx,
                "card": card.to_dict(),
                "detail": det.to_dict(),
                "strength": strength,
                "initial_detail_title": initial_title,
                "performance": performance,
            }
        )
        if det.playable and strong:
            return {
                "status": "selected_ready",
                "initial_detail_title": initial_title,
                "starts_race": False,
                "league": league_label,
                "page": page_idx,
                "card": card.to_dict(),
                "detail": det.to_dict(),
                "strength": strength,
                "performance": performance,
                "star_up_skips": star_up_skips,
                "attempts": attempts,
            }
        if det.blocked_by_star_up_or_unlock:
            star_up_skips += 1
        # Return to car list and poll until car-list league bar is settled (avoid swallowed taps)
        if is_blueprint_modal_open(det_frame, bgr=True):
            if not _tap(context, *MP_BLUEPRINT_CLOSE_TAP_720P):
                return "stopped" if _is_stopping(context) else "viewport_shifted"
            for _ in range(6):
                if _is_stopping(context):
                    return "stopped"
                sleep(0.30)
                if selected_league(capture_fn(context)) is not None:
                    sleep(0.20)
                    break
        elif selected_league(det_frame) is None:
            if not _tap(context, *MP_DETAIL_BACK_TAP_720P):
                return "stopped" if _is_stopping(context) else "viewport_shifted"
            for _ in range(6):
                if _is_stopping(context):
                    return "stopped"
                sleep(0.30)
                if selected_league(capture_fn(context)) is not None:
                    sleep(0.20)
                    break
        return None

    hint = strat.get("_position_hint")
    # 0. Fast 0-swipe check on current viewport when already inside player_league
    #    (skip right after toggling "Owned Only" because the filter often resets scroll)
    if allow_fast_reuse and not toggled_owned and selected_league(frame) == player_league:
        prio_list = list(leagues_map.get(player_league.label, ()))
        sig0 = pixel_fingerprint_2x3(frame, bgr=True)
        words0 = ocr_fn(context, frame, (0, 190, 1280, 480))
        vp0 = scan_mp_viewport(
            frame,
            ocr_words=words0,
            league_priorities=prio_list,
            name_aliases=name_aliases,
            bgr=True,
        )
        cards0 = filter_cards_left_of_divider(vp0["cards"], vp0["dividers"])
        fast_candidates = sorted(
            (c for c in cards0 if eligible_card(c, player_league.label, -1)),
            key=lambda c: _fuel_rank(c, strat, player_league.label),
            reverse=True,
        )
        for card in fast_candidates:
            res = _try_card(
                card,
                player_league.label,
                -1,
                expected_league=player_league,
                expected_sig=sig0,
            )
            if res == "stopped":
                return {
                    "status": "stopped",
                    "starts_race": False,
                    "league": player_league.label,
                    "star_up_skips": star_up_skips,
                    "attempts": attempts,
                }
            if res == "viewport_shifted":
                break
            if isinstance(res, dict):
                perf = res.get("performance") or {}
                if (hint and hint["league"] == player_league.label and is_owned_filter_enabled_visual(frame)
                        and perf.get("model") == hint["model"] and perf.get("rating") == hint["rating"]):
                    res["position_probe"] = dict(page=hint["page"], swipes=0, hit="current")
                    res["owned_anchor"] = True
                return res

    search_log = []

    def clean_list(image):
        return (not _is_stopping(context) and selected_league(image) == player_league
                and is_owned_filter_enabled_visual(image) and not is_modal_top_bar_dimmed(image)
                and not is_blueprint_modal_open(image, bgr=True))

    def locate_previous(hint, priorities, trace):
        # The current viewport may have survived settlement. Otherwise establish
        # the same right edge as the original search before counting drags.
        for stage in ("current", "offset", "settled"):
            current = stage == "current"
            if current and (not ordered or not strat.get("zero_swipe_fast_reuse", True)
                            or toggled_owned or not clean_list(frame)):
                continue
            if _is_stopping(context):
                return "stopped"
            if stage == "offset":
                before = capture_fn(context)
                if (selected_league(before) is None or is_modal_top_bar_dimmed(before)
                        or is_blueprint_modal_open(before, bgr=True)):
                    return "position_obstructed"
                anchor = anchor_league_right_end(context, player_league, capture_fn=capture_fn,
                                                 sleep=sleep, confirm_tab=True)
                if not anchor.get("anchored") or not anchor.get("via_next_tab"):
                    return None
                for _ in range(hint["page"]):
                    if _is_stopping(context):
                        return "stopped"
                    if not clean_list(capture_fn(context)):
                        return None
                    if not no_inertia_swipe(context, 240, MP_SAFE_SWIPE_Y_720P, 1020,
                                            MP_SAFE_SWIPE_Y_720P, sleep=sleep):
                        return "stopped" if _is_stopping(context) else "ordered_swipe_failed"
                    trace["swipes"] += 1
            if stage == "settled":
                # The first list OCR may see labels before the card borders
                # have settled. Re-read this viewport once without more input.
                sleep(.25)
                if _is_stopping(context):
                    return "stopped"
            fresh = capture_fn(context)
            if not clean_list(fresh):
                return None
            words = ocr_fn(context, fresh, (0, 190, 1280, 480))
            if _is_stopping(context):
                return "stopped"
            view = scan_mp_viewport(fresh, ocr_words=words, league_priorities=priorities,
                                    name_aliases=name_aliases, bgr=True)
            cards = view["cards"]
            if current:
                cards = filter_cards_left_of_divider(cards, view["dividers"])
            matches = [c for c in cards if c.fully_visible and c.rating in (None, hint["rating"])
                       and (performance_gate(rank_catalog, c.vehicle_title, c.rating).get("model") == hint["model"]
                            or _unique_model_label(c.vehicle_title, hint["model"], rank_catalog))]
            sample = dict(stage=stage, cards=len(cards), matches=len(matches))
            trace.setdefault("samples", []).append(sample)
            if len(matches) != 1:
                if not matches:
                    continue
                return None
            car = matches[0]
            sample.update(fuel=car.fuel_status, trial=car.is_event_free_try, priority=car.priority_index)
            if (car.is_event_free_try or car.fuel_status != "HAS_OIL"
                    or (ordered and car.priority_index != 0)
                    or any(c.priority_index is not None and c.fuel_status == "HAS_OIL"
                           and (car.priority_index is None or c.priority_index < car.priority_index) for c in cards)):
                return None
            result = _try_card(car, player_league.label, hint["page"],
                               expected_league=player_league, repeated_frame=fresh, position_probe=True)
            if result == "ordered_resample":
                sample["unstable"] = True
                if not current:
                    continue
                return None
            if result == "viewport_shifted":
                return None
            if isinstance(result, dict) and result["status"] == "selected_ready":
                perf = result["performance"]
                if perf["model"] != hint["model"] or perf["rating"] != hint["rating"]:
                    return "position_detail_changed"
                trace["hit"] = "current" if current else "offset"
                result["owned_anchor"] = True
            return result
        return None

    position = {}
    if (hint and rank_catalog and ensure_owned_filter and hint["league"] == player_league.label
            and 0 < hint["page"] < max_pages_per_league and is_owned_filter_enabled_visual(frame)):
        trace = dict(page=hint["page"], swipes=0, hit="miss")
        position["position_probe"] = trace
        previous = locate_previous(hint, leagues_map.get(player_league.label, ()), trace)
        if isinstance(previous, dict):
            return {**previous, **position}
        if previous or _is_stopping(context):
            return dict(status=previous or "stopped", starts_race=False, attempts=attempts, **position)
        # Do not anchor over an overlay after a failed probe.
        probe = capture_fn(context)
        if (selected_league(probe) is None or not is_owned_filter_enabled_visual(probe)
                or is_modal_top_bar_dimmed(probe)
                or is_blueprint_modal_open(probe, bgr=True)):
            return dict(status="position_obstructed", starts_race=False, attempts=attempts, **position)

    def ordered_search(target, priorities):
        # Track priority indices, never coordinates. A new pass anchors and
        # re-reads the list before trying a previously observed candidate.
        rejected = set()
        best = None
        for sweep in range(min(len(priorities) + 1, 5)):
            if _is_stopping(context):
                return "stopped"
            anchor = anchor_league_right_end(context, target, capture_fn=capture_fn, sleep=sleep, confirm_tab=True)
            if anchor.get("anchored") is False:
                return "stopped" if _is_stopping(context) else "ordered_anchor_unconfirmed"
            tracker = PageTracker(repeat_limit=2)
            seen = set()
            restart_after_detail = False
            for page in range(max_pages_per_league):
                if _is_stopping(context):
                    return "stopped"
                fresh = capture_fn(context)
                if selected_league(fresh) != target:
                    break
                sig = pixel_fingerprint_2x3(fresh, bgr=True)
                words = ocr_fn(context, fresh, (0, 190, 1280, 480))
                if _is_stopping(context):
                    return "stopped"
                vp = scan_mp_viewport(fresh, ocr_words=words, league_priorities=priorities,
                                      name_aliases=name_aliases, bgr=True)
                cards = vp["cards"]
                if page == 0 and anchor.get("via_next_tab"):
                    cards = filter_cards_left_of_divider(cards, vp["dividers"])
                candidates = sorted((c for c in cards if eligible_card(c, target.label, page)
                                     and c.priority_index is not None and c.priority_index not in rejected),
                                    key=lambda c: c.rank_sort_key(), reverse=True)
                seen.update(c.priority_index for c in candidates)
                search_log.append(dict(league=target.label, sweep=sweep, page=page,
                                       priorities=[c.priority_index for c in candidates]))
                for car in candidates:
                    idx = car.priority_index
                    if idx in rejected:
                        continue
                    first = next((i for i in range(len(priorities)) if i not in rejected), None)
                    if idx != first and (best is None or idx > best):
                        break
                    result = _try_card(car, target.label, page, expected_league=target, expected_sig=sig)
                    # A six-pixel fingerprint may change during card animation.
                    # Re-read the same candidate before any input. A submitted
                    # click, failed click or league change must never retry.
                    for retry in range(2):
                        if result != "ordered_resample":
                            break
                        search_log[-1]["resamples"] = retry + 1
                        sleep(.22)
                        if _is_stopping(context):
                            return "stopped"
                        updated = capture_fn(context)
                        if selected_league(updated) != target:
                            return "ordered_viewport_changed"
                        new_words = ocr_fn(context, updated, (0, 190, 1280, 480))
                        if _is_stopping(context):
                            return "stopped"
                        new_view = scan_mp_viewport(updated, ocr_words=new_words, league_priorities=priorities,
                                                    name_aliases=name_aliases, bgr=True)
                        visible = new_view["cards"]
                        if page == 0 and anchor.get("via_next_tab"):
                            visible = filter_cards_left_of_divider(visible, new_view["dividers"])
                        matches = [c for c in visible if c.priority_index == idx]
                        if (len(matches) != 1 or not _norm_car_key(car.vehicle_title)
                                or _norm_car_key(matches[0].vehicle_title) != _norm_car_key(car.vehicle_title)
                                or matches[0].rating != car.rating or not eligible_card(matches[0], target.label, page)):
                            return "ordered_viewport_changed"
                        result = _try_card(matches[0], target.label, page,
                                           expected_league=target, repeated_frame=updated)
                    if result == "ordered_resample":
                        return "ordered_viewport_changed"
                    if result == "viewport_shifted":
                        return "ordered_viewport_changed"
                    if result is not None:
                        if isinstance(result, dict):
                            result["owned_anchor"] = bool(anchor.get("via_next_tab") and
                                                          is_owned_filter_enabled_visual(fresh))
                        return result
                    rejected.add(idx)
                    best = None
                    # A detail rejection can recenter the list. Drop every
                    # coordinate, keep only rejected indices and re-anchor.
                    if _is_stopping(context):
                        return "stopped"
                    if selected_league(capture_fn(context)) != target:
                        return "ordered_viewport_changed"
                    restart_after_detail = True
                    search_log[-1]["rejected_index"] = idx
                    break
                if restart_after_detail:
                    break
                if tracker.observe((), frame=fresh, bgr=True) in (
                        SelectionStatus.PAGE_STALLED, SelectionStatus.PAGE_REVISITED):
                    break
                if page + 1 < max_pages_per_league:
                    before = capture_fn(context)
                    if selected_league(before) != target:
                        return "ordered_viewport_changed"
                    if not no_inertia_swipe(context, 240, MP_SAFE_SWIPE_Y_720P, 1020,
                                            MP_SAFE_SWIPE_Y_720P, sleep=sleep):
                        return "stopped" if _is_stopping(context) else "ordered_swipe_failed"
            if restart_after_detail:
                if len(rejected) == len(priorities):
                    return None
                continue
            remaining = seen - rejected
            if best is not None and best not in remaining:
                return "ordered_relocation_failed"
            if not remaining:
                return None
            best = min(remaining)
        return "ordered_search_limit"

    min_rank = 0 if allow_lower_fallback else int(player_league)
    for rank_idx in range(int(player_league), min_rank - 1, -1):
        if _is_stopping(context):
            return {
                "status": "stopped",
                "starts_race": False,
                "league": player_league.label,
                "star_up_skips": star_up_skips,
                "attempts": attempts,
            }
        target_league = League(rank_idx)
        prio_list = list(leagues_map.get(target_league.label, ()))
        if ordered:
            if not prio_list:
                continue
            chosen = ordered_search(target_league, prio_list)
            if isinstance(chosen, dict):
                return {**chosen, "ordered_search": search_log, **position}
            if chosen is not None:
                return dict(status=chosen, starts_race=False, league=target_league.label,
                            star_up_skips=star_up_skips, attempts=attempts, ordered_search=search_log)
            if selected_league(capture_fn(context)) is None:
                return dict(status="not_on_car_list", starts_race=False, league=target_league.label,
                            star_up_skips=star_up_skips, attempts=attempts, ordered_search=search_log)
            continue
        anchor = anchor_league_right_end(context, target_league, capture_fn=capture_fn, sleep=sleep)
        tracker = PageTracker(repeat_limit=2)

        for page in range(max_pages_per_league):
            if _is_stopping(context):
                return {
                    "status": "stopped",
                    "starts_race": False,
                    "league": player_league.label,
                    "star_up_skips": star_up_skips,
                    "attempts": attempts,
                }
            frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
            cur_lg = selected_league(frame)
            if cur_lg != target_league:
                break
            page_sig = pixel_fingerprint_2x3(frame, bgr=True)
            words = ocr_fn(context, frame, (0, 190, 1280, 480))
            vp = scan_mp_viewport(
                frame,
                ocr_words=words,
                league_priorities=prio_list,
                name_aliases=name_aliases,
                bgr=True,
            )
            cards: list[MPCardVisual] = vp["cards"]
            if page == 0 and anchor.get("via_next_tab"):
                cards = filter_cards_left_of_divider(cards, vp["dividers"])

            oil_cards = sorted(
                (c for c in cards if eligible_card(c, target_league.label, page)),
                key=lambda c: _fuel_rank(c, strat, target_league.label),
                reverse=True,
            )

            for card in oil_cards:
                res = _try_card(
                    card,
                    target_league.label,
                    page,
                    expected_league=cur_lg,
                    expected_sig=page_sig,
                )
                if res == "stopped":
                    return {
                        "status": "stopped",
                        "starts_race": False,
                        "league": player_league.label,
                        "star_up_skips": star_up_skips,
                        "attempts": attempts,
                    }
                if res == "viewport_shifted":
                    break
                if isinstance(res, dict):
                    return {**res, **position, "owned_anchor": bool(anchor.get("via_next_tab")
                            and is_owned_filter_enabled_visual(frame))}

            stall = tracker.observe((), frame=frame, bgr=True)
            if stall in (SelectionStatus.PAGE_STALLED, SelectionStatus.PAGE_REVISITED):
                break
            # Swipe finger left-to-right along safe gap to scan lower-rating cars toward the left
            no_inertia_swipe(context, 240, MP_SAFE_SWIPE_Y_720P, 1020, MP_SAFE_SWIPE_Y_720P, sleep=sleep)

    return {
        "status": "no_playable_car_found",
        "ordered_search": search_log,
        "starts_race": False,
        "league": player_league.label,
        "star_up_skips": star_up_skips,
        "attempts": attempts,
    }


MP_INTRO_START_TAP_720P: tuple[int, int] = (1110, 650)
MP_DETAIL_START_RACE_TAP_720P: tuple[int, int] = (1110, 650)
MP_SETTLEMENT_CONTINUE_TAP_720P: tuple[int, int] = (1090, 655)


def _enter_car_list_from_intro(
    context: Any,
    *,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[bool, np.ndarray]:
    """Tap Intro '开始' and wait cleanly up to ~15s for Car List to load without spam-tapping."""
    sleep = cancellable_sleep(context, sleep)
    if not _tap(context, *MP_INTRO_START_TAP_720P):
        return False, capture_fn(context)
    frame = capture_fn(context)
    # Intro and the live Start button share coordinates. Never repeat on colour alone.
    for _ in range(60):
        if _is_stopping(context):
            return False, frame
        sleep(0.25)
        frame = capture_fn(context)
        if selected_league(frame) is not None:
            return True, frame
    return False, frame


def _home_icon(frame, template):
    if template is None or frame.shape != (720, 1280, 3):
        return False
    region = frame[:60, 1220:]
    _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED))
    h, w = template.shape[:2]
    return (score >= .94 and abs(x-7) <= 2 and abs(y-7) <= 2
            and cv2.absdiff(region[y:y+h, x:x+w], template).mean() < 14)


def _return_via_home(context, root, frame, *, capture_fn, ocr_fn, sleep):
    """Exit a nested page only via the verified white home icon, never a blind Back."""
    path = root / "resource/image/navigation/home.png"
    if not path.is_file():
        path = root / "assets/resource/image/navigation/home.png"
    if not path.is_file() or _is_stopping(context):
        return frame
    template = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
    if template is None or template.shape != (46, 47, 3):
        return frame
    for _ in range(2):
        if not _home_icon(frame, template) or _is_stopping(context):
            return frame
        words = ocr_fn(context, frame, (0, 0, 1280, 720))
        lobby = read_mp_lobby_status(words, frame=frame)
        if (lobby.on_intro_screen and lobby.league is not None
                or mp_navigation_blocked(frame, words)
                or classify_common_popup(words, frame=frame, allow_settlement=True)
                or _is_stopping(context)):
            return frame
        frame = capture_fn(context)
    if _home_icon(frame, template) and not mp_navigation_blocked(frame):
        if _tap(context, 1250, 30):
            for _ in range(10):
                sleep(.25)
                if _is_stopping(context):
                    break
                frame = capture_fn(context)
                if not _home_icon(frame, template):
                    sleep(.6)
                    if not _is_stopping(context):
                        frame = capture_fn(context)
                    break
    return frame


def _navigate_home_to_classic_intro(
    context: Any,
    words: Sequence[Mapping[str, Any]],
    *,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[np.ndarray, list[dict[str, Any]], MPLobbyStatus]:
    """Navigate from the game Home / Multiplayer Hub to Classic Series Intro (stopping at Intro!).

    Works across both 3-card weekday and 4-card weekend hub layouts without skipping
    the Intro screen so league, rating, milestone score, and currencies are always read.
    """
    def _find_box(word_list: Sequence[Mapping[str, Any]], kws: Sequence[str], *, y_lo: float = 0, y_hi: float = 720, x_hi: float = 1280) -> tuple[int, int] | None:
        for row in word_list:
            txt = str(row.get("text", "")).strip()
            if not txt or not any(k in txt for k in kws):
                continue
            box = row.get("box")
            if isinstance(box, (list, tuple)) and len(box) == 4:
                cx = float(box[0]) + float(box[2]) / 2.0
                cy = float(box[1]) + float(box[3]) / 2.0
                if y_lo <= cy <= y_hi and cx <= x_hi:
                    return int(round(cx)), int(round(cy))
        return None

    sleep = cancellable_sleep(context, sleep)
    cur_frame = capture_fn(context)
    cur_words = ocr_fn(context, cur_frame, (0, 0, 1280, 720)) if not _is_stopping(context) else []
    for _step in range(3):
        if _is_stopping(context):
            break
        if (mp_navigation_blocked(cur_frame, cur_words)
                or classify_common_popup(cur_words, frame=cur_frame, allow_settlement=True)):
            return cur_frame, cur_words, MPLobbyStatus(False, None, "guard")
        if selected_league(cur_frame) is not None:
            return cur_frame, cur_words, MPLobbyStatus(False, None, "car_list_already", None, None, None)
        lobby = read_mp_lobby_status(cur_words)
        if lobby.on_intro_screen:
            return cur_frame, cur_words, lobby

        # 1. If on Multiplayer Hub (3-card or 4-card weekend), click the Classic Series card
        classic_xy = _find_box(cur_words, ("经典系列赛", "世界系列赛", "CLASSIC"), y_lo=320, y_hi=580, x_hi=560)
        if classic_xy is not None:
            if not _tap(context, classic_xy[0], max(240, classic_xy[1] - 40)):
                break
            for _ in range(16):
                if _is_stopping(context):
                    break
                sleep(0.50)
                cur_frame = capture_fn(context)
                if selected_league(cur_frame) is not None:
                    return cur_frame, cur_words, MPLobbyStatus(False, None, "car_list_entered", None, None, None)
                cur_words = ocr_fn(context, cur_frame, (0, 0, 1280, 720))
                lobby = read_mp_lobby_status(cur_words)
                if lobby.on_intro_screen:
                    return cur_frame, cur_words, lobby
            continue

        # 2. If on another Home tab, click the bottom "多人 / 多人游戏" tab and wait for Hub to appear
        mp_tab_xy = _find_box(cur_words, ("多人", "MULTIPLAYER"), y_lo=610, y_hi=720)
        if mp_tab_xy is not None:
            if not _tap(context, mp_tab_xy[0], mp_tab_xy[1]):
                break
            for _ in range(6):
                if _is_stopping(context):
                    break
                sleep(0.50)
                cur_frame = capture_fn(context)
                if selected_league(cur_frame) is not None:
                    return cur_frame, cur_words, MPLobbyStatus(False, None, "car_list_entered", None, None, None)
                cur_words = ocr_fn(context, cur_frame, (0, 0, 1280, 720))
                if (
                    read_mp_lobby_status(cur_words).on_intro_screen
                    or _find_box(cur_words, ("经典系列赛", "世界系列赛", "CLASSIC"), y_lo=320, y_hi=580, x_hi=560)
                    is not None
                ):
                    break
            continue
        break

    return cur_frame, cur_words, read_mp_lobby_status(cur_words)


def _attempt_self_heal_to_mp(
    context: Any,
    *,
    evidence: dict | None = None,
    dynamic_reward_picker: Callable[[list[dict[str, Any]]], int | None] | None = None,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Bounded recovery, with no implicit network retries or blind pipeline launch."""
    sleep = cancellable_sleep(context, sleep)
    for _ in range(4):
        if _is_stopping(context):
            return False
        frame = capture_fn(context)
        if mp_navigation_blocked(frame):
            # Never tap top-left Back (Pause button!) while mid-race; let race finish naturally
            sleep(2.0)
            continue
        if selected_league(frame) is not None:
            return True
        pop_out = dismiss_common_popups(
            context,
            max_rounds=3,
            stop_on_spend=True,
            allow_settlement=True,
            allow_free_refill=False,
            allow_watch_ad=False,
            dynamic_reward_picker=dynamic_reward_picker,
            capture_fn=capture_fn,
            ocr_fn=ocr_fn,
            sleep=sleep,
        )
        if pop_out.aborted or pop_out.handoff_kind or pop_out.stop_reason == "max_rounds_reached" or _is_stopping(context):
            if evidence is not None:
                evidence["recovery_guard"] = pop_out.to_dict()
            return False
        frame = capture_fn(context)
        if selected_league(frame) is not None:
            return True
        words = ocr_fn(context, frame, (0, 0, 1280, 720))
        if mp_navigation_blocked(frame, words):
            return False
        if read_mp_lobby_status(words).on_intro_screen:
            return True
        # Try clean OCR Home/Hub -> Classic Intro navigation before falling back to Back taps
        nav_frame, _nav_words, nav_lobby = _navigate_home_to_classic_intro(
            context,
            words,
            capture_fn=capture_fn,
            ocr_fn=ocr_fn,
            sleep=sleep,
        )
        if nav_lobby.on_intro_screen or selected_league(nav_frame) is not None:
            return True
        # Unknown screens can have a pause button at the Back coordinate.
        sleep(1.0)
    return False


# Pulse phases of the red double-down symbol, with a dark border.
# Keep the gap between the chevrons and the missing vertical stem.
_LOSS_MASKS = tuple(np.array([[int(c) for c in f"{row:016b}"] for row in rows], np.uint8)
                    for rows in (
    (0, 0, 0x300c, 0x381c, 0x3c3c, 0x1e7c, 0x0ff8, 0x07f0, 0x17e4, 0x3bcc,
     0x3d9c, 0x3e3c, 0x1f78, 0x0ff8, 0x07f0, 0x03e0, 0x01c0, 0, 0),
    (0, 4, 0x300c, 0x381c, 0x3e3c, 0x1f7c, 0x1ff8, 0x0ff0, 0x07e0, 0x13e0,
     0x198c, 0x1e3c, 0x0e38, 0x0770, 0x03e0, 0x0180, 0, 0, 0),
    (0, 0, 0, 0, 0, 0, 0x0620, 0x03c0, 0x11c4, 0x388c,
     0x3c1c, 0x3e3c, 0x1f78, 0x0ff8, 0x07f0, 0x03e0, 0x01c0, 0, 0)))


def _lit_loss_symbol(frame):
    b, g, r = cv2.split(frame[568:594, 328:357].astype(np.int16))
    ink = ((r-g > 55) & (r-b > 30)).astype(np.uint8)
    return any(float(cv2.matchTemplate(ink, mask, cv2.TM_CCOEFF_NORMED).max()) >= .88
               for mask in _LOSS_MASKS)


def _next_loss_frame(context, reference, *, capture_fn, sleep):
    """Sample through a chevron pulse, never through a changed result panel."""
    for _ in range(7):
        if _is_stopping(context):
            return None
        frame = capture_fn(context)
        if _is_stopping(context) or frame.shape != reference.shape or mp_navigation_blocked(frame):
            return None
        for x, y, w, h in ((45, 569, 282, 25), (358, 570, 26, 23), (279, 614, 163, 60),
                           (910, 610, 270, 70)):
            roi = np.s_[y:y+h, x:x+w]
            if cv2.absdiff(frame[roi], reference[roi]).mean() > 3:
                return None
        if _lit_loss_symbol(frame):
            return frame
        sleep(.09)
    return None


def _verified_loss_result(frame, words, before, *, repeat=False):
    """Disambiguate a red double chevron read as yen inside the score line only."""
    if type(before) is not int or frame.shape != (720, 1280, 3):
        return None
    labels = set()
    score = None
    for i, w in enumerate(words):
        text = w.get("text", "").strip()
        if not text or float(w.get("confidence", 0)) < .85 or len(w.get("box") or []) != 4:
            continue
        x, y, width, height = w["box"]
        if text == "你的排名" and 30 <= x <= 55 and 557 <= y <= 578:
            labels.add("rank")
        if text == "你的用时" and 260 <= x <= 300 and 604 <= y <= 632:
            labels.add("time")
        if text == "继续" and 1010 <= x <= 1050 and 620 <= y <= 646:
            labels.add("continue")
        separator = r"[￥¥]?" if repeat else r"[￥¥]"
        match = re.fullmatch(r"评级分[：:]([1-4],?\d{3})" + separator + r"([1-9]\d?)", text)
        if match and 162 <= x <= 183 and 558 <= y <= 574 and 365 <= x+width <= 405 and height <= 38:
            after, loss = int(match[1].replace(",", "")), int(match[2])
            if after + loss != before or score is not None:
                return None
            score = i, after, loss
    if len(labels) != 3 or score is None:
        return None
    # Both red Vs must be present in the one narrow gap between the
    # white rating and the red loss. A price elsewhere is never edited.
    if not _lit_loss_symbol(frame):
        return None
    blue, green, red = frame[610:680, 910:1180].mean(axis=(0, 1))
    if blue > 55 or green < 215 or red < 155:
        return None
    i, after, loss = score
    for j, w in enumerate(words):
        if j != i and re.search(r"[$¥￥€£]|购买|支付|充值|点券|消耗|蓝币|补油|加油|取消|BUY|PAY|SPEND|CANCEL",
                                str(w.get("text", "")).upper()):
            return None
    normalized = list(words)
    normalized[i] = {**words[i], "text": f"评级分：{after}下降{loss}"}
    det = classify_common_popup(normalized, frame=frame, allow_settlement=True)
    if (not det or det.kind != CommonPopupKind.SETTLEMENT_CONTINUE
            or det.reason != "bottom_right_settlement_continue"
            or det.action != PopupActionKind.CLICK_TARGET or not det.target
            or not (1020 <= det.target[0] <= 1100 and 630 <= det.target[1] <= 680)):
        return None
    return det, after, loss


def _finish_identity(words):
    """Require the player's placement and clock, not the winner's at the top."""
    ranks, times = [], []
    for word in words:
        if len(word.get("box") or []) != 4 or word.get("confidence", 0) < .90:
            continue
        x, y, _, _ = word["box"]
        text = word["text"].strip()
        if 24 <= x <= 75 and 590 <= y <= 645 and re.fullmatch(r"第[1-8]", text):
            ranks.append(text)
        if 260 <= x <= 305 and 632 <= y <= 665 and re.fullmatch(r"\d\d:[0-5]\d[.:]\d{3}", text):
            times.append(text)
    if len(ranks) == len(times) == 1:
        return ranks[0], times[0]
    return None


def _clipped_card_match(words, selection, catalog):
    """Confirm a clipped make and a single O/0 OCR error against exact detail text."""
    names, rating = detail_identity(words)
    card, expected = selection["card"], selection["performance"]
    if (not rating or rating != card.get("rating") or rating != expected["rating"]
            or len(names) != 2):
        return False
    (by, _, make), (my, _, model) = sorted(names)
    make, model = _norm_car_key(make), _norm_car_key(model)
    title = make + " " + model
    if not (105 <= by < 132 <= my <= 162 and title == expected["model"] and len(model) >= 7):
        return False
    raw = _norm_car_key(card.get("vehicle_title"))
    # List labels can be cropped on both sides. Require independent full
    # detail reads and reject every shared model fragment, including variants.
    if selection.get("initial_detail_title") == title:
        for offset, char in enumerate(raw):
            if char != " ":
                continue
            brand, part = raw[:offset], raw[offset + 1:]
            if (len(brand) >= 4 and brand in make and len(make) - len(brand) <= 3
                    and len(part.replace(" ", "")) >= 7 and part in model
                    and len(model) - len(part) <= 2
                    and [t for t, _, _ in catalog if part in t] == [title]):
                return True
    prefix, suffix = raw[:-len(model)].rstrip(), raw[-len(model):]
    if not (len(prefix) >= 7 and raw == prefix + " " + suffix):
        return False
    differences = [(a, b) for a, b in zip(suffix, model) if a != b]
    if differences not in ([("0", "O")], [("O", "0")]):
        return False
    if not make.startswith(prefix):
        # Noisy make plus O/0 on the list. Require a unique make prefix,
        # exact full name on both detail reads and the same score on all three.
        if (selection.get("initial_detail_title") != title or "LEGO" in title
                or len(model) < 8 or not make.startswith(prefix[:3])
                or len(prefix) > len(make) or not prefix.replace(" ", "").isalpha()
                or any(t.startswith(prefix[:3]) and not t.startswith(make + " ")
                       for t, _, _ in catalog)):
            return False
    matches = [t for t, _, _ in catalog if model.replace("0", "O") in t.replace("0", "O")]
    return matches == [title]


def _repeated_detail_zero_match(words, selection, catalog):
    """Only a repeated zero embedded in a word on an otherwise exact nameplate."""
    names, rating = detail_identity(words)
    card, expected = selection["card"], selection["performance"]
    if (len(names) != 2 or not rating or rating != card.get("rating")
            or rating != expected["rating"] or expected.get("reason")):
        return False
    (by, _, brand), (my, _, model) = sorted(names)
    brand, model = _norm_car_key(brand), _norm_car_key(model)
    if (not (105 <= by < 132 <= my <= 162) or not brand or len(model) < 8
            or brand + " " + model != selection.get("initial_detail_title")):
        return False
    corrected, count = re.subn(r"(?<=[A-Z])0(?=[A-Z])", "O", model)
    title = brand + " " + corrected
    if count != 1 or title != expected["model"] or title != _norm_car_key(card.get("vehicle_title")):
        return False
    # Reject competing variants, including entries whose digits are intentional.
    key = corrected.replace("0", "O").replace(" ", "")
    matches = [t for t, _, _ in catalog if key in t.replace("0", "O").replace(" ", "")]
    return matches == [title]


def _missing_card_rank_match(words, selection, catalog):
    """Require the exact, unique model on the card and two full detail reads."""
    card, expected = selection["card"], selection["performance"]
    names, rating = detail_identity(words)
    if card.get("rating") is not None or not rating or rating != expected["rating"] or len(names) != 2:
        return False
    (by, _, make), (my, _, model) = sorted(names)
    make, model = _norm_car_key(make), _norm_car_key(model)
    title = make + " " + model
    raw = _norm_car_key(card.get("vehicle_title"))
    # A list card can lose the final make glyph and its score together.
    # Restrict this exception to repeated full details, never list targeting.
    clipped_make = (len(make) >= 8 and len(model) >= 7 and "LEGO" not in title
                    and raw == make[:-1] + " " + model)
    return bool(105 <= by < 132 <= my <= 162 and make and len(model) >= 5
                and title == expected["model"] == selection.get("initial_detail_title")
                and ((len(raw) == len(model) + 2 and raw[1:] == " " + model)
                     or clipped_make
                     or _unique_model_label(raw, title, catalog))
                and [t for t, _, _ in catalog if model in t] == [title])


def _scroll_fragment(words, selection, catalog):
    """One independently readable, catalog-unique slice of a scrolling model."""
    names, rating = detail_identity(words)
    card, expected = selection["card"], selection["performance"]
    title = expected["model"]
    if (not rating or rating != card.get("rating") or rating != expected["rating"]
            or _norm_car_key(card.get("vehicle_title")) != title or len(names) != 2):
        return None
    (by, _, brand), (my, _, part) = sorted(names)
    brand, part = _norm_car_key(brand), _norm_car_key(part)
    if not (105 <= by < 132 <= my <= 162 and brand and title.startswith(brand + " ")):
        return None
    model = title[len(brand) + 1:].replace(" ", "")
    part = part.replace(" ", "")
    if len(part) < 8 or model.count(part) != 1 or len(part) == len(model):
        return None
    # Include other manufacturers, LEGO and special editions in the ambiguity check.
    if [t for t, _, _ in catalog if part in t.replace(" ", "")] != [title]:
        return None
    return brand, model, part


def _scroll_pair(previous, current):
    if not previous or not current or previous[:2] != current[:2]:
        return False
    model = current[1]
    left, right = sorted((previous[2], current[2]), key=model.index)
    a, b = model.index(left), model.index(right)
    # The leading glyph can already be offscreen. Require two distinct offsets,
    # the entire suffix and a substantial exact overlap, never fuzzy spelling.
    return a <= 1 and a < b and a + len(left) >= b + 4 and model.endswith(right)


def _verify_detail(frame, words, selection):
    """Compare independent detail OCR to the selected card before authorizing a race."""
    detail = read_mp_detail_status(frame, words, require_verified_fuel=True)
    previous = selection["detail"]
    card = selection["card"]
    names, rating = detail_identity(words)
    name = _norm_car_key(" ".join(t for _, _, t in sorted(names)))
    before = _norm_car_key(card.get("vehicle_title"))
    def key(text):
        return re.sub(r"\s+", "", text)

    title_ok = bool(name and before and min(len(key(name)), len(key(before))) >= 3
                    and (key(name) in key(before) or key(before) in key(name)))
    # Card OCR can fragment the manufacturer. Accept an exact full model line
    # only together with the same independent performance rating.
    model = _norm_car_key(" ".join(t for y, x, t in sorted(names) if 132 <= y <= 162))
    model_and_rating = bool(rating and rating == card.get("rating") and len(key(model)) >= 4
                            and (before == model or before.endswith(" " + model)))
    title_ok = title_ok or model_and_rating
    evidence = dict(detail.to_dict(), rating=rating, title_match=title_ok,
                    model_and_rating_match=model_and_rating)
    if (not detail.playable or not detail.play_button_text or detail.touchdrive_on is not True
            or previous.get("touchdrive_on") is not True):
        return "unsafe_detail", evidence
    if (detail.fuel_cur, detail.fuel_max) != (previous.get("fuel_cur"), previous.get("fuel_max")):
        return "fuel_changed", evidence
    if card.get("rating") and rating and card["rating"] != rating:
        return "rating_changed", evidence
    if before and name and not title_ok:
        return "vehicle_changed", evidence
    if not title_ok and not (rating and rating == card.get("rating")):
        return "vehicle_unverified", evidence
    return None, evidence


def strategy_decision(catalog, rec, enabled, allowed):
    if not enabled:
        return None, "disabled"
    if not rec.city:
        return None, "city_unknown"
    if not rec.matched or not rec.track:
        return None, "track_unknown"
    if rec.method == "known_city_unlisted_track":
        return None, "alias_unresolved"
    doc = catalog.get(rec.city, rec.track, allowed_statuses=None, allow_leaf_fallback=False)
    if doc is None:
        return None, "strategy_missing"
    if doc.get("status") not in allowed:
        return None, "status_excluded"
    return doc, "matched"


class _MPStop(Exception):
    pass


class _MatchInterrupted(Exception):
    """Leave the pre-race reader before any popup input."""


class _MPBlocked(Exception):
    """Interrupt a reader without submitting another Start."""


def _loading_grid_colour_only(frame, words, det, *, event_car_score=None):
    """A blue opponent car can overlap the payment ROI. Only allow passive waiting."""
    if (det.kind != CommonPopupKind.FORBIDDEN_PURCHASE
            or not det.currency_verdict or not is_mp_track_banner_lit(frame)):
        return False
    if det.reason != "forbidden_purchase_no_safe_dismiss" and not (
            event_car_score and det.reason == "forbidden_purchase_close_x"
            and loading_paint(frame, words, det.target, event_car_score)):
        return False
    proof = det.currency_verdict.evidence
    if (not proof.get("right_blue_token_hit") or any(proof.get(key) for key in (
            "visual_hit", "matched_keywords", "has_currency_symbol", "left_is_cancel", "right_looks_like_price"))):
        return False
    footer = False
    columns = set()
    for w in words:
        text = str(w.get("text", "")).upper().replace(" ", "")
        if re.search(r"购买|消耗|点券|充值|支付|蓝币|花费|补油|礼包|加油|确认|取消|确定|补充|使用|"
                     r"[￥¥€£$]|BUY|PAY|PURCHASE|SPEND|REFILL|VOUCHER|CONFIRM|CANCEL|TOKEN", text):
            return False
        if w.get("confidence", 0) < .8 or len(w.get("box") or ()) != 4:
            continue
        x, y, width, height = w["box"]
        if (960 <= x <= 1100 and 630 <= y <= 685
                and text.startswith(("正在载入比赛", "LOADINGRACE"))):
            footer = True
        if (re.fullmatch(r"[1-5],\d{3}", text) and 40 <= width <= 100 and 14 <= height <= 36
                and (475 <= y <= 505 or 590 <= y <= 620)):
            for col in (70, 380, 685, 990):
                if abs(x-col) < 30:
                    columns.add(col)
    return footer and len(columns) >= 3


def _interruption(frame, words):
    # A loading caption can remain visible behind a server dialog. Do not
    # enable normal reward/guide actions on this path.
    return classify_common_popup(words, frame=frame, allow_generic_close_x=False,
                                 inspect_loading_overlay=True)


def _explicit_control(frame, words, kind):
    """Return only a labelled retry/resume button, never a fallback coordinate."""
    if frame.shape != (720, 1280, 3) or is_race_hud_alive(frame, bgr=True).alive:
        return None
    text = "".join(str(w.get("text", "")) for w in words).replace(" ", "").upper()
    if re.search(r"购买|蓝币|点券|支付|充值|消耗|补油|加油|广告|花费|￥|¥|\$|BUY|PAY|REFILL|SPEND", text):
        return None
    if kind == CommonPopupKind.SERVER_ERROR:
        if not any(name in text for name in ("服务器错误", "未能找到对手", "SERVERERROR", "NOOPPONENTSWEREFOUND")):
            return None
        return _match_error_x(frame)
    if kind == CommonPopupKind.CONNECTION_ERROR:
        if (not is_modal_top_bar_dimmed(frame)
                or not re.search(r"连接失败|连接错误|连接中断|无法连接|CONNECTIONERROR|CONNECTIONFAILED", text)):
            return None
        labels = {"重试", "RETRY", "重新连接", "RECONNECT"}
        bounds = (440, 405, 840, 606)
    elif kind == CommonPopupKind.IN_RACE_PAUSE_MENU:
        if not is_in_race_pause_menu_visual(frame) or not any(t in text for t in ("退出比赛", "QUIT")):
            return None
        labels = {"继续比赛", "返回游戏", "恢复游戏", "RESUME"}
        bounds = (960, 175, 1220, 258)
    else:
        return None
    targets = []
    for w in words:
        if str(w.get("text", "")).strip().upper() not in labels:
            continue
        box = w.get("box")
        if not box or len(box) != 4 or w.get("confidence", 1) < .85:
            return None
        x, y = round(box[0] + box[2]/2), round(box[1] + box[3]/2)
        if not (bounds[0] <= x <= bounds[2] and bounds[1] <= y <= bounds[3]):
            return None
        targets.append((x, y))
    return targets[0] if len(targets) == 1 else None


def _verified_interrupt_target(context, frame, words, kind, *, capture_fn, ocr_fn):
    det = _interruption(frame, words)
    if not det or det.kind != kind:
        return None
    first = _explicit_control(frame, words, kind)
    if first is None or _is_stopping(context):
        return None
    second = capture_fn(context)
    if _is_stopping(context):
        return None
    read = ocr_fn(context, second, (0, 0, 1280, 720))
    det = _interruption(second, read)
    if not det or det.kind != kind or _is_stopping(context):
        return None
    point = _explicit_control(second, read, kind)
    if not point or max(abs(a-b) for a,b in zip(first, point)) > 6:
        return None
    fresh = capture_fn(context)
    if _is_stopping(context) or _explicit_control(fresh, read, kind) != point:
        return None
    x, y = point
    delta = cv2.absdiff(second, fresh)
    if delta[y-30:y+30, x-90:x+90].mean() > 2 or delta[150:660, 150:1240].mean() > 3:
        return None
    return point


def _match_error_x(frame):
    # Only the observed error (3) layout. Never use the generic fallback point.
    if frame.shape != (720, 1280, 3):
        return None
    b, g, r = cv2.split(frame[211:278, 1030:1130])
    if np.count_nonzero((r > 185) & (g < 75) & (b < 155)) < 800:
        return None
    pt = find_modal_pink_close_x(frame)
    if pt and 1068 <= pt[0] <= 1098 and 233 <= pt[1] <= 259 and not is_race_hud_alive(frame, bgr=True).alive:
        return pt
    return None


def _conversion_transition(det, words):
    """Recognize a fading duplicate-card notice for passive observation only."""
    if (not det or det.kind != CommonPopupKind.FORBIDDEN_PURCHASE
            or det.reason != "unresolved_spend_overlay" or det.action != PopupActionKind.ABORT_SAFE):
        return False
    # Include even low-confidence text. Any additional offer or unrecognized
    # caption invalidates this narrow signature. Never supply a tap target.
    lines = [re.sub(r"\s+", "", str(w.get("text", ""))) for w in words]
    if not {"红币", "蓝币", "继续"}.issubset(lines):
        return False
    caption = "".join(lines)
    notice = "你获得了满级车辆的额外图纸，或重复的独特奖励。多余的卡牌将被兑换为红币。"
    title = "你获得了这些奖励" if "你获得了这些奖励" in caption else "你获得了这些"
    for label in (notice, "红币", "蓝币", "继续", title):
        if label not in caption:
            return False
        caption = caption.replace(label, "", 1)
    return bool(re.fullmatch(r"[0-9,+]*[0-9]", caption))


def _rejection_code(det):
    lines = [re.sub(r"\s", "", line).translate(str.maketrans("（[）]", "(())")).upper()
             for line in det.observed_text]
    if "服务器错误" in lines and "无法在服务器上执行操作(3)" in lines:
        return "server_3"
    if "未能找到对手" in lines or "NOOPPONENTSWEREFOUND" in lines:
        return "no_opponents"
    return None


def _verify_match_error(context, frame, capture_fn, ocr_fn, code="server_3"):
    for _ in range(2):
        if _is_stopping(context) or not _match_error_x(frame):
            return None
        words = ocr_fn(context, frame, (0, 0, 1280, 720))
        det = _interruption(frame, words)
        if _is_stopping(context) or not det or det.kind != CommonPopupKind.SERVER_ERROR:
            return None
        text = re.sub(r"\s", "", "".join(str(w.get("text", "")) for w in words)).upper()
        if re.search(r"购买|蓝币|点券|支付|充值|消耗|补油|加油|确认|确定|广告|花费|￥|¥|\$|BUY|PAY|REFILL|SPEND", text):
            return None
        if not code or _rejection_code(det) != code:
            return None
        previous = frame
        frame = capture_fn(context)
    # OCR can take a second. Require the modal, including text, to remain still.
    if not _is_stopping(context) and cv2.absdiff(previous[208:512, 150:1130], frame[208:512, 150:1130]).mean() < 1:
        return _match_error_x(frame)
    return None


# Static OCR nodes avoid cloning the 92k-entry package pipeline for every read.
_MP_OCR_NODES = {
    (686, 12, 106, 36): "MPReadEntryToken",
    (0, 0, 1280, 720): "MPReadFull",
    (450, 580, 810, 130): "MPReadDetail",
    (590, 0, 450, 65): "MPReadCurrency",
    (0, 190, 1280, 480): "MPReadList",
    (115, 50, 540, 115): "MPReadBanner",
}


def run_mp_repeatable_loop(
    context: Any,
    root: Path,
    strategy_catalog: RaceStrategyCatalog,
    *,
    max_rounds: int = 1,
    allow_start_race: bool = False,
    allowed_statuses: tuple[str, ...] = ("scouted", "verified_live"),
    use_track_strategy: bool = True,
    player_league_override: League | None = None,
    ensure_owned_filter: bool = True,
    auto_enable_td: bool = True,
    wait_for_icons: bool = False,
    enable_aerial_guard: bool = True,
    smart_drive_fallback: bool = True,
    track_detect_timeout_s: float = 55.0,
    max_race_duration_s: float = 220.0,
    max_consecutive_errors: int = 3,
    dismiss_attempts: int = 5,
    selection_strategy: Mapping[str, Any] | None = None,
    car_selection_mode: str = "smart_priority",
    custom_priority_cars: str | Sequence[str] | None = None,
    zero_swipe_fast_reuse: bool | None = None,
    allow_lower_league_fallback: bool | None = None,
    stop_rule: str = "none",
    stop_target_league: League | str | None = None,
    stop_target_rating: int | None = None,
    stop_target_milestone: int | None = None,
    stop_target_rank: int | None = None,
    dynamic_reward_mode: str = "avoid_red_trade",
    dynamic_reward_slot: int = 1,
    dynamic_reward_cars: str | Sequence[str] | None = None,
    record_race_tape: bool = True,
    upload_race_tape_enabled: bool = False,
    upload_race_tape_url: str | None = None,
    emit_gui_log: bool = True,
    unmatched_log_path: Path | None = None,
    stats_path: Path | None = None,
    race_tape_path: Path | None = None,
    daily_binding: str | None = None,
    continuation: dict | None = None,
    track_active: bool = False,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
    race_runner_fn: Callable[..., Any] | None = None,
    series: EventSession | None = None,
) -> dict[str, Any]:
    """Repeatable all-9-league Classic Multiplayer loop with 261-track Strategy v2 + fallback.

    Default ``allow_start_race=False`` stops safely on the verified detail screen
    (TouchDrive ON, fuel > 0, PLAY confirmed, NOT Star-Up/Unlock/Refill).
    When ``allow_start_race=True``, executes matchmaking track recognition across
    all 261 tracks, runs TouchDrive Strategy v2 (or visual smart-drive fallback
    while logging unrecognized CN track names for alias backfill), safely clears
    post-race settlement popups without ever spending blue tokens, evaluates
    optional league/rating/milestone/rank auto-stop rules, records live session
    statistics + anonymized race tapes, emits GUI progress logs, and self-heals
    transient glitches across multi-round runs.
    """
    debug = root / "debug"
    if series is not None:
        if continuation or daily_binding or track_active or player_league_override is not None or upload_race_tape_enabled:
            raise ValueError("event sessions cannot inherit classic bindings or uploads")
        debug = debug / series.mode
    extra_tracks = load_multiplayer_extra_tracks(root / "data/sources/multiplayer_tracks.json")
    recognizer = TrackRecognizer(strategy_catalog, extra_tracks=extra_tracks)
    log_path = unmatched_log_path or (debug / "mp_unmatched_tracks.jsonl")
    live_stats_path = stats_path or (debug / "mp_session_stats.json")
    tape_path = race_tape_path or (debug / "race_tapes/mp_tapes.jsonl")
    base_car_strategy = (
        dict(selection_strategy)
        if selection_strategy is not None
        else load_mp_car_selection_strategy(root)
    )
    car_strategy = build_effective_car_strategy(
        base_car_strategy,
        car_selection_mode=car_selection_mode,
        custom_priority_cars=custom_priority_cars,
        zero_swipe_fast_reuse=zero_swipe_fast_reuse,
        allow_lower_league_fallback=allow_lower_league_fallback,
    )
    configure_fuel_policy(car_strategy)
    ranks = max_rank_catalog(root)
    reward_picker = build_dynamic_reward_picker(
        dynamic_reward_mode,
        dynamic_reward_slot,
        preferred_cars=dynamic_reward_cars,
    )
    target_league_enum = _coerce_league(stop_target_league)

    stats = MPSessionStats()
    session = live_stats_path.parent / "sessions" / stats.session_id
    events = session / "events.jsonl"
    rounds: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    target = max(1, int(max_rounds))
    budget = max(0, int(max_consecutive_errors)) if allow_start_race else 0
    max_attempts = target + 2 * budget
    if continuation:
        max_attempts = min(max_attempts, continuation["attempt_limit"])
    errors = 0
    sleep = cancellable_sleep(context, sleep)
    capture, recognize = capture_fn, ocr_fn
    full = (0, 0, 1280, 720)
    network = (CommonPopupKind.SERVER_ERROR.value, CommonPopupKind.CONNECTION_ERROR.value)
    rule = str(stop_rule or "none").strip().lower()

    # Session-local only. Never import another account's progress by looking
    # up the most recent file or treating an emulator port as player identity.
    progress_path = session / "progress.json"

    def checkpoint(phase, *, reason=None):
        if not allow_start_race:
            return True
        current = rounds[-1] if rounds else {}
        snapshot = dict(
            version=1, session_id=stats.session_id, phase=phase, reason=reason,
            mode=series.mode if series else "classic_mp",
            target=target, completed=stats.matches_completed,
            remaining=target - stats.matches_completed, starts=stats.start_operations,
            attempt=len(rounds), attempt_limit=max_attempts,
            consecutive_errors=errors, error_limit=budget,
            start_attempted=current.get("start_attempted", False),
            result_confirmed=current.get("result_confirmed", False),
            returned=current.get("returned", False),
            stop_rule=rule, stop_reason=current.get("stop_reason"),
            fuel_policy=car_strategy["fuel_policy"], leagues=car_strategy["leagues"],
            binding=daily_binding, parent_session=(continuation or {}).get("parent"),
            blue_tokens_latest=stats.blue_tokens_latest,
        )
        return persist("progress", atomic_json, progress_path, snapshot) is not None

    def check():
        if _is_stopping(context):
            raise _MPStop

    last_read = None
    decision_frame = None
    def checked_capture(ctx):
        nonlocal last_read, decision_frame
        last_read = None
        check()
        frame = capture(ctx)
        check()
        decision_frame = frame
        return frame

    def checked_ocr(ctx, frame, roi):
        nonlocal last_read
        check()
        if recognize is ocr_roi and last_read and last_read[0] is frame and last_read[1] == roi:
            return last_read[2]
        node = _MP_OCR_NODES.get(roi)
        if recognize is ocr_roi and node and hasattr(ctx, "run_recognition"):
            detail = ctx.run_recognition(node, frame)
            words = ([dict(text=item.text, confidence=float(item.score), box=list(item.box))
                      for item in detail.all_results] if detail else [])
        else:
            words = recognize(ctx, frame, roi)
        check()
        last_read = (frame, roi, words)
        return words

    io = dict(capture_fn=checked_capture, ocr_fn=checked_ocr, sleep=sleep)

    def persist(label, func, *args):
        try:
            return func(*args)
        except Exception as exc:
            problem = dict(operation=label, error=type(exc).__name__, attempt=len(rounds))
            diagnostics.append(problem)
            print(f"[MP] {label}: {type(exc).__name__}", flush=True)
            return None

    last_popup = None

    def event(name, **fields):
        nonlocal last_popup
        if name == "popup":
            last_popup = fields["kind"]
        if allow_start_race:
            track = (rounds[-1].get("recognized_track") or {}) if rounds else {}
            snapshot = stats.to_dict()
            snapshot.update(phase=fields.get("status", name), popup=last_popup,
                            track=track.get("canonical_key") if track.get("in_strategy_catalog") else None)
            persist("status", atomic_json, live_stats_path.parent / "mp_status.json", snapshot)
        event_log("MPR", 1, "checkpoint", stage=name, attempt=len(rounds))
        persist("event", append_event, events, dict(event=name, attempt=len(rounds),
                ts=time.strftime("%Y-%m-%dT%H:%M:%S"), **fields))

    def log(message):
        _emit_mp_gui_log(context, f"[多人] {message}", enabled=emit_gui_log)

    def balance(stage, frame, words):
        samples = []
        coin_values = []
        for index in range(4):
            if index:
                sleep(0.12)
                frame = checked_capture(context)
                words = checked_ocr(context, frame, (590, 0, 450, 65))
            cur = parse_top_bar_currencies(words, frame=frame)
            value = cur["blue_tokens"]
            samples.append(value)
            coin_values.append(cur["coins"])
            if value is not None and samples[-2:] == [value, value]:
                jump = stats.blue_tokens_latest is not None and abs(value - stats.blue_tokens_latest) >= 1000
                if (not jump and value >= 1000) or samples[-3:] == [value] * 3:
                    break
        coins = coin_values[-1] if coin_values[-1] == coin_values[-2] else None
        stats.observe_currencies(coins=coins, readings=samples, stage=stage)
        event("balance", snapshot=stats.balance_snapshots[-1])
        return bool(stats.balance_changes and stats.balance_changes[-1] < 0)

    def observe(lobby):
        stats.observe_lobby(league=lobby.league.label if lobby.league is not None else None,
                            rating=lobby.rating, milestone_score=lobby.milestone_score,
                            rank_position=lobby.rank_position)
        return check_mp_stop_condition(
            stop_rule=rule, league=lobby.league, rating=lobby.rating,
            milestone_score=lobby.milestone_score, rank_position=lobby.rank_position,
            target_league=target_league_enum, target_rating=stop_target_rating,
            target_milestone=stop_target_milestone, target_rank=stop_target_rank,
        )

    def recover(reason, point=None):
        nonlocal errors
        check()
        if errors >= budget or len(rounds) >= max_attempts:
            return False
        errors += 1
        stats.record_restart(reason)
        if not checkpoint("recovering", reason=reason):
            return False
        check()
        event("recovery", reason=reason, consecutive=errors)
        if point:
            current = checked_capture(context)
            observed = checked_ocr(context, current, full)
            kind = CommonPopupKind(row["popup_outcome"]["handoff_kind"])
            verified = _verified_interrupt_target(context, current, observed, kind,
                                                  capture_fn=checked_capture, ocr_fn=checked_ocr)
            if not verified:
                row["recovery_guard"] = "network_overlay_changed"
                return False
            if not _tap(context, *verified):
                return False
            sleep(1.2)
        ok = _attempt_self_heal_to_mp(context, evidence=row, dynamic_reward_picker=reward_picker, **io)
        row["recovered"] = ok
        check()
        return ok

    def prepare():
        frame = checked_capture(context)
        if len(rounds) == 1 and recognize is ocr_roi:
            # Model initialization and full-screen OCR are both synchronous. Split
            # them with a Stop checkpoint and retain this first sample for audit.
            first = checked_ocr(context, frame, (686, 12, 106, 36))
            event("entry_sample", **parse_top_bar_currencies(first, frame=frame))
            frame = checked_capture(context)
            frame = _return_via_home(context, root, frame, **io)
            check()
        elif len(rounds) > 1 and (rounds[-2].get("reselect_unreadable_card") or car_strategy.get("_refill_skip")):
            frame = _return_via_home(context, root, frame, **io)
            check()
        if mp_navigation_blocked(frame):
            return "race_in_progress"
        if selected_league(frame) is None:
            # A blank animation frame between result and rewards is not a clean lobby.
            transitioning = False
            for _ in range(9):
                pop = dismiss_common_popups(context, max_rounds=dismiss_attempts, allow_settlement=True, stop_on_spend=True,
                                            dynamic_reward_picker=reward_picker, **io)
                stats.record_popups_dismissed(pop.handled_count)
                for detection in pop.detections:
                    event("popup", kind=detection.get("kind"))
                    if detection.get("pass_close"):
                        event("season_pass", outcome=detection["pass_close"], target=detection["target"])
                check()
                if pop.aborted or pop.handoff_kind or pop.stop_reason == "max_rounds_reached":
                    row["popup_outcome"] = pop.to_dict()
                    if not pop.aborted and pop.handoff_kind in network and pop.detections:
                        point = pop.detections[-1].get("target")
                        if point:
                            row["network_target"] = point
                            return "network_error"
                    return "stopped_popup_guard"
                # The popup classifier just read this clean frame. Never reuse it after a tap.
                frame = last_read[0] if recognize is ocr_roi and last_read and last_read[1] == full else checked_capture(context)
                transitioning = transitioning or bool(pop.handled_count)
                if not transitioning or selected_league(frame) is not None:
                    break
                if not pop.handled_count:
                    current = checked_ocr(context, frame, full)
                    if read_mp_lobby_status(current).on_intro_screen:
                        break
                    if any(k in str(w.get("text")) for w in current for k in ("多人", "经典系列赛", "TOUCHDRIVE")):
                        break
                sleep(0.45)
            else:
                return "popup_budget_exhausted"
        # Always probe again after a round/recovery. A selected tab is not a player rank.
        for step in range(3):
            listed = selected_league(frame)
            if listed is not None:
                row["initial_list_league"] = listed.label
                if not _tap(context, *MP_DETAIL_BACK_TAP_720P):
                    return "intro_back_failed"
                for _ in range(12):
                    sleep(0.35)
                    frame = checked_capture(context)
                    if selected_league(frame) is None:
                        words = checked_ocr(context, frame, full)
                        if read_mp_lobby_status(words).on_intro_screen:
                            break
                else:
                    return "intro_probe_failed"
            words = checked_ocr(context, frame, full)
            lobby = read_mp_lobby_status(words, frame=frame)
            if not lobby.on_intro_screen:
                detail = read_mp_detail_status(frame, words)
                if detail.touchdrive_on is not None and detail.fuel_cur is not None:
                    if not _tap(context, *MP_DETAIL_BACK_TAP_720P):
                        return "detail_back_failed"
                    for _ in range(10):
                        sleep(0.35)
                        frame = checked_capture(context)
                        if selected_league(frame) is not None:
                            break
                        probe = checked_ocr(context, frame, full)
                        if classify_common_popup(probe, frame=frame, allow_settlement=True):
                            return "stopped_popup_guard"
                        if read_mp_lobby_status(probe).on_intro_screen:
                            break
                    else:
                        return "detail_back_timeout"
                    continue
                frame, words, lobby = _navigate_home_to_classic_intro(context, words, **io)
                if not lobby.on_intro_screen:
                    if selected_league(frame) is not None:
                        continue
                    return "intro_navigation_failed"
            required = {"target_rank": lobby.rank_position, "target_rating": lobby.rating,
                        "series_full": lobby.milestone_score,
                        "series_full_or_legend": True if lobby.league == League.LEGEND else lobby.milestone_score,
                        "target_milestone": lobby.milestone_score, "league_or_rank": lobby.rank_position,
                        "league_and_rank": lobby.rank_position}
            if lobby.league is None or required.get(rule, True) is None:
                if step < 2:
                    sleep(0.35)
                    frame = checked_capture(context)
                    continue
                return "league_unknown" if lobby.league is None else "stop_metric_unknown"
            row.update(lobby=lobby.to_dict(), player_league=lobby.league.label)
            hit, reason = observe(lobby)
            if balance("intro", frame, words):
                return "balance_decreased"
            skip = car_strategy.get("_refill_skip")
            if skip and (stats.balance_snapshots[-1]["blue_tokens"] != skip["balance"]
                         or lobby.league.label != skip["league"]):
                return "refill_state_changed"
            if continuation and stats.matches_completed == 0 and (
                    lobby.league.label != continuation["league"] or lobby.rating != continuation["rating"]
                    or stats.balance_snapshots[-1]["blue_tokens"] != continuation["balance"]):
                return "resume_mismatch"
            if hit:
                row["stop_reason"] = reason
                return "stopped_target_reached"
            # Recheck after slow OCR. Detail and Intro share identical Start coordinates.
            fresh = checked_capture(context)
            fresh_words = checked_ocr(context, fresh, full)
            refreshed = read_mp_lobby_status(fresh_words, frame=fresh)
            if (not refreshed.on_intro_screen or refreshed.league != lobby.league
                    or (rule in ("series_full", "series_full_or_legend")
                        and refreshed.milestone_score != lobby.milestone_score)
                    or read_mp_detail_status(fresh, fresh_words).touchdrive_on is not None
                    or classify_common_popup(fresh_words, frame=fresh, allow_settlement=True)):
                return "intro_changed"
            hit, reason = observe(refreshed)
            if hit:
                row["stop_reason"] = reason
                return "stopped_target_reached"
            entered, frame = _enter_car_list_from_intro(context, capture_fn=checked_capture, sleep=sleep)
            if not entered or selected_league(frame) is None:
                return "car_list_entry_failed"
            row["list_league"] = selected_league(frame).label
            return None
        return "intro_probe_failed"

    def dismiss_refill(frame, words, stage):
        if row.get("refill_close"):
            return "stopped_popup_guard"
        failure = close_verified_refill(context, frame, words, **io)
        check()
        row["refill_close"] = failure or "verified_x_only"
        event("refill_close", stage=stage, outcome=row["refill_close"])
        if failure:
            return "stopped_popup_guard"
        stats.record_popups_dismissed()
        if row["start_attempted"]:
            # A dismissed dialog is not evidence that the server rejected Start.
            return "result_unknown"
        card = row["selection"]["card"]
        balance_before = stats.balance_snapshots[-1]["blue_tokens"] if stats.balance_snapshots else None
        if (not card.get("rating") or balance_before is None or car_strategy.get("_refill_skip")
                or pending_rejection is not None or not allow_start_race or errors >= budget
                or len(rounds) >= max_attempts):
            return "refill_closed"
        car_strategy.pop("_position_hint", None)
        car_strategy.pop("_fuel_hint", None)
        car_strategy["_refill_skip"] = dict(title=_norm_car_key(card.get("vehicle_title")),
                                            rating=card["rating"], league=row["player_league"],
                                            balance=balance_before)
        log("已关闭补充弹窗，重新核对段位和余额后换车")
        return "refill_reselect"

    def settle():
        nonlocal errors
        candidate = None
        popup_attempts = 0
        chest_continue = False
        conversion = None
        for observation in range(56):
            # A late result can first reach the lobby on frame 30 (or 48).
            # Give the existing stable-return checks up to eight passive frames.
            limit = 48 if row.get("promotion_chest") else 30
            passive = observation >= limit
            if passive and (observation >= limit + 8 or not row["result_confirmed"]
                            or (not candidate and not popup_attempts)):
                break
            row["settlement_observations"] = observation + 1
            sleep(0.60 if candidate else 0.32)
            frame = checked_capture(context)
            if is_race_hud_alive(frame, bgr=True).alive:
                candidate = None
                continue
            words = checked_ocr(context, frame, full)
            det = classify_common_popup(words, frame=frame, allow_settlement=True,
                                        dynamic_reward_picker=reward_picker)
            if (chest_continue and row["result_confirmed"] and stats.blue_tokens_latest is not None
                    and _conversion_transition(det, words)):
                conversion = det
                row["conversion_wait"] = 0
                event("promotion_conversion_wait")
                candidate = None
            chest_continue = False
            if conversion:
                # After this guard the rest of settlement is strictly read-only.
                # A persistent prompt, new popup or missing balance cannot count.
                row["conversion_wait"] += 1
                if (row["conversion_wait"] > 6 or (det and not _conversion_transition(det, words))
                        or mp_navigation_blocked(frame, words)):
                    row["popup_outcome"] = (det or conversion).to_dict()
                    return "stopped_popup_guard"
                if det or not (series.returned(frame, words) if series
                               else read_mp_lobby_status(words, frame=frame).on_intro_screen):
                    candidate = None
                    continue
            if passive and det:
                row["popup_outcome"] = det.to_dict()
                return "stopped_popup_guard"
            if series and not passive and not conversion and series.promotion_reward(row, frame, words, det):
                event("trial_first_league_reward")
                candidate = None
                stats.record_popups_dismissed()
                continue
            if det and det.reason == "reward_spend_overlay" and row["race_finished"]:
                summary = row["race_summary"]
                confirmed = row["result_confirmed"] and summary.get("stop_reason") == "screen:result"
                # The HUD can vanish at the finish line before the results UI
                # renders. Only the settlement OCR below may confirm a result.
                identity = _finish_identity(words) if (
                    row["entered"] and summary.get("stop_reason") == "hud_absent_after_race"
                    and (summary.get("accepted_progress") or 0) >= 99) else None
                before = (row.get("lobby") or {}).get("rating")
                first = None
                if confirmed or identity:
                    lit = frame if _lit_loss_symbol(frame) else _next_loss_frame(
                        context, frame, capture_fn=checked_capture, sleep=sleep)
                    if lit is not None:
                        first = _verified_loss_result(lit, words, before)
                        if first and lit is not frame:
                            fresh_words = checked_ocr(context, lit, full)
                            verified = _verified_loss_result(lit, fresh_words, before, repeat=True)
                            if (not verified or verified[1:] != first[1:]
                                    or (identity and _finish_identity(fresh_words) != identity)):
                                first = None
                if first:
                    sleep(.25)
                    second_frame = _next_loss_frame(context, lit, capture_fn=checked_capture, sleep=sleep)
                    if second_frame is None:
                        row["popup_outcome"] = det.to_dict()
                        return "stopped_popup_guard"
                    second_words = checked_ocr(context, second_frame, full)
                    second = _verified_loss_result(second_frame, second_words, before, repeat=True)
                    if (second and first[1:] == second[1:]
                            and (confirmed or _finish_identity(second_words) == identity)
                            and not is_race_hud_alive(second_frame, bgr=True).alive):
                        last = _next_loss_frame(context, second_frame, capture_fn=checked_capture, sleep=sleep)
                        if last is None or not _verified_loss_result(last, second_words, before, repeat=True):
                            row["popup_outcome"] = det.to_dict()
                            return "stopped_popup_guard"
                        frame, words, det = second_frame, second_words, second[0]
                        event("rating_loss_verified", before=before, after=second[1], loss=second[2])
            if det:
                if popup_attempts >= 30:
                    return "settlement_timeout"
                popup_attempts += 1
                event("popup", kind=det.kind.value)
                candidate = None
            if det and det.kind == CommonPopupKind.REFILL_MODAL:
                if series:
                    row["popup_outcome"] = det.to_dict()
                    return "stopped_popup_guard"
                outcome = dismiss_refill(frame, words, "settlement")
                if outcome == "result_unknown" and row["result_confirmed"]:
                    continue
                return outcome
            if det and det.reason == DAILY_AD_CHECK:
                failure = close_verified_daily_ad(context, frame, **io)
                event("daily_ad", outcome=failure or "verified_x_only")
                check()
                if failure:
                    row.update(popup_outcome=det.to_dict(), popup_failure=failure)
                    return "stopped_popup_guard"
                stats.record_popups_dismissed()
                continue
            if det and det.reason == PASS_UNLOCK_CHECK:
                failure = close_verified_pass_unlock(context, frame, det, **io)
                event("season_pass", outcome=failure or "verified_x_only", target=det.target)
                check()
                if failure:
                    row.update(popup_outcome=det.to_dict(), popup_failure=failure)
                    return "stopped_popup_guard"
                stats.record_popups_dismissed()
                continue
            if det and det.kind == CommonPopupKind.SEASON_UPDATE_CAROUSEL:
                pop = dismiss_common_popups(context, max_rounds=1, allow_settlement=True,
                                            stop_on_spend=True, expected_kind=det.kind, **io)
                check()
                if pop.aborted or pop.handoff_kind or pop.handled_count != 1:
                    row["popup_outcome"] = pop.to_dict()
                    return "stopped_popup_guard"
                stats.record_popups_dismissed()
                continue
            if det and det.kind == CommonPopupKind.IN_RACE_PAUSE_MENU:
                # Only the active driver can resume and reacquire the HUD.
                return "stopped_popup_guard"
            if det and (det.action in (PopupActionKind.ABORT_SAFE, PopupActionKind.HANDOFF_CALLER)
                        or det.kind in (CommonPopupKind.FORBIDDEN_PURCHASE, CommonPopupKind.REFILL_MODAL,
                                        CommonPopupKind.DISCONNECTED_RESULT)):
                row["popup_outcome"] = det.to_dict()
                if det.action == PopupActionKind.HANDOFF_CALLER and det.kind.value in network and det.target:
                    if errors >= budget:
                        return "network_retry_exhausted"
                    point = _verified_interrupt_target(context, frame, words, det.kind,
                                                       capture_fn=checked_capture, ocr_fn=checked_ocr)
                    if not point:
                        return "stopped_popup_guard"
                    errors += 1
                    stats.record_restart(f"settlement:{det.kind.value}")
                    event("settlement_network", consecutive=errors)
                    if not _tap(context, *point):
                        return "network_click_failed"
                    sleep(1.2)
                    continue
                return "stopped_popup_guard"
            text = "".join(str(w.get("text", "")) for w in words if w.get("confidence", 1) >= 0.7).upper()
            if (row["result_confirmed"] and not row.get("promotion_observed")
                    and "晋级奖励" in text and "晋级宝箱" in text):
                row["promotion_observed"] = True
                event("promotion_observed")
            if ("比赛奖励" in text or "总金币" in text) and not row.get("reward_animation_waited"):
                row["reward_animation_waited"] = True
                sleep(0.65)
                continue
            reward = parse_settlement_rewards(words)
            if ("比赛奖励" in text or "RACEREWARDS" in text or "你的用时" in text
                    or "YOURTIME" in text or (reward["race_time"] and reward["finish_rank"])):
                if any(v is not None for v in reward.values()) or ("总金币" in text and "比赛奖励" in text):
                    first_result = not row["result_confirmed"]
                    row["result_confirmed"] = True
                    if "settlement_ocr" not in row["result_evidence"]:
                        row["result_evidence"].append("settlement_ocr")
                    if first_result and not checkpoint("result_seen"):
                        return "progress_write_failed"
                row["settlement_rewards"].update({k: v for k, v in reward.items() if v is not None})
            if det:
                if det.action == PopupActionKind.CHECK_AND_CONFIRM:
                    failure = confirm_popup(context, det, dynamic_reward_picker=reward_picker, **io)
                    if failure:
                        row["popup_failure"] = failure
                        return "stopped_popup_guard"
                elif det.action in (PopupActionKind.CLICK_TARGET, PopupActionKind.CLICK_CLOSE_X) and det.target:
                    if series and det.kind == CommonPopupKind.SETTLEMENT_CONTINUE:
                        if not series.ready_to_continue(row, frame, words, det.target):
                            continue
                    if series and det.kind == CommonPopupKind.STAR_UP_OR_UNLOCK_CAR:
                        return "stopped_popup_guard"
                    if not _tap(context, *det.target):
                        return "settlement_click_failed"
                    chest_continue = (row.get("promotion_chest")
                                      and det.kind == CommonPopupKind.SETTLEMENT_CONTINUE)
                else:
                    return "settlement_action_unknown"
                stats.record_popups_dismissed()
                if (det.reason == "settlement_congrats_free_rewards" and row["result_confirmed"]
                        and "蓝币" in text):
                    # The title fades before the token card. A capture 374 ms
                    # after Continue still showed the card without its title.
                    # Wait for the transition, then apply the full guard again.
                    event("token_reward_exit_wait")
                    sleep(1.2)
                    check()
                if (det.kind == CommonPopupKind.SETTLEMENT_CONTINUE and "你的用时" in text
                        and "你的排名" in text):
                    # Give a submitted standings transition time to settle. The
                    # next observation still runs the complete popup guard.
                    sleep(2.4)
                continue
            if series:
                lobby = series.returned(frame, words)
                page = "intro" if lobby else None
            else:
                lobby = read_mp_lobby_status(words, frame=frame)
                listed = selected_league(frame)
                page = "intro" if lobby.on_intro_screen else ("list" if listed is not None else None)
            if not page:
                candidate = None
                # Never tap to skip an animation. Wait for normal popup and
                # return checks even when a transient lobby preceded it.
                if (not passive and row.get("promotion_observed") and not row.get("promotion_chest")
                        and "你获得了这些奖励" in text and "点击任意位置跳过" in text):
                    row["promotion_chest"] = True
                    event("promotion_chest")
                continue
            # A late milestone can cover the intro within a fraction of a second.
            # Verify again before and after the currency-only crops, including on
            # the final round when no subsequent prepare() will see the overlay.
            if candidate != page:
                candidate = page
                event("return_candidate", page=page)
                sleep(0.65)
                continue
            if balance("post_race", frame, words):
                return "balance_decreased"
            if conversion and stats.balance_snapshots[-1]["blue_tokens"] is None:
                row["popup_outcome"] = conversion.to_dict()
                return "stopped_popup_guard"
            sleep(0.35)
            fresh = checked_capture(context)
            fresh_words = checked_ocr(context, fresh, full)
            overlay = classify_common_popup(fresh_words, frame=fresh, allow_settlement=True,
                                            dynamic_reward_picker=reward_picker)
            if conversion and (overlay or mp_navigation_blocked(fresh, fresh_words)):
                row["popup_outcome"] = (overlay or conversion).to_dict()
                return "stopped_popup_guard"
            if overlay and overlay.reason in (PASS_UNLOCK_CHECK, DAILY_AD_CHECK):
                candidate = None
                continue
            if overlay and (overlay.action in (PopupActionKind.ABORT_SAFE, PopupActionKind.HANDOFF_CALLER)
                            or overlay.kind in (CommonPopupKind.FORBIDDEN_PURCHASE, CommonPopupKind.REFILL_MODAL)):
                row["popup_outcome"] = overlay.to_dict()
                return "stopped_popup_guard"
            if series:
                latest = series.returned(fresh, fresh_words)
                stable = bool(latest and latest == lobby and stats.balance_snapshots[-1]["blue_tokens"] is not None)
            else:
                lobby = read_mp_lobby_status(fresh_words, frame=fresh)
                stable = lobby.on_intro_screen if page == "intro" else selected_league(fresh) == listed
            if overlay or not stable or is_race_hud_alive(fresh, bgr=True).alive:
                event("return_interrupted", page=page)
                candidate = None
                continue
            if series:
                series.observe(lobby, stats, row)
                row["post_lobby"] = lobby.to_dict()
            elif lobby.on_intro_screen:
                hit, reason = observe(lobby)
                row["post_lobby"] = lobby.to_dict()
                if hit:
                    row["stop_reason"] = reason
            row.update(returned=True, return_page=page, settled=row["result_confirmed"])
            return "completed" if row["settled"] else "result_unknown"
        return "settlement_timeout"

    def detail_check(sel, key):
        if series:
            row[key], frame, words = series.verify()
            row["selection"]["strength"] = series.observed_stars()
            return None, frame, words
        # During the button's pulse even a readable PLAY can be dark. Observe
        # again without clicking. Do not retry a guard, rating or fuel conflict.
        previous = None
        for index in range(8):
            frame = checked_capture(context)
            words = checked_ocr(context, frame, full)
            det = classify_common_popup(words, frame=frame, allow_settlement=True)
            if det and det.kind == CommonPopupKind.REFILL_MODAL:
                return dismiss_refill(frame, words, key), frame, words
            if det:
                row["popup_outcome"] = det.to_dict()
                return "stopped_popup_guard", frame, words
            failure, evidence = _verify_detail(frame, words, sel)
            row[key] = evidence
            if failure == "vehicle_changed" and _missing_card_rank_match(words, sel, ranks):
                evidence.update(title_match=True, repeated_detail_match=True)
                failure = None
            if failure == "vehicle_changed" and _clipped_card_match(words, sel, ranks):
                evidence.update(title_match=True, clipped_card_match=True)
                failure = None
            if failure == "vehicle_changed" and _repeated_detail_zero_match(words, sel, ranks):
                evidence.update(title_match=True, repeated_detail_zero=True)
                failure = None
            if failure == "vehicle_changed":
                fragment = _scroll_fragment(words, sel, ranks)
                if _scroll_pair(previous, fragment):
                    evidence.update(title_match=True, scrolling_pair=[previous[2], fragment[2]])
                    failure = None
                previous = fragment
            else:
                previous = None
            # A scrolling nameplate can start halfway through the model.
            # Require a fresh match, with no contradictory performance rating.
            if failure in ("vehicle_changed", "vehicle_unverified") and index < 7:
                event("identity_retry", stage=key, reason=failure)
                sleep(0.1 if previous else 0.4)
                continue
            # A pulsing button may temporarily lose both lime pixels and
            # OCR. Only observe again on the same vehicle, never tap here.
            label = (evidence["play_button_text"] or "").upper()
            same_car = evidence["title_match"] or (
                evidence["rating"] is not None and evidence["rating"] == sel["card"].get("rating")
            ) or (failure == "unsafe_detail" and _missing_card_rank_match(words, sel, ranks))
            if not failure:
                performance = sel["performance"]
                if not evidence["rating"] and index < 3:
                    sleep(0.2)
                    continue
                if evidence["rating"] != performance["rating"]:
                    return "rating_changed", frame, words
                names, _ = detail_identity(words)
                current = performance_gate(ranks, " ".join(t for _, _, t in sorted(names)), evidence["rating"])
                if current.get("model") and current["model"] != performance["model"]:
                    return "vehicle_changed", frame, words
                if current["reason"] == "unknown_max_rank":
                    current = performance_gate(ranks, performance["model"], evidence["rating"])
                evidence["performance"] = current
                if current["reason"]:
                    return current["reason"], frame, words
            if (failure != "unsafe_detail" or not same_car or evidence["blocked_reason"]
                    or evidence["touchdrive_on"] is not True or (label and label not in _DETAIL_PLAY_TOKENS)
                    or not evidence["fuel_cur"] or evidence["fuel_cur"] != sel["detail"]["fuel_cur"]
                    or index == 7):
                return failure, frame, words
            event("play_unlit", stage=key)
            sleep(0.20)

    pending_rejection = None
    last_match_probe = 0.0
    previous_center = None

    def interrupt_screen(frame, stage):
        nonlocal errors, decision_frame
        check()
        decision_frame = frame
        words = checked_ocr(context, frame, full)
        det = _interruption(frame, words)
        if not det:
            return None
        kind = det.kind
        if kind == CommonPopupKind.FORBIDDEN_PURCHASE:
            score = (series.confirmed_loading_score(frame) if series and stage == "matching"
                     and det.reason == "forbidden_purchase_close_x" and is_mp_track_banner_lit(frame) else None)
            if stage == "matching" and _loading_grid_colour_only(
                    frame, words, det, event_car_score=score):
                event("loading_grid_wait", blue_pixels=det.currency_verdict.evidence["right_blue_token_px"])
                return None
            # A normal matchmaking Cancel caption alone does not invite any
            # input. Leave ordinary result screens to the settlement guards.
            text = "".join(det.observed_text).upper()
            if (stage == "matching" and det.reason == "unresolved_spend_overlay"
                    and ("取消" in text or "CANCEL" in text)
                    and not re.search(r"购买|消耗|点券|充值|支付|蓝币|花费|补油|礼包|加油|￥|¥|\$|BUY|PAY|PURCHASE|SPEND|REFILL|VOUCHER", text)):
                return None
            row["purchase_guard"] = dict(stage=stage, reason=det.reason)
            event("purchase_guard", **row["purchase_guard"])
        elif kind not in (CommonPopupKind.CONCURRENT_LOGIN, CommonPopupKind.CONNECTION_ERROR,
                          CommonPopupKind.SERVER_ERROR, CommonPopupKind.DISCONNECTED_RESULT,
                          CommonPopupKind.REFILL_MODAL, CommonPopupKind.IN_RACE_PAUSE_MENU):
            return None
        event("popup", kind=kind.value, stage=stage)
        row["interruption"] = dict(stage=stage, kind=kind.value)
        if kind == CommonPopupKind.CONCURRENT_LOGIN:
            return "account_conflict"
        if kind == CommonPopupKind.REFILL_MODAL and stage == "matching" and not series:
            return dismiss_refill(frame, words, stage)
        if kind in (CommonPopupKind.FORBIDDEN_PURCHASE, CommonPopupKind.REFILL_MODAL):
            return "stopped_popup_guard"
        if kind == CommonPopupKind.DISCONNECTED_RESULT:
            return "disconnected_result"
        if kind == CommonPopupKind.SERVER_ERROR:
            return "server_result_unknown"
        if kind == CommonPopupKind.IN_RACE_PAUSE_MENU and stage != "race":
            return "entry_unconfirmed"
        if errors >= budget:
            return "network_retry_exhausted"
        point = _verified_interrupt_target(context, frame, words, kind, capture_fn=checked_capture,
                                           ocr_fn=checked_ocr)
        check()
        if not point or not _tap(context, *point):
            return "stopped_popup_guard"
        errors += 1
        stats.record_popups_dismissed()
        event("interruption_input", kind=kind.value, stage=stage, consecutive=errors)
        log("已点继续比赛，等待比赛画面恢复" if stage == "race" and kind == CommonPopupKind.IN_RACE_PAUSE_MENU
            else "已重试当前连接，未重新发车")
        sleep(1.2)
        check()
        return "wait_hud"

    def match_capture(ctx):
        nonlocal last_match_probe, previous_center
        frame = checked_capture(ctx)
        if row["entered"] or is_race_hud_alive(frame, bgr=True).alive:
            return frame
        if series and slipstream_art(frame):
            series.continue_slipstream(row, frame)
            event("slipstream_tip")
            return checked_capture(ctx)
        if _match_error_x(frame):
            det = _interruption(frame, checked_ocr(ctx, frame, full))
            if det and det.kind == CommonPopupKind.SERVER_ERROR and _rejection_code(det):
                raise _MatchInterrupted(frame, _rejection_code(det))
            outcome = interrupt_screen(frame, "matching")
            if outcome == "wait_hud":
                return checked_capture(ctx)
            raise _MPBlocked(outcome or "stopped_popup_guard")
        # Keep recognition out of moving flyovers. A persistent dialog has a
        # stable middle panel even if a spinner below it continues to move.
        now = time.monotonic()
        center = frame[200:450:4, 250:1030:4]
        stable = (previous_center is not None and center.shape == previous_center.shape
                  and center.size and cv2.absdiff(previous_center, center).mean() < 3)
        previous_center = center.copy()
        if (stable and now - last_match_probe >= 3 and is_modal_top_bar_dimmed(frame)):
            last_match_probe = now
            outcome = interrupt_screen(frame, "matching")
            if outcome == "wait_hud":
                previous_center = None
                return checked_capture(ctx)
            if outcome:
                raise _MPBlocked(outcome)
        return frame

    def handle_match_error(frame, code):
        nonlocal pending_rejection
        event("popup", kind="match_error_candidate")
        point = _verify_match_error(context, frame, checked_capture, checked_ocr, code)
        check()
        if not point or not _tap(context, *point):
            return "stopped_popup_guard"
        row["match_error"] = code
        log("本次匹配未成功，正在核对返回页面，不补发本次请求")
        sleep(1.2)
        if series:
            sample = series.after_rejection()
            if balance("match_rejected", sample.frame, sample.words):
                return "balance_decreased"
            if stats.balance_snapshots[-1]["blue_tokens"] != sample.blue:
                return "event_balance_unverified"
            pending_rejection = (row["lobby"].get("rating"), sample.blue,
                                 row["selection"]["performance"]["model"],
                                 row["final_detail"]["fuel_cur"], row["selection"]["league"])
            event("match_rejected", code=code)
            # An unranked account has no before/after rating to compare.
            return "event_match_interrupted" if series.lobby.unranked else "match_rejected"
        for _ in range(8):
            current = checked_capture(context)
            if selected_league(current) is not None:
                break
            sleep(.3)
        else:
            return "entry_unconfirmed"
        if selected_league(current).label != row["selection"]["league"]:
            return "entry_unconfirmed"
        current = _return_via_home(context, root, current, **io)
        if selected_league(current) is not None:
            return "entry_unconfirmed"
        _navigate_home_to_classic_intro(context, [], **io)
        before = row["lobby"].get("rating")
        tokens = stats.blue_tokens_latest
        for _ in range(2):
            current = checked_capture(context)
            words = checked_ocr(context, current, full)
            if classify_common_popup(words, frame=current, allow_settlement=True):
                return "stopped_popup_guard"
            lobby = read_mp_lobby_status(words, frame=current)
            if (not lobby.on_intro_screen or lobby.league is None or lobby.league.label != row["player_league"]
                    or before is None or lobby.rating != before or tokens is None
                    or parse_top_bar_currencies(words, frame=current)["blue_tokens"] != tokens):
                return "entry_unconfirmed"
        if balance("match_rejected", current, words):
            return "balance_decreased"
        if stats.balance_snapshots[-1]["blue_tokens"] != tokens:
            return "entry_unconfirmed"
        pending_rejection = (before, tokens, row["selection"]["performance"]["model"],
                             row["final_detail"]["fuel_cur"], row["selection"]["league"])
        event("match_rejected", code=3 if code == "server_3" else code)
        return "match_rejected"

    def play():
        nonlocal errors, pending_rejection, previous_center, last_match_probe
        previous_center = None
        last_match_probe = 0.0
        if not series:
            issue = prepare()
            check()
            if issue:
                return issue
            league = player_league_override
            if league is None:
                league = League.from_label(row["player_league"])
            row["league"] = league.label
        start = time.monotonic()
        marks["select"] = start
        if series:
            sel = series.prepare(context, row, stats, balance, log, **io)
            if sel is None:
                return "stopped_target_reached"
        else:
            sel = select_mp_car_smart(context, league, rank_catalog=ranks, ensure_owned_filter=ensure_owned_filter,
                                      auto_enable_td=auto_enable_td, require_verified_fuel=allow_start_race,
                                      selection_strategy=car_strategy, **io)
        car_strategy.pop("_position_hint", None)
        row["selection"] = {k: v for k, v in sel.items() if k != "attempts"}
        marks["selected"] = time.monotonic()
        row["selection"]["elapsed_s"] = round(marks["selected"] - start, 2)
        row["selection"]["strength_skips"] = [
            dict(league=item["league"], rating=item["card"].get("rating"),
                 priority_index=item["card"].get("priority_index"), performance=item.get("performance"), **item["strength"])
            for item in sel.get("attempts", []) if (item.get("strength") or {}).get("reason")
        ]
        check()
        if sel["status"] == "stopped":
            raise _MPStop
        if sel["status"] == "detail_popup_guard" and sel.get("popup") == CommonPopupKind.REFILL_MODAL.value:
            fresh = checked_capture(context)
            read = checked_ocr(context, fresh, full)
            current = classify_common_popup(read, frame=fresh, allow_settlement=True)
            if not current or current.kind != CommonPopupKind.REFILL_MODAL:
                return "stopped_popup_guard"
            return dismiss_refill(fresh, read, "selection")
        if sel["status"] != "selected_ready":
            return "selection_failed:" + sel["status"]
        row["lower_league_fallback"] = sel["league"] != row["league"]
        performance = sel["performance"]
        log(f"第 {stats.matches_completed + 1}/{target} 局，{sel['league']}，"
            f"当前分 {performance['rating']}，国服满改 {performance['max_rank']}，最低 {performance['min_rank']}")
        check()
        failure, frame, words = detail_check(sel, "detail_check")
        if failure == "stopped_popup_guard":
            return failure
        if not allow_start_race:
            row["start_blocker"] = failure
            if failure and failure != "vehicle_unverified":
                return failure
            return "dry_run_ready"
        if failure == "vehicle_changed" and not errors and pending_rejection is None:
            # A noisy card is not evidence for Start. Discard the selection and
            # allow one full lobby/list scan only if the detail itself is stable.
            names, rank = detail_identity(words)
            name = _norm_car_key(" ".join(t for _, _, t in sorted(names)))
            card = sel["card"]
            if (name == sel.get("initial_detail_title") == performance["model"]
                    and rank == performance["rating"] == card.get("rating")
                    and performance_gate(ranks, card.get("vehicle_title"), rank)["reason"] == "unknown_max_rank"
                    and errors < budget and len(rounds) < max_attempts):
                row["reselect_unreadable_card"] = True
        if failure:
            return failure
        # Confirm the balance once more before Start, then verify a fresh frame.
        if balance("detail", frame, words):
            return "balance_decreased"
        if series and stats.balance_snapshots[-1]["blue_tokens"] != series.amounts[0]:
            return "event_balance_unverified"
        failure, _, _ = detail_check(sel, "final_detail")
        if failure:
            return failure
        initial_rating = row["detail_check"]["rating"]
        final_rating = row["final_detail"]["rating"]
        if initial_rating and final_rating and initial_rating != final_rating:
            return "rating_changed"
        row["car_rating"] = sel["card"].get("rating") or final_rating or initial_rating
        if pending_rejection is not None:
            evidence = (row["lobby"].get("rating"), stats.blue_tokens_latest, performance["model"],
                        row["final_detail"]["fuel_cur"], sel["league"])
            if (None in evidence or pending_rejection != evidence
                    or stats.balance_snapshots[-1]["blue_tokens"] != pending_rejection[1]):
                return "match_state_changed"
            pending_rejection = None
        check()
        row["start_attempted"] = True
        if not checkpoint("start_pending"):
            return "progress_write_failed"
        check()
        if series:
            series.before_start()
        event("start_attempt")
        if not _tap(context, *MP_DETAIL_START_RACE_TAP_720P):
            return "start_click_failed"
        stats.start_operations += 1
        row["start_sent"] = True
        marks["sent"] = time.monotonic()
        event("start_sent")
        if not checkpoint("start_sent"):
            return "progress_write_failed"
        check()
        sleep(1.0)
        rec = recognize_mp_track_before_race(context, recognizer, timeout_s=track_detect_timeout_s,
                                            capture_fn=match_capture, ocr_fn=checked_ocr, sleep=sleep)
        check()
        if rec.method == "stopped":
            raise _MPStop
        row["recognized_track"] = rec.to_dict()
        doc, decision = strategy_decision(strategy_catalog, rec, use_track_strategy, allowed_statuses)
        row.update(strategy_matched=doc is not None, strategy_decision=decision)
        if use_track_strategy and doc is None:
            persist("unmatched", record_unmatched_mp_track, log_path, rec)
        log(f"赛道 {rec.canonical_key if doc else '未绑定'}，{decision}")
        check()
        def entered_race():
            marks["entered"] = time.monotonic()
            row["entered"] = True
            event("race_entered")

        if race_runner_fn:
            summary = race_runner_fn(context, doc, rec)
        else:
            reader = TDHudReader(resolve_progress_template_path(root),
                                 detect_icons=wait_for_icons or enable_aerial_guard or smart_drive_fallback,
                                 detect_minimap=smart_drive_fallback)
            summary = run_td_strategy_race(
                context, doc, hud_reader=reader, wait_for_icons=wait_for_icons,
                enable_aerial_guard=enable_aerial_guard, smart_drive_fallback=smart_drive_fallback,
                max_duration_s=max_race_duration_s, start_timeout_s=75.0, on_enter=entered_race,
                capture_fn=match_capture,
                on_hud_gap=lambda frame: interrupt_screen(frame, "race"),
            )
        marks["exit"] = time.monotonic()
        rs = summary.to_dict() if hasattr(summary, "to_dict") else dict(summary)
        row["race_summary"] = rs
        row["entered"] = bool(rs.get("race_started", (rs.get("accepted_progress") or 0) > 0))
        row["race_finished"] = row["entered"] and rs.get("status") == "finished_race"
        if row["race_finished"] and rs.get("stop_reason") == "screen:result":
            row["result_confirmed"] = True
            row["result_evidence"].append("result_screen")
            if not checkpoint("result_seen"):
                return "progress_write_failed"
        event("race_exit", entered=row["entered"], status=rs.get("status"), reason=rs.get("stop_reason"))
        if rs.get("status") == "stopped":
            raise _MPStop
        check()
        if not row["entered"]:
            return "entry_unconfirmed"
        if rs.get("status") == "interrupt" and rs.get("stop_reason") in (
                "stopped_popup_guard", "network_retry_exhausted", "account_conflict",
                "server_result_unknown", "disconnected_result", "hud_not_restored"):
            return rs["stop_reason"]
        if not row["race_finished"]:
            return "race_" + str(rs.get("status") or "unknown")
        return settle()

    def tape():
        card_info = row["selection"]["card"]
        rs_dict = row["race_summary"]
        rec = row["recognized_track"]
        tape_rec = RaceTapeRecord(
            schema_version=2,
            timestamp=time.strftime("%Y-%m-%dT%H:%M:%S"),
            mode=series.mode if series else "classic_mp",
            league=row["selection"]["league"],
            car_rating=row.get("car_rating"),
            car_stars=row["selection"]["strength"]["lit"],
            car_gold_max=card_info.get("gold_max"),
            city=rec.get("city"),
            track=rec.get("track") if rec.get("in_strategy_catalog") else None,
            strategy_matched=row["strategy_matched"],
            strategy_status=rs_dict.get("strategy_status"),
            accepted_progress=int(rs_dict.get("accepted_progress") or 0),
            fired_actions=int(rs_dict.get("fired_actions") or 0),
            missed_actions=int(rs_dict.get("missed_actions") or 0),
            race_elapsed_s=float(rs_dict.get("elapsed_s") or 0.0),
            finish_rank=row["settlement_rewards"].get("finish_rank"),
            race_time=row["settlement_rewards"].get("race_time"),
            touch_counts=dict(rs_dict.get("touch_counts") or {}),
            status=str(rs_dict.get("status") or "unknown"),
            cycle_status=row["status"],
            car_stars_total=row["selection"]["strength"]["total"],
            car_priority_index=card_info.get("priority_index"),
            lobby_rating=row["lobby"]["rating"],
            track_raw_ocr=None,
            track_match_method=rec.get("method"),
            strategy_sha256_12=rs_dict.get("strategy_sha256_12"),
            planned_actions=int(rs_dict.get("planned_actions") or 0),
            fallback_takeover=bool(rs_dict.get("fallback_takeover_triggered") or False),
            use_track_strategy=bool(use_track_strategy),
            ticks=int(rs_dict.get("ticks") or 0),
            hud_liveness_hits=int(rs_dict.get("hud_liveness_hits") or 0),
            stop_reason=rs_dict.get("stop_reason"),
            progress_splits=list(rs_dict.get("progress_splits") or []),
            control_events=list(rs_dict.get("control_events") or []),
        )
        row["tape_id"] = tape_rec.resolved_tape_id()
        persist("session_tape", append_race_tape, session / "race_tapes.jsonl", tape_rec)
        persist("latest_tape", append_race_tape, tape_path, tape_rec)
        if upload_race_tape_enabled is True and upload_race_tape_url and not _is_stopping(context):
            row["upload"] = persist("upload", enqueue_upload, upload_race_tape_url, tape_rec, events)
            event("upload", status=row["upload"], tape=row["tape_id"])
        wire, raw, _ = build_race_tape_upload_payload(tape_rec)
        row.update(batch_bytes=raw, gzip_bytes=len(wire))

    def account():
        if row["start_sent"] and not row["result_confirmed"]:
            stats.results_unknown += 1
        if row["start_sent"] and not row["returned"]:
            stats.observe_currencies(stage="post_race_missing", readings=[])
        if not row["entered"]:
            return
        stats.matches_started += 1
        stats.matches_finished += int(row["race_finished"])
        stats.results_confirmed += int(row["result_confirmed"])
        sel = row["selection"]
        card = sel["card"]
        rs = row["race_summary"] or {}
        track = row["recognized_track"]
        rewards = row["settlement_rewards"]
        takeover = bool(rs.get("fallback_takeover_triggered"))
        sources = {e[4] for e in rs.get("control_events", []) if len(e) >= 5 and e[2] != "TK"}
        stats.banners_recognized += int(bool(track.get("matched") and track.get("city") and track.get("track")))
        stats.strategies_executed += int(row["strategy_matched"] and "S" in sources and rs.get("fired_actions", 0) > 0)
        stats.strategy_takeovers += int(row["strategy_matched"] and takeover)
        stats.visual_fallbacks += int("F" in sources)
        stats.record_match_result(
            completed=row["status"] == "completed", car_label=card.get("vehicle_title") or str(card.get("rating")),
            used_priority_car=card.get("priority_index") is not None, track_key=track.get("canonical_key"),
            strategy_matched=row["strategy_matched"], fired_actions=int(rs.get("fired_actions") or 0),
            settlement_coins=rewards.get("coins_earned"), finish_rank=rewards.get("finish_rank"),
            selection_elapsed_s=sel["elapsed_s"], race_elapsed_s=float(rs.get("elapsed_s") or 0),
            cycle_elapsed_s=time.monotonic() - t0,
            error_reason=None if row["status"] == "completed" else row["status"],
        )
        if record_race_tape and rs:
            persist("tape", tape)

    def finish(status):
        if _is_stopping(context):
            status = "stopped"
        if status == "completed" and stats.matches_completed != target:
            status = "attempts_exhausted"
        checkpoint("finished" if status in ("completed", "stopped_target_reached") else "blocked",
                   reason=status)
        out = dict(status=status, completed_rounds=stats.matches_completed, max_rounds=target,
                   attempts=len(rounds), max_attempts=max_attempts, start_limit=target,
                   starts_race=bool(stats.start_operations), allow_start_race=allow_start_race,
                   stats=stats.to_dict(), rounds=rounds, diagnostics=diagnostics)
        if rounds and rounds[-1].get("stop_reason"):
            out["stop_reason"] = rounds[-1]["stop_reason"]
        event("finish", status=status, completed=stats.matches_completed)
        persist("summary", atomic_json, session / "summary.json", out)
        label = {
            "completed": "任务完成", "dry_run_ready": "选车预演就绪，未开赛",
            "stopped_target_reached": "达标停止", "stopped": "已停止",
            "unsafe_detail": "车辆详情不满足开赛条件", "vehicle_changed": "车型复核不一致",
            "rating_changed": "性能分变化", "fuel_changed": "油量变化",
            "below_rank_floor": "当前性能分未超过国服满改分的 90%",
            "unknown_max_rank": "无法确认车型对应的国服满改分",
            "entry_unconfirmed": "未能确认入赛，请检查游戏画面",
            "account_conflict": "检测到其他设备登录，请核对账号和本局状态，未自动顶回",
            "disconnected_result": "比赛连接已断开，请核对结果，未重新发车",
            "server_result_unknown": "服务器报错，无法确认本局状态，请检查游戏画面",
            "hud_not_restored": "恢复后未看到比赛画面，请核对本局状态",
            "selection_failed:position_obstructed": "定位时车辆列表被遮挡或筛选已改变，请检查画面",
            "selection_failed:position_detail_changed": "定位后实际车型或性能分变化，已停止开赛",
            "selection_failed:card_click_failed": "选车操作未确认，请检查当前车辆详情",
            "match_rejected": "匹配失败，已返回经典多人。未确认入赛，本次发车仍计入上限",
            "match_state_changed": "服务器错误后评级、余额、车辆或油量变化，请核对后再开赛",
            "progress_write_failed": "无法保存进度，已停止开赛。请检查磁盘和写入权限",
            "stopped_popup_guard": "已保护停止，请核对弹窗和余额，勿直接重开",
            "race_in_progress": "检测到比赛进行中，未发送返回或开赛操作",
            "resume_mismatch": "续跑信息发生变化，请检查游戏账号和余额",
            "settlement_timeout": "未确认结算返回，请检查当前画面，勿重复开赛",
            "result_unknown": "比赛结果未确认", "selection_failed:no_playable_car_found": "没有符合条件的车辆",
            "stop_metric_unknown": "无法读清停止条件所需的分数或排名，请检查赛事介绍页",
            "refill_closed": "已关闭补充弹窗，请检查剩余油量或门票",
            "refill_state_changed": "关闭补充弹窗后段位或余额未能核对，请检查游戏",
            "selection_failed:ordered_anchor_unconfirmed": "未看到段位切换，请等列表停稳后重试",
            "selection_failed:ordered_viewport_changed": "列表发生变化，已停止选车，请等画面稳定后重试",
            "selection_failed:ordered_relocation_failed": "未能再次找到候选车，请检查车辆和油量",
        }.get(status, f"运行中止（{status}）")
        if series:
            label = stop_message(status, series.event) or label
        if status == "stopped_target_reached" and out.get("stop_reason"):
            label = out["stop_reason"]
        if allow_start_race:
            log(f"{label}，闭环 {stats.matches_completed}/{target}，{stats.format_summary_line()}")
        elif status == "dry_run_ready":
            log(label)
        else:
            log(f"预演未完成，未开赛。{label}")
        return out

    if allow_start_race and track_active:
        from .mp_continuation import point_to_session
        if not persist("active_session", point_to_session, live_stats_path.parent, stats.session_id):
            return finish("progress_write_failed")
    event("begin", target=target, live=allow_start_race)
    log(f"启动{'实机开赛' if allow_start_race else '选车预演'}，目标 {target} 局，禁止自动消费")
    while len(rounds) < max_attempts and stats.start_operations < target:
        if _is_stopping(context):
            return finish("stopped")
        t0 = time.monotonic()
        marks = {"begin": t0}
        row = dict(round=len(rounds) + 1, status="attempting",
                   manual_league=player_league_override.label if player_league_override is not None else None,
                   start_attempted=False, start_sent=False, entered=False, race_finished=False,
                   result_confirmed=False, result_evidence=[], settled=False, returned=False,
                   settlement_rewards={}, strategy_matched=False, race_summary=None)
        rounds.append(row)
        decision_frame = None
        retry = False
        try:
            if not checkpoint("preparing"):
                return finish("progress_write_failed")
            check()
            try:
                status = play()
            except _MatchInterrupted as exc:
                try:
                    status = handle_match_error(*exc.args)
                except GuardHalt as guard:
                    row["event_guard"] = status = guard.reason
            except _MPBlocked as exc:
                status = exc.args[0]
            except GuardHalt as exc:
                if not series:
                    raise
                row["event_guard"] = exc.reason
                status = exc.reason
            row["status"] = status
            check()
            if status.startswith("selection_failed:") or status in {
                "unsafe_detail", "fuel_changed", "rating_changed", "vehicle_changed", "vehicle_unverified",
                "below_rank_floor", "unknown_max_rank", "rating_unverified",
            }:
                stats.selection_failures += 1
            if status == "completed":
                errors = 0
                car_strategy.pop("_refill_skip", None)
            elif status == "refill_reselect" and not row["start_attempted"]:
                errors += 1
                retry = True
            elif status == "vehicle_changed" and row.get("reselect_unreadable_card") and not row["start_attempted"]:
                errors += 1
                retry = True
                event("reselect_unreadable_card")
                check()
            elif (status == "match_rejected" and errors < budget and stats.start_operations < target
                  and len(rounds) < max_attempts):
                errors += 1
                retry = True
                sleep(2.0)
                check()
            elif status in {"network_error", "intro_probe_failed", "intro_navigation_failed",
                            "car_list_entry_failed", "intro_changed", "selection_failed:not_on_car_list"}:
                if len(rounds) >= max_attempts:
                    status = "attempts_exhausted"
                elif errors < budget and not row["start_attempted"]:
                    retry = recover(status, row.get("network_target"))
                    if not retry:
                        status = "stopped_popup_guard" if row.get("recovery_guard") else "recovery_failed"
        except _MPStop:
            status = row["status"] = "stopped"
        except Exception as exc:
            status = row["status"] = "stopped" if _is_stopping(context) else "runtime_error"
            import traceback
            row["error_type"] = type(exc).__name__
            row["error_frames"] = [f"{Path(f.filename).name}:{f.lineno}:{f.name}"
                                   for f in traceback.extract_tb(exc.__traceback__)[-6:]]
            event("exception", error=type(exc).__name__, frames=row["error_frames"])
        # Keep the evidence from this attempt, never request a post-stop screenshot.
        if (not _is_stopping(context) and decision_frame is not None
                and ("purchase_guard" in row or "event_guard" in row or status in {
                    "stopped_popup_guard", "unsafe_detail", "vehicle_changed",
                    "vehicle_unverified", "rating_changed", "fuel_changed", "account_conflict",
                })):
            reason = "purchase_guard" if "purchase_guard" in row else status
            row["guard_frame"] = persist("guard_frame", save_guard_frame, session,
                                         row["round"], reason, decision_frame)
        marks["returned"] = time.monotonic()
        row["elapsed_s"] = round(marks["returned"] - t0, 3)
        if row["status"] == "completed":
            row["phases_s"] = stats.record_completed_phases(marks)
            if not series:
                advance_fuel_order(car_strategy, row)
        account()
        if row["status"] == "completed" and not checkpoint("settled"):
            status = "progress_write_failed"
        persist("round", append_event, session / "rounds.jsonl", row)
        if allow_start_race:
            persist("stats", stats.save, live_stats_path)
        if retry:
            continue
        if status != "completed":
            return finish(status)
        log(f"完整闭环 {stats.matches_completed}/{target}，{stats.format_summary_line()}")
        if row.get("stop_reason"):
            return finish("stopped_target_reached")
        if stats.matches_completed >= target:
            return finish("completed")
    return finish("attempts_exhausted")
