"""Classic lobby, league tabs and shared vehicle detail controls."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
from typing import Any, Iterable, Mapping

import cv2
import numpy as np

from .fuel_ocr import fuel_pair
from .currency_guard import has_blue_token_pixels
from .garage_ticket_timer import without_ticket_refill_timer
from .screen_evidence import Evidence, confidence, score_integer
from .models import League
from .mp_event_pool import TRIAL_TITLES, UPPER_TITLES
from .vehicle_screen import LEAGUE_CENTERS, selected_league as _raw_selected_league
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
MP_OWNED_TOGGLE_ROI_720P: tuple[int, int, int, int] = (1105, 83, 49, 48)
MP_OWNED_TOGGLE_TAP_720P: tuple[int, int] = (1130, 107)
# Top-right pink close X on the accidental "从哪里能获得图纸?" modal
MP_BLUEPRINT_CLOSE_ROI_720P: tuple[int, int, int, int] = (1145, 50, 65, 65)
MP_BLUEPRINT_CLOSE_TAP_720P: tuple[int, int] = (1176, 84)
# Horizontal dark gap between Row 0 (y=195..422) and Row 1 (y=432..659) — avoids blueprint cards
MP_SAFE_SWIPE_Y_720P: int = 427

# Forbidden action keywords on detail PLAY button (hard bottom-line block)
_DETAIL_FORBIDDEN_ACTION_TOKENS: tuple[str, ...] = (
    "升星", "解锁", "购买", "补充燃油", "需要图纸", "缺少图纸", "缺少钥匙", "段位不可用", "未解锁", "跳过",
    "STAR UP", "STARUP", "UNLOCK", "BUY", "SKIP", "REFILL", "LOCKED", "BLUEPRINT",
)
_DETAIL_PLAY_TOKENS: tuple[str, ...] = ("开始", "PLAY", "比赛", "RACE")


def detail_label_state(frame, words, label):
    from .button_frames import observed_label
    roi = layout_of_frame(frame).roi_xywh_to_canvas(MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
    return observed_label(frame, words, label, _DETAIL_PLAY_TOKENS, roi)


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
    return score_integer(text, lo=lo, hi=hi)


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


def _adjacent_shield(frame, inferred, bundle_root):
    """During demotion protection the small badge may still show the next league."""
    if bundle_root is None or inferred not in (League.BRONZE, League.SILVER, League.GOLD):
        return None
    from .device_port import StoragePaths
    from .viewport import template_scales
    from .vision import match_template

    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    candidate = League(int(inferred) + 1)
    folder = StoragePaths.desktop(bundle_root).image_root
    # Cover the left-anchored badge at all panel scales, never the background
    # league art or bottom milestone. A unique full-colour shape is mandatory.
    scale = template_scales(layout.canvas_height)[-1]
    roi = layout.roi_xywh_to_canvas((49, 360 - round(92 * scale), round(106 * scale), round(109 * scale)),
                                    "left", v_anchor="center")
    hit, _, box = match_template(canvas, folder, f"navigation/loop/player_{candidate.label}.png",
                                 roi, .94, unique=True)
    if hit and box:
        return candidate
    return None


def _starting_shield(frame, evidence, bundle_root):
    """Resolve the small starting-league badge only beside the first-race caption."""
    from .device_port import StoragePaths
    from .vision import control_pixels, load_template, match_template

    canvas, layout = try_to_height_720p(frame)
    if canvas is None or bundle_root is None:
        return None
    caption = evidence.unique(layout.bounds_ltrb_to_canvas((108, 266, 390, 359), "left", v_anchor="top"),
                              {"从这个联赛"}, .90)
    if not caption:
        return None
    # The two lines of text stay to the right of the shield. Anchor to
    # their observed edge, not the centre of the moving background.
    edge = round(caption.x - caption.width / 2)
    top = max(0, round(caption.y) - 55)
    left = max(0, edge - 77)
    area = canvas[top:round(caption.y) + 71, left:edge + 9]
    area = control_pixels(canvas, area)
    folder = StoragePaths.desktop(bundle_root).image_root
    scores = []
    for league in (League.SILVER, League.GOLD, League.PLATINUM):
        path = f"navigation/loop/player_{league.label}.png"
        tpl = load_template(folder, path, None)
        if tpl is None:
            return None
        # Search in the full canvas so the shared matcher uses all tablet
        # scales. Only this small region is used for colour verification.
        roi = (left, top, area.shape[1], area.shape[0])
        hit, score, box = match_template(canvas, folder, path, roi, .95, unique=True, smooth=7)
        scores.append((score, league, box if hit else None, tpl))
    scores.sort(key=lambda k: k[0], reverse=True)
    score, league, box, tpl = scores[0]
    if not box or score - scores[1][0] < .09:
        return None
    x, y, w, h = box
    if not (-6 <= edge - x - w <= 16 and 0 < y+h/2 - caption.y <= 26):
        return None
    observed = area[y-top:y-top+h, x-left:x-left+w]
    if observed.shape[:2] != (h, w):
        return None
    original = cv2.resize(tpl, (w, h), interpolation=cv2.INTER_LINEAR)
    # An unrelated silhouette of similar colour cannot replace the raw crest.
    if cv2.absdiff(observed, original).mean() > 28:
        return None
    return league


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


def _disputed_milestone(frame, row, read_line):
    """A single letter inside a score is only a crop hint. Two models must read all digits."""
    token = unicodedata.normalize("NFKC", row["text"]).strip().replace(",", "").replace(".", "")
    if (not read_line or frame is None or not re.fullmatch(r"[0-9]{0,4}[A-Za-z][0-9]{0,4}", token)
            or not 3 <= len(token) <= 5):
        return None
    image, layout = try_to_height_720p(frame)
    if image is None:
        return None
    x, y, w, h = (round(v) for v in row["box"])
    if (not 42 <= w <= 195 or not 24 <= h <= 60 or x < 3 or y < 2
            or x+w+3 > layout.canvas_width or y+h+2 > layout.canvas_height):
        return None
    roi = x-3, y-2, w+6, h+4
    result = []
    for model in ("", "english_v4"):
        reads = read_line(image, roi, model)
        if len(reads) != 1 or confidence(reads[0], 0) < .95:
            return None
        score = score_integer(str(reads[0].get("text") or ""), lo=1, hi=34000)
        if score is None or len(str(score)) != len(token) or any(
                a.isdigit() and a != b for a, b in zip(token, str(score))):
            return None
        result.append(score)
    return result[0] if result[0] == result[1] else None


def _lobby_scores(frame, layout, rows, evidence, extra_x, extra_y, on_intro, read_score):
    canvas_w = layout.canvas_width
    # Locate dynamic column anchors so full-screen safe-area shifts never confuse rank with milestone.
    score_xs: list[float] = []
    rank_xs: list[float] = []
    rating_xs: list[float] = []
    rating_y0 = int(round(layout.y_to_canvas(270, "center")))
    rating_y1 = int(round(layout.y_to_canvas(425 if layout.is_ultrawide else 375, "center")))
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
    score_fields = []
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
            # OCR can join the podium pictogram to the caption as "1我的排名".
            if re.sub(r"\s+", "", txt) != "1我的排名":
                rank_pos = _parse_comma_int(txt, lo=1, hi=5_000_000)

        # Bottom-mid milestone score
        if has_box and score_x_range[0] <= cx <= score_x_range[1] and 540 + extra_y <= cy <= 615 + extra_y and any(c.isdigit() for c in txt):
            score_fields.append(r)

    if len(score_fields) == 1:
        milestone = _parse_comma_int(str(score_fields[0]["text"]), lo=0, hi=500_000)
        if milestone is None and on_intro and rating and score_xs:
            milestone = _disputed_milestone(frame, score_fields[0], read_score)
    return rating, rank_pos, milestone, ocr_league, score_cx


def _wide_intro(ev, layout, rating, league, anchors):
    """Clipped introductions still need spatial evidence independent of the title."""
    width, height = layout.canvas_width, layout.canvas_height
    head = {w.text for w in ev.region((0, height*.067, width*.52, height*.38), .83)}
    footer = {w.text for w in ev.region((0, height*.76, width, height*.985), .83)}
    title = bool(head & {"经典系列赛", "世界系列赛", "CLASSICSERIES"})
    clipped = bool(head & {"典系列赛", "经典系列", "界系列赛", "世界系列"})
    score = any("评级分" in w.text or "段位分" in w.text
                for w in ev.region((0, height*.35, width*.45, height*.60), .80))
    choice = bool(footer & {"选车", "选择车辆", "奖励"})
    if title and (anchors or choice or score or "开始" in footer):
        return True
    if clipped and anchors >= 2 and (score or choice):
        return True
    return rating is not None and choice and (score or league is not None)


def read_mp_lobby_status(ocr_words: Iterable[Mapping[str, Any]], *, frame=None, bundle_root=None, read_score=None) -> MPLobbyStatus:
    """Read league, rating, rank position, and milestone score from Classic Series intro OCR."""
    all_rows = [r for r in (ocr_words or ()) if isinstance(r, Mapping) and str(r.get("text", "")).strip()]
    raw_rows = [r for r in all_rows if confidence(r, 1.) >= .55]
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
    labels = {w.text for w in evidence.region((0, 62, 540 + extra_x, 255 if layout.is_ultrawide else 225), .90)}
    upper = "世界系列赛" in labels and any(title in labels for title in UPPER_TITLES)
    # The rule name can rotate. Require independent World Series, countdown,
    # tab and score anchors before accepting an unfamiliar mode.
    rotating = (evidence.unique((45, 169, 466 + extra_x, 255 if layout.is_ultrawide else 211), {"世界系列赛"}, .90)
                and any("结束倒计时" in w.text for w in evidence.region((45, 76, 410 + extra_x, 140 if layout.is_ultrawide else 118)))
                and {"排行榜", "里程碑", "奖励"} <= {w.text for w in evidence.region((45, 615 + extra_y, 785 + extra_x, 700 + extra_y))}
                and "系列赛分数" in merged and "我的评级分" in merged)
    other = any(w.text in {"大师系列赛", "周末系列赛", *TRIAL_TITLES, "周末对决"}
                for w in evidence.region((0, 62, 540 + extra_x, 255 if layout.is_ultrawide else 225), 0))
    on_intro = bool(not other and intro_anchors >= 2 and (classic or upper or rotating))

    rating, rank_pos, milestone, ocr_league, score_cx = _lobby_scores(
        frame, layout, rows, evidence, extra_x, extra_y, on_intro, read_score)
    if layout.is_ultrawide:
        veto = other or re.search(r"试驾|大师系列|周末|擂台|对决|战利品|车辆选择|比赛结果|TOUCHDRIVE", merged.upper())
        on_intro = not veto and (on_intro or _wide_intro(
            evidence, layout, rating, ocr_league, intro_anchors))
    starting = None
    if on_intro and milestone in (None, 0) and rank_pos is None and rating is None and frame is not None:
        from .mp_event_screen import _single_zero, rank_dashes

        dx = max(0, int(round(score_cx - 408))) if score_cx is not None else 0
        if rank_dashes(frame, offset_x=dx) and _single_zero(frame, offset_x=dx):
            # Never manufacture a zero against a faint contradictory number.
            checked, _ = _scale_ocr_rows_to_canvas(all_rows, frame)
            fields = Evidence.read(checked, max_width=canvas_w, max_height=canvas_h)
            rank_area = (70+dx, 543+extra_y, 287+dx, 590+extra_y)
            score_area = (300+dx, 543+extra_y, 525+dx, 590+extra_y)
            if (any(any(c.isdigit() for c in w.text) for w in fields.region(rank_area, 0))
                    or any(w.text != "0" and any(c.isdigit() for c in w.text)
                           for w in fields.region(score_area, 0))):
                return MPLobbyStatus(on_intro, None, "unranked_conflict", observed_text=texts[:24])
            milestone = 0
            if upper and bundle_root is not None:
                starting = _starting_shield(frame, evidence, bundle_root)

    inferred = infer_league_from_rating(rating)
    if starting is not None and ocr_league not in (None, starting):
        league, source = None, "shield_conflict"
    elif starting is not None:
        league, source = starting, "starting_shield"
    elif ocr_league is not None:
        league, source = ocr_league, "ocr_badge"
    elif on_intro and (badge := _adjacent_shield(frame, inferred, bundle_root)) is not None:
        league, source = badge, "league_shield"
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
    """Require a shield underline and dark header without a large Start button."""
    f, layout = to_height_720p(frame)
    if not bgr:
        f = f[:, :, ::-1]
    if layout.is_ultrawide:
        from .td_hud_ultrawide import has_ultrawide_league_underline, mp_car_list_league_ultrawide
        if has_ultrawide_league_underline(f):
            return mp_car_list_league_ultrawide(without_ticket_refill_timer(f, layout), layout, _lime_pixel_fraction, MP_DETAIL_PLAY_BTN_ROI_720P)
    lg = _raw_selected_league(f)
    if lg is None:
        return None
    bx, by, bw, bh = layout.roi_xywh_to_canvas((535, 85, 490, 43), "center", v_anchor="top")
    bar = f[by : by + bh, bx : bx + bw]
    dark_bar_frac = float(np.mean((bar[:, :, 2] <= 55) & (bar[:, :, 1] <= 75) & (bar[:, :, 0] <= 110)))
    if dark_bar_frac < 0.55:
        return None
    # At the start of the World Series intro a large pink rectangle sweeps
    # over the first tab while the header is still black. The tab underline
    # must end before the area below it. Never infer a Back action from it.
    lx, ly = layout.point_to_canvas((LEAGUE_CENTERS[int(lg)], 132), "center", v_anchor="top")
    below = f[ly+7:ly+19, lx-18:lx+19]
    b, g, r = below.transpose(2, 0, 1)
    if ((r >= 190) & (g < 80) & (b >= 55)).mean() >= .50:
        return None
    px, py, pw, ph = layout.roi_xywh_to_canvas(MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
    if _lime_pixel_fraction(f[py : py + ph, px : px + pw]) >= 0.45:
        return None
    return lg


selected_league = mp_car_list_league

def league_tab_point(frame, tier):
    layout = layout_of_frame(frame)
    if layout.is_ultrawide:
        from .td_hud_ultrawide import _CLASSIC_UW_CENTERS, _CLASSIC_UW_CUTOUT_CENTERS, ultrawide_shield_centers
        measured = ultrawide_shield_centers(frame, layout)
        if len(measured) == len(LEAGUE_CENTERS):
            return measured[int(tier)], 152
        centers = _CLASSIC_UW_CUTOUT_CENTERS if layout.safe_inset_left else _CLASSIC_UW_CENTERS
        return round(layout.x_to_canvas(640, "center") + centers[int(tier)] - 800), 152
    return layout.point_to_canvas((LEAGUE_CENTERS[int(tier)], 106), "center", v_anchor="top")


def _lime_pixel_fraction(patch_bgr: np.ndarray) -> float:
    if patch_bgr.size == 0:
        return 0.0
    b, g, r = np.moveaxis(patch_bgr[:, :, :3].astype(np.int16), 2, 0)
    mask = (g >= 180) & (r >= 110) & (b <= 95) & (g-b >= 95) & (r <= g+8)
    return float(np.mean(mask))


def _parse_fuel_pair(ocr_words: Iterable[Mapping[str, Any]]) -> tuple[int | None, int | None]:
    pairs = {fuel_pair(item.get("text", "")) for item in ocr_words} - {(None, None)}
    if any(cur == 0 for cur, _ in pairs):
        return 0, next((cap for cur, cap in pairs if not cur and cap), None)
    return pairs.pop() if len(pairs) == 1 else (None, None)


FUEL_READ_ROI = (478, 629, 178, 68)


def _fuel_box(layout):
    x, y, w, h = layout.roi_xywh_to_canvas(MP_DETAIL_FUEL_ROI_720P, "center", v_anchor="bottom")
    # Include the full-tank message immediately above the digits.
    banner = min(y, round(h / 3))
    y, h = y - banner, h + banner
    if layout.is_tall:
        x, y = max(0, x - 24), max(0, y - 14)
        w, h = min(layout.canvas_width - x, w + 48), min(layout.canvas_height - y, h + 18)
    return x, y, w, h


def detail_fuel_rows(frame, rows, read_roi, *, detail=None, pulse=False):
    """Only supplement a missing fraction. Never decode a slash from a digit like 575."""
    from .screen_evidence import merged
    from .screen_risk import PRICE_OR_CONFIRMATION, risk_words

    layout = layout_of_frame(frame)
    x, y, w, h = _fuel_box(layout)
    area = (x, y, x+w+1, y+h+1)
    words = list(Evidence.for_frame(rows, frame).region(area, 0))
    if any(fuel_pair(word.text)[0] == 0 for word in words):
        return []
    prior = [word.text for word in words
             if re.search(r"\d", word.text) and not re.search(r"小时|分|秒|补充", word.text)]
    # A faint fraction, a zero or several readings are not missing evidence.
    if len(prior) > 1 or (prior and (not prior[0].isascii() or not prior[0].isdigit()
                                   or prior[0].startswith("0"))):
        return []
    if detail is None:
        detail = read_mp_detail_status(frame, rows, require_verified_fuel=True)

    if (detail.fuel_cur is not None or detail.blocked_reason or not (detail.play_button_lit or pulse)
            or detail.touchdrive_on is None or (detail.play_button_text or "").upper() not in _DETAIL_PLAY_TOKENS
            or risk_words(rows) or PRICE_OR_CONFIRMATION.search(merged(rows))):
        return []
    from .detail_fuel_italic import verified_fuel_crops
    return verified_fuel_crops(frame, layout, read_roi, prior)


def _detail_fields(frame, raw, bgr, require_verified_fuel):
    f, layout = to_height_720p(frame)
    if not bgr:
        f = f[:, :, ::-1]
    # Only independent highlights in the active viewport can establish display gain.
    # A dimmed button on an otherwise bright page is deliberately left untouched.
    from .engine.menu_evidence import menu_pixels
    f = menu_pixels(f)

    px, py, pw, ph = layout.roi_xywh_to_canvas(MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
    lime_frac = _lime_pixel_fraction(f[py : py + ph, px : px + pw])
    play_lit = lime_frac >= 0.45

    rows = [
        r for r in raw
        if isinstance(r, Mapping) and str(r.get("text", "")).strip() and confidence(r, 1.) >= .55
    ]
    from .engine.classic_detail_reader import resolve_detail_td_on

    td_on = resolve_detail_td_on(
        f,
        layout,
        rows,
        px,
        layout.roi_xywh_to_canvas(MP_DETAIL_TD_ON_ROI_720P, "right", v_anchor="bottom"),
        layout.roi_xywh_to_canvas(MP_DETAIL_TD_OFF_ROI_720P, "right", v_anchor="bottom"),
        _lime_pixel_fraction,
    )

    fuel_rows = []
    btn_texts: list[str] = []
    all_texts: list[str] = []
    fx, fy, fw, fh = _fuel_box(layout)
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
    if fuel_max:
        fuel_cur = min(fuel_cur, fuel_max)  # Never carry an overflow into the next identity check.
    if fuel_cur is None and any(re.fullmatch(r"(?:\d{1,2}:)?[0-5]?\d:[0-5]\d", str(row["text"]).strip())
                                and confidence(row, 0) >= .90 for row in fuel_rows if row.get("box")):
        fuel_cur = 0
    if fuel_cur is None and any("油箱已满" in str(row["text"]) for row in fuel_rows):
        fuel_cur = 1  # A lower bound, never invent the tank size.
    return f, layout, td_on, play_lit, btn_texts, all_texts, fuel_cur, fuel_max


def read_mp_detail_status(
    frame: np.ndarray,
    ocr_words: Iterable[Mapping[str, Any]] = (),
    *,
    bgr: bool = True,
    require_verified_fuel: bool = False,
    allow_pulse: bool = True,
) -> MPDetailStatus:
    """Verify PLAY button, fuel, TouchDrive ON/OFF, and Star-Up/Unlock/Refill guards."""
    from .engine.start_button_readiness import pulse_start
    from .screen_risk import vehicle_risk_rows

    raw = tuple(ocr_words or ())
    f, layout, td_on, play_lit, btn_texts, all_texts, fuel_cur, fuel_max = _detail_fields(
        frame, raw, bgr, require_verified_fuel)
    px, py, pw, ph = layout.roi_xywh_to_canvas(MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
    fx, fy, fw, fh = _fuel_box(layout)
    if allow_pulse and layout.is_ultrawide and not play_lit:
        play_lit = pulse_start(frame if bgr else frame[:, :, ::-1], raw)
    btn_joined = " ".join(btn_texts).strip()
    btn_upper = btn_joined.upper()
    all_upper = " ".join(all_texts).upper()

    evidence = Evidence.for_frame(vehicle_risk_rows(raw, frame, bgr=bgr), f)
    fuel_values = {_parse_fuel_pair([{"text": w.text}]) for w in
                   evidence.region((fx, fy, fx+fw+1, fy+fh+1), 0)} - {(None, None)}
    if fuel_cur == 1 and fuel_max is None and any(cur == 0 for cur, _ in fuel_values):
        fuel_cur = None
    if (0, None) in fuel_values and any(cur == 0 and cap for cur, cap in fuel_values):
        fuel_values.discard((0, None))
    blocked = len(fuel_values) > 1
    blocked_reason = "conflicting_fuel" if blocked else None
    if blocked:
        fuel_cur, fuel_max = None, None
    raw_button = "".join(w.text.upper() for w in evidence.region((px-20, py-20, px+pw+21, py+ph+21), 0))
    from .screen_risk import event_menu_warning
    if (re.search(r"购买|买油|点券|蓝币|充值|支付|消耗|消费|加油|补票|补油|花费|[¥￥$£€]|PURCHASE|REFILL|VOUCHER|PAYNOW", evidence.all_text)
            or event_menu_warning(f, (r for r in raw if isinstance(r, Mapping)))):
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

    # Check the interior even if OCR still reads PLAY. Outside the button,
    # the moving blue showroom has no bearing on the cost.
    has_explicit_play_text = any(tok in btn_upper for tok in _DETAIL_PLAY_TOKENS) and not re.search(r"\d", btn_upper)
    inner_btn_roi = layout.roi_xywh_to_canvas((1000, 622, 210, 56), "right", v_anchor="bottom")
    if not blocked and re.search(r"\d", btn_upper):
        blocked, blocked_reason = True, "currency_guard:price_on_play_button"
    if not blocked and has_blue_token_pixels(f, inner_btn_roi, step_x=2, step_y=2, min_hits=5)[0]:
        blocked, blocked_reason = True, "currency_guard:blue_token_on_play_button"

    fuel_ok = (
        (fuel_cur is not None and fuel_cur > 0)
        if require_verified_fuel
        else (fuel_cur is None or fuel_cur > 0)
    )
    # Intro, standings and guide pages can have the same illuminated Start control.
    # A detail must also expose the independent TD selector and a positive PLAY label.
    playable = bool(play_lit and has_explicit_play_text and td_on is not None and not blocked and fuel_ok)

    return MPDetailStatus(play_lit, btn_joined or None, blocked, blocked_reason,
                          fuel_cur, fuel_max, td_on, playable)
