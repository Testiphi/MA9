package com.ma9.host.runtime

import com.ma9.host.input.ITouchInjectorService
import org.json.JSONArray
import org.json.JSONObject

/**
 * Pure-JVM lightweight in-app race action recorder producing compact JSON events
 * ready for pure-data `MA9R1:<base64url>` route share encoding.
 *
 * Stores ONLY bounded action/progress/timing tuples (zero full-frame image retention,
 * zero network I/O, zero spending authority).
 */
internal class LightweightRouteRecorder(
    private val clockMs: () -> Long = { System.nanoTime() / 1_000_000L },
) {
    companion object {
        const val MAX_EVENTS = 200
        val ALLOWED_ACTIONS = setOf(
            "swipe_left", "swipe_right", "tap", "hold_drift", "double_tap_360",
            "nitro_yellow", "nitro_blue", "nitro_orange", "nitro_sw", "nitro_cut", "nitro_pair",
        )
    }

    data class RecordedStep(
        val progress: Int,
        val elapsedMs: Long,
        val action: String,
        val durationMs: Long = 0L,
        val target: Pair<Int, Int>? = null,
        val source: String = "algo_recorded",
    )

    internal interface HumanInput {
        fun open(): Boolean
        fun drain(): LongArray?
        fun close(): LongArray
    }

    internal var tapeSink: ((CustomEventTapeManager.Step) -> Unit)? = null
    private var input: HumanInput? = null
    private var human: HumanRouteGestureSampler? = null
    private val lock = Any()
    private val steps = mutableListOf<RecordedStep>()
    private var active = false
    private var city: String = ""
    private var track: String = ""
    private var startedAtMs: Long = 0L
    private var lastProgress: Int = 0

    fun isRecording(): Boolean = synchronized(lock) { active }
    fun eventCount(): Int = synchronized(lock) { steps.size }
    fun currentTrack(): Pair<String, String> = synchronized(lock) { city to track }

    fun start(cityName: String, trackName: String) = synchronized(lock) {
        if (human != null) return@synchronized
        reset(cityName, trackName)
    }

    private fun reset(cityName: String, trackName: String) {
        city = cityName.trim().take(96)
        track = trackName.trim().take(96)
        steps.clear()
        startedAtMs = clockMs()
        lastProgress = 0
        active = true
    }

    fun record(progress: Int, action: String, durationMs: Long = 0L): Boolean = synchronized(lock) {
        if (!active || human != null || steps.size >= MAX_EVENTS) return false
        val cleanAction = action.trim()
        if (cleanAction !in ALLOWED_ACTIONS) return false
        val clamped = progress.coerceIn(lastProgress, 100)
        val elapsed = (clockMs() - startedAtMs).coerceAtLeast(0L)
        val prev = steps.lastOrNull()
        if (prev != null && prev.action == cleanAction && prev.progress == clamped && elapsed - prev.elapsedMs < 120L) {
            return false
        }
        lastProgress = clamped
        steps.add(RecordedStep(clamped, elapsed, cleanAction, durationMs.coerceIn(0L, 15_000L)))
        true
    }

    /** Explicit opt-in only. Call start, HUD polls and stop on the host's race worker. */
    fun startHuman(
        city: String, track: String, viewport: HumanRouteGestureSampler.Viewport,
        progress: Int, service: ITouchInjectorService,
    ) = startHuman(city, track, viewport, progress, object : HumanInput {
        override fun open() = service.startHumanSampling()
        override fun drain() = service.drainHumanSamples()
        override fun close() = service.stopHumanSampling()
    })

    @Synchronized
    fun startHuman(
        city: String, track: String, viewport: HumanRouteGestureSampler.Viewport,
        progress: Int, channel: HumanInput,
    ): Boolean {
        if (input != null || city.isBlank() || track.isBlank() || progress !in 0..100) return false
        if (!runCatching { channel.open() }.getOrDefault(false)) return false
        synchronized(lock) {
            reset(city, track)
            input = channel
            human = HumanRouteGestureSampler(viewport, startedAtMs, ::insertHuman, tapeSink).also {
                it.progress(startedAtMs, progress)
            }
        }
        return true
    }

    // Holds, swipes and delayed singles can complete out of order. Keep the original DOWN time.
    private fun insertHuman(step: RecordedStep) {
        if (steps.size >= MAX_EVENTS || steps.any {
                it.progress == step.progress && it.action == step.action && it.target == step.target &&
                    kotlin.math.abs(step.elapsedMs - it.elapsedMs) < 120
            }) return
        val next = steps.indexOfFirst { it.elapsedMs > step.elapsedMs }
        if (next < 0) steps.add(step) else steps.add(next, step)
    }

    @Synchronized
    fun onHudProgress(progress: Int, uptimeMs: Long = clockMs()): Boolean {
        val channel = input ?: return false
        val rows = runCatching { channel.drain() }.getOrNull()
        if (rows == null) {
            runCatching { channel.close() }
            endRecording(null, interrupted = true)
            return false
        }
        synchronized(lock) {
            human?.progress(uptimeMs, progress)
            human?.accept(rows, uptimeMs)
        }
        return true
    }

    @Synchronized
    fun stop(): List<RecordedStep> {
        val tail = input?.let { runCatching { it.close() }.getOrNull() }
        return endRecording(tail, interrupted = input != null && tail == null)
    }

    private fun endRecording(tail: LongArray?, interrupted: Boolean): List<RecordedStep> {
        return synchronized(lock) {
            if (tail != null) human?.accept(tail, clockMs())
            if (!interrupted) human?.finish()
            input = null
            human = null
            active = false
            steps.toList()
        }
    }

    fun toEventsJson(): String = synchronized(lock) {
        val arr = JSONArray()
        for (step in steps) {
            val obj = JSONObject()
                .put("progress", step.progress)
                .put("elapsed_ms", step.elapsedMs)
                .put("action", step.action)
                .put("source", step.source)
            step.target?.let { obj.put("target", JSONArray().put(it.first).put(it.second)) }
            if (step.durationMs > 0L) obj.put("duration_ms", step.durationMs)
            arr.put(obj)
        }
        arr.toString()
    }
}
