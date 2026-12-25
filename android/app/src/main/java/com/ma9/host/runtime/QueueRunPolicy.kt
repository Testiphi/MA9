package com.ma9.host.runtime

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
 * Per invocation, kept across account reconnects. Final reports may repeat a live
 * callback or recover a missing callback. Only newly verified deltas reach the UI.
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
