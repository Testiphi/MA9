package com.ma9.host.runtime

import org.json.JSONObject

internal object QueueResultProof {
    // These checks may only veto a receipt. All mode-specific proofs below remain mandatory.
    fun pendingLedger(result: JSONObject) = SettlementSafety.pendingLedger(result)

    fun violation(task: String, params: JSONObject, result: JSONObject) =
        SettlementSafety.violation(task, params, result)

    fun safeWithoutSpend(report: JSONObject) = SettlementSafety.safeWithoutSpend(report)

    private val rankedStops = setOf(
        "stop_no_tickets", "stop_daily_done", "stop_saved_tickets", "stop_event_ended", "stop_unranked",
    )

    fun isRankRewardsRequest(task: String, params: JSONObject): Boolean =
        task == "daily_events" && params.length() == 3 && params.opt("event") == "rank_rewards" &&
            params.opt("mode") == "claim" && params.opt("rounds") == 0

    // A conflicting alias cannot be used to claim a shorter pass and schedule extra races.
    fun settled(report: JSONObject): Int? {
        val key = if (report.has("rounds_settled")) "rounds_settled" else "completed_runs"
        val count = report.opt(key) as? Int ?: return null
        return count.takeIf { !report.has("completed_runs") || report.opt("completed_runs") == it }
    }

    fun matches(task: String, params: JSONObject, report: JSONObject?, status: String): Boolean {
        if (!OverlayConfigStore.validHuntRank(task, params)) return false
        if (report == null || (report.opt("session") as? String).isNullOrBlank() ||
            report.opt("event") != params.opt("event") || report.opt("mode") != params.opt("mode") ||
            status !in setOf("completed", "skipped")) return false
        if (violation(task, params, report) != null) return false
        if (params.opt("event") == "rank_rewards" || params.opt("mode") == "claim") {
            return isRankRewardsRequest(task, params) && rankRewards(report, status)
        }
        if (task == "gauntlet") return gauntlet(params, report, status)
        if (report.opt("race_in_flight") != false) return false
        val mode = params.opt("mode")
        val starts = report.opt("starts_sent") as? Int ?: return false
        val settled = settled(report) ?: return false
        if (starts < 0 || settled < 0 || report.opt("suspected_start") == true) return false
        if (params.opt("event") == "credits") {
            if (task != "daily_events" || mode != "race" || params.opt("rounds") != 1 ||
                params.has("custom_rounds") || params.has("ticket_refill") || report.has("ticket_refill")) return false
            val rows = objectRows(report, "ticket_reconciliations") ?: return false
            if (status == "skipped") return starts == 0 && settled == 0 && rows.isEmpty() &&
                noPendingSpend(report) && (!report.has("cost_unconfirmed") || report.opt("cost_unconfirmed") == false)
            val row = rows.singleOrNull() ?: return false
            val cost = row.opt("ticket_cost") as? Int ?: return false
            val verified = cost in 0..1 && verifiedCredits(report, row, cost)
            return starts == 1 && settled == 1 && verified && row.opt("solo_finish") == true &&
                (row.opt("coins_known") == false || (row.opt("coins") as? Int ?: 0) > 0)
        }
        if (mode == "preview") return starts == 0 && settled == 0
        val limit = params.opt("rounds") as? Int ?: return false
        if (mode != "race" || !OverlayConfigStore.validRounds(limit) || (limit > 0 && maxOf(starts, settled) > limit)) return false
        if (params.has("custom_rounds")) {
            val custom = params.opt("custom_rounds") as? Int ?: return false
            if (limit != -1 || custom !in 1..999 || maxOf(starts, settled) > custom) return false
        }
        if (status == "skipped") {
            if (settled != 0) return false
            val rows = when (task) {
                "daily_events" -> report.optJSONArray("ticket_reconciliations")
                else -> report.optJSONArray("rounds")
            }
            return rows == null || rows.length() == 0
        }
        if (settled <= 0) return false
        return when (task) {
            "multiplayer" -> multiplayer(params, report)
            "daily_events" -> daily(params, report)
            "season_events" -> season(report)
            else -> false
        }
    }

    internal fun noPendingSpend(data: JSONObject): Boolean =
        !data.has("ticket_refill") && !data.has("refill") &&
            (data.isNull("blue_delta") || (data.opt("blue_delta") as? Int ?: -1) >= 0) &&
            listOf("pending", "pending_debit", "pending_charge", "refill_pending", "spending_conflict", "suspected_start",
                "race_in_flight").none { data.has(it) && data.opt(it) != false } &&
            listOf("paid_used", "blue_spent", "blue_tokens_spent").none { data.has(it) && data.opt(it) != 0 }

    private fun consistentMeter(data: JSONObject, cost: Int): Boolean {
        val net = data.opt("tickets_spent_net")
        if (data.has("tickets_spent_net") && (net !is Int || net !in (cost - 1)..cost)) return false
        if (!data.has("tickets_before") && !data.has("tickets_after")) return true
        val before = data.opt("tickets_before") as? Int ?: return false
        val after = data.opt("tickets_after") as? Int ?: return false
        return before in cost..10 && after in 0..10 && before - after in (cost - 1)..cost &&
            (net == null || net == before - after)
    }

    private fun verifiedCredits(report: JSONObject, row: JSONObject, cost: Int): Boolean {
        // Net debit alone cannot distinguish a free start from an in-race ticket regeneration.
        val proof = "zero_ticket_verified"
        if (cost == 0 && row.opt(proof) != true && report.opt(proof) != true) return false
        val phases = setOf("booked", "settled", "SETTLED")
        if (report.opt("rounds_settled") != 1 && row.opt("ledger_phase") !in phases &&
            report.opt("ledger_phase") !in phases) return false
        if (listOf("ledger_phase", "tickets_before", "tickets_after", "tickets_spent_net").any {
                row.has(it) && report.has(it) && row.opt(it) != report.opt(it)
            }) return false
        return listOf(report, row).all { data ->
            noPendingSpend(data) && (!data.has(proof) || data.opt(proof) == (cost == 0)) &&
                (!data.has("ledger_phase") || data.opt("ledger_phase") in phases) &&
                (!data.has("ok") || data.opt("ok") == true) &&
                (!data.has("blue_delta") || data.opt("blue_delta") == 0) &&
                listOf("ticket_cost", "tickets_used").none { data.has(it) && data.opt(it) != cost } &&
                (!data.has("cost_unconfirmed") || data.opt("cost_unconfirmed") == false) &&
                consistentMeter(data, cost)
        }
    }

    private fun rankRewards(report: JSONObject, status: String): Boolean {
        val claimed = report.opt("claimed") as? Int ?: return false
        if (report.opt("starts_sent") != 0 || report.opt("rounds_settled") != 0 ||
            report.opt("race_in_flight") != false || report.has("ticket_refill") || report.has("refill") ||
            (report.has("suspected_start") && report.opt("suspected_start") != false) ||
            (report.has("ticket_reconciliations") && report.optJSONArray("ticket_reconciliations")?.length() != 0)
        ) return false
        return if (status == "completed") claimed in 1..12 else claimed == 0
    }

    private fun multiplayer(params: JSONObject, report: JSONObject): Boolean {
        if (params.optBoolean("protect_rating") && report.opt("post_rating_verified") != true) return false
        val session = report.opt("session")
        val rows = objectRows(report, "rounds").orEmpty() + listOfNotNull(report.optJSONObject("stats"))
        return rows.none { it.has("session_id") && it.opt("session_id") != session }
    }

    private fun daily(params: JSONObject, report: JSONObject): Boolean {
        // The pre-start ticket price belongs to the action. Post-race digits are statistics.
        val allowed = when (params.opt("event")) {
            "hunt_rank" -> 2..2
            "hunt", "condition" -> 1..2
            else -> 1..1
        }
        return objectRows(report, "ticket_reconciliations").orEmpty().all { row ->
            (row.opt("ticket_cost") as? Int ?: -1) in allowed && row.opt("solo_finish") != false
        }
    }

    private fun season(report: JSONObject): Boolean {
        var previous = 0
        for (row in objectRows(report, "rounds").orEmpty()) {
            val id = row.opt("start_id") as? Int ?: return false
            val spent = row.optJSONObject("settlement")?.opt("tickets_used") as? Int ?: return false
            if (id <= previous || spent !in 0..2) return false
            previous = id
        }
        return true
    }

    private fun gauntlet(params: JSONObject, report: JSONObject, status: String): Boolean {
        if (params.opt("event") == "qualifier") {
            val times = report.optJSONArray("qualification_times_ms") ?: return false
            return status == "completed" && report.opt("hold_screen") == true &&
                report.opt("screen") == "qualification_results" && report.opt("submitted") == false &&
                times.length() == 5 && (0 until 5).all { (times.opt(it) as? Int ?: 0) > 0 }
        }
        if (params.opt("event") != "ranked" || report.opt("pending_challenge") != false) return false
        val completed = report.opt("completed_challenges") as? Int ?: return false
        if ((report.has("rounds_settled") || report.has("completed_runs")) && settled(report) != completed) return false
        if (params.opt("mode") == "preview") {
            return completed == 0 && report.opt("phase") in rankedStops + "stop_dry_run_ready"
        }
        val cap = params.opt("rounds") as? Int ?: return false
        if (cap !in 1..5 || completed !in 0..cap || report.opt("phase") !in rankedStops ||
            (status == "completed") != (completed > 0) || report.opt("refreshes") != 0) return false
        val races = objectRows(report, "races") ?: return false
        val debits = report.optJSONArray("ticket_debits") ?: return false
        if (debits.length() != completed) return false
        if (completed == 0) return races.isEmpty()
        val blueBefore = report.opt("blue_before") as? Int ?: return false
        val blueAfter = report.opt("blue_after") as? Int ?: return false
        if (blueBefore < 0 || blueAfter < blueBefore) return false
        for (challenge in 1..completed) {
            val debit = debits.optJSONArray(challenge - 1) ?: return false
            val before = debit.opt(0) as? Int ?: return false
            val after = debit.opt(1) as? Int ?: return false
            if (debit.length() != 2 || before <= 0 || after != before - 1) return false
        }
        val grouped = races.groupBy { it.opt("challenge") }
        if (grouped.keys != (1..completed).toSet()) return false
        return grouped.values.all { rows ->
            rows.size in 1..5 && rows.map { it.opt("race_slot") } == (1..rows.size).toList() &&
                rows.all { it.opt("verified") == true }
        }
    }

    private fun objectRows(report: JSONObject, key: String): List<JSONObject>? {
        val list = report.optJSONArray(key) ?: return null
        return (0 until list.length()).map { list.optJSONObject(it) ?: return null }
    }

    fun ticketStats(task: String, report: JSONObject): List<JSONObject> {
        val key = if (task == "daily_events") "ticket_reconciliations" else "rounds"
        return objectRows(report, key).orEmpty().mapIndexed { index, row ->
            val settlement = if (task == "daily_events") {
                JSONObject().put("coins", row.opt("coins")).put("tickets_used", row.opt("ticket_cost"))
                    .put("coins_known", row.opt("coins_known") != false)
            } else row.getJSONObject("settlement")
            JSONObject().put("session", report.getString("session") + ":" + (index + 1))
                .put("settlement", settlement)
        }
    }

    fun competitiveStats(task: String, report: JSONObject): List<JSONObject> =
        if (task == "gauntlet") {
            (1..report.getInt("completed_challenges")).map {
                JSONObject().put("session", report.getString("session") + ":" + it)
            }
        } else {
            objectRows(report, "rounds").orEmpty().mapIndexed { index, row ->
                JSONObject().put("session", report.getString("session") + ":" + (index + 1)).put("stats", row)
            }
        }
}
