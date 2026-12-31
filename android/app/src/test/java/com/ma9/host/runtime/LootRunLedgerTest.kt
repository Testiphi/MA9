package com.ma9.host.runtime

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class LootRunLedgerTest {
    private fun report() = JSONObject().put("engine", "state_machine").put("mode", "race")
        .put("rounds_requested", 2).put("rounds_settled", 2).put("starts_sent", 2)
        .put("session", "s").put("sessions", JSONArray().put("s")).put("coins_earned", 8400)
        .put("coins_per_hour", 10000).put("race_in_flight", false).put("terminal", "round_limit")

    @Test fun twoLiveCallbacksMatchFinalWithoutCreditingTwice() {
        val entries = mutableListOf<Triple<Int, Int, Int>>()
        val ledger = LootRunLedger(2) { n, c, r -> entries.add(Triple(n, c, r)) }
        assertTrue(ledger.confirmed("s", 1, 4200, 11111))
        assertTrue(ledger.confirmed("s", 2, 8400, 10000))
        assertTrue(ledger.matchesFinal(report()))
        assertEquals(listOf(Triple(1, 4200, 11111), Triple(1, 4200, 10000)), entries)
    }

    @Test fun aMissedOrRepeatedCallbackDoesNotStopOrDoubleCount() {
        val entries = mutableListOf<Triple<Int, Int, Int>>()
        val ledger = LootRunLedger(2) { n, c, r -> entries.add(Triple(n, c, r)) }
        assertTrue(ledger.confirmed("s", 1, 4200, 11111))
        assertTrue(ledger.confirmed("s", 1, 4200, 11111))
        assertTrue(ledger.matchesFinal(report()))
        assertTrue(ledger.matchesFinal(report()))
        assertEquals(listOf(Triple(1, 4200, 11111), Triple(1, 4200, 10000)), entries)
    }

    @Test fun missingStatsDoNotBlockTheNextQueuedTask() {
        var count = 0
        val ledger = LootRunLedger(2) { n, _, _ -> count += n }
        val partial = report().put("terminal", "uncredited").put("starts_sent", 1)
            .put("coins_earned", JSONObject.NULL).put("coins_per_hour", JSONObject.NULL)
        assertFalse(ledger.matchesFinal(partial))
        partial.remove("terminal")
        assertTrue(ledger.matchesFinal(partial))
        assertEquals(2, count)
        assertFalse(ledger.confirmed("other", 2, 100, 0))
        for ((key, value) in listOf(
            "session" to "different", "sessions" to JSONArray().put("s").put("extra"),
            "race_in_flight" to true, "suspected_start" to true, "rounds_settled" to 3,
            "rounds_requested" to 3, "engine" to "unknown",
        )) assertFalse(key, ledger.matchesFinal(report().put(key, value)))
    }

    @Test fun noStartCanReportZeroWithoutCallback() {
        val ledger = LootRunLedger(2) { _, _, _ -> error("nothing to credit") }
        val zero = report().put("terminal", "empty").put("starts_sent", 0)
            .put("rounds_settled", 0).put("coins_earned", 0).put("coins_per_hour", 0)
        assertTrue(ledger.matchesFinal(zero))
        assertFalse(ledger.matchesFinal(zero.put("race_in_flight", true)))
    }
}
