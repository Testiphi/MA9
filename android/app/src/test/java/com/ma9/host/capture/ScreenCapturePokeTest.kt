package com.ma9.host.capture

import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.QueueRunPolicy
import org.junit.After
import org.junit.Assert.*
import org.junit.Test

class ScreenCapturePokeTest {
    private val bus = EmergencyStopBus

    @After fun reset() = bus.reset()

    private val guard = ScreenCaptureManager.CaptureGuard()
    // Two pixels per row, opaque alpha, bright padding, no padding after the final pixel.
    private val black = ScreenCaptureManager.RgbaFrame(2, 2, 12,
        ByteArray(20) { if (it % 4 == 3 || it in 8..11) -1 else 7 }, 0)

    @Test fun foldResizeIgnoresDuplicateAndTransientInvalidDimensions() {
        val session = ScreenCaptureManager.CaptureGuard(2400 to 1080)
        assertFalse(session.resize(2400, 1080))
        assertTrue(session.resize(2208, 1840))
        assertFalse(session.resize(0, 1840))
        assertFalse(session.resize(2208, 1840))
        assertTrue(session.resize(2400, 1080))
    }

    @Test fun hiddenProjectionCannotResumeBlindlyOrAutoResumeWhenVisible() {
        bus.markIdle()
        guard.visibility(false)
        assertFalse(bus.isPaused())
        bus.resetForNewRun()
        assertThrows(IllegalStateException::class.java) { guard.requireVisible() }
        assertEquals(QueueRunPolicy.HIDDEN, QueueRunPolicy.capturePauseHint(bus.currentState()))
        guard.visibility(true)
        assertTrue(bus.isPaused())
        assertTrue(bus.resume())
        guard.requireVisible()
        assertNull(QueueRunPolicy.capturePauseHint(bus.currentState()))
        guard.visibility(false)
        assertTrue(bus.isPaused())
    }

    @Test fun nearBlackRequiresFiveFramesAndFullTimeWindow() {
        bus.resetForNewRun()
        val epoch = bus.captureEpoch()
        for (ms in listOf(0L, 100, 200, 300, 1799)) guard.observe(black, epoch, ms, false)
        assertFalse(bus.isPaused())
        assertThrows(IllegalStateException::class.java) { guard.observe(black, epoch, 1800, false) }
        assertFalse(bus.inputStillCurrent(epoch))
        assertEquals(QueueRunPolicy.BLACK, QueueRunPolicy.capturePauseHint(bus.currentState()))
    }

    @Test fun litPixelGeometryAndPauseEachBreakBlackStreak() {
        bus.resetForNewRun()
        fun four() = repeat(4) { guard.observe(black, bus.captureEpoch(), it * 900L, false) }
        four()
        black.rgbaBytes[18] = -1
        guard.observe(black, bus.captureEpoch(), 3000, false)
        black.rgbaBytes[18] = 7
        four()
        guard.resetFrames()
        four()
        val old = bus.captureEpoch()
        bus.pause()
        assertNull(QueueRunPolicy.capturePauseHint(bus.currentState()))
        bus.resume()
        assertFalse(bus.pauseIfCurrent(QueueRunPolicy.BLACK, old))
        four()
        assertThrows(IllegalStateException::class.java) { guard.observe(black, bus.captureEpoch(), 3600, false) }
    }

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
