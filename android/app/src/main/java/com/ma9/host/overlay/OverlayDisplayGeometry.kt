package com.ma9.host.overlay

import com.ma9.host.capture.DisplayGeometryResolver
import com.ma9.host.runtime.HostRunState
import kotlin.math.max
import kotlin.math.min

/**
 * Pure JVM-testable floating overlay sizing, clamping, and orientation-aware docking geometry.
 *
 * Consumes live physical primary-display metrics reconciled via [DisplayGeometryResolver]
 * (never stale non-UI `Service` `resources.displayMetrics`), ensuring high-DPI / short-landscape
 * devices (such as 2800x1260 @ 560dpi -> 800dp x 360dp) never suffer expanded-panel truncation
 * or half-screen drag walls after portrait <-> landscape transitions.
 */
internal object OverlayDisplayGeometry {

    const val PORTRAIT_BALL_Y_RATIO = 0.24f
    private const val LANDSCAPE_BALL_Y_RATIO = 0.48f

    data class DisplayBounds(
        val widthPx: Int,
        val heightPx: Int,
        val densityDpi: Int,
        val rotation: Int = DisplayGeometryResolver.ROTATION_0,
        val safeLeft: Int = 0,
        val safeRight: Int = 0,
    ) {
        val density: Float
            get() = (if (densityDpi > 0) densityDpi else 320) / 160f

        val isLandscape: Boolean
            get() = widthPx >= heightPx

        val widthDp: Float
            get() = widthPx / density

        val heightDp: Float
            get() = heightPx / density

        fun dp(value: Float): Int = (value * density).toInt()
    }

    data class PanelRect(
        val x: Int,
        val y: Int,
        val width: Int,
        val height: Int,
        val isLandscape: Boolean,
        val compactChrome: Boolean,
    )

    fun fromResolved(resolved: DisplayGeometryResolver.ResolvedDisplayGeometry): DisplayBounds =
        DisplayBounds(
            widthPx = resolved.displayWidth,
            heightPx = resolved.displayHeight,
            densityDpi = resolved.displayDpi,
            rotation = resolved.rotation,
            safeLeft = physicalInset(resolved.safeInsetLeft720p, resolved),
            safeRight = physicalInset(resolved.safeInsetRight720p, resolved),
        )

    private fun physicalInset(px: Int, geometry: DisplayGeometryResolver.ResolvedDisplayGeometry) =
        kotlin.math.ceil(px * geometry.displayWidth.toDouble() / geometry.captureWidth.coerceAtLeast(1)).toInt()

    fun racePeek(display: DisplayBounds): PanelRect? {
        val pad = display.dp(6f)
        val right = display.widthPx - display.safeRight - pad
        val left = max(display.widthPx / 2, display.safeLeft + pad)
        val top = display.dp(28f)
        val width = min(right - left, display.dp(154f))
        val height = min(display.heightPx / 2 - top - pad, display.dp(40f))
        if (width < display.dp(92f) || height < display.dp(28f)) return null
        return PanelRect(right - width, top, width, height, display.isLandscape, true)
    }

    fun computeExpandedSize(display: DisplayBounds): Pair<Int, Int> {
        val sw = max(1, display.widthPx)
        val sh = max(1, display.heightPx)
        val marginPx = display.dp(16f)
        val maxW = max(1, sw - marginPx)
        val maxH = max(1, sh - marginPx)

        return if (display.isLandscape) {
            val targetW = min((sw * 0.86f).toInt(), display.dp(740f))
            val minW = min(display.dp(440f), maxW)
            val w = targetW.coerceIn(minW, maxW)

            // On short landscape screens (e.g. 360dp total height at 560dpi), allow up to 92% of sh
            // while strictly enforcing h <= sh - dp(16f) so header + scrollable body + footer stay visible.
            val heightRatio = if (display.heightDp <= 420f) 0.92f else 0.85f
            val targetH = min((sh * heightRatio).toInt(), display.dp(465f))
            val minH = min(display.dp(240f), maxH)
            val h = targetH.coerceIn(minH, maxH)
            w to h
        } else {
            val targetW = min((sw * 0.94f).toInt(), display.dp(460f))
            val minW = min(display.dp(300f), maxW)
            val w = targetW.coerceIn(minW, maxW)

            val targetH = min((sh * 0.76f).toInt(), display.dp(600f))
            val minH = min(display.dp(360f), maxH)
            val h = targetH.coerceIn(minH, maxH)
            w to h
        }
    }

    fun computeExpandedRect(display: DisplayBounds): PanelRect {
        val (pw, ph) = computeExpandedSize(display)
        val pad = display.dp(8f)
        val maxX = max(pad, display.widthPx - pw - pad)
        val maxY = max(pad, display.heightPx - ph - pad)
        val px = ((display.widthPx - pw) / 2).coerceIn(pad, maxX)
        val py = ((display.heightPx - ph) / 2).coerceIn(pad, maxY)
        val panelHeightDp = ph / display.density
        return PanelRect(
            x = px,
            y = py,
            width = pw,
            height = ph,
            isLandscape = display.isLandscape,
            compactChrome = display.isLandscape && panelHeightDp <= 360f,
        )
    }

    fun clampToScreen(
        display: DisplayBounds,
        x: Int,
        y: Int,
        viewW: Int,
        viewH: Int,
    ): Pair<Int, Int> {
        val pad = display.dp(4f)
        val effectiveW = max(viewW, display.dp(40f))
        val effectiveH = max(viewH, display.dp(34f))
        val maxX = max(pad, display.widthPx - effectiveW - pad)
        val maxY = max(pad, display.heightPx - effectiveH - pad)
        return x.coerceIn(pad, maxX) to y.coerceIn(pad, maxY)
    }

    fun resolvePillPosition(
        display: DisplayBounds,
        savedForOrientation: Pair<Int, Int>?,
        estimatedPillW: Int = display.dp(240f),
        estimatedPillH: Int = display.dp(36f),
    ): Pair<Int, Int> {
        if (savedForOrientation != null) {
            return clampToScreen(
                display,
                savedForOrientation.first,
                savedForOrientation.second,
                estimatedPillW,
                estimatedPillH,
            )
        }
        val sw = display.widthPx
        val sh = display.heightPx
        val longSide = max(sw, sh)
        val shortSide = min(sw, sh)
        // Bound the entire default pill, including its stop button, to the left of reward headings.
        val yRatio = if (longSide.toFloat() / max(1, shortSide).toFloat() >= 1.75f) 0.086f else 0.080f
        val rawX = if (display.isLandscape) {
            max(display.dp(12f), min((sw * .19f).toInt(), (sw * .35f).toInt() - estimatedPillW))
        } else {
            display.dp(12f)
        }
        val rawY = max((shortSide * yRatio).toInt(), display.dp(36f))
        return clampToScreen(display, rawX, rawY, estimatedPillW, estimatedPillH)
    }

    /** Preserve a requested capsule by moving it below the HUD before falling back to the ball. */
    fun preferredPill(
        display: DisplayBounds, state: HostRunState, x: Int, y: Int, width: Int, height: Int,
    ): Pair<Int, Int>? {
        pillForState(display, state, x, y, width, height)?.let { return it }
        val below = (display.heightPx * .19f).toInt()
        val pad = display.dp(4f)
        val left = display.safeLeft + pad
        val right = display.widthPx - display.safeRight - width - pad
        if (right < left || below + height > display.heightPx / 2) return null
        return pillForState(display, state, x.coerceIn(left, right), below, width, height)
    }

    /** Apply to saved and live positions. Null selects the edge ball for this run only. */
    fun pillForState(
        display: DisplayBounds,
        state: HostRunState,
        x: Int,
        y: Int,
        width: Int,
        height: Int,
    ): Pair<Int, Int>? {
        val position = clampToScreen(display, x, y, width, height)
        if (!display.isLandscape || (state != HostRunState.RUNNING && state != HostRunState.PAUSED &&
                state != HostRunState.WAITING_INPUT)) return position
        val left = (display.widthPx * .35f).toInt()
        val (px, py) = position
        if (py >= display.heightPx * .18f || px >= display.widthPx * .68f) return position
        val safeX = min(px, left - width)
        if (safeX < display.dp(4f)) return null
        // The two progress rows (including the percent glyph) occupy the
        // upper left. A title-safe pill must not blind the driving controller.
        val nearCounter = py < display.heightPx * .15f && py + height > display.heightPx * .022f
        if (nearCounter && safeX < display.widthPx * .28f && safeX + width > display.widthPx * .10f) {
            return null
        }
        return safeX to py
    }

    // Pre-upgrade resets wrote this exact right-edge position into the same key as drags.
    fun legacySavedBallYRatio(onRightEdge: Boolean, yRatio: Float): Float? =
        yRatio.takeUnless { onRightEdge && it == PORTRAIT_BALL_Y_RATIO }

    fun computeBallPosition(
        display: DisplayBounds,
        onRightEdge: Boolean,
        yRatio: Float? = null,
        ballSizePx: Int = display.dp(40f),
    ): Pair<Int, Int> {
        val sw = display.widthPx
        val sh = display.heightPx
        val margin = display.dp(6f)
        val bx = if (onRightEdge) max(margin, sw - ballSizePx - margin) else margin
        val minY = display.dp(44f)
        val maxY = max(minY, sh - ballSizePx - display.dp(24f))
        val defaultRatio = if (display.isLandscape) LANDSCAPE_BALL_Y_RATIO else PORTRAIT_BALL_Y_RATIO
        val by = (sh * (yRatio ?: defaultRatio)).toInt().coerceIn(minY, maxY)
        return bx to by
    }

    fun snapBallOnRelease(
        display: DisplayBounds,
        currentX: Int,
        currentY: Int,
        ballW: Int,
        ballH: Int,
    ): Triple<Int, Int, Pair<Boolean, Float>> {
        val effectiveW = max(ballW, display.dp(40f))
        val centerX = currentX + effectiveW / 2
        val snapRight = centerX >= display.widthPx / 2
        val margin = display.dp(6f)
        val snappedX = if (snapRight) max(margin, display.widthPx - effectiveW - margin) else margin
        val (cx, cy) = clampToScreen(display, snappedX, currentY, effectiveW, ballH)
        val ratio = (cy.toFloat() / max(1, display.heightPx).toFloat()).coerceIn(0.10f, 0.84f)
        return Triple(cx, cy, snapRight to ratio)
    }
}
