package com.ma9.host.runtime

import com.ma9.host.runtime.GauntletDefensePolicy as Policy
import com.ma9.host.runtime.GauntletDefensePolicy.Request
import com.ma9.host.runtime.OverlayConfigStore.QueuedTask
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant

class GauntletDefensePolicyTest {
    private val saturday = Instant.parse("2026-12-25T16:00:00Z")
    private val before = Instant.parse("2026-12-27T15:42:00Z")
    private val after = Instant.parse("2026-12-27T15:46:00Z")
    private val prepare = Request(Policy.PREPARE)
    private val hold = Request(Policy.HOLD, "23:44:00")

    private fun params(request: Request) = request.workerParams(request.due(saturday))

    private fun report(request: Request, reused: Boolean = false, skipped: Boolean = false): JSONObject {
        val prepared = !skipped && !reused
        val sent = request.hold && !skipped
        val races = JSONArray()
        if (prepared) for (slot in 1..5) {
            races.put(JSONObject().put("race_slot", slot).put("verified", true).put("challenge", 1))
        }
        val times = JSONArray()
        if (!skipped) listOf(45_201, 39_223, 41_003, 37_490, 59_060).forEach { times.put(it) }
        val out = JSONObject()
            .put("session", "run-a").put("event", request.event).put("mode", "race")
            .put("pending_challenge", false).put("completed_challenges", 0).put("refreshes", 0)
            .put("ticket_debits", JSONArray()).put("races", races).put("qualification_times_ms", times)
            .put("prepared_defense", prepared).put("reused_defense", !skipped && reused)
            .put("blue_before", 123).put("blue_after", 123)
            .put("coins_before", 500).put("coins_after", if (prepared) 2_500 else 500)
            .put("submitted", sent).put("attempted", sent).put("hold_screen", !skipped && !request.hold)
        if (request.hold) out.put("hold_clock", request.holdClock)
        return when {
            skipped -> out.put("phase", "stop_already_ranked").put("reason", "already_ranked")
                .put("screen", "home_duel_card")
            !request.hold -> out.put("phase", "stop_hold_qualified").put("reason", "qualification_held")
                .put("screen", "qualification_results")
            else -> out.put("phase", "stop_daily_done").put("reason", "ranked_lobby_observed")
                .put("screen", "ranked_lobby").put("receipt", "ranked_lobby")
                .put("hold_due", "2026-12-27T${request.holdClock}+08:00")
                .put("attempted_at", "2026-12-27T${request.holdClock}.123456+08:00").put("delay_seconds", .123456)
        }
    }

    private fun accepted(request: Request, result: JSONObject, status: String = "completed") =
        Policy.resultMatches(params(request), result, status, after)

    private fun refused(task: QueuedTask, manual: Boolean = true, now: Instant = before) {
        assertTrue(runCatching { Policy.request(listOf(task), manual, now) }.isFailure)
    }

    @Test fun onlyTwoManualOperationsWithAnExplicitTimeAndNoStoredApproval() {
        for (req in listOf(prepare, hold)) {
            val task = QueuedTask("gauntlet", req.params())
            assertEquals(req, Policy.request(listOf(task), true, saturday))
            assertEquals(req, Policy.request(listOf(task), true, before))
            assertFalse(task.params.has("hold_confirmed"))
            refused(task, false)
            refused(QueuedTask("multiplayer", req.params()))
            val imported = OverlayConfigStore.deserializeQueue(OverlayConfigStore.serializeQueue(listOf(task)))
            assertTrue(runCatching { Policy.request(imported, false, before) }.isFailure)
            assertTrue(runCatching { Policy.request(listOf(task, task), true, before) }.isFailure)
            assertTrue(runCatching {
                Policy.request(listOf(QueuedTask("daily_loot", JSONObject()), task), true, before)
            }.isFailure)
            for ((key, value) in listOf(
                "mode" to "preview", "rounds" to 2, "rounds" to -1, "rounds" to "1", "rounds" to 1.0,
                "hold_confirmed" to true, "hold_confirmed" to false, "hold_confirmed" to JSONObject.NULL,
                "allow_submit_qualification" to true, "refresh" to true, "run_limit" to "1",
                "account_conflict_policy" to "30m", "ticket_refill" to JSONObject(), "hold_due" to "2026-12-27T23:44:00+08:00",
            )) refused(QueuedTask("gauntlet", req.params().put(key, value)))
        }
        refused(QueuedTask("gauntlet", prepare.params().put("hold_clock", "23:44:00")))
        refused(QueuedTask("gauntlet", hold.params().apply { remove("hold_clock") }))
        refused(QueuedTask("gauntlet", hold.params().put("event", "defense_other")))
        refused(QueuedTask("gauntlet", JSONObject().put("event", "ranked").put("hold_confirmed", true)))
        assertNull(Policy.request(listOf(QueuedTask("gauntlet", JSONObject().put("event", "qualifier"))), true, before))
        assertNull(Policy.request(listOf(QueuedTask("gauntlet", JSONObject().put("event", "ranked"))), false, before))
        assertEquals(setOf("ranked"), OverlayConfigStore.RACE_OPTIONS.getValue("gauntlet").events.keys)
    }

    @Test fun allLeadSecondsAreExplicitAndTheDefaultIsNotAnApproval() {
        val options = (600 downTo 5).map(Policy::clockForLead)
        assertEquals(596, options.distinct().size)
        assertEquals("23:35:00", options.first())
        assertEquals("23:43:45", Policy.clockForLead(Policy.DEFAULT_LEAD))
        assertEquals("23:44:55", options.last())
        for (time in options) {
            val req = Request(Policy.HOLD, time)
            assertFalse(req.params().has("hold_confirmed"))
            assertTrue(accepted(req, report(req)))
        }
        for (time in listOf("", "23:34:59", "23:44:56", "23:44:59", "23:45:00", "23:44", "23:43:60", "23:44:0", " 23:44:00",
            "23:44:01.250", "23:44:00+08:00", "23:44:00\n", "２３:４４:００")) {
            refused(QueuedTask("gauntlet", hold.params().put("hold_clock", time)))
        }
        for (bad in listOf(-1, 0, 4, 601)) assertTrue(runCatching { Policy.clockForLead(bad) }.isFailure)
    }

    @Test fun weekendUsesBeijingDateAndNeverMovesAnExpiredChoiceIntoTheNextWeek() {
        assertEquals("2026-12-27T23:44+08:00", hold.due(saturday).toString())
        assertEquals(hold.due(saturday), hold.due(before))
        for (req in listOf(prepare, hold)) {
            val task = QueuedTask("gauntlet", req.params())
            refused(task, now = saturday.minusSeconds(1))
            refused(task, now = Instant.parse("2026-12-27T16:00:00Z"))
        }
        val task = QueuedTask("gauntlet", hold.params())
        refused(task, now = Instant.parse("2026-12-27T15:44:00Z"))
        refused(task, now = after)
    }

    @Test fun onePositiveConfirmationIsSynchronousSingleUseAndBoundToItsExactChoice() {
        val gate = Policy.ConfirmationGate()
        assertFalse(gate.consume(hold))
        gate.confirm(hold) {
            assertTrue(gate.consume(hold.copy()))
            assertFalse(gate.consume(hold))
        }
        gate.confirm(hold) {
            assertFalse(gate.consume(hold.copy(holdClock = "23:44:01")))
            assertFalse(gate.consume(hold))
        }
        gate.confirm(hold) { gate.cancel() }
        assertFalse(gate.consume(hold))
        assertTrue(runCatching { gate.confirm(hold) { error("cancelled") } }.isFailure)
        assertFalse(gate.consume(hold))
        assertTrue(runCatching { gate.confirm(prepare) {} }.isFailure)
    }

    @Test fun preparedOrReusedDefenseIsAcceptedOnlyWithFiveVerifiedTimes() {
        for (req in listOf(prepare, hold)) {
            for (reused in listOf(true, false)) {
                assertTrue(accepted(req, report(req, reused)))
                assertFalse(accepted(req, report(req, reused).put("prepared_defense", reused)))
                assertFalse(accepted(req, report(req, reused).put("reused_defense", !reused)))
                assertFalse(accepted(req, report(req, reused).apply { getJSONArray("qualification_times_ms").remove(4) }))
                for (bad in listOf("30000", 4999, 180001, 0, true, 30300.5, JSONObject.NULL)) {
                    assertFalse(accepted(req, report(req, reused).apply { getJSONArray("qualification_times_ms").put(1, bad) }))
                }
                assertFalse(accepted(req, report(req, reused).apply { getJSONArray("qualification_times_ms").put(40000) }))
            }
            for ((key, value) in listOf("verified" to false, "challenge" to 2, "race_slot" to 1)) {
                assertFalse(accepted(req, report(req).apply { getJSONArray("races").getJSONObject(2).put(key, value) }))
            }
            assertFalse(accepted(req, report(req).put("races", JSONArray())))
            assertFalse(accepted(req, report(req, reused = true).put("races", report(req).getJSONArray("races"))))
        }
    }

    @Test fun alreadyRankedIsTheOnlySkipAndMustNotHaveAnAttemptOrNewRaces() {
        for (req in listOf(prepare, hold)) {
            fun skip() = report(req, skipped = true)
            assertTrue(accepted(req, skip(), "skipped"))
            assertTrue(accepted(req, skip().put("screen", "ranked_lobby"), "skipped"))
            assertFalse(accepted(req, skip()))
            assertFalse(accepted(req, report(req), "skipped"))
            for ((field, value) in listOf(
                "attempted" to true, "submitted" to true, "reused_defense" to true, "prepared_defense" to true,
                "phase" to "stop_unranked", "reason" to "missing", "screen" to "qualification_results",
                "hold_screen" to true, "receipt" to "ranked_lobby", "qualification_times_ms" to JSONArray().put(20000),
            )) assertFalse(field, accepted(req, skip().put(field, value), "skipped"))
        }
    }

    @Test fun staleUnsettledOrChargedReportsNeverCountAsCompletion() {
        for (req in listOf(prepare, hold)) {
            for ((field, value) in listOf(
                "event" to "qualifier", "mode" to "preview", "session" to "", "session" to 45,
                "pending_challenge" to true, "pending_challenge" to "false", "race_in_flight" to true,
                "suspected_start" to true, "completed_challenges" to 1, "refreshes" to 1, "refreshes" to "0",
                "ticket_debits" to JSONArray().put(1), "ticket_debit" to 1,
                "coins_spent" to 1, "blue_spent" to 1, "tickets_used" to 1,
                "rounds" to 2, "ticket_refill" to JSONObject(),
            )) assertFalse(field, accepted(req, report(req).put(field, value)))
            for (key in report(req).keys().asSequence().toList()) {
                if (key in setOf("blue_before", "blue_after", "coins_before", "coins_after")) {
                    assertTrue("optional $key", accepted(req, report(req).apply { remove(key) }))
                    continue
                }
                assertFalse("missing $key", accepted(req, report(req).apply { remove(key) }))
            }
            assertFalse(accepted(req, report(req), "safety_stopped"))
            assertFalse(accepted(req, report(req), "stopped"))
        }
    }

    @Test fun countdownPresetsUseGameTimeEvenWhenTheDeviceClockIsSlow() {
        assertEquals(listOf("23:44:00", "23:43:45", "23:43:30"), Policy.leadSeconds.map(Policy::clockForLead))
        for (lead in Policy.leadSeconds) {
            val req = Request(Policy.HOLD, Policy.clockForLead(lead))
            assertEquals(lead, req.lead)
            val attempt = req.due(saturday)!!.minusSeconds(60).plusNanos(123456000).toString()
            val res = report(req).put("attempted_at", attempt).put("time_source", "event_countdown")
                .put("remaining_seconds", lead - 0.123456).put("advance_seconds", lead)
                .put("blue_after", 100).put("coins_before", JSONObject.NULL)
            assertTrue(accepted(req, res))
            assertFalse(accepted(req, JSONObject(res.toString()).put("remaining_seconds", lead + 1)))
            assertFalse(accepted(req, JSONObject(res.toString()).put("advance_seconds", 0)))
            assertFalse(accepted(req, JSONObject(res.toString()).put("time_source", "beijing_clock")))
            val expired = res.put("submitted", false).put("phase", "stop_season_ended")
                .put("reason", "qualification_season_ended").put("screen", "season_ended").apply { remove("receipt") }
            assertTrue(accepted(req, expired, "skipped"))
            assertFalse(accepted(req, expired))
            assertFalse(accepted(req, expired.put("submitted", true), "skipped"))
        }
    }

    @Test fun preparationNeverAcceptsSubmissionAndHoldRequiresUnambiguousAuthorization() {
        for ((key, value) in listOf(
            "submitted" to true, "attempted" to true, "hold_screen" to false, "receipt" to "ranked_lobby",
            "screen" to "ranked_lobby", "hold_due" to "2026-12-27T23:44:00+08:00",
        )) assertFalse(key, accepted(prepare, report(prepare).put(key, value)))
        assertFalse(Policy.resultMatches(hold.params(), report(hold), "completed", after))
        assertFalse(Policy.resultMatches(params(hold).apply { remove("hold_due") }, report(hold), "completed", after))
        assertFalse(Policy.resultMatches(params(prepare).put("hold_confirmed", true), report(prepare), "completed", after))
        for (bad in listOf("true", 1, false)) {
            assertFalse(Policy.resultMatches(params(hold).put("hold_confirmed", bad), report(hold), "completed", after))
        }
        for ((key, value) in listOf(
            "attempted" to false, "submitted" to false, "hold_screen" to true, "receipt" to "tap_sent", "hold_confirmed" to false,
            "screen" to "qualification_results", "hold_clock" to "23:43:59", "reason" to "qualification_held",
        )) assertFalse(key, accepted(hold, report(hold).put(key, value)))
    }

    @Test fun preciseSubmissionWindowRequiresSundayBeijingTimeAndConsistentDelay() {
        for (valid in listOf(0, 1, 5)) {
            val receipt = report(hold).put("attempted_at", "2026-12-27T23:44:0$valid.000000+08:00")
                .put("delay_seconds", valid)
            assertTrue(accepted(hold, receipt))
        }
        for ((timestamp, delay) in listOf(
            "2026-12-27T23:43:59.999999+08:00" to 0,
            "2026-12-27T23:44:05.000001+08:00" to 5.000001,
            "2026-12-27T23:44:00.123456+08:00" to .123455,
            "2026-12-27T23:44:00.123456+09:00" to .123456,
            "2026-12-27T23:44+08:00" to 0,
            "2026-12-27T23:44:00.1234567+08:00" to .1234567,
            "2026-12-28T23:44:00.123456+08:00" to .123456,
            "not-a-time" to 0,
        )) assertFalse(timestamp, accepted(hold, report(hold).put("attempted_at", timestamp).put("delay_seconds", delay)))
        val edge = Request(Policy.HOLD, "23:44:55")
        assertFalse(accepted(edge, report(edge).put("attempted_at", "2026-12-27T23:45:00+08:00").put("delay_seconds", 5)))
        assertFalse(Policy.resultMatches(params(hold), report(hold), "completed", before))
        assertFalse(Policy.resultMatches(params(hold), report(hold), "completed", after.plusSeconds(7*86_400L)))
        assertFalse(accepted(hold, report(hold).put("hold_due", "2026-12-27T23:44:01+08:00")))
        assertFalse(accepted(hold, report(hold).put("hold_due", "2026-12-26T23:44:00+08:00")
            .put("attempted_at", "2026-12-26T23:44:00.123456+08:00")))
        val nextWeek = report(hold).put("hold_due", "2027-01-03T23:44:00+08:00")
            .put("attempted_at", "2027-01-03T23:44:00.123456+08:00")
        assertFalse(Policy.resultMatches(params(hold), nextWeek, "completed", after.plusSeconds(7 * 86_400L)))
        assertTrue(Policy.resultMatches(hold.workerParams(hold.due(saturday.plusSeconds(7 * 86_400L))),
            nextWeek, "completed", after.plusSeconds(7 * 86_400L)))
    }
}
