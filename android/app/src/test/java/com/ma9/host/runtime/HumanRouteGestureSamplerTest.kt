package com.ma9.host.runtime

import com.ma9.host.input.GestureBuffer
import com.ma9.host.input.ITouchInjectorService
import com.ma9.host.input.SamplingFocusGuard
import com.ma9.host.runtime.HumanRouteGestureSampler.Viewport
import java.lang.reflect.Proxy
import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Test

class HumanRouteGestureSamplerTest {
    @Test fun frequentDrainsCheckFocusOnlyOncePerSecondWithoutCatchingUp() {
        val guard = SamplingFocusGuard("game", 0L)
        val checks = mutableListOf<Long>()
        fun drain(now: Long) = guard.inGame(now) { checks.add(now); "game" }
        for (now in 40L..3_000L step 40L) assertTrue(drain(now))
        assertTrue(drain(5_300))
        assertTrue(drain(6_299))
        assertTrue(drain(6_300))
        assertEquals(listOf(1_000L, 2_000L, 3_000L, 5_300L, 6_300L), checks)
    }

    @Test fun focusMustMissTwiceInARowAndRecoveryClearsTheFirstMiss() {
        val guard = SamplingFocusGuard("game", 0L)
        assertTrue(guard.inGame(1_000) { null })
        assertTrue(guard.inGame(2_000) { "game" })
        assertTrue(guard.inGame(3_000) { "" })
        assertTrue(guard.inGame(4_000) { "game" })
        assertTrue(guard.inGame(5_000) { "other" })
        assertTrue(guard.inGame(5_999) { "other" })
        assertFalse(guard.inGame(6_000) { "other" })
    }

    @Test fun finishNeedsFullProgressOrSustainedHudExitAt99() {
        val finish = HumanFinish()
        assertFalse(finish.reached(98, true, 100))
        assertFalse(finish.reached(-1, false, 200))
        assertFalse(finish.reached(-1, false, 950))
        assertFalse(finish.reached(99, true, 1000))
        assertFalse(finish.reached(-1, false, 1800))
        assertFalse(finish.reached(-1, true, 1900))
        assertFalse(finish.reached(-1, false, 2000))
        assertFalse(finish.reached(-1, false, 2699))
        assertTrue(finish.reached(-1, false, 2700))
        assertEquals(1000L, finish.lastHud)
        assertTrue(HumanFinish().reached(100, true, 3000))
    }

    private class Channel : LightweightRouteRecorder.HumanInput {
        var allowed = true
        var closed = false
        var data: LongArray? = longArrayOf()
        override fun open() = allowed
        override fun drain() = data.also { data = longArrayOf() }
        override fun close() = (drain() ?: longArrayOf()).also { closed = true }
    }

    private var now = 0L
    private val channel = Channel()
    private val recorder = LightweightRouteRecorder { now }
    private val standard = Viewport(1280, 720)

    private fun event(time: Long, action: Int, x: Int, y: Int, id: Int = 0) =
        longArrayOf(time, action.toLong(), id.toLong(), x.toLong(), y.toLong())

    private fun touch(time: Long, x: Int, y: Int, duration: Long = 40) =
        event(time, 0, x, y) + event(time + duration, 1, x, y)

    private fun start(v: Viewport = standard) {
        now = 0L
        assertTrue(recorder.startHuman("大桥海湾", "喧闹铁路", v, 5, channel))
    }

    private fun poll(time: Long, progress: Int, data: LongArray = longArrayOf()) {
        now = time
        channel.data = data
        assertTrue(recorder.onHudProgress(progress))
    }

    @Test fun proportionsInsetsAndRotations() {
        for ((w, h) in listOf(1280 to 720, 1280 to 800, 2400 to 1080)) {
            val left = w / 16
            val right = w / 32
            val safe = w - left - right
            for (rotation in listOf(0, 90, 180, 270)) {
                val swap = rotation % 180 != 0
                start(Viewport(if (swap) h else w, if (swap) w else h, left, right, rotation))
                fun sample(t: Long, x: Int, y: Int, duration: Long = 40) = when (rotation) {
                    90 -> touch(t, y, w - 1 - x, duration)
                    180 -> touch(t, w - 1 - x, h - 1 - y, duration)
                    270 -> touch(t, h - 1 - y, x, duration)
                    else -> touch(t, x, y, duration)
                }
                poll(1100, 15, sample(10, left - 1, h * 3 / 4) +
                    sample(100, left + safe / 2, h / 4) +
                    sample(250, left + safe / 6, h * 3 / 4, 220) +
                    sample(600, left + safe * 5 / 6, h * 3 / 4) +
                    sample(850, w - right, h * 3 / 4))
                val steps = recorder.stop()
                assertEquals(listOf("tap", "hold_drift", "nitro_yellow"), steps.map { it.action })
                assertEquals(640 to (if (h == 800) 160 else 180), steps.first().target)
                assertTrue(steps.all { it.source == "human_sampled" && it.progress == 5 })
            }
        }
    }

    @Test fun expandTapsReturnTheSameOffCenterReferenceAcrossDisplays() {
        fun checkTap(view: Viewport, x: Int, y: Int) {
            start(view)
            poll(80, 6, touch(10, x, y))
            assertEquals(480 to 160, recorder.stop().single().target)
        }
        checkTap(standard, 480, 160)
        checkTap(Viewport(1920, 1080), 720, 240)
        checkTap(Viewport(1280, 802), 480, 201)
        checkTap(Viewport(1280, 960), 480, 280)
        checkTap(Viewport(2400, 1080), 960, 240)
        checkTap(Viewport(1680, 720, 80, 20), 710, 160)
        checkTap(Viewport(1680, 720, 100, 20,
            canvas = HumanRouteGestureSampler.Canvas(1680, 720, 80, 1660)), 710, 160)
        checkTap(Viewport(3040, 1904, canvas = HumanRouteGestureSampler.Canvas(1280, 802, 0, 1280)), 1140, 477)
    }

    @Test fun expandedMarginCannotBecomeAnEdgeTap() {
        start(Viewport(1280, 960))
        poll(80, 6, touch(10, 640, 90))
        assertTrue(recorder.stop().isEmpty())
    }

    @Test fun exactThresholdsAndLateSingles() {
        start()
        poll(600, 11, touch(10, 200, 540, 219))
        poll(950, 18, touch(610, 200, 540))
        poll(1400, 25, touch(1000, 200, 540, 220))
        poll(2000, 35, touch(1500, 1080, 540) + touch(1850, 1080, 540))
        poll(3000, 50, touch(2100, 200, 540) + touch(2701, 200, 540))
        val steps = recorder.stop()
        assertEquals(listOf("double_tap_360", "hold_drift", "nitro_pair", "nitro_cut", "nitro_cut"),
            steps.map { it.action })
        assertEquals(listOf(5, 18, 25, 35, 35), steps.map { it.progress })
        assertEquals(220L, steps[1].durationMs)
        assertEquals(350L, steps[2].durationMs)
    }

    @Test fun hudHistoryMultiTouchAndStopDrain() {
        start()
        poll(300, 32, event(90, 0, 180, 540))
        poll(420, 20, event(310, 5, 1070, 540, 1) + event(380, 6, 1070, 540, 1))
        poll(700, 100, event(650, 1, 180, 540))
        channel.data = touch(780, 640, 180)
        now = 860
        val steps = recorder.stop()
        assertEquals(listOf("hold_drift", "nitro_yellow", "tap"), steps.map { it.action })
        assertEquals(listOf(5, 32, 100), steps.map { it.progress })
        assertEquals(listOf(90L, 310L, 780L), steps.map { it.elapsedMs })
        assertTrue(channel.closed)
        val obj = JSONArray(recorder.toEventsJson()).getJSONObject(2)
        assertEquals("[640,180]", obj.getJSONArray("target").toString())
        assertEquals("human_sampled", obj.getString("source"))
    }

    @Test fun swipesCancelAndJitter() {
        start()
        poll(600, 20, event(10, 0, 400, 360) + event(100, 1, 800, 355) +
            event(200, 0, 810, 330) + event(300, 1, 420, 330) +
            event(350, 0, 640, 120) + event(390, 2, 640, 400) + event(430, 1, 640, 120) +
            event(450, 0, 150, 540) + event(480, 3, 0, 0) + event(520, 1, 150, 540))
        poll(900, 25, touch(650, 640, 180) + touch(710, 640, 180))
        poll(2900, 40, touch(2600, 640, 180))
        assertEquals(listOf("swipe_right", "swipe_left", "tap"), recorder.stop().map { it.action })
    }

    @Test fun optInAndFailureAreIsolatedFromAlgorithm() {
        recorder.start("A", "B")
        assertFalse(recorder.onHudProgress(5))
        channel.allowed = false
        assertFalse(recorder.startHuman("C", "D", standard, 0, channel))
        assertTrue(recorder.record(4, "swipe_right"))
        assertEquals("algo_recorded", recorder.stop().single().source)
        channel.allowed = true
        start()
        recorder.start("X", "Y")
        assertFalse(recorder.record(40, "swipe_left"))
        assertEquals("大桥海湾", recorder.currentTrack().first)
        channel.data = null
        assertFalse(recorder.onHudProgress(7))
        assertTrue(channel.closed)
        assertFalse(recorder.isRecording())
    }

    @Test fun boundedRecordingAndInvalidFrames() {
        start()
        poll(50, 0, event(10, 0, 640, 180))
        poll(80, 101, longArrayOf(80, 2))
        poll(100, 1, event(90, 1, 640, 180))
        assertEquals(0, recorder.eventCount())
        for (i in 1..210) poll(i * 200L + 100, i.coerceAtMost(100), touch(i * 200L, 640, 180))
        assertEquals(200, recorder.stop().size)
    }

    @Test fun ringWrapCancelsLostContactsAndDrainsOnce() {
        val buffer = GestureBuffer()
        for (count in listOf(1, 512, 513, 1023, 1024, 1025, 6200)) {
            for (i in 1..count) buffer.push(i.toLong(), 2, 7, 80, 100)
            val data = buffer.drain()
            assertEquals(minOf(count, 512) * 5, data.size)
            if (count > 512) assertEquals(3L, data[1])
            assertEquals(count.toLong(), data[data.size - 5])
            assertEquals((count - data.size / 5 + 1..count).map { it.toLong() },
                (data.indices step 5).map { data[it] })
            assertTrue(buffer.drain().isEmpty())
        }
    }

    @Test fun binderAdapterOnlyUsesOptInSamplingCalls() {
        val calls = mutableListOf<String>()
        val api = ITouchInjectorService::class.java
        val remote = Proxy.newProxyInstance(api.classLoader, arrayOf(api)) { _, method, _ ->
            calls.add(method.name)
            when (method.name) {
                "startHumanSampling" -> true
                "drainHumanSamples" -> touch(70, 640, 180)
                "stopHumanSampling" -> touch(340, 1070, 540)
                else -> error("unexpected service call")
            }
        } as ITouchInjectorService
        assertTrue(recorder.startHuman("A", "B", standard, 4, remote))
        assertTrue(recorder.onHudProgress(20, 300))
        now = 400
        val events = recorder.stop()
        assertEquals(listOf("tap", "nitro_yellow"), events.map { it.action })
        assertEquals(listOf(4, 20), events.map { it.progress })
        assertEquals(listOf("startHumanSampling", "drainHumanSamples", "stopHumanSampling"), calls)
    }

    @Test fun interruptedStreamDoesNotInventSingleTaps() {
        start()
        poll(100, 5, touch(30, 1080, 540))
        channel.data = null
        assertFalse(recorder.onHudProgress(10, 150))
        assertTrue(recorder.stop().isEmpty())
        assertTrue(channel.closed)
    }
}
