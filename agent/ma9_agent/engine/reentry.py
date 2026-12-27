"""Recover a previous Android session using fresh screens before constructing the new job."""
from __future__ import annotations

import re
import time

from ..event_refill_budget import pending_event_refill
from ..screen_risk import CRITICAL
from .evidence import Risk
from .gateway import Effect, Verdict
from .ledger import StartBlocked

_MENUS = frozenset({
    "home", "daily_gallery", "loot_hub", "loot_garage", "daily_event_garage", "daily_cups_hub",
    "daily_hunt_hub", "condition_event_hub", "hub", "mp_hub", "garage", "menu", "lobby", "series",
    "season_overview", "season_stage", "garage_hub", "profile_hub", "career_hub", "club_hub",
})
_ACTIVE = frozenset({"race", "matching", "loading", "pause"})
_RESULT = frozenset({"solo_result", "standings", "rewards", "receipt", "dynamic_reward", "weekend_reward_card"})
_BLOCK = re.compile("是否|确认购买|确定购买|确认支付|确认充值|取消|输入密码|登录|重试|重新连接|账号|验证码")


def _menu(seen):
    """An arrow alone can belong to a start animation. Generic menus need a second anchor."""
    if (seen.page not in _MENUS or not seen.spec or seen.spec.hazard or seen.spec.modal
            or seen.read.provisional or seen.facts.get("guide") or seen.raw.level >= Risk.DIALOG
            or _BLOCK.search(seen.obs.text) or CRITICAL.search(seen.obs.text)):
        return False
    if seen.page == "menu":
        if re.search(r"开始|TOUCHDRIVE|获得了这些奖励|继续|正在匹配|载入|比赛结果|比赛奖励", seen.obs.text):
            return False
        return bool({"返回", "主页"} <= seen.read.controls.keys() or
                    seen.facts.get("subpage") not in (None, "menu.subpage") and seen.read.controls)
    return True


def _action(seen):
    if seen.page in _RESULT:
        target = seen.read.controls.get("继续")
        if target and target.label in ("继续", "下一步", "CONTINUE", "NEXT"):
            return "继续", Effect.CONTINUE
    if seen.page in ("triple_offer", "offer") and "错失机会" in seen.read.controls:
        return "错失机会", Effect.DISMISS
    return None


def _guard(host, entry):
    host.observer.check()
    if (host.ledger.current is not entry or getattr(host.context, "event_start_attempted", False)
            or pending_event_refill(host.data_root)):
        raise StartBlocked("仍有发车或补票操作待确认，未更改记录")


def resume_at_menu(host, *, emit_log=None, manual=False):
    """Never resume driving, start or buy on behalf of an interrupted session.

    Consume only explicit result continuations, then preserve the old start as used,
    with no inferred earnings. A tool request performs no game input.
    """
    entry = host.ledger.current
    if not entry:
        return False
    _guard(host, entry)
    if emit_log:
        emit_log("[上局核对] 正在检查游戏画面，不会重发上局")
    deadline = host.clock.monotonic() + 48
    previous = last_sent = None
    unknown = sends = repeats = 0
    for attempt in range(20):
        if host.clock.monotonic() >= deadline:
            break
        _guard(host, entry)
        seen = host.gateway.look(force_ocr=True, force_full=True)
        obs = seen.obs
        if not obs.complete or obs.ocr_reused or obs.reused_from is not None:
            previous = None
            continue
        if seen.page in _ACTIVE:
            raise StartBlocked("上局仍在比赛或加载，请先结束比赛并回到游戏菜单")
        if _menu(seen):
            if (previous and previous.page == seen.page and obs.seq > previous.obs.seq
                    and obs.at > previous.obs.at and not obs.apart(previous.obs)):
                _guard(host, entry)
                host.ledger.archive_interruption(entry, page=seen.page)
                host.journal("uncredited", job=entry.job, reason="user_session_reentered", page=seen.page)
                host.journal("stage_result", stage="transition", page=seen.page, cause="return_verified",
                             attempts=attempt+1, confirmed=True)
                host.gateway.foreign_input()
                if emit_log:
                    emit_log("[上局核对] 已回到菜单，上局已归档，不计局数和收益")
                return True
            previous = seen
            host.clock.sleep(.15)
            continue
        previous = None
        if seen.spec and seen.spec.hazard or CRITICAL.search(obs.text) or _BLOCK.search(obs.text):
            break
        if manual:
            raise StartBlocked("请先结束比赛和结算，回到游戏主页后再清除中断锁")
        if (action := _action(seen)) and sends < 8:
            signature = (seen.key, action[0])
            if signature == last_sent:
                repeats += 1
                if repeats >= 4:
                    break
            else:
                _guard(host, entry)
                delivery = host.gateway.press(*action)
                if delivery.verdict is not Verdict.SENT:
                    break
                last_sent, repeats, sends, unknown = signature, 0, sends+1, 0
        else:
            unknown += 1
            if unknown >= 5:
                break
        host.clock.sleep(.42)
    host.journal("stage_result", stage="business", cause="result_unverified", confirmed=False)
    raise StartBlocked("上局画面未确认，请回到游戏主页再启动，或在工具页清除中断锁")


def clear_interrupted(session, started, result_cls):
    from .host import Host

    host = Host(session.context, session.storage.bundle_root)
    closed = resume_at_menu(host, emit_log=session._emit_log, manual=True) if host.ledger.in_flight else False
    message = "已清除中断锁，上局未计收益" if closed else "没有待核对的中断记录"
    return result_cls(True, "clear_interrupted", "completed", message,
                      elapsed_s=time.monotonic()-started, report={"archived": closed, "starts_sent": 0})
