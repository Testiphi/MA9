"""Chaquopy boundary for one credits attempt through the shared Android host."""
import json

from ma9_agent import android_host


def run_chaquopy_task(bundle, data, task, params, bridge, cycle):
    opts = json.loads(params)
    if (cycle is not None or task != "daily_events" or opts.get("event") != "credits"
            or opts.get("mode") != "race" or type(opts.get("rounds")) is not int or opts["rounds"] != 1):
        raise ValueError("每日金币赛仅限现有票油 1 局")
    raw = android_host.run_chaquopy_task(bundle, data, task, params, bridge, cycle)
    result = json.loads(raw)
    if not result.get("ok"):
        return raw
    report = result["report"]
    rows = report["ticket_reconciliations"]
    expected = {"completed": 1, "skipped": 0}.get(result["status"])
    if (report["event"] != "credits" or report["mode"] != "race" or report["race_in_flight"]
            or not (len(rows) == report["rounds_settled"] == report["starts_sent"] == expected)):
        raise RuntimeError("金币赛发车与结算记录不一致")
    for row in rows:
        ticket_cost = row.get("ticket_cost")
        if (type(ticket_cost) is not int or ticket_cost not in (0, 1) or row.get("solo_finish") is not True
                or row.get("zero_ticket_verified") is not (ticket_cost == 0)):
            raise RuntimeError("金币赛票价未确认")
    return raw
