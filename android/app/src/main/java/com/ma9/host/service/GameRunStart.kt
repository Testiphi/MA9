package com.ma9.host.service

import com.ma9.host.input.BoundGameClient
import org.json.JSONObject
import java.io.File

internal object GameRunStart {
    const val LANDSCAPE_REQUIRED = "未进入横屏游戏，请手动打开目标游戏，横屏后从悬浮窗重新开始"
    private const val POLL_MS = 150L
    private const val TIMEOUT_MS = 15_000L

    // The caller supplies the installed mainland channels.
    fun target(dataRoot: File, installed: List<String>, recentTarget: String? = null): String {
        val config = File(dataRoot, "config/game_channel.json")
        val selected = if (!config.isFile) "" else runCatching {
            JSONObject(config.readText()).optString("selected_package", "").trim()
        }.getOrDefault("")
        return selected.takeIf { it in installed } ?: recentTarget?.takeIf { it in installed }
            ?: installed.singleOrNull().orEmpty()
    }

    fun requiresScreen(taskId: String) = taskId != "webhook_test" && taskId != "clear_interrupted"

    fun awaitScreenReady(
        target: String,
        hostForeground: () -> Boolean,
        landscape: () -> Boolean,
        stopping: () -> Boolean,
        gameForeground: () -> Boolean?,
        launch: (String) -> Boolean,
        fallback: (String) -> Boolean,
        nowMs: () -> Long = { System.nanoTime() / 1_000_000L },
        sleep: (Long) -> Unit = Thread::sleep,
    ): Boolean {
        if (stopping()) return false
        val fromHost = hostForeground()
        val allowed = target in BoundGameClient.MAINLAND_CHANNELS
        val started = nowMs()
        var observed = false
        var focusPending = false
        var requested = false
        val retryAfter = if (fromHost) 3000L else 1500L
        var retried = false
        var wasWide = false
        var nextCheck = 0L
        while (!stopping()) {
            val elapsed = nowMs() - started
            if (elapsed > TIMEOUT_MS) break
            val host = hostForeground()
            val wide = landscape()
            val retryDue = requested && !retried && !observed && elapsed >= retryAfter
            // A dispatch, a paused host and a landscape desktop are all insufficient.
            // Remember a transition to suppress duplicate launches, never to admit a stale frame.
            if (!host && (elapsed >= nextCheck || retryDue || (wide && !wasWide))) {
                nextCheck = elapsed + 750L
                val focused = gameForeground()
                if (stopping() || nowMs() - started > TIMEOUT_MS) return false
                // Do not relaunch a landscape game just because a focus probe timed out.
                focusPending = focused == null
                if (focused == true) {
                    observed = true
                    // A binder read may span a rotation. Revalidate before handing off capture.
                    if (wide && !hostForeground() && landscape()) return !stopping()
                }
            }
            wasWide = wide
            if (!observed && !retried && !(wide && !host && focusPending)) {
                if (!allowed || stopping()) return false
                if (!requested) requested = launch(target)
                if (!requested || retryDue) {
                    retried = true
                    if (stopping()) return false
                    val dispatched = fallback(target)
                    if (!dispatched && !requested) return false
                }
            }
            if (elapsed >= TIMEOUT_MS || stopping()) break
            sleep(POLL_MS)
        }
        return false
    }
}
