"""Chaquopy boundary for one credits attempt through the shared Android host."""
import json

from ma9_agent import android_host


def _clean(data):
    flags = ("pending", "pending_debit", "pending_charge", "refill_pending", "spending_conflict",
             "suspected_start", "race_in_flight", "cost_unconfirmed")
    return ("ticket_refill" not in data and "refill" not in data and data.get("ok", True) is True
            and all(data.get(key, False) is False for key in flags)
            and all(type(data.get(key, 0)) is int and data.get(key, 0) == 0
                    for key in ("blue_delta", "blue_spent", "blue_tokens_spent", "paid_used")))


def _consistent(data, cost):
    if (not _clean(data) or data.get("ledger_phase", "booked") not in ("booked", "settled", "SETTLED")
            or data.get("zero_ticket_verified", cost == 0) is not (cost == 0)
            or any(type(data.get(key, cost)) is not int or data.get(key, cost) != cost
                   for key in ("ticket_cost", "tickets_used"))):
        return False
    net = data.get("tickets_spent_net")
    if "tickets_spent_net" in data and (type(net) is not int or net not in (cost-1, cost)):
        return False
    if "tickets_before" not in data and "tickets_after" not in data:
        return True
    before, after = data.get("tickets_before"), data.get("tickets_after")
    return (type(before) is type(after) is int and cost <= before <= 10 and 0 <= after <= 10
            and before-after in (cost-1, cost) and (net is None or net == before-after))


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
    if (report["event"] != "credits" or report["mode"] != "race" or report["race_in_flight"] is not False
            or not _clean(report) or not isinstance(rows, list)
            or any(type(report.get(k, expected)) is not int or report.get(k, expected) != expected
                   for k in ("starts_sent", "rounds_settled", "completed_runs"))
            or not (len(rows) == report["rounds_settled"] == report["starts_sent"] == expected)):
        raise RuntimeError("金币赛发车与结算记录不一致")
    for row in rows:
        ticket_cost = row.get("ticket_cost")
        if (type(ticket_cost) is not int or ticket_cost not in (0, 1) or row.get("solo_finish") is not True
                or row.get("zero_ticket_verified") is not (ticket_cost == 0)
                or not _consistent(row, ticket_cost) or not _consistent(report, ticket_cost)
                or any(row[key] != report[key] for key in ("ledger_phase", "tickets_before", "tickets_after",
                                                           "tickets_spent_net") if key in row and key in report)):
            raise RuntimeError("金币赛票价未确认")
    return raw
