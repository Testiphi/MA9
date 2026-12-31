package com.ma9.host.runtime

import com.ma9.host.overlay.FuelCooldown
import com.ma9.host.runtime.OverlayConfigStore.QueuedTask
import com.ma9.host.runtime.QueueHotSync.Step
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class V036MultiPassFuelQueueTest {
    private val now = 1_800_000_000_000L
    private var sequence = 0

    private fun task(id: String = "daily_events", rounds: Int = 5, limit: Int? = null): QueuedTask {
        val params = JSONObject().put("mode", "race").put("rounds", rounds)
        if (id == "gauntlet") params.put("event", "ranked").put("run_limit", rounds.toString())
        if (id == "daily_events") params.put("event", "hunt")
        if (limit != null) params.put("ticket_refill", JSONObject().put("event", "hunt")
            .put("mode", if (limit == 0) "free" else "blue").put("limit", limit))
        return QueuedTask(id, params)
    }

    private fun receipt(n: Int, seconds: Long? = null, dry: Boolean = true) =
        JSONObject().put("session", "s${++sequence}").put("race_in_flight", false)
            .put("starts_sent", n).put("rounds_settled", n).put("completed_runs", n)
            .put("fuel_exhausted", dry).put("next_fuel_ready_at", seconds).put("terminal", "round_limit")

    private fun QueueHotSync.runAt(at: Long = now) = (poll(at) as Step.Run).task

    private fun QueueHotSync.finish(item: QueuedTask, report: JSONObject, at: Long = now): Boolean {
        val batches = RaceBatches(item, 0)
        assertFalse(batches.more(report))
        return deferFuel(batches, at)
    }

    @Test fun dueTasksReturnAfterLaterWorkInQueueOrder() {
        val first = task()
        val second = task("daily_loot")
        val last = task("multiplayer")
        val q = QueueHotSync(listOf(first, second, last), true)
        assertTrue(q.finish(q.runAt(), receipt(2, now / 1000 + 200)))
        assertTrue(q.finish(q.runAt(), receipt(2, now / 1000 + 120)))
        assertEquals(last.taskId, q.runAt().taskId)
        assertEquals(3, q.totalCount())
        val hunt = q.runAt(now + 201000)
        assertEquals(first.taskId, hunt.taskId)
        assertEquals(-1, hunt.params.getInt("rounds"))
        assertEquals(3, hunt.params.getInt("custom_rounds"))
        assertFalse(q.finish(hunt, receipt(3)))
        val loot = q.runAt(now + 201000)
        assertEquals(3, loot.params.getInt("rounds"))
        assertFalse(loot.params.has("custom_rounds"))
        assertFalse(q.finish(loot, receipt(3, dry = false)))
        assertNull(q.poll(now + 201000))
    }

    @Test fun onlyDueWorkWakesAndHotInsertOrRemovalInterruptsWait() {
        val hunt = task()
        val loot = task("daily_loot")
        val q = QueueHotSync(listOf(hunt, loot), true)
        q.finish(q.runAt(), receipt(0))
        q.finish(q.runAt(), receipt(0, now / 1000 + 90))
        assertEquals(2, (q.poll(now) as Step.Wait).count)
        assertEquals("daily_loot", q.runAt(now + 90000).taskId)
        assertEquals(1, (q.poll(now + 90000) as Step.Wait).count)
        val fresh = task("multiplayer")
        assertFalse(q.syncFromCheckedQueue(listOf(hunt, loot, fresh)).stopCurrent)
        assertEquals(fresh.taskId, q.runAt(now + 90000).taskId)
        assertTrue(q.poll(now + 90000) is Step.Wait)
        assertFalse(q.syncFromCheckedQueue(emptyList()).stopCurrent)
        assertNull(q.poll(now + 90000))
    }

    @Test fun lootAndRankedSubtractAllSettledRounds() {
        val loot = RaceBatches(task("daily_loot", 25), 0)
        assertEquals(25, loot.next().params.getInt("rounds"))
        assertFalse(loot.more(receipt(22)))
        assertEquals(22, loot.completed)
        assertEquals(3, loot.retry(0, now)!!.item.params.getInt("rounds"))
        val paced = RaceBatches(task("daily_loot", 25), 1)
        repeat(22) { assertTrue(paced.more(receipt(1, dry = false))) }
        assertFalse(paced.more(receipt(0)))
        assertEquals(3, paced.retry(0, now)!!.item.params.getInt("rounds"))
        val ranked = RaceBatches(task("gauntlet"), 0)
        ranked.more(receipt(2).put("completed_challenges", 2))
        val params = ranked.retry(0, now)!!.item.params
        assertEquals(3, params.getInt("rounds"))
        assertEquals("3", params.getString("run_limit"))
    }

    private fun verified(batch: RaceBatches, n: Int, paid: Int, dry: Boolean): Boolean {
        val (task, params) = batch.next()
        val record = JSONObject(params.getJSONObject("ticket_refill").toString()).put("paid_used", paid)
            .put("free_used", 0).put("blue_spent", paid * 50).put("pending", false)
        val report = receipt(n, dry = dry).put("event", "hunt").put("mode", "race").put("ticket_refill", record)
        assertTrue(TicketRefillPolicy.resultMatches(task, params, report))
        assertTrue(QueueResultProof.matches(task, params, report, if (n == 0) "skipped" else "completed"))
        return batch.more(report)
    }

    @Test fun paidGrantSurvivesRenameAndDeductsEvenOnZeroRoundLastBatch() {
        val original = task(limit = 3)
        val grants = TicketRefillPolicy.requests(listOf(original), true) { _, _ -> 3 }
        assertFalse(QueueRunPolicy.canReuseRequests(grants, null))
        val q = QueueHotSync(listOf(original), true)
        val batch = RaceBatches(q.runAt(), 15)
        assertTrue(verified(batch, 1, 1, false))
        assertTrue(verified(batch, 1, 0, false))
        assertFalse(verified(batch, 0, 1, true))
        assertTrue(q.deferFuel(batch, now))
        assertEquals(0, q.syncFromCheckedQueue(listOf(original.copy(displayName = "寻车"))).skippedPaid)
        val next = q.runAt(now + 300000)
        assertEquals("寻车", next.displayName)
        assertEquals(3, next.params.getInt("custom_rounds"))
        assertEquals(1, TicketRefillPolicy.request(next.taskId, next.params)!!.limit)
        val second = RaceBatches(next, 0)
        assertFalse(verified(second, 2, 1, true))
        assertTrue(q.deferFuel(second, now + 300000))
        assertFalse(q.syncFromCheckedQueue(listOf(original)).changed)
        val free = q.runAt(now + 600000)
        assertEquals("free", free.params.getJSONObject("ticket_refill").getString("mode"))
        assertEquals(0, TicketRefillPolicy.request(free.taskId, free.params)!!.limit)
        assertEquals(1, free.params.getInt("rounds"))
        assertFalse(free.params.has("custom_rounds"))
        assertEquals(3, TicketRefillPolicy.request(original.taskId, original.params)!!.limit)
    }

    @Test fun unlimitedGrantAndRoundsNeverBecomeFiniteOrTransferToAnEdit() {
        val original = task(rounds = -1, limit = -1)
        val q = QueueHotSync(listOf(original), true)
        repeat(2) { turn ->
            val item = q.runAt(now + turn * 300000L)
            assertEquals(-1, item.params.getInt("rounds"))
            assertFalse(item.params.has("custom_rounds"))
            assertEquals(-1, TicketRefillPolicy.request(item.taskId, item.params)!!.limit)
            val batch = RaceBatches(item, 0)
            assertFalse(verified(batch, 7, 4, true))
            assertTrue(q.deferFuel(batch, now + turn * 300000L))
        }
        assertEquals(1, q.syncFromCheckedQueue(listOf(task(limit = -1))).skippedPaid)
        assertNull(q.poll(now + 900000))
    }

    @Test fun timedPassRetainsItsOriginalDeadlineAndExpiresWhileParked() {
        val task = task("daily_loot").apply { params.put("budget_minutes", 10) }
        val q = QueueHotSync(listOf(task), false)
        var elapsed = 1000L
        val batch = RaceBatches(q.runAt(), 0) { elapsed }
        assertTrue(batch.more(receipt(1, dry = false)))
        assertFalse(batch.more(receipt(0)))
        assertTrue(q.deferFuel(batch, now))
        elapsed += 300000
        val run = q.poll(now + 300000, elapsed) as Step.Run
        val retry = RaceBatches(run.task, 0, run.priorDeadline) { elapsed }
        assertEquals(601000L, retry.deadline)
        assertFalse(retry.more(receipt(0)))
        assertTrue(q.deferFuel(retry, now + 300000))
        assertTrue(q.poll(now + 599999, 600999) is Step.Wait)
        assertNull(q.poll(now + 600000, 601000))
        assertEquals(1, q.completedCount())
    }

    @Test fun promotedPaidSlotRetainsReducedLimitWhileAnotherSlotRuns() {
        val loot = task("daily_loot")
        val paid = task(limit = 3)
        val q = QueueHotSync(listOf(loot, paid), true)
        q.finish(q.runAt(), receipt(0))
        val first = RaceBatches(q.runAt(), 0)
        assertFalse(verified(first, 2, 2, true))
        assertTrue(q.deferFuel(first, now))
        assertEquals(loot.taskId, q.runAt(now + 300000).taskId)
        assertEquals(0, q.syncFromCheckedQueue(listOf(paid, loot)).skippedPaid)
        val next = q.runAt(now + 300000)
        assertEquals(3, next.params.getInt("custom_rounds"))
        assertEquals(1, TicketRefillPolicy.request(next.taskId, next.params)!!.limit)
    }

    @Test fun customTargetsCanReturnToFiveForAllEventModes() {
        for (id in listOf("daily_events", "season_events", "multiplayer")) {
            val original = task(id, -1).apply { params.put("custom_rounds", 7) }
            val batch = RaceBatches(original, 0)
            assertFalse(batch.more(receipt(2)))
            val params = batch.retry(0, now)!!.item.params
            assertEquals(5, params.getInt("rounds"))
            assertFalse(params.has("custom_rounds"))
        }
    }

    @Test fun emptyBackoffResetsOnProgressAndEtaIsCapped() {
        val q = QueueHotSync(listOf(task()), false)
        var at = now
        for ((i, minutes) in listOf(5, 10, 20, 30, 30, 5, 5, 120).withIndex()) {
            val report = receipt(if (i == 5) 1 else 0, if (i == 7) Long.MAX_VALUE else at / 1000 + 60)
            assertTrue(q.finish(q.runAt(at), report, at))
            val wait = q.poll(at) as Step.Wait
            at += minutes * 60000L
            assertEquals(at, wait.readyAtMs)
        }
    }

    @Test fun nonFuelSkipsAndCompletedTargetsExitEvenWithUnfinishedRounds() {
        for (report in listOf(receipt(0, dry = false), receipt(2).apply { remove("fuel_exhausted") }, receipt(5))) {
            val q = QueueHotSync(listOf(task()), true)
            assertFalse(q.finish(q.runAt(), report))
            assertNull(q.poll(now))
        }
    }

    @Test fun creditsSkipNeedsZeroStartsAndMatchingAliases() {
        val p = task(rounds = 1).params.put("event", "credits")
        val r = receipt(0).put("event", "credits").put("mode", "race").put("ticket_reconciliations", JSONArray())
        fun matches() = QueueResultProof.matches("daily_events", p, r, "skipped")
        assertTrue(matches())
        r.remove("rounds_settled")
        assertTrue(matches())
        r.put("rounds_settled", 1)
        assertFalse(matches())
        r.put("rounds_settled", 0).put("starts_sent", 1)
        assertFalse(matches())
        r.put("starts_sent", 0).put("race_in_flight", true)
        assertFalse(matches())
    }

    @Test fun cooldownHasSeparateCompactAndFullLabelsUntilWakeOrRemoval() {
        val display = FuelCooldown.at("寻车条件", 2, 274001)!!
        assertEquals("等回油 04:35", display.hud)
        assertEquals("等待自然回油后自动续刷：寻车条件（04:35 后唤醒，待续刷 2 项）", display.detail)
        assertNull(FuelCooldown.at("寻车条件", 2, 0))
        assertNull(FuelCooldown.at("寻车条件", 0, 274001))
    }
}
