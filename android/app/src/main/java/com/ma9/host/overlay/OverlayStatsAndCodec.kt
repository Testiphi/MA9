package com.ma9.host.overlay

import android.content.Context
import android.content.SharedPreferences
import com.ma9.host.Ma9Application
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.AccountMemoBridge
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/**
 * Daily statistics & live navigation state tracker for the MA9 floating console.
 * Combines persisted today counters (with optional 00:00 auto-reset), live log parsing,
 * and read-only snapshots from MA9's local debug json files.
 */
internal class OverlayStatsTracker(
    private val context: Context,
    private val overlayPrefs: OverlayPrefs,
) {
    enum class TaskStatusKind { IDLE, RUNNING, DONE, ALERT }

    data class TaskBadgeState(
        val kind: TaskStatusKind,
        val label: String,
    )

    data class DailyStatsSnapshot(
        val dateKey: String,
        val shopPacks: Int,
        val dailyGoals: Int,
        val treasureTosses: Int,
        val duelRaces: Int,
        val mpRaces: Int,
        val mpCoins: Long,
        val mpLastRatingDelta: Int?,
        val seasonRaces: Int,
        val dailyRaces: Int,
        val dailyCoins: Long,
        val dailyTickets: Int,
        val seasonCoins: Long,
        val seasonTickets: Int,
        val lootRaces: Int,
        val lootCoins: Int,
        val lootCoinsPerHour: Int,
        val runsCompleted: Int,
        val safetyStops: Int,
        val lastNodeLabel: String,
        val lastViewportLabel: String,
        val lastLatencySummary: String,
    )

    companion object {
        private const val KEY_DATE = "overlay_stats_date"
        private const val KEY_SHOP_PACKS = "overlay_stats_shop_packs"
        private const val KEY_DAILY_GOALS = "overlay_stats_daily_goals"
        private const val KEY_TREASURE_TOSSES = "overlay_stats_treasure_tosses"
        private const val KEY_DUEL_RACES = "overlay_stats_duel_races"
        private const val KEY_MP_RACES = "overlay_stats_mp_races"
        private const val KEY_MP_COINS = "overlay_stats_mp_coins"
        private const val KEY_MP_DELTA = "overlay_stats_mp_last_delta"
        private const val KEY_SEASON_RACES = "overlay_stats_season_races"
        private const val KEY_DAILY_RACES = "overlay_stats_daily_races"
        private const val KEY_DAILY_COINS = "overlay_stats_daily_coins"
        private const val KEY_DAILY_TICKETS = "overlay_stats_daily_tickets"
        private const val KEY_SEASON_COINS = "overlay_stats_season_coins"
        private const val KEY_SEASON_TICKETS = "overlay_stats_season_tickets"
        private const val KEY_LOOT_RACES = "overlay_stats_loot_races"
        private const val KEY_LOOT_COINS = "overlay_stats_loot_coins"
        private const val KEY_LOOT_CPH = "overlay_stats_loot_cph"
        private const val KEY_RUNS_OK = "overlay_stats_runs_ok"
        private const val KEY_SAFETY_STOPS = "overlay_stats_safety_stops"
        private const val KEY_LAST_NODE = "overlay_stats_last_node"
        private const val KEY_LAST_VIEWPORT = "overlay_stats_last_viewport"
        private const val KEY_LAST_LATENCY = "overlay_stats_last_latency"
        private const val KEY_DONE_TASKS_CSV = "overlay_stats_done_tasks_csv"
        private const val KEY_SETTLED_RECEIPTS = "overlay_stats_settled_receipts"

        private val REGEX_SHOP = Regex("""商店\s*(\d+)""")
        private val REGEX_GOAL = Regex("""目标\s*(\d+)""")
        private val REGEX_TOSS = Regex("""投币\s*(\d+)\s*次""")
        private val REGEX_VIEWPORT = Regex("""(\d{3,4}[×x]\d{3,4})""")
    }

    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences(Ma9Application.PREFS_NAME, Context.MODE_PRIVATE)

    private val doneToday = mutableSetOf<String>()
    private val alertedTasks = mutableSetOf<String>()
    private var activeTaskId: String? = null
    private var activeStartMs: Long = 0L

    private val schedule = OverlayConfigStore(prefs)
    init {
        loadDoneSet()
        ensureDateCurrent()
    }

    // Align daily counter rollover with Beijing time (UTC+8), matching Python daily_loot.game_date().
    private fun todayKey(): String = SimpleDateFormat("yyyy-MM-dd", Locale.US).apply {
        timeZone = TimeZone.getTimeZone("GMT+8")
    }.format(Date())

    private fun alreadyRecordedReceipt(receiptKey: String): Boolean {
        val seen = prefs.getStringSet(KEY_SETTLED_RECEIPTS, emptySet()) ?: emptySet()
        return receiptKey in seen
    }

    private fun recordReceiptKey(edit: SharedPreferences.Editor, receiptKey: String) {
        val next = (prefs.getStringSet(KEY_SETTLED_RECEIPTS, emptySet()) ?: emptySet()).toMutableSet()
        next.add(receiptKey)
        edit.putStringSet(KEY_SETTLED_RECEIPTS, next)
    }

    fun ensureDateCurrent(): Boolean {
        val day = com.ma9.host.runtime.MaintenanceSchedulePolicy.epochDayAt08Shanghai(System.currentTimeMillis())
        val key = "overlay_daily_reward_epoch_day"
        if (day > prefs.getLong(key, Long.MIN_VALUE)) {
            val edit = prefs.edit().putLong(key, day)
            if (schedule.dailyResetRerunEnabled && prefs.contains(key)) {
                doneToday.removeAll(setOf("free_rewards", "daily_loot", "daily_credits"))
                edit.putString(KEY_DONE_TASKS_CSV, doneToday.joinToString(","))
            }
            edit.apply()
        }
        val today = todayKey()
        val stored = prefs.getString(KEY_DATE, null)
        if (stored == null) {
            prefs.edit().putString(KEY_DATE, today).apply()
            return false
        }
        if (stored != today && overlayPrefs.autoResetDailyStats) {
            resetToday()
            return true
        }
        return false
    }

    fun resetToday() {
        val today = todayKey()
        doneToday.clear()
        alertedTasks.clear()
        prefs.edit()
            .putString(KEY_DATE, today)
            .putInt(KEY_SHOP_PACKS, 0)
            .putInt(KEY_DAILY_GOALS, 0)
            .putInt(KEY_TREASURE_TOSSES, 0)
            .putInt(KEY_DUEL_RACES, 0)
            .putInt(KEY_MP_RACES, 0)
            .putLong(KEY_MP_COINS, 0L)
            .putString(KEY_MP_DELTA, "")
            .putInt(KEY_SEASON_RACES, 0)
            .putInt(KEY_DAILY_RACES, 0)
            .putLong(KEY_DAILY_COINS, 0L)
            .putInt(KEY_DAILY_TICKETS, 0)
            .putLong(KEY_SEASON_COINS, 0L)
            .putInt(KEY_SEASON_TICKETS, 0)
            .putInt(KEY_LOOT_RACES, 0)
            .putInt(KEY_LOOT_COINS, 0)
            .putInt(KEY_LOOT_CPH, 0)
            .putInt(KEY_RUNS_OK, 0)
            .putInt(KEY_SAFETY_STOPS, 0)
            .putString(KEY_DONE_TASKS_CSV, "")
            .putStringSet(KEY_SETTLED_RECEIPTS, emptySet())
            .apply()
    }

    fun onActiveTaskChanged(taskLabel: String?, isRunning: Boolean) {
        ensureDateCurrent()
        val mapped = inferTaskIdFromLabel(taskLabel)
        if (isRunning) {
            if (mapped != null && mapped != activeTaskId) {
                activeTaskId = mapped
                activeStartMs = System.currentTimeMillis()
                alertedTasks.remove(mapped)
            }
        } else {
            activeTaskId = null
            activeStartMs = 0L
        }
    }

    // Only the accepted structured result counts. Console messages can be duplicated or shortened.
    fun recordTicketResult(taskId: String, session: String, coins: Int?, used: Int, cardId: String) {
        val (raceKey, coinKey, ticketKey) = when (taskId) {
            "daily_events" -> Triple(KEY_DAILY_RACES, KEY_DAILY_COINS, KEY_DAILY_TICKETS)
            "season_events" -> Triple(KEY_SEASON_RACES, KEY_SEASON_COINS, KEY_SEASON_TICKETS)
            else -> return
        }
        if (session.isBlank() || (coins != null && coins < 0) || used !in 0..2) return
        val lastKey = "${raceKey}_last_session"
        val receiptKey = "$taskId:$session"
        if (prefs.getString(lastKey, null) == session || alreadyRecordedReceipt(receiptKey)) return
        ensureDateCurrent()
        val edit = prefs.edit()
            .putString(lastKey, session)
            .putInt(raceKey, prefs.getInt(raceKey, 0) + 1)
            .apply { if (coins != null) putLong(coinKey, prefs.getLong(coinKey, 0L) + coins) }
            .putInt(ticketKey, prefs.getInt(ticketKey, 0) + used)
            .putInt(KEY_RUNS_OK, prefs.getInt(KEY_RUNS_OK, 0) + 1)
            .putString(KEY_LAST_NODE, "结算·返回赛事详情")
        recordReceiptKey(edit, receiptKey)
        markTaskDone(cardId, edit)
        edit.apply()
    }

    fun recordCompetitiveResult(task: String, session: String, coins: Int, delta: Int?) {
        val key = when (task) {
            "multiplayer" -> KEY_MP_RACES
            "gauntlet" -> KEY_DUEL_RACES
            else -> return
        }
        val lastKey = key + "_last_session"
        val receiptKey = "$task:$session"
        if (session.isBlank() || coins < 0 || prefs.getString(lastKey, null) == session || alreadyRecordedReceipt(receiptKey)) return
        ensureDateCurrent()
        val edit = prefs.edit()
            .putString(lastKey, session)
            .putInt(key, prefs.getInt(key, 0) + 1)
            .putInt(KEY_RUNS_OK, prefs.getInt(KEY_RUNS_OK, 0) + 1)
        recordReceiptKey(edit, receiptKey)
        if (task == "multiplayer") {
            edit.putLong(KEY_MP_COINS, prefs.getLong(KEY_MP_COINS, 0L) + coins)
                .putString(KEY_MP_DELTA, delta?.toString().orEmpty())
                .putString(KEY_LAST_NODE, "多人游戏·已结算返回")
        } else {
            edit.putString(KEY_LAST_NODE, "擂台日常·首场已结算")
        }
        markTaskDone(task, edit)
        edit.apply()
    }

    // Credited on the UI thread once per verified delta, even if the next race stops.
    fun recordLootProgress(rounds: Int, coins: Int, rate: Int) {
        if (rounds <= 0 || coins < 0 || coins > 20000L * rounds || rate < 0) return
        ensureDateCurrent()
        prefs.edit()
            .putInt(KEY_LOOT_RACES, prefs.getInt(KEY_LOOT_RACES, 0) + rounds)
            .putInt(KEY_LOOT_COINS, prefs.getInt(KEY_LOOT_COINS, 0) + coins)
            .putInt(KEY_LOOT_CPH, rate)
            .putString(KEY_LAST_NODE, "结算·返回战利品单项页")
            .apply()
    }

    fun recordLootComplete() {
        ensureDateCurrent()
        val edit = prefs.edit().putInt(KEY_RUNS_OK, prefs.getInt(KEY_RUNS_OK, 0) + 1)
        markTaskDone("daily_loot", edit)
        edit.apply()
    }

    fun onLogLine(line: String) {
        ensureDateCurrent()
        val edit = prefs.edit()
        var dirty = false

        // Parse Free Rewards summary: "商店 3 · 目标 2"
        if (line.contains("[免费福利]") && line.contains("完成")) {
            val shopHit = REGEX_SHOP.find(line)?.groupValues?.getOrNull(1)?.toIntOrNull() ?: 0
            val goalHit = REGEX_GOAL.find(line)?.groupValues?.getOrNull(1)?.toIntOrNull() ?: 0
            if (shopHit > 0) {
                edit.putInt(KEY_SHOP_PACKS, prefs.getInt(KEY_SHOP_PACKS, 0) + shopHit)
                dirty = true
            }
            if (goalHit > 0) {
                edit.putInt(KEY_DAILY_GOALS, prefs.getInt(KEY_DAILY_GOALS, 0) + goalHit)
                dirty = true
            }
            if (!line.contains("导航受阻") && !line.contains("只读")) {
                markTaskDone("free_rewards", edit)
                dirty = true
            }
            edit.putInt(KEY_RUNS_OK, prefs.getInt(KEY_RUNS_OK, 0) + 1)
            dirty = true
        }

        // Parse Treasure Hunt summary
        if (line.contains("[狂飙寻宝]") && line.contains("完成")) {
            val tosses = REGEX_TOSS.find(line)?.groupValues?.getOrNull(1)?.toIntOrNull() ?: 0
            if (tosses > 0) {
                edit.putInt(KEY_TREASURE_TOSSES, prefs.getInt(KEY_TREASURE_TOSSES, 0) + tosses)
                dirty = true
            }
            if (!line.contains("只读") && !line.contains("不足")) {
                markTaskDone("treasure_hunt", edit)
                dirty = true
            }
            edit.putInt(KEY_RUNS_OK, prefs.getInt(KEY_RUNS_OK, 0) + 1)
            dirty = true
        }

        // Parse safety stop / failure lines
        // Count the service's terminal event once, not every nested diagnostic.
        if (line.contains("[安全停机]") || line.contains("[异常]")) {
            edit.putInt(KEY_SAFETY_STOPS, prefs.getInt(KEY_SAFETY_STOPS, 0) + 1)
            val tid = inferTaskIdFromLog(line) ?: activeTaskId
            if (tid != null) alertedTasks.add(tid)
            dirty = true
        }

        // Extract latest detected screen node & viewport hints
        extractNodeHint(line)?.let { node ->
            edit.putString(KEY_LAST_NODE, node)
            dirty = true
        }
        if (line.contains("[页面自检]") || line.contains("画布") || line.contains("视口")) {
            REGEX_VIEWPORT.find(line)?.groupValues?.getOrNull(1)?.let { vp ->
                edit.putString(KEY_LAST_VIEWPORT, vp.replace("x", "×"))
                dirty = true
            }
        }
        if (line.contains("[延迟校准]")) {
            val clean = line.substringAfter("[延迟校准]").trim()
            if (clean.isNotEmpty()) {
                edit.putString(KEY_LAST_LATENCY, clean)
                dirty = true
            }
        }

        if (dirty) edit.apply()
    }

    fun taskBadgeFor(taskId: String): TaskBadgeState {
        ensureDateCurrent()
        if (activeTaskId == taskId) {
            val sec = if (activeStartMs > 0L) ((System.currentTimeMillis() - activeStartMs) / 1000L).coerceAtLeast(0L) else 0L
            val mm = sec / 60L
            val ss = sec % 60L
            return TaskBadgeState(
                TaskStatusKind.RUNNING,
                String.format(Locale.US, "运行 %02d:%02d", mm, ss),
            )
        }
        if (alertedTasks.contains(taskId)) {
            return TaskBadgeState(TaskStatusKind.ALERT, "安全停机")
        }
        if (doneToday.contains(taskId)) {
            return TaskBadgeState(TaskStatusKind.DONE, "今日已跑")
        }
        return TaskBadgeState(TaskStatusKind.IDLE, "待命")
    }

    fun snapshot(): DailyStatsSnapshot {
        ensureDateCurrent()
        val dataRoot = File(context.filesDir, "ma9_data")
        var diskNode = ""
        runCatching {
            val sessionFile = File(dataRoot, "debug/routine_session.json")
            if (sessionFile.isFile) {
                val obj = JSONObject(sessionFile.readText(Charsets.UTF_8))
                // The notification session can span midnight and manual resets.
                val cur = obj.optString("current_task", "").trim()
                if (obj.optString("updated_iso").take(10) == todayKey() &&
                    cur.isNotEmpty() && cur != "待机") diskNode = cur
            }
        }

        var diskLatency = prefs.getString(KEY_LAST_LATENCY, "") ?: ""
        if (diskLatency.isEmpty()) {
            runCatching {
                val latFile = File(dataRoot, "debug/android_latency.json")
                if (latFile.isFile) {
                    val obj = JSONObject(latFile.readText(Charsets.UTF_8))
                    val hz = obj.optDouble("loop_hz", 0.0)
                    val cap = obj.optDouble("capture_p50_ms", 0.0)
                    val ocr = obj.optDouble("ocr_ms", 0.0)
                    if (hz > 0.0) {
                        diskLatency = String.format(Locale.US, "约 %.1fHz · 截屏 %.0fms · OCR %.0fms", hz, cap, ocr)
                    }
                }
            }
        }

        val lastNode = (prefs.getString(KEY_LAST_NODE, "") ?: "").ifEmpty {
            diskNode.ifEmpty { "等待页面自检或任务识别" }
        }
        val lastViewport = (prefs.getString(KEY_LAST_VIEWPORT, "") ?: "").ifEmpty { "自动等比画布" }

        return DailyStatsSnapshot(
            dateKey = prefs.getString(KEY_DATE, todayKey()) ?: todayKey(),
            shopPacks = prefs.getInt(KEY_SHOP_PACKS, 0),
            dailyGoals = prefs.getInt(KEY_DAILY_GOALS, 0),
            treasureTosses = prefs.getInt(KEY_TREASURE_TOSSES, 0),
            duelRaces = prefs.getInt(KEY_DUEL_RACES, 0),
            mpRaces = prefs.getInt(KEY_MP_RACES, 0),
            mpCoins = prefs.getLong(KEY_MP_COINS, 0L),
            mpLastRatingDelta = prefs.getString(KEY_MP_DELTA, "")?.toIntOrNull(),
            seasonRaces = prefs.getInt(KEY_SEASON_RACES, 0),
            dailyRaces = prefs.getInt(KEY_DAILY_RACES, 0),
            dailyCoins = prefs.getLong(KEY_DAILY_COINS, 0L),
            dailyTickets = prefs.getInt(KEY_DAILY_TICKETS, 0),
            seasonCoins = prefs.getLong(KEY_SEASON_COINS, 0L),
            seasonTickets = prefs.getInt(KEY_SEASON_TICKETS, 0),
            lootRaces = prefs.getInt(KEY_LOOT_RACES, 0),
            lootCoins = prefs.getInt(KEY_LOOT_COINS, 0),
            lootCoinsPerHour = prefs.getInt(KEY_LOOT_CPH, 0),
            runsCompleted = prefs.getInt(KEY_RUNS_OK, 0),
            safetyStops = prefs.getInt(KEY_SAFETY_STOPS, 0),
            lastNodeLabel = lastNode,
            lastViewportLabel = lastViewport,
            lastLatencySummary = diskLatency.ifEmpty { "尚未执行延迟校准" },
        )
    }

    private fun markTaskDone(taskId: String, edit: SharedPreferences.Editor) {
        doneToday.add(taskId)
        alertedTasks.remove(taskId)
        edit.putString(KEY_DONE_TASKS_CSV, doneToday.joinToString(","))
    }

    private fun loadDoneSet() {
        doneToday.clear()
        val csv = prefs.getString(KEY_DONE_TASKS_CSV, "") ?: ""
        for (item in csv.split(",")) {
            val clean = item.trim()
            if (clean.isNotEmpty()) doneToday.add(OverlayConfigStore.storageId(clean))
        }
    }

    private fun inferTaskIdFromLabel(label: String?): String? {
        val s = label.orEmpty()
        return when {
            s.contains("免费福利") -> "free_rewards"
            s.contains("狂飙寻宝") -> "treasure_hunt"
            s.contains("擂台日常") -> "gauntlet"
            s.contains("多人上") -> "mp_classic"
            s.contains("多人中") -> "mp_trial"
            OverlayConfigStore.weekendLabels.any { s.contains(it) } -> "mp_weekend"
            s.contains("周末爆冲") -> "season_rampage"
            s.contains("多人游戏") -> "mp_classic"
            s.contains("赛季特赛") -> "season_events"
            s.contains("寻车") -> "daily_hunt"
            s.contains("条件赛事") -> "daily_condition"
            s.contains("杯赛") || s.contains("杯蓝币") -> "daily_cups"
            s.contains("金币赛") || s.contains("金币争夺战") -> "daily_credits"
            s.contains("战利品") -> "daily_loot"
            s.contains("延迟") -> "latency_probe"
            s.contains("自检") -> "screen_probe"
            else -> null
        }
    }

    private fun inferTaskIdFromLog(line: String): String? = when {
        line.contains("[免费福利]") -> "free_rewards"
        line.contains("[狂飙寻宝]") -> "treasure_hunt"
        line.contains("[擂台日常]") -> "gauntlet"
        line.contains("[多人上]") -> "mp_classic"
        line.contains("[多人中]") -> "mp_trial"
        OverlayConfigStore.weekendLabels.any { line.contains("[$it]") } -> "mp_weekend"
        line.contains("[周末爆冲]") -> "season_rampage"
        line.contains("[多人游戏]") -> "mp_classic"
        line.contains("[赛季特赛]") -> "season_events"
        line.contains("[每日赛事]") || line.contains("[金币争夺战]") -> inferTaskIdFromLabel(line)
        line.contains("[车辆战利品]") -> "daily_loot"
        line.contains("[延迟校准]") -> "latency_probe"
        line.contains("[页面自检]") -> "screen_probe"
        else -> null
    }

    private fun extractNodeHint(line: String): String? {
        val knownNodes = listOf(
            "主页·每日赛事", "主页·赛季赛事", "主页·多人游戏", "主页·我的俱乐部", "主页·传奇通行证",
            "商城·免费包与卡包", "任务面板·每日目标", "任务面板·狂飙寻宝", "任务面板·赛季任务",
            "每日赛事·赛事列表", "每日赛事·单项详情", "狂飙寻宝·棋盘主界面", "选车·车辆选择页",
            "选车·车辆详情页", "选车·等待自然回油", "选车·油量耗尽", "比赛·零票发车",
            "比赛·读取赛道", "比赛·局内驾驶", "结算·比赛结果", "结算·比赛奖励", "结算·拒绝广告",
            "结算·卡包奖励展示", "系统弹窗·异地登录顶号", "比赛·现有票油发车", "结算·返回赛事详情",
            "结算·稍后升星", "赛季特赛·阶段选择", "赛季特赛·阶段详情", "赛事·规则说明",
        )
        for (n in knownNodes) {
            if (line.contains(n)) return n
        }
        return when {
            line.contains("顶号剩") -> "系统弹窗·异地登录顶号"
            line.contains("另一台设备登录") || line.contains("另一设备登录") -> "系统弹窗·异地登录顶号"
            line.contains("已进入 0 票战利品入口") -> "每日赛事·战利品详情"
            line.contains("已进入选车列表") -> "选车·车辆选择页"
            line.contains("每日目标") -> "任务面板·每日目标"
            line.contains("狂飙寻宝") && line.contains("投掷") -> "狂飙寻宝·棋盘主界面"
            line.contains("商店") && line.contains("领取") -> "商城·免费包与卡包"
            else -> null
        }
    }
}

/**
 * Clipboard-friendly JSON config exporter & importer with strict validation,
 * secret exclusion (never exports Webhook credentials), and human-readable diff reporting.
 */
internal object OverlayConfigCodec {
    private const val SCHEMA = "ma9_overlay_v1"

    data class ImportResult(
        val ok: Boolean,
        val summary: String,
        val diffs: List<String> = emptyList(),
    )

    private fun exportRaceLimits(config: OverlayConfigStore, id: String, race: JSONObject) {
        val event = race.getString("event")
        race.put("rounds", config.raceRounds(id))
        race.put("budget_minutes", config.taskBudgetMinutes(id))
        if (event == "special") race.put("stage", config.stageFor(id))
        if (config.canRefill(id, event)) config.savedRefillLimit(id, event)?.let {
            race.put("refill_preference", JSONObject().put("limit", it).put("blue_budget", config.blueBudget(id, event)))
        }
    }

    fun exportJson(config: OverlayConfigStore, prefs: OverlayPrefs): String {
        val root = JSONObject()
        root.put("schema", SCHEMA)

        val queue = JSONObject()
        queue.put("free_rewards", config.isTaskChecked("free_rewards"))
        queue.put("daily_loot", config.isTaskChecked("daily_loot"))
        for (slot in OverlayConfigStore.ALL_TASK_SLOTS) {
            val id = slot.taskId
            if (!slot.unlocked) continue
            if (id in OverlayConfigStore.MP_TASK_TO_EVENT) {
                queue.put(id, config.isTaskChecked(id))
                val mp = JSONObject()
                    .put("mode", config.mpMode(id))
                    .put("rounds_mode", config.mpRoundsMode(id))
                    .put("custom_rounds", config.mpCustomRounds(id))
                    .put("budget_minutes", config.taskBudgetMinutes(id))
                when (id) {
                    "mp_classic" -> {
                        mp.put("stop_rule", config.mpClassicStopRule)
                        mp.put("target_league", config.mpClassicTargetLeague)
                        mp.put("allow_lower_league_fallback", config.mpAllowLowerLeagueFallback)
                        mp.put("rank_fallback_policy", config.mpClassicRankFallbackPolicy)
                    }
                    "mp_trial" -> {
                        mp.put("stop_at_milestone", config.mpTrialStopAtMilestone)
                        mp.put("allow_weak_fallback", config.mpTrialAllowWeakFallback)
                    }
                    "mp_weekend" -> {
                        mp.put("stop_at_milestone", config.mpWeekendStopAtMilestone)
                        if (config.mpWeekendCarSlotSpec.isNotEmpty()) mp.put("car_slot_spec", config.mpWeekendCarSlotSpec)
                    }
                }
                root.put(id, mp)
                continue
            }
            if (id !in OverlayConfigStore.RACE_OPTIONS) continue
            queue.put(id, config.isTaskChecked(id))
            val race = JSONObject().put("event", config.raceEvent(id)).put("mode", config.raceMode(id))
            if (id == "gauntlet") race.put("sandbag_mode", config.gauntletSandbagExperimental)
            if (id == "daily_cups") {
                val grades = config.dailyCupGrades
                if (grades.size in 2..4) race.put("cup_grades", org.json.JSONArray(grades))
                race.put("cups_continue_for_packs", config.cupsContinueForPacks)
            }
            exportRaceLimits(config, id, race)
            if (id in OverlayConfigStore.DAILY_TASK_IDS) {
                if (id == "daily_condition") race.put("event_keyword", config.conditionTarget)
                if (id == "daily_hunt") race.put("hunt_strategy", config.option(id, "hunt_strategy"))
                    .put("hunt_target", config.option(id, "hunt_target"))
            }
            if (id in OverlayConfigStore.DAILY_TASK_IDS || id == "season_events") {
                val spec = config.carSlotSpecFor(id)
                if (spec.isNotEmpty() || id in OverlayConfigStore.DAILY_TASK_IDS) race.put("car_slot_spec", spec)
            }
            root.put(id, race)
        }
        for (slot in config.taskSlots()) {
            val card = config.card(slot.taskId) ?: continue
            if (card.category == "treasure") continue
            val race = JSONObject().put("event", card.eventKey)
            exportRaceLimits(config, card.slotId, race)
            root.put(card.slotId, race)
        }
        root.put("queue", queue)
        root.put("task_order", org.json.JSONArray(config.orderedBusinessTaskIds()))
        val hidden = config.hiddenOrderedBusinessTaskIds()
        if (hidden.isNotEmpty()) root.put("hidden_tasks", org.json.JSONArray(hidden))
        val customTitles = config.customTitlesMap()
        if (customTitles.isNotEmpty()) {
            val titlesObj = JSONObject()
            for ((k, v) in customTitles) titlesObj.put(k, v)
            root.put("custom_titles", titlesObj)
        }

        val free = JSONObject()
        free.put("mode", config.freeRewardsMode)
        free.put("shop", config.freeIncludeShop)
        free.put("daily", config.freeIncludeDaily)
        free.put("club", config.freeIncludeClub)
        free.put("pass", config.freeIncludePass)
        root.put("free_rewards", free)

        val loot = JSONObject()
        loot.put("mode", config.dailyLootMode)
        loot.put("rounds", config.dailyLootRounds)
        loot.put("budget_minutes", config.lootBudgetMinutes)
        loot.put("skip_cooldown", config.skipLootCooldown)
        loot.put("auto_navigate", config.dailyLootAutoNavigate)
        if (config.lootCarSlotSpec.isNotEmpty()) loot.put("car_slot_spec", config.lootCarSlotSpec)
        root.put("daily_loot", loot)

        val host = JSONObject()
        host.put("latency_samples", config.latencySamples)
        host.put("run_collapse_mode", prefs.runCollapseMode)
        host.put("panel_alpha", ((config.panelAlpha * 100f).toInt() / 100.0))
        host.put("dock_mode", prefs.dockMode)
        host.put("dim_on_run", prefs.dimScreenOnRun)
        host.put("hunt_all_open", config.huntAllOpen)
        host.put("idle_loot_credit_sink", config.idleLootCreditSinkEnabled)
        host.put("task_slice_minutes", config.taskSliceMinutes)
        host.put("maintenance_guard_enabled", config.maintenanceGuardEnabled)
        host.put("daily_reset_rerun_enabled", config.dailyResetRerunEnabled)
        host.put("allow_pass_free_refill", config.passFreePerksEnabled)
        host.put("low_battery_pct", prefs.lowBatteryStopPct)
        host.put("account_conflict_policy", prefs.accountConflictPolicy)
        host.put("auto_reset_stats", prefs.autoResetDailyStats)
        root.put("overlay", host)
        root.put("car_priority_overrides", JSONObject(config.carPriorityOverridesJson))
        config.filesDir?.let { dir ->
            AccountMemoBridge.snapshot(dir)?.let { root.put("account_memo", it) }
        }

        return root.toString()
    }

    fun importJson(raw: String, config: OverlayConfigStore, prefs: OverlayPrefs): ImportResult {
        val trimmed = raw.trim()
        if (trimmed.isEmpty()) {
            return ImportResult(false, "未检测到配置文本，请先复制或粘贴 JSON")
        }
        val obj = runCatching { JSONObject(trimmed) }.getOrNull()
            ?: return ImportResult(false, "配置格式无效：不是合法 JSON")

        val schema = obj.optString("schema", "")
        if (schema != SCHEMA) {
            return ImportResult(false, "配置版本不匹配（需要 $SCHEMA，收到 ${schema.ifEmpty { "空" }}）")
        }

        val diffs = mutableListOf<String>()
        try {
            if (AccountMemoBridge.restore(config.filesDir, obj, config)) diffs.add("恢复优先选车与赛事记忆")
        } catch (e: Exception) {
            return ImportResult(false, "选车或车库备份无效，或无法写入，未导入")
        }
        fun importBudget(id: String, data: JSONObject) {
            val minutes = data.opt("budget_minutes") as? Int ?: return
            if (minutes in 0..OverlayConfigStore.MAX_BUDGET_MINUTES && minutes != config.taskBudgetMinutes(id)) {
                config.setTaskBudgetMinutes(id, minutes)
                diffs.add(config.defaultTitleFor(id) + "时限改为 " + if (minutes == 0) "不限" else "$minutes 分钟")
            }
        }
        fun importRaceLimits(id: String, event: String, data: JSONObject) {
            val rounds = data.opt("rounds") as? Int
            if (rounds != null && OverlayConfigStore.validRounds(rounds) && event !in setOf("credits", "hunt_rank") &&
                (id != "gauntlet" || rounds > 0) && rounds != config.raceRounds(id)) {
                config.selectRaceRounds(id, rounds)
                diffs.add(config.defaultTitleFor(id) + "局数改为 " + roundsLabel(rounds))
            }
            importBudget(id, data)
            val refill = data.optJSONObject("refill_preference") ?: return
            val limit = refill.opt("limit") as? Int ?: return
            val budget = refill.opt("blue_budget") as? String ?: return
            if (config.importRefillPreference(id, event, limit, budget)) {
                diffs.add(config.defaultTitleFor(id) + "补票偏好已保存，需手动启用")
            }
        }

        val queue = obj.optJSONObject("queue")
        if (queue?.opt("mp_lower") == true) queue.put("mp_weekend", true)
        if (!obj.has("mp_weekend")) obj.optJSONObject("mp_lower")?.let { obj.put("mp_weekend", it) }
        val legacy = obj.optJSONObject("daily_events")
        if (legacy != null && OverlayConfigStore.DAILY_TASK_IDS.none { obj.has(it) || queue?.has(it) == true }) {
            OverlayConfigStore.dailyCard(legacy.optString("event"))?.let { card ->
                obj.put(card, legacy)
                queue?.put(card, queue.optBoolean("daily_events"))
                for (key in listOf("task_order", "hidden_tasks")) {
                    val ids = obj.optJSONArray(key) ?: continue
                    for (i in 0 until ids.length()) if (ids.opt(i) == "daily_events") ids.put(i, card)
                }
                obj.optJSONObject("custom_titles")?.let { if (it.has("daily_events")) it.put(card, it.remove("daily_events")) }
            }
        }

        obj.optJSONObject("queue")?.let { q ->
            applyBool(diffs, "队列·免费福利", config.isTaskChecked("free_rewards"), q, "free_rewards") {
                config.setTaskChecked("free_rewards", it)
            }
            applyBool(diffs, "队列·车辆战利品", config.isTaskChecked("daily_loot"), q, "daily_loot") {
                config.setTaskChecked("daily_loot", it)
            }
        }
        obj.optJSONArray("task_order")?.let { arr ->
            val incoming = List(arr.length()) { arr.optString(it, "").trim() }.filter { it.isNotEmpty() }
            if (incoming.isNotEmpty()) {
                val before = config.orderedBusinessTaskIds()
                config.setBusinessTaskOrder(incoming)
                if (config.orderedBusinessTaskIds() != before) diffs.add("任务顺序已更新")
            }
        }
        if (obj.has("hidden_tasks")) {
            val arr = obj.optJSONArray("hidden_tasks")
            val incomingHidden = if (arr == null) emptySet() else (0 until arr.length()).map {
                OverlayConfigStore.storageId(arr.optString(it, "").trim())
            }.toSet()
            val beforeHidden = config.hiddenTaskIds()
            for (id in config.defaultBusinessTaskOrder()) {
                config.setTaskHidden(id, id in incomingHidden || OverlayConfigStore.storageId(id) in incomingHidden)
            }
            if (config.hiddenTaskIds() != beforeHidden) diffs.add("任务隐藏状态已更新")
        }
        obj.optJSONObject("custom_titles")?.let { titlesObj ->
            val keys = titlesObj.keys()
            var renamed = false
            while (keys.hasNext()) {
                val k = keys.next()
                val nextTitle = titlesObj.optString(k, "").trim()
                if (nextTitle != config.customTitleFor(k)) {
                    config.setCustomTitle(k, nextTitle)
                    renamed = true
                }
            }
            if (renamed) diffs.add("自定义任务名已更新")
        }

        // UX-2: import independent mp_classic / mp_trial / mp_weekend (or migrate legacy "multiplayer")
        val hasSplitMp = OverlayConfigStore.MP_SERIES_TASK_IDS.any {
            obj.has(it) || obj.optJSONObject("queue")?.has(it) == true
        }
        if (hasSplitMp) {
            for (mpId in OverlayConfigStore.MP_SERIES_TASK_IDS) {
                val label = config.defaultTitleFor(mpId)
                obj.optJSONObject("queue")?.let { q ->
                    applyBool(diffs, "队列·$label", config.isTaskChecked(mpId), q, mpId) {
                        config.setTaskChecked(mpId, it)
                    }
                }
                obj.optJSONObject(mpId)?.let { mp ->
                    importBudget(mpId, mp)
                    if (mp.has("rounds_mode")) {
                        val rm = mp.optString("rounds_mode", "1")
                        if (rm in OverlayConfigStore.MP_ROUND_MODES && rm != config.mpRoundsMode(mpId)) {
                            config.setMpRoundsMode(mpId, rm)
                            diffs.add("${label}局数档位已更新")
                        }
                    }
                    val cr = mp.opt("custom_rounds") as? Int
                    if (cr != null && cr in 1..OverlayConfigStore.MAX_CUSTOM_ROUNDS && cr != config.mpCustomRounds(mpId)) {
                        config.setMpCustomRounds(mpId, cr)
                        diffs.add("${label}自定义局数改为 $cr")
                    }
                    when (mpId) {
                        "mp_classic" -> {
                            if (mp.has("rank_fallback_policy")) {
                                val previous = config.mpClassicRankFallbackPolicy
                                config.mpClassicRankFallbackPolicy = mp.optString("rank_fallback_policy")
                                val policy = config.mpClassicRankFallbackPolicy
                                if (policy != previous) {
                                    diffs.add("多人上低车库兜底策略改为 " +
                                        OverlayConfigStore.MP_CLASSIC_RANK_FALLBACK_POLICIES.getValue(policy))
                                }
                            }
                            if (mp.has("stop_rule")) {
                                val sr = mp.optString("stop_rule", "series_full")
                                if (sr in OverlayConfigStore.MP_CLASSIC_STOP_RULES && sr != config.mpClassicStopRule) {
                                    config.mpClassicStopRule = sr
                                    diffs.add("多人上达标停止已更新")
                                }
                            }
                            if (mp.has("target_league")) {
                                val lg = mp.optString("target_league", "传奇")
                                if (lg in OverlayConfigStore.MP_LEAGUES && lg != config.mpClassicTargetLeague) {
                                    config.mpClassicTargetLeague = lg
                                    diffs.add("多人上目标段位改为 $lg")
                                }
                            }
                            applyBool(diffs, "多人上·允许降段选车", config.mpAllowLowerLeagueFallback, mp, "allow_lower_league_fallback") {
                                config.mpAllowLowerLeagueFallback = it
                            }
                        }
                        "mp_trial" -> {
                            applyBool(diffs, "多人中·刷满即停", config.mpTrialStopAtMilestone, mp, "stop_at_milestone") {
                                config.mpTrialStopAtMilestone = it
                            }
                            applyBool(diffs, "多人中·允许弱车兜底", config.mpTrialAllowWeakFallback, mp, "allow_weak_fallback") {
                                config.mpTrialAllowWeakFallback = it
                            }
                        }
                        "mp_weekend" -> {
                            applyBool(diffs, "$label·刷满即停", config.mpWeekendStopAtMilestone, mp, "stop_at_milestone") {
                                config.mpWeekendStopAtMilestone = it
                            }
                            if (mp.has("car_slot_spec")) {
                                val spec = mp.optString("car_slot_spec", "").trim().take(160)
                                if (spec != config.mpWeekendCarSlotSpec) {
                                    config.mpWeekendCarSlotSpec = spec
                                    diffs.add("${label}顺位：${spec.ifEmpty { "自动" }}")
                                }
                            }
                        }
                    }
                }
            }
        } else if (obj.has("multiplayer")) {
            val mp = obj.optJSONObject("multiplayer")
            val ev = mp?.optString("event").orEmpty()
            val mapped = OverlayConfigStore.MP_EVENT_TO_TASK[ev]
            if (mapped != null) {
                val checked = obj.optJSONObject("queue")?.optBoolean("multiplayer", false) == true
                for (id in OverlayConfigStore.MP_SERIES_TASK_IDS) config.setTaskChecked(id, id == mapped && checked)
                if (mp?.has("allow_lower_league_fallback") == true) {
                    applyBool(diffs, "多人上·允许降段选车", config.mpAllowLowerLeagueFallback, mp, "allow_lower_league_fallback") {
                        config.mpAllowLowerLeagueFallback = it
                    }
                }
                diffs.add("已迁移旧版多人配置至 ${config.defaultTitleFor(mapped)}")
            }
        }

        for (slot in OverlayConfigStore.ALL_TASK_SLOTS.filter {
            it.unlocked && it.taskId in OverlayConfigStore.RACE_OPTIONS
        }) {
            val id = slot.taskId
            val options = OverlayConfigStore.RACE_OPTIONS.getValue(id).events
            val event = obj.optJSONObject(id)
            val selected = event?.optString("event").orEmpty()
            val special = id == "season_events" && selected == "special"
            val target = if (special && event?.has("stage") == true) event.opt("stage") else 0
            val subset = if (id == "daily_cups" && event != null)
                runCatching { OverlayConfigStore.cupSubset(event) }.getOrNull() else emptyList()
            val valid = selected in options && target is Int && target in 0..OverlayConfigStore.MAX_SPECIAL_STAGE &&
                subset != null
            if (subset == null) diffs.add("杯赛组合无效，已取消勾选杯赛")
            if (special && !valid) diffs.add("阶段无效，已取消勾选赛季特赛")
            val oldEvent = config.raceEvent(id)
            val changedToRank = id == "daily_hunt" && selected == "hunt_rank" && selected != oldEvent
            val checked = valid && !changedToRank && obj.optJSONObject("queue")?.optBoolean(id, false) == true
            if (config.isTaskChecked(id) != checked) {
                config.setTaskChecked(id, checked)
                diffs.add("队列·" + slot.title + if (checked) "已勾选" else "已取消")
            }
            if (valid && id == "daily_cups" && event != null) {
                val grades = if (selected == "cups_all") subset.orEmpty().ifEmpty { OverlayConfigStore.CUP_GRADES }
                    else listOf(selected)
                if (config.dailyCupGrades != grades.toSet()) {
                    config.dailyCupGrades = grades.toSet()
                    diffs.add("杯赛改为 " + OverlayConfigStore.cupLabel(grades))
                }
                applyBool(diffs, "杯赛蓝币满后续刷卡包", config.cupsContinueForPacks, event, "cups_continue_for_packs") {
                    config.cupsContinueForPacks = it
                }
            } else if (valid && selected != oldEvent) {
                diffs.add(slot.title + "改为 " + options[selected])
                config.selectRaceEvent(id, selected)
            }
            if (valid && id == "gauntlet" && event != null) {
                applyBool(diffs, "下防打擂台（实验性）", config.gauntletSandbagExperimental, event, "sandbag_mode") {
                    config.gauntletSandbagExperimental = it
                }
            }
            val changedStage = special && valid && config.specialStage != target
            if (changedStage) {
                config.specialStage = target as Int
                diffs.add("特殊赛事改为" + config.stageLabel())
            }
            config.selectRaceMode(id, "race")
            if (id == "multiplayer" && event?.has("allow_lower_league_fallback") == true) {
                applyBool(diffs, "多人上·允许降段选车", config.mpAllowLowerLeagueFallback, event, "allow_lower_league_fallback") {
                    config.mpAllowLowerLeagueFallback = it
                }
            }
            if (valid && event != null) {
                importRaceLimits(id, selected, event)
                if (id == "daily_condition" && event.has("event_keyword")) config.conditionTarget = event.optString("event_keyword")
                if (id == "daily_hunt" && event.has("hunt_strategy")) {
                    config.option(id, "hunt_strategy", event.optString("hunt_strategy"))
                    (event.opt("hunt_target") as? String)?.let { config.option(id, "hunt_target", it) }
                }
            }
            if ((id in OverlayConfigStore.DAILY_TASK_IDS || id == "season_events") && event?.has("car_slot_spec") == true) {
                val nextSpec = event.optString("car_slot_spec", "").trim().take(160)
                if (nextSpec != config.carSlotSpecFor(id)) {
                    config.setCarSlotSpecFor(id, nextSpec)
                    diffs.add("${slot.title}顺位：${nextSpec.ifEmpty { "自动" }}")
                }
            }
        }
        for (slot in config.taskSlots()) {
            val card = config.card(slot.taskId) ?: continue
            val data = obj.optJSONObject(card.slotId) ?: continue
            if (card.category == "treasure" || data.opt("event") != card.eventKey) continue
            if (card.eventKey == "special") {
                val stage = data.opt("stage") as? Int ?: continue
                if (stage !in 0..OverlayConfigStore.MAX_SPECIAL_STAGE) continue
                if (config.stageFor(card.slotId) != stage) {
                    config.setStageFor(card.slotId, stage)
                    diffs.add(card.title + "改为" + config.stageLabel(card.slotId))
                }
            }
            importRaceLimits(card.slotId, card.eventKey, data)
        }
        obj.optJSONObject("free_rewards")?.let { fr ->
            if (fr.has("mode")) {
                val next = if (fr.optString("mode") == "inspect") "inspect" else "claim"
                if (next != config.freeRewardsMode) {
                    diffs.add("免费福利模式：${modeLabel(config.freeRewardsMode)} → ${modeLabel(next)}")
                    config.freeRewardsMode = next
                }
            }
            applyBool(diffs, "免费福利·商店", config.freeIncludeShop, fr, "shop") { config.freeIncludeShop = it }
            applyBool(diffs, "免费福利·每日目标", config.freeIncludeDaily, fr, "daily") { config.freeIncludeDaily = it }
            applyBool(diffs, "免费福利·俱乐部", config.freeIncludeClub, fr, "club") { config.freeIncludeClub = it }
            applyBool(diffs, "免费福利·通行证", config.freeIncludePass, fr, "pass") { config.freeIncludePass = it }
        }

        obj.optJSONObject("daily_loot")?.let { dl ->
            if (dl.has("mode")) {
                val rawMode = dl.optString("mode")
                val next = if (rawMode == "inspect") "inspect" else "race"
                if (next != config.dailyLootMode) {
                    diffs.add("战利品档位：${modeLabel(config.dailyLootMode)} → ${modeLabel(next)}")
                    config.dailyLootMode = next
                }
            }
            val rounds = dl.opt("rounds") as? Int
            if (rounds != null && OverlayConfigStore.validRounds(rounds) && rounds != config.dailyLootRounds) {
                diffs.add("战利品局数：${roundsLabel(config.dailyLootRounds)} → ${roundsLabel(rounds)}")
                config.dailyLootRounds = rounds
            }
            importBudget("daily_loot", dl)
            applyBool(diffs, "战利品·耗尽后继续", config.skipLootCooldown, dl, "skip_cooldown") {
                config.skipLootCooldown = it
            }
            applyBool(diffs, "战利品·主页切入", config.dailyLootAutoNavigate, dl, "auto_navigate") {
                config.dailyLootAutoNavigate = it
            }
            if (dl.has("car_slot_spec")) {
                val nextSpec = dl.optString("car_slot_spec", "").trim().take(160)
                if (nextSpec != config.lootCarSlotSpec) {
                    config.lootCarSlotSpec = nextSpec
                    diffs.add("战利品顺位：${nextSpec.ifEmpty { "自动" }}")
                }
            }
        }

        obj.optJSONObject("overlay")?.let { ov ->
            if (ov.has("latency_samples")) {
                val clean = ov.optInt("latency_samples", config.latencySamples).coerceIn(6, 40)
                if (clean != config.latencySamples) {
                    diffs.add("延迟采样：${config.latencySamples}帧 → ${clean}帧")
                    config.latencySamples = clean
                }
            }
            // Legacy dock_mode and run_collapse_mode values (including "pill")
            // are accepted but cannot override the single ball dock.
            if (ov.has("panel_alpha")) {
                val a = ov.optDouble("panel_alpha", config.panelAlpha.toDouble()).toFloat().coerceIn(0.60f, 1.0f)
                if (kotlin.math.abs(a - config.panelAlpha) >= 0.02f) {
                    diffs.add("面板透明度：${(config.panelAlpha * 100).toInt()}% → ${(a * 100).toInt()}%")
                    config.panelAlpha = a
                }
            }
            applyBool(diffs, "至尊通行证免广告权益", config.passFreePerksEnabled, ov, "allow_pass_free_refill") {
                config.passFreePerksEnabled = it
            }
            applyBool(diffs, "挂机调暗背光", prefs.dimScreenOnRun, ov, "dim_on_run") {
                prefs.dimScreenOnRun = it
            }
            applyBool(diffs, "连刷全部寻车", config.huntAllOpen, ov, "hunt_all_open") { config.huntAllOpen = it }
            applyBool(diffs, "等油刷金币", config.idleLootCreditSinkEnabled, ov, "idle_loot_credit_sink") {
                config.idleLootCreditSinkEnabled = it
            }
            applyBool(diffs, "维护避让", config.maintenanceGuardEnabled, ov, "maintenance_guard_enabled") {
                config.maintenanceGuardEnabled = it
            }
            applyBool(diffs, "跨日刷新", config.dailyResetRerunEnabled, ov, "daily_reset_rerun_enabled") {
                config.dailyResetRerunEnabled = it
            }
            val slice = ov.opt("task_slice_minutes") as? Int
            if (slice != null && slice in setOf(0, 40, 60, 90) && slice != config.taskSliceMinutes) {
                diffs.add("单任务轮转时间片：${config.taskSliceMinutes} → $slice 分钟")
                config.taskSliceMinutes = slice
            }
            if (ov.has("low_battery_pct")) {
                val rawPct = ov.optInt("low_battery_pct", 0)
                val clean = if (rawPct in 10..60) rawPct else 0
                if (clean != prefs.lowBatteryStopPct) {
                    diffs.add("低电量停机：${batteryLabel(prefs.lowBatteryStopPct)} → ${batteryLabel(clean)}")
                    prefs.lowBatteryStopPct = clean
                }
            }
            if (ov.has("account_conflict_policy")) {
                val rawPol = ov.optString("account_conflict_policy", OverlayPrefs.CONFLICT_STOP).trim()
                val clean = if (OverlayConfigStore.validConflict(rawPol)) rawPol else OverlayPrefs.CONFLICT_STOP
                if (clean != prefs.accountConflictPolicy) {
                    diffs.add("顶号处理：${conflictLabel(prefs.accountConflictPolicy)} → ${conflictLabel(clean)}")
                    prefs.accountConflictPolicy = clean
                    config.accountConflictPolicy = clean
                }
            }
            applyBool(diffs, "零点清零计数", prefs.autoResetDailyStats, ov, "auto_reset_stats") {
                prefs.autoResetDailyStats = it
            }
        }

        val summary = if (diffs.isEmpty()) {
            "配置校验通过，与当前参数完全一致（无改动）"
        } else {
            "已导入并应用 ${diffs.size} 项改动"
        }
        return ImportResult(true, summary, diffs)
    }

    private fun applyBool(
        diffs: MutableList<String>,
        label: String,
        current: Boolean,
        obj: JSONObject,
        key: String,
        setter: (Boolean) -> Unit,
    ) {
        if (!obj.has(key)) return
        val next = obj.optBoolean(key, current)
        if (next != current) {
            diffs.add("$label：${if (current) "开" else "关"} → ${if (next) "开" else "关"}")
            setter(next)
        }
    }

    private fun modeLabel(mode: String): String = when (mode) {
        "claim" -> "一键领取"
        "run" -> "自动投币"
        "inspect" -> "只读巡检"
        "race" -> "0票实车"
        else -> mode
    }

    private fun roundsLabel(rounds: Int): String = if (rounds == -1) "连续" else "${rounds}局"

    private fun batteryLabel(pct: Int): String = if (pct <= 0) "关闭" else "${pct}%"

    private fun conflictLabel(policy: String): String = when (policy) {
        OverlayPrefs.CONFLICT_IMMEDIATE -> "立刻"
        OverlayPrefs.CONFLICT_STOP -> "不顶"
        else -> "${policy.dropLast(1)}分钟"
    }
}
