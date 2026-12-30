package com.ma9.host.overlay

import android.content.Context
import com.ma9.host.runtime.CarSlotRangeParser
import org.json.JSONObject
import java.io.File

/**
 * Atomic per-league classic slot-order storage in `<dataRoot>/config/car-slots.json`
 * (`"classic.<league>": "1-12"`), preserving all other keys cleanly.
 */
internal class MpLeagueSlotStore(private val file: File) {
    constructor(context: Context) : this(File(context.filesDir, "ma9_data/config/car-slots.json"))

    fun hasOverrides(): Boolean = synchronized(lock) {
        readDoc()?.keys()?.asSequence()?.any { it.startsWith("classic.") } == true
    }

    fun readLeagueSpec(league: String): String = synchronized(lock) {
        val obj = readDoc() ?: return@synchronized ""
        val raw = obj.opt("classic.$league") ?: return@synchronized ""
        when (raw) {
            is String -> raw.trim()
            else -> ""
        }
    }

    /**
     * Save or clear (when blank/empty) the slot range for ``classic.<league>``.
     * Uses maxSlot=200 to stay compatible with `car_slots.py:slot_number`.
     */
    fun saveLeagueSpec(league: String, rawSpec: String): CarSlotRangeParser.ParseResult = synchronized(lock) {
        val parsed = CarSlotRangeParser.parse(
            rawSpec,
            maxPerRange = 200,
            maxTotal = 200,
            maxSlot = 200,
            emptyHint = "留空=按本段优先车单",
        )
        val doc = readDoc() ?: JSONObject()
        val key = "classic.$league"
        if (parsed.slots.isEmpty()) {
            doc.remove(key)
        } else {
            doc.put(key, CarSlotRangeParser.formatCompactSpec(parsed.slots))
        }
        val parent = file.parentFile
        parent?.mkdirs()
        val tmp = File(parent, ".${file.name}.tmp")
        val payload = doc.toString(2) + "\n"
        tmp.writeText(payload, Charsets.UTF_8)
        if (!tmp.renameTo(file)) {
            file.writeText(payload, Charsets.UTF_8)
            tmp.delete()
        }
        parsed
    }

    private fun readDoc(): JSONObject? = runCatching {
        if (!file.isFile) return null
        val raw = file.readText(Charsets.UTF_8).removePrefix("\uFEFF").trim()
        if (raw.isEmpty()) null else JSONObject(raw)
    }.getOrNull()

    private companion object {
        val lock = Any()
    }
}
