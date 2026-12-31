package com.ma9.host.runtime

import com.ma9.host.runtime.MaintenanceSchedulePolicy as Policy
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import com.ma9.host.service.MaintenanceWait
import com.ma9.host.service.ScheduledWindowScheduler
import java.io.File
import java.time.Instant
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class V0311ScheduleMaintAndCustomTapeTest {
    @get:Rule val temp = TemporaryFolder()
    private val prefs = InMemorySharedPreferences()
    private val store get() = OverlayConfigStore(prefs, temp.root)
    private fun at(clock: String) = Instant.parse("2026-12-31T${clock}:00+08:00").toEpochMilli()

    @Test fun alarmsRequireOptInAndAnExactClock() {
        assertFalse(store.scheduledStartEnabled)
        assertFalse(store.maintenanceReconnectConfirmed)
        assertEquals("17:05", store.maintenanceReconnectTime)
        assertEquals(0, store.maintenancePollMinutes)
        assertEquals(ScheduledWindowScheduler.Mode.OFF, ScheduledWindowScheduler.register(store.scheduledStartEnabled,
            { error("permission") }, { fail() }, { fail() }))
        for (time in listOf("00:00", "08:15", "12:40", "21:10", "23:59")) {
            store.scheduledStartTime = time
            assertEquals(time, store.scheduledStartTime)
        }
        for (time in listOf("8:15", "01:60", "24:00", " 00:00", "19:9", "-1:00", "12:34:56", "no")) {
            assertThrows(IllegalArgumentException::class.java) { store.scheduledStartTime = time }
        }
        assertFalse(store.scheduledStartEnabled)
        assertFalse(Policy.validReconnect("21:30"))
        assertFalse(Policy.validReconnect("15:29"))
        store.maintenanceReconnectTime = "18:25"
        assertFalse(store.maintenanceReconnectConfirmed)
    }

    @Test fun finishAt1529AllowsSettlementButDoesNotSendAnotherRace() {
        EmergencyStopBus.resetForNewRun()
        var now = at("15:29")
        val worker = MaintenanceWait(store, { now }) { _, ms -> now += ms }
        assertEquals(0L, Policy.finishBufferUntil(at("15:27")))
        assertEquals(at("15:30"), Policy.finishBufferUntil(at("15:28")))
        worker.raceFinished()
        assertFalse(worker.due(false))
        worker.beforeDispatch { assertTrue(it.contains("不再发车")) }
        assertEquals(at("15:30"), now)
        assertTrue(worker.due(false))
        assertFalse(worker.due(true))
    }

    @Test fun noConsentNeverProbesEvenAfterLegacyGuardAndCutoff() {
        EmergencyStopBus.resetForNewRun()
        try {
            store.maintenanceGuardEnabled = true
            var now = at("15:30")
            val statuses = mutableListOf<String>()
            val worker = MaintenanceWait(store, { now }) { _, _ ->
                now = if (now == at("15:30")) at("17:05") else at("21:30")
            }
            assertFalse(worker.due(true))
            assertTrue(worker.due(false))
            assertFalse(worker.await(false, { statuses.add(it) }) { error("unexpected launch") })
            assertTrue(statuses.first().contains("已主动停机"))
            assertTrue(EmergencyStopBus.isStopping())
            assertFalse(worker.sleeping)
        } finally {
            EmergencyStopBus.resetForNewRun()
        }
    }

    @Test fun confirmedPollsBackOffAndOnlyResumeOnHome() {
        EmergencyStopBus.resetForNewRun()
        var now = at("15:30")
        val worker = MaintenanceWait(store, { now }) { _, ms -> now += ms }
        val attempts = mutableListOf<String>()
        val result = worker.await(false, { if (it.contains("等待确认")) store.maintenanceReconnectConfirmed = true }) {
            assertEquals(45_000L, it - now)
            attempts.add(Policy.clock(now))
            attempts.size == 6
        }
        assertTrue(result)
        assertEquals(listOf("17:05", "17:10", "17:15", "17:20", "17:30", "17:40"), attempts)
        assertFalse(worker.due(false))
        assertTrue(worker.connectionLost())
        assertTrue(worker.await(false, {}) { attempts.add(Policy.clock(now)); true })
        assertEquals("17:45", attempts.last())
        assertEquals(5, Policy.interval(7, 5))
        assertEquals(10, Policy.interval(1, 10))
    }

    @Test fun confirmedCapBoundsLastProbeAndRevocationStopsAttempts() {
        EmergencyStopBus.resetForNewRun()
        try {
            store.maintenanceReconnectConfirmed = true
            store.maintenanceReconnectTime = "21:29"
            var now = at("21:29")
            var count = 0
            val worker = MaintenanceWait(store, { now }) { _, ms -> now += ms }
            assertFalse(worker.await(false, {}) {
                count++
                store.maintenanceReconnectConfirmed = false
                true
            })
            assertEquals(1, count)
            assertEquals(at("21:30"), now)
            assertTrue(EmergencyStopBus.isStopping())
        } finally {
            EmergencyStopBus.resetForNewRun()
        }
    }

    @Test fun gestureSamplerRecordsNormalizedStepsOnlyDuringHud() {
        val steps = mutableListOf<CustomEventTapeManager.Step>()
        val viewport = HumanRouteGestureSampler.Viewport(2200, 1000, left = 100, right = 100)
        val sampler = HumanRouteGestureSampler(viewport, 1000, { fail() }, { steps.add(it) })
        sampler.progress(1000, 1)
        sampler.accept(longArrayOf(
            1010,0,0,10,900, 1020,1,0,10,900,
            1100,0,0,1740,740, 1190,1,0,1740,740,
            1200,0,0,300,800, 1550,1,0,300,800,
            1600,0,0,500,500, 1720,1,0,1500,500,
            2600,0,0,500,500, 2700,1,0,500,500,
        ), 2800)
        assertEquals(listOf("tap", "hold", "swipe"), steps.map { it.action })
        assertEquals(0.82, steps.first().x, 0.0001)
        assertEquals(0.74, steps.first().y, 0.0001)
        assertEquals(0.7, steps.last().x2, 0.0001)
        assertEquals(350L, steps[1].duration)
        val manager = CustomEventTapeManager(temp.root)
        manager.save("daily_hunt", steps.reversed(), store)
        val stored = temp.root.resolve("ma9_data/state/custom_event_tapes/daily_hunt.json")
        val rows = JSONObject(stored.readText()).getJSONArray("steps")
        assertEquals(100L, rows.getJSONObject(0).getLong("t_ms"))
        assertEquals(3, manager.summary("daily_hunt")!!.count)
        assertThrows(IllegalArgumentException::class.java) { manager.save("daily_hunt", emptyList(), store) }
        assertThrows(IllegalArgumentException::class.java) { manager.save("../other", steps, store) }
        assertThrows(IllegalArgumentException::class.java) { steps.first().copy(x = 100.0) }
        assertEquals(3, manager.summary("daily_hunt")!!.count)
        assertFalse(stored.parentFile!!.listFiles()!!.any { it.extension == "tmp" })
    }

    @Test fun singleEventPanelsAndEngineRequestsUseTheSameIdentity() {
        for (id in OverlayConfigStore.DAILY_TASK_IDS + listOf("daily_loot", "season_events", "season_rampage")) {
            assertEquals(id, CustomEventTapeManager.taskKey(store.runtimeId(id), store.buildParamsFor(id)))
        }
        for (id in OverlayConfigStore.MP_SERIES_TASK_IDS) {
            assertNull(CustomEventTapeManager.taskKey(store.runtimeId(id), store.buildParamsFor(id)))
        }
        val live = store.buildParamsFor("daily_condition").put("live_card_id", "ps_trial")
        assertEquals("live_ps_trial", CustomEventTapeManager.taskKey("daily_events", live))
        live.put("live_card_id", "../../untrusted")
        assertNull(CustomEventTapeManager.taskKey("daily_events", live))
    }

    @Test fun tapeNeverLeaksToAnotherEventOrAClaim() {
        val manager = CustomEventTapeManager(temp.root)
        val mirror = temp.root.resolve("ma9_data/state/active_custom_tape.json")
        val rows = listOf(CustomEventTapeManager.Step(450, "tap", .82, .74, .82, .74, 50))
        val params = JSONObject().put("event", "hunt").put("mode", "race").put("custom_tape_path", "/untrusted")
        fun prepare() = manager.prepare("daily_events", params, store.customTapeEnabledMap)
        assertFalse(prepare().has("custom_tape_path"))
        manager.save("daily_hunt", rows, store)
        val opts = prepare()
        assertTrue(opts.getBoolean("use_custom_tape"))
        assertEquals("daily_hunt", opts.getString("custom_tape_task_id"))
        val path = File(opts.getString("custom_tape_path"))
        assertTrue(path.isAbsolute && path.isFile)
        val active = JSONObject(mirror.readText())
        assertEquals(path.absolutePath, active.getString("tape_path"))
        assertTrue(active.getBoolean("enabled") && active.has("updated_at"))
        assertEquals("daily_hunt", active.getString("task_id"))
        manager.deactivate()
        assertFalse(JSONObject(mirror.readText()).getBoolean("enabled"))
        params.put("mode", "claim")
        assertFalse(prepare().has("use_custom_tape"))
        assertEquals(JSONObject().put("enabled", false).toString(), mirror.readText())
        params.put("mode", "race").put("event", "credits")
        assertFalse(prepare().has("custom_tape_path"))
        params.put("event", "hunt")
        store.enableTape("daily_hunt", false)
        assertFalse(prepare().has("use_custom_tape"))
        store.enableTape("daily_hunt", true)
        assertTrue(prepare().has("use_custom_tape"))
        path.writeText("{broken")
        assertFalse(prepare().has("custom_tape_path"))
        manager.clear("daily_hunt", store)
        assertFalse(path.exists())
        assertTrue(store.customTapeEnabledMap.isEmpty())
    }

    @Test fun ownedFilterFallsBackByLeagueAndGradeWithoutChangingCatalog() {
        val all = VehicleCatalogRepository.parse(File("../../data/generated/vehicle_catalog.json").readText())
        val first = all.first()
        val empty = VehicleCatalogRepository.withMemo(all, temp.root)
        assertEquals(all.size, empty.search("", onlyOwned = true).size)
        val file = temp.root.resolve("ma9_data/state/account_memo.json")
        file.parentFile!!.mkdirs()
        file.writeText(JSONObject().put("owned_vehicles", JSONObject().put(first.car.id, JSONObject())).toString())
        val repo = VehicleCatalogRepository.withMemo(all, temp.root)
        assertEquals(first.car, repo.search("", onlyOwned = true, league = first.league).single().car)
        assertEquals(all.size, repo.search("", onlyOwned = true, league = "传奇").size)
        assertTrue(repo.search("", "S", true).isNotEmpty())
        assertTrue(repo.search("不存在的关键词", onlyOwned = true).isEmpty())
        assertEquals(setOf(first.car.id), VehicleCatalogRepository.ownedIds(temp.root, all.associate { it.car.id to it.car.title }))
    }
}
