package com.ma9.host.overlay

import com.ma9.host.input.BoundGameClient
import com.ma9.host.input.ManualSessionWindow
import com.ma9.host.service.GameRunStart
import com.ma9.host.runtime.*
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import com.ma9.host.service.Ma9ForegroundService
import com.ma9.host.service.ScheduledWindowScheduler
import com.ma9.host.ui.OnboardingGuideHelper
import com.ma9.host.ui.OnboardingGuideHelper.AccessibilityState
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.time.LocalTime
import java.util.Calendar

class V034CleanRoomEnhancementsTest {
    @get:Rule val temp = TemporaryFolder()

    @Test fun storedPresetIsOrderedDetachedAndOnlyExplicitApplicationChangesMainQueue() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        store.setTaskChecked("mp_upper", true)
        store.setTaskChecked("daily_loot", true)
        store.setBusinessTaskOrder(listOf("mp_upper", "daily_loot", "free_rewards"))
        store.savePreset(1, " 周末冲分 ")
        store.setTaskHidden("mp_upper", true)
        store.setTaskChecked("daily_loot", false)
        store.savePreset(2, "平日收菜")
        val restored = OverlayConfigStore(prefs)
        val before = prefs.all
        val shadow = restored.shadowQueue(1)
        assertEquals(listOf("multiplayer", "daily_loot", "free_rewards"), shadow.map { it.taskId })
        assertEquals("周末冲分", restored.namedPreset(1)!!.name)
        val fingerprint = requireNotNull(ScheduledWindowScheduler.plan(shadow))
        assertFalse(fingerprint.contains("daily_loot"))
        val active = QueueHotSync(shadow, hotSyncEnabled = false)
        shadow.first().params.put("rounds", 777)
        assertNotEquals(fingerprint, ScheduledWindowScheduler.plan(shadow))
        assertFalse(active.syncFromCheckedQueue(restored.buildBusinessQueue()).changed)
        assertNotEquals(777, active.takeNext()!!.second.params.getInt("rounds"))
        assertEquals(before, prefs.all)
        assertEquals(listOf("free_rewards"), restored.buildBusinessQueue().map { it.taskId })
        restored.applyNamedPreset(1)
        assertEquals(restored.shadowQueue(1).map { it.taskId }, restored.buildBusinessQueue().map { it.taskId })
        restored.applyNamedPreset(2)
        assertEquals("free_rewards", restored.buildBusinessQueue().single().taskId)
        assertTrue(restored.shadowQueue(4).isEmpty())
    }

    @Test fun disconnectedInputStopsBeforeTheFirstLandscapeProbe() {
        assertFalse(GameRunStart.inputsOffline(true, -1))
        assertFalse(GameRunStart.inputsOffline(false, 2000))
        assertFalse(GameRunStart.awaitScreenReady(BoundGameClient.MANUAL, { false },
            { error("landscape") }, { GameRunStart.inputsOffline(false, -1) },
            { error("focus") }, { error("launch") }, { error("fallback") }, fromOverlay = true))
        assertTrue("无障碍" in GameRunStart.INPUT_OFFLINE && "省电" in GameRunStart.INPUT_OFFLINE)
    }

    @Test fun manualLandscapeStartSurvivesSystemUiWithoutAnotherWindowEvent() {
        val host = "com.ma9.host"
        val manual = BoundGameClient.MANUAL
        val state = ManualSessionWindow()
        fun observe(pkg: String) = state.observe(pkg, host, "vendor.desktop", 10)
        fun start() = GameRunStart.bindSession(state.start(), manual, host, "vendor.desktop")
        observe("vendor.first")
        observe("com.android.systemui")
        assertEquals("", state.focus)
        var target: String? = null
        var elapsed = 0L
        assertTrue(GameRunStart.awaitScreenReady(manual, { false }, { true }, { false }, {
            if (target == null) target = start()
            target != null && state.current(target!!) == target
        }, { error("launch") }, { error("fallback") }, { elapsed }, accessibilityOnly = true,
            fromOverlay = true) { elapsed += it })
        assertEquals(0L, elapsed)
        assertEquals("u10:vendor.first", target)
        observe("vendor.second")
        assertNotEquals(target, state.current(target!!))
        assertEquals("u10:vendor.second", start())
        observe("vendor.desktop")
        assertNull(start())
        observe(host)
        observe("com.android.systemui")
        assertEquals(manual, start())
        observe("vendor.repacked")
        assertEquals(manual, state.current(manual))
        assertTrue(GameRunStart.recoveryAllowed(manual, state.current(manual), 0, false, 1600, 720))
        observe("com.android.settings")
        assertNull(start())
        assertFalse(GameRunStart.recoveryAllowed(manual, state.current(manual), 0, false, 1600, 720))
        temp.newFolder("config").resolve("game_channel.json").writeText("""{"selected_package":"$manual"}""")
        assertEquals(manual to "框架分身 / 手动前台", OverlayDiagnosticSummary.readSelectedGameChannel(temp.root))
    }

    @Test fun longInspectionDoesNotSpendTheManualStartBudget() {
        var time = 0L
        var probes = 0
        assertTrue(GameRunStart.awaitScreenReady(BoundGameClient.MANUAL, { false },
            { time >= 18_000 }, { false }, { probes++; true },
            { error("launch") }, { error("fallback") }, { time },
            accessibilityOnly = true, fromOverlay = true, paused = { time in 150L..17_999L },
        ) { time += it })
        assertEquals(18_000L, time)
        assertEquals(2, probes)
    }

    @Test fun favoriteGroupsAreIsolatedBetweenThreeSeries() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        val ids = listOf("mp_upper", "mp_middle", "mp_weekend")
        store.setBusinessTaskOrder(ids)
        ids.forEachIndexed { i, id ->
            store.setTaskChecked(id, true)
            store.setFavoriteGroup(id, listOf(-1, 1, 8)[i])
        }
        val fresh = OverlayConfigStore(prefs)
        val series = fresh.buildCheckedQueue().filter { it.taskId == "multiplayer" }
        assertEquals(listOf(0, 1, 7), series.map { it.params.get("favorite_group") })
        assertEquals(3, series.map { it.taskInstanceId }.distinct().size)
        for (group in 0..7) {
            fresh.setFavoriteGroup("mp_weekend", group)
            assertEquals(group, fresh.buildParamsFor("mp_weekend").get("favorite_group"))
            assertEquals(1, fresh.favoriteGroup("mp_middle"))
        }
    }

    @Test fun cloudArrowIsOptInAndOnlyAffectsCarTasks() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.setTaskChecked("daily_loot", true)
        store.setTaskChecked("mp_upper", true)
        store.setTaskChecked("daily_condition", true)
        assertTrue(store.buildCheckedQueue().none { it.params.has("car_browse_mode") })
        store.detailArrow = true
        val queue = store.buildCheckedQueue()
        assertEquals(3, queue.count { it.params.optString("car_browse_mode") == "detail_arrow" })
        assertFalse(store.buildParamsFor("free_rewards").has("car_browse_mode"))
    }

    @Test fun midnightWindowIsHalfOpenAndCooldownIsBounded() {
        for (time in listOf("23:58", "23:59:59", "00:00", "00:04:59"))
            assertTrue(QueueRunPolicy.quietAt(LocalTime.parse(time)))
        for (time in listOf("23:57:59", "00:05", "12:00"))
            assertFalse(QueueRunPolicy.quietAt(LocalTime.parse(time)))
        val prefs = OverlayPrefs(InMemorySharedPreferences())
        assertFalse(prefs.quietMidnight)
        prefs.lapRestMinutes = -1
        assertEquals(0, prefs.lapRestMinutes)
        prefs.lapRestMinutes = 121
        assertEquals(120, prefs.lapRestMinutes)
    }

    @Test fun sundayRearmsInBeijingAtTheSameMinute() {
        val now = ScheduledWindowScheduler.clock(ScheduledWindowScheduler.DEFENSE).apply {
            clear()
            set(2027, Calendar.JANUARY, 3, 23, 15, 0)
        }
        assertEquals(Calendar.SUNDAY, now.get(Calendar.DAY_OF_WEEK))
        assertEquals(now.timeInMillis + 7 * 86400000L, ScheduledWindowScheduler.nextTime(now, 23, 15, 1))
        assertEquals(now.timeInMillis + 86400000L, ScheduledWindowScheduler.nextTime(now, 23, 15, 2 or 8))
    }

    @Test fun accessibilityMatchesTheExactFullOrShortComponentOnly() {
        val id = "com.ma9.host/com.ma9.host.input.Ma9AccessibilityService"
        fun state(list: String?, live: Boolean = false) = OnboardingGuideHelper.accessibilityState(list, id, live)
        assertEquals(AccessibilityState.OFF, state(null))
        assertEquals(AccessibilityState.OFF, state(id + "Alias"))
        assertEquals(AccessibilityState.FROZEN, state("other/.Service:$id"))
        assertEquals(AccessibilityState.FROZEN, state("com.ma9.host/.input.Ma9AccessibilityService"))
        assertEquals(AccessibilityState.BOUND, state(id, true))
    }

    private class Link {
        var now = 1L
        var online = true
        val controller = InputChannelSuspendController({ online }, clockMs = { now })
        fun drop() {
            online = false
            controller.evaluateNow()
            assertTrue(EmergencyStopBus.isWaitingForInput())
        }
        fun restore(delay: Long): Boolean {
            now += delay
            online = true
            controller.evaluateNow()
            controller.observeGame(controller.probeGeneration(), "wide")
            now += 750
            assertTrue(controller.observeGame(controller.probeGeneration(), "wide"))
            return controller.autoResume()
        }
    }

    private fun runLink(block: Link.() -> Unit) {
        EmergencyStopBus.resetForNewRun()
        val link = Link()
        link.controller.beginRun(true)
        try { link.block() } finally {
            link.controller.endRun()
            EmergencyStopBus.reset()
            EmergencyStopBus.markIdle()
        }
    }

    @Test fun twoShortRecoveriesThenHardStopAcrossTaskBoundaries() = runLink {
        repeat(2) {
            drop()
            assertTrue(restore(15_000L))
            controller.beginRun(true)
        }
        drop()
        assertFalse(restore(10L))
        assertTrue(EmergencyStopBus.isStopping())
        assertEquals(InputChannelSuspendController.FLAP_STOP, EmergencyStopBus.lastReason)
    }

    @Test fun manualPauseLongDisconnectOrDepartureNeverAutoResume() {
        runLink { drop(); assertFalse(restore(15_001L)) }
        runLink { drop(); controller.noteDeparture(); assertFalse(restore(1L)) }
        runLink { EmergencyStopBus.pause(); drop(); assertFalse(restore(1L)) }
    }

    @Test fun shizukuRejectsGameBehindNotificationPanel() {
        val focus = sequenceOf("mFocusedApp=ActivityRecord{abc u0 com.aligames.kuang.kybc/.Game t1}",
            "mCurrentFocus=Window{abc u0 NotificationShade}")
        assertEquals(com.ma9.host.input.ShizukuInputBackend.SHADE_WINDOW,
            com.ma9.host.input.ShizukuInputBackend.focusedGame(focus))
    }

    @Test fun shadeRecoveryUsesFreshGenerationAndRejectsDeparture() = runLink {
        val old = EmergencyStopBus.captureEpoch()
        assertTrue(controller.beginShade())
        assertFalse(EmergencyStopBus.inputStillCurrent(old))
        assertTrue(controller.finishShade(controller.probeGeneration(), true))
        assertTrue(controller.beginShade())
        val ticket = controller.probeGeneration()
        controller.noteDeparture()
        assertFalse(controller.finishShade(ticket, true))
        assertTrue(EmergencyStopBus.isWaitingForInput())
    }

    @Test fun expandedPanelScaleCannotChangeDockGeometry() {
        val prefs = OverlayPrefs(InMemorySharedPreferences())
        val display = OverlayDisplayGeometry.DisplayBounds(1920, 1080, 240)
        val peek = OverlayDisplayGeometry.racePeek(display)
        prefs.panelScale = 5
        assertEquals(80, prefs.panelScale)
        val small = OverlayDisplayGeometry.computeExpandedRect(display, prefs.panelScale)
        prefs.panelScale = 180
        assertEquals(135, prefs.panelScale)
        val large = OverlayDisplayGeometry.computeExpandedRect(display, prefs.panelScale)
        assertTrue(small.width < large.width && small.height < large.height)
        assertTrue(large.x + large.width <= display.widthPx)
        assertEquals(peek, OverlayDisplayGeometry.racePeek(display))
    }

    @Test fun cardFormatsOnlyAggregateEarningsIncludingEstimates() {
        val totals = RaceTotals.read(JSONObject().put("rounds", 8).put("coins", 1200)
            .put("estimated_coins", 4200).put("est", true).put("runtime_s", 5400)
            .put("account_id", "never").put("balance", 891234))
        assertEquals("≈5,400", totals.coins)
        assertEquals("≈3,600 /时", totals.rate)
        assertEquals("01:30:00", totals.duration)
        assertEquals("8 局 · ≈5,400 金币", totals.line)
        assertEquals("— /时", totals.copy(seconds = 0.0).rate)
    }

    @Test fun albumRotatesAndReadStatusIsPerEntry() {
        val root = temp.newFolder()
        repeat(6) { i ->
            AnomalyAlbum.record(root, JSONObject().put("summary", "停机第${i}次"), "", null)
        }
        val entries = AnomalyAlbum.entries(root)
        assertEquals(5, entries.size)
        assertEquals("停机第5次", entries.first().reason)
        assertEquals("停机第1次", entries.last().reason)
        entries.first().markRead()
        assertEquals(4, AnomalyAlbum.entries(root).count { it.unread })
        assertTrue(entries.first().code().startsWith("MA9D1:"))
        DiagnosticCodeCodec.decode(entries.first().code())
    }

    @Test fun directRouteResultNeverPromotesFailureOrAnInterruptedFinish() {
        assertEquals("completed", PythonBridge.directStatus(true, false))
        assertEquals("safety_stopped", PythonBridge.directStatus(false, false))
        assertEquals("stopped", PythonBridge.directStatus(true, true))
        assertEquals("stopped", PythonBridge.directStatus(false, true))
    }

    @Test fun directTestAcceptsOnlyOneRouteAndNoNavigationOrRefill() {
        val p = JSONObject().put("track_key", "city/track")
        assertTrue(Ma9ForegroundService.validDirectTest(p))
        assertFalse(Ma9ForegroundService.validDirectTest(p.put("auto_navigate", true)))
        assertFalse(Ma9ForegroundService.validDirectTest(JSONObject()))
        assertNull(ScheduledWindowScheduler.plan(listOf(OverlayConfigStore.QueuedTask("route_test", p))))
        assertTrue(QueueRunPolicy().accept("route_test", "route_test", true, "completed", 0, false, null))
    }
}
