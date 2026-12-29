package com.ma9.host.service

import com.ma9.host.input.BoundGameClient
import org.json.JSONObject
import java.io.File

internal object GameRunStart {
    const val LANDSCAPE_REQUIRED = "请先切回目标横屏画面后再开始"

    // The caller supplies the installed mainland channels.
    fun target(dataRoot: File, installed: List<String>, recentTarget: String? = null): String {
        val config = File(dataRoot, "config/game_channel.json")
        val selected = if (!config.isFile) "" else runCatching {
            JSONObject(config.readText()).optString("selected_package", "").trim()
        }.getOrDefault("")
        return selected.takeIf { it in installed } ?: recentTarget?.takeIf { it in installed }
            ?: installed.singleOrNull().orEmpty()
    }

    fun bringToFront(
        target: String,
        hostForeground: () -> Boolean,
        landscape: () -> Boolean,
        stopping: () -> Boolean,
        sleep: (Long) -> Unit = Thread::sleep,
        launch: (String) -> Boolean,
    ) {
        if (stopping() || !hostForeground() || target !in BoundGameClient.MAINLAND_CHANNELS) return
        if (!launch(target)) return
        repeat(20) {
            if (stopping() || (!hostForeground() && landscape())) return
            sleep(150L)
        }
    }

    fun requiresScreen(taskId: String) = taskId != "webhook_test" && taskId != "clear_interrupted"

    fun awaitScreenReady(
        hostForeground: () -> Boolean,
        activePortrait: () -> Boolean,
        stopping: () -> Boolean,
        sleep: (Long) -> Unit = Thread::sleep,
    ): Boolean {
        repeat(10) {
            if (stopping() || hostForeground()) return false
            if (!activePortrait()) return true
            sleep(150L)
        }
        return !stopping() && !hostForeground() && !activePortrait()
    }
}
