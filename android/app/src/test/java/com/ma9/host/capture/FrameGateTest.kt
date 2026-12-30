package com.ma9.host.capture

import org.junit.Assert.*
import org.junit.Test

class FrameGateTest {
    @Test fun timeoutStreakExcludesPausesFreshFramesAndEarlierEpochs() {
        val streak = ScreenCaptureManager.TimeoutStreak()
        repeat(2) { assertFalse(streak.record(1, true)) }
        assertFalse(streak.record(1, false))
        repeat(2) { assertFalse(streak.record(1, true)) }
        repeat(2) { assertFalse(streak.record(2, true)) }
        repeat(4) { assertFalse(streak.record(-1, true)) }
        repeat(2) { assertFalse(streak.record(3, true)) }
        assertTrue(streak.record(3, true))
    }

    @Test
    fun rejectMalformedPlanesAndAllowMissingLastRowPadding() {
        assertNull(CaptureGeometry.planeError(100, 2, 4, 416, 816))
        assertNull(CaptureGeometry.planeError(100, 2, 4, 416, 832))
        assertEquals("capture_buffer", CaptureGeometry.planeError(100, 2, 4, 416, 815))
        assertEquals("capture_size", CaptureGeometry.planeError(0, 2, 4, 416, 815))
        assertEquals("capture_stride", CaptureGeometry.planeError(100, 2, 3, 416, 815))
        assertEquals("capture_stride", CaptureGeometry.planeError(100, 2, 4, 399, 815))
    }

    @Test
    fun cancelledAndLateRequestsCannotSatisfyANewCapture() {
        val gate = FrameGate<String>()
        val owner = Any()
        val old = gate.request(owner)
        gate.cancel()
        val fresh = gate.request(owner)
        assertFalse(gate.complete(old, "old"))
        assertNull(gate.waiting(Any()))
        assertSame(fresh, gate.waiting(owner))
        assertTrue(gate.complete(fresh, "new"))
        assertEquals("new", gate.await(fresh, 20))
        assertNull(gate.await(gate.request(owner), 10) { true })
    }

    private fun makeTexturedPlane(width: Int, height: Int, padBytes: Int, alphaFirst: Boolean, seed: Int): Pair<ByteArray, Int> {
        val stride = width * 4 + padBytes
        val out = ByteArray(stride * height) { 0x5A.toByte() }
        for (y in 0 until height) {
            val rowBase = y * stride
            for (x in 0 until width) {
                val r = ((x * 5 + y * 3 + seed * 17) % 190 + 20)
                val g = (((x / 4) * 29 + (y / 3) * 19 + seed * 31) % 190 + 20)
                val b = ((x * 2 + y * 7 + seed * 13) % 190 + 20)
                val off = rowBase + x * 4
                if (alphaFirst) {
                    out[off] = 255.toByte()
                    out[off + 1] = r.toByte()
                    out[off + 2] = g.toByte()
                    out[off + 3] = b.toByte()
                } else {
                    out[off] = r.toByte()
                    out[off + 1] = g.toByte()
                    out[off + 2] = b.toByte()
                    out[off + 3] = 255.toByte()
                }
            }
        }
        return out to stride
    }

    @Test
    fun multiRegionChannelInspectionCompactsPaddingAndNeverGuessesOnDarkOrConstantFrames() {
        val (rgba, stride) = makeTexturedPlane(160, 120, padBytes = 32, alphaFirst = false, seed = 1)
        val compacted = CaptureGeometry.compactRgbaRows(rgba, 160, 120, stride)
        assertEquals(160 * 120 * 4, compacted.size)
        val ok = CaptureGeometry.inspectRgbaChannels(rgba, 160, 120, stride)
        assertEquals(CaptureGeometry.ChannelLayout.RGBA, ok.layout)
        assertEquals(32, ok.paddingBytes)
        assertEquals("rgba_padded_32", ok.note)

        // Single dark / solid constant frames MUST stay INSUFFICIENT and never trigger alphaFirstConfirmed
        val tracker = CaptureGeometry.ChannelEvidenceTracker(confirmFrames = 2)
        val dark = ByteArray(160 * 120 * 4)
        for (i in dark.indices step 4) dark[i] = 255.toByte()
        assertEquals(CaptureGeometry.ChannelLayout.INSUFFICIENT, tracker.observe(dark, 160, 120, 160 * 4).layout)
        assertFalse(tracker.alphaFirstConfirmed)

        // Cross-frame Alpha-first requires 2 informative frames, then reverts immediately on normal RGBA
        val (argb1, s1) = makeTexturedPlane(160, 120, padBytes = 16, alphaFirst = true, seed = 2)
        val (argb2, s2) = makeTexturedPlane(160, 120, padBytes = 16, alphaFirst = true, seed = 5)
        assertEquals(CaptureGeometry.ChannelLayout.ALPHA_FIRST, tracker.observe(argb1, 160, 120, s1).layout)
        assertFalse(tracker.alphaFirstConfirmed)
        tracker.observe(dark, 160, 120, 160 * 4)
        assertFalse(tracker.alphaFirstConfirmed)
        assertEquals(CaptureGeometry.ChannelLayout.ALPHA_FIRST, tracker.observe(argb2, 160, 120, s2).layout)
        assertTrue(tracker.alphaFirstConfirmed)

        tracker.observe(rgba, 160, 120, stride)
        assertFalse(tracker.alphaFirstConfirmed)
    }
}
