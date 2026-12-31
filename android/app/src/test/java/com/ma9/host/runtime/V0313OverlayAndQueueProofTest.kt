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

    @Test fun engineContractIsPerReceiptAndRequiresNonnegativeIntegers() {
        val row = JSONObject().put("ticket_cost", 4)
        val result = report(row)
        assertTrue(accepts(result))
        assertTrue(accepts(result.put("verifiedTicketRange", JSONArray(listOf(3, 5)))))
        assertFalse(accepts(result.also { row.put("verifiedTicketCost", 3) }))
        row.put("verifiedTicketCost", 4)
        assertTrue(accepts(result))
        assertFalse(accepts(result.put("verifiedTicketRange", JSONArray(listOf(0, 2)))))
        result.remove("verifiedTicketRange")
        row.remove("verifiedTicketCost")
        for (bad in listOf(-1, "4", 4.5, JSONObject.NULL)) {
            row.put("ticket_cost", bad)
            assertFalse(accepts(result))
        }
        val settlement = JSONObject().put("tickets_used", 3)
        val season = JSONObject().put("rounds", JSONArray().put(JSONObject().put("settlement", settlement)
            .put("verified_ticket_range", JSONObject().put("min", 0).put("max", 2))))
        assertNotNull(QueueResultProof.violation("season_events", params(), season))
    }

    @Test fun creditsUsesTheSameEngineContractAndPreservesPendingEvidence() {
        val request = params().put("event", "credits")
        val row = JSONObject().put("ticket_cost", 3).put("solo_finish", true).put("coins", 100)
        val result = report(row).put("event", "credits").put("verifiedTicketCost", 3)
        fun accepted() = QueueResultProof.matches("daily_events", request, result, "completed")
        assertTrue(accepted())
        row.put("ledger_phase", "ARMED")
        assertFalse(accepted())
        row.put("ledger_phase", "SETTLED").put("ticket_cost", 1)
        assertFalse(accepted())
    }

    @Test fun debitAndUnresolvedStartCannotBeHiddenBySuccessOrSkip() {
        for (key in listOf("blueTokensDelta", "blue_tokens_delta", "blue_delta")) {
            val row = JSONObject().put("ticket_cost", 0).put(key, -1)
            assertFalse(accepts(report(row).put("blueTokensDelta", 0)))
            assertTrue(accepts(report(row.put(key, 1))))
        }
        for (phase in listOf("RESERVED", "ARMED", "PRESSED", "ENTERED", "UNCREDITED")) {
            val row = JSONObject().put("ticket_cost", 1).put("ledger_phase", phase.lowercase())
            assertFalse(accepts(report(row)))
            val skip = report(row).put("starts_sent", 0).put("rounds_settled", 0)
                .put("ticket_reconciliations", JSONArray()).put("startLedger", JSONObject().put("state", phase))
            assertFalse(QueueResultProof.matches("daily_events", params(), skip, "skipped"))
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
        restarted.execute(lenovo, "a", settle) { JSONObject().put("ledger_phase", "settled") }
        restarted.verifiedSettlement(lenovo, "a", settle)
        restarted.execute(lenovo, "b", params()) { JSONObject() }
    }
}
