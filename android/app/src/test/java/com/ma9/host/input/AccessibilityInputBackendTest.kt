package com.ma9.host.input

import android.view.accessibility.AccessibilityWindowInfo
import com.ma9.host.capture.CaptureGeometry
import com.ma9.host.capture.DisplayGeometryResolver
import org.junit.Assert.*
import org.junit.Test
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

class AccessibilityInputBackendTest {
    private val game = BoundGameClient.HUAWEI_GAME
    private val host = "com.ma9.host"
    private val app = AccessibilityWindowInfo.TYPE_APPLICATION

    @Test fun serviceConfigEnablesWindowLookupAndPreservesGestureAndStopCapabilities() {
        val config = listOf(".", "app", "android/app")
            .map { File(it, "src/main/res/xml/accessibility_service_config.xml") }.first { it.isFile }
        val service = DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }
            .newDocumentBuilder().parse(config).documentElement
        fun attr(name: String) = service.getAttributeNS("http://schemas.android.com/apk/res/android", name)
        assertEquals("accessibility-service", service.tagName)
        assertEquals(setOf("flagRequestFilterKeyEvents", "flagRetrieveInteractiveWindows"),
            attr("accessibilityFlags").split('|').toSet())
        assertEquals("typeWindowStateChanged", attr("accessibilityEventTypes"))
        val enabled = (0 until service.attributes.length).map { service.attributes.item(it).localName }
            .filter { it.startsWith("can") && attr(it) == "true" }.toSet()
        assertEquals(setOf("canPerformGestures", "canRequestFilterKeyEvents", "canRetrieveWindowContent"), enabled)
    }

    @Test fun topApplicationWinsOverOverlayImeAndStaleEvents() {
        val layers = listOf(
            AccessibilityWindowInfo.TYPE_SYSTEM to { error("status bar") },
            AccessibilityWindowInfo.TYPE_INPUT_METHOD to { error("keyboard") },
            app to { host }, app to { game }, app to { error("behind foreground") },
        )
        for (cached in listOf("", host, "com.aligames.kuang.kybc.vivo")) {
            assertEquals(game, startupApplication(host, cached, layers.asSequence()) { error("already resolved") })
        }
        val desktop = sequenceOf(app to { "com.android.launcher3" }, app to { game })
        assertNull(startupApplication(host, game, desktop) { error("desktop overrides stale game") })
    }

    @Test fun activeRootComplementsEventsWithoutTrustingHostOrForeignPackages() {
        assertEquals(game, startupApplication(host, "", emptySequence()) { game })
        assertEquals(game, startupApplication(host, game, emptySequence()) { host })
        assertEquals("", startupApplication(host, host, emptySequence()) { null })
        assertNull(startupApplication(host, game, emptySequence()) { "com.android.settings" })
        val event = startupEventPackage("", host, false, game, "android.view.View")
        assertEquals(game, event)
        assertEquals(game, startupEventPackage(event, host, false, host, "android.widget.FrameLayout"))
        assertEquals("", startupEventPackage(event, host, true, host, ".MainActivity"))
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
