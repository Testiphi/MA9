package com.ma9.host.runtime

import java.io.File
import java.time.OffsetDateTime
import org.json.JSONObject

/** Per queue. Engine timestamps have second precision. Ignore the snapshot present at startup. */
internal class MaintenanceSignal(filesDir: File, startedAt: Long) {
    data class Notice(val detectedAt: Long, val estimate: String?)
    private val file = filesDir.resolve("ma9_data/state/maintenance_signal.json")
    private val since = startedAt / 1000 * 1000
    private val initial = read()
    private var seen: Notice? = null
    private var modified = file.lastModified()
    private var size = file.length()

    private fun read(): Notice? = runCatching {
        if (file.length() !in 1..65536) return null
        val json = JSONObject(file.readText())
        if (json.opt("schema_version") != 1 || json.opt("active") != true) return null
        val time = OffsetDateTime.parse(json.getString("detected_at")).toInstant().toEpochMilli()
        Notice(time, (json.opt("estimated_open_hhmm") as? String)?.takeIf(MaintenanceSchedulePolicy::validTime))
    }.getOrNull()

    // A verified notice from this evening still applies across queue restarts.
    fun currentNotice(now: Long) = initial?.takeIf {
        it.detectedAt <= now && now < MaintenanceSchedulePolicy.cutoff(it.detectedAt)
    }

    fun poll(now: Long, force: Boolean = false): Notice? {
        val stamp = file.lastModified()
        if (stamp == 0L && !force) return null
        val length = file.length()
        if (!force && stamp == modified && length == size) return null
        modified = stamp
        size = length
        val notice = read() ?: return null
        if (notice == initial || notice == seen || notice.detectedAt !in since..now ||
            notice.detectedAt < (seen?.detectedAt ?: 0L)) return null
        seen = notice
        return notice
    }

    fun clear() {
        if (!file.isFile) return
        AccountMemoBridge.atomicWrite(file, JSONObject().put("schema_version", 1).put("active", false).toString())
        seen = null
    }
}
