package com.ma9.host.capture

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DisplayGeometryResolverTest {

    @Test fun frameIdentityIncludesCutoutDensityAndOrientationAndRejectsOldEdges() {
        val frame = DisplayGeometryResolver.ResolvedDisplayGeometry(2800, 1260, 560, 1, 1600, 720, 78, 0)
        assertTrue(frame.containsInput(1599, 719))
        assertFalse(frame.containsInput(1600, 360))
        assertFalse(frame.containsInput(200, -1))
        assertFalse(frame.copy(captureWidth = 1280).containsInput(1440, 410))
        assertFalse(frame.copy(displayWidth = 1260, displayHeight = 2800).containsInput(100, 100))
        assertFalse(frame == frame.copy(displayDpi = 480))
        assertFalse(frame == frame.copy(safeInsetLeft720p = 0))
        assertFalse(frame == frame.copy(safeInsetRight720p = 78))
        assertFalse(frame == frame.copy(rotation = 3))
    }

    @Test
    fun portraitToLandscapeToPortraitRoundTripHasZeroLagEvenWithStaleServiceBounds() {
        // Real 20:9 portrait-natural phone: physical mode 1260x2800, 108px top punch-hole camera.
        val portraitCutout = DisplayGeometryResolver.RawCutoutInsets(top = 108)
        val landscapeLeftCutout = DisplayGeometryResolver.RawCutoutInsets(left = 108)

        // Step 1: Initial portrait (ROTATION_0) when floating overlay starts.
        val step1 = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_0,
                modeWidth = 1260,
                modeHeight = 2800,
                realWidth = 1260,
                realHeight = 2800,
                maxBoundsWidth = 1260,
                maxBoundsHeight = 2800,
                densityDpi = 480,
                cutout = portraitCutout,
            )
        )
        assertEquals(1260, step1.displayWidth)
        assertEquals(2800, step1.displayHeight)
        assertEquals(720, step1.captureWidth)
        assertEquals(1600, step1.captureHeight)
        assertEquals(DisplayGeometryResolver.ROTATION_0, step1.rotation)
        assertEquals(0, step1.safeInsetLeft720p)
        assertEquals(0, step1.safeInsetRight720p)

        // Step 2a: Game rotates to landscape (ROTATION_90) while Service bounds & cutout still lag in portrait!
        val step2Stale = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_90,
                modeWidth = 1260,
                modeHeight = 2800,
                realWidth = 1260,      // lagged
                realHeight = 2800,     // lagged
                maxBoundsWidth = 1260, // lagged Service WindowMetrics
                maxBoundsHeight = 2800,
                densityDpi = 480,
                cutout = portraitCutout, // lagged portrait top=108
            )
        )
        assertEquals(2800, step2Stale.displayWidth)
        assertEquals(1260, step2Stale.displayHeight)
        assertEquals(1600, step2Stale.captureWidth)
        assertEquals(720, step2Stale.captureHeight)
        assertEquals(DisplayGeometryResolver.ROTATION_90, step2Stale.rotation)
        // 108 * 1600 / 2800 = 61.714 -> 62px on 1600x720 canvas
        assertEquals(62, step2Stale.safeInsetLeft720p)
        assertEquals(0, step2Stale.safeInsetRight720p)
        assertTrue(
            DisplayGeometryResolver.needsReconfigure(
                step1.displayWidth, step1.displayHeight, step1.rotation, step2Stale
            )
        )

        // Step 2b: Steady-state landscape once display.cutout & realSize catch up -> identical geometry, no reconfigure.
        val step2Steady = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_90,
                modeWidth = 1260,
                modeHeight = 2800,
                realWidth = 2800,
                realHeight = 1260,
                maxBoundsWidth = 2800,
                maxBoundsHeight = 1260,
                densityDpi = 480,
                cutout = landscapeLeftCutout,
            )
        )
        assertEquals(step2Stale, step2Steady)
        assertFalse(
            DisplayGeometryResolver.needsReconfigure(
                step2Stale.displayWidth, step2Stale.displayHeight, step2Stale.rotation, step2Steady
            )
        )

        // Step 3: Return to portrait (ROTATION_0) while Service bounds & cutout still lag in landscape!
        val step3BackToPortrait = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_0,
                modeWidth = 1260,
                modeHeight = 2800,
                realWidth = 2800,      // lagged
                realHeight = 1260,     // lagged
                maxBoundsWidth = 2800, // lagged
                maxBoundsHeight = 1260,
                densityDpi = 480,
                cutout = landscapeLeftCutout,
            )
        )
        assertEquals(1260, step3BackToPortrait.displayWidth)
        assertEquals(2800, step3BackToPortrait.displayHeight)
        assertEquals(720, step3BackToPortrait.captureWidth)
        assertEquals(1600, step3BackToPortrait.captureHeight)
        assertEquals(DisplayGeometryResolver.ROTATION_0, step3BackToPortrait.rotation)
        assertEquals(0, step3BackToPortrait.safeInsetLeft720p)
        assertEquals(0, step3BackToPortrait.safeInsetRight720p)
        assertTrue(
            DisplayGeometryResolver.needsReconfigure(
                step2Steady.displayWidth, step2Steady.displayHeight, step2Steady.rotation, step3BackToPortrait
            )
        )
    }

    @Test
    fun reverseLandscapeRotation270MapsCutoutToRightEdge() {
        val portraitCutout = DisplayGeometryResolver.RawCutoutInsets(top = 108)
        val landscapeRightCutout = DisplayGeometryResolver.RawCutoutInsets(right = 108)

        val lagged = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_270,
                modeWidth = 1260,
                modeHeight = 2800,
                realWidth = 1260,
                realHeight = 2800,
                cutout = portraitCutout,
            )
        )
        val live = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_270,
                modeWidth = 1260,
                modeHeight = 2800,
                realWidth = 2800,
                realHeight = 1260,
                cutout = landscapeRightCutout,
            )
        )
        assertEquals(2800, lagged.displayWidth)
        assertEquals(1260, lagged.displayHeight)
        assertEquals(0, lagged.safeInsetLeft720p)
        assertEquals(62, lagged.safeInsetRight720p)
        assertEquals(lagged, live)
    }

    @Test
    fun landscapeNaturalTabletAndEmulatorPreserveOrientationAndTopCutoutIsNotRotated() {
        // Landscape-natural 16:10 tablet (3040x1904 at ROTATION_0) with optional top bezel inset.
        val tablet = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_0,
                modeWidth = 3040,
                modeHeight = 1904,
                realWidth = 3040,
                realHeight = 1904,
                densityDpi = 400,
                cutout = DisplayGeometryResolver.RawCutoutInsets(top = 48),
            )
        )
        assertEquals(3040, tablet.displayWidth)
        assertEquals(1904, tablet.displayHeight)
        assertEquals(1280, tablet.captureWidth)
        assertEquals(802, tablet.captureHeight)
        assertEquals(0, tablet.safeInsetLeft720p)
        assertEquals(0, tablet.safeInsetRight720p)

        // Landscape-natural 16:9 emulator (1600x900 at ROTATION_0) rotated to portrait (ROTATION_90).
        val emuPortrait = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_90,
                modeWidth = 1600,
                modeHeight = 900,
                realWidth = 1600, // lagged
                realHeight = 900, // lagged
                densityDpi = 240,
            )
        )
        assertEquals(900, emuPortrait.displayWidth)
        assertEquals(1600, emuPortrait.displayHeight)
        assertEquals(720, emuPortrait.captureWidth)
        assertEquals(1280, emuPortrait.captureHeight)
    }

    @Test
    fun wmSizeOverrideAndModeFallbackStillRespectLiveRotation() {
        // Physical panel 1260x2800 with `wm size 1080x2400` override; DEFAULT_DISPLAY reports atomic 2400x1080 at ROTATION_90.
        val overridden = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_90,
                modeWidth = 1260,
                modeHeight = 2800,
                realWidth = 2400,
                realHeight = 1080,
                cutout = DisplayGeometryResolver.RawCutoutInsets(left = 90),
            )
        )
        assertEquals(2400, overridden.displayWidth)
        assertEquals(1080, overridden.displayHeight)
        assertEquals(1600, overridden.captureWidth)
        assertEquals(720, overridden.captureHeight)
        // 90 * 1600 / 2400 = 60
        assertEquals(60, overridden.safeInsetLeft720p)
        assertEquals(0, overridden.safeInsetRight720p)

        // Fallback to Display.Mode when realSize & maxBounds are unavailable (0x0).
        val modeOnly = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_90,
                modeWidth = 1260,
                modeHeight = 2800,
                densityDpi = 0,
            )
        )
        assertEquals(2800, modeOnly.displayWidth)
        assertEquals(1260, modeOnly.displayHeight)
        assertEquals(320, modeOnly.displayDpi)
        assertEquals(1600, modeOnly.captureWidth)
        assertEquals(720, modeOnly.captureHeight)
    }

    @Test
    fun crossOrientationWmSizeOverrideTrustsAtomicRealSizeWithoutFlipping() {
        // Landscape-natural emulator/cloud phone (1600x900) overridden via `wm size 1080x2400`
        // running a landscape game at ROTATION_90 where DEFAULT_DISPLAY reports atomic 2400x1080.
        val landscapeGame = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_90,
                modeWidth = 1600,
                modeHeight = 900,
                realWidth = 2400,
                realHeight = 1080,
                densityDpi = 420,
                cutout = DisplayGeometryResolver.RawCutoutInsets(top = 48),
            )
        )
        assertEquals(2400, landscapeGame.displayWidth)
        assertEquals(1080, landscapeGame.displayHeight)
        assertEquals(1600, landscapeGame.captureWidth)
        assertEquals(720, landscapeGame.captureHeight)
        // Must not misclassify landscape-base panel as portrait-base or rotate top cutout into left inset.
        assertEquals(0, landscapeGame.safeInsetLeft720p)
        assertEquals(0, landscapeGame.safeInsetRight720p)

        // Same overridden device in portrait (ROTATION_0) reporting atomic 1080x2400.
        val portraitLauncher = DisplayGeometryResolver.resolve(
            DisplayGeometryResolver.RawDisplaySnapshot(
                rotation = DisplayGeometryResolver.ROTATION_0,
                modeWidth = 1600,
                modeHeight = 900,
                realWidth = 1080,
                realHeight = 2400,
                densityDpi = 420,
            )
        )
        assertEquals(1080, portraitLauncher.displayWidth)
        assertEquals(2400, portraitLauncher.displayHeight)
        assertEquals(720, portraitLauncher.captureWidth)
        assertEquals(1600, portraitLauncher.captureHeight)
        assertEquals(0, portraitLauncher.safeInsetLeft720p)
        assertEquals(0, portraitLauncher.safeInsetRight720p)
    }
}
