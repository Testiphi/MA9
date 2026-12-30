package com.ma9.host.runtime

import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import com.ma9.host.runtime.QueueHotSync.Step
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CupsAllPolicyTest {
    @Test
    fun cupsAllIsRecommendedFirstDailyEventWithRefillOffByDefault() {
        assertEquals("cups_all", OverlayConfigStore.DAILY_EVENTS.keys.first())
        assertEquals("全部开放杯赛（D~S杯）", OverlayConfigStore.DAILY_EVENTS["cups_all"])
        for (grade in listOf("D", "C", "B", "A", "S", "hunt", "hunt_rank", "condition")) {
            assertTrue("missing daily event $grade", grade in OverlayConfigStore.DAILY_EVENTS)
        }
        assertTrue(OverlayConfigStore.supportsTicketRefill("daily_events", "cups_all"))
        assertFalse(OverlayConfigStore.supportsTicketRefill("daily_events", "credits"))

        val store = OverlayConfigStore(InMemorySharedPreferences())
        assertTrue(store.canRefill("daily_cups", "cups_all"))
        assertFalse(store.canRefill("daily_credits", "credits"))
        store.selectTicketRefill("daily_credits", "credits", -1)
        assertFalse(store.buildParamsFor("daily_credits").has("ticket_refill"))
        assertEquals("cups_all", store.raceEvent("daily_events"))
        store.selectRaceMode("daily_events", "race", fromTaskPicker = true)
        store.selectRaceRounds("daily_events", -1)
        val params = store.buildParamsFor("daily_events")
        assertEquals("cups_all", params.getString("event"))
        assertEquals("race", params.getString("mode"))
        assertEquals(-1, params.getInt("rounds"))
        assertFalse(params.has("ticket_refill"))
        assertFalse(params.has("allow_free_fuel_fast_forward"))

        // Opt-in free 1-barrel fuel fast-forward propagates cleanly when enabled by user
        store.allowFreeFuelFastForward = true
        assertTrue(store.buildParamsFor("daily_events").optBoolean("allow_free_fuel_fast_forward", false))
    }

    @Test
    fun unlimitedRefillNeedsFreshApprovalAndDoesNotTransferToSingleCups() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.selectTicketRefill("daily_cups", "cups_all", -1)
        val item = OverlayConfigStore.QueuedTask("daily_events", store.buildParamsFor("daily_cups"))
        val grants = TicketRefillPolicy.requests(listOf(item), true, store::ticketRefillLimit)
        assertEquals(-1, grants.single().limit)
        assertEquals("全部开放杯赛（D~S杯） · 蓝币补满不限次，不设总额上限", grants.single().display)
        assertFalse(QueueRunPolicy.canReuseRequests(grants, null))
        assertFalse(QueueHotSync.isHotInsertAllowed(item))
        assertFalse(item.params.has("refill"))
        assertFalse(item.params.has("allow_free_fuel_fast_forward"))
        store.selectRaceEvent("daily_cups", "D")
        assertFalse(store.buildParamsFor("daily_cups").has("ticket_refill"))
        assertTrue(runCatching {
            TicketRefillPolicy.requests(listOf(item), true, store::ticketRefillLimit)
        }.isFailure)
    }

    @Test
    fun verifiedPaidUsageCarriesAcrossSplitBatchesAndTwoFuelReturns() {
        for (limit in listOf(3, -1)) {
            val store = OverlayConfigStore(InMemorySharedPreferences())
            store.selectRaceRounds("daily_cups", 5)
            store.selectTicketRefill("daily_cups", "cups_all", limit)
            store.setTaskChecked("daily_cups", true)
            val original = store.buildCheckedQueue().single { it.taskId == "daily_events" }
            val queue = QueueHotSync(listOf(original), true)
            var now = 0L
            fun resume(): RaceBatches {
                val step = queue.poll(now) as Step.Run
                return RaceBatches(step.task, 15, step.priorDeadline)
            }
            fun settle(batch: RaceBatches, round: Int, dry: Boolean): Boolean {
                val (task, params) = batch.next()
                val grant = params.getJSONObject("ticket_refill")
                val remaining = if (limit == -1) -1 else (limit - (round - 1)).coerceAtLeast(0)
                assertEquals(remaining, grant.getInt("limit"))
                assertEquals(if (remaining == 0) "free" else "blue", grant.getString("mode"))
                val paid = if (remaining == 0) 0 else 1
                val record = JSONObject(grant.toString()).put("paid_used", paid).put("free_used", 0)
                    .put("blue_spent", paid * 50).put("pending", false)
                val report = JSONObject().put("session", "cups-$round")
                    .put("event", "cups_all").put("mode", "race").put("race_in_flight", false)
                    .put("starts_sent", 1).put("rounds_settled", 1).put("fuel_exhausted", dry)
                    .put("terminal", "round_limit").put("ticket_refill", record)
                    .put("ticket_reconciliations", JSONArray().put(JSONObject().put("ticket_cost", 1)))
                assertTrue(TicketRefillPolicy.resultMatches(task, params, report))
                assertTrue(QueueResultProof.matches(task, params, report, "completed"))
                return batch.more(report)
            }
            val first = resume()
            assertTrue(settle(first, 1, dry = false))
            assertFalse(settle(first, 2, dry = true))
            assertTrue(queue.deferFuel(first, now))
            now = (queue.poll(now) as Step.Wait).readyAtMs
            val second = resume()
            assertFalse(settle(second, 3, dry = true))
            assertTrue(queue.deferFuel(second, now))
            now = (queue.poll(now) as Step.Wait).readyAtMs
            val last = resume()
            assertTrue(settle(last, 4, dry = false))
            assertFalse(settle(last, 5, dry = false))
            assertFalse(queue.deferFuel(last, now))
            assertEquals(null, queue.poll(now))
            assertEquals(limit, original.params.getJSONObject("ticket_refill").getInt("limit"))
        }
    }
}
