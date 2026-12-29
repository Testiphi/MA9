package com.ma9.host.capture

import com.ma9.host.runtime.EmergencyStopBus
import org.junit.After
import org.junit.Assert.*
import org.junit.Test

class ScreenCapturePokeTest {
    private val bus = EmergencyStopBus

    @After fun reset() = bus.reset()

    @Test fun staticPagePokesAfterCommitEvenIfTheLastImageWasDrainedWithoutAWaiter() {
        bus.resetForNewRun()
        bus.pause("overlay_inspect_hold")
        val ticket = bus.beginComposition()
        bus.resume()
        var pokes = 0
        val display = ScreenCaptureManager.DisplayPoke { pokes++ }
        val commit = 100_000_000L
        val floor = commit + EmergencyStopBus.COMPOSITION_DELAY_NS
        display.request(0, force = true, nowNs = commit)
        bus.commitComposition(ticket, commit)
        display.request(commit, nowNs = floor - 1)
        assertEquals(0, pokes)
        display.request(commit, nowNs = floor)
        assertEquals(1, pokes)
        display.request(commit, force = true, nowNs = floor + 149_999_999L)
        assertEquals(1, pokes)
        display.request(commit, nowNs = floor + 150_000_000L)
        assertEquals(2, pokes)
        display.request(floor, nowNs = floor + 300_000_000L)
        assertEquals(2, pokes)
    }

    @Test fun staleDropPokesWithoutReplacingTheWaiterOrAcceptingOldPixels() {
        bus.resetForNewRun()
        val floor = 500_000_000L
        bus.commitComposition(bus.beginComposition(), floor - EmergencyStopBus.COMPOSITION_DELAY_NS)
        val frames = FrameGate<Long>()
        val request = frames.request(this)
        val display = ScreenCaptureManager.DisplayPoke { frames.complete(request, floor + 1) }
        assertFalse(bus.acceptsFrame(floor - 1, floor))
        request.dropped = "capture_stale"
        assertEquals(floor + 1, frames.await(request, 1000, onWait = {
            display.request(floor, force = request.dropped == "capture_stale", nowNs = floor + 1)
        }))
        val cancelled = frames.request(this)
        frames.cancel()
        assertNull(frames.await(cancelled, 1000, onWait = { fail("cancelled poke") }))
    }
}
