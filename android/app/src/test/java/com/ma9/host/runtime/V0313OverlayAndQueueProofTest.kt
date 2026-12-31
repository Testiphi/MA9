package com.ma9.host.runtime

import com.ma9.host.input.BoundGameClient
import com.ma9.host.overlay.TaskCarChip
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.nio.file.Files

class V0313OverlayAndQueueProofTest {
    private val lenovo = "com.aligames.kuang.kybc.lenovo"
    private val mi = "com.aligames.kuang.kybc.mi"

    @Test fun lenovoHasAnExactForegroundIdentityAndIndependentMemo() {
        assertEquals("联想", BoundGameClient.channels.getValue(lenovo).labelZh)
        assertEquals(lenovo, BoundGameClient.windowGame(lenovo, "$lenovo.MainActivity"))
        assertEquals(lenovo, com.ma9.host.input.ShizukuInputBackend.focusedGame(
            sequenceOf("mCurrentFocus=Window{a1 u0 $lenovo/.MainActivity}")))
        assertEquals("", BoundGameClient.windowGame("other.lenovo", ".MainActivity"))
        assertEquals("", BoundGameClient.windowGame(lenovo, ".PaymentActivity"))
        val dir = Files.createTempDirectory("ma9-lenovo").toFile()
        try {
            val first = AccountMemoBridge.bindChannel(dir, lenovo)
            first.parentFile!!.mkdirs()
            first.writeText(JSONObject().put("channel_package", lenovo).toString())
            val second = AccountMemoBridge.bindChannel(dir, mi)
            assertNotEquals(first, second)
            assertFalse(second.exists())
            assertNull(AccountMemoBridge.profile(dir, mi))
            assertEquals(first, AccountMemoBridge.bindChannel(dir, lenovo))
            assertEquals(lenovo, AccountMemoBridge.profile(dir)?.getString("channel_package"))
        } finally { dir.deleteRecursively() }
    }

    @Test fun chipReflectsActualModeAndEditsWithoutCrossingSeries() {
        val data = CarPriorityOverrides()
        fun label(id: String, slots: String = "") = TaskCarChip.label(TaskCarChip.mode(id)!!, data, slots, false)
        for (task in listOf("daily_loot", "daily_hunt", "daily_credits", "daily_condition", "daily_cups",
            "mp_upper", "mp_middle", "mp_weekend", "season_special", "season_rampage")) {
            assertEquals("🚗 默认选车 · 点此设车", label(task))
        }
        assertNull(TaskCarChip.mode("free_rewards"))
        assertEquals("hunt", TaskCarChip.mode("live:1", "hunt_rank"))
        data.group("mp2_trial").getValue("").toggle(CarRef("1", "车"), false)
        assertTrue(label("mp_middle").contains("优先 1 辆"))
        assertTrue(label("mp_upper").contains("默认"))
        assertTrue(label("mp_weekend", "1-5,7").contains("6 辆"))
        assertTrue(TaskCarChip.label("mp1", data, "", true).contains("段位车单"))
    }

    @Test fun armedTapCancelsAndOnlyActualSamplingEnablesSave() {
        var label = ""
        var tap = {}
        fun session() = RecordingSession { text, action -> label = text; tap = action }.also { it.arm() }
        val cancelled = session()
        assertTrue(label.contains("待进局"))
        tap()
        cancelled.sampled(1)
        assertEquals(RecordingSession.Phase.CANCELLED, cancelled.phase)
        val recording = session()
        val staleCancel = tap
        recording.sampled(0)
        staleCancel()
        recording.sampled(12)
        assertTrue(label.contains("已记 12 步"))
        tap()
        assertEquals(RecordingSession.Phase.FINISHING, recording.phase)
        recording.close()
        tap()
        assertEquals(RecordingSession.Phase.CLOSED, recording.phase)
        assertTrue(RecordingSession.missing(false, true, true)!!.contains("截屏"))
        assertTrue(RecordingSession.missing(true, false, true)!!.contains("无障碍"))
        assertTrue(RecordingSession.missing(true, true, false)!!.contains("Shizuku"))
        assertNull(RecordingSession.missing(true, true, true))
    }

    private fun params() = JSONObject().put("event", "hunt").put("mode", "race").put("rounds", 1)
    private fun report(row: JSONObject) = params().put("session", "s").put("starts_sent", 1)
        .put("rounds_settled", 1).put("race_in_flight", false).put("ticket_reconciliations", JSONArray().put(row))
    private fun accepts(result: JSONObject) = QueueResultProof.matches("daily_events", params(), result, "completed")

    @Test fun dailyContractsCanOnlyNarrowTheOriginalPriceSet() {
        val allowed = mapOf("hunt_rank" to 2..2, "hunt" to 1..2, "condition" to 1..2, "D" to 1..1)
        for ((event, prices) in allowed) for (cost in 0..4) {
            val request = params().put("event", event)
            val row = JSONObject().put("ticket_cost", cost)
            val result = report(row).put("event", event)
            fun matches() = QueueResultProof.matches("daily_events", request, result, "completed")
            assertEquals("$event legacy $cost", cost in prices, matches())
            result.put("verifiedTicketRange", JSONArray(listOf(0, 4)))
            row.put("verifiedTicketCost", cost)
            assertEquals("$event explicit $cost", cost in prices, matches())
            row.put("verifiedTicketCost", cost + 1)
            assertFalse(matches())
        }
    }

    @Test fun everyRowMustMatchAllContractsAtEveryLevel() {
        val row = JSONObject().put("ticket_cost", 2)
        val result = report(row).put("verifiedTicketRange", JSONArray(listOf(1, 2)))
        assertTrue(accepts(result))
        for (bad in listOf(-1, 1, "2", 2.0, JSONObject.NULL)) {
            row.put("verified_ticket_cost", bad)
            assertFalse(accepts(result))
        }
        row.put("verified_ticket_cost", 2)
        assertTrue(accepts(result))
        for (range in listOf(JSONArray(listOf(0, 1)), JSONArray(listOf(2)), JSONArray(listOf(3, 1)),
            JSONObject().put("min", 0).put("max", "2"), JSONObject.NULL)) {
            result.put("verifiedTicketRange", range)
            assertFalse(accepts(result))
        }
        result.remove("verifiedTicketRange")
        val envelope = JSONObject().put("report", result).put("verifiedTicketCost", 1)
        assertNotNull(QueueResultProof.violation("daily_events", params(), envelope))
        envelope.put("verifiedTicketCost", 2)
        assertNull(QueueResultProof.violation("daily_events", params(), envelope))
        result.getJSONArray("ticket_reconciliations").put(JSONObject().put("ticket_cost", 1))
        assertNotNull(QueueResultProof.violation("daily_events", params(), envelope))
    }

    @Test fun creditsStillRequiresSeparateFreeProofAndRejectsHigherPrices() {
        val request = params().put("event", "credits")
        val row = JSONObject().put("ticket_cost", 0).put("solo_finish", true).put("coins", 100)
        val result = report(row).put("event", "credits")
        fun accepted() = QueueResultProof.matches("daily_events", request, result, "completed")
        assertFalse(accepted())
        result.put("verifiedTicketCost", 0)
        assertFalse(accepted())
        row.put("zero_ticket_verified", true)
        assertTrue(accepted())
        row.put("ledger_phase", "ARMED")
        assertFalse(accepted())
        row.put("ledger_phase", "booked").put("ticket_cost", 1).put("zero_ticket_verified", false)
        assertFalse(accepted())
        result.put("verifiedTicketCost", 1)
        assertTrue(accepted())
        row.put("ticket_cost", 3)
        result.remove("verifiedTicketCost")
        assertFalse(accepted())
        result.put("verifiedTicketCost", 3)
        assertFalse(accepted())
    }

    @Test fun seasonKeepsOrderedStartIdsAndTicketCeiling() {
        val request = params().put("event", "special").put("rounds", 2)
        fun row(id: Int, used: Int) = JSONObject().put("start_id", id)
            .put("settlement", JSONObject().put("tickets_used", used))
        val last = row(2, 2)
        val result = JSONObject(request.toString()).put("session", "session").put("race_in_flight", false)
            .put("starts_sent", 2).put("rounds_settled", 2).put("rounds", JSONArray().put(row(1, 0)).put(last))
        fun accepted() = QueueResultProof.matches("season_events", request, result, "completed")
        assertTrue(accepted())
        last.put("start_id", 1)
        assertFalse(accepted())
        last.put("start_id", 2)
        val settlement = last.getJSONObject("settlement")
        settlement.put("tickets_used", 3)
        assertFalse(accepted())
        val range = JSONObject().put("min", 0).put("max", 3)
        last.put("verified_ticket_range", range)
        assertFalse(accepted())
        settlement.put("tickets_used", 2)
        assertTrue(accepted())
        range.put("max", 1)
        assertFalse(accepted())
    }

    @Test fun gauntletRequiresExactlyOneTicketPerChallengeAndVerifiedRaces() {
        val request = params().put("event", "ranked")
        val race = JSONObject().put("challenge", 1).put("race_slot", 1).put("verified", true)
        val pair = JSONArray(listOf(5, 4))
        val result = JSONObject(request.toString()).put("session", "g").put("pending_challenge", false)
            .put("completed_challenges", 1).put("refreshes", 0).put("phase", "stop_no_tickets")
            .put("blue_before", 15).put("blue_after", 15).put("races", JSONArray().put(race))
            .put("ticket_debits", JSONArray().put(pair))
        fun accepted() = QueueResultProof.matches("gauntlet", request, result, "completed")
        assertTrue(accepted())
        for (cost in listOf(0, 2)) {
            pair.put(1, 5 - cost)
            assertFalse(accepted())
            result.put("verifiedTicketCost", cost)
            assertFalse(accepted())
            result.remove("verifiedTicketCost")
        }
        pair.put(1, 4)
        result.put("verifiedTicketCost", 2)
        assertFalse(accepted())
        result.put("verifiedTicketCost", 1)
        assertTrue(accepted())
        result.put("blue_after", 14)
        assertFalse(accepted())
        result.put("blue_after", 16)
        race.put("verified", false)
        assertFalse(accepted())
    }

    @Test fun unauthorizedDebitAtAnyLevelStopsTheQueue() {
        for (key in listOf("blueTokensDelta", "blue_tokens_delta", "blue_delta")) {
            val row = JSONObject().put("ticket_cost", 1).put(key, -1)
            assertFalse(accepts(report(row).put("blueTokensDelta", 0)))
            assertTrue(accepts(report(row.put(key, 1))))
        }
        val result = report(JSONObject().put("ticket_cost", 1))
        assertFalse(accepts(result.put("blue_before", 20).put("blue_after", 19)))
        assertTrue(accepts(result.put("blue_after", 20)))
        assertFalse(accepts(result.put("blue_spent", 1)))
        val envelope = JSONObject().put("blue_delta", -1).put("report", result.put("blue_spent", 0))
        assertNotNull(QueueResultProof.violation("daily_events", params(), envelope))
    }

    private val openPhases = listOf("reserved", "armed", "pressed", "accepted", "entered", "finished", "verified", "unresolved")
    private val closedPhases = listOf("booked", "uncredited", "cancelled", "rejected", "released")

    @Test fun onlyExplicitLedgerFieldsAndStartFlagsCanHoldTheQueue() {
        for (phase in openPhases + closedPhases) {
            val open = phase in openPhases
            for (key in listOf("ledger_phase", "ledgerPhase", "start_ledger_phase", "startLedgerPhase",
                "start_ledger_state", "startLedgerState")) {
                val row = JSONObject().put("ticket_cost", 1).put(key, phase.uppercase())
                assertEquals("$key $phase", !open, accepts(report(row)))
            }
            for (key in listOf("ledger", "start_ledger", "startLedger")) {
                for (field in listOf("phase", "state")) {
                    val ledger = JSONObject().put(field, phase)
                    val result = JSONObject().put(key, ledger)
                    assertEquals("$key.$field $phase", open, QueueResultProof.pendingLedger(result))
                }
            }
            assertFalse(QueueResultProof.pendingLedger(JSONObject().put("terminal", phase).put("phase", phase)))
        }
        for (key in listOf("race_in_flight", "suspected_start")) {
            assertTrue(QueueResultProof.pendingLedger(JSONObject().put(key, true)))
        }
        for (flag in listOf("open", "in_flight")) {
            assertTrue(QueueResultProof.pendingLedger(JSONObject().put("ledger", JSONObject().put(flag, true))))
        }
        assertFalse(QueueResultProof.pendingLedger(JSONObject().put("terminal", "uncredited")
            .put("phase", "stop_no_tickets").put("startLedger", "ARMED")
            .put("ledger", JSONObject().put("pending", true).put("status", "entered"))))
    }

    @Test fun onlyOpenPhasesPersistAcrossDispatchersAndPreventSwitching() {
        for (phase in openPhases + closedPhases) {
            val storage = InMemorySharedPreferences()
            val data = JSONObject().put("startLedger", JSONObject().put("phase", phase))
            val skip = report(JSONObject()).put("starts_sent", 0).put("rounds_settled", 0)
                .put("ticket_reconciliations", JSONArray()).put("startLedger", data.getJSONObject("startLedger"))
            assertEquals(phase, phase in closedPhases, QueueResultProof.matches("daily_events", params(), skip, "skipped"))
            TaskExecutionGuard(storage).execute(lenovo, "a", params()) { data }
            val next = TaskExecutionGuard(storage)
            val switched = runCatching {
                next.execute(lenovo, "b", params().put("use_state_engine", true)) { JSONObject() }
            }
            if (phase in openPhases) assertTrue(phase, switched.exceptionOrNull() is IllegalStateException)
            else assertTrue(phase, switched.isSuccess)
        }
    }

    @Test fun onlyAMatchingRefillCanAuthorizeAReportLevelDebit() {
        val grant = JSONObject().put("mode", "blue").put("event", "hunt").put("limit", 1)
        val request = params().put("ticket_refill", grant)
        val refill = JSONObject(grant.toString()).put("pending", false).put("paid_used", 1)
            .put("free_used", 0).put("blue_spent", 40)
        val result = report(JSONObject().put("ticket_cost", 1))
            .put("ticket_refill", refill).put("blueTokensDelta", -40)
        assertNull(QueueResultProof.violation("daily_events", request, result))
        assertNotNull(QueueResultProof.violation("daily_events", params(), result))
        result.put("blueTokensDelta", -41)
        assertNotNull(QueueResultProof.violation("daily_events", request, result))
    }

    @Test fun manualFinishIsNotRecordedAsARaceGesture() {
        val viewport = HumanRouteGestureSampler.Viewport(1600, 900, overlay = { intArrayOf(1400, 200, 200, 80) })
        assertNull(viewport.normalize(1450, 230))
        assertNotNull(viewport.normalize(1399, 230))
    }

    @Test fun manualReentryRequiresAConfirmedSameChannelEngineReceipt() {
        val storage = InMemorySharedPreferences()
        val guard = TaskExecutionGuard(storage)
        guard.execute(lenovo, "a", params()) {
            JSONObject().put("starts_sent", 1).put("rounds_settled", 1).put("race_in_flight", false)
        }
        assertNull(guard.recoverInterrupted(lenovo, true) { error("no pending ledger") })
        for (manualRestart in listOf(true, false)) {
            guard.execute(lenovo, "a", params()) { JSONObject().put("race_in_flight", true) }
            val next = TaskExecutionGuard(storage)
            val report = JSONObject().put("starts_sent", 0).put("archived", manualRestart)
            val task = if (manualRestart) "verify_interrupted_at_menu" else "clear_interrupted"
            val result = JSONObject().put("ok", true).put("status", "completed")
                .put("task_id", task).put("report", report)
            if (manualRestart) {
                assertTrue(runCatching { next.recoverInterrupted(lenovo, true) { result } }.isFailure)
                report.put("menu_verified", true)
                val manual = JSONObject(result.toString()).put("task_id", "clear_interrupted")
                assertTrue(runCatching { next.recoverInterrupted(lenovo, true) { manual } }.isFailure)
            }
            assertTrue(runCatching { next.recoverInterrupted(mi, manualRestart) { result } }.isFailure)
            for (bad in listOf(JSONObject(), JSONObject(result.toString()).put("ok", false),
                JSONObject(result.toString()).put("suspected_start", true))) {
                assertTrue(runCatching { next.recoverInterrupted(lenovo, manualRestart) { bad } }.isFailure)
                assertTrue(runCatching { next.execute(lenovo, "b", params()) { JSONObject() } }.isFailure)
            }
            next.recoverInterrupted(lenovo, manualRestart) {
                assertEquals(task, it)
                assertTrue(runCatching { guard.execute(lenovo, "b", params()) { JSONObject() } }.isFailure)
                result
            }
            next.execute(lenovo, "b", params()) { JSONObject() }
        }
    }

    @Test fun staleAcknowledgementCannotClearANewerPendingResult() {
        val storage = InMemorySharedPreferences()
        val original = TaskExecutionGuard(storage)
        val replacement = TaskExecutionGuard(storage)
        val settle = params().put("mode", "settle")
        original.execute(lenovo, "a", params()) { JSONObject().put("ledger_phase", "entered") }
        original.execute(lenovo, "a", settle) { JSONObject().put("ledger_phase", "booked") }
        replacement.execute(lenovo, "a", settle) { JSONObject().put("ledger_phase", "unresolved") }
        original.verifiedSettlement(lenovo, "a", settle)
        val attempt = runCatching { replacement.execute(lenovo, "b", params()) { JSONObject() } }
        assertTrue(attempt.exceptionOrNull() is IllegalStateException)
    }

    @Test fun oneEnginePerInstanceAndOnlyTheOriginalSettlementCanUnlockIt() {
        val storage = InMemorySharedPreferences()
        val guard = TaskExecutionGuard(storage)
        val next = params().put("use_state_engine", true)
        fun blocked(attempt: () -> Unit) {
            assertTrue(runCatching(attempt).exceptionOrNull() is IllegalStateException)
        }
        guard.execute(lenovo, "a", params()) {
            blocked { guard.execute(lenovo, "a", next) { JSONObject() } }
            blocked { TaskExecutionGuard(storage).execute(lenovo, "a", next) { JSONObject() } }
            blocked { guard.execute(lenovo, "a", params()) { JSONObject() } }
            JSONObject()
        }
        blocked { guard.execute(lenovo, "a", next) { JSONObject() } }
        guard.execute(lenovo, "a", params()) { JSONObject().put("startLedgerPhase", "PRESSED") }
        val restarted = TaskExecutionGuard(storage)
        val settle = params().put("mode", "settle")
        restarted.verifiedSettlement(mi, "a", settle)
        blocked { restarted.execute(lenovo, "clear_interrupted", JSONObject()) { JSONObject() } }
        blocked { restarted.execute(lenovo, "a", next.put("mode", "settle")) { JSONObject() } }
        blocked { restarted.execute(lenovo, "a", params()) { JSONObject() } }
        restarted.execute(lenovo, "a", settle) { JSONObject().put("ledger_phase", "unresolved") }
        restarted.verifiedSettlement(lenovo, "a", settle)
        blocked { restarted.execute(lenovo, "b", params()) { JSONObject() } }
        restarted.execute(lenovo, "a", settle) { JSONObject().put("ledger_phase", "uncredited") }
        restarted.verifiedSettlement(lenovo, "a", settle)
        restarted.execute(lenovo, "b", params()) { JSONObject() }
    }
}
