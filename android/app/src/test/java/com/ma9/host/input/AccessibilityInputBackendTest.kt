package com.ma9.host.input

import com.ma9.host.capture.CaptureGeometry
import com.ma9.host.capture.DisplayGeometryResolver
import org.junit.Assert.*
import org.junit.Test
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

class AccessibilityInputBackendTest {
    @Test fun concurrentGesturesRequireApi26AndAnActiveBoundScheduler() {
        val scheduler = AccessibilityMultiTouchScheduler({ true }, { _, _ -> }) { _, _ -> true }
        assertFalse(concurrentGestures(25, scheduler))
        assertFalse(concurrentGestures(26, null))
        assertTrue(concurrentGestures(26, scheduler))
        assertTrue(concurrentGestures(36, scheduler))
        scheduler.close()
        assertFalse(concurrentGestures(36, scheduler))
    }

    private val game = BoundGameClient.HUAWEI_GAME
    private val host = "com.ma9.host"
    @Test fun serviceConfigForbidsContentRetrievalAndPreservesGestureAndStopCapabilities() {
        val config = listOf(".", "app", "android/app")
            .map { File(it, "src/main/res/xml/accessibility_service_config.xml") }.first { it.isFile }
        val service = DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }
            .newDocumentBuilder().parse(config).documentElement
        fun attr(name: String) = service.getAttributeNS("http://schemas.android.com/apk/res/android", name)
        assertEquals("accessibility-service", service.tagName)
        assertEquals("flagRequestFilterKeyEvents", attr("accessibilityFlags"))
        assertEquals("typeWindowStateChanged", attr("accessibilityEventTypes"))
        assertEquals("false", attr("canRetrieveWindowContent"))
        assertEquals("true", attr("canPerformGestures"))
        assertEquals("true", attr("canRequestFilterKeyEvents"))
    }

    @Test fun hostEventsCannotEraseEvidenceOfOtherAppsOrInventHistory() {
        fun overlay(previous: String?) = startupEventPackage(previous, host, false, host, "android.widget.FrameLayout")
        assertNull(overlay(null))
        assertNull(startupEventPackage(null, host, true, host, ".MainActivity"))
        assertNull(startupEventPackage(null, host, false, game, "android.view.View"))
        val event = startupEventPackage(null, host, false, game, ".MainActivity")
        assertEquals(game, overlay(event))
        val other = startupEventPackage(event, host, false, "com.android.settings", ".Settings")
        assertEquals("<other>", other)
        assertEquals(other, overlay(other))
        assertEquals(other, startupEventPackage(other, host, false, null, null))
        assertEquals(game, startupEventPackage(other, host, false, game, ".MainActivity"))
        assertEquals("", accessibilityWindowIdentity("", host, false, game, "android.view.View"))
    }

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
