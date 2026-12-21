"""Read a single completed or interrupted MA9 multiplayer session, offline."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from statistics import mean


PHASES = ("prepare", "selection", "start_checks", "matching_loading", "in_race", "settlement")


def _route_metrics(row):
    # Compare adjacent visual commands in one race only, excluding strategy commands.
    commands = [e for e in (row.get("race_summary") or {}).get("control_events", [])
                if len(e) >= 5 and e[4] == "F" and e[2] in ("RL", "RR")]
    reversals = [b[0] - a[0] for a, b in zip(commands, commands[1:]) if a[2] != b[2]]
    return {"swipes": len(commands),
            "opposite_under_1600ms": sum(0 <= dt < 1600 for dt in reversals),
            "opposite_under_3000ms": sum(0 <= dt < 3000 for dt in reversals)}


def summarize(session):
    stats = session["stats"]
    completed, traces, attempts = [], [], []
    streak = longest = 0
    for r in session["rounds"]:
        ok = (r["status"] == "completed"
              and all(r.get(k) is True for k in ("start_sent", "entered", "race_finished",
                                                   "result_confirmed", "settled", "returned"))
              and bool(set(r.get("result_evidence", ())) & {"settlement_ocr", "result_screen"}))
        if ok:
            completed.append(r)
            if r.get("phases_s") and all(k in r["phases_s"] for k in PHASES):
                traces.append(r["phases_s"])
        if r.get("start_sent"):
            streak = streak + 1 if ok else 0
            longest = max(streak, longest)
        selection = r.get("selection") or {}
        performance = selection.get("performance") or {}
        reward = r.get("settlement_rewards") or {}
        attempts.append(dict(attempt=r["round"], status=r["status"], complete=ok, league=r.get("league"),
                             model=performance.get("model") or (selection.get("card") or {}).get("vehicle_title"),
                             track=(r.get("recognized_track") or {}).get("canonical_key"),
                             rank=reward.get("finish_rank"), coins=reward.get("coins_earned"),
                             rating_after=(r.get("post_lobby") or {}).get("rating"),
                             phases_s=r.get("phases_s"), visual_route=_route_metrics(r)))
    starts = sum(r.get("start_sent") is True for r in session["rounds"])
    verified = len(completed) == session["completed_rounds"] == stats["matches_completed"]
    # A milestone can be reached on the final settled race. An intro-only
    # stop or an earlier milestone does not satisfy a requested race count.
    reached = (session["status"] == "completed" or
               (session["status"] == "stopped_target_reached" and completed
                and completed[-1] is session["rounds"][-1] and session.get("stop_reason")
                and completed[-1].get("stop_reason") == session["stop_reason"]))
    full = (verified and bool(reached) and session["allow_start_race"] is True
            and starts == len(completed) == session["max_rounds"] and starts > 0)
    return dict(session=stats["session_id"], status=session["status"], target=session["max_rounds"],
                starts=starts, completed=len(completed), longest_completed_start_streak=longest,
                consistent_counts=verified, reached_target=full, phase_samples=len(traces),
                averages_s={k: round(mean(t[k] for t in traces), 2) for k in PHASES} if traces else None,
                blue_tokens={key: stats.get("blue_tokens_" + key) for key in ("start", "latest", "spent", "gained")},
                coin_balances=[stats.get(k) for k in ("coins_start", "coins_latest", "coins_earned")],
                observed_decreases=stats.get("observed_decreases"), attempts=attempts)


def review_progress(folder):
    """Reconcile one session before considering a restart. Never authorize input."""
    path = folder / "progress.json"
    raw = path.read_bytes()
    state = json.loads(raw)
    if state.get("version") != 1 or state.get("session_id") != folder.name:
        raise ValueError("进度与会话不匹配")
    fields = ("target", "completed", "remaining", "starts", "attempt", "attempt_limit",
              "consecutive_errors", "error_limit")
    if not all(type(state.get(k)) is int and state[k] >= 0 for k in fields):
        raise ValueError("进度计数缺失或无效")
    target, done, remaining, starts, attempt, limit, errors, budget = (state[k] for k in fields)
    if not (0 < target <= 9999 and done <= starts <= target and done + remaining == target
            and starts <= attempt <= limit <= target + 2 * budget and target <= limit and errors <= budget):
        raise ValueError("进度计数冲突")

    def lines(name):
        source = folder / name
        return [json.loads(line) for line in source.read_bytes().splitlines()] if source.exists() else []

    rows = lines("rounds.jsonl")
    events = lines("events.jsonl")
    if path.read_bytes() != raw:
        raise ValueError("运行进度正在更新，请稍后重试")
    phase = state["phase"]
    # A pending intent may already have reached the controller. Never display
    # the number of unfinished returns as a new allowance to start races.
    report = dict(session=folder.name, phase=phase, target=target, completed=done,
                  incomplete_cycles=remaining, starts_at_snapshot=starts, automatic_resume=False)
    if phase == "blocked" and state.get("reason") in (
            "stopped_popup_guard", "balance_decreased", "stopped"):
        message = {
            "stopped_popup_guard": "弹窗保护已停止，请人工核对当前页面与余额，勿直接重开",
            "balance_decreased": "余额下降，禁止继续开赛，请核对消费记录",
            "stopped": "任务已停止，不自动续跑",
        }[state["reason"]]
        return dict(report, decision="blocked", reason=state["reason"], message=message)
    if starts > done and state.get("result_confirmed") and not state.get("returned"):
        return dict(report, decision="check_return", message="已确认比赛结果，尚未确认返回，请先核对结算")
    if phase == "start_pending" or starts > done or (
            state.get("start_attempted") and not state.get("returned")):
        return dict(report, decision="check_race", message="可能已发车，请核对比赛或结算，勿重复开赛")
    if phase == "blocked":
        return dict(report, decision="blocked", reason=state.get("reason"), message="任务已停止，请先检查停止原因")
    if phase not in ("finished", "settled", "preparing", "recovering"):
        raise ValueError("未知进度阶段")
    if not events or events[0].get("event") != "begin" or events[0].get("live") is not True or (
            events[0].get("target") != target):
        raise ValueError("缺少同一任务的启动记录")
    sent = [e["attempt"] for e in events if e["event"] == "start_sent"]
    intents = [e["attempt"] for e in events if e["event"] == "start_attempt"]
    settled = [r["round"] for r in rows if r["status"] == "completed"]
    proof = summarize(dict(rounds=rows, status="interrupted", completed_rounds=done,
                           max_rounds=target, stats=dict(session_id=folder.name, matches_completed=done)))
    if (not proof["consistent_counts"] or proof["starts"] != done or sent != settled or intents != settled
            or [r["round"] for r in rows] != list(range(1, len(rows) + 1))
            or len(rows) != attempt - int(phase in ("preparing", "recovering"))):
        return dict(report, decision="conflict", message="进度、开赛记录与结算证据不一致，请人工核对")
    if phase == "finished" or not remaining or state.get("stop_reason"):
        return dict(report, decision="finished", message="任务已结束，无需续跑")
    if phase == "recovering" or attempt >= limit or (errors and errors >= budget):
        return dict(report, decision="review_recovery", message="请先核对异常恢复状态与重试次数")
    if any(e["event"] == "finish" for e in events) or (folder / "summary.json").exists():
        return dict(report, decision="conflict", message="该会话已生成结束记录，请核对")
    return dict(report, decision="verify_identity",
                message="已核对闭环进度，继续前仍需确认任务已退出、账号、设备与配置一致")


def audit(folder):
    summary = (folder / "summary.json").read_bytes()
    session = json.loads(summary)
    rows = [json.loads(line) for line in (folder / "rounds.jsonl").read_bytes().splitlines() if line.strip()]
    if rows != session["rounds"] or folder.name != session["stats"]["session_id"]:
        raise ValueError("session directory or recorded rounds do not match the summary")
    result = summarize(session)
    result["summary_sha256"] = hashlib.sha256(summary).hexdigest()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path, help="One debug/sessions/<session-id> directory")
    parser.add_argument("--progress", action="store_true", help="只读核对中断进度，不要求已有 summary.json")
    args = parser.parse_args()
    try:
        result = review_progress(args.session) if args.progress else audit(args.session)
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        parser.error(f"无法核对记录，请勿据此重复开赛。{exc}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
