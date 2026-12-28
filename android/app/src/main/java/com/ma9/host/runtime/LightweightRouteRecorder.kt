package com.ma9.host.runtime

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
    )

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
        city = cityName.trim().take(96)
        track = trackName.trim().take(96)
        steps.clear()
        startedAtMs = clockMs()
        lastProgress = 0
        active = true
    }

    fun record(progress: Int, action: String, durationMs: Long = 0L): Boolean = synchronized(lock) {
        if (!active || steps.size >= MAX_EVENTS) return false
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

    fun stop(): List<RecordedStep> = synchronized(lock) {
        active = false
        steps.toList()
    }

    fun toEventsJson(): String = synchronized(lock) {
        val arr = JSONArray()
        for (step in steps) {
            val obj = JSONObject()
                .put("progress", step.progress)
                .put("elapsed_ms", step.elapsedMs)
                .put("action", step.action)
            if (step.durationMs > 0L) obj.put("duration_ms", step.durationMs)
            arr.put(obj)
        }
        arr.toString()
    }
}
