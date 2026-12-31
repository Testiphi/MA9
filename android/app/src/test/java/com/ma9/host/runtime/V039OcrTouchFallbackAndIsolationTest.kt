package com.ma9.host.runtime

import com.ma9.host.input.tapHoldMs
import com.ma9.host.ocr.RapidOcrEngine
import com.ma9.host.overlay.OverlayConfigCodec
import com.ma9.host.overlay.OverlayPrefs
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class V039OcrTouchFallbackAndIsolationTest {
    @Before fun begin() = EmergencyStopBus.resetForNewRun()
    @After fun end() = EmergencyStopBus.markIdle()

    @Test fun virtualCoresLeaveHeadroomAndCapAtSix() {
        for ((cores, threads) in mapOf(1 to 1, 2 to 2, 4 to 3, 6 to 5, 8 to 6, 16 to 6)) {
            for (freqs in listOf(null, listOf(0, -1, 2000), List(cores) { 2000 })) {
                assertEquals(threads, RapidOcrEngine.resolveIntraThreads(cores, freqs))
            }
        }
    }

    @Test fun batchReadsOnlyRemainingLogitsAndPreservesFirstWinnerAndBits() {
        val scratch = RapidOcrEngine.OcrScratchBuffers()
        for (classes in listOf(3, 10001, 4)) {
            val scores = ByteBuffer.allocateDirect((classes * 3 + 2) * 4).order(ByteOrder.nativeOrder()).asFloatBuffer()
            scores.put(0, Float.NaN).put(scores.capacity() - 1, Float.NaN)
            scores.position(1)
            scores.limit(scores.capacity() - 1)
            scores.put(2, .75f).put(3, .75f).put(2 * classes, 1.00001f)
            val expected = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
                .putInt(1).putFloat(.75f).putInt(classes - 1).putFloat(1.00001f).putInt(0).putFloat(0f)
            var checks = 0
            val output = scratch.extractLineOutput(scores, classes) {
                assertFalse(scores.hasRemaining())
                checks++
            }
            assertEquals(3, checks)
            assertArrayEquals(expected.array(), output)
        }
    }

    @Test fun invalidLosingLogitStillAborts() {
        val scratch = RapidOcrEngine.OcrScratchBuffers()
        for (bad in listOf(Float.NaN, Float.NEGATIVE_INFINITY, Float.POSITIVE_INFINITY, -.01f, 1.00002f)) {
            val scores = ByteBuffer.allocateDirect(16).asFloatBuffer().put(floatArrayOf(1f, 0f, 1f, bad))
            scores.flip()
            assertThrows(IllegalStateException::class.java) { scratch.extractLineOutput(scores, 2) {} }
        }
    }

    @Test fun onlyRaceContactsUseShortTaps() {
        assertEquals(100L, tapHoldMs(0) { 100L })
        assertEquals(127L, tapHoldMs(0) { 127L })
        for (role in 1..3) assertEquals(45L, tapHoldMs(role) { error("unexpected menu timeout") })
    }

    @Test fun classicPoliciesSurviveStoragePayloadAndConfigCodeRoundTrip() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        val overlay = OverlayPrefs(prefs)
        val key = "mp_classic_rank_fallback_policy"
        assertEquals("low_garage_auto", store.mpClassicRankFallbackPolicy)
        for (policy in listOf("low_garage_auto", "strict_90", "always")) {
            store.mpClassicRankFallbackPolicy = policy
            assertEquals(policy, prefs.getString(key, null))
            val params = OverlayConfigStore(prefs).buildParamsFor("mp_classic")
            assertEquals(policy, params.getString("rank_fallback_policy"))
            assertEquals(policy != "strict_90", params.getBoolean("allow_rank_fallback"))
            val raw = OverlayConfigCodec.exportJson(store, overlay)
            assertEquals(policy, JSONObject(raw).getJSONObject("mp_classic").getString("rank_fallback_policy"))
            store.mpClassicRankFallbackPolicy = if (policy == "always") "strict_90" else "always"
            assertTrue(OverlayConfigCodec.importJson(raw, store, overlay).ok)
            assertEquals(policy, store.mpClassicRankFallbackPolicy)
        }
        for (id in listOf("mp_trial", "mp_weekend")) {
            val params = store.buildParamsFor(id)
            assertFalse(params.has("rank_fallback_policy") || params.has("allow_rank_fallback"))
        }
        val old = """{"schema":"ma9_overlay_v1","mp_classic":{}}"""
        assertTrue(OverlayConfigCodec.importJson(old, store, overlay).ok)
        assertEquals("always", store.mpClassicRankFallbackPolicy)
        store.mpClassicRankFallbackPolicy = "invalid"
        assertEquals("low_garage_auto", prefs.getString(key, null))
        prefs.edit().putString(key, "unknown").apply()
        assertEquals("low_garage_auto", store.mpClassicRankFallbackPolicy)
    }

    @Test fun sandbagIsExplicitAndOnlyAffectsRankedAttacks() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        val original = store.buildParamsFor("gauntlet")
        assertFalse(original.has("sandbag_mode") || original.has("finish_at_three"))
        store.gauntletSandbagExperimental = true
        assertTrue(prefs.getBoolean("gauntlet_sandbag_experimental", false))
        val ranked = OverlayConfigStore(prefs).buildParamsFor("gauntlet")
        assertEquals("ranked", ranked.getString("event"))
        assertTrue(ranked.getBoolean("sandbag_mode") && ranked.getBoolean("finish_at_three"))
        assertEquals(original.getString("run_limit"), ranked.getString("run_limit"))
        assertFalse(store.buildParamsFor("mp_classic").has("sandbag_mode"))
        store.gauntletSandbagExperimental = false
        assertEquals(original.toString(), store.buildParamsFor("gauntlet").toString())
    }

    @Test fun passPerksCoverEveryRaceWithoutGrantingPaidRefills() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        val key = "allow_pass_free_refill"
        val ids = listOf("daily_loot", "daily_events", "multiplayer") +
            OverlayConfigStore.DAILY_TASK_IDS + OverlayConfigStore.MP_SERIES_TASK_IDS
        for (id in ids) assertFalse(id, store.buildParamsFor(id).has(key))
        store.passFreePerksEnabled = true
        assertTrue(OverlayConfigStore(prefs).passFreeFuelEnabled)
        for (id in ids) {
            val params = store.buildParamsFor(id)
            assertTrue(id, params.getBoolean(key))
            assertFalse(id, params.has("ticket_refill"))
        }
        for (event in OverlayConfigStore.DAILY_EVENTS.keys) {
            store.selectRaceEvent("daily_events", event)
            assertTrue(event, store.buildParamsFor("daily_events").getBoolean(key))
        }
        for (preset in OverlayConfigStore.HomePreset.values()) assertTrue(store.homeTask(preset).params.getBoolean(key))
        assertFalse(store.dailySettlementParams("D").has(key))
        assertFalse(store.buildParamsFor("gauntlet").has(key))
        assertFalse(store.buildParamsFor("season_events").has(key))
        store.dailyLootMode = "inspect"
        assertFalse(store.buildParamsFor("daily_loot").has(key))
        store.passFreeFuelEnabled = false
        assertFalse(store.passFreePerksEnabled)
        assertFalse(store.buildParamsFor("daily_cups").has(key))
    }

    @Test fun allNonemptyCupCombinationsPersistInGradeOrder() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        val grades = listOf("D", "C", "B", "A", "S")
        for (mask in 1..31) {
            val selected = grades.filterIndexed { i, _ -> mask and (1 shl i) != 0 }
            store.dailyCupGrades = selected.reversed().toSet()
            val restored = OverlayConfigStore(prefs)
            assertEquals(selected, restored.dailyCupGrades.toList())
            val params = restored.buildParamsFor("daily_cups")
            assertEquals(selected.singleOrNull() ?: "cups_all", params.getString("event"))
            if (selected.size in 2..4) assertEquals(selected, OverlayConfigStore.cupSubset(params))
            else assertFalse(params.has("cup_grades"))
            assertFalse(params.has("cups_continue_for_packs"))
            val event = params.getString("event")
            restored.selectTicketRefill("daily_cups", event, 0)
            assertFalse(TicketRefillPolicy.request("daily_events", restored.buildParamsFor("daily_cups"))!!.paid)
        }
        store.dailyCupGrades = setOf("S", "A")
        store.selectDailyCupGrade("cups_all")
        assertEquals(grades, store.dailyCupGrades.toList())
        store.selectDailyCupGrade("A")
        assertEquals("A", store.buildParamsFor("daily_cups").getString("event"))
        assertThrows(IllegalArgumentException::class.java) { store.dailyCupGrades = emptySet() }
        assertThrows(IllegalArgumentException::class.java) { store.dailyCupGrades = setOf("X") }
    }

    @Test fun paidRefillNamesExactSubsetAndDoesNotTransferBetweenCombinations() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.selectTicketRefill("daily_cups", "cups_all", -1)
        store.dailyCupGrades = setOf("S", "A")
        assertFalse(store.buildParamsFor("daily_cups").has("ticket_refill"))
        store.selectTicketRefill("daily_cups", "cups_all", 2)
        store.cupsContinueForPacks = true
        store.setTaskChecked("daily_cups", true)
        val queue = OverlayConfigStore.deserializeQueue(OverlayConfigStore.serializeQueue(store.buildCheckedQueue()))
        val item = queue.single { it.params.opt("event") == "cups_all" }
        assertEquals("""["A","S"]""", item.params.getJSONArray("cup_grades").toString())
        assertTrue(item.params.getBoolean("cups_continue_for_packs"))
        val grant = TicketRefillPolicy.requests(listOf(item), true, store::ticketRefillLimit).single()
        assertEquals("开放杯赛（A/S杯） · 最多 2 次，最多 100 蓝币", grant.display)
        assertFalse(QueueHotSync.isHotInsertAllowed(item))
        assertFalse(QueueRunPolicy.canReuseRequests(listOf(grant), null))
        assertTrue(store.validCupSelection(item))
        store.dailyCupGrades = setOf("D", "C")
        assertFalse(store.buildParamsFor("daily_cups").has("ticket_refill"))
        store.selectTicketRefill("daily_cups", "cups_all", 2)
        assertFalse(store.validCupSelection(item))
        store.selectDailyCupGrade("A")
        assertTrue(store.buildParamsFor("daily_cups").getBoolean("cups_continue_for_packs"))
        assertFalse(store.buildParamsFor("daily_condition").has("cups_continue_for_packs"))
        store.cupsContinueForPacks = false
        assertFalse(store.buildParamsFor("daily_cups").has("cups_continue_for_packs"))
    }

    @Test fun malformedCupListsCannotExpandToAllCupsOrRequestPayment() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.selectTicketRefill("daily_cups", "cups_all", 1)
        for (raw in listOf("[]", """["S"]""", """["A","A"]""", """["D","X"]""", """["A","S","D"]""")) {
            val params = store.buildParamsFor("daily_cups").put("cup_grades", org.json.JSONArray(raw))
            val item = OverlayConfigStore.QueuedTask("daily_events", params)
            assertFalse(store.validCupSelection(item))
            assertTrue(runCatching { TicketRefillPolicy.request(item.taskId, params) }.isFailure)
        }
    }

    @Test fun waveTwoOptionsRoundTripWithoutImportingSpendingAuthority() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        store.passFreePerksEnabled = true
        store.gauntletSandbagExperimental = true
        store.dailyCupGrades = setOf("S", "A")
        store.cupsContinueForPacks = true
        store.selectTicketRefill("daily_cups", "cups_all", 1)
        val raw = OverlayConfigCodec.exportJson(store, OverlayPrefs(prefs))
        val other = InMemorySharedPreferences()
        val restored = OverlayConfigStore(other)
        assertTrue(OverlayConfigCodec.importJson(raw, restored, OverlayPrefs(other)).ok)
        assertTrue(restored.gauntletSandbagExperimental && restored.passFreePerksEnabled)
        assertEquals(listOf("A", "S"), restored.dailyCupGrades.toList())
        assertTrue(restored.cupsContinueForPacks)
        assertFalse(restored.buildParamsFor("daily_cups").has("ticket_refill"))
    }

    @Test fun quickGuardRestoresChosenBatteryThreshold() {
        val prefs = InMemorySharedPreferences()
        val guard = OverlayPrefs(prefs)
        assertEquals(20, guard.preferredBatteryThreshold)
        guard.lowBatteryStopPct = 37
        guard.lowBatteryStopPct = 0
        assertEquals(0, guard.lowBatteryStopPct)
        assertEquals(37, OverlayPrefs(prefs).preferredBatteryThreshold)
    }

    private fun clean() = JSONObject().put("race_in_flight", false).put("starts_sent", 0).put("rounds_settled", 0)

    private fun isolate(
        report: JSONObject? = clean(), status: String = "safety_stopped", reason: String? = "navigation_failed",
        remaining: Int = 1, rotation: Boolean = false, defense: Boolean = false, recovering: Boolean = false,
    ) = QueueRunPolicy.canIsolateTaskFailure(AndroidTaskResult(status, reason), report,
        remaining, rotation, defense, recovering)

    @Test fun onlyIdentifiedLocalFailuresWithAnotherOrdinaryTaskAdvance() {
        assertTrue(isolate())
        assertTrue(isolate(reason = "transient: lobby_unreadable"))
        assertTrue(isolate(clean().put("status_code", "selection_failed:no_playable_car_found"), reason = null))
        assertTrue(isolate(clean().put("fault", "lost").put("cause", "main_menu_not_reached"), reason = null))
        assertFalse(isolate(reason = null))
        assertFalse(isolate(reason = "unknown_failure"))
        assertFalse(isolate(status = "completed"))
        assertFalse(isolate(remaining = 0))
        assertFalse(isolate(remaining = -1))
        assertFalse(isolate(rotation = true))
        assertFalse(isolate(defense = true))
        assertFalse(isolate(recovering = true))
        EmergencyStopBus.triggerStop()
        assertFalse(isolate())
    }

    @Test fun badReceiptsNeverAdvance() {
        assertFalse(isolate(null))
        assertFalse(isolate(JSONObject()))
        for ((key, value) in listOf(
            "race_in_flight" to true, "race_in_flight" to "false", "suspected_start" to true,
            "start_attempted" to true, "start_sent" to true, "starts_sent" to 1, "starts_sent" to "1",
            "rounds_settled" to 1, "completed_runs" to 1, "conflict_detections" to 1,
            "ticket_refill" to JSONObject().put("pending", true),
            "ticket_refill" to JSONObject().put("pending", false).put("paid_used", 1),
            "ticket_refill" to JSONObject().put("pending", false).put("blue_spent", 50),
        )) assertFalse(key, isolate(clean().put(key, value)))
        assertFalse(isolate(clean().put("starts_sent", 2).put("rounds_settled", 1)))
        assertFalse(isolate(clean().put("starts_sent", 1).put("rounds_settled", 1)))
    }

    @Test fun everyRiskOverridesNavigationInEveryResultField() {
        val risks = """
            spending wallet currency purse purchase gallery_risk risk_blocked hazard_page start_unknown
            suspected_start stop_safety_blocked refill_pending account_conflict session: account_in_use
            input_channel_timeout accessibility_disconnected shizuku_required gestures_blocked frame_timeout
            no_picture projection_unavailable capture_unbound capture_stale not_landscape landscape_required
            game_not_ready portrait geometry_changed multiple_channels channel_not_selected ambiguous_channel
            user_stopped cancelled
        """.trim().split(Regex("\\s+"))
        for (risk in risks) {
            val code = "transient: ${risk.uppercase()}: navigation_failed"
            assertFalse(risk, isolate(status = code))
            assertFalse(risk, isolate(clean().put("cause", "navigation_failed"), reason = code))
            for (key in listOf("cause", "status_code", "fault"))
                assertFalse("$key $risk", isolate(clean().put(key, code)))
        }
    }
}
