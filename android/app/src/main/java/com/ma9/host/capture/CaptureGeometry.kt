package com.ma9.host.capture

import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min
import kotlin.math.round
import kotlin.math.roundToInt
import kotlin.math.sqrt

/** Physical display -> even-sized MediaProjection surface -> Python recognition canvas. */
internal object CaptureGeometry {
    private const val ASPECT = 16.0 / 9.0

    enum class ChannelLayout { RGBA, ALPHA_FIRST, INSUFFICIENT }

    data class ChannelInspection(
        val layout: ChannelLayout,
        val informativeRegions: Int,
        val paddingBytes: Int,
        val note: String,
    )

    private val SAMPLE_REGIONS = arrayOf(
        doubleArrayOf(0.05, 0.05, 0.35, 0.30),
        doubleArrayOf(0.65, 0.05, 0.95, 0.30),
        doubleArrayOf(0.30, 0.35, 0.70, 0.65),
        doubleArrayOf(0.05, 0.70, 0.35, 0.95),
        doubleArrayOf(0.65, 0.70, 0.95, 0.95),
    )

    /** A valid plane may omit padding after the last pixel of the last row. */
    fun planeError(width: Int, height: Int, pixelStride: Int, rowStride: Int, remaining: Int): String? {
        if (width !in 1..8192 || height !in 1..8192) return "capture_size"
        if (pixelStride != 4 || rowStride < width*4 || rowStride > width*4+8192) return "capture_stride"
        val end = rowStride.toLong() * (height-1) + width*4L
        if (remaining < end || remaining.toLong() > rowStride.toLong()*height) return "capture_buffer"
        return null
    }

    /** Strip per-row stride padding into a tightly packed width*height*4 RGBA buffer. */
    fun compactRgbaRows(bytes: ByteArray, width: Int, height: Int, rowStride: Int): ByteArray {
        val rowBytes = width * 4
        require(planeError(width, height, 4, rowStride, bytes.size) == null) { "invalid_rgba_plane" }
        if (rowStride == rowBytes && bytes.size == rowBytes * height) return bytes
        val out = ByteArray(rowBytes * height)
        for (y in 0 until height) {
            System.arraycopy(bytes, y * rowStride, out, y * rowBytes, rowBytes)
        }
        return out
    }

    /**
     * Multi-region channel inspection for diagnostics & cross-frame Alpha-shift verification.
     * Never guesses on dark, blank, or constant-color frames.
     */
    fun inspectRgbaChannels(bytes: ByteArray, width: Int, height: Int, rowStride: Int): ChannelInspection {
        if (planeError(width, height, 4, rowStride, bytes.size) != null || width < 8 || height < 8) {
            return ChannelInspection(ChannelLayout.INSUFFICIENT, 0, max(0, rowStride - width * 4), "invalid_plane")
        }
        val pad = rowStride - width * 4
        var informative = 0
        var lane0Opaque = 0
        var lane3Opaque = 0
        var lane0Signal = 0
        var lane3Signal = 0
        for (box in SAMPLE_REGIONS) {
            val x0 = (width * box[0]).toInt().coerceIn(0, width - 2)
            val y0 = (height * box[1]).toInt().coerceIn(0, height - 2)
            val x1 = max(x0 + 2, min(width, (width * box[2]).toInt()))
            val y1 = max(y0 + 2, min(height, (height * box[3]).toInt()))
            val sx = max(1, (x1 - x0) / 24)
            val sy = max(1, (y1 - y0) / 16)
            val sum = DoubleArray(4)
            val sumSq = DoubleArray(4)
            val lo = IntArray(4) { 255 }
            val hi = IntArray(4) { 0 }
            val high = IntArray(4)
            var n = 0
            var y = y0
            while (y < y1) {
                val rowBase = y * rowStride
                var x = x0
                while (x < x1) {
                    val off = rowBase + x * 4
                    for (c in 0..3) {
                        val v = bytes[off + c].toInt() and 0xFF
                        sum[c] += v.toDouble()
                        sumSq[c] += (v * v).toDouble()
                        if (v < lo[c]) lo[c] = v
                        if (v > hi[c]) hi[c] = v
                        if (v >= 250) high[c]++
                    }
                    n++
                    x += sx
                }
                y += sy
            }
            if (n == 0) continue
            val mean = DoubleArray(4) { sum[it] / n }
            val std = DoubleArray(4) { sqrt(max(0.0, sumSq[it] / n - mean[it] * mean[it])) }
            val rich = (0..3).count { hi[it] - lo[it] >= 24 && std[it] >= 8.0 }
            if (rich >= 2 && mean.max() >= 16.0) informative++
            if (high[0].toDouble() / n >= 0.99 && std[0] < 1.5) lane0Opaque++
            if (high[3].toDouble() / n >= 0.99 && std[3] < 1.5) lane3Opaque++
            if (mean[0] < 235.0 && std[0] >= 8.0) lane0Signal++
            if (mean[3] < 235.0 && std[3] >= 8.0) lane3Signal++
        }
        return when {
            informative < 3 -> ChannelInspection(ChannelLayout.INSUFFICIENT, informative, pad, "dark_or_constant")
            lane3Opaque == 5 && lane0Opaque < 5 && lane0Signal >= 2 ->
                ChannelInspection(ChannelLayout.RGBA, informative, pad, if (pad > 0) "rgba_padded_$pad" else "rgba")
            lane0Opaque == 5 && lane3Opaque == 0 && lane3Signal >= 3 ->
                ChannelInspection(ChannelLayout.ALPHA_FIRST, informative, pad, "alpha_first")
            else -> ChannelInspection(ChannelLayout.INSUFFICIENT, informative, pad, "ambiguous")
        }
    }

    /** Cross-frame tracker: requires multiple informative frames before confirming Alpha-first shift. */
    class ChannelEvidenceTracker(private val confirmFrames: Int = 2) {
        private var alphaFirstStreak = 0
        var alphaFirstConfirmed: Boolean = false
            private set
        var lastInspection: ChannelInspection? = null
            private set

        fun reset() {
            alphaFirstStreak = 0
            alphaFirstConfirmed = false
            lastInspection = null
        }

        fun observe(bytes: ByteArray, width: Int, height: Int, rowStride: Int): ChannelInspection {
            val res = inspectRgbaChannels(bytes, width, height, rowStride)
            lastInspection = res
            when (res.layout) {
                ChannelLayout.ALPHA_FIRST -> {
                    alphaFirstStreak++
                    if (alphaFirstStreak >= confirmFrames) alphaFirstConfirmed = true
                }
                ChannelLayout.RGBA -> {
                    alphaFirstStreak = 0
                    alphaFirstConfirmed = false
                }
                ChannelLayout.INSUFFICIENT -> Unit // Dark/constant frames never change channel judgment.
            }
            return res
        }
    }

    fun surfaceSize(w: Int, h: Int): Pair<Int, Int> {
        require(w > 0)
        require(h > 0)
        // Keep the physical surface when the device is smaller than our recognition canvas.
        fun evenUp(v: Double) = max(2, (v.roundToInt() + 1) / 2 * 2)
        return when {
            w < h -> if (w <= 720) w to h else 720 to max(2, (h * 720.0 / w).roundToInt() / 2 * 2)
            w.toDouble() / h >= ASPECT - 0.01 -> if (h <= 720) w to h else evenUp(w * 720.0 / h) to 720
            else -> if (w <= 1280) w to h else 1280 to evenUp(h * 1280.0 / w)
        }
    }

    fun canvasWidth(surfaceW: Int, surfaceH: Int): Int {
        require(surfaceW > 0)
        require(surfaceH > 0)
        val aspect = surfaceW.toDouble() / surfaceH
        if (abs(aspect - ASPECT) <= 0.03) return 1280
        return if (aspect < ASPECT) 1280 else round(surfaceW * (720.0 / surfaceH)).toInt()
    }

    fun edgeInset(pixels: Int, displayWidth: Int, surfaceW: Int, surfaceH: Int): Int {
        val width = canvasWidth(surfaceW, surfaceH)
        return (pixels * width.toDouble() / displayWidth).roundToInt().coerceIn(0, width)
    }

    fun toDisplay(value: Int, captureSize: Int, displaySize: Int): Int {
        require(captureSize > 0)
        require(displaySize > 0)
        return (value.toDouble() * displaySize / captureSize).roundToInt().coerceIn(0, displaySize - 1)
    }
}
