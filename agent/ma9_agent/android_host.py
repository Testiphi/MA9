"""Android standalone host entrypoint (Chaquopy / embedded Python, zero ``maa`` imports).

MVP Phase 1 (low-risk non-racing mode):
  - ``screen_probe``: read-only screen identification + viewport/balance self-check.
  - ``free_rewards``: claim (or inspect) zero-cost shop packs (excluding Drive Syndicate),
    daily goals, club milestones, and Legend Pass free tier.
  - ``treasure_hunt``: run (or inspect) daily 3 random-coin tosses + mission claim loop.
  - ``webhook_test``: read/save local notification config and run connectivity self-test.

Phase 2:
  - Shared TouchDrive modes require Shizuku for live input. Arena attacks also require
    an enrolled account, existing ticket and a local verified garage.
"""
from __future__ import annotations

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
    conflict_policy_label_zh,
    handle_account_conflict_reconnect,
    normalize_conflict_policy,
)
from .device_port import AndroidContextBridge, CallableDevicePort, StoragePaths, page_observation
from .settlement_watch import stop_detail, stop_label
from .free_rewards import FreeRewardsSession, finish_reward_handoff
from .nav_index import NavExplorer, identify_screen
from .treasure_hunt import SAFE_TREASURE_STATUSES, TreasureHuntSession, treasure_stop_reason
from .viewport import template_scales
from .webhook_notifier import (
    DEFAULT_EVENTS,
    WEBHOOK_CONFIG_REL,
    WebhookConfig,
    detect_provider,
    format_hangup_digest,
    send_hangup_notification,
)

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
)

# Only device pilots listed here are routable. Live racing also requires multi-touch.
PHASE2_PILOT_TASK_IDS: tuple[str, ...] = (
    "daily_loot",
    "daily_events",
    "season_events",
    "multiplayer",
    "gauntlet",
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


def rgba_bytes_to_bgr(
    raw_bytes: bytes | bytearray | memoryview,
    width: int,
    height: int,
    row_stride: int | None = None,
) -> np.ndarray:
    """Convert an Android ``ImageReader`` ``RGBA_8888`` buffer (with optional rowStride padding) to BGR."""
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        raise ValueError(f"invalid RGBA dimensions: {w}x{h}")
    stride = w * 4 if row_stride is None else int(row_stride)
    if stride < w * 4:
        raise ValueError(f"row_stride ({stride}) smaller than width*4 ({w * 4})")
    # Android may end the byte buffer at the final pixel, omitting the final row padding.
    expected = stride * (h - 1) + w * 4
    buf = memoryview(raw_bytes)
    if len(buf) < expected:
        raise ValueError(f"RGBA buffer too short: got {len(buf)} bytes, need >= {expected}")
    rgba = np.ndarray((h, w, 4), dtype=np.uint8, buffer=buf, strides=(stride, 4, 1))
    return cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)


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
    before, after, coins = start.get("balance"), end.get("balance"), end.get("coins")
    if (not start.get("car") or start["car"] != end.get("car")
            or not all(type(n) is int for n in (price, tickets, used, left, coins))
            or not 0 <= used == price <= 2 or not price <= tickets <= 10
            or not tickets - price <= left <= min(10, tickets - price + 1)
            or not all(isinstance(v, (list, tuple)) and len(v) == 2
                       and all(type(n) is int and n >= 0 for n in v) for v in (before, after))
            or after[0] < before[0] or not 0 <= coins <= after[1] - before[1]):
        raise RuntimeError("结算凭据与发车前车型、票数或余额不符")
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
        self.port = CallableDevicePort(
            capture_fn=capture_fn or self._missing_capture,
            ocr_fn=ocr_fn or (lambda _img, _roi: []),
            tap_fn=tap_fn,
            swipe_fn=swipe_fn,
            touch_down_fn=touch_down_fn,
            touch_move_fn=touch_move_fn,
            touch_up_fn=touch_up_fn,
            stop_fn=self._stop_fn,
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

    @staticmethod
    def _missing_capture() -> np.ndarray:
        raise RuntimeError("capture_callback_not_bound")

    def _emit_log(self, message: str) -> None:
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

        return self._execute_task(tid, opts, started, opener_fn)

    def run_desktop_loot_ten(self) -> AndroidTaskResult:
        """The bounded MFA entry uses the same receipt and reconnect ledger as the overlay."""
        if not self.desktop or getattr(self.context, "basic_cycle", None) is not None:
            raise ValueError("单项战利品须独立运行")
        opts = dict(mode="race", rounds=10, skip_cooldown=True,
                    account_conflict_policy="30m", max_conflict_reconnects=1)
        return self._execute_task("daily_loot", opts, time.monotonic(), None)

    def _execute_task(self, tid, opts, started, opener_fn):
        is_business_task = tid in PHASE2_PILOT_TASK_IDS or tid in ("free_rewards", "treasure_hunt")
        self.context.event_start_attempted = False
        conflict_policy = normalize_conflict_policy(opts.get("account_conflict_policy", "30m"))
        max_reconnects = max(1, min(5, int(opts.get("max_conflict_reconnects", 2))))
        sleep_chunk_s = float(opts.get("conflict_sleep_chunk_s", 1.0))
        reconnect_attempts = 0
        wallet_rebases = []
        run_opts = dict(opts)
        self._loot_progress = None

        while True:
            self._task_guard = None
            try:
                if tid == "screen_probe":
                    res = self._run_screen_probe(started)
                elif tid == "latency_probe":
                    res = self._run_latency_probe(run_opts, started)
                elif tid == "daily_loot":
                    res = self._run_daily_loot(run_opts, started)
                elif tid == "gauntlet":
                    res = self._run_gauntlet(run_opts, started)
                elif tid == "multiplayer":
                    res = self._run_multiplayer(run_opts, started)
                elif tid in ("daily_events", "season_events"):
                    res = self._run_ticket_event(tid, run_opts, started)
                elif tid == "free_rewards":
                    res = self._run_free_rewards(run_opts, started)
                elif tid == "treasure_hunt":
                    res = self._run_treasure_hunt(run_opts, started)
                elif tid == "engine_preview":
                    res = self._run_engine_preview(run_opts, started)
                else:
                    res = self._run_webhook_test(run_opts, started, opener_fn=opener_fn)

                # Also check if a soft-stopped navigation stall was actually caused by an account-conflict modal
                if (
                    is_business_task
                    and res.status in ("nav_stalled", "step_limit_stopped", "partial", "board_unreachable")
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
                        if cycle is not None or self._loot_progress is not None:
                            # Never replace an in-flight reservation. A new session directory
                            # alone is not proof that the player went offline.
                            try:
                                if len(confirmed_wallets) != 1:
                                    raise ValueError("必须取得唯一一组双帧确认的重连余额")
                                wallet = confirmed_wallets[0]
                                offline = time.monotonic() - disconnected
                                if cycle is not None:
                                    cycle.resume_wallet(wallet, offline)
                                if self._loot_progress is not None:
                                    self._loot_progress.resume_wallet(wallet, offline)
                                wallet_rebases.append(dict(wallet=wallet, offline_seconds=offline))
                            except (ValueError, RuntimeError, TypeError, OSError) as error:
                                summary = f"重连余额未核准，已停止：{error}"
                                res = AndroidTaskResult(False, tid, "safety_stopped", summary, summary,
                                                        time.monotonic() - started)
                                self._emit_log("[MA9] " + summary)
                                break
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

                    pol_zh = conflict_policy_label_zh(conflict_policy)
                    if rec_status == "account_conflict_stopped":
                        summary = f"检测到账号在另一台设备登录（顶号处理：{pol_zh}），已保留现场安全停机"
                    else:
                        summary = f"顶号处理（{pol_zh}）未完成重连（{rec_status}），已安全停机"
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
            self._emit_log("[停机复核] " + stop_label(detail))
            cycle = getattr(self.context, "basic_cycle", None)
            if cycle is not None:
                cycle.guard_detail = detail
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
            return True
        if any(
            k in low
            for k in (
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
        self._emit_log("[页面自检] 正在截屏并进行端侧 OCR 识别...")
        t_cap = time.monotonic()
        canvas = self.port.capture()
        cap_ms = int(round((time.monotonic() - t_cap) * 1000))
        layout = self.port.layout_of()
        t_ocr = time.monotonic()
        rows = self.port.ocr(canvas, (0, 0, int(canvas.shape[1]), int(canvas.shape[0])))
        ocr_ms = int(round((time.monotonic() - t_ocr) * 1000))
        obs = identify_screen(canvas, rows, root=self.storage.bundle_root,
                              read_line=lambda roi: self.port.ocr(canvas, roi, only_rec=True))
        raw_w, raw_h = (layout.raw_width, layout.raw_height)
        if self._display_size_fn is not None:
            try:
                dw, dh = self._display_size_fn()
                if dw > 0 and dh > 0:
                    raw_w, raw_h = int(dw), int(dh)
            except Exception:
                pass
        aspect_tag = "超宽全面屏" if layout.is_ultrawide else ("高屏平板" if layout.is_tall else "标准16:9")
        bal = f"蓝币 {obs.balances[0]:,} · 金币 {obs.balances[1]:,}" if obs.balances else "顶栏余额未见"
        diag = (
            f"，返回={int(obs.has_back_arrow)}/主页={int(obs.has_home_icon)}/顶栏={int(obs.has_top_bar)}"
            if obs.node_id == "unknown"
            else ""
        )
        from .nav_index import CANONICAL_NODES

        node_meta = CANONICAL_NODES.get(obs.node_id)
        node_title = f"{node_meta.title_zh} ({obs.node_id})" if node_meta else obs.node_id
        summary = (
            f"页面 {node_title}（{aspect_tag} {raw_w}x{raw_h}→{layout.canvas_width}x{layout.canvas_height}，"
            f"截屏 {cap_ms}ms · OCR {ocr_ms}ms / {len(rows)} 行，触控={self._input_backend_name}，{bal}{diag}）"
        )
        self._emit_log(f"[页面自检] {summary}")
        return AndroidTaskResult(
            ok=True,
            task_id="screen_probe",
            status="completed",
            summary=summary,
            elapsed_s=time.monotonic() - started,
            report={
                "node_id": obs.node_id,
                "confidence": obs.confidence,
                "is_home": obs.is_home,
                "has_back_arrow": obs.has_back_arrow,
                "has_home_icon": obs.has_home_icon,
                "has_top_bar": obs.has_top_bar,
                "input_backend": self._input_backend_name,
                "supports_multitouch": self.port.supports_multitouch,
                "raw_size": [raw_w, raw_h],
                "capture_size": [layout.raw_width, layout.raw_height],
                "canvas_size": [layout.canvas_width, layout.canvas_height],
                "active_span": [layout.active_left, layout.active_right],
                "template_scales": list(template_scales(layout.canvas_height, rounded=True)),
                "aspect_category": aspect_tag,
                "safe_insets": [layout.safe_inset_left, layout.safe_inset_right],
                "capture_ms": cap_ms,
                "ocr_ms": ocr_ms,
                "ocr_word_count": len(rows),
                "balances": list(obs.balances) if obs.balances else None,
                "discovered": obs.discovered,
            },
        )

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

        self._emit_log(
            f"[引擎预演] 开始端侧零发车预演（series={list(engine_opts.get('series') or ())}, "
            f"daily={list(engine_opts.get('daily') or ())}, conflict={conflict}, preview=True）"
        )
        report = run_campaign(
            self.context,
            self.storage.bundle_root,
            engine_opts,
            log=lambda line: self._emit_log(f"[引擎预演] {line}"),
        )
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
            "starts_ledger_exists": (engine_dir / "starts.jsonl").exists(),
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
        from .gauntlet_daily_fsm import GauntletDailyPolicy, run_gauntlet_daily_loop
        from .gauntlet_runtime_hooks import build_default_gauntlet_hooks
        from .mp_workflows import _series_catalog
        from .navigation import recover_navigation

        tid = "gauntlet"
        mode = opts.get("mode", "preview")
        if (mode not in ("preview", "race") or opts.get("event", "ranked") != "ranked"
                or type(opts.get("rounds", 1)) is not int or opts.get("rounds", 1) != 1
                or any(opts.get(k) for k in ("refill", "refresh", "allow_coin_refresh", "refresh_per_attack",
                                             "allow_ticket_fill", "allow_submit_qualification", "daily_blue_tickets",
                                             "allow_auto_select_fallback", "prefer_revenge", "defense_only"))):
            raise ValueError("擂台只允许已进组核对或现有券单场进攻")
        live = mode == "race"
        if live and not self.port.supports_multitouch:
            return AndroidTaskResult(False, tid, "shizuku_required", "实车需要 Shizuku 多指授权",
                                     "shizuku_required", time.monotonic()-started)
        if self._stop_fn():
            raise RuntimeError("stop")
        if self._probe_live_account_conflict():
            raise AccountConflictInterruption("concurrent_login_detected")
        bundle, data = self.storage.bundle_root, self.storage.data_root
        policy = GauntletDailyPolicy(mode="sandbag_daily", confirmed_only=True, ranked_attack_only=True,
                                     inspect_only=not live, allow_start_race=live, one_race=live,
                                     prefer_revenge=False, max_steps=28, daily_coin_refresh_limit=0,
                                     max_coin_refresh_cost=0, allow_strategy_statuses=("verified_live", "scouted"))
        log = self.storage.debug_dir / "gauntlet" / datetime.now().strftime("android-%Y%m%d-%H%M%S-%f")
        log.mkdir(parents=True)

        def skip_garage(reason, message):
            record = dict(mode=mode, session=log.name, phase="skipped", reason=reason, screen=None,
                          races=[], refreshes=0, starts_race=False)
            with (log / "events.jsonl").open("x", encoding="utf8") as out:
                out.write(json.dumps(dict(event="summary", **record), ensure_ascii=False) + "\n")
            self._emit_log("[擂台日常] " + message)
            return AndroidTaskResult(True, tid, "skipped", message, elapsed_s=time.monotonic()-started,
                                     report=dict(event="ranked", **record))

        hooks = {}
        if live and not (data / "config/garage.json").is_file():
            return skip_garage("missing_garage", "未找到端侧核验车库，未刷新或扣券")
        catalog = _series_catalog(self.context, bundle)
        strategy = json.loads((bundle / "data/generated/duel_mea_strategy.json").read_bytes())
        if live:
            hooks = build_default_gauntlet_hooks(
                bundle, data_root=data, strategy_data=strategy, strategy_catalog=catalog,
                mixed_defense=False, allow_auto_select_fallback=False,
                allowed_strategy_statuses=policy.allow_strategy_statuses, check_stopping=self._stop_fn)
            if hooks["owned_count"] < 5:
                return skip_garage("insufficient_cars", "端侧已确认车辆不足 5 辆，未刷新或扣券")
        self._emit_log("[擂台日常] " + ("现有券进攻 1 场，不刷新" if live else "预演，停在挑战扣券前"))
        if not recover_navigation(self.context, bundle, "gauntlet", startup="stop", menu_only=True):
            if self._probe_live_account_conflict():
                raise AccountConflictInterruption("concurrent_login_detected")
            raise RuntimeError("擂台入口未确认，保留当前画面")
        summary = run_gauntlet_daily_loop(
            self.context, policy, strategy_data=strategy, strategy_catalog=catalog,
            attack_lineup_hook=hooks.get("attack_lineup_hook"), race_runner_hook=hooks.get("race_runner_hook"),
            owned_count=hooks.get("owned_count"), budget_root=data / "config", evidence_dir=log / "guards")
        races = list(hooks["race_state"].summaries) if live else []
        record = dict(mode=mode, session=log.name, phase=summary.status, reason=summary.stop_reason,
                      screen=summary.last_screen, blue_before=summary.blue_tokens_baseline,
                      blue_after=summary.blue_tokens_latest, refreshes=summary.coin_refreshes_used,
                      races=races)
        with (log / "events.jsonl").open("w", encoding="utf8") as out:
            for step in summary.history:
                out.write(json.dumps(step, ensure_ascii=False, default=str) + "\n")
            out.write(json.dumps(dict(event="summary", **record), ensure_ascii=False, default=str) + "\n")
        record["event"] = "ranked"
        if self._stop_fn() or summary.status == "stopped":
            raise RuntimeError("stop")
        if summary.status.startswith("stop_") and self._probe_live_account_conflict():
            raise AccountConflictInterruption("concurrent_login_detected")
        debit = [step.get("receipt") for step in summary.history if step.get("action") == "challenge_opponent"]
        if summary.coin_refreshes_used or any(step.get("action") in (
                "refresh_opponents", "ticket_fill", "daily_blue_tickets") for step in summary.history):
            raise RuntimeError("擂台守卫发现未授权操作")
        if not debit and not races and summary.status == "stop_event_ended":
            status, text = "skipped", "右侧赛事已结束，未领取、刷新或扣券"
        elif not debit and not races and summary.status == "stop_unranked":
            status, text = "skipped", "尚未取得擂台排名，未进入资格赛、刷新或扣券"
        elif not debit and not races and summary.status in ("stop_no_tickets", "stop_daily_done", "stop_saved_tickets"):
            status, text = "skipped", "无可用挑战或已完成，未扣券"
        elif (not live and not debit and not races and summary.last_screen == "challenge_opponents"
              and summary.stop_reason == "opponent_challenge_blocked_by_policy"):
            status, text = "completed", "预演完成，停在挑战前，未扣券"
        elif (live and summary.stop_reason == "race_breakpoint" and len(debit) == len(races) == 1
              and isinstance(debit[0], list) and len(debit[0]) == 2
              and all(type(value) is int and value >= 0 for value in debit[0])
              and debit[0][0] == debit[0][1]+1
              and races[0].get("verified") is True and type(races[0].get("race_slot")) is int
              and races[0]["race_slot"] == 1
              and summary.blue_token_readings >= 2 and type(summary.blue_tokens_latest) is int
              and type(summary.blue_tokens_baseline) is int and summary.blue_tokens_latest >= summary.blue_tokens_baseline):
            record["ticket_debit"] = debit[0]
            status, text = "completed", "已核验结算 1 局 · 本轮消耗 1 张已有挑战券，保留后续场次"
            from .webhook_notifier import RoutineSessionSnapshot
            snapshot = RoutineSessionSnapshot.load(data)
            snapshot.bump(task="擂台日常", gauntlet_matches=1)
            snapshot.save(data)
        else:
            return AndroidTaskResult(False, tid, "safety_stopped", "擂台安全停机 · " + summary.stop_reason,
                                     summary.stop_reason, time.monotonic()-started, report=record)
        self._emit_log("[擂台日常] " + text)
        return AndroidTaskResult(True, tid, status, text, elapsed_s=time.monotonic()-started, report=record)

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
        from .cycle_policy import classify_selection_outcome, forbids_resend
        from .mp_event_pool import Event
        from .mp_workflows import SeriesSettings, _series_catalog, run_batches, run_series
        from .navigation import recover_navigation

        tid = "multiplayer"
        mode, event = opts.get("mode", "preview"), opts.get("event", "classic")
        options = {"classic": ("多人上", "classic"), "trial": ("多人中", Event.TRIAL),
                   "weekend": ("多人右", Event.WEEKEND)}
        forbidden = ("refill", "allow_weak", "refresh", "repeat", "idle_recovery",
                     "upload_race_tape_enabled", "allow_rank_fallback")
        if (mode == "settle" and event == "classic" and type(opts.get("rounds")) is int
                and opts["rounds"] == 0 and not any(opts.get(k) for k in forbidden)):
            return self._resume_classic_pack(opts, started)
        if (mode not in ("preview", "race") or not isinstance(event, str) or event not in options
                or type(opts.get("rounds", 1)) is not int or opts.get("rounds", 1) != 1
                or any(opts.get(k) for k in forbidden)):
            raise ValueError("多人游戏仅允许预演或现有燃油 1 局")
        live = mode == "race"
        if live and not self.port.supports_multitouch:
            return AndroidTaskResult(False, tid, "shizuku_required", "实车需要 Shizuku 多指授权",
                                     "shizuku_required", time.monotonic()-started)
        if self._stop_fn():
            raise RuntimeError("stop")
        if self._probe_live_account_conflict():
            raise AccountConflictInterruption("concurrent_login_detected")
        label, goal = options[event]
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
        from .engine.bridge import gray_engine_enabled, run_android_bridged_task
        if pilot is None and cycle is None and gray_engine_enabled(self.storage.data_root, params=opts, mode="multiplayer"):
            return run_android_bridged_task(self, tid, opts, started, AndroidTaskResult)
        trace = {}
        self._emit_log(f"[多人游戏] {label} · " + ("仅用现有燃油 1 局" if live else "预演，不发车"))
        root = self.storage.bundle_root
        if not recover_navigation(self.context, root, goal, startup="stop", menu_only=True, report=trace):
            if self._probe_live_account_conflict():
                raise AccountConflictInterruption("concurrent_login_detected")
            self._task_guard = stop_detail("navigation", trace.get("reason"))
            raise RuntimeError("多人入口未确认，保留当前画面")
        report = dict(event=event, mode=mode)
        destination = trace.get("destination")
        if destination in ("event_ended", "event_absent"):
            report.update(phase=destination, starts=0)
            reason = "本期已结束" if destination == "event_ended" else "本期未列出该系列赛"
            return AndroidTaskResult(True, tid, "skipped", f"{label} · {reason}，跳过",
                                     elapsed_s=time.monotonic()-started, report=report)
        self.context.mp_single_trial = pilot
        try:
            if event == "classic":
                result = run_batches(self.context, root, _series_catalog(self.context, root), max_rounds=1,
                                     allow_start_race=live, auto_enable_td=live, stop_rule="series_full",
                                     reward_choices=opts.get("reward_choices") if live else None,
                                     allow_lower_league_fallback=False, allow_rank_fallback=False,
                                     max_consecutive_errors=0, upload_race_tape_enabled=False)
            else:
                result = run_series(self.context, root, SeriesSettings(goal, "single" if live else "preview", False))
        finally:
            self.context.mp_single_trial = None
        if self._stop_fn() or not result or result.get("status") == "stopped":
            raise RuntimeError("stop")
        status = result.get("status")
        stats, rounds = result.get("stats") or {}, result.get("rounds") or []
        row = rounds[-1] if rounds else {}
        self._task_guard = row.get("guard_detail")
        detail = row.get("detail_check") or {}
        def standing(name):
            return {k: (row.get(name) or {}).get(k) for k in ("league", "rating", "milestone_score", "title")}

        report.update(stats=stats, session=stats.get("session_id"), phase=status, result=row.get("settlement_rewards"),
                      lobby=standing("lobby"), post_lobby=standing("post_lobby"),
                      post_rating_verified=row.get("post_rating_verified") is True,
                      start_attempted=row.get("start_attempted") is True,
                      start_sent=row.get("start_sent") is True,
                      pre_input_blocked=row.get("pre_input_blocked") is True,
                      fuel=detail.get("fuel_cur"), capacity=detail.get("fuel_max"),
                      league=row.get("player_league"), milestone=stats.get("milestone_score_latest"),
                      capture_preflight=row.get("capture_preflight"),
                      card_counts=(row.get("selection") or {}).get("card_counts"),
                      car=((row.get("selection") or {}).get("card") or {}).get("vehicle_title"),
                      rating_delta=stats.get("rating_delta"))
        context_attempted = getattr(self.context, "event_start_attempted", False)
        sent = context_attempted or any(
            r.get("start_attempted") or r.get("start_sent") for r in rounds)
        if status == "account_conflict" or (status not in ("completed", "dry_run_ready")
                and self._probe_live_account_conflict()):
            raise AccountConflictInterruption("concurrent_login_detected")
        if result.get("diagnostics"):
            raise RuntimeError("多人记录保存异常，未继续")
        if type(stats.get("start_operations")) is not int:
            raise RuntimeError("多人发车次数未确认")
        if (cycle is not None and live and not sent and stats.get("start_operations") == 0
                and status in ("league_unknown", "stop_metric_unknown", "event_score_unverified")):
            status = cycle.stop_event(event, "赛前段位或分数未确认")
        verdict = classify_selection_outcome(event, status, row)
        if verdict is not None:
            report["availability"] = verdict.to_dict()
        if (not sent and stats.get("start_operations") == 0 and verdict is not None
                and verdict.stop_for_review
                and status in ("event_no_available_car", "event_no_recommended_car",
                               "selection_failed:no_playable_car_found")):
            return AndroidTaskResult(
                False,
                tid,
                "safety_stopped",
                f"{label} · 未发车 · 识别不明（{verdict.detail}），已停机待复核",
                "selection_recognition_uncertain",
                time.monotonic() - started,
                report=report,
            )
        if (not sent and stats.get("start_operations") == 0 and status in (
                "stopped_target_reached", "event_no_available_car", "event_no_recommended_car",
                "selection_failed:no_playable_car_found", "cycle_deadline", "cycle_target_reached",
                "cycle_finish_requested", "cycle_score_stop")):
            if status == "stopped_target_reached":
                score = report.get("milestone")
                reason = f"里程碑已达标（{score}）" if type(score) is int else "已达目标"
            elif status == "cycle_target_reached":
                reason = "已达目标局数，不再预留新局"
            elif status == "cycle_finish_requested":
                reason = "已请求在途收尾，不再预留新局"
            elif status == "cycle_deadline":
                reason = "已到发车时限"
            elif status == "cycle_score_stop":
                reason = "触发评级保护"
            elif verdict is not None and verdict.kind == "confirmed_no_fuel":
                reason = f"确定缺油（{verdict.detail}）"
            elif verdict is not None and verdict.kind == "no_suitable_car":
                reason = f"无合适可用车（{verdict.detail}）"
            else:
                reason = "没有可用车辆"
            summary, final = f"{label} · {reason}，跳过", "skipped"
        elif (not live and not sent and status == "dry_run_ready" and len(rounds) == 1
              and not row.get("start_blocker") and stats.get("start_operations") == 0
              and type((row.get("detail_check") or {}).get("fuel_cur")) is int
              and row["detail_check"]["fuel_cur"] > 0):
            if pilot is not None:
                report["selection_verified"] = pilot.verify(row, stats)
                if cycle is not None and cycle.score_preview:
                    from .basic_cycle import selection_evidence
                    if (row.get("preview_final_verified") is not True
                            or report["selection_verified"] != selection_evidence(
                                event, row, stats, expected_milestone=pilot.limit, final=True)):
                        raise RuntimeError("三项预演前后车辆详情不一致")
                    report["preview_final_verified"] = True
                report["full_milestone_trial"] = True
            elif cycle is not None and cycle.preview:
                from .basic_cycle import selection_evidence
                unranked = event == "trial" and (row.get("lobby") or {}).get("unranked") is True
                report["selection_verified"] = selection_evidence(event, row, stats, unranked_preview=unranked)
                if unranked:
                    report["phase"] = "unranked_preview"
            fuel = str(report["fuel"])
            if type(report["capacity"]) is int:
                fuel += f"/{report['capacity']}"
            car = f" · {report['car']}" if report["car"] else ""
            summary, final = f"{label}{car} · 油 {fuel} · 预演完成，未发车", "completed"
            if report.get("phase") == "unranked_preview":
                summary, final = f"{label}{car} · 油 {fuel} · 预演完成，未排名跳过实车", "skipped"
        elif (live and sent and status in ("completed", "stopped_target_reached")
              and all(type(n) is int for n in (result.get("completed_rounds"),
                  stats.get("matches_completed"), stats.get("blue_tokens_spent")))
              and len(rounds) == result.get("completed_rounds") == stats.get("start_operations")
              == stats.get("matches_completed") == 1
              and isinstance(report["session"], str) and report["session"].strip()
              and type(stats.get("coins_earned")) is int and stats["coins_earned"] >= 0
              and stats.get("blue_tokens_spent") == 0 and stats.get("balance_confidence") == "sampled"
              and row.get("status") == "completed" and not row.get("purchase_guard")
              and all(row.get(key) is True for key in ("start_attempted", "start_sent", "entered", "race_finished",
                                                       "result_confirmed", "settled", "returned"))
              and {"result_screen", "settlement_ocr"}.intersection(row.get("result_evidence") or [])):
            delta = stats.get("rating_delta")
            summary, final = label+" · 已核验结算 1 局", "completed"
            if type(delta) is int:
                summary += f" · 评级 {delta:+d}"
            if stats.get("milestone_score_latest") is not None:
                summary += f" · 里程碑 {stats['milestone_score_latest']}"
        else:
            suspected = sent or forbids_resend(row)
            if suspected:
                report["suspected_start"] = True
            reason = "疑似已发车，禁止重发" if suspected else "未发车"
            if (report["pre_input_blocked"] and row.get("start_sent") is False and len(rounds) == 1
                    and not context_attempted and stats["start_operations"] == 0):
                reason = "最终校验未通过，未点开始"
            detail = {
                "cycle_emergency_stop": "轮转触发急停，未发车",
                "drive_capture_unverified": "截图无法满足驾驶时限",
                "fuel_or_wallet_unverified": "油量或余额未核实",
                "event_balance_unverified": "赛事余额未核实",
                "event_intro_changed": "赛事介绍页已变化",
                "event_intro_unverified": "赛事介绍页未确认",
                "event_screen_changed": "赛事页面已变化",
                "event_start_unstable": "车名或开始按钮仍在变化",
                "event_reward_changed": "晋级奖励复核不一致",
                "event_reward_receipt_missing": "缺少晋级奖励回执",
                "stopped_popup_guard": "检测到弹窗，保留现场",
                "event_list_limit": "未确认车池末页",
                "event_list_stalled": "车池未翻页且未确认末页",
                "event_list_gap": "前后两页缺少重叠车辆",
                "event_detail_unverified": "系列赛车辆详情未核实",
                "no_complete_cards": "未识别到完整车卡",
                "selection_failed:no_complete_cards": "未识别到完整车卡",
                "vehicle_unverified": "未核实车型",
                "vehicle_changed": "选车后车型已变化",
                "start_blocked": "发车条件未满足",
            }.get(status, status)
            return AndroidTaskResult(False, tid, "safety_stopped", f"{label} · {reason} · {detail}",
                                     str(status), time.monotonic()-started, report=report)
        self._emit_log("[多人游戏] " + summary)
        return AndroidTaskResult(True, tid, final, summary, elapsed_s=time.monotonic()-started, report=report)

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
        from types import SimpleNamespace
        from .daily_events import DailyEvents
        from .daily_condition_event import DailyConditionEventSession

        from .season_special import SpecialEventSession, WeekendRampageSession
        season = tid == "season_events"
        group = "赛季特赛" if season else "每日赛事"
        mode = opts.get("mode", "preview")
        event = opts.get("event", "special" if season else "D")
        if (tid == "daily_events" and event in ("hunt", *"DCBAS") and mode == "settle"
                and type(opts.get("rounds")) is int and opts["rounds"] == 0
                and not any(opts.get(k) for k in ("refill", "claim_old", "retry_close", "wait_recovery", "auto"))):
            return self._resume_daily_reward(started, event)
        choices = ("special", "rampage") if season else (*"DCBAS", "hunt", "condition")
        if (mode not in ("preview", "race") or event not in choices
                or any(opts.get(k) for k in ("refill", "claim_old", "retry_close", "wait_recovery"))
                or type(opts.get("rounds", 1)) is not int or opts.get("rounds", 1) != 1):
            raise ValueError(f"{group}仅允许预演或现有票油 1 局")
        race = mode == "race"
        if race and not self.port.supports_multitouch:
            return AndroidTaskResult(False, tid, "shizuku_required", "实车需要 Shizuku 多指授权",
                                     "shizuku_required", time.monotonic() - started)
        klass, folder_name, label = {
            "special": (SpecialEventSession, "special_event", "特殊赛事"),
            "rampage": (WeekendRampageSession, "weekend_rampage", "周末爆冲"),
            "condition": (DailyConditionEventSession, "daily_condition", "条件赛事"),
            "hunt": (DailyEvents, "daily_events", "寻车"),
        }.get(event, (DailyEvents, "daily_events", event + "级杯"))
        stage = opts.get("stage") if event == "special" else None
        if stage is not None and (type(stage) is not int or not 1 <= stage <= 25):
            raise ValueError("阶段应在 1 至 25 之间")
        if self._stop_fn():
            raise RuntimeError("stop")
        if self._probe_live_account_conflict():
            raise AccountConflictInterruption("concurrent_login_detected")
        from .engine.bridge import gray_engine_enabled, run_android_bridged_task
        if not season and event in (*"DCBAS", "hunt") and gray_engine_enabled(
                self.storage.data_root, params=opts, mode="daily_events"):
            return run_android_bridged_task(self, tid, opts, started, AndroidTaskResult)
        args = SimpleNamespace(event=event if klass is DailyEvents else "hunt", mode=mode, rounds=int(race),
                               preview_car=not race, kind=event if season else folder_name,
                               refill=False, refill_limit=0, auto=False, backfill=False, wait_minutes=0,
                               stage=stage, car=None, event_keyword=None, stop_file=None, evidence=False)
        folder = self.storage.debug_dir / folder_name
        log = folder / datetime.now().strftime("android-%Y%m%d-%H%M%S-%f")
        log.mkdir(parents=True)
        session = klass(self.context, self.storage.data_root, log, args)
        self._emit_log(f"[{group}] {label} · " + ("现有票油实车 1 局" if race else "预演，不发车"))
        try:
            if any(session.refill.pending()):
                raise RuntimeError("存在待核对的补票记录，未继续")
            if season:
                from .navigation import recover_navigation
                from .season_entry import is_mp_weekend_showdown
                from .daily_loot import Loot
                Loot.read(session)
                if is_mp_weekend_showdown(session.rows, frame=session.frame):
                    raise RuntimeError("当前为多人周末对决，未进入赛季特赛")
                if not recover_navigation(self.context, self.storage.bundle_root, "main",
                                          startup="stop", menu_only=True, checkpoint=session.check):
                    raise RuntimeError("赛季入口未确认，保留当前画面")
            session.play()
        except Exception as exc:
            session.record("stopped", reason=str(exc), frame=session.n)
            if session.n and not self._stop_fn():
                session.save()
            raise
        report = dict(mode=mode, event=event, session=log.name)
        records = [json.loads(line) for line in (log / "events.jsonl").read_text(encoding="utf8").splitlines()]
        receipts = [row for row in records if row.get("event") in ("receipt", "race_receipt")]
        report["receipts"] = receipts
        hubs = [row for row in records if row.get("event") == "hub"]
        if hubs:
            report.update(first_hub=hubs[0], last_hub=hubs[-1])
        from dataclasses import asdict, is_dataclass
        if is_dataclass(session.ready):
            report["vehicle"] = asdict(session.ready)
        if season:
            report["stage"] = dict(
                featured_car=getattr(session, "featured_car", None), level=getattr(session, "level", None),
                price=getattr(session, "stage_price", None) if session.ready else None,
                unlimited_fuel=bool(getattr(session, "unlimited_fuel", False)),
                progress=getattr(session, "percent", None),
            )
            for key in ("capture_preflight", "drive"):
                row = next((r for r in records if r.get("event") == key), None)
                if row:
                    report[key] = row
        settlement = _ticket_settlement(records, race=race, attempted=self.context.event_start_attempted)
        if settlement is not None:
            report["settlement"] = settlement
        skipped = settlement is None if race else not session.ready
        if skipped:
            hint = "无可用目标或票油不足，跳过"
            if any(row.get("message") == "指定车蓝币任务已全部完成" for row in records):
                hint = "三栏目标均已完成，未发车"
                report["skip_reason"] = "all_goals_completed"
            summary = label + " · " + hint
        else:
            summary = label + (" · 已核验结算 1 局" if race else " · 预演完成，未发车")
            if season and not race and "vehicle" in report:
                car, stage = report["vehicle"], report["stage"]
                fuel = "无限试驾" if stage["unlimited_fuel"] else f"油 {car['fuel']}/{car['capacity']}"
                summary = (f"{label} · 阶段 {stage['level']} · {car['car']} · {fuel}"
                           f" · 单场 {stage['price']} 票 · 预演未发车")
            if settlement:
                summary += f" · 金币 +{settlement['coins']} · 用 {settlement['tickets_used']} 票"
                if settlement["time"]:
                    summary += f" · 用时 {settlement['time']}"
        self._emit_log(f"[{group}] " + summary)
        return AndroidTaskResult(True, tid, "skipped" if skipped else "completed", summary,
                                 elapsed_s=time.monotonic() - started, report=report)

    def _run_daily_loot(self, opts: dict[str, Any], started: float) -> AndroidTaskResult:
        """Phase-2 pilot: 0-ticket daily car loot (``inspect`` / ``select`` dry-run / ``race``)."""
        from types import SimpleNamespace
        from . import daily_loot

        mode = str(opts.get("mode", "select")).strip().lower()
        if mode not in ("inspect", "select", "race"):
            mode = "select"
        rounds = opts.get("rounds", 1)
        if type(rounds) is not int or not (rounds == -1 or 1 <= rounds <= 20):
            raise ValueError("战利品局数无效")
        if mode == "select":
            # A saved continuous race limit must not turn a preview into range(-1).
            rounds = 1
        allow_a11y_fallback = bool(opts.get("allow_accessibility_fallback", False))

        if mode == "race" and not self.port.supports_multitouch and not allow_a11y_fallback:
            summary = "请先在主界面点击「Shizuku」完成多指授权后再开启实车驾驶"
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

        required_assets = [
            "data/generated/vehicle_catalog.json",
        ]
        if mode == "race":
            required_assets.extend(
                [
                    "data/generated/td_progress_digits.npz",
                    "data/generated/all_261_strategies_v2.json",
                ]
            )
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
        from .engine.bridge import gray_engine_enabled, run_android_bridged_task
        if (mode in ("select", "race") and getattr(self.context, "basic_cycle", None) is None
                and gray_engine_enabled(self.storage.data_root, params=opts, mode="daily_loot")):
            return run_android_bridged_task(self, "daily_loot", opts, started, AndroidTaskResult)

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
        explorer = NavExplorer(
            self.port,
            self.storage.data_root,
            storage=self.storage,
            log_fn=self._emit_log,
            max_total_edges=45,
        )
        session = FreeRewardsSession(explorer, mode=mode, targets=targets)
        rep = session.run()
        rep_status = str(getattr(rep, "status", "completed") or "completed")
        if not self.port.stopping() and rep_status == "completed":
            cur_obs = finish_reward_handoff(explorer, explorer.observe(reuse_if_unchanged=True)[2])
            if cur_obs.node_id == "reward.reveal":
                rep_status = rep.status = "nav_stalled"
            elif not cur_obs.is_home:
                explorer.navigate_to("home.*", max_hops=4)
        if mode == "inspect":
            summary = f"只读巡检完成，未执行领取{hold_note}"
        else:
            parts = [f"商店 {len(rep.shop_free_claimed)}", f"目标 {len(rep.daily_goals_claimed)}"]
            if "club" in targets:
                parts.append(f"俱乐部 {rep.club_milestones_claimed}")
            if "pass" in targets:
                parts.append(f"通行证 {int(rep.legend_pass_claimed)}")
            counts = " · ".join(parts) + hold_note
            if rep_status in ("nav_stalled", "step_limit_stopped"):
                summary = f"导航受阻已安全终止（{counts}）"
            else:
                summary = counts
        self._emit_log("[免费福利] " + ("完成 · " if rep_status == "completed" else "停止 · ") + summary)
        return AndroidTaskResult(
            ok=rep_status == "completed",
            task_id="free_rewards",
            status=rep_status,
            summary=summary,
            elapsed_s=time.monotonic() - started,
            report=rep.to_dict(),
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
    cfg = WebhookConfig.load(Path(data_root))
    return json.dumps(
        {
            "enabled": cfg.enabled,
            "provider": cfg.provider,
            "url": cfg.url,
            "secret": cfg.secret,
            "interval_minutes": cfg.interval_minutes,
            "events": list(cfg.events),
        },
        ensure_ascii=False,
    )


def save_webhook_config_json(data_root: str | Path, payload_json: str) -> str:
    """Validate and persist webhook config strictly inside ``data_root/config/webhook.json``."""
    raw = json.loads(payload_json) if isinstance(payload_json, str) else dict(payload_json)
    url = str(raw.get("url", "")).strip()
    provider = str(raw.get("provider", "auto")).strip() or "auto"
    secret = str(raw.get("secret", "")).strip()
    enabled = bool(raw.get("enabled", bool(url)))
    try:
        interval = max(0, min(720, int(raw.get("interval_minutes", 60))))
    except (TypeError, ValueError):
        interval = 60
    events = raw.get("events")
    if not isinstance(events, list) or not events:
        events = list(DEFAULT_EVENTS)
    doc = {
        "enabled": enabled,
        "provider": provider,
        "url": url,
        "secret": secret,
        "interval_minutes": interval,
        "events": [str(e) for e in events],
    }
    target = Path(data_root) / WEBHOOK_CONFIG_REL
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    detected = detect_provider(url, provider) if url else provider
    return json.dumps({"ok": True, "provider": detected, "enabled": enabled}, ensure_ascii=False)


def notify_safety_stop_json(data_root: str | Path, reason: str, task_label: str = "") -> str:
    """Send a best-effort safety-stop / low-battery webhook alert when webhook push is enabled."""
    root = Path(data_root)
    cfg = WebhookConfig.load(root)
    if not cfg.enabled or not cfg.url:
        return json.dumps({"ok": False, "sent": False, "reason": "disabled"}, ensure_ascii=False)
    is_low_bat = str(reason or "").startswith("低电量保护")
    headline = "MA9 低电量自动安全停机" if is_low_bat else "MA9 安全停机提醒"
    extra = f"当前任务：{task_label}\n停机原因：{reason}".strip()
    digest = format_hangup_digest(root, headline=headline) + "\n" + extra
    ok, status = send_hangup_notification(
        root,
        headline,
        digest,
        event_kind="safety_stop",
        config=cfg,
        force=True,
    )
    return json.dumps({"ok": ok, "sent": ok, "reason": status}, ensure_ascii=False)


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
    """Single Chaquopy-friendly entrypoint invoked from Kotlin ``PythonBridge.kt``.

    Expected methods on ``bridge_obj`` (Java/Kotlin object):
      - ``captureFrameMeta()`` and optional ``capturePageFrameMeta()`` return dimensions and stride
      - ``takeLastRgbaBytes()`` supplies the bytes of that same request
      - ``ocrDetectBgr(pixels, w, h, threshold)`` returns sparse detector output
      - ``ocrLinesBgr(pixels, widths, padded, model, classes)`` returns CTC winners
      - ``tap(x: Int, y: Int, contact: Int) -> Boolean``
      - ``swipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int, contact: Int) -> Boolean``
      - ``isStopping() -> Boolean``
      - ``onLog(message: String) -> Unit``
      - ``getSupportsMultitouch() -> Boolean``
      - ``getSafeInsetLeft() -> Int``
      - ``getSafeInsetRight() -> Int``
    """
    params = json.loads(params_json) if params_json else {}

    from .ocr_pipeline import BridgeOcr
    from .viewport import bind_capture, capture_overlay
    engine = BridgeOcr(bridge_obj, Path(bundle_root) / "ocr") if hasattr(bridge_obj, "ocrDetectBgr") else None

    def _capture() -> np.ndarray:
        get_meta = bridge_obj.captureFrameMeta
        if page_observation.get():
            get_meta = getattr(bridge_obj, "capturePageFrameMeta", get_meta)
        meta = get_meta()
        exclusion = tuple(int(meta[i]) for i in range(5, 9)) if len(meta) >= 9 else None
        if len(meta) >= 5:
            session.port.update_safe_insets(int(meta[3]), int(meta[4]))
        raw = bytes(bridge_obj.takeLastRgbaBytes())
        frame = rgba_bytes_to_bgr(raw, int(meta[0]), int(meta[1]), int(meta[2]))
        return bind_capture(frame, overlay=exclusion)

    def _read_ocr(image, roi, **options):
        if engine is None:
            return _bridge_ocr(bridge_obj, image, roi, **options)
        return engine(image, roi, exclude=capture_overlay(image), **options)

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
        if (task_id == "daily_loot" and getattr(cycle, "kind", "") == "regular"
                and all(callable(getattr(bridge_obj, name, None)) for name in
                        ("inspectCurrentGame", "closeCurrentGame", "reopenSameGame"))):
            from types import SimpleNamespace
            session.context.daily_game_port = SimpleNamespace(
                inspect=lambda: str(bridge_obj.inspectCurrentGame()),
                close=lambda: bool(bridge_obj.closeCurrentGame()),
                reopen=lambda: bool(bridge_obj.reopenSameGame()))
    return session.run_task(task_id, params).to_json()
