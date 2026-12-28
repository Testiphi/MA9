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
}
