package com.ma9.host.service

import com.ma9.host.input.BoundGameClient
import org.json.JSONObject
import java.io.File

internal object GameRunStart {
    const val LANDSCAPE_REQUIRED = "未进入横屏游戏，请手动打开目标游戏，横屏后从悬浮窗重新开始"
    private const val POLL_MS = 150L
    private const val MAX_TICKS = 100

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
        gameForeground: () -> Boolean,
        launch: (String) -> Boolean,
        fallback: (String) -> Boolean,
        sleep: (Long) -> Unit = Thread::sleep,
    ): Boolean {
        if (stopping()) return false
        val fromHost = hostForeground()
        val allowed = target in BoundGameClient.MAINLAND_CHANNELS
        var requested = fromHost && allowed && launch(target)
        var observed = false
        var wasWide = false
        // An accepted start may leave MA9 resumed. Retry once, never over a rotating SDK.
        val retryAt = when {
            !fromHost -> 10
            requested -> 20
            else -> 0
        }
        for (tick in 0..MAX_TICKS) {
            if (stopping()) return false
            val host = hostForeground()
            val wide = landscape()
            if (!host && wide && fromHost && requested) return !stopping()
            // A landscape desktop can remain unchanged after am start. Check the game
            // on rotation and occasionally thereafter, not via shell on every frame.
            val checkWindow = tick == 0 || (tick == retryAt && !observed) || (wide && (!wasWide || tick % 5 == 0))
            if (!host && !fromHost && checkWindow && gameForeground()) {
                observed = true
                if (wide) return !stopping() && !hostForeground()
            }
            wasWide = wide
            if (tick == retryAt && !observed && (!requested || host)) {
                if (allowed && !stopping() && fallback(target)) requested = true
                if (!requested) return false
            }
            if (tick == MAX_TICKS) break
            sleep(POLL_MS)
        }
        return false
    }
}
