package com.ma9.host.overlay

import android.content.ClipData
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import androidx.core.content.FileProvider
import com.ma9.host.BuildConfig
import com.ma9.host.capture.ScreenCaptureManager
import com.ma9.host.input.BoundGameClient
import com.ma9.host.runtime.RunningMarker
import org.json.JSONObject
import java.io.RandomAccessFile
import java.io.BufferedOutputStream
import java.io.ByteArrayOutputStream
import java.io.DataOutputStream
import java.io.File
import java.io.FileOutputStream
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.zip.CRC32
import java.util.zip.Deflater
import java.util.zip.DeflaterOutputStream
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/**
 * Pure JVM-testable local diagnostic ZIP packager (strictly offline — zero network I/O).
 *
 * Bundles:
 *   - `summary.txt`: strictly sanitized diagnostic summary card;
 *   - `recent_logs.txt`: recent service logs with every line sanitized;
 *   - `engine_journal.jsonl`: bounded, allowlisted engine events and canvas geometry;
 *   - `starts.jsonl`: optional bounded start transitions, no original session or device identifiers;
 *   - `frame_note.txt` by default. Only an explicit local export can include a masked PNG.
 */
internal object DiagnosticBundlePackager {

    const val ENTRY_SUMMARY = "summary.txt"
    const val ENTRY_RECENT_LOGS = "recent_logs.txt"
    const val ENTRY_ENGINE_JOURNAL = "engine_journal.jsonl"
    const val ENTRY_STARTS = "starts.jsonl"
    const val ENTRY_LATEST_FRAME = "latest_frame.png"
    const val ENTRY_FRAME_NOTE = "frame_note.txt"
    const val MAX_RETAINED_BUNDLES = 5
    const val FILE_PREFIX = "ma9-diag-"
    const val FILE_SUFFIX = ".zip"

    data class BundleResult(
        val file: File,
        val sizeBytes: Long,
        val hasScreenshot: Boolean,
        val sanitizedLogCount: Int,
        val frameWidth: Int = 0,
        val frameHeight: Int = 0,
        val topBarMasked: Boolean = false,
    )

    /**
     * Strip GPU row-stride padding from an RGBA_8888 ImageReader buffer and force opaque alpha (0xFF)
     * so Bitmap PNG encoding never skews diagonally or renders transparent on virtual displays.
     */
    fun packOpaqueTightRgba(
        rgbaBytes: ByteArray,
        width: Int,
        height: Int,
        rowStride: Int,
    ): ByteArray? {
        if (width <= 0 || height <= 0 || width > Int.MAX_VALUE / 4) return null
        val rowBytes = width * 4
        if (rowStride < rowBytes) return null
        val required = rowStride.toLong() * (height - 1).toLong() + rowBytes.toLong()
        if (rgbaBytes.size.toLong() < required) return null

        val out = ByteArray(rowBytes * height)
        for (y in 0 until height) {
            val srcBase = y * rowStride
            val dstBase = y * rowBytes
            System.arraycopy(rgbaBytes, srcBase, out, dstBase, rowBytes)
            var aOff = dstBase + 3
            val rowEnd = dstBase + rowBytes
            while (aOff < rowEnd) {
                out[aOff] = 0xFF.toByte()
                aOff += 4
            }
        }
        return out
    }

    /** Preserve the capture and its geometry. Mask the right three quarters of the top fifth. */
    fun maskTopBarRgba(rgbaBytes: ByteArray, width: Int, height: Int, rowStride: Int): ByteArray? {
        val pixels = packOpaqueTightRgba(rgbaBytes, width, height, rowStride) ?: return null
        val left = width / 4
        for (y in 0 until (height + 4) / 5) {
            var pos = 4 * (y * width + left)
            repeat(width - left) {
                pixels[pos] = 0
                pixels[pos + 1] = 0
                pixels[pos + 2] = 0
                pos += 4
            }
        }
        return pixels
    }

    /** Plain RGBA PNG with no EXIF, text chunks, row padding or Android bitmap dependency. */
    internal fun encodeMaskedPng(frame: ScreenCaptureManager.RgbaFrame): ByteArray = maskedPng(frame)

    private fun maskedPng(frame: ScreenCaptureManager.RgbaFrame): ByteArray {
        val (width, height, stride, rgba) = frame
        require(width > height) { "请先在游戏横屏时运行页面自检" }
        val pixels = requireNotNull(maskTopBarRgba(rgba, width, height, stride)) { "画面不完整" }
        val bytes = ByteArrayOutputStream()
        val png = DataOutputStream(bytes)
        fun chunk(name: String, data: ByteArray) {
            val type = name.toByteArray(Charsets.US_ASCII)
            png.writeInt(data.size)
            png.write(type)
            png.write(data)
            png.writeInt(CRC32().apply { update(type); update(data) }.value.toInt())
        }
        png.writeInt(0x89504E47.toInt())
        png.writeInt(0x0D0A1A0A)
        val header = java.nio.ByteBuffer.allocate(13).putInt(width).putInt(height)
        chunk("IHDR", header.put(8).put(6).put(0).put(0).put(0).array())
        val compressed = ByteArrayOutputStream()
        val deflater = Deflater(Deflater.BEST_SPEED)
        try {
            DeflaterOutputStream(compressed, deflater).use { out ->
                for (y in 0 until height) {
                    out.write(0)
                    out.write(pixels, y * width * 4, width * 4)
                }
            }
        } finally {
            deflater.end()
        }
        chunk("IDAT", compressed.toByteArray())
        chunk("IEND", byteArrayOf())
        return bytes.toByteArray()
    }

    fun sanitizeLogsForBundle(rawLogs: List<String>): List<String> =
        rawLogs.asSequence()
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .map { OverlayDiagnosticSummary.sanitizeDiagnosticText(it) }
            .toList()

    private val shareableLines = listOf(
        Regex("""【MA9 诊断摘要】"""),
        Regex("""构建编号 [0-9a-f]{7,12}"""),
        Regex("""版本 \d{1,4}\.\d{1,4}\.\d{1,4}(?:-(?:alpha|beta|rc))?(?:-debug)? \(\d{1,7}\) · Android API \d{1,3}"""),
        Regex("""屏幕 \d{1,5}×\d{1,5} / \d{1,4}dpi · 识别画布 \d{1,5}×\d{1,5}"""),
        Regex("""输入通道 (?:免 Root 无障碍(?:（主通道降级）)?|Shizuku 多指|未连接)"""),
        Regex("游戏渠道 (?:" + BoundGameClient.MAINLAND_CHANNELS.values.joinToString("|") {
            Regex.escape(it.labelZh)
        } + "|未指定)"),
    )

    internal fun allowedSummary(summary: String) = summary.lineSequence()
        .filter { line -> line in DiagnosticEnvironmentHealth.allowedLines || shareableLines.any { it.matches(line) } }
        .distinct().take(9).joinToString("\n")

    private val phases = setOf("reserved", "armed", "pressed", "accepted", "entered", "finished", "verified",
        "booked", "cancelled", "rejected", "uncredited", "unresolved", "released", "sent", "settled")
    private val modes = setOf("classic", "weekend", "trial", "daily_loot", "daily_events", "season_events",
        "daily.cups", "daily.hunt", "daily.condition", "loot", "free_rewards", "multiplayer", "gauntlet",
        "preview", "race", "daily.loot", "daily.hunt_native", "series.trial", "series.weekend")

    // Project committed rows in file order. Repeated phases matter for auditing, never deduplicate.
    private fun startLedger(root: File): ByteArray? = runCatching {
        val base = root.canonicalFile
        val file = listOf("debug/engine/$ENTRY_STARTS", "engine/$ENTRY_STARTS", ENTRY_STARTS)
            .map { File(base, it) }.firstOrNull { it.isFile && it.canonicalFile == it } ?: return null
        val tail = RandomAccessFile(file, "r").use { input ->
            val end = input.length()
            val offset = (end - 512 * 1024).coerceAtLeast(0L)
            input.seek((offset - 1).coerceAtLeast(0L))
            val partial = offset > 0 && input.read() != '\n'.code
            val text = ByteArray((end - offset).toInt()).also(input::readFully).toString(Charsets.UTF_8)
            if (partial) text.substringAfter('\n', "") else text
        }
        val ids = mutableMapOf<Long, Int>()
        val output = StringBuilder()
        for (line in tail.substringBeforeLast('\n', "").lines().takeLast(512)) {
            val row = runCatching { JSONObject(line) }.getOrNull() ?: continue
            val phase = (row.opt("phase") ?: row.opt("state")) as? String ?: continue
            val key = phase.lowercase()
            if (key !in phases) continue
            val state = when (key) { "pressed" -> "SENT"; "booked" -> "SETTLED"; else -> key.uppercase() }
            val clean = JSONObject().put("phase", key).put("state", state)
            val id = row.opt("id")
            if (id is Int || id is Long) clean.put("start_seq", ids.getOrPut((id as Number).toLong()) { ids.size + 1 })
            val facts = row.optJSONObject("facts")
            for (name in listOf("job", "mode")) {
                val value = (row.opt(name) ?: facts?.opt(name)) as? String
                if (value in modes) clean.put(name, value)
            }
            for (name in listOf("opened", "updated", "ts", "timestamp")) {
                val seconds = (row.opt(name) as? Number)?.toDouble() ?: continue
                if (seconds in 0.0..4102444800.0) clean.put(name, (seconds * 1000).toLong() / 1000.0)
            }
            for (name in listOf("count", "starts_sent", "rounds_settled")) {
                val n = row.opt(name) ?: facts?.opt(name)
                if (n is Int && n in 0..1_000_000) clean.put(name, n)
            }
            (facts?.opt("delivered") as? Boolean)?.let { clean.put("delivered", it) }
            output.appendLine(clean)
        }
        output.toString().toByteArray(Charsets.UTF_8)
    }.getOrNull()

    internal fun verifyArchive(file: File, journal: Boolean = true, starts: Boolean = false) {
        java.util.zip.ZipFile(file).use { zip ->
            val names = mutableSetOf(ENTRY_SUMMARY, ENTRY_RECENT_LOGS)
            if (journal) names.add(ENTRY_ENGINE_JOURNAL)
            if (starts || zip.getEntry(ENTRY_STARTS) != null) names.add(ENTRY_STARTS)
            for (name in names) {
                val entry = checkNotNull(zip.getEntry(name))
                val crc = CRC32()
                val length = zip.getInputStream(entry).use { input ->
                    java.util.zip.CheckedInputStream(input, crc).copyTo(object : java.io.OutputStream() {
                        override fun write(b: Int) {}
                        override fun write(b: ByteArray, off: Int, len: Int) {}
                    })
                }
                check(length > 0 && length == entry.size && crc.value == entry.crc) { "诊断包损坏，请重新导出" }
            }
        }
    }

    internal fun timings(journal: String): String {
        val rows = journal.lineSequence().mapNotNull { runCatching { JSONObject(it) }.getOrNull() }.toList()
        val parts = listOf("capture_ms", "ocr_ms", "elapsed_ms").mapNotNull { key ->
            val values = rows.mapNotNull { (it.opt(key) as? Number)?.toLong()?.takeIf { ms -> ms in 0..300000 } }
            if (values.isEmpty()) null else "$key 平均 ${values.sum() / values.size}，最大 ${values.max()}（${values.size} 次）"
        }
        return if (parts.isEmpty()) "" else parts.joinToString("\n", "\n分阶段耗时（毫秒）\n")
    }

    fun writeShareableZip(output: File, summary: String, dataRoot: File, canvas: DiagnosticEngineJournal.Canvas,
                          logs: List<String> = emptyList()) =
        writeDiagnosticZip(
            outputFile = output,
            summaryText = allowedSummary(summary),
            rawLogs = logs,
            pngBytes = null,
            engineDataRoot = dataRoot,
            engineCanvas = canvas,
        )

    fun writeMaskedFrameZip(
        output: File, summary: String, dataRoot: File, canvas: DiagnosticEngineJournal.Canvas,
        frame: ScreenCaptureManager.RgbaFrame, logs: List<String> = emptyList(),
    ): BundleResult = writeDiagnosticZip(
        outputFile = output,
        summaryText = allowedSummary(summary),
        rawLogs = listOf("画面顶栏已遮挡。请在分享前检查聊天、通知和其他个人信息。") + logs,
        pngBytes = maskedPng(frame),
        frameWidth = frame.width,
        frameHeight = frame.height,
        engineDataRoot = dataRoot,
        engineCanvas = canvas,
        includeFirstAnomaly = true,
        includeTimings = logs.any { it.isNotBlank() },
    ).copy(topBarMasked = true)

    fun writeDiagnosticZip(
        outputFile: File,
        summaryText: String,
        rawLogs: List<String>,
        pngBytes: ByteArray?,
        frameWidth: Int = 0,
        frameHeight: Int = 0,
        maxRetained: Int = MAX_RETAINED_BUNDLES,
        engineDataRoot: File? = null,
        engineCanvas: DiagnosticEngineJournal.Canvas? = null,
        includeFirstAnomaly: Boolean = false,
        includeTimings: Boolean = rawLogs.any { it.isNotBlank() },
    ): BundleResult {
        outputFile.parentFile?.mkdirs()
        val sanitizedLogs = sanitizeLogsForBundle(rawLogs)
        val logsBody = if (sanitizedLogs.isEmpty()) "暂无运行日志" else sanitizedLogs.joinToString("\n")
        val hasPng = pngBytes != null && pngBytes.isNotEmpty()
        val starts = engineDataRoot?.let(::startLedger)?.takeIf { it.isNotEmpty() }
        val engineBody = if (engineDataRoot != null && engineCanvas != null) {
            runCatching { DiagnosticEngineJournal.collect(engineDataRoot, engineCanvas) }.getOrNull()
        } else {
            null
        }
        val firstAnomaly = if (includeFirstAnomaly && engineDataRoot != null) {
            com.ma9.host.runtime.FirstAnomalyFreezer.readFrozen(engineDataRoot)
        } else {
            null
        }

        val sanitizedSummary = buildString {
            append(OverlayDiagnosticSummary.sanitizeDiagnosticText(summaryText))
            if (engineDataRoot != null) {
                if (starts == null || starts.isEmpty()) append("\n暂无可导出的发车记录")
                else append("\n发车记录见 starts.jsonl（最近 512 行，最多读取末尾 512 KiB，同一序号表示同一次发车）。" +
                    "pressed 对应 SENT，booked 对应 SETTLED。历史压缩或追加备注可能影响行数，请按序号和阶段核对。")
                RunningMarker.previousExitSummary(engineDataRoot)?.let { append("\n$it") }
                val recent = DiagnosticEnvironmentHealth.transitions(engineBody.orEmpty())
                append("\n最近状态变化（由早到晚，最多 6 次）")
                if (recent.isEmpty()) append("：暂无记录")
                recent.forEachIndexed { i, row -> append("\n${i + 1}. $row") }
                if (includeTimings) append(timings(engineBody.orEmpty()))
            }
        }

        ZipOutputStream(BufferedOutputStream(FileOutputStream(outputFile))).use { zos ->
            writeEntry(zos, ENTRY_SUMMARY, sanitizedSummary.toByteArray(Charsets.UTF_8))
            writeEntry(zos, ENTRY_RECENT_LOGS, logsBody.toByteArray(Charsets.UTF_8))
            if (engineBody != null) writeEntry(zos, ENTRY_ENGINE_JOURNAL, engineBody.toByteArray(Charsets.UTF_8))
            if (starts != null) writeEntry(zos, ENTRY_STARTS, starts)
            if (hasPng) {
                writeEntry(zos, ENTRY_LATEST_FRAME, pngBytes!!)
            } else {
                writeEntry(
                    zos,
                    ENTRY_FRAME_NOTE,
                    "为保护隐私，诊断包不包含截图。".toByteArray(Charsets.UTF_8),
                )
            }
            if (firstAnomaly != null) {
                writeEntry(zos, com.ma9.host.runtime.FirstAnomalyFreezer.FILE_META,
                    firstAnomaly.metaJson.toByteArray(Charsets.UTF_8))
                if (firstAnomaly.journalText.isNotBlank()) {
                    writeEntry(zos, com.ma9.host.runtime.FirstAnomalyFreezer.FILE_JOURNAL,
                        firstAnomaly.journalText.toByteArray(Charsets.UTF_8))
                }
                firstAnomaly.maskedPngBytes?.let { bytes ->
                    writeEntry(zos, com.ma9.host.runtime.FirstAnomalyFreezer.FILE_FRAME, bytes)
                }
            }
        }

        verifyArchive(outputFile, engineCanvas != null, starts != null)
        outputFile.parentFile?.let { dir ->
            pruneOldBundles(dir, keepNewest = maxRetained, keepFile = outputFile)
        }

        return BundleResult(
            file = outputFile,
            sizeBytes = outputFile.length(),
            hasScreenshot = hasPng,
            sanitizedLogCount = sanitizedLogs.size,
            frameWidth = if (hasPng) frameWidth else 0,
            frameHeight = if (hasPng) frameHeight else 0,
        )
    }

    fun pruneOldBundles(dir: File, keepNewest: Int = MAX_RETAINED_BUNDLES, keepFile: File? = null) {
        if (keepNewest <= 0 || !dir.isDirectory) return
        val existing = dir.listFiles { f ->
            f.isFile && f.name.startsWith(FILE_PREFIX) && f.name.endsWith(FILE_SUFFIX)
        } ?: return
        if (existing.size <= keepNewest) return
        val keepPath = keepFile?.absolutePath
        val sortedDesc = existing.sortedWith(
            compareByDescending<File> { it.absolutePath == keepPath }
                .thenByDescending { it.lastModified() }
                .thenByDescending { it.name },
        )
        for (stale in sortedDesc.drop(keepNewest)) {
            runCatching { stale.delete() }
        }
    }

    private fun writeEntry(zos: ZipOutputStream, name: String, bytes: ByteArray) {
        val entry = ZipEntry(name)
        zos.putNextEntry(entry)
        zos.write(bytes)
        zos.closeEntry()
    }
}

/** An explicit local action. The default diagnostic and anonymous reporting have no frame access. */
interface MaskedDiagnosticExport {
    fun exportMaskedDiagnostic(done: (String) -> Unit)
}

/** The system chooser is a fallback for devices without Downloads. */
internal object DiagnosticBundleExporter {

    private const val CACHE_SUBDIR = "diagnostics"

    fun createLocalBundle(
        context: Context,
        captureManager: ScreenCaptureManager,
        dataRoot: File,
        overlayBounds: IntArray? = null, logs: List<String> = emptyList(),
    ) = createBundle(context, captureManager, dataRoot, null, overlayBounds, logs)

    fun createLocalBundleWithMaskedFrame(
        context: Context, captureManager: ScreenCaptureManager, dataRoot: File,
        overlayBounds: IntArray? = null, logs: List<String> = emptyList(),
    ): DiagnosticBundlePackager.BundleResult {
        val frame = checkNotNull(captureManager.latestCapturedFrameSnapshot())
        check(captureManager.isCaptureCurrent() && frame.width == captureManager.captureWidth &&
            frame.height == captureManager.captureHeight && frame.width > frame.height)
        return createBundle(context, captureManager, dataRoot, frame, overlayBounds, logs)
    }

    private fun createBundle(
        context: Context, captureManager: ScreenCaptureManager, dataRoot: File,
        frame: ScreenCaptureManager.RgbaFrame?, overlayBounds: IntArray?, logs: List<String>,
    ): DiagnosticBundlePackager.BundleResult {
        val summary = OverlayDiagnosticSummary.buildForAndroidHost(context, captureManager, dataRoot, overlayBounds)
        val captureWidth = captureManager.captureWidth
        val captureHeight = captureManager.captureHeight
        val (canvasWidth, canvasHeight) = OverlayDiagnosticSummary.normalizedCanvasSize(captureWidth, captureHeight)
        val matchingGeometry = captureManager.isCaptureCurrent()
        val engineCanvas = DiagnosticEngineJournal.Canvas(
            width = canvasWidth,
            height = canvasHeight,
            safeLeft = if (matchingGeometry) captureManager.safeInsetLeft720p else -1,
            safeRight = if (matchingGeometry) captureManager.safeInsetRight720p else -1,
            versionName = BuildConfig.VERSION_NAME,
            versionCode = BuildConfig.VERSION_CODE,
            revision = BuildConfig.SOURCE_REVISION,
        )
        val stamp = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())
        val outDir = File(context.cacheDir, CACHE_SUBDIR).apply { mkdirs() }
        if (frame != null) {
            val masked = File.createTempFile("${DiagnosticBundlePackager.FILE_PREFIX}$stamp-masked-", ".zip", outDir)
            return try {
                DiagnosticBundlePackager.writeMaskedFrameZip(masked, summary, dataRoot, engineCanvas, frame, logs)
            } catch (e: Exception) {
                masked.delete()
                throw e
            }
        }
        val outFile = File(outDir, "${DiagnosticBundlePackager.FILE_PREFIX}$stamp${DiagnosticBundlePackager.FILE_SUFFIX}")
        return DiagnosticBundlePackager.writeShareableZip(outFile, summary, dataRoot, engineCanvas, logs)
    }

    fun saveToDownloads(context: Context, result: DiagnosticBundlePackager.BundleResult): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q || (result.hasScreenshot && !result.topBarMasked)) return false
        val resolver = context.contentResolver
        val values = ContentValues().apply {
            put(MediaStore.MediaColumns.DISPLAY_NAME, result.file.name)
            put(MediaStore.MediaColumns.MIME_TYPE, "application/zip")
            put(MediaStore.MediaColumns.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/MA9")
            put(MediaStore.MediaColumns.IS_PENDING, 1)
        }
        val uri = runCatching { resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) }
            .getOrNull() ?: return false
        return runCatching {
            checkNotNull(resolver.openOutputStream(uri)).use { dest ->
                result.file.inputStream().use { src -> check(src.copyTo(dest) == result.sizeBytes) }
            }
            values.clear()
            values.put(MediaStore.MediaColumns.IS_PENDING, 0)
            check(resolver.update(uri, values, null, null) > 0)
            true
        }.getOrElse {
            runCatching { resolver.delete(uri, null, null) }
            false
        }
    }

    fun requestDocument(context: Context, result: DiagnosticBundlePackager.BundleResult): Boolean {
        if (result.hasScreenshot && !result.topBarMasked) return false
        return com.ma9.host.ui.MainActivity.requestZipSave(context, result)
    }

    fun launchShareChooser(
        context: Context,
        result: DiagnosticBundlePackager.BundleResult,
    ): Boolean {
        if (result.hasScreenshot && !result.topBarMasked) return false
        val authority = "${context.packageName}.fileprovider"
        val uri = FileProvider.getUriForFile(context, authority, result.file)
        val shareIntent = Intent(Intent.ACTION_SEND).apply {
            type = "application/zip"
            putExtra(Intent.EXTRA_STREAM, uri)
            putExtra(Intent.EXTRA_SUBJECT, "MA9 本地诊断包 (${result.file.name})")
            putExtra(Intent.EXTRA_TEXT, if (result.hasScreenshot) "MA9 本地诊断包，含已遮挡顶栏的游戏画面。"
                else "MA9 本地诊断包，含设备环境和任务记录，不含截图。")
            clipData = ClipData.newUri(context.contentResolver, result.file.name, uri)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        val chooser = Intent.createChooser(shareIntent, "导出 / 分享 MA9 诊断包").apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        return runCatching {
            context.startActivity(chooser)
            true
        }.getOrDefault(false)
    }
}
