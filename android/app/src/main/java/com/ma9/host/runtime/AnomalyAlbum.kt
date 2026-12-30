package com.ma9.host.runtime

import com.ma9.host.overlay.DiagnosticCodeCodec
import org.json.JSONObject
import java.io.File

/** Private rolling index. Directory names are local timestamps, never included in the diagnostic code. */
internal object AnomalyAlbum {
    data class Entry(val directory: File, val reason: String, val unread: Boolean) {
        val frame get() = File(directory, FirstAnomalyFreezer.FILE_FRAME)
        fun code() = File(directory, "code").readText()
        fun markRead() = File(directory, "unread").delete()
    }

    private fun root(data: File) = File(data, "debug/anomaly_album")
    private fun folders(data: File) = root(data).listFiles().orEmpty()
        .filter { it.isDirectory && it.name.toLongOrNull() != null }
        .sortedByDescending { it.name.toLong() }

    @Synchronized fun record(data: File, meta: JSONObject, journal: String, masked: ByteArray?) {
        val parent = root(data).apply { mkdirs() }
        val stamp = maxOf(System.currentTimeMillis(), (folders(data).firstOrNull()?.name?.toLong() ?: 0L) + 1L)
        val pending = File(parent, "pending")
        pending.deleteRecursively()
        check(pending.mkdir())
        val reason = QueueRunPolicy.displaySummary(meta.optString("summary"),
            QueueRunPolicy.stopHint(meta.optString("reason_code"))).take(240)
        File(pending, "reason").writeText(reason)
        File(pending, "code").writeText(DiagnosticCodeCodec.encode(reason, journal, meta.toString()))
        if (masked != null && masked.isNotEmpty()) File(pending, FirstAnomalyFreezer.FILE_FRAME).writeBytes(masked)
        File(pending, "unread").createNewFile()
        check(pending.renameTo(File(parent, stamp.toString())))
        folders(data).drop(5).forEach { it.deleteRecursively() }
    }

    @Synchronized fun entries(data: File) = folders(data).take(5).mapNotNull { dir ->
        runCatching { Entry(dir, File(dir, "reason").readText(), File(dir, "unread").exists()) }.getOrNull()
    }
}
