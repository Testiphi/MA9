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
            listOf("free_rewards", "daily_loot", "daily_hunt", "daily_condition", "daily_cups", "daily_credits",
                "season_special", "mp_upper", "mp_middle", "mp_weekend", "season_rampage", "gauntlet"),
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

    @Test fun weekendAliasesUseTheNativeTitleAndKeepCustomNames() {
        assertEquals("周末对决", OverlayConfigStore.RACE_OPTIONS.getValue("multiplayer").events["weekend"])
        fun restore(name: String) = OverlayConfigStore.deserializeQueue(
            """[{"task_id":"multiplayer","display_name":"$name","params":{"event":"weekend"}}]"""
        ).single().displayName
        for (name in listOf("周末联赛", "多人下", "多人右", "周末对决")) {
            assertEquals("周末对决", restore(name))
        }
        assertEquals("我的周末车队", restore("我的周末车队"))
    }

    @Test fun legacyLowerMigratesOnceAndPresetKeepsOneWeekendSlot() {
        val prefs = InMemorySharedPreferences(mapOf(
            "queue_mp_lower" to true, "queue_mp_weekend" to false,
            "named_preset.1" to """{"name":"旧方案","order":["mp_lower","mp_trial","mp_weekend"],
                "checked":["mp_lower","mp_middle","mp_weekend"]}""",
        ))
        val store = OverlayConfigStore(prefs)
        assertFalse(prefs.contains("queue_mp_lower"))
        assertTrue(store.isTaskChecked("mp_weekend"))
        store.setTaskChecked("mp_weekend", false)
        val restored = OverlayConfigStore(prefs)
        assertFalse(restored.isTaskChecked("mp_weekend"))
        val expected = listOf("mp_weekend", "mp_middle")
        assertEquals(expected, restored.namedPreset(1)!!.order)
        assertEquals(expected.toSet(), restored.namedPreset(1)!!.checked)
        val shadow = restored.shadowQueue(1)
        assertEquals(listOf("multiplayer:weekend", "multiplayer:trial"), shadow.map { it.taskInstanceId })
        assertEquals(listOf("weekend", "trial"), shadow.map { it.params.getString("event") })
        assertFalse(restored.isTaskChecked("mp_weekend"))
        restored.applyNamedPreset(1)
        assertEquals(shadow.map { it.taskInstanceId }, restored.buildBusinessQueue().map { it.taskInstanceId })
        val saved = OverlayConfigStore.deserializeQueue("""[{"task_id":"multiplayer",
            "task_instance_id":"multiplayer:lower","display_name":"多人下","params":{"event":"trial","rounds":5}}]""").single()
        assertEquals("multiplayer:weekend", saved.taskInstanceId)
        assertEquals("weekend", saved.params.getString("event"))
        assertEquals(5, saved.params.getInt("rounds"))
        assertEquals("周末对决", saved.displayName)
        val both = OverlayConfigStore.deserializeQueue("""[
            {"task_id":"multiplayer","task_instance_id":"multiplayer:lower","params":{"event":"trial"}},
            {"task_id":"multiplayer","params":{"event":"weekend","rounds":1}}]""")
        assertEquals(1, both.single().params.getInt("rounds"))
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
