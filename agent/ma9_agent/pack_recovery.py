"""Shared original-race classic pack recovery & deduplicated accounting.

Works identically on desktop MaaFramework and Android Chaquopy without importing ``maa``.
Strictly zero-start: only dismisses a verified late 3-card pack from a traceable original
race, checks 2-frame stable lobby return and rating guard, and records deduplicated
settlement with single-use anti-replay markers.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any, Callable, Mapping

import cv2
import numpy as np

from .common_popups import classify_common_popup
from .cycle_policy import ReceiptLedger, forbids_resend, race_lifecycle_state
from .device_port import StoragePaths
from .huawei_overlay import candidate as huawei_overlay_candidate
from .mp_classic_screen import read_mp_lobby_status
from .mp_control import click as _tap_control, stopping, wait_or_stop
from .mp_event_rewards import MilestoneCurrencies, _classic_receipt_page, classic_pack_target
from .mp_stats import atomic_json, parse_top_bar_currencies
from .selection_runtime import frame_of, ocr_roi, read_ocr_region
from .track_recognizer import mp_navigation_blocked
from .viewport import action_layout, full_frame_roi, layout_of_frame
from .vision import stable_control

_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
DEFAULT_RECOVERY_WINDOW_S = 1800.0


@dataclass(frozen=True)
class PendingClassicPack:
    """Verified traceable original-race evidence awaiting pack dismissal only."""

    mp_session: str
    session_dir: Path
    round_row: dict[str, Any]
    guard_frame_path: Path
    before_standing: dict[str, Any]
    blue_start: int
    coins_start: int
    coins_earned: int
    summary_sha256: str
    started_ts: float | None = None
    cycle_session: str | None = None
    cycle_sha256: str | None = None


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError(reason)


def _confined_session_dir(data_root: Path, mp_session: str) -> Path:
    _require(isinstance(mp_session, str) and bool(_SESSION_RE.fullmatch(mp_session)), "原局会话编号无效")
    base = (Path(data_root) / "debug" / "sessions").resolve()
    target = (base / mp_session).resolve()
    _require(target.parent == base and target.is_dir(), "未找到原局多人会话记录")
    return target


def _marker_paths(data_root: Path, mp_session: str) -> tuple[Path, Path, Path]:
    base = Path(data_root) / "debug" / "mp_pack_recovery"
    base.mkdir(parents=True, exist_ok=True)
    return (
        base / f"{mp_session}.continued",
        base / f"{mp_session}.settled",
        base / "ledger.json",
    )


def inspect_pending_classic_pack(
    data_root: Path,
    mp_session: str,
    *,
    cycle_session: str | None = None,
    now_ts: float | None = None,
    max_age_s: float = DEFAULT_RECOVERY_WINDOW_S,
) -> PendingClassicPack:
    """Validate traceable original-race records before touching any live frame.

    Enforces:
    - Single-use anti-replay check (`.continued` and `.settled` markers + ledger).
    - Suspected-start protection: refuses if `start_attempted` without confirmed
      `start_sent`, `entered`, `race_finished`, and `result_confirmed`.
    - Exact confinement of `guard_frame` inside the session directory.
    """
    session_dir = _confined_session_dir(data_root, mp_session)
    continued_marker, settled_marker, ledger_path = _marker_paths(data_root, mp_session)
    _require(not settled_marker.exists(), "pack_recovery_already_settled:原局卡包已完成续收，禁止重复记账")
    _require(not continued_marker.exists(), "pack_recovery_already_attempted:原局已尝试点继续，请人工核对勿重复点击")

    summary_path = session_dir / "summary.json"
    rounds_path = session_dir / "rounds.jsonl"
    _require(summary_path.is_file() and rounds_path.is_file(), "原局缺少 summary 或 rounds 记录")
    summary_raw = summary_path.read_bytes()
    summary = json.loads(summary_raw)
    stats = summary.get("stats") if isinstance(summary.get("stats"), Mapping) else summary
    _require(isinstance(stats, Mapping), "原局统计记录无效")

    started_ts = summary.get("started_at_ts") or stats.get("started_at_ts")
    if started_ts is None:
        try:
            # Parse session prefix YYYYMMDD-HHMMSS-<hex> as local timestamp when explicit ts absent.
            from datetime import datetime

            started_ts = datetime.strptime(mp_session[:15], "%Y%m%d-%H%M%S").timestamp()
        except ValueError:
            started_ts = None
    if started_ts is not None and max_age_s is not None:
        current_now = time.time() if now_ts is None else float(now_ts)
        _require(0 <= current_now - float(started_ts) <= float(max_age_s), "原局卡包记录已过期，未继续")

    lines = [line for line in rounds_path.read_bytes().splitlines() if line.strip()]
    _require(len(lines) == 1, "原局必须为单局未返回记录")
    row = json.loads(lines[0])
    _require(isinstance(row, dict), "原局局次记录无效")

    state = race_lifecycle_state(row)
    if row.get("start_attempted") is True and not (
        row.get("start_sent") is True
        and row.get("entered") is True
        and row.get("race_finished") is True
        and row.get("result_confirmed") is True
    ):
        raise RuntimeError("suspected_start_no_resend:原局疑似发车未确认完赛，禁止重发或续收")

    _require(
        state == "entered"
        and row.get("race_finished") is True
        and row.get("result_confirmed") is True
        and row.get("settled") is False
        and row.get("returned") is False
        and not row.get("purchase_guard")
        and row.get("status") == "stopped_popup_guard"
        and forbids_resend(row),
        "原局状态不符合卡包续收条件",
    )

    round_index = row.get("round", 1)
    _require(type(round_index) is int and round_index >= 1, "原局局号无效")
    ledger = ReceiptLedger.load(ledger_path)
    _require(not ledger.contains("classic", mp_session, round_index), "pack_recovery_already_settled:原局已在去重账本中")

    start_ops = stats.get("start_operations")
    completed = stats.get("matches_completed")
    blue_spent = stats.get("blue_tokens_spent")
    blue_decreases = stats.get("observed_decreases")
    blue_latest = stats.get("blue_tokens_latest")
    blue_start = stats.get("blue_tokens_start")
    coins_start = stats.get("coins_start")
    _require(
        start_ops == 1
        and completed == 0
        and blue_spent in (0, None)
        and blue_decreases in (0, None)
        and type(blue_start) is int
        and blue_start >= 0
        and (blue_latest is None or (type(blue_latest) is int and blue_latest >= blue_start))
        and type(coins_start) is int
        and coins_start >= 0,
        "原局发车次数或起止余额记录不符",
    )

    rewards = row.get("settlement_rewards") if isinstance(row.get("settlement_rewards"), Mapping) else {}
    coins_earned = rewards.get("coins_earned")
    _require(type(coins_earned) is int and coins_earned >= 0, "原局结算金币未确认")

    lobby = row.get("lobby") if isinstance(row.get("lobby"), Mapping) else {}
    _require(
        isinstance(lobby.get("league"), str)
        and bool(lobby["league"])
        and type(lobby.get("rating")) is int
        and lobby["rating"] > 0
        and type(lobby.get("milestone_score")) is int
        and lobby["milestone_score"] >= 0,
        "原局赛前段位、评级或里程碑缺失",
    )

    rel_guard = row.get("guard_frame")
    _require(isinstance(rel_guard, str) and bool(rel_guard.strip()), "原局缺少卡包留证截图")
    guard_path = (session_dir / rel_guard).resolve()
    _require(
        session_dir in guard_path.parents and guard_path.suffix.lower() == ".png" and guard_path.is_file(),
        "原局卡包留证截图路径无效或缺失",
    )

    before_standing = {
        "league": lobby["league"],
        "rating": lobby["rating"],
        "milestone": lobby["milestone_score"],
        "title": lobby.get("title"),
        "blue": blue_start,
        "coins": coins_start,
    }

    cycle_sha256 = None
    if cycle_session is not None:
        _require(isinstance(cycle_session, str) and bool(_SESSION_RE.fullmatch(cycle_session)), "关联轮转编号无效")
        cycle_base = (Path(data_root) / "debug" / "basic_cycle").resolve()
        cycle_file = (cycle_base / cycle_session / "summary.json").resolve()
        _require(cycle_file.parent.parent == cycle_base and cycle_file.is_file(), "未找到关联轮转摘要")
        cycle_raw = cycle_file.read_bytes()
        cycle_doc = json.loads(cycle_raw)
        active = cycle_doc.get("active_start") or {}
        _require(
            cycle_doc.get("state") == "aborted"
            and cycle_doc.get("pending") == "classic"
            and active.get("league") == before_standing["league"]
            and active.get("rating") == before_standing["rating"]
            and active.get("blue") == blue_start
            and active.get("coins") == coins_start,
            "关联轮转摘要与原局记录不一致",
        )
        cycle_sha256 = hashlib.sha256(cycle_raw).hexdigest()

    return PendingClassicPack(
        mp_session=mp_session,
        session_dir=session_dir,
        round_row=row,
        guard_frame_path=guard_path,
        before_standing=before_standing,
        blue_start=blue_start,
        coins_start=coins_start,
        coins_earned=coins_earned,
        summary_sha256=hashlib.sha256(summary_raw).hexdigest(),
        started_ts=float(started_ts) if started_ts is not None else None,
        cycle_session=cycle_session,
        cycle_sha256=cycle_sha256,
    )


def find_latest_pending_classic_pack(
    data_root: Path,
    *,
    now_ts: float | None = None,
    max_age_s: float = DEFAULT_RECOVERY_WINDOW_S,
) -> PendingClassicPack | None:
    """Find the most recent valid unrecovered classic pack session, if any."""
    base = Path(data_root) / "debug" / "sessions"
    if not base.is_dir():
        return None
    candidates = sorted((p for p in base.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
    for folder in candidates[:8]:
        try:
            return inspect_pending_classic_pack(data_root, folder.name, now_ts=now_ts, max_age_s=max_age_s)
        except RuntimeError:
            continue
    return None


def _carousel_stable_region(frame: np.ndarray) -> tuple[int, int, int, int]:
    """Scale the 3-card pack body anchor box across 720p and 1280x802 canvases."""
    layout = layout_of_frame(frame)
    x, y, w, h = layout.roi_xywh_to_canvas((0, 172, 802, 385), "center", v_anchor="center")
    fh, fw = frame.shape[:2]
    x = max(0, min(fw - 1, x))
    y = max(0, min(fh - 1, y))
    w = max(1, min(fw - x, w))
    h = max(1, min(fh - y, h))
    return (y, x, w, h)


def recover_original_classic_pack(
    context: Any,
    bundle_root: Path,
    data_root: Path,
    mp_session: str,
    *,
    cycle_session: str | None = None,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    read_region_fn: Callable[..., list[dict[str, Any]]] | None = None,
    tap_fn: Callable[[Any, int, int], bool] = _tap_control,
    sleep_fn: Callable[[float], None] | None = None,
    now_ts: float | None = None,
    max_age_s: float = DEFAULT_RECOVERY_WINDOW_S,
    poll_attempts: int = 16,
    poll_interval_s: float = 0.62,
) -> dict[str, Any]:
    """Safely finish one verified late 3-card pack after an original classic MP race.

    Guarantees:
    - Never invokes any start-race API (`starts == 0`).
    - Verifies original `guard_frame` and live frame both pass `_classic_receipt_page(..., carousel=True)`
      with identical card items and zero price/purchase/confirm vetoes.
    - Runs `classic_pack_target` (3-frame stationary check + all currency/confirm vetoes).
    - Writes single-use `.continued` marker BEFORE tapping Continue.
    - Confirms 2-frame identical lobby return, non-decreasing blue tokens, exact coin gain match,
      milestone non-regression, evaluates `rating_guard`, records deduplicated settlement in
      `ReceiptLedger`, and writes `.settled` marker.
    """
    from .basic_cycle import rating_guard

    pending = inspect_pending_classic_pack(
        data_root,
        mp_session,
        cycle_session=cycle_session,
        now_ts=now_ts,
        max_age_s=max_age_s,
    )
    continued_marker, settled_marker, ledger_path = _marker_paths(data_root, mp_session)
    _require(not getattr(context, "event_start_attempted", False), "存在未核实的发车状态，拒绝续收")

    storage = getattr(context, "storage", None)
    if storage is None:
        storage = (
            StoragePaths.desktop(bundle_root)
            if Path(bundle_root).resolve() == Path(data_root).resolve()
            else StoragePaths.android(bundle_root=bundle_root, data_root=data_root)
        )

    sleeper = sleep_fn or (lambda delay: wait_or_stop(context, delay))

    def check_stop() -> None:
        if stopping(context):
            raise RuntimeError("stopped")

    def snap(_ctx: Any = None) -> np.ndarray:
        check_stop()
        frame = capture_fn(context)
        _require(frame is not None and action_layout(frame) is not None, "卡包续收画面尺寸无效")
        _require(not huawei_overlay_candidate(frame), "检测到华为悬浮层，暂停卡包续收")
        return frame

    def see(frame: np.ndarray) -> tuple[list[dict[str, Any]], Any]:
        words = ocr_fn(context, frame, full_frame_roi(frame))
        det = classify_common_popup(words, frame=frame, allow_settlement=True)
        return words, det

    def brand_reader(img: np.ndarray, roi: tuple[int, int, int, int]) -> list[dict[str, Any]]:
        if read_region_fn is not None:
            return read_region_fn(img, roi, model="english_v4", only_rec=True)
        return read_ocr_region(context, img, roi, model="english_v4", only_rec=True)

    def score_reader(img: np.ndarray, roi: tuple[int, int, int, int], model: str) -> list[dict[str, Any]]:
        if read_region_fn is not None:
            return read_region_fn(img, roi, model=model, only_rec=True)
        return read_ocr_region(context, img, roi, model=model, only_rec=True)

    ref_raw = pending.guard_frame_path.read_bytes()
    ref_frame = cv2.imdecode(np.frombuffer(ref_raw, np.uint8), cv2.IMREAD_COLOR)
    _require(ref_frame is not None and action_layout(ref_frame) is not None, "原局卡包留证截图解码失败")

    live_frame = snap()
    _require(live_frame.shape[:2] == ref_frame.shape[:2], "当前画面尺寸与原局留证不一致")

    ref_words, ref_det = see(ref_frame)
    live_words, live_det = see(live_frame)
    def receipt(image, labels, det):
        return _classic_receipt_page(image, labels, det, storage=storage, carousel=True, read_brand=brand_reader,
                                     earned_currency=not pending.round_row.get("dynamic_reward_claimed"))
    old_page = receipt(ref_frame, ref_words, ref_det)
    cur_page = receipt(live_frame, live_words, live_det)
    _require(old_page is not None and cur_page is not None, "卡包页面未通过安全或目录核验")

    def _card_summary(payload: Any) -> list[str]:
        if isinstance(payload, MilestoneCurrencies):
            return [f"金币:{payload.coins}", *(f"蓝币:{v}" for v in payload.tokens)]
        if isinstance(payload, str):
            return [payload] if payload else []
        return [str(item[2]) for item in payload]

    old_cards = _card_summary(old_page[1])
    cur_cards = _card_summary(cur_page[1])
    _require(bool(old_cards) and old_cards == cur_cards, "当前卡包与原局留证内容不一致")
    _require(stable_control([ref_frame, live_frame], _carousel_stable_region(live_frame)), "卡包区域与原局留证不静止一致")

    currencies = cur_page[1] if isinstance(cur_page[1], MilestoneCurrencies) else None
    total_coins = pending.coins_earned + (currencies.coins if currencies else 0)
    evidence = {}
    target = classic_pack_target(
        context,
        pending.round_row,
        live_frame,
        live_words,
        live_det,
        capture_fn=snap,
        ocr_fn=ocr_fn,
        sleep=sleeper,
        read_brand=brand_reader,
        storage=storage,
        evidence=evidence,
    )
    _require(evidence.get("currencies") == currencies, "卡包奖励与原局留证不符")
    _require(target is not None and live_det is not None and target == live_det.target, "卡包继续按钮未通过三帧静止或防误触复核")
    check_stop()

    proof: dict[str, Any] = {
        "mode": "settle",
        "event": "classic",
        "session": pending.mp_session,
        "resumed_from": pending.mp_session,
        "round": pending.round_row.get("round", 1),
        "cycle_session": pending.cycle_session,
        "before": dict(pending.before_standing),
        "coins_earned": total_coins,
        "mp_summary_sha256": pending.summary_sha256,
        "cycle_sha256": pending.cycle_sha256,
        "receipt_cards": cur_cards,
        "target": list(target),
        "starts": 0,
    }

    if currencies:
        proof.update(race_coins=pending.coins_earned, reward_coins=currencies.coins,
                     reward_blue=sum(currencies.tokens))
    # Single-use anti-replay lock written BEFORE issuing the lone Continue tap.
    try:
        with continued_marker.open("x", encoding="utf-8") as handle:
            json.dump(proof, handle, ensure_ascii=False, indent=2)
    except FileExistsError as exc:
        raise RuntimeError("pack_recovery_already_attempted:原局已写入继续标记，禁止重复点击") from exc

    check_stop()
    _require(bool(tap_fn(context, int(target[0]), int(target[1]))), "卡包继续点击失败")
    _require(not getattr(context, "event_start_attempted", False), "续收过程意外触发发车标记")

    def sample_lobby(frame: np.ndarray, words: list[dict[str, Any]], det: Any) -> dict[str, Any] | None:
        if det or mp_navigation_blocked(frame, words):
            return None
        cur = parse_top_bar_currencies(words, frame=frame)
        intro = read_mp_lobby_status(words, frame=frame, bundle_root=storage.bundle_root, read_score=score_reader)
        if (
            intro.on_intro_screen
            and intro.rating
            and intro.league is not None
            and intro.milestone_score is not None
            and all(type(v) is int and v >= 0 for v in cur.values())
        ):
            return {
                "league": intro.league.label,
                "rating": intro.rating,
                "milestone": intro.milestone_score,
                "title": None,
                "blue": cur["blue_tokens"],
                "coins": cur["coins"],
            }
        return None

    prev_lobby: dict[str, Any] | None = None
    confirmed_after: dict[str, Any] | None = None
    for idx in range(max(2, int(poll_attempts))):
        sleeper(poll_interval_s)
        view = snap()
        words, det = see(view)
        now_lobby = sample_lobby(view, words, det)
        if now_lobby is not None and now_lobby == prev_lobby:
            confirmed_after = now_lobby
            break
        prev_lobby = now_lobby
        if det and idx >= 2:
            break

    _require(confirmed_after is not None, "卡包续收后未确认稳定返回多人首页，请人工核对")
    _require(
        confirmed_after["blue"] >= pending.blue_start
        and confirmed_after["coins"] - pending.coins_start == total_coins
        and (not currencies or currencies.matches(pending.blue_start, pending.coins_start, pending.coins_earned,
                                                   confirmed_after["blue"], confirmed_after["coins"]))
        and confirmed_after["milestone"] >= pending.before_standing["milestone"],
        "卡包续收后余额、金币到账或里程碑与原局不符",
    )
    _require(not getattr(context, "event_start_attempted", False), "续收后检测到非法发车状态")

    guard_reason = rating_guard("classic", pending.before_standing, confirmed_after)
    round_index = int(pending.round_row.get("round", 1))
    ledger = ReceiptLedger.load(ledger_path)
    recorded = ledger.record_once(
        "classic",
        pending.mp_session,
        round_index,
        total_coins,
        source="pack_recovery",
        extra={
            "rating_before": pending.before_standing["rating"],
            "rating_after": confirmed_after["rating"],
            "rating_guard": guard_reason,
            "receipt_cards": cur_cards,
        },
    )
    _require(recorded, "pack_recovery_already_settled:原局回执已在账本中，禁止重复记账")
    ledger.save(ledger_path)

    rating_delta = confirmed_after["rating"] - pending.before_standing["rating"]
    proof.update(
        after=confirmed_after,
        rating_delta=rating_delta,
        rating_guard_reason=guard_reason,
        dedup_recorded=True,
        dedup_key=ReceiptLedger.make_id("classic", pending.mp_session, round_index),
        stats={
            "session_id": pending.mp_session,
            "start_operations": 0,
            "matches_completed": 1,
            "blue_tokens_start": pending.blue_start,
            "blue_tokens_latest": confirmed_after["blue"],
            "blue_tokens_spent": 0,
            "coins_start": pending.coins_start,
            "coins_latest": confirmed_after["coins"],
            "coins_earned": total_coins,
            "rating_start": pending.before_standing["rating"],
            "rating_latest": confirmed_after["rating"],
            "rating_delta": rating_delta,
            "milestone_score_start": pending.before_standing["milestone"],
            "milestone_score_latest": confirmed_after["milestone"],
            "balance_confidence": "sampled",
        },
    )
    with settled_marker.open("x", encoding="utf-8") as handle:
        json.dump(proof, handle, ensure_ascii=False, indent=2)
    atomic_json(pending.session_dir / "pack_recovery_receipt.json", proof)
    return proof
