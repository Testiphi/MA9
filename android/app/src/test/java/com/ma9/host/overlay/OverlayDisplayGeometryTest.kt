package com.ma9.host.overlay

import com.ma9.host.capture.DisplayGeometryResolver
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OverlayDisplayGeometryTest {
    @Test fun overlayFontScalePreservesNormalTextAndCapsAccessibilityExtremes() {
        for (value in listOf(.85f, .95f, 1f, 1.1f, 1.15f)) assertEquals(value, overlayFontScale(value), 0f)
        for (large in listOf(1.25f, 1.5f, 2f)) assertEquals(1.15f, overlayFontScale(large), 0f)
        assertEquals(.85f, overlayFontScale(.7f), 0f)
    }

    @Test fun toolsStackWhenCappedLabelsStillExceedTheRow() {
        val labels = listOf(70, 98).map { (it * overlayFontScale(1.5f)).toInt() + 34 }
        assertTrue(OverlayDisplayGeometry.stackButtons(260, labels, 6))
        assertFalse(OverlayDisplayGeometry.stackButtons(300, labels, 6))
    }

    @Test fun telemetryFitsBothSafeZonesAtEveryDensity() {
        for ((w, h) in listOf(1280 to 802, 1920 to 1080, 3040 to 1904, 2800 to 1260)) {
            for (dpi in listOf(160, 320, 560)) {
                val display = OverlayDisplayGeometry.DisplayBounds(w, h, dpi, safeLeft = 90)
                val menu = OverlayDisplayGeometry.telemetry(display, false)
                assertTrue(menu.x >= .135 * w && menu.x + menu.width <= .315 * w)
                assertTrue(menu.y >= .006 * h && menu.y + menu.height <= .044 * h)
                val race = OverlayDisplayGeometry.telemetry(display, true)
                assertTrue(race.x >= .015 * w && race.x + race.width <= .28 * w)
                assertTrue(race.y >= .82 * h && race.y + race.height <= .95 * h)
                assertTrue(race.width > 0 && menu.height > 0)
            }
        }
    }

    @Test fun efficiencyExcludesSuspensionAndCountsOnlyThisRun() {
        val info = RunInfo("多人游戏", 6, 1000)
        info.races = 2
        info.settle(4200, 30000, 151000)
        assertEquals("第2/6局", info.round())
        assertEquals("+4200 · 12.6万/时 · 02:00", info.totals(30000, 151000))
    }

    @Test fun actionRowsUseMeasuredWidthsIncludingGapsAtLargeFontAndDisplaySizes() {
        for (density in listOf(3.5f, 4f, 5f)) {
            val gap = (6 * density).toInt()
            val available = (260 * density).toInt()
            for (scale in listOf(1.25f, 1.5f)) {
                val widths = List(3) { ((60 * scale + 20) * density).toInt() }
                assertTrue(OverlayDisplayGeometry.stackButtons(available, widths, gap))
                assertFalse(OverlayDisplayGeometry.stackButtons(widths.sum() + 2 * gap, widths, gap))
                assertTrue(OverlayDisplayGeometry.stackButtons(widths.sum() + 2 * gap - 1, widths, gap))
            }
        }
    }

    @Test
    fun dockBallTracksLiveDpiInBothDirectionsWithoutMovingOffTheSavedEdge() {
        val screen = OverlayDisplayGeometry.DisplayBounds(3040, 1904, 240, safeRight = 32)
        for ((dpi, px) in listOf(240 to 60, 480 to 120, 440 to 110, 240 to 60)) {
            val display = screen.copy(densityDpi = dpi)
            val rect = OverlayDisplayGeometry.computeBallRect(display, onRightEdge = true, yRatio = 0.5f)
            assertEquals(px, rect.width)
            assertEquals(px, rect.height)
            assertEquals(3040 - 32 - display.dp(6f), rect.x + rect.width)
            assertEquals(952, rect.y)
        }
    }

    @Test
    fun bannerFitsTheCenterStripAcrossAspectRatiosAndInsets() {
        for (d in listOf(
            OverlayDisplayGeometry.DisplayBounds(1600, 900, 240),
            OverlayDisplayGeometry.DisplayBounds(1280, 802, 320),
            OverlayDisplayGeometry.DisplayBounds(3040, 1904, 440),
            OverlayDisplayGeometry.DisplayBounds(1600, 720, 320, safeLeft = 59),
            OverlayDisplayGeometry.DisplayBounds(1584, 720, 440, safeRight = 81),
            OverlayDisplayGeometry.DisplayBounds(2800, 1260, 560, safeLeft = 136),
        )) {
            val rect = OverlayDisplayGeometry.actionBanner(d)
            assertEquals(minOf(d.dp(280f), (d.widthPx * .34f).toInt()), rect.width)
            assertEquals((d.widthPx - rect.width) / 2, rect.x)
            assertTrue(rect.x >= (d.widthPx * .33f).toInt())
            assertTrue(rect.x + rect.width <= d.widthPx * .67f)
            assertTrue(rect.x >= d.safeLeft && rect.x + rect.width <= d.widthPx - d.safeRight)
            assertEquals(maxOf(d.dp(34f), (d.heightPx * .078f).toInt()), rect.y)
            assertEquals(d.dp(24f), rect.height)
        }
        val portrait = OverlayDisplayGeometry.DisplayBounds(1260, 2800, 560)
        assertEquals(portrait.dp(56f), OverlayDisplayGeometry.actionBanner(portrait).y)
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

        // Drag across the full landscape width after a portrait start.
        val ball = landscape.dp(40f)
        val (dragX, dragY) = OverlayDisplayGeometry.clampToScreen(landscape, 3000, 900, ball, ball)
        val expectedMaxX = 2800 - ball - landscape.dp(4f)
        assertEquals(expectedMaxX, dragX)
        assertTrue("Ball must freely drag into right half (>1260px), got $dragX", dragX > 1800)
        assertEquals(900, dragY)

        // Dragging beyond bottom edge clamps inside 1260px height (not stale 2800px height!)
        val (_, clampedBottomY) = OverlayDisplayGeometry.clampToScreen(landscape, 800, 2400, ball, ball)
        assertEquals(1260 - ball - landscape.dp(4f), clampedBottomY)
    }

    @Test
    fun dockBallRepositionsCleanlyAcrossPortraitLandscapeTransitions() {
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
