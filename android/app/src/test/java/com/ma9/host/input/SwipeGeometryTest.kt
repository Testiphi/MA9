package com.ma9.host.input

import kotlin.math.abs
import kotlin.math.hypot
import org.junit.Assert.*
import org.junit.Test

class SwipeGeometryTest {
    @Test fun statusBarBoundaryUsesCeilingAndPreservesHorizontalSteering() {
        for (height in listOf(720, 802, 900, 1904)) {
            val limit = kotlin.math.ceil(.04 * height).toInt()
            assertEquals(limit, SwipeGeometry.tapY(height, 0))
            assertEquals(limit + 1, SwipeGeometry.tapY(height, limit + 1))
            assertTrue(SwipeGeometry.points(3040, height, 0, limit - 1, 700, limit, 100).isEmpty())
            assertFalse(SwipeGeometry.pullsShade(height, limit, limit + 1))
            assertFalse(SwipeGeometry.pullsShade(height, 3, 2))
            assertFalse(SwipeGeometry.points(3040, height, 0, 1, 700, 1, 100).isEmpty())
        }
    }

    private fun distance(a: FloatArray, i: Int) =
        hypot(a[i] - a[i - 2], a[i + 1] - a[i - 1]).toDouble()

    // Uniform arc-length sampling matches the timing contract of the platform.
    private fun position(a: FloatArray, fraction: Double): Double {
        val points = 2 until a.size step 2
        var remaining = points.sumOf { distance(a, it) } * fraction
        for (i in points) {
            val step = distance(a, i)
            if (remaining <= step) return a[i - 2] + (a[i] - a[i - 2]) * remaining / step
            remaining -= step
        }
        return a[a.size - 2].toDouble()
    }

    @Test fun easesAtTheEndWithoutAFlingOrAnotherContact() {
        for (width in listOf(1280, 1600, 3040)) {
            val pts = SwipeGeometry.points(width, 900, width - 100, 400, 100, 400, 430)
            assertTrue((2 until pts.size step 2).all { pts[it] <= pts[it - 2] })
            assertTrue((1 until pts.size step 2).all { abs(pts[it] - 400) <= .41 })
            val first = position(pts, .0) - position(pts, .2)
            assertEquals(first, position(pts, .3) - position(pts, .5), .1)
            assertTrue(position(pts, .9) - position(pts, 1.0) < first * .1)
            assertEquals(100.0, position(pts, 1.0), .001)
        }
    }

    @Test fun clampsAtAllEdgesAndRetainsShortSteeringFlicks() {
        for (end in listOf(900 to 2000, 0 to 2000, 900 to 0, 900 to 897)) {
            val pts = SwipeGeometry.points(800, 900, -100, -400, end.first, end.second, 535)
            assertTrue((pts.indices step 2).all { pts[it] in 0f..799f && pts[it + 1] in 0f..899f })
            assertEquals(end.first.coerceAtMost(799).toFloat(), pts[pts.size - 2], .001f)
            assertEquals(end.second.coerceAtMost(899).toFloat(), pts.last(), .001f)
        }
        assertArrayEquals(floatArrayOf(2f, 3f, 780f, 899f),
            SwipeGeometry.points(800, 900, 2, 3, 780, 1000, 140), .01f)
        assertTrue(SwipeGeometry.points(800, 900, 1, 9, 1, 9, 300).isEmpty())
    }
}
