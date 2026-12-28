package com.ma9.host.overlay

import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import com.ma9.host.runtime.QueueHotSync
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class TaskListWorkflowTest {
    @Test
    fun dragPhysicsSwapsAcrossMidpointsAndMoveItemPreservesAllItems() {
        val centers = floatArrayOf(25f, 80f, 135f, 190f)
        assertEquals(0, TaskOrderPhysics.targetIndexForTranslation(0, 10f, centers))
        assertEquals(1, TaskOrderPhysics.targetIndexForTranslation(0, 60f, centers))
        assertEquals(2, TaskOrderPhysics.targetIndexForTranslation(0, 120f, centers))
        assertEquals(3, TaskOrderPhysics.targetIndexForTranslation(0, 300f, centers))
        assertEquals(1, TaskOrderPhysics.targetIndexForTranslation(3, -120f, centers))
        assertEquals(0, TaskOrderPhysics.targetIndexForTranslation(3, -300f, centers))

        assertEquals(listOf("b", "c", "a", "d"), TaskOrderPhysics.moveItem(listOf("a", "b", "c", "d"), 0, 2))
        assertEquals(listOf("c", "a", "b", "d"), TaskOrderPhysics.moveItem(listOf("a", "b", "c", "d"), 2, 0))
    }

    @Test
    fun customOrderAndHidingControlBuildCheckedQueueAndSyncCleanly() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        store.applyPreset("clear")
        store.setTaskChecked("free_rewards", true)
        store.setTaskChecked("daily_loot", true)
        store.setTaskChecked("daily_events", true)

        // Reorder: daily_events -> daily_loot -> free_rewards
        store.setBusinessTaskOrder(listOf("daily_events", "daily_loot", "free_rewards"))
        assertEquals(
            listOf("daily_events", "daily_loot", "free_rewards"),
            store.buildCheckedQueue().map { it.taskId },
        )

        // Hide daily_loot: automatically unchecks and excludes from queue
        store.setTaskHidden("daily_loot", true)
        assertFalse(store.isTaskChecked("daily_loot"))
        assertTrue(store.isTaskHidden("daily_loot"))
        assertEquals(
            listOf("daily_events", "free_rewards"),
            store.buildCheckedQueue().map { it.taskId },
        )

        // Unhide restores to visible list (still unchecked until user opts in)
        store.setTaskHidden("daily_loot", false)
        assertFalse(store.isTaskHidden("daily_loot"))
        assertTrue("daily_loot" in store.visibleOrderedBusinessTaskIds())

        // Reset restores canonical order
        store.resetBusinessTaskOrder()
        assertEquals(store.defaultBusinessTaskOrder(), store.orderedBusinessTaskIds())
    }

    @Test
    fun inlineCustomTitleClampsTo20CharsBlankRestoresDefaultAndDecouplesFromHotSync() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        val defaultTitle = store.defaultTitleFor("daily_loot")
        assertEquals(defaultTitle, store.displayTitleFor("daily_loot"))

        store.setCustomTitle("daily_loot", "  每日刷金币（0票主力）超长尾巴一二三四五六七八九十  ")
        assertEquals(OverlayConfigStore.MAX_CUSTOM_TITLE_LEN, store.displayTitleFor("daily_loot").length)
        assertTrue(store.displayTitleFor("daily_loot").startsWith("每日刷金币"))

        // QueueHotSync key stays tied to taskId, so renaming never stops an active run!
        store.setTaskChecked("daily_loot", true)
        val beforeRename = store.buildCheckedQueue()
        val hot = QueueHotSync(beforeRename, hotSyncEnabled = true)
        hot.takeNext()
        store.setCustomTitle("daily_loot", "只刷战利品")
        val afterRename = store.buildCheckedQueue()
        val syncRes = hot.syncFromCheckedQueue(afterRename)
        assertFalse(syncRes.stopCurrent)
        assertFalse(syncRes.changed)

        // Blank restores default title
        store.setCustomTitle("daily_loot", "   ")
        assertEquals("", store.customTitleFor("daily_loot"))
        assertEquals(defaultTitle, store.displayTitleFor("daily_loot"))
    }
}
