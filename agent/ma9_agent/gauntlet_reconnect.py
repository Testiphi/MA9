"""One optional, interruptible return after a confirmed phone login."""
from __future__ import annotations

from .vision_nodes import recognize

from .account_conflict import account_conflict_from_ocr
from .common_popups import find_modal_pink_close_x
from .gauntlet_guard import Halt, merged, require_clear
from .screen_risk import SPEND
from .viewport import layout_of_frame


def conflict_corner(frame):
    # Cheap prefilter for loading and driving. Do not OCR every racing frame.
    layout = layout_of_frame(frame)
    if getattr(frame, "shape", None) != (layout.canvas_height, layout.canvas_width, 3):
        return False
    x, y, w, h = layout.roi_xywh_to_canvas((1070, 222, 50, 48), "center", v_anchor="center")
    b, g, r = frame[y:y+h:4, x:x+w:4].mean(axis=(0, 1))
    return r > 190 and g < 100 and r-b > 75


def conflict_target(sample):
    if not account_conflict_from_ocr(sample.words)["detected"]:
        return None
    text = merged(sample.words)
    if SPEND.search(text) or any(k in text for k in ("确认", "取消", "切换账号", "重试", "重新连接")):
        return None
    point = find_modal_pink_close_x(sample.frame)
    cx, cy = layout_of_frame(sample.frame).point_to_canvas((1090, 244), "center", v_anchor="center")
    if point and abs(point[0]-cx) <= 18 and abs(point[1]-cy) <= 16:
        return point
    return None


def delayed_return(io, minutes, classify, *, emit=print):
    """Never issue a second close, or navigate through a qualification restart."""
    from .gauntlet_daily_fsm import GauntletScreenState as Screen
    if type(minutes) is not int or minutes not in (10, 30, 60):
        return False
    first = conflict_target(io.read("phone_login"))
    if not first:
        raise Halt("phone_login_unverified")
    io.evidence("waiting", str(minutes))
    for left in range(minutes, 0, -1):
        emit(f"[擂台] 手机登录，{left} 分钟后尝试重新进入。停止任务可取消。")
        io.wait(60)
    for delay in (0, .35):
        io.wait(delay)
        current = conflict_target(io.read("phone_login_recheck"))
        if not current or any(abs(a-b)>6 for a,b in zip(current,first)):
            raise Halt("phone_login_changed")
    io.tap(current, "phone_close_failed")
    emit("[擂台] 已关闭顶号提示，正在核对返回页面。")
    switched = False
    tab_seen = False
    for _ in range(45):
        io.wait(2)
        sample = io.read("phone_return")
        require_clear(sample)
        page = classify(sample)
        if page.screen in (Screen.HOME_DUEL_CARD, Screen.RANKED_LOBBY,
                           Screen.ATTACK_SQUAD, Screen.BO5_RACE_RESULT,
                           Screen.ATTACK_RESULT_SUMMARY, Screen.CHALLENGE_OPPONENTS,
                           Screen.QUALIFICATION_SETUP, Screen.QUALIFICATION_RESULTS,
                           Screen.QUALIFICATION_INTRO):
            io.evidence("reconnected", page.screen.value)
            return True
        if page.screen is not Screen.UNKNOWN:
            raise Halt("phone_return_unexpected")
        if not switched:
            hit = recognize(io.context, "对决_切换多人标签", sample.frame)
            found = getattr(hit, "hit", False) is True
            if found and tab_seen:
                point = layout_of_frame(sample.frame).point_to_canvas((792, 671), "center", v_anchor="bottom")
                io.tap(point, "phone_tab_failed")
                switched = True
            tab_seen = found
    raise Halt("phone_return_timeout")


def resume_once(context, root, strategy_data, minutes, guard):
    import time
    from .gauntlet_budget import Budget
    from .gauntlet_daily_fsm import observe_gauntlet_screen
    from .gauntlet_guard import DailyGuard
    from .selection_runtime import frame_of, ocr_roi

    io = DailyGuard(context, frame_of, ocr_roi, time.sleep, root / "debug/gauntlet-guards")
    try:
        io.check()
        if guard.get("blue_tokens_decrease") or guard.get("stage", "").startswith(
                ("daily_", "ticket", "challenge_receipt", "refresh", "coin")):
            raise Halt("phone_transaction_review")
        budget = Budget(root / "config")
        budget.daily_count()
        budget.used("coin")
        budget.used("ticket")
        ready = delayed_return(io, minutes, lambda s: observe_gauntlet_screen(
            s.words, frame=s.frame, strategy_data=strategy_data, bgr=True),
            emit=lambda line: print(line, flush=True))
        return dict(minutes=minutes, status="ready" if ready else "disabled")
    except Halt as exc:
        return dict(minutes=minutes, status=exc.status, reason=exc.reason)
    except Exception as exc:
        return dict(minutes=minutes, status="error", reason=type(exc).__name__)
