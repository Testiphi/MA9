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


def _normalize_frame_720p_rgb(frame: np.ndarray, *, bgr: bool = True) -> np.ndarray:
    arr = np.asarray(frame)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"expected HxWx3 image frame, got shape={arr.shape}")
    h, w = arr.shape[:2]
    if (w, h) != (1280, 720):
        arr = cv2.resize(arr[:, :, :3], (1280, 720), interpolation=cv2.INTER_LINEAR)
    else:
        arr = arr[:, :, :3]
    return arr[:, :, ::-1] if bgr else arr


def _norm_text(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(text))).strip().upper()




def _in_roi(word: Mapping[str, Any], roi: tuple[int, int, int, int]) -> bool:
    center = _box_center(word.get("box"))
    if center is None:
        return False
    cx, cy = center
    x, y, w, h = roi
    return x <= cx <= x + w and y <= cy <= y + h


def _join_roi_text(words: list[dict[str, Any]], roi: tuple[int, int, int, int]) -> str:
    return " ".join(str(w.get("text", "")).strip() for w in words if _in_roi(w, roi)).strip()


def _find_word_center(
    words: list[dict[str, Any]],
    keywords: Iterable[str],
    *,
    roi: tuple[int, int, int, int] | None = None,
) -> tuple[int, int] | None:
    kw_list = [k.upper() for k in keywords]
    for w in words:
        if roi is not None and not _in_roi(w, roi):
            continue
        u = _norm_text(w.get("text"))
        if any(k in u for k in kw_list):
            center = _box_center(w.get("box"))
            if center is not None:
                return int(round(center[0])), int(round(center[1]))
    return None


# ---------------------------------------------------------------------------
# Pure-NumPy visual detectors on canonical 1280x720 frames
# ---------------------------------------------------------------------------

def is_modal_top_bar_dimmed(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Return True when the top navigation bar is dimmed by a foreground modal overlay."""
    rgb = _normalize_frame_720p_rgb(frame, bgr=bgr)
    top_pts = ((38, 29), (144, 29), (624, 29), (1249, 29))
    dim_cnt = sum(1 for x, y in top_pts if int(rgb[y, x].max()) <= 105)
    return dim_cnt >= 3


def find_modal_pink_close_x(frame: np.ndarray, *, bgr: bool = True) -> tuple[int, int] | None:
    """Locate a pink/red modal close-X button in the upper-right on a dimmed backdrop."""
    if not is_modal_top_bar_dimmed(frame, bgr=bgr):
        return None
    rgb = _normalize_frame_720p_rgb(frame, bgr=bgr)

    # Scan upper-right modal close-X zone (806..1260, 73..334)
    x0, x1 = 806, 1260
    y0, y1 = 73, 334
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

    if (
        frame is None
        or cross is None
        or getattr(frame, "shape", ()) != (720, 1280, 3)
        or not (430 <= cross[0] <= 1235 and 72 <= cross[1] <= 340)
    ):
        return False
    image = frame if bgr else frame[:, :, ::-1]
    # Both top Free-Pack bar and active bottom Season tab must be bright and completely undimmed.
    if float(image[12:44, 1005:1185].max(axis=2).mean()) < 195.0:
        return False
    if float((image[635:708, 220:430].min(axis=2) > 225).mean()) < 0.45:
        return False
    words = Evidence.read(rows)
    bottom = {w.text for w in words.region((0, 610, 1280, 720), 0.75)}
    if not (bottom & {"赛季", "赛季赛事"}) or len(bottom & {"通行证", "每日", "赛事", "多人", "游戏", "俱乐部", "单人"}) < 3:
        return False
    hero_text = "".join(w.text for w in words.region((425, 75, 1245, 585), 0.75))
    if "信息" not in hero_text or not any(k in hero_text for k in ("进入", "开始")):
        return False
    return any(k in hero_text for k in ("已就绪", "挑战结束于", "时间还剩", "赛事结束倒计时"))


def season_banner_art(frame, rows, *, bgr=True):
    """The red pack on the season landing page is not a close button."""
    from .screen_evidence import Evidence
    if getattr(frame, "shape", ()) != (720, 1280, 3):
        return False
    words = Evidence.read(rows)
    if not words.unique((160, 102, 270, 151), {"山道宗师:第二赛季"}, .93):
        return False
    image = frame if bgr else frame[:, :, ::-1]
    # Red wrapper under the possible X, the purple and gold packs beside it,
    # the orange diagonal and the white View button. A real glyph fails here.
    for y, x, h, w, colors in ((211, 837, 28, 45, (58, 56, 223)),
                               (133, 833, 30, 35, (155, 41, 125)),
                               (229, 728, 36, 46, (38, 138, 190)),
                               (261, 414, 138, 178, (19, 127, 212)),
                               (485, 976, 59, 245, (245, 245, 245))):
        if np.max(np.abs(image[y:y+h, x:x+w].mean(axis=(0, 1)) - colors)) > 16:
            return False
    white = image[211:239, 837:882].min(axis=2) > 205
    return np.count_nonzero(white) <= 6 and not white[3:24, 8:38].any()


def is_yellow_promo_visual(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Detect the bright-yellow promo bundle popup with dark side backdrop and red X."""
    rgb = _normalize_frame_720p_rgb(frame, bgr=bgr)

    def px(x: int, y: int) -> tuple[int, int, int]:
        p = rgb[y, x]
        return int(p[0]), int(p[1]), int(p[2])

    yellow_pts = ((192, 96), (1103, 96), (192, 614), (1103, 614))
    y_hits = sum(1 for x, y in yellow_pts if (c := px(x, y))[0] >= 220 and c[1] >= 195 and c[2] <= 65)
    if y_hits < 3:
        return False

    dark_pts = ((77, 336), (1200, 336))
    d_hits = sum(1 for x, y in dark_pts if (c := px(x, y))[0] <= 48 and c[1] <= 48 and c[2] <= 60)
    if d_hits < 2:
        return False

    red_x_pts = ((1079, 117), (1070, 108), (1089, 127), (1089, 108), (1070, 127))
    rx_hits = sum(1 for x, y in red_x_pts if (c := px(x, y))[0] >= 175 and c[1] <= 85 and c[2] <= 115)
    return rx_hits >= 2


def is_syndicate_hazard_full_visual(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Detect Drive Syndicate hazard-full (15/15) popup with orange shield & red close X."""
    rgb = _normalize_frame_720p_rgb(frame, bgr=bgr)
    r0, g0, b0 = map(int, rgb[269, 264])
    r2, g2, b2 = map(int, rgb[200, 1019])
    r3, g3, b3 = map(int, rgb[29, 29])
    orange_shield = r0 >= 205 and 115 <= g0 <= 175 and b0 <= 85
    red_close_bg = r2 >= 175 and g2 <= 70 and b2 <= 65
    top_dim = max(r3, g3, b3) <= 115
    return orange_shield and red_close_bg and top_dim


def is_season_carousel_confirm_lit(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Return True when the season-update carousel's last-slide lime Confirm button is lit."""
    rgb = _normalize_frame_720p_rgb(frame, bgr=bgr)
    pts = ((969, 524), (1151, 524), (969, 501), (1151, 547))
    hits = 0
    for x, y in pts:
        r, g, b = map(int, rgb[y, x])
        if 150 <= r <= 235 and g >= 210 and b <= 110:
            hits += 1
    return hits >= 3


def is_season_carousel_visual(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Detect the multi-slide season/version update carousel by dark frame + pager dots."""
    rgb = _normalize_frame_720p_rgb(frame, bgr=bgr)

    top_xs = (38, 192, 640, 1055, 1238)
    top_dark = sum(
        1 for x in top_xs if (c := rgb[29, x])[0] <= 24 and c[1] <= 68 and 18 <= c[2] <= 125
    )
    if top_dark < 4:
        return False

    bg_xs = (461, 557, 640, 723, 819)
    bg_dark_rs = [
        int(rgb[643, x, 0])
        for x in bg_xs
        if rgb[643, x, 0] <= 20 and rgb[643, x, 1] <= 60 and 28 <= rgb[643, x, 2] <= 110
    ]
    if len(bg_dark_rs) < 4:
        return False
    avg_bg_r = sum(bg_dark_rs) / len(bg_dark_rs)

    # Scan pager dots row at y=620 across x=441..839 step 6
    dot_xs = list(range(441, 840, 6))
    clusters: list[tuple[int, bool]] = []
    in_run = False
    run_start = 0
    peak = (0, 0, 0)
    for idx in range(len(dot_xs) + 1):
        is_dot = False
        r = g = b = 0
        if idx < len(dot_xs):
            r, g, b = map(int, rgb[620, dot_xs[idx]])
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
    rgb = _normalize_frame_720p_rgb(frame, bgr=bgr)
    btn_ys = (216, 317, 422, 528, 634)
    xl, xr = 979, 1209
    white_rows = 0
    for y in btn_ys:
        w1 = int(rgb[y, xl].min()) >= 230
        w2 = int(rgb[y, xr].min()) >= 230
        if w1 and w2:
            white_rows += 1
    dark_pts = ((979, 144), (1209, 144), (931, 216), (931, 422), (1257, 216), (1257, 634))
    dark_hits = sum(
        1 for x, y in dark_pts if rgb[y, x, 0] <= 58 and rgb[y, x, 1] <= 62 and rgb[y, x, 2] <= 88
    )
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
    trade_xs: list[float] = []
    for row in reliable:
        t_u = _norm_text(row.get("text"))
        if "交易价格" in t_u or "TRADE" in t_u:
            c = _box_center(row.get("box"))
            if c is not None:
                trade_xs.append(c[0])

    rgb = _normalize_frame_720p_rgb(frame, bgr=bgr) if frame is not None else None
    candidates: list[dict[str, Any]] = []
    for idx, cx in enumerate(DYNAMIC_REWARD_CARD_XS_720P):
        red_px = 0
        if rgb is not None:
            patch = rgb[490:525, max(0, cx - 45) : min(1280, cx + 45)].astype(np.int16)
            r, g, b = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
            red_px = int(np.sum((r >= 175) & (g <= 65) & (b >= 30) & (b <= 125) & ((r - g) >= 110)))
        ocr_trade = any(abs(cx - tx) <= 95 for tx in trade_xs)
        card_texts = [
            str(row.get("text", "")).strip()
            for row in reliable
            if (c := _box_center(row.get("box"))) is not None
            and abs(c[0] - cx) <= 95
            and 270 <= c[1] <= 530
        ]
        candidates.append(
            {
                "index": idx,
                "center": (cx, DYNAMIC_REWARD_CARD_Y_720P),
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
    if (frame is None or frame.shape != (720, 1280, 3) or not is_modal_top_bar_dimmed(frame)
            or is_forbidden_purchase_visual(frame) or mp_navigation_blocked(frame)):
        return None
    patch = frame[95:300, 900:1240]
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
        points.append((int(900+x+w//2), int(95+y+h//2)))
    if len(points) == 1 and 995 <= points[0][0] <= 1195 and top <= points[0][1] <= 235:
        return points[0]
    return None


def _refill_proof(frame, words):
    headers = []
    for word in words:
        text = _norm_text(word.get("text", "")).replace(" ", "")
        if re.search(r"确认|确定|取消|是否|购买|支付|充值|点券|消耗|花费|使用蓝币|价格|元|￥|¥|\$|€|£|"
                     r"CONFIRM|CANCEL|BUY|PAY|SPEND|PURCHASE|VOUCHER", text):
            return None
        if text in _REFILL_HEADERS and _in_roi(word, REFILL_MODAL_ROIS_720P["header"]):
            if word.get("confidence", 0) < .90:
                return None
            headers.append(text)
    point = _refill_cross(frame) if len(headers) == 1 else None
    return (headers[0], point) if point else None




def _daily_ad_layout(frame):
    """Only the observed full-size yellow campaign, never a payment sheet."""
    if frame is None or frame.shape != (720, 1280, 3) or not is_modal_top_bar_dimmed(frame):
        return False
    for x, y in ((170, 93), (1100, 626), (1062, 100), (1098, 137)):
        b, g, r = frame[y, x]
        if not (b < 35 and 200 < g < 250 and r > 225):
            return False
    for x in (536, 742):
        b, g, r = frame[580, x]
        if not (b < 35 and g > 225 and 120 < r < 190):
            return False
    b, g, r = frame[99:138, 1061:1100].transpose(2, 0, 1)
    pink = (b > 45) & (b < 135) & (g < 95) & (r > 215)
    return (200 < np.count_nonzero(pink) < 370
            and np.trace(pink) >= 25 and np.trace(pink[:, ::-1]) >= 25)


def _daily_ad_text(words):
    required = {"每日超能礼包": (608, 140, 64, 60),
                "超值特惠每日仅此一次!": (606, 207, 68, 46),
                "立即购买": (610, 550, 60, 68)}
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
        elif (text == "9" and word.get("confidence", 1) < .2 and _in_roi(word, (975, 385, 50, 45))):
            # A faint OCR artifact over the white car in the archived full frame.
            continue
        elif (re.search(r"购买|支付|充值|点券|蓝币|确认|取消|消耗|花费|确定|元|￥|¥|\$|€|£|BUY|PAY|SPEND|CANCEL|PURCHASE", text)
              or (_in_roi(word, (154, 72, 972, 576))
                  and not (text in ("X", "×") and _in_roi(word, (1053, 92, 55, 53))))):
            return False
    return seen == required.keys()




def _pass_unlock_target(frame, text, close, *, bgr):
    """Gate a close-only candidate. No claim or paid button is ever a target."""
    if frame is None or not close or not (1104 <= close[0] <= 1132 and 128 <= close[1] <= 156):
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
    rgb = _normalize_frame_720p_rgb(frame, bgr=bgr)
    for x in (255, 775):
        red, green, blue = rgb[531:586, x:x + 243].transpose(2, 0, 1)
        if np.mean((red > 180) & (green > 120) & (blue < 105)) < 0.70:
            return None
    return close


def star_notice_later(frame, words):
    """Only the white Later button on the two-button blueprint notice can be returned."""
    from .screen_evidence import Evidence, only
    from .screen_risk import risk_words, store_grid

    if (frame is None or frame.shape != (720,1280,3) or risk_words(words)
            or store_grid(words) or is_forbidden_purchase_visual(frame)):
        return None
    rows = Evidence.read(words)
    if re.search("确认|确定|取消|是否|支付|解锁|兑换|售价|价格|账号|登录|授权|协议|同意|重试|"
                 "CONFIRM|PRICE|CANCEL|ACCOUNT|AGREE|LOGIN", rows.all_text):
        return None
    for text, area in (("你有足够的图纸来提升车库了!", (580,104,690,145)),
                       ("升星就绪!", (431,177,506,225)), ("新车辆性能分上限", (417,490,495,527))):
        if not rows.unique(area, (text,), .90):
            return None
    cap = only(w for w in rows.region((584,497,653,555), .95)
               if re.fullmatch(r"[1-9],?\d{3}", w.text))
    model = sorted(rows.region((775,496,913,560), .90), key=lambda w: (w.y,w.x))
    buttons = sorted(rows.region((0,582,1280,720), 0), key=lambda w:w.x)
    if not cap or not model or len(buttons) not in (1,2):
        return None
    later = buttons[0]
    star = buttons[1] if len(buttons) == 2 else None
    if (later.text != "稍后查看" or later.score < .95 or abs(later.x-437) > 8 or abs(later.y-644) > 6
            or star and (star.text != "升星" or star.score < .95 or abs(star.x-841) > 8 or abs(star.y-644) > 6)):
        return None
    white = frame[610:677,267:608].min(axis=2) > 234
    if white.mean() < .86 or not white[:,:70].all() or not white[:,-70:].all():
        return None
    identity = ("".join(w.text for w in model),cap.text)
    right = frame[610:677,673:1012]
    lime = cv2.inRange(right,(0,208,150),(95,255,237))
    if star and cv2.countNonZero(lime) >= .68*lime.size:
        return later.point, identity
    # The highlight can cover even the text of the right button. This
    # is only permission to wait. No coordinates until both are visible.
    if (right[:,:,1] >= 210).mean() > .92 and right[:,:,0].mean() > 65:
        return None, identity


def mechanic_controls_visible(frame):
    """Cheap candidate only. Identify the controls, independent of guide artwork."""
    if frame.shape != (720, 1280, 3):
        return False
    b, g, r = cv2.split(frame[575:694:4, 500:1250:4])
    if ((g > 180) & (r > 120) & (b < 120)).sum() < 210:
        return False
    label = frame[585:700:3, 60:420:3]
    return (label.min(2) > 145).sum() >= 15


def never_show_label(text):
    from .screen_evidence import compact
    return bool(re.fullmatch(
        r"(?:(?:今天|今日)?不再(?:提示|提醒|显示|展示)|(?:NEVER|DON['’]?T|DONOT)SHOW(?:THIS)?AGAIN)",
        compact(text).upper()))


def reminder_words(words, bounds=(80, 580, 425, 702), threshold=.88):
    """Match one complete reminder, including a line split into adjacent OCR boxes."""
    from .screen_evidence import Evidence, only

    tokens = sorted(Evidence.read(words).region(bounds, 0), key=lambda w: w.x)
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

    if (not is_modal_top_bar_dimmed(frame) or mp_navigation_blocked(frame)
            or not rows.unique((595,110,675,150), {"信息"}, .9)
            or not rows.unique((600,195,680,235), {"欢迎来到对决模式"}, .9)
            or not rows.unique((595,352,675,392), {"未取得排名"}, .9)):
        return None
    patch = frame[95:300,900:1240]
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
        return 900+x+a+width//2, 95+y+b+height//2


def _mechanic_panel(frame, words, *, allow_close=False):
    """Resolve safe reminder text and an acknowledgement, never a box by inference."""
    from .screen_evidence import Evidence, only
    from .screen_risk import reminder_conflict, risk_words, store_grid

    if (frame is None or frame.shape != (720,1280,3) or risk_words(words)
            or store_grid(words) or is_forbidden_purchase_visual(frame)):
        return None
    rows = Evidence.read(words)
    if reminder_conflict(rows):
        return None
    label = reminder_words(rows)
    if not label:
        return None
    footer = tuple(rows.region((500, 570, 1260, 705), 0))
    if mechanic_controls_visible(frame):
        button = only(w for w in footer if w.score >= .9 and w.text.upper() in {
            "开始", "继续", "下一步", "确定", "确认", "知道了", "OK", "PLAY", "CONTINUE", "CONFIRM", "GOTIT"})
        if not button:
            return None
        x, y = button.point
        if any(w != button for w in rows.region((x-110, y-42, x+110, y+42), .0)):
            return None
        b, g, r = cv2.split(frame[y-20:y+20, x-65:x+65])
        if ((g > 180) & (r > 120) & (b < 120)).mean() < .45:
            return None
        target, action = button.point, button.text
    else:
        # Some welcome / completed-reward reminders only have a close X.
        # Never substitute a guessed point or fall back from an unreadable button.
        if (not allow_close or footer or (frame[585:700:3,60:420:3].min(2) > 145).sum() < 15 or re.search(
                "确认|确定|开始|继续|补充|解锁|升级|广告|提交|刷新|CONFIRM|CONTINUE|START|REFILL|SUBMIT", rows.all_text)):
            return None
        b, g, r = cv2.split(frame[570:705:3, 500:1260:3])
        if ((g > 180) & (r > 120) & (b < 120)).sum() >= 90:
            return None
        target = _modal_cross(frame, top=120) or _duel_reminder_cross(frame, rows)
        if not target:
            return None
        action = "×"
    left = int(label[0].x - label[0].width / 2)
    x0, y0 = max(0, left-98), int(label[0].y)-40
    patch = frame[y0:y0+80, x0:left+4]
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
    panel = _mechanic_panel(frame, words, allow_close=allow_close)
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
    inner = frame[cy-12:cy+12, cx-12:cx+12]
    bright = (inner.max(2) > 125).mean()
    if bright <= .01 and inner.max() < 95:
        checked = False
    elif bright >= .065:
        checked = True
    else:
        return None
    return (cx, cy), checked, target, action
