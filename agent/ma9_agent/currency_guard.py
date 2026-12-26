"""Hard spending safety guard against unintended blue-token, voucher, or cash consumption.

All decision functions are pure and offline-testable without a running emulator.
Image checks expect canonical 16:9 frames (normalized to ``1280x720``) in BGR
order by default (matching MaaFramework/OpenCV), with ``bgr=False`` supported
for RGB arrays.

Core invariants (fail-closed):
  1. Never approve blue tokens, vouchers, or real-money purchases.
  2. Any Gauntlet opponent-refresh button showing blue-token pixels, an
     unrecognized label, or a small numeric price (``0 < cost < 5000``) is
     hard-blocked as suspected blue-token spend.
  3. Coin refreshes are only permitted when explicitly opted in, within the
     configured per-refresh cost cap and daily budget, and after both the
     refresh button and confirmation modal pass blue-token pixel inspection.
  4. Ticket/fuel refill modals require a strict safe-free whitelist (or
     explicit ``allow_watch_ad=True`` for ad refills) and reject any price,
     currency symbol, or paid skip wording.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re
import unicodedata
from typing import Any

import cv2
import numpy as np

from .viewport import Anchor, VAnchor, layout_of_frame, to_canvas_rgb


def _hollow_trade_center(mask):
    """Validate the entire rim and the connected cap and stem of the negative T."""
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    if count != 2:
        return None
    l, t, w, h, n = map(int, stats[1])
    if (not 15 <= w <= 19 or abs(w-h) > 1 or not .73 <= n/(w*h) <= .90
            or min(l,t) <= 0 or l+w >= mask.shape[1] or t+h >= mask.shape[0]):
        return None
    # Padding joins the exterior. A split stroke, open edge or extra hole fails.
    inverse = cv2.bitwise_not(mask[t:t+h,l:l+w])
    num, labels, parts, _ = cv2.connectedComponentsWithStats(cv2.copyMakeBorder(
        inverse, 1,1,1,1,cv2.BORDER_CONSTANT,value=255))
    if num != 3:
        return None
    x, y, bw, bh, _ = map(int, parts[2])
    if (not .48*w <= bw <= .76*w or not .48*h <= bh <= .76*h
            or abs(x-1+bw/2-w/2) > 1.4 or not 2 <= y-1 <= 5 or not 2 <= h-y+1-bh <= 5):
        return None
    hole = labels[y:y+bh,x:x+bw] == 2
    widths = hole.sum(axis=1)
    cap = int(np.count_nonzero(widths >= bw-2))
    if (not 2 <= cap <= 4 or not np.all(widths[:cap] >= bw-2)
            or not np.all((widths[cap:] >= 1) & (widths[cap:] <= 4))
            or np.median(widths[cap:]) < 2):
        return None
    for line in hole:
        xs = np.flatnonzero(line)
        if xs[-1]-xs[0]+1 != len(xs) or abs(xs[0]+xs[-1]+1-bw) > 3:
            return None
    return l+w//2, t+h//2


def red_trade_icon(canvas, x, y0, scales):
    """Return the centre x of a hollow trade-token T, never a spend decision."""
    mw = canvas.shape[1]
    if y0 < 0 or not 0 <= x < mw:
        return None
    stamp = np.full((15,15),255,np.uint8)
    stamp[2:5,3:13] = stamp[5:13,7:9] = 0
    red = cv2.inRange(canvas[y0:y0+23, max(0, x-46):min(mw, x+4)],(0,0,171),(149,99,255))
    if red.shape[0] < 15 or red.shape[1] < 15:
        return None
    for sc in scales:
        size = round(15 * sc)
        tpl = stamp if size == 15 else cv2.resize(stamp, (size, size))
        _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(red, tpl, cv2.TM_CCOEFF_NORMED))
        icon = max(0, x-46) + loc[0] + size // 2
        if score >= .86 and abs(icon-(x-13)) <= 12 and abs(loc[1]+size//2-11) <= 2:
            return icon
    # The same rasterized stamp can span 15–19 pixels on either canvas.
    # Verify the enclosed T and its location instead of inferring scale from height.
    point = _hollow_trade_center(red)
    if point is not None:
        icon = max(0, x-46) + point[0]
        if abs(icon-(x-13)) <= 5 and abs(point[1]-11) <= 2:
            return icon
    return None


# Canonical 1280x720 ROIs scaled from calibrated 16:9 UI layout
TOP_BAR_CURRENCY_ROIS_720P: dict[str, tuple[int, int, int, int]] = {
    "blue_token_icon": (638, 10, 46, 40),
    "blue_token_text": (695, 10, 98, 44),
    "coin_text": (860, 10, 137, 44),
}

PURCHASE_MODAL_COORDS_720P: dict[str, tuple[int, int]] = {
    "cancel": (438, 552),
    "confirm_right": (841, 552),
}

PURCHASE_MODAL_ROIS_720P: dict[str, tuple[int, int, int, int]] = {
    "title": (211, 161, 858, 58),
    "body": (158, 252, 964, 98),
    "left_btn": (292, 510, 295, 86),
    "right_btn": (694, 510, 295, 86),
}

GAUNTLET_REFRESH_ROIS_720P: dict[str, tuple[int, int, int, int]] = {
    "refresh_btn": (907, 108, 341, 67),
    "refresh_blue_scan": (912, 120, 331, 44),
    "confirm_modal": (432, 403, 413, 164),
    "confirm_ok": (535, 494, 210, 70),
}

REFILL_MODAL_ROIS_720P: dict[str, tuple[int, int, int, int]] = {
    "header": (384, 139, 509, 77),
    "ticket_left_btn": (283, 456, 355, 94),
    "ticket_right_btn": (643, 456, 350, 94),
    "fuel_left_btn": (307, 449, 355, 85),
    "fuel_right_btn": (681, 449, 307, 85),
}

_CURRENCY_SYMBOL_RE = re.compile(r"[¥￥$€£]")
_PURE_PRICE_RE = re.compile(r"^[^A-Z\u4e00-\u9fff]*\d[\d,.\s]*$")

# Spending / purchase keywords (CN + EN)
_FORBIDDEN_SPEND_KEYWORDS: tuple[str, ...] = (
    # English
    "PURCHASE",
    "BUY",
    "VOUCHER",
    "BLUE COIN",
    "GOLD COIN",
    "TOKEN",
    "USING BLUE",
    "USING VOUCHER",
    "SPEND",
    "REFILL",
    "SPEED UP",
    "SKIP FOR",
    "EMPTY ALL",
    "INSTANT REFILL",
    "REAL MONEY",
    "TOP UP",
    # Chinese (CN client)
    "购买",
    "点券",
    "蓝币",
    "代币",
    "消耗",
    "消费",
    "充值",
    "立即补充",
    "花费",
    "支付",
    "礼包购买",
    "跳过冷却",
    "清空危险度",
)

# Safe non-spending right-button whitelist
_SAFE_RIGHT_BUTTON_KEYWORDS: tuple[str, ...] = (
    "PLAY",
    "NEXT",
    "CONTINUE",
    "FREE",
    "WATCH",
    "AD",
    "GOT IT",
    "CLAIM",
    "OK",
    "RETRY",
    "RACE",
    "开始",
    "继续",
    "下一步",
    "免费",
    "观看广告",
    "知道了",
    "领取",
    "确定",
    "重试",
)

_CANCEL_BUTTON_KEYWORDS: tuple[str, ...] = (
    "CANCEL",
    "NO",
    "CLOSE",
    "LATER",
    "取消",
    "关闭",
    "否",
    "暂不",
    "稍后",
)

_REFILL_FREE_BANNED_TOKENS: tuple[str, ...] = (
    "SKIP",
    "AD",
    "WATCH",
    "VIDEO",
    "BUY",
    "TOKEN",
    "COIN",
    "VOUCHER",
    "PASS",
    "SHOP",
    "STORE",
    "UNLOCK",
    "STAR",
    "广告",
    "视频",
    "购买",
    "蓝币",
    "点券",
    "代币",
    "通行证",
    "商店",
    "解锁",
    "升星",
    "跳过",
)

_SETTLEMENT_FORBIDDEN_RE = re.compile(
    r"(?:BUY|SHOP|PACK|WATCH|\bAD\b|UPGRADE|STAR\s*UP|UNLOCK|\bPLAY\b|\bRACE\b|"
    r"TOKEN|VOUCHER|CREDIT|[¥￥$€£]|"
    r"购买|充值|商店|广告|解锁|升级|升星|蓝币|点券|代币|消耗)",
    re.IGNORECASE,
)


class SpendDecisionStatus(str, Enum):
    """Structured safety classification for spending-sensitive UI surfaces."""

    SAFE_FREE = "safe_free"
    SAFE_COINS = "safe_coins"
    SAFE_WATCH_AD = "safe_watch_ad"
    BLOCKED_BLUE_TOKEN = "blocked_blue_token"
    BLOCKED_REAL_MONEY = "blocked_real_money"
    BLOCKED_SPEND_KEYWORD = "blocked_spend_keyword"
    BLOCKED_PRICE_BUTTON = "blocked_price_button"
    BLOCKED_DAILY_LIMIT = "blocked_daily_limit"
    BLOCKED_COST_EXCEEDED = "blocked_cost_exceeded"
    BLOCKED_AMBIGUOUS = "blocked_ambiguous"
    NOT_A_SPEND_POPUP = "not_a_spend_popup"


@dataclass(frozen=True, slots=True)
class CurrencyVerdict:
    """Immutable verdict emitted by currency-guard evaluators."""

    allowed: bool
    status: SpendDecisionStatus
    action: str
    reason: str
    detected_currency: str | None = None
    detected_cost: int | None = None
    safe_dismiss_target: tuple[int, int] | None = None
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "status": self.status.value,
            "action": self.action,
            "reason": self.reason,
            "detected_currency": self.detected_currency,
            "detected_cost": self.detected_cost,
            "safe_dismiss_target": list(self.safe_dismiss_target) if self.safe_dismiss_target else None,
            "evidence": dict(self.evidence),
        }


def _norm_upper(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(text))).strip().upper()


def top_bar_currency_rois(
    frame: np.ndarray | None = None, *, anchor: Anchor = "right", layout: ViewportLayout | None = None,
) -> dict[str, tuple[int, int, int, int]]:
    active = layout if layout is not None else layout_of_frame(frame)
    pad = 28 if (anchor == "stretch" and active.is_ultrawide) else 0
    return {
        name: (x, y, min(active.canvas_width - x, w + (pad if name != "coin_text" else 0)), h)
        for name, roi in TOP_BAR_CURRENCY_ROIS_720P.items()
        for x, y, w, h in (active.roi_xywh_to_canvas(roi, anchor, v_anchor="top"),)
    }


def _normalize_frame_720p_rgb(frame: np.ndarray, *, bgr: bool = True) -> np.ndarray:
    rgb, _ = to_canvas_rgb(frame, bgr=bgr)
    return rgb


def has_blue_token_pixels(
    frame: np.ndarray,
    roi_720p: tuple[int, int, int, int],
    *,
    bgr: bool = True,
    step_x: int = 6,
    step_y: int = 5,
    min_hits: int = 2,
    anchor: Anchor | None = None,
    v_anchor: VAnchor = "top",
) -> tuple[bool, int]:
    """Detect vivid Asphalt blue-token icon pixels inside a canvas or anchored 720p ROI.

    Returns ``(detected, hit_count)``. Uses the calibrated blue-token chroma
    signature (``B >= 165``, ``R <= 75``, ``B - R >= 95``) on a strided grid
    so single noisy pixels never trigger a false positive.
    """
    rgb, layout = to_canvas_rgb(frame, bgr=bgr)
    if anchor is not None or v_anchor != "top":
        x, y, w, h = layout.roi_xywh_to_canvas(roi_720p, anchor or "left", v_anchor=v_anchor)
    else:
        x, y, w, h = roi_720p
    ch, cw = rgb.shape[:2]
    x0 = max(0, min(cw - 1, int(x)))
    y0 = max(0, min(ch - 1, int(y)))
    x1 = max(x0 + 1, min(cw, int(x + w)))
    y1 = max(y0 + 1, min(ch, int(y + h)))
    patch = rgb[y0:y1:max(1, int(step_y)), x0:x1:max(1, int(step_x))].astype(np.int16)
    r = patch[:, :, 0]
    b = patch[:, :, 2]
    blue_mask = (b >= 165) & (r <= 75) & ((b - r) >= 95)
    hits = int(blue_mask.sum())
    return hits >= int(min_hits), hits


def is_forbidden_purchase_visual(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Fast pixel-level detector for the standard dark-backdrop spend modal.

    Matches: dimmed outer backdrop, top white header rule, dark modal body with
    blue lateral accent border, pure-white left Cancel button, and bright lime
    right confirm button (centered on any Unity Expand aspect ratio).
    """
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

    # 1. Outer darkened backdrop (at least 3 of 4 dark + dimmed top-left corner)
    outer_pts: tuple[tuple[int, int, Anchor, VAnchor], ...] = (
        (77, 336, "left", "center"),
        (1200, 336, "right", "center"),
        (640, 96, "center", "top"),
        (640, 672, "center", "bottom"),
    )
    dark_outer = sum(
        1 for x, y, a, va in outer_pts if (c := px(x, y, a, va))[0] <= 38 and c[1] <= 44 and c[2] <= 70
    )
    if dark_outer < 3:
        return False
    tr, tg, tb = px(29, 29, "left", "top")
    if not (tr <= 115 and tg <= 120 and tb <= 135):
        return False

    # 2. Bright top separator rule
    if not any(min(px(x, 155)) >= 195 for x in (192, 1084)):
        return False

    # 3. Dark navy modal header band
    if not all((c := px(x, 187))[0] <= 38 and c[1] <= 48 and c[2] <= 75 for x in (192, 1084)):
        return False

    # 4. Blue modal side accent border + dark interior
    if not any((c := px(x, 336))[2] >= 105 and (c[2] - c[0]) >= 60 for x in (150, 1129)):
        return False
    if not all(
        (c := px(x, 336))[0] <= 55 and c[1] <= 75 and 40 <= c[2] <= 125 for x in (192, 1084)
    ):
        return False

    # 5. Pure white left Cancel button & bright lime-green right confirm button
    if not all(min(px(x, y)) >= 238 for x, y in ((302, 518), (576, 586))):
        return False
    if not all(
        175 <= (c := px(x, y))[0] <= 235 and c[1] >= 225 and c[2] <= 115
        for x, y in ((705, 518), (979, 586))
    ):
        return False

    return True


def is_strictly_safe_free_label(text: str | None) -> bool:
    """Return True only for unambiguously free refill labels with zero spend risk."""
    u = _norm_upper(text)
    if not u:
        return False
    if "FREE" not in u and "免费" not in u:
        return False
    if _CURRENCY_SYMBOL_RE.search(u):
        return False
    if any(tok in u for tok in _REFILL_FREE_BANNED_TOKENS):
        return False
    # Reject stray digits unless explicitly part of a free-refill label
    if re.search(r"\d", u) and "REFILL" not in u and "补充" not in u:
        return False
    return True


def is_pass_full_free_refill_label(text: str | None) -> bool:
    """Return True for Legend/Multiplayer Pass one-tap full free refill labels."""
    u = _norm_upper(text)
    if not u:
        return False
    if "SKIP" in u or "跳过" in u or _CURRENCY_SYMBOL_RE.search(u):
        return False
    if any(tok in u for tok in ("TOKEN", "COIN", "VOUCHER", "BUY", "蓝币", "点券", "代币", "购买")):
        return False
    has_free = ("FREE" in u) or ("免费" in u)
    has_refill = ("REFILL" in u) or ("补充" in u) or ("加满" in u) or ("回满" in u)
    return has_free and has_refill


def is_watch_ad_label(text: str | None) -> bool:
    """Return True for safe ad-watch refill buttons (no currency/numbers/skip)."""
    u = _norm_upper(text)
    if not u:
        return False
    if "SKIP" in u or "跳过" in u or _CURRENCY_SYMBOL_RE.search(u) or re.search(r"\d", u):
        return False
    return (
        "WATCH" in u
        or "观看" in u
        or "看广告" in u
        or ("AD" in u and "FREE" not in u)
    )


def is_safe_settlement_button(text: str | None) -> bool:
    """Verify a settlement/continue button text contains no hidden spend/shop action."""
    u = _norm_upper(text)
    if not u:
        return False
    if _SETTLEMENT_FORBIDDEN_RE.search(u):
        return False
    return True


def evaluate_purchase_popup(
    title_text: str | None,
    body_text: str | None,
    left_btn_text: str | None,
    right_btn_text: str | None,
    *,
    visual_hit: bool = False,
    verified_art: bool = False,
    frame: np.ndarray | None = None,
    bgr: bool = True,
) -> CurrencyVerdict:
    """Classify whether a modal is a forbidden spending/purchase confirmation.

    If ``frame`` is supplied, also scans the right confirm button for blue-token
    icon pixels and checks ``is_forbidden_purchase_visual(frame)``.
    """
    t_u = _norm_upper(title_text)
    b_u = _norm_upper(body_text)
    l_u = _norm_upper(left_btn_text)
    r_u = _norm_upper(right_btn_text)
    combined = f"{t_u} {b_u}".strip()

    vis = bool(visual_hit)
    right_blue_hit = False
    right_blue_px = 0
    layout = layout_of_frame(frame)
    if frame is not None:
        if not vis:
            vis = is_forbidden_purchase_visual(frame, bgr=bgr)
        right_blue_hit, right_blue_px = has_blue_token_pixels(
            frame,
            PURCHASE_MODAL_ROIS_720P["right_btn"],
            bgr=bgr,
            anchor="center",
            v_anchor="center",
        )

    matched_kw = [kw for kw in _FORBIDDEN_SPEND_KEYWORDS if kw in combined or kw in r_u]
    has_currency_sym = bool(_CURRENCY_SYMBOL_RE.search(combined) or _CURRENCY_SYMBOL_RE.search(r_u))
    right_is_safe = any(kw in r_u for kw in _SAFE_RIGHT_BUTTON_KEYWORDS) and not has_currency_sym
    right_looks_like_price = bool(r_u and not right_is_safe and _PURE_PRICE_RE.match(r_u))
    left_is_cancel = any(kw in l_u for kw in _CANCEL_BUTTON_KEYWORDS)

    paint_only = verified_art and not vis and not left_is_cancel and not r_u and right_blue_hit
    is_spend = (
        bool(matched_kw)
        or has_currency_sym
        or (right_blue_hit and not paint_only)
        or right_looks_like_price
        or (vis and left_is_cancel and not right_is_safe)
    )

    evidence = {
        "visual_hit": vis,
        "right_blue_token_hit": right_blue_hit,
        "right_blue_token_px": right_blue_px,
        "vehicle_art": paint_only,
        "matched_keywords": matched_kw,
        "has_currency_symbol": has_currency_sym,
        "left_is_cancel": left_is_cancel,
        "right_is_safe": right_is_safe,
        "right_looks_like_price": right_looks_like_price,
    }

    if not is_spend:
        return CurrencyVerdict(
            allowed=True,
            status=SpendDecisionStatus.NOT_A_SPEND_POPUP,
            action="none",
            reason="no_spend_indicator",
            evidence=evidence,
        )

    if has_currency_sym:
        status = SpendDecisionStatus.BLOCKED_REAL_MONEY
        currency = "real_money"
    elif right_blue_hit or any(k in combined or k in r_u for k in ("BLUE COIN", "TOKEN", "VOUCHER", "蓝币", "点券", "代币")):
        status = SpendDecisionStatus.BLOCKED_BLUE_TOKEN
        currency = "blue_token"
    elif matched_kw:
        status = SpendDecisionStatus.BLOCKED_SPEND_KEYWORD
        currency = "unknown_currency"
    elif right_looks_like_price:
        status = SpendDecisionStatus.BLOCKED_PRICE_BUTTON
        currency = "unknown_currency"
    else:
        status = SpendDecisionStatus.BLOCKED_AMBIGUOUS
        currency = "unknown_currency"

    if left_is_cancel:
        dismiss_xy = (
            layout.point_to_canvas(PURCHASE_MODAL_COORDS_720P["cancel"], "center", v_anchor="center")
            if frame is not None
            else PURCHASE_MODAL_COORDS_720P["cancel"]
        )
        return CurrencyVerdict(
            allowed=False,
            status=status,
            action="click_cancel",
            reason="forbidden_purchase_intercepted_cancel",
            detected_currency=currency,
            safe_dismiss_target=dismiss_xy,
            evidence=evidence,
        )

    return CurrencyVerdict(
        allowed=False,
        status=status,
        action="click_close_x_or_abort",
        reason="forbidden_purchase_no_safe_cancel",
        detected_currency=currency,
        safe_dismiss_target=None,
        evidence=evidence,
    )


def evaluate_refill_modal(
    left_btn_text: str | None,
    right_btn_text: str | None,
    *,
    allow_free: bool = True,
    allow_watch_ad: bool = False,
    frame: np.ndarray | None = None,
    left_btn_roi: tuple[int, int, int, int] | None = None,
    right_btn_roi: tuple[int, int, int, int] | None = None,
    bgr: bool = True,
    anchor: Anchor | None = None,
    v_anchor: VAnchor = "top",
) -> CurrencyVerdict:
    """Classify a Ticket/Fuel refill modal without ever approving paid refills."""
    l_u = _norm_upper(left_btn_text)
    r_u = _norm_upper(right_btn_text)

    left_blue = False
    right_blue = False
    if frame is not None:
        canonical_rois = set(REFILL_MODAL_ROIS_720P.values())
        if left_btn_roi is not None:
            l_anchor = anchor or ("center" if left_btn_roi in canonical_rois and v_anchor == "top" else None)
            l_vanchor: VAnchor = v_anchor if (anchor is not None or v_anchor != "top") else (
                "center" if left_btn_roi in canonical_rois else "top"
            )
            left_blue, _ = has_blue_token_pixels(
                frame, left_btn_roi, bgr=bgr, anchor=l_anchor, v_anchor=l_vanchor
            )
        if right_btn_roi is not None:
            r_anchor = anchor or ("center" if right_btn_roi in canonical_rois and v_anchor == "top" else None)
            r_vanchor: VAnchor = v_anchor if (anchor is not None or v_anchor != "top") else (
                "center" if right_btn_roi in canonical_rois else "top"
            )
            right_blue, _ = has_blue_token_pixels(
                frame, right_btn_roi, bgr=bgr, anchor=r_anchor, v_anchor=r_vanchor
            )

    evidence = {
        "left_text": l_u,
        "right_text": r_u,
        "left_blue_token": left_blue,
        "right_blue_token": right_blue,
        "allow_free": bool(allow_free),
        "allow_watch_ad": bool(allow_watch_ad),
    }

    if allow_free and not left_blue and is_pass_full_free_refill_label(l_u):
        return CurrencyVerdict(
            allowed=True,
            status=SpendDecisionStatus.SAFE_FREE,
            action="free_full",
            reason="pass_full_free_refill",
            detected_currency="free",
            detected_cost=0,
            evidence=evidence,
        )

    if allow_free and not right_blue and is_strictly_safe_free_label(r_u):
        return CurrencyVerdict(
            allowed=True,
            status=SpendDecisionStatus.SAFE_FREE,
            action="free_one",
            reason="strict_free_refill",
            detected_currency="free",
            detected_cost=0,
            evidence=evidence,
        )

    if allow_watch_ad and not right_blue and is_watch_ad_label(r_u):
        return CurrencyVerdict(
            allowed=True,
            status=SpendDecisionStatus.SAFE_WATCH_AD,
            action="watch_ad",
            reason="watch_ad_refill_opted_in",
            detected_currency="ad",
            detected_cost=0,
            evidence=evidence,
        )

    if left_blue or right_blue or any(k in (l_u + " " + r_u) for k in ("TOKEN", "BLUE", "蓝币", "点券", "代币")):
        return CurrencyVerdict(
            allowed=False,
            status=SpendDecisionStatus.BLOCKED_BLUE_TOKEN,
            action="close_refill_modal",
            reason="refill_requires_blue_token",
            detected_currency="blue_token",
            evidence=evidence,
        )

    if _CURRENCY_SYMBOL_RE.search(l_u) or _CURRENCY_SYMBOL_RE.search(r_u):
        return CurrencyVerdict(
            allowed=False,
            status=SpendDecisionStatus.BLOCKED_REAL_MONEY,
            action="close_refill_modal",
            reason="refill_requires_real_money",
            detected_currency="real_money",
            evidence=evidence,
        )

    return CurrencyVerdict(
        allowed=False,
        status=SpendDecisionStatus.BLOCKED_AMBIGUOUS,
        action="close_refill_modal",
        reason="refill_not_strictly_free",
        evidence=evidence,
    )


_REFRESH_PRICE = re.compile(r"(?<![\d,.])(?:[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{0,6})(?![\d,.])")
_REFRESH_FREE = {"免费刷新", "立即免费刷新", "刷新免费", "FREEREFRESH", "REFRESHFREE"}


def _gauntlet_refresh_verdict(text, *, frame, roi, modal, allow_coin_refresh, max_coin_cost,
                               used_coin_refreshes_today, daily_coin_refresh_limit, bgr,
                               anchor: Anchor | None = None, v_anchor: VAnchor = "top"):
    """A price is never reconstructed from a marquee, countdown or partial digits."""
    label = _norm_upper(text)
    blue, hits = (
        has_blue_token_pixels(frame, roi, bgr=bgr, anchor=anchor, v_anchor=v_anchor)
        if frame is not None
        else (False, 0)
    )
    evidence = dict(raw_text=label, blue_token_hit=blue, blue_token_px=hits,
                    allow_coin_refresh=allow_coin_refresh is True, modal=modal)

    def block(status, reason, currency=None, cost=None):
        # No dismissal coordinate can be inferred from a purchase classification.
        return CurrencyVerdict(False, status, "stop", reason, currency, cost, evidence=evidence)

    compact = label.replace(" ", "")
    if blue or re.search(r"TOKEN|BLUE|VOUCHER|蓝币|点券|代币|钻石", compact):
        return block(SpendDecisionStatus.BLOCKED_BLUE_TOKEN, "blue_token_on_refresh", "blue_token")
    if _CURRENCY_SYMBOL_RE.search(compact) or re.search("元|円", compact):
        return block(SpendDecisionStatus.BLOCKED_REAL_MONEY, "real_money_on_refresh", "real_money")
    if compact in _REFRESH_FREE:
        return CurrencyVerdict(True, SpendDecisionStatus.SAFE_FREE,
                               "confirm_refresh" if modal else "refresh_free",
                               "gauntlet_refresh_is_free", "free", 0, evidence=evidence)

    prices = list(_REFRESH_PRICE.finditer(label))
    if not prices:
        return block(SpendDecisionStatus.BLOCKED_AMBIGUOUS, "unreadable_refresh_cost")
    amounts = [int(match.group().replace(",", "")) for match in prices]
    if min(amounts) < 5000:
        return block(SpendDecisionStatus.BLOCKED_BLUE_TOKEN, "small_refresh_price",
                     "blue_token", min(amounts))
    if len(prices) != 1:
        return block(SpendDecisionStatus.BLOCKED_AMBIGUOUS, "multiple_refresh_prices")
    # Check the whole message. Reject unrelated confirmations even when their
    # backdrop contains a valid refresh button or an ordinary coin balance.
    normalized = _REFRESH_PRICE.sub("#", label).replace(" ", "")
    if modal:
        allowed = re.fullmatch(
            r"(?:是否|确认|确定)?(?:使用|花费|消耗)?#(?:枚|个)?金币(?:立即)?刷新(?:对手列表|对手)?[?吗]*|"
            r"(?:确认|确定|是否)?(?:立即)?刷新(?:对手列表|对手)?(?:需要|需|花费|消耗|使用)?#(?:枚|个)?金币[?吗]*|"
            r"(?:SPEND|USE)?#(?:COINS|CREDITS)(?:TO)?REFRESH(?:OPPONENTS)?\??|"
            r"REFRESH(?:OPPONENTS)?(?:FOR)?#(?:COINS|CREDITS)\??", normalized)
    else:
        allowed = re.fullmatch(
            r"(?:立即)?刷新(?:对手)?#(?:金币)?|#(?:金币)?(?:立即)?刷新(?:对手)?|"
            r"REFRESH(?:NOW)?#(?:COINS|CREDITS)?|#(?:COINS|CREDITS)?REFRESH(?:NOW)?", normalized)
    if not allowed:
        return block(SpendDecisionStatus.BLOCKED_AMBIGUOUS, "unverified_refresh_label")
    cost = amounts[0]
    if allow_coin_refresh is not True:
        return block(SpendDecisionStatus.BLOCKED_SPEND_KEYWORD, "coin_refresh_disabled_by_policy",
                     "coins", cost)
    if (type(used_coin_refreshes_today) is not int or type(daily_coin_refresh_limit) is not int
            or not 0 <= used_coin_refreshes_today < daily_coin_refresh_limit):
        return block(SpendDecisionStatus.BLOCKED_DAILY_LIMIT, "coin_refresh_daily_limit_reached",
                     "coins", cost)
    if type(max_coin_cost) is not int or cost > max_coin_cost:
        return block(SpendDecisionStatus.BLOCKED_COST_EXCEEDED, "coin_refresh_cost_exceeds_cap",
                     "coins", cost)
    return CurrencyVerdict(True, SpendDecisionStatus.SAFE_COINS,
                           "confirm_refresh" if modal else "refresh_coins",
                           "coin_refresh_price_verified", "coins", cost, evidence=evidence)


def inspect_gauntlet_refresh_button(
    button_text: str | None, *, frame: np.ndarray | None = None,
    button_roi: tuple[int, int, int, int] = GAUNTLET_REFRESH_ROIS_720P["refresh_blue_scan"],
    allow_coin_refresh: bool = False, max_coin_cost: int = 200_000,
    used_coin_refreshes_today: int = 0, daily_coin_refresh_limit: int = 5,
    bgr: bool = True,
    anchor: Anchor | None = None,
    v_anchor: VAnchor = "top",
) -> CurrencyVerdict:
    """Classify only. The runtime must independently verify currency, geometry and balance."""
    eff_anchor = anchor
    if eff_anchor is None and v_anchor == "top" and button_roi == GAUNTLET_REFRESH_ROIS_720P["refresh_blue_scan"]:
        eff_anchor = "right"
    return _gauntlet_refresh_verdict(
        button_text, frame=frame, roi=button_roi, modal=False, allow_coin_refresh=allow_coin_refresh,
        max_coin_cost=max_coin_cost, used_coin_refreshes_today=used_coin_refreshes_today,
        daily_coin_refresh_limit=daily_coin_refresh_limit, bgr=bgr,
        anchor=eff_anchor, v_anchor=v_anchor)


def inspect_gauntlet_refresh_confirm_modal(
    modal_text: str | None, *, frame: np.ndarray | None = None,
    modal_roi: tuple[int, int, int, int] = GAUNTLET_REFRESH_ROIS_720P["confirm_modal"],
    allow_coin_refresh: bool = False, max_coin_cost: int = 200_000,
    used_coin_refreshes_today: int = 0, daily_coin_refresh_limit: int = 5,
    bgr: bool = True,
    anchor: Anchor | None = None,
    v_anchor: VAnchor = "top",
) -> CurrencyVerdict:
    """Only an explicit matching refresh offer can proceed to a second read."""
    eff_anchor = anchor
    eff_vanchor: VAnchor = v_anchor
    if eff_anchor is None and eff_vanchor == "top" and modal_roi == GAUNTLET_REFRESH_ROIS_720P["confirm_modal"]:
        eff_anchor, eff_vanchor = "center", "center"
    return _gauntlet_refresh_verdict(
        modal_text, frame=frame, roi=modal_roi, modal=True, allow_coin_refresh=allow_coin_refresh,
        max_coin_cost=max_coin_cost, used_coin_refreshes_today=used_coin_refreshes_today,
        daily_coin_refresh_limit=daily_coin_refresh_limit, bgr=bgr,
        anchor=eff_anchor, v_anchor=eff_vanchor)
