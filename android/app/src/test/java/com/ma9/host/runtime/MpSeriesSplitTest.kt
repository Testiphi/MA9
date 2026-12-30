package com.ma9.host.runtime

import com.ma9.host.overlay.OverlayConfigCodec
import com.ma9.host.overlay.OverlayPrefs
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MpSeriesSplitTest {
    @Test
    fun threeMultiplayerSeriesAreIndependentSlotsEmittingNativeMultiplayerProtocol() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        assertEquals(
            listOf("free_rewards", "daily_loot", "daily_hunt", "daily_condition", "daily_cups", "daily_credits", "season_events", "mp_classic", "mp_trial", "mp_weekend", "gauntlet"),
            store.defaultBusinessTaskOrder(),
        )
        store.applyPreset("clear")
        store.setTaskChecked("mp_classic", true)
        store.setTaskChecked("mp_trial", true)
        store.setTaskChecked("mp_weekend", true)

        store.setMpMode("mp_classic", "race")
        store.setMpRoundsMode("mp_classic", "custom")
        store.setMpCustomRounds("mp_classic", 25)
        store.mpClassicStopRule = "target_league"
        store.mpClassicTargetLeague = "宗师"
        store.mpAllowLowerLeagueFallback = false

        store.setMpMode("mp_trial", "race")
        store.setMpRoundsMode("mp_trial", "5")
        store.mpTrialStopAtMilestone = false
        store.mpTrialAllowWeakFallback = true

        store.setMpMode("mp_weekend", "race")
        store.setMpRoundsMode("mp_weekend", "-1")
        store.mpWeekendCarSlotSpec = "1-5, 8"

        // Reorder trial before classic and verify buildCheckedQueue follows order!
        store.setBusinessTaskOrder(listOf("mp_trial", "mp_classic", "mp_weekend"))
        val queue = store.buildCheckedQueue()
        assertEquals(listOf("multiplayer", "multiplayer", "multiplayer"), queue.map { it.taskId })
        assertEquals(listOf("trial", "classic", "weekend"), queue.map { it.params.getString("event") })

        val trialP = queue[0].params
        assertEquals(5, trialP.getInt("rounds"))
        assertTrue(trialP.getBoolean("continue_after_milestone"))
        assertTrue(trialP.getBoolean("allow_weak_fallback"))

        val classicP = queue[1].params
        assertEquals(-1, classicP.getInt("rounds"))
        assertEquals(25, classicP.getInt("custom_rounds"))
        assertEquals("target_league", classicP.getString("stop_rule"))
        assertEquals("宗师", classicP.getString("stop_target_league"))
        assertFalse(classicP.getBoolean("allow_lower_league_fallback"))

        val weekendP = queue[2].params
        assertEquals(-1, weekendP.getInt("rounds"))
        assertEquals("1-5,8", weekendP.getString("car_slot_spec"))
        assertEquals(6, weekendP.getJSONArray("car_order").length())
    }

    @Test
    fun legacyMultiplayerSharedPrefsAndJsonMigrateCleanly() {
        val legacyPrefs = InMemorySharedPreferences(
            mapOf(
                "queue_multiplayer" to true,
                "mp_event" to "trial",
                "mp_event_mode" to "race",
                "mp_event_rounds" to 5,
            ),
        )
        val migrated = OverlayConfigStore(legacyPrefs)
        assertFalse(migrated.isTaskChecked("mp_classic"))
        assertTrue(migrated.isTaskChecked("mp_trial"))
        assertFalse(migrated.isTaskChecked("mp_weekend"))
        assertEquals("race", migrated.mpMode("mp_trial"))
        assertEquals("5", migrated.mpRoundsMode("mp_trial"))

        // Codec import of legacy single-slot "multiplayer" JSON
        val targetPrefs = InMemorySharedPreferences()
        val target = OverlayConfigStore(targetPrefs)
        val legacyJson = JSONObject()
            .put("schema", "ma9_overlay_v1")
            .put("queue", JSONObject().put("multiplayer", true))
            .put("multiplayer", JSONObject().put("event", "weekend").put("mode", "race"))
            .toString()
        val res = OverlayConfigCodec.importJson(legacyJson, target, OverlayPrefs(targetPrefs))
        assertTrue(res.ok)
        assertTrue(target.isTaskChecked("mp_weekend"))
        assertEquals("race", target.mpMode("mp_weekend"))
        assertFalse(target.isTaskChecked("mp_classic"))
    }
}
