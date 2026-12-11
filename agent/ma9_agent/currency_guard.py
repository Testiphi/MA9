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


# Canonical 1280x720 ROIs scaled from calibrated 16:9 UI layout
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
    "confirm_ok": (640, 528, 160, 60),
    "confirm_close_x": (1089, 223, 40, 40),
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
    "CNY",
    "RMB",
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
    r"TOKEN|VOUCHER|CREDIT|CNY|RMB|[¥￥$€£]|"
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


def has_blue_token_pixels(
    frame: np.ndarray,
    roi_720p: tuple[int, int, int, int],
    *,
    bgr: bool = True,
    step_x: int = 6,
    step_y: int = 5,
    min_hits: int = 2,
) -> tuple[bool, int]:
    """Detect vivid Asphalt blue-token icon pixels inside a canonical 720p ROI.

    Returns ``(detected, hit_count)``. Uses the calibrated blue-token chroma
    signature (``B >= 165``, ``R <= 75``, ``B - R >= 95``) on a strided grid
    so single noisy pixels never trigger a false positive.
    """
    rgb = _normalize_frame_720p_rgb(frame, bgr=bgr)
    x, y, w, h = roi_720p
    x0 = max(0, min(1279, int(x)))
    y0 = max(0, min(719, int(y)))
    x1 = max(x0 + 1, min(1280, int(x + w)))
    y1 = max(y0 + 1, min(720, int(y + h)))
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
    right confirm button (1280x720 canonical geometry).
    """
    rgb = _normalize_frame_720p_rgb(frame, bgr=bgr)

    def px(x: int, y: int) -> tuple[int, int, int]:
        p = rgb[y, x]
        return int(p[0]), int(p[1]), int(p[2])

    # 1. Outer darkened backdrop (at least 3 of 4 dark + dimmed top-left corner)
    outer_pts = ((77, 336), (1200, 336), (640, 96), (640, 672))
    dark_outer = sum(1 for x, y in outer_pts if (c := px(x, y))[0] <= 38 and c[1] <= 44 and c[2] <= 70)
    if dark_outer < 3:
        return False
    tr, tg, tb = px(29, 29)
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
    if frame is not None:
        if not vis:
            vis = is_forbidden_purchase_visual(frame, bgr=bgr)
        right_blue_hit, right_blue_px = has_blue_token_pixels(
            frame, PURCHASE_MODAL_ROIS_720P["right_btn"], bgr=bgr
        )

    matched_kw = [kw for kw in _FORBIDDEN_SPEND_KEYWORDS if kw in combined or kw in r_u]
    has_currency_sym = bool(_CURRENCY_SYMBOL_RE.search(combined) or _CURRENCY_SYMBOL_RE.search(r_u))
    right_is_safe = any(kw in r_u for kw in _SAFE_RIGHT_BUTTON_KEYWORDS) and not has_currency_sym
    right_looks_like_price = bool(r_u and not right_is_safe and _PURE_PRICE_RE.match(r_u))
    left_is_cancel = any(kw in l_u for kw in _CANCEL_BUTTON_KEYWORDS)

    is_spend = (
        bool(matched_kw)
        or has_currency_sym
        or right_blue_hit
        or right_looks_like_price
        or (vis and left_is_cancel and not right_is_safe)
    )

    evidence = {
        "visual_hit": vis,
        "right_blue_token_hit": right_blue_hit,
        "right_blue_token_px": right_blue_px,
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
        return CurrencyVerdict(
            allowed=False,
            status=status,
            action="click_cancel",
            reason="forbidden_purchase_intercepted_cancel",
            detected_currency=currency,
            safe_dismiss_target=PURCHASE_MODAL_COORDS_720P["cancel"],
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
) -> CurrencyVerdict:
    """Classify a Ticket/Fuel refill modal without ever approving paid refills."""
    l_u = _norm_upper(left_btn_text)
    r_u = _norm_upper(right_btn_text)

    left_blue = False
    right_blue = False
    if frame is not None:
        if left_btn_roi is not None:
            left_blue, _ = has_blue_token_pixels(frame, left_btn_roi, bgr=bgr)
        if right_btn_roi is not None:
            right_blue, _ = has_blue_token_pixels(frame, right_btn_roi, bgr=bgr)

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


def inspect_gauntlet_refresh_button(
    button_text: str | None,
    *,
    frame: np.ndarray | None = None,
    button_roi: tuple[int, int, int, int] = GAUNTLET_REFRESH_ROIS_720P["refresh_blue_scan"],
    allow_coin_refresh: bool = False,
    max_coin_cost: int = 200_000,
    used_coin_refreshes_today: int = 0,
    daily_coin_refresh_limit: int = 5,
    bgr: bool = True,
) -> CurrencyVerdict:
    """Hard blue-token guard for the Gauntlet opponent-refresh button.

    Rules (mirroring real-world Gauntlet refresh progression):
      1. Blue-token pixels inside ``button_roi`` -> immediate hard block.
      2. Explicit currency symbols or blue-token/voucher keywords -> hard block.
      3. ``FREE`` / ``免费`` (without spend keywords/digits) -> ``SAFE_FREE``.
      4. Otherwise requires a refresh label (``REFRESH`` / ``刷新``) and parses
         the numeric cost:
           - ``0 < cost < 5000`` -> treated as suspected blue-token price and
             hard-blocked (coin refreshes in Gauntlet start in tens of thousands).
           - ``cost >= 5000`` -> coin refresh; allowed only if
             ``allow_coin_refresh=True``, ``cost <= max_coin_cost``, and
             ``used_coin_refreshes_today < daily_coin_refresh_limit``.
           - Marquee-truncated ``0000+`` -> treated as ``>= 100000`` coin cost
             only when no blue-token pixels or keywords were seen.
      5. Any unreadable or non-refresh label -> fail-closed ``BLOCKED_AMBIGUOUS``.
    """
    raw_u = _norm_upper(button_text)
    blue_hit = False
    blue_px = 0
    if frame is not None:
        blue_hit, blue_px = has_blue_token_pixels(frame, button_roi, bgr=bgr)

    evidence: dict[str, Any] = {
        "raw_text": raw_u,
        "blue_token_hit": blue_hit,
        "blue_token_px": blue_px,
        "allow_coin_refresh": bool(allow_coin_refresh),
        "used_coin_refreshes_today": int(used_coin_refreshes_today),
        "daily_coin_refresh_limit": int(daily_coin_refresh_limit),
    }

    if blue_hit:
        return CurrencyVerdict(
            allowed=False,
            status=SpendDecisionStatus.BLOCKED_BLUE_TOKEN,
            action="block_refresh",
            reason="blue_token_pixels_detected_on_refresh_button",
            detected_currency="blue_token",
            evidence=evidence,
        )

    if _CURRENCY_SYMBOL_RE.search(raw_u):
        return CurrencyVerdict(
            allowed=False,
            status=SpendDecisionStatus.BLOCKED_REAL_MONEY,
            action="block_refresh",
            reason="currency_symbol_on_refresh_button",
            detected_currency="real_money",
            evidence=evidence,
        )

    if any(tok in raw_u for tok in ("TOKEN", "BLUE", "VOUCHER", "蓝币", "点券", "代币")):
        return CurrencyVerdict(
            allowed=False,
            status=SpendDecisionStatus.BLOCKED_BLUE_TOKEN,
            action="block_refresh",
            reason="blue_token_keyword_on_refresh_button",
            detected_currency="blue_token",
            evidence=evidence,
        )

    if ("FREE" in raw_u or "免费" in raw_u) and not re.search(r"\d", raw_u):
        return CurrencyVerdict(
            allowed=True,
            status=SpendDecisionStatus.SAFE_FREE,
            action="refresh_free",
            reason="gauntlet_refresh_is_free",
            detected_currency="free",
            detected_cost=0,
            evidence=evidence,
        )

    is_refresh_label = any(tok in raw_u for tok in ("REFRESH", "EFRESH", "RESH", "刷新"))
    if not is_refresh_label:
        return CurrencyVerdict(
            allowed=False,
            status=SpendDecisionStatus.BLOCKED_AMBIGUOUS,
            action="block_refresh",
            reason="not_a_refresh_button_label",
            evidence=evidence,
        )

    # Strip label words before normalizing OCR digit confusions (O/Q/D -> 0, I/L -> 1)
    stripped = re.sub(r"[A-Z]*EFRESH|RESH|NOW|NOV|立即|刷新", " ", raw_u)
    normalized = stripped.replace(",", "").replace(".", "")
    normalized = re.sub(r"[OQD]", "0", normalized)
    normalized = re.sub(r"[IL]", "1", normalized)
    normalized = re.sub(r"(\d)\s+(\d)", r"\1\2", normalized)

    runs = re.findall(r"\d{1,7}", normalized)
    max_cost = 0
    has_marquee_zeros = False
    for run in runs:
        if re.fullmatch(r"0{4,}", run):
            has_marquee_zeros = True
        val = int(run)
        if val > max_cost:
            max_cost = val

    evidence["parsed_runs"] = runs
    evidence["parsed_cost"] = max_cost
    evidence["has_marquee_zeros"] = has_marquee_zeros

    if 0 < max_cost < 5000:
        return CurrencyVerdict(
            allowed=False,
            status=SpendDecisionStatus.BLOCKED_BLUE_TOKEN,
            action="block_refresh",
            reason=f"small_refresh_cost_{max_cost}_suspected_blue_token",
            detected_currency="blue_token",
            detected_cost=max_cost,
            evidence=evidence,
        )

    if max_cost >= 5000 or (has_marquee_zeros and max_cost == 0):
        effective_cost = max_cost if max_cost >= 5000 else 100_000
        if not allow_coin_refresh:
            return CurrencyVerdict(
                allowed=False,
                status=SpendDecisionStatus.BLOCKED_SPEND_KEYWORD,
                action="block_refresh",
                reason="coin_refresh_disabled_by_policy",
                detected_currency="coins",
                detected_cost=effective_cost,
                evidence=evidence,
            )
        if used_coin_refreshes_today >= daily_coin_refresh_limit:
            return CurrencyVerdict(
                allowed=False,
                status=SpendDecisionStatus.BLOCKED_DAILY_LIMIT,
                action="block_refresh",
                reason=f"coin_refresh_daily_limit_reached_{used_coin_refreshes_today}/{daily_coin_refresh_limit}",
                detected_currency="coins",
                detected_cost=effective_cost,
                evidence=evidence,
            )
        if effective_cost > max_coin_cost:
            return CurrencyVerdict(
                allowed=False,
                status=SpendDecisionStatus.BLOCKED_COST_EXCEEDED,
                action="block_refresh",
                reason=f"coin_refresh_cost_{effective_cost}_exceeds_cap_{max_coin_cost}",
                detected_currency="coins",
                detected_cost=effective_cost,
                evidence=evidence,
            )
        return CurrencyVerdict(
            allowed=True,
            status=SpendDecisionStatus.SAFE_COINS,
            action="refresh_coins",
            reason=f"coin_refresh_approved_{effective_cost}",
            detected_currency="coins",
            detected_cost=effective_cost,
            evidence=evidence,
        )

    return CurrencyVerdict(
        allowed=False,
        status=SpendDecisionStatus.BLOCKED_AMBIGUOUS,
        action="block_refresh",
        reason="unreadable_refresh_cost",
        evidence=evidence,
    )


def inspect_gauntlet_refresh_confirm_modal(
    modal_text: str | None,
    *,
    frame: np.ndarray | None = None,
    modal_roi: tuple[int, int, int, int] = GAUNTLET_REFRESH_ROIS_720P["confirm_modal"],
    allow_coin_refresh: bool = False,
    bgr: bool = True,
) -> CurrencyVerdict:
    """Secondary blue-token guard on the Gauntlet refresh confirmation popup."""
    u = _norm_upper(modal_text)
    blue_hit = False
    blue_px = 0
    if frame is not None:
        blue_hit, blue_px = has_blue_token_pixels(frame, modal_roi, bgr=bgr)

    evidence = {
        "modal_text": u,
        "blue_token_hit": blue_hit,
        "blue_token_px": blue_px,
        "allow_coin_refresh": bool(allow_coin_refresh),
    }

    if blue_hit or any(k in u for k in ("TOKEN", "BLUE", "VOUCHER", "蓝币", "点券", "代币")):
        return CurrencyVerdict(
            allowed=False,
            status=SpendDecisionStatus.BLOCKED_BLUE_TOKEN,
            action="cancel_refresh_confirm",
            reason="blue_token_detected_in_refresh_confirm_modal",
            detected_currency="blue_token",
            safe_dismiss_target=(1089, 223),
            evidence=evidence,
        )

    if _CURRENCY_SYMBOL_RE.search(u):
        return CurrencyVerdict(
            allowed=False,
            status=SpendDecisionStatus.BLOCKED_REAL_MONEY,
            action="cancel_refresh_confirm",
            reason="real_money_symbol_in_refresh_confirm_modal",
            detected_currency="real_money",
            safe_dismiss_target=(1089, 223),
            evidence=evidence,
        )

    if ("FREE" in u or "免费" in u) and not re.search(r"\d", u):
        return CurrencyVerdict(
            allowed=True,
            status=SpendDecisionStatus.SAFE_FREE,
            action="confirm_refresh",
            reason="refresh_confirm_free",
            detected_currency="free",
            detected_cost=0,
            evidence=evidence,
        )

    if not allow_coin_refresh:
        return CurrencyVerdict(
            allowed=False,
            status=SpendDecisionStatus.BLOCKED_SPEND_KEYWORD,
            action="cancel_refresh_confirm",
            reason="coin_refresh_confirm_disabled_by_policy",
            safe_dismiss_target=(1089, 223),
            evidence=evidence,
        )

    nums = [int(n) for n in re.findall(r"\d{1,7}", u.replace(",", ""))]
    if nums and max(nums) < 5000:
        return CurrencyVerdict(
            allowed=False,
            status=SpendDecisionStatus.BLOCKED_BLUE_TOKEN,
            action="cancel_refresh_confirm",
            reason=f"small_confirm_cost_{max(nums)}_suspected_blue_token",
            detected_currency="blue_token",
            detected_cost=max(nums),
            safe_dismiss_target=(1089, 223),
            evidence=evidence,
        )

    return CurrencyVerdict(
        allowed=True,
        status=SpendDecisionStatus.SAFE_COINS,
        action="confirm_refresh",
        reason="refresh_confirm_coins_safe",
        detected_currency="coins",
        detected_cost=max(nums) if nums else None,
        evidence=evidence,
    )
