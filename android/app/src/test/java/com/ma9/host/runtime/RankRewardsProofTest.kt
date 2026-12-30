package com.ma9.host.runtime

import com.ma9.host.overlay.OverlayConsoleTabs
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RankRewardsProofTest {
    private val task = "daily_events"
    private fun request() = OverlayConsoleTabs.rankRewardsParams()
    private fun report(count: Any = 1) = JSONObject()
        .put("event", "rank_rewards").put("mode", "claim").put("session", "test")
        .put("starts_sent", 0).put("rounds_settled", 0).put("race_in_flight", false).put("claimed", count)

    private fun accepts(result: JSONObject?, status: String = "completed", params: JSONObject = request()) =
        QueueResultProof.matches(task, params, result, status)

    @Test fun manualButtonDoesNotInheritOrModifyQueueModeOrTicketBudget() {
        val prefs = OverlayConfigStorePolicyTest.InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        store.selectRaceEvent(task, "hunt")
        store.setTaskChecked(task, true)
        store.selectRaceMode(task, "race", fromTaskPicker = true)
        store.selectRaceRounds(task, -1)
        store.selectTicketRefill(task, "hunt", 9)
        for (mode in listOf("race", "preview")) {
            store.selectRaceMode(task, mode, fromTaskPicker = true)
            val before = prefs.all
            val claim = request()
            assertEquals(3, claim.length())
            assertEquals("rank_rewards", claim.opt("event"))
            assertEquals("claim", claim.opt("mode"))
            assertEquals(0, claim.opt("rounds"))
            assertTrue(QueueResultProof.isRankRewardsRequest(task, claim))
            assertTrue(TicketRefillPolicy.requests(
                listOf(OverlayConfigStore.QueuedTask(task, claim)), true, store::ticketRefillLimit,
            ).isEmpty())
            claim.put("ticket_refill", JSONObject())
            assertFalse(request().has("ticket_refill"))
            assertEquals(before, prefs.all)
            val queued = store.buildCheckedQueue().single { it.taskId == task }
            assertEquals("hunt", queued.params.opt("event"))
            assertEquals("race", queued.params.opt("mode"))
            assertEquals(mode == "race", queued.params.has("ticket_refill"))
        }
        assertFalse("rank_rewards" in OverlayConfigStore.DAILY_EVENTS)
        assertTrue(runCatching { store.selectRaceEvent(task, "rank_rewards") }.isFailure)
    }

    @Test fun onlyExactRequestCanBeAccepted() {
        for (other in listOf("multiplayer", "daily_loot", "season_events", "gauntlet")) {
            assertFalse(QueueResultProof.isRankRewardsRequest(other, request()))
            assertFalse(QueueResultProof.matches(other, request(), report(), "completed"))
        }
        for ((key, value) in listOf(
            "mode" to "race", "mode" to "preview", "mode" to "settle", "event" to "hunt",
            "rounds" to 1, "rounds" to -1, "rounds" to "0", "rounds" to 0.0, "rounds" to false,
            "ticket_refill" to JSONObject(), "refill" to true, "another_option" to true,
        )) {
            val params = request().put(key, value)
            assertFalse(QueueResultProof.isRankRewardsRequest(task, params))
            assertFalse(accepts(report().put("event", params.opt("event")).put("mode", params.opt("mode")),
                params = params))
        }
    }

    @Test fun countAndStatusMustAgree() {
        for (n in 0..12) {
            assertEquals(n > 0, accepts(report(n), "completed"))
            assertEquals(n == 0, accepts(report(n), "skipped"))
        }
        for (bad in listOf(-1, 13, 1L, 1.0, true, "1", JSONObject.NULL)) {
            assertFalse(accepts(report(bad)))
            assertFalse(accepts(report(bad), "skipped"))
        }
        for (status in listOf("partial", "stopped", "failed", "safety_stopped", "")) {
            assertFalse(accepts(report(), status))
        }
    }

    @Test fun absentOrContradictoryEvidenceNeverCounts() {
        assertFalse(accepts(null))
        for (key in listOf("session", "event", "mode", "starts_sent", "rounds_settled", "race_in_flight", "claimed")) {
            assertFalse(key, accepts(report().apply { remove(key) }))
        }
        for ((key, value) in listOf(
            "session" to "  ", "session" to 1, "event" to "hunt_rank", "mode" to "preview",
            "starts_sent" to 1, "starts_sent" to "0", "rounds_settled" to 1, "race_in_flight" to true,
            "race_in_flight" to "false", "suspected_start" to true, "ticket_refill" to JSONObject(),
            "refill" to true, "ticket_reconciliations" to JSONArray().put(JSONObject()),
        )) {
            assertFalse(key, accepts(report().put(key, value)))
            assertFalse(key, accepts(report(0).put(key, value), "skipped"))
        }
        assertFalse(accepts(report().put("starts_sent", 1).put("rounds_settled", 1)))
        assertTrue(accepts(report().put("suspected_start", false).put("ticket_reconciliations", JSONArray())))
    }
}
