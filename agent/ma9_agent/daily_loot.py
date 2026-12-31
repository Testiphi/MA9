"""Daily car loot: local observations, conservative fuel-only loop."""
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from itertools import count
from typing import Callable, TYPE_CHECKING
import time

import cv2
from . import daily_event_screen as screen
from .daily_recovery import GallerySweep, LootRecovery, MISSING, home_control
from .loot_replay import DEFAULT_LOOT_WEEK as LOOT_WEEK, daily_replay, load_loot_rules, strategy_label, track_resources
from .mp_control import click, stopping, touch_swipe, wait_or_stop
from .mp_observation import FrameReader, FULL
from .settlement_watch import ResultConnection, SettlementWindow, captured, stop_detail
from .device_port import capture_page
from .selection_runtime import frame_of, ocr_roi
from .vision import AmbiguousTemplate
from .viewport import full_frame_roi, layout_of_frame, try_to_height_720p, template_scales

if TYPE_CHECKING:
    from .mp_event_rewards import MilestoneCurrencies


@dataclass(frozen=True)
class LootEntry:
    point: tuple[int, int]
    wallet: tuple[int, int]
    tickets: int | None = None
    controls: tuple = ()

    def stable(self, frames):
        from .vision import stable_control
        return (len(frames) >= (3 if self.controls else 2)
                and all(stable_control(frames, box) for box in self.controls))

    def sweeping(self, frame, reference):
        """Skip the moving white reflection before OCR, never approve a frame."""
        from .currency_guard import is_forbidden_purchase_visual
        from .vision import control_pixels, gold_reflection, stable_control
        if (not self.controls or frame.shape != reference.shape
                or is_forbidden_purchase_visual(frame)):
            return False
        button, _, underline, free = self.controls
        if not all(stable_control((reference, frame), box) for box in (underline, free)):
            return False
        y, x, w, h = button
        b, g, r = cv2.split(control_pixels(frame, frame[y:y+h, x:x+w, :3]))
        # The reflected light raises blue on the gold band. A darkened page,
        # moved tile or different ticket badge goes to the full reader now.
        return gold_reflection(b, g, r)


@dataclass(frozen=True)
class TradePage:
    cards: tuple
    target: tuple[int, int] | None
    currencies: "MilestoneCurrencies | None" = None
    verified_line: bool = False

    def agrees(self, first):
        """Ignore only OCR box jitter. Compare every amount to the first frame."""
        if self == first:
            return True
        return (self.currencies is not None and first is not None
                and self.currencies == first.currencies and self.verified_line == first.verified_line
                and (self.target == first.target or (self.verified_line and None in (self.target, first.target)))
                and len(self.cards) == len(first.cards)
                and all(v == v0 and max(abs(x-x0), abs(y-y0)) <= 2
                        for (x,y,v), (x0,y0,v0) in zip(self.cards, first.cards)))


PRIORITY=("ktm","leaf","zl1","ds")
FULL_STAR={"ktm","leaf"}
TITLES={"ktm":"KTM X BOW GTX","ds":"DS AUTOMOBILES DS E TENSE",
        "leaf":"NISSAN LEAF NISMO RC","zl1":"CHEVROLET CAMARO ZL1 50TH EDITION"}


class SessionFault(RuntimeError):
    """Typed session failure so callers need not infer fault categories from free-form text."""

    def __init__(self, message: str, fault_kind: str):
        super().__init__(message)
        self.fault_kind = fault_kind


def require(value, reason, *, kind=None):
    if not value:
        raise SessionFault(reason, kind) if kind else RuntimeError(reason)


_PERF_CAPTIONS = ("最大速度", "加速", "操控性", "氮气")
_PERF_FIGURE = re.compile(r"\D?(\d{2,3}\.\d{1,2})")


def read_performance_figures(frame, rows) -> tuple[str, ...] | None:
    """Read the four car performance figures beside their captions, matching the state machine's identity check."""
    if frame is None or not rows:
        return None
    from .mp_detail_match import detail_identity, position_title
    from .screen_evidence import Evidence, only

    layout = layout_of_frame(frame)
    scale = layout.canvas_height / 720
    ev = Evidence.for_frame(rows, frame)
    words = [w for w in ev.words if w.score >= .80]
    if not any(w.text in _PERF_CAPTIONS for w in words):
        name = position_title(rows)
        score = detail_identity(rows, frame=frame)[1]
        return (name,) if len(name) >= 4 and score else None
    found = []
    for caption in _PERF_CAPTIONS:
        name = only(w for w in words if w.text == caption)
        value = name and only(m[1] for w in words if 0 < w.x - name.x < 300 * scale and abs(w.y - name.y) < 20 * scale
                              and (m := _PERF_FIGURE.fullmatch(w.text)))
        if not value:
            return None
        found.append(value)
    return tuple(found)


def solo_time(text):
    import re
    timer = re.search(r"你的用时(\d\d)[:：]([0-5]\d)[.:：](\d{3})(?!\d)", text)
    if timer and any(int(v) for v in timer.groups()):
        return f"{timer[1]}:{timer[2]}.{timer[3]}"


def reward_time(text, rows, *, frame=None):
    """The title can split 'your time' and its digits in the full OCR order."""
    layout = layout_of_frame(frame)
    timers = {solo_time(text)}
    for scale in template_scales(layout.canvas_height):
        rect = (224, round(104 * scale), 527, round(148 * scale))
        header = screen.region(rows, layout.bounds_ltrb_to_canvas(rect, "left", v_anchor="top"), .80)
        timers.add(solo_time("".join(t for _, _, t in sorted(header, key=lambda w: w[1]))))
    timers.discard(None)
    return timers.pop() if len(timers) == 1 else None


def solo_headers(text):
    """Only the full headings qualify for startup recovery, even with the overlay up."""
    result = all(t in text for t in ("比赛结果", "你的用时", "时间")) and "你的排名" not in text
    reward = all(t in text for t in ("比赛奖励", "总金币", "你的用时"))
    return result, reward


def receipt_surface(frame, rows, text):
    """Read-only veto for navigation. Occluded headings never authorize settlement."""
    if "你的用时" not in text:
        return None
    layout = layout_of_frame(frame)
    bounds = layout.bounds_ltrb_to_canvas
    result, reward = solo_headers(text)
    if reward or ("总金币" in text and "观看广告" in text and ("三倍" in text or "错失机会" in text)):
        return "race.rewards"
    if result:
        return "race.result"
    if ("你的排名" not in text and solo_time(text)
            and screen.button(rows, "继续", bounds((885, 605, 1225, 708), "right", v_anchor="bottom"), frame=frame)
            and all(label in screen.text_in(rows, bounds(area, anchor), .85)
                    for label, area, anchor in (("排名", (30, 135, 230, 220), "left"),
                                                ("车名", (440, 135, 760, 220), "center"),
                                                ("时间", (950, 135, 1210, 220), "right")))):
        return "race.result"
    return None


def obstacle_guide(frame, rows):
    """Recognize only the pre-race obstacle lesson, never the car's Start button."""
    import re
    from .popup_vision import reminder_words
    from .screen_evidence import merged
    from .screen_risk import risk_words, store_grid

    canvas, layout = try_to_height_720p(frame)
    if (canvas is None or risk_words(rows) or store_grid(rows)
            or re.search("确认|确定|是否|取消|重试|价格|售价|兑换|广告|票券|性能分|CONFIRM|CANCEL|PRICE", merged(rows))
            or guard_reason(canvas, rows) != "gameplay_mechanic_tip_with_never_show"):
        return None
    label_roi = layout.bounds_ltrb_to_canvas((74, 620, 216, 696), "left", v_anchor="bottom")
    label = reminder_words(rows, label_roi, .95)
    if not label or len(screen.region(rows, label_roi, 0)) != len(label):
        return None
    for text, roi, threshold, anchor, v_anchor in (
        ("新游戏机制", (0,55,185,123), .95, "left", "top"),
        ("冲破障碍", (35,120,310,180), .85, "left", "top"),
        ("进行氮气爆发或360度旋转击破赛道上的物品", (70,162,490,235), .94, "left", "top"),
        ("开始", (988,600,1279,710), .95, "right", "bottom"),
    ):
        proj = layout.bounds_ltrb_to_canvas(roi, anchor, v_anchor=v_anchor)
        words = screen.region(rows, proj, 0)
        if len(words) != 1 or screen.text_in(rows, proj, threshold) != text:
            return None
    ix0, iy0, ix1, iy1 = layout.bounds_ltrb_to_canvas((1000, 609, 1260, 693), "right", v_anchor="bottom")
    ink = cv2.inRange(canvas[iy0:iy1, ix0:ix1], (0,205,165), (65,255,245))
    if cv2.countNonZero(ink) < .85 * ink.size:
        return None
    buttons = [r for r in rows if screen.compact(r["text"]) == "开始"]
    if len(buttons) != 1:
        return None
    left,top,w,h = buttons[0]["box"]
    x,y = left+w/2, top+h/2
    ex, ey = layout.point_to_canvas((1128, 652), "right", v_anchor="bottom")
    if abs(x-ex) <= 6 and abs(y-ey) <= 6:
        return round(x), round(y)


def guard_reason(frame, rows):
    """Shared veto for all three daily events on the gallery and its claim guide."""
    from .common_popups import classify_common_popup
    from .currency_guard import is_forbidden_purchase_visual
    from .daily_gallery_art import filter_daily_gallery_rows
    from .screen_risk import CRITICAL, SPEND, spend_text
    rows = filter_daily_gallery_rows(rows, frame)
    text = spend_text(rows)
    hit = CRITICAL.search(text) or SPEND.search(text)
    if hit:
        return hit.group()
    if is_forbidden_purchase_visual(frame):
        return "消费弹窗"
    popup = classify_common_popup(rows, frame=frame, allow_settlement=False)
    return popup.reason if popup else None


def read_balances(frame, rows):
    from .mp_stats import parse_top_bar_currencies
    data = parse_top_bar_currencies(rows, frame=frame)
    if None not in data.values():
        return data["blue_tokens"], data["coins"]


def _overlay_action(action):
    """Use the same short stage names across all solo-event logs."""
    if action.startswith("select "):
        return "选车·车辆详情页 · 选择 " + action[7:].upper()
    if action.startswith(("查看 ", "选择阶段车辆", "选择条件赛车辆", "按顺位 ")):
        return "选车·车辆详情页 · " + action
    if action.startswith("开赛 "):
        return "比赛·现有票油发车 · " + action
    if action.endswith(" condition details"):
        return "赛事·规则说明 · 核对条件"
    if action.startswith(("特殊赛事 阶段", "N74 阶段")):
        return "赛季特赛·阶段详情 · " + action
    if "跳过充值" in action or "活动卡片" in action:
        return "每日赛事·赛事列表 · " + action
    return {
        "daily home entry": "主页·每日赛事 · 打开每日赛事", "打开每日赛事": "主页·每日赛事",
        "enter free loot": "每日赛事·赛事列表 · 选择零票战利品", "loot card": "每日赛事·战利品详情",
        "open D selection": "选车·车辆选择页 · 打开 D 级车辆列表", "打开车辆选择": "选车·车辆选择页",
        "打开每日条件赛选车": "选车·车辆选择页", "start zero tickets": "比赛·零票发车",
        "result": "结算·比赛结果 · 继续", "reward": "结算·比赛奖励 · 继续",
        "reward_continue_retry": "结算·比赛奖励 · 复核后继续", "prize": "结算·卡包奖励展示",
        "decline": "结算·拒绝广告", "star_later": "结算·稍后升星", "single": "查看单人奖励",
        "guide_checkbox": "赛事·规则说明 · 勾选不再提示", "guide_confirm": "赛事·规则说明 · 关闭说明",
        "chapter": "赛季特赛·阶段选择", "N74 prize": "结算·卡包奖励展示", "back": "返回上一页",
        "重新核验原赛事": "每日赛事·单项详情 · 复核原赛事",
    }.get(action, action)


class _LateTradePrize(Exception):
    """A card reveal replaced a provisional hub. Only the original receipt loop may continue."""


class LootLimitReached(Exception):
    """Normal queue handoff at a known boundary, never during a race."""


def game_date() -> date:
    """Use the CN game calendar for both hosts, independent of the OS zone."""
    return datetime.now(timezone(timedelta(hours=8))).date()


@dataclass
class LootRunProgress:
    """One requested run across navigation retries. Never reconstruct a start from log text."""
    rounds: int
    day: date = field(default_factory=game_date)
    before: tuple = None
    wallet: tuple = None
    in_flight: bool = False
    settled: int = 0
    earned: int = 0
    sessions: list = field(default_factory=list)
    started: float = field(default_factory=lambda: time.monotonic())
    coins_per_hour: int = 0
    on_settled: Callable[[str, int, int, int], None] | None = field(default=None, repr=False)
    offline_seconds: float = 0.0
    wallet_breaks: list = field(default_factory=list)
    wallet_rebases: list = field(default_factory=list)

    def resume_wallet(self, wallet, offline_seconds, *, refresh_day=None):
        """A verified login changes the baseline, never the race count or deadline."""
        require(not self.in_flight and self.remaining != 0, "上局尚未确认结算或已完成")
        require(len(wallet) == 2 and all(type(n) is int and n >= 0 for n in wallet), "重连余额缺失")
        require(0 <= offline_seconds <= time.monotonic() - self.started - self.offline_seconds, "重连时长异常")
        self.wallet_breaks.append(dict(settled=self.settled, previous=self.wallet, baseline=wallet))
        proof = dict(wallet=wallet, offline_seconds=offline_seconds)
        if refresh_day:
            proof.update(source="daily_refresh", day=refresh_day)
        self.wallet_rebases.append(proof)
        self.offline_seconds += offline_seconds
        self.wallet = tuple(wallet)
        if not self.settled:
            self.before = self.wallet

    @property
    def remaining(self):
        return -1 if self.rounds == -1 else self.rounds - self.settled

    def observe_hub(self, wallet):
        require(not self.in_flight, "上局尚未确认结算")
        if self.before is None:
            self.before = wallet
        self.wallet = wallet

    def begin(self):
        require(not self.in_flight, "上局尚未确认结算")
        require(self.remaining != 0, "已到局数上限")
        require(self.day == game_date(), "日期已切换，请重新核对赛道")
        self.in_flight = True

    def confirm(self, wallet, actual):
        require(self.in_flight, "缺少发车记录")
        payout = actual[1] - self.wallet[1] if actual and self.wallet and None not in (actual[1], self.wallet[1]) else 0
        self.earned += payout if 0 <= payout <= 20000 else 0
        self.settled += 1
        self.wallet = wallet
        self.in_flight = False
        elapsed = time.monotonic() - self.started - self.offline_seconds
        self.coins_per_hour = round(3600*self.earned/elapsed) if elapsed >= 1 else 0
        if self.on_settled and self.sessions:
            # One logical run survives a reconnect, even when the log directory changes.
            self.on_settled(self.sessions[0], self.settled, self.earned, self.coins_per_hour)

    def report(self):
        return dict(rounds_requested=self.rounds, rounds_settled=self.settled,
                    race_in_flight=self.in_flight, coins_earned=self.earned,
                    balance_before=self.before, balance_after=self.wallet, sessions=list(self.sessions),
                    wallet_breaks=list(self.wallet_breaks), offline_seconds=self.offline_seconds,
                    coins_per_hour=self.coins_per_hour)


class Loot:
    label = "战利品"
    stage = "navigation"  # Season overrides this diagnostic label with a stage reader.
    tape_mode = "daily_car_loot"
    tape_prefix = "loot"
    receipt_frames = 38

    def __init__(self, ctx, root, log):
        storage = getattr(ctx, "storage", None)
        self.ctx = ctx
        self.bundle_root = storage.bundle_root if storage is not None else root
        self.root = storage.data_root if storage is not None else root
        self.log = log
        self.reader = FrameReader(frame_of, ocr_roi, self.check)
        self.images = screen.image_folder(self.bundle_root)
        self.directory = self.images / "daily_events"
        self.start = time.monotonic()
        self.n = 0
        self.frame = None
        self.rows = []
        self.garage_initialized=False
        self.garage_filter_used = False
        self.controls = None
        self.gate_wallet = None
        self.settlement_trace = None

    def check(self):
        require(not stopping(self.ctx) and not (self.log / "STOP").exists(), "stop")

    def record(self, event, **info):
        info.update(event=event, elapsed=round(time.monotonic()-self.start, 2))
        text = json.dumps(info, ensure_ascii=False)
        with (self.log / "events.jsonl").open("a", encoding="utf8") as f:
            f.write(text+"\n")
        print(text, flush=True)
        android_event = getattr(self.ctx, "storage", None) is not None and self.label != Loot.label
        if getattr(self.ctx, "storage", None) is not None and event in (
                "loading_map", "strategy_bound", "natural_refill", "cooldown_skip", "time"):
            from .mp_runtime import _emit_mp_gui_log
            detail = {
                "loading_map": f"比赛·读取赛道 · {info.get('city', '')} / {info.get('track', '')}",
                "strategy_bound": "比赛·局内驾驶 · 已匹配赛道策略",
                "natural_refill": f"选车·等待自然回油 · {info.get('seconds', 0)} 秒",
                "cooldown_skip": "选车·油量耗尽 · 继续队列",
                "time": "结算·比赛结果 · 已核对用时",
            }[event]
            _emit_mp_gui_log(self.ctx, f"[{self.label if android_event else '车辆战利品'}] {detail}")
        elif getattr(self.ctx, "storage", None) is not None and event == "tap":
            from .mp_runtime import _emit_mp_gui_log
            detail = _overlay_action(str(info.get("action", "")))
            if android_event:
                _emit_mp_gui_log(self.ctx, f"[{self.label}] {detail}")
            else:
                _emit_mp_gui_log(self.ctx, f"[车辆战利品] {detail} {info.get('point', '')}")
        elif android_event and event in ("stopped", "race_receipt", "receipt", "hunt_empty"):
            from .mp_runtime import _emit_mp_gui_log
            detail = ("选车·油量耗尽 · 不买油" if event == "hunt_empty"
                      else info.get("reason") or "结算·返回赛事详情 · 已核对余额与票数")
            _emit_mp_gui_log(self.ctx, f"[{self.label}] {detail}")
        elif event in ("ready", "settled"):
            from .mp_runtime import _emit_mp_gui_log
            is_android = getattr(self.ctx, "storage", None) is not None
            node_prefix = "选车·车辆详情页 · " if (is_android and event == "ready") else ""
            msg = (f"{node_prefix}选中 {info['car'].upper()}，剩余 {info['fuel']} 格油" if event=="ready" else
                   f"完成 {info['round']} 局，累计 {info['coins']} 金币，约 {info['coins_per_hour']} 金币/小时")
            _emit_mp_gui_log(self.ctx, "[车辆战利品] " + msg)
        elif not android_event and getattr(self.ctx, "storage", None) is not None and event in ("garage_visible", "hub_confirmed", "stopped"):
            from .mp_runtime import _emit_mp_gui_log
            if event == "hub_confirmed":
                _emit_mp_gui_log(self.ctx, "[车辆战利品] 每日赛事·单项详情 · 已进入 0 票战利品入口并核实余额")
            elif event == "garage_visible":
                _emit_mp_gui_log(self.ctx, "[车辆战利品] 选车·车辆选择页 · 已进入选车列表，正在扫描可用车辆")
            elif event == "stopped":
                _emit_mp_gui_log(self.ctx, f"[车辆战利品] 终止原因：{info.get('reason', '')}")
        if event in ("settled", "race_receipt") or (android_event and event == "receipt"):
            try:
                from .webhook_notifier import RoutineSessionSnapshot, notify_periodic_if_due

                snap = RoutineSessionSnapshot.load(self.root)
                if event == "settled":
                    snap.bump(task="车辆战利品", loot_races=1)
                elif getattr(self, "season_kind", None) in ("special", "rampage", "special_event", "weekend_rampage") or self.label in ("N74", "特殊赛事", "周末爆冲"):
                    snap.bump(task=self.label, season_races=1)
                else:
                    snap.bump(task=self.label, daily_races=1)
                snap.save(self.root)
                notify_periodic_if_due(self.root, current_task=self.label, context=self.ctx)
            except Exception:
                pass

    def layout(self, frame=None):
        return layout_of_frame(getattr(self, "frame", None) if frame is None else frame)

    def _bounds(self, rect, anchor="left", v_anchor="top"):
        return self.layout().bounds_ltrb_to_canvas(rect, anchor, v_anchor=v_anchor)

    def _roi(self, roi, anchor="left", v_anchor="top"):
        return self.layout().roi_xywh_to_canvas(roi, anchor, v_anchor=v_anchor)

    def _pt(self, pt, anchor="left", v_anchor="top"):
        return self.layout().point_to_canvas(pt, anchor, v_anchor=v_anchor)

    def read(self, delay=0, *, visual_only=False, home=False, selected=None):
        wait_or_stop(self.ctx, delay)
        def capture():
            self.captured_start_at = time.monotonic()
            return capture_page(self.reader.capture, self.ctx)
        reference = self.frame.copy() if selected and selected.controls else None
        frame = capture()
        if reference is not None:
            until = time.monotonic() + 1.6
            for _ in range(10):
                if time.monotonic() >= until or not selected.sweeping(frame, reference):
                    break
                wait_or_stop(self.ctx, .10)
                frame = capture()
        if home:
            from .mp_hub import settled_hub_capture
            frame = settled_hub_capture(frame, capture, lambda d: wait_or_stop(self.ctx, d))
            require(frame is not None, "多人入口动画未稳定，未切换每日赛事")
        self.captured_at = time.monotonic()
        self._frame_valid = True
        canvas, _ = try_to_height_720p(frame)
        require(canvas is not None, "bad viewport")
        frame = canvas
        rows = [] if visual_only else self.reader.read(self.ctx, frame, FULL)
        self.n += 1
        self.frame, self.rows = frame, rows
        self.text = "".join(r["text"].replace(" ","") for r in rows)
        return self.text

    def save(self):
        path = self.log / str(self.n)
        cv2.imencode(".png",self.frame)[1].tofile(str(path)+".png")
        path.with_suffix(".json").write_text(json.dumps(self.rows,ensure_ascii=False), "utf8")
        self.record("observation", frame=self.n)

    def tap(self, x, y, why):
        self.check()
        self._frame_valid = False
        self.record("tap", action=why, point=[int(x), int(y)])
        require(click(self.ctx,x,y), "tap failed")

    def progress(self, message):
        from .mp_runtime import _emit_mp_gui_log
        from .player_workflow import stage
        stage(message, evidence="debug/daily_loot")
        _emit_mp_gui_log(self.ctx, f"[车辆战利品] {message}")

    def check_milestones(self):
        from .mp_milestone_check import verify_open_milestones
        from .navigation import recover_navigation
        self.progress("正在核对多人里程碑")
        wallet = verify_open_milestones(self.ctx, self.root, self.record, self.check)
        self.check()
        require(self.gate_wallet in (None, wallet), "mp_goals_unverified")
        self.gate_wallet = wallet
        require(recover_navigation(self.ctx, self.bundle_root, "daily", checkpoint=self.check), "daily_recovery_unverified")
        self.read()


    def match(self, name, rect, threshold=.87):
        # Only the art search uses a centre range. Keep all price, fuel and
        # confirmation evidence inside the original literal crops.
        anchored = name in PRIORITY or name in ("loot", "garage", "reward")
        try:
            peak = screen.template_peak(self.frame, self.images / "daily_loot", name, rect,
                                        fixed_centers=anchored, unique_above=threshold)
            if (name == "prize" and self.frame.shape[0] > 730
                    and (peak is None or peak.score < threshold)):
                # Sampling artefacts on the two-line red/white reward heading.
                floor = max(threshold, .95)
                peak = screen.template_peak(self.frame, self.images / "daily_loot", name, rect,
                                            smooth=True, unique_above=floor)
                threshold = floor
                if peak is not None and peak.score < floor:
                    # A moving highlight changes subpixel sampling on tall
                    # displays. Require the same peak and a stricter score.
                    other = screen.template_peak(self.frame, self.images / "daily_loot", name, rect,
                                                 smooth=5, unique_above=max(floor, .96))
                    if (other is not None and other.scale == peak.scale
                            and other.score >= max(floor, .96)
                            and max(abs(a-b) for a,b in zip(other.center,peak.center)) <= 1):
                        peak = other
        except AmbiguousTemplate as exc:
            raise RuntimeError("ambiguous card") from exc
        except (OSError, ValueError, cv2.error) as exc:
            raise RuntimeError("missing template") from exc
        if peak is None or peak.score < threshold:
            return None
        if not hasattr(self, "_last_match_scales"):
            self._last_match_scales = {}
        self._last_match_scales[name] = peak.scale
        return peak.center

    def check_start_budget(self, *, wait_seconds=0):
        cycle = getattr(getattr(self, "ctx", None), "basic_cycle", None)
        if cycle is not None and cycle.poll_finish():
            raise LootLimitReached("已请求在途收尾")
        if getattr(self, "session_day", None) is not None:
            today = game_date()
            if self.session_day != today:
                if self._can_handoff_day(cycle, today):
                    self.record("day_boundary", previous=self.session_day.isoformat(),
                                current=today.isoformat(), settled=self.run_progress.settled)
                    raise LootLimitReached("日期已切换，返回轮转重新核对今日赛道")
                raise RuntimeError("日期已切换，请核对今日赛道")
        deadline = getattr(self, "start_deadline", None)
        if deadline is not None and time.monotonic() + wait_seconds >= deadline:
            self.record("start_budget_reached", wait_seconds=wait_seconds)
            raise LootLimitReached("已到发车时限" if not wait_seconds else "回油等待将超出发车时限")

    def _can_handoff_day(self, cycle, today):
        """Finish a clean rotation item. Never reuse yesterday's map or vehicle."""
        progress = getattr(self, "run_progress", None)
        args = getattr(self, "args", None)
        if (cycle is None or progress is None or not args or self.tape_mode != "daily_car_loot"
                or args.mode != "race" or args.track != "自动识别" or not getattr(args, "auto_navigate", False)
                or any(getattr(args, flag, False) for flag in ("manual_23028", "rail_left31", "compare_rail", "arena"))
                or cycle.kind != "regular" or cycle.pending != "daily_loot" or cycle.expired()
                or cycle.active_start or cycle.suspected_start or cycle.sending or progress.in_flight
                or progress.settled != cycle.reservations or progress.rounds != cycle.pending_rounds
                or progress.remaining <= 0 or progress.day != self.session_day
                or today - self.session_day != timedelta(days=1)
                or progress.settled and (not progress.wallet or progress.wallet != cycle.wallet)):
            return False
        # Only an actual Beijing midnight in this timer can end this item.
        # Clock jumps, old restored dates and non-rotation tasks still stop.
        wall, elapsed = cycle.now(), cycle.clock() - cycle.started
        zone = timezone(timedelta(hours=8))
        return (0 <= elapsed < cycle.duration and abs(wall-cycle.wall-elapsed) <= 5
                and datetime.fromtimestamp(cycle.wall, zone).date() == self.session_day
                and datetime.fromtimestamp(wall, zone).date() == today)

    def loop(self,args):
        self.args = args
        progress = getattr(args, "run_progress", None)
        day = getattr(args, "day", getattr(progress, "day", None) or game_date())
        self.session_day = day if args.mode == "race" else None
        self.start_deadline = getattr(args, "start_deadline", None)
        self.skip_cooldown = getattr(args, "skip_cooldown", False)
        self.run_progress = getattr(args, "run_progress", None)
        self.check_start_budget()
        from .car_slots import choose_hint, SlotOrder
        order=list(getattr(args,"cars",None) or PRIORITY)
        self.slot_hint = choose_hint(self.root, "loot", [TITLES[k] for k in order],
                                     getattr(args, "car_slot", None), context=self.ctx,
                                     order=getattr(args, "car_order", None))
        self.positions_only = isinstance(self.slot_hint, SlotOrder)
        if self.positions_only:
            require(not getattr(args, "cars", None), "顺位选车不能同时指定车名")
            order = list(self.slot_hint)
        continuous = getattr(args, "rounds", None) == -1 and args.mode == "race"
        prior = getattr(args, "coin_run", None)
        if prior:
            self.start = prior.started
        if args.mode == "race" and getattr(args, "require_milestones", False) is True:
            self.check_milestones()
        # Never revive a previous race, a settings round trip or a scheduled duel.
        recovery = None
        if args.mode == "race" and not prior:
            from .daily_refresh import midnight_recovery
            recovery = LootRecovery(restart=getattr(args, "restart_missing", False),
                                    wallet=getattr(self, "gate_wallet", None),
                                    expected_blue=getattr(args, "expected_blue", None))
            recovery = midnight_recovery(self, recovery)
        self.navigate(recovery=recovery)
        if args.mode=="find":
            return True
        base=self.stable_hub_balance()
        require(getattr(self, "gate_wallet", None) in (None, base), "mp_goals_unverified")
        if recovery and recovery.attempts:
            recovery.verify_wallet(base)
        require(base[0] == getattr(args,"expected_blue",base[0]),"切换赛事后蓝币余额不一致")
        if self.run_progress is not None:
            self.run_progress.observe_hub(base)
            cycle = getattr(self.ctx, "basic_cycle", None)
            if cycle is not None and self.session_day and cycle.pending == "daily_loot":
                cycle.verified_loot_day = self.session_day
        initial=base
        strategy=None
        if args.mode=="race":
            self.prepare_tracks()
            self.week_hint = LOOT_WEEK[day.weekday()]
            self.record("schedule",day=day.isoformat(),weekday=day.isoweekday(),
                        track=self.week_hint[1],event_id=self.week_hint[2])
            if args.track and args.track != "自动识别":
                strategy=self.strategy(args.track)
        self.map_misses=0
        self.last_map=None
        self.manual=getattr(args,"manual_23028",False)
        if self.manual:
            require(order==["ktm"] and strategy and strategy["event_id"]==2,"wrong replay context")
        self.trial=getattr(args,"rail_left31",False)
        if self.trial:
            require(order==["leaf"] and strategy is not None,"rail trial requires LEAF")
            strategy=rail_left31(strategy)
        comparison=getattr(args,"compare_rail",None)
        if comparison:
            require(order==["ktm"] and args.rounds==4 and comparison in ("ABBA","BAAB"),"invalid comparison")
        if args.mode == "race" and not (self.manual or self.trial or comparison):
            from .drive_recovery import DriveSession
            self.controls = DriveSession(self.ctx, self.root, "战利品", self.reader.capture,
                                         self.reader.read, time.sleep, self.check)
        self.record("strategy_choice",trial="rail_left31" if self.trial else comparison or "default")
        self.drained = set()
        for n in (count() if continuous else range(1 if args.mode == "select" else args.rounds)):
            self.check()
            self.check_start_budget()
            from .player_workflow import stage
            stage(f"车辆战利品第 {n+1} 局", evidence="debug/daily_loot")
            if self.controls and self.controls.review(*base):
                self.record("review_touch_controls", changed=self.controls.returning[1])
                self.read()
                self.navigate()
                self.controls.returned(*self.stable_hub_balance())
                self.garage_initialized = False
                self.record("drive_settings_returned", next_round=n+1)
            arena = getattr(args, "arena", None)
            if arena and arena.check("daily"):
                self.read()
                self.navigate()
                returned = self.stable_hub_balance()
                require(returned[0] == base[0] and returned[1] >= base[1], "擂台返回余额异常")
                initial = (initial[0], initial[1] + returned[1] - base[1])
                base = returned
                self.garage_initialized = False
                stage("恢复车辆战利品", evidence="debug/daily_loot")
            self.stage = "vehicle"
            self.settlement_trace = None
            self.result_connection = None
            self.drive_failure = None
            cycle_start=time.monotonic()
            self.record("cycle_start",round=n+1)
            self.guard()
            self.garage()
            self.slot_balance = base
            car=self.choose(order)
            if self.positions_only and car is None:
                self.record("car_slots_exhausted", order=order)
                return args.mode == "race"
            self.check_start_budget()
            fuel=self.verify(car,base)
            if args.mode!="race":
                if args.mode == "select":
                    args.loot_selection = dict(car=self.car_detail["vehicle_title"], fuel=fuel,
                                               tickets=0, blue=base[0], coins=base[1])
                return True
            self.baseline=bool(comparison and comparison[n]=="A")
            self.comparing=bool(comparison)
            before=base
            self.tape=None
            self.summary={}
            self.race_time=None
            self.hall = self.trade_bonus = None
            after=None
            try:
                self.check()
                self.check_start_budget()
                self.stage = "start"
                if not self.drive(strategy):
                    raise SessionFault(self.drive_failure or "race uncertain", "transient")
                self.stage = "result"
                after=self.settle(base)
                self.stage = "wallet"
                if self.settlement_trace:
                    self.record("settlement_trace", **self.settlement_trace)
                if self.controls and self.tape is not None:
                    self.controls.settled(self.bound_map.get("track"))
                    if self.controls.report:
                        self.record("drive_check", **self.controls.report)
            finally:
                if self.tape is not None and not stopping(self.ctx):
                    self.store_tape(n+1, self.bound_map, before, after, cycle_start)
            base=after
            actual=self.race_wallet(base)
            initial=(initial[0],initial[1]+base[1]-actual[1])
            self.record("payout",amount=actual[1]-before[1])
            progress = self.run_progress
            if progress is not None:
                progress.confirm(base, actual)
                rotation = getattr(self.ctx, "basic_cycle", None)
                if rotation is not None:
                    rotation.settled_loot(base, progress.settled, progress.earned, session=self.log.name,
                                          race_coins=getattr(self, "receipt_coins", None))
                elapsed = time.monotonic() - progress.started
                index, gain, rate = progress.settled, progress.earned, progress.coins_per_hour
            else:
                elapsed = time.monotonic() - self.start
                gain = base[1]-initial[1]+(prior.earned if prior else 0)
                index, rate = n+1, round(3600*gain/elapsed)
            self.record("settled",round=index,car=self.car_detail["vehicle_title"] if self.positions_only else car,
                        **({"ordinal":car} if self.positions_only else {}), coins=gain,coins_per_hour=rate,
                        cycle_elapsed_s=round(time.monotonic()-cycle_start,3),
                        workflow_elapsed_s=round(elapsed,3),workflow_coins_earned=gain,
                        race_time=self.race_time)
            require(self.map_misses < 2, "连续两局无法读图，已停止")
            require(not getattr(self,"map_conflict",False), "赛道与预期不符，已停止")
            if actual[1]==before[1]:
                self.record("no_payout",round=n+1)
                return False
            if self.positions_only:
                # Start from the player's order again. Fuel must be live,
                # and a depleted position must never add a default car.
                if fuel <= 1 and len(order) == 1:
                    self.record("out_of_fuel")
                    return True
                continue
            self.drained.discard(car)
            order.remove(car)
            if fuel>1:
                order.insert(0,car)
            else:
                # A last tank may refill naturally. Prefer other available cars first.
                order=[c for c in PRIORITY if c in order]+[car]
                self.record("fuel_rotation",previous=car,order=order)
                if continuous or self.skip_cooldown:
                    self.drained.add(car)
                elif len(order)==1:
                    self.record("out_of_fuel")
                    return True
        return True

    def button(self, text, roi):
        return screen.button(self.rows, text, roi, frame=getattr(self, "frame", None))

    def gallery_guard(self):
        """Keep the original words and check all other vetoes independently."""
        reason = guard_reason(self.frame, self.rows)
        if reason == "€" and self.gallery():
            shield = screen.verified_cup_shield_glyph(self.frame, self.rows, self.directory)
            if shield and not guard_reason(self.frame, [r for r in self.rows if r is not shield]):
                self.record("verified_cup_shield_glyph", frame=self.n)
                return None
            return reason
        if reason != "蓝币":
            return reason
        caption = screen.gallery_reward_caption(
            self.frame, self.rows, self.directory,
            lambda roi: self.reader.read(self.ctx, self.frame, roi, only_rec=True))
        if not caption:
            return reason
        rest = [r for r in self.rows if r is not caption]
        if guard_reason(self.frame, rest):
            return reason
        self.record("verified_reward_caption", frame=self.n)
        return None

    def guide_guard(self):
        # The racing clock on one dimmed tile is sometimes OCRed as "238".
        # Re-read the entire frame with contrast, retaining the same digits
        # and all other original price / currency vetoes.
        reason = self.gallery_guard()
        if reason != "forbidden_purchase_no_safe_dismiss":
            return reason
        rect = self._bounds((756, 511, 900, 581), "center", "bottom")
        if (not screen.match(self.frame, self.directory, "gallery_timer", rect, .985)
                or screen.text_in(self.rows, rect, 0) != "238"):
            return reason
        fresh = self.reader.read(self.ctx, cv2.convertScaleAbs(self.frame, alpha=1.5), full_frame_roi(self.frame))
        if screen.text_in(fresh, rect, .74) != "2:38:" or guard_reason(self.frame, fresh):
            return reason
        checked = [dict(row, text="2:38:") if row["text"] == "238" and screen.region([row], rect, 0)
                   else row for row in self.rows]
        return guard_reason(self.frame, checked)

    def _review_guide_wallet(self, reason, phase):
        """After a possible icon misread, require two new clean views before dismissing a hint."""
        if reason:
            mark = screen.dimmed_guide_token(self.frame, self.rows, self.directory)
            if not mark or guard_reason(self.frame, [r for r in self.rows if r is not mark]):
                return None
        light = cv2.convertScaleAbs(self.frame, alpha=3. if phase else 2.5)
        wallet = read_balances(light, self.rows)
        if not wallet:
            return None
        fresh = self.reader.read(self.ctx, light, full_frame_roi(light))
        from .screen_risk import PRICE_OR_CONFIRMATION, spend_text, store_grid
        if (store_grid(fresh, frame=light) or PRICE_OR_CONFIRMATION.search(spend_text(fresh, frame=light))
                or guard_reason(self.frame, fresh) or guard_reason(light, fresh)
                or read_balances(light, fresh) != wallet or read_balances(self.frame, fresh) not in (None, wallet)):
            return None
        self.record("guide_wallet_recheck", frame=self.n, phase=phase)
        return wallet

    def close_guide(self):
        from .screen_risk import PRICE_OR_CONFIRMATION, spend_text, store_grid
        from .viewport import snapshot_canvas
        from .vision import stable_control

        previous = wallet = None
        recheck = False
        for attempt in range(11):
            if attempt:
                self.read(.32)
            require(self.frame[:50].mean() < 65
                    and screen.match(self.frame, self.directory, "claim_guide", self._bounds((350, 359, 930, 478), "center", "center"), .956)
                    and screen.text_in(self.rows, self._bounds((450, 380, 823, 447), "center", "center"), .85) == "可领取"
                    and "精选奖励" in self.text,
                    "领取引导不明确，未点击")
            require(not store_grid(self.rows, frame=self.frame)
                    and not PRICE_OR_CONFIRMATION.search(spend_text(self.rows, frame=self.frame)),
                    "领取说明被商店、价格或确认提示遮挡，未操作")
            reason = self.guide_guard()
            if reason == "forbidden_purchase_no_safe_dismiss":
                self.record("guide_price_recheck", frame=self.n)
                previous = None
                continue
            if reason == "€" or recheck:
                require(reason in (None, "€"), f"领取引导检测到{reason}，未操作")
                if not recheck:
                    require(screen.dimmed_guide_token(self.frame, self.rows, self.directory),
                            "领取引导检测到€，未操作")
                    # Keep the initial observation as a veto. Never act on that frame.
                    recheck = True
                    previous = None
                    continue
                current = self._review_guide_wallet(reason, int(previous is not None))
                require(current and wallet in (None, current), "领取引导顶栏或余额复核失败，未操作")
                wallet = current
                if previous is not None:
                    x, y, w, h = self._roi((467, 4, 534, 52), "right", "top")
                    require(stable_control((previous, self.frame), (y, x, w, h)),
                            "领取引导顶栏变化，未操作")
            else:
                require(not reason, f"领取引导检测到{reason}，未操作")
            # Adjacent events can also have unclaimed items. Only the card underneath
            # the centred tutorial is evidence, and the button is never a target.
            if (not self.button("领取", self._bounds((556, 634, 724, 699), "center", "bottom"))
                    or not screen.match(self.frame, self.directory, "tickets", screen.ticket_icon_roi(self.layout(), 1000, 1153, 146), .87)):
                # A pulsing tutorial highlight briefly covers the entire tile.
                previous = None
                continue
            # Only the background outside the claim tile may dismiss this hint.
            x, y = self._pt((410, 192), "center", "center")
            cx, cy = self._pt((640, 416), "center", "center")
            if (previous is not None and stable_control((previous, self.frame), (y-18, x-28, 56, 36))
                    and stable_control((previous, self.frame), (cy-12, cx-29, 58, 24))):
                self.tap(x, y, "关闭领取说明")
                self.read(1.)
                return
            previous = snapshot_canvas(self.frame)
        raise SessionFault("领取引导的疑似价格仍在，未操作", "spending")

    def _extra_center_y(self):
        return max(0, (int(self.layout().canvas_height) - 720) // 2)

    def loot_card_selected(self):
        return screen.selected_loot(self.frame, self.text, self.images)

    def gallery(self):
        return screen.gallery(self.frame, self.text, self.directory)

    def _promo_evidence(self, rows):
        """Isolate the known passive banner. Keep every other warning and price."""
        import re
        from .mp_event_screen import _back_arrow
        from .nav_index import _detect_back_arrow
        from .screen_risk import dialog_conflict, spend_text

        self._last_promo_diag = ""
        if not self.gallery():
            top_mean = float(self.frame[:50].mean()) if getattr(self, "frame", None) is not None else 0.0
            feat = int("精选奖励" in self.text)
            t_icon = int(bool(screen.match(
                self.frame, self.directory, "tickets", screen.ticket_icon_roi(self.layout(), 1020, 1155, 152), .85
            ))) if getattr(self, "frame", None) is not None else 0
            self._last_promo_diag = f"gallery_unverified(top={top_mean:.0f},featured={feat},tickets_icon={t_icon})"
            return None
        if not (_back_arrow(self.frame) or _detect_back_arrow(self.frame)):
            self._last_promo_diag = "back_arrow_missing"
            return None

        # Match the non-interactive left promo hero banner across 16:9 / 16:10 / 3:2 / 20:9
        # without requiring fragile single-line exact punctuation or 0.98 pixel correlation.
        banner_top = int(round(self.layout().y_to_canvas(145, "top")))
        banner_bottom = int(round(self.layout().y_to_canvas(415, "center")))
        banner_left = int(round(self.layout().x_to_canvas(40, "left")))
        banner_right = int(round(self.layout().x_to_canvas(760, "left")))
        banner_rect = (banner_left, banner_top, banner_right, banner_bottom)
        title_rect = (banner_left, banner_top, int(round(self.layout().x_to_canvas(460, "left"))),
                      int(round(self.layout().y_to_canvas(330, "center"))))
        promo_danger = re.compile(
            r"确认|确定|取消|是否|价格|售价|兑换|元|円|[￥¥$€£]|蓝币|点券|网络|异常|断开|登录|CONFIRM|CANCEL|PRICE"
        )
        promo_copy = re.compile(
            r"(?:充值赛事)?赛事期间进行购买(?:[,，]?领取稀有奖励)?[。.]?|"
            r"充值赛事|领取稀有奖励[。.]?|累计充值|充值期间|充值活动"
        )

        has_promo_title = bool(
            screen.match(self.frame, self.directory, "promo_title", title_rect, .88)
        )
        rest = rows.copy()
        removed_title = False
        for row in list(rest):
            if not screen.region([row], banner_rect, .75):
                continue
            txt = screen.compact(row.get("text", ""))
            if not txt or promo_danger.search(txt):
                continue
            if txt == "限时充值奖励":
                has_promo_title = True
                removed_title = True
                rest.remove(row)
            elif promo_copy.fullmatch(txt):
                rest.remove(row)

        if not (has_promo_title and (removed_title or "限时充值奖励" in self.text)):
            self._last_promo_diag = "promo_banner_unverified"
            return None
        rest_risk = guard_reason(self.frame, rest)
        if rest_risk or dialog_conflict(rest, self.frame) or re.search(
                "确认|确定|取消|是否|价格|售价|兑换|CONFIRM|CANCEL|PRICE", spend_text(rest)):
            self._last_promo_diag = f"risk:{rest_risk or 'spend_text'}"
            return None
        balance = read_balances(self.frame, rows)
        if not balance:
            self._last_promo_diag = "balance_unreadable"
            return None
        tickets = self.current_tickets(rows=rows)
        if tickets is None:
            t_icon = int(bool(screen.match(
                self.frame, self.directory, "tickets", screen.ticket_icon_roi(self.layout(), 1030, 1153, 152), .85
            )))
            t_text = screen.text_in(rows, self._bounds((1100, 82, 1245, 142), "right", "top"), .50)
            self._last_promo_diag = f"tickets_unreadable(tickets_icon={t_icon},tickets_text={t_text!r})"
            return None
        return rest, balance, tickets

    def _ticket_page(self, box, cost):
        """Both gallery layouts use identical digit proof before checking the whole page."""
        from .selection_runtime import read_ocr_region

        split = screen.ticket_edge_label(cost)
        def line(roi):
            return read_ocr_region(self.ctx, self.frame, roi, model="english_v4", only_rec=True)

        if not screen.read_loot_zero(self.frame, box, line, split_edge=split):
            return None
        image = screen.loot_badge_ocr_frame(self.frame, box, split_edge=split)
        return self.reader.read(self.ctx, image, full_frame_roi(self.frame))

    def _promo_zero(self, rest, balance, tickets, cost):
        """Only the separate free tile beside a promotion can request verification."""
        if self.frame.shape[0] <= 730 or not (cost == "40正" or screen.ticket_edge_label(cost)):
            return None
        review = screen.loot_zero_review(self.frame, rest, self.directory, cost)
        if not review:
            return None
        point, box = review
        clean = self._ticket_page(box, cost)
        if not clean:
            return None
        checked = self._promo_evidence(clean)
        if (not checked or checked[1:] != (balance, tickets)
                or not any("限时充值奖励" in r.get("text","") for r in clean)
                or not any("精选奖励" in r.get("text","") for r in clean)):
            return None
        diag = {}
        found = screen.locate_loot_tile_points(self.frame, clean, self.directory, diag=diag)
        if (found != [point] or not diag.get("zero_badge") or diag.get("cost_text") not in ("0","今0","A0","山0")):
            return None
        return review

    def free_card_beside_promo(self):
        """A promotion is never actionable. Locate only the separate zero-ticket loot card by image."""
        self._promo_card_point = self._promo_review = self._promo_tickets = None
        evidence = self._promo_evidence(self.rows)
        if not evidence:
            return None
        rest, balance, self._promo_tickets = evidence
        tile_diag = {}
        points = screen.locate_loot_tile_points(self.frame, self.rows, self.directory, diag=tile_diag)
        if len(points) == 1:
            self._promo_card_point = points[0]
            return points[0][0], balance
        if not points and tile_diag.get("zero_badge") and tile_diag.get("card_hit"):
            self._promo_review = self._promo_zero(rest, balance, self._promo_tickets, tile_diag.get("cost_text"))
            if self._promo_review:
                self._promo_card_point = self._promo_review[0]
                return self._promo_card_point[0], balance
        self._last_promo_diag = (
            f"loot_tiles={len(points)}(centers={tile_diag.get('centers', 0)},"
            f"card={tile_diag.get('card_hit', 0)},cost_text={tile_diag.get('cost_text')!r},"
            f"zero_badge={tile_diag.get('zero_badge', 0)})"
        )
        return None

    def leave_promo(self):
        if "限时充值奖励" not in self.text:
            return
        from .viewport import snapshot_canvas
        from .vision import stable_control

        target = previous = last_image = last_point = last_review = expected_tickets = None
        for sample in self._control_checks():
            candidate = self.free_card_beside_promo()
            review = getattr(self, "_promo_review", None)
            tickets = getattr(self, "_promo_tickets", None)
            if candidate and target:
                require(candidate == target, "充值活动旁的零票卡或余额变化，未操作")
                require(tickets == expected_tickets, "充值活动旁的剩余票数变化，未操作")
            if candidate and not target:
                expected_tickets = tickets
            point = getattr(self, "_promo_card_point", None) if candidate else None
            if candidate and candidate == previous and review == last_review:
                require(point and point == last_point and point[0] == candidate[0],
                        "充值活动旁的零票卡位置变化，未操作")
                x, y = point
                require(stable_control((last_image, self.frame), (y-26, x-26, 52, 52)),
                        "充值活动旁的零票卡未静止，未操作")
                if review:
                    bx, by, bw, bh = review[1]
                    require(stable_control((last_image, self.frame), (by,bx,bw,bh)),
                            "充值活动旁的零票标记未静止，未操作")
                    self.record("promo_zero_review", frame=self.n, verified=True)
                self.record("promo_tile_confirmed", reads=sample, tickets=tickets)
                break
            target = target or candidate
            previous, last_point = candidate, point
            last_review = review
            last_image = snapshot_canvas(self.frame) if point else None
        else:
            diag = getattr(self, "_last_promo_diag", "")
            if diag:
                self.record("promo_skip_failed", diag=diag, frame=self.n)
            suffix = f"（{diag}）" if diag else ""
            raise SessionFault(f"充值活动旁未连续确认独立的零票赛事卡，未操作{suffix}", "transient")
        # Tap the exact image-matched unselected card body, never the bottom CTA strip.
        self.tap(x, y, "切换到零票赛事卡，跳过充值活动")
        for i in range(6):
            self.read(1.3 if not i else .35)
            if "限时充值奖励" in self.text:
                continue
            self.check_gallery()
            if (self.gallery() and self.loot_card_selected() and read_balances(self.frame, self.rows) == target[1]
                    and self.current_tickets() == expected_tickets):
                return
        raise SessionFault("未确认离开充值活动，未继续", "transient")

    def current_tickets(self, detail=False, *, rows=None):
        def read_line(roi):
            return self.reader.read(self.ctx, self.frame, roi, only_rec=True)

        count = screen.tickets(self.frame, self.rows if rows is None else rows, self.directory, detail,
                               reread=lambda roi: self.reader.read(self.ctx, self.frame, roi),
                               read_line=read_line)
        if count is None and detail and rows is None:
            previous = getattr(getattr(self, "base", None), "tickets", None)
            if screen.confirm_full_detail_meter(self.frame, self.rows, self.directory, read_line,
                                                previous=previous):
                return previous
        return count

    def _pack_surface_safe(self, rows):
        import re
        from .screen_risk import PRICE_OR_CONFIRMATION, price_near, spend_text, store_grid
        anchor = self._bounds((1206, 372, 1231, 388), "right", "center")
        x, y, r, b = anchor
        return (not store_grid(rows, frame=self.frame)
                and not PRICE_OR_CONFIRMATION.search(spend_text(rows, frame=self.frame))
                and not re.search("确认|确定|是否|取消|价格|售价|兑换|购买|充值|支付|订阅|付费|续费|包月",
                                  "".join(screen.compact(row["text"]) for row in rows))
                and not price_near(rows, dict(box=[x, y, r-x, b-y]), frame=self.frame))

    def _pack_multiplier_candidate(self, *, fresh=False):
        from .screen_risk import price_near
        if (self.layout().canvas_height <= 730 or "精选奖励" not in self.text
                or self._gallery_grade() not in tuple(screen.GRADES) or not self.gallery()
                or not self._pack_surface_safe(self.rows)):
            return False
        hits = [r for r in self.rows if screen.compact(r["text"]) in ("$x2", "$x^2")]
        roi = self._bounds((1180, 350, 1250, 414), "right", "center")
        pos = screen.match(self.frame, self.directory, "cup_pack_x2_tablet", roi, .985)
        grade = self._gallery_grade()
        if not pos and grade in ("A", "S", "D"):
            pos = screen.match(self.frame, self.directory, f"cup_pack_x2_tablet_{grade.lower()}", roi, .985)
        expected = self._pt((1218, 380), "right", "center")
        if not pos or max(abs(a-b) for a, b in zip(pos, expected)) > 3:
            return False
        if fresh and not hits:
            return not guard_reason(self.frame, self.rows)
        if len(hits) != 1 or hits[0]["confidence"] >= .85 or price_near(self.rows, hits[0], frame=self.frame):
            return False
        x, y, w, h = hits[0]["box"]
        return bool(20 <= w <= 35 and 14 <= h <= 26 and abs(x+w/2-pos[0]) <= 3
                    and abs(y+h/2-pos[1]) <= 3
                    and not guard_reason(self.frame, [r for r in self.rows if r is not hits[0]]))

    def _gallery_grade(self):
        return screen.event_title(self.rows, (), True, frame=self.frame)

    def _clean_pack_rows(self, title, wallet, tickets, index, read_full=None):
        # Excess sharpening splits the foil S into a spurious dollar sign.
        # Keep two independent observations and require the positive X2 on both.
        # The red D foil bleeds into the white multiplier if overexposed.
        gains = {"S": (.8, .9), "D": (.93, .90)}
        contrast = gains.get(title, (1.25, 1.18))[index % 2]
        if title == "S":
            blur = cv2.GaussianBlur(self.frame, (0, 0), 1.2)
            enhanced = cv2.addWeighted(self.frame, 1 + contrast, blur, -contrast, 0)
        elif title == "D":
            # Keep the ticket digit, wallet, and all other controls at native contrast.
            x, y, r, b = self._bounds((1190, 361, 1244, 399), "right", "center")
            enhanced = self.frame.copy()
            enhanced[y:b, x:r] = cv2.convertScaleAbs(self.frame[y:b, x:r], alpha=contrast)
        else:
            enhanced = cv2.convertScaleAbs(self.frame, alpha=contrast)
        clean = (read_full(enhanced) if read_full else
                 self.reader.read(self.ctx, enhanced, full_frame_roi(self.frame)))
        current = (screen.tickets(self.frame, clean, self.directory, False)
                   if read_full else self.current_tickets(rows=clean))
        require(not guard_reason(self.frame, clean) and self._pack_surface_safe(clean)
                and read_balances(self.frame, clean) == wallet
                and current == tickets
                and "精选奖励" in "".join(w["text"] for w in clean)
                and screen.event_title(clean, (), True, frame=self.frame) == title,
                "奖励卡疑似金额仍未排除")
        if title in ("S", "D"):
            badge = self._bounds((1198, 365, 1240, 397), "right", "center")
            label = screen.text_in(clean, badge, .80).upper()
            if not label:
                # Foil glare: losing a glyph resets the clean streak. Other
                # digits and other warnings cannot be retried as a blank.
                raw = screen.text_in(clean, badge, 0).upper()
                require(raw in ("", "X2", "×2"), "卡包倍数不一致")
                return None
            require(label in ("X2", "×2"), f"未确认 {title} 级杯卡包倍数")
        return clean

    def _review_pack(self):
        """Shared MFA/mobile gallery. Never act on the suspected observation."""
        from .screen_risk import clean_pair, review_wallet
        wallet = read_balances(self.frame, self.rows)
        title = self._gallery_grade()
        tickets = self.current_tickets()
        require(wallet and tickets is not None, "奖励卡复核前余额或票数不可读")
        same_wallet = review_wallet(*wallet)
        self.record("pack_multiplier_recheck", frame=self.n)
        attempts = 0

        def probe(delay):
            nonlocal attempts
            # Use the same bounded, out-of-phase pair as settlement and gauntlet.
            self.read(delay)
            require(self._pack_multiplier_candidate(fresh=True) and self._gallery_grade() == title
                    and same_wallet(*(read_balances(self.frame, self.rows) or (None, None)))
                    and self.current_tickets() == tickets, "复核期间奖励卡、余额或票数变化")
            attempts += 1
            return self._clean_pack_rows(title, wallet, tickets, attempts-1)

        clean = clean_pair(probe, interval=.32, attempts=6)
        require(clean, "奖励卡倍数未连续确认")
        self.rows = clean
        self.text = "".join(w["text"].replace(" ", "") for w in clean)

    def _review_gallery_amount(self):
        """Discard the first disputed frame. Never mix a clear read with an art proof."""
        import re
        from .screen_risk import clean_pair
        from .vision import stable_control
        if self.tape_mode != "daily_car_loot" or getattr(self, "_gallery_amount_reviewed", False):
            return False

        def disputed_box():
            mark = screen.disputed_background_amount(self.frame, self.rows)
            # Check for a second veto without treating any original word as safe.
            if mark and not guard_reason(self.frame, [w for w in self.rows if w is not mark]):
                return tuple(mark["box"])

        box = disputed_box()
        if not box:
            return False

        def identity():
            badge = screen.selected_zero_gallery(self.frame, self.rows, self.images)
            if not badge or not self.gallery() or not screen.dark_art_patch(self.frame, box):
                return None
            wallet = read_balances(self.frame, self.rows)
            tickets = self.current_tickets()
            point = self.button("进入", self._bounds((40, 620, 1240, 710), "stretch", "bottom"))
            if wallet and tickets is not None and point:
                return badge, wallet, tickets, point

        before = identity()
        if not before:
            return False
        self._gallery_amount_reviewed = True
        self.record("gallery_amount_wait", frame=self.n, box=box)
        reference = self.frame.copy()
        (bx, by), _, _, (x, y) = before
        regions = ((by-15, bx-25, 50, 30), (y-11, x-34, 68, 22), (box[1], box[0], *box[2:]))
        message = "战利品入口、金额或余额复核不一致，未操作"

        def probe(delay):
            self.check_start_budget()
            self.read(delay)
            self.check_start_budget()
            current = identity()
            require(current and current[:3] == before[:3] and abs(x-current[3][0]) <= 2
                    and abs(y-current[3][1]) <= 2
                    and all(stable_control((reference, self.frame), area) for area in regions), message)
            new_box = disputed_box()
            if guard_reason(self.frame, self.rows):
                require(new_box == box, message)
                return None
            if not new_box:
                return "clear"
            require(new_box == box, message)
            # Verify the disputed box on the untouched canvas, separate
            # from full-page OCR. Even a faint local price is a veto.
            from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, risk_words, spend_text
            from .screen_evidence import confidence
            left, top, width, height = box
            local = self.reader.read(self.ctx, self.frame, (left-6, top-6, width+12, height+12))
            require(local is not None and not risk_words(local)
                    and not CRITICAL.search(spend_text(local, frame=self.frame))
                    and not PRICE_OR_CONFIRMATION.search(spend_text(local, frame=self.frame))
                    and all(0 <= confidence(w, 1.) < .45 and not re.search(r"[0-9元円]", w["text"])
                            for w in local), message)
            return "verified_art"

        proof = clean_pair(probe, interval=.25, attempts=6, agrees=lambda a,b: a == b)
        if not proof:
            return False
        self._gallery_art_box = box if proof == "verified_art" else None
        self.record("gallery_amount_cleared", frame=self.n, reads=2, proof=proof)
        return True

    def check_gallery(self):
        from .screen_risk import PRICE_OR_CONFIRMATION, spend_text, store_grid
        reason = self.gallery_guard()
        if reason == "$" and self._pack_multiplier_candidate():
            self._review_pack()
            return
        if (not reason and self.tape_mode == "daily_car_loot" and "进入" in self.text
                and (mark := screen.disputed_background_amount(self.frame, self.rows))):
            if getattr(self, "_gallery_amount_reviewed", False):
                require(getattr(self, "_gallery_art_box", None) == tuple(mark["box"]),
                        "战利品金额复核后位置变化，未操作")
            else:
                require(self._review_gallery_amount(), "战利品背景金额未稳定，未操作")
            reason = self.gallery_guard()
        elif reason and self._review_gallery_amount():
            reason = self.gallery_guard()
        require(not reason, f"每日赛事列表检测到{reason}，未操作")
        require(not store_grid(self.rows, frame=self.frame)
                and not PRICE_OR_CONFIRMATION.search(spend_text(self.rows, frame=self.frame)),
                "每日赛事列表检测到商店、价格或确认提示，未操作")

    def loot_entry(self):
        """Classify the selected tile only. Never authorize an inner reward."""
        self.check_gallery()
        cta_rect = self._bounds((40, 620, 1240, 710), "stretch", "bottom")
        enter_pos = self.button("进入", cta_rect)
        claim_pos = None if enter_pos else self.button("领取", cta_rect)
        claim = claim_pos is not None
        pos = claim_pos if claim else enter_pos
        title = self._bounds((50, 195, 792, 251 + self._extra_center_y()), "left", "top")
        if not pos or screen.text_in(self.rows, title, .96 if claim else .80) != "每日车辆战利品":
            return None
        balance = read_balances(self.frame, self.rows)
        badge = screen.selected_loot(self.frame, self.text, self.images, minimum=.95 if claim else 0.)
        if not balance or not badge or not self.gallery():
            return None
        if claim:
            controls = screen.selected_claim_tile(self.frame, self.rows, self.directory, pos, badge)
            tickets = screen.tickets(self.frame, self.rows, self.directory)
            if controls and tickets is not None:
                return LootEntry(pos, balance, tickets, controls)
            return None
        x, y = pos
        stripe = self.frame[y-11:y+11, x-38:x+38]
        if (cv2.inRange(stripe,(0,206,140),(96,255,255)) > 0).mean() >= .46:
            return LootEntry(pos, balance)

    def _control_checks(self, initial_delay=0., *, selected=None):
        """Vary the sampling phase. Each captured frame is evaluated exactly once."""
        from .button_frames import retry_delay
        deadline = time.monotonic() + 35
        for i in range(16):
            delay = max(.25, retry_delay(i-1)) if i else initial_delay
            if time.monotonic() + delay >= deadline:
                return
            if delay:
                entry = selected() if selected else None
                if entry and entry.controls:
                    age = max(0., time.monotonic() - getattr(self, "captured_at", time.monotonic()))
                    self.read(max(.07, delay - age), selected=entry)
                else:
                    self.read(delay)
            yield i+1

    def enter(self):
        first, frames = None, []
        for sample in self._control_checks(selected=lambda: first):
            entry = self.loot_entry()
            if entry is None:
                frames.clear()
                continue
            if first:
                require(first.wallet == entry.wallet, "战利品入口余额变化")
                require(first.tickets == entry.tickets, "战利品入口或票数变化")
                if max(abs(a-b) for a,b in zip(entry.point, first.point)) > 3:
                    frames.clear()
            if not frames:
                first = entry
            frames = [*frames[-2:], self.frame.copy()]
            if entry.stable(frames):
                self.record("loot_entry_confirmed", reads=sample, frames=len(frames), tickets=entry.tickets)
                self.tap(*entry.point, "enter free loot")
                self.read(1.4)
                if entry.controls:
                    self._confirm_loot_landing(entry)
                return
        raise SessionFault("战利品标题、零票标记或进入按钮未连续确认，未操作", "transient")

    def _confirm_loot_landing(self, entry):
        """After the yellow outer button, only observe. Never try it again."""
        streak = 0
        for i in range(10):
            if i:
                self.read(.4)
            self.guard()
            if self.hub():
                wallet = read_balances(self.frame, self.rows)
                tickets = screen.tickets(self.frame, self.rows, self.directory)
                if wallet and tickets is not None:
                    require((wallet,tickets) == (entry.wallet,entry.tickets), "战利品内页余额或票数变化")
                    streak += 1
                    if streak == 2:
                        self.record("loot_hub_verified", tickets=tickets)
                        return
                    continue
            streak = 0
        raise SessionFault("战利品内页未连续核实，未重复进入", "transient")

    def _recheck_loot_badge(self, reference, wallet):
        """Discard the disputed frame. Require two independent original digits and clean pages."""
        from .screen_risk import clean_pair
        point, box = reference
        title, tickets = self._gallery_grade(), self.current_tickets()
        if title not in tuple(screen.GRADES) or tickets is None or not self._pack_surface_safe(self.rows):
            return None
        checks = []
        def probe(delay):
            self.read(delay)
            self.check_gallery()
            require(self.gallery() and self._gallery_grade() == title and self.current_tickets() == tickets
                    and read_balances(self.frame,self.rows) == wallet and self._pack_surface_safe(self.rows),
                    "零票复核期间列表、余额或票数变化，未操作")
            diag = {}
            current = screen.locate_loot_tile_points(self.frame,self.rows,self.directory,diag=diag)
            short = self.frame.shape[0] == 720
            if current and current != [point]:
                raise SessionFault("零票卡片位置冲突，未操作", "transient")
            if (short or not current) and screen.loot_zero_review(
                    self.frame, self.rows, self.directory, diag.get("cost_text"),
                    direct=bool(current)) != reference:
                raise SessionFault("零票卡片、票标或金额冲突，未操作", "transient")
            art = self.match("loot", self._bounds((0,440,1280,720), "stretch","bottom"), .91)
            require(not art or abs(art[0]-point[0]) <= round(12*self.frame.shape[0]/720),
                    "战利品两种图标定位冲突")
            clean = self._ticket_page(box, diag.get("cost_text"))
            if clean is None:
                checks.append("original_digit")
                return None
            require(not guard_reason(self.frame,clean) and self._pack_surface_safe(clean)
                    and read_balances(self.frame,clean) == wallet and self.current_tickets(rows=clean) == tickets
                    and screen.event_title(clean,(),True,frame=self.frame) == title
                    and "精选奖励" in "".join(w["text"] for w in clean), "复核时发现价格或页面不一致")
            diag = {}
            verified = screen.locate_loot_tile_points(self.frame,clean,self.directory,diag=diag)
            if verified != [point] or not diag.get("zero_badge") or "0" not in (diag.get("cost_text") or ""):
                checks.append("page_badge")
                return None
            if short:
                x, y, w, h = box
                digit = screen.region(clean, (x+w//2, y, x+w, y+h), .90)
                if diag["cost_text"] != "0" or len(digit) != 1 or digit[0][2] != "0":
                    checks.append("page_digit")
                    return None
            checks.append("verified")
            return point
        result = clean_pair(probe, interval=.32, attempts=6 if self.frame.shape[0] == 720 else 4)
        self.record("loot_zero_review", frame=self.n, verified=bool(result), checks=checks)
        return result

    def locate_loot(self):
        """Retry stationary samples before scrolling. Never tap a stale card."""
        previous = wallet = None
        # A flashing shield can transiently overlap both the ticket and its
        # amount. Once we see the card, never turn an unreadable price into
        # evidence of absence. Only a fresh pair of normal readings can act.
        disputed = False
        last_point = last_body = ticket_count = None
        for attempt in range(14):
            if attempt >= 5 and not disputed:
                break
            if attempt:
                self.read(.32 if not disputed else (.27, .41, .35)[attempt % 3])
            if disputed:
                self.check_start_budget()
                require("限时充值奖励" not in self.text, "daily_loot_card_unverified")
            if "限时充值奖励" in self.text:
                self.leave_promo()
                return "selected"
            self.check_gallery()
            if self.loot_card_selected():
                return "selected"
            balance = read_balances(self.frame, self.rows)
            if not self.gallery() or not balance:
                previous = None
                continue
            require(wallet is None or wallet == balance, "查找战利品期间余额变化")
            wallet = balance
            diag = {}
            tile_pts = screen.locate_loot_tile_points(self.frame, self.rows, self.directory, diag=diag)
            if diag.get("card_hit") and not tile_pts:
                self._saw_loot_art = True
                disputed |= bool(diag.get("zero_badge"))
                self.record("loot_tile_unverified", frame=self.n, **diag)
                if not getattr(self, "_saved_tile_miss", False):
                    self.save()
                    self._saved_tile_miss = True
                review = screen.loot_zero_review(self.frame,self.rows,self.directory,diag.get("cost_text"))
                if review:
                    verified = self._recheck_loot_badge(review,wallet)
                    if verified:
                        self.tap(*verified,"loot card")
                        self.read(1.15)
                        return "card"
                    if self.frame.shape[0] == 720:
                        # A located card with an unresolved price is not a
                        # missing event. Do not scroll it away and retry.
                        raise SessionFault("零票卡片金额未连续核实，未操作", "transient")
                    raise SessionFault("daily_loot_card_unverified", "transient")
                # Do not authorize a fallback from the same disputed frame.
                if disputed:
                    previous = None
                    continue
            points = [p[0] for p in tile_pts]
            pt_by_x = {p[0]: p[1] for p in tile_pts}
            require(len(points) <= 1, "战利品卡片重复")
            layout = self.layout()
            canvas_h, canvas_w = layout.canvas_height, layout.canvas_width
            ratio = canvas_h / 720.0 if canvas_h > 730 else 1.0
            dy = int(round(481 * ratio - 481)) if ratio > 1.0 else int(round(layout.y_to_canvas(481, "bottom") - 481))
            art = self.match("loot", self._bounds((0, 440, 1280, 720), "stretch", "bottom"), .91)
            centers = list(screen.timed_centers(self.frame))
            if art:
                self._saw_loot_art = True
                # The large illustration may survive a blinking notification
                # over the price. It can preview a tile, never authorize Enter.
                matches = [x for x in centers if 100 <= x <= canvas_w - 110 and abs(x - art[0]) <= int(round(12 * ratio))
                           and screen.is_zero_ticket_badge_text(
                               screen.text_in(self.rows, (x + int(35 * ratio), int(476 * ratio), x + int(92 * ratio), int(516 * ratio)), 0)
                           )]
                if len(matches) == 1:
                    require(not points or abs(points[0] - matches[0]) <= int(round(10 * ratio)), "战利品两种图标定位冲突")
                    if not points and not disputed:
                        points = matches
            if points:
                x = points[0]
                if disputed:
                    count = self.current_tickets()
                    if (not diag.get("zero_badge") or "0" not in (diag.get("cost_text") or "")
                            or count is None):
                        previous = None
                        continue
                    require(ticket_count in (None, count), "零票复核期间票数变化，未操作")
                    ticket_count = count
                    y = pt_by_x[x]
                    body = self.frame[y-26:y+26, x-26:x+26]
                    if (last_point != (x, y) or body.shape[:2] != (52, 52)
                            or last_body is None or cv2.absdiff(body, last_body).mean() >= 2):
                        previous = None
                    last_point, last_body = (x, y), body.copy()
                if previous and abs(previous - x) <= 3:
                    if disputed:
                        self.record("loot_tile_reacquired", frame=self.n, reads=attempt+1, tickets=ticket_count)
                    self.tap(x, pt_by_x.get(x, int(round(570 * ratio))), "loot card")
                    self.read(1.15)
                    return "card"
                previous = x
            else:
                previous = None
                if attempt >= 2 and centers and not disputed:
                    return "scroll"
        require(not disputed, "daily_loot_card_unverified")
        return "wait"

    def hub(self):
        dy = self._extra_center_y()
        is_tall = getattr(self, "frame", None) is not None and int(self.frame.shape[0]) > 730
        rect = self._bounds((130, 145, 395, 240 + dy) if is_tall else (140, 155, 370, 230 + dy), "left", "top")
        return ("每日车辆战利品" in self.text and "俱乐部奖励" in self.text
                and "红币" not in self.text and "额外图纸" not in self.text
                and self.match("hub_zero", rect, .88 if is_tall else .96)
                and self.button("比赛", self._bounds((965, 626, 1225, 704), "right", "bottom")))

    def garage(self):
        pos=self.hub()
        require(pos,"not verified loot hub")
        self._garage_started = time.monotonic()
        self.tap(*pos,"open D selection")
        self.read(1.4,visual_only=True)

    def guard(self):
        from .common_popups import classify_common_popup
        from .popup_model import CommonPopupKind as Kind
        from .screen_risk import auto_claim_footnote_rows, garage_logo_rows
        rows=auto_claim_footnote_rows(garage_logo_rows(self.rows,self.frame),self.frame)
        if rows is not self.rows:
            self.record("garage_logo_verified",frame=self.n)
        popup=classify_common_popup(rows,frame=self.frame,allow_settlement=True)
        if popup:
            self.record("popup_block",kind=popup.kind.value,reason=popup.reason,frame=self.n)
            if popup.kind == Kind.CONCURRENT_LOGIN:
                fault_kind = "session"
            elif popup.kind in (Kind.CONNECTION_ERROR, Kind.SERVER_ERROR):
                fault_kind = "network"
            elif popup.kind in (Kind.FORBIDDEN_PURCHASE, Kind.REFILL_MODAL,
                                Kind.SYNDICATE_HAZARD_FULL, Kind.YELLOW_PROMO_POPUP):
                fault_kind = "spending"
            else:
                fault_kind = "transient"
            raise SessionFault("popup guard: "+popup.kind.value, fault_kind)

    def verified_car(self):
        """Native car identity snapshot (including four performance figures and the exact verified frame)."""
        fuel = getattr(self, "fuel_detail", None) or {}
        detail = getattr(self, "car_detail", None) or {}
        shown = getattr(self, "car_frame", None)
        if shown is None:
            shown = getattr(self, "frame", None)
        return dict(
            figures=getattr(self, "car_figures", None),
            rating=detail.get("rating"),
            capacity=fuel.get("fuel_max"),
            fuel=fuel.get("fuel_cur"),
            tickets=None,
            price=0,
            shown=shown,
            day=getattr(self, "verified_day", None),
        )

    def stable_hub_balance(self, before=None, *, steady=2, on_balance=None):
        """Only retry observations. Never tap again to resolve an uncertain payout."""
        need = max(2, int(steady))
        previous = None
        streak = 0
        prev_start = None
        for attempt in range(7 if need <= 2 else 7 + (need - 2) * 2):
            if attempt:
                self.read(.38)
            if (before is not None and "交易价格" in getattr(self, "text", "") and "你获得了这些奖励" in self.text
                    and not self.hub() and self.trade_prize()):
                raise _LateTradePrize
            self.guard()
            if not self.hub() or "同步中" in getattr(self, "text", ""):
                if on_balance is not None:
                    on_balance(None, getattr(self, "captured_start_at", None), getattr(self, "captured_at", None))
                previous, streak, prev_start = None, 0, None
                continue
            try:
                current = self.amounts()
            except RuntimeError as exc:
                if str(exc) != "balance not readable":
                    raise
                if on_balance is not None:
                    on_balance(None, getattr(self, "captured_start_at", None), getattr(self, "captured_at", None))
                previous, streak, prev_start = None, 0, None
                self.record("balance_unreadable", attempt=attempt + 1)
                continue
            start_at = getattr(self, "captured_start_at", None)
            done_at = getattr(self, "captured_at", None)
            if start_at is None:
                start_at = done_at
            if on_balance is not None:
                on_balance(current, start_at, done_at)
            if getattr(self, "_frame_valid", True) is False:
                previous, streak, prev_start = None, 0, None
                continue
            if before is not None:
                actual = self.race_wallet(current)
                require(actual[0] == before[0], "blue balance changed", kind="wallet")
                require(0 <= actual[1] - before[1] <= 20000, "unverified payout", kind="wallet")
                if actual[1] == before[1] and attempt < 5:
                    previous, streak, prev_start = None, 0, None
                    continue
            gap = (prev_start is not None and done_at is not None and done_at - prev_start > 5.0)
            if current == previous and not gap:
                streak += 1
            else:
                previous, streak = current, 1
            prev_start = start_at
            if streak >= need:
                self.verified_day = game_date().isoformat()
                self.record("hub_confirmed", reads=attempt + 1)
                return current
        raise SessionFault("unstable hub or balance", "transient")

    def amounts(self):
        from .mp_stats import parse_top_bar_currencies
        vals=parse_top_bar_currencies(self.rows,frame=self.frame)
        require(None not in vals.values(),"balance not readable")
        return vals["blue_tokens"],vals["coins"]

    def garage_visible(self):
        dy = self._extra_center_y()
        return bool(self.match("garage", self._bounds((40, 60, 375, 180 + dy // 2), "left", "top"), .92))

    def left_edge(self):
        return self._loot_origin(self.frame)

    @staticmethod
    def _loot_origin(frame):
        # Empty blue margin followed by both first-column card borders, independent of car.
        canvas, layout = try_to_height_720p(frame)
        if canvas is None:
            return False
        ch = int(canvas.shape[0])
        dx = int(round(layout.x_to_canvas(49, "left") - 49))
        scales = template_scales(ch)
        for sc in scales:
            ok = True
            m0 = int(round(49 * sc)) + dx
            m1 = int(round(89 * sc)) + dx
            b0 = int(round((93 if sc == 1.0 else 92) * sc)) + dx
            b1 = int(round((101 if sc == 1.0 else 102) * sc)) + dx
            bh = int(round(195 * sc))
            for ref_y in (210, 450):
                y = int(round(layout.y_to_canvas(ref_y, "center"))) if sc == 1.0 else int(round(ref_y * sc))
                band = canvas[max(0, y):min(ch, y + bh)]
                if band.shape[0] < 160 or b1 > canvas.shape[1]:
                    ok = False
                    break
                if (band[:, m0:m1].max(axis=2) < 105).mean() < .94:
                    ok = False
                    break
                if (band[:, b0:b1].min(axis=2) > 130).mean(axis=0).max() < .8:
                    ok = False
                    break
            if ok:
                return True
        return False

    def wait_for_garage(self):
        # During loading poll only the header. Always OCR and guard fresh frames before input.
        from .car_slots import stationary
        started = time.monotonic()
        deadline = started + 55
        daily = self.tape_mode == "daily_car_loot"
        entry = getattr(self, "_garage_started", None)
        self._garage_started = None
        # A title detected late and a carousel still moving under an early
        # title need different remedies. Collect times only, no extra frames.
        probe = dict(title_reads=0, first_title_ms=None, moving=0, lost_title=0, ocr_ms=None)
        while time.monotonic()<deadline:
            probe["title_reads"] += 1
            if self.garage_visible():
                if daily:
                    if probe["first_title_ms"] is None and entry is not None:
                        probe["first_title_ms"] = round(1000 * (time.monotonic() - entry))
                    # The header is visible before the auto-scroll to the last car.
                    before = self.frame.copy()
                    self.read(.22, visual_only=True)
                    if not stationary(before, self.frame):
                        probe["moving"] += 1
                        continue
                self.read(.10 if daily else .55)
                if self.garage_visible():
                    if daily:
                        now = time.monotonic()
                        captured_at = getattr(self, "captured_at", None)
                        if captured_at is not None:
                            probe["ocr_ms"] = round(1000 * (now - captured_at))
                        if entry is not None:
                            probe["total_ms"] = round(1000 * (now - entry))
                        self.record("garage_visible", probe=probe)
                    else:
                        self.record("garage_visible")
                    return
                probe["lost_title"] += 1
            self.read(.18 if daily else .36,visual_only=True)
        if daily:
            self.record("garage_timeout", probe=probe)
        self.read()
        raise RuntimeError("not car list")

    def guard_after_reset(self):
        # The spinning badge beside the ticket counter occasionally reads as a
        # currency symbol. No input while suspect. Require two new clean frames.
        suspect=[r for r in self.rows if r["text"].strip() in ("￥","¥","£","$","€")]
        if len(suspect)==1 and suspect[0].get("confidence",1)<.4:
            x,y,w,h=suspect[0]["box"]
            bx0, by0, bx1, by1 = self._bounds((925, 82, 950, 106), "right", "top")
            if (bx0<=x<=bx1 and by0<=y<=by1 and 15<=w<=36 and 15<=h<=36
                    and self.left_edge() and "车辆选择" in self.text and "选择参与此赛事的车辆" in self.text):
                from .common_popups import classify_common_popup
                rest=[r for r in self.rows if r is not suspect[0]]
                if not classify_common_popup(rest,frame=self.frame,allow_settlement=True):
                    self.record("ticket_badge_recheck")
                    for _ in range(2):
                        self.read(.42)
                        require(self.garage_visible() and self.left_edge(),"garage lost on recheck")
                        self.guard()
                    return
        self.guard()

    def guard_garage_list(self, *, after_swipe):
        if after_swipe:
            self.guard_after_reset()
        else:
            self.guard()

    def _checked_list(self, balance, *, after_swipe=False):
        from .garage_reset import verify_list_risk
        self.check()
        require(self.garage_visible(), "garage lost after reset" if after_swipe else "garage lost")
        self.guard_garage_list(after_swipe=after_swipe)
        verify_list_risk(self)
        if balance is not None:
            require("车辆选择" in self.text and read_balances(self.frame, self.rows) == balance,
                    "garage_reset_unverified")

    def reset_garage(self, *, event_balance=None):
        from .car_slots import daily_head, stationary
        from .garage_reset import reapply_daily_filter, seek_origin

        balance = event_balance if event_balance is not None else getattr(self, "slot_balance", None)

        def checked(*, after_swipe=False):
            self._checked_list(balance, after_swipe=after_swipe)
            return self.frame.copy()

        def rewind(_, attempt):
            self.check()
            self.record("garage_reset", attempt=attempt)
            require(touch_swipe(self.ctx, self._pt((163, 344), "center", "center"),
                                self._pt((1150, 344), "center", "center"), 275), "reset swipe failed")
            self.read(1.15)
            return checked(after_swipe=True)

        def observe():
            self.read(.25)
            return checked()

        # Some event cards use a blue border. The auto loot path retains its
        # original white-border check and initial reset gesture.
        anchor = daily_head if event_balance is not None else lambda _: self.left_edge()
        result = seek_origin(checked(), at_origin=anchor, observe=observe, rewind=rewind,
                             same=stationary, limit=6, force_first=event_balance is None, stall_limit=2)
        if result is not None:
            self.record("garage_left", attempt=result[1])
            return
        self.record("garage_reset_retry", reason="garage left edge not confirmed")
        require(balance is not None, "garage_reset_unverified")
        reapply_daily_filter(self, balance, daily_head if event_balance is not None else self._loot_origin)

    def catalog(self,car):
        if not hasattr(self,"catalog_rows"):
            from .mp_car_selection import max_rank_catalog
            rows=max_rank_catalog(self.bundle_root)
            self.catalog_rows={}
            for key,title in TITLES.items():
                matches=[(rank,stars) for name,rank,stars in rows if name==title]
                if len(matches)==1:
                    self.catalog_rows[key]=matches[0]
        require(car in self.catalog_rows,"missing or ambiguous vehicle catalog entry")
        return self.catalog_rows[car]

    def _car_search_bounds(self):
        x0, y0, x1, y1 = self._bounds((0, 190, 1280, 680), "stretch", "center")
        fh = int(self.frame.shape[0])
        if fh > 730:
            return (x0, min(190, y0), x1, max(y1, fh - 36))
        return (x0, y0, x1, y1)

    def _car_scale(self, car):
        scales = getattr(self, "_last_match_scales", None)
        if isinstance(scales, dict) and car in scales:
            return float(scales[car])
        return 1.0

    def card_ready(self,car,pos):
        x,y=pos
        fh, fw = self.frame.shape[:2]
        known = getattr(self, "_last_match_scales", None)
        if isinstance(known, dict) and car in known:
            cand_scales = (float(known[car]),)
        else:
            cand_scales = template_scales(fh, rounded=True)
        slots = self.catalog(car)[1] if car in FULL_STAR else 0
        for sc in cand_scales:
            min_x = int(round(390 * sc))
            min_y = int(round(80 * sc))
            dy_b0 = int(round(95 * sc))
            dy_b1 = int(round(128 * sc))
            dx_b0 = int(round(390 * sc))
            dx_b1 = int(round(291 * sc))
            if x < min_x or y < min_y or y + dy_b1 > fh or x - dx_b1 > fw:
                continue
            badge = self.frame[y + dy_b0 : y + dy_b1, x - dx_b0 : x - dx_b1]
            if cv2.countNonZero(cv2.inRange(badge, (0, 175, 120), (130, 255, 245))) < 120:
                continue
            if car in FULL_STAR:
                # Sample only the catalogued star slots. Gold card backgrounds can
                # otherwise look like extra stars to a free-running counter.
                r_half = 4 if sc == 1.0 else max(4, int(round(4 * sc)))
                dy_s0 = int(round(78 * sc))
                dy_s1 = int(round(69 * sc))
                stars_ok = True
                for i in range(slots):
                    cx = x - int(round((367 - 20 * i) * sc))
                    patch = self.frame[y - dy_s0 : y - dy_s1, max(0, cx - r_half) : min(fw, cx + r_half + 1)]
                    if patch.size == 0 or cv2.countNonZero(cv2.inRange(patch, (0, 190, 215), (158, 255, 255))) < 24:
                        stars_ok = False
                        break
                if not stars_ok:
                    continue
            return True
        return False

    def verified_stars(self,car):
        if car not in FULL_STAR:
            return True
        from .mp_detail_match import detail_star_check
        _,slots=self.catalog(car)
        stars=detail_star_check(self.frame,dict(min_stars=slots,max_missing_stars=0))
        return stars["reason"] is None and stars["lit"]==stars["total"]==slots

    def _open_ready_card(self, car, pos, swipes, direct, *, balance=None):
        """Reacquire the same available card before opening its detail, never start here."""
        self.read(.18)
        if balance is not None:
            self._checked_list(balance)
        else:
            self.guard()
            if not self.garage_visible():
                return False
        check = self.match(car, self._car_search_bounds(), .91)
        if not check or max(abs(a-b) for a, b in zip(check, pos)) > 4 or not self.card_ready(car, check):
            return False
        self.record("selection_path", car=car, swipes=swipes, direct=direct)
        self.tap(check[0]-int(round(200 * self._car_scale(car))), check[1], "select "+car)
        if self.tape_mode == "daily_car_loot":
            # The blue transition between the two pages has no currency bar.
            # These samples only time the first full read. verify() still needs
            # two independent details including the current wallet and fuel.
            from .button_frames import play_pulse
            for attempt in range(13):
                self.read(.11 if attempt else .70, visual_only=True)
                if (all(self.zero_detail_marks())
                        and not play_pulse(self.frame, self._pt((1060,650), "right", "bottom"))):
                    break
            self.read(.03)
        else:
            self.read(1.65)
        return True

    def choose(self, order):
        self.garage_filter_used = False
        self.wait_for_garage()
        if getattr(self, "positions_only", False):
            return self.numbered_card(None, self.slot_hint, self.slot_balance, loot=True)
        continuing=self.garage_initialized
        self.tried_slot = False
        hint = getattr(self, "slot_hint", None)
        if hint and hint[0] == TITLES[order[0]] and order[0] not in getattr(self, "drained", ()):
            self.guard()
            pos = self.match(order[0], self._car_search_bounds(), .91)
            if pos and pos[0] >= int(round(390 * self._car_scale(order[0]))):
                # Keep a visible first choice ahead of any position hint.
                return self.scan_cards(order, continuing)
            self.tried_slot = True
            selected = self.numbered_card(*hint, self.slot_balance, loot=order[0])
            if selected:
                self.garage_initialized = True
                return selected
            continuing = False
        if not continuing:
            # The game can centre the last car even across independent rotation
            # sessions. Only the current first choice can make a rewind redundant.
            balance = getattr(self, "slot_balance", None)
            first = order[0]
            if (self.tape_mode == "daily_car_loot" and not hint and balance is not None
                    and first not in getattr(self, "drained", ())):
                self._checked_list(balance)
                pos = self.match(first, self._car_search_bounds(), .91)
                if (pos and self.card_ready(first, pos)
                        and self._open_ready_card(first, pos, 0, True, balance=balance)):
                    self.garage_initialized = True
                    return first
            self.reset_garage()
            self.garage_initialized=True
        else:
            self.record("garage_auto_position",preferred=order[0])
        return self.scan_cards(order, continuing)

    def numbered_card(self, title, ordinal, balance, *, loot=None):
        """Use an anchored slot only to open a detail. Protect every new viewport."""
        from .car_slots import (daily_head, daily_card, displacement, slot_number, stationary,
                                stationary_with_wallet, SlotOrder)
        vehicles = screen.catalog(self.bundle_root)
        direct = isinstance(ordinal, SlotOrder)
        order = ordinal if direct else (slot_number(ordinal),)
        self.record("car_slot_probe", order=list(order), title=title)

        def check():
            self.check()
            self.guard()
            verify_list_risk(self, blocked="选车顺位复核发现风险，未操作")
            require(self.garage_visible() and "车辆选择" in self.text, "顺位选车时列表变化")
            require(balance and read_balances(self.frame, self.rows) == balance,
                    "顺位选车时余额未确认")

        def swipe(start, end, *, align=False):
            self.check()
            sy = int(round(self.layout().y_to_canvas(344, "center")))
            sx1 = int(round(self.layout().x_to_canvas(start, "center")))
            sx2 = int(round(self.layout().x_to_canvas(end, "center")))
            require(touch_swipe(self.ctx, (sx1, sy), (sx2, sy), 206 if align else 130,
                                end_hold_ms=0 if align else 149), "选车顺位翻页失败")
            prior = None
            for _ in range(26):
                self.read(.065, visual_only=True)
                require(self.garage_visible() and not guard_reason(self.frame, []),
                        "顺位翻页时出现遮挡，未继续操作")
                if prior is not None and stationary(prior, self.frame):
                    # OCR once on the settled screen for the common spend
                    # guard and wallet. Movement itself is measured visually.
                    self.rows = self.reader.read(self.ctx, self.frame, FULL)
                    self.text = "".join(r["text"].replace(" ", "") for r in self.rows)
                    check()
                    return
                prior = self.frame.copy()
            raise RuntimeError("选车列表仍在移动，未继续操作")

        def locate():
            car = daily_card(self.frame, self.rows, ordinal, moved, title, vehicles)
            if car and loot and not direct and not self.card_ready(loot, (car.x+245, car.y-25)):
                return None
            return car

        def recheck():
            self.read(.22)
            check()
            return self.frame.copy()

        def align(_, attempt):
            swipe(163, 1150, align=True)
            return self.frame.copy()

        from .garage_reset import reapply_daily_filter, seek_origin, verify_list_risk
        check()
        moved = None
        for ordinal in order:
            goal = 236 + 475*((slot_number(ordinal)-1)//2)
            if moved is None or goal-moved < 145:
                if not seek_origin(self.frame.copy(), at_origin=daily_head, observe=recheck,
                                   rewind=align, same=stationary, limit=11, stall_limit=2):
                    reapply_daily_filter(self, balance, daily_head)
                    check()
                moved = 0
            for _ in range(ordinal+2):
                if goal-moved <= 1050:
                    break
                old = self.frame.copy()
                wide = goal-moved > 1500
                start, end = (1130, 118) if wide else (957, 414)
                swipe(start, end)
                delta = displacement(old, self.frame, wide=wide)
                if delta == 0 and stationary(old, self.frame):
                    break
                if not delta or delta < 35:
                    self.record("car_slot_skip", reason="unconfirmed_scroll", delta=delta)
                    return None
                moved += delta
                self.record("car_slot_shift", delta=delta, offset=moved)
            card = locate()
            if not card:
                self.record("car_slot_skip", ordinal=ordinal, reason="absent_unavailable_or_conflict")
                continue
            visible = screen.identify(card.title, vehicles) if card.title else None
            break
        else:
            return None
        x, y = card.x, card.y
        previous = self.frame.copy()
        self.read(.045, visual_only=True)
        require(self.garage_visible() and not guard_reason(self.frame, []), "顺位点击前出现遮挡")
        # Do not OCR the same car twice. Require the wallet and both rows
        # to be still, then reacquire the occupied slot on the fresh frame.
        fresh = locate()
        if (not fresh or abs(fresh.x-x) > 3 or fresh.y != y
                or not stationary_with_wallet(previous, self.frame)
                or cv2.absdiff(previous[y-96:y+68,x-92:x+114], self.frame[y-96:y+68,x-92:x+114]).mean() >= 6):
            self.record("car_slot_skip", reason="changed_card")
            self.read()
            check()
            return None
        self.tap(fresh.x, fresh.y, f"按顺位 {ordinal} 查看 {title or visible or '车辆详情'}")
        self.read(.91)
        if direct:
            self.slot_visible = visible
            return ordinal
        return loot or title

    def scan_cards(self, order, continuing):
        swipes=0
        aligned=set()
        seen=set()
        # An earlier card may be visible before the preferred one. Remember the
        # scan offset only for navigation, never for a click.
        fallback=None
        scroll=0
        returning=False
        waits = iter((60, 120, 300))
        depleted_offset = None
        for turn in range(12):
            require(self.garage_visible(),"garage lost while scanning")
            self.guard()
            cards={c:self.match(c, self._car_search_bounds(), .91) for c in order}
            if continuing and turn==0 and not cards[order[0]]:
                self.read(.38)
                continue
            self.record("garage_scan",swipes=swipes,visible=cards)
            seen.update(c for c,pos in cards.items() if pos and pos[0]>=int(round(390 * self._car_scale(c))))
            reverse=False
            shifted=False
            for car in order:
                pos=cards[car]
                if not pos:
                    continue
                x,y=pos
                min_x = int(round(390 * self._car_scale(car)))
                if x<min_x:
                    if car not in aligned:
                        aligned.add(car)
                        reverse=True
                        break
                    continue
                if not self.card_ready(car,pos):
                    self.record("card_skip",car=car,reason="fuel_or_stars_unverified")
                    continue
                rank=order.index(car)
                if not returning and any(c not in seen for c in order[:rank]):
                    if fallback is None:
                        fallback=(rank,scroll)
                        if scroll<2:
                            break
                    elif rank>fallback[0]:
                        break
                if self._open_ready_card(car, pos, swipes, continuing and not swipes):
                    return car
                shifted = True
                break
            if shifted:
                continue
            # Wait only with a visible card we drained ourselves. No paid refill,
            # new garage reset or speculative detail click on an unknown page.
            if fallback is None and not reverse and any(
                    cards[c] and cards[c][0] >= 390 for c in getattr(self, "drained", ())):
                depleted_offset = scroll
                if seen.issuperset(order) or swipes >= 4 or returning:
                    if getattr(self, "skip_cooldown", False) and self.drained.issuperset(order):
                        self.record("cooldown_skip", cars=sorted(self.drained))
                        raise LootLimitReached("本轮目标车已用完最后一格油，跳过回油等待")
                    delay = next(waits, None)
                    require(delay is not None, "未确认自然回油，已停止")
                    self.check_start_budget(wait_seconds=delay)
                    self.record("natural_refill",seconds=delay)
                    self.read(delay)
                    self.check()
                    self.check_start_budget()
                    self.guard()
                    continue
            self.check()
            swipes+=1
            if swipes > 5:
                if getattr(self, "slot_hint", None) and not getattr(self, "tried_slot", False):
                    title, number = self.slot_hint
                    car = next((k for k in order if TITLES[k] == title), None)
                    if car and car not in seen and car not in getattr(self, "drained", ()):
                        selected = self.numbered_card(title, number, self.slot_balance, loot=car)
                        if selected:
                            return selected
                raise RuntimeError("no usable car")
            if (fallback is None and depleted_offset is not None and
                    scroll > depleted_offset and (swipes >= 3 or returning) and not reverse):
                returning=True
                reverse=True
                start,end=(200,345),(1100,345)
                scroll-=1
            elif fallback and scroll>fallback[1] and not reverse:
                returning=True
                reverse=True
                start,end=(200,345),(1100,345)
                scroll-=1
            elif reverse:
                start,end=(370,345),(675,345)
            else:
                start,end=(1100,345),(200,345)
                scroll+=1
            self.record("garage_swipe",attempt=swipes,reverse=reverse)
            require(touch_swipe(self.ctx, self._pt(start, "center", "center"),
                                self._pt(end, "center", "center"), 500, end_hold_ms=320), "list swipe")
            self.read(.88)
        raise RuntimeError("no preferred car")

    def zero_detail_marks(self):
        """Shared evidence for a loot detail, never authority to enter or start."""
        tall = self.layout().canvas_height > 730
        grade = self._bounds((990, 88, 1120, 195) if tall else (1020, 95, 1100, 175), "right", "top")
        ticket = self._bounds((1060, 595, 1220, 700) if tall else (1080, 606, 1200, 692), "right", "bottom")
        return (bool(self.match("class_d", grade, .87 if tall else .90)),
                bool(self.match("start_zero", ticket, .88 if tall else .92)))

    def _touchdrive_off_target(self):
        """Only a labelled OFF selector with an unlit ON half can be changed."""
        from .mp_classic_screen import MP_DETAIL_TD_ON_TAP_720P, _lime_pixel_fraction
        from .screen_risk import PRICE_OR_CONFIRMATION, risk_words, spend_text, store_grid
        from .currency_guard import is_forbidden_purchase_visual

        if (risk_words(self.rows) or store_grid(self.rows, frame=self.frame)
                or PRICE_OR_CONFIRMATION.search(spend_text(self.rows, frame=self.frame))
                or is_forbidden_purchase_visual(self.frame)):
            return None
        x, y = self._pt(MP_DETAIL_TD_ON_TAP_720P, "right", "bottom")
        for text, cx, cy, radius in (("TOUCHDRIVE", x+36, y-40, 75), ("开", x, y, 30), ("关", x+70, y, 30)):
            area = (cx-radius, cy-17, cx+radius, cy+17)
            words = screen.region(self.rows, area, 0)
            if (len(words) != 1 or words[0][2].upper() != text
                    or screen.region(self.rows, area, .90) != words):
                return None
        on = self.frame[y-14:y+14, x-28:x+28]
        off = self.frame[y-14:y+14, x+42:x+98]
        if (on.shape != (28, 56, 3) or off.shape != on.shape
                or _lime_pixel_fraction(off) < .60 or _lime_pixel_fraction(on) > .05
                or (on.max(axis=2) < 110).mean() < .60):
            return None
        return x, y

    def verify(self,car,base):
        from .mp_classic_screen import read_mp_detail_status, detail_fuel_rows
        from .mp_card_screen import _norm_car_key
        from .mp_detail_match import Nameplate
        from .viewport import snapshot_canvas
        from .vision import stable_control
        direct = getattr(self, "positions_only", False)
        if direct:
            from .mp_car_selection import max_rank_catalog
            from .car_slots import model_key
            catalog = max_rank_catalog(self.bundle_root)
            visible = getattr(self, "slot_visible", None)
            require(car in self.slot_hint, "目标不在自定义顺位内")
        else:
            max_rank,slots=self.catalog(car)
        last = previous_off = switched = None
        checks = self._control_checks()
        observed = []
        while sample := next(checks, None):
            self.guard()
            det=read_mp_detail_status(self.frame,self.rows,require_verified_fuel=True)
            is_tall = int(self.frame.shape[0]) > 730
            if det.fuel_cur is None and not det.blocked_reason:
                fuel=self.reader.read(self.ctx,self.frame,self._roi((430,570,840,142) if is_tall else (450,580,810,130), "center", "bottom"))
                if self.match("full6", self._bounds((475, 615, 615, 702) if is_tall else (500, 630, 595, 696), "center", "bottom"), .92 if is_tall else .993):
                    fx, fy, fw, fh = self._roi((519, 647, 52, 33), "center", "bottom")
                    fuel=fuel+[dict(text="6/6",confidence=1.,box=[fx, fy, fw, fh])]
                words = self.rows + fuel
                extra = detail_fuel_rows(self.frame, words, lambda roi: self.reader.read(self.ctx, self.frame, roi))
                det=read_mp_detail_status(self.frame,words+extra,require_verified_fuel=True)
            plate=Nameplate.read(self.rows, frame=self.frame)
            if plate.rating is None and not plate.conflict and not det.blocked_reason:
                r_roi = self._roi((890, 108, 160, 72) if is_tall else (880, 108, 165, 68), "right", "top")
                r_rows = self.reader.read(self.ctx, self.frame, r_roi)
                if r_rows:
                    plate = Nameplate.read(self.rows + r_rows, frame=self.frame)
            title=_norm_car_key(" ".join(t for _,_,t in sorted(plate.names)))
            if direct:
                matches = [(maximum, stars) for name, maximum, stars in catalog
                           if name == title and plate.rating and 0 < plate.rating <= maximum]
                valid_title = len(matches) == 1 and (not visible or model_key(visible) == model_key(title))
                slots = matches[0][1] if valid_title else None
                key = next((k for k,v in TITLES.items() if v == title), None)
            else:
                key = car
            if (not direct and car=="zl1" and max_rank==plate.rating and not plate.conflict
                    and title.startswith(TITLES[car].split()[0]+" ") and "最高" in self.text
                    and self.match(car+"_detail", self._bounds((55, 70, 185, 225) if is_tall else (62, 78, 168, 205), "left", "top"), .90 if is_tall else .97)):
                title=TITLES[car]
            if not direct:
                valid_title = title == TITLES[car]
            has_class_d, has_start_z = self.zero_detail_marks()
            has_stars = bool(self.verified_stars(key))
            cur_amt = self.amounts()
            proof = (title, det.fuel_cur, det.fuel_max, plate.rating)
            verified = (not plate.conflict and valid_title and has_stars and det.playable and det.fuel_cur
                        and not det.blocked_reason and (det.play_button_text or "").startswith("开始")
                        and has_class_d and has_start_z and cur_amt == base)
            observed.append((bool(has_start_z), bool(verified and det.touchdrive_on)))
            if switched is not None:
                require(cur_amt == base and (not verified or switched == proof),
                        "切换 TouchDrive 后车辆、油量或余额变化，未发车")
            if (verified and det.touchdrive_on is False and switched is None and plate.rating
                    and (target := self._touchdrive_off_target())):
                x, y = target
                last = None
                if (previous_off and previous_off[:2] == (proof, target)
                        and stable_control((previous_off[2], self.frame), (y-56, x-34, 140, 74))):
                    # One ON tap, never a toggle retry. Require a new pair of
                    # complete, unchanged ON details before returning to the caller.
                    switched = proof
                    self.tap(x, y, "开启 TouchDrive")
                    checks = self._control_checks(.45)
                    observed.clear()
                    continue
                previous_off = (proof, target, snapshot_canvas(self.frame))
                continue
            previous_off = None
            if verified and det.touchdrive_on:
                if last==proof:
                    self.car_detail=dict(vehicle_title=title, grade="D", rating=plate.rating)
                    if car=="ds" and plate.rating is None:
                        self.car_detail["verified_ds_detail"]=True
                    self.fuel_detail=dict(fuel_cur=det.fuel_cur, fuel_max=det.fuel_max)
                    self.car_figures = read_performance_figures(self.frame, self.rows)
                    self.car_frame = self.frame
                    self.verified_day = game_date().isoformat()
                    self.record("ready",car=title if direct else car, fuel=det.fuel_cur, reads=sample,
                                verified_full_stars=slots if key in FULL_STAR else None,
                                **({"ordinal":car} if direct else {}))
                    return det.fuel_cur
                last=proof
            else:
                last=None
        if observed:
            self.record("verify_failed_diag", frame=self.n, reads=len(observed),
                        zero_reads=sum(z for z,_ in observed), complete_reads=sum(ok for _,ok in observed),
                        car=car, title=title, valid_title=valid_title, conflict=plate.conflict,
                        rating=plate.rating, stars=has_stars, playable=det.playable,
                        td_on=det.touchdrive_on, fuel=det.fuel_cur, blocked=det.blocked_reason,
                        btn=det.play_button_text, class_d=has_class_d, start_zero=has_start_z,
                        bal_ok=(cur_amt == base))
        self.save()
        raise RuntimeError("unverified fuel-only entry")

    def prepare_tracks(self):
        from .race_strategy_schema import RaceStrategyCatalog
        from .track_recognizer import TrackRecognizer
        self.track_file, doc, self.track_digests = track_resources(
            self.bundle_root, getattr(self, "root", None), calibrate=self.tape_mode == "daily_car_loot")
        self.track_digest = self.track_digests[None]
        if self.tape_mode == "daily_car_loot":
            self.loot_rules = dict(load_loot_rules(self.bundle_root, getattr(self, "root", None)))
            local = set(doc.get("local_route_keys", ())) - set(self.loot_rules.get("local_route_keys", ()))
            self.loot_rules["routes"] = {k: v for k, v in self.loot_rules["routes"].items()
                                         if f"{v['city']}/{v['track']}" not in local}
        self.catalogue=RaceStrategyCatalog.from_payload(doc)
        self.recognizer=TrackRecognizer(self.catalogue)

    def loading_lines(self):
        return [r["text"].replace("櫻", "樱") for r in self.rows if r.get("confidence", 0) >= .8]

    def race_guide(self, seen=()):
        """A guide can cover the loading screen just after the approved start."""
        require(getattr(self, "after_start", False) and getattr(self, "racing", True),
                "loading interrupted")
        return self._acknowledge_guide(seen=seen)

    def dismiss_huawei(self):
        """Only handle verified HMS preferences. Never resume an interrupted Start."""
        from . import huawei_overlay as hms
        from .gauntlet_guard import DailyGuard, Halt
        from .screen_risk import risk_words, store_grid

        def visible():
            return hms.candidate(self.frame) or hms.LABEL in self.text

        if not visible():
            return False

        def check():
            self.check()
            refill = getattr(self, "refill", None)
            if refill and any(refill.pending()):
                raise Halt("hms_risk")

        def capture(_):
            self.read()
            return self.frame

        def words(frame):
            check()
            if (frame is not self.frame or risk_words(self.rows) or store_grid(self.rows)
                    or guard_reason(frame, self.rows)):
                raise Halt("hms_risk")
            if getattr(getattr(self, "args", None), "evidence", False):
                self.save()
            return self.rows

        guard = DailyGuard(self.ctx, capture, ocr_roi, time.sleep, None)
        ads, steps = [], []
        try:
            while visible():
                overlay = hms.observe(self.frame, words(self.frame))
                if not overlay or any(hms.same_ad(old, self.frame) for old in ads):
                    raise Halt("hms_close_unconfirmed")
                if len(ads) >= 5:
                    raise Halt("hms_limit")
                # A controller can recycle the capture buffer.
                previous = self.frame.copy()
                hms.dismiss_one(guard, previous, overlay, words, check, steps)
                for _ in range(5):
                    check()
                    self.read(.35)
                    if not visible() or not hms.same_ad(previous, self.frame):
                        break
                    hms.observe(self.frame, words(self.frame))
                else:
                    raise Halt("hms_close_unconfirmed")
                ads.append(previous)
        finally:
            self.record("huawei_overlay", steps=steps, closed=len(ads))
        return True

    def _acknowledge_guide(self, kind=None, *, seen=()):
        """Use the same checkbox transition in loading and in a verified receipt."""
        from .common_popups import (check_guide_controls, classify_common_popup,
                                    guide_controls, is_checkbox_guide)
        from .currency_guard import is_forbidden_purchase_visual
        from .screen_risk import risk_words, store_grid
        failure_reason = "unsafe settlement" if kind else "loading interrupted"

        def controls():
            nonlocal kind
            require(not risk_words(self.rows) and not store_grid(self.rows)
                    and not is_forbidden_purchase_visual(self.frame), failure_reason)
            det = classify_common_popup(self.rows, frame=self.frame, inspect_loading_overlay=True)
            if not is_checkbox_guide(det) or kind is not None and det.kind != kind:
                return None
            if det.kind in seen:
                kind = det.kind
                return None
            if getattr(getattr(self, "args", None), "evidence", False):
                self.save()
            result = guide_controls(det.kind, self.frame, self.rows)
            if result and ("冲破障碍" in self.text or "击破赛道上的物品" in self.text):
                if obstacle_guide(self.frame, self.rows) != result[2]:
                    return None
            if result:
                kind = det.kind
            return result

        def read():
            self.read(.22)
            return controls()

        def press(pt, checkbox):
            self.tap(*pt, "guide_checkbox" if checkbox else "guide_confirm")
            return True

        def stopped():
            self.check()
            return False

        for attempt in range(6):
            if attempt:
                self.read(.4)
            if controls():
                failure = check_guide_controls(read, press, lambda t: wait_or_stop(self.ctx,t), stopped)
                require(not failure, failure)
                return kind
            # During the fade the old title can outlive the checkbox.
            # Give the next loading frame back to the map reader.
            if kind in seen or (seen and kind is None):
                return None
        raise RuntimeError(failure_reason)

    def _capture_loading_canvas(self, delay):
        wait_or_stop(self.ctx, delay)
        frame = capture_page(self.reader.capture, self.ctx)
        captured_at = time.monotonic()
        canvas, _ = try_to_height_720p(frame)
        require(canvas is not None, "bad viewport")
        # MediaProjection and native controllers can recycle the same array.
        # Freeze each capture before asking for another one.
        return canvas.copy(), captured_at

    def _consume_loading_canvas(self, canvas, captured_at):
        self.check()
        self.captured_at = captured_at
        rows = self.reader.read(self.ctx, canvas, FULL)
        self.check()
        self.n += 1
        self.frame, self.rows = canvas, rows
        self.text = "".join(r["text"].replace(" ", "") for r in rows)
        return self.text

    def loading_map(self):
        """Two independent exact reads. Never infer a route from the weekday."""
        from . import huawei_overlay as hms
        from .popup_vision import never_show_label, reminder_words
        from .td_hud_reader import is_race_hud_alive
        from .track_recognizer import canonical_city_of
        started = time.monotonic()
        deadline = started + 25
        last = first_exact_at = None
        sampled = set()
        evidence = getattr(getattr(self, "args", None), "evidence", False)
        self.loading_source="loading_ocr"
        hint=getattr(self,"week_hint",None)
        # One aggregate per race, without storing OCR text or raw frames.
        # This must not add a capture or carry a prior map across races.
        probe = self.loading_probe = dict(reads=0, with_text=0, exact=0, ambiguous=0,
                                          city_conflicts=0, guides=0, weak_hint=0, exit="read_limit",
                                          first_exact_read=None, last_exact_read=None,
                                          first_exact_ms=None, follow_ms=None, follow=None)
        lessons=set()
        use_pair_capture = getattr(self.read, "__func__", None) is Loot.read
        buffered = []
        prior_capture = None

        def guide():
            return ("新游戏机制" in self.text or "冲破障碍" in self.text
                    or any(never_show_label(w["text"]) for w in self.rows)
                    or reminder_words(self.rows))

        def interrupted():
            return any(k in self.text for k in ("确认购买","确认支付","充值","断开连接","异地登录","账号异常"))

        def resample():
            # Buffered captures may inform map binding only. A prompt or HMS
            # on a buffered frame must be present again on the live display.
            buffered.clear()
            if not use_pair_capture:
                return
            self.read(.09)
            self.check()
            require(time.monotonic() < deadline and not interrupted(), "loading interrupted")

        for _ in range(65):
            if time.monotonic() >= deadline:
                probe["exit"] = "timeout"
                break
            self.check()
            if use_pair_capture:
                if not buffered:
                    # Capture strictly sequential independent frames separated by 0.09s
                    # BEFORE running ~430ms full-screen OCR so brief loading banners on
                    # fast Android hardware cannot fade out during the first OCR pass.
                    first_delay = .08 if last is not None else (.16 if probe["reads"] == 0 else .22)
                    c1, t1 = self._capture_loading_canvas(first_delay)
                    buffered.append((c1, t1))
                    if (last is None and (t1 - started) < 4.5
                            and not is_race_hud_alive(c1, bgr=True).alive):
                        self.check()
                        c2, t2 = self._capture_loading_canvas(.09)
                        buffered.append((c2, t2))
                        if (probe["reads"] == 0 and (t2 - started) < 4.5
                                and not is_race_hud_alive(c2, bgr=True).alive):
                            self.check()
                            c3, t3 = self._capture_loading_canvas(.09)
                            buffered.append((c3, t3))
                canvas, captured_at = buffered.pop(0)
                if time.monotonic() >= deadline:
                    probe["exit"] = "timeout"
                    break
                if prior_capture is not None and captured_at-prior_capture < .070:
                    probe["exit"] = "capture_interval"
                    break
                prior_capture = captured_at
                self._consume_loading_canvas(canvas, captured_at)
            else:
                # A route title can fade within one normal OCR interval. Request a
                # fresh frame sooner after a hit. Never reuse its pixels or OCR.
                self.read(.08 if last is not None else .22)
            probe["reads"] += 1
            captured = getattr(self, "captured_at", None)
            following = last is not None and probe["follow"] is None
            if following and first_exact_at is not None and captured is not None:
                probe["follow_ms"] = round(1000 * (captured - first_exact_at))
            if interrupted():
                buffered.clear()
                raise RuntimeError("loading interrupted")
            if time.monotonic() >= deadline:
                probe["exit"] = "timeout"
                break
            if is_race_hud_alive(self.frame,bgr=True).alive:
                buffered.clear()
                probe["exit"] = "race_hud"
                if following:
                    probe["follow"] = "race_hud"
                break
            if hms.candidate(self.frame) or hms.LABEL in self.text:
                resample()
                if hms.candidate(self.frame) or hms.LABEL in self.text:
                    self.dismiss_huawei()
                raise RuntimeError("loading interrupted")
            if guide():
                resample()
                if not guide():
                    last = None
                    continue
                kind = self.race_guide(lessons)
                probe["guides"] += 1
                if following:
                    probe["follow"] = "guide"
                if kind is not None:
                    lessons.add(kind)
                last=None
                continue
            lines=self.loading_lines()
            probe["with_text"] += bool(lines)
            weak_hint = bool(hint and any(r["text"].replace(" ","")==hint[1]
                                          and .65 <= r.get("confidence",0) < .8 for r in self.rows))
            probe["weak_hint"] += weak_hint
            hits=set()
            cities={c for line in lines if (c:=canonical_city_of(line))}
            for line in lines:
                hit=self.recognizer.recognize_from_lines([line])
                if hit.in_strategy_catalog and hit.method.startswith("exact_"):
                    hits.add((hit.city,hit.track))
            hit=self.recognizer.recognize_from_lines(lines)
            if hit.in_strategy_catalog and hit.method.startswith("exact_"):
                hits.add((hit.city,hit.track))
            current=next(iter(hits)) if len(hits)==1 else None
            probe["ambiguous"] += len(hits) > 1
            if current and cities and cities!={current[0]}:
                probe["city_conflicts"] += 1
                current=None
            probe["exact"] += current is not None
            if current:
                probe["last_exact_read"] = probe["reads"]
                if probe["first_exact_read"] is None:
                    probe["first_exact_read"] = probe["reads"]
                    first_exact_at = captured
                    if captured is not None:
                        probe["first_exact_ms"] = round(1000 * (captured - started))
            if following:
                if current:
                    probe["follow"] = "same" if current == last else "different"
                elif hits:
                    probe["follow"] = "ambiguous" if len(hits) > 1 else "city_conflict"
                else:
                    probe["follow"] = "weak_hint" if weak_hint else "unmatched" if lines else "blank"
            if evidence and self.rows and "性能分" not in self.text and len(sampled) < 5:
                # Capture distinct loading labels for local OCR replay, never the driving HUD.
                key = tuple(sorted(r["text"] for r in self.rows if r.get("confidence", 0) >= .50))
                if key and (key not in sampled or (current and current == last)):
                    sampled.add(key)
                    self.save()
                    self.record("loading_sample", frame=self.n, cities=sorted(cities),
                                exact=sorted(hits), matched=current)
            if current and current==last:
                probe["exit"] = "exact_pair"
                return self.catalogue.get(*current,allowed_statuses=None,allow_leaf_fallback=False)
            # A strong exact read followed by a dimmer identical CN label during
            # fade-out may use both the weekly schedule and the catalog event ID.
            if weak_hint and not hits and last==hint[:2] and cities in (set(),{hint[0]}):
                doc=self.catalogue.get(*last,allowed_statuses=None,allow_leaf_fallback=False)
                if doc and doc.get("event_id")==hint[2]:
                    self.loading_source="loading_ocr_weekly"
                    probe["exit"] = "exact_then_fade"
                    return doc
            if (use_pair_capture and probe["reads"] == 2 and current is None
                    and last is None and len(buffered) == 1 and "性能分" in self.text):
                buffered.clear()
            last=current
        return None

    def bind_map(self, expected):
        actual=self.loading_map()
        self.map_misses=0 if actual else self.map_misses+1
        self.map_source=self.loading_source if actual else "unreadable"
        hint=getattr(self,"week_hint",None)
        self.schedule_match=(bool(actual and hint==(
            actual["city"],actual["track"],actual.get("event_id"))) if hint and actual else None)
        self.bound_map=actual or dict(city=None,track=None,event_id=None)
        pair=(self.bound_map["city"],self.bound_map["track"])
        self.map_conflict=bool(actual and ((expected and pair!=(expected["city"],expected["track"]))
                                           or (self.last_map and self.last_map!=pair)))
        if actual:
            self.last_map=pair
        self.record("loading_map",city=pair[0],track=pair[1],event_id=self.bound_map.get("event_id"),
                    source=self.map_source,conflict=self.map_conflict,misses=self.map_misses,
                    schedule_match=self.schedule_match,probe=getattr(self, "loading_probe", None))
        if not actual or self.map_conflict or not self.usable_track(actual):
            return None
        if self.trial:
            return expected
        return actual

    def usable_track(self, actual):
        return actual.get("status") in ("verified_live", "scouted", "draft_3d_prior") and bool(actual.get("actions"))

    def start_race(self):
        self.check_start_budget()
        rotation = getattr(getattr(self, "ctx", None), "basic_cycle", None)
        if rotation is not None and not rotation.authorize_loot(self.run_progress.wallet, self.run_progress.settled):
            if rotation.target_reached():
                raise LootLimitReached("已达目标局数")
            if rotation.finish_requested:
                raise LootLimitReached("已请求在途收尾")
            raise LootLimitReached("已到发车时限")
        if getattr(self, "run_progress", None) is not None:
            self.run_progress.begin()
        def press():
            self.tap(*self._pt((1060, 650), "right", "bottom"), "start zero tickets")
            return True  # Loot.tap raises if the controller does not acknowledge the tap.

        if rotation is None:
            press()
        else:
            rotation.send_start(press)

    def drive(self, strategy):
        from .td_race_adapter import run_td_strategy_race
        from .td_hud_reader import TDHudReader, resolve_progress_template_path
        reader=TDHudReader(resolve_progress_template_path(self.bundle_root),detect_icons=True)
        connection = self.result_connection = ResultConnection()
        stealth_fn = getattr(self.ctx, "set_overlay_stealth", None)
        hidden = False
        def restore():
            nonlocal hidden
            if hidden:
                stealth_fn(False)
                hidden = False

        def gap(frame):
            nonlocal hidden
            self.check()
            receipt = False
            try:
                if not hidden and callable(stealth_fn):
                    hidden = bool(stealth_fn(True))
                if hidden:
                    wait_or_stop(self.ctx, .08)
                    frame = self.reader.capture(self.ctx)
                rows = self.reader.read(self.ctx, frame, full_frame_roi(frame))
                text = "".join(w["text"] for w in rows)
                self.record("gap")
                if any(k in text for k in ("登录", "断开", "购买", "充值", "网络异常")):
                    return "interrupted"
                blocked = connection.observe(rows, frame)
                if blocked:
                    self.record("result_connection", state=blocked, **connection.evidence())
                    return blocked
                if "继续" in text and (("比赛结果" in text and "用时" in text)
                                     or ("你已" in text and "失去资格" in text)):
                    receipt = True
                    timer = solo_time(text)
                    if connection.timer and not timer:
                        receipt = False
                        return ResultConnection.WAIT
                    return "receipt:daily:" + timer if timer else "receipt:daily"
            finally:
                if not receipt:
                    restore()
        from .training_tape import TrainingTape
        self.start_race()
        self.after_start=True
        try:
            strategy=self.bind_map(strategy)
        finally:
            self.after_start=False
        if not callable(self.stage):
            self.stage = "race"
        self.check()
        replay = None if self.baseline else daily_replay(strategy, self.car_detail, self.map_source,
                                                         rules=getattr(self, "loot_rules", None))
        reader.detect_minimap = strategy is None
        self.decision=("visual" if not strategy else replay.route if replay else
                       "rail_left31" if self.trial else strategy.get("status", "verified_live"))
        self.record("strategy_bound",decision=self.decision, grade=(strategy or {}).get("status"))
        from .mp_runtime import _emit_mp_gui_log
        label=self.bound_map.get("track") or "未读到赛道"
        if self.schedule_match is False:
            _emit_mp_gui_log(self.ctx,f"[{self.label}] 周表为{self.week_hint[1]}，两帧读到{label}，按实图处理")
        _emit_mp_gui_log(self.ctx,f"[{self.label}] {label} · {strategy_label(strategy)}")
        self.tape=TrainingTape(replay.plan if replay else strategy,keep_images=False,detect_icons=True,wait_for_icons=False,
                               enable_aerial_guard=False,smart_drive_fallback=strategy is None)
        drive_io = self.controls.watch(self.reader.capture, self.tape, {}) if self.controls else {}
        if getattr(self, "reject_stale_hud", False):
            drive_io["reject_stale_hud"] = True
        try:
            result=run_td_strategy_race(self.ctx,strategy,verify_settlement=True,on_hud_gap=gap,
                                        smart_drive_fallback=strategy is None,
                                        hud_reader=reader,manual_replay=replay,tick_interval_s=.02 if replay else .05,
                                        start_timeout_s=100,max_duration_s=190,training_tape=self.tape,**drive_io)
            self.summary=result.to_dict()
            stale = sum(getattr(row.get("command"), "source", "") == "guard:stale_hud"
                        for row in getattr(self.tape, "rows", ()) if isinstance(row, dict))
            self.record("drive",status=result.status,reason=result.stop_reason,
                        planned=getattr(result, "planned_actions", 0), stale_hud=stale,
                        progress=result.accepted_progress,actions=result.fired_actions,
                        missed=result.missed_actions,track=result.strategy_track)
            if result.status in ("interrupt", "unconfirmed", "max_duration", "start_timeout"):
                self.drive_failure = result.stop_reason
                if connection.waits and not callable(self.stage):
                    self.stage = "result"
            # The HUD adapter has already seen a matching pair of receipts.
            self.read(.14 if result.status == "finished_race" and self.tape_mode == "daily_car_loot" else .6)
            if result.status=="finished_race":
                self.observe_time(self.text)
            elif (result.status == "interrupt" and result.stop_reason == "huawei_overlay"
                  and not connection.waits):
                self.dismiss_huawei()
            return result.status=="finished_race"
        finally:
            restore()

    def observe_time(self,text):
        if getattr(self,"race_time",None):
            return
        timer = solo_time(text)
        if timer:
            self.race_time = timer
            self.record("time", seconds=60*int(timer[:2])+float(timer[3:]))

    def store_tape(self, number, strategy, before, after, started):
        from hashlib import sha256
        session=self.log.name
        summary=self.summary
        finished=summary.get("status")=="finished_race"
        settled=finished and after is not None
        digests = getattr(self, "track_digests", {})
        self.tape.settings.update(
            cycle_elapsed_s=round(time.monotonic()-started,3),
            workflow_elapsed_s=round(time.monotonic()-self.start,3),
            coins_earned=self.race_wallet(after)[1]-before[1] if settled and before and None not in (*after,*before) else None,
            map_source=getattr(self,"map_source","manual"), event_id=strategy.get("event_id"),
            schedule_match=getattr(self,"schedule_match",None),
            strategy_file_sha256=(digests.get(strategy.get("event_id")) or getattr(self, "track_digest", None) or sha256(
                getattr(self,"track_file",self.bundle_root/"data/generated/gauntlet_strategies_v2.json").read_bytes()).hexdigest()))
        if getattr(self,"hall",None):
            self.tape.settings["global_hall_reward"]=self.hall
        if getattr(self, "trade_bonus", None):
            self.tape.settings["trade_bonus"]=self.trade_bonus
        row=dict(round=number,tape_id=f"{self.tape_prefix}-{session}-{number}",
                 entered=summary.get("race_started") is True,race_finished=finished,
                 result_confirmed=finished,settled=settled,returned=settled,
                 status="completed" if settled else "interrupted",
                 selection=dict(card=self.car_detail,performance=dict(model=self.car_detail["vehicle_title"],
                                                                        rating=self.car_detail["rating"])),
                 final_detail=self.fuel_detail, race_summary=summary,
                 recognized_track=dict(city=strategy["city"],track=strategy["track"],
                                       matched=bool(strategy["track"]),in_strategy_catalog=bool(strategy["track"]),
                                       method=getattr(self,"map_source","manual")),
                 strategy_matched=getattr(self,"decision",None)!="visual",strategy_decision=getattr(self,"decision","verified_live"),
                 result_evidence=summary.get("stop_reason"),
                 settlement_rewards=dict(race_time=self.race_time))
        from .loot_replay import LEAP_1738_ROUTE, PARIS_ROUTE
        if (getattr(self,"decision",None) in ("daily_ktm_rail_v1", LEAP_1738_ROUTE, PARIS_ROUTE)
                or str(self.tape.settings.get("route_variant","")).startswith("n74_")):
            self.tape.settings["baseline_library_sha256"]=self.tape.settings.pop("strategy_file_sha256")
            self.tape.settings["route_sha256"]=sha256(json.dumps(self.tape.strategy,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            if self.decision in (LEAP_1738_ROUTE, PARIS_ROUTE):
                self.tape.settings["route_variant"]=self.decision
                self.tape.settings["route_canonical_sha256"]=sha256(json.dumps(
                    self.tape.strategy,sort_keys=True,separators=(",",":"),ensure_ascii=True
                ).encode()).hexdigest()
        saved=self.tape.save(self.ctx,self.root/"debug",session,self.tape_mode,row,
                             self.bundle_root/"data/generated/vehicle_catalog.json")
        self.record("tape",tape_id=row["tape_id"],local_training=saved,settled=settled)
        if settled:
            require(saved.endswith(".zip"),"tape unavailable: "+saved)

    def strategy(self, track):
        from .race_strategy_schema import validate_track_strategy_v2
        data=json.loads((self.bundle_root/"data/generated/gauntlet_strategies_v2.json").read_text("utf8"))
        docs=[d[track] for d in data["tracks"].values() if track in d]
        require(len(docs)==1 and docs[0]["status"]=="verified_live","unverified map")
        validate_track_strategy_v2(docs[0])
        return docs[0]
    def without_hall(self, wallet):
        hall=getattr(self,"hall",None)
        if not hall:
            return wallet
        return wallet[0]-hall["tokens"],wallet[1]-hall["coins"]

    def race_wallet(self, wallet):
        """The showcase and Hall can display the same currency cards. Count them once."""
        bonus = getattr(self, "hall", None) or getattr(self, "trade_bonus", None)
        return (wallet[0]-bonus["tokens"], wallet[1]-bonus["coins"]) if bonus else wallet

    def hall_reward(self):
        if "名人堂" not in self.text or "狂野之星组" not in self.text:
            return False
        from .hall_reward import PreviewCredits, hall_cards, preview_coins
        credits = PreviewCredits()
        last = None
        deadline = time.monotonic() + 32
        for attempt in range(84):
            if time.monotonic() >= deadline:
                break
            if attempt:
                # Sample moving cards promptly. Keep the confirmation interval
                # on the final actionable page, even on a slow OCR engine.
                age = time.monotonic() - getattr(self, "captured_at", time.monotonic())
                self.read(.36 if last else max(.04, .16 - age))
            credits.observe(preview_coins(self.frame, self.rows, self.images))
            proof = hall_cards(self.frame, self.rows, self.images)
            if proof and proof == last:
                require(not getattr(self,"hall",None),"重复名人堂奖励")
                previous = getattr(self, "trade_bonus", None)
                if previous:
                    require(all(proof[k] == previous[k] for k in ("tokens", "coins")), "两页奖励不一致")
                self.tap(*proof["target"],"名人堂免费奖励继续")
                self.hall = dict(proof)
                bonus = credits.total
                if bonus is not None:
                    self.hall.update(preview_coins=bonus, coins=bonus+proof["coins"], card_coins=proof["coins"],
                                     coin_cards=list(credits.cards))
                self.record("hall_reward",**self.hall)
                self.read(1.8)
                return True
            last = proof
        raise RuntimeError("名人堂奖励未能连续核实")

    def recheck_receipt(self):
        from .mp_stats import parse_top_bar_currencies
        from .screen_risk import clean_pair, review_wallet, weak_receipt_symbol, risk_words
        from .gauntlet_guard import Sample, reject_risk
        if not weak_receipt_symbol(self.frame, self.rows):
            return
        label = next((t for t in ("比赛结果", "比赛奖励") if t in self.text), None)
        def clock():
            return reward_time(self.text, self.rows, frame=self.frame) if label == "比赛奖励" else solo_time(self.text)
        timer = clock()
        race = getattr(self, "race_time", None)
        require(timer and label and (not race or timer == race), "unverified settlement currency")
        self.record("settlement_currency_recheck")
        def wallet():
            bar = parse_top_bar_currencies(self.rows, frame=self.frame)
            return bar["blue_tokens"], bar["coins"]
        unchanged = review_wallet(*wallet())
        def probe(delay):
            self.read(delay)
            require(label in self.text and clock() == timer and unchanged(*wallet()),
                    "settlement changed")
            if weak_receipt_symbol(self.frame, self.rows):
                return None
            require(not risk_words(self.rows), "unsafe settlement")
            reject_risk(Sample(self.frame, self.rows, None, None))
            require(not any(t in self.text for t in ("确认", "是否", "确定", "取消", "重试")), "unexpected dialog")
            return True

        require(clean_pair(probe, interval=.4), "settlement currency unconfirmed")

    def _trade_veto(self):
        import re
        return bool(re.search("确认|确定|是否|取消|重试|领取|账号|解锁|再抽|兑换|售价|放弃|CONFIRM|CANCEL|PRICE",
                              self.text.upper()))

    def trade_prize(self):
        """The original-round recovery API accepts blueprint-only receipts."""
        page = self.trade_page()
        return (page.cards, page.target) if page else None

    def trade_page(self, *, earned_currency=False):
        """Identify only the passive red T under an earned blueprint. Never a price button."""
        if ("你获得了这些奖励" not in self.text
                or not self.match("prize", self._bounds((470, 0, 820, 135), "center", "top"), .93)):
            return None
        return self._trade_contents(earned_currency=earned_currency)

    def _trade_contents(self, *, earned_currency):
        """Validate the heading text, each card and conversion amount, and the entire page."""
        import re
        import numpy as np
        from .currency_guard import is_forbidden_purchase_visual
        from .screen_evidence import center, compact, confidence
        from .screen_risk import dialog_conflict, risk_words, store_grid
        canvas, layout = try_to_height_720p(self.frame)
        if (canvas is None or "你获得了这些奖励" not in self.text
                or store_grid(self.rows, frame=canvas) or is_forbidden_purchase_visual(canvas)
                or self._trade_veto()):
            return None
        mw, mh = layout.canvas_width, layout.canvas_height
        dy_c = int(round(layout.y_to_canvas(536, "center") - 536))
        dy_b = int(round(layout.y_to_canvas(665, "bottom") - 665))
        dx_c = int(round(layout.x_to_canvas(640, "center") - 640))

        def at(pattern, x, y, dx, dy, floor=.88):
            matches = [r for r in self.rows if re.fullmatch(pattern, compact(r.get("text")))
                       and confidence(r) >= floor and (p := center(r.get("box"), max_width=mw, max_height=mh))
                       and abs(p[0]-x) <= dx and abs(p[1]-y) <= dy]
            return matches[0] if len(matches) == 1 else None

        scales = template_scales(mh)

        def card_y(y, scale):
            return round(360 + dy_c + (y - 360) * scale)

        def reread(pattern, expected, cx, cy, fields):
            from .ocr_regions import verified_lines
            if mh <= 730 or not at(pattern, cx, cy, 32, 12, .70):
                return False
            rois = [(cx + l, cy + t, w, h) for l, t, w, h in fields]
            reader = getattr(self, "reader", None)
            if reader is None:
                return False
            words = verified_lines(lambda roi: reader.read(self.ctx, canvas, roi, only_rec=True), rois)
            return words == (expected, expected)

        def heading_ok():
            if any(at("恭喜!?", 630 + dx_c, 48 * sc, 32, 12)
                   and at("你获得了这些奖励", 640 + dx_c, 92 * sc, 20, 10) for sc in scales):
                return True
            return (any(at("你获得了这些奖励", 640 + dx_c, 92 * sc, 20, 10) for sc in scales)
                    and reread("恭喜!?", "恭喜!", 630 + dx_c, 48,
                               ((-86, -30, 175, 64), (-62, -24, 110, 51))))

        mask = cv2.inRange(canvas[395 + dy_c:], (0,190,135), (110,255,255))
        if cv2.erode(mask, np.ones((17,58),np.uint8)).any():
            return None
        pos = self.match("prize_next", self._bounds((1020, 610, 1270, 714), "right", "bottom"), .93)
        cx_btn, cy_btn = self._pt((1154, 658), "right", "bottom")
        if not pos or (
            "继续" not in self.text
            and at("点击任意位置跳过", 640 + dx_c, 665 + dy_b, 20, 10)
        ):
            # The common reveal detector can only ask for a fresh frame.
            # Do not demand a final heading from a sliding card or tap Skip.
            from .passive_screen import trade_reveal_wait
            if (at("点击任意位置跳过", 640 + dx_c, 665 + dy_b, 20, 10)
                    and trade_reveal_wait(canvas, self.rows)):
                return TradePage((), None)
            return None
        if not (self.text.count("继续") == 1 and at("继续", cx_btn, cy_btn, 18, 10)):
            return None
        if earned_currency and "蓝币" in self.text:
            from .mp_event_rewards import trade_with_currencies
            reader = getattr(self, "reader", None)
            read_line = (lambda roi: reader.read(self.ctx, canvas, roi, only_rec=True)) if reader else None
            mixed = trade_with_currencies(canvas, self.rows, self.images, read_line=read_line)
            if not mixed or not (at("你获得了这些奖励", 640+dx_c, 92, 20, 10, .90)
                                 and at("恭喜!?", 630+dx_c, 48, 32, 12, .80)):
                return None
            if not heading_ok():
                return TradePage((), None, mixed.currencies)
            if not mixed.trade:
                cards = (mixed.reference,) if mixed.reference else ()
                return TradePage(cards, None, mixed.currencies, bool(cards))
            return TradePage((mixed.trade,), pos, mixed.currencies, mixed.reference == mixed.trade)
        if not heading_ok():
            return None
        # The red token has a dark T-shaped cutout. Both strokes, the border,
        # the trade caption and the blueprint must agree at the same position.
        from .currency_guard import red_trade_icon
        labels = [r for r in self.rows if compact(r.get("text")) == "交易价格:"]
        if not 1 <= len(labels) <= 3:
            return None
        clean, signature = list(self.rows), []
        for label in labels:
            p = center(label.get("box"), max_width=mw, max_height=mh)
            if not p or not (130 <= p[0] <= mw - 140 and confidence(label) >= .9):
                return None
            x = round(p[0])
            scale = min(scales, key=lambda sc: abs(p[1] - card_y(536, sc)))
            # The short hunt card lays its price inside the card. The full
            # blueprint uses the older strip below the card. Require a single
            # consistent geometry for the complete heading, type and count.
            heading, kind, count, amount = 187, 245, 270, 560
            if abs(p[1] - card_y(536, scale)) > 5:
                if mh <= 730:
                    return None
                scale = min(scales, key=lambda sc: abs(p[1] - card_y(504, sc)))
                if abs(p[1] - card_y(504, scale)) > 5:
                    return None
                heading, kind, count, amount = 192, 224, 249, 528
            # A hollow T can merge with its digits as ↑ on either canvas.
            # The glyph, placement and both digit-only reads below are mandatory.
            prefix = "[£TfF↑]?" if mh > 730 else "[£T↑]?"
            # The amount and hollow T share a row on the card. On a tall
            # canvas the caption can be displaced within its own 5px gate.
            # Anchor both checks to that same verified caption instead of
            # rounding the two independent projections in opposite directions.
            amount_y = round(p[1] + 24 * scale) if mh > 730 else card_y(amount, scale)
            value = at(prefix+"[1-9][0-9]{0,3}", x, amount_y, 10, 5, .50)
            if (not value or ("£" in value["text"] and confidence(value) >= .90)
                    or not at("(?:特殊|稀有|史诗)卡牌", x, card_y(heading, scale), 12, 10)
                    or not (at("图纸", x+84, card_y(kind, scale), 15, 8)
                            or (kind == 224 and reread("入?图纸", "图纸", x+84, card_y(kind, scale),
                                                       ((-33, -14, 57, 27), (-26, -13, 49, 24)))))
                    or not at("[xX×][1-9][0-9]?", x+76, card_y(count, scale), 14, 10, .70)):
                return None
            left, top, width, height = value["box"]
            if not (10 <= height <= 35 and 12 <= width <= 90 and abs(left-x) < 55):
                return None
            y0 = amount_y - 11
            icon = red_trade_icon(canvas, x, y0, scales)
            if icon is None:
                return None
            if "£" in value["text"] and abs(left+12-icon) > 4:
                return None
            token = compact(value["text"])
            digits = token.lstrip("£TfF↑")
            if token[0] in "fF↑":
                # The badge and amount can form one OCR word. Verify both
                # digit-only crops independently of the hollow-T proof.
                if (confidence(value) < .60 or abs(left+12-icon) > 4
                        or not self._confirmed_trade_amount(canvas, icon, y0, digits)):
                    return None
            clean.remove(label)
            clean.remove(value)
            signature.append((icon,digits))
        if (risk_words(clean) or dialog_conflict(clean, canvas) or any("价格" in compact(r["text"]) for r in clean)
                or any((pt := center(r.get("box"), max_width=mw, max_height=mh)) and pt[1] >= 515 + dy_c and compact(r.get("text"))
                       not in ("", "继续", "点击任意位置跳过") for r in clean)
                or len({x for x,_ in signature}) != len(signature)):
            return None
        return TradePage(tuple(sorted(signature)), pos)

    def _confirmed_trade_amount(self, canvas, icon, y0, digits):
        """Read the digits twice, excluding the already located hollow red token."""
        from .ocr_regions import verified_lines
        reader = getattr(self, "reader", None)
        if not reader:
            return False
        fields = [(icon+offset, y0-3, 13*len(digits)+6, 27) for offset in (8, 10)]
        actual = verified_lines(lambda roi: reader.read(self.ctx, canvas, roi, only_rec=True), fields)
        return actual == (digits, digits)

    def review_trade_prize(self, *, earned_currency=False):
        """Two matching final frames, three when crediting a wallet bonus."""
        from .vision import stable_control
        previous, frames, bound_bonus = None, [], None
        for attempt in range(20):
            if attempt:
                self.read(.4)
            observed = self.trade_page(earned_currency=earned_currency)
            require(observed, "未确认图纸红币图标或奖励页有其他消费提示")
            if observed.currencies is not None:
                require(not bound_bonus or bound_bonus == observed.currencies, "奖励金额不一致")
                bound_bonus = observed.currencies
            if not observed.target and not observed.verified_line:
                previous, frames = None, []
                continue
            bonus = observed.currencies
            require(bonus == bound_bonus, "奖励金额不一致")
            if not observed.agrees(previous):
                previous, frames = observed, []
            need = 3 if bonus else 2
            frames = [*frames[1-need:], self.frame.copy()]
            # A complete local line proof may establish stability but never a
            # point. All three must pass the same proof, and the latest full
            # page must independently supply an unambiguous Continue.
            if not observed.target:
                continue
            x, y = observed.target
            if len(frames) < need or not stable_control(frames, (y-12, x-38, 76, 24)):
                continue
            if bonus:
                from .mp_event_rewards import stable_trade_currencies, stable_trade_strips
                require(stable_trade_strips(frames, observed.cards), "红币标记位置不稳")
                require(stable_trade_currencies(frames, observed.cards), "奖励金额位置不稳")
                require(not getattr(self, "trade_bonus", None), "重复图纸奖励")
                self.trade_bonus = dict(tokens=sum(bonus.tokens), coins=bonus.coins)
                self.record("trade_bonus", **self.trade_bonus)
            self.record("trade_prize_confirmed", cards=len(observed.cards), reads=attempt+1)
            self._verified_trade = observed
            return observed.target
        raise RuntimeError("图纸奖励尚未稳定，未点继续")

    def _continue_trade(self, window, *, bonus=False):
        """One input. The fading title artwork may change after the press."""
        self._verified_trade = None
        pos = self.review_trade_prize(earned_currency=True) if bonus else self.review_trade_prize()
        self.tap(*pos, "prize")
        receipt = self._verified_trade
        self._verified_trade = None
        if receipt and receipt.cards and receipt.target == pos:
            # The exit check cannot produce a point. Independent checks of
            # all labels, symbols, values, button and visual vetoes must
            # still reconstruct exactly the just-acknowledged receipt.
            window.watch_exit(lambda: receipt.agrees(self._trade_contents(earned_currency=bonus)))

    def read_settlement(self):
        # On slow hosts OCR itself can fill the observation interval. Keep
        # successive captures spaced, including retries and the three hub reads.
        age = 0.
        if self.tape_mode == "daily_car_loot" and hasattr(self, "captured_at"):
            age = max(0., time.monotonic() - self.captured_at)
        if getattr(self, "_fast_receipt", False):
            self.read(max(.05, .15 - age))
            return
        self.read(max(.16, .6 - age))

    def defer_star_notice(self):
        """Dismiss a post-prize notification without entering the garage."""
        from .common_popups import classify_common_popup, recheck_star_notice

        def sample():
            self.check()
            self.read(.3)
            self.check()
            if getattr(getattr(self, "args", None), "evidence", False):
                self.save()
            return self.frame, self.rows

        first = classify_common_popup(self.rows, frame=self.frame, inspect_loading_overlay=True)
        point = recheck_star_notice(first, sample)
        require(point, "unsafe settlement")
        self.check()
        try:
            from .milestone_archive import archive_star_or_unlock
            archive_star_or_unlock(
                getattr(self, "root", None),
                self.frame,
                self.rows,
                source=getattr(self, "label", "daily_loot"),
            )
        except Exception:
            pass
        self.tap(*point, "star_later")

    def settle(self, before):
        self._result_advanced = False  # Diagnostic only, valid for the current receipt.
        stealth_fn = getattr(getattr(self, "ctx", None), "set_overlay_stealth", None)
        stealth_active = bool(callable(stealth_fn) and stealth_fn(True))
        try:
            if stealth_active:
                self.read(.08)
            # One absolute ceiling includes nested prize, pass and balance reads.
            with SettlementWindow(90) as window:
                try:
                    # Step zero uses the real result captured just before entering this window.
                    captured(valid=self.frame is not None and self.frame.size > 0)
                    return self._settle_inner(before, window)
                finally:
                    self.settlement_trace = window.snapshot()
        finally:
            self._fast_receipt = False
            if stealth_active:
                stealth_fn(False)

    def _dismiss_pass_after_reward(self):
        """Share the MP four-template verifier and keep both pass buttons off-limits."""
        from .common_popups import PASS_UNLOCK_CHECK, classify_common_popup, close_verified_pass_unlock, review_pass_sample
        det = classify_common_popup(self.rows, frame=self.frame, allow_settlement=True)
        io = dict(capture_fn=self.reader.capture, ocr_fn=self.reader.read, sleep=lambda d: wait_or_stop(self.ctx, d))
        frame, words, det = review_pass_sample(self.ctx, self.frame, self.rows, det, **io)
        require(det and det.reason == PASS_UNLOCK_CHECK and det.target, "通行证升级未核准，未操作")
        self.check()
        failure = close_verified_pass_unlock(self.ctx, frame, det, first_words=words, **io)
        require(not failure, f"通行证升级关闭未核准（{failure}）")
        self.record("pass_unlock_closed", point=list(det.target), claim=False, purchase=False)

    def _settle_inner(self, before, window):
        import re
        from .mp_stats import parse_settlement_rewards
        from .reward_controls import EarnedReveal
        from .screen_risk import receipt_control_veto
        self.hall=None
        self.trade_bonus=None
        from .currency_guard import is_forbidden_purchase_visual
        from .popup_model import CommonPopupKind
        from .popup_vision import never_show_label, reminder_words
        seen=set()
        reward_pos=None
        pending_reward=None
        pending_coins = self.receipt_coins = None
        reveal = EarnedReveal()
        repeated=0
        # Poll the result, animated continue and ad decline promptly. Sixteen
        # short intervals replace four slow ones, preserving the full wait
        # budget. Retain the old cadence for retries and late-prize checks.
        fast = self.tape_mode == "daily_car_loot"
        for step in range(self.receipt_frames + (12 if fast else 0)):
            if step:
                self._fast_receipt = fast and step <= 16 and not (repeated or window.returning)
                self.read_settlement()
            window.poll()
            window.stage = "reward" if "result" in seen else "result"
            if window.inspect_page(self.frame, self.rows):
                pending_reward = pending_coins = None
                repeated = 0
                continue
            if window.waiting_for_exit():
                window.stage = "conversion"
                continue
            # Resolve a proven reveal before the timer-bound result verifier.
            # A reveal has no race timer of its own. Discard the whole sample.
            earned = (fast and {"result", "reward"} <= seen and "prize" not in seen
                      and bool(getattr(self, "race_time", None)))
            if earned and re.search(r"[￥¥$€£]", self.text):
                from .common_popups import classify_common_popup
                # The same XP crest appears on both multiplayer and daily
                # rewards. Discard the whole frame, never the OCR symbol.
                badge = ("错失机会" in self.text
                         and reward_time(self.text, self.rows, frame=self.frame) == self.race_time)
                popup = classify_common_popup(self.rows, frame=self.frame, allow_settlement=True)
                if ((badge or "点击任意位置跳过" in self.text)
                        and window.wait_artwork(self.frame, self.rows, popup, allow_badge=badge)):
                    pending_reward, repeated = None, 0
                    continue
            self.recheck_receipt()
            if "result" in seen and self.hall_reward():
                pending_reward=None
                repeated=0
                continue
            t=self.text
            if earned and "点击任意位置跳过" in t:
                target = reveal.observe(step, self.frame, self.rows)
                if target:
                    self.tap(*target, "skip reward animation")
                    pending_reward = None
                    repeated = 0
                    continue
            if ("result" in seen and "reward" in seen and "pass" not in seen
                    and getattr(self, "race_time", None) and "级别" in t and "现已解锁" in t):
                window.stage = "pass"
                self._dismiss_pass_after_reward()
                seen.add("pass")
                pending_reward = None
                repeated = 0
                continue
            if ("result" in seen and "prize" not in seen and "交易价格" in t
                    and ("£" in t or "你获得了这些奖励" in t)):
                window.stage = "conversion"
                self._continue_trade(window, bonus=earned)
                seen.add("prize")
                continue
            require(not re.search("购买|充值|支付|账号|补油|补票|点券|确认消费|解锁车辆|断开连接|[￥¥$€£]",t)
                    and not is_forbidden_purchase_visual(self.frame), "unsafe settlement")
            if (("全部奖励" in t or "ALLREWARDS" in t.upper())
                    and (any(never_show_label(w.get("text", "")) for w in self.rows)
                         or reminder_words(self.rows))):
                require("result" in seen and ("reward" in seen or "prize" in seen)
                        and getattr(self, "race_time", None) and "reward_tip" not in seen,
                        "unsafe settlement")
                self._acknowledge_guide(CommonPopupKind.ALL_REWARDS_COMPLETED)
                seen.add("reward_tip")
                pending_reward = None
                repeated = 0
                continue
            if "升星就绪" in t and "稍后查看" in t:
                require("result" in seen and "prize" in seen and getattr(self, "race_time", None)
                        and "star_later" not in seen, "unsafe settlement")
                self.defer_star_notice()
                seen.add("star_later")
                continue
            if self.hub() and "result" in seen and "同步中" not in t:
                pending_reward=None
                repeated=0
                # A one-frame hub can precede the very first card reveal, too.
                # Wait for three frames and keep the existing two-wallet check.
                if window.returned("hub", required=3 if fast or "prize" in seen else 1):
                    window.stage = "wallet"
                    try:
                        wallet = self.stable_hub_balance(before)
                        window.check()
                        return wallet
                    except _LateTradePrize:
                        require("prize" not in seen, "duplicate trade prize")
                        self.record("late_trade_prize", frame=self.n)
                        self._continue_trade(window)
                        seen.add("prize")
                        window.invalidate()
                continue
            pos=None
            key=None
            if ("比赛结果" in t and "你的用时" in t and "时间" in t) or ("你已" in t and "失去资格" in t):
                self.observe_time(t)
                key="result"
                pos=self.button("继续", self._bounds((885, 605, 1225, 708), "right", "bottom"))
            elif "result" in seen and self.match("reward", self._bounds((220, 15, 500, 130), "left", "top"), .90):
                self.observe_time(t)
                if "观看广告" in t or "三倍" in t or "错失机会" in t:
                    key="decline"
                    pos=self.match("decline", self._bounds((900, 606, 1200, 710), "right", "bottom"), .94)
                elif "单人奖励" in t or "总金币" in t:
                    key="reward"
                    pos=self.match("go", self._bounds((900, 606, 1200, 710), "right", "bottom"), .91)
            elif "result" in seen and self.match("prize", self._bounds((470, 0, 820, 135), "center", "top"), .91):
                key="prize"
                pos=self.match("prize_next", self._bounds((1020, 610, 1270, 714), "right", "bottom"), .93)
            # The button can still be moving on its first visible frame.
            # Start the existing 5 px retry window only after it has settled.
            if pos:
                require(not receipt_control_veto(self.rows, self.frame, decline_ad=key == "decline"),
                        "unsafe settlement")
            timer = reward_time(t, self.rows, frame=self.frame) if key == "reward" else None
            if key == "reward" and pos:
                label = self.button("继续", self._bounds((885, 605, 1225, 708), "right", "bottom"))
                if (not timer or timer != getattr(self, "race_time", None) or not label
                        or any(abs(a-b)>6 for a,b in zip(pos,label))
                        or re.search("确认|是否|确定|取消|重试|广告|三倍|价格|售价|兑换|CONFIRM|CANCEL|PRICE",t.upper())):
                    pending_reward=None
                    repeated=0
                    window.hold("reward_control")
                    continue
                if key not in seen:
                    # Reporting reuses the same two full reads as Continue. No
                    # extra OCR or input if the amount is still counting up.
                    coins = parse_settlement_rewards(self.rows, frame=self.frame)["coins_earned"]
                    if not pending_reward or any(abs(a-b)>2 for a,b in zip(pos,pending_reward)):
                        pending_reward, pending_coins = pos, coins
                        window.hold("reward_pair")
                        continue
                    self.receipt_coins = coins if coins == pending_coins else None
            pending_reward=None
            # A visible Continue can still be inert during the reward animation.
            if (reward_pos and key=="reward" and pos
                    and all(abs(a-b)<=5 for a,b in zip(pos,reward_pos))
                    and seen=={"result","reward"} and "比赛奖励" in t and "总金币" in t):
                repeated+=1
                if repeated==3:
                    self.tap(*pos,"reward_continue_retry")
                    reward_pos=None
            else:
                repeated=0
            if not pos:
                window.hold("transition" if not key else "control_moving")
            if pos and key not in seen:
                if key == "decline":
                    window.stage = "ad"
                self.tap(*pos,key)
                seen.add(key)
                if key == "result":
                    self._result_advanced = True
                if key=="reward":
                    reward_pos=pos
            elif step in (5,12,25,37):
                # Cup recovery reads these image/row pairs. Only routine zero-ticket
                # loot waits are compacted. The outer stop path still saves its frame.
                if self.tape_mode != "daily_car_loot" or getattr(getattr(self, "args", None), "evidence", False):
                    self.save()
                else:
                    self.record("settlement_wait", step=step, frame=self.n, seen=sorted(seen))
        if window.awaiting_result:
            raise SessionFault(ResultConnection.UNKNOWN, "network")
        raise SessionFault("settlement not confirmed", "transient")

    def navigate(self, *, recovery=None):
        from .daily_refresh import MidnightRecovery
        if isinstance(recovery, MidnightRecovery):
            recovery.check_cached_entry(self)
        while True:
            exhausted = self._find_loot(recovery)
            if exhausted is None:
                return
            self.save()
            if not recovery:
                raise RuntimeError(MISSING)
            recovery.recover(self, exhausted)

    def _recheck_multiplayer_tab(self):
        """Discard a flickering rank badge before the ordinary two-frame tab check."""
        from .common_popups import classify_common_popup, navigation_wait, recheck_hub
        from .screen_risk import risk_words
        if not risk_words(self.rows):
            return False
        popup = classify_common_popup(self.rows, frame=self.frame, allow_settlement=True)
        if navigation_wait(self.frame, self.rows, popup) != "recheck_price":
            return False

        def capture(_):
            self.read()
            return self.frame

        pair = recheck_hub(self.ctx, self.frame, self.rows, capture_fn=capture,
                           ocr_fn=lambda *_: self.rows, sleep=lambda delay: wait_or_stop(self.ctx, delay))
        require(pair is not None, "多人段位图标或余额未复核")
        self.record("multiplayer_tab_rechecked", frame=self.n)
        return True

    def _daily_home_target(self, switched, wallet, recovery):
        """Require two consecutive clean views of the same button, independently of the banner."""
        from .currency_guard import is_forbidden_purchase_visual
        from .screen_risk import PRICE_OR_CONFIRMATION, review_delay, risk_words, spend_text
        from .viewport import snapshot_canvas
        from .vision import stable_control

        previous = view = None
        # Measure the interval between captures, not from the end of OCR.
        # Keep one bounded observation loop through the tab and button sweeps.
        first_frame = self.n
        deadline = time.monotonic() + 10
        for sample in range(16):
            if sample:
                now = time.monotonic()
                elapsed = now - getattr(self, "captured_at", now)
                delay = max(.04, review_delay(.22, sample - 1) - elapsed)
                if now + delay >= deadline:
                    break
                self.read(delay, home=True)
                if time.monotonic() >= deadline:
                    break
            if self.hub() or "精选奖励" in self.text or "每日车辆战利品" in self.text:
                return None
            current = home_control(self)
            if not current or (switched and not current[0]):
                previous = view = None
                continue
            selected, (x, y) = current
            if not selected and self._recheck_multiplayer_tab():
                previous = view = None
                continue
            self.guard()
            require(not risk_words(self.rows) and not is_forbidden_purchase_visual(self.frame)
                    and not PRICE_OR_CONFIRMATION.search(spend_text(self.rows, frame=self.frame)),
                    "每日赛事入口存在消费或弹窗风险")
            if recovery and recovery.attempts:
                recovery.verify_home(self)
            balance = read_balances(self.frame, self.rows)
            if balance is None:
                previous = view = None
                continue
            require(wallet(*balance), "每日赛事入口余额变化")
            if (previous and previous[0] == selected and view is not None
                    and max(abs(a-b) for a, b in zip(previous[1], (x, y))) <= 3
                    and stable_control((view, self.frame), (y-22, x-60, 120, 44))):
                self.record("daily_home_ready", selected=selected, samples=sample+1)
                return current
            previous, view = current, snapshot_canvas(self.frame)
        self.record("daily_home_unverified", switched=switched, samples=self.n-first_frame+1)
        return None

    def _open_daily_gallery(self, recovery):
        # A late switch must still leave a full observation window for the entry.
        # Once sent, neither of these controls can be tapped again in this pass.
        from .screen_risk import review_wallet
        wallet = review_wallet(None, None)
        for switched in (False, True):
            control = self._daily_home_target(switched, wallet, recovery)
            if not control:
                return
            selected, pos = control
            self.tap(*pos, "daily home entry")
            self.read(2.8 if selected else 1)
            if selected:
                return

    def _find_loot(self, recovery):
        from .daily_refresh import MidnightRecovery
        refresh = recovery if isinstance(recovery, MidnightRecovery) else None
        self._open_daily_gallery(recovery)
        sweep = GallerySweep(1, confirmations=2)
        saw_card = False
        for turn in range(24):
            if self.hub():
                return
            if self.button("可领取", self._bounds((390, 350, 880, 480), "center", "center")) and self.frame[:50].mean()<85:
                sweep.reset_view()
                self.close_guide()
                continue
            if "每日车辆战利品" in self.text and "活动规则" in self.text:
                if recovery and recovery.attempts:
                    recovery.verify_wallet(read_balances(self.frame, self.rows))
                self.enter()
                for _ in range(10):
                    if self.hub():
                        return
                    self.read(.6)
                break
            if "精选奖励" not in self.text:
                sweep.reset_view()
                self.read(.7)
                continue
            state = refresh.page(self) if refresh and not saw_card else "normal"
            if state == "reenter":
                return sweep
            outcome = "scroll" if state == "scroll" else self.locate_loot()
            if outcome != "scroll":
                saw_card |= outcome in ("selected", "card")
                sweep.reset_view()
                continue
            if refresh:
                require(state == "scroll" and not saw_card, "daily_loot_card_unverified")
            elif recovery:
                recovery.observe(self)
            sweep.observe(self.frame)
            if refresh:
                refresh.swept(self, sweep)
            if sweep.edges == 2:
                if saw_card:
                    break
                require(not getattr(self, "_saw_loot_art", False), "daily_loot_card_unverified")
                return sweep
            if refresh:
                refresh.checkpoint(self)
            self.check()
            # A shorter drag keeps visible overlap while certifying a missing
            # gallery. Stay inside card bodies and away from the CTA strip.
            left, right = ((400, 585), (880, 585)) if refresh else ((260, 585), (1020, 585))
            a,b = (left, right) if sweep.direction > 0 else (right, left)
            require(touch_swipe(self.ctx, self._pt(a, "center", "bottom"),
                                self._pt(b, "center", "bottom"), 490), "swipe failed")
            self.read(1.35)
        self.save()
        raise RuntimeError(MISSING)



def cup_gallery_home(root, frame, rows, read_full, *, previous=None, index=0):
    """A gallery claim belongs to another task. Only re-identify Home, never the claim."""
    from .common_popups import CommonPopupKind, classify_common_popup
    from .screen_risk import risk_words
    page = Loot(None, root, None)
    page.frame, page.rows = frame, rows
    page.text = "".join(w["text"].replace(" ", "") for w in rows)
    title = page._gallery_grade()
    if title not in ("D", "S", "A") or not page._pack_multiplier_candidate(fresh=True):
        return None
    wallet = read_balances(frame, rows)
    tickets = screen.tickets(frame, rows, page.directory, False)
    proof = (title, wallet, tickets)
    if not wallet or tickets is None or (previous and previous != proof):
        return None
    if not previous:
        # The first suspect is never eligible for input, even after image processing.
        return proof, None
    clean = page._clean_pack_rows(title, wallet, tickets, index, read_full)
    if clean is None:
        return proof, None
    if risk_words(clean) or "比赛结果" in page.text or "比赛奖励" in page.text:
        return None
    popup = classify_common_popup(clean, frame=frame, allow_settlement=True)
    if popup:
        if (popup.kind != CommonPopupKind.SETTLEMENT_CONTINUE
                or popup.reason != "bottom_right_settlement_continue" or not popup.target):
            return None
        x, y = popup.target
        area = page._bounds((810, 614, 1260, 710), "right", "bottom")
        if (not area[0] <= x < area[2] or not area[1] <= y < area[3]
                or screen.text_in(clean, (x-33, y-18, x+33, y+18), .9) != "领取"):
            return None
    return proof, clean


def _prepare_loot(context, session, args):
    if getattr(args, "auto_navigate", False) and not session.hub() and not (
            "每日车辆战利品" in session.text and "活动规则" in session.text or "精选奖励" in session.text):
        from .navigation import huawei_target, recover_navigation
        from . import huawei_overlay as hms
        stealth_fn = getattr(context, "set_overlay_stealth", None)
        hidden = callable(stealth_fn) and stealth_fn(True)
        try:
            if hidden:
                session.read(.08)
            options = {}
            if (("比赛结果" in session.text and "你的用时" in session.text)
                    or ("比赛奖励" in session.text and "总金币" in session.text)
                    or "你获得了这些奖励" in session.text):
                options = dict(startup="stop")
            elif (hms.candidate(session.frame) or hms.LABEL in session.text) and (huawei := huawei_target(context, args)):
                options = dict(huawei=huawei, interrupted=True, startup="stop")
            require(recover_navigation(context, session.bundle_root, "daily", **options), "无法安全返回每日赛事")
            session.read(home=True)
        finally:
            if hidden:
                stealth_fn(False)


def run(context, root, log, args):
    session = Loot(context, root, log)
    try:
        # A reconnect can consume the entire budget before navigation. The
        # original deadline survives reconnects and never interrupts settlement.
        if args.mode == "race" and getattr(args, "start_deadline", None) is not None:
            session.start_deadline = args.start_deadline
            session.check_start_budget()
        session.read()
        if args.mode == "inspect":
            session.save()
            return True
        _prepare_loot(context, session, args)
        session.stage = "entry"
        return session.loop(args)
    except LootLimitReached as exc:
        args.limit_reason = str(exc)
        session.record("queue_handoff", reason=args.limit_reason)
        return True
    except Exception as exc:
        trace = getattr(session, "settlement_trace", None)
        timed = bool(trace and getattr(session, "race_time", None))
        args.guard_detail = stop_detail(getattr(session, "stage", "entry"), str(exc), receipt=trace,
                                        timed=timed, result=timed and getattr(session, "_result_advanced", False))
        connection = getattr(session, "result_connection", None)
        if connection and connection.waits and not trace:
            args.guard_detail.update(stage="result", race_time_seen=bool(connection.timer),
                                     server=connection.evidence())
        session.record("stopped", reason=str(exc), frame=session.n, guard_detail=args.guard_detail)
        if session.frame is not None and str(exc) not in ("stop", "stopped"):
            session.save()
        raise


def rail_left31(original):
    """Isolated daily-only A/B run. Pin the complete verified source before copying."""
    import hashlib
    from copy import deepcopy
    from .race_strategy_schema import validate_track_strategy_v2
    raw=json.dumps(original,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()
    require(hashlib.sha256(raw).hexdigest()=="b1ddcd3d3133969192f82c188136c156561ad20749d45585e7cc5d80f85456ce",
            "rail baseline mismatch")
    trial=deepcopy(original)
    trial.update(status="scouted",benchmarks=[],notes="Offline single trial track_left_line")
    trial["actions"][2]["progress_gte"]=31
    validate_track_strategy_v2(trial)
    return trial
