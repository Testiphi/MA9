package com.ma9.host.runtime

import android.content.SharedPreferences
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OverlayConfigStorePolicyTest {

    private class InMemorySharedPreferences(
        initial: Map<String, Any?> = emptyMap(),
    ) : SharedPreferences {
        private val data = initial.toMutableMap()

        override fun getAll(): MutableMap<String, *> = data.toMutableMap()
        override fun getString(key: String?, defValue: String?): String? =
            (data[key] as? String) ?: defValue
        @Suppress("UNCHECKED_CAST")
        override fun getStringSet(key: String?, defValues: MutableSet<String>?): MutableSet<String>? =
            (data[key] as? Set<String>)?.toMutableSet() ?: defValues
        override fun getInt(key: String?, defValue: Int): Int =
            (data[key] as? Int) ?: defValue
        override fun getLong(key: String?, defValue: Long): Long =
            (data[key] as? Long) ?: defValue
        override fun getFloat(key: String?, defValue: Float): Float =
            (data[key] as? Float) ?: defValue
        override fun getBoolean(key: String?, defValue: Boolean): Boolean =
            (data[key] as? Boolean) ?: defValue
        override fun contains(key: String?): Boolean = data.containsKey(key)
        override fun registerOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) = Unit
        override fun unregisterOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) = Unit

        override fun edit(): SharedPreferences.Editor = object : SharedPreferences.Editor {
            private val pending = mutableMapOf<String, Any?>()
            private val removals = mutableSetOf<String>()
            private var clearAll = false

            override fun putString(key: String?, value: String?) = apply { if (key != null) pending[key] = value }
            override fun putStringSet(key: String?, values: MutableSet<String>?) = apply { if (key != null) pending[key] = values?.toSet() }
            override fun putInt(key: String?, value: Int) = apply { if (key != null) pending[key] = value }
            override fun putLong(key: String?, value: Long) = apply { if (key != null) pending[key] = value }
            override fun putFloat(key: String?, value: Float) = apply { if (key != null) pending[key] = value }
            override fun putBoolean(key: String?, value: Boolean) = apply { if (key != null) pending[key] = value }
            override fun remove(key: String?) = apply { if (key != null) removals.add(key) }
            override fun clear() = apply { clearAll = true }
            override fun commit(): Boolean {
                apply()
                return true
            }
            override fun apply() {
                if (clearAll) data.clear()
                for (k in removals) data.remove(k)
                for ((k, v) in pending) {
                    if (v == null) data.remove(k) else data[k] = v
                }
            }
        }
    }

    @Test
    fun treasureHuntIsCompletelyRemovedFromSlotsBusinessQueueAndPresets() {
        val slotIds = OverlayConfigStore.ALL_TASK_SLOTS.map { it.taskId }
        assertFalse("treasure_hunt must not appear in ALL_TASK_SLOTS", "treasure_hunt" in slotIds)
        assertFalse("treasure_hunt must not appear in BUSINESS_TASK_IDS", "treasure_hunt" in OverlayConfigStore.BUSINESS_TASK_IDS)
        assertTrue(OverlayConfigStore.isTaskRetired("treasure_hunt"))
        assertFalse(OverlayConfigStore.isTaskRetired("free_rewards"))

        val harvest = OverlayConfigStore.presetCheckedTaskIds("harvest")
        assertTrue("free_rewards" in harvest)
        assertFalse("treasure_hunt" in harvest)

        val allUnlocked = OverlayConfigStore.presetCheckedTaskIds("all_unlocked")
        assertTrue("free_rewards" in allUnlocked)
        assertTrue("daily_loot" in allUnlocked)
        assertFalse("treasure_hunt" in allUnlocked)
    }

    @Test
    fun legacySharedPreferencesCannotReEnableTreasureHuntOrDailyGoalsByDefault() {
        val prefs = InMemorySharedPreferences(
            mapOf(
                "queue_treasure_hunt_enabled" to true,
                "overlay_selected_task" to "treasure_hunt",
            ),
        )
        val store = OverlayConfigStore(prefs)

        // Legacy flag in SharedPreferences MUST still yield false!
        assertFalse(store.isTaskChecked("treasure_hunt"))
        assertEquals("free_rewards", store.selectedTaskId)

        // Attempting to check treasure_hunt or apply presets must keep it false
        store.setTaskChecked("treasure_hunt", true)
        assertFalse(store.isTaskChecked("treasure_hunt"))

        store.applyPreset("harvest")
        assertTrue(store.isTaskChecked("free_rewards"))
        assertFalse(store.isTaskChecked("treasure_hunt"))
        assertFalse(store.isTaskChecked("daily_loot"))

        store.applyPreset("all_unlocked")
        assertTrue(store.isTaskChecked("free_rewards"))
        assertTrue(store.isTaskChecked("daily_loot"))
        assertFalse(store.isTaskChecked("treasure_hunt"))

        // Fresh default: shop=true, daily=false
        assertTrue(store.freeIncludeShop)
        assertFalse(store.freeIncludeDaily)
        assertEquals("领取 · 商店", store.badgeSummaryFor("free_rewards"))

        // Blank fallback summary also defaults strictly to 商店
        store.freeIncludeShop = false
        store.freeIncludeDaily = false
        assertEquals("领取 · 商店", store.badgeSummaryFor("free_rewards"))
    }

    @Test
    fun racePresetsQueueDailyThenAllMultiplayerSeriesInOrder() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.applyPreset("daily")
        val daily = store.buildCheckedQueue()
        assertEquals(listOf("free_rewards", "daily_loot", "daily_events"), daily.map { it.taskId })
        assertEquals("hunt", daily.last().params.getString("event"))
        assertEquals(-1, daily.last().params.getInt("rounds"))
        store.applyPreset("daily_multiplayer")
        val full = store.buildCheckedQueue().drop(daily.size)
        assertEquals(listOf("classic", "trial", "weekend"), full.map { it.params.getString("event") })
        assertTrue(full.all { it.taskId == "multiplayer" && it.params.getInt("rounds") == -1 })
        assertFalse(full.any { it.params.optBoolean("continue_after_milestone") })
        store.selectRaceEvent("multiplayer", "trial")
        assertEquals("preview", store.buildCheckedQueue().last().params.getString("mode"))
        assertEquals("trial", store.buildCheckedQueue().last().params.getString("event"))
    }

    @Test
    fun freeRewardsDefaultsToShopOnlyAndFallsBackToShopOnlyWhenBlank() {
        assertFalse(OverlayConfigStore.DEFAULT_FREE_INCLUDE_DAILY)

        assertEquals(
            listOf("shop"),
            OverlayConfigStore.resolveFreeRewardTargets(
                includeShop = true,
                includeDaily = OverlayConfigStore.DEFAULT_FREE_INCLUDE_DAILY,
                includeClub = false,
                includePass = false,
            ),
        )

        assertEquals(
            listOf("shop"),
            OverlayConfigStore.resolveFreeRewardTargets(
                includeShop = false,
                includeDaily = false,
                includeClub = false,
                includePass = false,
            ),
        )

        assertEquals(
            listOf("shop", "daily_goals", "club", "pass"),
            OverlayConfigStore.resolveFreeRewardTargets(
                includeShop = true,
                includeDaily = true,
                includeClub = true,
                includePass = true,
            ),
        )
    }
}
