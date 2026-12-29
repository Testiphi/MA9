package com.ma9.host.overlay

import android.view.WindowManager
import com.ma9.host.runtime.HostRunState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OverlayTouchGuardTest {

    @Test
    fun outsideTransparentAreaNeverBlocksTouchesAndStealthCollapsedIsFullyPassThrough() {
        val normal = OverlayWindowTouchPolicy.windowFlags(
            focusableForIme = false,
            captureStealthCollapsed = false,
        )
        assertTrue(normal and WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL != 0)
        assertTrue(normal and WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE != 0)
        assertEquals(0, normal and WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE)

        val ime = OverlayWindowTouchPolicy.windowFlags(
            focusableForIme = true,
            captureStealthCollapsed = false,
        )
        assertTrue(ime and WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL != 0)
        assertEquals(0, ime and WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE)
        assertEquals(0, ime and WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE)

        val stealth = OverlayWindowTouchPolicy.windowFlags(
            focusableForIme = false,
            captureStealthCollapsed = true,
        )
        assertTrue(stealth and WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL != 0)
        assertTrue(stealth and WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE != 0)
        assertTrue(stealth and WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE != 0)
    }

    @Test
    fun stopToStartTransitionBlocksAccidentalRestartThenAllowsDeliberateStart() {
        var clock = 10_000L
        val guard = OverlayStartGuard(nowMs = { clock }, cooldownMs = 1_500L)

        // Fresh IDLE state allows starting immediately
        assertTrue(guard.allowLaunch())

        // Running -> IDLE (task finished right as user's finger was descending on Stop!)
        guard.onStateChanged(HostRunState.RUNNING)
        clock += 500L
        guard.onStateChanged(HostRunState.IDLE)
        assertFalse(guard.allowLaunch())
        assertEquals(1_500L, guard.remainingCooldownMs())

        // Tap arriving 1,499ms later is still ignored -> zero accidental restart
        clock += 1_499L
        assertFalse(guard.allowLaunch())

        // Tap at 1,500ms is deliberate -> allowed
        clock += 1L
        assertTrue(guard.allowLaunch())

        // Manual stop tap followed by STOPPING -> STOPPED also blocks accidental restart
        guard.onStateChanged(HostRunState.RUNNING)
        guard.onStopRequested()
        guard.onStateChanged(HostRunState.STOPPING)
        clock += 300L
        guard.onStateChanged(HostRunState.STOPPED)
        assertFalse(guard.allowLaunch())
        clock += 1_500L
        assertTrue(guard.allowLaunch())
    }

    @Test fun everyActiveToTerminalTransitionLocksAllLaunchesFor1500Ms() {
        for (state in listOf(HostRunState.RUNNING, HostRunState.PAUSED, HostRunState.WAITING_INPUT, HostRunState.STOPPING)) {
            for (end in listOf(HostRunState.IDLE, HostRunState.STOPPED)) {
                var time = 100L
                val guard = OverlayStartGuard({ time })
                assertEquals(0L, guard.remainingCooldownMs())
                guard.onStateChanged(state)
                guard.onStateChanged(end)
                time += 1499L
                guard.onStateChanged(end)
                assertFalse(guard.allowLaunch())
                time++
                assertTrue(guard.allowLaunch())
            }
        }
    }

    @Test fun openingDuringPlayNeverShowsTheFullPanel() {
        assertEquals(OverlayInteraction.CONSOLE, OverlayInteraction.forOpen(HostRunState.STOPPED, false))
        assertEquals(OverlayInteraction.CONSOLE, OverlayInteraction.forOpen(HostRunState.PAUSED, false))
        assertEquals(OverlayInteraction.INSPECT_HOLD, OverlayInteraction.forOpen(HostRunState.RUNNING, false))
        assertEquals(15_000L, OverlayInteraction.INSPECT_HOLD.timeoutMs)
        assertEquals(4_500L, OverlayInteraction.RACE_PEEK.timeoutMs)
        for (state in listOf(HostRunState.RUNNING, HostRunState.PAUSED, HostRunState.WAITING_INPUT)) {
            assertEquals(OverlayInteraction.RACE_PEEK, OverlayInteraction.forOpen(state, true))
        }
        for (display in listOf(
            OverlayDisplayGeometry.DisplayBounds(3040, 1904, 440, safeLeft = 180, safeRight = 130),
            OverlayDisplayGeometry.DisplayBounds(2800, 1260, 560, safeRight = 210),
            OverlayDisplayGeometry.DisplayBounds(840, 980, 340, safeRight = 55),
        )) {
            val peek = checkNotNull(OverlayDisplayGeometry.racePeek(display))
            assertTrue(peek.x >= display.widthPx / 2 && peek.x >= display.safeLeft)
            assertTrue(peek.x + peek.width <= display.widthPx - display.safeRight)
            assertTrue(peek.y + peek.height < display.heightPx / 2)
        }
    }

    @Test fun chronologicalFilterAndCopiesShareTheBundleRedactor() {
        val lines = listOf(
            "最早 玩家ID12345678 账号u-abcdef 通行证ID9876543",
            "调试",
            "最新 玩家UID10293847 玩家ID：778899 UID10203040 推送webhook_secret=key42 /sdcard/private/log",
        )
        val selected = OverlayLogStream.filter(lines) { it != "调试" }
        assertEquals(listOf(lines.first(), lines.last()), selected)
        val copied = OverlayLogStream.copy(selected)
        assertEquals(DiagnosticBundlePackager.sanitizeLogsForBundle(selected).joinToString("\n"), copied)
        assertTrue(copied.startsWith("最早"))
        assertTrue(copied.contains("\n最新"))
        for (token in listOf("12345678", "u-abcdef", "9876543", "10293847", "778899", "10203040", "key42", "private")) {
            assertFalse(copied.contains(token))
        }
    }

    @Test fun runningDefaultsToBallAndExplicitPillDoesNotMoveOntoHeadings() {
        val prefs = com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences()
        val ui = OverlayPrefs(prefs)
        assertEquals(OverlayPrefs.DOCK_PILL, ui.dockMode)
        assertEquals(OverlayPrefs.DOCK_BALL, ui.runCollapseMode)
        ui.dockMode = OverlayPrefs.DOCK_BALL
        ui.runCollapseMode = OverlayPrefs.DOCK_PILL
        assertEquals("pill", OverlayPrefs(prefs).runCollapseMode)
        assertEquals("ball", OverlayPrefs(prefs).dockMode)
        val display = OverlayDisplayGeometry.DisplayBounds(3040, 1904, 440)
        fun place(state: HostRunState) = OverlayDisplayGeometry.preferredPill(display, state, 538, 156, 454, 84)
        assertEquals(null, place(HostRunState.RUNNING))
        assertEquals(538 to 156, place(HostRunState.IDLE))
        assertEquals(538 to 156, place(HostRunState.STOPPED))
    }
}
