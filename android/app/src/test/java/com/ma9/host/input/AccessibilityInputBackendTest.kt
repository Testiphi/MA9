package com.ma9.host.input

import com.ma9.host.capture.CaptureGeometry
import com.ma9.host.capture.DisplayGeometryResolver
import org.junit.Assert.*
import org.junit.Test

class AccessibilityInputBackendTest {
    private fun screen(rotation: Int) = DisplayGeometryResolver.resolve(
        DisplayGeometryResolver.RawDisplaySnapshot(rotation, 1260, 2800, 1260, 2800,
            densityDpi = 560, cutout = DisplayGeometryResolver.RawCutoutInsets(top = 124)))

    @Test fun bothRotationsPreservePhysicalPointsPastPortraitWidth() {
        for (rotation in listOf(1, 3)) {
            val live = screen(rotation)
            var cached = screen(0)
            assertTrue(live.refreshLandscape(true, cached) { cached = it })
            assertEquals(1600 to 720, cached.captureWidth to cached.captureHeight)
            assertEquals(2800 to 1260, cached.displayWidth to cached.displayHeight)
            assertEquals(if (rotation == 1) 71 to 0 else 0 to 71, cached.safeInsetLeft720p to cached.safeInsetRight720p)
            val x = CaptureGeometry.toDisplay(1400, cached.captureWidth, cached.displayWidth)
            val y = CaptureGeometry.toDisplay(360, cached.captureHeight, cached.displayHeight)
            assertEquals(2450 to 630, x to y)
            assertEquals("completed", confirmedTap(cached, x, y, { true }) { it(true); true })
            assertEquals("bounds", confirmedTap(cached, 2800, y, { true }) { error("outside") })
        }
    }

    @Test fun rejectedCancelledLateAndDisconnectedGesturesNeverConfirmOrReplay() {
        var sent = 0
        var connected = true
        fun tap(send: ((Boolean) -> Unit) -> Boolean) =
            confirmedTap(screen(1), 2200, 640, { connected }, 0) { sent++; send(it) }
        assertEquals("rejected", tap { false })
        assertEquals("cancelled", tap { it(false); true })
        assertEquals("timeout", tap { true })
        assertEquals("stale", tap { connected = false; it(true); true })
        assertEquals("stale", tap { error("disconnected") })
        assertEquals(4, sent)
    }
}
