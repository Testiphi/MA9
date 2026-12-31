package com.ma9.host.runtime

import com.ma9.host.overlay.LiveEventsRegistry
import com.ma9.host.overlay.OverlayConfigCodec
import com.ma9.host.overlay.OverlayPrefs
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class V0310UncapLimitsTest {
    private val prefs = InMemorySharedPreferences()
    private val store = OverlayConfigStore(prefs)

    private fun copied(): OverlayConfigStore {
        val target = InMemorySharedPreferences()
        val json = OverlayConfigCodec.exportJson(store, OverlayPrefs(prefs))
        assertTrue(OverlayConfigCodec.importJson(json, OverlayConfigStore(target), OverlayPrefs(target)).ok)
        return OverlayConfigStore(target)
    }

    @Test fun roundTripKeepsLargeCountsAndDurationsIndependent() {
        assertTrue(OverlayConfigStore.validRounds(5000))
        store.dailyLootRounds = 1500
        store.setMpRoundsMode("mp_classic", "custom")
        store.setMpCustomRounds("mp_classic", 2000)
        store.selectRaceEvent("season_events", "special")
        store.selectRaceRounds("season_events", 5000)
        store.specialStage = 99
        store.selectRaceRounds("daily_hunt", 9999)
        store.selectRaceRounds("gauntlet", 4000)
        val ids = listOf("daily_loot", "mp_upper", "season_special", "daily_hunt", "gauntlet")
        for (id in ids) store.setTaskBudgetMinutes(id, 14400)
        for (read in listOf(OverlayConfigStore(prefs), copied())) {
            assertEquals(1500, read.dailyLootRounds)
            assertEquals(2000, read.mpCustomRounds("mp_classic"))
            assertEquals(1500, read.buildParamsFor("daily_loot").getInt("rounds"))
            assertEquals(2000, read.buildParamsFor("mp_upper").getInt("custom_rounds"))
            assertEquals(5000, read.buildParamsFor("season_special").getInt("custom_rounds"))
            assertEquals(99, read.buildParamsFor("season_special").getInt("stage"))
            assertEquals(9999, read.buildParamsFor("daily_hunt").getInt("custom_rounds"))
            assertEquals("4000", read.buildParamsFor("gauntlet").getString("run_limit"))
            for (id in ids) {
                assertEquals(id, 14400, read.taskBudgetMinutes(id))
                assertEquals(id, 14400, read.buildParamsFor(id).getInt("budget_minutes"))
            }
        }
    }

    @Test fun refillPreferencesRoundTripWithoutGrantingClipboardPayment() {
        val id = "season_events"
        store.selectRaceEvent(id, "special")
        store.selectTicketRefill(id, "special", 300)
        store.blueBudget(id, "special", "15049")
        val restored = OverlayConfigStore(prefs)
        assertEquals(300, restored.ticketRefillLimit(id, "special"))
        val queue = listOf(OverlayConfigStore.QueuedTask(id, restored.buildParamsFor(id)))
        val params = OverlayConfigStore.deserializeQueue(OverlayConfigStore.serializeQueue(queue)).single().params
        assertEquals(300, params.getJSONObject("ticket_refill").getInt("limit"))
        val imported = copied()
        assertEquals(300, imported.savedRefillLimit(id, "special"))
        assertEquals("15049", imported.blueBudget(id, "special"))
        assertFalse(imported.buildParamsFor(id).has("ticket_refill"))
        imported.selectRaceMode(id, "race", fromTaskPicker = true)
        assertEquals(300, imported.ticketRefillLimit(id, "special"))
    }

    @Test fun legacyDailyBudgetFollowsTheSelectedCardAcrossImport() {
        store.selectRaceEvent("daily_events", "hunt")
        store.selectTicketRefill("daily_events", "hunt", 9999)
        store.blueBudget("daily_events", "hunt", "15000")
        assertEquals(300, store.ticketRefillLimit("daily_hunt", "hunt"))
        assertEquals(300, store.buildParamsFor("daily_events").getJSONObject("ticket_refill").getInt("limit"))
        val read = copied()
        assertEquals("15000", read.blueBudget("daily_hunt", "hunt"))
        assertEquals(9999, read.savedRefillLimit("daily_hunt", "hunt"))
        assertNull(read.ticketRefillLimit("daily_hunt", "hunt"))
        read.selectRaceMode("daily_hunt", "race", fromTaskPicker = true)
        assertEquals(300, read.ticketRefillLimit("daily_events", "hunt"))
    }

    @Test fun budgetRoundsDownWithoutWrappingOrIncreasingPaidLimit() {
        val id = "daily_hunt"
        store.selectTicketRefill(id, "hunt", -1)
        for ((amount, expected) in mapOf("" to -1, "49" to 0, "14999" to 299, "15000" to 300,
                "499950" to 9999, Long.MAX_VALUE.toString() to 9999, "99999999999999999999" to 0)) {
            store.blueBudget(id, "hunt", amount)
            assertEquals(amount, expected, store.ticketRefillLimit(id, "hunt"))
        }
        store.blueBudget(id, "hunt", "499950")
        store.selectTicketRefill(id, "hunt", 9999)
        assertEquals(9999, store.ticketRefillLimit(id, "hunt"))
        store.selectTicketRefill(id, "hunt", 300)
        assertEquals(300, store.ticketRefillLimit(id, "hunt"))
        store.selectTicketRefill(id, "hunt", 10000)
        assertNull(store.ticketRefillLimit(id, "hunt"))
    }

    @Test fun hardLimitsAndSentinelsSurviveClipboard() {
        assertEquals(9999, OverlayConfigStore.MAX_CUSTOM_ROUNDS)
        assertEquals(9999, OverlayConfigStore.MAX_TICKET_REFILL_LIMIT)
        assertEquals(99, OverlayConfigStore.MAX_SPECIAL_STAGE)
        assertEquals(99999, OverlayConfigStore.MAX_BUDGET_MINUTES)
        assertTrue(OverlayConfigStore.validRounds(-1))
        assertTrue(OverlayConfigStore.validRounds(9999))
        for (bad in listOf(-2, 0, 10000, Int.MAX_VALUE)) assertFalse(OverlayConfigStore.validRounds(bad))
        store.dailyLootRounds = -1
        store.lootBudgetMinutes = 99999
        store.setTaskBudgetMinutes("mp_middle", 99999)
        store.setMpCustomRounds("mp_trial", 9999)
        store.specialStage = 0
        val read = copied()
        assertEquals(-1, read.dailyLootRounds)
        assertEquals(99999, read.lootBudgetMinutes)
        assertEquals(99999, read.taskBudgetMinutes("mp_middle"))
        assertEquals(9999, read.mpCustomRounds("mp_trial"))
        assertEquals(0, read.specialStage)
        assertTrue(runCatching { store.specialStage = 100 }.isFailure)
        assertTrue(runCatching { store.setTaskBudgetMinutes("mp_middle", 100000) }.isFailure)
        assertTrue(runCatching { store.lootBudgetMinutes = 100000 }.isFailure)
        assertTrue(runCatching { store.selectRaceRounds("daily_credits", 2) }.isFailure)
    }

    @Test fun overlargeJsonValuesCannotWrapToSmallPositiveCounts() {
        store.dailyLootRounds = 1500
        store.lootBudgetMinutes = 14400
        store.setMpCustomRounds("mp_trial", 2000)
        val huge = 4294967297L
        val json = JSONObject().put("schema", "ma9_overlay_v1")
            .put("daily_loot", JSONObject().put("rounds", huge).put("budget_minutes", huge))
            .put("mp_trial", JSONObject().put("custom_rounds", huge))
        assertTrue(OverlayConfigCodec.importJson(json.toString(), store, OverlayPrefs(prefs)).ok)
        assertEquals(1500, store.dailyLootRounds)
        assertEquals(14400, store.lootBudgetMinutes)
        assertEquals(2000, store.mpCustomRounds("mp_trial"))
    }

    @Test fun seasonalCardOverridesRoundTripByCardId() {
        val card = LiveEventsRegistry.Card("long", "special", "特赛", "", "special", "", emptyList(),
            1, 1, true, null, null, emptySet())
        val source = OverlayConfigStore(prefs) { listOf(card) }
        source.setStageFor(card.slotId, 87)
        source.selectRaceRounds(card.slotId, 8765)
        source.setTaskBudgetMinutes(card.slotId, 54321)
        val json = OverlayConfigCodec.exportJson(source, OverlayPrefs(prefs))
        val target = InMemorySharedPreferences()
        val read = OverlayConfigStore(target) { listOf(card) }
        assertTrue(OverlayConfigCodec.importJson(json, read, OverlayPrefs(target)).ok)
        val params = read.buildParamsFor(card.slotId)
        assertEquals(87, params.getInt("stage"))
        assertEquals(8765, params.getInt("custom_rounds"))
        assertEquals(54321, params.getInt("budget_minutes"))
        assertEquals(0, read.specialStage)
    }
}
