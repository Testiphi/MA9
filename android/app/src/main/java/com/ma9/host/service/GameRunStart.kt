package com.ma9.host.service

import com.ma9.host.input.BoundGameClient
import org.json.JSONObject
import java.io.File

internal object GameRunStart {
    // Resolve once per queue. Never guess among coinstalled channels in automatic mode.
    fun target(dataRoot: File, installed: List<String>): String {
        val config = File(dataRoot, "config/game_channel.json")
        val selected = if (!config.isFile) "" else runCatching {
            JSONObject(config.readText()).optString("selected_package", "").trim()
        }.getOrElse { return "" }
        val games = installed.filter { it in BoundGameClient.MAINLAND_CHANNELS }
        return if (selected.isEmpty()) games.singleOrNull().orEmpty()
        else selected.takeIf { it in games }.orEmpty()
    }

    fun bringToFront(
        target: String,
        hostForeground: Boolean,
        stopping: () -> Boolean,
        sleep: (Long) -> Unit = Thread::sleep,
        launch: (String) -> Boolean,
    ) {
        if (!hostForeground || target !in BoundGameClient.MAINLAND_CHANNELS || stopping()) return
        if (!launch(target)) return
        repeat(10) {
            if (stopping()) return
            sleep(150L)
        }
    }
}
