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
