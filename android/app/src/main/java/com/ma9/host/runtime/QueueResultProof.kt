package com.ma9.host.runtime

import org.json.JSONArray
import org.json.JSONObject

/** Host safety checks apply before any skip, maintenance retry, settlement or queue advance. */
internal object QueueResultProof {
    private val pending = setOf("RESERVED", "ARMED", "PRESSED", "ENTERED", "UNCREDITED")
    private val exact = listOf("verifiedTicketCost", "verified_ticket_cost")
    private val ranges = listOf("verifiedTicketRange", "verified_ticket_range")
    private val deltas = listOf("blueTokensDelta", "blue_tokens_delta", "blue_delta")

    fun matches(task: String, params: JSONObject, report: JSONObject?, status: String): Boolean =
        report != null && violation(task, params, report) == null &&
            QueueReceiptSchema.matches(task, params, report, status)

    fun isRankRewardsRequest(task: String, params: JSONObject) = QueueReceiptSchema.isRankRewardsRequest(task, params)
    fun ticketStats(task: String, report: JSONObject) = QueueReceiptSchema.ticketStats(task, report)
    fun competitiveStats(task: String, report: JSONObject) = QueueReceiptSchema.competitiveStats(task, report)

    // A conflicting alias cannot be used to claim a shorter pass and schedule extra races.
    fun settled(report: JSONObject): Int? {
        val key = if (report.has("rounds_settled")) "rounds_settled" else "completed_runs"
        val count = report.opt(key) as? Int ?: return null
        return count.takeIf { !report.has("completed_runs") || report.opt("completed_runs") == it }
    }

    internal fun noPendingSpend(data: JSONObject): Boolean =
        !data.has("ticket_refill") && !data.has("refill") &&
            (data.isNull("blue_delta") || (data.opt("blue_delta") as? Int ?: -1) >= 0) &&
            listOf("pending", "pending_debit", "pending_charge", "refill_pending", "spending_conflict", "suspected_start",
                "race_in_flight").none { data.has(it) && data.opt(it) != false } &&
            listOf("paid_used", "blue_spent", "blue_tokens_spent").none { data.has(it) && data.opt(it) != 0 }

    private fun nodes(value: Any?): Sequence<JSONObject> = sequence {
        when (value) {
            is JSONObject -> {
                yield(value)
                for (key in value.keys()) yieldAll(nodes(value.opt(key)))
            }
            is JSONArray -> for (i in 0 until value.length()) yieldAll(nodes(value.opt(i)))
        }
    }

    fun pendingLedger(result: JSONObject): Boolean = nodes(result).any { node ->
        listOf("ledger_phase", "ledgerPhase", "startLedgerPhase", "start_ledger_phase", "startLedgerState",
            "start_ledger_state", "startLedger", "start_ledger", "phase", "terminal").any {
            (node.opt(it) as? String)?.trim()?.uppercase() in pending
        } || listOf("startLedger", "start_ledger", "ledger").any { key ->
            val ledger = node.optJSONObject(key)
            ledger?.optString("state")?.uppercase() in pending ||
                ledger?.optString("status")?.uppercase() in pending || ledger?.opt("pending") == true
        }
    }

    private fun hasContract(data: JSONObject) = exact.any(data::has) || ranges.any(data::has)

    private fun acceptsCost(cost: Int, data: JSONObject): Boolean {
        if (cost < 0 || exact.any { data.has(it) && data.opt(it) != cost }) return false
        for (key in ranges) {
            if (!data.has(key)) continue
            val range = data.opt(key)
            val (lo, hi) = when (range) {
                is JSONArray -> if (range.length() == 2) range.opt(0) to range.opt(1) else return false
                is JSONObject -> range.opt("min") to range.opt("max")
                else -> return false
            }
            if (lo !is Int || hi !is Int || lo < 0 || cost !in lo..hi) return false
        }
        return true
    }

    private fun ticketsValid(result: JSONObject, report: JSONObject): Boolean {
        var observed = false
        fun authorized(cost: Int) = acceptsCost(cost, report) && (result === report || acceptsCost(cost, result))
        fun receipt(row: JSONObject): Boolean {
            val sources = listOfNotNull(row, row.optJSONObject("settlement"))
            val costs = sources.flatMap { node ->
                listOf("ticket_cost", "tickets_used", "ticketCost", "ticketsUsed")
                    .filter(node::has).map { node.opt(it) as? Int ?: return false }
            }
            if (costs.isEmpty()) return sources.none { it !== report && hasContract(it) }
            observed = true
            val cost = costs.first()
            return costs.all { it == cost } && authorized(cost) && sources.all { acceptsCost(cost, it) }
        }
        if (!receipt(report)) return false
        for (key in listOf("ticket_reconciliations", "rounds", "receipts", "races")) {
            val rows = report.optJSONArray(key) ?: continue
            for (i in 0 until rows.length()) if (!receipt(rows.optJSONObject(i) ?: return false)) return false
        }
        val debits = report.optJSONArray("ticket_debits")
        if (debits != null) for (i in 0 until debits.length()) {
            val pair = debits.optJSONArray(i) ?: return false
            val before = pair.opt(0) as? Int ?: return false
            val after = pair.opt(1) as? Int ?: return false
            if (pair.length() != 2 || after !in 0..before || !authorized(before - after)) return false
            observed = true
        }
        return observed || (!hasContract(report) && !hasContract(result)) || settled(report) == 0
    }

    private fun blueSafe(result: JSONObject, report: JSONObject, grant: Int): Boolean {
        val refill = report.optJSONObject("ticket_refill")
        for (node in nodes(result)) {
            val allowed = if (node === report || node === refill || node === result) grant else 0
            for (key in deltas) {
                if (!node.isNull(key) && (node.opt(key) as? Int ?: return false) < -allowed) return false
            }
            for (key in listOf("blue_spent", "blue_tokens_spent")) {
                if (node.has(key) && (node.opt(key) as? Int ?: return false) !in 0..allowed) return false
            }
            val before = node.opt("blue_before") as? Int
            val after = node.opt("blue_after") as? Int
            if (before != null && after != null && before.toLong() - after > allowed) return false
        }
        return true
    }

    fun violation(task: String, params: JSONObject, result: JSONObject): String? {
        val report = result.optJSONObject("report") ?: result
        // Only an independently authorized, reconciled refill can account for a debit.
        val refill = report.optJSONObject("ticket_refill")
        val grant = if (refill != null && (result === report || result.opt("task_id") == task) &&
            TicketRefillPolicy.resultMatches(task, params, report)) refill.getInt("blue_spent") else 0
        return violation(result, report, grant)
    }

    fun safeWithoutSpend(report: JSONObject) = violation(report, report, 0) == null

    private fun violation(result: JSONObject, report: JSONObject, grant: Int): String? =
        when {
            !blueSafe(result, report, grant) -> "蓝币扣费异常，已安全停机，请核对余额"
            pendingLedger(result) -> "存在未结清的发车记录，请先核对结算"
            !ticketsValid(result, report) -> "本局扣票与引擎核验结果不符，已安全停机"
            else -> null
        }
}
