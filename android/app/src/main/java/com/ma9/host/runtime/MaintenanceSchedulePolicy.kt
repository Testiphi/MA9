package com.ma9.host.runtime

import java.time.DayOfWeek
import java.time.Instant
import java.time.LocalTime
import java.time.ZoneId
import org.json.JSONObject

internal object MaintenanceSchedulePolicy {
    private val shanghai = ZoneId.of("Asia/Shanghai")
    private val start = LocalTime.of(15, 25)
    private val end = LocalTime.of(18, 5)
    const val SLEEP = "维护避让休眠中 · 北京时间 18:05 自动启动恢复"

    fun delayMs(nowMs: Long, enabled: Boolean = true, raceInFlight: Boolean = false): Long {
        if (!enabled || raceInFlight) return 0
        val now = Instant.ofEpochMilli(nowMs).atZone(shanghai)
        if (now.dayOfWeek != DayOfWeek.THURSDAY || now.toLocalTime() < start || now.toLocalTime() >= end) return 0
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
