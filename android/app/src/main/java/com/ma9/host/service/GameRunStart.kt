package com.ma9.host.service

import com.ma9.host.input.BoundGameClient
import com.ma9.host.input.InputMode
import org.json.JSONObject
import java.io.File

internal object GameRunStart {
    const val FULLSCREEN_REQUIRED = "检测到游戏处于小窗/分屏或副屏模式，请先切换为主屏全屏后再启动"
    fun blocked(displayId: Int?, multiWindow: Boolean, window: String?) =
        (displayId != null && displayId != 0) || multiWindow || window == BoundGameClient.WINDOW_BLOCKED

    fun recoveryAllowed(target: String?, game: String?, displayId: Int?, blocked: Boolean, width: Int, height: Int) =
        !blocked && displayId == 0 && width > height && height > 0 && target != null &&
            if (BoundGameClient.scoped(target)) game == target
            else BoundGameClient.known(game) && (target.isEmpty() || game == target)
    const val MANUAL_HINT = "请切入分身内的横屏游戏，从悬浮窗点击开始"

    fun inputsOffline(accessibility: Boolean, remoteUid: Int) = !accessibility && remoteUid < 0
    const val INPUT_OFFLINE = "无障碍触控已离线，Shizuku 未连接。" + com.ma9.host.runtime.QueueRunPolicy.ACCESSIBILITY_LOST

    fun bindSession(window: String?, selected: String, host: String, home: String?): String? {
        if (selected == BoundGameClient.MANUAL && window == selected) return selected
        val candidate = BoundGameClient.session(window) ?: return null
        if (selected != BoundGameClient.MANUAL && candidate.packageName != selected) return null
        return window.takeIf { BoundGameClient.manualCandidate(candidate.packageName, host, home) }
    }

    const val LANDSCAPE_REQUIRED = "未进入横屏游戏，请手动打开目标游戏，横屏后从悬浮窗重新开始"
    private const val POLL_MS = 150L
    private const val STABLE_LANDSCAPE_MS = 750L
    private const val TIMEOUT_MS = 15_000L

    fun target(
        dataRoot: File, installed: List<String>, recentTarget: String? = null,
        foreground: String? = null, componentEnabled: (String) -> Boolean = { false },
    ): String {
        val available = BoundGameClient.channels.values.filter {
            it.pkg in installed || it.pkg == foreground || runCatching { componentEnabled(it.launcherComponent) }.getOrDefault(false)
        }.map { it.pkg }
        val config = File(dataRoot, "config/game_channel.json")
        val selected = if (!config.isFile) "" else runCatching {
            JSONObject(config.readText()).optString("selected_package", "").trim()
        }.getOrDefault("")
        if (selected == BoundGameClient.MANUAL) return selected
        // Even the explicit ActivityInfo lookup can be filtered. Never guess an unselected package.
        if (available.isEmpty() && selected in BoundGameClient.MAINLAND_CHANNELS) return selected
        return selected.takeIf { it in available } ?: foreground?.takeIf { it in available }
            ?: recentTarget?.takeIf { it in available } ?: available.singleOrNull().orEmpty()
    }

    fun launchers(pkg: String, resolved: String?): List<String> {
        val entry = BoundGameClient.channels[pkg] ?: return emptyList()
        val launcher = resolved?.takeIf { it.startsWith("$pkg/") && it.length > pkg.length + 1 }
        return listOfNotNull(launcher, entry.launcherComponent).distinct()
    }

    fun requiresScreen(taskId: String) = taskId != "webhook_test" && taskId != "clear_interrupted"

    class Channels(mode: InputMode, connected: Boolean, remoteUid: () -> Int) {
        val accessibilityOnly = mode == InputMode.ACCESSIBILITY
        val autoAccessibility = mode == InputMode.AUTO && connected && remoteUid() < 0
        val usesAccessibility = accessibilityOnly || autoAccessibility

        fun foreground(target: String, window: String?, shellWindow: () -> String?): Boolean? {
            fun matches(windowId: String): Boolean {
                val pkg = BoundGameClient.session(windowId)?.packageName ?: windowId
                return BoundGameClient.known(pkg) && (target.isEmpty() || pkg == target)
            }
            return when {
                !usesAccessibility -> shellWindow()?.let(::matches) ?: window?.takeIf(::matches)?.let { true }
                window != null && matches(BoundGameClient.gameForWindow(window, target)) -> true
                else -> if (window == "") null else false // null service is offline, not a missing window event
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
        targetInstalled: Boolean = false,
        fromOverlay: Boolean = false,
        windowBlocked: () -> Boolean = { false },
        paused: () -> Boolean = { false },
        sleep: (Long) -> Unit = Thread::sleep,
    ): Boolean {
        if (stopping()) return false
        val fromHost = hostForeground()
        val manual = target == BoundGameClient.MANUAL
        if (manual && (!fromOverlay || fromHost)) return false
        val allowed = BoundGameClient.known(target)
        var started = nowMs()
        var observed = false
        var focusPending = false
        var requested = false
        val usesAccessibility = accessibilityOnly || autoAccessibility
        val overlayStart = fromOverlay && !fromHost && allowed
        var stableSince: Long? = null
        var conflictingWindow = false
        val retryAfter = if (fromHost) 3000L else 1500L
        var retried = false
        var wasWide = false
        var nextCheck = 0L
        while (!stopping()) {
            if (paused()) {
                val hold = nowMs()
                do {
                    sleep(POLL_MS)
                    if (stopping()) return false
                } while (paused())
                started += nowMs() - hold
                stableSince = null
                continue
            }
            val elapsed = nowMs() - started
            if (elapsed > TIMEOUT_MS) break
            val host = hostForeground()
            val wide = landscape()
            if (windowBlocked()) return false
            val retryDue = !usesAccessibility && requested && !retried && !observed && elapsed >= retryAfter
            if (host || !wide) stableSince = null
            // Event-only reads are cheap. Keep Binder probes on their existing cadence.
            if (!host && (!manual || wide) && (usesAccessibility || elapsed >= nextCheck || retryDue || (wide && !wasWide))) {
                nextCheck = elapsed + 750L
                val focused = gameForeground()
                if (windowBlocked() || stopping() || nowMs() - started > TIMEOUT_MS) return false
                focusPending = focused == null
                if (focused == false) conflictingWindow = true
                // On ZUI a foreground game may emit no event and reject a redundant bring-to-front.
                if (usesAccessibility && (requested || overlayStart) && targetInstalled && wide &&
                    focusPending && !conflictingWindow) {
                    val since = stableSince ?: nowMs().also { stableSince = it }
                    if (nowMs() - since >= STABLE_LANDSCAPE_MS) {
                        if (!landscape() || hostForeground()) stableSince = null
                        else if (gameForeground() == false) conflictingWindow = true
                        else return !windowBlocked() && !stopping() && nowMs() - started <= TIMEOUT_MS
                    }
                }
                if (focused == true) {
                    observed = true
                    // A binder read may span a rotation. Revalidate before handing off capture.
                    if (wide && !hostForeground() && landscape()) {
                        // A launcher/settings event may arrive during geometry refresh.
                        if ((usesAccessibility || manual) && gameForeground() != true) conflictingWindow = true
                        else return !windowBlocked() && !stopping()
                    }
                }
            }
            wasWide = wide
            // A window event can arrive after the first landscape sample, even with no visible packages.
            val waitForFocus = wide && !host && (target.isEmpty() ||
                (focusPending && !usesAccessibility))
            if (!manual && !observed && !retried && !waitForFocus) {
                if (!allowed || stopping()) return false
                if (!requested) {
                    requested = launch(target)
                    // Never repeat a bring-to-front request on an inconclusive window event.
                    if (wide && focusPending && usesAccessibility) {
                        retried = true
                        nextCheck = elapsed + POLL_MS
                    }
                }
                if (!retried && (!requested || retryDue)) {
                    retried = true
                    if (stopping()) return false
                    val dispatched = !usesAccessibility && fallback(target)
                    if (!dispatched && !requested && stableSince == null) return false
                }
            }
            if (elapsed >= TIMEOUT_MS || stopping()) break
            sleep(POLL_MS)
        }
        return false
    }
}
