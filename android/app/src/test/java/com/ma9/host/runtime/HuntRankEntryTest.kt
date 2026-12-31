package com.ma9.host.runtime

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class HuntRankEntryTest {
    private val task = "daily_events"
    private val prefs = OverlayConfigStorePolicyTest.InMemorySharedPreferences()
    private val store = OverlayConfigStore(prefs)

    private fun pick(event: String) {
        store.selectRaceEvent(task, event)
        store.selectRaceMode(task, "race", fromTaskPicker = true)
    }

    private fun params() = store.buildParamsFor(task)

    @Test fun distinctNamesAndOptInRankingNeverInheritHuntQueueOrTicketGrant() {
        assertEquals("寻车条件", OverlayConfigStore.DAILY_EVENTS["hunt"])
        assertEquals("寻车排名", OverlayConfigStore.DAILY_EVENTS["hunt_rank"])
        assertFalse(store.isTaskChecked(task))
        assertFalse(store.raceEvent(task) == "hunt_rank")
        pick("hunt")
        store.setTaskChecked(task, true)
        store.selectRaceRounds(task, -1)
        store.selectTicketRefill(task, "hunt", -1)
        store.selectRaceEvent(task, "hunt_rank")
        assertEquals("race", store.raceMode(task))
        assertFalse(store.isTaskChecked(task))
        assertTrue(store.buildCheckedQueue().none { it.taskId == task })
        pick("hunt_rank")
        assertEquals(1, params().getInt("rounds"))
        assertFalse(params().has("ticket_refill"))
        assertTrue(runCatching { store.dailySettlementParams("hunt_rank") }.isFailure)
        assertFalse(store.dailySettlementParams("hunt").has("ticket_refill"))
    }

    @Test fun oneRaceRegardlessOfStoredLimitAndOriginalLimitsSurviveRanking() {
        for ((event, n) in mapOf("hunt" to -1, "C" to 5, "condition" to -1)) {
            pick(event)
            store.selectRaceRounds(task, n)
            pick("hunt_rank")
            store.selectRaceRounds(task, 1)
            assertTrue(runCatching { store.selectRaceRounds(task, -1) }.isFailure)
            assertTrue(runCatching { store.selectRaceRounds(task, 5) }.isFailure)
            assertEquals(1, OverlayConfigStore(prefs).raceRounds(task))
            assertEquals(1, params().getInt("rounds"))
            assertTrue("1 局" in store.badgeSummaryFor(task))
            pick(event)
            assertEquals(n, params().getInt("rounds"))
        }
    }

    @Test fun rankingRequiresItsOwnCurrentRefillSelectionAndFreshConfirmation() {
        pick("hunt")
        store.selectTicketRefill(task, "hunt", 8)
        pick("hunt_rank")
        store.setTaskChecked(task, true)
        store.selectTicketRefill(task, "hunt_rank", 1)
        val rank = store.buildCheckedQueue().single { it.taskId == task }
        val grants = TicketRefillPolicy.requests(listOf(rank), true, store::ticketRefillLimit)
        assertEquals("hunt_rank", grants.single().event)
        assertTrue(grants.single().paid)
        assertTrue("寻车排名" in grants.single().display)
        assertTrue(runCatching { TicketRefillPolicy.requests(listOf(rank), false, store::ticketRefillLimit) }.isFailure)
        store.selectTicketRefill(task, "hunt_rank", 0)
        assertTrue(runCatching { TicketRefillPolicy.requests(listOf(rank), true, store::ticketRefillLimit) }.isFailure)
        assertFalse(TicketRefillPolicy.request(task, params())!!.paid)
        pick("hunt")
        assertEquals(8, params().getJSONObject("ticket_refill").getInt("limit"))
        pick("hunt_rank")
        assertEquals("free", params().getJSONObject("ticket_refill").getString("mode"))
        store.selectRaceMode(task, "race")
        assertFalse(params().has("ticket_refill"))
    }

    @Test fun dailyPresetsRemainConditionOnlyWithoutRankingOrRefill() {
        for (preset in listOf("daily", "daily_multiplayer")) {
            pick("hunt_rank")
            store.selectTicketRefill(task, "hunt_rank", -1)
            store.applyPreset(preset)
            val daily = store.buildCheckedQueue().single { it.taskId == task }.params
            assertEquals("hunt", daily.getString("event"))
            assertEquals(-1, daily.getInt("rounds"))
            assertFalse(daily.has("ticket_refill"))
        }
    }

    private fun rank(rounds: Any = 1, mode: String = "race") = OverlayConfigStore.QueuedTask(
        task, JSONObject().put("event", "hunt_rank").put("rounds", rounds).put("mode", mode),
    )

    @Test fun malformedDuplicateAndCrossEventRequestsStopBeforeTheFirstRace() {
        fun allowed(vararg items: OverlayConfigStore.QueuedTask) =
            runCatching { TicketRefillPolicy.requests(items.toList(), true) { _, _ -> 1 } }.isSuccess
        assertTrue(allowed(rank()))
        assertTrue(allowed(rank(mode = "preview")))
        assertFalse(allowed(rank(), rank()))
        assertFalse(allowed(rank(mode = "settle")))
        assertFalse(allowed(rank().copy(taskId = "season_events")))
        for (count in listOf(-1, 0, 2, 5, "1", true)) assertFalse(allowed(rank(count)))
        val wrong = rank().apply {
            params.put("ticket_refill", JSONObject().put("event", "hunt").put("mode", "blue").put("limit", 1))
        }
        assertFalse(allowed(wrong))
    }

    @Test fun soloCanFinishWithAnUnknownCoinAmountAndNoWalletDebit() {
        val row = JSONObject().put("verified_ticket_cost", 2).put("tickets_before", 9).put("tickets_after", 7).put("ticket_cost", 2)
            .put("coins", JSONObject.NULL).put("coins_delta", 0).put("blue_delta", 0).put("ok", true)
            .put("coins_known", false).put("solo_finish", true)
        val report = JSONObject().put("event", "hunt_rank").put("mode", "race").put("session", "sample")
            .put("starts_sent", 1).put("rounds_settled", 1).put("race_in_flight", false)
            .put("coins_earned", 0).put("terminal", "round_limit").put("unknown_coin_rounds", 1)
            .put("coins_known", false).put("ticket_reconciliations", JSONArray().put(row))
        fun matches() = QueueResultProof.matches(task, rank().params, report, "completed")
        assertTrue(matches())
        row.put("solo_finish", false)
        assertFalse(matches())
        row.put("solo_finish", true).put("blue_delta", -1)
        assertFalse(matches())
        row.put("blue_delta", 0).put("coins", 0)
        assertTrue(matches())
        row.put("coins", JSONObject.NULL)
        report.put("unknown_coin_rounds", 0)
        assertTrue(matches())
    }

    @Test fun rankAcceptsExactlyOneTwoTicketReceiptOrAZeroStartSkip() {
        val row = JSONObject().put("verified_ticket_cost", 2).put("tickets_before", 9).put("tickets_after", 7).put("ticket_cost", 2)
            .put("coins", 1200).put("coins_delta", 1200).put("blue_delta", 0).put("ok", true)
        val report = JSONObject().put("event", "hunt_rank").put("mode", "race").put("session", "sample")
            .put("starts_sent", 1).put("rounds_settled", 1).put("race_in_flight", false)
            .put("coins_earned", 1200).put("terminal", "round_limit")
            .put("ticket_reconciliations", JSONArray().put(row))
        fun matches(rounds: Int = 1, status: String = "completed") =
            QueueResultProof.matches(task, rank(rounds).params, report, status)
        assertTrue(matches())
        row.put("ticket_cost", 1).put("tickets_after", 8)
        assertFalse(matches())
        report.put("terminal", "goal")
        assertFalse(matches(-1))
        report.put("starts_sent", 0).put("rounds_settled", 0).put("coins_earned", 0)
        report.remove("ticket_reconciliations")
        assertTrue(matches(status = "skipped"))
        assertFalse(matches(5, "skipped"))
        report.put("event", "hunt")
        assertFalse(matches(status = "skipped"))
    }
}
