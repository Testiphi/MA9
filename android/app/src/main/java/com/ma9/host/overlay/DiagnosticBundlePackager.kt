package com.ma9.host.overlay

import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import androidx.core.content.FileProvider
import com.ma9.host.BuildConfig
import com.ma9.host.capture.ScreenCaptureManager
import java.io.BufferedOutputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.nio.ByteBuffer
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/**
 * Pure JVM-testable local diagnostic ZIP packager (strictly offline — zero network I/O).
 *
 * Bundles:
 *   - `summary.txt`: strictly sanitized diagnostic summary card;
 *   - `recent_logs.txt`: recent service logs with every line sanitized;
 *   - `engine_journal.jsonl`: bounded, allowlisted engine events and canvas geometry;
 *   - `latest_frame.png`: latest captured RGBA frame encoded as full-resolution PNG (or `frame_note.txt` if unavailable).
 */
internal object DiagnosticBundlePackager {

    const val ENTRY_SUMMARY = "summary.txt"
    const val ENTRY_RECENT_LOGS = "recent_logs.txt"
    const val ENTRY_ENGINE_JOURNAL = "engine_journal.jsonl"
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
        if (width <= 0 || height <= 0) return null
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

    fun sanitizeLogsForBundle(rawLogs: List<String>): List<String> =
        rawLogs.asSequence()
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .map { OverlayDiagnosticSummary.sanitizeDiagnosticText(it) }
            .toList()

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
    ): BundleResult {
        outputFile.parentFile?.mkdirs()
        val sanitizedSummary = OverlayDiagnosticSummary.sanitizeDiagnosticText(summaryText)
        val sanitizedLogs = sanitizeLogsForBundle(rawLogs)
        val logsBody = if (sanitizedLogs.isEmpty()) "暂无运行日志" else sanitizedLogs.joinToString("\n")
        val hasPng = pngBytes != null && pngBytes.isNotEmpty()
        val engineBody = if (engineDataRoot != null && engineCanvas != null) {
            runCatching { DiagnosticEngineJournal.collect(engineDataRoot, engineCanvas) }.getOrNull()
        } else {
            null
        }

        ZipOutputStream(BufferedOutputStream(FileOutputStream(outputFile))).use { zos ->
            writeEntry(zos, ENTRY_SUMMARY, sanitizedSummary.toByteArray(Charsets.UTF_8))
            writeEntry(zos, ENTRY_RECENT_LOGS, logsBody.toByteArray(Charsets.UTF_8))
            if (engineBody != null) writeEntry(zos, ENTRY_ENGINE_JOURNAL, engineBody.toByteArray(Charsets.UTF_8))
            if (hasPng) {
                writeEntry(zos, ENTRY_LATEST_FRAME, pngBytes!!)
            } else {
                writeEntry(
                    zos,
                    ENTRY_FRAME_NOTE,
                    "暂无最新截屏帧（请先开启录屏并执行一次页面自检或任务后再导出）".toByteArray(Charsets.UTF_8),
                )
            }
        }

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

/**
 * Android host bridge encoding [ScreenCaptureManager.RgbaFrame] into original-size PNG
 * and sharing the local `.zip` bundle via [FileProvider] (`ACTION_SEND`, zero network upload).
 */
internal object DiagnosticBundleExporter {

    private const val CACHE_SUBDIR = "diagnostics"

    fun encodeFrameToPng(frame: ScreenCaptureManager.RgbaFrame?): ByteArray? {
        if (frame == null) return null
        val tight = DiagnosticBundlePackager.packOpaqueTightRgba(
            rgbaBytes = frame.rgbaBytes,
            width = frame.width,
            height = frame.height,
            rowStride = frame.rowStride,
        ) ?: return null

        val bitmap = Bitmap.createBitmap(frame.width, frame.height, Bitmap.Config.ARGB_8888)
        return try {
            bitmap.copyPixelsFromBuffer(ByteBuffer.wrap(tight))
            val out = ByteArrayOutputStream(256 * 1024)
            if (bitmap.compress(Bitmap.CompressFormat.PNG, 100, out)) out.toByteArray() else null
        } finally {
            bitmap.recycle()
        }
    }

    fun createLocalBundle(
        context: Context,
        captureManager: ScreenCaptureManager,
        dataRoot: File,
        lastStopReason: String,
        recentLogs: List<String>,
        allowLiveFallbackCapture: Boolean = false,
    ): DiagnosticBundlePackager.BundleResult {
        var frame = captureManager.latestCapturedFrameSnapshot()
        if (frame == null && allowLiveFallbackCapture && captureManager.isActive()) {
            // Brief settle pause so collapsing the overlay panel completes before fallback grab
            runCatching { Thread.sleep(180L) }
            frame = runCatching { captureManager.captureFrame(timeoutMs = 1200L) }.getOrNull()
        }
        val summary = OverlayDiagnosticSummary.buildForAndroidHost(
            context = context,
            captureManager = captureManager,
            dataRoot = dataRoot,
            lastStopReason = lastStopReason,
            recentLogs = recentLogs,
        )
        val pngBytes = runCatching { encodeFrameToPng(frame) }.getOrNull()
        val captureWidth = frame?.width ?: captureManager.captureWidth
        val captureHeight = frame?.height ?: captureManager.captureHeight
        val (canvasWidth, canvasHeight) = OverlayDiagnosticSummary.normalizedCanvasSize(captureWidth, captureHeight)
        val matchingGeometry = captureWidth == captureManager.captureWidth && captureHeight == captureManager.captureHeight
        val engineCanvas = DiagnosticEngineJournal.Canvas(
            width = canvasWidth,
            height = canvasHeight,
            safeLeft = if (matchingGeometry) captureManager.safeInsetLeft720p else -1,
            safeRight = if (matchingGeometry) captureManager.safeInsetRight720p else -1,
            versionName = BuildConfig.VERSION_NAME,
            versionCode = BuildConfig.VERSION_CODE,
        )
        val stamp = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())
        val outDir = File(context.cacheDir, CACHE_SUBDIR).apply { mkdirs() }
        val outFile = File(outDir, "${DiagnosticBundlePackager.FILE_PREFIX}$stamp${DiagnosticBundlePackager.FILE_SUFFIX}")
        return DiagnosticBundlePackager.writeDiagnosticZip(
            outputFile = outFile,
            summaryText = summary,
            rawLogs = recentLogs,
            pngBytes = pngBytes,
            frameWidth = frame?.width ?: 0,
            frameHeight = frame?.height ?: 0,
            engineDataRoot = dataRoot,
            engineCanvas = engineCanvas,
        )
    }

    fun launchShareChooser(
        context: Context,
        result: DiagnosticBundlePackager.BundleResult,
    ): Boolean {
        val authority = "${context.packageName}.fileprovider"
        val uri = FileProvider.getUriForFile(context, authority, result.file)
        val shareIntent = Intent(Intent.ACTION_SEND).apply {
            type = "application/zip"
            putExtra(Intent.EXTRA_STREAM, uri)
            putExtra(Intent.EXTRA_SUBJECT, "MA9 本地诊断包 (${result.file.name})")
            putExtra(
                Intent.EXTRA_TEXT,
                if (result.hasScreenshot) {
                    "MA9 本地脱敏诊断包（含摘要、日志与原尺寸截屏 PNG，零联网上传）"
                } else {
                    "MA9 本地脱敏诊断包（含摘要与日志，零联网上传）"
                },
            )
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
