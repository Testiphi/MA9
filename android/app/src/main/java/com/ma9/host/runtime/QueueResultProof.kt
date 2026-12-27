package com.ma9.host.runtime

import org.json.JSONObject

internal object QueueResultProof {
    private val rankedStops = setOf(
        "stop_no_tickets", "stop_daily_done", "stop_saved_tickets", "stop_event_ended", "stop_unranked",
    )

    fun isRankRewardsRequest(task: String, params: JSONObject): Boolean =
        task == "daily_events" && params.length() == 3 && params.opt("event") == "rank_rewards" &&
            params.opt("mode") == "claim" && params.opt("rounds") == 0

    fun matches(task: String, params: JSONObject, report: JSONObject?, status: String): Boolean {
        if (!OverlayConfigStore.validHuntRank(task, params)) return false
        if (report == null || (report.opt("session") as? String).isNullOrBlank() ||
            report.opt("event") != params.opt("event") || report.opt("mode") != params.opt("mode") ||
            status !in setOf("completed", "skipped")) return false
        if (params.opt("event") == "rank_rewards" || params.opt("mode") == "claim") {
            return isRankRewardsRequest(task, params) && rankRewards(report, status)
        }
        if (task == "gauntlet") return gauntlet(params, report, status)
        if (report.opt("race_in_flight") != false) return false
        val mode = params.opt("mode")
        val starts = report.opt("starts_sent") as? Int ?: return false
        val settled = report.opt("rounds_settled") as? Int ?: return false
        if (starts != settled || settled < 0) return false
        if (mode == "preview") return settled == 0 && report.opt("suspected_start") != true
        val limit = params.opt("rounds") as? Int ?: return false
        if (mode != "race" || limit !in setOf(-1, 1, 5) || (limit > 0 && settled > limit)) return false
        if (status == "skipped") {
            if (settled != 0) return false
            val rows = when (task) {
                "daily_events" -> report.optJSONArray("ticket_reconciliations")
                else -> report.optJSONArray("rounds")
            }
            return rows == null || rows.length() == 0
        }
        if (settled <= 0) return false
        if (task in setOf("multiplayer", "daily_events")) {
            val terminal = report.opt("terminal")
            if (terminal !in setOf("round_limit", "empty", "closed", "goal") ||
                terminal == "round_limit" && settled != limit) return false
        }
        return when (task) {
            "multiplayer" -> multiplayer(report, settled)
            "daily_events" -> daily(params, report, settled)
            "season_events" -> season(report, settled)
            else -> false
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

    private fun multiplayer(report: JSONObject, settled: Int): Boolean {
        val stats = report.optJSONObject("stats") ?: return false
        val rounds = objectRows(report, "rounds") ?: return false
        val session = report.getString("session")
        if (rounds.size != settled || report.opt("post_rating_verified") != true ||
            !validMpStats(stats, session, settled)) return false
        var coins = 0L
        for (round in rounds) {
            if (!validMpStats(round, session, 1) || round.opt("rating_latest") !is Int) return false
            coins += round.optInt("coins_earned")
        }
        return coins == (stats.opt("coins_earned") as? Int)?.toLong()
    }

    private fun validMpStats(stats: JSONObject, session: Any, count: Int): Boolean =
        stats.opt("session_id") == session && stats.opt("start_operations") == count &&
            stats.opt("matches_completed") == count && stats.opt("balance_confidence") == "sampled" &&
            stats.opt("blue_tokens_spent") == 0 && (stats.opt("coins_earned") as? Int ?: -1) >= 0

    private fun daily(params: JSONObject, report: JSONObject, settled: Int): Boolean {
        val rounds = objectRows(report, "ticket_reconciliations") ?: return false
        if (rounds.size != settled) return false
        var coins = 0L
        var unknown = 0
        val costs = when (params.opt("event")) {
            "hunt_rank" -> 2..2
            "hunt", "condition" -> 1..2
            else -> 1..1
        }
        for (row in rounds) {
            val before = row.opt("tickets_before") as? Int ?: return false
            val after = row.opt("tickets_after") as? Int ?: return false
            val cost = row.opt("ticket_cost") as? Int ?: return false
            val coinDelta = row.opt("coins_delta") as? Int ?: return false
            if (row.opt("ok") != true || cost !in costs ||
                !validDebit(before, after, cost) || coinDelta < 0 ||
                (row.opt("blue_delta") as? Int ?: -1) < 0) return false
            if (row.opt("coins_known") == false) {
                if (row.opt("solo_finish") != true || !row.has("coins") || !row.isNull("coins")) return false
                unknown++
            } else {
                val amount = row.opt("coins") as? Int ?: return false
                if (amount !in 0..coinDelta) return false
                coins += amount
            }
        }
        if (unknown > 0 || report.has("unknown_coin_rounds") || report.has("coins_known")) {
            if (report.opt("unknown_coin_rounds") != unknown || report.opt("coins_known") != (unknown == 0)) return false
        }
        return coins == (report.opt("coins_earned") as? Int)?.toLong()
    }

    private fun season(report: JSONObject, settled: Int): Boolean {
        val rounds = objectRows(report, "rounds") ?: return false
        if (rounds.size != settled) return false
        var lastStart = 0
        var coins = 0L
        for (round in rounds) {
            val start = round.opt("start_id") as? Int ?: return false
            val settlement = round.optJSONObject("settlement") ?: return false
            val receipt = round.optJSONObject("receipt") ?: return false
            val before = round.opt("tickets_before") as? Int ?: return false
            val used = settlement.opt("tickets_used") as? Int ?: return false
            val left = settlement.opt("tickets_left") as? Int ?: return false
            val income = settlement.opt("coins") as? Int ?: return false
            val blueBefore = round.opt("blue_before") as? Int ?: return false
            val blueAfter = round.opt("blue_after") as? Int ?: return false
            if (start <= lastStart || used !in 0..2 || !validDebit(before, left, used) ||
                income < 0 || blueBefore < 0 || blueAfter < blueBefore ||
                receipt.opt("event") != "receipt" || receipt.opt("coins") != income ||
                receipt.opt("price") != used || receipt.opt("tickets") != left) return false
            lastStart = start
            coins += income
        }
        return coins == (report.opt("coins_earned") as? Int)?.toLong()
    }

    private fun validDebit(before: Int, after: Int, used: Int): Boolean =
        before in used..10 && after in (before - used)..minOf(10, before - used + 1)

    private fun gauntlet(params: JSONObject, report: JSONObject, status: String): Boolean {
        if (params.opt("event") == "qualifier") {
            val times = report.optJSONArray("qualification_times_ms") ?: return false
            return status == "completed" && report.opt("hold_screen") == true &&
                report.opt("screen") == "qualification_results" && report.opt("submitted") == false &&
                times.length() == 5 && (0 until 5).all { (times.opt(it) as? Int ?: 0) > 0 }
        }
        if (params.opt("event") != "ranked" || report.opt("pending_challenge") != false) return false
        val completed = report.opt("completed_challenges") as? Int ?: return false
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
