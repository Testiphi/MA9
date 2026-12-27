package com.ma9.host.capture

import org.junit.Assert.*
import org.junit.Test

class FrameGateTest {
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
}
