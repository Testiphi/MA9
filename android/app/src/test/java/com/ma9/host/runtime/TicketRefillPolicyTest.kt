package com.ma9.host.runtime

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class TicketRefillPolicyTest {
    private fun grant(limit: Int) = JSONObject().put("event", "hunt")
        .put("mode", if (limit == 0) "free" else "blue").put("limit", limit)
    private fun task(limit: Int) = OverlayConfigStore.QueuedTask("daily_events",
        JSONObject().put("event", "hunt").put("mode", "race").put("rounds", 5)
            .put("ticket_refill", grant(limit)))

    @Test fun noImportReplayOrMismatchedGrant() {
        val one = task(1)
        fun denied(items: List<OverlayConfigStore.QueuedTask>, fromPicker: Boolean = true) {
            assertTrue(runCatching { TicketRefillPolicy.requests(items, fromPicker) { _, _ -> 1 } }.isFailure)
        }
        assertEquals(1, TicketRefillPolicy.requests(listOf(one), true) { _, _ -> 1 }.single().limit)
        denied(listOf(one), false)
        denied(listOf(one, one))
        denied(listOf(task(0)), false)
        assertTrue(runCatching { TicketRefillPolicy.requests(listOf(task(0)), false) { _, _ -> 0 } }.isFailure)
        assertFalse(TicketRefillPolicy.requests(listOf(task(0)), false, true) { _, _ -> 0 }.single().paid)
        assertTrue(runCatching { TicketRefillPolicy.requests(listOf(task(0)), false, true) { _, _ -> 1 } }.isFailure)
        for (limit in listOf(1, -1)) {
            assertTrue(runCatching {
                TicketRefillPolicy.requests(listOf(task(limit)), false, true) { _, _ -> limit }
            }.isFailure)
        }
        denied(listOf(task(-1)))
        denied(listOf(one.copy(taskId = "daily_loot")))
        denied(listOf(one.copy(params = task(1).params.put("event", "condition"))))
        denied(listOf(one.copy(params = task(1).params.put("mode", "preview"))))
        denied(listOf(one.copy(params = task(1).params.put("mode", "settle"))))
        denied(listOf(one.copy(params = task(1).params.put("refill", true))))
        denied(listOf(one.copy(params = task(1).params.put("ticket_refill", grant(1).put("allow_right", true)))))
    }

    @Test fun paidRequiresRecordedLimitAndNoPendingCharge() {
        for (limit in listOf(0, 1, 8, 99, -1)) {
            val request = task(limit)
            val record = grant(limit).put("free_used", 1).put("paid_used", 0).put("blue_spent", 0).put("pending", false)
            val answer = JSONObject().put("ticket_refill", record)
            fun matches() = TicketRefillPolicy.resultMatches(request.taskId, request.params, answer)
            assertTrue(matches())
            record.put("paid_used", 1).put("blue_spent", 45)
            assertEquals(limit != 0, matches())
            record.put("blue_spent", 51)
            assertFalse(matches())
            record.put("blue_spent", 0).put("paid_used", 100)
            assertEquals(limit == -1, matches())
            record.put("pending", true)
            assertFalse(matches())
            assertFalse(TicketRefillPolicy.resultMatches("daily_loot", JSONObject(), answer))
            assertFalse(TicketRefillPolicy.resultMatches(request.taskId, request.params, JSONObject()))
        }
    }
}
