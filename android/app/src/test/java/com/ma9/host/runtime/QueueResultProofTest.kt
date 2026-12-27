package com.ma9.host.runtime

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class QueueResultProofTest {
    @Test
    fun ticketStageRequiresEveryAuthorizedStartToHaveAValidReceipt() {
        val params = JSONObject().put("event", "hunt").put("mode", "race").put("rounds", 5)
        val round = JSONObject().put("tickets_before", 8).put("tickets_after", 6)
            .put("ticket_cost", 2).put("coins", 3500).put("coins_delta", 3500)
            .put("blue_delta", 0).put("ok", true)
        val report = JSONObject().put("event", "hunt").put("mode", "race").put("session", "test")
            .put("starts_sent", 2).put("rounds_settled", 2).put("race_in_flight", false)
            .put("coins_earned", 7000)
            .put("ticket_reconciliations", JSONArray().put(round).put(JSONObject(round.toString())))
        fun matches() = QueueResultProof.matches("daily_events", params, report, "completed")
        assertTrue(matches())
        report.put("starts_sent", 3)
        assertFalse(matches())
        report.put("starts_sent", 2).put("race_in_flight", true)
        assertFalse(matches())
        report.put("race_in_flight", false)
        round.put("tickets_after", 5)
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
