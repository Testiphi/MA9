"""Maintenance evidence shared by live observations and the Android wait loop."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from functools import wraps
import logging
from pathlib import Path
import re
import time
from typing import Mapping
import unicodedata

from .account_memo_boundaries import beijing, read_json, resolve_account_memo_path, write_json

CODE = "server_maintenance"
MESSAGE = "[维护感知] 检测到服务器处于停服维护/公告态，立即停止操作并交由宿主维护轮询"
_CLOCK = re.compile(r"(?<!\d)(凌晨|上午|中午|下午|晚上)?(\d{1,2})(?::(\d{2})|[点时](?:(\d{1,2})分?|半)?)(?!\d)")
_DELAY = re.compile(r"(?:延长|推迟|延迟|顺延|延期)(?:开服时间)?(?:至|到|为)[:为]?$")
_OPEN = re.compile(r"(?:开服|开启服务器|开放服务器|恢复登录|维护结束|恢复服务)")
_HEAD = re.compile(r"系统公告|维护公告|更新公告|公告|温馨提示|尊敬的(?:各位)?车手")
_STRONG = re.compile(r"服务器(?:暂时|当前|目前)?(?:未开启|尚未开放|未开放|暂未开放|尚未开启|已关闭|关闭中)"
                     r"|暂未开服|尚未开服|停机维护|例行维护|更新维护|正在维护|维护中|停服维护|更新期间无法登录")
_PROMO = re.compile(r"礼包|充值|购买(?:至尊|传奇)?通行证|通行证购买|特惠|限时折扣|立即购买|超值优惠")
_FALSE = re.compile(r"维护已(?:经)?结束|维护结束[啦了]|已(?:经)?开服|已恢复正常|不停服|无需停服|车辆维护|赛道维护")
_RACING = {"racing", "race", "driving", "drive", "hud"}
_COMMERCIAL = {"offer", "promotion", "shop", "purchase", "store"}
_LOGIN = {"login", "title", "startup", "splash", "notice", "announcement", "maintenance_notice"}


@dataclass(frozen=True)
class MaintenanceMatch:
    active: bool = False
    kind: str = ""
    reason: str = ""
    estimated_open_hhmm: str | None = None
    matched_terms: tuple[str, ...] = ()


def _text(words):
    if isinstance(words, (str, Mapping)) or hasattr(words, "text"):
        words = (words,)
    parts = []
    for word in words or ():
        value = word.get("text") if isinstance(word, Mapping) else getattr(word, "text", word)
        if isinstance(value, str):
            parts.append(value)
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", "".join(parts)))


def _hhmm(match):
    period, h, colon, chinese = match.groups()
    hour, minute = int(h), int(colon or chinese or (30 if match[0].endswith("半") else 0))
    if period and not 1 <= hour <= 12:
        return None
    if period in ("下午", "晚上") or period == "中午" and hour <= 6:
        hour = hour % 12 + 12
    elif period in ("凌晨", "上午") and hour == 12:
        hour = 0
    if hour < 24 and minute < 60:
        return f"{hour:02d}:{minute:02d}"
    return None


def _estimate(text):
    candidates = []
    previous = None
    for hit in _CLOCK.finditer(text):
        before, after = text[:hit.start()], text[hit.end():]
        span = previous and re.fullmatch(r"[-~—–至到]+", text[previous.end():hit.start()])
        evidence = text[previous.start():hit.end()] if span else hit[0]
        if _DELAY.search(before):
            rank = 5
        elif re.match(r"(?:左右|后)?(?:正式|重新)?(?:开服|恢复登录|开放服务器|维护结束)", after):
            rank = 4
        elif re.search(r"(?:预计|开服时间|维护结束时间|预计开服)[为在:约]*$", before) and not re.match(
                r"[-~—–至到]|开始|停服|进行|关闭|维护开始", after):
            rank = 3
        elif span:
            rank = 2
        elif (hit[1] or "点" in hit[0]) and not re.match(r"[-~—–至到]|开始|停服|进行", after):
            rank = 1
        else:
            rank = 0
        if rank:
            candidates.append((rank, _hhmm(hit), evidence))
        previous = hit
    if not candidates:
        return None, ""
    best = max(c[0] for c in candidates)
    choices = {value: evidence for rank, value, evidence in candidates if rank == best}
    if len(choices) == 1:
        return next(iter(choices.items()))
    return None, ""


def detect_maintenance_state(words_or_text, page_name="") -> MaintenanceMatch:
    page = str(page_name or "").lower()
    text = _text(words_or_text)
    if page in _RACING or page in _COMMERCIAL or _PROMO.search(text) or _FALSE.search(text):
        return MaintenanceMatch()
    if not re.search(r"维护|停服|开服|服务器|更新期间无法登录", text):
        return MaintenanceMatch()
    if re.search(r"(?:车手名|昵称|赛事名|玩家名|活动名)[:称]|(?:维护中|例行维护|停服维护)(?:杯|挑战赛|锦标赛)", text):
        return MaintenanceMatch()
    strong, heading = _STRONG.search(text), _HEAD.search(text)
    core = re.findall(r"停服|停机|维护|更新期间无法登录", text)
    server = re.search(r"服务器|全服", text)
    opening = _OPEN.search(text)
    blocked = re.search(r"无法登录|无法进入|连接断开|断开连接|稍后再试|重新登录|连接中断", text)
    if page in {"standings", "ranking", "leaderboard", "profile", "matching"} and not (heading or blocked):
        return MaintenanceMatch()
    estimate, evidence = _estimate(text)
    panel = bool(heading or page in _LOGIN)
    score = 4 if strong else 0
    if core:
        score += 2 + 2 * bool(server or blocked or opening or estimate) + int(panel)
    if "开服时间" in text and (server or blocked or panel) and not re.search(r"活动|新区|新服|庆典|奖励", text):
        score += 4
    if score < 4:
        return MaintenanceMatch()
    kind = "maintenance_notice" if panel else ("server_kick" if blocked else "server_closed")
    terms = [m[0] for m in (heading, strong, server, blocked, opening) if m] + core
    if evidence and estimate:
        terms.append(evidence)
    reason = "检测到游戏停服维护公告" if panel else "检测到服务器停服维护"
    if estimate:
        reason += f"（预计 {estimate} 开服）"
    return MaintenanceMatch(True, kind, reason, estimate, tuple(dict.fromkeys(terms)))


def _signal_path(data_dir):
    return resolve_account_memo_path(data_dir).with_name("maintenance_signal.json")


def write_maintenance_signal(match: MaintenanceMatch, data_dir=None) -> Path:
    path = _signal_path(data_dir)
    write_json(path, dict(schema_version=1, **asdict(match), detected_at=beijing().isoformat(timespec="seconds")))
    return path


def clear_maintenance_signal(data_dir=None):
    path = _signal_path(data_dir)
    if read_json(path).get("active") is True:
        write_maintenance_signal(MaintenanceMatch(), data_dir)


class MaintenanceWatch:
    """One sequence per Observer. Replayed frames are never independent votes."""

    def __init__(self, owner=None):
        root = getattr(owner, "data_root", None)
        self.data_dir = root if isinstance(root, (Path, str)) else None
        self.pending = None
        self.confirmed = False

    def verify(self, observer, shot, seen):
        from .evidence import Sighting

        # An ROI can omit a racing HUD or a commercial banner. Re-evaluate the
        # original capture in full before registering even the first vote.
        if (observer.last_roi_mode == "roi" and seen.complete and not seen.obs.ocr_reused
                and detect_maintenance_state(seen.obs.text, seen.page).active):
            seen = observer._read_full(shot)
        if self.observe(seen, observer.last_roi_mode == "full"):
            return Sighting(replace(seen.obs, complete=False), risk=seen.risk, raw=seen.raw, note="maintenance_pending")
        return seen

    def observe(self, seen, full):
        from .observer import Stopped
        from .evidence import Risk

        obs = seen.obs
        if not obs.seq or not obs.complete or obs.ocr_reused or obs.reused_from is not None:
            self.pending = None
            return False
        text = obs.text
        match = detect_maintenance_state(text, seen.page)
        if not match.active:
            self.pending = None
            if (full and seen.page in ("home", "main_menu") and not seen.read.provisional
                    and seen.risk.level == seen.raw.level == Risk.CLEAR
                    and not (seen.spec and (seen.spec.modal or seen.spec.hazard))
                    and not re.search(r"维护|公告|停服|未开放|未开服|无法登录", text)):
                clear_maintenance_signal(self.data_dir)
            return False
        previous = self.pending
        self.pending = obs.seq, match
        if not previous or previous[0] + 1 != obs.seq:
            return True
        if not match.estimated_open_hhmm and previous[1].estimated_open_hhmm:
            match = previous[1]
        self.confirmed = True
        write_maintenance_signal(match, self.data_dir)
        logging.getLogger(__name__).warning(MESSAGE)
        raise Stopped(CODE)


def run_campaign(campaign, host, bounded, seconds):
    """Restore the cause after Campaign consumes Stopped and reconciles its ledger."""
    report = campaign.run(seconds=seconds)
    watch = getattr(getattr(host, "observer", None), "maintenance", None)
    if not isinstance(watch, MaintenanceWatch) or not watch.confirmed:
        return report
    bounded.mirror.log(MESSAGE)
    bounded.terminal_result = CODE
    return replace(report, status="halted", reason=CODE)


def android_job(execute, *args, **kwargs):
    """Stop before a mode-specific formatter can interpret a halt as retryable."""
    from .observer import Stopped

    summary = execute(*args, **kwargs)
    if getattr(summary, "status_code", None) == CODE:
        raise Stopped(CODE, summary)
    return summary


def android_maintenance(run):
    from .observer import Stopped

    @wraps(run)
    def task(session, task_id, opts, started, result_cls):
        try:
            return run(session, task_id, opts, started, result_cls)
        except Stopped as exc:
            if not exc.args or exc.args[0] != CODE:
                raise
            report = dict(status_code=CODE, reason=CODE, terminal=CODE)
            if len(exc.args) > 1:
                summary = exc.args[1]
                report.update(starts_sent=summary.starts_sent, race_in_flight=summary.race_in_flight,
                              completed_rounds=summary.booked_rounds)
            return result_cls(False, task_id, CODE, MESSAGE, CODE, time.monotonic() - started, report)
    return task
