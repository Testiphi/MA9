"""Read-only diagnostic, zero-spend ledger, and earnings aggregator for the MA9 dashboard.

Aggregates ``starts.jsonl``, ``journal.jsonl``, ``board.json``, ``account.json``,
``mp_status.json``, ``player-stop.json``, ``override_status``, and environment checks
into a desensitized JSON payload for ``status_server`` (Desktop browser & Android WebView).
Contains zero ``maa``, ``android_host``, ``runtime_action``, or legacy workflow imports.
"""
from __future__ import annotations

from datetime import datetime
import json
from math import isfinite
from pathlib import Path
import re
import time
from typing import Any, Mapping

from .dashboard_diag import build_diagnostics, human_stop_advice, read_json_dict
from .ledger import BOOKED, CERTAIN, CLOSED, RESERVED, UNCREDITED, UNRESOLVED
from .recovery import day_start, game_day
from .resource_pack import override_status

DEFAULT_GRAY_MODES: dict[str, bool] = {
    "multiplayer": True,
    "daily_loot": True,
    "daily_events": True,
}

MODE_LABELS_ZH: Mapping[str, str] = {
    "daily.loot": "车辆战利品",
    "classic": "多人上",
    "series.trial": "多人中",
    "series.weekend": "多人右",
    "daily.cups": "杯赛 / 寻车",
    "daily.hunt": "杯赛 / 寻车",
    "daily.hunt_native": "寻车",
    "daily.condition": "条件赛",
}

PHASE_LABELS_ZH: Mapping[str, str] = {
    "idle": "待命就绪",
    "begin": "导航与选车中",
    "start_attempt": "发车安全门禁复核",
    "start_sent": "已发车 · 匹配等待",
    "race_entered": "自动驾驶比赛中",
    "finished_race": "赛后结算核账",
    "return_candidate": "核对返回页面",
    "completed": "本批任务已完成",
    "stopped": "已按指令安全停止",
    "stopped_target_reached": "已达目标自动收尾",
    "stopped_popup_guard": "安全门禁拦截停机",
    "cooldown": "顶号保护冷却休息中",
}

STATE_TO_PHASE: Mapping[str, str] = {
    "approach": "begin",
    "gallery_seek": "begin",
    "hub": "begin",
    "lobby": "begin",
    "choose": "begin",
    "ready": "begin",
    "launch": "start_attempt",
    "matching": "start_sent",
    "drive": "race_entered",
    "play": "race_entered",
    "settle": "finished_race",
    "collect": "finished_race",
    "reconcile": "return_candidate",
}


def _tail_jsonl(path: Path, max_bytes: int = 262_144) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                fh.readline()
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
            if isinstance(item, dict):
                rows.append(item)
        except ValueError:
            continue
    return rows


def _read_engine_gray(data_root: Path) -> dict[str, Any]:
    doc = read_json_dict(data_root / "config/engine_gray.json")
    if not doc:
        return {"enabled": True, "modes": dict(DEFAULT_GRAY_MODES)}
    enabled = doc.get("enabled") is True
    raw_modes = doc.get("modes") if isinstance(doc.get("modes"), Mapping) else {}
    modes = {
        k: (bool(raw_modes[k]) if k in raw_modes else v) if enabled else False
        for k, v in DEFAULT_GRAY_MODES.items()
    }
    return {"enabled": enabled, "modes": modes}


def _load_raw_ledger_entries(starts_path: Path) -> tuple[dict[int, dict[str, Any]], bool]:
    entries: dict[int, dict[str, Any]] = {}
    if not starts_path.is_file():
        return entries, False
    try:
        raw_lines = starts_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return entries, True
    damaged = False
    for idx, line in enumerate(raw_lines):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            damaged = True
            continue
        if idx == 0 and set(row) in ({"carried"}, {"carried", "carried_unknown"}):
            continue
        eid = row.get("id")
        if type(eid) is int:
            entries[eid] = row
        else:
            damaged = True
    return entries, damaged


def _booked_coins(facts: Mapping[str, Any]) -> int | None:
    """New solo receipts explicitly distinguish race earnings from the wallet's net change."""
    if facts.get("solo_finish") is True:
        coins = facts.get("coins")
        return coins if facts.get("coins_known") is True and type(coins) is int else None
    return int(facts.get("net") if type(facts.get("net")) is int else (facts.get("coins") or 0))


def _parse_ledger(starts_path: Path, today: str, now_ts: float | None = None) -> dict[str, Any]:
    now_ts = time.time() if now_ts is None else now_ts
    entries, damaged = _load_raw_ledger_entries(starts_path)
    by_mode = {
        k: {"label_zh": MODE_LABELS_ZH[k], "rounds": 0, "coins": 0}
        for k in ("daily.loot", "classic", "series.trial", "series.weekend", "daily.cups")
    }
    today_rounds = 0
    today_coins_net = 0
    unknown_coin_rounds = 0
    blue_delta = 0
    blue_drop_seen = False
    open_entry: dict[str, Any] | None = None

    for eid in sorted(entries):
        entry = entries[eid]
        phase = str(entry.get("phase") or "")
        if phase not in CLOSED and phase != RESERVED:
            open_entry = entry
        facts = entry.get("facts") if isinstance(entry.get("facts"), Mapping) else {}
        before = facts.get("before")
        after = facts.get("after")
        ts = float(entry.get("updated") or entry.get("opened") or 0.0)
        if (isinstance(before, list) and isinstance(after, list)
                and len(before) == 2 and len(after) == 2
                and all(type(x) is int for x in (*before, *after))):
            diff_blue = after[0] - before[0]
            if diff_blue < 0:
                blue_drop_seen = True
            if game_day(ts) == today:
                blue_delta += diff_blue
        if phase != BOOKED or ts > now_ts or game_day(ts) != today:
            continue
        job = str(entry.get("job") or "classic")
        bucket = "daily.cups" if job in ("daily.cups", "daily.hunt", "daily.hunt_native") else job
        coins = _booked_coins(facts)
        today_rounds += 1
        if coins is None:
            unknown_coin_rounds += 1
        else:
            today_coins_net += coins
        if bucket in by_mode:
            by_mode[bucket]["rounds"] += 1
            if coins is None:
                mode = by_mode[bucket]
                mode["unknown_coin_rounds"] = mode.get("unknown_coin_rounds", 0) + 1
            else:
                by_mode[bucket]["coins"] += coins

    return {
        "entries": entries,
        "damaged": damaged,
        "open_entry": open_entry,
        "by_mode": by_mode,
        "today_rounds": today_rounds,
        "today_coins_net": today_coins_net,
        "unknown_coin_rounds": unknown_coin_rounds,
        "blue_delta": blue_delta,
        "blue_drop_seen": blue_drop_seen,
    }


_BOUNDARY = re.compile(rb'"event"\s*:\s*"(job|job_end|end|campaign_end|idle|input_suspended|input_resumed)"')


def _run_events(folder, now):
    """The timeline tail is too short for a day. Decode only boundaries across journal rotation."""
    for name in ("journal.old.jsonl", "journal.jsonl"):
        try:
            with (folder / name).open("rb") as stream:
                for line in stream:
                    if not _BOUNDARY.search(line):
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    at = row.get("at") if isinstance(row, dict) else None
                    if type(at) in (int, float) and 0 < at <= now:
                        yield at, row.get("event"), row.get("seconds")
        except OSError:
            continue


def _estimate_coins_per_hour(folder, ledger, now):
    """Union jobs and confirmed race spans, then subtract waits even where a race overlaps."""
    midnight = day_start(now)
    edges = []

    def add(start, stop, *, wait=False):
        if (type(start) not in (int, float) or type(stop) not in (int, float)
                or not 0 < start < stop or not isfinite(stop)):
            return
        left, right = max(midnight, start), min(now, stop)
        if left < right:
            run_delta, wait_delta = (0, 1) if wait else (1, 0)
            edges.extend(((left, run_delta, wait_delta), (right, -run_delta, -wait_delta)))

    for entry in ledger["entries"].values():
        if entry.get("phase") in CERTAIN:
            add(entry.get("opened"), entry.get("updated"))
    job = ended = suspended = idle = None
    idle_until = now
    for at, event, seconds in _run_events(folder, now):
        if event in ("job", "job_end", "campaign_end"):
            # A chart end can precede job_end. Use it as a fallback if that boundary was lost.
            close = at if event == "job_end" else ended or (idle if event == "job" else at)
            add(job, close)
            add(suspended, at, wait=True)
            add(idle, min(at, idle_until), wait=True)
            job = at if event == "job" else None
            ended = suspended = idle = None
        elif event == "end":
            ended = at
        elif event == "input_suspended" and suspended is None:
            suspended = at
        elif event == "input_resumed":
            add(suspended, at, wait=True)
            suspended = None
        elif event == "idle":
            add(idle, min(at, idle_until), wait=True)
            idle = at
            idle_until = at + seconds if type(seconds) in (int, float) and seconds >= 0 else now
    add(job, ended or now)
    add(suspended, now, wait=True)
    add(idle, idle_until, wait=True)

    active = waiting = elapsed = 0
    previous = midnight
    for at, running_delta, wait_delta in sorted(edges):
        if active and not waiting:
            elapsed += at - previous
        active += running_delta
        waiting += wait_delta
        previous = at
    rate = ledger["today_coins_net"] / elapsed if elapsed else 0
    return dict(active_run_s=round(elapsed, 3), coins_per_min=round(rate * 60), coins_per_hour=round(rate * 3600))


def _summarize_journal(journal_rows: list[dict[str, Any]], mp_snap: Mapping[str, Any],
                       stop_doc: Mapping[str, Any], rest_until: float, now_ts: float) -> dict[str, Any]:
    active_mode = ""
    state_name = ""
    phase = str(mp_snap.get("phase") or "idle")
    last_code = str(stop_doc.get("reason") or "")
    last_fault = ""
    ocr_calls = 0
    ocr_skips = 0
    batch_rounds = int(mp_snap.get("matches_completed") or 0)

    for row in journal_rows:
        ev = str(row.get("event") or "")
        if ev == "job":
            active_mode = str(row.get("name") or active_mode)
            phase = "begin"
        elif ev == "state":
            state_name = str(row.get("name") or state_name)
            phase = STATE_TO_PHASE.get(state_name, phase)
        elif ev == "end":
            c, s = row.get("ocr_calls"), row.get("ocr_skips")
            if type(c) is int and type(s) is int:
                ocr_calls += c
                ocr_skips += s
            if row.get("kind") == "failed":
                last_code = str(row.get("result") or last_code)
                last_fault = str(row.get("fault") or "")
        elif ev == "veto":
            phase = "stopped_popup_guard"
            last_code = f"{row.get('page')}:{row.get('reason')}"
            last_fault = "spending"
        elif ev == "recover":
            last_code = str(row.get("reason") or last_code)
            last_fault = str(row.get("fault") or "")
        elif ev == "campaign_end":
            st = str(row.get("status") or "")
            phase = "completed" if st == "finished" else ("stopped" if st == "stopped" else "stopped_popup_guard")
            last_code = str(row.get("reason") or st)
            rounds_map = row.get("rounds")
            if isinstance(rounds_map, Mapping):
                batch_rounds = sum(int(v) for v in rounds_map.values() if type(v) is int)

    if rest_until > now_ts:
        phase = "cooldown"
        last_code = "account_in_use"
        last_fault = "session"

    total_obs = ocr_calls + ocr_skips
    skip_ratio = round(ocr_skips / total_obs, 3) if total_obs > 0 else 0.0
    return {
        "active_mode": active_mode or "idle",
        "state_name": state_name,
        "phase": phase,
        "batch_rounds": batch_rounds,
        "last_code": last_code or (phase if phase in ("completed", "stopped") else ""),
        "last_fault": last_fault,
        "ocr_perf": {"calls": ocr_calls, "skips": ocr_skips, "skip_ratio": skip_ratio},
    }


def _fmt_hms(ts: Any) -> str:
    if isinstance(ts, (int, float)) and ts > 0:
        return datetime.fromtimestamp(float(ts)).strftime("%H:%M:%S")
    return "--:--:--"


def _build_timeline(ledger_entries: Mapping[int, Mapping[str, Any]],
                    journal_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[tuple[float, dict[str, Any]]] = []
    for eid, entry in ledger_entries.items():
        phase = str(entry.get("phase") or "")
        ts = float(entry.get("updated") or entry.get("opened") or 0.0)
        job = str(entry.get("job") or "")
        mode_zh = MODE_LABELS_ZH.get(job, job or "未知模式")
        facts = entry.get("facts") if isinstance(entry.get("facts"), Mapping) else {}
        if phase == BOOKED:
            coins = _booked_coins(facts)
            status = "已完赛" if facts.get("solo_finish") is True else "已核账入库"
            if coins is None:
                detail = "本局比赛金币未确认"
            elif facts.get("solo_finish") is True:
                detail = f"比赛金币 +{coins:,}"
            else:
                detail = f"金币 +{coins:,} · 蓝币 0 消耗"
            items.append((ts, {
                "at": _fmt_hms(ts),
                "kind": "booked",
                "title_zh": f"#{eid} {mode_zh} · {status}",
                "detail_zh": detail,
            }))
        elif phase in (UNRESOLVED, UNCREDITED):
            items.append((ts, {
                "at": _fmt_hms(ts),
                "kind": "veto",
                "title_zh": f"#{eid} {mode_zh} · 上局待确认",
                "detail_zh": "请先确认游戏不在比赛后再处理",
            }))

    for row in journal_rows[-80:]:
        ev = str(row.get("event") or "")
        ts = float(row.get("at") or 0.0)
        if ev == "recover":
            _, r_zh, _ = human_stop_advice(str(row.get("reason") or ""), str(row.get("fault") or ""))
            items.append((ts, {
                "at": _fmt_hms(ts),
                "kind": "recover",
                "title_zh": "自动恢复页面",
                "detail_zh": r_zh[:32],
            }))
        elif ev == "veto":
            items.append((ts, {
                "at": _fmt_hms(ts),
                "kind": "veto",
                "title_zh": "拦截可疑消费画面",
                "detail_zh": "已自动阻止点击，蓝币 0 消耗",
            }))
        elif ev == "campaign_end":
            st = str(row.get("status") or "")
            st_zh = "正常完成" if st == "finished" else ("手动停止" if st == "stopped" else "安全暂停")
            _, r_zh, _ = human_stop_advice(str(row.get("reason") or st))
            items.append((ts, {
                "at": _fmt_hms(ts),
                "kind": "stop",
                "title_zh": f"本批结束 · {st_zh}",
                "detail_zh": r_zh[:36],
            }))

    items.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in items[:10]]


def _latest_mp_snapshot(debug_dir: Path) -> dict[str, Any]:
    candidates = (
        (debug_dir / "mp_status.json", "classic"),
        (debug_dir / "mp_trial/mp_status.json", "series.trial"),
        (debug_dir / "mp_weekend/mp_status.json", "series.weekend"),
    )
    found: list[tuple[int, Path, str]] = []
    for path, mode_key in candidates:
        if path.is_file():
            try:
                found.append((path.stat().st_mtime_ns, path, mode_key))
            except OSError:
                continue
    if not found:
        return {}
    found.sort(reverse=True)
    doc = read_json_dict(found[0][1])
    if doc:
        doc["_mode_key"] = found[0][2]
    return doc


def build_dashboard_snapshot(
    data_root: str | Path,
    *,
    bundle_root: str | Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Build the complete read-only, desensitized ``/api/dashboard`` JSON payload."""
    d_root = Path(data_root).resolve()
    b_root = Path(bundle_root).resolve() if bundle_root is not None else d_root
    now_ts = float(time.time() if now is None else now)
    today = game_day(now_ts)

    debug_dir = d_root / "debug"
    engine_dir = debug_dir / "engine"
    gray = _read_engine_gray(d_root)
    ov_status = override_status(d_root)
    ledger_info = _parse_ledger(engine_dir / "starts.jsonl", today, now_ts)
    journal_rows = _tail_jsonl(engine_dir / "journal.jsonl")
    mp_snap = _latest_mp_snapshot(debug_dir)
    stop_doc = read_json_dict(debug_dir / "player-stop.json")
    account_doc = read_json_dict(engine_dir / "account.json")
    rest_doc = account_doc.get("rest") if isinstance(account_doc.get("rest"), Mapping) else {}
    rest_until = float(rest_doc.get("until") or 0.0) if isinstance(rest_doc.get("until"), (int, float)) else 0.0

    j_sum = _summarize_journal(journal_rows, mp_snap, stop_doc, rest_until, now_ts)
    active_mode = j_sum["active_mode"]
    if active_mode == "idle" and mp_snap.get("_mode_key"):
        active_mode = str(mp_snap["_mode_key"])

    open_entry = ledger_info["open_entry"]
    if open_entry and open_entry.get("phase") == UNRESOLVED and not j_sum["last_code"]:
        j_sum["last_code"] = "unresolved"
        j_sum["last_fault"] = "start_unknown"

    blue_delta = int(ledger_info["blue_delta"])
    zero_spend_ok = (not ledger_info["blue_drop_seen"]) and blue_delta >= 0 and not ledger_info["damaged"]
    if not zero_spend_ok:
        blue_badge = "异常预警：检测到蓝币下降或账本损坏，请立即核对"
    elif blue_delta > 0:
        blue_badge = f"0 消耗已核账（免费净增 +{blue_delta}）"
    else:
        blue_badge = "0 消耗已核账"

    level_zh, reason_zh, next_step_zh = human_stop_advice(j_sum["last_code"], j_sum["last_fault"])
    phase = j_sum["phase"]
    batch_rounds = j_sum["batch_rounds"] or ledger_info["today_rounds"]
    efficiency = _estimate_coins_per_hour(engine_dir, ledger_info, now_ts)

    return {
        "generated_at": datetime.fromtimestamp(now_ts).isoformat(timespec="seconds"),
        "game_day": today,
        "engine_gray": gray,
        "summary": {
            "phase": phase,
            "phase_zh": PHASE_LABELS_ZH.get(phase, phase),
            "state_name": j_sum["state_name"] or "idle",
            "active_mode": active_mode,
            "active_mode_zh": MODE_LABELS_ZH.get(active_mode, "暂无运行任务" if active_mode == "idle" else active_mode),
            "today_rounds": ledger_info["today_rounds"],
            "batch_rounds": batch_rounds,
            "today_coins_net": ledger_info["today_coins_net"],
            "unknown_coin_rounds": ledger_info["unknown_coin_rounds"],
            "coins_known": ledger_info["unknown_coin_rounds"] == 0,
            **efficiency,
            "by_mode": ledger_info["by_mode"],
            "blue_tokens_delta": blue_delta,
            "zero_spend_verified": zero_spend_ok,
            "blue_badge_zh": blue_badge,
            "last_stop": {
                "code": j_sum["last_code"] or "ready",
                "level_zh": level_zh,
                "reason_zh": reason_zh,
                "next_step_zh": next_step_zh,
            },
        },
        "diagnostics": build_diagnostics(
            b_root, d_root, gray, ledger_info, ov_status, rest_until, now_ts
        ),
        "overrides": {
            "active": bool(ov_status.get("active")),
            "valid": bool(ov_status.get("valid", True)),
            "pack_version": str(ov_status.get("pack_version") or "builtin"),
            "created_at": str(ov_status.get("created_at") or ""),
            "file_count": int(ov_status.get("file_count") or 0),
            "warnings": list(ov_status.get("warnings") or ()),
        },
        "ocr_perf": j_sum["ocr_perf"],
        "timeline": _build_timeline(ledger_info["entries"], journal_rows),
    }


__all__ = [
    "MODE_LABELS_ZH",
    "PHASE_LABELS_ZH",
    "build_dashboard_snapshot",
]
