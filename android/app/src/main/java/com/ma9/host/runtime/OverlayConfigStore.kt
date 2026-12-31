package com.ma9.host.runtime

import android.content.Context
import android.content.SharedPreferences
import com.ma9.host.Ma9Application
import com.ma9.host.overlay.LiveEventsRegistry
import java.time.Instant
import org.json.JSONArray
import org.json.JSONObject

/**
 * Shared persistent configuration for the MA9 Floating Console, task queue,
 * and per-task options (inspired by MA9 desktop's checkable queue + option pane).
 */
class OverlayConfigStore internal constructor(
    private val prefs: SharedPreferences,
    internal val filesDir: java.io.File? = null,
    private val catalog: () -> List<LiveEventsRegistry.Card> = { emptyList() },
) {
    constructor(context: Context) : this(
        context.applicationContext.getSharedPreferences(Ma9Application.PREFS_NAME, Context.MODE_PRIVATE),
        context.filesDir,
        { LiveEventsRegistry.load(context.applicationContext) },
    )

    data class QueuedTask(
        val taskId: String,
        val params: JSONObject,
        // Each panel slot is unique. Three separate series become one engine task type.
        val taskInstanceId: String = slotId(taskId, params),
        val displayName: String = "",
        val ruleVersion: Long = 0L,
    ) {
        fun snapshot() = copy(params = JSONObject(params.toString()))
    }

    internal fun observeQueue(change: () -> Unit): () -> Unit {
        val listener = SharedPreferences.OnSharedPreferenceChangeListener { _, key ->
            if (key == KEY_CUSTOM_TASK_TITLES || key == KEY_TASK_ORDER || key == KEY_HIDDEN_TASKS ||
                key?.startsWith("queue_") == true || key?.contains("_rounds") == true ||
                key == "car_priority_overrides") change()
        }
        prefs.registerOnSharedPreferenceChangeListener(listener)
        return { prefs.unregisterOnSharedPreferenceChangeListener(listener) }
    }

    enum class HomePreset(val taskId: String, val event: String? = null, val limitMs: Long = 0) {
        LOOT("daily_loot"),
        TRIAL_TWO_HOURS("multiplayer", "trial", 2 * 60 * 60 * 1000L),
        TRIAL_ONE("multiplayer", "trial"),
        CLASSIC_ONE("multiplayer", "classic"),
    }

    // Home shortcuts run one independent task. Never replace the saved overlay selection.
    fun homeTask(preset: HomePreset): QueuedTask = QueuedTask(preset.taskId, JSONObject().apply {
        put("mode", "race")
        addPassPerks(preset.taskId, this)
        if (detailArrow) put("car_browse_mode", "detail_arrow")
        preset.event?.let {
            put("event", it)
            put("favorite_group", favoriteGroup(MP_EVENT_TO_TASK.getValue(it)))
        }
        put("rounds", when {
            preset == HomePreset.LOOT -> DEFAULT_LOOT_ROUNDS
            preset.limitMs > 0 -> -1
            else -> 1
        })
        put("account_conflict_policy", accountConflictPolicy)
        if (preset.limitMs > 0) {
            put("budget_minutes", (preset.limitMs / 60_000).toInt())
            put("reward_choices", rewardChoices())
        }
    })

    data class TaskSlot(
        val taskId: String,
        val title: String,
        val category: String,
        val unlocked: Boolean,
        val lockedHint: String = "",
        val subtitle: String = "",
        val runtimeTaskId: String = runtimeTaskId(taskId),
    )

    data class RaceOptions(val key: String, val events: Map<String, String>)

    companion object {
        val EXPERIENCE_MODES = listOf("off" to "关闭", "abnormal" to "仅异常诊断", "both" to "异常与跑法")
        private const val KEY_FREE_ENABLED = "queue_free_rewards_enabled"
        private const val KEY_FREE_MODE = "free_rewards_mode"
        private const val KEY_FREE_SHOP = "free_rewards_include_shop"
        private const val KEY_FREE_DAILY = "free_rewards_include_daily"

        private const val KEY_HUNT_ENABLED = "queue_treasure_hunt_enabled"
        private const val KEY_HUNT_MODE = "treasure_hunt_mode"

        private const val KEY_LOOT_ENABLED = "queue_daily_loot_enabled"
        private const val KEY_LOOT_MODE = "daily_loot_mode"
        private const val KEY_LOOT_ROUNDS = "daily_loot_rounds"
        private const val KEY_LOOT_AUTONAV = "daily_loot_auto_navigate"
        private const val KEY_MP_CONTINUE_AFTER_MILESTONE = "mp_continue_after_milestone"
        private const val KEY_MP_ALLOW_LOWER_LEAGUE = "mp_allow_lower_league_fallback"

        private const val KEY_LATENCY_ENABLED = "queue_latency_probe_enabled"
        private const val KEY_LATENCY_SAMPLES = "latency_probe_samples"

        private const val KEY_PROBE_ENABLED = "queue_screen_probe_enabled"

        private const val KEY_PANEL_ALPHA = "overlay_panel_alpha"
        private const val KEY_SELECTED_TASK = "overlay_selected_task"
        const val KEY_ACCOUNT_CONFLICT_POLICY = "account_conflict_policy"
        const val DEFAULT_CONFLICT_POLICY = "30m"
        private const val KEY_ALLOW_FREE_FUEL = "allow_free_fuel_fast_forward"
        private const val KEY_CUP_GRADES = "daily_cup_grades"
        val CUP_GRADES = listOf("D", "C", "B", "A", "S")

        internal fun cupSubset(params: JSONObject): List<String> {
            if (!params.has("cup_grades")) return emptyList()
            val array = requireNotNull(params.optJSONArray("cup_grades"))
            require(params.opt("event") == "cups_all" && array.length() in 2..4)
            val grades = List(array.length()) { array.getString(it) }
            require(grades == CUP_GRADES.filter { it in grades })
            return grades
        }

        internal fun cupLabel(grades: Collection<String>) = when (grades.size) {
            1 -> "${grades.first()}杯"
            in 2..4 -> "开放杯赛（${grades.joinToString("/")}杯）"
            else -> DAILY_EVENTS.getValue("cups_all")
        }
        private const val KEY_LOOT_CAR_SLOTS = "car_slots_daily_loot"
        private const val KEY_DAILY_CAR_SLOTS = "car_slots_daily_events"
        private const val KEY_SEASON_CAR_SLOTS = "car_slots_season_events"
        private const val KEY_TASK_ORDER = "overlay_task_order_v1"
        private const val KEY_HIDDEN_TASKS = "overlay_hidden_tasks_v1"
        private const val KEY_CUSTOM_TASK_TITLES = "overlay_custom_task_titles_v1"
        const val MAX_CUSTOM_TITLE_LEN = 20

        private const val KEY_MP_ALL_SERIES = "queue_mp_all_series"
        private const val KEY_MP_CLASSIC_STOP_RULE = "mp_classic_stop_rule"
        private const val KEY_MP_CLASSIC_RANK_FALLBACK_POLICY = "mp_classic_rank_fallback_policy"
        private const val KEY_MP_CLASSIC_TARGET_LEAGUE = "mp_classic_target_league"
        private const val KEY_MP_TRIAL_STOP_MILESTONE = "mp_trial_stop_at_milestone"
        private const val KEY_MP_TRIAL_ALLOW_WEAK = "mp_trial_allow_weak_fallback"
        private const val KEY_MP_WEEKEND_STOP_MILESTONE = "mp_weekend_stop_at_milestone"
        private const val KEY_MP_WEEKEND_CAR_SLOTS = "car_slots_mp_weekend"
        private const val KEY_MP_REWARD_POOL_CHOICES = "mp_reward_pool_choices_v1"
        const val MAX_REWARD_CHOICES = 96

        val MP_SERIES_TASK_IDS = listOf("mp_classic", "mp_trial", "mp_weekend")
        internal const val WEEKEND_TITLE = "周末对决"
        internal val weekendLabels = setOf(WEEKEND_TITLE, "周末联赛", "多人下", "多人右")
        val manualIds = setOf("daily_condition", "season_special")

        // Keep v0.3.2 preference and clipboard keys while exposing distinct panel slots.
        fun storageId(id: String) = when (id) {
            "mp_upper" -> "mp_classic"
            "mp_middle" -> "mp_trial"
            "mp_lower" -> "mp_weekend"
            "season_special" -> "season_events"
            else -> id
        }

        private fun panelId(id: String) = when (id) {
            "mp_classic" -> "mp_upper"
            "mp_trial" -> "mp_middle"
            "mp_lower" -> "mp_weekend"
            "season_events" -> "season_special"
            else -> id
        }
        val MP_TASK_TO_EVENT = linkedMapOf(
            "mp_classic" to "classic",
            "mp_trial" to "trial",
            "mp_weekend" to "weekend",
        )
        val MP_EVENT_TO_TASK = mapOf(
            "classic" to "mp_classic",
            "trial" to "mp_trial",
            "weekend" to "mp_weekend",
        )
        val MP_LEAGUES = listOf("青铜", "白银", "黄金", "白金", "翡翠", "钻石", "精英", "宗师", "传奇")
        const val DEFAULT_MP_CLASSIC_RANK_FALLBACK = "low_garage_auto"
        val MP_CLASSIC_RANK_FALLBACK_POLICIES = linkedMapOf(
            DEFAULT_MP_CLASSIC_RANK_FALLBACK to "自动兜底(推荐)",
            "strict_90" to "严格90%",
            "always" to "主力空油也兜底",
        )
        val MP_CLASSIC_STOP_RULES = linkedMapOf(
            "series_full" to "刷满里程碑即停",
            "none" to "不设分数上限持续刷",
            "target_league" to "达到目标段位即停",
        )
        val ROUND_OPTIONS = linkedMapOf("-1" to "连续刷", "1" to "1 局", "5" to "5 局")
        val MP_ROUND_MODES = ROUND_OPTIONS + ("custom" to "自定义")
        val GAUNTLET_OPTIONS = (1..5).associate { it.toString() to "${it} 券" }

        val VALID_CONFLICT_POLICIES = setOf("stop", "immediate", "30m", "60m")
        fun validConflict(value: String): Boolean {
            if (value in VALID_CONFLICT_POLICIES) return true
            val minutes = value.removeSuffix("m").toIntOrNull() ?: return false
            return minutes > 0 && value == "${minutes}m"
        }
        const val MAX_CUSTOM_ROUNDS = 9999
        const val MAX_TICKET_REFILL_LIMIT = 9999
        const val MAX_BUDGET_MINUTES = 99999
        const val MAX_SPECIAL_STAGE = 99
        const val BLUE_PER_REFILL = 50L

        fun validRounds(n: Int) = n == -1 || n in 1..MAX_CUSTOM_ROUNDS
        private const val DEFAULT_LOOT_ROUNDS = 5

        val SEASON_EVENTS = linkedMapOf("special" to "特殊赛事", "rampage" to "周末爆冲")
        val DAILY_EVENTS = linkedMapOf(
            "cups_all" to "全部开放杯赛（D~S杯）",
            "D" to "D杯", "C" to "C杯", "B" to "B杯", "A" to "A杯", "S" to "S杯",
            "hunt" to "寻车条件", "hunt_rank" to "寻车排名", "condition" to "条件赛", "credits" to "每日金币赛",
        )
        val DAILY_TASK_IDS = listOf("daily_hunt", "daily_condition", "daily_cups", "daily_credits")
        fun dailyCard(event: String): String? = when (event) {
            "hunt", "hunt_rank" -> "daily_hunt"
            "condition" -> "daily_condition"
            "D", "C", "B", "A", "S", "cups_all" -> "daily_cups"
            "credits" -> "daily_credits"
            else -> null
        }

        fun runtimeTaskId(id: String) = when (storageId(id)) {
            "season_rampage", "season_events" -> "season_events"
            in DAILY_TASK_IDS -> "daily_events"
            in MP_TASK_TO_EVENT -> "multiplayer"
            else -> id
        }

        private val HUNT_RANK_OPTIONS = mapOf("1" to "保底 1 局")
        val CONDITION_TARGETS = linkedMapOf("" to "全部", "试驾赛事" to "试驾赛事", "惊艳亮相" to "惊艳亮相")

        internal fun validHuntRank(taskId: String, params: JSONObject): Boolean =
            params.opt("event") != "hunt_rank" || (taskId == "daily_events" &&
                params.opt("mode") in setOf("preview", "race") && params.opt("rounds") == 1 &&
                !params.has("custom_rounds") && !params.has("refill"))

        // Never infer refill eligibility from the existence of a RaceOptions entry.
        internal fun supportsTicketRefill(taskId: String, event: String): Boolean = when (taskId) {
            "daily_events" -> event in DAILY_EVENTS && event != "credits"
            in DAILY_TASK_IDS -> dailyCard(event) == taskId && supportsTicketRefill("daily_events", event)
            "season_events" -> event in SEASON_EVENTS
            "season_rampage" -> event == "rampage"
            else -> false
        }

        internal fun parseBlueRefillLimit(input: String): Int? =
            input.toIntOrNull()?.takeIf { it in 1..MAX_TICKET_REFILL_LIMIT && it.toString() == input }

        // One descriptor supplies the UI, persisted choices, queue and clipboard.
        val RACE_OPTIONS = mapOf(
            "daily_events" to RaceOptions("daily_event", DAILY_EVENTS),
            "season_rampage" to RaceOptions("season_rampage", mapOf("rampage" to "周末爆冲")),
            "season_events" to RaceOptions("season_event", SEASON_EVENTS),
            "gauntlet" to RaceOptions("duel_event", linkedMapOf("ranked" to "已进组进攻")),
            "multiplayer" to RaceOptions("mp_event", linkedMapOf(
                "classic" to "多人上", "trial" to "多人中", "weekend" to WEEKEND_TITLE)),
        ) + DAILY_TASK_IDS.associateWith { id ->
            RaceOptions(id, DAILY_EVENTS.filterKeys { dailyCard(it) == id })
        }

        private val RACE_MODE_KEYS = RACE_OPTIONS.mapValues { it.value.key } +
            MP_SERIES_TASK_IDS.associateWith { it } + ("daily_loot" to "daily_loot")

        const val DEFAULT_FREE_INCLUDE_DAILY = false
        val RETIRED_TASK_IDS = setOf("treasure_hunt")

        fun isTaskRetired(taskId: String): Boolean = taskId in RETIRED_TASK_IDS

        fun resolveFreeRewardTargets(
            includeShop: Boolean,
            includeDaily: Boolean,
            includeClub: Boolean,
            includePass: Boolean,
        ): List<String> = buildList {
            if (includeShop) add("shop")
            if (includeDaily) add("daily_goals")
            if (includeClub) add("club")
            if (includePass) add("pass")
            if (isEmpty()) add("shop")
        }

        fun presetCheckedTaskIds(preset: String): Set<String> = when (preset) {
            "harvest" -> setOf("free_rewards")
            "all_unlocked" -> setOf("free_rewards", "daily_loot")
            "daily" -> setOf("free_rewards", "daily_loot", "daily_hunt")
            "daily_multiplayer" -> setOf(
                "free_rewards", "daily_loot", "daily_hunt",
                "mp_classic", "mp_trial", "mp_weekend",
            )
            else -> emptySet()
        }

        val BUSINESS_TASK_IDS = setOf("free_rewards", "daily_loot") + DAILY_TASK_IDS +
            "season_events" + "season_rampage" + MP_SERIES_TASK_IDS + "gauntlet"

        val ALL_TASK_SLOTS: List<TaskSlot> = listOf(
            TaskSlot("free_rewards", "免费福利", "福利", unlocked = true),
            TaskSlot("daily_loot", "车辆战利品（0票刷金币）", "战利品", unlocked = true),
            TaskSlot("daily_hunt", "寻车赛事", "每日", unlocked = true),
            TaskSlot("daily_condition", "每日条件赛事", "每日", unlocked = true),
            TaskSlot("daily_cups", "杯赛蓝币（D~S杯）", "每日", unlocked = true),
            TaskSlot("daily_credits", "每日金币赛", "每日", unlocked = true),
            TaskSlot("season_events", "赛季特赛", "每日", unlocked = true),
            TaskSlot("mp_classic", "多人上", "多人", unlocked = true),
            TaskSlot("mp_trial", "多人中", "多人", unlocked = true),
            TaskSlot("mp_weekend", WEEKEND_TITLE, "多人", true, subtitle = "每周周末轮换，非开放日自动跳过"),
            TaskSlot("season_rampage", "周末爆冲", "每周", true, subtitle = "周末开放，非开放日自动跳过"),
            TaskSlot("gauntlet", "擂台", "多人", unlocked = true),
            TaskSlot("latency_probe", "延迟与多指校准", "工具", unlocked = true),
            TaskSlot("screen_probe", "页面自检", "工具", unlocked = true),
        )

        internal fun closedOnWeekday(item: QueuedTask, now: Instant): Boolean =
            ((item.taskId == "multiplayer" && item.params.opt("event") == "weekend") ||
                (item.taskId == "season_events" && item.params.opt("event") == "rampage")) &&
                now.atOffset(GauntletDefensePolicy.beijing).dayOfWeek.value < 6

        private fun slotId(taskId: String, params: JSONObject) =
            (params.opt("live_card_id") as? String)?.let { "live:$it" } ?: when (taskId) {
                "season_events" -> if (params.opt("event") == "rampage") "season_rampage" else taskId
                "multiplayer" -> "multiplayer:${params.optString("event")}"
                "daily_events" -> dailyCard(params.optString("event"))?.let { "daily_events:$it" } ?: taskId
                else -> taskId
            }

        fun serializeQueue(items: List<QueuedTask>): String {
            val arr = JSONArray()
            for (item in items) {
                arr.put(
                    JSONObject()
                        .put("task_id", item.taskId)
                        .put("task_instance_id", item.taskInstanceId)
                        .put("rule_version", item.ruleVersion)
                        .put("display_name", item.displayName)
                        .put("params", item.params)
                )
            }
            return arr.toString()
        }

        fun deserializeQueue(raw: String?): List<QueuedTask> {
            if (raw.isNullOrBlank()) return emptyList()
            val out = mutableListOf<QueuedTask>()
            val arr = runCatching { JSONArray(raw) }.getOrNull() ?: return emptyList()
            var migratedWeekend = -1
            for (i in 0 until arr.length()) {
                val obj = arr.optJSONObject(i) ?: continue
                val tid = obj.optString("task_id", "").trim()
                if (tid.isEmpty()) continue
                val params = obj.optJSONObject("params") ?: JSONObject()
                val id = obj.optString("task_instance_id", "").trim()
                    .takeUnless { it.isBlank() || it == "daily_events" } ?: slotId(tid, params)
                val name = obj.optString("display_name", "").lineSequence().first().trim().take(MAX_CUSTOM_TITLE_LEN)
                val lower = tid == "multiplayer" && id == "multiplayer:lower"
                if (lower) params.put("event", "weekend")
                // A saved queue can contain both old cards. Prefer explicit weekend settings.
                if (lower && out.any { it.taskInstanceId == "multiplayer:weekend" }) continue
                if (lower) migratedWeekend = out.size
                if (tid == "multiplayer" && id == "multiplayer:weekend" && migratedWeekend >= 0) {
                    out.removeAt(migratedWeekend)
                    migratedWeekend = -1
                }
                val normalizedId = if (lower) "multiplayer:weekend" else id
                val title = if (normalizedId == "multiplayer:weekend" && name in weekendLabels) WEEKEND_TITLE else name
                out.add(QueuedTask(tid, params, normalizedId, title, obj.optLong("rule_version", 0L)))
            }
            return out
        }
    }

    var gauntletSandbagExperimental: Boolean
        get() = prefs.getBoolean("gauntlet_sandbag_experimental", false)
        set(value) = prefs.edit().putBoolean("gauntlet_sandbag_experimental", value).apply()

    var gauntletLeadSeconds: Int
        get() = (prefs.all["gauntlet_lead_seconds"] as? Int)?.takeIf { it in GauntletDefensePolicy.validLeads }
            ?: GauntletDefensePolicy.DEFAULT_LEAD
        set(value) {
            require(value in GauntletDefensePolicy.validLeads)
            prefs.edit().putInt("gauntlet_lead_seconds", value).apply()
        }

    internal fun card(id: String) = if (id.startsWith("live:")) catalog().firstOrNull { it.slotId == id } else null
    internal fun isClosed(item: QueuedTask, now: Instant): Boolean {
        val liveId = item.params.opt("live_card_id") as? String
        return if (liveId == null) closedOnWeekday(item, now) else card("live:$liveId")?.open(now) != true
    }

    internal fun runtimeId(id: String) = card(id)?.runtimeTaskId ?: runtimeTaskId(id)

    internal fun taskSlots(now: Instant = Instant.now()): List<TaskSlot> {
        val slots = ALL_TASK_SLOTS.filter { it.taskId in BUSINESS_TASK_IDS }
            .map { it.copy(taskId = panelId(it.taskId)) }
        val live = catalog().filter { it.active(now) }.map {
            TaskSlot(it.slotId, it.title, it.category, true, subtitle = it.subtitle, runtimeTaskId = it.runtimeTaskId)
        }
        // Daily presets run before multiplayer. Collapsing manual entries is presentation only.
        val firstSeries = slots.indexOfFirst { it.runtimeTaskId == "multiplayer" }
        return slots.take(firstSeries) + live + slots.drop(firstSeries)
    }

    internal fun raceOptions(id: String): RaceOptions? {
        val live = card(id) ?: return RACE_OPTIONS[storageId(id)]
        return RaceOptions(id, mapOf(live.eventKey to live.title))
    }

    internal fun canRefill(id: String, event: String): Boolean {
        val live = card(id) ?: return supportsTicketRefill(storageId(id), event)
        return live.eventKey == event && supportsTicketRefill(live.runtimeTaskId, event)
    }

    init {
        // A retired selection must not activate a hidden round limit or a saved refill.
        val saved = prefs.all
        if (saved.containsKey("queue_mp_lower")) {
            val migration = prefs.edit().remove("queue_mp_lower")
            if (saved["queue_mp_lower"] == true) migration.putBoolean("queue_mp_weekend", true)
            migration.apply()
        }
        var editor: SharedPreferences.Editor? = null
        for ((task, key) in RACE_MODE_KEYS) {
            val mode = saved["${key}_mode"]
            val flags = listOf("${key}_dryRun", "${task}_dryRun", "${key}_dry_run", "${task}_dry_run")
                .filter { saved[it] == true }
            if (mode != "preview" && !(task == "daily_loot" && mode == "select") &&
                flags.isEmpty() && saved["dryRun"] != true) continue
            val update = editor ?: prefs.edit().also { editor = it }
            flags.forEach { update.remove(it) }
            update.putString("${key}_mode", "race").remove(refillSelectionKey(task))
            if (task in MP_SERIES_TASK_IDS) update.putString("${key}_rounds_mode", "1")
            else update.remove("${key}_rounds")
            if (task == "daily_loot") update.remove("loot_budget_minutes")
        }
        editor?.remove("dryRun")?.apply()
        migrateDaily()
        migrateRampage()
    }

    private fun migrateRampage() {
        if (prefs.all["season_event"] != "rampage" || prefs.contains("queue_season_rampage") ||
            !isTaskChecked("season_events")) return
        val edit = prefs.edit().putBoolean("queue_season_rampage", isTaskChecked("season_events"))
            .putBoolean("queue_season_events", false).putString("season_event", "special")
            .putString("season_rampage", "rampage").putString("season_rampage_mode", "race")
            .putInt("season_rampage_rounds", raceRounds("season_events"))
            .putString("car_slots_season_rampage", seasonEventCarSlotSpec)
        refillChoice("season_events", "rampage")?.let {
            val key = refillLimitKey("season_rampage", "rampage")
            edit.putInt(key, it).putString("$key.budget", blueBudget("season_events", "rampage"))
                .putString(refillSelectionKey("season_rampage"), "rampage")
        }
        if (prefs.all[KEY_SELECTED_TASK] == "season_events") edit.putString(KEY_SELECTED_TASK, "season_rampage")
        for (key in listOf("budget_minutes", "car_keyword", "min_rank")) {
            val value = option("season_events", key)
            if (value.isNotEmpty()) edit.putString("choice.season_rampage.$key", value)
        }
        edit.remove(refillSelectionKey("season_events")).apply()
    }

    private fun migrateDaily() {
        if (prefs.contains("daily_split_v1")) return
        val saved = prefs.all
        if (saved.keys.none { it == "queue_daily_events" || it.startsWith("daily_event") ||
                it.startsWith("overlay_ticket_refill_v1.daily_events.") } &&
            listOf(KEY_SELECTED_TASK, KEY_TASK_ORDER, KEY_HIDDEN_TASKS, KEY_CUSTOM_TASK_TITLES)
                .none { (saved[it] as? String)?.contains("daily_events") == true }) return
        val event = raceEvent("daily_events")
        val target = requireNotNull(dailyCard(event))
        val edit = prefs.edit().putBoolean("daily_split_v1", true)
        if (DAILY_TASK_IDS.none { "queue_$it" in saved }) {
            edit.putBoolean("queue_$target", saved["queue_daily_events"] == true)
        }
        if (target !in saved) {
            edit.putString(target, event)
            (saved["daily_event_rounds"] as? Int)?.takeIf { validRounds(it) }?.let {
                edit.putInt("${target}_rounds", it)
            }
            if (saved["daily_event_mode"] == "race" && saved[refillSelectionKey("daily_events")] == event &&
                saved["daily_event"] == event && supportsTicketRefill(target, event)) {
                edit.putString("${target}_mode", "race").putString(refillSelectionKey(target), event)
            }
        }
        for (key in DAILY_EVENTS.keys) {
            val old = refillLimitKey("daily_events", key)
            val new = refillLimitKey(requireNotNull(dailyCard(key)), key)
            if (new !in saved) (saved[old] as? Int)?.let { edit.putInt(new, it) }
            if ("$new.budget" !in saved) (saved["$old.budget"] as? String)?.let { edit.putString("$new.budget", it) }
        }
        if (saved[KEY_SELECTED_TASK] == "daily_events") edit.putString(KEY_SELECTED_TASK, target)
        for (key in listOf(KEY_TASK_ORDER, KEY_HIDDEN_TASKS, KEY_CUSTOM_TASK_TITLES)) {
            val raw = saved[key] as? String ?: continue
            if ("daily_events" !in raw) continue
            if (key == KEY_CUSTOM_TASK_TITLES) {
                val names = runCatching { JSONObject(raw) }.getOrNull() ?: continue
                if (names.has("daily_events")) edit.putString(key, names.put(target, names.remove("daily_events")).toString())
            } else {
                val ids = runCatching { JSONArray(raw) }.getOrNull() ?: continue
                for (i in 0 until ids.length()) if (ids.opt(i) == "daily_events") ids.put(i, target)
                edit.putString(key, ids.toString())
            }
        }
        edit.remove("queue_daily_events").apply()
    }

    fun isTaskChecked(taskId: String): Boolean = when (taskId) {
        "mp_upper", "mp_middle", "mp_lower", "season_special" -> isTaskChecked(storageId(taskId))
        "free_rewards" -> prefs.getBoolean(KEY_FREE_ENABLED, true)
        "treasure_hunt" -> false
        in MP_TASK_TO_EVENT -> {
            val key = "queue_$taskId"
            if (prefs.contains(key)) {
                prefs.getBoolean(key, false)
            } else if (prefs.getBoolean("queue_multiplayer", false)) {
                multiplayerAllSeries || MP_TASK_TO_EVENT[taskId] == raceEvent("multiplayer")
            } else {
                false
            }
        }
        "daily_events" -> DAILY_TASK_IDS.any { isTaskChecked(it) }
        "multiplayer" -> MP_SERIES_TASK_IDS.any { isTaskChecked(it) }
        in RACE_OPTIONS -> prefs.getBoolean("queue_$taskId", false)
        "daily_loot" -> prefs.getBoolean(KEY_LOOT_ENABLED, false)
        "latency_probe" -> prefs.getBoolean(KEY_LATENCY_ENABLED, false)
        "screen_probe" -> prefs.getBoolean(KEY_PROBE_ENABLED, false)
        else -> card(taskId) != null && prefs.getBoolean("queue_$taskId", false)
    }

    fun setTaskChecked(taskId: String, checked: Boolean) {
        if (taskId != storageId(taskId)) return setTaskChecked(storageId(taskId), checked)
        if (taskId == "daily_events") {
            val id = legacyCard()
            for (card in DAILY_TASK_IDS) setTaskChecked(card, checked && card == id)
            return
        }
        if (taskId == "treasure_hunt") {
            prefs.edit().putBoolean(KEY_HUNT_ENABLED, false).apply()
            return
        }
        if (taskId == "multiplayer") {
            val edit = prefs.edit().putBoolean("queue_multiplayer", checked)
            if (checked) {
                val targetTask = MP_EVENT_TO_TASK[raceEvent("multiplayer")] ?: "mp_classic"
                edit.putBoolean("queue_$targetTask", true)
            } else {
                for (id in MP_SERIES_TASK_IDS) edit.putBoolean("queue_$id", false)
                edit.putBoolean(KEY_MP_ALL_SERIES, false)
            }
            edit.apply()
            return
        }
        val key = when (taskId) {
            "free_rewards" -> KEY_FREE_ENABLED
            in MP_TASK_TO_EVENT -> "queue_$taskId"
            in RACE_OPTIONS -> "queue_$taskId"
            "daily_loot" -> KEY_LOOT_ENABLED
            "latency_probe" -> KEY_LATENCY_ENABLED
            "screen_probe" -> KEY_PROBE_ENABLED
            else -> if (card(taskId) != null) "queue_$taskId" else return
        }
        prefs.edit().putBoolean(key, checked).apply()
    }

    var freeRewardsMode: String
        get() = prefs.getString(KEY_FREE_MODE, "claim") ?: "claim"
        set(value) = prefs.edit().putString(KEY_FREE_MODE, if (value == "inspect") "inspect" else "claim").apply()

    var freeIncludeShop: Boolean
        get() = prefs.getBoolean(KEY_FREE_SHOP, true)
        set(value) = prefs.edit().putBoolean(KEY_FREE_SHOP, value).apply()

    var freeIncludeDaily: Boolean
        get() = prefs.getBoolean(KEY_FREE_DAILY, DEFAULT_FREE_INCLUDE_DAILY)
        set(value) = prefs.edit().putBoolean(KEY_FREE_DAILY, value).apply()

    var freeIncludeClub: Boolean
        get() = prefs.getBoolean(Ma9Application.KEY_INCLUDE_CLUB, false)
        set(value) = prefs.edit().putBoolean(Ma9Application.KEY_INCLUDE_CLUB, value).apply()

    var freeIncludePass: Boolean
        get() = prefs.getBoolean(Ma9Application.KEY_INCLUDE_PASS, false)
        set(value) = prefs.edit().putBoolean(Ma9Application.KEY_INCLUDE_PASS, value).apply()

    var scheduledStartEnabled: Boolean
        get() = prefs.getBoolean("scheduled_start_enabled", false)
        internal set(value) = prefs.edit().putBoolean("scheduled_start_enabled", value).apply()

    var scheduledStartTime: String
        get() = prefs.getString("scheduled_start_time", null) ?: "08:15"
        set(value) {
            require(MaintenanceSchedulePolicy.validTime(value))
            prefs.edit().putString("scheduled_start_time", value).apply()
        }

    private fun ownedFilterKey() = "garage_owned_only." + filesDir?.let { AccountMemoBridge.channel(it) }.orEmpty()

    internal fun onlyOwned(count: Int) = count > 0 && prefs.getBoolean(ownedFilterKey(), true)

    internal fun selectOwnedFilter(enabled: Boolean) {
        prefs.edit().putBoolean(ownedFilterKey(), enabled).apply()
    }

    internal var manualBypassUntil: Long
        get() = prefs.getLong("maintenance_manual_until", 0L)
        set(value) = prefs.edit().putLong("maintenance_manual_until", value).apply()

    var maintenanceReconnectConfirmed: Boolean
        get() = prefs.getBoolean("maintenance_reconnect_confirmed", false)
        set(value) = prefs.edit().putBoolean("maintenance_reconnect_confirmed", value).apply()

    var maintenanceTargetOpenHhmm: String
        get() = prefs.getString("maintenance_target_open_hhmm", null)
            ?.takeIf(MaintenanceSchedulePolicy::validReconnect)
            ?: prefs.getString("maintenance_reconnect_time", null)
                ?.takeIf(MaintenanceSchedulePolicy::validReconnect)
            ?: MaintenanceSchedulePolicy.DEFAULT_TARGET
        set(value) {
            require(MaintenanceSchedulePolicy.validReconnect(value))
            prefs.edit().putString("maintenance_target_open_hhmm", value).apply()
        }

    val maintenanceReconnectTime get() = MaintenanceSchedulePolicy.probeTime(maintenanceTargetOpenHhmm)

    var maintenancePollMinutes: Int
        get() = prefs.getInt("maintenance_poll", 0)
        set(value) {
            require(value in listOf(0, 5, 10))
            prefs.edit().putInt("maintenance_poll", value).apply()
        }

    var customTapeEnabledMap: Map<String, Boolean>
        get() = prefs.getStringSet("custom_event_tapes", emptySet()).orEmpty().associateWith { true }
        set(value) = prefs.edit().putStringSet("custom_event_tapes", value.filterValues { it }.keys.toSet()).apply()

    fun enableTape(id: String, enabled: Boolean) {
        customTapeEnabledMap = customTapeEnabledMap + (id to enabled)
    }

    var maintenanceGuardEnabled: Boolean
        get() = prefs.getBoolean("maintenance_guard_enabled", true)
        set(value) = prefs.edit().putBoolean("maintenance_guard_enabled", value).apply()
    var dailyResetRerunEnabled: Boolean
        get() = prefs.getBoolean("daily_reset_rerun_enabled", true)
        set(value) = prefs.edit().putBoolean("daily_reset_rerun_enabled", value).apply()
    var huntAllOpen: Boolean
        get() = prefs.getBoolean("hunt_all_open", true)
        set(value) = prefs.edit().putBoolean("hunt_all_open", value).apply()
    var idleLootCreditSinkEnabled: Boolean
        get() = prefs.getBoolean("idle_loot_credit_sink", false)
        set(value) = prefs.edit().putBoolean("idle_loot_credit_sink", value).apply()
    var taskSliceMinutes: Int
        get() = MaintenanceSchedulePolicy.slice(prefs.getInt("task_slice_minutes", 0))
        set(value) = prefs.edit().putInt("task_slice_minutes", MaintenanceSchedulePolicy.slice(value)).apply()

    var carPriorityOverridesJson: String
        get() = prefs.getString("car_priority_overrides", null) ?: CarPriorityOverrides().json().toString()
        set(value) {
            AccountMemoBridge.restore(filesDir, JSONObject().put("car_priority_overrides", JSONObject(value)), this)
        }

    internal fun persistPriority(json: String) {
        prefs.edit().putString("car_priority_overrides", json).apply()
    }

    var passFreePerksEnabled: Boolean
        get() = prefs.getBoolean("pass_free_perks_enabled", false)
        set(value) = prefs.edit().putBoolean("pass_free_perks_enabled", value).apply()

    var passFreeFuelEnabled: Boolean
        get() = passFreePerksEnabled
        set(value) { passFreePerksEnabled = value }

    internal fun addPassPerks(task: String, params: JSONObject) {
        if (passFreePerksEnabled && params.opt("mode") == "race" &&
            task in setOf("daily_loot", "daily_events", "multiplayer")) {
            params.put("allow_pass_free_refill", true)
            if (task == "daily_loot" || task == "daily_events" && params.opt("event") != "credits")
                params.put("allow_free_fuel_fast_forward", true)
        }
    }

    /** Opt-in free 1-barrel fuel fast-forward (default OFF). */
    var allowFreeFuelFastForward: Boolean
        get() = prefs.getBoolean(KEY_ALLOW_FREE_FUEL, false)
        set(value) = prefs.edit().putBoolean(KEY_ALLOW_FREE_FUEL, value).apply()

    /** Optional custom car slot range spec (`1-20` or `1-5, 7, 10-12`); blank = automatic. */
    var lootCarSlotSpec: String
        get() = prefs.getString(KEY_LOOT_CAR_SLOTS, "").orEmpty()
        set(value) = prefs.edit().putString(KEY_LOOT_CAR_SLOTS, value.trim().take(160)).apply()

    private fun legacyCard() = requireNotNull(dailyCard(raceEvent("daily_events")))
    private fun group(id: String) = when (id) {
        "daily_events" -> legacyCard().removePrefix("daily_")
        in DAILY_TASK_IDS -> id.removePrefix("daily_")
        else -> id
    }

    var dailyEventCarSlotSpec: String
        get() = carSlotSpecFor(legacyCard())
        set(value) = setCarSlotSpecFor(legacyCard(), value)

    fun option(id: String, key: String) = prefs.getString("choice.${group(id)}.$key", null)
        ?: when (key) {
            "car_keyword" -> card(id)?.priorityCars?.firstOrNull().orEmpty()
            "condition_keyword" -> card(id)?.keyword.orEmpty()
            else -> ""
        }
    fun option(id: String, key: String, value: String) {
        prefs.edit().putString("choice.${group(id)}.$key", value.trim().take(60)).apply()
    }
    private fun JSONObject.addChoices(id: String) {
        option(id, "car_keyword").takeIf { it.isNotBlank() }?.let { put("car_keyword", it) }
        option(id, "min_rank").toIntOrNull()?.takeIf { it > 0 }?.let { put("min_rank", it) }
        if ((id == "daily_hunt" || card(id) != null) && opt("event") == "hunt") {
            option(id, "hunt_strategy").takeIf { it in setOf("finite", "repeat") }?.let { put("hunt_strategy", it) }
            val target = option(id, "hunt_target")
            put("hunt_all_open", huntAllOpen && target.isBlank())
            if (target.isNotBlank()) put("hunt_car", target).put("car_name", target)
        }
        if (opt("mode") == "race") taskBudgetMinutes(id).takeIf { it > 0 }?.let { put("budget_minutes", it) }
    }

    var seasonEventCarSlotSpec: String
        get() = prefs.getString(KEY_SEASON_CAR_SLOTS, "").orEmpty()
        set(value) = prefs.edit().putString(KEY_SEASON_CAR_SLOTS, value.trim().take(160)).apply()

    fun carSlotSpecFor(taskId: String): String = when (taskId) {
        "daily_loot" -> lootCarSlotSpec
        in DAILY_TASK_IDS -> prefs.getString("car_slots_$taskId", null)
            ?: prefs.getString("$KEY_DAILY_CAR_SLOTS.${group(taskId)}", null)
            ?: prefs.getString(KEY_DAILY_CAR_SLOTS, "").orEmpty()
        "daily_events" -> dailyEventCarSlotSpec
        "season_events" -> seasonEventCarSlotSpec
        "mp_weekend" -> mpWeekendCarSlotSpec
        else -> prefs.getString("car_slots_$taskId", "").orEmpty()
    }

    fun setCarSlotSpecFor(taskId: String, spec: String) {
        when (taskId) {
            "daily_loot" -> lootCarSlotSpec = spec
            in DAILY_TASK_IDS -> prefs.edit().putString("car_slots_$taskId", spec.trim().take(160)).apply()
            "daily_events" -> dailyEventCarSlotSpec = spec
            "season_events" -> seasonEventCarSlotSpec = spec
            "mp_weekend" -> mpWeekendCarSlotSpec = spec
            else -> if (taskId == "season_rampage" || card(taskId) != null)
                prefs.edit().putString("car_slots_$taskId", spec.trim().take(160)).apply()
        }
    }

    // ---- UX-2: independent per-series multiplayer state (classic / trial / weekend) ----

    fun mpMode(taskId: String): String {
        require(taskId in MP_TASK_TO_EVENT)
        return "race"
    }

    fun setMpMode(taskId: String, mode: String) {
        require(taskId in MP_TASK_TO_EVENT)
        require(mode == "race" || mode == "preview")
        prefs.edit().putString("${taskId}_mode", "race").apply()
    }

    /** Rounds selection for an MP series: "1", "5", "-1" (use available), or "custom". */
    fun mpRoundsMode(taskId: String): String {
        require(taskId in MP_TASK_TO_EVENT)
        val key = "${taskId}_rounds_mode"
        if (prefs.contains(key)) {
            val saved = prefs.getString(key, "1")
            if (saved in MP_ROUND_MODES) return saved!!
        }
        val legacy = prefs.all["mp_event_rounds"] as? Int
        return if (legacy != null && legacy.toString() in ROUND_OPTIONS) legacy.toString() else "1"
    }

    fun setMpRoundsMode(taskId: String, mode: String) {
        require(taskId in MP_TASK_TO_EVENT)
        val clean = if (mode in MP_ROUND_MODES) mode else "1"
        prefs.edit().putString("${taskId}_rounds_mode", clean).apply()
    }

    fun mpCustomRounds(taskId: String): Int {
        require(taskId in MP_TASK_TO_EVENT)
        return prefs.getInt("${taskId}_custom_rounds", 15).coerceIn(1, MAX_CUSTOM_ROUNDS)
    }

    fun setMpCustomRounds(taskId: String, rounds: Int) {
        require(taskId in MP_TASK_TO_EVENT)
        prefs.edit().putInt("${taskId}_custom_rounds", rounds.coerceIn(1, MAX_CUSTOM_ROUNDS)).apply()
    }

    var mpClassicRankFallbackPolicy: String
        get() = prefs.getString(KEY_MP_CLASSIC_RANK_FALLBACK_POLICY, null)
            ?.takeIf { it in MP_CLASSIC_RANK_FALLBACK_POLICIES } ?: DEFAULT_MP_CLASSIC_RANK_FALLBACK
        set(value) {
            val policy = value.takeIf { it in MP_CLASSIC_RANK_FALLBACK_POLICIES } ?: DEFAULT_MP_CLASSIC_RANK_FALLBACK
            prefs.edit().putString(KEY_MP_CLASSIC_RANK_FALLBACK_POLICY, policy).apply()
        }

    var mpClassicStopRule: String
        get() {
            val saved = prefs.getString(KEY_MP_CLASSIC_STOP_RULE, null)
            if (saved in MP_CLASSIC_STOP_RULES) return saved!!
            return if (prefs.getBoolean(KEY_MP_CONTINUE_AFTER_MILESTONE, false)) "none" else "series_full"
        }
        set(value) {
            val clean = if (value in MP_CLASSIC_STOP_RULES) value else "series_full"
            prefs.edit()
                .putString(KEY_MP_CLASSIC_STOP_RULE, clean)
                .putBoolean(KEY_MP_CONTINUE_AFTER_MILESTONE, clean == "none")
                .apply()
        }

    var mpClassicTargetLeague: String
        get() = prefs.getString(KEY_MP_CLASSIC_TARGET_LEAGUE, "传奇")?.takeIf { it in MP_LEAGUES } ?: "传奇"
        set(value) {
            val clean = if (value in MP_LEAGUES) value else "传奇"
            prefs.edit().putString(KEY_MP_CLASSIC_TARGET_LEAGUE, clean).apply()
        }

    var mpTrialStopAtMilestone: Boolean
        get() = prefs.getBoolean(KEY_MP_TRIAL_STOP_MILESTONE, true)
        set(value) = prefs.edit().putBoolean(KEY_MP_TRIAL_STOP_MILESTONE, value).apply()

    var mpTrialAllowWeakFallback: Boolean
        get() = prefs.getBoolean(KEY_MP_TRIAL_ALLOW_WEAK, false)
        set(value) = prefs.edit().putBoolean(KEY_MP_TRIAL_ALLOW_WEAK, value).apply()

    var mpWeekendStopAtMilestone: Boolean
        get() = prefs.getBoolean(KEY_MP_WEEKEND_STOP_MILESTONE, true)
        set(value) = prefs.edit().putBoolean(KEY_MP_WEEKEND_STOP_MILESTONE, value).apply()

    var mpWeekendCarSlotSpec: String
        get() = prefs.getString(KEY_MP_WEEKEND_CAR_SLOTS, "").orEmpty()
        set(value) = prefs.edit().putString(KEY_MP_WEEKEND_CAR_SLOTS, value.trim().take(160)).apply()

    var treasureHuntMode: String
        get() = prefs.getString(KEY_HUNT_MODE, "run") ?: "run"
        set(value) = prefs.edit().putString(KEY_HUNT_MODE, if (value == "inspect") "inspect" else "run").apply()

    var conditionTarget: String
        get() = prefs.getString("condition_target", "").orEmpty()
        set(value) {
            prefs.edit().putString("condition_target", value.trim().take(60)).apply()
        }

    fun stageFor(id: String) = card(id)?.let {
        prefs.getInt("stage.$id", it.stage).takeIf { n -> n in 0..MAX_SPECIAL_STAGE } ?: 0
    } ?: specialStage

    fun setStageFor(id: String, value: Int) {
        require(value in 0..MAX_SPECIAL_STAGE)
        if (card(id) == null) specialStage = value else prefs.edit().putInt("stage.$id", value).apply()
    }

    fun raceEvent(taskId: String): String {
        val choice = requireNotNull(raceOptions(taskId))
        return prefs.getString(choice.key, null)?.takeIf { it in choice.events } ?: choice.events.keys.first()
    }

    var cupsContinueForPacks: Boolean
        get() = prefs.getBoolean("cups_continue_for_packs", false)
        set(value) = prefs.edit().putBoolean("cups_continue_for_packs", value).apply()

    var dailyCupGrades: Set<String>
        get() {
            val event = raceEvent("daily_cups")
            if (event != "cups_all") return setOf(event)
            val saved = prefs.getStringSet(KEY_CUP_GRADES, null).orEmpty()
            return CUP_GRADES.filterTo(linkedSetOf()) { it in saved }.ifEmpty { CUP_GRADES.toSet() }
        }
        set(value) {
            require(value.isNotEmpty() && CUP_GRADES.containsAll(value))
            val event = value.singleOrNull() ?: "cups_all"
            val edit = prefs.edit().putString("daily_cups", event)
            if (value.size in 2..4) edit.putStringSet(KEY_CUP_GRADES, value.toSet())
            else edit.remove(KEY_CUP_GRADES)
            if (dailyCupGrades != value) edit.putString(refillSelectionKey("daily_cups"), event)
            edit.apply()
        }

    fun selectDailyCupGrade(grade: String) {
        dailyCupGrades = if (grade == "cups_all") CUP_GRADES.toSet() else setOf(grade)
    }

    // A changed subset still has event=cups_all and may even have the same paid limit.
    internal fun validCupSelection(item: QueuedTask): Boolean {
        val p = item.params
        if (p.has("cup_grades") && (item.taskId != "daily_events" || p.has("live_card_id"))) return false
        val subset = runCatching { cupSubset(p) }.getOrNull() ?: return false
        return p.opt("event") != "cups_all" || p.has("live_card_id") || !p.has("ticket_refill") ||
            dailyCupGrades.toList() == subset.ifEmpty { CUP_GRADES }
    }

    fun selectRaceEvent(taskId: String, value: String) {
        val choice = requireNotNull(raceOptions(taskId))
        require(value in choice.events)
        if (taskId == "daily_cups") return selectDailyCupGrade(value)
        val update = prefs.edit().putString(choice.key, value)
        if (taskId == "daily_events") {
            val checked = isTaskChecked(taskId)
            update.apply()
            selectRaceEvent(legacyCard(), value)
            if (checked) setTaskChecked(taskId, value != "hunt_rank")
            return
        }
        val previous = raceEvent(taskId)
        if (previous != value) {
            if (taskId == "daily_hunt" && value == "hunt_rank") {
                update.putBoolean("queue_$taskId", false)
            }
            if (supportsTicketRefill(taskId, value))
                update.putString(refillSelectionKey(taskId), value)
            else update.remove(refillSelectionKey(taskId))
        }
        if (taskId == "multiplayer") {
            update.putBoolean(KEY_MP_ALL_SERIES, false)
            val targetTask = MP_EVENT_TO_TASK[value] ?: "mp_classic"
            for (id in MP_SERIES_TASK_IDS) {
                update.putBoolean("queue_$id", id == targetTask && isTaskChecked("multiplayer"))
            }
        }
        update.apply()
    }

    fun raceMode(taskId: String): String {
        require(raceOptions(taskId) != null)
        return "race"
    }

    val multiplayerAllSeries: Boolean
        get() = prefs.getBoolean(KEY_MP_ALL_SERIES, false)

    internal fun roundOptions(taskId: String): Map<String, String> = when {
        (taskId == "daily_hunt" || card(taskId) != null) && raceEvent(taskId) == "hunt_rank" -> HUNT_RANK_OPTIONS
        taskId == "daily_credits" -> mapOf("1" to "每日 1 局")
        taskId == "gauntlet" -> GAUNTLET_OPTIONS
        else -> ROUND_OPTIONS
    }

    fun raceRounds(taskId: String): Int {
        if (taskId == "daily_events") return raceRounds(legacyCard())
        val key = requireNotNull(raceOptions(taskId)).key + "_rounds"
        if (taskId == "daily_credits" || (taskId == "daily_hunt" || card(taskId) != null) && raceEvent(taskId) == "hunt_rank") return 1
        return (prefs.all[key] as? Int)?.takeIf { validRounds(it) && (taskId != "gauntlet" || it > 0) }
            ?: card(taskId)?.rounds ?: if (taskId in DAILY_TASK_IDS) -1 else 1
    }

    fun selectRaceRounds(taskId: String, rounds: Int) {
        if (taskId == "daily_events") return selectRaceRounds(legacyCard(), rounds)
        require(validRounds(rounds) && (taskId != "gauntlet" || rounds > 0))
        if (taskId == "daily_credits") require(rounds == 1)
        if ((taskId == "daily_hunt" || card(taskId) != null) && raceEvent(taskId) == "hunt_rank") {
            require(rounds == 1)
            return
        }
        val edit = prefs.edit().putInt(requireNotNull(raceOptions(taskId)).key + "_rounds", rounds)
        if (taskId == "multiplayer") {
            val targetTask = MP_EVENT_TO_TASK[raceEvent("multiplayer")] ?: "mp_classic"
            if (rounds.toString() in MP_ROUND_MODES) edit.putString("${targetTask}_rounds_mode", rounds.toString())
            else edit.putString("${targetTask}_rounds_mode", "custom").putInt("${targetTask}_custom_rounds", rounds)
        }
        edit.apply()
    }

    fun selectRaceMode(taskId: String, mode: String, fromTaskPicker: Boolean = false) {
        if (taskId == "daily_events") return selectRaceMode(legacyCard(), mode, fromTaskPicker)
        val key = requireNotNull(raceOptions(taskId)).key
        val event = raceEvent(taskId)
        val update = prefs.edit().putString(key, event)
            .putString(key + "_mode", "race")
        if (taskId == "multiplayer") {
            val targetTask = MP_EVENT_TO_TASK[event] ?: "mp_classic"
            update.putString("${targetTask}_mode", "race")
        }
        if (canRefill(taskId, event)) {
            // Presets and clipboard imports select race mode too. They must not activate a saved preference.
            if (fromTaskPicker && mode == "race") update.putString(refillSelectionKey(taskId), event)
            else update.remove(refillSelectionKey(taskId))
        }
        update.apply()
    }

    private fun refillSelectionKey(taskId: String) = "overlay_ticket_refill_v1.$taskId.selected"
    private fun refillLimitKey(taskId: String, event: String): String {
        // Keep the original all-cups and single-cup keys. Subsets own independent limits and budgets.
        val grades = if (taskId == "daily_cups" && event == "cups_all") dailyCupGrades else emptySet()
        val scope = if (grades.size in 2..4) "cups_all." + grades.joinToString("") else event
        return "overlay_ticket_refill_v1.$taskId.$scope.limit"
    }

    private fun budgetKey(taskId: String, event: String): String {
        val id = if (taskId == "daily_events") dailyCard(event) ?: taskId else taskId
        return refillLimitKey(id, event) + ".budget"
    }

    /** Per-event preference only. Payment approval belongs to the service for each invocation. */
    fun blueBudget(taskId: String, event: String) = prefs.getString(budgetKey(taskId, event), "").orEmpty()
    fun blueBudget(taskId: String, event: String, value: String) {
        prefs.edit().putString(budgetKey(taskId, event), value).apply()
    }

    internal fun ticketRefillLimit(taskId: String, event: String): Int? {
        if (taskId == "daily_events") return dailyCard(event)?.let { ticketRefillLimit(it, event) }
        val count = refillChoice(taskId, event) ?: return null
        val budget = blueBudget(taskId, event)
        if (count == 0 || budget.isEmpty()) return count
        // The payment contract caps one refill at 50. Never round a partial allowance up.
        val affordable = (budget.toLongOrNull() ?: 0L).coerceAtLeast(0L) / BLUE_PER_REFILL
        val cap = if (count == -1) MAX_TICKET_REFILL_LIMIT else count
        return minOf(cap.toLong(), affordable).toInt()
    }

    internal fun refillChoice(taskId: String, event: String): Int? {
        if (!canRefill(taskId, event)) return null
        val key = requireNotNull(raceOptions(taskId)).key
        val saved = prefs.all
        if (saved[key] != event || saved[key + "_mode"] != "race" ||
            saved[refillSelectionKey(taskId)] != event) return null
        return savedRefillLimit(taskId, event, saved)
    }

    internal fun savedRefillLimit(taskId: String, event: String, saved: Map<String, *> = prefs.all): Int? =
        (saved[refillLimitKey(taskId, event)] as? Int)?.takeIf { it in -1..MAX_TICKET_REFILL_LIMIT }

    /** Clipboard data can restore a preference but never enable payment for a queue. */
    internal fun importRefillPreference(taskId: String, event: String, count: Int, budget: String): Boolean {
        if (!canRefill(taskId, event) || event != raceEvent(taskId) || count !in -1..MAX_TICKET_REFILL_LIMIT) return false
        if (budget.isNotEmpty() && (budget.toLongOrNull() ?: -1L) < 0) return false
        val changed = savedRefillLimit(taskId, event) != count || blueBudget(taskId, event) != budget
        val key = refillLimitKey(taskId, event)
        prefs.edit().remove(refillSelectionKey(taskId)).putInt(key, count).putString("$key.budget", budget).apply()
        return changed
    }

    /** null disables, 0 is free only, positive counts cap paid refills, -1 is explicitly unlimited. */
    internal fun selectTicketRefill(taskId: String, event: String, limit: Int?) {
        if (taskId == "daily_events") return selectTicketRefill(legacyCard(), event, limit)
        if (!canRefill(taskId, event) || raceEvent(taskId) != event) return
        val update = prefs.edit()
        val key = refillLimitKey(taskId, event)
        if (limit == null || limit !in -1..MAX_TICKET_REFILL_LIMIT) {
            update.remove(key).remove(refillSelectionKey(taskId))
        } else {
            val eventKey = requireNotNull(raceOptions(taskId)).key
            update.putString(eventKey, event).putString(eventKey + "_mode", "race")
                .putInt(key, limit).putString(refillSelectionKey(taskId), event)
        }
        update.apply()
    }

    /** Build from scratch so a stale detail view cannot copy a race's refill options into recovery. */
    internal fun dailySettlementParams(event: String): JSONObject {
        require(event in setOf("hunt", "D", "C", "B", "A", "S"))
        return JSONObject().put("event", event).put("mode", "settle").put("rounds", 0)
            .put("account_conflict_policy", accountConflictPolicy).put("max_conflict_reconnects", 1)
    }

    private fun ticketBadge(taskId: String): String = when (val limit = ticketRefillLimit(taskId, raceEvent(taskId))) {
        null -> ""
        0 -> " · 仅免费补满"
        -1 -> " · 蓝币不限次"
        else -> " · 蓝币最多 ${limit} 次"
    }

    var specialStage: Int
        get() = prefs.getInt("season_special_stage", 0).takeIf { it in 1..MAX_SPECIAL_STAGE } ?: 0
        set(value) {
            require(value in 0..MAX_SPECIAL_STAGE)
            if (specialStage == value) return
            prefs.edit().putInt("season_special_stage", value).apply()
        }

    fun stageLabel(id: String = "season_events") = stageFor(id).let { if (it == 0) "按断点" else "第 $it 阶段" }

    var dailyLootMode: String
        get() = if (prefs.all[KEY_LOOT_MODE] == "inspect") "inspect" else "race"
        set(value) = prefs.edit().putString(KEY_LOOT_MODE, if (value == "inspect") "inspect" else "race").apply()

    var dailyLootRounds: Int
        get() = (prefs.all[KEY_LOOT_ROUNDS] as? Int)?.takeIf { validRounds(it) } ?: DEFAULT_LOOT_ROUNDS
        set(value) {
            val clean = if (value == -1) -1 else value.coerceIn(1, MAX_CUSTOM_ROUNDS)
            prefs.edit().putInt(KEY_LOOT_ROUNDS, clean).apply()
        }

    var lootBudgetMinutes: Int
        get() = prefs.getInt("loot_budget_minutes", 0).coerceIn(0, MAX_BUDGET_MINUTES)
        set(value) {
            require(value in 0..MAX_BUDGET_MINUTES)
            prefs.edit().putInt("loot_budget_minutes", value).apply()
        }

    internal fun taskBudgetMinutes(id: String): Int = if (id == "daily_loot") lootBudgetMinutes
        else option(storageId(id), "budget_minutes").toIntOrNull()?.coerceIn(0, MAX_BUDGET_MINUTES) ?: 0

    internal fun setTaskBudgetMinutes(id: String, minutes: Int) {
        require(minutes in 0..MAX_BUDGET_MINUTES)
        if (id == "daily_loot") lootBudgetMinutes = minutes
        else option(storageId(id), "budget_minutes", if (minutes == 0) "" else minutes.toString())
    }

    var skipLootCooldown: Boolean
        get() = prefs.getBoolean("loot_skip_cooldown", true)
        set(value) = prefs.edit().putBoolean("loot_skip_cooldown", value).apply()

    var dailyLootAutoNavigate: Boolean
        get() = prefs.getBoolean(KEY_LOOT_AUTONAV, true)
        set(value) = prefs.edit().putBoolean(KEY_LOOT_AUTONAV, value).apply()

    var mpContinueAfterMilestone: Boolean
        get() = mpClassicStopRule == "none"
        set(value) {
            mpClassicStopRule = if (value) "none" else "series_full"
        }

    /** Allow Classic MP to step down to lower leagues when current tier has no fuelled car (default ON). */
    var mpAllowLowerLeagueFallback: Boolean
        get() = prefs.getBoolean(KEY_MP_ALLOW_LOWER_LEAGUE, true)
        set(value) = prefs.edit().putBoolean(KEY_MP_ALLOW_LOWER_LEAGUE, value).apply()

    var latencySamples: Int
        get() = prefs.getInt(KEY_LATENCY_SAMPLES, 12)
        set(value) = prefs.edit().putInt(KEY_LATENCY_SAMPLES, value.coerceIn(6, 40)).apply()

    var panelAlpha: Float
        get() = prefs.getFloat(KEY_PANEL_ALPHA, 0.94f).coerceIn(0.60f, 1.0f)
        set(value) = prefs.edit().putFloat(KEY_PANEL_ALPHA, value.coerceIn(0.60f, 1.0f)).apply()

    var selectedTaskId: String
        get() {
            val raw = prefs.getString(KEY_SELECTED_TASK, "free_rewards") ?: "free_rewards"
            val mapped = if (raw == "multiplayer") (MP_EVENT_TO_TASK[raceEvent("multiplayer")] ?: "mp_classic") else raw
            return panelId(mapped.takeIf { !isTaskRetired(it) } ?: "free_rewards")
        }
        set(value) {
            val mapped = if (value == "multiplayer") (MP_EVENT_TO_TASK[raceEvent("multiplayer")] ?: "mp_classic") else value
            prefs.edit().putString(
                KEY_SELECTED_TASK,
                if (isTaskRetired(mapped)) "free_rewards" else mapped,
            ).apply()
        }

    // ---- UX-1 & F4: flat task ordering, on-demand hiding, and inline custom titles ----

    fun defaultBusinessTaskOrder(): List<String> =
        taskSlots().map { it.taskId }

    fun orderedBusinessTaskIds(): List<String> {
        val canonical = defaultBusinessTaskOrder()
        val allowed = canonical.toSet()
        val raw = prefs.getString(KEY_TASK_ORDER, null)
        val out = LinkedHashSet<String>()
        if (!raw.isNullOrBlank()) {
            runCatching { JSONArray(raw) }.getOrNull()?.let { arr ->
                for (i in 0 until arr.length()) {
                    val id = panelId(arr.optString(i, "").trim())
                    if (id in allowed) out.add(id)
                }
            }
        }
        for (id in canonical) out.add(id)
        return out.toList()
    }

    fun setBusinessTaskOrder(ids: List<String>) {
        val allowed = defaultBusinessTaskOrder().toSet()
        val normalized = LinkedHashSet<String>()
        for (id in ids) {
            if (id == "daily_events") normalized.add(legacyCard())
            else if (panelId(id) in allowed) normalized.add(panelId(id))
        }
        for (id in allowed) normalized.add(id)
        val previous = runCatching { JSONArray(prefs.getString(KEY_TASK_ORDER, "[]")) }.getOrNull()
        if (previous != null) for (i in 0 until previous.length()) {
            val id = previous.optString(i)
            if (id.startsWith("live:")) normalized.add(id)
        }
        prefs.edit().putString(KEY_TASK_ORDER, JSONArray(normalized.toList()).toString()).apply()
    }

    fun resetBusinessTaskOrder() {
        prefs.edit().remove(KEY_TASK_ORDER).apply()
    }

    fun hiddenTaskIds(): Set<String> {
        val allowed = defaultBusinessTaskOrder().toSet()
        val raw = prefs.getString(KEY_HIDDEN_TASKS, null) ?: return emptySet()
        val out = LinkedHashSet<String>()
        runCatching { JSONArray(raw) }.getOrNull()?.let { arr ->
            for (i in 0 until arr.length()) {
                val id = panelId(arr.optString(i, "").trim())
                if (id in allowed || id.startsWith("live:")) out.add(id)
            }
        }
        return out
    }

    fun isTaskHidden(taskId: String): Boolean = panelId(taskId) in hiddenTaskIds()

    fun setTaskHidden(taskId: String, hidden: Boolean) {
        if (taskId != panelId(taskId)) return setTaskHidden(panelId(taskId), hidden)
        val allowed = defaultBusinessTaskOrder().toSet()
        if (taskId !in allowed) return
        val next = hiddenTaskIds().toMutableSet()
        if (hidden) {
            next.add(taskId)
            setTaskChecked(taskId, false)
        } else {
            next.remove(taskId)
        }
        if (next.isEmpty()) {
            prefs.edit().remove(KEY_HIDDEN_TASKS).apply()
        } else {
            prefs.edit().putString(KEY_HIDDEN_TASKS, JSONArray(next.toList()).toString()).apply()
        }
    }

    fun unhideAllTasks() {
        prefs.edit().remove(KEY_HIDDEN_TASKS).apply()
    }

    fun visibleOrderedBusinessTaskIds(): List<String> {
        val hidden = hiddenTaskIds()
        return orderedBusinessTaskIds().filter { it !in hidden }
    }

    fun hiddenOrderedBusinessTaskIds(): List<String> {
        val hidden = hiddenTaskIds()
        return orderedBusinessTaskIds().filter { it in hidden }
    }

    fun customTitlesMap(): Map<String, String> {
        val allowed = defaultBusinessTaskOrder().toSet()
        val raw = prefs.getString(KEY_CUSTOM_TASK_TITLES, null) ?: return emptyMap()
        val obj = runCatching { JSONObject(raw) }.getOrNull() ?: return emptyMap()
        val out = LinkedHashMap<String, String>()
        val keys = obj.keys()
        while (keys.hasNext()) {
            val key = keys.next()
            val k = panelId(key)
            if (k !in allowed && !k.startsWith("live:")) continue
            val v = obj.optString(key, "").trim().take(MAX_CUSTOM_TITLE_LEN)
            if (v.isNotEmpty()) out[k] = v
        }
        return out
    }

    fun customTitleFor(taskId: String): String = customTitlesMap()[panelId(taskId)].orEmpty()

    fun defaultTitleFor(taskId: String): String =
        card(taskId)?.title ?: ALL_TASK_SLOTS.firstOrNull { it.taskId == storageId(taskId) }?.title ?: taskId

    fun displayTitleFor(taskId: String): String =
        customTitleFor(taskId).ifEmpty { defaultTitleFor(taskId) }

    fun setCustomTitle(taskId: String, rawTitle: String) {
        if (taskId != panelId(taskId)) return setCustomTitle(panelId(taskId), rawTitle)
        if (taskId !in defaultBusinessTaskOrder().toSet()) return
        val clean = rawTitle.replace('\n', ' ').replace('\r', ' ').trim().take(MAX_CUSTOM_TITLE_LEN)
        val map = customTitlesMap().toMutableMap()
        if (clean.isEmpty() || clean == defaultTitleFor(taskId)) {
            map.remove(taskId)
        } else {
            map[taskId] = clean
        }
        if (map.isEmpty()) {
            prefs.edit().remove(KEY_CUSTOM_TASK_TITLES).apply()
        } else {
            val obj = JSONObject()
            for ((k, v) in map) obj.put(k, v)
            prefs.edit().putString(KEY_CUSTOM_TASK_TITLES, obj.toString()).apply()
        }
    }

    enum class RewardType(val key: String, val title: String) {
        BLUEPRINT("blueprint", "图纸"), DECAL("decal", "车贴")
    }

    fun preferredReward(type: RewardType): String =
        (prefs.all["mp_reward_${type.key}"] as? String).orEmpty()

    fun setPreferredReward(type: RewardType, id: String) {
        val key = "mp_reward_${type.key}"
        if (id.isEmpty()) prefs.edit().remove(key).apply()
        else if (id.matches(Regex("car_[0-9a-f]{16}"))) prefs.edit().putString(key, id).apply()
    }

    private fun readPoolChoicesObject(): JSONObject {
        val raw = prefs.getString(KEY_MP_REWARD_POOL_CHOICES, null) ?: return JSONObject()
        return runCatching { JSONObject(raw) }.getOrNull() ?: JSONObject()
    }

    fun preferredPoolChoices(poolId: String): List<String> {
        val entry = readPoolChoicesObject().optJSONObject(poolId) ?: return emptyList()
        val out = LinkedHashSet<String>()
        val arr = entry.optJSONArray("cars")
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val id = arr.optString(i, "")
                if (id.matches(Regex("car_[0-9a-f]{16}"))) out.add(id)
            }
        }
        val legacy = entry.optString("car", "")
        if (legacy.matches(Regex("car_[0-9a-f]{16}"))) out.add(legacy)
        return out.toList()
    }

    fun preferredPoolChoice(poolId: String): String =
        preferredPoolChoices(poolId).firstOrNull().orEmpty()

    fun setPreferredPoolChoice(poolId: String, type: RewardType, id: String) {
        if (id.isEmpty()) {
            clearPoolChoices(poolId)
        } else {
            setPreferredPoolChoices(poolId, type, listOf(id))
        }
    }

    fun setPreferredPoolChoices(poolId: String, type: RewardType, ids: List<String>) {
        if (poolId.isBlank()) return
        val clean = LinkedHashSet<String>()
        for (raw in ids) {
            if (raw.matches(Regex("car_[0-9a-f]{16}")) && clean.size < MAX_REWARD_CHOICES) {
                clean.add(raw)
            }
        }
        val root = readPoolChoicesObject()
        if (clean.isEmpty()) {
            root.remove(poolId)
        } else {
            val arr = JSONArray()
            for (cid in clean) arr.put(cid)
            root.put(
                poolId,
                JSONObject()
                    .put("kind", type.key)
                    .put("car", clean.first())
                    .put("cars", arr),
            )
        }
        if (root.length() == 0) {
            prefs.edit().remove(KEY_MP_REWARD_POOL_CHOICES).apply()
        } else {
            prefs.edit().putString(KEY_MP_REWARD_POOL_CHOICES, root.toString()).apply()
        }
    }

    fun togglePreferredPoolChoice(poolId: String, type: RewardType, id: String) {
        if (poolId.isBlank() || !id.matches(Regex("car_[0-9a-f]{16}"))) return
        val current = preferredPoolChoices(poolId).toMutableList()
        if (id in current) {
            current.remove(id)
        } else {
            val existingTotal = preferredRewardList(type).size
            if (existingTotal >= MAX_REWARD_CHOICES) return
            current.add(id)
        }
        setPreferredPoolChoices(poolId, type, current)
    }

    fun clearPoolChoices(poolId: String) {
        if (poolId.isBlank()) return
        val root = readPoolChoicesObject()
        root.remove(poolId)
        if (root.length() == 0) {
            prefs.edit().remove(KEY_MP_REWARD_POOL_CHOICES).apply()
        } else {
            prefs.edit().putString(KEY_MP_REWARD_POOL_CHOICES, root.toString()).apply()
        }
    }

    fun clearAllRewardChoices(type: RewardType) {
        setPreferredReward(type, "")
        val root = readPoolChoicesObject()
        val toRemove = mutableListOf<String>()
        val keys = root.keys()
        while (keys.hasNext()) {
            val k = keys.next()
            if (root.optJSONObject(k)?.optString("kind") == type.key) toRemove.add(k)
        }
        for (k in toRemove) root.remove(k)
        if (root.length() == 0) {
            prefs.edit().remove(KEY_MP_REWARD_POOL_CHOICES).apply()
        } else {
            prefs.edit().putString(KEY_MP_REWARD_POOL_CHOICES, root.toString()).apply()
        }
    }

    fun preferredRewardList(type: RewardType, poolOrder: List<String> = emptyList()): List<String> {
        val out = LinkedHashSet<String>()
        val root = readPoolChoicesObject()
        val visited = HashSet<String>()
        fun collectPool(pid: String) {
            if (!visited.add(pid)) return
            val entry = root.optJSONObject(pid) ?: return
            if (entry.optString("kind") != type.key) return
            val arr = entry.optJSONArray("cars")
            if (arr != null) {
                for (i in 0 until arr.length()) {
                    val id = arr.optString(i, "")
                    if (id.matches(Regex("car_[0-9a-f]{16}")) && out.size < MAX_REWARD_CHOICES) out.add(id)
                }
            }
            val legacy = entry.optString("car", "")
            if (legacy.matches(Regex("car_[0-9a-f]{16}")) && out.size < MAX_REWARD_CHOICES) out.add(legacy)
        }
        for (pid in poolOrder) collectPool(pid)
        val keys = root.keys()
        while (keys.hasNext()) collectPool(keys.next())
        val fallback = preferredReward(type)
        if (fallback.matches(Regex("car_[0-9a-f]{16}")) && out.size < MAX_REWARD_CHOICES) out.add(fallback)
        return out.toList()
    }

    fun rewardChoices(poolOrder: List<String> = emptyList()) = JSONObject().apply {
        for (type in RewardType.values()) {
            val ids = preferredRewardList(type, poolOrder)
            when (ids.size) {
                0 -> Unit
                1 -> put(type.key, ids[0])
                else -> put(type.key, JSONArray(ids))
            }
        }
    }

    /** One source of consent in the sandbox. Never copy this choice into shared presets. */
    internal fun experienceMode(request: String?, exchange: (String) -> String): String {
        fun safe(key: String) = EXPERIENCE_MODES.firstOrNull { it.first == key }?.first ?: "off"
        val saved = exchange(request?.let { safe(it) } ?: "")
        return safe(saved)
    }

    var accountConflictPolicy: String
        get() {
            if (!prefs.contains(KEY_ACCOUNT_CONFLICT_POLICY)) return DEFAULT_CONFLICT_POLICY
            val raw = prefs.all[KEY_ACCOUNT_CONFLICT_POLICY] as? String ?: return "stop"
            return if (validConflict(raw)) raw else "stop"
        }
        set(value) {
            val clean = if (validConflict(value)) value else "stop"
            prefs.edit().putString(KEY_ACCOUNT_CONFLICT_POLICY, clean).apply()
        }

    // Presets own only selection and order. Options and payment authorizations are never imported.
    data class NamedPreset(val name: String, val order: List<String>, val checked: Set<String>)

    fun namedPreset(slot: Int): NamedPreset? {
        require(slot in 1..4)
        val raw = prefs.getString("named_preset.$slot", null) ?: return null
        return runCatching {
            val row = JSONObject(raw)
            fun ids(key: String) = row.getJSONArray(key).let { list ->
                List(list.length()) { panelId(list.getString(it)) }.distinct()
            }
            NamedPreset(row.getString("name"), ids("order"), ids("checked").toSet())
        }.getOrNull()
    }

    fun savePreset(slot: Int, name: String) {
        require(slot in 1..4 && name.isNotBlank())
        val order = orderedBusinessTaskIds()
        val row = JSONObject().put("name", name.trim().take(16)).put("order", JSONArray(order))
            .put("checked", JSONArray(visibleOrderedBusinessTaskIds().filter(::isTaskChecked)))
        prefs.edit().putString("named_preset.$slot", row.toString()).apply()
    }

    fun applyNamedPreset(slot: Int) {
        val preset = namedPreset(slot) ?: return
        val current = defaultBusinessTaskOrder()
        val edit = prefs.edit()
        val order = (preset.order + current).distinct()
        edit.putString(KEY_TASK_ORDER, JSONArray(order).toString())
        edit.putString(KEY_HIDDEN_TASKS, JSONArray((hiddenTaskIds() - preset.checked).toList()).toString())
        for (id in current) {
            val key = when (val stored = storageId(id)) {
                "free_rewards" -> KEY_FREE_ENABLED
                "daily_loot" -> KEY_LOOT_ENABLED
                else -> "queue_$stored"
            }
            edit.putBoolean(key, id in preset.checked)
        }
        edit.apply()
    }

    fun shadowQueue(slot: Int): List<QueuedTask> {
        val preset = namedPreset(slot) ?: return emptyList()
        val available = defaultBusinessTaskOrder().toSet()
        if (!available.containsAll(preset.checked)) return emptyList()
        return buildSelection(preset.order.filter { it in preset.checked }).map { it.snapshot() }
    }

    var detailArrow: Boolean
        get() = prefs.getBoolean("cloud.detail_arrow", false)
        set(value) = prefs.edit().putBoolean("cloud.detail_arrow", value).apply()

    fun favoriteGroup(id: String) = prefs.getInt("favorite_group." + storageId(id), 0).coerceIn(0, 7)
    fun setFavoriteGroup(id: String, group: Int) {
        require(storageId(id) in MP_SERIES_TASK_IDS)
        prefs.edit().putInt("favorite_group." + storageId(id), group.coerceIn(0, 7)).apply()
    }

    fun applyPreset(preset: String) {
        if (preset in setOf("daily", "daily_multiplayer", "harvest", "all_unlocked", "clear")) {
            val edit = prefs.edit()
            for (id in DAILY_TASK_IDS + "season_events" + "season_rampage") edit.remove(refillSelectionKey(id))
            for (card in catalog()) {
                edit.remove(refillSelectionKey(card.slotId))
                edit.putBoolean("queue_${card.slotId}", false)
            }
            edit.apply()
        }
        if (preset in setOf("daily", "daily_multiplayer")) {
            val enabled = presetCheckedTaskIds(preset).toMutableSet()
            catalog().firstOrNull { it.active(Instant.now()) && it.eventKey == "hunt" }?.let {
                enabled.remove("daily_hunt")
                setTaskHidden(it.slotId, false)
                setTaskChecked(it.slotId, true)
            }
            for (slot in ALL_TASK_SLOTS) {
                val on = slot.taskId in enabled
                if (on) setTaskHidden(slot.taskId, false)
                setTaskChecked(slot.taskId, on)
            }
            freeRewardsMode = "claim"
            dailyLootMode = "race"
            dailyLootRounds = -1
            skipLootCooldown = true
            lootBudgetMinutes = 0
            selectRaceEvent("daily_hunt", "hunt")
            selectRaceMode("daily_hunt", "race")
            selectRaceRounds("daily_hunt", -1)
            val mpOn = "mp_classic" in enabled
            for (mpId in MP_SERIES_TASK_IDS) {
                setMpMode(mpId, "race")
                setMpRoundsMode(mpId, "-1")
            }
            mpClassicStopRule = "series_full"
            mpTrialStopAtMilestone = true
            mpWeekendStopAtMilestone = true
            prefs.edit()
                .putString("mp_event", "classic")
                .putString("mp_event_mode", "race")
                .putInt("mp_event_rounds", -1)
                .putBoolean("queue_multiplayer", mpOn)
                .putBoolean(KEY_MP_ALL_SERIES, mpOn)
                .apply()
            return
        }
        if (preset in setOf("harvest", "all_unlocked")) {
            for (id in RACE_OPTIONS.keys) setTaskChecked(id, false)
            for (id in MP_SERIES_TASK_IDS) setTaskChecked(id, false)
        }
        when (preset) {
            "harvest" -> {
                setTaskChecked("free_rewards", true)
                setTaskChecked("treasure_hunt", false)
                setTaskChecked("daily_loot", false)
                setTaskChecked("latency_probe", false)
                setTaskChecked("screen_probe", false)
            }
            "all_unlocked" -> {
                setTaskChecked("free_rewards", true)
                setTaskChecked("treasure_hunt", false)
                setTaskChecked("daily_loot", true)
                setTaskChecked("latency_probe", false)
                setTaskChecked("screen_probe", false)
            }
            "clear" -> {
                setTaskChecked("treasure_hunt", false)
                for (slot in ALL_TASK_SLOTS) {
                    if (slot.unlocked) setTaskChecked(slot.taskId, false)
                }
            }
        }
    }

    fun buildParamsFor(taskId: String): JSONObject = when (taskId) {
        "mp_upper", "mp_middle", "mp_lower", "season_special" -> buildParamsFor(storageId(taskId))
        "free_rewards" -> {
            val targets = JSONArray()
            for (target in resolveFreeRewardTargets(
                includeShop = freeIncludeShop,
                includeDaily = freeIncludeDaily,
                includeClub = freeIncludeClub,
                includePass = freeIncludePass,
            )) {
                targets.put(target)
            }
            JSONObject()
                .put("mode", freeRewardsMode)
                .put("targets", targets)
                .put("include_club", freeIncludeClub)
                .put("include_pass", freeIncludePass)
                .put("account_conflict_policy", accountConflictPolicy)
        }
        "treasure_hunt" -> JSONObject()
            .put("mode", treasureHuntMode)
            .put("account_conflict_policy", accountConflictPolicy)
        in MP_TASK_TO_EVENT -> buildMpSeriesParams(taskId)
        "multiplayer" -> buildMpSeriesParams(MP_EVENT_TO_TASK[raceEvent("multiplayer")] ?: "mp_classic")
        "daily_events" -> buildParamsFor(legacyCard())
        in RACE_OPTIONS, card(taskId)?.slotId -> JSONObject().put("mode", raceMode(taskId)).put("event", raceEvent(taskId))
            .put("rounds", raceRounds(taskId))
            .put("account_conflict_policy", accountConflictPolicy).put("max_conflict_reconnects", 1)
            .apply {
                val live = card(taskId)
                if (live != null) {
                    put("live_card_id", live.id)
                    if (live.runtimeTaskId == "daily_events") put("daily_event", live.eventKey)
                    when (live.category) {
                        "treasure" -> {
                            put("mode", "run")
                            remove("event")
                        }
                        "hunt", "hunt_rank" -> {
                            put("stop_on_finite_done", when (option(taskId, "hunt_strategy")) {
                                "finite" -> true
                                "repeat" -> false
                                else -> live.stopOnFiniteDone
                            })
                            put("hunt_stop_on_finite_done", getBoolean("stop_on_finite_done"))
                            val keyword = option(taskId, "car_keyword")
                            val priorities = if (keyword == live.priorityCars.firstOrNull()) live.priorityCars
                                else listOf(keyword).filter { it.isNotBlank() }
                            if (priorities.isNotEmpty()) {
                                put("priority_cars", JSONArray(priorities))
                                put("preferred_car_keywords", JSONArray(priorities))
                            }
                        }
                        "condition" -> {
                            val keyword = option(taskId, "condition_keyword")
                            put("condition_keyword", keyword)
                            if (keyword.isNotBlank()) put("event_keyword", keyword)
                        }
                    }
                }
                if (taskId == "daily_credits") return@apply
                addChoices(taskId)
                if (taskId == "daily_condition" && opt("event") == "condition" && conditionTarget.isNotEmpty()) {
                    put("event_keyword", conditionTarget)
                }
                if (taskId == "gauntlet") {
                    put("run_limit", raceRounds(taskId).toString())
                    if (gauntletSandbagExperimental) {
                        put("sandbag_mode", true)
                        put("finish_at_three", true)
                    }
                }
                if (taskId == "daily_cups") {
                    val grades = dailyCupGrades
                    if (grades.size in 2..4) put("cup_grades", JSONArray(grades))
                    if (cupsContinueForPacks) put("cups_continue_for_packs", true)
                }
                if (optInt("rounds") !in setOf(1, 5, -1) && taskId != "gauntlet") {
                    put("custom_rounds", getInt("rounds"))
                    put("rounds", -1)
                }
                if (raceEvent(taskId) == "special" && stageFor(taskId) > 0) {
                    put("stage", stageFor(taskId))
                }
                if ((taskId in DAILY_TASK_IDS || runtimeId(taskId) == "season_events" || live != null) && opt("event") != "rank_rewards") {
                    val maxS = if (runtimeId(taskId) == "season_events") 200 else CarSlotRangeParser.DEFAULT_MAX_TOTAL
                    val parsed = CarSlotRangeParser.parse(carSlotSpecFor(taskId), maxSlot = maxS)
                    if (parsed.slots.isNotEmpty()) {
                        put("car_slot_spec", CarSlotRangeParser.formatCompactSpec(parsed.slots))
                        put("car_order", JSONArray(parsed.slots))
                    }
                }
                if (runtimeId(taskId) == "daily_events" && allowFreeFuelFastForward) {
                    put("allow_free_fuel_fast_forward", true)
                }
                if (live?.category == "treasure") return@apply
                val event = getString("event")
                ticketRefillLimit(taskId, event)?.let { limit ->
                    put("ticket_refill", JSONObject().put("event", event)
                        .put("mode", if (limit == 0) "free" else "blue").put("limit", limit))
                }
            }
        "daily_loot" -> JSONObject()
            .put("mode", dailyLootMode)
            .put("rounds", if (dailyLootMode == "race") dailyLootRounds else 1)
            .put("budget_minutes", if (dailyLootMode == "race") lootBudgetMinutes else 0)
            .put("skip_cooldown", skipLootCooldown)
            .put("auto_navigate", dailyLootAutoNavigate)
            .put("account_conflict_policy", accountConflictPolicy)
            .apply {
                addChoices(taskId)
                if (dailyLootMode == "race" && allowFreeFuelFastForward) {
                    put("allow_free_fuel_fast_forward", true)
                }
                val parsed = CarSlotRangeParser.parse(lootCarSlotSpec)
                if (parsed.slots.isNotEmpty()) {
                    put("car_slot_spec", CarSlotRangeParser.formatCompactSpec(parsed.slots))
                    put("car_order", JSONArray(parsed.slots))
                }
            }
        "latency_probe" -> JSONObject().put("samples", latencySamples)
        "screen_probe" -> JSONObject()
        else -> JSONObject()
    }.also {
        addPassPerks(runtimeId(taskId), it)
        if (detailArrow && runtimeId(taskId) in setOf("multiplayer", "daily_events", "season_events", "daily_loot"))
            it.put("car_browse_mode", "detail_arrow")
    }

    private fun buildMpSeriesParams(taskId: String): JSONObject {
        val event = MP_TASK_TO_EVENT.getValue(taskId)
        val roundsMode = mpRoundsMode(taskId)
        val rounds = roundsMode.toIntOrNull() ?: -1
        return JSONObject()
            .put("favorite_group", favoriteGroup(taskId))
            .put("mode", "race")
            .put("event", event)
            .put("rounds", rounds)
            .put("account_conflict_policy", accountConflictPolicy)
            .put("max_conflict_reconnects", 1)
            .apply {
                addChoices(taskId)
                if (roundsMode == "custom") {
                    put("custom_rounds", mpCustomRounds(taskId))
                }
                when (taskId) {
                    "mp_classic" -> {
                        put("allow_lower_league_fallback", mpAllowLowerLeagueFallback)
                        val policy = mpClassicRankFallbackPolicy
                        put("rank_fallback_policy", policy)
                        put("allow_rank_fallback", policy != "strict_90")
                        when (mpClassicStopRule) {
                            "none" -> {
                                put("continue_after_milestone", true)
                                put("stop_rule", "none")
                            }
                            "target_league" -> {
                                put("stop_rule", "target_league")
                                put("stop_target_league", mpClassicTargetLeague)
                            }
                            else -> put("stop_rule", "series_full")
                        }
                        val choices = rewardChoices()
                        if (choices.length() > 0) put("reward_choices", choices)
                    }
                    "mp_trial" -> {
                        if (!mpTrialStopAtMilestone) {
                            put("continue_after_milestone", true)
                        }
                        if (mpTrialAllowWeakFallback) {
                            put("allow_weak_fallback", true)
                        }
                    }
                    "mp_weekend" -> {
                        if (!mpWeekendStopAtMilestone) {
                            put("continue_after_milestone", true)
                        }
                        val parsed = CarSlotRangeParser.parse(mpWeekendCarSlotSpec)
                        if (parsed.slots.isNotEmpty()) {
                            put("car_slot_spec", CarSlotRangeParser.formatCompactSpec(parsed.slots))
                            put("car_order", JSONArray(parsed.slots))
                        }
                    }
                }
            }
    }

    // Daily and multiplayer cards share runtime task ids after queue conversion.
    fun buildBusinessQueue(): List<QueuedTask> =
        buildCheckedQueue().filter { it.taskId in BUSINESS_TASK_IDS || it.taskId in setOf("multiplayer", "daily_events") ||
            it.taskId == "treasure_hunt" && it.params.has("live_card_id") }

    fun buildCheckedQueue(): List<QueuedTask> {
        val businessOrder = visibleOrderedBusinessTaskIds()
        val extraUnlocked = ALL_TASK_SLOTS
            .filter { it.unlocked && it.taskId !in BUSINESS_TASK_IDS }
            .map { it.taskId }
        return buildSelection((businessOrder + extraUnlocked).filter(::isTaskChecked))
    }

    private fun buildSelection(ids: List<String>): List<QueuedTask> {
        val out = mutableListOf<QueuedTask>()
        val titles = customTitlesMap()
        for (taskId in ids) {
            val live = card(taskId)
            if (taskId.startsWith("live:") && live == null) continue
            val item = QueuedTask(runtimeId(taskId), buildParamsFor(taskId),
                displayName = titles[taskId] ?: live?.title.orEmpty())
            out.add(item)
        }
        return out
    }

    fun badgeSummaryFor(taskId: String): String = when (taskId) {
        "mp_upper", "mp_middle", "mp_lower", "season_special" -> badgeSummaryFor(storageId(taskId))
        "free_rewards" -> {
            val modeText = if (freeRewardsMode == "inspect") "巡检" else "领取"
            val parts = mutableListOf<String>()
            if (freeIncludeShop) parts.add("商店")
            if (freeIncludeDaily) parts.add("目标")
            if (freeIncludeClub) parts.add("俱乐部")
            if (freeIncludePass) parts.add("通行证")
            val scope = if (parts.isEmpty()) "商店" else parts.joinToString("+")
            "$modeText · $scope"
        }
        "treasure_hunt" -> if (treasureHuntMode == "inspect") "只读巡检" else "投普通币 3/3"
        in MP_TASK_TO_EVENT -> {
            val rMode = mpRoundsMode(taskId)
            val rLabel = when (rMode) {
                "custom" -> "${mpCustomRounds(taskId)} 局"
                else -> MP_ROUND_MODES[rMode] ?: "1 局"
            }
            val extra = when (taskId) {
                "mp_classic" -> when (mpClassicStopRule) {
                    "none" -> " · 满额续刷"
                    "target_league" -> " · 到${mpClassicTargetLeague}停"
                    else -> " · 刷满即停"
                }
                "mp_trial" -> buildString {
                    if (!mpTrialStopAtMilestone) append(" · 续刷")
                    if (mpTrialAllowWeakFallback) append(" · 弱车兜底")
                }
                "mp_weekend" -> if (!mpWeekendStopAtMilestone) " · 续刷" else " · 刷满即停"
                else -> ""
            }
            "实车 · $rLabel$extra"
        }
        in RACE_OPTIONS, card(taskId)?.slotId -> (card(taskId)?.subtitle?.ifBlank { "赛季活动" }
            ?: if (taskId == "multiplayer" && multiplayerAllSeries) "上、中、右"
            else if (taskId == "daily_cups") cupLabel(dailyCupGrades) + if (cupsContinueForPacks) " · 续刷卡包" else ""
            else requireNotNull(raceOptions(taskId)).events.getValue(raceEvent(taskId))) +
            ticketBadge(taskId) +
            (if (taskId == "daily_condition")
                " · " + (CONDITION_TARGETS[conditionTarget] ?: conditionTarget) else "") +
            (if (raceEvent(taskId) == "special") " · " + stageLabel(taskId) else "") +
            run {
                val options = roundOptions(taskId)
                val n = raceRounds(taskId)
                " · " + (options[n.toString()] ?: if (taskId == "gauntlet") "$n 券" else "$n 局")
            } +
            (if (taskId == "multiplayer" && mpContinueAfterMilestone) " · 满额续刷" else "")
        "daily_loot" -> {
            val m = if (dailyLootMode == "inspect") "只读" else "0票实车"
            val r = if (dailyLootRounds == -1) ROUND_OPTIONS.getValue("-1") else "${dailyLootRounds}局"
            val budget = if (lootBudgetMinutes > 0) " · ${lootBudgetMinutes}分" else ""
            if (dailyLootMode == "race") "$m · $r$budget" else m
        }
        "latency_probe" -> "${latencySamples}帧 · 零触控"
        "screen_probe" -> "单帧诊断"
        else -> "二期锁"
    }
}
