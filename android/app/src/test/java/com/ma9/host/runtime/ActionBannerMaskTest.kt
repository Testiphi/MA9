package com.ma9.host.runtime

import com.ma9.host.capture.ScreenCaptureManager
import org.junit.Assert.*
import org.junit.Test

class ActionBannerMaskTest {
    // Four pixels per row, four bytes of padding, no padding on the last row.
    private val original = ByteArray(56) { (it + 30).toByte() }
    private val frame = ScreenCaptureManager.RgbaFrame(4, 3, 20, original.copyOf(), 1L)
    private val neutral = byteArrayOf(20, 24, 32, -1)

    @Test fun transparentLeaseDeliversOriginalPixelsEvenWithStaleBannerBounds() {
        val bounds = intArrayOf(1, 1, 3, 3)
        assertSame(frame.rgbaBytes, PythonBridge.recognitionPixels(frame, true, bounds,
            { error("hidden banner") }, { error("no scaling") }))
        assertArrayEquals(PythonBridge.maskActionBanner(frame, bounds),
            PythonBridge.recognitionPixels(frame, false, bounds, { null }, { it }))
    }

    @Test fun convertsEdgesToDimensionsBeforeCaptureScaling() {
        assertArrayEquals(intArrayOf(530, 72, 540, 48),
            PythonBridge.bannerDisplayRect(intArrayOf(530, 72, 1070, 120)))
        assertNull(PythonBridge.bannerDisplayRect(intArrayOf(10, 12, 8, 30)))
    }

    @Test fun copiesOnlyForVisiblePixelsAndPreservesSourceAndRowPadding() {
        val masked = PythonBridge.maskActionBanner(frame, intArrayOf(1, 1, 3, 3))
        val expected = original.copyOf()
        for (offset in listOf(24, 28, 44, 48)) neutral.copyInto(expected, offset)
        assertNotSame(frame.rgbaBytes, masked)
        assertArrayEquals(expected, masked)
        assertArrayEquals(original, frame.rgbaBytes)
    }

    @Test fun clipsAllEdgesWithoutWrappingIntoPaddingOrOtherRows() {
        val masked = PythonBridge.maskActionBanner(frame, intArrayOf(-99, -20, Int.MAX_VALUE, 99))
        val expected = original.copyOf()
        for (y in 0..2) for (x in 0..3) neutral.copyInto(expected, y * 20 + x * 4)
        assertArrayEquals(expected, masked)
        for (rect in listOf(null, intArrayOf(1), intArrayOf(2, 2, 1, 1), intArrayOf(4, 0, 7, 5),
                intArrayOf(0, -4, 3, 0), intArrayOf(0, 3, 1, 5))) {
            assertSame(frame.rgbaBytes, PythonBridge.maskActionBanner(frame, rect))
        }
    }
}
