package com.ma9.host.runtime

import com.ma9.host.BuildConfig
import org.json.JSONObject
import java.io.File

/**
 * Tracks active automation runs via `<dataRoot>/debug/running.marker` to detect
 * unclean process termination (Android LMK / battery optimizer background kill).
 *
 * Strictly privacy-safe: stores only non-PII task metadata and process PID.
 */
internal object RunningMarker {
    private const val REL_PATH = "debug/running.marker"
    private const val RECOVERY = "debug/last_unclean_exit.json"
    private val labels = mapOf(
        "multiplayer" to "多人比赛", "daily_loot" to "车辆战利品", "daily_events" to "每日赛事",
        "season_events" to "赛季赛事", "gauntlet" to "擂台", "free_rewards" to "免费福利",
        "basic_cycle" to "轮转任务", "screen_probe" to "页面自检",
    )

    // Store only a task category and a local day. Never copy the marker or its free-form label.
    private fun remember(root: File, task: String, started: Long) {
        val target = File(root, RECOVERY)
        val temp = File(target.parentFile, ".last_unclean_exit.tmp")
        val day = java.time.Instant.ofEpochMilli(started).atZone(java.time.ZoneId.systemDefault()).toLocalDate()
        val record = JSONObject().put("task", task.takeIf { it in labels } ?: "unknown")
        if (started > 0) record.put("day", day.toEpochDay())
        temp.writeText(record.toString())
        if (!temp.renameTo(target)) temp.delete()
    }

    fun previousExitSummary(root: File): String? = runCatching {
        val file = File(root, RECOVERY)
        if (!file.isFile || file.length() !in 1..512) return null
        val record = JSONObject(file.readText())
        val label = labels[record.optString("task")] ?: "自动任务"
        val whenStarted = when (java.time.LocalDate.now().toEpochDay() - record.optLong("day", -1)) {
            0L -> "今天"
            1L -> "昨天"
            else -> "此前"
        }
        "异常退出补记：$whenStarted 启动的「$label」未正常结束，可能被系统回收。建议将 MA9 和游戏省电设为无限制，并在最近任务中加锁。"
    }.getOrNull()

    data class UncleanExitNotice(
        val taskId: String,
        val taskLabel: String,
        val previousPid: Int,
        val startedEpochMs: Long,
        val messageZh: String,
    )

    fun markerFile(dataRoot: File): File = File(dataRoot, REL_PATH)

    fun markRunning(
        dataRoot: File,
        taskId: String,
        taskLabel: String,
        pid: Int,
        nowMs: Long = System.currentTimeMillis(),
        appVersion: String = BuildConfig.VERSION_NAME,
        revision: String = BuildConfig.SOURCE_REVISION,
    ): Boolean = runCatching {
        val target = markerFile(dataRoot)
        target.parentFile?.mkdirs()
        val payload = JSONObject()
            .put("schema_version", 1)
            .put("pid", pid)
            .put("task_id", taskId.take(48))
            .put("task_label", taskLabel.take(64))
            .put("started_epoch_ms", nowMs)
            .put("app_version", appVersion.take(32))
            .put("revision", revision.take(16))
        val tmp = File(target.parentFile, ".running.marker.$pid.tmp")
        tmp.writeText(payload.toString(), Charsets.UTF_8)
        if (!tmp.renameTo(target)) {
            target.writeText(payload.toString(), Charsets.UTF_8)
            tmp.delete()
        }
        true
    }.getOrDefault(false)

    fun clear(dataRoot: File): Boolean = runCatching {
        val f = markerFile(dataRoot)
        !f.exists() || f.delete()
    }.getOrDefault(false)

    /**
     * Preserve `running.marker` when the service is torn down by Android (`service_destroyed`)
     * so the next launch can still detect and explain the background reclaim.
     */
    fun shouldClearOnExit(stopReason: String?): Boolean = stopReason != "service_destroyed"

    /**
     * Detect and consume a stale `running.marker` left behind by a killed previous process
     * (or an OS-reclaimed service when no task is currently running).
     * Returns `null` if no marker exists or if it belongs to the current live PID while active.
     */
    @Synchronized fun consumeUncleanExit(
        dataRoot: File,
        currentPid: Int,
        allowSamePidWhenIdle: Boolean = false,
    ): UncleanExitNotice? {
        val file = markerFile(dataRoot)
        if (!file.isFile) return null
        val parsed = runCatching { JSONObject(file.readText(Charsets.UTF_8)) }.getOrNull()
        val prevPid = parsed?.optInt("pid", -1) ?: -1
        if (!allowSamePidWhenIdle && prevPid == currentPid && currentPid > 0) return null
        val taskId = parsed?.optString("task_id", "").orEmpty().ifBlank { "unknown" }
        val rawLabel = labels[taskId] ?: "自动任务"
        val started = parsed?.optLong("started_epoch_ms", 0L) ?: 0L
        runCatching { remember(dataRoot, taskId, started) }
        runCatching { file.delete() }
        val msg = "上次「$rawLabel」未正常结束，可能被系统后台回收。请核对游戏画面与余油，在电池设置中将 MA9 与游戏设为无限制、在最近任务中加锁后再继续"
        return UncleanExitNotice(taskId, rawLabel, prevPid, started, msg)
    }
}
