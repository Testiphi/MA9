package com.ma9.host.runtime

import com.ma9.host.overlay.OverlayConfigCodec
import com.ma9.host.overlay.OverlayPrefs
import com.ma9.host.service.MaintenanceWait
import com.ma9.host.runtime.MaintenanceSchedulePolicy as policy
import com.ma9.host.runtime.OverlayConfigStore.QueuedTask
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import com.ma9.host.runtime.QueueHotSync.Step
import java.time.Instant
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class V0310MaintenanceScheduleAndSliceTest {
    private fun at(clock: String, date: String = "2026-12-31") =
        Instant.parse("${date}T${clock}+08:00").toEpochMilli()

    private val before = at("07:59:59.999")
    private val reset = before + 1
    private val mp = QueuedTask("multiplayer", JSONObject().put("event", "classic").put("mode", "race").put("rounds", -1))
    private val rewards = QueuedTask("free_rewards", JSONObject().put("mode", "run"))
    private val loot = QueuedTask("daily_loot", JSONObject().put("mode", "race").put("rounds", 1))
    private val credits = QueuedTask("daily_events", JSONObject().put("event", "credits").put("mode", "race").put("rounds", 1))
    private fun receipt() = JSONObject().put("race_in_flight", false).put("rounds_settled", 1)
        .put("starts_sent", 1).put("session", "one").put("terminal", "round_limit")
    private fun QueueHotSync.runAt(ms: Long) = (poll(ms, dailyReset = true) as Step.Run).task.taskId

    @Test fun thursdayWindowUsesShanghaiAndNeverInterruptsARace() {
        assertEquals(0L, policy.delayMs(at("15:24:00")))
        assertEquals(0L, policy.delayMs(at("15:24:59.999")))
        assertEquals(160 * 60_000L, policy.delayMs(at("15:25:00")))
        assertEquals(155 * 60_000L, policy.delayMs(at("15:30:00")))
        assertEquals(1L, policy.delayMs(at("18:04:59.999")))
        assertEquals(0L, policy.delayMs(at("18:05:00")))
        assertEquals(0L, policy.delayMs(at("18:06:00")))
        assertEquals(0L, policy.delayMs(at("15:30:00", "2027-01-01")))
        assertEquals(0L, policy.delayMs(at("15:30:00"), enabled = false))
        assertEquals(0L, policy.delayMs(at("15:30:00"), raceInFlight = true))
    }

    @Test fun wakeTimerAndForcedOverrideAreScopedToOneWindow() {
        EmergencyStopBus.resetForNewRun()
        var now = at("15:30:00")
        var pending: Runnable? = null
        val wait = MaintenanceWait(OverlayConfigStore(InMemorySharedPreferences()), { now },
            { timer, delay ->
                assertEquals(155 * 60_000L, delay)
                pending = timer
            }, { assertSame(pending, it); pending = null })
        try {
            assertTrue(wait.await(false) { wait.force() })
            assertTrue(wait.forced)
            assertFalse(wait.await(false) { fail() })
            wait.cancelOverride()
            assertTrue(wait.await(false) {
                assertTrue(wait.sleeping)
                now = at("18:05:00")
                pending!!.run()
            })
            assertFalse(wait.sleeping)
            assertNull(pending)
            assertFalse(wait.await(false) { fail() })
            now = at("15:30:00", "2027-01-07")
            assertFalse(wait.forced)
            assertFalse(wait.await(false) { EmergencyStopBus.triggerStop("user_stop") })
            assertNull(pending)
        } finally {
            EmergencyStopBus.resetForNewRun()
        }
    }

    @Test fun pendingDailiesMoveAheadOfContinuousTasksAtReset() {
        val queue = QueueHotSync(listOf(mp, credits, rewards), true, before)
        queue.runAt(before)
        val batches = RaceBatches(mp, 0, singleRound = true)
        assertEquals(1, batches.next().params.getInt("rounds"))
        assertTrue(batches.more(receipt()))
        assertTrue(queue.dailyDue(reset))
        queue.yieldActive(batches)
        assertEquals(credits.taskId, queue.runAt(reset))
        assertEquals(rewards.taskId, queue.runAt(reset))
        assertEquals(mp.taskId, queue.runAt(reset))
    }

    @Test fun resetReactivatesOnlyCompletedDailiesOnceAndKeepsRunningTask() {
        assertEquals(policy.epochDayAt08Shanghai(at("23:59:59", "2026-12-30")), policy.epochDayAt08Shanghai(before))
        assertEquals(policy.epochDayAt08Shanghai(before) + 1, policy.epochDayAt08Shanghai(reset))
        val tasks = listOf(rewards, loot, credits, mp)
        val queue = QueueHotSync(tasks, true, before)
        tasks.forEach { assertEquals(it.taskId, queue.runAt(before)) }
        assertFalse(queue.dailyDue(before))
        assertTrue(queue.dailyDue(reset))
        val batches = RaceBatches(mp, 1)
        assertTrue(batches.more(receipt()))
        queue.yieldActive(batches)
        tasks.forEach { assertEquals(it.taskId, queue.runAt(reset)) }
        assertNull(queue.poll(reset, dailyReset = true))
    }

    @Test fun repeatedLootOnlyReplaysFirstWin() {
        val unlimited = loot.copy(params = JSONObject(loot.params.toString()).put("rounds", -1))
        val queue = QueueHotSync(listOf(unlimited, mp), true, before)
        queue.runAt(before)
        queue.runAt(before)
        val next = queue.poll(reset, dailyReset = true) as Step.Run
        assertEquals(1, next.task.params.getInt("rounds"))
        assertEquals(-1, unlimited.params.getInt("rounds"))
    }

    @Test fun networkFailureMayParkOnlyWithZeroStartProof() {
        val report = receipt().put("starts_sent", 0).put("rounds_settled", 0)
        val result = JSONObject().put("task_id", mp.taskId).put("ok", false).put("status", "safety_stopped")
            .put("stop_reason", "network").put("report", report)
        assertTrue(policy.connectionFailed(mp.taskId, result))
        for ((flag, bad) in mapOf("race_in_flight" to true, "starts_sent" to 1, "suspected_start" to true,
                "ticket_refill" to JSONObject(), "conflict_detections" to 1, "cause" to "spending")) {
            val altered = JSONObject(result.toString())
            altered.getJSONObject("report").put(flag, bad)
            assertFalse(policy.connectionFailed(mp.taskId, altered))
        }
    }

    @Test fun disabledResetOrRemovedDailyNeverResurrectsIt() {
        val queue = QueueHotSync(listOf(rewards, mp), true, before)
        queue.runAt(before)
        queue.runAt(before)
        queue.syncFromCheckedQueue(listOf(mp))
        assertNull(queue.poll(reset, dailyReset = true))
        val disabled = QueueHotSync(listOf(rewards), true, before)
        disabled.runAt(before)
        assertNull(disabled.poll(reset, dailyReset = false))
    }

    @Test fun sliceRequiresMultipleTasksAndSafeBoundary() {
        for (minutes in listOf(0, 40, 60, 90, 50)) {
            val elapsed = minutes * 60_000L
            assertFalse(policy.rotate(minutes, 2, elapsed - 1, false))
            assertFalse(policy.rotate(minutes, 2, elapsed, true))
            assertFalse(policy.rotate(minutes, 1, elapsed, false))
            assertEquals(minutes in listOf(40, 60, 90), policy.rotate(minutes, 2, elapsed, false))
        }
    }

    @Test fun yieldPreservesUnfinishedRoundsAndDoesNotRepeatTheNextDaily() {
        val finite = mp.copy(params = JSONObject(mp.params.toString()).put("rounds", 5))
        val queue = QueueHotSync(listOf(finite, rewards), true, before)
        queue.runAt(before)
        val batches = RaceBatches(finite, 1)
        assertTrue(batches.more(receipt()))
        queue.yieldActive(batches)
        assertEquals("free_rewards", queue.runAt(before))
        val resumed = queue.poll(before) as Step.Run
        assertEquals(4, resumed.task.params.getInt("custom_rounds"))
        assertEquals(batches.deadline, resumed.priorDeadline)
        assertNull(queue.poll(before))
    }

    @Test fun sinkOnlyWhileAllMainTasksCoolAndDoesNotConsumeTheirSlots() {
        val queue = QueueHotSync(listOf(mp, rewards), true, reset)
        val ready = reset / 1000 + 180
        queue.runAt(reset)
        val batches = RaceBatches(mp, 1)
        assertFalse(batches.more(receipt().put("fuel_exhausted", true).put("next_fuel_ready_at", ready)))
        assertTrue(queue.deferFuel(batches, reset))
        assertFalse(queue.sinkStillIdle(ready, reset))
        queue.runAt(reset)
        assertTrue(queue.poll(reset) is Step.Wait)
        assertTrue(queue.sinkStillIdle(ready, reset))
        assertNull(policy.creditSink(false, reset / 1000, ready, loot.params))
        assertNull(policy.creditSink(true, reset / 1000 + 1, ready, loot.params))
        val sink = policy.creditSink(true, reset / 1000, ready, loot.params)!!
        assertEquals("daily_loot", sink.taskId)
        assertTrue(sink.params.getBoolean("credit_sink_mode"))
        assertEquals(ready, sink.params.getLong("preempt_at_epoch"))
        assertFalse(loot.params.has("credit_sink_mode"))
        assertFalse(queue.sinkStillIdle(ready, ready * 1000))
        assertEquals(mp.taskId, queue.runAt(ready * 1000))
        assertEquals(2, queue.totalCount())
    }

    @Test fun preferencesAndClipboardRoundTripAndExplicitHuntWins() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        assertTrue(store.maintenanceGuardEnabled && store.dailyResetRerunEnabled && store.huntAllOpen)
        assertFalse(store.idleLootCreditSinkEnabled)
        assertEquals(0, store.taskSliceMinutes)
        store.selectRaceEvent("daily_hunt", "hunt")
        assertTrue(store.buildParamsFor("daily_hunt").getBoolean("hunt_all_open"))
        store.option("daily_hunt", "hunt_target", "  F5  ")
        val target = store.buildParamsFor("daily_hunt")
        assertEquals("F5", target.getString("hunt_car"))
        assertFalse(target.getBoolean("hunt_all_open"))
        store.maintenanceGuardEnabled = false
        store.dailyResetRerunEnabled = false
        store.huntAllOpen = false
        store.idleLootCreditSinkEnabled = true
        store.taskSliceMinutes = 60
        val json = OverlayConfigCodec.exportJson(store, OverlayPrefs(prefs))
        val host = JSONObject(json).getJSONObject("overlay")
        for (key in listOf("maintenance_guard_enabled", "daily_reset_rerun_enabled", "hunt_all_open",
                "idle_loot_credit_sink", "task_slice_minutes")) assertEquals(host.get(key), prefs.all[key])
        val fresh = InMemorySharedPreferences()
        assertTrue(OverlayConfigCodec.importJson(json, OverlayConfigStore(fresh), OverlayPrefs(fresh)).ok)
        for (read in listOf(OverlayConfigStore(prefs), OverlayConfigStore(fresh))) {
            assertFalse(read.maintenanceGuardEnabled || read.dailyResetRerunEnabled || read.huntAllOpen)
            assertTrue(read.idleLootCreditSinkEnabled)
            assertEquals(60, read.taskSliceMinutes)
        }
    }
}
