package com.ma9.host.runtime

import com.ma9.host.input.DualInputRouter
import com.ma9.host.input.BoundGameClient
import com.ma9.host.input.InputMode
import com.ma9.host.input.InputBackend
import org.junit.Assert.assertEquals
import org.junit.Test

class PythonBridgeGameLifecycleTest {

    private class FakeShizukuPort : InputBackend, GameLifecyclePort {
        @Volatile var ready = true
        var inspectCalls = 0

        override val name: String = "shizuku_multitouch"
        override val supportsMultitouch: Boolean = true
        override fun isReady(): Boolean = ready
        override fun tap(x: Int, y: Int, contact: Int): Boolean = ready
        override fun swipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int, contact: Int): Boolean = ready

        override fun inspectCurrentGame(boundGame: String): String {
            inspectCalls++
            return "com.aligames.kuang.kybc.huawei"
        }
    }

    private open class FakeAccessibility : InputBackend {
        override val name: String = "accessibility"
        override val supportsMultitouch: Boolean = false
        override fun isReady(): Boolean = true
        override fun tap(x: Int, y: Int, contact: Int): Boolean = true
        override fun swipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int, contact: Int): Boolean = true
    }

    @Test
    fun currentFrameAllowsOnlyForegroundInspectionThroughDualRouter() {
        val shizuku = FakeShizukuPort()
        val router = DualInputRouter(shizuku = shizuku, accessibility = FakeAccessibility())
        var captureCurrent = true
        val gate = GameLifecycleGate(inputBackend = router, mayInput = { captureCurrent })

        assertEquals("com.aligames.kuang.kybc.huawei", gate.inspectCurrentGame())
        captureCurrent = false
        assertEquals("", gate.inspectCurrentGame())
        assertEquals(1, shizuku.inspectCalls)
    }

    @Test
    fun missingOrDisconnectedLifecyclePortDeniesInspection() {
        val shizuku = FakeShizukuPort()
        val gate = GameLifecycleGate(inputBackend = shizuku, mayInput = { true })
        shizuku.ready = false
        assertEquals("", gate.inspectCurrentGame())
        assertEquals(0, shizuku.inspectCalls)
        val fallbackGate = GameLifecycleGate(inputBackend = FakeAccessibility(), mayInput = { true })
        assertEquals("", fallbackGate.inspectCurrentGame())
    }

    @Test fun accessibilityInspectsOnlyTheVerifiedGameWindowWithoutBindingShizuku() {
        val pkg = "com.aligames.kuang.kybc.huawei"
        val primary = FakeShizukuPort()
        val solo = object : FakeAccessibility(), GameLifecyclePort {
            var current = pkg
            override fun inspectCurrentGame(boundGame: String) = BoundGameClient.gameForWindow(
                BoundGameClient.windowIdentity(current, "$current.MainActivity"), boundGame,
            )
        }
        val router = DualInputRouter(primary, solo, initialMode = InputMode.ACCESSIBILITY)
        val gate = GameLifecycleGate(router) { true }
        assertEquals(pkg, gate.inspectCurrentGame())
        solo.current = "com.huawei.hwid"
        assertEquals("", gate.inspectCurrentGame())
        assertEquals(pkg, gate.inspectCurrentGame(pkg))
        assertEquals("", gate.inspectCurrentGame("com.aligames.kuang.kybc.vivo"))
        solo.current = "some.other.app"
        assertEquals("", gate.inspectCurrentGame())
        assertEquals(0, primary.inspectCalls)
        assertEquals("", BoundGameClient.windowGame(pkg, "android.app.AlertDialog"))
        assertEquals("", BoundGameClient.windowGame(null, null))
        assertEquals(pkg, BoundGameClient.windowGame(pkg, ".MainActivity"))
    }
}
