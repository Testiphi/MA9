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
from .vehicle_screen import selected_league as _raw_selected_league
from .viewport import ViewportLayout, layout_of_frame, to_height_720p, try_to_height_720p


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
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return False
    x0, y0, w0, h0 = layout.roi_xywh_to_canvas((70, 288, 49, 56), "left", v_anchor="center")
    if w0 != 49 or h0 != 56:
        return False
    patch = canvas[y0 : y0 + h0, x0 : x0 + w0].astype(np.float32)
    observed = cv2.resize(patch[:, :, 0] - patch[:, :, 1], (7, 8), interpolation=cv2.INTER_AREA)
    expected = np.array([
        [1,1,3,21,6,1,1], [1,12,35,48,43,21,4], [14,25,46,23,33,40,27],
        [11,38,50,51,55,58,36], [1,29,40,34,33,35,7], [1,20,46,42,35,42,7],
        [1,5,14,36,22,10,3], [2,1,1,9,5,2,2]], dtype=np.float32)
    return bool(np.abs(observed-expected).mean() < 6
                and cv2.matchTemplate(observed, expected, cv2.TM_CCOEFF_NORMED)[0, 0] > .94)


def _scale_ocr_rows_to_canvas(
    rows: list[Mapping[str, Any]],
    frame: np.ndarray | None,
) -> tuple[list[dict[str, Any]], ViewportLayout]:
    """Project raw-resolution OCR boxes onto the isotropic Expand canvas when needed."""
    if frame is None or getattr(frame, "ndim", 0) < 2:
        max_x = max(
            (
                int(float(r["box"][0]) + float(r["box"][2]))
                for r in rows
                if isinstance(r.get("box"), (list, tuple)) and len(r["box"]) == 4
            ),
            default=1280,
        )
        max_y = max(
            (
                int(float(r["box"][1]) + float(r["box"][3]))
                for r in rows
                if isinstance(r.get("box"), (list, tuple)) and len(r["box"]) == 4
            ),
            default=720,
        )
        cw, ch = max(1280, max_x), max(720, max_y)
        return [dict(r) for r in rows], ViewportLayout(cw, ch, cw, ch, 0, cw)
    layout = layout_of_frame(frame)
    h, w = int(frame.shape[0]), int(frame.shape[1])
    if (w, h) == (layout.canvas_width, layout.canvas_height) or h <= 0 or w <= 0:
        return [dict(r) for r in rows], layout
    sx = layout.canvas_width / float(w)
    sy = layout.canvas_height / float(h)
    scaled: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        box = r.get("box")
        if isinstance(box, (list, tuple)) and len(box) == 4:
            item["box"] = [
                float(box[0]) * sx,
                float(box[1]) * sy,
                float(box[2]) * sx,
                float(box[3]) * sy,
            ]
        scaled.append(item)
    return scaled, layout


def _scale_ocr_rows_to_720p(
    rows: list[Mapping[str, Any]],
    frame: np.ndarray | None,
) -> tuple[list[dict[str, Any]], int]:
    """Backward-compatible wrapper returning ``(scaled_rows, canvas_width)``."""
    scaled, layout = _scale_ocr_rows_to_canvas(rows, frame)
    return scaled, layout.canvas_width


def read_mp_lobby_status(ocr_words: Iterable[Mapping[str, Any]], *, frame=None) -> MPLobbyStatus:
    """Read league, rating, rank position, and milestone score from Classic Series intro OCR."""
    raw_rows = [
        r for r in (ocr_words or ())
        if isinstance(r, Mapping) and str(r.get("text", "")).strip()
        and confidence(r, 1.) >= .55
    ]
    rows, layout = _scale_ocr_rows_to_canvas(raw_rows, frame)
    canvas_w, canvas_h = layout.canvas_width, layout.canvas_height
    extra_x = max(0, min(260, (canvas_w - 1280) // 2 + 90)) if canvas_w > 1280 else 0
    extra_y = max(0, canvas_h - 720)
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
                      or (r["box"][0] < 560 + extra_x and 60 <= r["box"][1] < 310))
    classic = ("经典系列赛" in header or "体验经典多人" in header
               or "CLASSIC SERIES" in header
               or ("典系列赛" in header and "典多人游戏" in header))
    # A rotating title alone also occurs on the right. Require the subtitle.
    evidence = Evidence.read(rows, max_width=canvas_w, max_height=canvas_h)
    labels = {w.text for w in evidence.region((0, 62, 540 + extra_x, 225), .90)}
    upper = "世界系列赛" in labels and any(title in labels for title in UPPER_TITLES)
    # The rule name can rotate. Require independent World Series, countdown,
    # tab and score anchors before accepting an unfamiliar mode.
    rotating = (evidence.unique((45, 169, 466 + extra_x, 211), {"世界系列赛"}, .90)
                and any("结束倒计时" in w.text for w in evidence.region((45, 76, 410 + extra_x, 118)))
                and {"排行榜", "里程碑", "奖励"} <= {w.text for w in evidence.region((45, 615 + extra_y, 785 + extra_x, 700 + extra_y))}
                and "系列赛分数" in merged and "我的评级分" in merged)
    other = any(w.text in {"大师系列赛", "周末系列赛", "试驾挑战", "周末对决"}
                for w in evidence.region((0, 62, 540 + extra_x, 225), 0))
    on_intro = bool(not other and intro_anchors >= 2 and (classic or upper or rotating))

    # Locate dynamic column anchors so full-screen safe-area shifts never confuse rank with milestone.
    score_xs: list[float] = []
    rank_xs: list[float] = []
    rating_xs: list[float] = []
    rating_y0 = int(round(layout.y_to_canvas(270, "center")))
    rating_y1 = int(round(layout.y_to_canvas(375, "center")))
    for w in evidence.words:
        ut = w.text.upper()
        if 575 + extra_y <= w.y <= 695 + extra_y:
            if "系列赛分数" in ut or ut in ("里程碑", "MILESTONES", "SERIESSCORE"):
                score_xs.append(w.x)
            elif ut in ("我的排名", "排行榜", "RANKING", "LEADERBOARD"):
                rank_xs.append(w.x)
        elif 295 <= w.y <= rating_y1 and ("我的评级分" in ut or ut in ("评级分", "RATING")):
            rating_xs.append(w.x)

    score_cx = (sum(score_xs) / len(score_xs)) if score_xs else None
    rank_cx = (sum(rank_xs) / len(rank_xs)) if rank_xs else None
    rating_cx = (sum(rating_xs) / len(rating_xs)) if rating_xs else None

    if rank_cx is not None and score_cx is not None and rank_cx + 120 < score_cx:
        split_x = (rank_cx + score_cx) / 2.0
        rank_x_range = (max(30.0, rank_cx - 125.0), split_x)
        score_x_range = (split_x, min(float(canvas_w), score_cx + 140.0))
    elif score_cx is not None and score_cx > 260:
        split_x = score_cx - 118.0
        rank_x_range = (max(30.0, split_x - 240.0), split_x)
        score_x_range = (split_x, min(float(canvas_w), score_cx + 140.0))
    else:
        rank_x_range = (50.0, 290.0)
        score_x_range = (290.0, 530.0 + extra_x)

    rating_x_max = max(320.0 + extra_x, (rating_cx + 145.0) if rating_cx is not None else 320.0)
    shield_x_max = min(float(canvas_w) - 60.0, 1120.0 + max(0, canvas_w - 1280))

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

        # Rating region: mid-left (x=50..320+, y=270..370, expanding center-Y on <16:9)
        if not has_box or (50 <= cx <= rating_x_max and min(270, rating_y0) <= cy <= max(370, rating_y1)):
            lg = parse_league_from_text(txt)
            if lg is not None and ocr_league is None:
                ocr_league = lg
            if rating is None:
                cand = _parse_comma_int(txt, lo=900, hi=4500)
                if cand is not None:
                    rating = cand

        # Giant league shield backdrop: upper-mid/right (x=520..1120+, y=75..340+)
        # Reliable even under league demotion protection (e.g. 1,423 rating still in Emerald).
        if has_box and 520 <= cx <= shield_x_max and 75 <= cy <= 340 + extra_y // 2 and ocr_league is None:
            lg = parse_league_from_text(txt)
            if lg is not None:
                ocr_league = lg

        # Bottom-left rank position
        if has_box and rank_x_range[0] <= cx < rank_x_range[1] and 540 + extra_y <= cy <= 615 + extra_y and rank_pos is None:
            rank_pos = _parse_comma_int(txt, lo=1, hi=5_000_000)

        # Bottom-mid milestone score
        if has_box and score_x_range[0] <= cx <= score_x_range[1] and 540 + extra_y <= cy <= 615 + extra_y and milestone is None:
            milestone = _parse_comma_int(txt, lo=0, hi=500_000)

    if on_intro and milestone is None and rank_pos is None and rating is None and frame is not None:
        from .mp_event_screen import _single_zero, rank_dashes

        dx = int(round(score_cx - 408)) if score_cx is not None else 0
        if rank_dashes(frame, offset_x=max(0, dx)) and _single_zero(frame, offset_x=max(0, dx)):
            milestone = 0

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
    f, layout = to_height_720p(frame)
    if not bgr:
        f = f[:, :, ::-1]
    lg = _raw_selected_league(f)
    if lg is None:
        return None
    bx, by, bw, bh = layout.roi_xywh_to_canvas((535, 85, 490, 43), "center", v_anchor="top")
    bar = f[by : by + bh, bx : bx + bw]
    dark_bar_frac = float(np.mean((bar[:, :, 2] <= 55) & (bar[:, :, 1] <= 75) & (bar[:, :, 0] <= 110)))
    if dark_bar_frac < 0.55:
        return None
    px, py, pw, ph = layout.roi_xywh_to_canvas(MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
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
    f, layout = to_height_720p(frame)
    if not bgr:
        f = f[:, :, ::-1]

    px, py, pw, ph = layout.roi_xywh_to_canvas(MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
    lime_frac = _lime_pixel_fraction(f[py : py + ph, px : px + pw])
    play_lit = lime_frac >= 0.45

    tx, ty, tw, th = layout.roi_xywh_to_canvas(MP_DETAIL_TD_ON_ROI_720P, "right", v_anchor="bottom")
    ox, oy, ow, oh = layout.roi_xywh_to_canvas(MP_DETAIL_TD_OFF_ROI_720P, "right", v_anchor="bottom")
    td_on_frac = _lime_pixel_fraction(f[ty : ty + th, tx : tx + tw])
    td_off_frac = _lime_pixel_fraction(f[oy : oy + oh, ox : ox + ow])
    if td_on_frac >= 0.35 and td_on_frac > td_off_frac + 0.15:
        td_on: bool | None = True
    elif td_off_frac >= 0.35 and td_off_frac > td_on_frac + 0.15:
        td_on = False
    else:
        td_on = None
    if td_on is None and layout.is_tall:
        ratio = f.shape[0] / 720.0
        cw_f, ch_f = f.shape[1], f.shape[0]
        for sc in (ratio ** 0.5, ratio):
            sw, sh = int(round(68 * sc)), int(round(36 * sc))
            sy = max(0, int(round(ch_f - (720 - 650) * sc)))
            stx = max(0, int(round(cw_f - (1280 - 820) * sc)))
            sox = max(0, int(round(cw_f - (1280 - 892) * sc)))
            on_s = _lime_pixel_fraction(f[sy : min(ch_f, sy + sh), stx : min(cw_f, stx + sw)])
            off_s = _lime_pixel_fraction(f[sy : min(ch_f, sy + sh), sox : min(cw_f, sox + sw)])
            if on_s >= 0.35 and on_s > off_s + 0.15:
                td_on = True
                break
            if off_s >= 0.35 and off_s > on_s + 0.15:
                td_on = False
                break

    raw = tuple(ocr_words or ())
    rows = [r for r in raw if isinstance(r, Mapping) and str(r.get("text", "")).strip()
            and confidence(r, 1.) >= .55]

    # Separate fuel ROI rows and PLAY button ROI rows when boxes are present
    fuel_rows = []
    btn_texts: list[str] = []
    all_texts: list[str] = []
    fx, fy, fw, fh = layout.roi_xywh_to_canvas(MP_DETAIL_FUEL_ROI_720P, "center", v_anchor="bottom")
    if layout.is_tall:
        fx = max(0, fx - 24)
        fy = max(0, fy - 14)
        fw = min(f.shape[1] - fx, fw + 48)
        fh = min(f.shape[0] - fy, fh + 18)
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

    evidence = Evidence.for_frame(raw, f)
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
            inner_btn_roi = layout.roi_xywh_to_canvas((1000, 622, 210, 56), "right", v_anchor="bottom")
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
