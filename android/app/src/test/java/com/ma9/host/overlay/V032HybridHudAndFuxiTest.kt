package com.ma9.host.overlay

import com.ma9.host.capture.frameTimeNs
import com.ma9.host.input.BoundGameClient
import com.ma9.host.input.ShizukuInputBackend
import com.ma9.host.runtime.*
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import com.ma9.host.service.GameRunStart
import com.ma9.host.ui.HostChannelAndRulesHelper
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class V032HybridHudAndFuxiTest {
    @get:Rule val temp = TemporaryFolder()

    @Test fun menuReturnsBeforeSettlementAndDropsRedundantRounds() {
        assertTrue(OverlayDisplayGeometry.driving(true, 96))
        assertFalse(OverlayDisplayGeometry.driving(true, 97))
        assertFalse(OverlayDisplayGeometry.driving(false, 3))
        assertEquals("开包", RunInfo.stage("[每日] 第 1/5 局 · 开包"))
        assertEquals("", RunInfo.stage("第 1 局"))
        assertEquals("已完赛第1局", RunInfo.stage("已完赛第1局"))
    }

    @Test fun hourlyOnlyChangesAtIncomeOrAfterFiveActiveMinutes() {
        val info = RunInfo(started = 1000)
        info.settle(0, 0, 10000)
        assertEquals("测算中", info.hourly(0, 10000))
        info.settle(2800, 30000, 91000)
        assertEquals("16.8万/时", info.hourly(30000, 91000))
        info.task("条件赛", 2)
        info.settle(1800, 30000, 151000)
        assertEquals(147000.0, info.smoothedHourlyRate, .01)
        info.settle(0, 0, 390000)
        assertEquals(120000L, info.lastSettledElapsedMs)
        assertEquals("14.7万/时", info.hourly(50000, 471000))
        assertNotEquals("14.7万/时", info.hourly(50000, 771000))
        assertEquals("9999/时", RunInfo.formatHourly(9999.0))
        assertEquals("1.0万/时", RunInfo.formatHourly(10000.0))
    }

    @Test fun renewalsCancelStaleWatchdogsAndDismissCancelsTheLastOne() {
        val alarms = mutableListOf<Runnable>()
        val changes = mutableListOf<Boolean>()
        val control = OverlayCaptureStealth({ it() }, { job, delay ->
            assertEquals(12000L, delay)
            alarms.add(job)
        }, { alarms.remove(it) }) { changes.add(it) }
        control.setCaptureStealth(true)
        val old = alarms.single()
        control.setCaptureStealth(true)
        old.run()
        assertEquals(listOf(true), changes)
        alarms.single().run()
        assertEquals(listOf(true, false), changes)
        control.setCaptureStealth(true)
        control.onDismiss()
        assertTrue(alarms.isEmpty())
    }

    @Test fun timestampsPreserveNormalPipelineLatency() {
        val now = 20_000_000_000L
        for (raw in listOf(-1L, 0L, 500L, now * 2)) assertEquals(now, frameTimeNs(raw, now))
        assertEquals(now - 220_000_000, frameTimeNs(now - 220_000_000, now))
    }

    @Test fun fourIndependentCardsSurviveQueueCodecHotSyncAndProof() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        store.applyPreset("clear")
        val ids = OverlayConfigStore.DAILY_TASK_IDS
        store.selectRaceEvent("daily_cups", "S")
        store.conditionTarget = "冬至"
        ids.forEachIndexed { i, id ->
            store.setTaskChecked(id, true)
            store.selectRaceRounds(id, if (i == 3) 1 else i + 2)
            store.setCarSlotSpecFor(id, "${i + 1}")
            store.selectTicketRefill(id, store.raceEvent(id), i + 1)
        }
        val restored = OverlayConfigStore(prefs)
        val queue = OverlayConfigStore.deserializeQueue(OverlayConfigStore.serializeQueue(restored.buildBusinessQueue()))
        assertEquals(ids.map { "daily_events:$it" }, queue.map { it.taskInstanceId })
        assertEquals(listOf("hunt", "condition", "S", "credits"), queue.map { it.params.getString("event") })
        assertEquals("冬至", queue[1].params.getString("event_keyword"))
        assertEquals(listOf(1, 2, 3), TicketRefillPolicy.requests(queue, true, restored::ticketRefillLimit).map { it.limit })
        val credits = queue.last().params
        assertFalse(credits.has("ticket_refill") || credits.has("car_order"))
        assertEquals(1, credits.getInt("rounds"))
        assertTrue(runCatching { store.selectRaceRounds("daily_credits", 5) }.isFailure)
        val hot = QueueHotSync(queue, true)
        val policy = QueueRunPolicy()
        queue.forEachIndexed { i, task ->
            assertEquals("daily_events", task.taskId)
            assertEquals(task.taskInstanceId, hot.takeNext()!!.second.taskInstanceId)
            assertFalse(hot.syncFromCheckedQueue(queue).stopCurrent)
            policy.begin(task.taskId, "race")
            val report = JSONObject().put("session", "s$i").put("event", task.params.getString("event"))
                .put("mode", "race").put("race_in_flight", false).put("starts_sent", 1).put("rounds_settled", 1)
            if (task.params.getString("event") == "credits") {
                assertFalse(QueueResultProof.matches(task.taskId, task.params, report, "completed"))
                report.put("ticket_reconciliations", org.json.JSONArray().put(JSONObject()
                    .put("ticket_cost", 1).put("coins", 3500).put("solo_finish", true)))
            }
            assertTrue(QueueResultProof.matches(task.taskId, task.params, report, "completed"))
            assertTrue(policy.accept(task.taskId, "daily_events", true, "completed", 0, false, 1))
        }
        assertNull(hot.takeNext())
        val copyPrefs = InMemorySharedPreferences()
        val copy = OverlayConfigStore(copyPrefs)
        assertTrue(OverlayConfigCodec.importJson(OverlayConfigCodec.exportJson(store, OverlayPrefs(prefs)),
            copy, OverlayPrefs(copyPrefs)).ok)
        assertEquals(ids.map(store::raceRounds), ids.map(copy::raceRounds))
        assertEquals(ids.map(store::carSlotSpecFor), ids.map(copy::carSlotSpecFor))
        assertTrue(copy.buildCheckedQueue().none { it.params.has("ticket_refill") })
    }

    @Test fun migrationSelectsOneCardAndDoesNotResurrectIt() {
        val prefs = InMemorySharedPreferences(mapOf("queue_daily_events" to true, "daily_event" to "C",
            "daily_event_rounds" to 5, "car_slots_daily_events.cups" to "2-4", "daily_event_mode" to "race",
            "overlay_ticket_refill_v1.daily_events.selected" to "C", "overlay_ticket_refill_v1.daily_events.C.limit" to 2))
        val cfg = OverlayConfigStore(prefs)
        assertEquals(listOf("daily_cups"), OverlayConfigStore.DAILY_TASK_IDS.filter(cfg::isTaskChecked))
        assertEquals(5, cfg.raceRounds("daily_cups"))
        assertEquals("2-4", cfg.carSlotSpecFor("daily_cups"))
        assertEquals(2, cfg.ticketRefillLimit("daily_events", "C"))
        cfg.setTaskChecked("daily_cups", false)
        assertFalse(OverlayConfigStore(prefs).isTaskChecked("daily_events"))
    }

    @Test fun manualChannelSurvivesZeroInstallsAndNeverLaunches() {
        val manual = BoundGameClient.MANUAL
        val doc = HostChannelAndRulesHelper.saveChannels(temp.root, emptyList(), manual)
        assertTrue(HostChannelAndRulesHelper.formatChannelSummary(doc).contains("手动前台"))
        assertEquals(manual, GameRunStart.target(temp.root, emptyList()))
        assertFalse(HostChannelAndRulesHelper.needsChoice(HostChannelAndRulesHelper.channelDoc(temp.root,
            BoundGameClient.MAINLAND_CHANNELS.keys)))
        var clock = 0L
        assertTrue(GameRunStart.awaitScreenReady(manual, { false }, { clock > 100 }, { false },
            { clock >= 750 }, { error("launch") }, { error("fallback") }, { clock }, fromOverlay = true) { clock += it })
        assertTrue(BoundGameClient.coexistPackage("com.vendor.kybc.clone"))
        assertFalse(BoundGameClient.coexistPackage("com.gameloft.kybc"))
    }

    @Test fun scopedWindowCannotMoveBetweenUsersOrIntoOtherApps() {
        fun window(user: Int, pkg: String) = ShizukuInputBackend.focusedGame(
            sequenceOf("mFocusedApp=ActivityRecord{abb u$user $pkg/.Main t19}"), session = true)
        fun bind(pkg: String) = GameRunStart.bindSession(window(999, pkg), BoundGameClient.MANUAL,
            "com.ma9.host", "vendor.desktop")
        val target = requireNotNull(bind("com.fuxi.container"))
        assertEquals("u999:com.fuxi.container", target)
        assertFalse(ShizukuInputBackend.leftTarget(target, target, false))
        assertTrue(GameRunStart.recoveryAllowed(target, target, 0, false, 1600, 720))
        for (pkg in listOf("vendor.desktop", "com.ma9.host", "com.android.settings", "com.tencent.mobileqq")) {
            assertNull(bind(pkg))
            assertTrue(ShizukuInputBackend.leftTarget(target, window(999, pkg), true))
        }
        val other = window(0, "com.fuxi.container")
        assertTrue(ShizukuInputBackend.leftTarget(target, other, false))
        assertFalse(GameRunStart.recoveryAllowed(target, other, 0, false, 1600, 720))
    }

    @Test fun creditsSkipNeedsNoStartsOrReceipts() {
        val params = OverlayConfigStore(InMemorySharedPreferences()).buildParamsFor("daily_credits")
        val report = JSONObject().put("event", "credits").put("mode", "race").put("session", "day")
            .put("starts_sent", 0).put("rounds_settled", 0).put("race_in_flight", false)
            .put("ticket_reconciliations", org.json.JSONArray())
        fun skipped() = QueueResultProof.matches("daily_events", params, report, "skipped")
        assertTrue(skipped())
        report.put("starts_sent", 1)
        assertFalse(skipped())
        report.put("starts_sent", 0)
        params.put("rounds", 5)
        assertFalse(skipped())
    }

    @Test fun manualSessionRequiresAnOverlayAndRechecksFocus() {
        var clock = 0L
        var reads = 0
        fun ready(overlay: Boolean) = GameRunStart.awaitScreenReady(BoundGameClient.MANUAL,
            { false }, { true }, { false }, { ++reads == 1 }, { error("launch") }, { error("fallback") },
            { clock }, fromOverlay = overlay) { clock += it }
        assertFalse(ready(false))
        assertEquals(0, reads)
        assertFalse(ready(true))
        assertTrue(reads >= 2)
    }

    @Test fun localCarFilePrecedesBlueprint() {
        val id = "car_32a110aa2c73b696"
        assertEquals(listOf("cache/car_thumbs/$id.webp", "reward_thumbs/${id}_blueprint.webp"),
            RewardThumbnailLoader.carSources(temp.root, id).map { it.relativeTo(temp.root).invariantSeparatorsPath })
        assertTrue(RewardThumbnailLoader.carSources(temp.root, "../bad").isEmpty())
        assertEquals(3 * 1024 * 1024, RewardThumbnailLoader.MAX_CACHE_BYTES)
    }
}
