"""Classic lobby, league tabs and shared vehicle detail controls."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
from typing import Any, Iterable, Mapping

import cv2
import numpy as np

from .currency_guard import has_blue_token_pixels
from .screen_evidence import Evidence, confidence
from .models import League
from .mp_event_pool import UPPER_TITLES
from .vehicle_screen import normalize, selected_league as _raw_selected_league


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
        and confidence(r, 1.) >= .55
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
    # A rotating title alone also occurs on the right. Require the subtitle.
    labels = {w.text for w in Evidence.read(rows).region((0, 62, 540, 225), .90)}
    upper = "世界系列赛" in labels and any(title in labels for title in UPPER_TITLES)
    on_intro = intro_anchors >= 2 and (classic or upper)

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

    raw = tuple(ocr_words or ())
    rows = [r for r in raw if isinstance(r, Mapping) and str(r.get("text", "")).strip()
            and confidence(r, 1.) >= .55]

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

    evidence = Evidence.read(raw)
    fuel_values = {_parse_fuel_pair([{"text": w.text}]) for w in
                   evidence.region((fx, fy, fx+fw+1, fy+fh+1), 0)} - {(None, None)}
    blocked = len(fuel_values) > 1
    blocked_reason = "conflicting_fuel" if blocked else None
    if blocked:
        fuel_cur, fuel_max = None, None
    raw_button = "".join(w.text.upper() for w in evidence.region((px-20, py-20, px+pw+21, py+ph+21), 0))
    if re.search(r"购买|点券|蓝币|充值|支付|消耗|加油|补票|补油|花费|[¥$£€]|PURCHASE|REFILL|VOUCHER|PAYNOW", evidence.all_text):
        blocked, blocked_reason = True, "spend_prompt"
    if re.search(r"\d", raw_button):
        blocked, blocked_reason = True, "currency_guard:price_on_play_button"


    # 1. Explicit OCR forbidden actions (Star-Up / Unlock / Buy / Refill / Skip / League unavailable)
    for tok in _DETAIL_FORBIDDEN_ACTION_TOKENS:
        if tok in btn_upper or tok.replace(" ", "") in raw_button:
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

    fuel_ok = (
        (fuel_cur is not None and fuel_cur > 0)
        if require_verified_fuel
        else (fuel_cur is None or fuel_cur > 0)
    )
    # Intro, standings and guide pages can have the same illuminated Start control.
    # A detail must also expose the independent TD selector and a positive PLAY label.
    playable = bool(play_lit and has_explicit_play_text and td_on is not None and not blocked and fuel_ok)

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
