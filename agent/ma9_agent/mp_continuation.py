"""Explicit continuation of a crashed daily run. No game inputs or account switching."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re

from .game_client import wake
from .mp_control import stopping
from .viewport import full_frame_roi
from .mp_stats import atomic_json, parse_top_bar_currencies


class Refused(Exception):
    pass


@contextmanager
def exclusive(folder: Path):
    """The OS releases this local lock even when the Agent crashes."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "mp.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Refused("已有多人任务运行或进度文件不可用，请先检查任务状态") from exc
        yield


def daily_binding(context, params, strategy):
    if (params.get("allow_start_race") is not True or params.get("max_rounds") != 10
            or params.get("fuel_policy") != "smart" or params.get("stop_rule") != "none"
            or params.get("car_selection_mode") != "smart_priority"
            or params.get("upload_race_tape_enabled") or params.get("player_league")
            or strategy.get("cross_page_priority") or stopping(context)):
        return None
    report = wake(context, inspect_only=True)
    if report["status"] != "inspected" or not report.get("foreground") or stopping(context):
        return None
    try:
        device = context.tasker.controller.uuid
    except (AttributeError, RuntimeError):
        return None
    if not isinstance(device, str) or not device.strip():
        return None
    # No raw hardware ID, port, login name or credentials are persisted here.
    payload = json.dumps([device, report["foreground"], params, strategy], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _read(folder, binding):
    if not binding:
        raise Refused("续跑需要原日常方案和原客户端，请回到多人上介绍页")
    pointer = json.loads((folder / "mp_active.json").read_bytes())
    sid = pointer["session_id"]
    if not isinstance(sid, str) or not re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{8}", sid):
        raise Refused("没有可续跑的日常任务")
    session = folder / "sessions" / sid
    state = json.loads((session / "progress.json").read_bytes())
    if (state["version"] != 1 or state["session_id"] != sid or state.get("binding") != binding
            or (session / "summary.json").exists() or state["phase"] not in ("settled", "preparing")
            or state.get("stop_reason") or state.get("reason") or state["consecutive_errors"] != 0
            or state.get("stop_rule") != "none" or state.get("fuel_policy") != "smart"):
        raise Refused("设备、渠道或配置不一致，或上次任务已停止。请核对运行记录")
    target, done, left, attempts, limit = (state[k] for k in (
        "target", "completed", "remaining", "attempt", "attempt_limit"))
    if (not all(type(v) is int for v in (target, done, left, attempts, limit, state["starts"]))
            or not 0 < done < target <= 10 or left != target - done or state["starts"] != done
            or not done <= attempts <= limit <= target + 2 * state["error_limit"]):
        raise Refused("上次任务计数不一致或已完成")
    # A start intent consumes the right to resume even if the click result was lost.
    events = [json.loads(line) for line in (session / "events.jsonl").read_bytes().splitlines()]
    rows = [json.loads(line) for line in (session / "rounds.jsonl").read_bytes().splitlines()]
    finished = [r for r in rows if r["status"] == "completed"]
    indices = [r["round"] for r in finished]
    if (not events or events[0]["event"] != "begin" or events[0]["target"] != target
            or events[0]["live"] is not True or len(finished) != done
            or any(e["event"] in ("finish", "exception") or (
                state["phase"] == "preparing" and e.get("attempt") == attempts
                and e["event"] in ("popup", "recovery")) for e in events)
            or any([e["attempt"] for e in events if e["event"] == kind] != indices
                   for kind in ("start_attempt", "start_sent"))
            or [r["round"] for r in rows] != list(range(1, attempts + int(state["phase"] == "settled")))
            or [r["round"] for r in rows if r.get("start_attempted") or r.get("start_sent")] != indices
            or any(r.get("stop_reason") or not all(r.get(k) is True for k in (
                "start_sent", "entered", "race_finished", "result_confirmed", "settled", "returned"))
                or not set(r["result_evidence"]).intersection({"result_screen", "settlement_ocr"})
                for r in finished)):
        raise Refused("上次开赛与结算证据不完整，禁止重复开赛")
    lobby = finished[-1].get("post_lobby") or {}
    if (type(lobby.get("rating")) is not int or not lobby.get("league")
            or type(state.get("blue_tokens_latest")) is not int):
        raise Refused("上次返回时的段位、评级或余额未确认")
    # The interrupted preparing step did not send input to start the race.
    allowance = limit - attempts + int(state["phase"] == "preparing")
    if allowance < left:
        raise Refused("上次任务的尝试次数已耗尽")
    return dict(parent=sid, remaining=left, attempt_limit=allowance,
                rating=lobby["rating"], league=lobby["league"], balance=state["blue_tokens_latest"])


def resume_plan(folder, binding):
    try:
        return _read(folder, binding)
    except (OSError, ValueError, AttributeError, KeyError, TypeError, IndexError) as exc:
        raise Refused("没有完整的日常续跑记录，请先核对上次任务") from exc


def verify_lobby(context, plan, root):
    from .common_popups import classify_common_popup
    from .mp_control import cancellable_sleep
    from .mp_runtime import (frame_of, ocr_roi, read_mp_lobby_status, _return_via_home,
                             _navigate_home_to_classic_intro)
    import time
    if stopping(context):
        raise Refused("已停止")
    frame = _return_via_home(context, root, frame_of(context), capture_fn=frame_of,
                             ocr_fn=ocr_roi, sleep=cancellable_sleep(context, time.sleep))
    if not stopping(context):
        _navigate_home_to_classic_intro(context, [])
    for _ in range(2):
        if stopping(context):
            raise Refused("已停止")
        frame = frame_of(context)
        if stopping(context):
            raise Refused("已停止")
        words = ocr_roi(context, frame, full_frame_roi(frame))
        lobby = read_mp_lobby_status(words, frame=frame, bundle_root=root)
        if (stopping(context) or classify_common_popup(words, frame=frame, allow_settlement=True)
                or not lobby.on_intro_screen or lobby.league is None or lobby.league.label != plan["league"]
                or lobby.rating != plan["rating"]
                or parse_top_bar_currencies(words, frame=frame)["blue_tokens"] != plan["balance"]):
            raise Refused("请确认原账号停在多人上介绍页，段位、评级和余额必须与上次一致")


def point_to_session(folder, sid):
    return atomic_json(folder / "mp_active.json", {"session_id": sid})
