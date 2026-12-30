"""Recognize and handle the game's concurrent-account-login (顶号) interruption."""

from __future__ import annotations

import re
from typing import Any, Callable

from .currency_guard import is_forbidden_purchase_visual
from .device_port import DevicePort, StoragePaths
from .popup_vision import concurrent_login_title, find_modal_pink_close_x, is_modal_top_bar_dimmed
from .screen_evidence import merged
from .screen_risk import (CHANNEL_CONSENT_PAUSE_PROMPT, PRICE_OR_CONFIRMATION, SPEND,
                          SYSTEM_SHADE_PAUSE_PROMPT, spend_text, store_grid)
from .td_hud_reader import is_race_hud_alive
from .viewport import snapshot_canvas, try_to_height_720p
from .vision import stable_control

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
    from .engine.channel_login_overlay import joined, other_device

    reliable = [row["text"] for row in words if row.get("confidence", 0) >= .60]
    text = joined(words, .60)
    title = concurrent_login_title(text)
    elsewhere = other_device(text)
    detected = elsewhere and (title or bool(re.search("系统提示|账号冲突|异地登录|登录提示", text)))
    return {
        "status": "account_logged_in_elsewhere" if detected else "not_detected",
        "detected": detected,
        "title_found": title,
        "other_device_found": elsewhere,
        "observed": reliable,
        "recommended_action": "click_close_and_reenter_duel" if title and elsewhere else None,
    }


def _unsafe_dialog(frame, rows):
    text = merged(rows)
    return (is_forbidden_purchase_visual(frame, bgr=True)
            or SPEND.search(text) or SPEND.search(spend_text(rows, frame=frame))
            or PRICE_OR_CONFIRMATION.search(text) or store_grid(rows, frame=frame)
            or any(token in text for token in _UNSAFE_CONFLICT_TOKENS))


def _stationary_close(first, pt, second, target):
    if first is None or pt is None or target is None or max(abs(a-b) for a,b in zip(pt,target)) > 6:
        return False
    x,y = target
    return stable_control((first, second), (y-14, x-14, 28, 28))


def verified_conflict_close_target(
    frame: Any,
    words: list[dict[str, Any]],
) -> tuple[int, int] | None:
    """Return verified canvas ``(x, y)`` of the conflict modal's pink ``[X]``, or ``None``.

    Works across 16:9 (1280x720), 16:10 (1280x802), 3:2 (1280x853), and 20:9 (1600x720)
    while vetoing any frame containing spend/confirm controls or active race HUD.
    """
    conflict = account_conflict_from_ocr(words)
    if frame is None or not conflict["detected"] or not conflict["title_found"]:
        return None
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    if _unsafe_dialog(canvas, words):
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


def _online_menu(obs, frame, rows):
    """Trust the identified lobby/menu, never just a balance or a top bar behind a popup."""
    return ((obs.is_home or obs.has_top_bar) and obs.node_id not in ("unknown", "race", "loading", "matching")
            and not obs.node_id.startswith(("modal.", "reward.", "shop.", "race."))
            and not account_conflict_from_ocr(rows)["detected"] and not _unsafe_dialog(frame, rows)
            and not is_race_hud_alive(frame, bgr=True).alive)


def conflict_stop_message(policy: str, status: str) -> str:
    if status in (CHANNEL_CONSENT_PAUSE_PROMPT, SYSTEM_SHADE_PAUSE_PROMPT):
        return status
    if status in ("account_conflict_retry_limit", "re_kicked_during_reconnect"):
        return "再次检测到账号在其他设备登录，已停止，本轮不再重连"
    if status == "account_conflict_stopped":
        return "检测到账号在另一台设备登录，已保留现场并停止"
    return f"顶号处理（{conflict_policy_label_zh(policy)}）未能确认重连，已安全停止"


def _wait_for_reconnect(port, cycle, wait_min, sleep_chunk_s, emit):
    remaining = float(wait_min * 60)
    last_announced_min = wait_min
    step = max(0.05, float(sleep_chunk_s))
    while remaining > 0:
        if cycle is not None and cycle.expired():
            emit("[顶号等待] 已到本轮截止时间，保留弹窗，不重连")
            return False, "cycle_deadline"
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
            emit(f"[顶号等待] 顶号剩{mins_left}分 · 倒计时结束后复核，点停止可取消")
        elif 0 < remaining <= 15.0 and last_announced_min != 0:
            last_announced_min = 0
            emit(f"[顶号等待] 顶号剩{int(round(remaining))}秒 · 准备复核画面")


def handle_account_conflict_reconnect(
    port: DevicePort,
    storage: StoragePaths,
    policy: Any,
    *,
    log_fn: Callable[[str], None] | None = None,
    context: Any | None = None,
    attempt: int = 1,
    max_reconnects: int = 2,
    sleep_chunk_s: float = 1.0,
    on_stable_wallet: Callable[[tuple[int, int]], None] | None = None,
) -> tuple[bool, str]:
    """Stop without input or perform bounded, cancellable recovery.

    Never interact with an SDK panel. Only two clean lobby observations prove re-entry.
    """
    from .engine.channel_login_overlay import session_warning
    from .engine.input_guard import interrupt_contacts, takeover_prompt
    from .nav_index import identify_screen

    emit = log_fn or (lambda _msg: None)
    norm = normalize_conflict_policy(policy)
    if norm == "immediate":
        max_reconnects = min(max_reconnects, 1)
    label_zh = conflict_policy_label_zh(norm)
    wait_min = conflict_policy_wait_minutes(norm)

    if wait_min is None:
        emit("[顶号处理] 检测到账号在另一台设备登录，当前策略为「不顶」，已保留现场弹窗安全停机")
        return False, "account_conflict_stopped"

    if attempt > max_reconnects:
        emit(f"[顶号处理] 本轮顶号重连已达上限（{max_reconnects} 次），为避免多设备循环互顶，已自动安全停机")
        return False, "account_conflict_retry_limit"

    cycle = getattr(context, "basic_cycle", None)

    def _online(status, balances):
        # An automatic login observed after the wait starts a new online segment
        # just like a confirmed login after closing the conflict dialog.
        if balances is not None and on_stable_wallet is not None:
            on_stable_wallet(balances)
        state = "已在线" if status == "already_online" else "重连成功"
        emit(f"[顶号处理] {state} · 已连续两次确认同一菜单，恢复任务")
        return True, status

    def _takeover(rows):
        if prompt := takeover_prompt(rows):
            interrupt_contacts(port)
            emit(prompt)
            return False, prompt

    def _observe_canvas():
        canvas = port.capture()
        rows = port.ocr(canvas, (0, 0, int(canvas.shape[1]), int(canvas.shape[0])))
        return canvas, rows

    if port.stopping():
        return False, "stopped"

    # 1. Two-frame stationary confirmation of the concurrent-login popup
    c1, r1 = _observe_canvas()
    if stop := _takeover(r1):
        return stop
    t1 = verified_conflict_close_target(c1, r1)
    if t1 is None:
        emit("[顶号处理] 顶号弹窗首帧复核未通过，已放弃重连操作")
        return False, "account_conflict_unverified"
    c1 = snapshot_canvas(c1)
    port.sleep(0.35)
    if port.stopping():
        return False, "stopped"
    c2, r2 = _observe_canvas()
    if stop := _takeover(r2):
        return stop
    t2 = verified_conflict_close_target(c2, r2)
    if not _stationary_close(c1, t1, c2, t2):
        emit("[顶号处理] 顶号弹窗二次静止复核未通过，已放弃重连操作")
        return False, "account_conflict_changed"

    # Do not keep an old frame or its OCR alive throughout a 30/60-minute wait.
    del c1, c2, r1, r2

    # 2. Cancellable countdown for 30m / 60m policies (0s for immediate)
    if wait_min > 0:
        emit(
            f"[顶号等待] 顶号剩{wait_min}分 · 检测到账号在另一设备登录（策略 {label_zh}，第 {attempt}/{max_reconnects} 次），"
            f"将在 {wait_min} 分钟后尝试重连（随时点停止可取消）"
        )
        if stop := _wait_for_reconnect(port, cycle, wait_min, sleep_chunk_s, emit):
            return stop

        # Re-verify two fresh stationary frames after waiting!
        c3, r3 = _observe_canvas()
        if stop := _takeover(r3):
            return stop
        obs3 = identify_screen(c3, r3, root=storage.bundle_root)
        if _online_menu(obs3, c3, r3):
            port.sleep(0.35)
            if port.stopping():
                return False, "stopped"
            fresh, words = _observe_canvas()
            if stop := _takeover(words):
                return stop
            online = identify_screen(fresh, words, root=storage.bundle_root)
            if not _online_menu(online, fresh, words) or online.node_id != obs3.node_id:
                emit("[顶号处理] 等待结束后在线画面不稳定，已安全停机")
                return False, "post_wait_screen_changed"
            return _online("already_online", online.balances)
        t3 = verified_conflict_close_target(c3, r3)
        if t3 is None:
            emit("[顶号处理] 等待结束后画面已非顶号弹窗，为防误触已安全停机")
            return False, "post_wait_screen_changed"
        c3 = snapshot_canvas(c3)
        port.sleep(0.35)
        if port.stopping():
            return False, "stopped"
        c4, r4 = _observe_canvas()
        if stop := _takeover(r4):
            return stop
        t4 = verified_conflict_close_target(c4, r4)
        if not _stationary_close(c3, t3, c4, t4):
            emit("[顶号处理] 等待结束后二次静止复核未通过，已安全停机")
            return False, "post_wait_target_unstable"
        close_pt = t4
    else:
        emit(f"[顶号处理] 检测到账号在另一设备登录（策略：立刻，第 {attempt}/{max_reconnects} 次），正在点击关闭重连...")
        close_pt = t2

    # 3. Single verified tap on the pink [X] to trigger game reconnect
    if port.stopping():
        return False, "stopped"
    if cycle is not None and cycle.expired():
        return False, "cycle_deadline"
    if not port.tap(close_pt[0], close_pt[1]):
        return False, "tap_failed"
    emit("[顶号处理] 已点击关闭顶号提示，正在等待重新连接回游戏大厅...")

    previous_lobby = None
    if context is None:
        context = getattr(port, "context", None)
    from .device_port import CaptureOverlay
    from .popup_vision import daily_offer_layout

    overlay = CaptureOverlay(context, port.sleep)
    promo_dismissed = 0
    promo_frame = pending_promo_pt = None
    for _ in range(45):
        port.sleep(min(2.0, max(0.05, float(sleep_chunk_s) * 2.0)))
        if port.stopping():
            return False, "stopped"
        try:
            cf = overlay.clean_panel(port.capture(), port.capture, daily_offer_layout)
            if cf is None:
                return False, "reconnect_offer_unverified"
            rf = port.ocr(cf, (0, 0, int(cf.shape[1]), int(cf.shape[0])))
            if stop := _takeover(rf):
                return stop
            if session_warning(rf) or account_conflict_from_ocr(rf)["detected"]:
                emit("[顶号处理] 重连过程中再次检测到另一设备在线登录")
                return False, "re_kicked_during_reconnect"
            if overlay.hidden or "每日超能礼包" in merged(rf):
                from .common_popups import DAILY_AD_CHECK, classify_common_popup, close_verified_daily_ad

                previous_lobby = promo_frame = pending_promo_pt = None
                detection = classify_common_popup(rf, frame=cf, allow_settlement=True)
                if (context is None or promo_dismissed >= 3 or detection is None
                        or detection.reason != DAILY_AD_CHECK):
                    emit("[顶号处理] 登录礼包未完整核实，未操作")
                    return False, "reconnect_offer_unverified"
                issue = close_verified_daily_ad(
                    context, cf, capture_fn=lambda _: port.capture(),
                    ocr_fn=lambda _, image, roi: port.ocr(image, roi), sleep=port.sleep, first_words=rf)
                if issue:
                    emit("[顶号处理] 登录礼包关闭复核未通过，已停止")
                    return False, "stopped" if port.stopping() else "reconnect_offer_unverified"
                promo_dismissed += 1
                emit("[顶号处理] 已核实并关闭登录礼包，继续核对大厅")
                continue
        finally:
            overlay.restore()
        obs_f = identify_screen(cf, rf, root=storage.bundle_root)
        if _online_menu(obs_f, cf, rf):
            promo_frame = pending_promo_pt = None
            if previous_lobby == obs_f.node_id:
                return _online("reconnected", obs_f.balances)
            previous_lobby = obs_f.node_id
            continue
        previous_lobby = None
        if (
            obs_f.node_id == "modal.promo"
            and obs_f.modal_close_x is not None
            and promo_dismissed < 3
            and not _unsafe_dialog(cf, rf)
        ):
            px, py = int(obs_f.modal_close_x[0]), int(obs_f.modal_close_x[1])
            if _stationary_close(promo_frame, pending_promo_pt, cf, (px, py)):
                if port.stopping():
                    return False, "stopped"
                if not port.tap(px, py):
                    return False, "tap_failed"
                promo_dismissed += 1
                promo_frame = pending_promo_pt = None
            else:
                promo_frame, pending_promo_pt = snapshot_canvas(cf), (px, py)
        else:
            promo_frame = pending_promo_pt = None

    emit("[顶号处理] 等待重连回游戏大厅超时，已安全停机")
    return False, "reconnect_timeout"
