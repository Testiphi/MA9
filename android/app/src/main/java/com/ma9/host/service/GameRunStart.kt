package com.ma9.host.service

import com.ma9.host.input.BoundGameClient
import com.ma9.host.input.InputMode
import org.json.JSONObject
import java.io.File

internal object GameRunStart {
    const val LANDSCAPE_REQUIRED = "未进入横屏游戏，请手动打开目标游戏，横屏后从悬浮窗重新开始"
    private const val POLL_MS = 150L
    private const val TIMEOUT_MS = 15_000L

    fun target(
        dataRoot: File, installed: List<String>, recentTarget: String? = null,
        foreground: String? = null, componentEnabled: (String) -> Boolean = { false },
    ): String {
        val available = BoundGameClient.MAINLAND_CHANNELS.values.filter {
            it.pkg in installed || it.pkg == foreground || runCatching { componentEnabled(it.launcherComponent) }.getOrDefault(false)
        }.map { it.pkg }
        val config = File(dataRoot, "config/game_channel.json")
        val selected = if (!config.isFile) "" else runCatching {
            JSONObject(config.readText()).optString("selected_package", "").trim()
        }.getOrDefault("")
        // Even the explicit ActivityInfo lookup can be filtered. Never guess an unselected package.
        if (available.isEmpty() && selected in BoundGameClient.MAINLAND_CHANNELS) return selected
        return selected.takeIf { it in available } ?: foreground?.takeIf { it in available }
            ?: recentTarget?.takeIf { it in available } ?: available.singleOrNull().orEmpty()
    }

    fun launchers(pkg: String, resolved: String?): List<String> {
        val entry = BoundGameClient.MAINLAND_CHANNELS[pkg] ?: return emptyList()
        val launcher = resolved?.takeIf { it.startsWith("$pkg/") && it.length > pkg.length + 1 }
        return listOfNotNull(launcher, entry.launcherComponent).distinct()
    }

    fun requiresScreen(taskId: String) = taskId != "webhook_test" && taskId != "clear_interrupted"

    class Channels(mode: InputMode, connected: Boolean, remoteUid: () -> Int) {
        val accessibilityOnly = mode == InputMode.ACCESSIBILITY
        // AUTO can still bind on demand for a retry. An explicit selection never consults the other backend.
        val autoAccessibility = mode == InputMode.AUTO && connected && remoteUid() < 0

        fun foreground(target: String, window: String?, shellWindow: () -> String?): Boolean? {
            fun matches(pkg: String) = pkg in BoundGameClient.MAINLAND_CHANNELS &&
                (target.isEmpty() || pkg == target)
            return when {
                window != null && matches(window) -> true
                accessibilityOnly || (autoAccessibility && window != null) ->
                    if (window == "") null else false // null service is offline, not a missing window event
                else -> shellWindow()?.let(::matches)
            }
        }
    }

    fun awaitScreenReady(
        target: String,
        hostForeground: () -> Boolean,
        landscape: () -> Boolean,
        stopping: () -> Boolean,
        gameForeground: () -> Boolean?,
        launch: (String) -> Boolean,
        fallback: (String) -> Boolean,
        nowMs: () -> Long = { System.nanoTime() / 1_000_000L },
        accessibilityOnly: Boolean = false,
        autoAccessibility: Boolean = false,
        sleep: (Long) -> Unit = Thread::sleep,
    ): Boolean {
        if (stopping()) return false
        val fromHost = hostForeground()
        val allowed = target in BoundGameClient.MAINLAND_CHANNELS
        val started = nowMs()
        var observed = false
        var focusPending = false
        var requested = false
        var launchedPortrait = false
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
                // A missing accessibility event can persist until the host brings the task forward.
                focusPending = focused == null
                // Some accessibility services lose the activity event during an SDK splash.
                if (focused == true || (focusPending && (accessibilityOnly || autoAccessibility) && launchedPortrait && wide)) {
                    observed = true
                    // A binder read may span a rotation. Revalidate before handing off capture.
                    if (wide && !hostForeground() && landscape()) return !stopping()
                }
            }
            wasWide = wide
            // A window event can arrive after the first landscape sample, even with no visible packages.
            val waitForFocus = wide && !host && (target.isEmpty() ||
                (focusPending && !accessibilityOnly && !autoAccessibility))
            if (!observed && !retried && !waitForFocus) {
                if (!allowed || stopping()) return false
                if (!requested) {
                    requested = launch(target)
                    launchedPortrait = requested && !wide
                    // One launcher request is enough. Require actual foreground evidence
                    // if we started in landscape; an accepted intent alone proves nothing.
                    if (wide && focusPending && (accessibilityOnly || autoAccessibility)) {
                        retried = true
                        nextCheck = elapsed + POLL_MS
                    }
                }
                if (!retried && (!requested || retryDue)) {
                    retried = true
                    if (stopping()) return false
                    val dispatched = !accessibilityOnly && fallback(target)
                    if (!dispatched && !requested) return false
                }
            }
            if (elapsed >= TIMEOUT_MS || stopping()) break
            sleep(POLL_MS)
        }
        return false
    }
}
