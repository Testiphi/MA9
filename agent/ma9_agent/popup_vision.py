"""Popup geometry and visual evidence. No controller input or frame acquisition."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable, Iterable, Mapping

import cv2
import numpy as np

from .currency_guard import REFILL_MODAL_ROIS_720P, is_forbidden_purchase_visual
from .track_recognizer import mp_navigation_blocked
from .screen_evidence import center as _box_center
from .viewport import (
    Anchor,
    VAnchor,
    infer_row_bounds,
    layout_of_frame,
    to_canvas_rgb,
    try_to_height_720p,
)


def _normalize_frame_720p_rgb(frame: np.ndarray, *, bgr: bool = True) -> np.ndarray:
    rgb, _ = to_canvas_rgb(frame, bgr=bgr)
    return rgb


def _norm_text(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(text))).strip().upper()


def _in_roi(
    word: Mapping[str, Any],
    roi: tuple[int, int, int, int],
    *,
    max_width: int | None = None,
    max_height: int | None = None,
) -> bool:
    x, y, w, h = roi
    mw = max(1280, int(round(x + w)), max_width or 0)
    mh = max(720, int(round(y + h)), max_height or 0)
    center = _box_center(word.get("box"), max_width=mw, max_height=mh)
    if center is None:
        return False
    cx, cy = center
    return x <= cx <= x + w and y <= cy <= y + h


def _join_roi_text(words: list[dict[str, Any]], roi: tuple[int, int, int, int]) -> str:
    return " ".join(str(w.get("text", "")).strip() for w in words if _in_roi(w, roi)).strip()


def _find_word_center(
    words: list[dict[str, Any]],
    keywords: Iterable[str],
    *,
    roi: tuple[int, int, int, int] | None = None,
    frame: np.ndarray | None = None,
) -> tuple[int, int] | None:
    kw_list = [k.upper() for k in keywords]
    mw, mh = infer_row_bounds(words, frame)
    if roi is not None:
        mw = max(mw, int(round(roi[0] + roi[2])))
        mh = max(mh, int(round(roi[1] + roi[3])))
    for w in words:
        if roi is not None and not _in_roi(w, roi, max_width=mw, max_height=mh):
            continue
        u = _norm_text(w.get("text"))
        if any(k in u for k in kw_list):
            center = _box_center(w.get("box"), max_width=mw, max_height=mh)
            if center is not None:
                return int(round(center[0])), int(round(center[1]))
    return None


# ---------------------------------------------------------------------------
# Pure-NumPy visual detectors on Unity Expand canvases (16:9 / 16:10 / 3:2 / 20:9)
# ---------------------------------------------------------------------------

def is_modal_top_bar_dimmed(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Return True when the top navigation bar is dimmed by a foreground modal overlay."""
    rgb, layout = to_canvas_rgb(frame, bgr=bgr)
    top_pts: tuple[tuple[int, int, Anchor], ...] = (
        (38, 29, "left"),
        (144, 29, "left"),
        (624, 29, "center"),
        (1249, 29, "right"),
    )
    dim_cnt = 0
    for x, y, anc in top_pts:
        cx, cy = layout.point_to_canvas((x, y), anc, v_anchor="top")
        if int(rgb[cy, cx].max()) <= 105:
            dim_cnt += 1
    return dim_cnt >= 3


def find_modal_pink_close_x(frame: np.ndarray, *, bgr: bool = True) -> tuple[int, int] | None:
    """Locate a pink/red modal close-X button in the upper-right on a dimmed backdrop."""
    if not is_modal_top_bar_dimmed(frame, bgr=bgr):
        return None
    rgb, layout = to_canvas_rgb(frame, bgr=bgr)

    # Scan upper-right modal close-X zone across centered and right/stretched modals.
    ch, cw = rgb.shape[:2]
    x0 = max(0, int(round(layout.x_to_canvas(806, "center"))))
    x1 = min(cw, int(round(layout.x_to_canvas(1260, "right"))))
    y0 = max(0, int(round(layout.y_to_canvas(73, "top"))))
    y1 = min(ch, int(round(layout.y_to_canvas(334, "center"))))
    patch = rgb[y0:y1, x0:x1].astype(np.int16)
    r, g, b = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
    pink = (r >= 185) & (g <= 75) & (b >= 35) & (b <= 155) & ((r - g) >= 115)
    if int(pink.sum()) < 24:
        return None

    # Find connected component matching a compact close-X button (~20..85px square)
    num_labels, _labels, stats, centroids = cv2.connectedComponentsWithStats(
        pink.astype(np.uint8), connectivity=8
    )
    best: tuple[int, int, int] | None = None
    for idx in range(1, num_labels):
        area = int(stats[idx, cv2.CC_STAT_AREA])
        bw = int(stats[idx, cv2.CC_STAT_WIDTH])
        bh = int(stats[idx, cv2.CC_STAT_HEIGHT])
        if area < 24 or bw < 14 or bh < 14 or bw > 160 or bh > 110:
            continue
        aspect = max(bw, bh) / max(1, min(bw, bh))
        if aspect > 2.8:
            continue
        cx = x0 + int(round(float(centroids[idx][0])))
        cy = y0 + int(round(float(centroids[idx][1])))
        if best is None or area > best[0]:
            best = (area, cx, cy)
    return (best[1], best[2]) if best is not None else None


def season_hero_art(frame, rows, cross, *, bgr=True):
    """Red/pink artwork on an undimmed Season Events home hero banner is never a modal close-X."""
    from .screen_evidence import Evidence

    canvas, layout = try_to_height_720p(frame)
    if canvas is None or cross is None:
        return False
    hero_x0 = layout.x_to_canvas(430, "center")
    hero_x1 = layout.x_to_canvas(1235, "right")
    hero_y0 = layout.y_to_canvas(72, "top")
    hero_y1 = layout.y_to_canvas(340, "center")
    if not (hero_x0 <= cross[0] <= hero_x1 and hero_y0 <= cross[1] <= hero_y1):
        return False
    image = canvas if bgr else canvas[:, :, ::-1]
    # Both top Free-Pack bar and active bottom Season tab must be bright and completely undimmed.
    fx, fy, fw, fh = layout.roi_xywh_to_canvas((1005, 12, 180, 32), "right", v_anchor="top")
    if float(image[fy:fy + fh, fx:fx + fw].max(axis=2).mean()) < 195.0:
        return False
    sx, sy, sw, sh = layout.roi_xywh_to_canvas((220, 635, 210, 73), "center", v_anchor="bottom")
    if float((image[sy:sy + sh, sx:sx + sw].min(axis=2) > 225).mean()) < 0.45:
        return False
    words = Evidence.for_frame(rows, canvas)
    bot_bounds = layout.bounds_ltrb_to_canvas((0, 610, 1280, 720), "stretch", v_anchor="bottom")
    bottom = {w.text for w in words.region(bot_bounds, 0.75)}
    if not (bottom & {"赛季", "赛季赛事"}) or len(bottom & {"通行证", "每日", "赛事", "多人", "游戏", "俱乐部", "单人"}) < 3:
        return False
    hero_bounds = (
        int(round(layout.x_to_canvas(425, "center"))),
        int(round(layout.y_to_canvas(75, "top"))),
        int(round(layout.x_to_canvas(1245, "right"))),
        int(round(layout.y_to_canvas(585, "bottom"))),
    )
    hero_text = "".join(w.text for w in words.region(hero_bounds, 0.75))
    if "信息" not in hero_text or not any(k in hero_text for k in ("进入", "开始")):
        return False
    return any(k in hero_text for k in ("已就绪", "挑战结束于", "时间还剩", "赛事结束倒计时"))


def season_banner_art(frame, rows, *, bgr=True):
    """The red pack on the season landing page is not a close button."""
    from .screen_evidence import Evidence
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return False
    words = Evidence.for_frame(rows, canvas)
    title_bounds = layout.bounds_ltrb_to_canvas((160, 102, 270, 151), "center", v_anchor="center")
    if not words.unique(title_bounds, {"山道宗师:第二赛季"}, .93):
        return False
    image = canvas if bgr else canvas[:, :, ::-1]
    # Red wrapper under the possible X, the purple and gold packs beside it,
    # the orange diagonal and the white View button. A real glyph fails here.
    for y, x, h, w, colors in ((211, 837, 28, 45, (58, 56, 223)),
                               (133, 833, 30, 35, (155, 41, 125)),
                               (229, 728, 36, 46, (38, 138, 190)),
                               (261, 414, 138, 178, (19, 127, 212)),
                               (485, 976, 59, 245, (245, 245, 245))):
        cx, cy, cw, ch = layout.roi_xywh_to_canvas((x, y, w, h), "center", v_anchor="center")
        if np.max(np.abs(image[cy:cy+ch, cx:cx+cw].mean(axis=(0, 1)) - colors)) > 16:
            return False
    wx, wy, ww, wh = layout.roi_xywh_to_canvas((837, 211, 45, 28), "center", v_anchor="center")
    white = image[wy:wy+wh, wx:wx+ww].min(axis=2) > 205
    return np.count_nonzero(white) <= 6 and not white[3:24, 8:38].any()


def is_yellow_promo_visual(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Detect the bright-yellow promo bundle popup with dark side backdrop and red X."""
    rgb, layout = to_canvas_rgb(frame, bgr=bgr)

    def px(
        x: int,
        y: int,
        anchor: Anchor = "center",
        v_anchor: VAnchor = "center",
    ) -> tuple[int, int, int]:
        cx, cy = layout.point_to_canvas((x, y), anchor, v_anchor=v_anchor)
        p = rgb[cy, cx]
        return int(p[0]), int(p[1]), int(p[2])

    yellow_pts = ((192, 96), (1103, 96), (192, 614), (1103, 614))
    y_hits = sum(1 for x, y in yellow_pts if (c := px(x, y))[0] >= 220 and c[1] >= 195 and c[2] <= 65)
    if y_hits < 3:
        return False

    dark_pts: tuple[tuple[int, int, Anchor], ...] = ((77, 336, "left"), (1200, 336, "right"))
    d_hits = sum(1 for x, y, anc in dark_pts if (c := px(x, y, anc, "center"))[0] <= 48 and c[1] <= 48 and c[2] <= 60)
    if d_hits < 2:
        return False

    red_x_pts = ((1079, 117), (1070, 108), (1089, 127), (1089, 108), (1070, 127))
    rx_hits = sum(1 for x, y in red_x_pts if (c := px(x, y))[0] >= 175 and c[1] <= 85 and c[2] <= 115)
    return rx_hits >= 2


def is_syndicate_hazard_full_visual(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Detect Drive Syndicate hazard-full (15/15) popup with orange shield & red close X."""
    rgb, layout = to_canvas_rgb(frame, bgr=bgr)
    x0, y0 = layout.point_to_canvas((264, 269), "center", v_anchor="center")
    x2, y2 = layout.point_to_canvas((1019, 200), "center", v_anchor="center")
    x3, y3 = layout.point_to_canvas((29, 29), "left", v_anchor="top")
    r0, g0, b0 = map(int, rgb[y0, x0])
    r2, g2, b2 = map(int, rgb[y2, x2])
    r3, g3, b3 = map(int, rgb[y3, x3])
    orange_shield = r0 >= 205 and 115 <= g0 <= 175 and b0 <= 85
    red_close_bg = r2 >= 175 and g2 <= 70 and b2 <= 65
    top_dim = max(r3, g3, b3) <= 115
    return orange_shield and red_close_bg and top_dim


def is_season_carousel_confirm_lit(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Return True when the season-update carousel's last-slide lime Confirm button is lit."""
    rgb, layout = to_canvas_rgb(frame, bgr=bgr)
    pts = ((969, 524), (1151, 524), (969, 501), (1151, 547))
    hits = 0
    for x, y in pts:
        cx, cy = layout.point_to_canvas((x, y), "center", v_anchor="center")
        r, g, b = map(int, rgb[cy, cx])
        if 150 <= r <= 235 and g >= 210 and b <= 110:
            hits += 1
    return hits >= 3


def is_season_carousel_visual(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Detect the multi-slide season/version update carousel by dark frame + pager dots."""
    rgb, layout = to_canvas_rgb(frame, bgr=bgr)

    top_pts: tuple[tuple[int, Anchor], ...] = (
        (38, "left"), (192, "left"), (640, "center"), (1055, "right"), (1238, "right"),
    )
    top_dark = 0
    for x, anc in top_pts:
        cx, cy = layout.point_to_canvas((x, 29), anc, v_anchor="top")
        c = rgb[cy, cx]
        if c[0] <= 24 and c[1] <= 68 and 18 <= c[2] <= 125:
            top_dark += 1
    if top_dark < 4:
        return False

    bg_xs = (461, 557, 640, 723, 819)
    bg_dark_rs = []
    for x in bg_xs:
        cx, cy = layout.point_to_canvas((x, 643), "center", v_anchor="center")
        if rgb[cy, cx, 0] <= 20 and rgb[cy, cx, 1] <= 60 and 28 <= rgb[cy, cx, 2] <= 110:
            bg_dark_rs.append(int(rgb[cy, cx, 0]))
    if len(bg_dark_rs) < 4:
        return False
    avg_bg_r = sum(bg_dark_rs) / len(bg_dark_rs)

    # Scan pager dots row at centered y=620 across centered x=441..839 step 6
    dot_y = layout.point_to_canvas((640, 620), "center", v_anchor="center")[1]
    dot_x0 = layout.point_to_canvas((441, 620), "center", v_anchor="center")[0]
    dot_x1 = layout.point_to_canvas((840, 620), "center", v_anchor="center")[0]
    dot_xs = list(range(dot_x0, dot_x1, 6))
    clusters: list[tuple[int, bool]] = []
    in_run = False
    run_start = 0
    peak = (0, 0, 0)
    for idx in range(len(dot_xs) + 1):
        is_dot = False
        r = g = b = 0
        if idx < len(dot_xs):
            r, g, b = map(int, rgb[dot_y, dot_xs[idx]])
            is_dot = r >= 28 and g >= 50 and b >= 76 and ((r - avg_bg_r) >= 22 or r >= 180)
        if is_dot:
            if not in_run:
                in_run = True
                run_start = idx
                peak = (r, g, b)
            elif r > peak[0]:
                peak = (r, g, b)
        elif in_run:
            run_len = idx - run_start
            if 1 <= run_len <= 4:
                cx = (dot_xs[run_start] + dot_xs[idx - 1]) // 2
                is_bright = peak[0] >= 190 and peak[1] >= 195 and peak[2] >= 205
                is_dim = (not is_bright) and 28 <= peak[0] <= 135 and peak[1] >= 50 and peak[2] >= 76
                if is_bright or is_dim:
                    clusters.append((cx, is_bright))
            in_run = False

    bright_cnt = sum(1 for _, is_b in clusters if is_b)
    dim_cnt = len(clusters) - bright_cnt
    if bright_cnt != 1 or dim_cnt < 2 or len(clusters) > 12:
        return False
    good_gaps = sum(
        1
        for i in range(1, len(clusters))
        if 20 <= (clusters[i][0] - clusters[i - 1][0]) <= 90
    )
    return good_gaps >= max(2, len(clusters) - 2)


def is_in_race_pause_menu_visual(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Detect the 5-white-button vertical in-race pause menu on the right side."""
    rgb, layout = to_canvas_rgb(frame, bgr=bgr)
    btn_ys = (216, 317, 422, 528, 634)
    xl, xr = 979, 1209
    white_rows = 0
    for y in btn_ys:
        cxl, cy = layout.point_to_canvas((xl, y), "right", v_anchor="center")
        cxr, _ = layout.point_to_canvas((xr, y), "right", v_anchor="center")
        w1 = int(rgb[cy, cxl].min()) >= 230
        w2 = int(rgb[cy, cxr].min()) >= 230
        if w1 and w2:
            white_rows += 1
    dark_pts = ((979, 144), (1209, 144), (931, 216), (931, 422), (1257, 216), (1257, 634))
    dark_hits = 0
    for x, y in dark_pts:
        cx, cy = layout.point_to_canvas((x, y), "right", v_anchor="center")
        if rgb[cy, cx, 0] <= 58 and rgb[cy, cx, 1] <= 62 and rgb[cy, cx, 2] <= 88:
            dark_hits += 1
    return white_rows >= 4 and dark_hits >= 4


# ---------------------------------------------------------------------------
# Pure OCR + optional visual popup classifier
# ---------------------------------------------------------------------------

def _is_concurrent_login_text(merged: str) -> bool:
    if "CONCURRENT" in merged and ("ACCESS" in merged or "DETECTED" in merged):
        return True
    if ("ANOTHER DEVICE" in merged or "DIFFERENT DEVICE" in merged) and "LOG" in merged:
        return True
    if "并行存取行为" in merged and ("另一台设备" in merged or "其他设备" in merged):
        return True
    if "异地登录" in merged or "账号已在其他设备" in merged or "其他设备登录" in merged.replace(" ", ""):
        return True
    return False


DYNAMIC_REWARD_CARD_XS_720P: tuple[int, ...] = (130, 360, 590, 820, 1050)
DYNAMIC_REWARD_CARD_Y_720P: int = 410


def pick_dynamic_reward_card(
    ocr_words: Iterable[Mapping[str, Any]],
    frame: np.ndarray | None = None,
    *,
    bgr: bool = True,
    custom_picker: Callable[[list[dict[str, Any]]], int | None] | None = None,
) -> tuple[tuple[int, int], list[dict[str, Any]]]:
    """Choose a card on the '动态奖励 / 从这组奖励中选一个' screen.

    Default rule: leftmost card WITHOUT a red trade-coin badge ('交易价格' / pink-red pill);
    if every card converts to trade coins, falls back to the leftmost card.
    ``custom_picker(candidates)`` may return a 0-based card index to override selection.
    """
    reliable = [
        row for row in (ocr_words or ())
        if isinstance(row, Mapping) and str(row.get("text", "")).strip()
    ]
    rgb, layout = to_canvas_rgb(frame, bgr=bgr) if frame is not None else (None, layout_of_frame(None))
    mw, mh = infer_row_bounds(reliable, frame)
    trade_xs: list[float] = []
    for row in reliable:
        t_u = _norm_text(row.get("text"))
        if "交易价格" in t_u or "TRADE" in t_u:
            c = _box_center(row.get("box"), max_width=mw, max_height=mh)
            if c is not None:
                trade_xs.append(c[0])

    band_y0 = int(round(layout.y_to_canvas(490, "center")))
    band_y1 = int(round(layout.y_to_canvas(525, "center")))
    card_y0 = layout.y_to_canvas(270, "center")
    card_y1 = layout.y_to_canvas(530, "center")
    candidates: list[dict[str, Any]] = []
    for idx, ref_cx in enumerate(DYNAMIC_REWARD_CARD_XS_720P):
        cx, cy = layout.point_to_canvas((ref_cx, DYNAMIC_REWARD_CARD_Y_720P), "center", v_anchor="center")
        red_px = 0
        if rgb is not None:
            ch, cw = rgb.shape[:2]
            patch = rgb[max(0, band_y0):min(ch, band_y1), max(0, cx - 45):min(cw, cx + 45)].astype(np.int16)
            r, g, b = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
            red_px = int(np.sum((r >= 175) & (g <= 65) & (b >= 30) & (b <= 125) & ((r - g) >= 110)))
        ocr_trade = any(abs(cx - tx) <= 95 for tx in trade_xs)
        card_texts = [
            str(row.get("text", "")).strip()
            for row in reliable
            if (c := _box_center(row.get("box"), max_width=mw, max_height=mh)) is not None
            and abs(c[0] - cx) <= 95
            and card_y0 <= c[1] <= card_y1
        ]
        candidates.append(
            {
                "index": idx,
                "center": (cx, cy),
                "has_red_trade_badge": bool(ocr_trade or red_px >= 80),
                "red_badge_px": red_px,
                "texts": card_texts,
            }
        )

    chosen_idx: int | None = None
    if callable(custom_picker):
        try:
            res = custom_picker(candidates)
            if isinstance(res, int) and 0 <= res < len(candidates):
                chosen_idx = res
        except Exception:
            chosen_idx = None

    if chosen_idx is None:
        chosen_idx = next(
            (c["index"] for c in candidates if not c["has_red_trade_badge"]),
            0,
        )
    return candidates[chosen_idx]["center"], candidates


PASS_UNLOCK_CHECK = "season_pass_unlock_needs_verification"
DAILY_AD_CHECK = "daily_offer_needs_verified_x"

_REFILL_HEADERS = {"补充油量", "加满油", "加速加油", "立即加油", "补充门票",
                   "REFILLFUEL", "FASTFORWARD", "REFILLTICKETS", "REFILLTICKET"}


def _refill_cross(frame):
    return _modal_cross(frame, top=140)


def _modal_cross(frame, *, top):
    """Find one white X on a pink square. Never substitute a static coordinate."""
    canvas, layout = try_to_height_720p(frame)
    if (canvas is None or not is_modal_top_bar_dimmed(canvas)
            or is_forbidden_purchase_visual(canvas) or mp_navigation_blocked(canvas)):
        return None
    px0, py0, pw, ph = layout.roi_xywh_to_canvas((900, 95, 340, 205), "center", v_anchor="center")
    patch = canvas[py0:py0 + ph, px0:px0 + pw]
    mask = cv2.inRange(patch, (35, 0, 185), (155, 75, 255))
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    points = []
    for x, y, w, h, area in stats[1:]:
        if not (32 <= w <= 60 and 32 <= h <= 60 and abs(w-h) <= 4 and area >= w*h*.62):
            continue
        square = cv2.resize(patch[y:y+h, x:x+w], (32, 32))
        white = square.min(axis=2) > 180
        yy, xx = np.where(white)
        if not (70 <= len(xx) <= 245 and np.trace(white) >= 15 and np.trace(white[:, ::-1]) >= 15
                and np.mean(np.minimum(abs(xx-yy), abs(xx+yy-31)) <= 3) > .94):
            continue
        points.append((int(px0+x+w//2), int(py0+y+h//2)))
    bl, bt, br, bb = layout.bounds_ltrb_to_canvas((995, top, 1195, 235), "center", v_anchor="center")
    if len(points) == 1 and bl <= points[0][0] <= br and bt <= points[0][1] <= bb:
        return points[0]
    return None


def _refill_proof(frame, words):
    layout = layout_of_frame(frame)
    header_roi = layout.roi_xywh_to_canvas(REFILL_MODAL_ROIS_720P["header"], "center", v_anchor="center")
    headers = []
    for word in words:
        text = _norm_text(word.get("text", "")).replace(" ", "")
        if re.search(r"确认|确定|取消|是否|购买|支付|充值|点券|消耗|花费|使用蓝币|价格|元|￥|¥|\$|€|£|"
                     r"CONFIRM|CANCEL|BUY|PAY|SPEND|PURCHASE|VOUCHER", text):
            return None
        if text in _REFILL_HEADERS and _in_roi(word, header_roi):
            if word.get("confidence", 0) < .90:
                return None
            headers.append(text)
    point = _refill_cross(frame) if len(headers) == 1 else None
    return (headers[0], point) if point else None


def _daily_ad_layout(frame):
    """Only the observed full-size yellow campaign, never a payment sheet."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None or not is_modal_top_bar_dimmed(canvas):
        return False
    for x, y in ((170, 93), (1100, 626), (1062, 100), (1098, 137)):
        cx, cy = layout.point_to_canvas((x, y), "center", v_anchor="center")
        b, g, r = canvas[cy, cx]
        if not (b < 35 and 200 < g < 250 and r > 225):
            return False
    for x in (536, 742):
        cx, cy = layout.point_to_canvas((x, 580), "center", v_anchor="center")
        b, g, r = canvas[cy, cx]
        if not (b < 35 and g > 225 and 120 < r < 190):
            return False
    px, py, pw, ph = layout.roi_xywh_to_canvas((1061, 99, 39, 39), "center", v_anchor="center")
    b, g, r = canvas[py:py + ph, px:px + pw].transpose(2, 0, 1)
    pink = (b > 45) & (b < 135) & (g < 95) & (r > 215)
    return (200 < np.count_nonzero(pink) < 370
            and np.trace(pink) >= 25 and np.trace(pink[:, ::-1]) >= 25)


def _daily_ad_text(words, *, frame=None):
    layout = layout_of_frame(frame)
    required = {
        "每日超能礼包": layout.roi_xywh_to_canvas((608, 140, 64, 60), "center", v_anchor="center"),
        "超值特惠每日仅此一次!": layout.roi_xywh_to_canvas((606, 207, 68, 46), "center", v_anchor="center"),
        "立即购买": layout.roi_xywh_to_canvas((610, 550, 60, 68), "center", v_anchor="center"),
    }
    artifact_roi = layout.roi_xywh_to_canvas((975, 385, 50, 45), "center", v_anchor="center")
    panel_roi = layout.roi_xywh_to_canvas((154, 72, 972, 576), "center", v_anchor="center")
    cross_roi = layout.roi_xywh_to_canvas((1053, 92, 55, 53), "center", v_anchor="center")
    seen = set()
    for word in words:
        text = _norm_text(word.get("text", "")).replace(" ", "")
        if not text:
            continue
        if text in required:
            if (text in seen or word.get("confidence", 0) < .90
                    or not _in_roi(word, required[text])):
                return False
            seen.add(text)
        elif (text == "9" and word.get("confidence", 1) < .2 and _in_roi(word, artifact_roi)):
            # A faint OCR artifact over the white car in the archived full frame.
            continue
        elif (re.search(r"购买|支付|充值|点券|蓝币|确认|取消|消耗|花费|确定|元|￥|¥|\$|€|£|BUY|PAY|SPEND|CANCEL|PURCHASE", text)
              or (_in_roi(word, panel_roi)
                  and not (text in ("X", "×") and _in_roi(word, cross_roi)))):
            return False
    return seen == required.keys()


def _pass_unlock_target(frame, text, close, *, bgr):
    """Gate a close-only candidate. No claim or paid button is ever a target."""
    if frame is None or not close:
        return None
    rgb, layout = to_canvas_rgb(frame, bgr=bgr)
    bl, bt, br, bb = layout.bounds_ltrb_to_canvas((1104, 128, 1132, 156), "center", v_anchor="center")
    if not (bl <= close[0] <= br and bt <= close[1] <= bb):
        return None
    # Only the right-side upsell label is expected. A confirmation, price,
    # concurrent login or refill on top of it must stop the task.
    body = text.replace("购买赛季通行证", "")
    if any(x in body for x in ("购买", "蓝币", "消耗", "确定", "确认", "取消", "点券", "充值",
                               "支付", "补充", "加油", "门票", "动态奖励", "连接失败", "重新连接",
                               "PURCHASE", "SPEND", "CANCEL", "CONFIRM", "REFILL", "BUY", "VOUCHER")):
        return None
    if re.search(r"[$¥￥€£]|\d(?:元|円)", body):
        return None
    for x in (255, 775):
        rx, ry, rw, rh = layout.roi_xywh_to_canvas((x, 531, 243, 55), "center", v_anchor="center")
        red, green, blue = rgb[ry:ry + rh, rx:rx + rw].transpose(2, 0, 1)
        if np.mean((red > 180) & (green > 120) & (blue < 105)) < 0.70:
            return None
    return close


def star_notice_later(frame, words):
    """Only the white Later button on the two-button blueprint notice can be returned."""
    from .screen_evidence import Evidence, only
    from .screen_risk import risk_words, store_grid

    canvas, layout = try_to_height_720p(frame)
    if (canvas is None or risk_words(words)
            or store_grid(words, frame=canvas) or is_forbidden_purchase_visual(canvas)):
        return None
    rows = Evidence.for_frame(words, canvas)
    if re.search("确认|确定|取消|是否|支付|解锁|兑换|售价|价格|账号|登录|授权|协议|同意|重试|"
                 "CONFIRM|PRICE|CANCEL|ACCOUNT|AGREE|LOGIN", rows.all_text):
        return None
    for text, area in (("你有足够的图纸来提升车库了!", (580,104,690,145)),
                       ("升星就绪!", (431,177,506,225)), ("新车辆性能分上限", (417,490,495,527))):
        mapped = layout.bounds_ltrb_to_canvas(area, "center", v_anchor="center")
        if not rows.unique(mapped, (text,), .90):
            return None
    cap_bounds = layout.bounds_ltrb_to_canvas((584, 497, 653, 555), "center", v_anchor="center")
    cap = only(w for w in rows.region(cap_bounds, .95)
               if re.fullmatch(r"[1-9],?\d{3}", w.text))
    model_bounds = layout.bounds_ltrb_to_canvas((775, 496, 913, 560), "center", v_anchor="center")
    model = sorted(rows.region(model_bounds, .90), key=lambda w: (w.y, w.x))
    btn_strip = layout.bounds_ltrb_to_canvas((0, 582, 1280, 720), "stretch", v_anchor="bottom")
    buttons = sorted(rows.region(btn_strip, 0), key=lambda w: w.x)
    if not cap or not model or len(buttons) not in (1, 2):
        return None
    later = buttons[0]
    star = buttons[1] if len(buttons) == 2 else None
    lx_ref, ly_ref = layout.point_to_canvas((437, 644), "center", v_anchor="bottom")
    sx_ref, sy_ref = layout.point_to_canvas((841, 644), "center", v_anchor="bottom")
    if (later.text != "稍后查看" or later.score < .95 or abs(later.x - lx_ref) > 8 or abs(later.y - ly_ref) > 6
            or star and (star.text != "升星" or star.score < .95 or abs(star.x - sx_ref) > 8 or abs(star.y - sy_ref) > 6)):
        return None
    wx, wy, ww, wh = layout.roi_xywh_to_canvas((267, 610, 341, 67), "center", v_anchor="bottom")
    white = canvas[wy:wy + wh, wx:wx + ww].min(axis=2) > 234
    if white.mean() < .86 or not white[:, :70].all() or not white[:, -70:].all():
        return None
    identity = ("".join(w.text for w in model), cap.text)
    rx, ry, rw, rh = layout.roi_xywh_to_canvas((673, 610, 339, 67), "center", v_anchor="bottom")
    right = canvas[ry:ry + rh, rx:rx + rw]
    lime = cv2.inRange(right, (0, 208, 150), (95, 255, 237))
    if star and cv2.countNonZero(lime) >= .68 * lime.size:
        return later.point, identity
    # The highlight can cover even the text of the right button. This
    # is only permission to wait. No coordinates until both are visible.
    if (right[:, :, 1] >= 210).mean() > .92 and right[:, :, 0].mean() > 65:
        return None, identity


def mechanic_controls_visible(frame):
    """Cheap candidate only. Identify the controls, independent of guide artwork."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return False
    bx0 = int(round(layout.x_to_canvas(500, "center")))
    bx1 = int(round(layout.x_to_canvas(1250, "right")))
    by0 = int(round(layout.y_to_canvas(575, "bottom")))
    by1 = int(round(layout.y_to_canvas(694, "bottom")))
    b, g, r = cv2.split(canvas[by0:by1:4, bx0:bx1:4])
    if ((g > 180) & (r > 120) & (b < 120)).sum() < 210:
        return False
    lx0 = int(round(layout.x_to_canvas(60, "left")))
    lx1 = int(round(layout.x_to_canvas(420, "center")))
    ly0 = int(round(layout.y_to_canvas(585, "bottom")))
    ly1 = int(round(layout.y_to_canvas(700, "bottom")))
    label = canvas[ly0:ly1:3, lx0:lx1:3]
    return (label.min(2) > 145).sum() >= 15


def never_show_label(text):
    from .screen_evidence import compact
    return bool(re.fullmatch(
        r"(?:(?:今天|今日)?不再(?:提示|提醒|显示|展示)|(?:NEVER|DON['’]?T|DONOT)SHOW(?:THIS)?AGAIN)",
        compact(text).upper()))


def reminder_words(words, bounds=(80, 580, 425, 702), threshold=.88, *, frame=None):
    """Match one complete reminder, including a line split into adjacent OCR boxes."""
    from .screen_evidence import Evidence, only

    if frame is not None and bounds == (80, 580, 425, 702):
        layout = layout_of_frame(frame)
        bounds = (
            int(round(layout.x_to_canvas(80, "left"))),
            int(round(layout.y_to_canvas(580, "bottom"))),
            int(round(layout.x_to_canvas(425, "center"))),
            int(round(layout.y_to_canvas(702, "bottom"))),
        )
    ev = Evidence.for_frame(words, frame) if frame is not None else Evidence.read(
        words, max_width=max(1280, int(round(bounds[2]))), max_height=max(720, int(round(bounds[3])))
    )
    tokens = sorted(ev.region(bounds, 0), key=lambda w: w.x)
    if (2 <= len(tokens) <= 5 and all(w.score >= threshold for w in tokens)
            and max(w.y for w in tokens) - min(w.y for w in tokens) <= 5
            and all(-3 <= b.x - b.width/2 - (a.x + a.width/2) <= 16
                    for a, b in zip(tokens, tokens[1:]))
            and never_show_label("".join(w.text for w in tokens))):
        return tuple(tokens)
    full = only(w for w in tokens if w.score >= threshold and never_show_label(w.text))
    return (full,) if full else ()


def _duel_reminder_cross(frame, rows):
    """The duel information panel uses a sloped pink tab instead of a square."""
    from .screen_evidence import only

    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    if (not is_modal_top_bar_dimmed(canvas) or mp_navigation_blocked(canvas)
            or not rows.unique(layout.bounds_ltrb_to_canvas((595, 110, 675, 150), "center", v_anchor="center"), {"信息"}, .9)
            or not rows.unique(layout.bounds_ltrb_to_canvas((600, 195, 680, 235), "center", v_anchor="center"), {"欢迎来到对决模式"}, .9)
            or not rows.unique(layout.bounds_ltrb_to_canvas((595, 352, 675, 392), "center", v_anchor="center"), {"未取得排名"}, .9)):
        return None
    px0, py0, pw, ph = layout.roi_xywh_to_canvas((900, 95, 340, 205), "center", v_anchor="center")
    patch = canvas[py0:py0 + ph, px0:px0 + pw]
    pink = cv2.inRange(patch, (35,0,185), (155,75,255))
    stats = cv2.connectedComponentsWithStats(pink)[2]
    tab = only(s for s in stats[1:] if s[4] >= 200)
    if tab is None:
        return None
    x,y,w,h,area = map(int,tab)
    if (abs(x-219)>4 or abs(y-6)>3 or abs(w-94)>4 or abs(h-57)>3
            or not .71*w*h <= area <= .83*w*h):
        return None
    white = cv2.inRange(patch[y:y+h,x:x+w], (181,181,181), (255,255,255))
    a,b,width,height = cv2.boundingRect(white)
    if abs(width-26)>2 or abs(height-25)>2 or abs(a-50)>3 or abs(b-16)>3:
        return None
    glyph = white[b:b+height,a:a+width] > 0
    yy,xx = np.where(glyph)
    if (160 <= len(xx) <= 220 and min(np.trace(glyph),np.trace(glyph[:,::-1])) >= 20
            and np.mean(np.minimum(abs(xx-yy),abs(xx+yy-width+1)) <= 3) > .95):
        return px0+x+a+width//2, py0+y+b+height//2


def _mechanic_panel(frame, words, *, allow_close=False):
    """Resolve safe reminder text and an acknowledgement, never a box by inference."""
    from .screen_evidence import Evidence, only
    from .screen_risk import reminder_conflict, risk_words, store_grid

    canvas, layout = try_to_height_720p(frame)
    if (canvas is None or risk_words(words)
            or store_grid(words, frame=canvas) or is_forbidden_purchase_visual(canvas)):
        return None
    ch, cw = canvas.shape[:2]
    rows = Evidence.for_frame(words, canvas)
    if reminder_conflict(rows):
        return None
    label = reminder_words(rows, frame=canvas)
    if not label:
        return None
    footer_bounds = (
        int(round(layout.x_to_canvas(500, "center"))),
        int(round(layout.y_to_canvas(570, "bottom"))),
        int(round(layout.x_to_canvas(1260, "right"))),
        int(round(layout.y_to_canvas(705, "bottom"))),
    )
    footer = tuple(rows.region(footer_bounds, 0))
    if mechanic_controls_visible(canvas):
        button = only(w for w in footer if w.score >= .9 and w.text.upper() in {
            "开始", "继续", "下一步", "确定", "确认", "知道了", "OK", "PLAY", "CONTINUE", "CONFIRM", "GOTIT"})
        if not button:
            return None
        x, y = button.point
        if any(w != button for w in rows.region((x-110, y-42, x+110, y+42), .0)):
            return None
        b, g, r = cv2.split(canvas[max(0, y-20):min(ch, y+20), max(0, x-65):min(cw, x+65)])
        if ((g > 180) & (r > 120) & (b < 120)).mean() < .45:
            return None
        target, action = button.point, button.text
    else:
        # Some welcome / completed-reward reminders only have a close X.
        # Never substitute a guessed point or fall back from an unreadable button.
        lx0 = int(round(layout.x_to_canvas(60, "left")))
        lx1 = int(round(layout.x_to_canvas(420, "center")))
        ly0 = int(round(layout.y_to_canvas(585, "bottom")))
        ly1 = int(round(layout.y_to_canvas(700, "bottom")))
        if (not allow_close or footer or (canvas[ly0:ly1:3, lx0:lx1:3].min(2) > 145).sum() < 15 or re.search(
                "确认|确定|开始|继续|补充|解锁|升级|广告|提交|刷新|CONFIRM|CONTINUE|START|REFILL|SUBMIT", rows.all_text)):
            return None
        fx0, fy0, fx1, fy1 = footer_bounds
        b, g, r = cv2.split(canvas[fy0:fy1:3, fx0:fx1:3])
        if ((g > 180) & (r > 120) & (b < 120)).sum() >= 90:
            return None
        target = _modal_cross(canvas, top=120) or _duel_reminder_cross(canvas, rows)
        if not target:
            return None
        action = "×"
    left = int(label[0].x - label[0].width / 2)
    x0, y0 = max(0, left-98), max(0, int(label[0].y)-40)
    patch = canvas[y0:min(ch, y0+80), x0:min(cw, left+4)]
    if patch.size == 0:
        return None
    edges = cv2.threshold(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY), 98, 255, cv2.THRESH_BINARY)[1]
    return edges, x0, y0, left, target, action


def reminder_fading(frame, words):
    """Wait only. During the entrance flash the entire box area is still bright."""
    panel = _mechanic_panel(frame, words)
    if not panel:
        return False
    edges, x0, _, left, _, _ = panel
    right = left - x0
    return right >= 60 and bool(np.all(edges[18:62, right-60:right-8]))


def mechanic_controls(frame, words, *, allow_close=False):
    """Resolve the box and a separate acknowledgement on the same overlay."""
    canvas, _ = try_to_height_720p(frame)
    if canvas is None:
        return None
    panel = _mechanic_panel(canvas, words, allow_close=allow_close)
    if not panel:
        return None
    edges, x0, y0, left, target, action = panel
    boxes = set()
    for contour in cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        a, b, w, h = cv2.boundingRect(contour)
        if (30 <= w <= 56 and abs(w-h) <= 4 and abs(b+h/2-40) <= 8
                and .82*w*h < cv2.contourArea(contour) and 0 <= left-x0-a-w <= 32):
            boxes.add((x0+a+w//2, y0+b+h//2))
    if not boxes:
        return None
    cx, cy = min(boxes)
    if any(abs(i-cx)>3 or abs(j-cy)>3 for i, j in boxes):
        return None
    ch, cw = canvas.shape[:2]
    inner = canvas[max(0, cy-12):min(ch, cy+12), max(0, cx-12):min(cw, cx+12)]
    bright = (inner.max(2) > 125).mean()
    if bright <= .01 and inner.max() < 95:
        checked = False
    elif bright >= .065:
        checked = True
    else:
        return None
    return (cx, cy), checked, target, action
