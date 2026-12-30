package com.ma9.host.overlay

import com.ma9.host.runtime.GauntletDefensePolicy as Policy
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import com.ma9.host.runtime.TicketRefillPolicy
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.time.Instant

class V033DragSeasonGauntletTest {
    @get:Rule val folder = TemporaryFolder()
    private val rows = listOf(
        TaskOrderPhysics.Row(0, 48, 53),
        TaskOrderPhysics.Row(53, 143, 98),
        TaskOrderPhysics.Row(151, 211, 63),
        TaskOrderPhysics.Row(214, 254, 47),
    )

    @Test fun leadingEdgesUseStrictHysteresisEvenAfterJumpingSeveralSlots() {
        fun next(from: Int, current: Int, dy: Float) = TaskOrderPhysics.target(rows, from, current, dy, 4f)
        assertEquals(0, next(0, 0, 54f))
        assertEquals(1, next(0, 0, 54.5f))
        assertEquals(1, next(0, 1, 46f))
        assertEquals(0, next(0, 1, 45.5f))
        assertEquals(3, next(0, 0, 200f))
        assertEquals(3, next(3, 3, -37f))
        assertEquals(2, next(3, 3, -38f))
        assertEquals(2, next(3, 2, -29f))
        assertEquals(3, next(3, 2, -28f))
        assertEquals(0, next(3, 3, -202f))
        assertEquals(0, next(1, 3, -50f))
        assertEquals(3, next(1, 0, 110f))
    }

    @Test fun scrollCompensationClampsAndEveryNeighbourMovesByTheDraggedStride() {
        val origin = rows[1]
        assertEquals(85f, TaskOrderPhysics.clampedDy(origin, 261, 10f, 75), 0f)
        assertEquals(-53f, TaskOrderPhysics.clampedDy(origin, 261, 0f, -100), 0f)
        assertEquals(118f, TaskOrderPhysics.clampedDy(origin, 261, 100f, 100), 0f)
        assertEquals(listOf(0, 0, -98, -98), rows.indices.map {
            TaskOrderPhysics.neighbourShift(it, 1, 3, origin.stride)
        })
        assertEquals(98, TaskOrderPhysics.neighbourShift(0, 1, 0, origin.stride))
    }

    @Test fun routeToggleSendsTheDesiredStateAndKeepsTheListingIntact() {
        val row = org.json.JSONObject().put("track_key", "city/track").put("enabled", true)
        val off = OverlayRouteShareUi.toggleSelection(row)
        assertEquals("city/track", off.getString("track_key"))
        assertFalse(off.getBoolean("enabled"))
        assertTrue(row.getBoolean("enabled"))
        assertTrue(OverlayRouteShareUi.toggleSelection(off).getBoolean("enabled"))
    }

    @Test fun routeClipboardExtractsSharedTokensAndRejectsMalformedDirectCodes() {
        val code = "MA9R1:abc_DEF-012"
        for (text in listOf("推荐路线 $code\n复制使用", "$code 这张图试试", code)) {
            assertEquals(code, OverlayRouteShareUi.extractCodeInput("", text))
        }
        val broken = "MA9R1:abc!DEF"
        assertEquals(broken, OverlayRouteShareUi.extractCodeInput(broken, code))
        var copied = false
        OverlayRouteShareUi.copyCurrent(true, broken, "") { copied = true }
        assertFalse(copied)
    }

    @Test fun settleUsesAllTraversedStridesInBothDirections() {
        assertEquals(208f, TaskOrderPhysics.settleDy(rows, 0, 3), 0f)
        assertEquals(-214f, TaskOrderPhysics.settleDy(rows, 3, 0), 0f)
        assertEquals(63f, TaskOrderPhysics.settleDy(rows, 1, 2), 0f)
        assertEquals(0f, TaskOrderPhysics.settleDy(rows, 2, 2), 0f)
    }

    private val bundled = """{"seasonal_cards":[
        {"id":"a","enabled":true,"title":"寻车甲","subtitle":"限时","category":"hunt","event_key":"hunt",
         "priority_cars":["LEAF","DS"],"default_rounds":5,"stop_on_finite_done":true},
        {"id":"b","enabled":true,"title":"寻车乙","category":"hunt"},
        {"id":"c","enabled":true,"title":"试驾","category":"condition","keyword":"指定车"},
        {"id":"s","enabled":true,"title":"特赛","category":"special","stage":7},
        {"id":"r","enabled":true,"title":"排名","category":"hunt_rank","default_rounds":5},
        {"id":"t","enabled":true,"title":"寻宝","category":"treasure"},
        {"id":"off","enabled":false,"title":"旧寻宝","category":"treasure"}
    ]}"""

    @Test fun overrideWinsEvenWhenEmptyAndMalformedFileFallsBack() {
        val root = folder.root
        fun read() = LiveEventsRegistry.read(root) { bundled }
        assertEquals(6, read().size)
        val override = File(root, "overrides/data/sources/live_events.json")
        requireNotNull(override.parentFile).mkdirs()
        override.writeText("{")
        assertEquals("a", read().first().id)
        override.writeText("""{"seasonal_cards":[]}""")
        assertTrue(read().isEmpty())
        override.writeText("""{"seasonal_cards":[
            {"id":"x","category":"special","title":"新活动","enabled":true,
             "start_at":"2026-12-30T08:00:00+08:00","end_at":"2026-12-30 09:00:00","open_weekdays":[6,7]},
            {"id":"bad","category":"hunt","title":"错误","enabled":true,"start_at":"bad"}
        ]}""")
        val cards = read()
        assertEquals("x", cards.single().id)
        val config = OverlayConfigStore(InMemorySharedPreferences()) { cards }
        val start = Instant.parse("2026-12-30T00:00:00Z")
        fun visible(now: Instant) = config.taskSlots(now).any { it.taskId == "live:x" }
        assertFalse(visible(start.minusSeconds(1)))
        assertTrue(visible(start))
        assertFalse(cards.single().open(start))
        assertFalse(visible(start.plusSeconds(3600)))
    }

    @Test fun liveOptionsStayIndependentAcrossReloadQueueAndApproval() {
        val prefs = InMemorySharedPreferences()
        val cards = LiveEventsRegistry.read(folder.root) { bundled }
        fun store() = OverlayConfigStore(prefs) { cards }
        val config = store()
        config.applyPreset("clear")
        assertTrue(config.defaultBusinessTaskOrder().containsAll(listOf(
            "mp_upper", "mp_middle", "mp_weekend", "season_rampage", "season_special")))
        assertFalse("live:off" in config.defaultBusinessTaskOrder())
        assertEquals("限时", config.taskSlots().first { it.taskId == "live:a" }.subtitle)
        assertEquals("LEAF", config.option("live:a", "car_keyword"))
        assertEquals("指定车", config.buildParamsFor("live:c").getString("condition_keyword"))
        assertEquals(7, config.stageFor("live:s"))
        assertEquals(1, config.raceRounds("live:r"))
        config.setStageFor("live:s", 4)
        config.option("live:c", "condition_keyword", "微调")
        config.selectRaceRounds("live:b", 8)
        config.setCarSlotSpecFor("live:a", "2-3")
        config.setCarSlotSpecFor("live:b", "7")
        config.selectTicketRefill("live:a", "hunt", 1)
        config.selectTicketRefill("live:b", "hunt", 2)
        val order = listOf("live:b", "live:a", "live:c", "live:s", "season_rampage", "live:t")
        config.setBusinessTaskOrder(order)
        order.forEach { config.setTaskChecked(it, true) }
        val loaded = store()
        val queue = loaded.buildBusinessQueue()
        assertEquals(order, queue.map { it.taskInstanceId })
        assertEquals(listOf("daily_events","daily_events","daily_events","season_events","season_events","treasure_hunt"),
            queue.map { it.taskId })
        assertEquals("7", queue[0].params.getString("car_slot_spec"))
        assertEquals(8, queue[0].params.getInt("custom_rounds"))
        assertEquals(5, queue[1].params.getInt("rounds"))
        assertTrue(queue[1].params.getBoolean("stop_on_finite_done"))
        assertTrue(queue[1].params.getBoolean("hunt_stop_on_finite_done"))
        assertEquals("DS", queue[1].params.getJSONArray("preferred_car_keywords").getString(1))
        assertEquals("微调", queue[2].params.getString("event_keyword"))
        assertEquals(4, queue[3].params.getInt("stage"))
        assertEquals("rampage", queue[4].params.getString("event"))
        assertEquals("t", queue[5].params.getString("live_card_id"))
        assertEquals(listOf(2, 1), TicketRefillPolicy.requests(queue, true, loaded::ticketRefillLimit).map { it.limit })
        assertTrue(OverlayConfigStore.closedOnWeekday(queue[4], Instant.parse("2026-12-30T10:00:00Z")))
        assertFalse(OverlayConfigStore.closedOnWeekday(queue[4], Instant.parse("2027-01-01T16:00:00Z")))
        loaded.applyPreset("clear")
        assertTrue(store().buildBusinessQueue().isEmpty())
    }

    @Test fun legacyChecksAndTrialAndWeekendRetainTheirOwnSettings() {
        val prefs = InMemorySharedPreferences()
        prefs.edit().putBoolean("queue_daily_hunt", true).putBoolean("queue_daily_condition", true)
            .putBoolean("queue_season_events", true).putString("season_event", "rampage")
            .putInt("season_event_rounds", 5).putString("car_slots_season_events", "2-4")
            .putString("overlay_selected_task", "season_events")
            .putBoolean("queue_mp_trial", true).putString("mp_trial_rounds_mode", "5").apply()
        val config = OverlayConfigStore(prefs)
        assertTrue(config.isTaskChecked("daily_hunt"))
        assertTrue(config.isTaskChecked("daily_condition"))
        assertTrue(config.isTaskChecked("season_rampage"))
        assertEquals("season_rampage", config.selectedTaskId)
        assertEquals(5, config.raceRounds("season_rampage"))
        assertEquals("2-4", config.carSlotSpecFor("season_rampage"))
        assertFalse(config.isTaskChecked("season_special"))
        config.setTaskChecked("mp_weekend", true)
        config.setMpRoundsMode("mp_weekend", "1")
        val series = config.buildBusinessQueue().filter { it.taskId == "multiplayer" }
        assertEquals(listOf("multiplayer:trial", "multiplayer:weekend"), series.map { it.taskInstanceId })
        assertEquals(listOf(5, 1), series.map { it.params.getInt("rounds") })
        assertEquals(listOf("trial", "weekend"), series.map { it.params.getString("event") })
        assertTrue(OverlayConfigStore.closedOnWeekday(series.last(), Instant.parse("2026-12-30T10:00:00Z")))
        assertFalse(OverlayConfigStore.closedOnWeekday(series.last(), Instant.parse("2027-01-01T16:00:00Z")))
    }

    @Test fun riskBoundariesPersistOnlyAValidLeadAndWorkerStillHasSixKeys() {
        val prefs = InMemorySharedPreferences()
        val config = OverlayConfigStore(prefs)
        assertEquals(75, config.gauntletLeadSeconds)
        for ((lead, clock) in listOf(5 to "23:44:55", 75 to "23:43:45", 600 to "23:35:00")) {
            config.gauntletLeadSeconds = lead
            assertEquals(lead, OverlayConfigStore(prefs).gauntletLeadSeconds)
            assertEquals(clock, Policy.clockForLead(lead))
            val request = Policy.Request(Policy.HOLD, clock)
            assertEquals(lead, request.lead)
            assertEquals(6, request.workerParams(request.due(Instant.parse("2026-12-26T12:00:00Z"))).length())
        }
        for (bad in listOf(4, 601)) assertThrows(IllegalArgumentException::class.java) { config.gauntletLeadSeconds = bad }
        assertEquals(600, config.gauntletLeadSeconds)
        assertTrue(Policy.risk(59).message.contains("来不及进场"))
        for (n in listOf(60, 75, 120)) assertTrue(Policy.risk(n).message.contains("黄金推荐区间"))
        assertTrue(Policy.risk(121).message.contains("分进旧组"))
    }
}
