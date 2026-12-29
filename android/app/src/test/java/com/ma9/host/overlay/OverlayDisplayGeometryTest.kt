package com.ma9.host.overlay

import com.ma9.host.capture.DisplayGeometryResolver
import com.ma9.host.runtime.HostRunState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OverlayDisplayGeometryTest {

    @Test
    fun storedPillAvoidsTopCenterWhenRunningPausedOrWaitingEvenWithoutAnExpandedPanel() {
        for ((w, h, dpi) in listOf(Triple(2800, 1260, 560), Triple(3040, 1904, 440),
                Triple(1600, 720, 320), Triple(1280, 802, 240), Triple(1600, 900, 320),
                Triple(1570, 720, 440), Triple(1584, 720, 560))) {
            val display = OverlayDisplayGeometry.DisplayBounds(w, h, dpi)
            val pw = display.dp(224f)
            val ph = display.dp(36f)
            val saved = w / 4 to h / 11
            val (x, y) = OverlayDisplayGeometry.resolvePillPosition(display, saved, pw, ph)
            fun place(s: HostRunState, l: Int = x, t: Int = y, width: Int = pw) =
                OverlayDisplayGeometry.pillForState(display, s, l, t, width, ph)
            assertEquals(saved, place(HostRunState.IDLE))
            assertEquals(saved, place(HostRunState.STOPPED))
            for (state in listOf(HostRunState.RUNNING, HostRunState.PAUSED, HostRunState.WAITING_INPUT)) {
                // A saved position crossing both the title and race counter needs the edge ball.
                assertEquals(null, place(state))
                for (top in listOf(0, y, (h * .19f).toInt(), h / 4, (h * .38f).toInt() - 1, h * 7 / 10)) {
                    assertEquals(null, place(state, t = top))
                    assertEquals(null, OverlayDisplayGeometry.preferredPill(display, state, x, top, pw, ph))
                }
                assertEquals(x to h / 2, place(state, t = h / 2))
                assertEquals(null, place(state, l = w * 7 / 10, width = w / 5))
                assertEquals(null, place(state, width = w * 36 / 100))
            }
        }
        val portrait = OverlayDisplayGeometry.DisplayBounds(1260, 2800, 560)
        assertEquals(320 to 160, OverlayDisplayGeometry.pillForState(portrait, HostRunState.RUNNING, 320, 160, 760, 120))
    }

    @Test
    fun raceHudAndTouchZonesUseTheEntireClampedPill() {
        val display = OverlayDisplayGeometry.DisplayBounds(2000, 1000, 320)
        for (state in listOf(HostRunState.RUNNING, HostRunState.PAUSED, HostRunState.WAITING_INPUT)) {
            fun race(x: Int, y: Int) = OverlayDisplayGeometry.preferredPill(
                display, state, x, y, 400, 80, raceInFlight = true,
            )
            assertEquals(null, race(100, 159))
            assertEquals(100 to 160, race(100, 160))
            assertEquals(640 to 100, race(640, 100))
            assertEquals(960 to 100, race(960, 100))
            assertEquals(null, race(961, 239))
            assertEquals(1500 to 240, race(1500, 240))
            assertEquals(500 to 340, race(500, 340))
            assertEquals(null, race(500, 341))
            fun lobby(y: Int) = OverlayDisplayGeometry.preferredPill(display, state, 500, y, 400, 80)
            assertEquals(500 to 380, lobby(380))
            assertEquals(500 to 640, lobby(640))
            assertEquals(null, lobby(641))
        }
    }

    @Test
    fun bothDockEdgesAndDragLimitsRespectAsymmetricInsets() {
        for (inset in listOf(59, 81, 136)) {
            for (right in listOf(false, true)) {
                val d = OverlayDisplayGeometry.DisplayBounds(1584, 720, 440,
                    safeLeft = if (right) 0 else inset, safeRight = if (right) inset else 0)
                val ball = d.dp(40f)
                val expected = if (right) d.widthPx - inset - d.dp(6f) - ball else inset + d.dp(6f)
                val dragX = if (right) 2000 else -100
                assertEquals(expected, OverlayDisplayGeometry.computeBallPosition(d, right).first)
                val snap = OverlayDisplayGeometry.snapBallOnRelease(d, dragX, 350, ball, ball)
                assertEquals(expected, snap.first)
                assertEquals(right, snap.third.first)
                for (width in listOf(ball, d.dp(240f))) {
                    val edge = if (right) d.widthPx - inset - d.dp(4f) - width else inset + d.dp(4f)
                    assertEquals(edge, OverlayDisplayGeometry.clampToScreen(d, dragX, 350, width, ball).first)
                }
            }
        }
    }

    @Test
    fun tabletPillThatMissesTheTitleButCoversTheProgressSignUsesTheBall() {
        val y700 = OverlayDisplayGeometry.DisplayBounds(3040, 1904, 440)
        // Measured top-left pill covered x=225..254 on the 1280x802 canvas.
        val position = 538 to 156
        for (state in listOf(HostRunState.RUNNING, HostRunState.PAUSED, HostRunState.WAITING_INPUT)) {
            assertEquals(null, OverlayDisplayGeometry.pillForState(y700, state, 538, 156, 454, 84))
        }
        assertEquals(position, OverlayDisplayGeometry.pillForState(y700, HostRunState.IDLE, 538, 156, 454, 84))
    }

    @Test
    fun vivoV2507APortraitToLandscapeAt560DpiAvoidsTruncationAndHalfScreenWall() {
        // vivo V2507A (Android 16): physical panel 1260x2800 @ 560dpi (density = 3.5, 360dp x 800dp).
        // Step 1: Floating overlay launches while phone is in portrait (ROTATION_0).
        val portraitResolved = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_0,
                modeWidth = 1260,
                modeHeight = 2800,
                realWidth = 1260,
                realHeight = 2800,
                maxBoundsWidth = 1260,
                maxBoundsHeight = 2800,
                densityDpi = 560,
            ),
        )
        val portrait = OverlayDisplayGeometry.fromResolved(portraitResolved)
        assertFalse(portrait.isLandscape)
        assertEquals(3.5f, portrait.density, 0.001f)
        assertEquals(360f, portrait.widthDp, 0.01f)
        assertEquals(800f, portrait.heightDp, 0.01f)

        val portraitRect = OverlayDisplayGeometry.computeExpandedRect(portrait)
        assertFalse(portraitRect.isLandscape)
        assertFalse(portraitRect.compactChrome)
        assertTrue(portraitRect.width <= portrait.widthPx - portrait.dp(16f))
        assertTrue(portraitRect.height <= portrait.heightPx - portrait.dp(16f))

        // Step 2: User switches into landscape game (ROTATION_90) while Service WindowMetrics/realSize
        // still lag in portrait 1260x2800! DisplayGeometryResolver must reconcile live 2800x1260 immediately.
        val landscapeResolved = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_90,
                modeWidth = 1260,
                modeHeight = 2800,
                realWidth = 1260,      // lagged portrait realSize
                realHeight = 2800,     // lagged portrait realSize
                maxBoundsWidth = 1260, // lagged Service WindowMetrics
                maxBoundsHeight = 2800,
                densityDpi = 560,
            ),
        )
        val landscape = OverlayDisplayGeometry.fromResolved(landscapeResolved)
        assertTrue(landscape.isLandscape)
        assertEquals(2800, landscape.widthPx)
        assertEquals(1260, landscape.heightPx)
        assertEquals(560, landscape.densityDpi)
        assertEquals(800f, landscape.widthDp, 0.01f)
        assertEquals(360f, landscape.heightDp, 0.01f)

        // Expanded panel on 360dp-tall landscape MUST strictly fit within sh - dp(16f) = 1204px
        // (regression check: previously computed portrait 2100px height and clipped 840px off bottom!)
        val (pw, ph) = OverlayDisplayGeometry.computeExpandedSize(landscape)
        val margin16 = landscape.dp(16f) // 56px
        assertEquals(56, margin16)
        assertTrue("Landscape width $pw must fit within ${2800 - margin16}", pw <= 2800 - margin16)
        assertTrue("Landscape height $ph must strictly fit within ${1260 - margin16}", ph <= 1260 - margin16)
        assertTrue("Landscape height $ph should remain usable (>= 1000px)", ph >= 1000)

        val landRect = OverlayDisplayGeometry.computeExpandedRect(landscape)
        assertTrue(landRect.isLandscape)
        assertTrue("360dp-tall landscape must enable compactChrome so footer stays 100% visible", landRect.compactChrome)
        assertTrue(landRect.x >= landscape.dp(8f))
        assertTrue(landRect.y >= landscape.dp(8f))
        assertTrue(landRect.x + landRect.width <= landscape.widthPx - landscape.dp(8f))
        assertTrue(landRect.y + landRect.height <= landscape.heightPx - landscape.dp(8f))

        // Dragging pill across full 2800px width must NOT hit an invisible x<=1260 half-screen wall!
        val pillW = landscape.dp(200f) // 700px
        val pillH = landscape.dp(36f)  // 126px
        val (dragX, dragY) = OverlayDisplayGeometry.clampToScreen(landscape, x = 2300, y = 900, viewW = pillW, viewH = pillH)
        val expectedMaxX = 2800 - pillW - landscape.dp(4f) // 2086px
        assertEquals(expectedMaxX, dragX)
        assertTrue("Pill must freely drag into right half (>1260px), got $dragX", dragX > 1800)
        assertEquals(900, dragY)

        // Dragging beyond bottom edge clamps inside 1260px height (not stale 2800px height!)
        val (_, clampedBottomY) = OverlayDisplayGeometry.clampToScreen(landscape, x = 800, y = 2400, viewW = pillW, viewH = pillH)
        assertEquals(1260 - pillH - landscape.dp(4f), clampedBottomY)
    }

    @Test
    fun defaultPillLeavesTheRewardTitleClearAndPreservesManualPlacement() {
        for ((w, h, dpi) in listOf(Triple(1600, 900, 240), Triple(2800, 1260, 560), Triple(3040, 1904, 440))) {
            val display = OverlayDisplayGeometry.DisplayBounds(w, h, dpi)
            for (dp in listOf(160f, 200f, 240f)) {
                val width = display.dp(dp)
                val p = OverlayDisplayGeometry.resolvePillPosition(display, null, width)
                assertTrue(p.first >= display.dp(12f))
                assertTrue(p.first + width <= w * .4f)
                val moved = w / 2 to h / 2
                assertEquals(moved, OverlayDisplayGeometry.resolvePillPosition(display, moved, width))
            }
        }
    }

    @Test
    fun dockBallAndPillRepositionCleanlyAcrossPortraitLandscapeTransitions() {
        val landscape = OverlayDisplayGeometry.DisplayBounds(
            widthPx = 2800,
            heightPx = 1260,
            densityDpi = 560,
            rotation = DisplayGeometryResolver.ROTATION_90,
        )

        // Right-edge dock ball must snap to right edge of 2800px display, not 1260px portrait width.
        val ballPx = landscape.dp(40f) // 140px
        val (bx, by) = OverlayDisplayGeometry.computeBallPosition(
            display = landscape,
            onRightEdge = true,
            yRatio = 0.24f,
            ballSizePx = ballPx,
        )
        assertEquals(2800 - ballPx - landscape.dp(6f), bx)
        assertTrue(bx > 2500)
        assertTrue(by in landscape.dp(44f)..(1260 - ballPx - landscape.dp(24f)))

        // Releasing dragged ball in right half snaps to right edge and computes landscape Y ratio.
        val (snapX, snapY, meta) = OverlayDisplayGeometry.snapBallOnRelease(
            display = landscape,
            currentX = 2100,
            currentY = 630,
            ballW = ballPx,
            ballH = ballPx,
        )
        assertTrue(meta.first)
        assertEquals(2800 - ballPx - landscape.dp(6f), snapX)
        assertEquals(630, snapY)
        assertEquals(0.5f, meta.second, 0.01f)

        // Default landscape pill lands in safe upper-left-center gap inside 2800x1260.
        val (px, py) = OverlayDisplayGeometry.resolvePillPosition(landscape, savedForOrientation = null)
        assertTrue(px in landscape.dp(12f)..(2800 - landscape.dp(240f)))
        assertTrue(py in landscape.dp(36f)..(1260 - landscape.dp(36f)))

        // Stale out-of-bounds saved position (e.g., portrait y=2200) is safely clamped into 1260px height.
        val (_, clampedSavedY) = OverlayDisplayGeometry.resolvePillPosition(
            landscape,
            savedForOrientation = 100 to 2200,
        )
        assertTrue(clampedSavedY <= 1260 - landscape.dp(36f) - landscape.dp(4f))
    }

    @Test
    fun defaultLandscapeBallAvoidsTheUpperRightRewardArea() {
        val displays = listOf(
            OverlayDisplayGeometry.DisplayBounds(2800, 1260, 560),
            OverlayDisplayGeometry.DisplayBounds(1600, 900, 240),
            OverlayDisplayGeometry.DisplayBounds(1600, 1000, 240),
        )

        for (display in displays) {
            val fresh = OverlayDisplayGeometry.computeBallPosition(display, onRightEdge = true)
            val legacy = OverlayDisplayGeometry.computeBallPosition(
                display,
                onRightEdge = true,
                yRatio = OverlayDisplayGeometry.legacySavedBallYRatio(onRightEdge = true, yRatio = 0.24f),
            )

            assertEquals(display.widthPx - display.dp(40f) - display.dp(6f), fresh.first)
            assertEquals((display.heightPx * 0.48f).toInt(), fresh.second)
            assertEquals(fresh, legacy)
        }
    }

    @Test
    fun portraitDefaultAndDeliberatelySavedBallPositionsRetainTheirHeight() {
        val portrait = OverlayDisplayGeometry.DisplayBounds(1260, 2800, 560)
        val landscape = OverlayDisplayGeometry.DisplayBounds(2800, 1260, 560)

        assertEquals(672, OverlayDisplayGeometry.computeBallPosition(portrait, true).second)
        assertEquals(0.24f, OverlayDisplayGeometry.legacySavedBallYRatio(false, 0.24f))
        assertEquals(0.50f, OverlayDisplayGeometry.legacySavedBallYRatio(true, 0.50f))
        assertEquals(302, OverlayDisplayGeometry.computeBallPosition(landscape, true, yRatio = 0.24f).second)
    }

    @Test
    fun expandedSizeNeverExceedsViewportMinus16DpAcrossDiverseFormFactors() {
        val cases = listOf(
            // vivo V2507A landscape & portrait
            OverlayDisplayGeometry.DisplayBounds(2800, 1260, 560, DisplayGeometryResolver.ROTATION_90),
            OverlayDisplayGeometry.DisplayBounds(1260, 2800, 560, DisplayGeometryResolver.ROTATION_0),
            // Ultra-short landscape (300dp tall)
            OverlayDisplayGeometry.DisplayBounds(1920, 900, 480, DisplayGeometryResolver.ROTATION_90),
            // Standard 20:9 1080p phone
            OverlayDisplayGeometry.DisplayBounds(2400, 1080, 440, DisplayGeometryResolver.ROTATION_90),
            // 16:10 tablet
            OverlayDisplayGeometry.DisplayBounds(3040, 1904, 400, DisplayGeometryResolver.ROTATION_0),
            // 16:9 emulator
            OverlayDisplayGeometry.DisplayBounds(1600, 900, 240, DisplayGeometryResolver.ROTATION_0),
        )

        for (d in cases) {
            val rect = OverlayDisplayGeometry.computeExpandedRect(d)
            val margin16 = d.dp(16f)
            assertTrue("Width ${rect.width} exceeded max for $d", rect.width <= d.widthPx - margin16)
            assertTrue("Height ${rect.height} exceeded max for $d", rect.height <= d.heightPx - margin16)
            assertTrue("Right edge clipped for $d", rect.x + rect.width <= d.widthPx - d.dp(8f))
            assertTrue("Bottom edge clipped for $d", rect.y + rect.height <= d.heightPx - d.dp(8f))
            assertTrue("Left edge clipped for $d", rect.x >= d.dp(8f))
            assertTrue("Top edge clipped for $d", rect.y >= d.dp(8f))
        }
    }
}
