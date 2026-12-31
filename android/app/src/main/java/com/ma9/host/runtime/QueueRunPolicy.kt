package com.ma9.host.runtime

import org.json.JSONObject

/** Failure fields of the Python AndroidTaskResult. The report is checked separately. */
internal data class AndroidTaskResult(val status: String, val stopReason: String?)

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

        private val isolationRisks = listOf(
            "spending", "wallet", "currency", "purse", "purchase", "gallery_risk", "risk_blocked",
            "hazard_page", "start_unknown", "suspected_start", "stop_safety_blocked", "refill_",
            "account_conflict", "session:", "account_in_use", "input_channel_", "accessibility_",
            "shizuku_required", "gestures_blocked", "frame_timeout", "no_picture", "projection_unavailable",
            "capture_unbound", "capture_stale", "not_landscape", "landscape_required", "game_not_ready",
            "portrait", "geometry_changed", "multiple_channels", "channel_not_selected", "ambiguous_channel",
            "user_stopped", "cancelled",
        )
        private val failureEnvelopes = setOf("failed", "error", "fault", "safety_stopped", "partial", "halted")
        private val navigationFaults = setOf("transient", "lost", "stuck")
        private val localFailures = setOf(
            "navigation", "navigation_failed", "navigation_blocked", "navigation_timeout", "mp_navigation_blocked",
            "menu_navigation_failed", "menu_failed", "menu_timeout", "main_menu_not_reached", "unknown_page",
            "ambiguous_page", "page_not_found", "event_not_found", "gallery_search_unconfirmed",
            "lobby_unreadable", "league_unverified", "league_or_goal_unreadable", "rating_unreadable",
            "selection_failed", "selection_failed:no_playable_car_found", "selection_recognition_uncertain",
            "car_selection_failed", "car_not_ready", "chosen_car_not_identified", "garage_not_stationary",
            "no_eligible_car", "no_playable_car", "no_playable_car_found", "no_available_car",
        )

        private const val TICKETS_EMPTY = "tickets_exhausted"

        private fun reconciledTickets(report: JSONObject, count: Int): Boolean {
            if (!report.has("ticket_reconciliations")) return count == 0
            val rows = report.optJSONArray("ticket_reconciliations") ?: return false
            return rows.length() == count && (0 until count).all { i ->
                val row = rows.optJSONObject(i) ?: return false
                QueueResultProof.noPendingSpend(row) && (!row.has("ok") || row.opt("ok") == true)
            }
        }

        // Some engines wrap a clean empty ticket pool in a failure envelope. Normalize only
        // this exact daily race outcome. It must still pass the ordinary receipt and session checks.
        fun resolveTicketExhaustion(
            task: String, params: JSONObject, result: JSONObject, sawRace: Boolean,
        ): JSONObject {
            if (task != "daily_events" || params.opt("mode") != "race" ||
                OverlayConfigStore.dailyCard(params.optString("event")) == null ||
                params.has("ticket_refill") || params.has("refill") || result.opt("status") == "stopped") return result
            val report = result.optJSONObject("report") ?: return result
            val facts = report.optJSONObject("facts")
            val codes = listOf(result, report).flatMap { listOf(it.opt("status_code"), it.opt("stop_reason")) }
            val reasons = listOf(report.opt("reason"), report.opt("skip_reason"), facts?.opt("reason"))
            if (TICKETS_EMPTY !in codes && TICKETS_EMPTY !in reasons) return result

            val count = QueueResultProof.settled(report)
            val status = if (count == 0) "skipped" else "completed"
            val envelope = result.opt("status")
            val normal = result.opt("ok") == true && envelope == status
            val legacy = result.opt("ok") == false && envelope in failureEnvelopes && TICKETS_EMPTY in codes
            // The generic empty-pool bridge can emit the same code as an empty vehicle pool.
            val allowed = setOf("", TICKETS_EMPTY, status, "selection_failed:no_playable_car_found")
            val terminals = setOf("empty", TICKETS_EMPTY, "round_limit", "finished", "halted", status)
            val clean = (normal || legacy) && result.opt("task_id") == task &&
                QueueResultProof.violation(task, params, result) == null &&
                (report.isNull("terminal") || report.opt("terminal") in terminals) &&
                (codes + reasons).all { it == null || it === JSONObject.NULL || it in allowed } &&
                listOfNotNull(result, report, facts).all { node ->
                    QueueResultProof.noPendingSpend(node) &&
                        (!node.has("conflict_detections") || node.opt("conflict_detections") == 0) &&
                        listOf("cause", "fault").all { node.isNull(it) || node.opt(it) in setOf("", TICKETS_EMPTY) }
                } &&
                count != null && count >= 0 && report.opt("starts_sent") == count &&
                (count != 0 || !sawRace && listOf("start_sent", "start_attempted").none {
                    report.has(it) && report.opt(it) != false
                }) &&
                (count != 0 || !report.has("tickets_used") || report.opt("tickets_used") == 0) &&
                reconciledTickets(report, count)
            // Preserve numeric types (including invalid fractional prices) and the original evidence.
            fun copy(source: JSONObject) = JSONObject(source, source.keys().asSequence().toList().toTypedArray())
            val resolved = copy(result)
            if (!clean || !QueueResultProof.matches(task, params, report, status)) {
                return resolved.put("ok", false).put("stop_reason", "ticket_receipt_conflict")
            }
            // Keep any booked rows for statistics, but never send another split batch or fuel retry.
            val receipt = copy(report).put("terminal", TICKETS_EMPTY).put("fuel_exhausted", false)
            return resolved.put("report", receipt).put("ok", true).put("status", status).put("stop_reason", TICKETS_EMPTY)
                .put("summary", if (count == 0) "活动票已用尽，跳过本项" else "已结算 $count 局，活动票已用尽")
        }

        fun canIsolateTaskFailure(
            result: AndroidTaskResult, report: JSONObject?, remainingTasks: Int,
            isRotation: Boolean, isDefense: Boolean, isRecovering: Boolean,
        ): Boolean {
            if (remainingTasks <= 0 || isRotation || isDefense || isRecovering || EmergencyStopBus.isStopping()) return false
            if (report == null || report.opt("race_in_flight") != false ||
                !QueueResultProof.safeWithoutSpend(report)) return false
            if (listOf("suspected_start", "start_attempted", "start_sent").any {
                    report.has(it) && report.opt(it) != false
                }) return false
            // Even settled starts must go through normal result accounting, never a zero-start skip.
            if (report.has("starts_sent") && report.opt("starts_sent") != 0) return false
            if ((report.has("rounds_settled") || report.has("completed_runs")) && QueueResultProof.settled(report) != 0)
                return false
            if (report.has("conflict_detections") && report.opt("conflict_detections") != 0) return false
            if (report.has("ticket_refill")) {
                val refill = report.optJSONObject("ticket_refill") ?: return false
                if (refill.opt("pending") != false || refill.has("paid_used") && refill.opt("paid_used") != 0 ||
                    refill.has("blue_spent") && refill.opt("blue_spent") != 0) return false
            }

            // Campaign reports e.g. "transient: lobby_unreadable". Unknown or conflicting codes stop the queue.
            val codes = listOf(result.status, result.stopReason, report.opt("cause"),
                report.opt("status_code"), report.opt("fault"))
            var local = false
            for (raw in codes) {
                if (raw == null || raw === JSONObject.NULL) continue
                val code = (raw as? String)?.trim()?.lowercase() ?: return false
                if (code.isEmpty() || code in failureEnvelopes || code in navigationFaults) continue
                if (isolationRisks.any { it in code }) return false
                val reason = if (code.substringBefore(':') in navigationFaults) code.substringAfter(':').trim() else code
                if (reason !in localFailures) return false
                local = true
            }
            return result.status.isNotBlank() && local
        }

        fun quietAt(time: java.time.LocalTime) =
            time >= java.time.LocalTime.of(23, 58) || time < java.time.LocalTime.of(0, 5)

        fun canReuseRequests(grants: List<TicketRefillPolicy.Request>, defense: GauntletDefensePolicy.Request?) =
            defense?.hold != true && grants.none { it.paid }

        fun enginePolicy(value: String) = when {
            value in OverlayConfigStore.VALID_CONFLICT_POLICIES -> value
            OverlayConfigStore.validConflict(value) -> "30m"
            else -> "stop"
        }
        private val skipJoin = Regex("。+\\s*，跳过")
        const val CAPTURE_STALE = "屏幕画面暂停后未及时刷新，请直接点击重新开始继续运行"
        const val HIDDEN = "已暂停，投屏应用不可见。请切回游戏后点继续，或停止后重新授权整个屏幕"
        const val BLACK = "已暂停，录屏一直是黑屏。请检查系统录屏限制，停止后重新授权整个屏幕"

        fun capturePauseHint(state: HostRunState): String? =
            EmergencyStopBus.pauseReason?.takeIf { state == HostRunState.PAUSED &&
                EmergencyStopBus.isPaused() && (it == HIDDEN || it == BLACK) }
        private val technical = Regex(
            """(?i)traceback|exception|stacktrace|\b[a-z]*error\b|caused by:|unknown source|native method|""" +
                """\.(?:py|java|kt):\d+|\bat\s+[\w.$]+[.(]|\b(?:raise|throw|File)\s+"""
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

    // Android serializes live tasks. Bind only the timed policy for the lifetime of this call,
    // keeping the engine's two-frame checks, restart count, day window and terminal halt intact.
    fun <T> withConflictWait(params: JSONObject, run: () -> T): T {
        val requested = params.optString("account_conflict_policy")
        if (requested in OverlayConfigStore.VALID_CONFLICT_POLICIES || enginePolicy(requested) != "30m") return run()
        val minutes = requested.dropLast(1).toInt()
        val py = com.chaquo.python.Python.getInstance()
        val recovery = py.getModule("ma9_agent.engine.recovery")
        val account = py.getModule("ma9_agent.account_conflict")
        val policies = checkNotNull(recovery.get("CONFLICTS"))
        val waits = checkNotNull(account.get("_POLICY_WAIT_MINUTES"))
        val labels = checkNotNull(account.get("_POLICY_LABELS_ZH"))
        val key = "30m"
        val previous = policies.callAttr("__getitem__", key)
        val oldWait = waits.callAttr("__getitem__", key)
        val oldLabel = labels.callAttr("__getitem__", key)
        val builtins = py.getBuiltins()
        val rows = builtins.callAttr("list", previous)
        val park = rows.callAttr("__getitem__", 0)
        val delay = builtins.callAttr("tuple", longArrayOf(minutes * 60L))
        rows.callAttr("__setitem__", 0, recovery.callAttr("Rung", park.get("step"),
            park.get("limit"), park.get("window"), delay))
        try {
            policies.callAttr("__setitem__", key, builtins.callAttr("tuple", rows))
            waits.callAttr("__setitem__", key, minutes)
            labels.callAttr("__setitem__", key, "${minutes}分钟")
            params.put("account_conflict_policy", key)
            return run()
        } finally {
            params.put("account_conflict_policy", requested)
            labels.callAttr("__setitem__", key, oldLabel)
            waits.callAttr("__setitem__", key, oldWait)
            policies.callAttr("__setitem__", key, previous)
        }
    }

    private var immediate = false
    var canReplay = true
        private set
    var reconnectUsed = false
        private set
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
        activeLoot = task == "daily_loot" && mode == "race"
        if (mode == "race") canReplay = false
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
        if (ok != true || raceInFlight == true) return false
        val known = when (task) {
            "treasure_hunt" -> status in setOf("ok", "daily_target_completed", "event_inactive",
                "insufficient_random_coins")
            "daily_loot", "daily_events", "season_events", "multiplayer", "gauntlet" ->
                status in setOf("completed", "skipped")
            "webhook_test" -> status in setOf("dry_run_ok", "sent", "simulated")
            "screen_probe", "latency_probe", "free_rewards", "engine_preview", "clear_interrupted", "route_test", "garage_scan" -> status == "completed"
            else -> false
        }
        if (!known) return false
        if (activeLoot) {
            if (raceInFlight != false) return false
            if (settled !is Int) return false
            if (settled < 0) return false
            if ((status == "completed") != (settled > 0)) return false
        }
        // The service passes ok only after the task-specific settlement proof succeeds.
        canReplay = true
        return true
    }
}

/** Only advance after the service has accepted the previous session's complete receipt. */
internal class RaceBatches(
    private var item: OverlayConfigStore.QueuedTask, rest: Int, priorDeadline: Long? = null,
    singleRound: Boolean = false,
    private val now: () -> Long = { System.nanoTime() / 1_000_000L },
) {
    private val p get() = item.params
    private val task = item.taskId
    private val ranked = task == "gauntlet" && p.opt("event") == "ranked"
    private val timed = p.optInt("budget_minutes", 0)
    val deadline = priorDeadline ?: if (timed > 0) now() + timed * 60_000L else Long.MAX_VALUE
    private val live = p.opt("mode") == "race" && (ranked || task in
        setOf("daily_loot", "daily_events", "season_events", "multiplayer"))
    private val chunk = when {
        !live -> Int.MAX_VALUE
        singleRound || timed > 0 || rest > 0 -> 1
        ranked -> 5
        else -> Int.MAX_VALUE
    }
    private val requested = p.optInt("custom_rounds", p.optInt("rounds", if (ranked) p.optInt("run_limit", 1) else 1))
    val split get() = live && (target > chunk || target == -1 && chunk == 1)
    private var target = requested
    private var left = requested
    private var passPaidUsed = 0L
    private var fuelReport: JSONObject? = null
    private val sessions = mutableSetOf<String>()
    var completed = 0
        private set
    fun expired() = now() >= deadline
    init {
        if (live) {
            require(OverlayConfigStore.validRounds(requested) && (!ranked || requested > 0))
            require(OverlayConfigStore.validHuntRank(task, p))
            if (p.has("custom_rounds")) require(p.opt("rounds") == -1 && p.opt("custom_rounds") is Int &&
                requested in 1..OverlayConfigStore.MAX_CUSTOM_ROUNDS && task in setOf("daily_events", "season_events", "multiplayer"))
        }
    }
    // Called only at a dispatch boundary. Keep receipt history, deadlines and spend intact.
    fun reconfigure(source: OverlayConfigStore.QueuedTask, priorSettled: Int): Boolean {
        if (!live || ranked || source.taskInstanceId != item.taskInstanceId) return true
        val goal = source.params.optInt("custom_rounds", source.params.optInt("rounds", 1))
        require(OverlayConfigStore.validRounds(goal))
        item = source.snapshot()
        target = if (goal == -1) -1 else (goal - priorSettled).coerceAtLeast(0)
        left = if (goal == -1) -1 else (target - completed).coerceAtLeast(0)
        return left != 0
    }

    fun next(): OverlayConfigStore.QueuedTask {
        if (!split && (!ranked || p.has("rounds")) &&
            target == p.optInt("custom_rounds", p.optInt("rounds", 1))) return item.snapshot()
        val n = if (left == -1) 1 else minOf(left, chunk)
        return item.snapshot().also {
            it.params.remove("custom_rounds")
            it.params.put("rounds", n)
            if (ranked) it.params.put("run_limit", n.toString())
            TicketRefillPolicy.applyRemaining(it.params, passPaidUsed)
        }
    }

    fun more(report: JSONObject?, update: () -> Unit = {}): Boolean {
        if (!live || report == null) return false
        val count = if (ranked) report.opt("completed_challenges") as? Int else QueueResultProof.settled(report)
        val expected = if (left == -1) chunk else minOf(left, chunk)
        require(count != null && count in 0..expected)
        val session = report.getString("session")
        check(session.isNotBlank() && sessions.add(session)) { "重复结算，已停止后续比赛" }
        completed += count
        if (left > 0) left -= count
        if (p.has("ticket_refill")) passPaidUsed += report.getJSONObject("ticket_refill").getInt("paid_used")
        fuelReport = report.takeIf { it.opt("fuel_exhausted") == true }
        update()
        if (fuelReport != null || !split || count != expected || left == 0 || expired()) return false
        if (ranked) return report.opt("phase") == "stop_daily_done"
        return report.opt("starts_sent") == count && report.opt("race_in_flight") == false &&
            (task == "season_events" || report.opt("terminal") == "round_limit")
    }

    data class Retry(val item: OverlayConfigStore.QueuedTask, val nextFuelReadyAtMs: Long,
                     val emptyStreak: Int, val deadline: Long, val settled: Int = 0)

    fun retry(previousEmpty: Int, nowMs: Long): Retry? {
        val report = fuelReport ?: return null
        if (left == 0 || expired()) return null
        val streak = if (completed == 0) previousEmpty + 1 else 0
        val seconds = when (val value = report.opt("next_fuel_ready_at")) {
            is Int -> value.toLong()
            is Long -> value
            else -> 0L
        }
        val eta = seconds.coerceIn(0L, Long.MAX_VALUE / 1000L) * 1000L
        val backoff = minOf(300_000L shl (streak - 1).coerceIn(0, 3), 1_800_000L)
        val ready = if (eta <= nowMs + 60_000L) nowMs + backoff else minOf(eta, nowMs + 7_200_000L)
        return remaining(ready, streak)
    }

    // A verified yield carries the original deadline and only the unused refill allowance.
    fun remaining(ready: Long = 0L, streak: Int = 0): Retry {
        check(left != 0)
        val next = item.snapshot()
        with(next.params) {
            remove("custom_rounds")
            when {
                ranked -> put("rounds", left).put("run_limit", left.toString())
                task == "daily_loot" || left in setOf(-1, 1, 5) -> put("rounds", left)
                else -> put("rounds", -1).put("custom_rounds", left)
            }
            TicketRefillPolicy.applyRemaining(this, passPaidUsed)
        }
        return Retry(next, ready, streak, deadline, completed)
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
        if (!OverlayConfigStore.validRounds(requested) || report == null || QueueResultProof.pendingLedger(report) ||
            report.opt("engine") != "state_machine" || report.opt("mode") != "race" ||
            report.opt("rounds_requested") != requested || report.opt("race_in_flight") != false ||
            report.opt("suspected_start") == true) return false
        val id = report.opt("session") as? String ?: return false
        val sessions = report.optJSONArray("sessions") ?: return false
        val count = QueueResultProof.settled(report) ?: return false
        if (id.isBlank() || sessions.length() != 1 || sessions.opt(0) != id ||
            session != null && session != id || count < 0 || requested != -1 && count > requested) return false
        if (count > rounds) observe(id, count, report.opt("coins_earned"), report.opt("coins_per_hour"))
        return true
    }

    fun observe(id: Any?, settled: Any?, earned: Any?, perHour: Any?): Boolean {
        if (id !is String || id.isBlank() || session != null && id != session || settled !is Int ||
            settled < 0 || requested != -1 && (requested !in 1..OverlayConfigStore.MAX_CUSTOM_ROUNDS || settled > requested)) return false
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
