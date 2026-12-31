package com.ma9.host.runtime

import java.time.DayOfWeek
import java.time.Instant
import java.time.LocalTime
import java.time.ZoneId
import org.json.JSONObject

internal object MaintenanceSchedulePolicy {
    private val shanghai = ZoneId.of("Asia/Shanghai")
    private val start = LocalTime.of(15, 30)
    private val end = LocalTime.of(21, 30)
    private fun local(ms: Long) = Instant.ofEpochMilli(ms).atZone(shanghai)
    fun validTime(text: String) = Regex("(?:[01][0-9]|2[0-3]):[0-5][0-9]").matches(text)
    fun validReconnect(text: String) = validTime(text) && text < "21:30"
    fun clock(ms: Long) = local(ms).toLocalTime().withSecond(0).withNano(0).toString()
    const val DEFAULT_TARGET = "17:00"
    val targets = listOf(DEFAULT_TARGET, "18:00", "19:00")
    fun probeTime(time: String) = if (time in targets) time.take(2) + ":05" else time
    fun firstProbe(ms: Long, time: String) = local(ms).with(LocalTime.parse(probeTime(time))).toInstant().toEpochMilli()
    fun cutoff(ms: Long) = local(ms).with(end).toInstant().toEpochMilli()
    fun interval(failures: Int, fixed: Int) = when {
        fixed == 5 || fixed == 10 -> fixed
        failures <= 6 -> 5
        else -> 10
    }

    fun finishBufferUntil(ms: Long): Long {
        val now = local(ms)
        if (now.dayOfWeek != DayOfWeek.THURSDAY || now.toLocalTime() < start.minusMinutes(2) ||
            now.toLocalTime() >= start) return 0
        return now.with(start).toInstant().toEpochMilli()
    }

    fun delayMs(nowMs: Long, raceInFlight: Boolean = false): Long {
        val now = local(nowMs)
        if (raceInFlight || now.dayOfWeek != DayOfWeek.THURSDAY ||
            now.toLocalTime() < start || now.toLocalTime() >= end) return 0
        return now.with(end).toInstant().toEpochMilli() - nowMs
    }

    fun epochDayAt08Shanghai(nowMs: Long) =
        Instant.ofEpochMilli(nowMs).atZone(shanghai).minusHours(8).toLocalDate().toEpochDay()

    fun daily(item: OverlayConfigStore.QueuedTask): Boolean = with(item) {
        !params.has("ticket_refill") && when (taskId) {
            "free_rewards" -> true
            "daily_loot" -> params.opt("mode") == "race" && params.opt("credit_sink_mode") != true
            "daily_events" -> params.opt("event") == "credits" && params.opt("mode") == "race"
            else -> false
        }
    }

    fun slice(minutes: Int) = when (minutes) { 40, 60, 90 -> minutes; else -> 0 }

    fun rotate(minutes: Int, taskCount: Int, elapsedMs: Long, raceInFlight: Boolean) =
        !raceInFlight && taskCount > 1 && slice(minutes) > 0 && elapsedMs >= minutes * 60_000L

    fun serverMaintenance(result: JSONObject): Boolean {
        val report = result.optJSONObject("report")
        return listOf(result, report).any { node ->
            listOf("status", "result", "stop_reason", "status_code", "cause", "fault", "reason", "terminal").any {
                node?.opt(it) == "server_maintenance"
            }
        }
    }

    // Engine notices may precede the first task report. Never replay a start or a purchase.
    fun safeMaintenanceRetry(taskId: String, result: JSONObject): Boolean {
        if (result.opt("task_id") != taskId || result.opt("ok") != false) return false
        val report = result.optJSONObject("report")
        if (!serverMaintenance(result) && (report?.opt("starts_sent") != 0 ||
                report.opt("race_in_flight") != false || QueueResultProof.settled(report) != 0)) return false
        return listOfNotNull(result, report).all { node ->
            !node.has("ticket_refill") &&
                listOf("starts_sent", "completed_rounds", "rounds_settled", "completed_runs", "conflict_detections")
                    .all { !node.has(it) || node.opt(it) == 0 } &&
                listOf("race_in_flight", "suspected_start", "start_attempted", "start_sent")
                    .all { !node.has(it) || node.opt(it) == false }
        }
    }

    // A network retry ladder has already failed. Never replay an ambiguous or paid start.
    fun connectionFailed(taskId: String, result: JSONObject): Boolean {
        val report = result.optJSONObject("report") ?: return false
        if (result.opt("task_id") != taskId || result.opt("ok") != false ||
            result.opt("status") !in setOf("failed", "error", "safety_stopped", "halted") ||
            report.opt("race_in_flight") != false || report.opt("starts_sent") != 0 ||
            QueueResultProof.settled(report) != 0 || report.has("ticket_refill") ||
            report.has("conflict_detections") && report.opt("conflict_detections") != 0 ||
            listOf("start_sent", "start_attempted", "suspected_start").any { report.has(it) && report.opt(it) != false })
            return false
        val network = setOf("network", "connection_error", "network_error", "connection_failed",
            "reconnect_failed", "network_timeout", "maintenance", "server_maintenance")
        val codes = listOf(result.opt("stop_reason"), report.opt("fault"), report.opt("cause"), report.opt("status_code"))
            .filter { it != null && it !== JSONObject.NULL && it != "" }
        return codes.any { it in network } && codes.all {
            it in network || it in setOf("failed", "error", "safety_stopped", "halted")
        }
    }

    fun creditSink(enabled: Boolean, nowSec: Long, readySec: Long, params: JSONObject): OverlayConfigStore.QueuedTask? {
        if (!enabled || readySec - nowSec < 180) return null
        val options = JSONObject(params.toString()).put("mode", "race").put("rounds", -1)
            .put("budget_minutes", 0).put("auto_navigate", true)
            .put("credit_sink_mode", true).put("preempt_at_epoch", readySec)
        return OverlayConfigStore.QueuedTask("daily_loot", options, "idle_loot", "等油刷战利品金币")
    }
}
