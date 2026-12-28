"""Popup geometry and visual evidence. No controller input or frame acquisition."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable, Iterable, Mapping, NamedTuple

import cv2
import numpy as np

from .currency_guard import REFILL_MODAL_ROIS_720P, is_forbidden_purchase_visual
from .track_recognizer import mp_navigation_blocked
from .screen_evidence import bright_nav_pair, center as _box_center, min_top_safe_y
from .viewport import (
    Anchor,
    VAnchor,
    capture_overlay,
    infer_row_bounds,
    layout_of_frame,
    to_canvas_rgb,
    template_scales,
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


def is_modal_top_bar_dimmed(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Return True when the top navigation bar is dimmed by a foreground modal overlay."""
    rgb, layout = to_canvas_rgb(frame, bgr=bgr)
    points = ((38, "left"), (144, "left"), (624, "center"), (1249, "right"))
    samples = (layout.point_to_canvas((x, 29), anchor, v_anchor="top") for x, anchor in points)
    cover = capture_overlay(frame)
    # A covered sample carries no brightness information. Inspect the closest
    # exposed pixels of the same strip rather than counting the overlay as dim.
    def dark(x, y):
        if cover and cover[0] <= x < cover[2] and cover[1] <= y < cover[3]:
            return all(int(rgb[y, px].max()) <= 105 for px in (cover[0]-6, cover[2]+6)
                       if layout.active_left <= px < layout.active_right)
        return int(rgb[y, x].max()) <= 105
    dim_cnt = sum(dark(x, y) for x, y in samples)
    return dim_cnt >= 3 and not bright_nav_pair(frame, rgb, layout, cover)


class CloseEvidence(NamedTuple):
    """A weak shape may still veto other actions. Only point is a verified cross."""
    candidate: bool = False
    point: tuple[int, int] | None = None
    # Only a non-interactive, X-free colour component. May verify background
    # art such as a tail light, never an input or an ambiguous dialog.
    artwork_center: tuple[int, int] | None = None


def _diagonal_cross(mask):
    """Test both strokes in a tight binary glyph. Reject plus, question mark, bar and solid tile."""
    h, w = mask.shape
    if min(h, w) < 12 or max(h, w) > 55 or abs(w-h) > max(3, .13*max(h, w)):
        return False
    # Check occupancy along both diagonals and reject off-stroke ink.
    glyph = cv2.resize(mask, (25, 25), interpolation=cv2.INTER_NEAREST)
    y, x = np.nonzero(glyph)
    if not 85 <= len(x) <= 305:
        return False
    if np.mean(np.minimum(abs(x-y), abs(x+y-24)) <= 4) < .94:
        return False
    expanded = cv2.dilate(glyph, np.ones((3, 3), np.uint8))
    return min(np.count_nonzero(expanded.diagonal()), np.count_nonzero(expanded[:, ::-1].diagonal())) >= 23


def _close_glyph(rgb, mask, area):
    """Accept white X on a pink square/sloped tab, or red X on yellow."""
    h, w = mask.shape
    fill = area / (h*w)
    if .12 <= fill <= .48 and _diagonal_cross(mask):
        gold = cv2.inRange(rgb, (195, 135, 0), (255, 255, 80))
        return cv2.countNonZero(gold) >= .45*w*h
    if not (.61 <= fill <= .96):
        return False
    if .88 <= w/h <= 1.14:
        mx = .5
    elif 1.40 <= w/h <= 1.88 and fill <= .86:
        mx = .66
    else:
        return False

    return sum(.30*h <= gh <= .76*h and abs(x+gw/2-w*mx) <= .10*w and abs(y+gh/2-h/2) <= .10*h
               for x, y, gw, gh in white_crosses(rgb)) == 1


def white_crosses(patch):
    """Tight white diagonal glyphs only. Colour and placement are verified by the caller."""
    white = cv2.inRange(patch, (181, 181, 181), (255, 255, 255))
    _, labels, stats, _ = cv2.connectedComponentsWithStats(white)
    for n, (x, y, gw, gh, ink) in enumerate(stats[1:], 1):
        if ink >= 40 and _diagonal_cross((labels[y:y+gh, x:x+gw] == n).astype(np.uint8)):
            yield int(x), int(y), int(gw), int(gh)


def _pink_mask(patch):
    pink = cv2.inRange(patch, (185, 0, 35), (255, 75, 155))
    if cv2.countNonZero(pink) >= 24:
        pink[cv2.subtract(patch[:, :, 0], patch[:, :, 1]) < 115] = 0
    return pink


def _edge_glyph(rgb, left, top, component, bounds):
    """Complete the same connected component, never move or widen the allowed target."""
    h, w = component.shape
    x0, y0 = max(0, left-80), max(0, top-55)
    patch = rgb[y0:top+h+55, x0:left+w+80]
    _, labels, stats, centers = cv2.connectedComponentsWithStats(_pink_mask(patch))
    yy, xx = np.nonzero(component)
    idx = labels[top-y0+yy[0], left-x0+xx[0]]
    if not idx:
        return False
    x, y, w, h, area = map(int, stats[idx])
    cx, cy = centers[idx]
    l, t, r, b = bounds
    if not (l <= x0+cx < r and t <= y0+cy < b and w <= 160 and h <= 110):
        return False
    shape = (labels[y:y+h, x:x+w] == idx).astype(np.uint8)
    return _close_glyph(patch[y:y+h, x:x+w], shape, area)


def modal_close_evidence(frame: np.ndarray, *, bgr: bool = True) -> CloseEvidence:
    """Locate a single visible X. Keep the old broad colour detector for vetoes only."""
    if not is_modal_top_bar_dimmed(frame, bgr=bgr):
        return CloseEvidence()
    rgb, layout = to_canvas_rgb(frame, bgr=bgr)
    x0 = max(0, round(layout.x_to_canvas(806, "center")))
    x1 = min(rgb.shape[1], round(layout.x_to_canvas(1260, "right")))
    y0 = max(min_top_safe_y(rgb.shape[0]), round(layout.y_to_canvas(73, "top")))
    y1 = min(rgb.shape[0], round(layout.y_to_canvas(334, "center")))
    patch = rgb[y0:y1, x0:x1]
    if not patch.size:
        return CloseEvidence()
    pink = _pink_mask(patch)
    if cv2.countNonZero(pink) < 24:
        return CloseEvidence()
    _, labels, stats, centroids = cv2.connectedComponentsWithStats(pink, connectivity=8)
    largest, best, verified = 0, None, []
    for idx, stat in enumerate(stats[1:], 1):
        x, y, w, h, area = map(int, stat)
        if (area < 24 or min(w, h) < 14 or w > 160 or h > 110
                or max(w, h) / min(w, h) > 2.8):
            continue
        if area > largest:
            largest, best = area, idx
        component = (labels[y:y+h, x:x+w] == idx).astype(np.uint8)
        if x == 0 or y == 0 or x+w == x1-x0 or y+h == y1-y0:
            hit = _edge_glyph(rgb, x+x0, y+y0, component, (x0, y0, x1, y1))
        else:
            hit = _close_glyph(patch[y:y+h, x:x+w], component, area)
        if hit:
            verified.append(idx)
    # Never promote a smaller colour patch or choose between stacked dialogs.
    if best is None:
        return CloseEvidence()
    cx, cy = centroids[best]
    center = x0 + round(float(cx)), y0 + round(float(cy))
    if not verified:
        return CloseEvidence(True, artwork_center=center)
    return CloseEvidence(True, point=center if verified == [best] else None)


def find_modal_pink_close_x(frame: np.ndarray, *, bgr: bool = True) -> tuple[int, int] | None:
    return modal_close_evidence(frame, bgr=bgr).point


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


def season_welcome_notice(frame, rows, *, bgr=True):
    """Recognize a foreground season announcement, never its dimmed background tabs.

    Return no action for a partial or risky dialog. Only the white defer button
    can be reported, and it must be a real, uniquely positioned OCR observation.
    """
    from .screen_evidence import Evidence, only
    from .screen_risk import PRICE_OR_CONFIRMATION, risk_words, store_grid

    canvas, layout = try_to_height_720p(frame)
    if canvas is None or not is_modal_top_bar_dimmed(canvas, bgr=bgr):
        return None
    evidence = Evidence.for_frame(rows, canvas)

    def zone(rect):
        return layout.bounds_ltrb_to_canvas(rect, "center", v_anchor="center")

    header = evidence.unique(zone((535, 132, 745, 203)), ("欢迎来到",), .86)
    title = only(w for w in evidence.region(zone((390, 180, 890, 260)), .82)
                 if "赛季" in w.text)
    if not header or not title:
        return None
    later = only(w for w in evidence.words if w.text == "稍后查看")
    now = only(w for w in evidence.words if w.text.rstrip("!") in ("立刻查看", "立即查看"))
    if (not later or not now or later.score < .93 or now.score < .90
            or not later.inside(zone((257, 493, 391, 564)))
            or not now.inside(zone((875, 493, 1027, 564))) or abs(later.y-now.y) > 8
            or risk_words(rows) or store_grid(rows, frame=canvas)
            or PRICE_OR_CONFIRMATION.search(evidence.all_text)
            or is_forbidden_purchase_visual(canvas, bgr=bgr)
            or re.search("同意|账号|登录|授权|领取|升星|解锁|退出|再抽|查看广告", evidence.all_text)):
        return None, title.text
    image = canvas if bgr else canvas[:, :, ::-1]
    lx, ly = later.point
    rx, ry = now.point
    white = image[ly-20:ly+20, lx-88:lx+88]
    gold = image[ry-20:ry+20, rx-88:rx+88]
    if (white.shape == gold.shape == (40, 176, 3) and (white.min(axis=2) > 220).mean() >= .76
            and cv2.countNonZero(cv2.inRange(gold, (0, 130, 190), (80, 240, 255))) >= .70*40*176):
        return later.point, title.text
    return None, title.text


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

def concurrent_login_title(text: str) -> bool:
    """The OCR models can mix scripts within this fixed title."""
    return "并行存取行为" in text.replace("並", "并").replace("為", "为")


def _is_concurrent_login_text(merged: str) -> bool:
    if "CONCURRENT" in merged and ("ACCESS" in merged or "DETECTED" in merged):
        return True
    if ("ANOTHER DEVICE" in merged or "DIFFERENT DEVICE" in merged) and "LOG" in merged:
        return True
    if concurrent_login_title(merged) and ("另一台设备" in merged or "其他设备" in merged):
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
    """Initial first-page hint for popup recognition and historical transcripts.

    This hint never authorizes input. The match worker measures complete cards,
    reconciles overlapping pages and checks any maximum against the entire row.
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


class DailyOfferLayout(NamedTuple):
    scale: float
    cx: int
    cy: int

    def project(self, x, y):
        return (round(self.cx + (x-640)*self.scale), round(self.cy + (y-360)*self.scale))

    def roi(self, rect):
        x, y, w, h = rect
        l, t = self.project(x, y)
        r, b = self.project(x+w, y+h)
        return l, t, r-l, b-t

    def reference(self, canvas):
        if self.scale == 1.0:
            return canvas
        s = self.scale
        inverse = np.array(((s, 0., self.cx-640*s), (0., s, self.cy-360*s)))
        return cv2.warpAffine(canvas, inverse, (1280, 720), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)


_LEAGUE_PANEL = "eb6775f6c3b9e9d5a56f053bc427e4d4f62e5ff245757bfeff63019545432aa4"


def league_offer_layout(frame):
    """Measure this campaign by its CTA size. It remains a forbidden purchase."""
    from .viewport import action_layout
    from .vision import control_pixels
    layout = action_layout(frame)
    if not layout or not is_modal_top_bar_dimmed(frame) or is_forbidden_purchase_visual(frame):
        return None
    cx, cy = layout.point_to_canvas((640, 360), "center", v_anchor="center")
    mask = cv2.inRange(frame, (0, 210, 130), (70, 255, 210))
    candidates = []
    for x, y, w, h, size in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if size < 12000 or size < w*h*.70:
            continue
        for scale in template_scales(layout.canvas_height):
            if (abs(w-252*scale) > 4 or abs(h-78*scale) > 3
                    or abs(x+w/2-cx-319*scale) > 3):
                continue
            mid = round(y+h/2-220*scale)
            if abs(mid-cy) > layout.extra_height/2+2:
                continue
            panel = DailyOfferLayout(scale, cx, mid)
            l, t, bw, bh = panel.roi((154, 72, 972, 576))
            if l < 0 or t < 0 or l+bw > frame.shape[1] or t+bh > frame.shape[0]:
                continue
            # White 30 px X, both diagonals and a dark, empty border.
            left, top, width, height = panel.roi((1065, 95, 40, 40))
            patch = control_pixels(frame, frame[top:top+height, left:left+width])
            white = cv2.resize(patch, (40, 40), interpolation=cv2.INTER_AREA).min(axis=2) >= 200
            if (206 <= white.sum() <= 320 and min(np.trace(white), np.trace(white[:, ::-1])) >= 25
                    and white[4:36, 4:36].sum() == white.sum()):
                candidates.append(panel)
    return candidates[0] if len(candidates) == 1 else None


def league_offer_text(words, frame, panel):
    """Only whitelist the advertised title and CTA at their measured positions."""
    from .screen_evidence import Evidence, compact
    from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND, spend_text, store_grid

    if not panel or store_grid(words, frame=frame):
        return False
    ev = Evidence.for_frame(words, frame)
    if sum(bool(compact(w.get("text"))) for w in words) != len(ev.words):
        return False

    def box(rect):
        x, y, w, h = panel.roi(rect)
        return x, y, x+w, y+h

    caption = ev.unique(box((247, 512, 210, 78)), {"联赛礼包限时特惠!", "联赛礼包限时特惠"}, .94)
    action = ev.unique(box((897, 550, 130, 60)), {"立即购买"}, .96)
    if (not caption or not action or not ev.unique(box((460, 90, 231, 98)), {"引爆赛场"}, .88)
            or not ev.unique(box((392, 251, 88, 48)), {"黄金"}, .92)
            or not ev.unique(box((496, 305, 79, 45)), {"白金"}, .92)
            or not ev.unique(box((584, 252, 99, 47)), {"翡翠"}, .92)
            or any(w != action for w in ev.region(box((795, 498, 317, 139)), 0))):
        return False
    marks = list(ev.region(box((1030, 79, 92, 90)), 0))
    x, y = panel.project(1085, 115)
    if len(marks) > 1 or any(
            abs(w.x-x) > 5 or abs(w.y-y) > 5 or not 20 <= min(w.width, w.height)
            or max(w.width, w.height) > 44*panel.scale
            or (w.text not in ("X", "x", "×") and not (w.text in ("十", "+") and w.score < .45))
            for w in marks):
        return False
    # Android can read the tiny emblem on a rank as a digit. Amounts elsewhere veto the X.
    badges = tuple((235+100.5*i, 251+43*(i%2)) for i in range(9))
    for word in ev.region(box((154, 72, 972, 576)), 0):
        if any(ch.isdigit() for ch in word.text) and not (
                word.text in ("5", "9", "9-") and max(word.width, word.height) <= 52*panel.scale
                and any(abs(word.x-x) <= 10*panel.scale and abs(word.y-y) <= 10*panel.scale
                        for x, y in (panel.project(round(b[0]), b[1]) for b in badges))):
            return False
    # A confirmation, other offer, price or account/network warning anywhere vetoes even X.
    raw = ev.all_text
    signals = (raw+"|"+spend_text(words, frame=frame)).upper()
    if (CRITICAL.search(signals) or PRICE_OR_CONFIRMATION.search(signals)
            or re.search(r"付费|现金|人民币|授权|账号|隐私|验证码|订阅|续订|元|円|[¥￥$€£]", signals)
            or raw.count("礼包") != 1 or raw.count("购买") != 1):
        return False
    return not SPEND.search(signals.replace(caption.text, "").replace(action.text, ""))


def league_offer_proof(frame, storage):
    """Compare the complete static campaign to the pinned low-resolution reference."""
    from .vision import load_template, control_pixels
    panel = league_offer_layout(frame)
    if panel is None or storage is None:
        return None
    art = load_template(storage.image_root, "daily_events/league_panel.png", _LEAGUE_PANEL)
    if art is None or art.shape != (96, 162, 3):
        return None
    x, y, w, h = panel.roi((154, 72, 972, 576))
    body = control_pixels(frame, frame[y:y+h, x:x+w])
    observed = cv2.resize(body, (162, 96), interpolation=cv2.INTER_AREA)
    if (cv2.matchTemplate(observed, art, cv2.TM_CCOEFF_NORMED).item() < .985
            or cv2.absdiff(observed, art).mean() > 5.):
        return None
    return panel


def daily_offer_layout(frame):
    """Locate the one known campaign. Its centre can move independently of the viewport."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None or not is_modal_top_bar_dimmed(canvas):
        return None
    cx, cy = layout.point_to_canvas((640, 360), "center", v_anchor="center")
    if _reference_daily_offer(canvas, layout):
        return DailyOfferLayout(1., cx, cy)
    scales = template_scales(layout.canvas_height)
    if len(scales) == 1:
        return None
    # Measure the extent of a single connected yellow background. Do not
    # use the extrema of all yellow objects, or a loose search for a pink X.
    yellow = cv2.inRange(canvas, (0, 164, 209), (57, 255, 255))
    candidates = []
    for x, y, w, h, area in cv2.connectedComponentsWithStats(yellow)[2][1:]:
        if area < 300000 or abs(x + w/2 - cx) > 3 or abs(y + h/2 - cy) > (layout.canvas_height-720)/2:
            continue
        for scale in scales[1:]:
            if abs(w - 972*scale) > 5 or abs(h - 576*scale) > 4:
                continue
            panel = DailyOfferLayout(scale, cx, round(y + h/2))
            canonical = panel.reference(canvas)
            if _reference_daily_offer(canonical, layout_of_frame(canonical)):
                candidates.append(panel)
    return candidates[0] if len(candidates) == 1 else None


def _daily_ad_layout(frame):
    return daily_offer_layout(frame) is not None


def _reference_daily_offer(canvas, layout):
    """Only the observed full-size yellow campaign, never a payment sheet."""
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


_OFFER_ART = ((558, 294, 164, 160), (916, 324, 164, 160), (746, 328, 350, 165))
_VEHICLE_DIGEST = "d9d74de91f6ebec592261f4b697670f065bef7325db8f22eb91bb7ecaa824f1f"
_OFFER_DIGEST = "f1cd7d24486cf66b713b6b74e43f069f8ee623dc4a8deab471a2da9817f14201"


def _daily_ad_text(words, *, frame=None):
    # A candidate remains FORBIDDEN_PURCHASE. Only the dedicated closure
    # path may verify artwork against pinned assets and recheck the cross.
    return daily_ad_artifacts(words, frame) is not None


def daily_ad_artifacts(words, frame):
    """Return regions needing a pixel check. None means no action, even with a visible X."""
    from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND, spend_text, store_grid
    from .screen_evidence import confidence

    layout = daily_offer_layout(frame)
    if layout is None:
        return None
    required = {
        "每日超能礼包": layout.roi((608, 140, 64, 60)),
        "超值特惠每日仅此一次!": layout.roi((606, 207, 68, 46)),
        "立即购买": layout.roi((610, 550, 60, 68)),
    }
    if store_grid(words, frame=frame):
        return None
    panel = layout.roi((154, 72, 972, 576))
    cross = layout.roi((1053, 92, 55, 53))
    art = [layout.roi(rect) for rect in _OFFER_ART]
    seen, regions = set(), []
    needs_emblem = False
    boxed_cross = False
    for word in words:
        text = _norm_text(word.get("text", "")).replace(" ", "")
        if not text:
            continue
        if text in required:
            if text in seen or confidence(word) < .90 or not _in_roi(word, required[text]):
                return None
            seen.add(text)
            continue
        # Even a faint currency mark anywhere is decisive. Never exempt a
        # monetary word, a confirmation, a multi-character amount or a price.
        if (CRITICAL.search(text) or PRICE_OR_CONFIRMATION.search(text)
                or re.search(r"购买|支付|充值|点券|蓝币|确认|取消|消耗|花费|付款|确定|元|円|￥|¥|\$|€|£|BUY|PAY|SPEND|CANCEL|PURCHASE", text)):
            return None
        if len(word.get("box") or ()) != 4:
            return None
        if not _in_roi(word, panel):
            continue
        if text in ("X", "×") and _in_roi(word, cross):
            x,y,w,h = word["box"]
            a,b,c,d = cross
            if (confidence(word) >= .50 and .60*c <= w <= c and .60*d <= h <= d
                    and abs(x+w/2-a-c/2)<=4 and abs(y+h/2-b-d/2)<=4):
                boxed_cross = True
            continue
        if not text.isascii() or confidence(word, -1) < 0:
            return None
        x, y, w, h = word["box"]
        # OCR may box the whole car or a single stroke on its front. Both
        # require a match of the entire vehicle and its local pixel differences
        # on all three frames. No number, currency or button text qualifies.
        l, t, rw, rh = art[2]
        stroke = len(text)==1 and unicodedata.category(text)=="Pd"
        whole = (text.isalpha() and len(text)<=2 and text.upper() not in {"OK","NO","GO","AD"}
                 and w >= .85*rw and h >= .7*rh)
        if ((stroke or whole) and confidence(word) < .35
                and l <= x < x+w <= l+rw and t <= y < y+h <= t+rh):
            regions.append(2)
            continue
        if len(text) != 1:
            return None
        region = next((i for i, (l, t, rw, rh) in enumerate(art[:2])
                       if l <= x < x+w <= l+rw and t <= y < y+h <= t+rh), None)
        if region == 0 and 0 < min(w, h) <= max(w, h) <= 14 and confidence(word) < .90:
            regions.append(region)
        elif region == 0 and text.isalnum() and layout.scale == 1.:
            # The stamped emblem can be a confident single glyph or appear
            # with a larger OCR box. Require its entire box strictly inside
            # the pinned detail, the explicit cross and every full motif.
            left, top, _, _ = art[0]
            if not (86 <= x-left < x+w-left <= 105 and 78 <= y-top < y+h-top <= 99
                    and 7 <= min(w, h) <= max(w, h) <= 18):
                return None
            needs_emblem = True
            regions.append(region)
        elif region == 1 and confidence(word) < .20 and w >= 95 and h >= 55:
            regions.append(region)
        else:
            return None
    if seen != required.keys() or len(regions) != len(set(regions)):
        return None
    # The three exact, positioned campaign labels above are not permission
    # to ignore another price, even when its OCR has split into single glyphs.
    other = [r for r in words if _norm_text(r.get("text", "")).replace(" ", "") not in required]
    grouped = spend_text(other, frame=frame)
    if any(rule.search(grouped) for rule in (SPEND, PRICE_OR_CONFIRMATION, CRITICAL)):
        return None
    if boxed_cross:
        # The same panel pixels yield different small detections on the
        # artwork. Use all three pinned motifs as the stable identity on
        # every frame. The separate cross template is still mandatory.
        return tuple(range(len(art)))
    if needs_emblem:
        return None
    if layout.scale != 1.:
        # Always verify the vehicle on scaled panels, even without OCR noise.
        # Thus a letter box appearing between captures cannot change the proof.
        regions.append(2)
    return tuple(sorted(set(regions)))


def _offer_pixels(frame, panel):
    """Measure white on three independent parts of this particular offer only."""
    from .vision import _reference_curve

    # No colour adjustment is needed on ordinary captures.
    if cv2.countNonZero(cv2.inRange(frame, (255, 255, 255), (255, 255, 255))):
        return frame
    peak = None
    for rect, minimum in (((222, 275, 260, 205), 4), (_OFFER_ART[2], 150), ((490, 205, 300, 45), 100)):
        x, y, w, h = panel.roi(rect)
        patch = frame[y:y+h, x:x+w]
        if patch.shape[:2] != (h, w):
            return None
        high = tuple(map(int, patch.max(axis=(0, 1))))
        if peak is not None and high != peak:
            return None
        if cv2.countNonZero(cv2.inRange(patch, high, high)) < minimum:
            return None
        peak = high
    b, g, r = peak
    if not (r == 255 and 212 <= g <= 250 and 164 <= b <= g-7):
        return None
    if cv2.countNonZero(cv2.inRange(frame, (0, 0, 0), peak)) != frame.shape[0]*frame.shape[1]:
        return None
    return cv2.LUT(frame, _reference_curve(peak))


def verify_offer_art(frame, regions, storage):
    """Demand agreement of the whole motif and its local strokes, not an OCR typo list."""
    from .vision import load_template

    if regions is None:
        return False
    if not regions:
        return True
    if storage is None:
        return False
    panel = daily_offer_layout(frame)
    if panel is None:
        return False
    if panel.scale != 1.:
        frame = _offer_pixels(frame, panel)
        if frame is None:
            return False
        frame = panel.reference(frame)
    layout = layout_of_frame(frame)
    for i in regions:
        if i not in (0, 1, 2):
            return False
        x, y, w, h = layout.roi_xywh_to_canvas(_OFFER_ART[i], "center", v_anchor="center")
        if i == 2:
            atlas = load_template(storage.image_root, "daily_events/offer_vehicle.png", _VEHICLE_DIGEST)
            if atlas is None or atlas.shape != (h, w, 3):
                return False
            expected = atlas[:, :, 0]
        else:
            atlas = load_template(storage.image_root, "daily_events/offer_art.png", _OFFER_DIGEST)
            if atlas is None or atlas.shape != (160, 328, 3):
                return False
            expected = atlas[:, i*w:(i+1)*w, 0]
        pad = 1 if panel.scale != 1. else 0
        patch = frame[y-pad:y+h+pad, x-pad:x+w+pad]
        if patch.shape != (h+2*pad, w+2*pad, 3):
            return False
        observed = cv2.GaussianBlur(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY), (3, 3), 0)
        expected = cv2.GaussianBlur(expected, (3, 3), 0)
        _, score, _, (dx, dy) = cv2.minMaxLoc(cv2.matchTemplate(observed, expected, cv2.TM_CCOEFF_NORMED))
        observed = observed[dy:dy+h, dx:dx+w]
        diff = cv2.absdiff(observed, expected)
        if not score >= .99 or diff.mean() > 6 or cv2.blur(diff, (5, 5)).max() > 44:
            return False
        if i == 0 and panel.scale == 1. and regions == (0, 1, 2):
            # The printed emblem is small relative to the whole illustration.
            # Verify the same pixels on every frame, regardless of OCR jitter.
            mark = np.s_[76:101, 84:107]
            local = diff[mark]
            if (local.mean() > 5 or local.max() > 25
                    or not cv2.matchTemplate(observed[mark], expected[mark], cv2.TM_CCOEFF_NORMED)[0, 0] >= .95):
                return False
    return True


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


def club_milestone_token_rows(rows, frame, *, bgr: bool = True) -> tuple[dict, ...]:
    """Return the single center-card '蓝币' ribbon row on a verified '你的俱乐部达成了该里程碑' modal."""
    if frame is None or not hasattr(frame, "shape"):
        return ()
    from .currency_guard import is_forbidden_purchase_visual
    from .screen_evidence import Evidence, center, compact, merged, only
    from .screen_risk import PRICE_OR_CONFIRMATION, SPEND, risk_words, spend_text, store_grid

    rows_list = [r for r in rows if isinstance(r, dict)]
    text = merged(rows_list)
    if "你的俱乐部达成了" not in text or "里程碑" not in text:
        return ()
    cues = spend_text(rows_list, frame=frame)
    if (PRICE_OR_CONFIRMATION.search(text + "|" + cues)
            or store_grid(rows_list, frame=frame)
            or is_forbidden_purchase_visual(frame, bgr=bgr)):
        return ()
    risks = set(risk_words(rows_list)) | {m.group() for m in SPEND.finditer(cues)}
    if risks != {"蓝币"}:
        return ()
    rgb, layout = to_canvas_rgb(frame, bgr=bgr)
    scale = layout.canvas_height / 720.0
    ev = Evidence.for_frame(rows_list, frame)
    words = ev.words
    later_bounds = layout.bounds_ltrb_to_canvas((275, 545, 620, 648), "center", v_anchor="bottom")
    later = only(w for w in ev.region(later_bounds, .85) if w.text in {"稍后领取", "CLAIMLATER"})
    if not later:
        return ()
    wx, wy, ww, wh = layout.roi_xywh_to_canvas((294, 554, 316, 86), "center", v_anchor="bottom")
    wpatch = rgb[max(0, wy):min(rgb.shape[0], wy + wh), max(0, wx):min(rgb.shape[1], wx + ww)]
    if wpatch.size == 0 or float((wpatch.min(axis=2) > 230).mean()) < .82:
        return ()
    card_ribbon_area = layout.bounds_ltrb_to_canvas((635, 235, 735, 290), "center", v_anchor="center")
    ribbon = only(w for w in ev.region(card_ribbon_area, .25) if w.text == "蓝币")
    if not ribbon or sum(1 for r in rows_list if "蓝币" in compact(r.get("text"))) != 1:
        return ()
    adj_y, adj_x = round(16 * scale), round(60 * scale)
    if any(w is not ribbon and abs(w.y - ribbon.y) <= adj_y
           and abs(w.x - ribbon.x) < (w.width + ribbon.width) / 2 + adj_x for w in words):
        return ()
    amount = only(
        w for w in words
        if w.score >= .80 and re.fullmatch(r"[1-9]\d{0,3}", w.text)
        and -95 * scale <= w.x - ribbon.x <= 15 * scale
        and 120 * scale <= w.y - ribbon.y <= 185 * scale
    )
    if not amount:
        return ()
    y0, y1 = max(0, round(ribbon.y + 16 * scale)), min(rgb.shape[0], round(amount.y - 18 * scale))
    x0, x1 = max(0, round(amount.x - 55 * scale)), min(rgb.shape[1], round(amount.x + 55 * scale))
    if y1 - y0 < 30 or x1 - x0 < 40:
        return ()
    r_ch, _, b_ch = rgb[y0:y1, x0:x1].transpose(2, 0, 1).astype(int)
    if float((((b_ch - r_ch) > 35) & (b_ch > 80)).mean()) < .65:
        return ()
    places = {(ribbon.text, ribbon.x, ribbon.y)}
    return tuple(r for r in rows_list
                 if (pt := center(r.get("box"), max_width=10 ** 5, max_height=10 ** 5))
                 and (compact(r.get("text")), *pt) in places)
