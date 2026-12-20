"""Join a race already in progress without guessing a track or starting another race."""
import re

from .gauntlet_guard import Halt
from .viewport import full_frame_roi
from .mp_control import stopping
from .mp_result_screen import ResultObservation
from .screen_evidence import merged
from .screen_risk import CRITICAL
from .td_hud_reader import TDHudReader, is_race_hud_alive, resolve_progress_template_path
from .td_race_adapter import ScreenState, default_race_screen_classifier, run_td_strategy_race
from .track_recognizer import mp_navigation_blocked


def option(context, name, key, default):
    node = context.get_node_data("持续_" + name) or {}
    value = (node.get("attach") or {}).get(key, default)
    if type(value) is not type(default):
        raise ValueError("启动选项无效")
    return value


def wake_and_prepare(context, root, channel, *, multiplayer=False):
    from .game_client import selected_channel, wake
    from .mp_entry import reach_multiplayer
    from .mp_runtime import _emit_mp_gui_log
    from .player_workflow import current, stage

    stage("开始唤醒")
    channel = selected_channel(context, channel)
    report = wake(context, channel)
    if stopping(context) or report["status"] not in ("launched", "already_open"):
        stage("开始唤醒", reason=report["message"])
        if current.get() is None:
            _emit_mp_gui_log(context, "[出现异常] [开始唤醒] " + report["message"])
        return False
    _emit_mp_gui_log(context, "[开始唤醒] " + report["message"])
    trace = {}
    stage("处理启动画面与上一局结算", evidence="debug/navigation")
    huawei = report.get("foreground") == "华为" or channel == "华为"
    if huawei:
        _emit_mp_gui_log(context, "华为端 · 检查启动广告，等待游戏主界面稳定")
    ok = reach_multiplayer(context, root, "all" if multiplayer else "main",
                           startup="smart", report=trace, huawei=huawei)
    if ok and not stopping(context):
        _emit_mp_gui_log(context, "[开始唤醒] 已确认游戏主界面 · 开始执行后续任务")
    if not ok:
        stage("恢复游戏页面", reason=trace.get("message") or trace.get("reason", "未确认游戏主界面"),
              recovery=[s["action"] for s in trace.get("steps", []) if "action" in s])
    return ok and not stopping(context)


def check_risk(frame, words):
    from .currency_guard import is_forbidden_purchase_visual
    text = merged(words)
    if CRITICAL.search(text) or re.search(
            r"购买|支付|充值|确认消费|确认花费|付款|补油|补票|确认退出|放弃挑战|BUY|PAYNOW|PURCHASE", text):
        raise Halt("局内恢复遇到消费、账号或中断提示")
    if is_forbidden_purchase_visual(frame):
        raise Halt("局内恢复遇到费用提示")


class JoinRace:
    def __init__(self, context, root, mode, ocr, trace):
        self.context, self.root, self.mode = context, root, mode
        self.ocr, self.trace = ocr, trace
        self.pending = self.attempted = False
        self.streak = 0

    def observe(self, frame, words):
        """Called only before navigation. Return True to prohibit all navigation inputs."""
        hud = is_race_hud_alive(frame, bgr=True)
        if not hud.alive and not mp_navigation_blocked(frame, words):
            self.streak = 0
            return False
        if self.mode == "stop":
            raise Halt("正在比赛或匹配，已按设置停止")
        check_risk(frame, words)
        from .mp_runtime import _emit_mp_gui_log
        if not self.pending:
            _emit_mp_gui_log(self.context, "[开始唤醒] 发现当前比赛 · 等待确认驾驶画面和结算")
        self.pending = True
        self.trace["race_seen"] = True
        if self.mode != "smart" or self.attempted or stopping(self.context):
            return True
        strong = (hud.entry_signal and hud.pause_hit and
                  default_race_screen_classifier(self.context, frame) is ScreenState.RACE)
        self.streak = self.streak + 1 if strong else 0
        if self.streak >= 2 and not stopping(self.context):
            self.attempted = True
            _emit_mp_gui_log(self.context, "[开始唤醒] 已确认局内画面 · 使用通用智能驾驶完成当前比赛")
            self.drive()
        return True

    def solo_receipt(self, frame, words, sent):
        """Re-use the zero-ticket workflow's fixed controls, never a generic continue tap."""
        from .daily_loot import Loot, solo_time
        from .gauntlet_guard import Sample, reject_risk
        text = merged(words)
        result = all(t in text for t in ("比赛结果", "你的用时", "时间")) and "你的排名" not in text
        prior = ("solo_result", "") in sent
        reward = "比赛奖励" in text and "总金币" in text and "你的用时" in text
        if not result and not prior and not reward and "车辆战利品" not in text:
            return None
        if is_race_hud_alive(frame, bgr=True).alive or mp_navigation_blocked(frame, words):
            return None
        screen = Loot(self.context, self.root, self.root / "debug")
        screen.rows, screen.text, screen.frame = words, text, frame
        key = pos = None
        if result and (solo_time(text) or ResultObservation.read(words).values.get("race_time")):
            key, pos = "solo_result", screen.button("继续", screen._bounds((885, 605, 1225, 708), "right", "bottom"))
        elif not result and screen.match("reward", screen._bounds((220, 15, 500, 130), "left", "top"), .90):
            if any(t in text for t in ("观看广告", "三倍", "错失机会")):
                key, pos = "solo_decline", screen.match("decline", screen._bounds((900, 606, 1200, 710), "right", "bottom"), .94)
            elif "单人奖励" in text or "总金币" in text:
                key, pos = "solo_reward", screen.match("go", screen._bounds((900, 606, 1200, 710), "right", "bottom"), .91)
        elif not result and screen.match("prize", screen._bounds((470, 0, 820, 135), "center", "top"), .91):
            key, pos = "solo_prize", screen.match("prize_next", screen._bounds((1020, 610, 1270, 714), "right", "bottom"), .93)
        if pos:
            check_risk(frame, words)
            sample = Sample(frame, words, None, None)
            if key == "solo_decline":
                from .mp_event_rewards import settlement_button
                # Only the exact upper video label is expected on this page.
                # Its lower refusal still requires a template AND a white labelled button.
                ad = screen.button("观看广告", screen._bounds((900, 470, 1210, 575), "right", "bottom"))
                if not ad:
                    return "animation", None
                rows = [w for w in words if not (w["text"].strip() == "观看广告"
                        and tuple(round(w["box"][i]+w["box"][i+2]/2) for i in (0, 1)) == ad)]
                reject_risk(sample, words=rows)
                if settlement_button(frame, words, pos) != "skip_ad":
                    return "animation", None
            else:
                reject_risk(sample)
            if any(t in text for t in ("对决券", "资格赛", "本轮挑战", "重新开始", "退出比赛", "放弃")):
                raise Halt("请先确认当前赛事进度")
            return key, pos
        return ("animation", None) if result or key == "solo_decline" else None

    def drive(self):
        # A late join can first see 80%. The existing jump filter still requires
        # two consistent digits. No scripted route or previous fuel state applies.
        reader = TDHudReader(resolve_progress_template_path(self.root), detect_icons=True,
                             detect_minimap=True, max_jump=100)

        def gap(frame):
            if stopping(self.context):
                return "stopped"
            words = self.ocr(self.context, frame, full_frame_roi(frame))
            try:
                check_risk(frame, words)
            except Halt:
                return "unsafe_interruption"
            obs = ResultObservation.read(words)
            text = merged(words)
            from .daily_loot import solo_time
            if "比赛结果" in text and "你的排名" not in text and solo_time(text):
                return "receipt:time:" + solo_time(text)
            if (obs.standings or ("比赛结果" in text and "你的用时" in text)) and obs.values.get("race_time"):
                return "receipt:time:" + str(obs.values["race_time"])
            if obs.rewards and obs.confirmed:
                return "receipt:rewards"
            return None

        result = run_td_strategy_race(
            self.context, None, hud_reader=reader, smart_drive_fallback=True, join_in_progress=True, enable_aerial_guard=True,
            verify_settlement=True, on_hud_gap=gap, start_timeout_s=6, max_duration_s=190)
        self.trace["smart_drive"] = dict(status=result.status, reason=result.stop_reason,
                                         progress=result.accepted_progress)
        if stopping(self.context):
            raise Halt("tasker_stopping", "stopped")
        if result.status != "finished_race" and result.stop_reason not in (
                "race_hud_not_detected", "result_before_entry", "hud_lost_without_result"):
            raise Halt("智能驾驶中断，未继续发车：" + result.stop_reason)
        # A late join may reach the finish during handover. Only the navigation
        # verifier can authorize settlement. A lobby alone is never proof.
