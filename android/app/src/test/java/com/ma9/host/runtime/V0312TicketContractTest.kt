package com.ma9.host.runtime

import com.ma9.host.runtime.OverlayConfigStore.QueuedTask
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class V0312TicketContractTest {
    private val task = "daily_events"
    private val empty = "tickets_exhausted"
    private fun params(event: String = "credits") =
        JSONObject().put("mode", "race").put("event", event).put("rounds", 1)

    private fun row(cost: Int) = JSONObject().put("ticket_cost", cost).put("coins", 414200).put("solo_finish", true)

    private fun report(event: String = "credits", receipt: JSONObject? = null): JSONObject {
        val count = if (receipt == null) 0 else 1
        val rows = JSONArray()
        if (receipt != null) rows.put(receipt)
        return params(event).put("session", "session-1").put("race_in_flight", false)
            .put("starts_sent", count).put("rounds_settled", count).put("completed_runs", count)
            .put("ticket_reconciliations", rows)
    }

    private fun matches(report: JSONObject) = QueueResultProof.matches(task, params(), report, "completed")

    @Test fun verifiedFreeAndOneTicketCreditsPreserveTheActualCostInStats() {
        for (cost in 0..1) {
            val receipt = row(cost)
            if (cost == 0) receipt.put("zero_ticket_verified", true).put("ledger_phase", "booked")
                .put("tickets_spent_net", -1).put("blue_delta", 0)
            val result = report(receipt = receipt)
            assertTrue(matches(result))
            val stats = QueueResultProof.ticketStats(task, result).single().getJSONObject("settlement")
            assertEquals(cost, stats.getInt("tickets_used"))
            assertEquals(414200, stats.getInt("coins"))
        }
    }

    @Test fun zeroCostIsLegalButConflictingFreePriceEvidenceIsRejected() {
        val receipt = row(0).put("tickets_spent_net", 0)
        val result = report(receipt = receipt)
        assertTrue(matches(result))
        assertFalse(matches(result.put("verifiedTicketCost", 1)))
        result.remove("verifiedTicketCost")
        for (bad in listOf(false, 1, "true", JSONObject.NULL)) {
            assertFalse(matches(result.also { receipt.put("zero_ticket_verified", bad) }))
        }
        receipt.put("zero_ticket_verified", true)
        assertTrue(matches(result))
        receipt.remove("ticket_cost")
        assertFalse(matches(result))
        for (bad in listOf(JSONObject.NULL, false, -1, 0.0, "0", 1, 2)) {
            receipt.put("ticket_cost", bad)
            assertFalse(bad.toString(), matches(result))
        }
        receipt.put("ticket_cost", 0)
        result.remove("rounds_settled")
        assertFalse(matches(result))
        receipt.put("ledger_phase", "booked")
        assertTrue(matches(result))
        result.put("rounds_settled", 0)
        assertFalse(matches(result))
    }

    @Test fun freeCreditsAllowRegenerationButRejectConflictingReadings() {
        val row = row(0).put("zero_ticket_verified", true).put("tickets_before", 2).put("tickets_after", 3)
        val data = report(receipt = row)
        assertTrue(matches(data))
        row.put("tickets_spent_net", 0)
        assertFalse(matches(data))
        row.put("tickets_after", 2)
        assertTrue(matches(data))
        row.put("tickets_after", 1)
        assertFalse(matches(data))
    }

    @Test fun freeProofNeverOverridesAnUnsettledStartOrDebitConflict() {
        fun free() = row(0).put("zero_ticket_verified", true)
        for ((key, bad) in listOf("race_in_flight" to true, "suspected_start" to true, "pending_debit" to true,
            "blue_delta" to -1, "tickets_spent_net" to 1, "ticket_refill" to JSONObject(),
            "ledger_phase" to "entered", "cost_unconfirmed" to true, "zero_ticket_verified" to false)) {
            assertFalse(key, matches(report(receipt = free()).put(key, bad)))
            assertFalse(key, matches(report(receipt = free().put(key, bad))))
        }
        assertFalse(matches(report(receipt = free()).put("starts_sent", 2)))
        assertFalse(matches(report(receipt = free().put("solo_finish", false))))
        assertTrue(QueueResultProof.matches(task, params("hunt"), report("hunt", free()), "completed"))
        assertFalse(QueueResultProof.matches(task, params("hunt"),
            report("hunt", free().put("verifiedTicketCost", 1)), "completed"))
    }

    @Test fun oneTicketRejectsContradictoryOrPendingEvidenceAtEitherLevel() {
        fun paid() = row(1).put("ledger_phase", "booked").put("tickets_before", 6)
            .put("tickets_after", 5).put("tickets_spent_net", 1).put("blue_delta", 0)
        assertTrue(matches(report(receipt = paid())))
        assertTrue(matches(report(receipt = paid().put("tickets_after", 6).put("tickets_spent_net", 0))))
        for ((key, bad) in listOf("cost_unconfirmed" to true, "blue_delta" to -1, "pending_debit" to true,
            "pending_charge" to true, "refill_pending" to true, "paid_used" to 1, "spending_conflict" to true,
            "ledger_phase" to "pressed", "ledger_phase" to JSONObject.NULL, "tickets_spent_net" to -1,
            "tickets_used" to 0, "tickets_after" to 4, "ok" to false, "blue_delta" to "0",
            "zero_ticket_verified" to true, "race_in_flight" to true, "ticket_refill" to JSONObject())) {
            assertFalse(key, matches(report(receipt = paid()).put(key, bad)))
            assertFalse(key, matches(report(receipt = paid().put(key, bad))))
        }
        assertFalse(matches(report(receipt = paid()).put("ledger_phase", "settled")))
    }

    private fun failure(report: JSONObject) = JSONObject().put("task_id", task)
        .put("ok", false).put("status", "safety_stopped").put("report", report)

    private fun resolve(p: JSONObject, raw: JSONObject, sawRace: Boolean = false) =
        QueueRunPolicy.resolveTicketExhaustion(task, p, raw, sawRace)

    @Test fun cleanExhaustionHandsOffToFreeCreditsThenMultiplayerWithoutFuelRetry() {
        for (event in listOf("D", "cups_all", "hunt", "hunt_rank", "condition", "credits")) {
            val p = params(event)
            val next = if (event == "credits") emptyList() else listOf(QueuedTask(task, params()))
            val mp = QueuedTask("multiplayer", params("classic"))
            val q = QueueHotSync(listOf(QueuedTask(task, p)) + next + mp, true)
            val batches = RaceBatches(q.takeNext()!!.second, 0, singleRound = true)
            val raw = failure(report(event).put("status_code", empty).put("fuel_exhausted", true))
            val result = resolve(p, raw)
            val verified = result.getJSONObject("report")
            assertEquals("skipped", result.opt("status"))
            assertTrue(TicketRefillPolicy.resultMatches(task, p, verified))
            assertTrue(QueueResultProof.matches(task, p, verified, "skipped"))
            val policy = QueueRunPolicy()
            policy.begin(task, "race")
            assertTrue(policy.accept(task, result.opt("task_id"), result.opt("ok"), result.opt("status"),
                0, verified.opt("race_in_flight"), QueueResultProof.settled(verified)))
            assertFalse(batches.more(verified))
            assertFalse(q.deferFuel(batches))
            if (next.isNotEmpty()) assertEquals("credits", q.takeNext()!!.second.params.opt("event"))
            assertEquals("multiplayer", q.takeNext()!!.second.taskId)
            assertNull(q.takeNext())
        }
    }

    @Test fun settledHuntKeepsItsIncomeAndStopsSplitBatches() {
        val p = params("hunt").put("rounds", 5)
        val batches = RaceBatches(QueuedTask(task, p), 0, singleRound = true)
        val receipt = report("hunt", row(2)).put("terminal", "round_limit")
        val raw = failure(receipt).put("stop_reason", empty)
        val result = resolve(batches.next().params, raw, true)
        assertEquals(true, result.opt("ok"))
        assertEquals("completed", result.opt("status"))
        assertEquals("round_limit", receipt.opt("terminal"))
        val settled = result.getJSONObject("report")
        assertEquals(1, QueueResultProof.ticketStats(task, settled).size)
        assertFalse(batches.more(settled))
        assertEquals(1, batches.completed)
        assertNull(batches.retry(0, 0))
    }

    @Test fun nativeEmptyReasonBeatsTheGenericVehiclePoolLabel() {
        val report = report("condition").put("terminal", "empty").put("facts", JSONObject().put("reason", empty))
            .put("status_code", "selection_failed:no_playable_car_found")
        report.remove("ticket_reconciliations")
        val result = resolve(params("condition"), failure(report).put("ok", true).put("status", "skipped"))
        assertTrue(result.getBoolean("ok"))
        assertEquals(empty, result.getString("stop_reason"))
    }

    @Test fun exhaustionCannotExcuseRiskOrAReceiptFromAnotherMode() {
        fun raw() = failure(report("hunt")).put("stop_reason", empty)
        val p = params("hunt")
        for ((key, value) in listOf("race_in_flight" to true, "suspected_start" to true, "starts_sent" to 1,
            "start_attempted" to true, "status_code" to "stop_safety_blocked", "cause" to "wallet",
            "refill_pending" to true, "ticket_refill" to JSONObject(), "blue_spent" to 50,
            "terminal" to "start_unknown", "blue_delta" to -50, "conflict_detections" to 1,
            "rounds_settled" to 1, "tickets_used" to 1, "event" to "condition", "session" to "")) {
            val result = raw()
            result.getJSONObject("report").put(key, value)
            assertFalse(key, resolve(p, result).getBoolean("ok"))
        }
        assertFalse(resolve(p, raw(), true).getBoolean("ok"))
        assertFalse(resolve(p, raw().put("status", "stopped")).getBoolean("ok"))
        assertFalse(resolve(p.put("ticket_refill", JSONObject()), raw()).getBoolean("ok"))
        assertFalse(resolve(params(), failure(report(receipt = row(0).put("verifiedTicketCost", 1))).put("stop_reason", empty)).getBoolean("ok"))
        for (other in listOf("daily_loot", "multiplayer", "season_events"))
            assertFalse(QueueRunPolicy.resolveTicketExhaustion(other, params("hunt"), raw(), false).getBoolean("ok"))
    }
}
