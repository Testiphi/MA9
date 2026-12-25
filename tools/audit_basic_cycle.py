"""Read-only audit of one local three-task run, including partially written runs."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from ma9_agent.basic_cycle import (
    FULL_SKIP_REASON, MANUAL_SKIP_REASON, confirmed_full_skip, confirmed_trial_selection_skip,
    rating_guard, rotation_policy, scope_for_exclusions,
)
from ma9_agent.cycle_policy import EMPTY_EVENT_STATUSES, classify_selection_outcome
from ma9_agent.mp_event_pool import Event
from ma9_agent.mp_event_screen import CLASSIC_LIMIT, LIMITS, TRIAL_TIERS

ORDER = ("classic", "trial", "daily_loot")
CAPS = {"classic": CLASSIC_LIMIT, "trial": LIMITS[Event.TRIAL]}


def report_index(folder):
    """Ignore unrelated tasks, no log text, names or chat content in the output."""
    index = {}
    for path in folder.glob("*.json"):
        try:
            row = json.loads(path.read_bytes())
        except ValueError:
            continue
        report = row.get("report") or {}
        if row.get("task_id") == "daily_loot":
            session = (report.get("sessions") or [Path(report.get("log_dir") or "").name])[0]
        elif row.get("task_id") == "multiplayer":
            session = report.get("session")
        else:
            continue
        if session:
            index.setdefault(session, []).append(row)
    return index


def _valid_wallet(value):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(type(n) is int and n >= 0 for n in value))


def _check_live(report, key, accepted, receipts, expect, *, expected_rounds=2):
    """Join session-level evidence to individual reservation/settlement pairs."""
    expect(report.get("mode") == "race", "实车模式不符")
    expect(bool(receipts) != accepted["skipped"], "实车跳过状态与逐局结算不符")
    if not receipts:
        expect(not report.get("start_attempted"), "跳过项已有发车操作")
        return
    start = receipts[0][0]
    end = receipts[-1][1]
    gain = sum(r["gain"] for _, r in receipts)
    expect(report.get("coins_earned") == gain if key == "daily_loot" else
           (report.get("stats") or {}).get("coins_earned") == gain, "宿主金币与逐局收益不符")
    if key == "daily_loot":
        expect(report.get("rounds_requested") == expected_rounds and not report.get("race_in_flight"),
               "战利品局数配置或在途状态不符")
        expect(report.get("balance_before") == start.get("wallet")
               and report.get("balance_after") == end.get("wallet"), "战利品起止余额不符")
        if report.get("wallet_rebases"):
            proofs = report["wallet_rebases"]
            boundaries = report.get("wallet_breaks")
            expect(isinstance(boundaries, list) and len(boundaries) == len(proofs) <= 2,
                   "缺少重连前后战利品余额")
            if isinstance(boundaries, list) and len(boundaries) == len(proofs):
                previous = -1
                for i, (boundary, proof) in enumerate(zip(boundaries, proofs)):
                    count = boundary.get("settled") if isinstance(boundary, dict) else None
                    if type(count) is not int or not 0 <= count < len(receipts):
                        expect(False, "重连时点与逐局核销不符")
                        continue
                    again = (i+1 < len(boundaries) and isinstance(boundaries[i+1], dict)
                             and boundaries[i+1].get("settled") == count)
                    expect(count >= previous and (not count or boundary.get("previous") == receipts[count-1][1]["wallet"])
                           and (count != previous or boundary.get("previous") == proofs[i-1]["wallet"])
                           and boundary.get("baseline") == proof.get("wallet")
                           and (again or proof.get("wallet") == receipts[count][0]["wallet"]),
                           "重连时点与逐局核销不符")
                    previous = count
        return

    stats = report.get("stats") or {}
    lobby = report.get("lobby") or {}
    post = report.get("post_lobby") or {}
    expect(report.get("start_attempted") is True and report.get("phase") == accepted.get("phase")
           and end.get("session") == accepted["session"], "多人会话或发车状态不符")
    placing = "placement_preview" in start
    league = TRIAL_TIERS[0] if placing else start["league"]
    # The host exports the visible shield separately from the driver's ranking.
    expect(lobby.get("league") == league and (stats.get("league_start") == "未排名" if placing
                                            else not lobby.get("unranked"))
           and all(lobby.get(k) == start.get(k) for k in ("rating","title"))
           and lobby.get("milestone_score") == start.get("milestone"), "多人赛前段位或里程碑不符")
    expect([stats.get("blue_tokens_start"),stats.get("coins_start")] == [start.get("blue"),start.get("coins")]
           and [stats.get("blue_tokens_latest"),stats.get("coins_latest")] == end.get("wallet"),
           "多人起止余额不符")
    after = end.get("after")
    if after:
        expect(report.get("post_rating_verified") is True
               and all(post.get(k) == after.get(k) for k in ("league","rating","title")),
               "多人赛后段位或评级不符")
        if end.get("reason") != "赛后分数不一致":
            expect(stats.get("rating_start") == start["rating"]
                   and stats.get("rating_latest") == after["rating"]
                   and stats.get("rating_delta") == end.get("delta") == report.get("rating_delta"),
                   "多人评级变化与宿主不符")
    else:
        expect(end.get("reason") == ("首次定级未确认" if placing else "评级未确认"), "未知评级未按项停止")


def _check_trial_skip(debug_root, report):
    """Compare a skipped dispatch against the original, zero-start car survey."""
    session = report["session"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session):
        return False
    base = (debug_root / "mp_trial" / "sessions").resolve()
    path = (base / session / "summary.json").resolve()
    if path.parent.parent != base or path.parent.name != session:
        return False
    raw = json.loads(path.read_bytes())
    stats = raw["stats"]
    row, = raw["rounds"]
    if (raw["status"] != report["phase"] or raw.get("diagnostics") or stats["session_id"] != session
            or any(type(stats[k]) is not int or stats[k] for k in ("start_operations", "matches_completed"))
            or any(row.get(k) for k in ("start_attempted", "start_sent", "entered", "settled", "purchase_guard"))):
        return False
    verdict = classify_selection_outcome("trial", raw["status"], row)
    return bool(verdict and verdict.switch_item_eligible and verdict.to_dict() == report["availability"])


def _check_records(debug_root, host, key, receipts):
    """Read only the actual session directories named by the corresponding host."""
    if __package__:
        from .audit_daily_loot import audit as check_loot
        from .mp_session_audit import audit as check_mp
    else:
        from audit_daily_loot import audit as check_loot
        from mp_session_audit import audit as check_mp

    def folder(name):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name):
            raise ValueError("会话编号无效")
        parent = {"classic":"sessions", "trial":"mp_trial/sessions", "daily_loot":"daily_loot"}[key]
        base = (debug_root/parent).resolve()
        actual = (base/name).resolve()
        if actual.parent != base:
            raise ValueError("会话路径越界")
        return actual

    report = host["report"]
    if key == "daily_loot":
        paths = [folder(n) for n in report["sessions"]]
        log = check_loot(paths, host=host, expected=len(receipts))
        if not log["verified"] or [v["gain"] for v in log["rounds"]] != [r["gain"] for _,r in receipts]:
            raise ValueError("战利品逐局记录不符")
        return {k:log[k] for k in ("files","routes","planned","actions","missed","currency_rechecks")}
    log = check_mp(folder(report["session"]))
    amounts = log["blue_tokens"]
    stats = report["stats"]
    matches = [v for v in log["attempts"] if v["complete"]]
    if (not log["reached_target"] or log["starts"] != len(matches) or len(matches) != 1
            or amounts["spent"] != 0 or log["observed_decreases"] != 0
            or amounts["start"] != stats.get("blue_tokens_start")
            or amounts["latest"] != stats.get("blue_tokens_latest")
            or log["coin_balances"] != [stats.get(k) for k in ("coins_start", "coins_latest", "coins_earned")]):
        raise ValueError("多人回执与实车记录不符")
    before, settled = receipts[0]
    match = matches[0]
    if "placement_preview" in before:
        actual, = [json.loads(line) for line in (folder(report["session"])/"rounds.jsonl").read_bytes().splitlines()]
        intro = actual["lobby"]
        if (actual["player_league"] != "未排名" or intro["unranked"] is not True or intro["rating"] is not None
                or intro["league"] != TRIAL_TIERS[0] or intro["milestone_score"] != 0
                or intro["title"] != Event.TRIAL.value):
            raise ValueError("首次定级原始记录不符")
    if (match["model"] != before["model"]
            or (settled.get("after") and match["rating_after"] != settled["after"]["rating"])):
        raise ValueError("多人车型或赛后评级与轮转记录不符")
    return dict(summary_sha256=log["summary_sha256"],track=match["track"],rank=match["rank"])


def _placement_bound(folder, summary, before, elapsed, runs):
    """A desktop first ranking has no numerical baseline. Verify its single-use receipt."""
    sid = before.get("placement_preview")
    if (not isinstance(sid, str) or not re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{8}", sid)
            or summary.get("kind") != "once" or summary.get("duration") != 0
            or before.get("title") != Event.TRIAL.value or before.get("milestone") != 0
            or before.get("league") != "未排名" or before.get("rating") is not None):
        return False
    try:
        marker = json.loads((folder.parent/"trial_placement_used.json").read_bytes())
        check = folder.parent/sid
        first = json.loads((check/"summary.json").read_bytes())
        events = [json.loads(line) for line in (check/"events.jsonl").read_bytes().splitlines()]
        matches = [v for v in events if v["event"] == "accepted" and v.get("key") == "trial"]
        if (marker != dict(preview=sid, worker=folder.name, started=summary["started"])
                or folder.name != summary["session"] or first["session"] != sid or first["kind"] != "check"
                or first["state"] != "completed" or first["rotations"] != 1 or any(first["races"].values())
                or first["stopped"].get("trial") != "首局未排名，缺少赛前评级"
                or not 0 <= summary["started"] - first["started"] <= 1800 - elapsed
                or any(v["event"] == "reserve" for v in events) or len(matches) != 1
                or not matches[0]["skipped"] or matches[0]["phase"] != "unranked_preview"):
            return False
        if runs is not None:
            host, = runs.get(matches[0]["session"], [])
            report = host["report"]
            entry = report["selection_verified"]
            if (not host["ok"] or host["status"] != "skipped" or host["task_id"] != "multiplayer"
                    or report["phase"] != "unranked_preview" or report["event"] != "trial"
                    or report["mode"] != "preview" or report.get("start_attempted")
                    or report["stats"].get("start_operations", 0) != 0
                    or not all(entry[k] == before[k] for k in (
                        "league","rating","title","milestone","model","performance","blue","fuel","capacity"))):
                return False
        return True
    except (KeyError, OSError, TypeError, ValueError):
        return False


def audit(folder, *, reports=None, debug_root=None):
    summary = json.loads((folder/"summary.json").read_bytes())
    raw = (folder/"events.jsonl").read_bytes()
    events = [json.loads(line) for line in raw.splitlines(keepends=True) if line.endswith(b"\n")]
    errors, protections, ratings, accepted = [], {}, [], set()
    runs = report_index(reports) if reports else None
    current = Counter()
    totals = Counter()
    starts = Counter()
    laps = full = coins = 0
    wallet = first_wallet = active = pending = None
    disconnected = 0.
    rebased = False
    refresh_day = refresh_at = None
    segment_start = None
    prior_delta = [0, 0]
    task_rebases = []
    receipts = []
    confirmed_sessions = 0
    accepted_skips = Counter()
    resolved = Counter()
    business = {}
    if debug_root is not None and runs is None:
        errors.append("核对业务日志须同时提供宿主报告")
    gains = Counter()
    income = dict(coins=0, blue_tokens=0, race_coins=0, extra_coins=0, unclassified_coins=0)
    elapsed = -1
    latest = dict(summary.get("initial") or {})
    cap = summary.get("duration", 0)
    target_races = summary.get("target_races")
    # Older sessions had no scope. A new session must agree in all three
    # places: request, exclusions registered before dispatch, and summary.
    scoped = "scope" in summary or any("scope" in e for e in events if e.get("event") == "begin")
    scope = summary.get("scope")
    versioned = "rotation_policy" in summary or any(
        "rotation_policy" in row for row in events if row.get("event") == "begin"
    )
    order = summary.get("rotation_policy") if versioned else "round_robin"
    prioritize = order == "trial_milestone"
    last_trial_score = None
    exclusions = set()
    dispatched = False
    preview = summary["kind"] in ("preview", "check")
    audited_preview = False
    finished = False
    index = 0
    dispatched_rounds = 1

    def expect(ok, reason):
        if not ok:
            errors.append(f"{number} 行 · {reason}")

    def observe(value):
        nonlocal wallet, first_wallet, segment_start
        if not _valid_wallet(value):
            errors.append(f"{number} 行 · 余额缺失")
        else:
            expect(wallet is None or all(x >= y for x,y in zip(value,wallet)), "余额减少")
            if first_wallet is None:
                first_wallet = value
            if segment_start is None:
                segment_start = value
            wallet = value

    number = 0
    for number, row in enumerate(events, 1):
        kind, key = row["event"], row.get("key")
        expect(not finished and row["elapsed"] >= elapsed, "时间倒退或结束后仍有新事件")
        elapsed = row["elapsed"]
        expect(row.get("lap") == laps+1, "轮次编号不连续")
        if kind == "begin":
            expect(number == 1 and row["duration"] == cap, "启动信息不一致")
            if scoped:
                expect(isinstance(scope, str) and row.get("scope") == scope, "启动与汇总的轮转范围不一致")
            if versioned:
                expect(order == row.get("rotation_policy") == rotation_policy(summary["kind"], scope),
                       "启动、汇总和选定范围的调度策略不符")
            if summary["kind"] == "test":
                expect(row.get("policy") == "60m" and cap == 7200 and set(latest) == set(CAPS)
                       and row.get("initial") == latest, "满分测试起始评级、重连或时长不符")
        elif kind == "dispatch":
            dispatched = True
            while index < len(ORDER) and ORDER[index] in protections:
                index += 1
            expect(not pending and not active and index < len(ORDER) and key == ORDER[index], "任务顺序不符")
            expect(key not in protections, "已经触发保护的项目被重发")
            mode = ("select" if key == "daily_loot" else "preview") if preview else "race"
            if mode == "race" and key == "daily_loot":
                expected_rounds = min(2, target_races - sum(totals.values())) if target_races is not None else 2
            else:
                expected_rounds = 1
            expect(row.get("mode") == mode and row.get("rounds") == expected_rounds,
                   "任务档位或下发局数不符")
            dispatched_rounds = expected_rounds
            pending = key
            receipts = []
            task_rebases = []
        elif kind == "daily_refresh":
            zone = timezone(timedelta(hours=8))
            start = summary.get("started", 0)
            day = datetime.fromtimestamp(start + elapsed, zone).date()
            boundary = datetime.combine(day, datetime.min.time(), zone).timestamp() + 300
            valid = (summary["kind"] == "regular" and pending == key == "daily_loot"
                     and active is None and not receipts and not task_rebases and refresh_day is None
                     and start < boundary <= start + elapsed + .001 and row.get("day") == day.isoformat()
                     and type(row.get("cards")) is int and row["cards"] >= 10 and _valid_wallet(row.get("wallet"))
                     and (wallet is None or wallet == row["wallet"]))
            expect(valid, "跨日重启缺少空闲、时间或缺卡凭据")
            if valid:
                refresh_day, refresh_at = day.isoformat(), elapsed
        elif kind == "wallet_rebase":
            gap = row.get("offline_seconds")
            refresh = row.get("source") == "daily_refresh"
            if refresh:
                eligible = (key == "daily_loot" and refresh_at is not None and row.get("day") == refresh_day
                            and type(gap) in (float, int) and abs(elapsed - refresh_at - gap) < .1)
            else:
                eligible = (not rebased and refresh_at is None and "source" not in row
                            and summary.get("reconnect") is True and summary["kind"] not in ("test", "preview")
                            and events[0].get("policy") in ("immediate", "30m", "60m"))
            valid = (eligible and key in ORDER and pending == key and active is None
                     and type(gap) in (float, int) and 0 <= gap <= elapsed - disconnected + .001
                     and _valid_wallet(row.get("wallet")))
            expect(valid, "重连分段缺少依据或存在未核销发车")
            if valid:
                if wallet is not None:
                    prior_delta = [n+end-start for n,end,start in zip(prior_delta,wallet,segment_start)]
                disconnected += gap
                if refresh:
                    refresh_at = None
                else:
                    rebased = True
                wallet = segment_start = None
                observe(row["wallet"])
                extra = dict(source="daily_refresh", day=refresh_day) if refresh else {}
                task_rebases.append(dict(wallet=wallet, offline_seconds=gap, **extra))
        elif kind == "reserve":
            expect(refresh_at is None, "刷新未确认就发车")
            expect(pending == key and active is None, "前次发车未完成")
            expect(not cap or elapsed <= cap, "超时仍有新发车请求")
            expect(target_races is None or sum(starts.values()) < target_races, "已达设定局数仍预留新局")
            expect(key not in protections and summary["kind"] not in ("preview","check"), "越权发车")
            expect(current[key] < dispatched_rounds, "超过本轮局数")
            starts[key] += 1
            active = row["before"]
            if key != "daily_loot":
                if "placement_preview" in active or active.get("rating") is None:
                    expect(key == "trial" and laps == 0 and starts[key] == 1
                           and _placement_bound(folder, summary, active, elapsed, runs), "首次定级授权或预演不符")
                previous = latest.get(key) or {}
                expect(all(previous.get(k) == active.get(k) for k in ("league","rating","title")), "赛前评级断档")
                score = active.get("milestone")
                if prioritize and key == "trial" and last_trial_score is not None:
                    expect(score == last_trial_score, "上局与本局的里程碑断档")
                expect(type(score) is int and key in CAPS and 0 <= score <= CAPS[key]
                       and (score == CAPS[key]) == (summary["kind"] == "test"), "满分例外或赛前里程碑不符")
                expect(type(active.get("fuel")) is int and type(active.get("capacity")) is int
                       and 0 < active["fuel"] <= active["capacity"], "发车前油量不符")
                observe([active.get("blue"),active.get("coins")])
            else:
                expect(active.get("index") == current[key]+1, "战利品发车序号不符")
                observe(active.get("wallet"))
        elif kind == "deadline":
            expect(active is not None and key == pending, "没有对应的到期发车")
            starts[key] -= 1
            active = None
        elif kind == "settled":
            expect(key == pending and active is not None, "没有可结算的发车")
            observe(row.get("wallet"))
            expect(type(row.get("gain")) is int and row["gain"] >= 0, "收益不明")
            if active is not None:
                receipts.append((active, row))
                if "income" in summary or "income" in row:
                    part = row.get("income")
                    start = active.get("wallet") if key == "daily_loot" else [active.get("blue"), active.get("coins")]
                    valid = (isinstance(part, dict) and part.keys() == income.keys()
                             and all(type(v) is int and v >= 0 for v in part.values())
                             and _valid_wallet(start) and _valid_wallet(row.get("wallet")))
                    expect(valid, "缺少逐局收益明细")
                    if valid:
                        expect(part["coins"] == row["wallet"][1]-start[1] ==
                               part["race_coins"]+part["extra_coins"]+part["unclassified_coins"]
                               and part["blue_tokens"] == row["wallet"][0]-start[0],
                               "逐局净收益与起止余额不符")
                        expect(part["race_coins"] <= row["gain"] and
                               part["unclassified_coins"] == (0 if part["race_coins"] else row["gain"]),
                               "比赛金币分项不符")
                        for field, value in part.items():
                            income[field] += value
            if key == "daily_loot" and active:
                expect(active.get("index") == row.get("index"), "战利品结算序号不符")
                if _valid_wallet(active.get("wallet")) and _valid_wallet(row.get("wallet")):
                    # A separately verified hall bonus may also have arrived.
                    expect(row["wallet"][1] - active["wallet"][1] >= row["gain"], "战利品收益超过实收")
            coins += row["gain"]
            gains[key] += row["gain"]
            totals[key] += 1
            current[key] += 1
            if key != "daily_loot":
                old,new = row["before"], row.get("after") or {}
                expect(old == active, "赛前凭据不一致")
                if type(old.get("coins")) is int and _valid_wallet(row.get("wallet")):
                    expect(row["wallet"][1] - old["coins"] == row["gain"], "多人收益与实收不符")
                placing = key == "trial" and "placement_preview" in old
                if placing:
                    known = (new.get("league") in TRIAL_TIERS and new.get("title") == Event.TRIAL.value
                             and type(new.get("rating")) is int and new["rating"] > 0)
                    reason = None if known else "首次定级未确认"
                    expect(row.get("delta") is None, "首次定级不可虚构分差")
                else:
                    reason = rating_guard(key, old, new)
                expect(not reason or row.get("reason") == reason, "未登记掉分或未知评级")
                if prioritize and key == "trial" and not row.get("reason"):
                    last_trial_score = row.get("post_milestone")
                    expect(type(last_trial_score) is int and type(old.get("milestone")) is int
                           and old["milestone"] <= last_trial_score <= CAPS[key], "赛后里程碑未核实")
                ratings.append(dict(lap=row["lap"], event=key, before=old["rating"], after=new.get("rating"),
                                    before_league=old.get("league"), league=new.get("league"), delta=row.get("delta"),
                                    session=row.get("session"), reason=row.get("reason")))
                if new:
                    if not placing:
                        expect(type(new.get("rating")) is int and type(old.get("rating")) is int
                               and row.get("delta") == new["rating"]-old["rating"], "逐局分差不一致")
                    latest[key] = new
            active = None
        elif kind == "protected_stop":
            if scoped and row["reason"] == MANUAL_SKIP_REASON:
                expect(not dispatched and key in CAPS and key not in protections, "指定跳过必须在首次调度前登记一次")
                if key in CAPS:
                    exclusions.add(key)
            if row["reason"] == FULL_SKIP_REASON:
                expect(key in CAPS and pending == key and not active and not receipts
                       and summary["kind"] in ("regular", "night"), "缺少本次满分检查")
            protections[key] = row["reason"]
        elif kind == "accepted":
            expect(active is None and pending == key, "子任务跨项或仍有未结算")
            expect(all(row["counts"][k]==totals[k] for k in ORDER), "累计局数不一致")
            session = row.get("session")
            if protections.get(key) == FULL_SKIP_REASON:
                expect(bool(session) and row["skipped"] and row.get("phase") == "stopped_target_reached"
                       and row.get("milestone") == CAPS.get(key), "满分停项的会话或分数不符")
            if row["skipped"]:
                accepted_skips[key] += 1
                if versioned and key == "trial" and row.get("phase") in EMPTY_EVENT_STATUSES:
                    expect(bool(session), "跳过多人中缺少车池会话")
                if prioritize and key == "trial" and key not in protections:
                    expect(row.get("phase") in EMPTY_EVENT_STATUSES or row.get("phase") in (
                        "cycle_deadline", "cycle_target_reached", "cycle_finish_requested"
                    ), "多人中跳过依据不足")
            if receipts and key != "daily_loot":
                expect(receipts[0][1].get("session") == session, "多人结算会话不符")
            if session:
                expect(session not in accepted, "会话重复记账")
                accepted.add(session)
                if runs is not None:
                    result = runs.get(session) or []
                    expect(len(result) == 1, "没有唯一的宿主报告")
                    if len(result) == 1:
                        host = result[0]
                        expect(host["report"].get("wallet_rebases", []) == task_rebases,
                               "重连基线与宿主回执不一致")
                        if any(proof.get("source") != "daily_refresh" for proof in task_rebases):
                            expect(host["report"].get("conflict_detections") == 1, "缺少顶号重连记录")
                        confirmed_sessions += 1
                        resolved[key] += current[key]
                        check_host(host, key, row["skipped"], summary["kind"], current[key], expect)
                        if versioned and key == "trial" and row.get("phase") in EMPTY_EVENT_STATUSES:
                            report = host["report"]
                            expect(row["skipped"] and row["phase"] == report.get("phase")
                                   and confirmed_trial_selection_skip(report)
                                   and row.get("availability") == report.get("availability"),
                                   "缺油或无合适车缺少零发车证据")
                            if debug_root is not None:
                                try:
                                    expect(_check_trial_skip(debug_root, report), "车池巡检与宿主跳过凭据不符")
                                except (ValueError, KeyError, OSError, TypeError, AttributeError, IndexError):
                                    expect(False, "车池巡检记录缺失或不完整")
                        if prioritize and key == "trial" and receipts:
                            expect(receipts[-1][1].get("post_milestone") ==
                                   (host["report"].get("post_lobby") or {}).get("milestone_score"),
                                   "赛后里程碑与宿主不符")
                        if protections.get(key) == FULL_SKIP_REASON:
                            expect(confirmed_full_skip(key, host["report"]), "满分停项缺少宿主凭据")
                        if preview:
                            entry = check_preview(host["report"], key, row, summary["kind"], expect)
                            if entry is not None:
                                observe([entry.get("blue"), entry.get("coins")])
                                audited_preview = True
                        else:
                            _check_live(host["report"], key, row, receipts, expect, expected_rounds=dispatched_rounds)
                            if debug_root is not None and receipts:
                                try:
                                    business[session] = _check_records(debug_root,host,key,receipts)
                                except (ValueError, TypeError, KeyError, AttributeError, OSError, IndexError):
                                    expect(False, f"{key} 业务会话缺失或与宿主不一致")
                            if key == "daily_loot" and not receipts and host["report"].get("balance_after") is not None:
                                observe(host["report"]["balance_after"])
            elif not row["skipped"]:
                expect(False, "缺少子任务会话")
            pending = None
            index += 1
            if prioritize and key == "trial" and not row["skipped"]:
                expect(len(receipts) == current[key] == 1, "多人优先须逐局核销")
                if receipts and receipts[-1][1].get("reason"):
                    expect(protections.get(key) == receipts[-1][1]["reason"], "赛后保护未停项")
                if key not in protections:
                    index += 1
        elif kind == "lap":
            expect(pending is None and not active and index==3, "未走完三项")
            expect(all(row["races"][k] == current[k] for k in ORDER), "轮内局数不一致")
            laps += 1
            full += tuple(current[k] for k in ORDER)==(1,1,2)
            current.clear()
            index = 0
        elif kind == "end":
            finished = True
            expect(row.get("completed") == (summary["state"]=="completed"), "结束状态不一致")
            expect(not row.get("completed") or (pending is None and active is None), "结束仍有任务")
            expect(row.get("counts") == {k:totals[k] for k in ORDER} and row.get("stopped") == protections,
                   "结束记录与实跑数或停项不符")
    number = len(events)
    expect(bool(events) and events[0]["event"] == "begin", "未找到轮转开头")
    for item in ratings:
        if item["reason"]:
            expect(protections.get(item["event"]) == item["reason"], "缺少保护停项")
    if scoped and (dispatched or summary.get("state") != "running"):
        expect(bool(events) and events[0].get("event") == "begin", "轮转范围缺少启动记录")
        expect(scope_for_exclusions(exclusions) == scope, "轮转范围与指定跳过的项目不一致")
        expect(not exclusions or summary["kind"] not in ("test", "preview"), "特批会话不能手动跳项")
    if summary.get("state") != "running":
        expect(finished and raw.endswith(b"\n"), "结束记录不完整")
        expect(summary.get("coins") == coins and summary.get("rotations") == laps
               and summary.get("full_rotations") == full, "汇总值和逐局记录不一致")
        if "income" in summary or any("income" in e for e in events):
            expect(summary.get("income") == income, "净收益汇总与逐局记录不一致")
        expect(all(summary["races"][k] == totals[k] for k in ORDER), "汇总局数不一致")
        expect(summary.get("stopped")==protections, "停项信息不一致")
        if summary["state"] == "completed":
            if preview and runs is not None:
                expect(audited_preview and wallet == summary.get("wallet"), "预演余额与汇总不一致")
            expect(
                not cap
                or elapsed >= cap
                or (target_races is not None and sum(totals.values()) == target_races)
                or summary.get("stop_category") == "graceful_finish",
                "未达到要求的时长",
            )
            expect(starts==totals, "发车与结算总数不一致")
            if not preview and runs is not None:
                expect(wallet == summary.get("wallet"), "汇总余额与最后一项不符")
                expect(totals == resolved, "仍有未核对的实车记录")
    delta = ([n+a-b for n,a,b in zip(prior_delta,wallet,segment_start)]
             if wallet and segment_start else None)
    online = max(0., elapsed - disconnected)
    expect(summary.get("daily_refresh") == refresh_day, "每日刷新记录不一致")
    expect(refresh_at is None or summary.get("state") != "completed", "刷新未确认就完成任务")
    if (rebased or refresh_day) and summary.get("state") == "completed" and runs is not None:
        stats = summary.get("online_wallet") or {}
        expect(stats.get("baseline") == segment_start and stats.get("net") == delta,
               "重连在线净额与汇总不一致")
    verified = runs is not None and summary.get("state") == "completed" and not errors and bool(accepted)
    return dict(session=summary["session"], state=summary["state"], scope=scope, elapsed=elapsed, duration=cap,
                **({"rotation_policy": order} if versioned else {}),
                online_seconds=round(online, 3), segment_start=segment_start,
                wallet_per_hour=[round(n*3600/online, 2) for n in delta] if delta and online >= 1 else None,
                target_races=target_races, total_settled=sum(totals.values()),
                stop_category=summary.get("stop_category"), stop_reason=summary.get("stop_reason"),
                task=pending, unsettled=bool(active), rotations=laps, full_rotations=full,
                races={k:totals[k] for k in ORDER}, coins=coins, wallet=wallet, ratings=ratings,
                income=income if "income" in summary else None,
                initial=summary.get("initial"), latest=latest, wallet_start=first_wallet, wallet_delta=delta,
                skipped={k:accepted_skips[k] for k in ORDER}, gains={k:gains[k] for k in ORDER},
                blocked=protections, sessions=len(accepted), reports=confirmed_sessions,
                business=business, errors=errors, consistent=not errors, verified=verified)


def check_preview(report, key, row, kind, expect):
    """Require the actual garage proof. Empty or skipped tasks cannot create a wallet."""
    if key == "daily_loot":
        entry = report.get("loot_selection") or {}
        expect(report.get("mode") == "select" and not row["skipped"] and not report.get("race_in_flight")
               and entry.get("car") and entry.get("tickets") == 0, "缺少零票预演证据")
    else:
        expect(report.get("mode") == "preview" and not report.get("start_attempted")
               and report.get("phase") == row.get("phase"), "预演模式或阶段不一致")
        if row["skipped"] and row["phase"] != "unranked_preview":
            expect(kind == "check", "满分预演缺少选车凭据")
            return None
        entry = report.get("selection_verified") or {}
        expect(entry.get("model") and entry.get("league") and type(entry.get("performance")) is int
               and entry["performance"] > 0 and type(entry.get("capacity")) is int
               and type(entry.get("fuel")) is int and entry["fuel"] <= entry["capacity"]
               and type(entry.get("milestone")) is int and entry["milestone"] == row.get("milestone"),
               "多人车型、油量或里程碑不符")
        if row["skipped"]:
            expect(kind == "check" and key == "trial" and entry.get("rating") is None
                   and entry.get("milestone") == 0 and entry.get("league") == "未排名", "未排名预演凭据不符")
        else:
            expect(type(entry.get("rating")) is int and entry["rating"] > 0, "预演评级缺失")
            if kind == "preview":
                expect(entry.get("milestone") == CAPS[key], "满分预演未满分")
    expect(type(entry.get("fuel")) is int and entry["fuel"] > 0, "预演缺少油量")
    return entry


def check_host(result,key,skipped,kind,n,expect):
    report = result["report"]
    expect(result.get("ok") is True and result.get("status") == ("skipped" if skipped else "completed"),
           "宿主状态未确认")
    if key == "daily_loot":
        expect(result["task_id"] == key and report.get("rounds_settled")==n and not report.get("race_in_flight"),
               "战利品宿主局数不符")
        if n:
            a,b = report.get("balance_before"),report.get("balance_after")
            expect(_valid_wallet(a) and _valid_wallet(b) and
                   (report.get("wallet_rebases") or (b[0]>=a[0] and b[1]>=a[1])), "战利品缺少结算余额")
    else:
        stats = report.get("stats") or {}
        expect(report.get("event")==key and result["task_id"]=="multiplayer", "多人项目不符")
        expect(stats.get("start_operations",0)==n, "多人发车次数不符")
        if n:
            expect(stats.get("matches_completed")==n and stats.get("blue_tokens_spent")==0 and
                   stats.get("balance_confidence")=="sampled", "多人缺少结算或零消费证据")
    if kind in ("check","preview") or skipped:
        expect(n==0, "预演或跳过期间发送了比赛")


def main():
    parser = argparse.ArgumentParser(description="只读核对三项轮转的逐局记录、停项和余额")
    parser.add_argument("folder",type=Path)
    parser.add_argument("--reports",type=Path,help="同一设备的宿主任务报告目录")
    parser.add_argument("--debug-root",type=Path,help="进一步核对同一设备的多人及战利品逐局记录")
    parser.add_argument("--require-complete",action="store_true",help="用于验收，缺少宿主回执、仍在运行或中止时返回失败")
    args = parser.parse_args()
    result = audit(args.folder,reports=args.reports,debug_root=args.debug_root)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0 if result["verified" if args.require_complete else "consistent"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
