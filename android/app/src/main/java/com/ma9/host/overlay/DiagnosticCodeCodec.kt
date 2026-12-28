package com.ma9.host.overlay

import android.content.Context
import com.ma9.host.BuildConfig
import com.ma9.host.capture.ScreenCaptureManager
import com.ma9.host.runtime.FirstAnomalyFreezer
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.Base64
import java.util.zip.Deflater
import java.util.zip.Inflater

/**
 * F9: Compact clipboard diagnostic code (`MA9D1:<base64url(zlib(utf8(json)))>`).
 *
 * Designed for emulator/cloud-phone players who cannot easily upload `.zip` files in QQ:
 * - Strictly sanitized: allowlisted summary + last <= 25 projected `DiagnosticEngineJournal` rows
 *   + sanitized `FirstAnomalyFreezer` metadata (never raw screenshots, balances, tokens, or paths).
 * - Guaranteed `<= 3,800` characters total (safely below QQ's ~4,500-char single-message limit).
 */
internal object DiagnosticCodeCodec {
    const val PREFIX = "MA9D1:"
    const val SCHEMA_VERSION = 1
    const val MAX_CODE_CHARS = 3800
    const val DEFAULT_MAX_JOURNAL_EVENTS = 25
    private const val MAX_DECODED_BYTES = 128 * 1024

    private val FORBIDDEN_ANOMALY_KEYS = setOf(
        "session", "serial", "nickname", "blue_tokens", "coins", "account",
        "path", "words", "frames", "uid", "token", "secret", "webhook",
    )

    fun encode(
        summaryText: String,
        journalJsonl: String?,
        firstAnomalyMetaJson: String? = null,
        maxJournalEvents: Int = DEFAULT_MAX_JOURNAL_EVENTS,
    ): String {
        val cleanSummary = OverlayDiagnosticSummary.sanitizeDiagnosticText(
            DiagnosticBundlePackager.allowedSummary(summaryText).ifBlank { summaryText },
        ).take(420)

        val allJournal = parseJournalLines(journalJsonl)
        val contextHeader = allJournal.firstOrNull { it.optString("event") == "bundle_context" }
        val nonHeaderEvents = allJournal.filter { it.optString("event") != "bundle_context" }
        val cleanAnomaly = sanitizeAnomalyMeta(firstAnomalyMetaJson)

        val budgets = listOf(maxJournalEvents.coerceIn(1, 25), 18, 12, 8, 4, 2, 0).distinct()
        for (keepCount in budgets) {
            val tail = if (keepCount <= 0) emptyList() else nonHeaderEvents.takeLast(keepCount)
            val candidate = packJson(cleanSummary, contextHeader, tail, cleanAnomaly)
            if (candidate.length <= MAX_CODE_CHARS) return candidate
        }
        // Final fallback without anomaly metadata if anomaly payload itself was massive
        val minimal = packJson(cleanSummary.take(260), contextHeader, emptyList(), null)
        return if (minimal.length <= MAX_CODE_CHARS) minimal else minimal.take(MAX_CODE_CHARS)
    }

    fun decode(code: String): JSONObject {
        val trimmed = code.trim()
        require(trimmed.startsWith(PREFIX)) { "诊断码前缀必须为 $PREFIX" }
        require(trimmed.length <= MAX_CODE_CHARS) { "诊断码超过最大长度 $MAX_CODE_CHARS" }
        val b64 = trimmed.removePrefix(PREFIX)
        val compressed = Base64.getUrlDecoder().decode(b64)
        val raw = inflateBounded(compressed, MAX_DECODED_BYTES)
        val obj = JSONObject(String(raw, Charsets.UTF_8))
        require(obj.optInt("v", 0) == SCHEMA_VERSION) { "不支持的诊断码版本" }
        return obj
    }

    fun buildForHost(
        context: Context,
        captureManager: ScreenCaptureManager,
        dataRoot: File,
    ): String {
        val summary = OverlayDiagnosticSummary.buildForAndroidHost(context, captureManager, dataRoot)
        val captureWidth = captureManager.captureWidth
        val captureHeight = captureManager.captureHeight
        val (canvasWidth, canvasHeight) = OverlayDiagnosticSummary.normalizedCanvasSize(captureWidth, captureHeight)
        val matchingGeometry = captureManager.isCaptureCurrent()
        val canvas = DiagnosticEngineJournal.Canvas(
            width = canvasWidth,
            height = canvasHeight,
            safeLeft = if (matchingGeometry) captureManager.safeInsetLeft720p else -1,
            safeRight = if (matchingGeometry) captureManager.safeInsetRight720p else -1,
            versionName = BuildConfig.VERSION_NAME,
            versionCode = BuildConfig.VERSION_CODE,
            revision = BuildConfig.SOURCE_REVISION,
        )
        val journal = runCatching { DiagnosticEngineJournal.collect(dataRoot, canvas) }.getOrNull()
        val anomaly = runCatching { FirstAnomalyFreezer.readFrozen(dataRoot)?.metaJson }.getOrNull()
        return encode(summary, journal, anomaly)
    }

    private fun parseJournalLines(jsonl: String?): List<JSONObject> {
        if (jsonl.isNullOrBlank()) return emptyList()
        val out = mutableListOf<JSONObject>()
        for (line in jsonl.lineSequence()) {
            val s = line.trim()
            if (s.isEmpty()) continue
            runCatching { JSONObject(s) }.getOrNull()?.let { out.add(it) }
        }
        return out
    }

    private fun sanitizeAnomalyMeta(raw: String?): JSONObject? {
        if (raw.isNullOrBlank()) return null
        val obj = runCatching { JSONObject(raw) }.getOrNull() ?: return null
        val out = JSONObject()
        val keys = obj.keys()
        while (keys.hasNext()) {
            val k = keys.next()
            if (k.lowercase() in FORBIDDEN_ANOMALY_KEYS) continue
            val v = obj.opt(k)
            when (v) {
                is String -> out.put(k, OverlayDiagnosticSummary.sanitizeDiagnosticText(v).take(160))
                is Number, is Boolean -> out.put(k, v)
            }
        }
        return if (out.length() > 0) out else null
    }

    private fun packJson(
        summary: String,
        contextHeader: JSONObject?,
        events: List<JSONObject>,
        anomaly: JSONObject?,
    ): String {
        val payload = JSONObject()
            .put("v", SCHEMA_VERSION)
            .put("summary", summary)
        if (contextHeader != null) payload.put("ctx", contextHeader)
        val arr = JSONArray()
        for (ev in events) arr.put(ev)
        payload.put("journal", arr)
        if (anomaly != null) payload.put("anomaly", anomaly)

        val utf8 = payload.toString().toByteArray(Charsets.UTF_8)
        val compressed = deflateZlib(utf8)
        return PREFIX + Base64.getUrlEncoder().withoutPadding().encodeToString(compressed)
    }

    private fun deflateZlib(input: ByteArray): ByteArray {
        val deflater = Deflater(Deflater.BEST_COMPRESSION)
        try {
            deflater.setInput(input)
            deflater.finish()
            val out = ByteArrayOutputStream(input.size.coerceAtMost(4096))
            val buf = ByteArray(1024)
            while (!deflater.finished()) {
                val n = deflater.deflate(buf)
                if (n <= 0) break
                out.write(buf, 0, n)
            }
            return out.toByteArray()
        } finally {
            deflater.end()
        }
    }

    private fun inflateBounded(compressed: ByteArray, maxBytes: Int): ByteArray {
        val inflater = Inflater()
        try {
            inflater.setInput(compressed)
            val out = ByteArrayOutputStream()
            val buf = ByteArray(1024)
            var total = 0
            while (!inflater.finished()) {
                val n = inflater.inflate(buf)
                if (n == 0) {
                    if (inflater.needsInput() || inflater.needsDictionary()) break
                }
                total += n
                require(total <= maxBytes) { "诊断码解压体积超出上限" }
                out.write(buf, 0, n)
            }
            return out.toByteArray()
        } finally {
            inflater.end()
        }
    }
}
