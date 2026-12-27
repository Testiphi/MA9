package com.ma9.host.capture

import kotlin.math.abs
import kotlin.math.max
import kotlin.math.round
import kotlin.math.roundToInt

/** Physical display -> even-sized MediaProjection surface -> Python recognition canvas. */
internal object CaptureGeometry {
    private const val ASPECT = 16.0 / 9.0

    /** A valid plane may omit padding after the last pixel of the last row. */
    fun planeError(width: Int, height: Int, pixelStride: Int, rowStride: Int, remaining: Int): String? {
        if (width !in 1..8192 || height !in 1..8192) return "capture_size"
        if (pixelStride != 4 || rowStride < width*4 || rowStride > width*4+8192) return "capture_stride"
        val end = rowStride.toLong() * (height-1) + width*4L
        if (remaining < end || remaining.toLong() > rowStride.toLong()*height) return "capture_buffer"
        return null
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
