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
    full = (verified and session["status"] == "completed" and session["allow_start_race"] is True
            and starts == len(completed) == session["max_rounds"] and starts > 0)
    return dict(session=stats["session_id"], status=session["status"], target=session["max_rounds"],
                starts=starts, completed=len(completed), longest_completed_start_streak=longest,
                consistent_counts=verified, reached_target=full, phase_samples=len(traces),
                averages_s={k: round(mean(t[k] for t in traces), 2) for k in PHASES} if traces else None,
                blue_tokens={key: stats.get("blue_tokens_" + key) for key in ("start", "latest", "spent", "gained")},
                observed_decreases=stats.get("observed_decreases"), attempts=attempts)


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
    args = parser.parse_args()
    print(json.dumps(audit(args.session), ensure_ascii=False, indent=2))
