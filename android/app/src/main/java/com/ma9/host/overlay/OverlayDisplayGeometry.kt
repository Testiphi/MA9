package com.ma9.host.overlay

import com.ma9.host.capture.DisplayGeometryResolver
import kotlin.math.max
import kotlin.math.min

internal class RunInfo(label: String = "", private var total: Int = 0,
                       private val started: Long = android.os.SystemClock.uptimeMillis()) {
    var mode = label.substringAfter("] ").substringBefore("（").take(7)
        private set
    fun task(label: String, count: Int) {
        mode = label.substringAfter("] ").substringBefore("（").take(7)
        total = count
        races = 0
    }
    val sessions = mutableSetOf<String>()
    var races = 0
    var coins = 0L
        private set
    var lastSettledElapsedMs = 0L
        private set
    var smoothedHourlyRate = 0.0
        private set

    fun settle(deltaCoins: Long, paused: Long, now: Long = android.os.SystemClock.uptimeMillis()) {
        if (deltaCoins <= 0) return
        val elapsed = (now - started - paused).coerceAtLeast(1L)
        coins += deltaCoins
        val interval = elapsed - lastSettledElapsedMs
        smoothedHourlyRate = if (lastSettledElapsedMs == 0L || interval <= 0) {
            coins * 3_600_000.0 / elapsed
        } else {
            val cycleHourly = deltaCoins * 3_600_000.0 / interval
            .35 * cycleHourly + .65 * smoothedHourlyRate
        }
        lastSettledElapsedMs = elapsed
    }

    fun efficiency(elapsed: Long): String {
        if (lastSettledElapsedMs == 0L || coins <= 0L) return "测算中"
        val excess = elapsed - lastSettledElapsedMs - 300_000L
        if (excess <= 0L) return formatHourly(smoothedHourlyRate)
        val weight = 1.0 - kotlin.math.exp(-excess / 300_000.0)
        return formatHourly(smoothedHourlyRate * (1 - weight) + weight * coins * 3_600_000.0 / elapsed)
    }

    companion object {
        fun formatHourly(rate: Double) = if (rate >= 10_000)
            String.format(java.util.Locale.ROOT, "%.1f万/时", rate / 10_000)
        else "${rate.toLong()}/时"

        private val leadingRound = Regex("^第\\s*\\d+(?:/\\d+)?\\s*局\\s*[·:：-]?\\s*")
        fun stage(message: String): String = message.substringAfter("] ").trimStart().replace(leadingRound, "").take(14)
    }

    fun round() = "第${max(1, races)}" + (if (total >= max(1, races)) "/$total" else "") + "局"
    fun hourly(paused: Long, now: Long = android.os.SystemClock.uptimeMillis()) = efficiency(now - started - paused)

    fun totals(paused: Long, now: Long = android.os.SystemClock.uptimeMillis()): String {
        val elapsed = (now - started - paused).coerceAtLeast(0)
        return String.format(java.util.Locale.ROOT, "%+d · %s · %02d:%02d", coins, efficiency(elapsed),
            elapsed / 60000, elapsed / 1000 % 60)
    }
}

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

    // Compare actual text, icon and padding widths after Android applies display and font scaling.
    fun stackButtons(availablePx: Int, widths: List<Int>, gapPx: Int): Boolean =
        widths.size > 1 && widths.sum() + (widths.size - 1) * gapPx > availablePx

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

    fun computeExpandedRect(display: DisplayBounds, percent: Int = 100): PanelRect {
        val (width, height) = computeExpandedSize(display)
        val pad = display.dp(8f)
        val scale = percent.coerceIn(80, 135) / 100f
        val pw = minOf((width * scale).toInt(), display.widthPx - 2 * pad).coerceAtLeast(1)
        val ph = minOf((height * scale).toInt(), display.heightPx - 2 * pad).coerceAtLeast(1)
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

    private fun DisplayBounds.horizontalRange(width: Int, pad: Int): IntRange {
        val minX = safeLeft + pad
        return minX..max(minX, widthPx - safeRight - width - pad)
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
        val maxY = max(pad, display.heightPx - effectiveH - pad)
        return x.coerceIn(display.horizontalRange(effectiveW, pad)) to y.coerceIn(pad, maxY)
    }

    fun driving(inFlight: Boolean, progress: Int) = inFlight && progress < 97

    fun telemetry(display: DisplayBounds, race: Boolean): PanelRect {
        val w = display.widthPx
        val h = display.heightPx
        val x = max(display.safeLeft, kotlin.math.ceil(w * (if (race) .015 else .135)).toInt())
        val y = kotlin.math.ceil(h * (if (race) .82 else .006)).toInt()
        val end = min(w - display.safeRight, (w * (if (race) .28 else .315)).toInt())
        val bottom = (h * (if (race) .95 else .044)).toInt()
        return PanelRect(x, y, end - x, min(bottom - y, display.dp(if (race) 44f else 24f)), display.isLandscape, true)
    }

    fun actionBanner(display: DisplayBounds): PanelRect {
        val width = min(display.dp(280f), (display.widthPx * .34f).toInt())
        val y = if (display.isLandscape) max((display.heightPx * .078f).toInt(), display.dp(34f))
            else display.dp(56f)
        return PanelRect((display.widthPx - width) / 2, y, width, display.dp(24f), display.isLandscape, true)
    }

    // Pre-upgrade resets wrote this exact right-edge position into the same key as drags.
    fun legacySavedBallYRatio(onRightEdge: Boolean, yRatio: Float): Float? =
        yRatio.takeUnless { onRightEdge && it == PORTRAIT_BALL_Y_RATIO }

    fun computeBallRect(display: DisplayBounds, onRightEdge: Boolean, yRatio: Float?): PanelRect {
        val size = display.dp(40f)
        val (x, y) = OverlayDisplayGeometry.computeBallPosition(display, onRightEdge, yRatio, ballSizePx = size)
        val (cx, cy) = clampToScreen(display, x, y, size, size)
        return PanelRect(cx, cy, size, size, display.isLandscape, false)
    }

    fun computeBallPosition(
        display: DisplayBounds,
        onRightEdge: Boolean,
        yRatio: Float? = null,
        ballSizePx: Int = display.dp(40f),
    ): Pair<Int, Int> {
        val sh = display.heightPx
        val edges = display.horizontalRange(max(ballSizePx, display.dp(40f)), display.dp(6f))
        val bx = if (onRightEdge) edges.last else edges.first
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
        val edges = display.horizontalRange(effectiveW, display.dp(6f))
        val snappedX = if (snapRight) edges.last else edges.first
        val (cx, cy) = clampToScreen(display, snappedX, currentY, effectiveW, ballH)
        val ratio = (cy.toFloat() / max(1, display.heightPx).toFloat()).coerceIn(0.10f, 0.84f)
        return Triple(cx, cy, snapRight to ratio)
    }
}
