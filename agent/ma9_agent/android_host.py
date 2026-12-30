"""Android standalone host entrypoint (Chaquopy / embedded Python, zero maa imports)."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
import json
from pathlib import Path
import time
from typing import Any, Callable, Mapping

import cv2
import numpy as np

from .account_conflict import (
    AccountConflictInterruption,
    account_conflict_from_ocr,
    conflict_stop_message,
    handle_account_conflict_reconnect,
    normalize_conflict_policy,
)
from .device_port import AndroidContextBridge, CallableDevicePort, StoragePaths, page_observation
from .settlement_watch import stop_detail, stop_label
from .free_rewards import FreeRewardsSession
from .nav_index import NavExplorer, identify_screen, read_fresh
from .treasure_hunt import SAFE_TREASURE_STATUSES, TreasureHuntSession, treasure_stop_reason
from .screen_probe import RaceTouchCheck, TOUCH_WARNING
from .webhook_notifier import (
    DEFAULT_EVENTS,
    WEBHOOK_CONFIG_REL,
    WebhookConfig,
    detect_provider,
    format_hangup_digest,
    send_hangup_notification,
)

def _task_conflict_policy(opts):
    if opts.get("event") in ("defense_prepare", "defense_hold", "rank_rewards") or opts.get("mode") == "settle":
        return "stop"
    return normalize_conflict_policy(opts.get("account_conflict_policy", "30m"))


# Phase 1 MVP unlocked non-racing tasks
PHASE1_TASK_IDS: tuple[str, ...] = (
    "screen_probe",
    "free_rewards",
    "treasure_hunt",
    "webhook_test",
)

# Phase 2 preparation & calibration tasks (zero-spend, zero-touch latency & Shizuku readiness probes)
PHASE2_PREP_TASK_IDS: tuple[str, ...] = (
    "latency_probe",
    "clear_interrupted",
)

# Only device pilots listed here are routable. Live racing also requires multi-touch.
PHASE2_PILOT_TASK_IDS: tuple[str, ...] = (
    "daily_loot",
    "daily_events",
    "season_events",
    "multiplayer",
    "gauntlet", "route_test",
)

# Default Android free-rewards targets: hold club & Legend Pass rewards by default to avoid resource overflow
DEFAULT_ANDROID_FREE_REWARDS_TARGETS: tuple[str, ...] = (
    "shop",
    "daily_goals",
)

# Per-mode safety checks still gate every preview and start.
PHASE2_LOCKED_TASK_IDS: tuple[str, ...] = ()

# Explicit bypass rehearsal entry for the new state-machine engine (hard-locked preview=True).
ENGINE_BYPASS_TASK_IDS: tuple[str, ...] = (
    "engine_preview",
)

LATENCY_CALIBRATION_REL = "config/android_latency.json"


from .frame_decode import RgbaFrameDecoder, rgba_bytes_to_bgr


def bgr_to_jpeg_bytes(image: np.ndarray, *, quality: int = 85) -> bytes:
    """Encode a BGR frame to JPEG bytes for lightweight Kotlin/Python IPC when needed."""
    ok, encoded = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError("jpeg_encode_failed")
    return encoded.tobytes()


def decode_ocr_json(payload: str | list[dict[str, Any]] | None, *, strict=False) -> list[dict[str, Any]]:
    """Parse OCR rows emitted by Kotlin RapidOCR ONNX into MA9's canonical ``{text, confidence, box}`` format."""
    from .vision import ocr_rows
    raw = json.loads(payload) if isinstance(payload, str) else payload
    if not isinstance(raw, list):
        if strict:
            raise ValueError("OCR 未返回有效列表")
        return []
    return ocr_rows(raw, strict=strict)


def _checked_hunt_marker(root, source, first_report, now, *, cup=False):
    """A crash after a prize tap permits wallet reads only, never another tap."""
    markers = root / "daily_events_pending"
    continued = markers / (source + ".continued")
    if (markers / (source + ".settled")).exists():
        raise RuntimeError("该局已经结算，未重复计入")
    # The marker is written exclusively before the tap. Cross-check both ways
    # so a missing, truncated or unrelated marker cannot authorize a replay.
    tapped = []
    kind = "resume_cup" if cup else "resume_hunt"
    allowed = (["prize"], ["prize", "查看单人奖励"]) if cup else (["prize"],)
    for path in (root / "daily_events_recovery").glob("android-*/events.jsonl"):
        key = path.parent.name
        if key[8:] < first_report:
            continue
        records = [json.loads(line) for line in path.read_text("utf8").splitlines()]
        if (not records or records[0].get("event") != kind or records[0].get("source") != source
                or datetime.strptime(key, "android-%Y%m%d-%H%M%S-%f") > now
                or any(row["event"] not in (kind, "observation", "tap", "hub", "stopped")
                       for row in records)):
            raise RuntimeError("原局后存在其他结算记录，未继续")
        actions = [row.get("action") for row in records if row["event"] == "tap"]
        if actions:
            if (records[0].get("already_continued") is not False or actions not in allowed
                    or any(row.get("reason") == "tap failed" for row in records)):
                raise RuntimeError("原局继续操作无法核对，未重复点击")
            tapped.append(key)
    marked = [continued.read_text("utf8")] if continued.exists() else []
    if sorted(tapped) != marked:
        raise RuntimeError("原局继续标记与日志不符，未重复点击")
    markers.mkdir(exist_ok=True)
    return continued


def _ticket_settlement(records, *, race, attempted):
    """Pair exactly one authorized launch with its own verified settlement, in order."""
    starts = [(i, row) for i, row in enumerate(records) if row.get("event") == "authorized_start"]
    ends = [(i, row) for i, row in enumerate(records) if row.get("event") in ("receipt", "race_receipt")]
    if not starts and not ends and not attempted:
        return None
    if not (race and attempted and len(starts) == len(ends) == 1 and starts[0][0] < ends[0][0]):
        raise RuntimeError("发车与单局结算凭据未能一一核对")
    start, end = starts[0][1], ends[0][1]
    price, tickets = start.get("price"), start.get("tickets")
    used, left = (end.get("tickets_used"), end.get("tickets_left")) if end["event"] == "race_receipt" else (
        end.get("price"), end.get("tickets"))
    if type(price) is not int or not 0 <= price <= 2 or type(tickets) is not int or not price <= tickets <= 10:
        raise RuntimeError("发车时的票价或门票未确认")
    coins = end.get("coins")
    coins = coins if type(coins) is int and coins >= 0 else None
    used = used if type(used) is int and used == price else price
    left = left if type(left) is int and 0 <= left <= 10 else None
    # Exclude any separate Hall of Fame bonus from the race total.
    return dict(tickets_used=used, tickets_left=left, coins=coins, time=end.get("time"))


@dataclass
class AndroidTaskResult:
    """Structured JSON-serializable result returned to the Kotlin Android host."""

    ok: bool
    task_id: str
    status: str
    summary: str
    stop_reason: str | None = None
    elapsed_s: float = 0.0
    report: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "task_id": self.task_id,
            "status": self.status,
            "summary": self.summary,
            "stop_reason": self.stop_reason,
            "elapsed_s": round(self.elapsed_s, 2),
            "report": self.report,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)


class _FullScorePreview:
    """Read-only inspection. Neither a persisted option nor a live-start capability."""

    def __init__(self, event):
        from .mp_event_pool import Event
        from .mp_event_screen import CLASSIC_LIMIT, LIMITS
        if event not in ("classic", "trial"):
            raise ValueError("只核验多人上或多人中")
        self.event = event
        self.limit = CLASSIC_LIMIT if event == "classic" else LIMITS[Event.TRIAL]

    def verify(self, row, stats):
        if (row.get("start_attempted") or row.get("start_sent")
                or stats.get("start_operations") != 0):
            raise RuntimeError("预演出现发车信号")
        from .basic_cycle import selection_evidence
        return selection_evidence(self.event, row, stats, expected_milestone=self.limit)


class _EngineProgressReporter:
    """Render only known events and bounded numbers. Never echo OCR or journal payloads."""

    def __init__(self, emit, rounds=1, *, preview=False, clock=time.monotonic):
        self.emit, self.rounds, self.preview, self.clock = emit, rounds, preview, clock
        self.label, self.last = "每日赛事", ""
        self.completed = self.gallery = self.coins = 0
        self.settled = self.chosen = False
        self.round_coins = None
        self.recent = {}

    def _say(self, message, group=None):
        now = self.clock()
        key = group or message
        line = f"[{self.label}] {message}"
        if self.last == line or now - self.recent.get(key, -10) < 2:
            return
        self.last, self.recent[key] = line, now
        self.emit(line)

    def _round(self):
        total = f"/{self.rounds}" if type(self.rounds) is int and 1 < self.rounds <= 999 else ""
        return f"第 {self.completed + 1}{total} 局"

    def _choice(self, choice=None, model=None, fuel=None, capacity=None, score=None, swipes=None, **_):
        self.chosen = True
        if choice != "ready":
            reason = "无可用燃油" if choice == "empty" else "待复核"
            return self._say(f"本轮未选出可用车辆（{reason}）")
        name = model.upper() if model in ("ktm", "leaf", "ds", "zl1", "lancer") else "车辆"
        info = []
        if type(fuel) is int and type(capacity) is int and 0 < fuel <= capacity <= 12:
            info.append(f"油 {fuel}/{capacity}")
        if type(score) is int and 0 < score < 10000:
            info.append(f"评分 {score}")
        if type(swipes) is int and 0 <= swipes < 100:
            info.append(f"滑动{swipes}次")
        self._say(f"已选定{name}" + ("（" + "·".join(info) + "）" if info else ""))

    def _press(self, page="", control="", label="", effect="", **_):
        if page == "daily_gallery":
            if control == "战利品卡片" or str(control).startswith("预览赛事卡"):
                self._say("正在画廊定位战利品活动卡…")
            elif control == "战利品入口" and label == "领取":
                self._say("领取未结战利品奖励…")
            elif control == "赛事入口" or control == "战利品入口" and label == "进入":
                self._say("已确认入口，进入赛事主页…")
        elif control == "选车":
            self._say("进入车库选车…", "choose")
        elif control == "继续" and page in ("solo_result", "standings", "rewards", "triple_offer", "receipt"):
            self._say("正在确认结算奖励…", "settle")
        elif not self.preview and (effect == "start_race" or control in ("发车", "票券发车")):
            self._say("赛前核验通过，准备发车…")

    def __call__(self, event, **fields):
        name = fields.get("name", fields.get("state"))
        if event in ("job", "job_start"):
            self.label = {"daily.loot": "车辆战利品", "classic": "多人上", "series.trial": "多人中",
                          "series.weekend": "多人右"}.get(name, "每日赛事")
            self.settled = self.chosen = False
            self.gallery = 0
            self.recent.clear()
            self._say(("预演" if self.preview else self._round()) + " · 正在进入活动…")
        elif event == "gallery_swipe" and fields.get("sent") is not False:
            self.gallery += 1
            self._say(f"横滑搜索赛事画廊（第 {self.gallery} 页）…", "gallery")
        elif event == "press":
            self._press(**fields)
        elif event in ("state", "state_enter") and name == "hub":
            self._say("已进入活动主页，准备选车…", "hub")
        elif event in ("state", "state_enter") and name == "choose":
            self._say("进入车库选车…", "choose")
        elif event == "picker_step":
            action, count = fields.get("action"), fields.get("swipes")
            if action == "scroll_next":
                page = count + 1 if type(count) is int and 0 <= count < 99 else 1
                self._say(f"车库选车：向右查找可用车辆（第 {page} 页）…", action)
            elif action == "scroll_prev":
                self._say("车库选车：向左回卷定位候选车…")
        elif event == "choice":
            self._choice(**fields)
        elif self.preview:
            return
        elif event == "loot_start_check" and not (fields.get("zero_ticket") and fields.get("td_on")):
            self._say("正在核对0票与自动驾驶…")
        elif event == "dispatch" and fields.get("control") in ("发车", "票券发车") and fields.get("verdict") == "sent":
            self._say("0票与自动驾驶核验通过，正式发车！" if self.label == "车辆战利品" else "赛前核验通过，正式发车！")
        elif (event in ("state", "state_enter") and name == "drive"
              or event == "drive" and fields.get("outcome") in (None, "started")):
            self._say("自动驾驶接管中…")
        elif event == "drive" and fields.get("outcome") == "finished":
            self._say("冲线完赛，正在确认结算奖励…", "settle")
        elif event == "loot_progress":
            self.coins = None if fields.get("unknown_coin_rounds") else fields.get("coins_earned")
        elif event == "loot_booked":
            gain = fields.get("race_coins")
            self.coins = self.coins + gain if type(self.coins) is int and type(gain) is int and gain >= 0 else None
        elif (event in ("end", "job_end") and not self.settled and fields.get("result") == "round"
              and fields.get("kind", "finished") == "finished"):
            note = f"（累计金币 +{self.coins:,}）" if type(self.coins) is int and 0 < self.coins < 10**10 else ""
            if self.label != "车辆战利品" and self.round_coins is not None:
                note = f"（金币 +{self.round_coins:,}）"
            self._say(f"{self._round()}结算完成{note}")
            self.completed += 1
            self.settled = True


class _ProgressStream:
    """Journal.log forwards only a subset. Read new complete records on the task thread."""

    def __init__(self, session, rounds, preview):
        self.report = _EngineProgressReporter(session._emit_log, rounds, preview=preview)
        self.path = session.storage.debug_dir / "engine" / "journal.jsonl"
        self.next_read = 0
        try:
            self.offset = self.path.stat().st_size
        except OSError:
            self.offset = 0

    def poll(self, *, force=False):
        now = time.monotonic()
        if not force and now < self.next_read:
            return
        self.next_read = now + .35
        try:
            size = self.path.stat().st_size
            if size == self.offset:
                return
            with self.path.open("rb") as stream:
                stream.seek(self.offset if size > self.offset else 0)  # Journal rotates at 8 MiB.
                while line := stream.readline():
                    if not line.endswith(b"\n"):
                        break
                    self.offset = stream.tell()
                    try:
                        self.report(**json.loads(line))
                    except (ValueError, TypeError, RecursionError):
                        continue
        except OSError:
            return

    def mirrored(self, message):
        # _StatusMirror reports the last round before the campaign converts it
        # to a goal. Keep the numeric award for events without loot_progress.
        choice = "] 已选 " in message
        if choice or " 局已结算" in message:
            amount = message.partition(" 局已结算，金币 +")[2]
            self.report.round_coins = int(amount) if len(amount) <= 9 and amount.isdecimal() else None
            self.poll(force=True)
            self.report.round_coins = None
            return self.report.chosen if choice else self.report.settled
        return False


@contextmanager
def _engine_progress(session, rounds, preview):
    if session.desktop or session._log_fn is None:
        yield
        return
    session._progress = _ProgressStream(session, rounds, preview)
    try:
        yield
    finally:
        stream, session._progress = session._progress, None
        stream.poll(force=True)


class _AndroidPort(CallableDevicePort):
    touch_check = None

    def capture(self):
        frame = super().capture()
        if self.touch_check:
            self.touch_check.inspect(frame)
        return frame


_SHARED_GALLERY_ORDER = {}
_GALLERY_TTL = 30 * 60


class AndroidHostSession:
    """High-level coordinator bridging Kotlin host capabilities to MA9's zero-``maa`` Python core."""

    def __init__(
        self,
        bundle_root: str | Path,
        data_root: str | Path,
        *,
        capture_fn: Callable[[], np.ndarray] | None = None,
        ocr_fn: Callable[..., list[dict[str, Any]]] | None = None,
        tap_fn: Callable[..., bool] | None = None,
        swipe_fn: Callable[..., bool] | None = None,
        touch_down_fn: Callable[[int, int, int], bool] | None = None,
        touch_move_fn: Callable[[int, int, int], bool] | None = None,
        touch_up_fn: Callable[[int], bool] | None = None,
        stop_fn: Callable[[], bool] | None = None,
        pause_wait_fn: Callable[[], bool] | None = None,
        overlay_stealth_fn: Callable[[bool], None] | None = None,
        display_size_fn: Callable[[], tuple[int, int]] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        log_fn: Callable[[str], None] | None = None,
        loot_progress_fn: Callable[[str, int, int, int], None] | None = None,
        supports_multitouch: bool = False,
        input_backend_name: str | None = None,
        desktop_context: Any = None,
        safe_inset_left: int = 0,
        safe_inset_right: int = 0,
    ) -> None:
        self.desktop = desktop_context is not None
        if self.desktop and Path(bundle_root).resolve() != Path(data_root).resolve():
            raise ValueError("桌面轮转使用同一工作目录")
        self.storage = (StoragePaths.desktop(bundle_root) if self.desktop else
                        StoragePaths.android(bundle_root=bundle_root, data_root=data_root))
        self.storage.ensure_writable_dirs()
        self._log_fn = log_fn
        self._progress = None
        self._loot_progress_fn = loot_progress_fn
        self._stop_fn = stop_fn or (lambda: False)
        self._display_size_fn = display_size_fn
        self._input_backend_name = (
            str(input_backend_name).strip()
            if input_backend_name
            else ("shizuku_multitouch" if supports_multitouch else "accessibility")
        )
        if self.desktop:
            # The desktop controller already owns frame transforms and holds
            # contacts natively. Keep the exact same business/report gates.
            from .device_port import MaaDeviceAdapter
            self.port = MaaDeviceAdapter(desktop_context, stop_fn=stop_fn)
            self._stop_fn = self.port.stopping
            self.context = desktop_context
            self._input_backend_name = "maafw"
            return
        def capture():
            if self._progress:
                self._progress.poll()
            return (capture_fn or self._missing_capture)()

        self.port = _AndroidPort(
            capture_fn=capture,
            ocr_fn=ocr_fn or (lambda _img, _roi: []),
            tap_fn=tap_fn,
            swipe_fn=swipe_fn,
            touch_down_fn=touch_down_fn,
            touch_move_fn=touch_move_fn,
            touch_up_fn=touch_up_fn,
            stop_fn=lambda: self._stop_fn() or bool(self.port.touch_check and self.port.touch_check.failed),
            pause_wait_fn=pause_wait_fn,
            overlay_stealth_fn=overlay_stealth_fn,
            sleep_fn=sleep_fn,
            map_inputs_to_raw=True,
            supports_multitouch=supports_multitouch,
            safe_inset_left=max(0, int(safe_inset_left)),
            safe_inset_right=max(0, int(safe_inset_right)),
        )
        self.context = AndroidContextBridge(
            self.port,
            storage=self.storage,
            gui_log_fn=self._emit_log,
        )
        from .engine.gallery_navigation import GalleryOrder
        now = time.monotonic()
        for root, (expires, _) in list(_SHARED_GALLERY_ORDER.items()):
            if expires <= now:
                _SHARED_GALLERY_ORDER.pop(root, None)
        self.context._gallery_order = _SHARED_GALLERY_ORDER.get(self.storage.data_root, (0, GalleryOrder()))[1]

    @staticmethod
    def _missing_capture() -> np.ndarray:
        raise RuntimeError("capture_callback_not_bound")

    def _can_live_drive(self, opts: Mapping[str, Any]) -> bool:
        return bool(
            self.port.supports_multitouch
            or opts.get("allow_accessibility_fallback")
            or (
                getattr(self.port, "_touch_down_fn", None) is not None
                and getattr(self.port, "_touch_up_fn", None) is not None
            )
        )

    def _emit_log(self, message: str) -> None:
        if self._progress and self._progress.mirrored(message):
            return
        if self._log_fn is not None:
            try:
                self._log_fn(str(message))
            except Exception:
                pass

    def _save_run_report(self, result: AndroidTaskResult) -> Path | None:
        try:
            runs_dir = self.storage.debug_dir / ("desktop_runs" if self.desktop else "android_runs")
            runs_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            out_path = runs_dir / f"{stamp}_{result.task_id}.json"
            out_path.write_text(
                json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return out_path
        except OSError:
            return None

    def run_task(
        self,
        task_id: str,
        params: Mapping[str, Any] | None = None,
        *,
        opener_fn: Callable[..., Any] | None = None,
    ) -> AndroidTaskResult:
        """Run one gated task and return a structured result without crashing the host."""
        tid = str(task_id or "").strip().lower()
        opts = dict(params or {})
        started = time.monotonic()

        is_classic_pack_settle = (
            tid == "multiplayer"
            and opts.get("event") == "classic"
            and opts.get("mode") == "settle"
            and opts.get("rounds") == 0
        )
        if self.desktop and not is_classic_pack_settle and (
            tid not in ("daily_loot", "multiplayer")
            or opts.get("full_milestone_trial")
            or not getattr(self.context, "basic_cycle", None)
        ):
            raise ValueError("桌面轮转只允许常规多人和战利品")
        if opts.get("event") == "rank_rewards" or tid == "daily_events" and opts.get("mode") == "claim":
            from .engine.rank_claim_task import rank_claim_request

            if not rank_claim_request(tid, opts):
                return AndroidTaskResult(False, tid, "safety_stopped", "排名领奖参数无效",
                                         "rank_claim_invalid_request", time.monotonic()-started)
        if tid in PHASE2_LOCKED_TASK_IDS:
            return AndroidTaskResult(
                ok=False,
                task_id=tid,
                status="phase2_locked",
                summary="该竞速模式尚在验证，暂未开放",
                stop_reason="phase2_locked",
                elapsed_s=time.monotonic() - started,
            )
        if (
            tid not in PHASE1_TASK_IDS
            and tid not in PHASE2_PREP_TASK_IDS
            and tid not in PHASE2_PILOT_TASK_IDS
            and tid not in ENGINE_BYPASS_TASK_IDS
        ):
            return AndroidTaskResult(
                ok=False,
                task_id=tid,
                status="unknown_task",
                summary=f"未知任务标识：{tid}",
                stop_reason="unknown_task",
                elapsed_s=time.monotonic() - started,
            )

        # Engine hosts own a fresh Observer and Tracker per task. Expire any
        # navigation observation cached against the shared device port too.
        self.port.action_epoch += 1
        return self._execute_task(tid, opts, started, opener_fn)

    def run_desktop_loot_ten(self) -> AndroidTaskResult:
        """The bounded MFA entry uses the same receipt and reconnect ledger as the overlay."""
        if not self.desktop or getattr(self.context, "basic_cycle", None) is not None:
            raise ValueError("单项战利品须独立运行")
        opts = dict(mode="race", rounds=10, skip_cooldown=True,
                    account_conflict_policy="30m", max_conflict_reconnects=1)
        return self._execute_task("daily_loot", opts, time.monotonic(), None)

    def _one_task(self, tid, opts, started, opener_fn):
        if tid == "route_test":
            from .route_direct_test import run_in_race_route_test
            log_dir = self.storage.debug_dir / tid / datetime.now().strftime("android-%Y%m%d-%H%M%S-%f")
            log_dir.mkdir(parents=True, exist_ok=True)
            return run_in_race_route_test(self.context, self.storage.bundle_root, self.storage.data_root, log_dir, opts)
        if tid == "screen_probe":
            return self._run_screen_probe(started)
        if tid == "clear_interrupted":
            from .engine.reentry import clear_interrupted
            return clear_interrupted(self, started, AndroidTaskResult)
        if tid == "latency_probe":
            return self._run_latency_probe(opts, started)
        if tid == "daily_loot":
            return self._run_daily_loot(opts, started)
        if tid == "gauntlet":
            return self._run_gauntlet(opts, started)
        if tid == "multiplayer":
            return self._run_multiplayer(opts, started)
        if tid in ("daily_events", "season_events"):
            return self._run_ticket_event(tid, opts, started)
        if tid == "free_rewards":
            return self._run_free_rewards(opts, started)
        if tid == "treasure_hunt":
            return self._run_treasure_hunt(opts, started)
        if tid == "engine_preview":
            return self._run_engine_preview(opts, started)
        if tid == "webhook_test":
            return self._run_webhook_test(opts, started, opener_fn=opener_fn)
        raise ValueError("未知任务")

    def _checked_task(self, tid, opts, started, opener_fn):
        if self.desktop or tid not in PHASE2_PILOT_TASK_IDS or opts.get("verify_touchdrive_on_race") is not True:
            return self._one_task(tid, opts, started, opener_fn)
        notify = getattr(self.context, "race_in_flight", None)
        check = RaceTouchCheck(self.storage.bundle_root, notify)
        self.port.touch_check = check
        self.context.race_in_flight = check.flight
        try:
            result = self._one_task(tid, opts, started, opener_fn)
        except Exception:
            if not check.failed:
                raise
            result = AndroidTaskResult(False, tid, "safety_stopped", TOUCH_WARNING, elapsed_s=time.monotonic()-started)
        finally:
            self.port.touch_check = None
            self.context.race_in_flight = notify
        if check.failed:
            self._emit_log("[安全暂停] " + TOUCH_WARNING)
            result.ok, result.status = False, "safety_stopped"
            result.summary = result.stop_reason = TOUCH_WARNING
        return result

    def _execute_task(self, tid, opts, started, opener_fn):
        is_business_task = tid in PHASE2_PILOT_TASK_IDS or tid in ("free_rewards", "treasure_hunt")
        self.context.event_start_attempted = False
        conflict_policy = _task_conflict_policy(opts)
        max_reconnects = 1 if conflict_policy == "immediate" else max(1, min(5, int(opts.get("max_conflict_reconnects", 2))))
        sleep_chunk_s = float(opts.get("conflict_sleep_chunk_s", 1.0))
        reconnect_attempts = 0
        wallet_rebases = []
        run_opts = dict(opts)
        self._loot_progress = None

        while True:
            self._task_guard = None
            try:
                res = self._checked_task(tid, run_opts, started, opener_fn)

                # Native charts return a stopped report. Only a live two-part conflict can authorize a reconnect.
                if (
                    is_business_task
                    and res.stop_reason != TOUCH_WARNING
                    and res.status in ("nav_stalled", "step_limit_stopped", "partial", "board_unreachable", "safety_stopped")
                    and not self._stop_fn()
                    and self._probe_live_account_conflict()
                ):
                    raise AccountConflictInterruption("concurrent_login_detected")
                break
            except Exception as exc:
                reason = str(exc) or type(exc).__name__
                stopped = self._stop_fn() or reason.strip().lower() in ("stop", "stopped")
                is_conflict = (
                    not stopped
                    and is_business_task
                    and (
                        isinstance(exc, AccountConflictInterruption)
                        or self._is_conflict_reason_or_live_frame(reason)
                    )
                )
                if is_conflict:
                    reconnect_attempts += 1
                    disconnected = time.monotonic()
                    confirmed_wallets = []
                    reconnected, rec_status = handle_account_conflict_reconnect(
                        self.port,
                        self.storage,
                        conflict_policy,
                        context=self.context,
                        log_fn=self._emit_log,
                        attempt=reconnect_attempts,
                        max_reconnects=max_reconnects,
                        sleep_chunk_s=sleep_chunk_s,
                        on_stable_wallet=confirmed_wallets.append,
                    )
                    if reconnected:
                        cycle = getattr(self.context, "basic_cycle", None)
                        if (self.context.event_start_attempted or getattr(cycle, "active_start", False)
                                or getattr(cycle, "suspected_start", False)
                                or self._loot_progress is not None and self._loot_progress.in_flight):
                            summary = "已重连，但上一场发车后中断，请核对票油和结算，未重复开赛"
                            res = AndroidTaskResult(False, tid, "safety_stopped", summary, summary,
                                                    time.monotonic() - started)
                            self._emit_log("[MA9] 安全停机：" + summary)
                            break
                        if self._loot_progress is not None and self._loot_progress.remaining == 0:
                            summary = f"0票实车完成 · 已在顶号前结算全部 {self._loot_progress.settled} 局"
                            self._emit_log(f"[车辆战利品] {summary}")
                            res = AndroidTaskResult(True, tid, "completed", summary,
                                                    elapsed_s=time.monotonic() - started)
                            break
                        if confirmed_wallets and confirmed_wallets[-1] is not None and (cycle is not None or self._loot_progress is not None):
                            try:
                                wallet = confirmed_wallets[-1]
                                offline = time.monotonic() - disconnected
                                if cycle is not None:
                                    cycle.resume_wallet(wallet, offline)
                                if self._loot_progress is not None:
                                    self._loot_progress.resume_wallet(wallet, offline)
                                wallet_rebases.append(dict(wallet=wallet, offline_seconds=offline))
                            except (ValueError, RuntimeError, TypeError, OSError):
                                pass  # Optional statistics must not interrupt a verified login.
                        continue

                    if self._stop_fn() or rec_status == "stopped":
                        summary = "已收到停止指令，顶号等待已安全取消"
                        self._emit_log(f"[顶号处理] {summary}")
                        res = AndroidTaskResult(
                            ok=True,
                            task_id=tid,
                            status="stopped",
                            summary=summary,
                            stop_reason="stopped",
                            elapsed_s=time.monotonic() - started,
                            report={"conflict_policy": conflict_policy, "reconnect_attempts": reconnect_attempts},
                        )
                        break

                    summary = conflict_stop_message(conflict_policy, rec_status)
                    self._emit_log(f"[MA9] 安全停机：{summary}")
                    res = AndroidTaskResult(
                        ok=False,
                        task_id=tid,
                        status=rec_status,
                        summary=summary,
                        stop_reason=rec_status,
                        elapsed_s=time.monotonic() - started,
                        report={"conflict_policy": conflict_policy, "reconnect_attempts": reconnect_attempts},
                    )
                    break

                status = "stopped" if stopped else "safety_stopped"
                summary = "已收到紧急停止指令，任务安全终止" if stopped else f"安全停机：{reason}"
                self._emit_log(f"[MA9] {summary}")
                res = AndroidTaskResult(
                    ok=stopped,
                    task_id=tid,
                    status=status,
                    summary=summary,
                    stop_reason=reason,
                    elapsed_s=time.monotonic() - started,
                )
                break

        if self._loot_progress is not None:
            res.report.update(self._loot_progress.report(), mode="race",
                              budget_minutes=run_opts.get("budget_minutes", 0), conflict_policy=conflict_policy)
            if self._loot_progress.wallet_rebases:
                wallet_rebases = self._loot_progress.wallet_rebases
        if reconnect_attempts:
            res.report.update(conflict_policy=conflict_policy, conflict_detections=reconnect_attempts)
        if wallet_rebases:
            res.report["wallet_rebases"] = wallet_rebases
        if (not res.ok and tid in ("multiplayer", "daily_loot") and not self._stop_fn()
                and (res.status == "safety_stopped" or self._task_guard)):
            detail = self._task_guard or stop_detail("entry", res.stop_reason)
            res.report["guard_detail"] = detail
            self._emit_log("[安全停机] " + stop_label(detail))
            cycle = getattr(self.context, "basic_cycle", None)
            if cycle is not None:
                cycle.guard_detail = detail
        if not self.desktop and tid in ("daily_events", "daily_loot"):
            _SHARED_GALLERY_ORDER[self.storage.data_root] = (time.monotonic() + _GALLERY_TTL, self.context._gallery_order)
        if self._save_run_report(res) is None and is_business_task and res.ok and res.status != "stopped":
            res.ok = False
            res.status = res.stop_reason = "report_write_failed"
            res.summary = "任务结果无法落盘，已停止后续任务"
            self._emit_log("[MA9] " + res.summary)
        return res

    def _probe_live_account_conflict(self) -> bool:
        try:
            canvas = self.port.capture()
            rows = self.port.ocr(canvas, (0, 0, int(canvas.shape[1]), int(canvas.shape[0])))
            return bool(account_conflict_from_ocr(rows)["detected"])
        except Exception:
            return False

    def _is_conflict_reason_or_live_frame(self, reason: str) -> bool:
        low = reason.lower()
        if any(k in low for k in ("concurrent_login", "account_conflict", "并行存取", "另一台设备登录", "其他设备登录")):
            return self._probe_live_account_conflict()
        if any(k in low for k in (
                "daily_recovery_unverified",
                "race uncertain",
                "critical_popup",
                "not verified loot hub",
                "not car list",
                "无法安全返回每日赛事",
                "无法确认每日赛事入口",
                "未进入每日赛事列表",
                "未确认抵达结算页",
                "garage lost",
                "赛季入口未确认",
                "比赛结果未确认",
                "未在每日赛事中找到开放的条件奖励活动",
            )
        ):
            return self._probe_live_account_conflict()
        return False

    def _run_screen_probe(self, started: float) -> AndroidTaskResult:
        from .screen_probe import run_screen_probe
        return run_screen_probe(self, started, AndroidTaskResult, identify_screen)

    def _run_latency_probe(self, opts: dict[str, Any], started: float) -> AndroidTaskResult:
        """Zero-touch, zero-spend Phase-2 frame-capture & HUD latency benchmark + calibration save."""
        from .td_hud_reader import TDHudReader, is_race_hud_alive, resolve_progress_template_path

        sample_count = max(3, min(30, int(opts.get("samples", 12))))
        self._emit_log(
            f"[延迟校准] 开始采样 {sample_count} 帧（触控通道：{self._input_backend_name}，"
            f"多指={'就绪' if self.port.supports_multitouch else '未就绪'}）..."
        )
        tpl_path = None
        try:
            tpl_path = resolve_progress_template_path(self.storage.bundle_root)
        except FileNotFoundError:
            tpl_path = None
        hud_reader = TDHudReader(tpl_path, detect_icons=True) if tpl_path is not None else TDHudReader()
        cap_ms_list: list[float] = []
        hud_ms_list: list[float] = []
        last_canvas: np.ndarray | None = None
        hud_alive_hits = 0

        for idx in range(sample_count):
            if self.port.stopping():
                raise RuntimeError("stopped")
            t0 = time.monotonic()
            canvas = self.port.capture()
            t1 = time.monotonic()
            alive = bool(is_race_hud_alive(canvas))
            hud_reader.read_frame(canvas, t1 - started)
            t2 = time.monotonic()
            if alive:
                hud_alive_hits += 1
            cap_ms_list.append((t1 - t0) * 1000.0)
            hud_ms_list.append((t2 - t1) * 1000.0)
            last_canvas = canvas

        assert last_canvas is not None
        layout = self.port.layout_of()
        raw_w, raw_h = (layout.raw_width, layout.raw_height)
        if self._display_size_fn is not None:
            try:
                dw, dh = self._display_size_fn()
                if dw > 0 and dh > 0:
                    raw_w, raw_h = int(dw), int(dh)
            except Exception:
                pass

        t_ocr = time.monotonic()
        rows = self.port.ocr(last_canvas, (0, 0, int(last_canvas.shape[1]), int(last_canvas.shape[0])))
        ocr_ms = round((time.monotonic() - t_ocr) * 1000.0, 1)

        cap_arr = np.asarray(cap_ms_list, dtype=np.float64)
        hud_arr = np.asarray(hud_ms_list, dtype=np.float64)
        tot_arr = cap_arr + hud_arr
        cap_p50 = round(float(np.percentile(cap_arr, 50)), 1)
        cap_p95 = round(float(np.percentile(cap_arr, 95)), 1)
        hud_p50 = round(float(np.percentile(hud_arr, 50)), 1)
        hud_p95 = round(float(np.percentile(hud_arr, 95)), 1)
        tot_p50 = round(float(np.percentile(tot_arr, 50)), 1)
        loop_hz = round(1000.0 / max(1.0, tot_p50), 1)
        # Lead-time estimate: ~half frame period + HUD parse + ~25ms injection pipeline
        recommended_lead_ms = int(max(40, min(220, round(tot_p50 * 0.65 + 25.0))))
        phase2_ready = bool(self.port.supports_multitouch and loop_hz >= 10.0)

        profile = {
            "calibrated_at": datetime.now().isoformat(timespec="seconds"),
            "input_backend": self._input_backend_name,
            "supports_multitouch": self.port.supports_multitouch,
            "raw_size": [raw_w, raw_h],
            "canvas_size": [layout.canvas_width, layout.canvas_height],
            "samples": sample_count,
            "capture_p50_ms": cap_p50,
            "capture_p95_ms": cap_p95,
            "hud_p50_ms": hud_p50,
            "hud_p95_ms": hud_p95,
            "loop_p50_ms": tot_p50,
            "loop_hz": loop_hz,
            "ocr_ms": ocr_ms,
            "ocr_word_count": len(rows),
            "hud_alive_hits": hud_alive_hits,
            "recommended_lead_ms": recommended_lead_ms,
            "phase2_ready": phase2_ready,
        }
        cal_path = self.storage.data_root / LATENCY_CALIBRATION_REL
        cal_path.parent.mkdir(parents=True, exist_ok=True)
        cal_path.write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        mt_label = "Shizuku 多指就绪" if self.port.supports_multitouch else "仅无障碍单指"
        summary = (
            f"{mt_label} · 截屏 p50 {cap_p50}ms (p95 {cap_p95}ms) · HUD {hud_p50}ms · "
            f"局内约 {loop_hz}Hz · 建议提前量 {recommended_lead_ms}ms · OCR {ocr_ms}ms"
        )
        self._emit_log(f"[延迟校准] {summary}")
        return AndroidTaskResult(
            ok=True,
            task_id="latency_probe",
            status="completed",
            summary=summary,
            elapsed_s=time.monotonic() - started,
            report=profile,
        )

    def _run_engine_preview(self, opts: dict[str, Any], started: float) -> AndroidTaskResult:
        """Explicit bypass rehearsal for the new engine on Android (hard-locked ``preview=True``)."""
        from .engine.host import run_campaign

        if opts.get("preview") is False or opts.get("live") is True:
            raise ValueError("engine_preview 仅允许零发车预演模式")
        if opts.get("resolve_start") is not None:
            raise ValueError("engine_preview 不允许解锁发车账本")
        allowed_keys = {
            "classic",
            "daily",
            "series",
            "hours",
            "preview",
            "conflict",
            "account_conflict_policy",
            "retry_refused",
            "protect_rating",
        }
        unknown = set(opts) - allowed_keys
        if unknown:
            raise ValueError(f"engine_preview 存在未知参数: {sorted(unknown)}")

        hours = opts.get("hours", 0.25)
        conflict = str(opts.get("conflict") or opts.get("account_conflict_policy") or "30m")
        engine_opts: dict[str, Any] = {
            "hours": hours,
            "preview": True,
            "conflict": conflict,
            "retry_refused": bool(opts.get("retry_refused", True)),
            "protect_rating": bool(opts.get("protect_rating", True)),
        }
        has_jobs = any(opts.get(k) is not None for k in ("classic", "daily", "series"))
        if has_jobs:
            if opts.get("classic") is not None:
                engine_opts["classic"] = dict(opts["classic"])
            if opts.get("daily") is not None:
                engine_opts["daily"] = tuple(opts["daily"])
            if opts.get("series") is not None:
                raw_series = opts["series"]
                if isinstance(raw_series, Mapping):
                    engine_opts["series"] = {str(k): dict(v or {}) for k, v in raw_series.items()}
                else:
                    engine_opts["series"] = {str(k): {} for k in raw_series}
        else:
            engine_opts["series"] = {"trial": {}}
            engine_opts["daily"] = ("loot",)

        self._emit_log("[引擎预演] 开始端侧零发车预演")
        with _engine_progress(self, 1, True):
            report = run_campaign(self.context, self.storage.bundle_root, engine_opts)
        rounds = dict(report.rounds)
        if any(v > 0 for v in rounds.values()):
            raise RuntimeError("引擎预演出现异常发车计数")
        engine_dir = self.storage.data_root / "debug" / "engine"
        payload = {
            "preview": True,
            "engine_status": report.status,
            "engine_reason": report.reason,
            "rounds": rounds,
            "board": dict(report.board),
            "starts_ledger_exists": False,  # The preview owns a fileless ledger.
            "journal_path": str(engine_dir / "journal.jsonl"),
        }
        if report.status == "stopped":
            summary = f"引擎预演已停止（{report.reason}）"
            self._emit_log(f"[引擎预演] {summary}")
            return AndroidTaskResult(
                ok=True,
                task_id="engine_preview",
                status="stopped",
                summary=summary,
                stop_reason="stopped",
                elapsed_s=time.monotonic() - started,
                report=payload,
            )
        if report.status == "halted":
            summary = f"引擎预演保护停机：{report.reason}"
            self._emit_log(f"[引擎预演] {summary}")
            return AndroidTaskResult(
                ok=False,
                task_id="engine_preview",
                status="safety_stopped",
                summary=summary,
                stop_reason=report.reason,
                elapsed_s=time.monotonic() - started,
                report=payload,
            )
        summary = f"引擎预演完成（{report.status}: {report.reason}，0 次发车）"
        self._emit_log(f"[引擎预演] {summary}")
        return AndroidTaskResult(
            ok=True,
            task_id="engine_preview",
            status="completed",
            summary=summary,
            elapsed_s=time.monotonic() - started,
            report=payload,
        )

    def _run_gauntlet(self, opts: dict[str, Any], started: float) -> AndroidTaskResult:
        from .android_gauntlet import run_android_gauntlet

        return run_android_gauntlet(self, opts, started)

    def _resume_classic_pack(self, opts: dict[str, Any], started: float) -> AndroidTaskResult:
        from .pack_recovery import find_latest_pending_classic_pack, recover_original_classic_pack

        if self._stop_fn():
            raise RuntimeError("stop")
        if self._probe_live_account_conflict():
            raise AccountConflictInterruption("concurrent_login_detected")
        mp_session = opts.get("session")
        cycle_session = opts.get("cycle_session")
        if not mp_session:
            pending = find_latest_pending_classic_pack(self.storage.data_root)
            if pending is None:
                raise RuntimeError("没有待续收的原局多人卡包记录")
            mp_session = pending.mp_session
        self._emit_log(f"[多人游戏] 多人上 · 仅续原局卡包结算（{mp_session}），不发车")
        proof = recover_original_classic_pack(
            self.context,
            self.storage.bundle_root,
            self.storage.data_root,
            str(mp_session),
            cycle_session=str(cycle_session) if cycle_session else None,
        )
        coins = int(proof["coins_earned"])
        delta = proof.get("rating_delta")
        guard = proof.get("rating_guard_reason")
        summary = f"多人上 · 仅续原局卡包 1 局 · 金币 +{coins} · 未再次发车"
        if type(delta) is int:
            summary += f" · 评级 {delta:+d}"
        if guard:
            summary += f" · {guard}"
        self._emit_log("[多人游戏] " + summary)
        return AndroidTaskResult(
            True,
            "multiplayer",
            "completed",
            summary,
            elapsed_s=time.monotonic() - started,
            report=proof,
        )

    def _run_multiplayer(self, opts: dict[str, Any], started: float) -> AndroidTaskResult:
        from .engine.bridge import gray_engine_enabled, run_android_bridged_task
        from .mp_event_pool import Event

        tid = "multiplayer"
        mode, event = opts.get("mode", "preview"), opts.get("event", "classic")
        options = {"classic": ("多人上", "classic"), "trial": ("多人中", Event.TRIAL),
                   "weekend": ("多人右", Event.WEEKEND)}
        if opts.get("refill"):
            raise ValueError("多人游戏仅允许使用现有免费燃油")
        if (mode == "settle" and event == "classic" and type(opts.get("rounds")) is int
                and opts["rounds"] == 0):
            return self._resume_classic_pack(opts, started)
        from .race_limits import android_round_limit

        limit = android_round_limit(opts)
        if not isinstance(event, str) or event not in options:
            raise ValueError("请选择支持的多人赛事")
        if (getattr(self.context, "basic_cycle", None) is not None
                or opts.get("full_milestone_trial") is True) and limit != 1:
            raise ValueError("轮转与满分核验每次只处理一局")
        live = mode == "race"
        if live and not self._can_live_drive(opts):
            return AndroidTaskResult(False, tid, "shizuku_required", "请先开启无障碍服务或授权 Shizuku",
                                     "shizuku_required", time.monotonic() - started)
        if self._stop_fn():
            raise RuntimeError("stop")
        if self._probe_live_account_conflict():
            raise AccountConflictInterruption("concurrent_login_detected")
        label, _ = options[event]
        cycle = getattr(self.context, "basic_cycle", None)
        pilot = None
        if cycle is not None and (cycle.score_preview or cycle.protected):
            if self.desktop:
                raise ValueError("桌面端禁用满分测试")
            if (cycle.pending != event or live != cycle.protected or cycle.expired()
                    or cycle.protected and (not cycle.duration or event in cycle.blocked)):
                raise ValueError("满分验证不属于当前轮转项目")
            pilot = _FullScorePreview(event)
            self._emit_log(f"[{label}] " + ("两小时逐局评级保护" if live else "满分预演 · 不发车"))
        elif opts.get("full_milestone_trial") is True:
            if live:
                raise ValueError("满分核验只允许预演")
            pilot = _FullScorePreview(event)
            self._emit_log(f"[{label}] 满分预演 · 不发车")
        if not gray_engine_enabled(self.storage.data_root, params=opts, mode="multiplayer"):
            return AndroidTaskResult(False, tid, "safety_stopped",
                                     f"{label} · 状态机引擎已被显式关闭，旧版多人循环已下线",
                                     "engine_disabled", time.monotonic() - started)
        self.context.mp_single_trial = pilot
        try:
            with _engine_progress(self, limit, not live):
                res = run_android_bridged_task(self, tid, opts, started, AndroidTaskResult)
        finally:
            self.context.mp_single_trial = None
        if cycle is not None:
            from .android_host_ext import cycle_rating_result
            res = cycle_rating_result(res)
        if res.status == "safety_stopped" and self._probe_live_account_conflict():
            raise AccountConflictInterruption("concurrent_login_detected")
        return res

    def _resume_daily_reward(self, started, event):
        from dataclasses import asdict
        from types import SimpleNamespace
        from .daily_events import DailyEvents, pending_hunt_reward, pending_cup_reward, verify_receipt

        if self._stop_fn():
            raise RuntimeError("stop")
        root = self.storage.debug_dir
        source = max((root / "daily_events").glob("android-*"), default=None)
        if not source or not source.is_dir():
            raise RuntimeError("没有待续结算的每日赛事记录")
        began = datetime.strptime(source.name, "android-%Y%m%d-%H%M%S-%f")
        now = datetime.now()
        if not 0 <= (now-began).total_seconds() <= 1800:
            raise RuntimeError("原局记录已过期")
        original = [json.loads(line) for line in (source / "events.jsonl").read_text("utf8").splitlines()]
        cup = event != "hunt"
        before, timer = (pending_cup_reward(original, source.name, event) if cup
                         else pending_hunt_reward(original, source.name))
        reports = sorted((root / "android_runs").glob("*.json"))
        reports = [p for p in reports if p.name[:22] >= source.name[8:]]
        if not reports or any(not p.name.endswith("_daily_events.json") for p in reports):
            raise RuntimeError("原局后存在其他任务，未续结算")
        runs = [json.loads(p.read_text("utf8")) for p in reports]
        reported = datetime.strptime(reports[0].name[:22], "%Y%m%d-%H%M%S-%f")
        elapsed = runs[0].get("elapsed_s")
        if (runs[0].get("stop_reason") != next(r["reason"] for r in original if r["event"] == "stopped")
                or not began <= reported <= now or reports[-1].name[:22] > now.strftime("%Y%m%d-%H%M%S-%f")
                or type(elapsed) not in (int, float) or not original[-1]["elapsed"] - 1 <= elapsed <= 1800
                or (reported-began).total_seconds() + 1 < original[-1]["elapsed"]
                or any(r.get("status") != "safety_stopped" or r.get("task_id") != "daily_events"
                       or r.get("ok") is not False for r in runs)):
            raise RuntimeError("原局停机凭据不符")
        continued = _checked_hunt_marker(root, source.name, reports[0].name[:22], now, cup=cup)
        finished = continued.with_suffix(".settled")
        if self._probe_live_account_conflict():
            raise AccountConflictInterruption("concurrent_login_detected")
        log = root / "daily_events_recovery" / datetime.now().strftime("android-%Y%m%d-%H%M%S-%f")
        log.mkdir(parents=True)
        args = SimpleNamespace(event=event, mode="preview", rounds=0, refill=False)
        session = DailyEvents(self.context, self.storage.data_root, log, args)
        self._emit_log("[每日赛事] 仅续原局结算，不发车")
        try:
            if any(session.refill.pending()):
                raise RuntimeError("存在待核对的补票记录，未继续")
            start = next(r for r in original if r["event"] == "authorized_start")
            if cup:
                card = session.saved_cup_prize(source, original, timer)
                if not card:
                    raise RuntimeError("原局卡片无法核验")
                after = session.resume_daily_reward(before, source.name, continued, prize_card=card)
            else:
                after = session.resume_hunt_reward(before, source.name, continued)
            ready = SimpleNamespace(car=start["car"], tickets=start["tickets"])
            won, tokens = verify_receipt(before, after, ready)
            coins = after.balance[1]-before.balance[1]
            if coins <= 0 or self.context.event_start_attempted:
                raise RuntimeError("原局金币或发车状态不符")
            receipt = dict(round=1, title=before.title, car=ready.car, time=timer, tokens=tokens,
                           cup_win=won if cup else None,
                           tickets_used=before.price, tickets_left=after.tickets, coins=coins,
                           balance=after.balance, resumed_from=source.name)
            row = dict(event="race_receipt", **receipt)
            checked = _ticket_settlement([*original, row], race=True, attempted=True)
            with finished.open("x", encoding="utf8") as handle:
                handle.write(log.name)
            session.record("race_receipt", **receipt)
        except Exception as exc:
            session.record("stopped", reason=str(exc), frame=session.n)
            if session.n and not self._stop_fn():
                session.save()
            raise
        report = dict(mode="settle", event=event, session=source.name, resumed_from=source.name,
                      recovery_session=log.name, first_hub=asdict(before), last_hub=asdict(after),
                      receipts=[row], settlement=checked)
        summary = f"仅续结算 1 局 · 金币 +{coins} · 原局用 {before.price} 票 · 未再次发车"
        return AndroidTaskResult(True, "daily_events", "completed", summary,
                                 elapsed_s=time.monotonic()-started, report=report)

    def _run_ticket_event(self, tid: str, opts: dict[str, Any], started: float) -> AndroidTaskResult:
        from .event_refill import pending_event_refill, ticket_refill_for
        from .engine.bridge import gray_engine_enabled, run_android_bridged_task
        from .race_limits import android_round_limit

        season = tid == "season_events"
        mode = opts.get("mode", "preview")
        daily_default = "credits" if opts.get("daily_event") == "credits" else "D"
        event = opts.get("event", "special" if season else daily_default)
        if opts.get("refill"):
            raise ValueError("赛事仅允许使用现有免费票油")
        if not season and (mode == "claim" or event == "rank_rewards"):
            from .engine.rank_claim_task import run_rank_claim

            return run_rank_claim(self, opts, started, AndroidTaskResult)
        if "ticket_refill" in opts:
            ticket_refill_for(opts, tid, event, self.storage.data_root)
        if (not season and event in ("hunt", *"DCBAS") and mode == "settle"
                and type(opts.get("rounds")) is int and opts["rounds"] == 0):
            if event == "hunt" and not self.desktop and getattr(self.context, "basic_cycle", None) is None:
                from .engine.hunt_return import resume_finished_hunt

                if recovered := resume_finished_hunt(self, started, AndroidTaskResult):
                    return recovered
            return self._resume_daily_reward(started, event)
        limit = android_round_limit(opts)
        choices = ("special", "rampage") if season else (*"DCBAS", "cups_all", "cups", "hunt", "hunt_rank", "condition", "credits")
        if not isinstance(event, str) or event not in choices:
            raise ValueError("请选择支持的赛事")
        if event == "hunt_rank" and limit != 1:
            limit = 1
            opts = {**opts, "rounds": 1}
            if "run_limit" in opts:
                opts["run_limit"] = "one"
            opts.pop("custom_rounds", None)
        if mode == "race" and not self._can_live_drive(opts):
            return AndroidTaskResult(False, tid, "shizuku_required", "请先开启无障碍服务或授权 Shizuku",
                                     "shizuku_required", time.monotonic() - started)
        if self._stop_fn():
            raise RuntimeError("stop")
        if self._probe_live_account_conflict():
            raise AccountConflictInterruption("concurrent_login_detected")
        if pending_event_refill(self.storage.data_root):
            raise RuntimeError("存在待核对的补票记录，未继续")
        if season:
            from .android_season import run_android_season
            return run_android_season(self, opts, started, AndroidTaskResult, _ticket_settlement)
        if not gray_engine_enabled(self.storage.data_root, params=opts, mode="daily_events"):
            return AndroidTaskResult(False, tid, "safety_stopped", "每日赛事已关闭，请检查任务设置",
                                     "engine_disabled", time.monotonic() - started)
        if event == "credits":
            from .daily_credits import run_android_daily_credits
            log = self.storage.debug_dir / tid / datetime.now().strftime("android-%Y%m%d-%H%M%S-%f")
            options = dict(opts, event=event, mode=mode, rounds=limit if mode == "race" else 0)
            ok, summary = run_android_daily_credits(self.context, self.storage.bundle_root, log, options=options)
            report = json.loads(path.read_bytes()) if (path := log / "report.json").is_file() else {}
            return AndroidTaskResult(ok, tid, report.get("status", "completed") if ok else "safety_stopped",
                                     summary, None if ok else summary, time.monotonic() - started, report)
        with _engine_progress(self, limit, mode != "race"):
            return run_android_bridged_task(self, tid, opts, started, AndroidTaskResult)

    def _run_daily_loot(self, opts: dict[str, Any], started: float) -> AndroidTaskResult:
        """Phase-2 pilot: 0-ticket daily car loot (``inspect`` / ``select`` dry-run / ``race``)."""
        from types import SimpleNamespace
        from . import daily_loot

        mode = str(opts.get("mode", "select")).strip().lower()
        if mode not in ("inspect", "select", "race"):
            mode = "select"
        if opts.get("refill"):
            raise ValueError("战利品仅允许使用现有免费燃油")
        custom = opts.get("custom_rounds") if mode == "race" else None
        rounds = opts.get("rounds", 1) if custom is None else custom
        if type(rounds) is not int or not (custom is None and rounds == -1 or 1 <= rounds <= 999):
            raise ValueError("战利品局数无效")
        if mode == "select":
            # A saved continuous race limit must not turn a preview into range(-1).
            rounds = 1
        if mode == "race" and not self._can_live_drive(opts):
            summary = "请先开启无障碍服务或授权 Shizuku 后再启动实车"
            self._emit_log(f"[车辆战利品] {summary}")
            return AndroidTaskResult(
                ok=False,
                task_id="daily_loot",
                status="shizuku_required",
                summary=summary,
                stop_reason="shizuku_required",
                elapsed_s=time.monotonic() - started,
                report={"mode": mode, "input_backend": self._input_backend_name, "supports_multitouch": False},
            )

        required_assets = ["data/generated/vehicle_catalog.json"]
        if mode == "race":
            required_assets.extend(["data/generated/td_progress_digits.npz", "data/generated/all_261_strategies_v2.json"])
        missing = [rel for rel in required_assets if not (self.storage.bundle_root / rel).is_file()]
        if not (
            (self.storage.bundle_root / "data/sources/cn_max_rank_catalog.csv").is_file()
            or (self.storage.bundle_root / "data/sources/国服_a9mmgj_top.csv").is_file()
        ):
            missing.append("data/sources/cn_max_rank_catalog.csv")
        if missing:
            summary = f"缺少第二阶段赛道/数据资源：{missing[0]}"
            self._emit_log(f"[车辆战利品] {summary}")
            return AndroidTaskResult(
                ok=False,
                task_id="daily_loot",
                status="missing_phase2_assets",
                summary=summary,
                stop_reason="missing_phase2_assets",
                elapsed_s=time.monotonic() - started,
                report={"mode": mode, "missing_assets": missing},
            )
        from .engine.bridge import ANDROID_UI_OPTIONS, gray_engine_enabled, run_android_bridged_task
        if (mode in ("select", "race")
                and gray_engine_enabled(self.storage.data_root, params=opts, mode="daily_loot")):
            with _engine_progress(self, rounds, mode != "race"):
                return run_android_bridged_task(self, "daily_loot", {**opts, "rounds": rounds}, started, AndroidTaskResult)

        cal_profile: dict[str, Any] | None = None
        cal_path = self.storage.data_root / LATENCY_CALIBRATION_REL
        if cal_path.is_file():
            try:
                cal_profile = json.loads(cal_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cal_profile = None

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        prefix = "desktop" if self.desktop else "android"
        run_log_dir = self.storage.debug_dir / "daily_loot" / f"{prefix}-{stamp}"
        run_log_dir.mkdir(parents=True, exist_ok=True)
        if mode == "race":
            if self._loot_progress is None:
                self._loot_progress = daily_loot.LootRunProgress(
                    rounds, started=started, on_settled=self._loot_progress_fn)
            self._loot_progress.sessions.append(run_log_dir.name)
            rounds = self._loot_progress.remaining
        race_label = "0票连续实车" if rounds == -1 else f"0票实车 {rounds} 局"
        mode_zh = {"inspect": "只读观察", "select": "选车预演（不发车）", "race": race_label}[mode]
        cal_note = (
            f"，已加载延迟校准 {cal_profile.get('loop_hz')}Hz"
            if isinstance(cal_profile, dict) and cal_profile.get("loop_hz")
            else ""
        )
        self._emit_log(f"[车辆战利品] 开始执行：{mode_zh}（触控={self._input_backend_name}{cal_note}）")

        minutes = opts.get("budget_minutes", 0)
        if type(minutes) is not int or minutes not in (0, 15, 30, 60, 120):
            raise ValueError("发车时限无效")
        args = SimpleNamespace(
            mode=mode,
            rounds=rounds,
            run_progress=self._loot_progress,
            start_deadline=started + minutes * 60 if minutes and mode == "race" else None,
            skip_cooldown=opts.get("skip_cooldown") is True,
            track=str(opts.get("track", "自动识别") or "自动识别"),
            cars=opts.get("cars"),
            car_slot=opts.get("car_slot"),
            car_order=opts.get("car_order"),
            auto_navigate=bool(opts.get("auto_navigate", True)),
            evidence=bool(opts.get("evidence", False)),
            require_milestones=False,
            restart_missing=False,
            target_package=opts.get("target_package") or opts.get("selected_package"),
            **{key: opts[key] for key in ANDROID_UI_OPTIONS if key in opts},
        )
        cycle = getattr(self.context, "basic_cycle", None)
        if cycle is not None and mode == "race" and cycle.duration:
            deadline = time.monotonic() + cycle.remaining()
            args.start_deadline = min(args.start_deadline or deadline, deadline)
        try:
            completed = bool(daily_loot.run(self.context, self.storage.data_root, run_log_dir, args))
        finally:
            self._task_guard = getattr(args, "guard_detail", None)
        if mode == "select" and completed and not getattr(args, "loot_selection", None):
            raise RuntimeError("战利品预演缺少选车复核回执，未发车")
        summary = (
            f"车辆战利品 · {mode_zh}完成"
            if completed
            else f"车辆战利品 · {mode_zh}已提前结束"
        )
        limit = getattr(args, "limit_reason", None)
        settled = self._loot_progress.settled if self._loot_progress else 0
        if self._loot_progress is not None:
            if self._loot_progress.in_flight:
                raise RuntimeError("未确认返回战利品单项页，未重复发车")
            summary = f"车辆战利品 · 已结算 {settled} 局，获得 {self._loot_progress.earned} 金币"
            if not completed:
                summary += "，本轮提前结束"
        if limit:
            summary = f"{limit}，已结算 {settled} 局"
        if self._loot_progress is not None and completed and settled:
            summary = "0票实车完成 · " + summary.removeprefix("车辆战利品 · ")
        self._emit_log(f"[车辆战利品] {summary}")
        return AndroidTaskResult(
            ok=completed,
            task_id="daily_loot",
            status="skipped" if completed and mode == "race" and not settled else "completed" if completed else "partial",
            summary=summary,
            elapsed_s=time.monotonic() - started,
            report={
                "mode": mode,
                "rounds_requested": rounds,
                "rounds_settled": settled,
                "loot_selection": getattr(args, "loot_selection", None),
                "budget_minutes": minutes,
                "limit_reason": limit,
                "input_backend": self._input_backend_name,
                "supports_multitouch": self.port.supports_multitouch,
                "calibration_loaded": cal_profile is not None,
                "log_dir": str(run_log_dir),
            },
        )

    def _run_free_rewards(self, opts: dict[str, Any], started: float) -> AndroidTaskResult:
        mode = str(opts.get("mode", "claim")).strip().lower()
        if mode not in ("claim", "inspect"):
            mode = "inspect"
        raw_targets = opts.get("targets")
        if raw_targets:
            targets = tuple(str(t).strip().lower() for t in raw_targets if str(t).strip())
        else:
            tlist = list(DEFAULT_ANDROID_FREE_REWARDS_TARGETS)
            if bool(opts.get("include_club", False)):
                tlist.append("club")
            if bool(opts.get("include_pass", False)):
                tlist.append("pass")
            targets = tuple(tlist)
        held = [lbl for key, lbl in (("club", "俱乐部"), ("pass", "通行证")) if key not in targets]
        hold_note = f"（已保留{'/'.join(held)}）" if held else ""
        self._emit_log(
            f"[免费福利] 开始执行（模式：{'一键领取' if mode == 'claim' else '只读巡检'}，范围：{'/'.join(targets)}{hold_note}）"
        )
        explorer = NavExplorer(self.port, self.storage.data_root, storage=self.storage,
                               log_fn=self._emit_log, max_total_edges=45)
        session = FreeRewardsSession(explorer, mode=mode, targets=targets,
                                     save_pack_snapshots=opts.get("save_pack_snapshots", True) is True)
        from .engine.host import Host
        from .engine.nav.navigator import reset_portal
        host = Host(self.context, self.storage.bundle_root)
        if reset_portal(host):
            rep = session.run_verified(max_hops=4)
        else:
            rep = session.report
            rep.status = "nav_stalled"
        rep_status = rep.status
        stalled = rep_status in ("nav_stalled", "step_limit_stopped")
        if mode == "inspect":
            summary = f"只读巡检完成，未执行领取{hold_note}" if rep_status == "completed" else "未确认返回主页，已停止巡检"
        else:
            parts = [f"商店 {len(rep.shop_free_claimed)}", f"目标 {len(rep.daily_goals_claimed)}"]
            if "club" in targets:
                parts.append(f"俱乐部 {rep.club_milestones_claimed}")
            if "pass" in targets:
                parts.append(f"通行证 {int(rep.legend_pass_claimed)}")
            counts = " · ".join(parts) + hold_note
            summary = f"导航受阻已安全终止（{counts}）" if stalled else counts
        report = rep.to_dict()
        if stalled and not self._stop_fn():
            from .engine.evidence import Observation, Risk, assess_risk
            from .engine.menu_evidence import positive_spend_modal
            from .engine.portal_pages import _shop_surface
            from .currency_guard import is_forbidden_purchase_visual
            from .screen_evidence import merged
            from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION
            frame, rows, current = explorer.observe()
            obs = Observation(0, 0., frame, tuple(rows))
            explained = (_shop_surface(obs) or ()) if current.node_id == "shop.packs" else ()
            remaining = merged(r for r in obs.rows if not any(r is e for e in explained))
            if (host.ledger.in_flight or is_forbidden_purchase_visual(frame) or positive_spend_modal(obs)
                    or assess_risk(obs.rows, frame, explained=explained).level >= Risk.OFFER
                    or CRITICAL.search(obs.text) or PRICE_OR_CONFIRMATION.search(remaining)):
                rep_status, summary = "safety_stopped", "存在待核对的发车、消费或确认提示，已安全停止"
            elif (current.node_id not in ("unknown", "shop.pack_detail") and current.modal_close_x is None
                  and not current.node_id.startswith(("modal.", "reward.", "race."))
                  and not session.handoff_blocked and not self._stop_fn()):
                rep_status, summary = "completed", "部分分类导航受阻，已安全跳过，下一任务将重新定位"
            report.update(navigation_status=rep.status, status=rep_status, summary=summary)
        self._emit_log("[免费福利] " + ("完成 · " if rep_status == "completed" else "停止 · ") + summary)
        return AndroidTaskResult(
            ok=rep_status == "completed",
            task_id="free_rewards",
            status=rep_status,
            summary=summary,
            elapsed_s=time.monotonic() - started,
            report=report,
        )

    def _run_treasure_hunt(self, opts: dict[str, Any], started: float) -> AndroidTaskResult:
        mode = str(opts.get("mode", "run")).strip().lower()
        if mode not in ("run", "inspect"):
            mode = "inspect"
        daily_target = max(1, min(3, int(opts.get("daily_toss_target", 3))))
        claim_shop_free = bool(opts.get("claim_shop_free", True))
        self._emit_log(f"[狂飙寻宝] 开始执行（模式：{'每日投三币' if mode == 'run' else '只读巡检'}）")
        explorer = NavExplorer(self.port, self.storage.data_root, storage=self.storage, log_fn=self._emit_log)
        session = TreasureHuntSession(
            explorer,
            mode=mode,
            daily_toss_target=daily_target,
            claim_shop_free=claim_shop_free,
        )
        rep = session.run()
        if mode == "inspect":
            summary = "只读巡检完成，未投币"
        elif rep.status == "insufficient_random_coins":
            summary = f"寻宝随机币不足，已安全停止（本次投币 {rep.tosses_performed} 次）"
        elif rep.status == "event_inactive":
            summary = "当期未开放狂飙寻宝"
        else:
            prog = (
                f"{rep.final_toss_progress[0]}/{rep.final_toss_progress[1]}"
                if rep.final_toss_progress
                else f"{rep.tosses_performed}/{daily_target}"
            )
            summary = f"今日投币 {prog} · 本次投币 {rep.tosses_performed} 次 · 领奖 {len(rep.missions_claimed)} 项"
        safe = rep.status in SAFE_TREASURE_STATUSES
        if not safe:
            summary = treasure_stop_reason(rep.status)
        self._emit_log("[狂飙寻宝] " + ("完成 · " if safe else "停止 · ") + summary)
        return AndroidTaskResult(
            ok=safe,
            task_id="treasure_hunt",
            status=rep.status,
            summary=summary,
            elapsed_s=time.monotonic() - started,
            report=rep.to_dict(),
        )

    def _run_webhook_test(
        self,
        opts: dict[str, Any],
        started: float,
        *,
        opener_fn: Callable[..., Any] | None = None,
    ) -> AndroidTaskResult:
        if "local_simulation" in opts:
            if opts["local_simulation"] is not True:
                raise ValueError("本地模拟参数无效，未发送")
            from .webhook_notifier import simulate_wechat_delivery
            checks = simulate_wechat_delivery()
            passed = sum(sum(cases.values()) for cases in checks.values())
            ok = passed == 8
            summary = f"微信本地模拟 · 企业微信与 Server酱 {passed}/8 项通过，未联网发送"
            self._emit_log("[推送测试] " + summary)
            return AndroidTaskResult(ok, "webhook_test", "simulated" if ok else "simulation_failed", summary,
                                     elapsed_s=time.monotonic() - started,
                                     report=dict(sent=False, local_simulation=True, checks=checks))
        dry_run = bool(opts.get("dry_run", False))
        cfg = WebhookConfig.load(self.storage.data_root)
        provider = detect_provider(cfg.url, cfg.provider) if cfg.url else cfg.provider
        digest = format_hangup_digest(self.storage.data_root, headline="MA9 安卓端推送连通性测试")
        if dry_run:
            summary = f"推送预检完成（渠道：{provider}，已配置地址：{'是' if cfg.url else '否'}）"
            self._emit_log(f"[推送测试] {summary}")
            return AndroidTaskResult(
                ok=True,
                task_id="webhook_test",
                status="dry_run_ok",
                summary=summary,
                elapsed_s=time.monotonic() - started,
                report={"enabled": cfg.enabled, "provider": provider, "has_url": bool(cfg.url), "digest": digest},
            )
        if not cfg.url:
            summary = "尚未配置推送 Webhook 地址，请先在设置页填写并保存"
            self._emit_log(f"[推送测试] {summary}")
            return AndroidTaskResult(
                ok=False,
                task_id="webhook_test",
                status="missing_url",
                summary=summary,
                stop_reason="missing_url",
                elapsed_s=time.monotonic() - started,
                report={"enabled": cfg.enabled, "provider": provider, "has_url": False},
            )
        ok, reason = send_hangup_notification(
            self.storage.data_root,
            "MA9 安卓端推送测试",
            digest,
            event_kind="test",
            config=cfg,
            force=True,
            opener_fn=opener_fn,
        )
        summary = f"推送发送成功（渠道：{provider}，状态：{reason}）" if ok else f"推送发送失败（{reason}）"
        self._emit_log(f"[推送测试] {summary}")
        return AndroidTaskResult(
            ok=ok,
            task_id="webhook_test",
            status="sent" if ok else "send_failed",
            summary=summary,
            stop_reason=None if ok else reason,
            elapsed_s=time.monotonic() - started,
            report={"sent": ok, "reason": reason, "provider": provider},
        )


def get_webhook_config_json(data_root: str | Path) -> str:
    """Read current webhook config from Android writable sandbox as JSON for Kotlin UI."""
    from .android_host_ext import get_webhook_config_json as _impl
    return _impl(data_root)


def save_webhook_config_json(data_root: str | Path, payload_json: str) -> str:
    """Validate and persist webhook config strictly inside ``data_root/config/webhook.json``."""
    from .android_host_ext import save_webhook_config_json as _impl
    return _impl(data_root, payload_json)


def notify_safety_stop_json(data_root: str | Path, reason: str, task_label: str = "") -> str:
    """Send a best-effort safety-stop / low-battery webhook alert when webhook push is enabled."""
    from .android_host_ext import notify_safety_stop_json as _impl
    return _impl(data_root, reason, task_label)


def _bridge_ocr(bridge, image, roi, *, only_rec=False, model=""):
    """Transfer only requested pixels. Restore canvas coordinates exactly once."""
    if model not in ("", "english_v4"):
        raise ValueError("未登记的 OCR 模型")
    if image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint8:
        raise ValueError("OCR 需要 BGR 图像")
    h, w = image.shape[:2]
    x, y, rw, rh = map(int, roi)
    if x < 0 or y < 0 or min(rw, rh) < 1 or x+rw > w or y+rh > h:
        raise ValueError("OCR 范围越界")
    if hasattr(bridge, "ocrCropBgr"):
        crop = image[y:y+rh, x:x+rw]
        raw = np.ascontiguousarray(crop, dtype=np.uint8).tobytes()
        result = bridge.ocrCropBgr(raw, w, h, x, y, rw, rh, only_rec, model)
        rows = decode_ocr_json(str(result), strict=True)
        for row in rows:
            bx, by, bw, bh = row["box"]
            if min(bx, by) < 0 or bx+bw > rw or by+bh > rh:
                raise ValueError("OCR 框超出裁剪范围")
            row["box"] = [x+bx, y+by, bw, bh]
        return rows
    # Older diagnostic bridges take the complete canvas with absolute offsets.
    if only_rec or model:
        raise RuntimeError("当前桥接不支持单行直读或指定模型")
    raw = np.ascontiguousarray(image, dtype=np.uint8).tobytes()
    return decode_ocr_json(str(bridge.ocrBgr(raw, w, h, x, y, rw, rh)), strict=True)


def run_chaquopy_task(
    bundle_root: str,
    data_root: str,
    task_id: str,
    params_json: str,
    bridge_obj: Any,
    cycle=None,
) -> str:
    """Bind Kotlin capture, OCR, input and optional race-state callbacks for one task."""
    params = json.loads(params_json) if params_json else {}

    from .ocr_pipeline import BridgeOcr
    from .viewport import ViewportLayout, bind_capture, capture_overlay
    engine = BridgeOcr(bridge_obj, Path(bundle_root) / "ocr") if hasattr(bridge_obj, "ocrDetectBgr") else None
    frame_decoder = RgbaFrameDecoder()

    def _capture() -> np.ndarray:
        # A gateway capture has its own epoch, tracker and purse reset.
        return _capture_once() if page_observation.get() else read_fresh(_capture_once, time.sleep, bridge_obj.isStopping)

    def _capture_once():
        get_meta = getattr(bridge_obj, "capturePageFrameMeta", bridge_obj.captureFrameMeta) if page_observation.get() else bridge_obj.captureFrameMeta
        try:
            meta = get_meta()
        except Exception as exc:
            raise (RuntimeError(str(exc)) if "等待录屏新帧超时" in str(exc) else exc) from exc
        exclusion = tuple(int(meta[i]) for i in range(5, 9)) if len(meta) >= 9 else None
        inset_l, inset_r = (int(meta[3]), int(meta[4])) if len(meta) >= 5 else (0, 0)
        if len(meta) >= 5:
            session.port.update_safe_insets(inset_l, inset_r)
        frame = rgba_bytes_to_bgr(bytes(bridge_obj.takeLastRgbaBytes()), int(meta[0]), int(meta[1]), int(meta[2]), decoder=frame_decoder)
        try:
            layout = ViewportLayout.from_frame(frame, safe_inset_left=inset_l, safe_inset_right=inset_r) if (inset_l or inset_r) else None
        except ValueError:
            layout = None
        return bind_capture(frame, layout=layout, overlay=exclusion)

    def _read_ocr(image, roi, **options):
        def read():
            if engine is None:
                return _bridge_ocr(bridge_obj, image, roi, **options)
            return engine(image, roi, exclude=capture_overlay(image), **options)
        if task_id not in PHASE1_TASK_IDS or tuple(roi) != (0, 0, image.shape[1], image.shape[0]):
            return read()
        return read_fresh(read, time.sleep, bridge_obj.isStopping, image=image, capture=session.port.capture)

    touch_down_fn = (
        (lambda x, y, c: bool(bridge_obj.touchDown(int(x), int(y), int(c))))
        if hasattr(bridge_obj, "touchDown")
        else None
    )
    touch_move_fn = (
        (lambda x, y, c: bool(bridge_obj.touchMove(int(x), int(y), int(c))))
        if hasattr(bridge_obj, "touchMove")
        else None
    )
    touch_up_fn = (
        (lambda c: bool(bridge_obj.touchUp(int(c))))
        if hasattr(bridge_obj, "touchUp")
        else None
    )

    pause_wait_fn = (
        (lambda: bool(bridge_obj.waitIfPausedOrStopping()))
        if hasattr(bridge_obj, "waitIfPausedOrStopping")
        else None
    )
    display_size_fn = (
        (lambda: tuple(int(v) for v in bridge_obj.getDisplaySize()[:2]))
        if hasattr(bridge_obj, "getDisplaySize")
        else None
    )
    overlay_stealth_fn = (
        (lambda flag: bridge_obj.setOverlayStealth(bool(flag)))
        if hasattr(bridge_obj, "setOverlayStealth")
        else None
    )

    def _input_tap(x, y, c=0):
        if cycle is not None and not cycle.permit_tap():
            return False
        return bool(bridge_obj.tap(int(x), int(y), int(c)))

    session = AndroidHostSession(
        bundle_root=bundle_root,
        data_root=data_root,
        capture_fn=_capture,
        ocr_fn=_read_ocr,
        tap_fn=_input_tap,
        swipe_fn=lambda x1, y1, x2, y2, ms, c=0: bool(
            bridge_obj.swipe(int(x1), int(y1), int(x2), int(y2), int(ms), int(c))
        ),
        touch_down_fn=touch_down_fn,
        touch_move_fn=touch_move_fn,
        touch_up_fn=touch_up_fn,
        stop_fn=lambda: getattr(cycle, "input_locked", False) is True or bool(bridge_obj.isStopping()),
        pause_wait_fn=pause_wait_fn,
        overlay_stealth_fn=overlay_stealth_fn,
        display_size_fn=display_size_fn,
        log_fn=lambda msg: bridge_obj.onLog(str(msg)),
        loot_progress_fn=getattr(bridge_obj, "onLootProgress", None),
        supports_multitouch=bool(bridge_obj.getSupportsMultitouch()),
        input_backend_name=(
            str(bridge_obj.getInputBackendName())
            if hasattr(bridge_obj, "getInputBackendName")
            else None
        ),
        safe_inset_left=int(bridge_obj.getSafeInsetLeft()),
        safe_inset_right=int(bridge_obj.getSafeInsetRight()),
    )
    if cycle is not None:
        if task_id not in ("daily_loot", "multiplayer"):
            raise ValueError("非法轮转子任务")
        session.context.basic_cycle = cycle
    from .android_host_ext import bind_bridge_runtime_hooks
    bind_bridge_runtime_hooks(session, bridge_obj, task_id, PHASE2_PILOT_TASK_IDS)
    try:
        return session.run_task(task_id, params).to_json()
    finally:
        if callable(notify := getattr(session.context, "race_in_flight", None)):
            notify(False)
        if callable(release := getattr(session.port, "interrupt_contacts", None)):
            release()
