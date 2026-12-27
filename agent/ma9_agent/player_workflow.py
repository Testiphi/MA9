"""Local, synchronous checkpoints only. The caller owns mp.lock throughout."""
from contextvars import ContextVar
from datetime import datetime
import json
import re

from .mp_control import stopping
from .mp_stats import atomic_json

current = ContextVar("player_run", default=None)
# UI only. Never add presentation bookkeeping to a saved stop report.
reported_stop = ContextVar("player_reported_stop", default=None)


# Display only. The state machine, stop files and accounting logic keep their raw codes.
STOP_MESSAGES = {
    "stop_no_tickets": ("正常停止", "对决券已用完"),
    "stop_daily_done": ("完成", "本次擂台任务已完成"),
    "stop_saved_tickets": ("正常停止", "未找到符合条件的下防，已保留剩余对决券"),
    "attack_lineup:edge_changed": ("出现异常", "选车列表滑动后未能对齐，已停止选车"),
    "attack_lineup:fingerprint_changed": ("出现异常", "选车列表画面未稳定，已停止选车"),
    "opponent_profile_unverified": ("出现异常", "未能核实对手的五辆车"),
    "qualification_restart_cost_or_progress_unverified": ("出现异常", "未能确认资格赛重开费用或当前进度"),
    "unknown_max_rank": ("出现异常", "未能确认该车的国服满改分"),
    "rating_unverified": ("出现异常", "未能核实当前车辆的性能分"),
    "stop_hold_qualified": ("正常停止", "已保留资格赛进度，尚未进组"),
    "stop_dry_run_ready": ("正常停止", "已到本次设置的停止位置"),
    "stop_handoff_critical": ("出现异常", "任务中断，请检查当前页面"),
    "stop_safety_blocked": ("出现异常", "未通过安全检查，已暂停操作"),
    "stop_runtime_error": ("出现异常", "运行中断，请检查本地记录"),
    "max_steps_reached": ("出现异常", "已达操作步数上限，尚未确认任务完成"),
    "stopped": ("正常停止", "任务已停止"),
    "tasker_stopping": ("正常停止", "已按要求停止任务"),
    "completed": ("完成", "任务已完成"),
    "dry_run_ready": ("完成", "选车预演完成，未开赛"),
    "stopped_target_reached": ("完成", "已达到设定目标"),
    "account_conflict": ("出现异常", "账号冲突，请核对登录设备和本局状态"),
    "popup_handoff:concurrent_login": ("出现异常", "账号冲突，请核对登录设备和本局状态"),
    "account_or_network_interruption": ("出现异常", "账号或网络连接中断，请核对当前状态"),
    "daily_already_complete": ("完成", "今天的擂台日常已完成"),
    "ranked_lobby_observed": ("完成", "已确认资格赛进组"),
    "qualification_season_ended": ("正常停止", "赛季已结束，未取得本期资格，已停止重试"),
    "daily_gloves_target_reached": ("完成", "今日手套已达标（{count}/22）"),
    "season_end_buffer": ("正常停止", "赛季即将结束，已停止挑战"),
    "no_eligible_weak_defense": ("正常停止", "未找到符合条件的下防，已保留剩余对决券"),
    "qualifier_hold_preserve_unsubmitted": ("正常停止", "已保留资格赛进度，尚未进组"),
    "hold_time_invalid": ("出现异常", "进组时间无效，请核对北京时间设置"),
    "hold_window_missed": ("正常停止", "已错过本次进组时间，未提交资格赛"),
    "hold_result_unverified": ("出现异常", "未能核实五场资格赛成绩，未提交进组"),
    "hold_submit_unverified": ("出现异常", "未能确认是否已进组，请核对资格赛结果，勿重复提交"),
    "hold_clock_changed": ("出现异常", "系统时间发生变化，已取消本次进组"),
    "qualification_submit_blocked_by_policy": ("正常停止", "未开启资格赛进组，已保留进度"),
    "tickets_exhausted_0": ("正常停止", "对决券已用完，未购票"),
    "event_no_available_car": ("正常停止", "本期没有能确认符合参赛条件且有余油的车"),
    "event_no_recommended_car": ("正常停止", "未找到性能分超过满改分 90% 的可用车"),
    "selection_failed:no_playable_car_found": ("正常停止", "未找到符合条件的可用车"),
    "selection_failed:position_obstructed": ("出现异常", "车辆列表被遮挡或筛选已变化，请检查画面"),
    "selection_failed:position_detail_changed": ("出现异常", "车型或性能分已变化，未开赛"),
    "opponent_inspection_not_opened": ("出现异常", "未能打开对手资料页"),
    "race_button_unverified": ("出现异常", "未能确认开赛按钮，请核对本轮进度"),
    "early_finish_label_unverified": ("出现异常", "未能确认提前结束提示，请核对本轮进度"),
    "series_return_timeout": ("出现异常", "等待返回对决页面超时，请核对结算"),
    "passive_screen:blueprint_reveal": ("出现异常", "停留在奖励展示页，已暂停操作"),
    "reward_changed": ("出现异常", "奖励页按钮已变化，未继续点击"),
    "daily_price_unverified": ("出现异常", "未能核实对决券报价，请核对蓝币和点券"),
    "coin_pending_review": ("出现异常", "金币刷新待核账，请先核对余额"),
    "daily_ticket_pending_review": ("出现异常", "购票记录待核账，请先核对余额和对决券"),
    "blue_tokens_decreased": ("出现异常", "蓝币读数下降，请核对余额和消费记录"),
    "race_start_blocked_by_policy": ("正常停止", "当前设置不允许开赛"),
    "attack_breakpoint": ("正常停止", "已到本次进攻的停止位置"),
    "race_breakpoint": ("正常停止", "已到本场比赛的停止位置"),
    "lineup_verified": ("完成", "阵容核对完成"),
    "inspection_boundary": ("正常停止", "已到本次检查的停止位置"),
    "mp_goals_pending": ("正常停止", "多人里程碑尚未刷满，未开始刷金币"),
    "mp_goals_unverified": ("出现异常", "未能核实多人里程碑，未开始刷金币"),
    "mp_no_open_events": ("正常停止", "当前没有开放的多人赛事，未开始刷金币"),
    "daily_loot_unavailable": ("出现异常", "未找到每日车辆战利品，请核对赛事列表"),
    "daily_loot_card_unverified": ("出现异常", "找到了战利品卡，但未能连续核实零票标记，未发车"),
    "daily_reset_pending": ("出现异常", "跨日赛事仍在结算，未重启游戏"),
    "daily_gallery_incomplete": ("出现异常", "未能从左到右连续核对至少十张赛卡，未重启游戏"),
    "daily_restart_used": ("出现异常", "今日已尝试刷新战利品，不再重启游戏"),
    "daily_restart_unverified": ("出现异常", "未能核实同一客户端和重连余额，已停止刷新"),
    "daily_recovery_unverified": ("出现异常", "未能确认每日赛事或余额，已停止恢复"),
    "garage_reset_unverified": ("出现异常", "未能确认选车列表已复位，已停止选车"),
    "garage_detail_unverified": ("出现异常", "未能确认车辆详情，已停止扫描"),
    "garage_return_unverified": ("出现异常", "未能确认已返回原车库位置，已停止扫描"),
    "garage_detail_guard": ("出现异常", "发现弹窗、消费风险或余额异常，已停止扫描"),
    "season_mp_showdown_mismatch": ("出现异常", "当前为多人周末对决，未进入周末爆冲"),
    "nav_balance_decreased": ("出现异常", "检测到余额下降，已停止操作"),
    "unexpected_purchase_prompt_during_settle": ("出现异常", "开包出现消费提示，已停止操作"),
    "unexpected_purchase_prompt_in_treasure": ("出现异常", "寻宝出现消费提示，已停止操作"),
    "insufficient_random_coins": ("正常停止", "寻宝随机币不足，已停止投币"),
    "webhook_send_failed": ("出现异常", "推送发送失败，请检查推送地址与网络"),
    "selection_recognition_uncertain": ("出现异常", "选车页存在识别不明，已停止等待复核"),
    "suspected_start_no_resend": ("出现异常", "疑似已发车且未核实结算，禁止重发"),
    "pack_recovery_already_settled": ("正常停止", "原局卡包已完成续收，无需重复记账"),
    "pack_recovery_already_attempted": ("出现异常", "原局卡包已尝试点击继续，请人工核对画面"),
    "races_target_reached": ("完成", "已达设定已结算局数，停止轮转"),
    "finish_requested": ("正常停止", "已按在途收尾要求停机，未预留新局"),
    "deadline_in_flight_drained": ("正常停止", "在途比赛已收尾，到时未预留新局"),
    "cycle_target_reached": ("完成", "已达目标局数，不再预留下一局"),
    "cycle_finish_requested": ("正常停止", "已请求在途收尾，不再预留下一局"),
    "cycle_emergency_stop": ("出现异常", "轮转触发急停，已停止发车"),
    "gallery_risk": ("出现异常", "赛事列表出现疑似价格或确认提示，已停止滑动"),
    "gallery_uncertain": ("出现异常", "未能识别赛事列表，已停止滑动"),
    "loot_hub_unreadable": ("出现异常", "无法识别战利品详情或选车入口"),
    "loot_entry_unconfirmed": ("出现异常", "点击进入后未识别到战利品详情"),
    "loot_detail_unconfirmed": ("出现异常", "车辆详情未读全，请检查性能、油量和辅助驾驶开关"),
    "loot_ticket_not_free": ("出现异常", "未能核实本场为 0 票，已停在赛事详情页"),
    "loot_selection_unconfirmed": ("出现异常", "战利品卡片已定位，未能核实活动标题或入口"),
    "loot_car_mismatch": ("出现异常", "两次读取的车辆数据不一致，已保留车辆详情页"),
    "start_not_ready": ("出现异常", "发车条件未核实，请检查车况、余额和票价"),
    "daily_event_unavailable": ("出现异常", "未能从赛事列表进入目标赛事"),
}
_UNKNOWN = ("出现异常", "未能确认任务安全完成，请核对当前页面")
_MODULES = {"战利品": "车辆战利品", "多人中": "试驾挑战（多人中）", "多人右": "周末对决（多人右）",
            "试驾挑战": "试驾挑战（多人中）", "周末对决": "周末对决（多人右）", "N74": "N74称霸",
            "特赛": "特殊赛事", "周末爆冲": "周末爆冲（赛季）", "每日条件赛": "条件赛事", "每日条件赛事": "条件赛事"}


def stop_message(reason, *, status=None, default=None):
    """Prefer the specific reason over a wrapper status, even after a scheduled interruption."""
    raw = str(reason or "").strip()
    codes = re.findall(r"[a-z][a-z0-9_]*(?::[a-z0-9_]+)*(?:/[0-9_]+[a-z_]*)?", raw)
    for token in reversed(codes):
        gloves = re.fullmatch(r"daily_gloves_target_reached:(\d+)/22", token)
        if gloves:
            level, message = STOP_MESSAGES["daily_gloves_target_reached"]
            return level, message.format(count=gloves[1])
        if re.fullmatch(r"tickets_exhausted_0/\d+_never_buy_tickets", token):
            return STOP_MESSAGES["tickets_exhausted_0"]
        code = token.removeprefix("selection_failed:") if token not in STOP_MESSAGES else token
        if code in STOP_MESSAGES and "{" not in STOP_MESSAGES[code][1]:
            return STOP_MESSAGES[code]
    if status in STOP_MESSAGES and "{" not in STOP_MESSAGES[status][1]:
        return STOP_MESSAGES[status]
    if default:
        return "出现异常", default
    if re.search(r"[\u4e00-\u9fff]", raw):
        return "出现异常", re.sub(r"^(?:\w*Error|Halt|Refused)\s+", "", raw)
    return _UNKNOWN


def gui_line(module, conclusion, detail="", *, level=None):
    prefix = f"[{level}] " if level else ""
    module = _MODULES.get(module, module) or "MA9"
    body = str(conclusion).strip()
    return f"{prefix}[{module}] {body}" + (f" · {detail}" if detail else "")


def gui_stop(module, reason, detail="", *, status=None, default=None):
    level, message = stop_message(reason, status=status, default=default)
    return gui_line(module, message, detail, level=level)


def gui_display(text):
    """Format legacy progress calls as well as explicitly levelled messages."""
    text = " ".join(str(text).splitlines()).strip().replace(" | ", " · ")
    if text.startswith(("[完成] [", "[正常停止] [", "[出现异常] [")):
        return text
    tag = re.match(r"^\[([^\]]+)\]\s*", text)
    if tag:
        return gui_line(tag[1], text[tag.end():])
    module, sep, body = text.partition(" · ")
    if sep and module in ("开始唤醒", "模式导航", "华为端", "擂台", "里程碑刷满", "三项轮转", "多人上", "多人中", "多人右",
                          "试驾挑战", "周末对决", "车辆战利品", "战利品", "N74", "N74称霸", "寻车赛事",
                          "特赛", "特殊赛事", "周末爆冲", "条件赛事", "每日条件赛", "狂飙寻宝", "免费福利",
                          "日常收尾", "推送测试"):
        return gui_line(module, body)
    state = current.get() or {}
    return gui_line(state.get("task", "MA9"), text)


def stage(name, **facts):
    state = current.get()
    if state is not None:
        state.update(stage=name, **facts)


def _stop_advice(reason):
    # Both manual and scheduled runs retain the raw code, sometimes after a status prefix.
    for codes, hint in (
        (("补满结果与预期不符", "满票提示和扣款", "扣款待核对", "待核对补票", "票券提示与账本"),
         "请核对活动票和两种余额，保留 config/daily-event-tickets。若仍在满票提示页，可重试原赛事核账，勿重复补票。"),
        (("蓝币补满选项", "活动票报价", "活动票补充入口", "补票前赛事"),
         "请核对活动票数、补票倒计时和左侧所有票券的蓝币报价。等待自然回票后可关闭补票继续。"),
        (("指定车胜场", "蓝币任务轮换", "蓝币实际到账", "赛后票数异常", "赛后余额下降"),
         "请打开同一赛事的单人奖励，核对指定车型、胜场、剩余活动票和余额，确认到账后再跑。"),
        (("旧排名奖励", "旧奖励", "已领取的旧排名"),
         "请核对旧排名页的名次、奖品和实际到账。若已领取，请先确认余额，不要重复点击领取。"),
        (("完整英文车名", "指定的寻车车型", "没有找到可进入的寻车赛事"),
         "检查本期寻车活动是否已轮换。指定车型请填写含品牌的完整英文车名，或切回自动识别当期车型后预演。"),
        (("本局已结算，暂停下一局",),
         "请核对活动是否轮换和单人奖励进度。已结算的胜场无需重跑，重新执行会再次读取实际赛道。"),
        (("开赛票价或余额未确认", "赛事、奖励、进度", "领取引导", "单场票价", "获胜条件或车型",
          "胜场未确认", "蓝币图标或完成标记", "蓝币数量未确认", "没有读到指定车蓝币任务",
          "确认活动标题、单人奖励", "活动、票数、余额或进度", "未进入可识别的车辆详情", "车名或性能分未确认"),
         "请核对当期赛事、单人奖励与剩余票数。先用预演确认车名、油量和智能操作，再选实战。"),
        (("已暂停续赛和用票", "操控复核", "复核操作页面", "drive_settings_", "drive_resume_"),
         "检查手柄和游戏设置中的触摸屏智能操作。擂台请保留单场结算或原阵容，核对本轮进度后重试原任务，勿点完成或重开。"),
        (("coin_pending_review", "coin_receipt_", "daily_ticket_pending_review", "daily_receipt_",
          "daily_ticket_receipt_", "ticket_debit_", "ticket_blue_debit_", "challenge_debit_",
          "blue_tokens_decreased", "small_refresh_price"),
         "可能已扣款或扣票。请核对余额、票数和本地回执，保留账本，核实前不要再次刷新、购票或挑战。"),
        (("daily_price_unverified", "daily_ticket_quote_", "ticket_currency_or_button_"),
         "购票价格或币种未核实。请核对剩余次数、蓝币报价和点券按钮，勿直接确认。"),
        (("attack_lineup:edge_changed", "attack_lineup:fingerprint_changed"),
         "选车列表滑动后，边缘车辆与上一页不一致。请核对车库和已选车辆，先确认当前对决是否已经扣票。"),
        (("opponent_profile_unverified", "opponent_inspection_not_opened"),
         "未能确认对手资料。请检查资料页是否完整显示五辆车的性能分和等级。"),
        (("race_button_unverified", "early_finish_label_unverified", "series_return_timeout",
          "passive_screen:blueprint_reveal", "reward_changed"),
         "请检查对决结算、提前结束提示和奖励页，核对手套及剩余票数后再继续。"),
        (("season_mp_showdown_mismatch",),
         "周末爆冲位于赛季赛事，多人游戏右侧为周末对决。请返回主页或赛季赛事后重试。"),
        (("nav_balance_decreased", "unexpected_purchase_prompt_during_settle", "unexpected_purchase_prompt_in_treasure"),
         "请先关闭商店或赛事购买确认框并核对顶栏蓝币与金币变化，确认无误触消费后回主页重试。"),
        (("insufficient_random_coins",),
         "现有随机币不足以继续投币，未点击获取。完成每日任务或领取免费包后可继续补投。"),
        (("webhook_send_failed",),
         "请检查推送地址是否以 https:// 开头、机器人密钥或关键词配置是否正确，以及本机网络连接。"),
    ):
        if any(code in reason for code in codes):
            return hint
    return "请先核对当前页面、余额和上一局结算。确认没有待处理交易后回主页重试。"


def failure(context, root, state, reason):
    from .mp_runtime import _emit_mp_gui_log
    state.update(reason=str(reason)[:300], can_continue=False, advice=_stop_advice(str(reason)))
    try:
        atomic_json(root / "debug/player-stop.json", state)
        if reported_stop.get() == state["reason"]:
            return
    except OSError:
        state["advice"] = "无法保存记录，请检查目录权限和磁盘空间。"
    level, conclusion = stop_message(state["reason"])
    detail = state["stage"]
    if level == "出现异常" and state["stage"] != "开始唤醒":
        detail += " · " + state["advice"]
    _emit_mp_gui_log(context, gui_line(state["task"], conclusion, detail, level=level))
    if level == "出现异常":
        try:
            from .webhook_notifier import notify_stop_if_enabled

            notify_stop_if_enabled(
                root,
                task=str(state.get("task") or "MA9"),
                conclusion=conclusion,
                detail=str(state.get("stage") or ""),
                context=context,
            )
        except Exception:
            pass


def preflight(context, root, task):
    from .runtime_config import RuntimeConfig
    stage("检查连接和画面")
    try:
        frame = context.tasker.controller.post_screencap().get(wait=True)
        height, width = frame.shape[:2]
    except Exception as exc:
        raise ValueError("截图失败，请重新连接模拟器") from exc
    if height < 540 or width < int(height * 1.25) or (frame.max() < 8 and task not in ("持续运行", "开始唤醒")):
        raise ValueError(f"画面异常 {width}×{height}，请使用横屏画面并检查黑屏")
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
                      attack=self.attack, submit=True, status="pending")
        stage("定时下防", evidence=str(self.path.relative_to(self.root)))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("x", encoding="utf8") as out:
            json.dump(record, out)
        try:
            _emit_mp_gui_log(self.context, "[擂台] 已到下防时间 · 核对擂台进度")
            if stopping(self.context) or not recover_navigation(self.context, self.root, "gauntlet"):
                raise RuntimeError("无法确认擂台入口")
            if stopping(self.context):
                raise RuntimeError("用户停止")
            summary = self.runner(self.context, self.root, dict(
                mode="sandbag_daily", allow_start_race=True, defense_only=not self.attack,
                allow_submit_qualification=True, prefer_revenge=False,
                daily_blue_tickets=False, allow_coin_refresh=False, max_steps=240 if self.attack else 40))
            record.update(result=summary.status, reason=summary.stop_reason)
            if summary.status not in {"stop_daily_done", "stop_no_tickets", "stop_hold_qualified"}:
                raise RuntimeError(f"擂台停止 {summary.status} {summary.stop_reason}")
            if (stopping(self.context) or datetime.now().date() != self.day
                    or not recover_navigation(self.context, self.root, goal) or stopping(self.context)):
                raise RuntimeError("擂台结束，无法安全返回原任务")
            record["status"] = "returned"
            self.enabled = False
            _emit_mp_gui_log(self.context, gui_stop("擂台", summary.stop_reason, "返回原任务复核余额",
                                                   status=summary.status))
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
            _emit_mp_gui_log(context, "[正常停止] [擂台] 本游戏日已执行 · 跳过重复任务")
            return True
        raise RuntimeError("本游戏日擂台已有中断记录，请核对现场后切换为手动执行")
    stage("等待定时下防", evidence=str(path.relative_to(root)))
    _emit_mp_gui_log(context, f"[擂台] 等待下防 · {due:%m-%d %H:%M}，停止任务即可取消")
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
