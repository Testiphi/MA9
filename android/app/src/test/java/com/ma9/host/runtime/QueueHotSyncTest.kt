package com.ma9.host.runtime

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class QueueHotSyncTest {
    @Test fun appearanceChangesKeepApprovedRefillAndDoNotChangePendingQueue() {
        val active = task("free_rewards")
        val paid = task("daily_events", "event" to "hunt", "overlay_panel_alpha" to .9,
            "ticket_refill" to JSONObject().put("mode", "blue").put("limit", 2))
        val loot = task("daily_loot", "rounds" to 1)
        val hot = QueueHotSync(listOf(active, paid, loot), true)
        hot.takeNext()
        val edited = paid.snapshot().apply {
            params.put("overlay_panel_alpha", .6).put("info_mode", 2)
            params.put("ticket_refill", JSONObject().put("limit", 2).put("mode", "blue"))
        }
        val result = hot.syncFromCheckedQueue(listOf(active, edited,
            loot.snapshot().apply { params.put("overlay_enabled", false) }))
        assertFalse(result.changed)
        assertEquals(0, result.skippedPaid)
        assertEquals(2, result.remainingCount)
        val next = hot.takeNext()!!.second
        assertEquals(paid.taskInstanceId, next.taskInstanceId)
        assertEquals(2, next.params.getJSONObject("ticket_refill").getInt("limit"))
        assertFalse(next.params.has("info_mode"))
    }

    @Test fun appearanceChangesCannotMaskChangesToPaidTaskExecution() {
        val active = task("free_rewards")
        val paid = task("daily_events", "event" to "hunt", "rounds" to 1,
            "car_order" to JSONArray("[1,2]"),
            "ticket_refill" to JSONObject().put("mode", "blue").put("limit", 1))
        for (edit in listOf("rounds" to 5, "car_order" to JSONArray("[2,1]"), "event" to "condition")) {
            val hot = QueueHotSync(listOf(active, paid), true)
            hot.takeNext()
            val changed = paid.snapshot().apply { params.put("panel_alpha", .7).put(edit.first, edit.second) }
            assertEquals(1, hot.syncFromCheckedQueue(listOf(active, changed)).skippedPaid)
            assertNull(hot.takeNext())
        }
    }

    @Test fun renameKeepsAnApprovedPendingItemButCannotIncreaseItsSpend() {
        val a = task("free_rewards")
        fun paid(limit: Int) = task("daily_events", "ticket_refill" to
            JSONObject().put("mode", "blue").put("limit", limit))
        val hot = QueueHotSync(listOf(a, paid(1)), true)
        hot.takeNext()
        val title = hot.syncFromCheckedQueue(listOf(a, paid(1).copy(displayName = "预留")))
        assertTrue(title.titlesChanged)
        assertFalse(title.changed)
        assertEquals("预留", hot.snapshotForReplay().last().displayName)
        assertEquals(1, hot.syncFromCheckedQueue(listOf(a, paid(2))).skippedPaid)
        assertNull(hot.takeNext())
    }

    @Test fun panelRenameReorderAndCheckChangesKeepTheLiveInstanceAndItsParams() {
        val config = OverlayConfigStore(OverlayConfigStorePolicyTest.InMemorySharedPreferences())
        config.setTaskChecked("daily_loot", true)
        config.setTaskChecked("mp_trial", true)
        val original = config.buildBusinessQueue()
        val hot = QueueHotSync(original, true)
        val live = hot.takeNext()!!.second
        val frozen = live.params.toString()
        config.setCustomTitle("free_rewards", "我的领取")
        config.setCustomTitle("mp_trial", "练习")
        config.setBusinessTaskOrder(listOf("mp_trial", "free_rewards", "daily_loot"))
        val changed = config.buildBusinessQueue()
        val restored = OverlayConfigStore.deserializeQueue(OverlayConfigStore.serializeQueue(changed))
        assertEquals(changed.map { it.taskInstanceId }, restored.map { it.taskInstanceId })
        assertEquals("练习", restored.first().displayName)
        val update = hot.syncFromCheckedQueue(restored)
        assertFalse(update.stopCurrent)
        assertTrue(update.changed)
        assertEquals("我的领取", hot.currentDisplayName())
        assertEquals(frozen, live.params.toString())
        assertEquals(live.taskInstanceId, hot.snapshotForReplay().first().taskInstanceId)
        assertEquals(listOf("free_rewards", "multiplayer", "daily_loot"), hot.snapshotForReplay().map { it.taskId })
        config.setTaskChecked("daily_loot", false)
        config.setTaskChecked("mp_classic", true)
        assertFalse(hot.syncFromCheckedQueue(config.buildBusinessQueue()).stopCurrent)
        assertEquals("trial", hot.takeNext()!!.second.params.getString("event"))
        assertEquals("classic", hot.takeNext()!!.second.params.getString("event"))
        assertNull(hot.takeNext())
    }

    @Test fun sameTypeInstancesAndEditedEventNeverReplaceCurrentOrReplayCompletedId() {
        val first = task("daily_events", "event" to "hunt").copy(taskInstanceId = "a")
        val second = first.copy(taskInstanceId = "b")
        val hot = QueueHotSync(listOf(first, second), true)
        val renamed = first.copy(displayName = "寻车", params = JSONObject().put("event", "condition"))
        // An edit can arrive while the projection is being prepared.
        assertFalse(hot.syncFromCheckedQueue(listOf(second, renamed)).stopCurrent)
        val running = hot.takeNext()!!.second
        assertEquals("hunt", running.params.getString("event"))
        assertEquals("寻车", running.displayName)
        val renameOnly = hot.syncFromCheckedQueue(listOf(second, renamed.copy(displayName = "新名字")))
        assertFalse(renameOnly.changed)
        assertTrue(renameOnly.titlesChanged)
        assertEquals("新名字", hot.currentDisplayName())
        assertEquals("b", hot.takeNext()!!.second.taskInstanceId)
        assertEquals(0, hot.syncFromCheckedQueue(listOf(renamed, second)).remainingCount)
        assertNull(hot.takeNext())
    }

    @Test fun legacyQueueRetainsIdentityAcrossRenameAndOptionChanges() {
        val old = OverlayConfigStore.deserializeQueue("""[{"task_id":"daily_events","params":{"event":"hunt"}}]""").single()
        assertEquals(old.taskInstanceId, task("daily_events", "event" to "hunt_rank").taskInstanceId)
        assertFalse(old.taskInstanceId == task("daily_events", "event" to "condition").taskInstanceId)
        assertFalse(old.params.has("task_instance_id"))
    }

    private fun task(id: String, vararg pairs: Pair<String, Any>): OverlayConfigStore.QueuedTask {
        val obj = JSONObject()
        for ((k, v) in pairs) obj.put(k, v)
        return OverlayConfigStore.QueuedTask(id, obj)
    }

    @Test
    fun hotSyncUpdatesOnlySubsequentTasksAndNeverStopsActiveTask() {
        val free = task("free_rewards", "mode" to "claim")
        val loot = task("daily_loot", "mode" to "race", "rounds" to 2)
        val hunt = task("daily_events", "event" to "hunt", "mode" to "race", "rounds" to 1)
        val hot = QueueHotSync(listOf(free, loot), hotSyncEnabled = true)

        val first = hot.takeNext()!!
        assertEquals("free_rewards", first.second.taskId)
        assertEquals(2, hot.totalCount())

        // User edits loot rounds (2 -> 5) and adds daily_events hunt while free_rewards is running.
        val lootUpdated = task("daily_loot", "mode" to "race", "rounds" to 5)
        val res = hot.syncFromCheckedQueue(listOf(free, lootUpdated, hunt))
        assertFalse(res.stopCurrent)
        assertTrue(res.changed)
        assertEquals(2, res.remainingCount)
        assertEquals(3, hot.totalCount())

        // Next item reflects updated rounds=5, followed by newly added hunt.
        val second = hot.takeNext()!!
        assertEquals("daily_loot", second.second.taskId)
        assertEquals(5, second.second.params.getInt("rounds"))

        // Already-completed free_rewards stays checked in UI but is NOT re-queued!
        val res2 = hot.syncFromCheckedQueue(listOf(free, lootUpdated))
        assertFalse(res2.stopCurrent)
        assertTrue(res2.changed)
        assertEquals(0, res2.remainingCount)
        assertNull(hot.takeNext())
    }

    @Test
    fun removingCurrentActiveTaskTriggersStopAndClearsRemainingPending() {
        val loot = task("daily_loot", "mode" to "race", "rounds" to 2)
        val mp = task("multiplayer", "event" to "trial", "mode" to "race", "rounds" to 5)
        val hot = QueueHotSync(listOf(loot, mp), hotSyncEnabled = true)

        assertEquals("daily_loot", hot.takeNext()!!.second.taskId)

        // User unchecks daily_loot while it is running -> stopCurrent=true, pending cleared.
        val res = hot.syncFromCheckedQueue(listOf(mp))
        assertTrue(res.stopCurrent)
        assertTrue(res.changed)
        assertEquals(0, res.remainingCount)
        assertNull(hot.takeNext())
    }

    @Test
    fun hotSyncRefusesUnconfirmedPaidRefillAndRestrictedSingleShotTasks() {
        val loot = task("daily_loot", "mode" to "race", "rounds" to 1)
        val paidHunt = task(
            "daily_events",
            "event" to "hunt",
            "mode" to "race",
            "rounds" to 5,
            "ticket_refill" to JSONObject().put("event", "hunt").put("mode", "blue").put("limit", 3),
        )
        val gauntlet = task("gauntlet", "event" to "ranked", "mode" to "race", "rounds" to 1)
        val freeMp = task("multiplayer", "event" to "classic", "mode" to "race", "rounds" to 1)
        val hot = QueueHotSync(listOf(loot), hotSyncEnabled = true)
        hot.takeNext()

        val res = hot.syncFromCheckedQueue(listOf(loot, paidHunt, gauntlet, freeMp))
        assertFalse(res.stopCurrent)
        assertEquals(2, res.skippedPaid)
        assertEquals(1, res.remainingCount)
        assertEquals("multiplayer", hot.takeNext()!!.second.taskId)
        assertNull(hot.takeNext())
    }

    @Test
    fun disabledHotSyncIgnoresConfigEdits() {
        val loot = task("daily_loot", "mode" to "race", "rounds" to 1)
        val hot = QueueHotSync(listOf(loot), hotSyncEnabled = false)
        hot.takeNext()
        val res = hot.syncFromCheckedQueue(emptyList())
        assertFalse(res.stopCurrent)
        assertFalse(res.changed)
    }

    @Test
    fun splitMultiplayerSeriesHaveIsolatedKeysSoCheckingTrialNeverStopsRunningClassic() {
        val classic = task("multiplayer", "event" to "classic", "mode" to "race", "rounds" to 5)
        val trial = task("multiplayer", "event" to "trial", "mode" to "race", "rounds" to 5)
        val weekend = task("multiplayer", "event" to "weekend", "mode" to "race", "rounds" to 1)
        assertEquals("multiplayer:classic", QueueHotSync.taskKey(classic))
        assertEquals("multiplayer:trial", QueueHotSync.taskKey(trial))
        assertEquals("multiplayer:weekend", QueueHotSync.taskKey(weekend))

        val hot = QueueHotSync(listOf(classic), hotSyncEnabled = true)
        assertEquals("classic", hot.takeNext()!!.second.params.getString("event"))

        // While classic is running, user enables trial & weekend -> classic keeps running, trial & weekend queued!
        val res1 = hot.syncFromCheckedQueue(listOf(classic, trial, weekend))
        assertFalse(res1.stopCurrent)
        assertTrue(res1.changed)
        assertEquals(2, res1.remainingCount)

        // User reorders weekend before trial while classic is still running -> updated in pending only!
        val res2 = hot.syncFromCheckedQueue(listOf(classic, weekend, trial))
        assertFalse(res2.stopCurrent)
        assertTrue(res2.changed)
        assertEquals("weekend", hot.takeNext()!!.second.params.getString("event"))
        assertEquals("trial", hot.takeNext()!!.second.params.getString("event"))
        assertNull(hot.takeNext())
    }
}
