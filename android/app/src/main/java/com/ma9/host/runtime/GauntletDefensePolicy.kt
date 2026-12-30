package com.ma9.host.runtime

import org.json.JSONObject
import java.time.DayOfWeek
import java.time.Duration
import java.time.Instant
import java.time.LocalTime
import java.time.OffsetDateTime
import java.time.ZoneOffset
import java.time.temporal.TemporalAdjusters
import java.util.Locale
import kotlin.math.abs

/** Defense requires an overlay launch. Timed holds also require a fresh confirmation. */
internal object GauntletDefensePolicy {
    const val PREPARE = "defense_prepare"
    const val HOLD = "defense_hold"
    const val DEFAULT_LEAD = 75
    val validLeads = 5..600
    val leadSeconds = listOf(60, DEFAULT_LEAD, 90)
    val beijing: ZoneOffset = ZoneOffset.ofHours(8)
    private const val CLOCK = """23:(?:3[5-9]|4[0-4]):[0-5][0-9]"""
    private val clockFormat = Regex(CLOCK)
    private val clockOutput = java.time.format.DateTimeFormatter.ofPattern("HH:mm:ss", Locale.ROOT)
    private val timestampFormat = Regex("""[0-9]{4}-[0-9]{2}-[0-9]{2}T$CLOCK(?:\.[0-9]{1,6})?\+08:00""")
    private val holdEnd = LocalTime.of(23, 45)
    private val submittedFields = listOf("attempted_at", "hold_due", "delay_seconds", "receipt")

    fun isDefense(event: Any?): Boolean = event == PREPARE || event == HOLD

    fun clockForLead(seconds: Int): String {
        require(seconds in validLeads)
        return holdEnd.minusSeconds(seconds.toLong()).format(clockOutput)
    }

    enum class Risk(val message: String) {
        LATE("⚠️ 提前量小于 1 分钟（< 60秒）：受网络波动与页面加载影响，可能会来不及进场！"),
        EARLY("⚠️ 提前量大于 2 分钟（> 120秒）：进场时间偏早，较大概率被分进旧组！"),
        RECOMMENDED("✓ 黄金推荐区间（60~120秒）：兼顾加载容错与卡新组成功率"),
    }

    fun risk(lead: Int) = when {
        lead < 60 -> Risk.LATE
        lead > 120 -> Risk.EARLY
        else -> Risk.RECOMMENDED
    }

    private fun validClock(time: String) = clockFormat.matches(time) &&
        Duration.between(LocalTime.parse(time), holdEnd).seconds.toInt() in validLeads

    data class Request(val event: String, val holdClock: String? = null) {
        val hold: Boolean get() = event == HOLD
        val lead: Int? get() = holdClock?.let { Duration.between(LocalTime.parse(it), holdEnd).seconds.toInt() }

        init {
            require(if (hold) holdClock != null && validClock(holdClock)
                else event == PREPARE && holdClock == null)
        }

        /** Produces only the unauthorised request. A copied JSON object cannot carry approval. */
        fun params(): JSONObject = JSONObject().put("event", event).put("mode", "race").put("rounds", 1)
            .also { if (hold) it.put("hold_clock", holdClock) }

        fun workerParams(confirmedDue: OffsetDateTime?): JSONObject = params().also {
            require(hold == (confirmedDue != null))
            if (confirmedDue != null) {
                require(confirmedDue.offset == beijing && confirmedDue.dayOfWeek == DayOfWeek.SUNDAY &&
                    confirmedDue.toLocalTime() == LocalTime.parse(holdClock))
                it.put("hold_confirmed", true)
                it.put("hold_due", "${confirmedDue.toLocalDate()}T${holdClock}+08:00")
            }
        }

        fun due(now: Instant): OffsetDateTime? {
            val clock = holdClock ?: return null
            val sunday = now.atOffset(beijing).toLocalDate().with(TemporalAdjusters.nextOrSame(DayOfWeek.SUNDAY))
            return sunday.atTime(LocalTime.parse(clock)).atOffset(beijing)
        }

        fun issue(now: Instant): String? {
            val local = now.atOffset(beijing)
            val day = local.dayOfWeek
            if (day != DayOfWeek.SATURDAY && day != DayOfWeek.SUNDAY) return "请在北京时间周六或周日启动防守"
            if (hold && !now.isBefore(checkNotNull(due(now)).toInstant())) return "所选进组时间已过，请重新选择"
            if (!hold && day == DayOfWeek.SUNDAY && !local.toLocalTime().isBefore(holdEnd)) return "本周防守时间已过"
            return null
        }
    }

    /** Reject a serialized confirmation even when the caller also happens to be an overlay. */
    fun request(
        items: List<OverlayConfigStore.QueuedTask>,
        fromOverlay: Boolean,
        now: Instant = Instant.now(),
    ): Request? {
        if (items.none { item ->
                val p = item.params
                (p.opt("event") as? String)?.startsWith("defense_") == true ||
                    p.has("hold_clock") || p.has("hold_confirmed") || p.has("hold_due")
            }) return null
        require(fromOverlay && items.size == 1 && items[0].taskId == "gauntlet")
        val request = checkNotNull(parse(items[0].params, worker = false))
        require(request.issue(now) == null)
        return request
    }

    private fun parse(params: JSONObject, worker: Boolean): Request? {
        if (params.opt("mode") != "race" || params.opt("rounds") != 1) return null
        return when (params.opt("event")) {
            PREPARE -> if (params.length() == 3) Request(PREPARE) else null
            HOLD -> {
                val time = params.opt("hold_clock") as? String ?: return null
                if (!validClock(time) || params.length() != (if (worker) 6 else 4)) return null
                if (worker) {
                    val due = timestamp(params, "hold_due") ?: return null
                    if (params.opt("hold_confirmed") != true || due.dayOfWeek != DayOfWeek.SUNDAY ||
                        params.opt("hold_due") != "${due.toLocalDate()}T${time}+08:00") return null
                }
                Request(HOLD, time)
            }
            else -> null
        }
    }

    /** The grant lives only on the synchronous confirmation callback's stack. */
    class ConfirmationGate {
        private var pending: Request? = null

        fun confirm(request: Request, dispatch: () -> Unit) {
            check(request.hold && pending == null)
            pending = request
            try {
                dispatch()
            } finally {
                cancel()
            }
        }

        fun consume(request: Request): Boolean {
            val grant = pending
            cancel()
            return request.hold && request == grant
        }

        fun cancel() {
            pending = null
        }
    }

    fun resultMatches(
        params: JSONObject,
        report: JSONObject?,
        status: String,
        checkedAt: Instant = Instant.now(),
    ): Boolean {
        val request = parse(params, worker = true) ?: return false
        if (report == null || (report.opt("session") as? String).isNullOrBlank() ||
            report.opt("event") != request.event || report.opt("mode") != "race" ||
            (report.has("rounds") && report.opt("rounds") != 1) || report.has("ticket_refill") ||
            report.opt("pending_challenge") != false || report.opt("completed_challenges") != 0 ||
            report.opt("refreshes") != 0 || report.optJSONArray("ticket_debits")?.length() != 0 ||
            !freeQualification(report)) return false
        if (request.hold) {
            if (report.opt("hold_clock") != request.holdClock ||
                report.has("hold_confirmed") && report.opt("hold_confirmed") != true) return false
        } else if (report.has("hold_clock") || report.has("hold_confirmed")) return false

        val prepared = report.opt("prepared_defense") as? Boolean ?: return false
        val reused = report.opt("reused_defense") as? Boolean ?: return false
        val times = report.optJSONArray("qualification_times_ms") ?: return false
        val races = report.optJSONArray("races") ?: return false
        val noAttempt = report.opt("attempted") == false && report.opt("submitted") == false &&
            submittedFields.none { report.has(it) }
        val ended = request.hold && status == "skipped" && report.opt("reason") == "qualification_season_ended"
        if (status == "skipped" && !ended) {
            return noAttempt && !prepared && !reused && times.length() == 0 && races.length() == 0 &&
                report.opt("hold_screen") == false && report.opt("phase") == "stop_already_ranked" &&
                report.opt("reason") == "already_ranked" &&
                report.opt("screen") in setOf("home_duel_card", "ranked_lobby")
        }
        if ((!ended && status != "completed") || prepared == reused || times.length() != 5 ||
            (0 until 5).any { (times.opt(it) as? Int ?: 0) !in 5_000..180_000 } ||
            races.length() != (if (prepared) 5 else 0)) return false
        for (i in 0 until races.length()) {
            val race = races.optJSONObject(i) ?: return false
            if (race.opt("race_slot") != i + 1 || race.opt("challenge") != 1 || race.opt("verified") != true) {
                return false
            }
        }
        if (!request.hold) {
            return noAttempt && report.opt("phase") == "stop_hold_qualified" &&
                report.opt("screen") == "qualification_results" && report.opt("hold_screen") == true &&
                report.opt("reason") == "qualification_held"
        }
        if (ended) {
            return report.opt("attempted") == true && report.opt("submitted") == false &&
                report.opt("hold_screen") == false && report.opt("phase") == "stop_season_ended" &&
                report.opt("screen") == "season_ended" && !report.has("receipt") &&
                report.opt("hold_due") == params.opt("hold_due") && validWindow(request, report, checkedAt)
        }
        return report.opt("attempted") == true && report.opt("submitted") == true &&
            report.opt("hold_screen") == false && report.opt("phase") == "stop_daily_done" &&
            report.opt("reason") == "ranked_lobby_observed" && report.opt("screen") == "ranked_lobby" &&
            report.opt("receipt") == "ranked_lobby" && report.opt("hold_due") == params.opt("hold_due") &&
            validWindow(request, report, checkedAt)
    }

    private fun freeQualification(report: JSONObject): Boolean {
        if (report.has("ticket_debit")) return false
        for (field in listOf("race_in_flight", "suspected_start", "pending_start")) {
            if (report.has(field) && report.opt(field) != false) return false
        }
        for (field in listOf("blue_spent", "blue_tokens_spent", "coins_spent", "tickets_used", "coin_refreshes_used")) {
            if (report.has(field) && report.opt(field) != 0) return false
        }
        return true
    }

    private fun validWindow(request: Request, report: JSONObject, checkedAt: Instant): Boolean {
        val due = timestamp(report, "hold_due") ?: return false
        val calibrated = report.optString("time_source") == "event_countdown"
        val attempt = if (calibrated) {
            runCatching { OffsetDateTime.parse(report.getString("attempted_at")) }.getOrNull()
                ?.takeIf { it.offset == beijing } ?: return false
        } else timestamp(report, "attempted_at") ?: return false
        val delay = (report.opt("delay_seconds") as? Number)?.toDouble() ?: return false
        val today = checkedAt.atOffset(beijing).toLocalDate()
        if (due.dayOfWeek != DayOfWeek.SUNDAY || due.toLocalTime() != LocalTime.parse(request.holdClock) ||
            attempt.toLocalDate() != due.toLocalDate() ||
            attempt.toInstant().isAfter(checkedAt) || today.isAfter(due.toLocalDate().plusDays(1)) ||
            !delay.isFinite() || delay < 0.0) return false
        if (calibrated) {
            val lead = request.lead ?: return false
            val left = (report.opt("remaining_seconds") as? Number)?.toDouble() ?: return false
            val skew = Duration.between(due, attempt).toMillis() / 1000.0 - delay
            return report.opt("advance_seconds") == lead && left.isFinite() && left > 0.0 &&
                left <= lead && abs(lead - left - delay) < .000001 && abs(skew) <= 301.0
        }
        if (!attempt.toLocalTime().isBefore(holdEnd) || delay > 5.0) return false
        val elapsed = Duration.between(due, attempt).toNanos()
        return elapsed in 0L..5_000_000_000L && abs(delay - elapsed / 1e9) < 0.0000005
    }

    private fun timestamp(report: JSONObject, field: String): OffsetDateTime? {
        val raw = report.opt(field) as? String ?: return null
        if (!timestampFormat.matches(raw)) return null
        return runCatching { OffsetDateTime.parse(raw) }.getOrNull()?.takeIf { it.offset == beijing }
    }
}
