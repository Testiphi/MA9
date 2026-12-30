package com.ma9.host.overlay

import android.content.Context
import android.os.Build
import com.ma9.host.BuildConfig
import com.ma9.host.Ma9Application
import com.ma9.host.capture.CaptureGeometry
import com.ma9.host.capture.ScreenCaptureManager
import com.ma9.host.input.BoundGameClient
import com.ma9.host.input.Ma9AccessibilityService
import com.ma9.host.runtime.RunningMarker
import java.io.File
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Compact, jargon-free, strictly sanitized diagnostic summary card generator for Open Beta
 * troubleshooting on cloud phones and multi-aspect Android devices.
 *
 * Aligns sanitization rules with `agent/ma9_agent/issue_report.py`:
 *   - Never includes account balances (blue tokens / coins / before-after snapshots);
 *   - Never reads or includes Webhook URLs, secrets, or tokens;
 *   - Never reads or includes device serial numbers, UIDs, or private paths.
 */
internal object OverlayDiagnosticSummary {

    const val DEFAULT_MAX_KEY_LOGS = 15

    data class FrameRegionStats(
        val avgR: Int,
        val avgG: Int,
        val avgB: Int,
        val avgLuma: Int,
    ) {
        fun formatCompact(): String = "RGB($avgR,$avgG,$avgB)/亮$avgLuma"
    }

    data class FrameSampleSummary(
        val width: Int,
        val height: Int,
        val topBar: FrameRegionStats,
        val center: FrameRegionStats,
        val bottomRight: FrameRegionStats,
        val channelNote: String = "",
    )

    data class DiagnosticInput(
        val versionName: String,
        val versionCode: Int,
        val manufacturer: String,
        val model: String,
        val androidRelease: String,
        val sdkInt: Int,
        val displayWidth: Int,
        val displayHeight: Int,
        val displayDpi: Int,
        val captureWidth: Int = 0,
        val captureHeight: Int = 0,
        val inputChannelLabel: String,
        val gamePackage: String = "",
        val gameChannelLabel: String = "",
        val frameSample: FrameSampleSummary? = null,
        val lastStopReason: String = "",
        val recentLogs: List<String> = emptyList(),
        val windowNormal: Boolean? = null,
        val touchOnline: Boolean = false,
        val probeMs: Long? = null,
    )

    private const val REF_ASPECT = 16.0 / 9.0

    private val URL_RE = Regex("""https?://[^\s"')>\]]+""", RegexOption.IGNORE_CASE)
    private val BEARER_RE = Regex("""(?i)(?<![A-Za-z0-9])bearer\s+[^\s,;，；"'）)】}]+""")
    private val SECRET_KV_RE = Regex(
        """(?i)(?:(?<![A-Za-z0-9])(?:secret|password|passwd|token|access_token|api_?key|authorization|webhook(?:_?(?:secret|key|url))?|sign)|密钥|加签|口令|令牌|推送地址)["']?\s*[:=：]\s*["']?[^\s,;，；"'）)】}]+""",
    )
    private val CN_BALANCE_AFTER_RE = Regex(
        """(?:蓝币|金币|代币|余额)\s*[:=：]?\s*[+-]?\d[\d,]*(?:\.\d+)?""",
    )
    private val CN_BALANCE_BEFORE_RE = Regex(
        """\b(?:\d{1,3}(?:,\d{3})+|\d{2,})\s*(?:蓝币|金币|代币)""",
    )
    private val EN_BALANCE_KV_RE = Regex(
        """(?i)\b(?:blue_tokens|coins(?:_start|_latest|_earned)?|balance|before|after)\s*[:=]\s*(?:\[[^\]]*]|\([^)]*\)|[+-]?\d[\d,]*)""",
    )
    private val UID_SERIAL_KV_RE = Regex(
        """(?i)(?:(?<![A-Za-z0-9])(?:uid|user_?id|player[ _]?id|open_?id|account|serial|imei|oaid|android_id)|(?:玩家|通行证)\s*id|账号|昵称|序列号)(?:["']?\s*[:=：]\s*["']?|\s*(?=[a-z0-9_-]))[^\s,;，；"'）)】}]+""",
    )
    private val POSIX_USER_RE = Regex("""/(?:Users|home)/[^\s,;，；"']+""")
    private val WIN_PATH_RE = Regex("""[A-Za-z]:[\\/][^\s,;，；"']+""")
    private val ANDROID_DATA_PATH_RE = Regex("""/data/(?:user(?:_de)?/\d+|data|local/tmp)/[^\s,;，；"']+""")
    private val ANDROID_STORAGE_PATH_RE = Regex("""/(?:storage/emulated/\d+|sdcard)/[^\s,;，；"']+""")
    private val IPV4_PORT_RE = Regex("""\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?\b""")
    private val SERIAL_TOKEN_RE = Regex("""(?<![A-Za-z0-9])[A-Z0-9]{8,20}(?![A-Za-z0-9])""")
    private val LONG_NUMBER = Regex("""[+]?\d(?:[ -]?\d){9,}""")
    private val PRIVATE_PATH = Regex("""(?:file://)?/(?:mnt|data|storage|private|tmp|var|sdcard)/[^\s,;，；"']+""")

    private val SAFE_UPPER_TOKENS = setOf(
        "CLEAR", "GLYPH", "PRICE", "CONFIRM", "TOUCHDRIVE", "START_RACE",
        "UNRESOLVED", "TRANSIENT", "CONFLICT", "SPENDING", "HAS_OIL", "NO_OIL",
        "RGBA8888", "PPOCRV5",
    )

    private val JSON_SELECTED_PKG_RE = Regex(""""selected_package"\s*:\s*"([^"]*)"""")
    private val JSON_SELECTED_CH_RE = Regex(""""selected_channel"\s*:\s*"([^"]*)"""")
    private val JSON_FIRST_PKG_RE = Regex(""""package"\s*:\s*"([^"]*)"""")
    private val JSON_REASON_RE = Regex(""""reason"\s*:\s*"([^"]*)"""")
    private val JSON_ADVICE_RE = Regex(""""advice"\s*:\s*"([^"]*)"""")
    private val JSON_CODE_RE = Regex(""""code"\s*:\s*"([^"]*)"""")

    fun formatDeviceModel(manufacturer: String, model: String): String {
        val mfr = manufacturer.trim()
        val mdl = model.trim()
        return when {
            mfr.isEmpty() && mdl.isEmpty() -> "未知机型"
            mfr.isEmpty() -> mdl
            mdl.isEmpty() -> mfr
            mdl.startsWith(mfr, ignoreCase = true) -> mdl
            else -> "$mfr $mdl"
        }
    }

    fun normalizedCanvasSize(width: Int, height: Int): Pair<Int, Int> {
        if (width <= 0 || height <= 0) return 0 to 0
        if (width < height) return CaptureGeometry.surfaceSize(width, height)
        val ratio = width.toDouble() / height.toDouble()
        if (abs(ratio - REF_ASPECT) <= 0.03) return 1280 to 720
        return if (ratio < REF_ASPECT) {
            1280 to max(720, (height * 1280.0 / width).roundToInt())
        } else {
            max(1280, (width * 720.0 / height).roundToInt()) to 720
        }
    }

    fun resolveInputChannelLabel(
        shizukuReady: Boolean,
        accessibilityReady: Boolean,
        degradedToAccessibility: Boolean = false,
    ): String = when {
        degradedToAccessibility && accessibilityReady -> "免 Root 无障碍（主通道降级）"
        shizukuReady -> "Shizuku 多指"
        accessibilityReady -> "免 Root 无障碍"
        else -> "未连接"
    }

    /**
     * Sample average RGB and Rec.601 luminance across 3 diagnostic zones of an RGBA_8888 frame:
     *   - topBar:      x=[0.15, 0.85), y=[0.00, 0.08)
     *   - center:      x=[0.30, 0.70), y=[0.30, 0.70)
     *   - bottomRight: x=[0.75, 0.98), y=[0.78, 0.96)
     */
    fun sampleRgbaFrame(
        rgbaBytes: ByteArray,
        width: Int,
        height: Int,
        rowStride: Int = width * 4,
        channelNote: String = "",
    ): FrameSampleSummary? {
        if (width <= 0 || height <= 0 || rowStride < width * 4) return null
        val required = rowStride.toLong() * (height - 1).toLong() + width.toLong() * 4L
        if (rgbaBytes.size.toLong() < required) return null
        val topBar = sampleRegion(rgbaBytes, width, height, rowStride, 0.15, 0.00, 0.85, 0.08)
        val center = sampleRegion(rgbaBytes, width, height, rowStride, 0.30, 0.30, 0.70, 0.70)
        val bottomRight = sampleRegion(rgbaBytes, width, height, rowStride, 0.75, 0.78, 0.98, 0.96)
        return FrameSampleSummary(width, height, topBar, center, bottomRight, channelNote)
    }

    private fun sampleRegion(
        rgbaBytes: ByteArray,
        width: Int,
        height: Int,
        rowStride: Int,
        fx0: Double,
        fy0: Double,
        fx1: Double,
        fy1: Double,
    ): FrameRegionStats {
        val x0 = (width * fx0).toInt().coerceIn(0, width - 1)
        val y0 = (height * fy0).toInt().coerceIn(0, height - 1)
        val x1 = max(x0 + 1, min(width, (width * fx1).toInt()))
        val y1 = max(y0 + 1, min(height, (height * fy1).toInt()))
        val stepX = max(1, (x1 - x0) / 40)
        val stepY = max(1, (y1 - y0) / 32)
        var sumR = 0L
        var sumG = 0L
        var sumB = 0L
        var count = 0L
        var y = y0
        while (y < y1) {
            val rowBase = y * rowStride
            var x = x0
            while (x < x1) {
                val off = rowBase + x * 4
                sumR += rgbaBytes[off].toInt() and 0xFF
                sumG += rgbaBytes[off + 1].toInt() and 0xFF
                sumB += rgbaBytes[off + 2].toInt() and 0xFF
                count++
                x += stepX
            }
            y += stepY
        }
        if (count == 0L) return FrameRegionStats(0, 0, 0, 0)
        val avgR = (sumR.toDouble() / count).roundToInt().coerceIn(0, 255)
        val avgG = (sumG.toDouble() / count).roundToInt().coerceIn(0, 255)
        val avgB = (sumB.toDouble() / count).roundToInt().coerceIn(0, 255)
        val luma = (0.299 * avgR + 0.587 * avgG + 0.114 * avgB).roundToInt().coerceIn(0, 255)
        return FrameRegionStats(avgR, avgG, avgB, luma)
    }

    fun sanitizeDiagnosticText(raw: String): String {
        var out = raw
        out = URL_RE.replace(out, "[已隐藏链接]")
        out = BEARER_RE.replace(out, "[已隐藏密钥]")
        out = SECRET_KV_RE.replace(out, "[已隐藏密钥]")
        out = EN_BALANCE_KV_RE.replace(out, "[已隐藏余额]")
        out = CN_BALANCE_AFTER_RE.replace(out, "[已隐藏余额]")
        out = CN_BALANCE_BEFORE_RE.replace(out, "[已隐藏余额]")
        out = UID_SERIAL_KV_RE.replace(out, "[已隐藏编号]")
        out = LONG_NUMBER.replace(out, "[已隐藏编号]")
        out = WIN_PATH_RE.replace(out, "[本地路径]")
        out = POSIX_USER_RE.replace(out, "[本地路径]/")
        out = ANDROID_DATA_PATH_RE.replace(out, "[应用目录]")
        out = ANDROID_STORAGE_PATH_RE.replace(out, "[存储路径]")
        out = PRIVATE_PATH.replace(out, "[本地路径]")
        out = IPV4_PORT_RE.replace(out) { m ->
            if (m.value.startsWith("127.0.0.1")) "[本地回环]" else "[已隐藏地址]"
        }
        out = SERIAL_TOKEN_RE.replace(out) { m ->
            val tok = m.value
            val hasLetter = tok.any { it in 'A'..'Z' }
            val hasDigit = tok.any { it in '0'..'9' }
            if (tok in SAFE_UPPER_TOKENS || !hasLetter || !hasDigit) tok else "[已隐藏编号]"
        }
        return out
    }

    fun isAlertLogLine(line: String): Boolean =
        line.contains("安全停机") ||
            line.contains("失败") ||
            line.contains("异常") ||
            line.contains("终止原因") ||
            line.contains("低电量") ||
            line.contains("未连续确认") ||
            line.contains("[停止中]") ||
            line.contains("[输入挂起]") ||
            line.contains("[输入降级]")

    fun isKeyLogLine(line: String): Boolean {
        val trimmed = line.trim()
        if (trimmed.isEmpty()) return false
        val verboseTap = trimmed.contains("] 点击 ") || (trimmed.contains("点击 ") && !isAlertLogLine(trimmed))
        return !verboseTap
    }

    fun selectKeyLogs(logs: List<String>, maxCount: Int = DEFAULT_MAX_KEY_LOGS): List<String> {
        if (maxCount <= 0) return emptyList()
        return logs
            .asSequence()
            .filter { isKeyLogLine(it) }
            .toList()
            .takeLast(maxCount)
            .map { sanitizeDiagnosticText(it.trim()) }
    }

    private fun channelLabel(pkg: String) = if (pkg == BoundGameClient.MANUAL) "框架分身 / 手动前台"
        else BoundGameClient.MAINLAND_CHANNELS[pkg]?.labelZh

    fun readSelectedGameChannel(dataRoot: File): Pair<String, String> {
        val file = File(dataRoot, "config/game_channel.json")
        if (!file.isFile) return "" to ""
        val text = runCatching { file.readText(Charsets.UTF_8) }.getOrDefault("")
        if (text.isBlank()) return "" to ""
        val selectedPkg = JSON_SELECTED_PKG_RE.find(text)?.groupValues?.getOrNull(1)?.trim().orEmpty()
        val selectedCh = JSON_SELECTED_CH_RE.find(text)?.groupValues?.getOrNull(1)?.trim().orEmpty()
        if (selectedPkg.isNotEmpty()) {
            val label = channelLabel(selectedPkg) ?: selectedCh
            return selectedPkg to label
        }
        val installedPkgs = JSON_FIRST_PKG_RE.findAll(text).map { it.groupValues[1].trim() }.filter { it.isNotEmpty() }.toList()
        if (installedPkgs.size == 1) {
            val onlyPkg = installedPkgs.single()
            val label = BoundGameClient.MAINLAND_CHANNELS[onlyPkg]?.labelZh ?: selectedCh
            return onlyPkg to label
        }
        return "" to selectedCh
    }

    fun readLastPlayerStopReason(dataRoot: File): String {
        val file = File(dataRoot, "debug/player-stop.json")
        if (!file.isFile) return ""
        val text = runCatching { file.readText(Charsets.UTF_8) }.getOrDefault("")
        if (text.isBlank()) return ""
        val reason = JSON_REASON_RE.find(text)?.groupValues?.getOrNull(1)?.trim().orEmpty()
        val advice = JSON_ADVICE_RE.find(text)?.groupValues?.getOrNull(1)?.trim().orEmpty()
        val code = JSON_CODE_RE.find(text)?.groupValues?.getOrNull(1)?.trim().orEmpty()
        val picked = when {
            reason.isNotEmpty() && advice.isNotEmpty() && advice != reason -> "$reason（$advice）"
            reason.isNotEmpty() -> reason
            code.isNotEmpty() -> code
            else -> ""
        }
        return sanitizeDiagnosticText(picked)
    }

    fun formatSummaryCard(input: DiagnosticInput): String {
        val ver = buildString {
            append(input.versionName.ifBlank { "未知" })
            if (input.versionCode > 0) append(" (${input.versionCode})")
        }
        val device = formatDeviceModel(input.manufacturer, input.model)
        val os = buildString {
            append("Android ")
            append(input.androidRelease.ifBlank { "?" })
            if (input.sdkInt > 0) append(" (API ${input.sdkInt})")
        }
        val (normW, normH) = when {
            input.captureWidth > 0 && input.captureHeight > 0 ->
                normalizedCanvasSize(input.captureWidth, input.captureHeight)
            input.displayWidth > 0 && input.displayHeight > 0 ->
                normalizedCanvasSize(input.displayWidth, input.displayHeight)
            else -> 0 to 0
        }
        val screenLine = buildString {
            if (input.displayWidth > 0 && input.displayHeight > 0) {
                append("${input.displayWidth}×${input.displayHeight}")
                if (input.displayDpi > 0) append(" / ${input.displayDpi}dpi")
            } else {
                append("未获取")
            }
            if (normW > 0 && normH > 0) {
                append(" → 归一 ${normW}×${normH}")
                if (input.displayWidth in 1 until input.displayHeight) {
                    append("（当前竖屏）")
                }
            }
        }
        val channelLine = when {
            input.gamePackage.isNotBlank() && input.gameChannelLabel.isNotBlank() ->
                "${input.gameChannelLabel}（${input.gamePackage}）"
            input.gamePackage.isNotBlank() -> input.gamePackage
            input.gameChannelLabel.isNotBlank() -> "${input.gameChannelLabel}（未固定包名）"
            else -> "未指定（自动识别）"
        }
        val sampleLine = input.frameSample?.let { s ->
            val note = if (s.channelNote.isNotBlank()) " · 通道 ${s.channelNote}" else ""
            "画面采样（${s.width}×${s.height}）：顶栏 ${s.topBar.formatCompact()} · " +
                "中区 ${s.center.formatCompact()} · 右下 ${s.bottomRight.formatCompact()}$note"
        } ?: "画面采样：暂无最新截屏帧"

        val stopClean = sanitizeDiagnosticText(input.lastStopReason.trim())
        val keyLogs = selectKeyLogs(input.recentLogs, DEFAULT_MAX_KEY_LOGS)

        return buildString {
            appendLine("【MA9 诊断摘要】")
            appendLine("版本：$ver")
            appendLine("机型：$device · $os")
            appendLine("屏幕：$screenLine")
            appendLine("输入通道：${input.inputChannelLabel.ifBlank { "未连接" }}")
            appendLine("游戏渠道：$channelLine")
            DiagnosticEnvironmentHealth.indicators(input.windowNormal, input.touchOnline, input.probeMs)
                .forEach { appendLine(it) }
            appendLine(sampleLine)
            if (stopClean.isNotEmpty()) {
                appendLine("最近停机：$stopClean")
            }
            if (keyLogs.isEmpty()) {
                append("最近关键日志：暂无")
            } else {
                appendLine("最近关键日志（共 ${keyLogs.size} 条）：")
                for ((idx, line) in keyLogs.withIndex()) {
                    append(line)
                    if (idx < keyLogs.lastIndex) appendLine()
                }
            }
        }
    }

    internal fun liveIndicators(): List<String> {
        val router = Ma9Application.inputRouter
        val shell = Ma9Application.shizukuBackend
        val a11y = router.mode != com.ma9.host.input.InputMode.SHIZUKU && Ma9AccessibilityService.isConnected()
        val remote = router.mode != com.ma9.host.input.InputMode.ACCESSIBILITY && shell.remoteUid() >= 0 &&
            !(a11y && router.isDegradedToAccessibility)
        return DiagnosticEnvironmentHealth.indicators(DiagnosticEnvironmentHealth.windowStatus, remote || a11y,
            if (remote) shell.lastProbeMs else null)
    }

    fun buildForAndroidHost(
        context: Context,
        captureManager: ScreenCaptureManager,
        dataRoot: File,
        overlayBounds: IntArray? = null,
    ): String {
        val live = captureManager.readLiveDisplayGeometry()
        val dw = if (live.displayWidth > 0) live.displayWidth else captureManager.displayWidth
        val dh = if (live.displayHeight > 0) live.displayHeight else captureManager.displayHeight
        val dpi = if (live.displayDpi > 0) live.displayDpi else captureManager.displayDpi
        val capW = if (captureManager.isCaptureCurrent()) captureManager.captureWidth else live.captureWidth
        val capH = if (captureManager.isCaptureCurrent()) captureManager.captureHeight else live.captureHeight
        val router = Ma9Application.inputRouter
        val inputLabel = resolveInputChannelLabel(
            shizukuReady = router.mode != com.ma9.host.input.InputMode.ACCESSIBILITY && Ma9Application.shizukuBackend.remoteUid() >= 0,
            accessibilityReady = router.mode != com.ma9.host.input.InputMode.SHIZUKU && Ma9AccessibilityService.isConnected(),
            degradedToAccessibility = router.isDegradedToAccessibility,
        )
        val channel = channelLabel(readSelectedGameChannel(dataRoot).first)
        val (width, height) = normalizedCanvasSize(capW, capH)
        // Both clipboard and file export omit device names, free-form logs, OCR, and account data.
        return buildString {
            appendLine("【MA9 诊断摘要】")
            appendLine("版本 ${BuildConfig.VERSION_NAME} (${BuildConfig.VERSION_CODE}) · Android API ${Build.VERSION.SDK_INT}")
            if (BuildConfig.SOURCE_REVISION.isNotEmpty()) appendLine("构建编号 ${BuildConfig.SOURCE_REVISION}")
            appendLine("屏幕 ${dw}×${dh} / ${dpi}dpi · 识别画布 ${width}×${height}")
            appendLine("输入通道 $inputLabel")
            append("游戏渠道 ${channel ?: "未指定"}")
            val (brightness, screens, overlay) = DiagnosticEnvironmentHealth.read(context, dw, dh, overlayBounds)
            val (window, touch) = liveIndicators()
            append("\n$brightness\n$screens · $window\n$overlay · $touch")
            RunningMarker.previousExitSummary(dataRoot)?.let { append("\n$it") }
        }
    }
}
