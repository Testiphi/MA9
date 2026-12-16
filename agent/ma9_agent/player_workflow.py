"""Local, synchronous checkpoints only. The caller owns mp.lock throughout."""
from contextvars import ContextVar
from datetime import datetime
import json
import re

from .mp_control import stopping
from .mp_stats import atomic_json

current = ContextVar("player_run", default=None)


def stage(name, **facts):
    state = current.get()
    if state is not None:
        state.update(stage=name, **facts)


def failure(context, root, state, reason):
    from .mp_runtime import _emit_mp_gui_log
    state.update(reason=str(reason)[:300], can_continue=False,
                 advice="请先核对当前页面、余额和上一局结算。确认没有待处理交易后回主页重试。")
    try:
        atomic_json(root / "debug/player-stop.json", state)
    except OSError:
        state["advice"] = "无法保存记录，请检查目录权限和磁盘空间。"
    _emit_mp_gui_log(context, f"{state['task']} · {state['stage']} 已停止（{state['reason']}）。{state['advice']}")


def preflight(context, root, task):
    from .runtime_config import RuntimeConfig
    stage("检查连接和画面")
    try:
        frame = context.tasker.controller.post_screencap().get(wait=True)
        height, width = frame.shape[:2]
    except Exception as exc:
        raise ValueError("截图失败，请重新连接模拟器") from exc
    if height < 720 or abs(width * 9 - height * 16) > 16 or (frame.max() < 8 and task not in ("持续运行", "开始唤醒")):
        raise ValueError(f"画面异常 {width}×{height}，请使用至少 1280×720 的 16:9 横屏并检查黑屏")
    if stopping(context):
        raise RuntimeError("用户停止")
    stage("检查运行数据")
    RuntimeConfig.load(root)
    path = root / "config/mp_car_selection_strategy.json"
    if task in ("持续运行", "里程碑刷满", "多人上") and path.exists():
        stage("检查个人车单")
        try:
            doc = json.loads(path.read_text("utf8"))
            if (not isinstance(doc, dict) or doc.get("schema_version") != 1
                    or not isinstance(doc.get("leagues"), dict) or not doc["leagues"]
                    or not all(isinstance(v, list) and all(isinstance(x, str) for x in v)
                               for v in doc["leagues"].values())):
                raise ValueError
        except (ValueError, OSError) as exc:
            raise ValueError("个人车单无法读取，请用车单编辑器检查配置或恢复备份") from exc
    from .gauntlet_trial import PROFILE
    trial = root / "config" / PROFILE
    if trial.exists():
        cfg = json.loads(trial.read_bytes())
        if cfg.get("enabled") is True and cfg.get("day", "") < datetime.now().date().isoformat():
            from .mp_runtime import _emit_mp_gui_log
            _emit_mp_gui_log(context, "限时跑法已过期，恢复原有跑法。")
    stage("核对游戏页面")


class DailyArena:
    def __init__(self, context, root, runner, day):
        self.context, self.root, self.runner, self.day = context, root, runner, day
        def get(key, field="enabled"):
            return ((context.get_node_data("持续_" + key) or {}).get("attach") or {}).get(field)
        self.enabled = get("定时") is True
        if not self.enabled:
            return
        self.clock = get("时间", "clock")
        if not isinstance(self.clock, str) or not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", self.clock):
            raise ValueError("下防时间无效")
        self.attack = get("进攻") is True
        self.submit = get("提交") is True
        self.path = root / "debug/scheduled-arena" / (day.isoformat() + ".json")
        if self.path.exists():
            self._check_existing()

    def _check_existing(self):
        old = json.loads(self.path.read_text(encoding="utf8"))
        if old.get("status") != "returned":
            raise RuntimeError("今日擂台记录未确认，请人工核对，不会自动重试")
        self.enabled = False

    def check(self, goal, now=None):
        if not self.enabled:
            return False
        now = now or datetime.now()
        if stopping(self.context) or now.date() != self.day:
            raise RuntimeError("已停止或日期切换，请核对每日进度")
        if now.strftime("%H:%M") < self.clock:
            return False
        if self.path.exists():
            self._check_existing()
            return False
        from .navigation import recover_navigation
        from .mp_runtime import _emit_mp_gui_log
        record = dict(started=now.isoformat(), scheduled=self.clock, resume=goal,
                      attack=self.attack, submit=self.submit, status="pending")
        stage("定时下防", evidence=str(self.path.relative_to(self.root)))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("x", encoding="utf8") as out:
            json.dump(record, out)
        try:
            _emit_mp_gui_log(self.context, "已到下防时间，开始核对擂台进度")
            if stopping(self.context) or not recover_navigation(self.context, self.root, "gauntlet"):
                raise RuntimeError("无法确认擂台入口")
            if stopping(self.context):
                raise RuntimeError("用户停止")
            summary = self.runner(self.context, self.root, dict(
                mode="sandbag_daily", allow_start_race=True, defense_only=not self.attack,
                allow_submit_qualification=self.submit, prefer_revenge=False,
                daily_blue_tickets=False, allow_coin_refresh=False, max_steps=240 if self.attack else 40))
            record.update(result=summary.status, reason=summary.stop_reason)
            if summary.status not in {"stop_daily_done", "stop_no_tickets", "stop_hold_qualified"}:
                raise RuntimeError(f"擂台停止 {summary.status} {summary.stop_reason}")
            if (stopping(self.context) or datetime.now().date() != self.day
                    or not recover_navigation(self.context, self.root, goal) or stopping(self.context)):
                raise RuntimeError("擂台结束，无法安全返回原任务")
            record["status"] = "returned"
            self.enabled = False
            _emit_mp_gui_log(self.context, f"擂台结束（{summary.stop_reason}），返回原任务复核余额")
            return True
        except Exception as exc:
            record.update(status="halted", error=str(exc)[:300])
            raise
        finally:
            record["ended"] = datetime.now().isoformat()
            atomic_json(self.path, record)


def duel_schedule(now, hour, minute):
    """Pick the local wall time in this CN duel day (08:00 Beijing = midnight UTC)."""
    from datetime import timezone
    if type(hour) is not int or type(minute) is not int or not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError("下防时间无效")
    day = now.astimezone(timezone.utc).date()
    due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    due += day - due.astimezone(timezone.utc).date()
    if due.astimezone(timezone.utc).date() != day:
        raise ValueError("定时时间与当前时区的擂台刷新时间冲突")
    return day, due


def scheduled_duel(context, root, execute, *, clock=datetime.now, waiter=None):
    """One explicit queue invocation. No background jobs or automatic retries."""
    from datetime import timezone
    from .mp_control import wait_or_stop
    from .mp_runtime import _emit_mp_gui_log
    def value(label, key, default):
        node = context.get_node_data("对决_配置_" + label) or {}
        return (node.get("attach") or {}).get(key, default)

    if not hasattr(context, "get_node_data"):
        return execute()
    scheduled = value("定时下防", "scheduled", False)
    confirmed_only = value("定时下防", "confirmed_only", False)
    if (type(scheduled) is not bool or type(confirmed_only) is not bool
            or (confirmed_only and not scheduled)):
        raise ValueError("定时下防与保票选项无效，未执行擂台")
    if not scheduled:
        return execute()
    hour, minute = value("下防小时", "hour", 20), value("下防分钟", "minute", 0)
    now = clock()
    day, due = duel_schedule(now, hour, minute)
    path = root / "debug/scheduled-duel" / (day.isoformat() + ".json")
    if path.exists():
        saved = json.loads(path.read_text("utf8"))
        if saved.get("status") == "completed":
            _emit_mp_gui_log(context, "本游戏日已执行定时擂台，跳过重复任务")
            return True
        raise RuntimeError("本游戏日擂台已有中断记录，请核对现场后切换为手动执行")
    stage("等待定时下防", evidence=str(path.relative_to(root)))
    _emit_mp_gui_log(context, f"擂台计划时间 {due:%m-%d %H:%M}，停止任务即可取消")
    while not stopping(context):
        now = clock()
        if now.astimezone(timezone.utc).date() != day:
            raise RuntimeError("已跨擂台刷新时间，本次计划取消")
        if now >= due:
            break
        (waiter or wait_or_stop)(context, min(15, (due-now).total_seconds()))
    if stopping(context):
        return False
    record = dict(scheduled=due.isoformat(), started=now.isoformat(), status="pending",
                  game_day=day.isoformat(), delay_seconds=int((now-due).total_seconds()),
                  confirmed_only=confirmed_only)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf8") as out:
        json.dump(record, out)
    try:
        if stopping(context):
            return False
        ok = execute() and not stopping(context)
        record["status"] = "completed" if ok else "halted"
        return ok
    finally:
        if record["status"] == "pending":
            record["status"] = "halted"
        record["finished"] = clock().isoformat()
        record["reason"] = (current.get() or {}).get("reason", "请核对擂台日志")
        atomic_json(path, record)
