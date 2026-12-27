package com.ma9.host.runtime

import com.ma9.host.input.DualInputRouter
import com.ma9.host.input.InputBackend
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class PythonBridgeGameLifecycleTest {

    private class FakeShizukuPort : InputBackend, GameLifecyclePort {
        @Volatile var ready = true
        var inspectCalls = 0
        var closeCalls = 0
        var reopenCalls = 0

        override val name: String = "shizuku_multitouch"
        override val supportsMultitouch: Boolean = true
        override fun isReady(): Boolean = ready
        override fun tap(x: Int, y: Int, contact: Int): Boolean = ready
        override fun swipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int, contact: Int): Boolean = ready

        override fun inspectCurrentGame(): String {
            inspectCalls++
            return "com.aligames.kuang.kybc.huawei"
        }

        override fun closeCurrentGame(): Boolean {
            closeCalls++
            return true
        }

        override fun reopenSameGame(): Boolean {
            reopenCalls++
            return true
        }
    }

    private class FakeAccessibility : InputBackend {
        override val name: String = "accessibility"
        override val supportsMultitouch: Boolean = false
        override fun isReady(): Boolean = true
        override fun tap(x: Int, y: Int, contact: Int): Boolean = true
        override fun swipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int, contact: Int): Boolean = true
    }

    @Before
    fun setUp() {
        EmergencyStopBus.resetForNewRun()
    }

    @After
    fun tearDown() {
        EmergencyStopBus.markIdle()
    }

    @Test
    fun reopenSameGameSucceedsAfterLandscapeToPortraitRotationWhenCaptureNotCurrent() {
        val shizuku = FakeShizukuPort()
        val router = DualInputRouter(shizuku = shizuku, accessibility = FakeAccessibility())
        var captureCurrent = true

        val gate = GameLifecycleGate(
            requiresInput = true,
            inputBackend = router,
            mayInput = { captureCurrent && !EmergencyStopBus.isStopping() && router.isReady() },
            waitIfPausedOrStopping = EmergencyStopBus::waitIfPausedOrStopping,
            isStopping = EmergencyStopBus::isStopping,
        )

        // While landscape game is active, inspect and close succeed.
        assertEquals("com.aligames.kuang.kybc.huawei", gate.inspectCurrentGame())
        assertTrue(gate.closeCurrentGame())
        assertEquals(1, shizuku.closeCalls)

        // After closeCurrentGame kills the landscape game, phone drops to portrait launcher:
        // ScreenCaptureManager.isCaptureCurrent() flips false!
        captureCurrent = false
        assertFalse(gate.closeCurrentGame())
        assertEquals("", gate.inspectCurrentGame())
        // reopenSameGame MUST NOT be blocked by isCaptureCurrent() == false.
        assertTrue(gate.reopenSameGame())
        assertEquals(1, shizuku.reopenCalls)
    }

    @Test
    fun disconnectInvalidatesPendingReopenEvenAfterUserContinues() {
        val shizuku = FakeShizukuPort()
        val gate = GameLifecycleGate(requiresInput = true, inputBackend = shizuku, mayInput = { true })
        assertTrue(gate.closeCurrentGame())
        assertTrue(EmergencyStopBus.suspendForInputDisconnect())
        assertTrue(EmergencyStopBus.resumeFromInputDisconnect())
        assertFalse(gate.reopenSameGame())
        assertEquals(0, shizuku.reopenCalls)
    }

    @Test
    fun reopenSameGameStillEnforcesRequiresInputStoppingAndReadyGuards() {
        val shizuku = FakeShizukuPort()
        val router = DualInputRouter(shizuku = shizuku, accessibility = FakeAccessibility())

        // 1. Read-only / preview mode (requiresInput = false) must never reopen.
        val readOnlyGate = GameLifecycleGate(
            requiresInput = false,
            inputBackend = router,
            mayInput = { false },
            waitIfPausedOrStopping = { false },
            isStopping = { false },
        )
        assertFalse(readOnlyGate.reopenSameGame())
        assertEquals(0, shizuku.reopenCalls)

        // 2. Stopping state must block reopen.
        EmergencyStopBus.triggerStop("user_stop")
        val liveGate = GameLifecycleGate(
            requiresInput = true,
            inputBackend = shizuku,
            mayInput = { false },
            waitIfPausedOrStopping = EmergencyStopBus::waitIfPausedOrStopping,
            isStopping = EmergencyStopBus::isStopping,
        )
        assertFalse(liveGate.reopenSameGame())
        assertEquals(0, shizuku.reopenCalls)

        // 3. Disconnected inputBackend (isReady() == false) must block reopen.
        EmergencyStopBus.resetForNewRun()
        shizuku.ready = false
        assertFalse(liveGate.reopenSameGame())
        assertEquals(0, shizuku.reopenCalls)
    }
}
