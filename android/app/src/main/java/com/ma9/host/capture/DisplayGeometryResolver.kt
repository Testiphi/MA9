package com.ma9.host.capture

/**
 * Pure JVM-testable physical display geometry and DisplayCutout resolver for [ScreenCaptureManager].
 *
 * Reconciles live [android.view.Display.getRotation] from `DisplayManager.getDisplay(DEFAULT_DISPLAY)`
 * with physical `Display.Mode`, `getRealSize`, `WindowMetrics.bounds`, and `DisplayCutout` so that
 * non-UI `Service` contexts on Android 12-15 OEM ROMs or multi-virtual-display cloud phones never lag
 * behind portrait <-> landscape orientation transitions.
 */
internal object DisplayGeometryResolver {

    // Mirrors android.view.Surface.ROTATION_* so JVM unit tests run without Android framework stubs.
    const val ROTATION_0 = 0
    const val ROTATION_90 = 1
    const val ROTATION_180 = 2
    const val ROTATION_270 = 3

    private const val DEFAULT_DPI = 320

    data class RawCutoutInsets(
        val left: Int = 0,
        val top: Int = 0,
        val right: Int = 0,
        val bottom: Int = 0,
    ) {
        val isEmpty: Boolean
            get() = left <= 0 && top <= 0 && right <= 0 && bottom <= 0
    }

    data class RawDisplaySnapshot(
        val rotation: Int,
        val modeWidth: Int = 0,
        val modeHeight: Int = 0,
        val realWidth: Int = 0,
        val realHeight: Int = 0,
        val maxBoundsWidth: Int = 0,
        val maxBoundsHeight: Int = 0,
        val densityDpi: Int = DEFAULT_DPI,
        val cutout: RawCutoutInsets? = null,
        val cutoutIsNaturalFallback: Boolean = false,
    )

    data class ResolvedDisplayGeometry(
        val displayWidth: Int,
        val displayHeight: Int,
        val displayDpi: Int,
        val rotation: Int,
        val captureWidth: Int,
        val captureHeight: Int,
        val safeInsetLeft720p: Int,
        val safeInsetRight720p: Int,
    ) {
        fun refreshLandscape(
            active: Boolean,
            current: ResolvedDisplayGeometry?,
            reconfigure: (ResolvedDisplayGeometry) -> Unit,
        ): Boolean {
            if (displayWidth <= displayHeight) return false
            if (!active) return true
            if (current != this) reconfigure(this)
            return captureWidth > captureHeight
        }

        /** Reject coordinates from another frame before any conversion can clamp them to the edge. */
        fun containsInput(x: Int, y: Int): Boolean =
            displayWidth > displayHeight && captureWidth > captureHeight &&
                x in 0 until captureWidth && y in 0 until captureHeight
    }

    fun resolve(snapshot: RawDisplaySnapshot): ResolvedDisplayGeometry {
        val normRotation = ((snapshot.rotation % 4) + 4) % 4
        val isQuarterTurn = normRotation == ROTATION_90 || normRotation == ROTATION_270
        val hasMode = snapshot.modeWidth > 0 && snapshot.modeHeight > 0

        // Prefer DEFAULT_DISPLAY real size (preserves wm size overrides), then DEFAULT_DISPLAY
        // WindowContext maximumWindowMetrics, then physical Display.Mode rotated by live rotation.
        val rawPair: Pair<Int, Int> = when {
            snapshot.realWidth > 0 && snapshot.realHeight > 0 ->
                snapshot.realWidth to snapshot.realHeight
            snapshot.maxBoundsWidth > 0 && snapshot.maxBoundsHeight > 0 ->
                snapshot.maxBoundsWidth to snapshot.maxBoundsHeight
            hasMode -> if (isQuarterTurn) {
                snapshot.modeHeight to snapshot.modeWidth
            } else {
                snapshot.modeWidth to snapshot.modeHeight
            }
            else -> throw IllegalArgumentException("主显示屏物理尺寸不可用")
        }

        // Only reconcile orientation against physical Display.Mode when rawPair matches the
        // physical mode dimension set (no cross-size `wm size` override). Under `wm size`,
        // trust DEFAULT_DISPLAY's atomic rawPair directly so a landscape-base emulator/cloud
        // phone overridden to portrait-aspect and rotated to landscape is never inverted.
        val matchesPhysicalMode = hasMode &&
            setOf(rawPair.first, rawPair.second) == setOf(snapshot.modeWidth, snapshot.modeHeight)
        val naturalIsLandscape: Boolean? = if (matchesPhysicalMode && snapshot.modeWidth != snapshot.modeHeight) {
            snapshot.modeWidth > snapshot.modeHeight
        } else {
            null
        }
        val expectedLandscape: Boolean? = naturalIsLandscape?.let { if (isQuarterTurn) !it else it }

        // Strictly align width/height orientation with live display.rotation to eliminate Service lag.
        val (dispW, dispH) = when {
            rawPair.first == rawPair.second || expectedLandscape == null -> rawPair
            expectedLandscape && rawPair.first < rawPair.second -> rawPair.second to rawPair.first
            !expectedLandscape && rawPair.first > rawPair.second -> rawPair.second to rawPair.first
            else -> rawPair
        }

        val dpi = if (snapshot.densityDpi > 0) snapshot.densityDpi else DEFAULT_DPI
        val (capW, capH) = CaptureGeometry.surfaceSize(dispW, dispH)
        val (safeLeft720p, safeRight720p) = resolveHorizontalSafeInsets(
            cutout = snapshot.cutout,
            rotation = normRotation,
            naturalIsLandscape = naturalIsLandscape,
            cutoutIsNaturalFallback = snapshot.cutoutIsNaturalFallback,
            displayWidth = dispW,
            displayHeight = dispH,
            captureWidth = capW,
            captureHeight = capH,
        )

        return ResolvedDisplayGeometry(
            displayWidth = dispW,
            displayHeight = dispH,
            displayDpi = dpi,
            rotation = normRotation,
            captureWidth = capW,
            captureHeight = capH,
            safeInsetLeft720p = safeLeft720p,
            safeInsetRight720p = safeRight720p,
        )
    }

    fun needsReconfigure(
        currentDisplayWidth: Int,
        currentDisplayHeight: Int,
        currentRotation: Int,
        next: ResolvedDisplayGeometry,
    ): Boolean =
        next.displayWidth != currentDisplayWidth ||
            next.displayHeight != currentDisplayHeight ||
            next.rotation != currentRotation

    private fun resolveHorizontalSafeInsets(
        cutout: RawCutoutInsets?,
        rotation: Int,
        naturalIsLandscape: Boolean?,
        cutoutIsNaturalFallback: Boolean,
        displayWidth: Int,
        displayHeight: Int,
        captureWidth: Int,
        captureHeight: Int,
    ): Pair<Int, Int> {
        if (displayWidth <= displayHeight || cutout == null || cutout.isEmpty) {
            return 0 to 0
        }
        val (rawLeft, rawRight) = when {
            cutoutIsNaturalFallback -> rotateNaturalCutoutHorizontal(cutout, rotation)
            cutout.left > 0 || cutout.right > 0 -> cutout.left to cutout.right
            // On OEM ROMs where DisplayCutout lags behind display.rotation on a portrait-natural phone,
            // top/bottom cutout insets immediately map to left/right based on quarter-turn rotation.
            (cutout.top > 0 || cutout.bottom > 0) &&
                naturalIsLandscape == false &&
                (rotation == ROTATION_90 || rotation == ROTATION_270) ->
                rotateNaturalCutoutHorizontal(cutout, rotation)
            else -> 0 to 0
        }
        val left720p = CaptureGeometry.edgeInset(
            rawLeft.coerceAtLeast(0),
            displayWidth,
            captureWidth,
            captureHeight,
        )
        val right720p = CaptureGeometry.edgeInset(
            rawRight.coerceAtLeast(0),
            displayWidth,
            captureWidth,
            captureHeight,
        )
        return left720p to right720p
    }

    private fun rotateNaturalCutoutHorizontal(
        cutout: RawCutoutInsets,
        rotation: Int,
    ): Pair<Int, Int> = when (rotation) {
        // ROTATION_90: device rotated 90 deg CCW -> natural top edge is now on the left.
        ROTATION_90 -> cutout.top to cutout.bottom
        // ROTATION_270: device rotated 90 deg CW -> natural top edge is now on the right.
        ROTATION_270 -> cutout.bottom to cutout.top
        ROTATION_180 -> cutout.right to cutout.left
        else -> cutout.left to cutout.right
    }
}
