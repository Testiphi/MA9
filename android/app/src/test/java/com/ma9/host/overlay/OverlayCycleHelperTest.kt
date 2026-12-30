package com.ma9.host.overlay

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Pure JVM contract checks for the continuous multiplayer trial helper. */
class OverlayCycleHelperTest {

    @Test
    fun trialContinuousSpecMatchesBasicCycleContract() {
        val spec = OverlayCycleHelper.trialContinuousSpec("30m")
        assertTrue(OverlayCycleHelper.isValidSpec(spec, isDebug = false))
        assertEquals(
            mapOf(
                "mode" to "race",
                "kind" to "regular",
                "scope" to "skip_classic",
                "account_conflict_policy" to "30m",
            ),
            spec.toFieldMap(),
        )
        assertEquals("连续挂多人中（2 小时）", OverlayCycleHelper.LABEL_TRIAL_CONTINUOUS)
        assertEquals("单局试跑 · 中（1 局）", OverlayCycleHelper.LABEL_SINGLE_TRIAL)
        assertEquals("单局试跑 · 上（1 局）", OverlayCycleHelper.LABEL_SINGLE_CLASSIC)
    }

    @Test
    fun invalidConflictPolicyFallsBackToSafeDefault() {
        val spec = OverlayCycleHelper.trialContinuousSpec("invalid_policy")
        assertEquals("30m", spec.accountConflictPolicy)
        assertTrue(OverlayCycleHelper.isValidSpec(spec))
    }

    @Test
    fun validationMirrorsForegroundServiceCycleGuards() {
        assertTrue(
            OverlayCycleHelper.isValidSpec(
                BasicCycleSpec("race", "regular", "skip_classic", "stop", targetRaces = 10),
                isDebug = false,
            ),
        )
        assertFalse(
            OverlayCycleHelper.isValidSpec(
                BasicCycleSpec("preview", "check", "all", "30m"),
                isDebug = false,
            ),
        )
        assertTrue(runCatching {
            OverlayCycleHelper.buildPayload(BasicCycleSpec("preview", "preview", "all", "30m"))
        }.isFailure)
        // Debug-only kinds rejected in release mode
        assertFalse(
            OverlayCycleHelper.isValidSpec(
                BasicCycleSpec("race", "test", "all", "30m"),
                isDebug = false,
            ),
        )
        assertTrue(
            OverlayCycleHelper.isValidSpec(
                BasicCycleSpec("race", "test", "all", "30m"),
                isDebug = true,
            ),
        )
        // Debug test cannot combine with partial scope
        assertFalse(
            OverlayCycleHelper.isValidSpec(
                BasicCycleSpec("race", "test", "skip_classic", "30m"),
                isDebug = true,
            ),
        )
        // Mode / kind mismatch rejected
        assertFalse(
            OverlayCycleHelper.isValidSpec(
                BasicCycleSpec("preview", "regular", "skip_classic", "30m"),
                isDebug = false,
            ),
        )
        // Out-of-range target races rejected
        assertFalse(
            OverlayCycleHelper.isValidSpec(
                BasicCycleSpec("race", "regular", "skip_classic", "30m", targetRaces = 0),
                isDebug = false,
            ),
        )
        assertFalse(
            OverlayCycleHelper.isValidSpec(
                BasicCycleSpec("race", "regular", "skip_classic", "30m", targetRaces = 101),
                isDebug = false,
            ),
        )
    }
}
