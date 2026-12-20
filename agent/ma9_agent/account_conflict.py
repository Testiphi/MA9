"""Recognize and handle the game's concurrent-account-login (顶号) interruption."""

from __future__ import annotations

import re
from typing import Any, Callable

from .device_port import DevicePort, StoragePaths
from .popup_vision import find_modal_pink_close_x, is_modal_top_bar_dimmed
from .screen_evidence import merged
from .screen_risk import SPEND
from .td_hud_reader import is_race_hud_alive
from .viewport import try_to_height_720p

ACCOUNT_CONFLICT_POLICIES: tuple[str, ...] = ("stop", "immediate", "30m", "60m")

_POLICY_LABELS_ZH: dict[str, str] = {
    "stop": "不顶",
    "immediate": "立刻",
    "30m": "30分钟",
    "60m": "60分钟",
}

_POLICY_WAIT_MINUTES: dict[str, int | None] = {
    "stop": None,
    "immediate": 0,
    "30m": 30,
    "60m": 60,
}

_UNSAFE_CONFLICT_TOKENS: tuple[str, ...] = (
    "确认",
    "取消",
    "切换账号",
    "购买",
    "充值",
    "点券",
    "蓝币",
    "支付",
    "礼包",
)


class AccountConflictInterruption(RuntimeError):
    """Raised when ``检测到并行存取行为`` (logged in on another device) interrupts a task."""


def normalize_conflict_policy(value: Any) -> str:
    """Normalize user/JSON/CLI conflict policy to one of ``('stop', 'immediate', '30m', '60m')``."""
    if value is None or isinstance(value, bool):
        return "stop"
    if isinstance(value, (int, float)):
        iv = int(value)
        if iv < 0:
            return "stop"
        if iv == 0:
            return "immediate"
        if iv == 30:
            return "30m"
        if iv == 60:
            return "60m"
        return "stop"
    raw = str(value).strip().lower()
    if raw in ("stop", "off", "none", "never", "no", "-1", "不顶", "停止", "安全停机"):
        return "stop"
    if raw in ("immediate", "now", "0", "0m", "立刻", "立即", "马上"):
        return "immediate"
    if raw in ("30m", "30", "30min", "30分钟"):
        return "30m"
    if raw in ("60m", "60", "60min", "1h", "60分钟"):
        return "60m"
    return "stop"


def conflict_policy_wait_minutes(policy: Any) -> int | None:
    return _POLICY_WAIT_MINUTES[normalize_conflict_policy(policy)]


def conflict_policy_label_zh(policy: Any) -> str:
    return _POLICY_LABELS_ZH[normalize_conflict_policy(policy)]


def account_conflict_from_ocr(words: list[dict[str, Any]]) -> dict[str, Any]:
    """Require both the conflict title and its other-device explanation."""
    reliable = [row["text"] for row in words if row.get("confidence", 0) >= .60]
    text = re.sub(r"\s+", "", "".join(reliable))
    title = "并行存取行为" in text
    other_device = ("另一台设备登录" in text or "其他设备登录" in text)
    return {
        "status": "account_logged_in_elsewhere" if title and other_device else "not_detected",
        "detected": title and other_device,
        "title_found": title,
        "other_device_found": other_device,
        "observed": reliable,
        "recommended_action": "click_close_and_reenter_duel" if title and other_device else None,
    }


def verified_conflict_close_target(
    frame: Any,
    words: list[dict[str, Any]],
) -> tuple[int, int] | None:
    """Return verified canvas ``(x, y)`` of the conflict modal's pink ``[X]``, or ``None``.

    Works across 16:9 (1280x720), 16:10 (1280x802), 3:2 (1280x853), and 20:9 (1600x720)
    while vetoing any frame containing spend/confirm controls or active race HUD.
    """
    if frame is None or not account_conflict_from_ocr(words)["detected"]:
        return None
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    text = merged(words)
    if SPEND.search(text) or any(tok in text for tok in _UNSAFE_CONFLICT_TOKENS):
        return None
    if is_race_hud_alive(canvas, bgr=True).alive or not is_modal_top_bar_dimmed(canvas, bgr=True):
        return None
    point = find_modal_pink_close_x(canvas, bgr=True)
    if point is None:
        return None
    exp_x, exp_y = layout.point_to_canvas((1086, 246), "center", v_anchor="center")
    if abs(int(point[0]) - int(exp_x)) <= 26 and abs(int(point[1]) - int(exp_y)) <= 26:
        return int(point[0]), int(point[1])
    return None


def handle_account_conflict_reconnect(
    port: DevicePort,
    storage: StoragePaths,
    policy: Any,
    *,
    log_fn: Callable[[str], None] | None = None,
    attempt: int = 1,
    max_reconnects: int = 2,
    sleep_chunk_s: float = 1.0,
) -> tuple[bool, str]:
    """Execute the configured 4-mode account-conflict policy (``stop`` / ``immediate`` / ``30m`` / ``60m``).

    Safety guarantees:
    - ``stop`` (``不顶``): performs ZERO taps and returns ``(False, "account_conflict_stopped")``.
    - ``immediate`` / ``30m`` / ``60m``:
      1. Enforces ``attempt <= max_reconnects`` to prevent infinite multi-device ping-pong.
      2. Requires two stationary confirmations before waiting and two fresh stationary
         confirmations after waiting before tapping the pink close ``[X]`` once.
      3. Waits in cancellable chunks via ``port.sleep(...)`` so Pause / Emergency Stop work instantly.
      4. Polls until two consecutive clean game-lobby observations with readable balances confirm re-entry.
    """
    from .nav_index import identify_screen

    emit = log_fn or (lambda _msg: None)
    norm = normalize_conflict_policy(policy)
    label_zh = conflict_policy_label_zh(norm)
    wait_min = conflict_policy_wait_minutes(norm)

    if wait_min is None:
        emit("[顶号处理] 检测到账号在另一台设备登录，当前策略为「不顶」，已保留现场弹窗安全停机")
        return False, "account_conflict_stopped"

    if attempt > max_reconnects:
        emit(f"[顶号处理] 本轮顶号重连已达上限（{max_reconnects} 次），为避免多设备循环互顶，已自动安全停机")
        return False, "account_conflict_retry_limit"

    def _observe_canvas():
        canvas = port.capture()
        rows = port.ocr(canvas, (0, 0, int(canvas.shape[1]), int(canvas.shape[0])))
        return canvas, rows

    if port.stopping():
        return False, "stopped"

    # 1. Two-frame stationary confirmation of the concurrent-login popup
    c1, r1 = _observe_canvas()
    t1 = verified_conflict_close_target(c1, r1)
    if t1 is None:
        emit("[顶号处理] 顶号弹窗首帧复核未通过，已放弃重连操作")
        return False, "account_conflict_unverified"
    port.sleep(0.35)
    if port.stopping():
        return False, "stopped"
    c2, r2 = _observe_canvas()
    t2 = verified_conflict_close_target(c2, r2)
    if t2 is None or max(abs(t1[0] - t2[0]), abs(t1[1] - t2[1])) > 6:
        emit("[顶号处理] 顶号弹窗二次静止复核未通过，已放弃重连操作")
        return False, "account_conflict_changed"

    # 2. Cancellable countdown for 30m / 60m policies (0s for immediate)
    total_wait_s = int(wait_min * 60)
    if total_wait_s > 0:
        emit(
            f"[顶号等待] 检测到账号在另一设备登录（策略：{label_zh}，第 {attempt}/{max_reconnects} 次），"
            f"将在 {wait_min} 分钟后尝试重连（随时点停止可取消）"
        )
        remaining = float(total_wait_s)
        last_announced_min = wait_min
        step = max(0.05, float(sleep_chunk_s))
        while remaining > 0:
            if port.stopping():
                return False, "stopped"
            chunk = min(step, remaining)
            port.sleep(chunk)
            remaining -= chunk
            if port.stopping():
                return False, "stopped"
            mins_left = int((remaining + 59.999) // 60)
            if 0 < mins_left < last_announced_min:
                last_announced_min = mins_left
                emit(f"[顶号等待] 顶号冷却倒计时：剩余 {mins_left} 分钟后重连（点停止可取消）")
            elif 0 < remaining <= 15.0 and last_announced_min != 0:
                last_announced_min = 0
                emit(f"[顶号等待] 顶号冷却即将结束（剩余 {int(round(remaining))} 秒），准备复核画面...")

        # Re-verify two fresh stationary frames after waiting!
        c3, r3 = _observe_canvas()
        obs3 = identify_screen(c3, r3, root=storage.bundle_root)
        if (obs3.is_home or obs3.has_top_bar) and obs3.balances is not None and not account_conflict_from_ocr(r3)["detected"]:
            emit("[顶号处理] 等待结束后游戏已处于正常在线界面，直接恢复任务")
            return True, "already_online"
        t3 = verified_conflict_close_target(c3, r3)
        if t3 is None:
            emit("[顶号处理] 等待结束后画面已非顶号弹窗，为防误触已安全停机")
            return False, "post_wait_screen_changed"
        port.sleep(0.35)
        if port.stopping():
            return False, "stopped"
        c4, r4 = _observe_canvas()
        t4 = verified_conflict_close_target(c4, r4)
        if t4 is None or max(abs(t3[0] - t4[0]), abs(t3[1] - t4[1])) > 6:
            emit("[顶号处理] 等待结束后二次静止复核未通过，已安全停机")
            return False, "post_wait_target_unstable"
        close_pt = t4
    else:
        emit(f"[顶号处理] 检测到账号在另一设备登录（策略：立刻，第 {attempt}/{max_reconnects} 次），正在点击关闭重连...")
        close_pt = t2

    # 3. Single verified tap on the pink [X] to trigger game reconnect
    if port.stopping():
        return False, "stopped"
    if not port.tap(close_pt[0], close_pt[1]):
        return False, "tap_failed"
    emit("[顶号处理] 已点击关闭顶号提示，正在等待重新连接回游戏大厅...")

    # 4. Bounded lobby re-entry verification (up to ~90s, dismissing at most 3 verified non-spend startup promos)
    clean_lobby_hits = 0
    promo_dismissed = 0
    pending_promo_pt: tuple[int, int] | None = None
    for _ in range(45):
        port.sleep(min(2.0, max(0.05, float(sleep_chunk_s) * 2.0)))
        if port.stopping():
            return False, "stopped"
        cf, rf = _observe_canvas()
        if account_conflict_from_ocr(rf)["detected"]:
            emit("[顶号处理] 重连过程中再次检测到另一设备在线登录")
            return False, "re_kicked_during_reconnect"
        txt_f = merged(rf)
        obs_f = identify_screen(cf, rf, root=storage.bundle_root)
        if (obs_f.is_home or obs_f.has_top_bar) and obs_f.balances is not None:
            pending_promo_pt = None
            clean_lobby_hits += 1
            if clean_lobby_hits >= 2:
                b_blue, b_coin = obs_f.balances
                emit(
                    f"[顶号处理] 重连成功，已确认回到游戏界面（蓝币 {b_blue:,} · 金币 {b_coin:,}），恢复执行任务"
                )
                return True, "reconnected"
            continue
        clean_lobby_hits = 0
        if (
            obs_f.node_id == "modal.promo"
            and obs_f.modal_close_x is not None
            and promo_dismissed < 3
            and not SPEND.search(txt_f)
            and not any(tok in txt_f for tok in _UNSAFE_CONFLICT_TOKENS)
        ):
            px, py = int(obs_f.modal_close_x[0]), int(obs_f.modal_close_x[1])
            if pending_promo_pt is not None and max(abs(px - pending_promo_pt[0]), abs(py - pending_promo_pt[1])) <= 6:
                port.tap(px, py)
                promo_dismissed += 1
                pending_promo_pt = None
            else:
                pending_promo_pt = (px, py)
        else:
            pending_promo_pt = None

    emit("[顶号处理] 等待重连回游戏大厅超时，已安全停机")
    return False, "reconnect_timeout"
