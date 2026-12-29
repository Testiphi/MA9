package com.ma9.host.overlay

import android.content.Context
import android.hardware.display.DisplayManager
import android.provider.Settings
import android.view.Display
import org.json.JSONObject

/** Read-only signals. No display names, coordinates, identifiers or raw window text leave the device. */
internal object DiagnosticEnvironmentHealth {
    private val brightness = listOf(
        "亮度：未能读取", "亮度：未见低亮度预警", "亮度：系统亮度过低，若屏幕发暗请调亮并关闭自动息屏",
    )
    private val screens = listOf(
        "显示：未能读取", "显示：未发现额外屏幕", "显示：检测到副屏或额外虚拟屏，请检查投屏并确认游戏在主屏",
    )
    private val overlay = listOf(
        "悬浮窗：未能检查", "悬浮窗：未见 MA9 遮挡中央区域", "悬浮窗：MA9 可能遮挡游戏，请收起面板并将悬浮球移到屏幕边缘",
    )
    private val windows = listOf("未核实", "上次检查未见异常", "小窗/分屏或副屏，请回主屏全屏")
        .map { "窗口全屏归位态：$it" }
    private val touch = listOf("离线", "在线，延迟未测", "在线，上次探活 <10ms", "在线，上次探活 10–99ms", "在线，上次探活 ≥100ms")
        .map { "触控通道存活/延迟：$it" }
    @Volatile var windowStatus: Boolean? = null
        private set
    fun recordWindow(blocked: Boolean, checked: Boolean) {
        windowStatus = if (blocked) false else if (checked) true else null
    }
    fun indicators(normal: Boolean?, online: Boolean, probeMs: Long?) = listOf(
        windows[when (normal) { null -> 0; true -> 1; false -> 2 }],
        touch[when { !online -> 0; probeMs == null -> 1; probeMs < 10 -> 2; probeMs < 100 -> 3; else -> 4 }],
    )
    val allowedLines = (brightness + screens + overlay + screens.flatMap { s -> windows.map { "$s · $it" } } +
        overlay.flatMap { o -> touch.map { "$o · $it" } }).toSet()

    fun read(context: Context, width: Int, height: Int, bounds: IntArray?): List<String> {
        val level = runCatching {
            Settings.System.getInt(context.contentResolver, Settings.System.SCREEN_BRIGHTNESS)
        }.getOrNull()
        val extra = runCatching {
            context.getSystemService(DisplayManager::class.java).displays.any {
                it.displayId != Display.DEFAULT_DISPLAY && it.state != Display.STATE_OFF && it.name != "MA9Capture"
            }
        }.getOrNull()
        return describe(level, extra, width, height, bounds)
    }

    fun describe(level: Int?, extra: Boolean?, width: Int, height: Int, bounds: IntArray?): List<String> {
        val covered = when {
            width <= 0 || height <= 0 || bounds == null || bounds.size != 4 -> null
            else -> {
                val (x, y, w, h) = bounds
                w > 0 && h > 0 && x < width * .75 && x + w > width * .25 &&
                    y < height * .75 && y + h > height * .25
            }
        }
        fun index(warning: Boolean?) = when (warning) { null -> 0; false -> 1; true -> 2 }
        return listOf(brightness[index(level?.takeIf { it >= 0 }?.let { it <= 20 })],
            screens[index(extra)], overlay[index(covered)])
    }

    // A refused start never reaches the engine. Keep only a fixed reason for the latest
    // attempt, clearing it when a subsequent game start succeeds.
    enum class StartBlock(val label: String) {
        WINDOW("非主屏全屏"), CHANNEL("渠道未确认"), PROJECTION("录屏未就绪"),
        INPUT("触控未就绪"), LANDSCAPE("未确认横屏游戏"),
    }
    @Volatile private var startBlock: StartBlock? = null
    fun recordStartup(reason: StartBlock?) { startBlock = reason }

    // Reconstruct from the rotated and current logs so the ring also survives a process kill.
    fun transitions(projected: String): List<String> {
        val ring = ArrayDeque<String>(6)
        var page = "—"
        var risk = "—"
        var action = "—"
        for (line in projected.lineSequence()) {
            val item = runCatching { JSONObject(line) }.getOrNull() ?: continue
            val event = item.optString("event")
            if (event == "job") {
                page = "—"
                risk = "—"
                action = "—"
            }
            val nextPage = item.optString("page").ifBlank { item.optString("unexpected_page") }
            val nextRisk = item.optString("risk")
            val nextAction = when (event) {
                "state" -> item.optString("name").ifBlank { item.optString("state") }
                "press", "dispatch", "hold", "veto", "not_sent", "gallery_swipe" ->
                    listOf(event, item.optString("effect"), item.optString("verdict")).filter { it.isNotBlank() }.joinToString("/")
                "input_suspended", "input_resumed", "input_suspend_timeout", "recover", "race", "gallery_blocked" -> event
                else -> ""
            }
            if (nextPage.isBlank() && nextRisk.isBlank() && nextAction.isBlank()) continue
            if (nextPage.isNotBlank()) {
                if (page != nextPage) { risk = "—"; action = "—" }
                page = nextPage
            }
            if (nextRisk.isNotBlank()) risk = nextRisk
            if (nextAction.isNotBlank()) action = nextAction
            val snapshot = "页面 $page · 风险 $risk · 动作 $action"
            if (ring.lastOrNull() == snapshot) continue
            if (ring.size == 6) ring.removeFirst()
            ring.addLast(snapshot)
        }
        startBlock?.let {
            if (ring.size == 6) ring.removeFirst()
            ring.addLast("页面 启动前 · 风险 ${it.label} · 动作 启动拦截")
        }
        return ring.toList()
    }
}
