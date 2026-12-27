package com.ma9.host.runtime

import org.json.JSONObject

/** Per-worker state. A new queue must be explicitly started after an uncertain live start. */
internal class QueueRunPolicy(private val window: ConflictWindow = processWindow) {
    /** Only verified concurrent logins consume a retry. Queue changes never reset the ten-minute window. */
    internal class ConflictWindow(private val now: () -> Long = { System.nanoTime() / 1_000_000 }) {
        private var usedAt: Long? = null
        fun blocked() = usedAt?.let { now() - it in 0L until 600_000L } == true
        fun use() { usedAt = now() }
    }

    private companion object {
        val processWindow = ConflictWindow()
    }

    private var immediate = false
    var canReplay = true
        private set
    var reconnectUsed = false
        private set
    private var ticketRaceStarted = false
    private var activeLoot = false

    fun configureConflict(params: JSONObject) {
        immediate = false
        if (!params.has("account_conflict_policy")) return
        params.put("max_conflict_reconnects", 1)
        val requested = params.optString("account_conflict_policy") == "immediate"
        if (reconnectUsed || requested && window.blocked()) params.put("account_conflict_policy", "stop")
        else immediate = requested
    }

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
        if (conflicts > 0) {
            val repeated = reconnectUsed || conflicts > 1
            if (immediate) window.use()
            reconnectUsed = true
            if (repeated) return false
        }
        if (task != returnedTask) return false
        if (ok != true) return false
        val known = when (task) {
            "treasure_hunt" -> status in setOf("ok", "daily_target_completed", "event_inactive",
                "insufficient_random_coins")
            "daily_loot", "daily_events", "season_events", "multiplayer", "gauntlet" ->
                status in setOf("completed", "skipped")
            "webhook_test" -> status in setOf("dry_run_ok", "sent", "simulated")
            "screen_probe", "latency_probe", "free_rewards", "engine_preview", "clear_interrupted" -> status == "completed"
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

/** Live statistics are idempotent. They never decide whether a closed task may continue. */
internal class LootRunLedger(
    private val requested: Int,
    private val credit: (Int, Int, Int) -> Unit,
) {
    private var session: String? = null
    private var rounds = 0
    private var coins = 0

    fun confirmed(id: String, settled: Int, earned: Int, perHour: Int): Boolean =
        observe(id, settled, earned, perHour)

    fun matchesFinal(report: JSONObject?): Boolean {
        if (report == null || report.opt("engine") != "state_machine" || report.opt("mode") != "race" ||
            report.opt("rounds_requested") != requested || report.opt("race_in_flight") != false ||
            report.opt("suspected_start") == true) return false
        val id = report.opt("session") as? String ?: return false
        val sessions = report.optJSONArray("sessions") ?: return false
        val count = report.opt("rounds_settled") as? Int ?: return false
        if (id.isBlank() || sessions.length() != 1 || sessions.opt(0) != id ||
            session != null && session != id || count < 0 || requested != -1 && count > requested) return false
        if (count > rounds) observe(id, count, report.opt("coins_earned"), report.opt("coins_per_hour"))
        return true
    }

    fun observe(id: Any?, settled: Any?, earned: Any?, perHour: Any?): Boolean {
        if (id !is String || id.isBlank() || session != null && id != session || settled !is Int ||
            settled < 0 || requested != -1 && (requested !in 1..20 || settled > requested)) return false
        if (settled <= rounds) return true
        val delta = settled - rounds
        val amount = (earned as? Int)?.takeIf { it >= coins && it.toLong()-coins <= 20_000L * delta }
        credit(delta, (amount ?: coins) - coins, (perHour as? Int)?.coerceAtLeast(0) ?: 0)
        rounds = settled
        session = id
        if (amount != null) coins = amount
        return true
    }
}
