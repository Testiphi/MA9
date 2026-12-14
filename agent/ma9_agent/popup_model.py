"""Stable popup identifiers, priority metadata and per-observation result types."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .currency_guard import CurrencyVerdict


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

    REWARD_ANIMATION = "reward_animation"
    DUEL_INFO = "duel_info"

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
    CommonPopupKind.REWARD_ANIMATION: PopupSpec(
        CommonPopupKind.REWARD_ANIMATION, 310, PopupCategory.REWARD_SETTLEMENT,
        PopupActionKind.HANDOFF_CALLER, "奖励播放中", False),
    CommonPopupKind.DUEL_INFO: PopupSpec(
        CommonPopupKind.DUEL_INFO, 311, PopupCategory.PROMO_GUIDE,
        PopupActionKind.HANDOFF_CALLER, "对决说明", False),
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
