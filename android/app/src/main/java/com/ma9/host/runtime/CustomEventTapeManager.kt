package com.ma9.host.runtime

import java.io.File
import org.json.JSONArray
import org.json.JSONObject

/** Only the host chooses filenames. Queue parameters and shared backups cannot supply a path. */
internal class CustomEventTapeManager(private val filesDir: File) {
    private val state = filesDir.resolve("ma9_data/state")
    private val active = state.resolve("active_custom_tape.json")

    data class Step(
        val offset: Long, val action: String, val x: Double, val y: Double,
        val x2: Double, val y2: Double, val duration: Long,
    ) {
        init {
            require(offset in 0..300_000 && duration in 0..300_000)
            require(action in setOf("tap", "hold", "swipe"))
            require(listOf(x, y, x2, y2).all { it in 0.0..1.0 })
        }
        fun json() = JSONObject().put("t_ms", offset).put("action", action).put("x", x).put("y", y)
            .put("x2", x2).put("y2", y2).put("duration_ms", duration)
    }

    data class Summary(val count: Int, val seconds: Long)

    private fun file(id: String): File {
        require(id.matches(Regex("[a-zA-Z0-9_-]{1,128}")))
        return state.resolve("custom_event_tapes/$id.json")
    }

    private fun validate(rows: JSONArray): Summary {
        require(rows.length() in 1..4096)
        var previous = -1L
        var end = 0L
        for (i in 0 until rows.length()) {
            val row = rows.getJSONObject(i)
            val step = Step(row.getLong("t_ms"), row.getString("action"), row.getDouble("x"), row.getDouble("y"),
                row.getDouble("x2"), row.getDouble("y2"), row.getLong("duration_ms"))
            require(previous <= step.offset)
            previous = step.offset
            end = maxOf(end, step.offset + step.duration)
        }
        return Summary(rows.length(), (end + 999) / 1000)
    }

    fun summary(id: String): Summary? = runCatching {
        val target = file(id)
        require(target.length() in 1..1_500_000)
        val obj = JSONObject(target.readText())
        require(obj.getString("task_id") == id)
        validate(obj.getJSONArray("steps"))
    }.getOrNull()

    fun save(id: String, steps: List<Step>, config: OverlayConfigStore) {
        val rows = JSONArray(steps.sortedBy { it.offset }.map { it.json() })
        validate(rows)
        val obj = JSONObject().put("task_id", id).put("steps", rows)
        AccountMemoBridge.atomicWrite(file(id), obj.toString())
        config.enableTape(id, true)
    }

    fun clear(id: String, config: OverlayConfigStore) {
        val target = file(id)
        check(!target.exists() || target.delete())
        config.enableTape(id, false)
    }

    fun deactivate() {
        AccountMemoBridge.atomicWrite(active, JSONObject().put("enabled", false).toString())
    }

    fun prepare(task: String, params: JSONObject, enabled: Map<String, Boolean>): JSONObject {
        val options = JSONObject(params.toString())
        for (key in listOf("use_custom_tape", "custom_tape_task_id", "custom_tape_path")) options.remove(key)
        val id = taskKey(task, params)
        val mirror = JSONObject().put("enabled", false)
        if (id != null && enabled[id] == true && summary(id) != null) {
            val path = file(id).absolutePath
            options.put("use_custom_tape", true).put("custom_tape_task_id", id).put("custom_tape_path", path)
            mirror.put("enabled", true).put("task_id", id).put("tape_path", path)
                .put("updated_at", java.time.Instant.now().toString())
        }
        AccountMemoBridge.atomicWrite(active, mirror.toString())
        return options
    }

    companion object {
        fun taskKey(task: String, params: JSONObject): String? {
            if (params.opt("mode") != "race" || task !in setOf("daily_loot", "daily_events", "season_events")) return null
            val live = params.optString("live_card_id", "")
            if (live.isNotEmpty()) return "live_$live".takeIf { it.matches(Regex("[a-zA-Z0-9_-]{1,128}")) }
            return when (task) {
                "daily_events" -> OverlayConfigStore.dailyCard(params.optString("event"))
                "season_events" -> if (params.opt("event") == "rampage") "season_rampage" else task
                else -> task
            }
        }
    }
}
