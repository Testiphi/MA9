package com.ma9.host.overlay

import com.ma9.host.input.BoundGameClient
import com.ma9.host.input.ShizukuInputBackend
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import com.ma9.host.runtime.QueueResultProof
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class V038OverlayErgonomicsAndCompatTest {
    private val game = BoundGameClient.HUAWEI_GAME
    private val focus = "mFocusedApp=ActivityRecord{abc u0 $game/.MainActivity t12}"

    @Test fun continuousComesFirstAndLootIgnoresTheLegacyCooldownLabel() {
        assertEquals("连续刷", OverlayConfigStore.MP_ROUND_MODES["-1"])
        assertEquals("连续刷", OverlayConfigStore.ROUND_OPTIONS["-1"])
        assertEquals(listOf("-1", "1", "5", "custom"), OverlayConfigStore.MP_ROUND_MODES.keys.toList())
        assertEquals(listOf("-1", "1", "5"), OverlayConfigStore.ROUND_OPTIONS.keys.toList())
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.dailyLootRounds = -1
        for (skip in listOf(true, false)) {
            store.skipLootCooldown = skip
            assertTrue(store.badgeSummaryFor("daily_loot").contains("连续刷"))
            assertEquals(-1, store.buildParamsFor("daily_loot").getInt("rounds"))
        }
    }

    @Test fun quickMinutesUseExistingKeysAndDoNotChangeRoundCounts() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        store.lootBudgetMinutes = 47
        store.option("mp_trial", "budget_minutes", "75")
        store.selectRaceRounds("daily_cups", 27)
        assertEquals(47, store.taskBudgetMinutes("daily_loot"))
        assertEquals(75, store.taskBudgetMinutes("mp_middle"))
        for (n in listOf(30, 60, 120, 47, 0)) {
            assertEquals(if (n == 47) "custom" else n.toString(), OverlayConsoleTabs.durationChoice(n, false))
            assertEquals("custom", OverlayConsoleTabs.durationChoice(n, true))
            for (id in listOf("daily_loot", "mp_middle", "mp_upper", "mp_weekend", "daily_cups", "daily_hunt")) {
                store.setTaskBudgetMinutes(id, n)
                val restored = OverlayConfigStore(prefs)
                assertEquals(n, restored.taskBudgetMinutes(id))
                val params = restored.buildParamsFor(id)
                assertEquals(n, params.optInt("budget_minutes", 0))
                if (id == "daily_cups") assertEquals(27, params.getInt("custom_rounds"))
            }
        }
        assertEquals(0, store.lootBudgetMinutes)
        assertFalse(store.buildParamsFor("mp_trial").has("budget_minutes"))
    }

    @Test fun carOverridesMarkOnlyTheirOwnSeriesAsCustomized() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        fun custom(id: String) = MpSeriesDetailControls.hasAdvancedCarOptions(store, id)
        assertFalse(OverlayConfigStore.MP_SERIES_TASK_IDS.any(::custom))
        store.mpAllowLowerLeagueFallback = false
        assertTrue(custom("mp_classic"))
        assertFalse(custom("mp_trial"))
        store.mpTrialAllowWeakFallback = true
        assertTrue(custom("mp_trial"))
        assertFalse(custom("mp_weekend"))
        store.setFavoriteGroup("mp_weekend", 7)
        assertTrue(custom("mp_weekend"))
        store.setFavoriteGroup("mp_weekend", 0)
        assertFalse(custom("mp_weekend"))
    }

    @Test fun trialShortcutsUseTwoTaskCyclesIndependentOfTheQueueBudget() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        store.setTaskBudgetMinutes("mp_trial", 30)
        store.accountConflictPolicy = "60m"
        for (night in listOf(false, true)) {
            val params = OverlayCycleHelper.buildTrialContinuousPayload(store, night)
            assertEquals("race", params.getString("mode"))
            assertEquals(if (night) "night" else "regular", params.getString("kind"))
            assertEquals("skip_classic", params.getString("scope"))
            assertEquals("60m", params.getString("account_conflict_policy"))
            assertFalse(params.has("target_races") || params.has("budget_minutes"))
        }
        assertEquals(30, store.taskBudgetMinutes("mp_trial"))
    }

    @Test fun huntVisibleWhileUncheckedAndCustomRoundsSurviveReload() {
        val prefs = InMemorySharedPreferences()
        val store = OverlayConfigStore(prefs)
        assertFalse(store.isTaskChecked("daily_hunt"))
        assertTrue("daily_hunt" in store.visibleOrderedBusinessTaskIds())
        assertFalse("daily_hunt" in OverlayConfigStore.manualIds)
        assertTrue("daily_condition" in OverlayConfigStore.manualIds)
        store.selectRaceRounds("daily_hunt", 27)
        val params = OverlayConfigStore(prefs).buildParamsFor("daily_hunt")
        assertEquals(-1, params.getInt("rounds"))
        assertEquals(27, params.getInt("custom_rounds"))
        store.selectRaceRounds("daily_hunt", 5)
        assertFalse(store.buildParamsFor("daily_hunt").has("custom_rounds"))
    }

    @Test fun primaryDisplayOwnsWindowAndShadeChecks() {
        val side = listOf("Display: mDisplayId=2", focus.replace("u0", "u10"),
            "mCurrentFocus=Window{abc u10 NotificationShade}", "mFocusedRootTask=Task{abc #12 mode=freeform}")
        val primary = listOf("Display: mDisplayId=0", focus)
        for (lines in listOf(side + primary, primary + side))
            assertEquals(game, ShizukuInputBackend.focusedGame(lines.asSequence()))
        assertEquals(game, ShizukuInputBackend.focusedGame(sequenceOf("$focus displayId=2", "$focus displayId=0")))
        val settings = "mCurrentFocus=Window{x u0 com.android.settings/.Settings}"
        assertEquals("", ShizukuInputBackend.focusedGame(sequenceOf("$focus displayId=0", settings, "$focus displayId=2")))
        assertEquals(game, ShizukuInputBackend.focusedGame(sequenceOf(focus, focus)))
        assertEquals(game, ShizukuInputBackend.focusedGame(sequenceOf("mFocusedApp=null", focus, "Display #3", focus)))
        assertEquals(BoundGameClient.WINDOW_BLOCKED, ShizukuInputBackend.focusedGame(
            sequenceOf(focus, "$focus isEmbedded=true")))
        assertEquals(ShizukuInputBackend.SHADE_WINDOW, ShizukuInputBackend.focusedGame(
            (primary + "mCurrentFocus=Window{z u0 NotificationShade}" + side).asSequence()))
        assertEquals(BoundGameClient.WINDOW_BLOCKED,
            ShizukuInputBackend.focusedGame(sequenceOf("Display #2", focus)))
    }

    @Test fun scopedRotationAndBannersDoNotAuthorizeOtherUsersOrApps() {
        val target = "u10:com.fuxi.container"
        assertFalse(ShizukuInputBackend.leftTarget(target, null, false))
        assertTrue(ShizukuInputBackend.leftTarget(target, "", true))
        assertTrue(ShizukuInputBackend.leftTarget(target, "u0:com.fuxi.container", false))
        val clone = "mFocusedApp=ActivityRecord{abc u10 com.fuxi.container/.Main t12}"
        for (pkg in listOf("com.samsung.android.game.gametools", "com.asus.gamewidget",
                "cn.nubia.game.space", "com.blackshark.gameassistant", "com.meizu.gamecenter")) {
            assertTrue(BoundGameClient.transientWindow(pkg, ".OverlayActivity"))
            assertFalse(BoundGameClient.manualCandidate(pkg, "com.ma9.host", null))
            val banner = "mCurrentFocus=Window{x u10 $pkg/.OverlayActivity}"
            assertEquals(target, ShizukuInputBackend.focusedGame(sequenceOf(clone, banner), session = true))
            assertEquals("", ShizukuInputBackend.focusedGame(sequenceOf(banner), session = true))
        }
    }

    @Test fun hmsCompanionNeedsHuaweiActivityOnSameUser() {
        val banner = "mCurrentFocus=Window{x u0 com.huawei.hwid/.TransparentActivity}"
        assertEquals(game, ShizukuInputBackend.focusedGame(sequenceOf(focus, banner)))
        assertEquals("", ShizukuInputBackend.focusedGame(sequenceOf(banner)))
        assertEquals("", ShizukuInputBackend.focusedGame(sequenceOf(focus, banner.replace("u0", "u10"))))
        assertEquals("", ShizukuInputBackend.focusedGame(sequenceOf(focus.replace(".huawei", ""), banner)))
        assertEquals("", ShizukuInputBackend.focusedGame(sequenceOf(focus.replace(".MainActivity", ".Unknown"), banner)))
        assertEquals("", ShizukuInputBackend.focusedGame(sequenceOf(focus, "mCurrentFocus=Window{x u0 $game/.Unknown}")))
    }

    @Test fun adoptedStorageStillRequiresAnInstalledBaseApk() {
        assertTrue(BoundGameClient.installedBase("package:/data/app/~~abc==/game/base.apk"))
        val volume = "package:/mnt/expand/01234567-89ab-cdef-0123-456789abcdef"
        assertTrue(BoundGameClient.installedBase("$volume/app/~~abc==/game/base.apk"))
        for (path in listOf("package:/data/local/tmp/base.apk", "$volume/tmp/game/base.apk",
                "$volume/app/../game/base.apk", "$volume/app/game/split.apk"))
            assertFalse(BoundGameClient.installedBase(path))
    }

    @Test fun glareOnlyRelaxesExplicitlyUnknownCoinDigits() {
        val params = OverlayConfigStore(InMemorySharedPreferences()).buildParamsFor("daily_credits")
        val row = JSONObject().put("verifiedTicketCost", 1).put("ticket_cost", 1).put("solo_finish", true).put("coins", 0)
        val report = JSONObject().put("session", "test").put("mode", "race").put("event", "credits")
            .put("starts_sent", 1).put("rounds_settled", 1).put("race_in_flight", false)
            .put("ticket_reconciliations", JSONArray().put(row))
        fun accepted() = QueueResultProof.matches("daily_events", params, report, "completed")
        assertFalse(accepted())
        row.put("coins_known", true)
        assertFalse(accepted())
        row.put("coins_known", false)
        assertTrue(accepted())
        row.remove("coins")
        assertTrue(accepted())
        row.put("ticket_cost", 2)
        assertFalse(accepted())
        row.put("ticket_cost", 1).put("solo_finish", false)
        assertFalse(accepted())
        row.put("solo_finish", true)
        report.put("race_in_flight", true)
        assertFalse(accepted())
        report.put("race_in_flight", false).put("ticket_refill", JSONObject())
        assertFalse(accepted())
    }
}
