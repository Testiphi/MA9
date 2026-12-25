package com.ma9.host.input

import com.ma9.host.runtime.EmergencyStopBus
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test

class DualInputRouterTest {
    private class Fake(override val name: String) : InputBackend {
        var ready = true
        var accepted = true
        var probe: () -> Unit = {}
        val sent = mutableListOf<String>()
        override val supportsMultitouch = name == "primary"
        override fun isReady(): Boolean { probe(); return ready }
        private fun record(op: String): Boolean { sent.add(op); return accepted }
        override fun tap(x: Int, y: Int, contact: Int) = record("tap")
        override fun swipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int, contact: Int) = record("swipe")
        override fun touchDown(x: Int, y: Int, contact: Int) = record("down")
        override fun touchMove(x: Int, y: Int, contact: Int) = record("move")
        override fun touchUp(contact: Int) = record("up")
        override fun releaseAll() { record("release") }
    }

    private val primary = Fake("primary")
    private val fallback = Fake("fallback")
    private val router = DualInputRouter(primary, fallback)
    private val bus = EmergencyStopBus

    @Before fun start() = bus.resetForNewRun()
    @After fun finish() = bus.markIdle()

    @Test fun failedTapAcknowledgementDoesNotResend() {
        primary.accepted = false
        assertFalse(router.tap(1, 2))
        assertEquals(listOf("tap"), primary.sent)
        assertTrue(fallback.sent.isEmpty())
    }

    @Test fun failedSwipeAcknowledgementDoesNotResend() {
        primary.accepted = false
        assertFalse(router.swipe(1, 2, 3, 4, 260))
        assertEquals(listOf("swipe"), primary.sent)
        assertTrue(fallback.sent.isEmpty())
    }

    @Test fun primaryOfflineBeforeDispatchCanUseAccessibilityOnce() {
        primary.ready = false
        assertFalse(router.supportsMultitouch)
        assertTrue(router.tap(1, 2))
        assertTrue(router.swipe(1, 2, 3, 4, 260))
        assertTrue(router.touchDown(1, 2, 1))
        assertTrue(router.touchMove(1, 2, 1))
        assertTrue(router.touchUp(1))
        assertEquals(listOf("tap", "swipe", "down", "move", "up"), fallback.sent)
        assertTrue(primary.sent.isEmpty())
    }

    @Test fun pauseDuringBackendProbeInvalidatesEvenAResumedAction() {
        primary.probe = { check(bus.pause()); check(bus.resume()) }
        for (online in listOf(true, false)) {
            primary.ready = online
            assertFalse(router.tap(1, 2))
            assertFalse(router.swipe(1, 2, 3, 4, 260))
            assertFalse(router.touchDown(1, 2, 1))
            assertFalse(router.touchMove(1, 2, 1))
        }
        assertTrue(primary.sent.isEmpty() && fallback.sent.isEmpty())
    }

    @Test fun stopAllowsReleaseOnly() {
        assertTrue(router.touchDown(1, 2, 1))
        assertTrue(router.touchMove(3, 4, 1))
        bus.triggerStop()
        assertFalse(router.tap(1, 2))
        assertFalse(router.swipe(1, 2, 3, 4, 260))
        assertFalse(router.touchDown(1, 2, 1))
        assertFalse(router.touchMove(1, 2, 1))
        assertTrue(router.touchUp(1))
        router.releaseAll()
        assertEquals(listOf("down", "move", "up", "release"), primary.sent)
        assertTrue(fallback.sent.isEmpty())
    }

    @Test fun inactiveTasksCannotDispatchViaEitherBackend() {
        for (online in listOf(true, false)) {
            primary.ready = online
            bus.resetForNewRun()
            bus.pause()
            assertFalse(router.tap(1, 2))
            bus.markStopped()
            assertFalse(router.swipe(1, 2, 3, 4, 260))
            bus.markIdle()
            assertFalse(router.tap(1, 2))
        }
        assertTrue(primary.sent.isEmpty() && fallback.sent.isEmpty())
    }

    @Test fun knownGoodActionsAreNotDuplicated() {
        assertTrue(router.tap(1, 2))
        assertTrue(router.swipe(1, 2, 3, 4, 260))
        assertEquals(listOf("tap", "swipe"), primary.sent)
        assertTrue(fallback.sent.isEmpty())
    }
}
