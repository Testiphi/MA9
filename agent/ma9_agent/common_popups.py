"""Unified common-popup enumeration, pure classifier, and bounded safe dismisser.

Covers the complete set of recurring Asphalt 9 / CN client modal interruptions,
with strict priority ordering:
  1. System-critical interruptions (concurrent login, server/connection error)
  2. Currency safety guards (forbidden purchase, refill modals, hazard-full spend)
  3. Mid-flow interruptions (disconnected result, in-race pause menu, star-up/unlock)
  4. Promotional, guide, club, pass, carousel, and pack-preview modals
  5. Generic dimmed-backdrop close-X fallback & safe settlement continue

Pure classification (`classify_common_popup`) has zero device dependencies and is
100% offline-testable; the runtime executor (`dismiss_common_popups`) accepts
injectable capture, OCR, controller, and sleep hooks.
"""

from __future__ import annotations

from .ma9_log import log as event_log

from .mp_control import cancellable_sleep, click, stopping, touch_swipe

from dataclasses import dataclass, field
from enum import Enum
import re
import time
import unicodedata
from typing import Any, Callable, Iterable, Mapping

import cv2
import numpy as np

from .account_conflict import account_conflict_from_ocr
from .currency_guard import (
    CurrencyVerdict,
    PURCHASE_MODAL_COORDS_720P,
    PURCHASE_MODAL_ROIS_720P,
    REFILL_MODAL_ROIS_720P,
    SpendDecisionStatus,
    evaluate_purchase_popup,
    evaluate_refill_modal,
    is_forbidden_purchase_visual,
    is_safe_settlement_button,
)
from .selection_runtime import frame_of, ocr_roi
from .td_hud_reader import is_race_hud_alive
from .track_recognizer import mp_navigation_blocked


class CommonPopupKind(str, Enum):
    """Canonical enumeration of recurring Asphalt 9 / CN game popups."""

    # 1. System critical
    CONCURRENT_LOGIN = "concurrent_login"
    CONNECTION_ERROR = "connection_error"
    SERVER_ERROR = "server_error"

    # 2. Currency safety
    FORBIDDEN_PURCHASE = "forbidden_purchase"
    REFILL_MODAL = "refill_modal"
    SYNDICATE_HAZARD_FULL = "syndicate_hazard_full"

    # 3. Mid-flow interruptions
    DISCONNECTED_RESULT = "disconnected_result"
    IN_RACE_PAUSE_MENU = "in_race_pause_menu"
    STAR_UP_OR_UNLOCK_CAR = "star_up_or_unlock_car"
    GAUNTLET_WELCOME_GUIDE = "gauntlet_welcome_guide"

    # 4. Promotions, events, club, pass, tips, carousels
    CHECK_IT_LATER_UNLOCK = "check_it_later_unlock"
    EVENT_ENDED_CONVERT = "event_ended_convert"
    WELCOME_CLUB = "welcome_club"
    CLUB_MILESTONE = "club_milestone"
    PRIME_PASS_OVER = "prime_pass_over"
    PRIME_BOX_UNLOCKED = "prime_box_unlocked"
    GAMEPLAY_MECHANIC_TIP = "gameplay_mechanic_tip"
    SEASON_UPDATE_CAROUSEL = "season_update_carousel"
    YELLOW_PROMO_POPUP = "yellow_promo_popup"
    ALL_REWARDS_COMPLETED = "all_rewards_completed"
    PACK_PREVIEW_MODAL = "pack_preview_modal"

    # 5. Low-priority fallbacks
    GENERIC_MODAL_CLOSE_X = "generic_modal_close_x"
    SETTLEMENT_CONTINUE = "settlement_continue"


class PopupCategory(str, Enum):
    SYSTEM_CRITICAL = "system_critical"
    CURRENCY_SAFETY = "currency_safety"
    INTERRUPTION = "interruption"
    PROMO_GUIDE = "promo_guide"
    REWARD_SETTLEMENT = "reward_settlement"


class PopupActionKind(str, Enum):
    CLICK_TARGET = "click_target"
    CLICK_CLOSE_X = "click_close_x"
    CHECK_AND_CONFIRM = "check_and_confirm"
    SWIPE_TO_END_AND_CONFIRM = "swipe_to_end_and_confirm"
    ABORT_SAFE = "abort_safe"
    HANDOFF_CALLER = "handoff_caller"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class PopupSpec:
    """Declarative specification for one known popup kind."""

    kind: CommonPopupKind
    priority: int
    category: PopupCategory
    default_action: PopupActionKind
    zh_label: str
    safe_to_auto_dismiss: bool
    blocks_gauntlet: bool = True
    notes: str = ""


POPUP_CATALOG: dict[CommonPopupKind, PopupSpec] = {
    CommonPopupKind.CONCURRENT_LOGIN: PopupSpec(
        kind=CommonPopupKind.CONCURRENT_LOGIN,
        priority=10,
        category=PopupCategory.SYSTEM_CRITICAL,
        default_action=PopupActionKind.HANDOFF_CALLER,
        zh_label="异地登录/并行存取顶号弹窗",
        safe_to_auto_dismiss=False,
        notes="必须交由上层顶号恢复策略处理，不可静默当普通弹窗关闭。",
    ),
    CommonPopupKind.FORBIDDEN_PURCHASE: PopupSpec(
        kind=CommonPopupKind.FORBIDDEN_PURCHASE,
        priority=20,
        category=PopupCategory.CURRENCY_SAFETY,
        default_action=PopupActionKind.CLICK_TARGET,
        zh_label="蓝币/点券/现金消费确认弹窗",
        safe_to_auto_dismiss=True,
        notes="仅允许点左侧取消或右上关闭叉；若找不到安全关闭入口立即 ABORT_SAFE。",
    ),
    CommonPopupKind.REFILL_MODAL: PopupSpec(
        kind=CommonPopupKind.REFILL_MODAL,
        priority=30,
        category=PopupCategory.CURRENCY_SAFETY,
        default_action=PopupActionKind.CLICK_CLOSE_X,
        zh_label="门票/油量补充与加速加油弹窗",
        safe_to_auto_dismiss=True,
        notes="默认点关闭叉退出；仅当显式允许免费补票/补油且通过白名单校验时才点免费按钮。",
    ),
    CommonPopupKind.SYNDICATE_HAZARD_FULL: PopupSpec(
        kind=CommonPopupKind.SYNDICATE_HAZARD_FULL,
        priority=35,
        category=PopupCategory.CURRENCY_SAFETY,
        default_action=PopupActionKind.CLICK_CLOSE_X,
        zh_label="车联危险度已满(15/15)防蓝币清空弹窗",
        safe_to_auto_dismiss=True,
        notes="严禁点蓝币清空危险度按钮，仅点右上红叉关闭。",
    ),
    CommonPopupKind.CONNECTION_ERROR: PopupSpec(
        kind=CommonPopupKind.CONNECTION_ERROR,
        priority=40,
        category=PopupCategory.SYSTEM_CRITICAL,
        default_action=PopupActionKind.HANDOFF_CALLER,
        zh_label="网络连接失败/重试弹窗",
        safe_to_auto_dismiss=False,
        notes="由调用方有界重试或中止。",
    ),
    CommonPopupKind.SERVER_ERROR: PopupSpec(
        kind=CommonPopupKind.SERVER_ERROR,
        priority=45,
        category=PopupCategory.SYSTEM_CRITICAL,
        default_action=PopupActionKind.HANDOFF_CALLER,
        zh_label="服务器错误弹窗",
        safe_to_auto_dismiss=False,
        notes="由调用方有界恢复，不误作普通广告叉。",
    ),
    CommonPopupKind.DISCONNECTED_RESULT: PopupSpec(
        kind=CommonPopupKind.DISCONNECTED_RESULT,
        priority=50,
        category=PopupCategory.INTERRUPTION,
        default_action=PopupActionKind.CLICK_TARGET,
        zh_label="对局断线结算页",
        safe_to_auto_dismiss=True,
        notes="点击右下继续/下一步返回大厅。",
    ),
    CommonPopupKind.IN_RACE_PAUSE_MENU: PopupSpec(
        kind=CommonPopupKind.IN_RACE_PAUSE_MENU,
        priority=55,
        category=PopupCategory.INTERRUPTION,
        default_action=PopupActionKind.CLICK_TARGET,
        zh_label="局内自动暂停菜单(GAME MENU)",
        safe_to_auto_dismiss=True,
        notes="点击顶部继续比赛(RESUME)恢复对局。",
    ),
    CommonPopupKind.STAR_UP_OR_UNLOCK_CAR: PopupSpec(
        kind=CommonPopupKind.STAR_UP_OR_UNLOCK_CAR,
        priority=60,
        category=PopupCategory.INTERRUPTION,
        default_action=PopupActionKind.CLICK_TARGET,
        zh_label="车辆升星/解锁拦截页",
        safe_to_auto_dismiss=True,
        notes="选车底线拦截：不触发升星/解锁，点返回或下一步关闭。",
    ),
    CommonPopupKind.GAUNTLET_WELCOME_GUIDE: PopupSpec(
        kind=CommonPopupKind.GAUNTLET_WELCOME_GUIDE,
        priority=65,
        category=PopupCategory.PROMO_GUIDE,
        default_action=PopupActionKind.CLICK_CLOSE_X,
        zh_label="擂台首次进入引导弹窗",
        safe_to_auto_dismiss=True,
        notes="关闭首次进入擂台的欢迎/规则介绍遮罩。",
    ),
    CommonPopupKind.CHECK_IT_LATER_UNLOCK: PopupSpec(
        kind=CommonPopupKind.CHECK_IT_LATER_UNLOCK,
        priority=70,
        category=PopupCategory.PROMO_GUIDE,
        default_action=PopupActionKind.CLICK_TARGET,
        zh_label="新赛事解锁/赛季通行证推广弹窗",
        safe_to_auto_dismiss=True,
        notes="仅点“稍后查看 / CHECK IT LATER”，绝不点立即前往或购买。",
    ),
    CommonPopupKind.EVENT_ENDED_CONVERT: PopupSpec(
        kind=CommonPopupKind.EVENT_ENDED_CONVERT,
        priority=75,
        category=PopupCategory.REWARD_SETTLEMENT,
        default_action=PopupActionKind.CLICK_TARGET,
        zh_label="活动结束道具转化领取弹窗",
        safe_to_auto_dismiss=True,
        notes="点击底部免费领取(CLAIM/领取)转化奖励。",
    ),
    CommonPopupKind.WELCOME_CLUB: PopupSpec(
        kind=CommonPopupKind.WELCOME_CLUB,
        priority=80,
        category=PopupCategory.PROMO_GUIDE,
        default_action=PopupActionKind.CLICK_TARGET,
        zh_label="加入俱乐部欢迎弹窗",
        safe_to_auto_dismiss=True,
        notes="点击右下 OK/确定 关闭。",
    ),
    CommonPopupKind.CLUB_MILESTONE: PopupSpec(
        kind=CommonPopupKind.CLUB_MILESTONE,
        priority=85,
        category=PopupCategory.PROMO_GUIDE,
        default_action=PopupActionKind.CLICK_TARGET,
        zh_label="俱乐部里程碑弹窗",
        safe_to_auto_dismiss=True,
        notes="点击左侧“稍后领取 / CLAIM LATER”避免跳离当前流程。",
    ),
    CommonPopupKind.PRIME_PASS_OVER: PopupSpec(
        kind=CommonPopupKind.PRIME_PASS_OVER,
        priority=90,
        category=PopupCategory.REWARD_SETTLEMENT,
        default_action=PopupActionKind.CLICK_TARGET,
        zh_label="通行证赛季结束结算弹窗",
        safe_to_auto_dismiss=True,
        notes="确认按钮无金额/购买词后点击 OK/领取。",
    ),
    CommonPopupKind.PRIME_BOX_UNLOCKED: PopupSpec(
        kind=CommonPopupKind.PRIME_BOX_UNLOCKED,
        priority=95,
        category=PopupCategory.REWARD_SETTLEMENT,
        default_action=PopupActionKind.CLICK_TARGET,
        zh_label="无关闭符通行证礼盒解锁弹窗",
        safe_to_auto_dismiss=True,
        notes="排除 TIER 升级购买页后点击免费领取。",
    ),
    CommonPopupKind.GAMEPLAY_MECHANIC_TIP: PopupSpec(
        kind=CommonPopupKind.GAMEPLAY_MECHANIC_TIP,
        priority=100,
        category=PopupCategory.PROMO_GUIDE,
        default_action=PopupActionKind.CHECK_AND_CONFIRM,
        zh_label="玩法/模式说明弹窗(含不再提示)",
        safe_to_auto_dismiss=True,
        notes="先勾选“不再提示 / NEVER SHOW AGAIN”，再点确认/知道了。",
    ),
    CommonPopupKind.SEASON_UPDATE_CAROUSEL: PopupSpec(
        kind=CommonPopupKind.SEASON_UPDATE_CAROUSEL,
        priority=105,
        category=PopupCategory.PROMO_GUIDE,
        default_action=PopupActionKind.SWIPE_TO_END_AND_CONFIRM,
        zh_label="版本/赛季更新轮播弹窗",
        safe_to_auto_dismiss=True,
        notes="有界左滑直至末页绿色确定按钮亮起后点击关闭。",
    ),
    CommonPopupKind.YELLOW_PROMO_POPUP: PopupSpec(
        kind=CommonPopupKind.YELLOW_PROMO_POPUP,
        priority=110,
        category=PopupCategory.PROMO_GUIDE,
        default_action=PopupActionKind.CLICK_CLOSE_X,
        zh_label="每日超能礼包/黄色促销弹窗",
        safe_to_auto_dismiss=True,
        notes="点击右上角红叉关闭。",
    ),
    CommonPopupKind.ALL_REWARDS_COMPLETED: PopupSpec(
        kind=CommonPopupKind.ALL_REWARDS_COMPLETED,
        priority=115,
        category=PopupCategory.PROMO_GUIDE,
        default_action=PopupActionKind.CHECK_AND_CONFIRM,
        zh_label="全部奖励已完成提示弹窗",
        safe_to_auto_dismiss=True,
        notes="勾选不再提示后点击确认或关闭。",
    ),
    CommonPopupKind.PACK_PREVIEW_MODAL: PopupSpec(
        kind=CommonPopupKind.PACK_PREVIEW_MODAL,
        priority=120,
        category=PopupCategory.PROMO_GUIDE,
        default_action=PopupActionKind.CLICK_CLOSE_X,
        zh_label="卡包内容预览弹窗",
        safe_to_auto_dismiss=True,
        notes="点击关闭叉返回。",
    ),
    CommonPopupKind.GENERIC_MODAL_CLOSE_X: PopupSpec(
        kind=CommonPopupKind.GENERIC_MODAL_CLOSE_X,
        priority=130,
        category=PopupCategory.PROMO_GUIDE,
        default_action=PopupActionKind.CLICK_CLOSE_X,
        zh_label="通用暗底弹窗关闭叉",
        safe_to_auto_dismiss=True,
        notes="仅在已排除顶号、服务器错误、消费弹窗后触发。",
    ),
    CommonPopupKind.SETTLEMENT_CONTINUE: PopupSpec(
        kind=CommonPopupKind.SETTLEMENT_CONTINUE,
        priority=140,
        category=PopupCategory.REWARD_SETTLEMENT,
        default_action=PopupActionKind.CLICK_TARGET,
        zh_label="通用结算/点击任意位置继续页",
        safe_to_auto_dismiss=True,
        notes="仅在调用方显式开启 allow_settlement=True 且通过消费黑名单校验时触发。",
    ),
}

POPUP_PRIORITY_ORDER: tuple[CommonPopupKind, ...] = tuple(
    spec.kind for spec in sorted(POPUP_CATALOG.values(), key=lambda s: s.priority)
)

# Canonical 1280x720 coordinates for known popup controls
POPUP_COORDS_720P: dict[str, tuple[int, int]] = {
    "back_top_left": (38, 30),
    "disconnected_next": (1060, 651),
    "pause_resume": (1098, 224),
    "fast_forward_close_x": (1041, 185),
    "syndicate_hazard_close_x": (1035, 200),
    "gauntlet_welcome_close_x": (1184, 129),
    "check_it_later_a": (323, 523),
    "check_it_later_b": (758, 645),
    "event_ended_claim": (640, 647),
    "welcome_club_ok": (1115, 629),
    "club_milestone_later": (453, 597),
    "prime_pass_over_ok": (639, 545),
    "prime_box_claim": (640, 614),
    "mechanic_checkbox": (108, 645),
    "mechanic_confirm": (1156, 645),
    "carousel_confirm": (1062, 524),
    "carousel_swipe_from": (1075, 360),
    "carousel_swipe_to": (154, 360),
    "yellow_promo_close_x": (1079, 117),
    "settlement_next": (1142, 682),
    "settlement_tap_center": (640, 653),
    "refill_ticket_left": (462, 503),
    "refill_ticket_right": (818, 503),
    "refill_close_x": (1159, 182),
    "star_up_next": (1055, 653),
}


@dataclass(frozen=True, slots=True)
class PopupDetection:
    """Single-frame classification result for a detected common popup."""

    kind: CommonPopupKind
    category: PopupCategory
    action: PopupActionKind
    reason: str
    confidence: float = 1.0
    target: tuple[int, int] | None = None
    checkbox_target: tuple[int, int] | None = None
    currency_verdict: CurrencyVerdict | None = None
    observed_text: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "category": self.category.value,
            "action": self.action.value,
            "reason": self.reason,
            "confidence": round(float(self.confidence), 3),
            "target": list(self.target) if self.target else None,
            "checkbox_target": list(self.checkbox_target) if self.checkbox_target else None,
            "currency_verdict": self.currency_verdict.to_dict() if self.currency_verdict else None,
            "observed_text": list(self.observed_text),
            "metadata": dict(self.metadata),
        }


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


def _box_center(box: Any) -> tuple[float, float] | None:
    if isinstance(box, (list, tuple)) and len(box) == 4:
        x, y, w, h = map(float, box)
        return x + w / 2.0, y + h / 2.0
    return None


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
    if len(points) == 1 and 995 <= points[0][0] <= 1195 and 140 <= points[0][1] <= 235:
        return points[0]
    return None


def _refill_proof(frame, words):
    headers = []
    for word in words:
        text = _norm_text(word.get("text", "")).replace(" ", "")
        if re.search(r"确认|确定|取消|是否|购买|支付|充值|点券|消耗|花费|使用蓝币|价格|元|￥|¥|\$|€|£|"
                     r"CONFIRM|CANCEL|BUY|PAY|SPEND|PURCHASE|VOUCHER|CNY|USD", text):
            return None
        if text in _REFILL_HEADERS and _in_roi(word, REFILL_MODAL_ROIS_720P["header"]):
            if word.get("confidence", 0) < .90:
                return None
            headers.append(text)
    point = _refill_cross(frame) if len(headers) == 1 else None
    return (headers[0], point) if point else None


def close_verified_refill(context, frame, words, *, capture_fn, ocr_fn, sleep):
    """Only dismiss a verified refill selector. No refill, ad, cancel or purchase input."""
    proof = _refill_proof(frame, words)
    if not proof or stopping(context):
        return "refill_unverified"
    sleep(.2)
    if stopping(context):
        return "tasker_stopping"
    second = capture_fn(context)
    if stopping(context):
        return "tasker_stopping"
    read = ocr_fn(context, second, (0, 0, 1280, 720))
    det = classify_common_popup(read, frame=second, allow_settlement=True)
    if (stopping(context) or not det or det.kind != CommonPopupKind.REFILL_MODAL
            or _refill_proof(second, read) != proof):
        return "refill_changed"
    fresh = capture_fn(context)
    x, y = proof[1]
    if (stopping(context) or _refill_cross(fresh) != (x, y)
            or cv2.absdiff(fresh[115:590, 200:1210], second[115:590, 200:1210]).mean() > 2
            or cv2.absdiff(fresh[y-30:y+30, x-30:x+30], second[y-30:y+30, x-30:x+30]).mean() > 1):
        return "refill_changed"
    if stopping(context) or not click(context, x, y):
        return "refill_close_failed"
    sleep(.8)
    if stopping(context):
        return "tasker_stopping"
    after = capture_fn(context)
    if stopping(context) or _refill_cross(after) or mp_navigation_blocked(after):
        return "refill_close_unconfirmed"
    observed = ocr_fn(context, after, (0, 0, 1280, 720))
    if stopping(context) or classify_common_popup(observed, frame=after, allow_settlement=True):
        return "refill_close_unconfirmed"
    return None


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
        elif (re.search(r"购买|支付|充值|点券|蓝币|确认|取消|消耗|花费|确定|元|￥|¥|\$|€|£|BUY|PAY|SPEND|CANCEL|PURCHASE|USD|CNY", text)
              or (_in_roi(word, (154, 72, 972, 576))
                  and not (text in ("X", "×") and _in_roi(word, (1053, 92, 55, 53))))):
            return False
    return seen == required.keys()


def close_verified_daily_ad(context, frame, *, capture_fn, ocr_fn, sleep):
    """Recognition only. Never invoke the pipeline action or use the offer button."""
    def cross(image):
        if stopping(context) or not _daily_ad_layout(image):
            return None
        result = context.run_recognition("通用弹窗_关闭广告", image)
        best = getattr(result, "best_result", None)
        box = getattr(best, "box", None)
        if (not getattr(result, "hit", False) or getattr(best, "score", 0) < .93
                or not box or tuple(box[2:]) != (39, 39)):
            return None
        x, y = int(box[0]) + 19, int(box[1]) + 19
        return (x, y) if abs(x - 1080) <= 2 and abs(y - 118) <= 2 else None

    if not callable(getattr(context, "run_recognition", None)):
        return "daily_ad_no_recognition"
    target = cross(frame)
    if not target or stopping(context):
        return "daily_ad_no_cross"
    sleep(.2)
    if stopping(context):
        return "tasker_stopping"
    second = capture_fn(context)
    if stopping(context) or cross(second) != target or stopping(context):
        return "daily_ad_changed"
    words = ocr_fn(context, second, (0, 0, 1280, 720))
    current = classify_common_popup(words, frame=second, allow_settlement=True)
    if stopping(context) or not current or current.reason != DAILY_AD_CHECK:
        return "daily_ad_changed"
    fresh = capture_fn(context)
    if (stopping(context) or not _daily_ad_layout(fresh)
            or cv2.absdiff(fresh[72:648, 154:1126], second[72:648, 154:1126]).mean() > 1
            or cv2.absdiff(fresh[99:138, 1061:1100], second[99:138, 1061:1100]).mean() > 1
            or cross(fresh) != target or stopping(context)):
        return "daily_ad_changed"
    if not click(context, *target):
        return "daily_ad_close_failed"
    sleep(.8)
    if stopping(context):
        return "tasker_stopping"
    return "daily_ad_still_visible" if _daily_ad_layout(capture_fn(context)) else None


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
    if re.search(r"[$¥￥€£]|\d(?:元|円|USD|CNY)", body):
        return None
    rgb = _normalize_frame_720p_rgb(frame, bgr=bgr)
    for x in (255, 775):
        red, green, blue = rgb[531:586, x:x + 243].transpose(2, 0, 1)
        if np.mean((red > 180) & (green > 120) & (blue < 105)) < 0.70:
            return None
    return close


def close_verified_pass_unlock(context, frame, det, *, capture_fn, ocr_fn, sleep):
    """Check all four native templates twice via recognition only. Return failure or None."""
    recognize = getattr(context, "run_recognition", None)
    if not callable(recognize) or det.reason != PASS_UNLOCK_CHECK or not det.target:
        return "pass_proof_missing"

    def proven(image):
        if stopping(context):
            return False
        # The pipeline node is an AND of level prefix, unlocked suffix, free
        # claim label and X. Do not run its action or its next nodes.
        try:
            return bool(getattr(recognize("多人结算_通行证升级关闭", image), "hit", False))
        except Exception:
            return False

    if not proven(frame) or stopping(context):
        return "pass_templates_missing"
    sleep(0.18)
    if stopping(context):
        return "tasker_stopping"
    fresh = capture_fn(context)
    if stopping(context):
        return "tasker_stopping"
    words = ocr_fn(context, fresh, (0, 0, 1280, 720))
    current = classify_common_popup(words, frame=fresh, allow_settlement=True)
    if (not current or current.reason != PASS_UNLOCK_CHECK or not current.target
            or any(abs(a - b) > 3 for a, b in zip(current.target, det.target)) or not proven(fresh)):
        return "pass_screen_changed"
    if stopping(context) or not click(context, *current.target):
        return "pass_close_failed"
    sleep(0.8)
    if stopping(context):
        return "tasker_stopping"
    after = capture_fn(context)
    if find_modal_pink_close_x(after) == current.target or proven(after):
        return "pass_close_unconfirmed"
    return None


def classify_common_popup(
    ocr_words: list[dict[str, Any]],
    *,
    frame: np.ndarray | None = None,
    bgr: bool = True,
    min_confidence: float = 0.55,
    inspect_loading_overlay: bool = False,
    allow_generic_close_x: bool = True,
    allow_settlement: bool = False,
    allow_free_refill: bool = False,
    allow_watch_ad: bool = False,
    dynamic_reward_picker: Callable[[list[dict[str, Any]]], int | None] | None = None,
) -> PopupDetection | None:
    """Classify the highest-priority popup visible in ``ocr_words`` and/or ``frame``.

    Pure function: never clicks or mutates external state.
    """
    raw_words = [row for row in ocr_words if isinstance(row, dict)]
    reliable = [
        row for row in raw_words
        if str(row.get("text", "")).strip()
        and float(row.get("confidence", 1.0)) >= min_confidence
    ]
    observed_tuple = tuple(str(row["text"]).strip() for row in reliable)
    merged = _norm_text(" ".join(observed_tuple))

    hud_alive = bool(frame is not None and is_race_hud_alive(frame, bgr=bgr).alive)
    close_x_pt = (
        None
        if hud_alive
        else (find_modal_pink_close_x(frame, bgr=bgr) if frame is not None else None)
    )

    # 1. CONCURRENT_LOGIN (highest priority; reuses MA9's account_conflict_from_ocr)
    conflict = account_conflict_from_ocr(reliable)
    if conflict.get("detected") or _is_concurrent_login_text(merged):
        return PopupDetection(
            kind=CommonPopupKind.CONCURRENT_LOGIN,
            category=PopupCategory.SYSTEM_CRITICAL,
            action=PopupActionKind.HANDOFF_CALLER,
            reason="concurrent_login_detected",
            target=close_x_pt or (1090, 244),
            observed_text=observed_tuple,
            metadata={"account_conflict": conflict},
        )

    # Never classify/click non-critical popups during active race or pre-race matchmaking/flyover
    if hud_alive or (not inspect_loading_overlay and mp_navigation_blocked(frame, reliable, bgr=bgr)):
        return None

    # 2. FORBIDDEN_PURCHASE (always evaluated before any confirm / generic close-X)
    title_txt = _join_roi_text(reliable, PURCHASE_MODAL_ROIS_720P["title"])
    body_txt = _join_roi_text(reliable, PURCHASE_MODAL_ROIS_720P["body"])
    left_txt = _join_roi_text(reliable, PURCHASE_MODAL_ROIS_720P["left_btn"])
    right_txt = _join_roi_text(reliable, PURCHASE_MODAL_ROIS_720P["right_btn"])
    # Fallback when unit-test / flat OCR supplies words without strict ROI geometry
    if not (title_txt or body_txt or left_txt or right_txt) and merged:
        has_modal_words = any(
            k in merged
            for k in (
                "PURCHASE", "VOUCHER", "BLUE COIN", "USING BLUE", "SPEND", "SKIP FOR",
                "购买", "点券", "蓝币", "消耗", "确认购买",
            )
        )
        if has_modal_words and any(k in merged for k in ("CANCEL", "取消", "CLOSE", "关闭")):
            body_txt = merged
            left_txt = "CANCEL" if "CANCEL" in merged else "取消"

    vis_spend = is_forbidden_purchase_visual(frame, bgr=bgr) if frame is not None else False
    if (bgr and not vis_spend and "每日超能礼包" in merged and _daily_ad_layout(frame)
            and _daily_ad_text(raw_words)):
        return PopupDetection(
            kind=CommonPopupKind.FORBIDDEN_PURCHASE, category=PopupCategory.CURRENCY_SAFETY,
            action=PopupActionKind.ABORT_SAFE, reason=DAILY_AD_CHECK, observed_text=observed_tuple,
        )
    top_bar_dimmed = is_modal_top_bar_dimmed(frame, bgr=bgr) if frame is not None else True
    # Post-race settlement screens (e.g. "比赛奖励 / 你的用时 / 总金币 / 错失机会") have no lobby top
    # bar and contain a pink "?" XP-info icon at top-right (1205, 103) — never treat that "?" as a
    # modal close-X and never misclassify numeric ratings as purchase prices.
    is_race_settlement = any(
        k in merged
        for k in ("比赛奖励", "你的用时", "总金币", "错失机会", "RACE REWARDS", "YOUR TIME", "MISS OUT")
    ) and not any(
        k in merged
        for k in ("购买", "确认购买", "消耗蓝币", "点券", "CONFIRM PURCHASE", "PURCHASE", "SPEND")
    )
    # Normal bright-top-bar screens (lobby / intro / car list) with no modal overlay and no spend
    # keywords must not trigger visual-only blue-token or bare-number false positives (e.g. from a
    # blue Season Pass toast or blue 3D garage reflection overlapping right_btn ROI).
    has_spend_action_kw = any(
        k in merged
        for k in (
            "PURCHASE", "VOUCHER", "BLUE COIN", "USING BLUE", "SPEND", "SKIP FOR",
            "购买", "点券", "消耗", "确认购买", "礼包", "购买通行证", "购买赛季通行证", "立即购买",
        )
    )
    is_free_reward_showcase = any(
        k in merged
        for k in (
            "恭喜",
            "获得了这些奖励",
            "名人堂",
            "狂野之星",
            "里程碑奖励",
            "段位奖励",
            "赛季完赛奖励",
            "保持该联赛级别",
            "CONGRATULATIONS",
            "HALL OF FAME",
            "SEASON FINISH REWARDS",
        )
    ) and not has_spend_action_kw and not any(
        k in merged for k in ("CANCEL", "取消", "是否消耗", "CONFIRM PURCHASE")
    )
    compact = merged.replace(" ", "")
    if allow_settlement and "级别" in compact and "现已解锁" in compact:
        # A free reward name is sometimes "蓝币". Only exclude that exact
        # isolated label inside the left reward artwork, never the button area.
        pass_text = "".join(_norm_text(str(w["text"])).replace(" ", "") for w in reliable
                            if not (_norm_text(str(w["text"])) == "蓝币"
                                    and _in_roi(w, (140, 210, 470, 55))))
        target = None if vis_spend else _pass_unlock_target(frame, pass_text, close_x_pt, bgr=bgr)
        return PopupDetection(
            kind=CommonPopupKind.FORBIDDEN_PURCHASE, category=PopupCategory.CURRENCY_SAFETY,
            action=PopupActionKind.ABORT_SAFE, target=target,
            reason=PASS_UNLOCK_CHECK if target else "unverified_season_pass",
            observed_text=observed_tuple,
        )
    dynamic = any(k in compact for k in ("动态奖励", "从这组奖励中选一个", "DYNAMICREWARD"))
    # Free card artwork can contain "x2$" and isolated currency glyphs. An
    # overlay with an actual offer or a price always takes precedence.
    reward_context = dynamic or is_free_reward_showcase or is_race_settlement
    spend_overlay = (
        has_spend_action_kw or vis_spend
        or any(k in compact for k in ("购买", "消耗", "支付", "充值", "点券", "补油", "补票",
                                      "加油", "补充门票", "补充油量", "取消", "CANCEL", "BUY", "REFILL",
                                      "PURCHASE", "SPEND", "PAYNOW", "VOUCHER"))
        or any(re.search(r"[$¥￥€£]\s*\d|\d\s*(?:元|円|USD|CNY|[$¥￥€£])",
                         re.sub(r"[xX×]\s*\d+\$", "", text)) for text in observed_tuple)
    )
    if reward_context and spend_overlay:
        return PopupDetection(
            kind=CommonPopupKind.FORBIDDEN_PURCHASE, category=PopupCategory.CURRENCY_SAFETY,
            action=PopupActionKind.ABORT_SAFE, reason="reward_spend_overlay", observed_text=observed_tuple,
        )
    is_non_closeable_settlement = (
        dynamic or is_race_settlement
        or is_free_reward_showcase
        or any(k in merged for k in ("动态奖励", "从这组奖励中选一个", "你已降级", "你已升级", "DEMOTED", "PROMOTED"))
    )
    if is_non_closeable_settlement:
        close_x_pt = None
    has_explicit_spend_kw = has_spend_action_kw or ("蓝币" in merged and not (is_free_reward_showcase or dynamic))
    non_modal_normal_screen = (
        frame is not None
        and not top_bar_dimmed
        and not vis_spend
        and not has_explicit_spend_kw
    )
    if (not is_non_closeable_settlement) and (not non_modal_normal_screen) and (
        vis_spend or title_txt or body_txt or left_txt or right_txt
    ):
        # Exclude refill modals (handled separately below)
        header_u = _norm_text(title_txt or _join_roi_text(reliable, REFILL_MODAL_ROIS_720P["header"]))
        is_refill_header = any(
            k in header_u
            for k in ("REFILL", "FAST FORWARD", "补充门票", "补充油量", "加满油", "加速加油", "立即加油")
        )
        if not is_refill_header:
            has_modal_or_price_cue = bool(
                vis_spend
                or close_x_pt is not None
                or has_explicit_spend_kw
                or any(k in _norm_text(left_txt) for k in ("CANCEL", "NO", "CLOSE", "取消", "关闭"))
                or bool(re.search(r"\d+", right_txt))
            )
            verdict = evaluate_purchase_popup(
                title_txt,
                body_txt,
                left_txt,
                right_txt,
                visual_hit=vis_spend,
                frame=frame if (has_modal_or_price_cue and (vis_spend or top_bar_dimmed)) else None,
                bgr=bgr,
            )
            if not verdict.allowed:
                if verdict.action == "click_cancel" and verdict.safe_dismiss_target is not None:
                    cancel_pt = (
                        _find_word_center(
                            reliable,
                            ("CANCEL", "NO", "CLOSE", "取消", "关闭"),
                            roi=PURCHASE_MODAL_ROIS_720P["left_btn"],
                        )
                        or verdict.safe_dismiss_target
                    )
                    return PopupDetection(
                        kind=CommonPopupKind.FORBIDDEN_PURCHASE,
                        category=PopupCategory.CURRENCY_SAFETY,
                        action=PopupActionKind.CLICK_TARGET,
                        reason=verdict.reason,
                        target=cancel_pt,
                        currency_verdict=verdict,
                        observed_text=observed_tuple,
                    )
                if close_x_pt is not None:
                    return PopupDetection(
                        kind=CommonPopupKind.FORBIDDEN_PURCHASE,
                        category=PopupCategory.CURRENCY_SAFETY,
                        action=PopupActionKind.CLICK_CLOSE_X,
                        reason="forbidden_purchase_close_x",
                        target=close_x_pt,
                        currency_verdict=verdict,
                        observed_text=observed_tuple,
                    )
                return PopupDetection(
                    kind=CommonPopupKind.FORBIDDEN_PURCHASE,
                    category=PopupCategory.CURRENCY_SAFETY,
                    action=PopupActionKind.ABORT_SAFE,
                    reason="forbidden_purchase_no_safe_dismiss",
                    currency_verdict=verdict,
                    observed_text=observed_tuple,
                )

    # 3. REFILL_MODAL (Fast Forward / Refill Tickets / Refill Fuel)
    if any(
        k in merged
        for k in ("FAST FORWARD", "REFILL TICKET", "REFILL FUEL", "补充门票", "补充油量", "加速加油", "立即加油", "加满油")
    ):
        r_left = _join_roi_text(reliable, REFILL_MODAL_ROIS_720P["ticket_left_btn"])
        r_right = _join_roi_text(reliable, REFILL_MODAL_ROIS_720P["ticket_right_btn"])
        verdict = evaluate_refill_modal(
            r_left,
            r_right,
            allow_free=allow_free_refill,
            allow_watch_ad=allow_watch_ad,
            frame=frame,
            left_btn_roi=REFILL_MODAL_ROIS_720P["ticket_left_btn"],
            right_btn_roi=REFILL_MODAL_ROIS_720P["ticket_right_btn"],
            bgr=bgr,
        )
        if verdict.allowed and verdict.action == "free_full":
            return PopupDetection(
                kind=CommonPopupKind.REFILL_MODAL,
                category=PopupCategory.CURRENCY_SAFETY,
                action=PopupActionKind.CLICK_TARGET,
                reason=verdict.reason,
                target=POPUP_COORDS_720P["refill_ticket_left"],
                currency_verdict=verdict,
                observed_text=observed_tuple,
            )
        if verdict.allowed and verdict.action in ("free_one", "watch_ad"):
            return PopupDetection(
                kind=CommonPopupKind.REFILL_MODAL,
                category=PopupCategory.CURRENCY_SAFETY,
                action=PopupActionKind.CLICK_TARGET,
                reason=verdict.reason,
                target=POPUP_COORDS_720P["refill_ticket_right"],
                currency_verdict=verdict,
                observed_text=observed_tuple,
            )
        proof = _refill_proof(frame, raw_words) if bgr else None
        return PopupDetection(
            kind=CommonPopupKind.REFILL_MODAL,
            category=PopupCategory.CURRENCY_SAFETY,
            action=PopupActionKind.CLICK_CLOSE_X,
            reason=verdict.reason,
            target=proof[1] if proof else None,
            currency_verdict=verdict,
            observed_text=observed_tuple,
        )

    # A shifted offer can put its price or spend action outside the standard
    # purchase ROIs. Never let a claim, retry or generic close inherit that tap.
    if spend_overlay or has_explicit_spend_kw:
        return PopupDetection(
            kind=CommonPopupKind.FORBIDDEN_PURCHASE, category=PopupCategory.CURRENCY_SAFETY,
            action=PopupActionKind.ABORT_SAFE, reason="unresolved_spend_overlay",
            observed_text=observed_tuple,
        )

    # 4. SYNDICATE_HAZARD_FULL (never spend blue tokens to clear hazard)
    if (frame is not None and is_syndicate_hazard_full_visual(frame, bgr=bgr)) or (
        ("危险度" in merged and ("15/15" in merged or "已满" in merged))
        or ("HAZARD" in merged and ("FULL" in merged or "15/15" in merged or "EMPTY ALL" in merged))
    ):
        return PopupDetection(
            kind=CommonPopupKind.SYNDICATE_HAZARD_FULL,
            category=PopupCategory.CURRENCY_SAFETY,
            action=PopupActionKind.CLICK_CLOSE_X,
            reason="syndicate_hazard_full_avoid_blue_token",
            target=close_x_pt or POPUP_COORDS_720P["syndicate_hazard_close_x"],
            observed_text=observed_tuple,
        )

    # 5. CONNECTION_ERROR / SERVER_ERROR
    if (
        ("CONNECTION" in merged and ("ERROR" in merged or "RETRY" in merged or "SERVER" in merged))
        or "网络连接" in merged
        or "连接错误" in merged
        or "连接失败" in merged
        or "重新连接" in merged
    ):
        return PopupDetection(
            kind=CommonPopupKind.CONNECTION_ERROR,
            category=PopupCategory.SYSTEM_CRITICAL,
            action=PopupActionKind.HANDOFF_CALLER,
            reason="connection_error_popup",
            target=_find_word_center(reliable, ("RETRY", "重试", "确定")) or close_x_pt,
            observed_text=observed_tuple,
        )

    if (
        ("SERVER" in merged and ("ERROR" in merged or "EXECUTE" in merged))
        or "服务器错误" in merged
        or "无法在服务器上执行" in merged
        or "未能找到对手" in merged
        or "NO OPPONENTS WERE FOUND" in merged
    ):
        return PopupDetection(
            kind=CommonPopupKind.SERVER_ERROR,
            category=PopupCategory.SYSTEM_CRITICAL,
            action=PopupActionKind.HANDOFF_CALLER,
            reason="server_or_match_error_popup",
            target=close_x_pt or _find_word_center(reliable, ("X", "×", "确定", "重试", "RETRY", "OK")) or (1091, 241),
            observed_text=observed_tuple,
        )

    # 6. DISCONNECTED_RESULT
    if "DISCONNECT" in merged or "CONNECTION LOST" in merged or "已断开连接" in merged or "连接已断开" in merged:
        return PopupDetection(
            kind=CommonPopupKind.DISCONNECTED_RESULT,
            category=PopupCategory.INTERRUPTION,
            action=PopupActionKind.CLICK_TARGET,
            reason="disconnected_result_screen",
            target=_find_word_center(reliable, ("NEXT", "CONTINUE", "继续", "下一步"))
            or POPUP_COORDS_720P["disconnected_next"],
            observed_text=observed_tuple,
        )

    # 7. IN_RACE_PAUSE_MENU
    pause_vis = is_in_race_pause_menu_visual(frame, bgr=bgr) if frame is not None else False
    has_resume = (
        "RESUME" in merged
        or "继续比赛" in merged
        or "恢复游戏" in merged
        or "返回游戏" in merged
    )
    has_pause_sibling = any(
        k in merged
        for k in (
            "QUIT", "CAMERA", "CONTROLS", "SOUND",
            "游戏菜单", "退出比赛", "视角", "镜头", "操控", "操作", "声音",
        )
    )
    if (has_resume and has_pause_sibling) or (pause_vis and has_resume):
        return PopupDetection(
            kind=CommonPopupKind.IN_RACE_PAUSE_MENU,
            category=PopupCategory.INTERRUPTION,
            action=PopupActionKind.CLICK_TARGET,
            reason="in_race_pause_menu_detected",
            target=_find_word_center(reliable, ("RESUME", "返回游戏", "继续比赛", "恢复游戏"))
            or POPUP_COORDS_720P["pause_resume"],
            observed_text=observed_tuple,
        )

    # 8. STAR_UP_OR_UNLOCK_CAR (guard against unintended blueprint/unlock screen)
    if (
        ("STAR UP" in merged or "UNLOCK CAR" in merged or "升星" in merged or "解锁车辆" in merged)
        and ("蓝图" in merged or "BLUEPRINT" in merged or "NEXT" in merged or "升级" in merged or "车库" in merged)
    ):
        return PopupDetection(
            kind=CommonPopupKind.STAR_UP_OR_UNLOCK_CAR,
            category=PopupCategory.INTERRUPTION,
            action=PopupActionKind.CLICK_TARGET,
            reason="car_star_up_or_unlock_guard",
            target=close_x_pt or POPUP_COORDS_720P["back_top_left"],
            observed_text=observed_tuple,
        )

    # 9. GAUNTLET_WELCOME_GUIDE
    if (
        ("WELCOME" in merged and "GAUNTLET" in merged)
        or ("欢迎来到" in merged and ("擂台" in merged or "对决" in merged))
    ):
        return PopupDetection(
            kind=CommonPopupKind.GAUNTLET_WELCOME_GUIDE,
            category=PopupCategory.PROMO_GUIDE,
            action=PopupActionKind.CLICK_CLOSE_X,
            reason="gauntlet_welcome_guide_popup",
            target=close_x_pt or POPUP_COORDS_720P["gauntlet_welcome_close_x"],
            observed_text=observed_tuple,
        )

    # 10. CHECK_IT_LATER_UNLOCK
    if "CHECK IT LATER" in merged or "稍后查看" in merged or "以后再看" in merged:
        later_pt = _find_word_center(reliable, ("CHECK IT LATER", "LATER", "稍后查看", "以后再看"))
        if later_pt is None:
            later_pt = POPUP_COORDS_720P["check_it_later_a"]
        return PopupDetection(
            kind=CommonPopupKind.CHECK_IT_LATER_UNLOCK,
            category=PopupCategory.PROMO_GUIDE,
            action=PopupActionKind.CLICK_TARGET,
            reason="check_it_later_promo_or_unlock",
            target=later_pt,
            observed_text=observed_tuple,
        )

    # 11. EVENT_ENDED_CONVERT
    if (
        ("EVENT" in merged and ("ENDED" in merged or "CONVERTED" in merged))
        or ("活动" in merged and ("已结束" in merged or "转化" in merged))
    ) and ("CLAIM" in merged or "领取" in merged):
        return PopupDetection(
            kind=CommonPopupKind.EVENT_ENDED_CONVERT,
            category=PopupCategory.REWARD_SETTLEMENT,
            action=PopupActionKind.CLICK_TARGET,
            reason="event_ended_reward_convert",
            target=_find_word_center(reliable, ("CLAIM", "领取")) or POPUP_COORDS_720P["event_ended_claim"],
            observed_text=observed_tuple,
        )

    # 12. WELCOME_CLUB
    if (
        ("WELCOME" in merged and "CLUB" in merged)
        or ("欢迎加入" in merged and "俱乐部" in merged)
    ):
        return PopupDetection(
            kind=CommonPopupKind.WELCOME_CLUB,
            category=PopupCategory.PROMO_GUIDE,
            action=PopupActionKind.CLICK_TARGET,
            reason="welcome_to_club_popup",
            target=_find_word_center(reliable, ("OK", "确定", "知道了")) or POPUP_COORDS_720P["welcome_club_ok"],
            observed_text=observed_tuple,
        )

    # 13. CLUB_MILESTONE
    if (
        ("CLUB" in merged and "MILESTONE" in merged)
        or ("俱乐部" in merged and "里程碑" in merged)
        or "CLAIM LATER" in merged
        or "稍后领取" in merged
    ):
        return PopupDetection(
            kind=CommonPopupKind.CLUB_MILESTONE,
            category=PopupCategory.PROMO_GUIDE,
            action=PopupActionKind.CLICK_TARGET,
            reason="club_milestone_claim_later",
            target=_find_word_center(reliable, ("CLAIM LATER", "LATER", "稍后领取"))
            or POPUP_COORDS_720P["club_milestone_later"],
            observed_text=observed_tuple,
        )

    # 14. PRIME_PASS_OVER
    if ("IS OVER" in merged or ("通行证" in merged and "已结束" in merged)) and (
        "OK" in merged or "CLAIM" in merged or "确定" in merged or "领取" in merged
    ):
        if is_safe_settlement_button(merged):
            return PopupDetection(
                kind=CommonPopupKind.PRIME_PASS_OVER,
                category=PopupCategory.REWARD_SETTLEMENT,
                action=PopupActionKind.CLICK_TARGET,
                reason="prime_pass_over_popup",
                target=_find_word_center(reliable, ("OK", "CLAIM", "确定", "领取"))
                or POPUP_COORDS_720P["prime_pass_over_ok"],
                observed_text=observed_tuple,
            )

    # 15. PRIME_BOX_UNLOCKED (exclude TIER purchase page)
    if (
        ("PRIME BOX" in merged or "至尊礼盒" in merged)
        and "TIER" not in merged
        and "等级" not in merged
        and ("CLAIM" in merged or "领取" in merged)
        and close_x_pt is None
    ):
        return PopupDetection(
            kind=CommonPopupKind.PRIME_BOX_UNLOCKED,
            category=PopupCategory.REWARD_SETTLEMENT,
            action=PopupActionKind.CLICK_TARGET,
            reason="prime_box_unlocked_claim",
            target=_find_word_center(reliable, ("CLAIM", "领取")) or POPUP_COORDS_720P["prime_box_claim"],
            observed_text=observed_tuple,
        )

    # 16. ALL_REWARDS_COMPLETED
    if (
        ("ALL REWARDS" in merged and ("COMPLETED" in merged or "CLAIMED" in merged))
        or ("全部奖励" in merged and ("已完成" in merged or "已领取" in merged))
    ):
        cb_pt = _find_word_center(reliable, ("NEVER", "不再提示", "不再显示"))
        return PopupDetection(
            kind=CommonPopupKind.ALL_REWARDS_COMPLETED,
            category=PopupCategory.PROMO_GUIDE,
            action=PopupActionKind.CHECK_AND_CONFIRM,
            reason="all_rewards_completed_popup",
            target=_find_word_center(reliable, ("OK", "CONTINUE", "确定", "继续"))
            or close_x_pt
            or POPUP_COORDS_720P["mechanic_confirm"],
            checkbox_target=cb_pt,
            observed_text=observed_tuple,
        )

    # 17. GAMEPLAY_MECHANIC_TIP (with NEVER SHOW AGAIN / 不再提示 checkbox)
    if (
        "NEVER SHOW AGAIN" in merged
        or "不再提示" in merged
        or "不再显示" in merged
        or ("NEVER" in merged and "AGAIN" in merged)
    ):
        cb_pt = _find_word_center(reliable, ("NEVER", "不再提示", "不再显示"))
        if cb_pt is not None:
            checkbox_xy = (max(48, cb_pt[0] - 85), cb_pt[1])
        else:
            checkbox_xy = POPUP_COORDS_720P["mechanic_checkbox"]
        confirm_xy = (
            _find_word_center(reliable, ("GOT IT", "PLAY", "OK", "CONFIRM", "CONTINUE", "知道了", "确定", "开始", "继续"))
            or POPUP_COORDS_720P["mechanic_confirm"]
        )
        return PopupDetection(
            kind=CommonPopupKind.GAMEPLAY_MECHANIC_TIP,
            category=PopupCategory.PROMO_GUIDE,
            action=PopupActionKind.CHECK_AND_CONFIRM,
            reason="gameplay_mechanic_tip_with_never_show",
            target=confirm_xy,
            checkbox_target=checkbox_xy,
            observed_text=observed_tuple,
        )

    # 18. SEASON_UPDATE_CAROUSEL (visual pager dots + dark backdrop)
    if frame is not None and is_season_carousel_visual(frame, bgr=bgr):
        return PopupDetection(
            kind=CommonPopupKind.SEASON_UPDATE_CAROUSEL,
            category=PopupCategory.PROMO_GUIDE,
            action=PopupActionKind.SWIPE_TO_END_AND_CONFIRM,
            reason="season_update_carousel_visual",
            target=POPUP_COORDS_720P["carousel_confirm"],
            observed_text=observed_tuple,
        )

    # 19. YELLOW_PROMO_POPUP
    if frame is not None and is_yellow_promo_visual(frame, bgr=bgr):
        return PopupDetection(
            kind=CommonPopupKind.YELLOW_PROMO_POPUP,
            category=PopupCategory.PROMO_GUIDE,
            action=PopupActionKind.CLICK_CLOSE_X,
            reason="yellow_promo_bundle_visual",
            target=POPUP_COORDS_720P["yellow_promo_close_x"],
            observed_text=observed_tuple,
        )

    # 20. PACK_PREVIEW_MODAL
    if ("PACK CONTENT" in merged or "DROP RATE" in merged or "卡包内容" in merged or "掉落概率" in merged) and close_x_pt:
        return PopupDetection(
            kind=CommonPopupKind.PACK_PREVIEW_MODAL,
            category=PopupCategory.PROMO_GUIDE,
            action=PopupActionKind.CLICK_CLOSE_X,
            reason="pack_preview_modal",
            target=close_x_pt,
            observed_text=observed_tuple,
        )

    # 21. GENERIC_MODAL_CLOSE_X (safe fallback only after all critical/spend checks)
    hub = ("经典系列赛" in compact or "世界系列赛" in compact) and any(
        k in compact for k in ("多人", "周末对决", "试驾挑战")
    )
    if allow_generic_close_x and close_x_pt is not None and not hub:
        return PopupDetection(
            kind=CommonPopupKind.GENERIC_MODAL_CLOSE_X,
            category=PopupCategory.PROMO_GUIDE,
            action=PopupActionKind.CLICK_CLOSE_X,
            reason="generic_dimmed_modal_pink_close_x",
            target=close_x_pt,
            observed_text=observed_tuple,
        )

    # 22. SETTLEMENT_CONTINUE (only when explicitly requested by caller)
    if allow_settlement and merged:
        # 22-0. Multiplayer milestone "动态奖励 / 从这组奖励中选一个" (pick one card then tap 确认)
        if (
            dynamic
            and not has_explicit_spend_kw
        ):
            chosen_pt, candidates = pick_dynamic_reward_card(
                reliable,
                frame=frame,
                bgr=bgr,
                custom_picker=dynamic_reward_picker,
            )
            confirm_pt = _find_word_center(
                reliable,
                ("确认", "CONFIRM", "CLAIM", "领取"),
                roi=(450, 540, 380, 140),
            ) or (640, 608)
            return PopupDetection(
                kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                category=PopupCategory.REWARD_SETTLEMENT,
                action=PopupActionKind.CHECK_AND_CONFIRM,
                reason="settlement_dynamic_reward_pick_one",
                target=confirm_pt,
                checkbox_target=chosen_pt,
                observed_text=observed_tuple,
                metadata={"dynamic_reward_candidates": candidates},
            )
        # 22-1. Multiplayer league demotion / promotion modal ("你已降级!" / "你已升级!" / "PROMOTED" / "DEMOTED")
        if (
            any(
                k in merged
                for k in (
                    "你已降级",
                    "你已升级",
                    "已降级",
                    "已晋级",
                    "升入更高联赛",
                    "DEMOTED",
                    "PROMOTED",
                    "LEAGUE PROMOTION",
                    "LEAGUE DEMOTION",
                )
            )
            and not has_spend_action_kw
        ):
            ok_pt = _find_word_center(
                reliable,
                ("确定", "确认", "继续", "OK", "CONTINUE"),
                roi=(460, 460, 360, 140),
            ) or (640, 526)
            return PopupDetection(
                kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                category=PopupCategory.REWARD_SETTLEMENT,
                action=PopupActionKind.CLICK_TARGET,
                reason="settlement_league_rank_change_confirm",
                target=ok_pt,
                observed_text=observed_tuple,
            )
        # 22a. Post-race ad-multiplier / rating-loss "错失机会 / MISS OUT" safe skip button
        miss_pt = _find_word_center(
            reliable,
            ("错失机会", "MISS OUT", "NO THANKS"),
            roi=(840, 580, 430, 140),
        )
        if miss_pt is not None and not has_explicit_spend_kw:
            return PopupDetection(
                kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                category=PopupCategory.REWARD_SETTLEMENT,
                action=PopupActionKind.CLICK_TARGET,
                reason="settlement_miss_out_skip_ad",
                target=miss_pt,
                observed_text=observed_tuple,
            )
        # 22b. Free reward showcase ("恭喜！你获得了这些奖励" / "名人堂 狂野之星组" + "继续")
        # Safe even when one of the awarded cards is free blue tokens ("蓝币 28").
        if is_free_reward_showcase:
            congrats_pt = _find_word_center(
                reliable,
                ("CONTINUE", "NEXT", "CLAIM", "继续", "下一步", "确定", "领取"),
                roi=(860, 580, 420, 140),
            )
            if congrats_pt is not None:
                return PopupDetection(
                    kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                    category=PopupCategory.REWARD_SETTLEMENT,
                    action=PopupActionKind.CLICK_TARGET,
                    reason="settlement_congrats_free_rewards",
                    target=congrats_pt,
                    observed_text=observed_tuple,
                )
        if is_safe_settlement_button(merged):
            if any(k in merged for k in ("TAP TO CONTINUE", "TAP ANYWHERE", "点击任意位置继续", "点击屏幕继续")):
                return PopupDetection(
                    kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                    category=PopupCategory.REWARD_SETTLEMENT,
                    action=PopupActionKind.CLICK_TARGET,
                    reason="fullscreen_settlement_tap_continue",
                    target=POPUP_COORDS_720P["settlement_tap_center"],
                    observed_text=observed_tuple,
                )
            next_pt = _find_word_center(
                reliable,
                ("NEXT", "CONTINUE", "CLAIM", "下一步", "继续", "领取"),
                roi=(860, 580, 420, 140),
            )
            if next_pt is not None:
                return PopupDetection(
                    kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                    category=PopupCategory.REWARD_SETTLEMENT,
                    action=PopupActionKind.CLICK_TARGET,
                    reason="bottom_right_settlement_continue",
                    target=next_pt,
                    observed_text=observed_tuple,
                )

    return None


# ---------------------------------------------------------------------------
# Bounded safe runtime popup dismisser (100% injectable for offline tests)
# ---------------------------------------------------------------------------

def _wait_job(job: Any) -> bool:
    if job is None:
        return True
    wait_fn = getattr(job, "wait", None)
    if callable(wait_fn):
        res = wait_fn()
        return bool(getattr(res, "succeeded", True))
    return bool(getattr(job, "succeeded", True))


@dataclass
class PopupDismissOutcome:
    """Summary returned by ``dismiss_common_popups``."""

    handled_count: int
    aborted: bool
    handoff_kind: str | None
    stop_reason: str
    detections: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "handled_count": self.handled_count,
            "aborted": self.aborted,
            "handoff_kind": self.handoff_kind,
            "stop_reason": self.stop_reason,
            "detections": list(self.detections),
        }


def confirm_popup(context: Any, det: PopupDetection, *, capture_fn, ocr_fn, sleep,
                  dynamic_reward_picker=None) -> str | None:
    """Return a failure reason. Never confirm a stale or unlit reward."""
    sleep = cancellable_sleep(context, sleep)
    if det.checkbox_target is not None:
        if not click(context, *det.checkbox_target):
            return "selection_click_failed"
        sleep(0.35)
    if stopping(context):
        return "tasker_stopping"
    target = det.target
    if det.reason == "settlement_dynamic_reward_pick_one":
        if det.checkbox_target is None:
            return "missing_reward_choice"
        for _ in range(4):
            if stopping(context):
                return "tasker_stopping"
            frame = capture_fn(context)
            words = ocr_fn(context, frame, (0, 0, 1280, 720))
            fresh = classify_common_popup(words, frame=frame, allow_settlement=True,
                                          dynamic_reward_picker=dynamic_reward_picker)
            if fresh is None or fresh.reason != det.reason or fresh.action != det.action:
                return "reward_screen_changed_or_guarded"
            target = _find_word_center(words, ("确认", "CONFIRM", "CLAIM", "领取"), roi=(450, 540, 380, 140))
            if target:
                x, y = target
                r, g, b = _normalize_frame_720p_rgb(frame)[y-22:y+22, x-76:x+76].transpose(2, 0, 1)
                if np.mean((g > 180) & (r > 110) & (b < 120)) >= 0.30:
                    break
            sleep(0.20)
        else:
            return "reward_confirm_unlit"
    elif det.checkbox_target is not None:
        frame = capture_fn(context)
        if stopping(context):
            return "tasker_stopping"
        words = ocr_fn(context, frame, (0, 0, 1280, 720))
        fresh = classify_common_popup(words, frame=frame, allow_settlement=True)
        if not fresh or fresh.kind != det.kind or fresh.action != det.action or fresh.target != target:
            return "tip_changed_or_guarded"
    if target is None or not click(context, *target):
        return "confirm_click_failed"
    return None


def dismiss_common_popups(
    context: Any,
    *,
    max_rounds: int = 3,
    carousel_max_swipes: int = 12,
    stop_on_spend: bool = False,
    expected_kind: CommonPopupKind | None = None,
    allow_generic_close_x: bool = True,
    allow_settlement: bool = False,
    allow_free_refill: bool = False,
    allow_watch_ad: bool = False,
    dynamic_reward_picker: Callable[[list[dict[str, Any]]], int | None] | None = None,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
) -> PopupDismissOutcome:
    """Detect and safely dismiss up to ``max_rounds`` recurring popups.

    Stops immediately without clicking on ``ABORT_SAFE`` (e.g., an uncloseable
    purchase prompt) or ``HANDOFF_CALLER`` (e.g., concurrent login or server
    error) so callers can enforce their own recovery boundaries.
    """
    sleep = cancellable_sleep(context, sleep)
    handled = 0
    detections: list[dict[str, Any]] = []

    for _round in range(max(1, int(max_rounds))):
        if getattr(getattr(context, "tasker", None), "stopping", False):
            return PopupDismissOutcome(
                handled_count=handled,
                aborted=False,
                handoff_kind=None,
                stop_reason="tasker_stopping",
                detections=detections,
            )
        frame = capture_fn(context)
        words = ocr_fn(context, frame, (0, 0, 1280, 720))
        det = classify_common_popup(
            words,
            frame=frame,
            bgr=True,
            allow_generic_close_x=allow_generic_close_x,
            allow_settlement=allow_settlement,
            allow_free_refill=allow_free_refill,
            allow_watch_ad=allow_watch_ad,
            dynamic_reward_picker=dynamic_reward_picker,
        )
        if stopping(context):
            return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
        if det is None:
            return PopupDismissOutcome(
                handled_count=handled,
                aborted=False,
                handoff_kind=None,
                stop_reason="clean" if handled == 0 else "dismissed_all",
                detections=detections,
            )

        detections.append(det.to_dict())
        if expected_kind is not None and det.kind != expected_kind:
            return PopupDismissOutcome(handled, True, det.kind.value, "popup_changed", detections)
        event_log("PUP", 1, "popup", kind=det.kind.value, action=det.action.value)

        if stop_on_spend and det.reason == DAILY_AD_CHECK:
            reason = close_verified_daily_ad(context, frame, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep)
            detections[-1]["daily_ad_close"] = reason or "verified_x_only"
            if reason:
                return PopupDismissOutcome(handled, True, det.kind.value, reason, detections)
            handled += 1
            continue
        if stop_on_spend and det.reason == PASS_UNLOCK_CHECK:
            reason = close_verified_pass_unlock(context, frame, det, capture_fn=capture_fn,
                                                ocr_fn=ocr_fn, sleep=sleep)
            if stopping(context):
                return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
            detections[-1]["pass_close"] = reason or "verified_x_only"
            if reason:
                return PopupDismissOutcome(handled, True, det.kind.value, reason, detections)
            handled += 1
            continue

        if det.kind == CommonPopupKind.REFILL_MODAL and (stop_on_spend or det.action == PopupActionKind.CLICK_CLOSE_X):
            if any(d.get("refill_close") for d in detections[:-1]):
                return PopupDismissOutcome(handled, True, det.kind.value, "refill_repeated", detections)
            reason = close_verified_refill(context, frame, words, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep)
            detections[-1]["refill_close"] = reason or "verified_x_only"
            if reason:
                return PopupDismissOutcome(handled, True, det.kind.value, reason, detections)
            handled += 1
            continue
        if stop_on_spend and det.kind == CommonPopupKind.FORBIDDEN_PURCHASE:
            event_log("CGD", 1, "blocked", kind=det.kind.value)
            return PopupDismissOutcome(handled, True, det.kind.value, "spend_guard", detections)

        if det.action is PopupActionKind.ABORT_SAFE:
            return PopupDismissOutcome(
                handled_count=handled,
                aborted=True,
                handoff_kind=det.kind.value,
                stop_reason=f"abort_safe:{det.reason}",
                detections=detections,
            )

        if det.action is PopupActionKind.HANDOFF_CALLER:
            return PopupDismissOutcome(
                handled_count=handled,
                aborted=False,
                handoff_kind=det.kind.value,
                stop_reason=f"handoff:{det.kind.value}",
                detections=detections,
            )

        if det.action in (PopupActionKind.CLICK_TARGET, PopupActionKind.CLICK_CLOSE_X):
            if det.target is None:
                return PopupDismissOutcome(
                    handled_count=handled,
                    aborted=True,
                    handoff_kind=det.kind.value,
                    stop_reason="missing_click_target",
                    detections=detections,
                )
            ok = click(context, *det.target)
            if not ok:
                return PopupDismissOutcome(
                    handled_count=handled,
                    aborted=True,
                    handoff_kind=det.kind.value,
                    stop_reason="click_failed",
                    detections=detections,
                )
            handled += 1
            sleep(0.75)
            continue

        if det.action is PopupActionKind.CHECK_AND_CONFIRM:
            reason = confirm_popup(context, det, capture_fn=capture_fn, ocr_fn=ocr_fn, sleep=sleep,
                                   dynamic_reward_picker=dynamic_reward_picker)
            if stopping(context):
                return PopupDismissOutcome(handled, False, None, "tasker_stopping", detections)
            if reason:
                return PopupDismissOutcome(handled, True, det.kind.value, reason, detections)
            handled += 1
            sleep(0.8)
            continue

        if det.action is PopupActionKind.SWIPE_TO_END_AND_CONFIRM:
            x1, y1 = POPUP_COORDS_720P["carousel_swipe_from"]
            x2, y2 = POPUP_COORDS_720P["carousel_swipe_to"]
            confirm_xy = det.target or POPUP_COORDS_720P["carousel_confirm"]
            confirmed = False
            cur_frame = frame
            for step in range(max(1, int(carousel_max_swipes))):
                if getattr(getattr(context, "tasker", None), "stopping", False):
                    return PopupDismissOutcome(
                        handled_count=handled,
                        aborted=False,
                        handoff_kind=None,
                        stop_reason="tasker_stopping",
                        detections=detections,
                    )
                if step > 0:
                    words = ocr_fn(context, cur_frame, (0, 0, 1280, 720))
                    fresh = classify_common_popup(words, frame=cur_frame, allow_settlement=True)
                    if fresh is None:
                        # Re-enter the outer loop without tapping a different page.
                        confirmed = True
                        break
                    if fresh.kind != det.kind or fresh.action != det.action:
                        detections.append(fresh.to_dict())
                        return PopupDismissOutcome(handled, True, fresh.kind.value,
                                                   "carousel_changed_or_guarded", detections)
                if is_season_carousel_confirm_lit(cur_frame, bgr=True):
                    if not click(context, *confirm_xy):
                        break
                    sleep(0.8)
                    confirmed = True
                    break
                if callable(getattr(context.tasker.controller, "post_touch_move", None)):
                    if not touch_swipe(context, (x1, y1), (x2, y2), 220, sleep=sleep):
                        break
                elif hasattr(context, "run_action_direct"):
                    from maa.pipeline import JActionType, JSwipe
                    if stopping(context):
                        break
                    context.run_action_direct(
                        JActionType.Swipe,
                        JSwipe(begin=(x1, y1, 1, 1), end=[(x2, y2, 1, 1)], duration=[220]),
                    )
                else:
                    if stopping(context):
                        break
                    _wait_job(context.tasker.controller.post_swipe(x1, y1, x2, y2, 220))
                sleep(0.45)
                cur_frame = capture_fn(context)
            handled += 1
            if not confirmed:
                return PopupDismissOutcome(
                    handled_count=handled,
                    aborted=True,
                    handoff_kind=det.kind.value,
                    stop_reason="carousel_swipe_budget_exhausted",
                    detections=detections,
                )
            continue

        break

    return PopupDismissOutcome(
        handled_count=handled,
        aborted=False,
        handoff_kind=None,
        stop_reason="max_rounds_reached",
        detections=detections,
    )
