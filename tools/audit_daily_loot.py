"""Read-only verification of desktop or Android zero-ticket loot run logs."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
from statistics import median


def _clock(text):
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r"(\d{2}):([0-5]\d)\.(\d{3})", text or "")
    if not match:
        return None
    return int(match[1])*60 + int(match[2]) + int(match[3])/1000


def _nonnegative(value):
    return type(value) is int and value >= 0


def _balance_pair(report, coins, rounds=()):
    start, end = report.get("balance_before"), report.get("balance_after")
    breaks = report.get("wallet_breaks", [])
    rebases = report.get("wallet_rebases", [])
    if not isinstance(breaks, list) or not isinstance(rebases, list) or len(breaks) != len(rebases):
        return None
    if breaks:
        if report.get("conflict_detections") != len(breaks) or len(report.get("sessions") or []) <= len(breaks):
            return None
        total = [0, 0]
        offset = 0
        for boundary, proof in zip(breaks, rebases):
            if not isinstance(boundary, dict) or not isinstance(proof, dict):
                return None
            count = boundary.get("settled")
            baseline = boundary.get("baseline")
            if (not _nonnegative(count) or not offset <= count <= len(rounds)
                    or baseline != proof.get("wallet") or not isinstance(baseline, (list, tuple))
                    or len(baseline) != 2 or not all(_nonnegative(n) for n in baseline)):
                return None
            if count:
                segment = _balance_pair(dict(balance_before=start, balance_after=boundary.get("previous")),
                                        sum(r["gain"] for r in rounds[offset:count]))
                if segment is None:
                    return None
                total = [a+b for a,b in zip(total, segment)]
            start, offset = baseline, count
        last = _balance_pair(dict(balance_before=start, balance_after=end),
                             sum(r["gain"] for r in rounds[offset:]))
        return [a+b for a,b in zip(total,last)] if last is not None else None
    if not all(isinstance(pair, (list,tuple)) and len(pair) == 2
               and all(_nonnegative(value) for value in pair) for pair in (start,end)):
        return None
    delta = [n-m for n,m in zip(end,start)]
    # Separate rewards (e.g. Hall of Fame) are not part of the loot payout.
    return delta if delta[0] >= 0 and delta[1] >= coins else None


def audit(logs, *, expected=None, host=None):
    """Use the physical log order across resumes. A gallery preview is never a start."""
    errors, files, rounds = [], [], []
    starts = coins = rechecks = 0
    tapes = set()
    partial = False
    logs = list(logs)
    delta = None
    report = None
    if host is not None:
        report = host.get("report") or {}
        if (host.get("task_id") != "daily_loot" or host.get("ok") is not True
                or host.get("status") != "completed" or report.get("mode") != "race"
                or report.get("race_in_flight") is not False):
            errors.append("宿主没有完整的实车结算")
        if expected is None:
            expected = report.get("rounds_settled")
    if expected is not None and (not _nonnegative(expected) or not expected):
        errors.append("预期局数无效")
    names = []
    for log_number, source in enumerate(logs,1):
        path = Path(source)
        if path.is_dir():
            path = path/"events.jsonl"
        name = path.parent.name
        if name in names:
            errors.append("重复的战利品会话")
        names.append(name)
        raw = path.read_bytes()
        files.append(dict(session=name, sha256=sha256(raw).hexdigest()))
        ready = active = last = cycle = None
        evidence = {}
        sequence = ("loading_map","drive","time","hub_confirmed","tape","payout","settled")
        for line_no, line in enumerate(raw.splitlines(keepends=True), 1):
            if not line.endswith(b"\n"):
                partial = True
                break
            location = f"第{len(files)}份记录第{line_no}行"
            try:
                row = json.loads(line)
                kind = row["event"]
                elapsed = row["elapsed"]
                if (not isinstance(kind, str) or type(elapsed) not in (int, float)
                        or not isfinite(elapsed) or elapsed < 0):
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                errors.append(location+" · 记录损坏")
                continue
            if last is not None and elapsed < last:
                errors.append(location+" · 计时倒退")
            last = elapsed
            if kind == "cycle_start":
                ready, cycle = None, row
                if active is not None:
                    errors.append(location+" · 上一局没有结算")
            elif kind == "ready":
                ready = row
            elif kind == "tap" and row.get("action") == "start zero tickets":
                starts += 1
                if not cycle or not _nonnegative(cycle.get("round")) or not cycle["round"]:
                    errors.append(location+" · 缺少当局选车流程")
                cycle = None
                if active is not None or not ready or not _nonnegative(ready.get("fuel")) or not ready["fuel"]:
                    errors.append(location+" · 重复发车或缺少选车油量")
                active, ready, evidence = ready or {}, None, {}
            elif kind == "settlement_currency_recheck":
                rechecks += 1
            elif kind in sequence and (active is not None or kind != "hub_confirmed"):
                if active is None or kind in evidence:
                    errors.append(location+" · 缺少发车或重复阶段")
                    continue
                evidence[kind] = row
                if kind != "settled":
                    continue
                before, active = active, None
                if tuple(evidence) != sequence:
                    errors.append(location+" · 加载、驾驶、成绩或双帧结算缺失或顺序异常")
                    continue
                track, drive, timer, hub, tape, payout, end = evidence.values()
                track_name = f"{track.get('city')}/{track.get('track')}"
                if (track.get("source") != "loading_ocr" or track.get("conflict") is not False
                        or not track.get("city") or not track.get("track") or track_name != drive.get("track")):
                    errors.append(location+" · 加载读图与实际驾驶路线不符")
                if (drive.get("status") != "finished_race" or not _nonnegative(hub.get("reads"))
                        or hub["reads"] < 2 or before.get("car") != end.get("car")):
                    errors.append(location+" · 车辆、冲线或回到单项页未确认")
                time_result = _clock(end.get("race_time"))
                if (time_result is None or not isinstance(timer.get("seconds"), (int,float))
                        or abs(time_result - timer["seconds"]) > .0005):
                    errors.append(location+" · 赛后用时不符")
                tid = tape.get("tape_id")
                if tape.get("settled") is not True or not isinstance(tid, str) or not tid or tid in tapes:
                    errors.append(location+" · 驾驶记录未结算或重复")
                else:
                    tapes.add(tid)
                gain = payout.get("amount")
                if not _nonnegative(gain) or gain > 20000:
                    errors.append(location+" · 金币结算异常")
                    gain = 0
                coins += gain
                if (not _nonnegative(end.get("round")) or end["round"] != len(rounds)+1
                        or not _nonnegative(end.get("coins")) or end["coins"] != coins):
                    errors.append(location+" · 局次或累计金币不一致")
                metrics = [drive.get(k) for k in ("planned","actions","missed")]
                if not all(_nonnegative(n) for n in metrics):
                    errors.append(location+" · 驾驶统计不全")
                    metrics = [0,0,0]
                car = before.get("car")
                if not isinstance(car, str) or not car:
                    errors.append(location+" · 车型缺失")
                    car = None
                rounds.append(dict(index=len(rounds)+1,car=car,fuel=before.get("fuel"),
                                   route=track_name,time=end.get("race_time"),gain=gain,elapsed=elapsed,
                                   cycle_seconds=end.get("cycle_elapsed_s"),planned=metrics[0],
                                   actions=metrics[1],missed=metrics[2]))
        if active is not None and log_number < len(logs):
            errors.append("有未完成的发车就切换了会话")
    if not files:
        errors.append("没有会话")
    if expected is not None and (partial or starts != len(rounds) or expected != len(rounds)):
        errors.append("实车、回执或要求的局数不一致")
    if report is not None:
        delta = _balance_pair(report, coins, rounds)
        if delta is None:
            errors.append("宿主余额缺失、下降或小于本次收益")
        if (report.get("sessions") != names or report.get("rounds_settled") != len(rounds)
                or report.get("coins_earned") != coins):
            errors.append("业务记录与宿主会话、局数或金币不一致")
    times = [r["cycle_seconds"] for r in rounds if isinstance(r["cycle_seconds"], (int,float))]
    return dict(consistent=not errors, verified=expected is not None and not errors,
                starts=starts, settled=len(rounds), in_flight=starts>len(rounds), partial=partial,
                coins=coins, wallet_delta=delta, currency_rechecks=rechecks, cars=dict(Counter(r["car"] for r in rounds)),
                routes=dict(Counter(r["route"] for r in rounds)), files=files, errors=errors,
                median_seconds=round(median(times),3) if times else None,
                **{k:sum(r[k] for r in rounds) for k in ("planned","actions","missed")}, rounds=rounds)


def main():
    parser = argparse.ArgumentParser(description="只读核对零票实车、逐局地图、驾驶动作和结算")
    parser.add_argument("logs", nargs="+", type=Path, help="按时间顺序传入业务会话目录或 events.jsonl")
    parser.add_argument("--expected", type=int, help="完成验收时要求的结算局数")
    parser.add_argument("--host", type=Path, help="本次子任务的宿主 JSON 回执")
    parser.add_argument("--detail", action="store_true", help="附上逐局记录")
    args = parser.parse_args()
    result = audit(args.logs, expected=args.expected, host=json.loads(args.host.read_bytes()) if args.host else None)
    if not args.detail:
        result.pop("rounds")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["consistent"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
