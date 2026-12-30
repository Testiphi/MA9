package com.ma9.host.runtime

import org.json.JSONObject

/** Per-worker state. A new queue must be explicitly started after an uncertain live start. */
internal class QueueRunPolicy(private val window: ConflictWindow = processWindow) {
    /** Only verified concurrent logins consume a retry. Queue changes never reset the ten-minute window. */
    internal class ConflictWindow(private val now: () -> Long = { System.nanoTime() / 1_000_000 }) {
        private var usedAt: Long? = null
        fun blocked() = usedAt?.let { now() - it in 0L until 600_000L } == true
        fun use() { usedAt = now() }
    }

    companion object {
        private val processWindow = ConflictWindow()
        private val skipJoin = Regex("。+\\s*，跳过")
        const val CAPTURE_STALE = "屏幕画面暂停后未及时刷新，请直接点击重新开始继续运行"
        const val HIDDEN = "已暂停，投屏应用不可见。请切回游戏后点继续，或停止后重新授权整个屏幕"
        const val BLACK = "已暂停，录屏一直是黑屏。请检查系统录屏限制，停止后重新授权整个屏幕"

        fun capturePauseHint(state: HostRunState): String? =
            EmergencyStopBus.pauseReason?.takeIf { state == HostRunState.PAUSED &&
                EmergencyStopBus.isPaused() && (it == HIDDEN || it == BLACK) }
        private val technical = Regex(
            """(?i)traceback|exception|stacktrace|error\b|caused by:|unknown source|native method|\.(?:py|java|kt)\b|""" +
                """\bat\s+[\w.$]+[.(]|\b(?:raise|return|throw|import|File)\s+|[\r\n]|\b[a-z]+_[a-z_]+"""
        )
        fun displaySummary(raw: String, fallback: String = UNVERIFIED): String = when {
            raw.contains("capture_stale", true) -> CAPTURE_STALE
            raw == "completed" || raw == "ok" -> "任务已完成"
            raw == "skipped" -> "已跳过此项任务"
            raw == "sent" -> "已发送"
            raw == "dry_run_ok" || raw == "simulated" -> "模拟检查已完成"
            technical.containsMatchIn(raw) || raw.none { it in '一'..'鿿' } -> fallback
            else -> raw.replace(skipJoin, "，跳过")
        }

        const val GESTURES_BLOCKED = "系统无障碍手势被系统拦截（常见于后台被省电清理后），请前往系统无障碍设置将 MA9 关闭再重新开启一次"
        const val MULTIPLE_CHANNELS = "检测到多个渠道服，请先点击选择要运行的游戏版本"
        const val LANDSCAPE = "未识别到横屏游戏，请手动打开所选游戏，等大厅横屏后从悬浮窗重新开始"
        const val ACCESSIBILITY_LOST = "请重新开启「MA9 无障碍触控服务」，并将后台省电策略设为「无限制」"
        private const val UNVERIFIED = "无法确认本次任务是否完成，已停止后续操作。请先核对游戏内的比赛结果和剩余票油，再决定是否重试"

        fun stopHint(code: String, summary: String = "", unverified: Boolean = false,
                     cause: String = "", accessibility: Boolean = false): String {
            if (listOf(code, cause, summary).any { it.contains("capture_stale", true) }) return CAPTURE_STALE
            val reason = if (cause.isNotBlank() && code in setOf("", "failed", "error", "safety_stopped", "fault"))
                cause.lowercase() else code.lowercase()
            return when {
                reason in setOf("multiple_channels", "channel_not_selected", "ambiguous_channel") -> MULTIPLE_CHANNELS
                reason in setOf("not_landscape", "landscape_required", "game_not_ready", "portrait", "geometry_changed") -> LANDSCAPE
                reason == InputChannelSuspendController.REASON_BLOCKED -> GESTURES_BLOCKED
                reason in setOf("accessibility_interrupted", "accessibility_disconnected") -> ACCESSIBILITY_LOST
                reason in setOf("input_channel_disconnected", "input_channel_timeout", "shizuku_required") ->
                    if (accessibility) ACCESSIBILITY_LOST else "触控连接已断开，请回到 MA9 检查所选触控服务，并将电池策略设为无限制后再试"
                reason in setOf("frame_timeout", "no_picture", "projection_unavailable", "capture_unbound") ->
                    "没有收到游戏画面，请重新授权捕获整个屏幕，再切回横屏游戏"
                reason in setOf("unknown_page", "ambiguous_page", "unknown_popup", "screen_unreadable",
                    "button_occluded_by_overlay", "gallery_risk", "risk_blocked", "hazard_page") ->
                    "无法确认当前页面，可能有活动弹窗或悬浮窗遮挡。请查看游戏，手动处理弹窗并回到大厅后重试"
                unverified || summary.isBlank() || "任务返回信息不完整" in summary ||
                    "状态异常" in summary || summary.none { it in '一'..'鿿' } -> UNVERIFIED
                else -> displaySummary(summary)
            }
        }
    }

    private var immediate = false
    var canReplay = true
        private set
    var reconnectUsed = false
        private set
    private var ticketRaceStarted = false
    private var activeLoot = false

    fun configureConflict(params: JSONObject) {
        immediate = false
        if (!params.has("account_conflict_policy")) return
        params.put("max_conflict_reconnects", 1)
        val requested = params.optString("account_conflict_policy") == "immediate"
        if (reconnectUsed || requested && window.blocked()) params.put("account_conflict_policy", "stop")
        else immediate = requested
    }

    fun begin(task: String, mode: String) {
        activeLoot = false
        if (mode != "race") return
        if (task == "daily_loot") activeLoot = true else ticketRaceStarted = true
        canReplay = false
    }

    fun accept(
        task: String, returnedTask: Any?, ok: Any?, status: Any?,
        conflicts: Int, raceInFlight: Any?, settled: Any?,
    ): Boolean {
        if (conflicts > 0) {
            val repeated = reconnectUsed || conflicts > 1
            if (immediate) window.use()
            reconnectUsed = true
            if (repeated) return false
        }
        if (task != returnedTask) return false
        if (ok != true) return false
        val known = when (task) {
            "treasure_hunt" -> status in setOf("ok", "daily_target_completed", "event_inactive",
                "insufficient_random_coins")
            "daily_loot", "daily_events", "season_events", "multiplayer", "gauntlet" ->
                status in setOf("completed", "skipped")
            "webhook_test" -> status in setOf("dry_run_ok", "sent", "simulated")
            "screen_probe", "latency_probe", "free_rewards", "engine_preview", "clear_interrupted" -> status == "completed"
            else -> false
        }
        if (!known) return false
        if (activeLoot) {
            if (raceInFlight != false) return false
            if (settled !is Int) return false
            if (settled < 0) return false
            if ((status == "completed") != (settled > 0)) return false
            canReplay = !ticketRaceStarted
        }
        return true
    }
}

/** Live statistics are idempotent. They never decide whether a closed task may continue. */
internal class LootRunLedger(
    private val requested: Int,
    private val credit: (Int, Int, Int) -> Unit,
) {
    private var session: String? = null
    private var rounds = 0
    private var coins = 0

    fun confirmed(id: String, settled: Int, earned: Int, perHour: Int): Boolean =
        observe(id, settled, earned, perHour)

    fun matchesFinal(report: JSONObject?): Boolean {
        if (report == null || report.opt("engine") != "state_machine" || report.opt("mode") != "race" ||
            report.opt("rounds_requested") != requested || report.opt("race_in_flight") != false ||
            report.opt("suspected_start") == true) return false
        val id = report.opt("session") as? String ?: return false
        val sessions = report.optJSONArray("sessions") ?: return false
        val count = report.opt("rounds_settled") as? Int ?: return false
        if (id.isBlank() || sessions.length() != 1 || sessions.opt(0) != id ||
            session != null && session != id || count < 0 || requested != -1 && count > requested) return false
        if (count > rounds) observe(id, count, report.opt("coins_earned"), report.opt("coins_per_hour"))
        return true
    }

    fun observe(id: Any?, settled: Any?, earned: Any?, perHour: Any?): Boolean {
        if (id !is String || id.isBlank() || session != null && id != session || settled !is Int ||
            settled < 0 || requested != -1 && (requested !in 1..20 || settled > requested)) return false
        if (settled <= rounds) return true
        val delta = settled - rounds
        val amount = (earned as? Int)?.takeIf { it >= coins && it.toLong()-coins <= 20_000L * delta }
        credit(delta, (amount ?: coins) - coins, (perHour as? Int)?.coerceAtLeast(0) ?: 0)
        rounds = settled
        session = id
        if (amount != null) coins = amount
        return true
    }
}
