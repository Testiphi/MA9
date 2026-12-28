package com.ma9.host.runtime

import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test

/** No Android services or real input. A capture belongs only to its active run. */
class EmergencyStopBusTest {
    private val bus = EmergencyStopBus

    @Before fun start() = bus.resetForNewRun()
    @After fun finish() = bus.markIdle()

    @Test fun completedWorkerCannotUseItsLastFrame() {
        val old = bus.captureEpoch()
        assertTrue(bus.inputAllowedSince(old))
        bus.markStopped()
        assertFalse(bus.inputAllowedSince(old))
        assertFalse(bus.inputAllowedSince(bus.captureEpoch()))
    }

    @Test fun readyProjectionAloneCannotAuthorizeInput() {
        bus.markIdle()
        val idle = bus.captureEpoch()
        assertFalse(bus.inputAllowedSince(idle))
        bus.resetForNewRun()
        assertFalse(bus.inputAllowedSince(idle))
        assertTrue(bus.inputAllowedSince(bus.captureEpoch()))
    }

    @Test fun newRunCannotInheritAnEarlierCapture() {
        val old = bus.captureEpoch()
        bus.markStopped()
        bus.resetForNewRun()
        assertFalse(bus.inputAllowedSince(old))
        assertTrue(bus.inputAllowedSince(bus.captureEpoch()))
    }

    @Test fun stopRemainsEffectiveForAnOldCaptureAfterReset() {
        val old = bus.captureEpoch()
        bus.triggerStop("test")
        assertFalse(bus.inputAllowedSince(old))
        bus.markStopped()
        bus.resetForNewRun()
        assertFalse(bus.inputAllowedSince(old))
        assertTrue(bus.inputAllowedSince(bus.captureEpoch()))
    }

    @Test fun neitherSideOfAPauseCanBorrowAFrameFromInsideIt() {
        val before = bus.captureEpoch()
        assertTrue(bus.pause())
        val during = bus.captureEpoch()
        assertTrue(bus.resume())
        assertFalse(bus.inputAllowedSince(before))
        assertFalse(bus.inputAllowedSince(during))
        assertTrue(bus.inputAllowedSince(bus.captureEpoch()))
    }

    @Test fun invalidFrameAndCancelledWorkersAlwaysFailClosed() {
        assertFalse(bus.inputAllowedSince(-1L))
        bus.pause()
        bus.triggerStop("test")
        assertFalse(bus.resume())
        assertFalse(bus.inputAllowedSince(bus.captureEpoch()))
    }

    @Test fun inputDisconnectSuspendInvalidatesEpochAndAccumulatesSuspendedMillis() {
        var now = 5_000L
        bus.clockMs = { now }
        try {
            bus.resetForNewRun()
            val before = bus.captureEpoch()
            assertTrue(bus.suspendForInputDisconnect())
            assertEquals(HostRunState.WAITING_INPUT, bus.currentState())
            assertEquals(-1L, bus.captureEpoch())

            now += 12_500L
            assertEquals(12_500L, bus.totalSuspendedMillis())
            assertTrue(bus.resumeFromInputDisconnect())
            assertEquals(HostRunState.RUNNING, bus.currentState())
            assertFalse(bus.inputAllowedSince(before))
            assertTrue(bus.inputAllowedSince(bus.captureEpoch()))

            now += 5_000L
            assertEquals(12_500L, bus.totalSuspendedMillis())
        } finally {
            bus.clockMs = { System.nanoTime() / 1_000_000L }
        }
    }

    @Test fun compositionDiscardsQueuedFramesAndObsoleteLayoutCommits() {
        val oldEpoch = bus.captureEpoch()
        val first = bus.beginComposition()
        val last = bus.beginComposition()
        assertFalse(bus.inputStillCurrent(oldEpoch))
        bus.commitComposition(first, 10L)
        assertFalse(bus.acceptsFrame(500_000_000L, 500_000_000L))
        bus.commitComposition(last, 100_000_000L)
        assertFalse(bus.acceptsFrame(319_999_999L, 319_999_999L))
        assertFalse(bus.acceptsFrame(319_999_999L, 999_999_999L))
        assertFalse(bus.acceptsFrame(0L, 999_999_999L))
        assertTrue(bus.acceptsFrame(320_000_000L, 320_000_000L))
        assertFalse(bus.inputStillCurrent(oldEpoch))
    }

    @Test fun inspectHoldFreezesTheBudgetAndDoesNotResumeThroughDisconnect() {
        val saved = bus.clockMs
        var now = 500L
        try {
            bus.clockMs = { now }
            val epoch = bus.captureEpoch()
            assertTrue(bus.pause("overlay_inspect_hold"))
            now += 15_000
            assertEquals(15_000L, bus.totalSuspendedMillis())
            assertTrue(bus.suspendForInputDisconnect())
            assertFalse(bus.resume())
            assertTrue(bus.isWaitingForInput())
            now += 1_000
            assertTrue(bus.resumeFromInputDisconnect())
            assertEquals(16_000L, bus.totalSuspendedMillis())
            assertFalse(bus.inputStillCurrent(epoch))
        } finally {
            bus.clockMs = saved
        }
    }
}
