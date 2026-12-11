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

from dataclasses import dataclass, field
import re
import time
import unicodedata
from typing import Any, Callable, Iterable, Mapping, Sequence

import cv2
import numpy as np

from .common_popups import PopupActionKind, classify_common_popup, dismiss_common_popups
from .currency_guard import has_blue_token_pixels
from .models import League, Rect
from .race_strategy_schema import RaceStrategyCatalog
from .selection_runtime import frame_of, ocr_roi
from .td_hud_reader import TDHudReader, is_race_hud_alive, resolve_progress_template_path
from .td_race_adapter import run_td_strategy_race
from .track_recognizer import (
    TrackRecognizer,
    load_multiplayer_extra_tracks,
    recognize_mp_track_before_race,
    record_unmatched_mp_track,
)
from .vehicle_screen import (
    LEAGUE_CENTERS,
    detect_cards,
    normalize,
    parse_fuel,
    selected_league,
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


def read_mp_lobby_status(ocr_words: Iterable[Mapping[str, Any]]) -> MPLobbyStatus:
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
    on_intro = intro_anchors >= 2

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
    if fuel_cur is None:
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

    def rank_sort_key(self) -> tuple[int, int, int, int, int]:
        """Sort descending: highest combat rating / gold-max / stars / rightmost."""
        return (
            1 if self.fuel_status == "HAS_OIL" else 0,
            self.rating if self.rating is not None else 0,
            1 if self.gold_max else 0,
            self.stars_lit,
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
            "is_event_free_try": self.is_event_free_try,
            "stars_lit": self.stars_lit,
            "stars_total": self.stars_total,
            "rating": self.rating,
            "safe_target": list(self.safe_target),
            "vehicle_id": self.vehicle_id,
            "vehicle_title": self.vehicle_title,
        }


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
        tap_x = min(1240, x + min(135, w // 2))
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
    duration_ms: int = 420,
    end_hold_ms: int = 150,
    after_s: float = 0.45,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Perform a low-inertia swipe safe inside both MaaFramework AgentServer and direct controllers.

    Prefers ``context.run_action_direct(JActionType.Swipe, JSwipe(..., end_hold=[...]))``
    because MaaFramework v5.13 ``MaaAgentServer.dll`` has a known access violation in
    ``MaaControllerPostSwipeV2`` over remote Agent RPC while ``run_action_direct`` runs
    natively on the host controller AND supports true ``end_hold`` inertia cancellation.
    """
    if hasattr(context_or_controller, "run_action_direct"):
        from maa.pipeline import JActionType, JSwipe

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
    ok = bool(
        controller.post_swipe(int(x1), int(y1), int(x2), int(y2), int(duration_ms))
        .wait()
        .succeeded
    )
    if after_s > 0:
        sleep(after_s)
    return ok


def _tap(context: Any, x: int, y: int) -> bool:
    """Tap using a fresh ``context.tasker.controller`` handle (AgentServer-safe)."""
    return bool(context.tasker.controller.post_click(int(x), int(y)).wait().succeeded)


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
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Jump to the high-rating right edge of ``target_league`` (supports all 9 leagues)."""
    anchored_via_next = False

    if target_league < League.LEGEND:
        next_league = League(int(target_league) + 1)
        _tap(context, LEAGUE_CENTERS[int(next_league)], 106)
        sleep(0.9)
        frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
        # Swipe finger left-to-right along the safe row gap to step back into target_league's highest cars
        for _ in range(4):
            cur = selected_league(frame)
            if cur == target_league:
                anchored_via_next = True
                break
            if cur is None:
                break
            no_inertia_swipe(context, 240, MP_SAFE_SWIPE_Y_720P, 1020, MP_SAFE_SWIPE_Y_720P, sleep=sleep)
            frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
            if selected_league(frame) == target_league:
                anchored_via_next = True
                break
        if anchored_via_next:
            return {"anchored": True, "via_next_tab": True, "league": target_league.label}

    # Fallback / LEGEND: click target tab then scroll right until viewport stabilizes
    _tap(context, LEAGUE_CENTERS[int(target_league)], 106)
    sleep(0.9)
    cur_frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
    if selected_league(cur_frame) is None:
        return {"anchored": False, "via_next_tab": False, "league": target_league.label}
    prev_sig = pixel_fingerprint_2x3(cur_frame, bgr=True)
    same = 0
    for _ in range(10):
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
    context.tasker.controller.post_click(*MP_DETAIL_TD_ON_TAP_720P).wait()
    sleep(0.45)
    frame = capture_fn(context)
    words = ocr_fn(context, frame, (450, 580, 810, 130))
    return read_mp_detail_status(frame, words, bgr=True)


def select_mp_car_smart(
    context: Any,
    player_league: League,
    *,
    ensure_owned_filter: bool = True,
    auto_enable_td: bool = True,
    require_verified_fuel: bool = False,
    max_pages_per_league: int = 8,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Select the highest-rating playable car with fuel across ``player_league`` down to BRONZE.

    Stops cleanly on the verified car detail screen (TouchDrive ON, fuel > 0,
    PLAY button confirmed, NOT Star-Up/Unlock). Never clicks Start Race.
    """
    frame = capture_fn(context)
    if selected_league(frame) is None:
        return {
            "status": "not_on_car_list",
            "starts_race": False,
            "league": player_league.label,
            "star_up_skips": 0,
            "attempts": [],
        }

    if ensure_owned_filter and not is_owned_filter_enabled_visual(frame, bgr=True):
        _tap(context, *MP_OWNED_TOGGLE_TAP_720P)
        sleep(0.8)

    attempts: list[dict[str, Any]] = []
    star_up_skips = 0

    for rank_idx in range(int(player_league), -1, -1):
        target_league = League(rank_idx)
        anchor = anchor_league_right_end(context, target_league, capture_fn=capture_fn, sleep=sleep)
        tracker = PageTracker(repeat_limit=2)

        for page in range(max_pages_per_league):
            frame = _recover_from_blueprint_modal(context, capture_fn(context), capture_fn=capture_fn, sleep=sleep)
            cur_lg = selected_league(frame)
            if cur_lg is None or cur_lg < target_league:
                break
            words = ocr_fn(context, frame, (0, 190, 1280, 480))
            vp = scan_mp_viewport(frame, ocr_words=words, bgr=True)
            cards: list[MPCardVisual] = vp["cards"]
            if page == 0 and anchor.get("via_next_tab"):
                cards = filter_cards_left_of_divider(cards, vp["dividers"])

            oil_cards = sorted(
                (c for c in cards if c.fuel_status == "HAS_OIL"),
                key=lambda c: c.rank_sort_key(),
                reverse=True,
            )

            for card in oil_cards:
                _tap(context, *card.safe_target)
                det_frame = frame
                det = MPDetailStatus(False, None, False, None, None, None, None, False)
                # Poll while the 3D vehicle detail screen finishes fading in (up to ~2.6s)
                for wait_idx in range(7):
                    sleep(0.50 if wait_idx == 0 else 0.35)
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
                    # Break immediately on explicit OCR forbidden actions (Star-Up/Unlock/Unavailable);
                    # wait at least 3 ticks before acting on pixel-only or 0-fuel reads during fade-in.
                    if det.blocked_by_star_up_or_unlock and not str(det.blocked_reason or "").startswith("currency_guard:"):
                        break
                    if wait_idx >= 3 and (
                        det.blocked_by_star_up_or_unlock
                        or (det.fuel_cur is not None and det.fuel_cur == 0)
                        or (det.play_button_lit and det.touchdrive_on is not None)
                    ):
                        break
                if det.playable and auto_enable_td and det.touchdrive_on is False:
                    det = ensure_touchdrive_on_detail(
                        context,
                        det,
                        capture_fn=capture_fn,
                        ocr_fn=ocr_fn,
                        sleep=sleep,
                    )
                attempt_info = {
                    "league": target_league.label,
                    "page": page,
                    "card": card.to_dict(),
                    "detail": det.to_dict(),
                }
                attempts.append(attempt_info)
                if det.playable:
                    return {
                        "status": "selected_ready",
                        "starts_race": False,
                        "league": target_league.label,
                        "page": page,
                        "card": card.to_dict(),
                        "detail": det.to_dict(),
                        "star_up_skips": star_up_skips,
                        "attempts": attempts,
                    }
                if det.blocked_by_star_up_or_unlock:
                    star_up_skips += 1
                # Return to car list and poll until car-list league bar is settled (avoid swallowed taps)
                if is_blueprint_modal_open(det_frame, bgr=True):
                    _tap(context, *MP_BLUEPRINT_CLOSE_TAP_720P)
                    for _ in range(6):
                        sleep(0.35)
                        if selected_league(capture_fn(context)) is not None:
                            sleep(0.20)
                            break
                elif selected_league(det_frame) is None:
                    _tap(context, *MP_DETAIL_BACK_TAP_720P)
                    for _ in range(6):
                        sleep(0.35)
                        if selected_league(capture_fn(context)) is not None:
                            sleep(0.25)
                            break

            stall = tracker.observe((), frame=frame, bgr=True)
            if stall in (SelectionStatus.PAGE_STALLED, SelectionStatus.PAGE_REVISITED):
                break
            # Swipe finger left-to-right along safe gap to scan lower-rating cars toward the left
            no_inertia_swipe(context, 240, MP_SAFE_SWIPE_Y_720P, 1020, MP_SAFE_SWIPE_Y_720P, sleep=sleep)

    return {
        "status": "no_playable_car_found",
        "starts_race": False,
        "league": player_league.label,
        "star_up_skips": star_up_skips,
        "attempts": attempts,
    }


MP_INTRO_START_TAP_720P: tuple[int, int] = (1110, 650)
MP_DETAIL_START_RACE_TAP_720P: tuple[int, int] = (1110, 650)
MP_SETTLEMENT_CONTINUE_TAP_720P: tuple[int, int] = (1090, 655)


def run_mp_repeatable_loop(
    context: Any,
    root: Path,
    strategy_catalog: RaceStrategyCatalog,
    *,
    max_rounds: int = 1,
    allow_start_race: bool = False,
    allowed_statuses: tuple[str, ...] = ("scouted", "verified_live"),
    player_league_override: League | None = None,
    ensure_owned_filter: bool = True,
    auto_enable_td: bool = True,
    wait_for_icons: bool = False,
    enable_aerial_guard: bool = True,
    smart_drive_fallback: bool = True,
    track_detect_timeout_s: float = 20.0,
    max_race_duration_s: float = 165.0,
    unmatched_log_path: Path | None = None,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
    race_runner_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Repeatable all-9-league Classic Multiplayer loop with 261-track Strategy v2 + fallback.

    Default ``allow_start_race=False`` stops safely on the verified detail screen
    (TouchDrive ON, fuel > 0, PLAY confirmed, NOT Star-Up/Unlock/Refill).
    When ``allow_start_race=True``, executes matchmaking track recognition across
    all 261 tracks, runs TouchDrive Strategy v2 (or visual smart-drive fallback
    while logging unrecognized CN track names for alias backfill), and safely
    clears post-race settlement popups without ever spending blue tokens.
    """
    extra_tracks = load_multiplayer_extra_tracks(root / "data/sources/multiplayer_tracks.json")
    recognizer = TrackRecognizer(strategy_catalog, extra_tracks=extra_tracks)
    log_path = unmatched_log_path or (root / "debug/mp_unmatched_tracks.jsonl")

    active_league: League | None = player_league_override
    rounds: list[dict[str, Any]] = []
    completed_rounds = 0

    for round_idx in range(1, max(1, int(max_rounds)) + 1):
        round_rec: dict[str, Any] = {
            "round": round_idx,
            "league": active_league.label if active_league is not None else None,
            "lobby": None,
            "selection": None,
            "recognized_track": None,
            "strategy_matched": False,
            "race_summary": None,
            "status": "started",
        }

        # 1. Preempt any recurring popup/ad/settlement while enforcing hard currency guard
        #    Fast-path: if we are already cleanly on the Car List, skip full-screen popup OCR.
        frame = capture_fn(context)
        if selected_league(frame) is None:
            pop_out = dismiss_common_popups(
                context,
                max_rounds=5,
                allow_settlement=True,
                allow_free_refill=False,
                allow_watch_ad=False,
                capture_fn=capture_fn,
                ocr_fn=ocr_fn,
                sleep=sleep,
            )
            if pop_out.aborted or pop_out.handoff_kind is not None:
                round_rec["status"] = "stopped_popup_guard"
                round_rec["popup_outcome"] = pop_out.to_dict()
                rounds.append(round_rec)
                return {
                    "status": "stopped_popup_guard",
                    "completed_rounds": completed_rounds,
                    "max_rounds": max_rounds,
                    "allow_start_race": allow_start_race,
                    "rounds": rounds,
                }
            frame = capture_fn(context)
            # If we just dismissed a settlement/popup screen, wait briefly for loading screen to settle
            # into Classic Intro, Car List, or a follow-up popup before attempting navigation.
            if pop_out.handled_count > 0 and selected_league(frame) is None:
                for _ in range(10):
                    words_chk = ocr_fn(context, frame, (0, 0, 1280, 720))
                    if read_mp_lobby_status(words_chk).on_intro_screen:
                        break
                    det_chk = classify_common_popup(
                        words_chk,
                        frame=frame,
                        allow_settlement=True,
                        allow_free_refill=False,
                        allow_watch_ad=False,
                        bgr=True,
                    )
                    if det_chk is not None:
                        if det_chk.action in (PopupActionKind.ABORT_SAFE, PopupActionKind.HANDOFF_CALLER):
                            round_rec["status"] = "stopped_popup_guard"
                            round_rec["popup_outcome"] = {"detection": det_chk.to_dict()}
                            rounds.append(round_rec)
                            return {
                                "status": "stopped_popup_guard",
                                "completed_rounds": completed_rounds,
                                "max_rounds": max_rounds,
                                "allow_start_race": allow_start_race,
                                "rounds": rounds,
                            }
                        if det_chk.action == PopupActionKind.CHECK_AND_CONFIRM and det_chk.checkbox_target is not None:
                            _tap(context, *det_chk.checkbox_target)
                            sleep(0.45)
                        if det_chk.target is not None:
                            _tap(context, *det_chk.target)
                    sleep(0.8)
                    frame = capture_fn(context)
                    if selected_league(frame) is not None:
                        break

        # 2. Identify current screen & read current league from Classic Intro whenever visible
        if selected_league(frame) is None:
            words = ocr_fn(context, frame, (0, 0, 1280, 720))
            lobby = read_mp_lobby_status(words)
        else:
            words = []
            lobby = MPLobbyStatus(False, active_league, "car_list_fastpath", None, None, None)
        if lobby.on_intro_screen:
            round_rec["lobby"] = lobby.to_dict()
            if player_league_override is None and lobby.league is not None:
                active_league = lobby.league
                round_rec["league"] = active_league.label
            # Tap Intro 开始 -> enters Car Selection list (retry up to 3x in case a toast banner covered the button)
            for _tap_try in range(3):
                _tap(context, *MP_INTRO_START_TAP_720P)
                entered_list = False
                for _ in range(6):
                    sleep(0.40)
                    frame = capture_fn(context)
                    if selected_league(frame) is not None:
                        entered_list = True
                        break
                if entered_list:
                    break
        elif selected_league(frame) is None:
            # On MP Home screen, Classic Series Card 1 already shows the player's league badge
            # (e.g. "翡翠联赛" in x=80..480, y=150..420) before entering the car list.
            if player_league_override is None and active_league is None:
                for row in words:
                    box = row.get("box")
                    if isinstance(box, (list, tuple)) and len(box) == 4:
                        cx = float(box[0]) + float(box[2]) / 2.0
                        cy = float(box[1]) + float(box[3]) / 2.0
                        if 80 <= cx <= 480 and 150 <= cy <= 420:
                            home_lg = parse_league_from_text(str(row.get("text", "")))
                            if home_lg is not None:
                                active_league = home_lg
                                round_rec["league"] = active_league.label
                                break
            # Try navigating via calibrated 3/4-card weekend Multiplayer entry if context supports run_task
            if hasattr(context, "run_task"):
                context.run_task("多人准备_入口")
                sleep(1.0)
                frame = capture_fn(context)
                if selected_league(frame) is None:
                    words = ocr_fn(context, frame, (0, 0, 1280, 720))
                    lobby = read_mp_lobby_status(words)
                    if lobby.on_intro_screen:
                        round_rec["lobby"] = lobby.to_dict()
                        if player_league_override is None and lobby.league is not None:
                            active_league = lobby.league
                            round_rec["league"] = active_league.label
                        for _tap_try in range(3):
                            _tap(context, *MP_INTRO_START_TAP_720P)
                            entered_list = False
                            for _ in range(6):
                                sleep(0.40)
                                frame = capture_fn(context)
                                if selected_league(frame) is not None:
                                    entered_list = True
                                    break
                            if entered_list:
                                break

        if active_league is None:
            active_league = selected_league(frame) or League.BRONZE
            round_rec["league"] = active_league.label

        # 3. Smart 9-league car selection (stops at verified detail screen, TouchDrive ON)
        sel = select_mp_car_smart(
            context,
            active_league,
            ensure_owned_filter=ensure_owned_filter,
            auto_enable_td=auto_enable_td,
            capture_fn=capture_fn,
            ocr_fn=ocr_fn,
            sleep=sleep,
        )
        round_rec["selection"] = {
            "status": sel.get("status"),
            "league": sel.get("league"),
            "page": sel.get("page"),
            "card": sel.get("card"),
            "detail": sel.get("detail"),
            "star_up_skips": sel.get("star_up_skips"),
        }
        if sel.get("status") != "selected_ready":
            round_rec["status"] = f"selection_failed:{sel.get('status')}"
            rounds.append(round_rec)
            return {
                "status": round_rec["status"],
                "completed_rounds": completed_rounds,
                "max_rounds": max_rounds,
                "allow_start_race": allow_start_race,
                "rounds": rounds,
            }

        # 4. Dry-run safety boundary
        if not allow_start_race:
            round_rec["status"] = "dry_run_ready"
            rounds.append(round_rec)
            return {
                "status": "dry_run_ready",
                "starts_race": False,
                "completed_rounds": completed_rounds,
                "max_rounds": max_rounds,
                "allow_start_race": False,
                "rounds": rounds,
            }

        # 5. Live Race Start -> Pre-race 261-track recognition -> Strategy v2 / Smart-Drive
        _tap(context, *MP_DETAIL_START_RACE_TAP_720P)
        sleep(1.2)
        rec = recognize_mp_track_before_race(
            context,
            recognizer,
            timeout_s=track_detect_timeout_s,
            capture_fn=capture_fn,
            ocr_fn=ocr_fn,
            sleep=sleep,
        )
        round_rec["recognized_track"] = rec.to_dict()

        strategy_doc = None
        if rec.matched and rec.city and rec.track:
            strategy_doc = strategy_catalog.get(
                rec.city,
                rec.track,
                allowed_statuses=allowed_statuses,
            )
        round_rec["strategy_matched"] = strategy_doc is not None

        if strategy_doc is None and (rec.city or rec.raw_text):
            record_unmatched_mp_track(log_path, rec)

        if race_runner_fn is not None:
            race_summary = race_runner_fn(context, strategy_doc, rec)
        else:
            tpl_path = resolve_progress_template_path(root)
            hud_reader = TDHudReader(
                tpl_path,
                detect_icons=wait_for_icons or enable_aerial_guard or smart_drive_fallback,
                detect_minimap=smart_drive_fallback,
            )
            race_summary = run_td_strategy_race(
                context,
                strategy_doc,
                hud_reader=hud_reader,
                wait_for_icons=wait_for_icons,
                enable_aerial_guard=enable_aerial_guard,
                smart_drive_fallback=smart_drive_fallback,
                max_duration_s=max_race_duration_s,
                start_timeout_s=75.0,
            )
        round_rec["race_summary"] = (
            race_summary.to_dict() if hasattr(race_summary, "to_dict") else race_summary
        )
        race_status = (
            race_summary.status
            if hasattr(race_summary, "status")
            else (race_summary.get("status") if isinstance(race_summary, Mapping) else None)
        )
        if getattr(context.tasker, "stopping", False) or race_status == "stopped":
            round_rec["status"] = "stopped_during_race"
            rounds.append(round_rec)
            return {
                "status": "stopped",
                "starts_race": True,
                "completed_rounds": completed_rounds,
                "max_rounds": max_rounds,
                "allow_start_race": allow_start_race,
                "rounds": rounds,
            }

        # 6. Post-race settlement recovery back to Classic Intro / Car List (single-OCR fast ticks, blue-token guarded)
        recovered = False
        for _ in range(25):
            if getattr(context.tasker, "stopping", False):
                break
            sleep(0.65)
            post_frame = capture_fn(context)
            if is_race_hud_alive(post_frame, bgr=True).alive:
                continue
            if selected_league(post_frame) is not None:
                recovered = True
                break
            post_words = ocr_fn(context, post_frame, (0, 0, 1280, 720))
            det = classify_common_popup(
                post_words,
                frame=post_frame,
                allow_settlement=True,
                allow_free_refill=False,
                allow_watch_ad=False,
                bgr=True,
            )
            if det is not None:
                if det.action in (PopupActionKind.ABORT_SAFE, PopupActionKind.HANDOFF_CALLER):
                    round_rec["status"] = "settlement_popup_guard"
                    round_rec["popup_outcome"] = {
                        "aborted": det.action == PopupActionKind.ABORT_SAFE,
                        "handoff_kind": det.kind.value,
                        "detection": det.to_dict(),
                    }
                    rounds.append(round_rec)
                    return {
                        "status": "stopped_popup_guard",
                        "completed_rounds": completed_rounds,
                        "max_rounds": max_rounds,
                        "allow_start_race": allow_start_race,
                        "rounds": rounds,
                    }
                if det.action == PopupActionKind.CHECK_AND_CONFIRM and det.checkbox_target is not None:
                    _tap(context, *det.checkbox_target)
                    sleep(0.25)
                if det.target is not None:
                    _tap(context, *det.target)
                continue
            post_lobby = read_mp_lobby_status(post_words)
            if post_lobby.on_intro_screen:
                if player_league_override is None and post_lobby.league is not None:
                    active_league = post_lobby.league
                recovered = True
                break
            # Fallback safe settlement continue button if OCR missed settlement anchor
            merged_post = " ".join(str(w.get("text", "")) for w in post_words).upper()
            if any(k in merged_post for k in ("继续", "下一步", "确定", "CONTINUE", "NEXT", "OK")) and not any(
                k in merged_post for k in ("蓝币", "购买", "礼包", "立即购买", "TOKENS", "PURCHASE", "BUY")
            ):
                _tap(context, *MP_SETTLEMENT_CONTINUE_TAP_720P)

        completed_rounds += 1
        round_rec["status"] = "completed" if recovered else "completed_unsettled"
        rounds.append(round_rec)
        if not recovered and round_idx < max_rounds:
            return {
                "status": "settlement_recovery_timeout",
                "completed_rounds": completed_rounds,
                "max_rounds": max_rounds,
                "allow_start_race": allow_start_race,
                "rounds": rounds,
            }

    return {
        "status": "completed",
        "starts_race": True,
        "completed_rounds": completed_rounds,
        "max_rounds": max_rounds,
        "allow_start_race": allow_start_race,
        "rounds": rounds,
    }
