package com.ma9.host.runtime

import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CupsAllPolicyTest {
    @Test
    fun cupsAllIsRecommendedFirstDailyEventAndStrictlyBlocksPaidRefill() {
        assertEquals("cups_all", OverlayConfigStore.DAILY_EVENTS.keys.first())
        assertEquals("全部杯赛连刷（D~S杯）", OverlayConfigStore.DAILY_EVENTS["cups_all"])
        for (grade in listOf("D", "C", "B", "A", "S", "hunt", "hunt_rank", "condition")) {
            assertTrue("missing daily event $grade", grade in OverlayConfigStore.DAILY_EVENTS)
        }
        assertFalse(OverlayConfigStore.supportsTicketRefill("daily_events", "cups_all"))

        val store = OverlayConfigStore(InMemorySharedPreferences())
        assertEquals("cups_all", store.raceEvent("daily_events"))
        store.selectRaceMode("daily_events", "race", fromTaskPicker = true)
        store.selectRaceRounds("daily_events", -1)
        val params = store.buildParamsFor("daily_events")
        assertEquals("cups_all", params.getString("event"))
        assertEquals("race", params.getString("mode"))
        assertEquals(-1, params.getInt("rounds"))
        assertFalse(params.has("ticket_refill"))
        assertFalse(params.has("allow_free_fuel_fast_forward"))

        // Opt-in free 1-barrel fuel fast-forward propagates cleanly when enabled by user
        store.allowFreeFuelFastForward = true
        assertTrue(store.buildParamsFor("daily_events").optBoolean("allow_free_fuel_fast_forward", false))
    }
}
