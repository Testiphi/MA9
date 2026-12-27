package com.ma9.host.runtime

import org.json.JSONObject

/** Per-worker state. A new queue must be explicitly started after an uncertain live start. */
internal class QueueRunPolicy {
    var canReplay = true
        private set
    var reconnectUsed = false
        private set
    private var ticketRaceStarted = false
    private var activeLoot = false

    fun begin(task: String, mode: String) {
        activeLoot = false
        if (mode != "race") return
        if (task == "daily_loot") activeLoot = true else ticketRaceStarted = true
        canReplay = false
    }

    fun accept(
        task: String, returnedTask: Any?, ok: Any?, status: Any?,
        conflicts: Int, raceInFlight: Any?, settled: Any?,
    ): Boolean {
        if (conflicts > 0) reconnectUsed = true
        if (task != returnedTask) return false
        if (ok != true) return false
        val known = when (task) {
            "treasure_hunt" -> status in setOf("ok", "daily_target_completed", "event_inactive",
                "insufficient_random_coins")
            "daily_loot", "daily_events", "season_events", "multiplayer", "gauntlet" ->
                status in setOf("completed", "skipped")
            "webhook_test" -> status in setOf("dry_run_ok", "sent", "simulated")
            "screen_probe", "latency_probe", "free_rewards", "engine_preview" -> status == "completed"
            else -> false
        }
        if (!known) return false
        if (activeLoot) {
            if (raceInFlight != false) return false
            if (settled !is Int) return false
            if (settled < 0) return false
            if ((status == "completed") != (settled > 0)) return false
            canReplay = !ticketRaceStarted
        }
        return true
    }
}

/**
 * Per invocation, kept across account reconnects. State-machine results must match
 * the last live callback. Only newly verified deltas reach the UI.
 */
internal class LootRunLedger(
    private val requested: Int,
    private val credit: (Int, Int, Int) -> Unit,
) {
    private var session: String? = null
    private var rounds = 0
    private var coins = 0
    private var rate = 0
    private var valid = true

    /** A missing or duplicate live callback cannot be healed by the final report. */
    fun confirmed(id: String, settled: Int, earned: Int, perHour: Int): Boolean {
        if (settled != rounds + 1) valid = false
        return observe(id, settled, earned, perHour)
    }

    fun matchesFinal(report: JSONObject?): Boolean {
        if (!valid || report == null || report.opt("mode") != "race" ||
            report.opt("rounds_requested") != requested || report.opt("race_in_flight") != false ||
            report.opt("suspected_start") == true) return false
        val sessions = report.optJSONArray("sessions") ?: return false
        val id = sessions.opt(0) as? String ?: return false
        if (report.opt("engine") == "state_machine") {
            if (id.isBlank() || sessions.length() != 1 || report.opt("session") != id ||
                (rounds > 0 && session != id) || report.opt("starts_sent") != rounds ||
                report.opt("rounds_settled") != rounds || report.opt("coins_earned") != coins ||
                report.opt("coins_per_hour") != rate || report.opt("terminal") == "uncredited") return false
            return true
        }
        // Older runners use their first log directory as the session and may span reconnects.
        if (report.has("engine") || report.has("starts_sent") || report.has("session")) return false
        return observe(id, report.opt("rounds_settled"), report.opt("coins_earned"), report.opt("coins_per_hour"))
    }

    fun observe(id: Any?, settled: Any?, earned: Any?, perHour: Any?): Boolean {
        if (!valid) return false
        if (id !is String || id.isBlank() || (session != null && id != session) ||
            settled !is Int || earned !is Int || perHour !is Int ||
            (requested != -1 && (requested !in 1..20 || settled > requested)) ||
            settled < rounds || earned < coins || perHour < 0 ||
            earned - coins > 20000L * (settled - rounds) ||
            (settled == rounds && perHour != rate)
        ) {
            valid = false
            return false
        }
        session = id
        if (settled == rounds) return true
        credit(settled - rounds, earned - coins, perHour)
        rounds = settled
        coins = earned
        rate = perHour
        return true
    }
}
