package com.ma9.host.runtime

import org.json.JSONArray
import org.json.JSONObject

/** Additional vetoes only. Ticket contracts cannot authorize a price rejected by QueueResultProof. */
internal object SettlementSafety {
    // Mirrors engine/ledger.py NEXT keys. "uncredited" belongs to CLOSED.
    private val OPEN_LEDGER_PHASES = setOf(
        "reserved", "armed", "pressed", "accepted", "entered", "finished", "verified", "unresolved",
    )
    private val phaseKeys = listOf(
        "ledger_phase", "ledgerPhase", "start_ledger_phase", "startLedgerPhase", "start_ledger_state", "startLedgerState",
    )
    private val ledgerKeys = listOf("ledger", "start_ledger", "startLedger")
    private val exact = listOf("verifiedTicketCost", "verified_ticket_cost")
    private val ranges = listOf("verifiedTicketRange", "verified_ticket_range")
    private val deltas = listOf("blueTokensDelta", "blue_tokens_delta", "blue_delta")

    private fun nodes(value: Any?): Sequence<JSONObject> = sequence {
        when (value) {
            is JSONObject -> {
                yield(value)
                for (key in value.keys()) yieldAll(nodes(value.opt(key)))
            }
            is JSONArray -> for (i in 0 until value.length()) yieldAll(nodes(value.opt(i)))
        }
    }

    private fun openPhase(value: Any?) = (value as? String)?.trim()?.lowercase() in OPEN_LEDGER_PHASES

    fun pendingLedger(result: JSONObject): Boolean = nodes(result).any { node ->
        node.opt("race_in_flight") == true || node.opt("suspected_start") == true ||
            phaseKeys.any { openPhase(node.opt(it)) } || ledgerKeys.any ledgerKey@{ key ->
                val ledger = node.optJSONObject(key) ?: return@ledgerKey false
                openPhase(ledger.opt("phase")) || openPhase(ledger.opt("state")) ||
                    ledger.opt("open") == true || ledger.opt("in_flight") == true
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
        // Without an explicit contract, the existing per-mode gates are the authority.
        val unchecked = nodes(result).filter(::hasContract).toMutableSet()
        if (unchecked.isEmpty()) return true
        fun checkCost(cost: Int, node: JSONObject): Boolean {
            unchecked.remove(node)
            return acceptsCost(cost, node)
        }
        fun authorized(cost: Int) = checkCost(cost, report) && (result === report || checkCost(cost, result))
        fun receipt(row: JSONObject): Boolean {
            val sources = listOfNotNull(row, row.optJSONObject("settlement"))
            val costs = sources.flatMap { node ->
                listOf("ticket_cost", "tickets_used", "ticketCost", "ticketsUsed")
                    .filter(node::has).map { node.opt(it) as? Int ?: return false }
            }
            if (costs.isEmpty()) return sources.none { it !== report && hasContract(it) }
            val cost = costs.first()
            return costs.all { it == cost } && authorized(cost) && sources.all { checkCost(cost, it) }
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
        }
        // An explicit claim with no corresponding debit cannot establish a match.
        return unchecked.isEmpty()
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
            if (!node.isNull("blue_before") && !node.isNull("blue_after")) {
                val before = node.opt("blue_before") as? Int ?: return false
                val after = node.opt("blue_after") as? Int ?: return false
                if (before.toLong() - after > allowed) return false
            }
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
