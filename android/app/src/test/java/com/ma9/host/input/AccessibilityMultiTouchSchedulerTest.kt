package com.ma9.host.input

import com.ma9.host.input.AccessibilityMultiTouchScheduler.Op
import com.ma9.host.input.AccessibilityMultiTouchScheduler.Stroke
import org.junit.Assert.*
import org.junit.Test

class AccessibilityMultiTouchSchedulerTest {
    private val work = ArrayDeque<() -> Unit>()
    private val timers = mutableListOf<() -> Unit>()
    private val frames = mutableListOf<List<Stroke>>()
    private val callbacks = mutableListOf<(Boolean) -> Unit>()
    private var epoch = 7L
    private var accepted = true
    private val rejects = GestureRejections()
    private val scheduler = AccessibilityMultiTouchScheduler(
        observe = { at, ok, elapsed -> rejects.record(at, ok, elapsed) },
        current = { epoch == it },
        post = { delay, task -> if (delay == 0L) work.addLast(task) else timers.add(task) },
    ) { frame, cb ->
        frames.add(frame)
        callbacks.add(cb)
        accepted
    }

    private fun drain() {
        while (work.isNotEmpty()) work.removeFirst()()
    }

    private fun complete(index: Int = callbacks.lastIndex, ok: Boolean = true) {
        callbacks[index](ok)
        drain()
    }

    @Test fun onlyThreeConsecutiveFastRefusalsInOneEpochBlock() {
        fun fast() = rejects.record(epoch, false, 14_999_999)
        repeat(2) { assertFalse(fast()) }
        assertFalse(rejects.record(epoch, false, 15_000_000))
        repeat(2) { assertFalse(fast()) }
        assertFalse(rejects.record(epoch, true, 1))
        repeat(2) { assertFalse(fast()) }
        epoch++
        repeat(2) { assertFalse(fast()) }
        assertTrue(fast())
        assertFalse(GestureRejections().blocked)
    }

    @Test fun expiredAndCleanupCallbacksDoNotContributeToImmediateRefusals() {
        down()
        scheduler.releaseAll()
        complete(0, false)
        complete(1, false)
        accepted = false
        repeat(2) { assertFalse(down().join()) }
        assertFalse(rejects.blocked)
        assertFalse(down().join())
        assertTrue(rejects.blocked)
    }

    private val brake = floatArrayOf(23f, 45f)
    private val route = floatArrayOf(67f, 89f)
    private fun stroke(slot: Int) = frames.last().single { it.slot == slot }
    private fun down() = scheduler.submit(Op.DOWN, 1, epoch, brake).also { drain() }

    @Test fun driftContinuesWhileRouteTapAndSwipeRunToCompletion() {
        val drift = down()
        assertFalse(stroke(1).continued)
        val tap = scheduler.submit(Op.TAP, 3, epoch, route, 55)
        drain()
        assertEquals(1, frames.size)
        complete()
        assertTrue(drift.join())
        assertEquals(listOf(1, 3), frames.last().map { it.slot })
        assertFalse(stroke(3).continued)
        assertEquals(0L, stroke(1).startMs)
        assertEquals(1L, stroke(3).startMs)
        assertEquals(55L, stroke(3).duration)
        assertEquals(56L, stroke(1).duration)
        assertFalse(stroke(3).keep)
        assertFalse(tap.isDone)
        val swipe = scheduler.submit(Op.SWIPE, 3, epoch, route + floatArrayOf(87f, 89f, 87f, 49f), 120)
        complete()
        assertTrue(tap.join())
        assertFalse(stroke(3).continued)
        assertEquals(1L, stroke(3).startMs)
        assertArrayEquals(route + floatArrayOf(87f, 89f), stroke(3).points, 0.001f)
        repeat(2) {
            val end = stroke(3).points.takeLast(2)
            complete()
            assertTrue(stroke(3).continued)
            assertEquals(0L, stroke(3).startMs)
            assertEquals(end, stroke(3).points.take(2))
        }
        assertEquals(listOf(87f, 49f), stroke(3).points.takeLast(2))
        assertFalse(stroke(3).keep)
        complete()
        assertTrue(swipe.join())
        assertTrue(frames.drop(1).all { it.first().let { s -> s.slot == 1 && s.continued && s.keep } })
        scheduler.submit(Op.UP, 1, epoch)
        drain()
        assertEquals(1, frames.last().single().slot)
        assertFalse(stroke(1).keep)
    }

    @Test fun upNeverOvertakesDownAndOnlyReleasesItsOwnSlot() {
        val a = scheduler.submit(Op.DOWN, 1, epoch, brake)
        val b = scheduler.submit(Op.DOWN, 3, epoch, route)
        val up = scheduler.submit(Op.UP, 3, epoch)
        drain()
        assertEquals(2, frames.single().size)
        val move = scheduler.submit(Op.MOVE, 1, epoch, route)
        complete()
        assertTrue(a.join() && b.join())
        assertFalse(stroke(3).keep)
        assertTrue(stroke(3).continued)
        assertArrayEquals(brake + route, stroke(1).points, 0f)
        complete()
        assertTrue(up.join() && move.join())
        scheduler.submit(Op.UP, 1, epoch)
        drain()
        assertArrayEquals(route, frames.last().single().points, 0f)
    }

    @Test fun barrierInvalidatesQueueAndOldSuccessAndCancellationCannotTouchNextRun() {
        val a = scheduler.submit(Op.DOWN, 1, epoch, brake)
        val b = scheduler.submit(Op.DOWN, 3, epoch, route)
        drain()
        val queued = scheduler.submit(Op.TAP, 2, epoch, brake, 40)
        scheduler.submit(Op.BARRIER, 0, epoch)
        assertFalse(a.join() || b.join() || queued.join())
        assertEquals(2, frames.last().size)
        assertTrue(frames.last().all { it.continued && !it.keep })
        val next = down()
        complete(0)
        assertEquals(2, frames.size)
        complete(1)
        assertFalse(stroke(1).continued)
        complete(0, false)
        complete(1, false)
        timers.first()()
        assertFalse(next.isDone)
        assertEquals(3, frames.size)
        complete(2)
        assertTrue(next.join())
        complete(2, false)
        assertEquals(3, frames.size)
        assertTrue(stroke(1).keep)
    }

    @Test fun disconnectAndEpochInvalidationNeverRenewTouches() {
        val a = down()
        epoch++
        complete()
        assertFalse(a.join())
        assertFalse(stroke(1).keep)
        complete()
        val b = down()
        scheduler.close()
        assertFalse(b.join())
        assertFalse(scheduler.active)
        assertFalse(stroke(1).keep)
        complete()
        assertFalse(down().join())
        assertEquals(4, frames.size)
    }

    @Test fun timeoutClosesHoldsAndLateCallbackDoesNotReplayTap() {
        val hold = down()
        val tap = scheduler.submit(Op.TAP, 3, epoch, route, 80)
        complete()
        assertTrue(hold.join())
        timers.last()()
        assertFalse(tap.join())
        assertTrue(frames.last().all { it.continued && !it.keep })
        complete(1)
        complete()
        assertEquals(3, frames.size)
    }

    @Test fun cancelledAndRejectedGesturesFailOnceWithoutRecreatingThePointer() {
        val hold = down()
        complete(ok = false)
        assertFalse(hold.join())
        assertFalse(stroke(1).keep)
        complete()
        accepted = false
        assertFalse(down().join())
        assertFalse(scheduler.submit(Op.DOWN, 10, epoch, brake).join())
        assertEquals(3, frames.size)
    }

    @Test fun barrierBeforeFirstPumpSendsNothing() {
        val hold = scheduler.submit(Op.DOWN, 1, epoch, brake)
        scheduler.releaseAll()
        drain()
        assertFalse(hold.join())
        assertTrue(frames.isEmpty())
    }

    @Test fun stationaryHoldParksUntilNextActionWithoutEmptyContinuationOrExtraDown() {
        val start = down()
        complete()
        assertTrue(start.join())
        val same = scheduler.submit(Op.MOVE, 1, epoch, brake)
        drain()
        assertTrue(same.join())
        assertEquals(1, frames.size)
        scheduler.submit(Op.DOWN, 2, epoch, route)
        drain()
        assertEquals(listOf(1), frames.last().filter { it.startMs == 0L }.map { it.slot })
        assertTrue(stroke(1).continued)
        assertFalse(stroke(2).continued)
        complete()
        scheduler.releaseAll()
        assertEquals(2, frames.last().size)
        assertTrue(scheduler.submit(Op.UP, 1, epoch).getNow(false))
    }

    @Test fun slowSwipeDoesNotDispatchMotionlessIntermediateContinuations() {
        val swipe = scheduler.submit(Op.SWIPE, 3, epoch, route + floatArrayOf(69f, 89f), 400)
        drain()
        assertEquals(200L, stroke(3).duration)
        complete()
        assertFalse(stroke(3).keep)
        assertEquals(200L, stroke(3).duration)
        complete()
        assertTrue(swipe.join())
    }
}
