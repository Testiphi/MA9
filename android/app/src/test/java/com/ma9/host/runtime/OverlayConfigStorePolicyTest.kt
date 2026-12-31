package com.ma9.host.runtime

import android.content.SharedPreferences
import com.ma9.host.overlay.OverlayConfigCodec
import com.ma9.host.overlay.OverlayPrefs
import com.ma9.host.runtime.OverlayConfigStore.HomePreset
import com.ma9.host.service.Ma9ForegroundService.StatusSnapshot
import com.ma9.host.ui.HomeTrialLimit
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OverlayConfigStorePolicyTest {
    @Test
    fun trialTimerArmsOnceAndNeverFollowsTheNextRunOrACustomQueue() {
        val run = StatusSnapshot(HostRunState.RUNNING, "multiplayer", "trial", null, "", "", true, 1, 1)
        var starts = 0
        var closes = 0
        fun timer() = HomeTrialLimit("trial", { starts++ }, { closes++ })
        val limit = timer()
        limit(run.copy(state = HostRunState.STOPPED))
        assertEquals(0, starts)
        limit(run)
        limit(run.copy(state = HostRunState.PAUSED))
        limit(run)
        assertEquals(1, starts)
        assertEquals(0, closes)
        limit(run.copy(state = HostRunState.STOPPED))
        limit(run)
        assertFalse(limit.close())
        timer()(run.copy(queueTotal = 2))
        timer()(run.copy(activeTaskLabel = "classic"))
        assertEquals(1, starts)
        assertEquals(3, closes)
    }

    @Test
    fun homeShortcutsIgnoreSavedLootAndCustomRoundsWithoutChangingOverlayOrder() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.applyPreset("clear")
        val order = listOf("daily_loot", "mp_trial", "mp_classic")
        order.forEach { store.setTaskChecked(it, true) }
        store.setBusinessTaskOrder(order)
        store.setMpMode("mp_trial", "race")
        store.setMpRoundsMode("mp_trial", "custom")
        store.setMpCustomRounds("mp_trial", 17)
        store.accountConflictPolicy = "stop"
        val saved = OverlayConfigStore.serializeQueue(store.buildCheckedQueue())
        fun checkTask(preset: HomePreset, id: String, event: String?, rounds: Int, limit: Long = 0) {
            val task = store.homeTask(preset)
            assertEquals(id, task.taskId)
            assertEquals("race", task.params.getString("mode"))
            assertEquals(event, task.params.opt("event"))
            assertEquals(rounds, task.params.getInt("rounds"))
            assertEquals(limit, preset.limitMs)
            assertEquals("stop", task.params.getString("account_conflict_policy"))
            assertFalse(task.params.has("custom_rounds"))
            assertFalse(task.params.has("scope"))
        }
        checkTask(HomePreset.TRIAL_TWO_HOURS, "multiplayer", "trial", -1, 7_200_000L)
        checkTask(HomePreset.LOOT, "daily_loot", null, 5)
        assertEquals(120, store.homeTask(HomePreset.TRIAL_TWO_HOURS).params.getInt("budget_minutes"))
        checkTask(HomePreset.TRIAL_ONE, "multiplayer", "trial", 1)
        checkTask(HomePreset.CLASSIC_ONE, "multiplayer", "classic", 1)
        assertEquals(saved, OverlayConfigStore.serializeQueue(store.buildCheckedQueue()))
    }

    @Test
    fun experienceModeRequiresExplicitLocalOptInAndUsesTheSavedChoice() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        var saved = "off"
        fun exchange(key: String): String {
            if (key.isNotEmpty()) saved = key
            return saved
        }
        assertEquals("off", store.experienceMode(null, ::exchange))
        for (mode in listOf("abnormal", "both", "off")) {
            assertEquals(mode, store.experienceMode(mode, ::exchange))
            assertEquals(mode, OverlayConfigStore(prefs).experienceMode(null, ::exchange))
        }
        assertEquals("off", store.experienceMode("unknown", ::exchange))
        assertEquals("off", store.experienceMode(null) { "invalid" })
        assertEquals("off", store.experienceMode("both") { "off" })
        assertTrue(prefs.all.isEmpty())
    }

    internal class InMemorySharedPreferences(
        initial: Map<String, Any?> = emptyMap(),
    ) : SharedPreferences {
        private val data = initial.toMutableMap()

        override fun getAll(): MutableMap<String, *> = data.toMutableMap()
        override fun getString(key: String?, defValue: String?): String? =
            (data[key] as? String) ?: defValue
        @Suppress("UNCHECKED_CAST")
        override fun getStringSet(key: String?, defValues: MutableSet<String>?): MutableSet<String>? =
            (data[key] as? Set<String>)?.toMutableSet() ?: defValues
        override fun getInt(key: String?, defValue: Int): Int =
            (data[key] as? Int) ?: defValue
        override fun getLong(key: String?, defValue: Long): Long =
            (data[key] as? Long) ?: defValue
        override fun getFloat(key: String?, defValue: Float): Float =
            (data[key] as? Float) ?: defValue
        override fun getBoolean(key: String?, defValue: Boolean): Boolean =
            (data[key] as? Boolean) ?: defValue
        override fun contains(key: String?): Boolean = data.containsKey(key)
        override fun registerOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) = Unit
        override fun unregisterOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) = Unit

        override fun edit(): SharedPreferences.Editor = object : SharedPreferences.Editor {
            private val pending = mutableMapOf<String, Any?>()
            private val removals = mutableSetOf<String>()
            private var clearAll = false

            override fun putString(key: String?, value: String?) = apply { if (key != null) pending[key] = value }
            override fun putStringSet(key: String?, values: MutableSet<String>?) = apply { if (key != null) pending[key] = values?.toSet() }
            override fun putInt(key: String?, value: Int) = apply { if (key != null) pending[key] = value }
            override fun putLong(key: String?, value: Long) = apply { if (key != null) pending[key] = value }
            override fun putFloat(key: String?, value: Float) = apply { if (key != null) pending[key] = value }
            override fun putBoolean(key: String?, value: Boolean) = apply { if (key != null) pending[key] = value }
            override fun remove(key: String?) = apply { if (key != null) removals.add(key) }
            override fun clear() = apply { clearAll = true }
            override fun commit(): Boolean {
                apply()
                return true
            }
            override fun apply() {
                if (clearAll) data.clear()
                for (k in removals) data.remove(k)
                for ((k, v) in pending) {
                    if (v == null) data.remove(k) else data[k] = v
                }
            }
        }
    }

    @Test
    fun eachMultiplayerSeriesSurvivesBusinessQueueFiltering() {
        val cards = OverlayConfigStore.ALL_TASK_SLOTS.filter { it.runtimeTaskId == "multiplayer" }
        assertEquals(listOf("mp_classic", "mp_trial", "mp_weekend"), cards.map { it.taskId })
        assertEquals(listOf("多人上", "多人中", "周末对决"), cards.map { it.title })
        assertTrue(cards.all { it.category == "多人" && it.unlocked })
        for (series in cards.map { it.taskId }) {
            val store = OverlayConfigStore(InMemorySharedPreferences())
            OverlayConfigStore.ALL_TASK_SLOTS.forEach { store.setTaskChecked(it.taskId, it.taskId == series) }
            val queue = store.buildBusinessQueue()
            assertEquals(series, listOf("multiplayer"), queue.map { it.taskId })
        }
    }

    @Test
    fun treasureHuntIsCompletelyRemovedFromSlotsBusinessQueueAndPresets() {
        val slotIds = OverlayConfigStore.ALL_TASK_SLOTS.map { it.taskId }
        assertFalse("treasure_hunt must not appear in ALL_TASK_SLOTS", "treasure_hunt" in slotIds)
        assertFalse("treasure_hunt must not appear in BUSINESS_TASK_IDS", "treasure_hunt" in OverlayConfigStore.BUSINESS_TASK_IDS)
        assertTrue(OverlayConfigStore.isTaskRetired("treasure_hunt"))
        assertFalse(OverlayConfigStore.isTaskRetired("free_rewards"))

        val harvest = OverlayConfigStore.presetCheckedTaskIds("harvest")
        assertTrue("free_rewards" in harvest)
        assertFalse("treasure_hunt" in harvest)

        val allUnlocked = OverlayConfigStore.presetCheckedTaskIds("all_unlocked")
        assertTrue("free_rewards" in allUnlocked)
        assertTrue("daily_loot" in allUnlocked)
        assertFalse("treasure_hunt" in allUnlocked)
    }

    @Test
    fun legacySharedPreferencesCannotReEnableTreasureHuntOrDailyGoalsByDefault() {
        val prefs = InMemorySharedPreferences(
            mapOf(
                "queue_treasure_hunt_enabled" to true,
                "overlay_selected_task" to "treasure_hunt",
            ),
        )
        val store = OverlayConfigStore(prefs)

        // Legacy flag in SharedPreferences MUST still yield false!
        assertFalse(store.isTaskChecked("treasure_hunt"))
        assertEquals("free_rewards", store.selectedTaskId)

        // Attempting to check treasure_hunt or apply presets must keep it false
        store.setTaskChecked("treasure_hunt", true)
        assertFalse(store.isTaskChecked("treasure_hunt"))

        store.applyPreset("harvest")
        assertTrue(store.isTaskChecked("free_rewards"))
        assertFalse(store.isTaskChecked("treasure_hunt"))
        assertFalse(store.isTaskChecked("daily_loot"))

        store.applyPreset("all_unlocked")
        assertTrue(store.isTaskChecked("free_rewards"))
        assertTrue(store.isTaskChecked("daily_loot"))
        assertFalse(store.isTaskChecked("treasure_hunt"))

        // Fresh default: shop=true, daily=false
        assertTrue(store.freeIncludeShop)
        assertFalse(store.freeIncludeDaily)
        assertEquals("领取 · 商店", store.badgeSummaryFor("free_rewards"))

        // Blank fallback summary also defaults strictly to 商店
        store.freeIncludeShop = false
        store.freeIncludeDaily = false
        assertEquals("领取 · 商店", store.badgeSummaryFor("free_rewards"))
    }

    @Test
    fun racePresetsQueueDailyThenAllMultiplayerSeriesInOrder() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.applyPreset("daily")
        val daily = store.buildCheckedQueue()
        assertEquals(listOf("free_rewards", "daily_loot", "daily_events"), daily.map { it.taskId })
        assertEquals("hunt", daily.last().params.getString("event"))
        assertEquals(-1, daily.last().params.getInt("rounds"))
        store.applyPreset("daily_multiplayer")
        val full = store.buildCheckedQueue().drop(daily.size)
        assertEquals(listOf("classic", "trial", "weekend"), full.map { it.params.getString("event") })
        assertTrue(full.all { it.taskId == "multiplayer" && it.params.getInt("rounds") == -1 })
        assertFalse(full.any { it.params.optBoolean("continue_after_milestone") })
        store.selectRaceEvent("multiplayer", "trial")
        assertEquals("race", store.buildCheckedQueue().last().params.getString("mode"))
        assertEquals("trial", store.buildCheckedQueue().last().params.getString("event"))
    }

    @Test
    fun freeRewardsDefaultsToShopOnlyAndFallsBackToShopOnlyWhenBlank() {
        assertFalse(OverlayConfigStore.DEFAULT_FREE_INCLUDE_DAILY)

        assertEquals(
            listOf("shop"),
            OverlayConfigStore.resolveFreeRewardTargets(
                includeShop = true,
                includeDaily = OverlayConfigStore.DEFAULT_FREE_INCLUDE_DAILY,
                includeClub = false,
                includePass = false,
            ),
        )

        assertEquals(
            listOf("shop"),
            OverlayConfigStore.resolveFreeRewardTargets(
                includeShop = false,
                includeDaily = false,
                includeClub = false,
                includePass = false,
            ),
        )

        assertEquals(
            listOf("shop", "daily_goals", "club", "pass"),
            OverlayConfigStore.resolveFreeRewardTargets(
                includeShop = true,
                includeDaily = true,
                includeClub = true,
                includePass = true,
            ),
        )
    }

    @Test fun continuousPreferencesHaveSafeDefaultsAndPersistIntermediateValues() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        val ui = com.ma9.host.overlay.OverlayPrefs(prefs)
        assertEquals(0, ui.restSeconds)
        for (n in 60..100) {
            store.panelAlpha = n / 100f
            assertEquals(n, Math.round(store.panelAlpha * 100))
        }
        for (n in listOf(0, 10, 17, 56, 60)) {
            ui.lowBatteryStopPct = n
            assertEquals(n, ui.lowBatteryStopPct)
        }
        ui.restSeconds = 343
        assertEquals(300, ui.restSeconds)
        ui.accountConflictPolicy = "17m"
        assertEquals("17m", store.buildParamsFor("daily_loot").getString("account_conflict_policy"))
        for (bad in listOf("0m", "-1m", "1.2m", "x", "999999999999999m")) {
            ui.accountConflictPolicy = bad
            assertEquals("stop", ui.accountConflictPolicy)
        }
    }

    @Test fun dailyGroupsInheritOldOrderUntilEditedAndKeepCustomIntent() {
        val prefs = InMemorySharedPreferences(mapOf("car_slots_daily_events" to "3,5"))
        val store = OverlayConfigStore(prefs)
        val id = "daily_events"
        store.pickLive(id, "hunt")
        store.selectRaceRounds(id, 71)
        store.setCarSlotSpecFor(id, "7")
        store.option(id, "car_keyword", "LEAF")
        store.option(id, "min_rank", "3201")
        store.option(id, "hunt_strategy", "finite")
        store.selectRaceEvent(id, "D")
        assertEquals("3,5", store.carSlotSpecFor(id))
        store.setCarSlotSpecFor(id, "2")
        store.selectRaceEvent(id, "cups_all")
        assertEquals("2", store.carSlotSpecFor(id))
        store.selectRaceEvent(id, "condition")
        store.conditionTarget = "冬至庆典"
        store.option(id, "budget_minutes", "47")
        val params = store.buildParamsFor(id)
        assertEquals("冬至庆典", params.getString("event_keyword"))
        assertEquals("race", params.getString("mode"))
        assertEquals(47, params.getInt("budget_minutes"))
        assertFalse(params.has("custom_rounds"))
        assertEquals(71, store.raceRounds("daily_hunt"))
        assertEquals(-1, params.getInt("rounds"))
        for (key in listOf("min_rank", "car_keyword", "hunt_strategy")) assertFalse(params.has(key))
        store.selectRaceEvent(id, "hunt")
        val hunt = OverlayConfigStore(prefs).buildParamsFor(id)
        assertEquals("7", hunt.getString("car_slot_spec"))
        assertEquals(3201, hunt.getInt("min_rank"))
        assertEquals("LEAF", hunt.getString("car_keyword"))
        assertEquals("finite", hunt.getString("hunt_strategy"))
        assertFalse(hunt.has("event_keyword"))
        assertFalse(hunt.has("budget_minutes"))
    }

    @Test fun blueBudgetOnlyReducesConfirmedLimitAndIsEventScoped() {
        val id = "season_events"
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.pickLive(id, "special")
        store.selectTicketRefill(id, "special", -1)
        store.selectRaceRounds(id, 999)
        store.specialStage = 30
        assertTrue(runCatching { store.specialStage = 100 }.isFailure)
        for ((budget, limit) in mapOf("" to -1, "49" to 0, "127" to 2, "oops" to 0, "50" to 1)) {
            store.blueBudget(id, "special", budget)
            val params = store.buildParamsFor(id)
            assertEquals(30, params.getInt("stage"))
            assertEquals(999, params.getInt("custom_rounds"))
            assertEquals(limit, TicketRefillPolicy.request(id, params)!!.limit)
        }
        store.selectRaceEvent(id, "rampage")
        assertFalse(store.buildParamsFor(id).has("ticket_refill"))
        store.selectRaceEvent(id, "special")
        assertEquals(1, store.ticketRefillLimit(id, "special"))
        store.selectTicketRefill(id, "special", 2)
        store.blueBudget(id, "special", "300")
        assertEquals(2, store.ticketRefillLimit(id, "special"))
    }

    private fun OverlayConfigStore.pickLive(taskId: String, event: String) {
        selectRaceEvent(taskId, event)
        selectRaceMode(taskId, "race", fromTaskPicker = true)
    }

    @Test
    fun conditionEventsRotateByDefaultAndNeverCarryARefillOrFilterToAnotherMode() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        val id = "daily_events"
        store.pickLive(id, "condition")
        assertEquals(-1, store.raceRounds(id))
        assertFalse(store.buildParamsFor(id).has("event_keyword"))
        store.selectTicketRefill(id, "condition", 3)
        for (selection in listOf("试驾赛事", "惊艳亮相")) {
            store.conditionTarget = selection
            val params = OverlayConfigStore(prefs).buildParamsFor(id)
            assertEquals(selection, params.getString("event_keyword"))
            assertEquals(3, params.getJSONObject("ticket_refill").getInt("limit"))
        }
        store.pickLive(id, "hunt")
        assertFalse(store.buildParamsFor(id).has("event_keyword"))
        store.conditionTarget = ""
        store.pickLive(id, "condition")
        store.selectRaceRounds(id, 5)
        assertEquals(5, store.buildParamsFor(id).getInt("rounds"))
        assertFalse(store.buildParamsFor(id).has("event_keyword"))
    }

    @Test
    fun ticketRefillsDefaultOffAndNeverReadLegacySettings() {
        val prefs = InMemorySharedPreferences(mapOf(
            "refill" to true, "refill_limit" to -1, "ticket_refill" to "blue",
            "daily_event_refill" to true, "season_event_refill" to true,
        ))
        val store = OverlayConfigStore(prefs)
        for ((task, events) in mapOf(
            "daily_events" to listOf("D", "C", "B", "A", "S", "hunt", "condition"),
            "season_events" to listOf("special", "rampage"),
        )) {
            for (event in events) {
                store.pickLive(task, event)
                val params = store.buildParamsFor(task)
                assertFalse(params.has("refill"))
                assertFalse(params.has("ticket_refill"))
                assertEquals(null, store.ticketRefillLimit(task, event))
            }
        }
    }

    @Test
    fun refillCapableEventsKeepIndependentLimitsAndOnlyEmitOnTheLiveSelection() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        val byTask = mapOf(
            "daily_events" to mapOf("D" to 1, "C" to 2, "B" to 3, "A" to 4, "S" to 99, "hunt" to 0),
            "season_events" to mapOf("special" to 7, "rampage" to 8),
        )
        for ((task, events) in byTask) for ((event, limit) in events) {
            store.pickLive(task, event)
            store.selectTicketRefill(task, event, limit)
            assertEquals(limit, OverlayConfigStore(prefs).ticketRefillLimit(task, event))
        }
        val restored = OverlayConfigStore(prefs)
        for ((task, events) in byTask) for ((event, limit) in events) {
            restored.selectRaceEvent(task, event)
            assertEquals("race", restored.raceMode(task))
            assertEquals(limit, restored.ticketRefillLimit(task, event))
            restored.selectRaceMode(task, "preview")
            assertFalse(restored.buildParamsFor(task).has("ticket_refill"))
            assertEquals("race", restored.raceMode(task))
            restored.selectRaceMode(task, "race", fromTaskPicker = true)
            val params = restored.buildParamsFor(task)
            val refill = params.getJSONObject("ticket_refill")
            assertEquals(3, refill.length())
            assertEquals(event, refill.getString("event"))
            assertEquals(if (limit == 0) "free" else "blue", refill.getString("mode"))
            assertEquals(limit, refill.get("limit"))
            assertFalse(params.has("refill"))
            events.keys.filter { it != event && OverlayConfigStore.dailyCard(it) == OverlayConfigStore.dailyCard(event) }
                .forEach { assertEquals(null, restored.ticketRefillLimit(task, it)) }
        }
    }

    @Test
    fun wrongEventAndOtherTaskTypesCannotAcquireTicketRefills() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.pickLive("daily_events", "hunt")
        store.selectTicketRefill("daily_events", "D", -1)
        store.selectTicketRefill("daily_events", "special", -1)
        assertFalse(store.buildParamsFor("daily_events").has("ticket_refill"))
        store.pickLive("daily_events", "D")
        assertFalse(store.buildParamsFor("daily_events").has("ticket_refill"))
        store.pickLive("season_events", "special")
        store.selectTicketRefill("season_events", "D", 99)
        assertFalse(store.buildParamsFor("season_events").has("ticket_refill"))
        store.dailyLootMode = "race"
        for ((task, event) in listOf("multiplayer" to "classic", "multiplayer" to "trial",
            "multiplayer" to "weekend", "gauntlet" to "ranked", "gauntlet" to "qualifier",
            "daily_loot" to "loot", "free_rewards" to "shop", "other" to "D")) {
            if (event in OverlayConfigStore.RACE_OPTIONS[task]?.events.orEmpty()) store.pickLive(task, event)
            store.selectTicketRefill(task, event, 1)
            assertFalse(store.buildParamsFor(task).has("ticket_refill"))
        }
    }

    @Test
    fun customPaidCountRejectsZeroUnlimitedAndMalformedInputWithoutKeepingOldLimit() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.pickLive("daily_events", "C")
        for (n in 1..9999) assertEquals(n, OverlayConfigStore.parseBlueRefillLimit(n.toString()))
        for (raw in listOf("", "0", "01", "-1", "-5", "10000", "999999999999", "2.5", " 3", "+4", "1 次", "２")) {
            store.selectTicketRefill("daily_events", "C", 8)
            val value = OverlayConfigStore.parseBlueRefillLimit(raw)
            assertEquals(null, value)
            store.selectTicketRefill("daily_events", "C", value)
            assertFalse(store.buildParamsFor("daily_events").has("ticket_refill"))
        }
        for (limit in listOf(-2, 10000, Int.MAX_VALUE)) {
            store.selectTicketRefill("daily_events", "C", limit)
            assertFalse(store.buildParamsFor("daily_events").has("ticket_refill"))
        }
    }

    @Test
    fun presetsImportModeAndSettlementDoNotInheritSavedRefills() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        for (preset in listOf("daily", "daily_multiplayer", "harvest", "all_unlocked", "clear")) {
            store.pickLive("daily_events", "hunt")
            store.selectTicketRefill("daily_events", "hunt", -1)
            store.pickLive("season_events", "special")
            store.selectTicketRefill("season_events", "special", 3)
            store.applyPreset(preset)
            assertTrue(store.buildCheckedQueue().none { it.params.has("ticket_refill") })
            for (task in listOf("daily_events", "season_events")) {
                assertFalse(OverlayConfigStore(prefs).buildParamsFor(task).has("ticket_refill"))
            }
        }
        store.pickLive("daily_events", "hunt")
        assertEquals(-1, store.ticketRefillLimit("daily_events", "hunt"))
        val recovery = store.dailySettlementParams("hunt")
        assertEquals(0, recovery.getInt("rounds"))
        assertEquals("settle", recovery.getString("mode"))
        assertFalse(recovery.has("ticket_refill"))
        // The clipboard codec sets the mode even if the event itself didn't change.
        store.selectRaceMode("daily_events", "race")
        assertFalse(store.buildParamsFor("daily_events").has("ticket_refill"))
        store.pickLive("season_events", "special")
        store.specialStage = 2
        assertEquals("race", store.raceMode("season_events"))
        assertEquals(3, store.buildParamsFor("season_events").getJSONObject("ticket_refill").getInt("limit"))
    }

    @Test
    fun explicitQueueSnapshotIsBoundToEachEventAndNotConsumedByRepeatedUiReads() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.applyPreset("clear")
        store.setTaskChecked("daily_events", true)
        store.setTaskChecked("season_events", true)
        store.pickLive("daily_events", "A")
        store.selectTicketRefill("daily_events", "A", 0)
        store.pickLive("season_events", "rampage")
        store.selectTicketRefill("season_events", "rampage", 12)
        repeat(3) {
            val snapshot = OverlayConfigStore.deserializeQueue(OverlayConfigStore.serializeQueue(store.buildCheckedQueue()))
            assertEquals(2, snapshot.size)
            for (task in snapshot) {
                val refill = task.params.getJSONObject("ticket_refill")
                assertEquals(task.params.getString("event"), refill.getString("event"))
                assertEquals(if (task.taskId == "daily_events") 0 else 12, refill.getInt("limit"))
                refill.put("limit", -1)
            }
        }
        store.selectTicketRefill("daily_events", "A", null)
        assertFalse(store.buildParamsFor("daily_events").has("ticket_refill"))
        assertEquals(12, store.ticketRefillLimit("season_events", "rampage"))
        store.selectRaceMode("season_events", "preview", fromTaskPicker = true)
        assertTrue(store.buildCheckedQueue().none { it.params.has("ticket_refill") })
    }

    @Test
    fun corruptStoredLimitOrMismatchedSelectionCannotTriggerPaidMode() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        store.pickLive("daily_events", "S")
        store.selectTicketRefill("daily_events", "S", 9)
        val saved = prefs.all
        val limitKey = saved.keys.single { it.endsWith(".limit") }
        val selectionKey = saved.keys.single { it.endsWith(".selected") }
        for (invalid in listOf("9", 9L, true, -2, 10000)) {
            val broken = OverlayConfigStore(InMemorySharedPreferences(saved + (limitKey to invalid)))
            assertFalse(broken.buildParamsFor("daily_events").has("ticket_refill"))
        }
        prefs.edit().putString(selectionKey, "hunt").apply()
        assertFalse(store.buildParamsFor("daily_events").has("ticket_refill"))
    }

    @Test
    fun explicitOffPersistsAndNoOtherEventLosesItsSavedChoice() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        store.pickLive("season_events", "special")
        store.selectTicketRefill("season_events", "special", 1)
        store.pickLive("season_events", "rampage")
        store.selectTicketRefill("season_events", "rampage", -1)
        assertTrue("蓝币不限次" in store.badgeSummaryFor("season_events"))
        store.selectTicketRefill("season_events", "rampage", null)
        val restored = OverlayConfigStore(prefs)
        assertFalse(restored.buildParamsFor("season_events").has("ticket_refill"))
        restored.pickLive("season_events", "special")
        assertEquals(1, restored.ticketRefillLimit("season_events", "special"))
        restored.pickLive("season_events", "rampage")
        assertEquals(null, restored.ticketRefillLimit("season_events", "rampage"))
    }

    @Test
    fun freeFuelFastForwardDefaultsOffAndRequiresExplicitOptInOnlyForLiveDailyRuns() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        assertFalse(store.allowFreeFuelFastForward)
        store.dailyLootMode = "race"
        store.pickLive("daily_events", "hunt")
        assertFalse(store.buildParamsFor("daily_loot").has("allow_free_fuel_fast_forward"))
        assertFalse(store.buildParamsFor("daily_events").has("allow_free_fuel_fast_forward"))

        store.allowFreeFuelFastForward = true
        assertTrue(store.buildParamsFor("daily_loot").optBoolean("allow_free_fuel_fast_forward", false))
        assertTrue(store.buildParamsFor("daily_events").optBoolean("allow_free_fuel_fast_forward", false))
        assertFalse(store.buildParamsFor("free_rewards").has("allow_free_fuel_fast_forward"))

        store.dailyLootMode = "inspect"
        assertFalse(store.buildParamsFor("daily_loot").has("allow_free_fuel_fast_forward"))
        assertFalse(store.dailySettlementParams("hunt").has("allow_free_fuel_fast_forward"))
    }

    @Test fun freshAndRetiredModesUseLiveDefaultsWithoutReactivatingRefills() {
        val legacy = mapOf(
            "daily_loot_mode" to "select", "daily_loot_rounds" to 999, "loot_budget_minutes" to 3,
            "daily_event_mode" to "preview", "daily_event_rounds" to 1, "daily_event" to "hunt",
            "overlay_ticket_refill_v1.daily_events.selected" to "hunt",
            "overlay_ticket_refill_v1.daily_events.hunt.limit" to -1,
            "mp_event_mode" to "preview", "mp_trial_mode" to "preview", "mp_trial_rounds_mode" to "custom",
            "duel_event_mode" to "preview", "season_event_dryRun" to true, "season_event_rounds" to 5,
        )
        for (initial in listOf(emptyMap(), legacy, mapOf("dryRun" to true))) {
            val prefs = InMemorySharedPreferences(initial)
            val store = OverlayConfigStore(prefs)
            assertFalse(prefs.all.containsValue("preview"))
            assertFalse(prefs.getBoolean("dryRun", false))
            assertFalse(prefs.getBoolean("season_event_dryRun", false))
            fun live(id: String, rounds: Int) {
                val p = store.buildParamsFor(id)
                assertEquals("race", p.getString("mode"))
                assertEquals(rounds, p.getInt("rounds"))
                assertFalse(p.has("ticket_refill") || p.has("custom_rounds"))
                assertFalse("预演" in store.badgeSummaryFor(id))
            }
            live("daily_loot", 5)
            assertEquals(0, store.lootBudgetMinutes)
            for (id in OverlayConfigStore.MP_SERIES_TASK_IDS + listOf("season_events", "gauntlet")) live(id, 1)
            live("daily_events", -1)
            if (initial == legacy) {
                store.selectRaceEvent("daily_events", "D")
                store.selectRaceEvent("daily_events", "hunt")
                assertFalse(store.buildParamsFor("daily_hunt").has("ticket_refill"))
                store.selectRaceMode("daily_hunt", "race", fromTaskPicker = true)
                val task = OverlayConfigStore.QueuedTask("daily_events", store.buildParamsFor("daily_hunt"))
                assertTrue(TicketRefillPolicy.requests(listOf(task), true, store::ticketRefillLimit).single().paid)
                assertTrue(runCatching {
                    TicketRefillPolicy.requests(listOf(task), false, true, store::ticketRefillLimit)
                }.isFailure)
            }
            store.selectTicketRefill("season_events", "special", 0)
            assertEquals(0, OverlayConfigStore(prefs).ticketRefillLimit("season_events", "special"))
        }
    }

    @Test fun dailyDefaultsCoverAllCupsAndHuntsWhileRankingStaysSingle() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        for (event in OverlayConfigStore.DAILY_EVENTS.keys) {
            store.selectRaceEvent("daily_events", event)
            val p = store.buildParamsFor("daily_events")
            assertEquals("race", p.getString("mode"))
            assertEquals(if (event in setOf("hunt_rank", "credits")) 1 else -1, p.getInt("rounds"))
            assertFalse(p.has("ticket_refill"))
        }
    }

    @Test fun importedLegacyModesAndSpecialStageUseTheSameLiveContract() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        val overlay = OverlayPrefs(prefs)
        store.selectTicketRefill("season_events", "special", 3)
        fun load(stage: Int) = OverlayConfigCodec.importJson(
            """{"schema":"ma9_overlay_v1","queue":{"season_events":true},
            "season_events":{"event":"special","mode":"preview","stage":$stage},
            "daily_loot":{"mode":"select"},"mp_classic":{"mode":"preview"}}""", store, overlay)
        assertTrue(load(30).ok)
        assertTrue(store.isTaskChecked("season_events"))
        val special = store.buildParamsFor("season_events")
        assertEquals(30, special.getInt("stage"))
        assertFalse(special.has("ticket_refill"))
        for (id in listOf("daily_loot", "mp_classic", "season_events"))
            assertEquals("race", store.buildParamsFor(id).getString("mode"))
        assertFalse("preview" in OverlayConfigCodec.exportJson(store, overlay))
        assertTrue(load(100).ok)
        assertFalse(store.isTaskChecked("season_events"))
    }
}
