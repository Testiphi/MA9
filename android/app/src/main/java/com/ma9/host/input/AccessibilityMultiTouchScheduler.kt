package com.ma9.host.input

import java.util.PriorityQueue
import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import kotlin.math.hypot

internal class GestureRejections {
    private var epoch = -1L
    private var count = 0
    @Volatile var blocked = false
        private set

    @Synchronized fun record(at: Long, completed: Boolean, elapsedNs: Long): Boolean {
        if (blocked || at < 0) return false
        if (epoch != at) count = 0
        epoch = at
        count = if (completed || elapsedNs >= 15_000_000L) 0 else count + 1
        blocked = count >= 3
        return blocked
    }
}

/** One dispatch at a time. Each frame carries every still-down pointer, including stationary ones.
 * [post] queues work on the gesture callback looper, even for zero delay. Never wait on that looper.
 */
internal class AccessibilityMultiTouchScheduler(
    private val current: (Long) -> Boolean,
    private val post: (Long, () -> Unit) -> Unit,
    private val observe: (Long, Boolean, Long) -> Unit = { _, _, _ -> },
    private val dispatch: (List<Stroke>, DispatchResult) -> Boolean,
) {
    class DispatchResult(private val result: (Boolean, Long) -> Unit) : (Boolean) -> Unit {
        private var started = System.nanoTime()
        fun markSent() { started = System.nanoTime() }
        override fun invoke(ok: Boolean) = result(ok, System.nanoTime() - started)
    }

    enum class Op { BARRIER, UP, MOVE, DOWN, TAP, SWIPE }
    data class Stroke(
        val slot: Int, val points: FloatArray, val duration: Long,
        val continued: Boolean, val keep: Boolean, val startMs: Long = 0L,
    )
    private class Request(val op: Op, val slot: Int, val points: FloatArray, val duration: Long, val seq: Long) {
        val result = CompletableFuture<Boolean>()
        var elapsed = 0L
        val finite get() = op == Op.TAP || op == Op.SWIPE

        // Split by arc length, not vertex count: SwipeGeometry's anti-fling tail is densely sampled.
        private val lengths by lazy {
            FloatArray(points.size / 2).also { a ->
                for (i in 1..a.lastIndex) {
                    val j = 2 * i
                    a[i] = a[i - 1] + hypot(points[j] - points[j - 2], points[j + 1] - points[j - 1])
                }
            }
        }

        fun advance(start: FloatArray, slice: Long): FloatArray {
            val before = elapsed
            if (op == Op.TAP) {
                elapsed = duration
                return start
            }
            // A stationary intermediate continuation produces no MotionEvent. Merge very
            // slow sub-pixel pieces until the display point moves or we reach the UP.
            while (true) {
                elapsed = minOf(duration, elapsed + slice)
                val path = segment(start, before)
                if (elapsed == duration || (0..1).any {
                        kotlin.math.abs(path[path.size - 2 + it] - start[it]) >= 1f
                    }) return path
            }
        }

        private fun segment(start: FloatArray, before: Long): FloatArray {
            val from = lengths.last() * before / duration
            val to = lengths.last() * elapsed / duration
            val path = ArrayList<Float>()
            path.add(start[0])
            path.add(start[1])
            for (i in 1..lengths.lastIndex) {
                val j = 2 * i
                if (lengths[i] <= from) continue
                if (lengths[i] >= to && elapsed < duration) {
                    val t = (to - lengths[i - 1]) / (lengths[i] - lengths[i - 1])
                    for (k in j..j + 1) path.add(points[k - 2] + t * (points[k] - points[k - 2]))
                    break
                }
                path.add(points[j])
                path.add(points[j + 1])
            }
            return path.toFloatArray()
        }
    }

    private class Contact(var end: FloatArray, val motion: Request?)
    private val contacts = linkedMapOf<Int, Contact>()
    private val pending = PriorityQueue(compareBy<Request>({ it.op }, { it.seq }))
    private var sequence = 0L
    private var generation = 0L
    private var epoch = -1L
    private var flight: Any? = null
    private var retained = listOf<Stroke>()
    private var finishing = listOf<Request>()
    @Volatile var active = true
        private set

    fun perform(op: Op, slot: Int, epoch: Long, points: FloatArray = floatArrayOf(), ms: Long = 0): Boolean {
        val result = submit(op, slot, epoch, points, ms)
        try {
            return result.get(ms + 2200L, TimeUnit.MILLISECONDS)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
        } catch (_: TimeoutException) {
            // Never replay a gesture whose delivery is uncertain.
        }
        synchronized(this) { if (!result.isDone) releaseAll() }
        return false
    }

    @Synchronized fun submit(
        op: Op, slot: Int, at: Long, points: FloatArray = floatArrayOf(), ms: Long = 0,
    ): CompletableFuture<Boolean> {
        if (op == Op.BARRIER) {
            releaseAll()
            return CompletableFuture.completedFuture(true)
        }
        if (!active || !current(at) || slot !in 0..9 || pending.size >= 64 ||
            (op != Op.UP && (points.size < 2 || points.size % 2 != 0 || points.any { !it.isFinite() || it < 0 })) ||
            (op == Op.SWIPE && points.size < 4) || (op in listOf(Op.TAP, Op.SWIPE) && ms !in 1..2500)
        ) return CompletableFuture.completedFuture(false)
        if (op == Op.UP && slot !in contacts && pending.none { it.slot == slot }) {
            return CompletableFuture.completedFuture(true)
        }
        if (epoch != at && epoch >= 0) releaseAll()
        epoch = at
        val request = Request(op, slot, points.copyOf(), ms, sequence++)
        pending.add(request)
        if (flight == null && pending.size == 1) schedulePump()
        return request.result
    }

    private fun schedulePump() {
        val ticket = generation
        post(0) { synchronized(this) { if (ticket == generation && flight == null) pump() } }
    }

    private fun pump() {
        if (!active || !current(epoch)) return releaseAll()
        val previous = contacts.keys.toSet()
        val commands = linkedMapOf<Int, Request>()
        // Prioritise releases across slots but never let UP overtake its own DOWN.
        val first = pending.groupBy { it.slot }.mapValues { it.value.minBy(Request::seq) }
        val deferred = mutableListOf<Request>()
        while (pending.isNotEmpty()) {
            val r = pending.remove()
            if (first[r.slot] !== r) {
                deferred.add(r)
                continue
            }
            val old = contacts[r.slot]
            if (old?.motion != null) {
                deferred.add(r)
                continue
            }
            if ((r.op == Op.UP || r.op == Op.MOVE) != (old != null)) {
                r.result.complete(r.op == Op.UP)
                continue
            }
            if (r.op == Op.MOVE && old != null && old.end.contentEquals(r.points)) {
                r.result.complete(true)
                continue
            }
            if (old == null) contacts[r.slot] = Contact(r.points.copyOf(2), r.takeIf { it.finite })
            commands[r.slot] = r
        }
        pending.addAll(deferred)
        // A willContinue pointer remains down between commands. Do not renew idle holds
        // with an empty motion sequence (Android would cancel it).
        if (commands.isEmpty() && contacts.values.none { it.motion != null }) {
            if (pending.isNotEmpty()) schedulePump()
            return
        }
        val ms = if (commands.isNotEmpty() && commands.values.all { it.op == Op.UP }) 8L else 40L
        val parts = contacts.map { (slot, c) ->
            val r = commands[slot]
            val motion = c.motion
            val before = motion?.elapsed ?: 0L
            val path = when {
                motion != null -> motion.advance(c.end, ms)
                r?.op == Op.MOVE -> c.end + r.points
                else -> c.end
            }
            c.end = path.copyOfRange(path.size - 2, path.size)
            val keep = if (motion != null) motion.elapsed < motion.duration else r?.op != Op.UP
            // Android matches step zero against exactly the old pointers. Add new fingers
            // one millisecond later in this same GestureDescription.
            val start = if (previous.isNotEmpty() && slot !in previous) 1L else 0L
            val duration = if (motion == null) ms else (motion.elapsed - before).coerceAtLeast(2L)
            Stroke(slot, path, duration, slot in previous, keep, start)
        }
        val end = parts.maxOf { it.startMs + it.duration }
        val frame = parts.map { if (it.keep) it.copy(duration = end - it.startMs) else it }
        finishing = commands.values.filterNot { it.finite } + contacts.values.mapNotNull {
            it.motion?.takeIf { m -> m.elapsed == m.duration }
        }
        send(frame, closing = false)
    }

    private fun send(frame: List<Stroke>, closing: Boolean) {
        val token = Any()
        val ticket = generation
        flight = token
        fun finish(ok: Boolean) = synchronized(this) {
            if (ticket != generation || flight !== token) return@synchronized
            flight = null
            if (!closing) {
                if (!ok || !current(epoch)) {
                    releaseAll()
                    return@synchronized
                }
                frame.filterNot { it.keep }.forEach { contacts.remove(it.slot) }
                val done = finishing
                finishing = emptyList()
                done.forEach { it.result.complete(true) }
            }
            if (active && (contacts.values.any { it.motion != null } || pending.isNotEmpty())) schedulePump()
        }
        val at = epoch
        fun result(ok: Boolean, elapsed: Long) = post(0) {
            // Notify outside the scheduler lock, before waking the gesture worker.
            if (!closing && synchronized(this) { ticket == generation && flight === token && current(at) })
                observe(at, ok, elapsed)
            finish(ok)
        }
        val accepted = runCatching { dispatch(frame, DispatchResult(::result)) }
            .getOrElse { finish(false); return }
        if (!accepted) result(false, 0L)
        else {
            retained = frame.filter { it.keep }
            post(1000L + frame.maxOf { it.startMs + it.duration }) { finish(false) }
        }
    }

    // BARRIER bypasses the queue. Invalidate both queued pumps and in-flight callbacks before
    // sending only terminal continuations. No synthetic DOWN, including on timeout or unbind.
    @Synchronized fun releaseAll() {
        if (contacts.isEmpty() && pending.isEmpty() && finishing.isEmpty()) return
        generation++
        flight = null
        val cancelled = pending + finishing + contacts.values.mapNotNull { it.motion }
        val ends = retained.map {
            Stroke(it.slot, it.points.takeLast(2).toFloatArray(), 8, continued = true, keep = false)
        }
        retained = emptyList()
        contacts.clear()
        pending.clear()
        finishing = emptyList()
        epoch = -1
        if (ends.isNotEmpty()) send(ends, closing = true)
        cancelled.forEach { it.result.complete(false) }
    }

    @Synchronized fun close() {
        active = false
        releaseAll()
    }
}
