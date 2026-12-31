package com.ma9.host.runtime

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class QueueResultProofTest {
    @Test fun directCustomAndTimedRoundsRespectBothStartAndSettlementLimits() {
        for ((task, event) in mapOf("daily_events" to "C", "multiplayer" to "classic", "season_events" to "special")) {
            val p = JSONObject().put("mode", "race").put("event", event)
            val report = JSONObject(p.toString()).put("session", "id").put("race_in_flight", false)
            fun matches(starts: Int, settled: Int = starts) = QueueResultProof.matches(task, p,
                report.put("starts_sent", starts).put("rounds_settled", settled), "completed")
            for (n in listOf(1, 2, 7, 998, 999)) {
                p.put("rounds", n)
                assertTrue(matches(n))
                assertFalse(matches(n + 1, n))
                assertFalse(matches(n, n + 1))
                p.put("custom_rounds", n)
                assertFalse(matches(n))
                p.put("rounds", -1)
                assertTrue(matches(n))
                assertFalse(matches(n + 1))
                p.remove("custom_rounds")
            }
            for (bad in listOf(-2, 0, 10000, "7", 2.5)) {
                p.put("rounds", bad)
                assertFalse(matches(1))
                p.put("rounds", -1).put("custom_rounds", bad)
                assertFalse(matches(1))
                p.remove("custom_rounds")
            }
            p.put("budget_minutes", 120)
            assertTrue(matches(1001))
            report.put("suspected_start", true)
            assertFalse(matches(1))
        }
    }
    @Test
    fun ticketStageRequiresTheAuthorizedPriceButAllowsMissingReturnStats() {
        val params = JSONObject().put("event", "hunt").put("mode", "race").put("rounds", 5)
        val round = JSONObject().put("verifiedTicketCost", 2).put("tickets_before", 8).put("tickets_after", 6)
            .put("ticket_cost", 2).put("coins", 3500).put("coins_delta", 3500)
            .put("blue_delta", 0).put("ok", true)
        val report = JSONObject().put("event", "hunt").put("mode", "race").put("session", "test")
            .put("starts_sent", 2).put("rounds_settled", 2).put("race_in_flight", false)
            .put("coins_earned", 7000).put("terminal", "empty")
            .put("ticket_reconciliations", JSONArray().put(round).put(JSONObject(round.toString())))
        fun matches() = QueueResultProof.matches("daily_events", params, report, "completed")
        assertTrue(matches())
        report.put("terminal", "round_limit")
        assertTrue(matches())
        report.put("terminal", "empty")
        report.put("starts_sent", 3)
        assertTrue(matches())
        report.put("starts_sent", 2).put("race_in_flight", true)
        assertFalse(matches())
        report.put("race_in_flight", false)
        round.put("tickets_after", 5)
        assertTrue(matches())
        for (key in listOf("tickets_after", "coins_delta", "blue_delta", "coins")) round.remove(key)
        assertTrue(matches())
        round.put("ticket_cost", 9)
        assertFalse(matches())
    }

    @Test
    fun trialRatingIsOptionalUnlessExplicitlyProtected() {
        val params = JSONObject().put("event", "trial").put("mode", "race").put("rounds", -1)
        val round = JSONObject().put("session_id", "trial-run").put("start_operations", 1)
            .put("matches_completed", 1).put("balance_confidence", "sampled").put("blue_tokens_spent", 0)
            .put("coins_earned", 1000).put("rating_latest", 1500)
        val second = JSONObject(round.toString()).put("rating_latest", 1520)
        val stats = JSONObject(round.toString()).put("start_operations", 2).put("matches_completed", 2)
            .put("coins_earned", 2000).put("rating_latest", 1520)
        val report = JSONObject().put("event", "trial").put("mode", "race").put("session", "trial-run")
            .put("starts_sent", 2).put("rounds_settled", 2).put("race_in_flight", false)
            .put("post_rating_verified", true).put("terminal", "goal").put("stats", stats)
            .put("rounds", JSONArray().put(round).put(second))
        fun matches() = QueueResultProof.matches("multiplayer", params, report, "completed")
        assertTrue(matches())
        round.remove("rating_latest")
        report.put("post_rating_verified", false)
        assertTrue(matches())
        params.put("protect_rating", true)
        assertFalse(matches())
        params.remove("protect_rating")
        round.put("rating_latest", 1500)
        report.put("race_in_flight", true)
        assertFalse(matches())
    }

    @Test
    fun qualificationRequiresHeldResultAndNoSubmission() {
        val params = JSONObject().put("event", "qualifier").put("mode", "race").put("rounds", 1)
        val report = JSONObject().put("event", "qualifier").put("mode", "race").put("session", "test")
            .put("hold_screen", true).put("screen", "qualification_results").put("submitted", false)
            .put("qualification_times_ms", JSONArray(listOf(1000, 2000, 3000, 4000, 5000)))
        fun matches() = QueueResultProof.matches("gauntlet", params, report, "completed")
        assertTrue(matches())
        report.put("submitted", true)
        assertFalse(matches())
        report.put("submitted", false).put("hold_screen", false)
        assertFalse(matches())
    }
}
