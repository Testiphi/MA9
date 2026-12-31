"""Recover a previous Android session using fresh screens before constructing the new job."""
from __future__ import annotations

import re
import time

import cv2

from ..event_refill_budget import pending_event_refill
from ..screen_risk import CRITICAL
from .common_pages import _hud
from .evidence import Risk, purchase_visual
from .gateway import Effect, Verdict
from .ledger import StartBlocked
from .menu_evidence import navigation_blocked

_MENUS = frozenset({
    "home", "daily_gallery", "loot_hub", "loot_garage", "daily_event_garage", "daily_cups_hub",
    "daily_hunt_hub", "condition_event_hub", "hub", "mp_hub", "garage", "menu", "lobby", "series",
    "season_overview", "season_stage", "garage_hub", "profile_hub", "career_hub", "club_hub", "detail",
})
_ACTIVE = frozenset({"race", "matching", "loading", "pause"})
_RESULT = frozenset({"solo_result", "standings", "rewards", "receipt", "dynamic_reward", "weekend_reward_card"})
_BLOCK = re.compile("是否|确认购买|确定购买|确认支付|确认充值|取消|输入密码|登录|重试|重新连接|账号|验证码")
_PLAYING = re.compile(r"正在匹配|正在搜寻对手|等待其他玩家|载入中|正在载入|正在加载|加载中|继续比赛|MATCHMAKING|LOADING")


def _menu(seen):
    """An arrow alone can belong to a start animation. Generic menus need a second anchor."""
    if (seen.page not in _MENUS or not seen.spec or navigation_blocked(seen)
            or seen.read.provisional or seen.facts.get("guide") or seen.raw.level >= Risk.DIALOG
            or seen.risk.level != Risk.CLEAR or seen.facts.get("price")
            or _BLOCK.search(seen.obs.text) or CRITICAL.search(seen.obs.text)):
        return False
    if seen.page == "detail":
        return not purchase_visual(seen.obs.frame) and "返回" in seen.read.controls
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
    if entry is not None:
        host.ledger.check_inherited(entry)
    if (host.ledger.current is not entry or getattr(host.context, "event_start_attempted", False)
            or pending_event_refill(host.data_root)):
        raise StartBlocked("仍有发车或补票操作待确认，未更改记录")


def resume_at_menu(host, *, emit_log=None, manual=False, verify_only=False):
    """Never resume driving, start or buy on behalf of an interrupted session.

    Consume only explicit result continuations, then preserve the old start as used,
    with no inferred earnings. A tool request performs no game input.
    """
    entry = host.ledger.current
    if not entry and not verify_only:
        return False
    _guard(host, entry)
    if emit_log:
        emit_log("[上局核对] 正在检查游戏画面，不会重发上局")
    # A new job can start on a different mode's page. Reuse the same capture,
    # gateway and ledger, then return the observer to its original page pack.
    original = host.observer.catalog
    try:
        if registry := getattr(host, "registry", None):
            host.observer.catalog = registry.catalog_for(None, root=host.root, data_root=host.data_root,
                                                         read_line=host.read_line, read_part=host.read_part)
        return _recover(host, entry, emit_log, manual, verify_only)
    finally:
        host.observer.catalog = original
        host.gateway.foreign_input()


def _still(previous, seen):
    if (not previous or previous.page != seen.page or seen.obs.seq <= previous.obs.seq
            or seen.obs.at <= previous.obs.at or seen.obs.apart(previous.obs)):
        return False
    if seen.page in _MENUS and seen.page != "detail":
        return True
    if previous.key != seen.key or previous.obs.frame.shape != seen.obs.frame.shape:
        return False
    # A stopped detail screen can animate the car. Compare its fixed controls.
    a, b = (cv2.resize(s.obs.frame, (80, 45), interpolation=cv2.INTER_AREA) for s in (previous, seen))
    delta = cv2.absdiff(a, b).max(axis=2)
    if seen.page == "detail":
        return float((delta[:9] > 18).mean()) < .10 and float((delta[-9:] > 18).mean()) < .10
    return float((delta > 18).mean()) < .08


def _recover(host, entry, emit_log, manual, verify_only):
    deadline = host.clock.monotonic() + 48
    previous = last_sent = None
    unknown = sends = repeats = 0
    for attempt in range(20):
        if host.clock.monotonic() >= deadline:
            break
        _guard(host, entry)
        seen = host.gateway.look(force_ocr=True, force_full=True)
        obs = seen.obs
        if not obs.complete or obs.ocr_reused or obs.reused_from is not None or obs.frame is None:
            previous = None
            continue
        if (seen.page in _ACTIVE or _ACTIVE.intersection(seen.note.removeprefix("conflict:").split(","))
                or _PLAYING.search(obs.text.upper()) or obs.once(_hud)):
            raise StartBlocked("上局仍在比赛或加载，请先结束比赛并回到游戏菜单")
        if seen.note.startswith("reader_error:"):
            break
        if (manual and not verify_only) or _menu(seen):
            if _still(previous, seen):
                _guard(host, entry)
                if entry is None:
                    return False  # Stale Android marker, but the menu was still verified.
                page = seen.page or "unknown"
                host.ledger.archive_interruption(entry, page=page)
                host.journal("uncredited", job=entry.job, reason="user_session_reentered", page=page)
                host.journal("stage_result", stage="transition", page=page, cause="return_verified",
                             attempts=attempt+1, confirmed=True)
                if emit_log:
                    emit_log("[上局核对] 上局已归档，不计局数和收益")
                return True
            previous = seen
            host.clock.sleep(.15)
            continue
        previous = None
        if verify_only or seen.spec and seen.spec.hazard or CRITICAL.search(obs.text) or _BLOCK.search(obs.text):
            break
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


def verify_interrupted_at_menu(session, started, result_cls):
    """Automatic reentry requires two fresh safe menu frames, even for a stale host marker."""
    from .host import Host

    host = Host(session.context, session.storage.bundle_root)
    closed = resume_at_menu(host, emit_log=session._emit_log, manual=False, verify_only=True)
    return result_cls(True, "verify_interrupted_at_menu", "completed", "已核验游戏菜单，上局无待结算记录",
                      elapsed_s=time.monotonic()-started,
                      report={"archived": closed, "menu_verified": True, "starts_sent": 0})


def clear_interrupted(session, started, result_cls):
    from .host import Host

    host = Host(session.context, session.storage.bundle_root)
    closed = resume_at_menu(host, emit_log=session._emit_log, manual=True) if host.ledger.in_flight else False
    message = "已清除中断锁，上局未计收益" if closed else "没有待核对的中断记录"
    return result_cls(True, "clear_interrupted", "completed", message,
                      elapsed_s=time.monotonic()-started, report={"archived": closed, "starts_sent": 0})
