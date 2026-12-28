package com.ma9.host.runtime

import com.ma9.host.overlay.MpLeagueSlotStore
import com.ma9.host.overlay.OverlayConfigCodec
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

class CarSlotRangeParserTest {
    @Test
    fun parsesRangesMixedSeparatorsDedupAndIgnoresInvalidTokens() {
        val simple = CarSlotRangeParser.parse("1-20")
        assertEquals((1..20).toList(), simple.slots)
        assertTrue(simple.ignoredTokens.isEmpty())
        assertFalse(simple.truncated)
        assertEquals("已解析 20 个顺位：1~20", simple.summaryZh)

        val mixed = CarSlotRangeParser.parse("１～５，7、10—12；3-4")
        assertEquals(listOf(1, 2, 3, 4, 5, 7, 10, 11, 12), mixed.slots)
        assertEquals("1-5,7,10-12", CarSlotRangeParser.formatCompactSpec(mixed.slots))
        assertEquals("已解析 9 个顺位：1~5, 7, 10~12", mixed.summaryZh)

        val lenient = CarSlotRangeParser.parse("5-1, 0, 01, foo, 1-3, 7, 10-11")
        assertEquals(listOf(1, 2, 3, 7, 10, 11), lenient.slots)
        assertEquals(listOf("5-1", "0", "01", "foo"), lenient.ignoredTokens)
        assertTrue(lenient.summaryZh.startsWith("已解析 6 个顺位：1~3, 7, 10~11"))

        val empty = CarSlotRangeParser.parse("   ")
        assertTrue(empty.slots.isEmpty())
        assertEquals(CarSlotRangeParser.DEFAULT_EMPTY_HINT, empty.summaryZh)
    }

    @Test
    fun enforcesPerRange200AndTotal500Caps() {
        val perRange = CarSlotRangeParser.parse("1-300")
        assertTrue(perRange.truncated)
        assertEquals(200, perRange.slots.size)
        assertEquals(1, perRange.slots.first())
        assertEquals(200, perRange.slots.last())

        val total = CarSlotRangeParser.parse("1-200, 201-400, 401-600")
        assertTrue(total.truncated)
        assertEquals(500, total.slots.size)
        assertEquals(500, total.slots.last())
    }

    @Test
    fun configStoreAndLeagueSlotStorePersistAndEmitSlotOrderParams() {
        val prefs = OverlayConfigStorePolicyTest.InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)

        // Blank by default -> params do NOT include car_order / car_slot_spec.
        assertFalse(store.buildParamsFor("daily_loot").has("car_order"))
        assertFalse(store.buildParamsFor("daily_events").has("car_order"))

        store.lootCarSlotSpec = "1-5, 7"
        val lootParams = store.buildParamsFor("daily_loot")
        assertEquals("1-5,7", lootParams.getString("car_slot_spec"))
        val arr = lootParams.getJSONArray("car_order")
        assertEquals(listOf(1, 2, 3, 4, 5, 7), (0 until arr.length()).map { arr.getInt(it) })

        store.dailyEventCarSlotSpec = "1-3"
        assertEquals("1-3", store.buildParamsFor("daily_events").getString("car_slot_spec"))

        // MpLeagueSlotStore atomic persistence preserves unrelated keys.
        val dir = Files.createTempDirectory("ma9-slots").toFile()
        try {
            val file = File(dir, "car-slots.json")
            file.writeText("""{"loot": [1, 2]}""", Charsets.UTF_8)
            val leagueStore = MpLeagueSlotStore(file)
            val saved = leagueStore.saveLeagueSpec("青铜", "1-12, 10-14")
            assertEquals((1..14).toList(), saved.slots)
            assertEquals("1-14", leagueStore.readLeagueSpec("青铜"))
            assertTrue(file.readText(Charsets.UTF_8).contains("\"loot\""))

            leagueStore.saveLeagueSpec("青铜", "")
            assertEquals("", leagueStore.readLeagueSpec("青铜"))
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun classicLowerLeagueFallbackDefaultsOnPersistsAndEmitsOnlyForClassic() {
        val prefs = OverlayConfigStorePolicyTest.InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        assertTrue(store.mpAllowLowerLeagueFallback)

        store.selectRaceEvent("multiplayer", "classic")
        assertTrue(store.buildParamsFor("multiplayer").getBoolean("allow_lower_league_fallback"))

        store.mpAllowLowerLeagueFallback = false
        assertFalse(store.buildParamsFor("multiplayer").getBoolean("allow_lower_league_fallback"))

        store.selectRaceEvent("multiplayer", "trial")
        assertFalse(store.buildParamsFor("multiplayer").has("allow_lower_league_fallback"))

        // Daily+MP preset expands all 3 series: only classic carries allow_lower_league_fallback.
        store.mpAllowLowerLeagueFallback = true
        store.applyPreset("daily_multiplayer")
        val mpTasks = store.buildCheckedQueue().filter { it.taskId == "multiplayer" }
        assertEquals(3, mpTasks.size)
        assertTrue(mpTasks.first { it.params.getString("event") == "classic" }.params.getBoolean("allow_lower_league_fallback"))
        assertFalse(mpTasks.first { it.params.getString("event") == "trial" }.params.has("allow_lower_league_fallback"))
        assertFalse(mpTasks.first { it.params.getString("event") == "weekend" }.params.has("allow_lower_league_fallback"))
    }
}
