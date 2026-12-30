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
        val row = JSONObject().put("ticket_cost", 1).put("solo_finish", true).put("coins", 0)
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
