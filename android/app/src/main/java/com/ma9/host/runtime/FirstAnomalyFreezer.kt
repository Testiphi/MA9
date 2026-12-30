package com.ma9.host.runtime

import com.ma9.host.capture.ScreenCaptureManager
import com.ma9.host.overlay.DiagnosticBundlePackager
import com.ma9.host.overlay.DiagnosticEngineJournal
import com.ma9.host.overlay.OverlayDiagnosticSummary
import org.json.JSONObject
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Freezes sanitized evidence of the VERY FIRST anomaly in a run so subsequent retries,
 * cleanup frames, or log rotations cannot bury the root cause.
 *
 * Strictly privacy-safe:
 * - Allowlisted metadata + sanitized summary text only (no session/account/wallet/path);
 * - Projected engine journal via [DiagnosticEngineJournal.collect];
 * - Optional PNG strictly top-bar-masked via [DiagnosticBundlePackager.encodeMaskedPng].
 */
internal class FirstAnomalyFreezer {
    companion object {
        const val DIR_REL = "debug/first_anomaly"
        const val FILE_META = "first_anomaly.json"
        const val FILE_JOURNAL = "first_anomaly_journal.jsonl"
        const val FILE_FRAME = "first_anomaly_frame.png"

        data class FrozenEvidence(
            val metaJson: String,
            val journalText: String,
            val maskedPngBytes: ByteArray?,
        )

        fun dir(dataRoot: File): File = File(dataRoot, DIR_REL)

        fun readFrozen(dataRoot: File): FrozenEvidence? {
            val d = dir(dataRoot)
            val metaFile = File(d, FILE_META)
            if (!metaFile.isFile) return null
            val meta = runCatching { metaFile.readText(Charsets.UTF_8) }.getOrNull() ?: return null
            val journal = runCatching { File(d, FILE_JOURNAL).readText(Charsets.UTF_8) }.getOrDefault("")
            val pngFile = File(d, FILE_FRAME)
            val png = if (pngFile.isFile) runCatching { pngFile.readBytes() }.getOrNull() else null
            return FrozenEvidence(meta, journal, png?.takeIf { it.isNotEmpty() })
        }

        fun clearOnDisk(dataRoot: File) {
            runCatching { dir(dataRoot).deleteRecursively() }
        }
    }

    private val frozenForRun = AtomicBoolean(false)

    fun beginRun(dataRoot: File? = null) {
        frozenForRun.set(false)
        if (dataRoot != null) clearOnDisk(dataRoot)
    }

    fun isFrozenForRun(): Boolean = frozenForRun.get()

    /**
     * Freeze the first anomaly of this run. Subsequent calls in the same run are no-ops
     * and return `false` so the original evidence stays intact.
     */
    fun freezeOnce(
        dataRoot: File,
        taskId: String,
        status: String,
        reasonCode: String,
        summaryText: String,
        canvas: DiagnosticEngineJournal.Canvas,
        rgbaFrame: ScreenCaptureManager.RgbaFrame? = null,
        nowEpochSec: Long = System.currentTimeMillis() / 1000L,
    ): Boolean {
        if (!frozenForRun.compareAndSet(false, true)) return false
        return runCatching {
            val outDir = dir(dataRoot).apply { mkdirs() }
            val journal = runCatching { DiagnosticEngineJournal.collect(dataRoot, canvas) }.getOrDefault("")
            val maskedPng = if (rgbaFrame != null && rgbaFrame.width > rgbaFrame.height) {
                runCatching { DiagnosticBundlePackager.encodeMaskedPng(rgbaFrame) }.getOrNull()
            } else {
                null
            }
            val pngFile = File(outDir, FILE_FRAME)
            if (maskedPng != null && maskedPng.isNotEmpty()) {
                pngFile.writeBytes(maskedPng)
            } else if (pngFile.exists()) {
                pngFile.delete()
            }
            File(outDir, FILE_JOURNAL).writeText(journal, Charsets.UTF_8)
            val cleanSummary = OverlayDiagnosticSummary.sanitizeDiagnosticText(summaryText).take(240)
            val cleanReason = OverlayDiagnosticSummary.sanitizeDiagnosticText(reasonCode).take(96)
            val meta = JSONObject()
                .put("schema_version", 1)
                .put("task_id", taskId.take(48))
                .put("status", status.take(32))
                .put("reason_code", cleanReason)
                .put("summary", cleanSummary)
                .put("canvas_width", canvas.width)
                .put("canvas_height", canvas.height)
                .put("utc_second", (nowEpochSec % 86400L).coerceAtLeast(0L))
                .put("has_masked_frame", maskedPng != null && maskedPng.isNotEmpty())
                .put("app_version", canvas.versionName.take(32))
                .put("revision", canvas.revision.take(16))
            File(outDir, FILE_META).writeText(meta.toString(2) + "\n", Charsets.UTF_8)
            runCatching { AnomalyAlbum.record(dataRoot, meta, journal, maskedPng) }
            true
        }.getOrElse {
            frozenForRun.set(false)
            false
        }
    }
}
