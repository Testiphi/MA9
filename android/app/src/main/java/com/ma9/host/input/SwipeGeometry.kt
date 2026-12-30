package com.ma9.host.input

import kotlin.math.ceil
import kotlin.math.hypot
import kotlin.math.sqrt

/** A single contact in display pixels. Short steering flicks keep their linear velocity. */
internal object SwipeGeometry {
    private const val TAIL = .34
    private const val ARC_STEP = .80

    fun tapY(height: Int, y: Int) = maxOf(y, (height + 24) / 25)
    fun pullsShade(height: Int, from: Int, to: Int) = to > from && from < tapY(height, 0)

    fun points(width: Int, height: Int, x1: Int, y1: Int, x2: Int, y2: Int, duration: Long): FloatArray {
        if (width <= 1 || height <= 1) return floatArrayOf()
        // Preserve clipping for synthetic out-of-display paths. Injection checks the raw start too.
        if (y1 >= 0 && y2 < height && pullsShade(height, y1, y2)) return floatArrayOf()
        val x = x1.coerceIn(0, width - 1).toDouble()
        val y = y1.coerceIn(0, height - 1).toDouble()
        val endX = x2.coerceIn(0, width - 1).toDouble()
        val endY = y2.coerceIn(0, height - 1).toDouble()
        val length = hypot(endX - x, endY - y)
        if (length < 1.0) return floatArrayOf()
        if (duration < 260 || length < 12.0) {
            return floatArrayOf(x.toFloat(), y.toFloat(), endX.toFloat(), endY.toFloat())
        }

        // GestureDescription samples by arc length. Uneven spacing on a straight
        // line would be resampled at constant speed. Spend the excess arc of
        // the quadratic tail within 0.4 px of the axis, never reversing along it.
        val ux = (endX - x) / length
        val uy = (endY - y) / length
        val arc = length / (1 - TAIL / 2)
        val tail = arc * TAIL
        val count = ceil(tail / ARC_STEP).toInt()
        val step = tail / count
        val result = FloatArray(4 + count * 4)
        var i = 0
        fun add(distance: Double, normal: Double = 0.0) {
            var a = x + ux * distance
            var b = y + uy * distance
            val inward = if (a - uy * normal in 0.0..(width - 1.0) &&
                b + ux * normal in 0.0..(height - 1.0)) normal else -normal
            a -= uy * inward
            b += ux * inward
            result[i++] = a.coerceIn(0.0, width - 1.0).toFloat()
            result[i++] = b.coerceIn(0.0, height - 1.0).toFloat()
        }
        add(0.0)
        var last = length - tail / 2
        add(last)
        for (k in 1..count) {
            val remaining = 1.0 - k.toDouble() / count
            val next = length - tail * remaining * remaining / 2
            val delta = next - last
            add((last + next) / 2, sqrt((step * step - delta * delta).coerceAtLeast(0.0)) / 2)
            add(next)
            last = next
        }
        return result
    }
}
