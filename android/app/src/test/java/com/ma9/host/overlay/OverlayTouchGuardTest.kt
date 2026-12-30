package com.ma9.host.overlay

import android.view.WindowManager
import com.ma9.host.runtime.HostRunState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OverlayTouchGuardTest {

    @Test fun stealthRestoresWindowOpacityAndTouchTogetherOnExitOrWatchdog() {
        lateinit var watchdog: Runnable
        lateinit var input: OverlayWindowInput
        val control = OverlayCaptureStealth(
            compose = { it() },
            schedule = { task, _ -> watchdog = task },
        ) { input = OverlayWindowInput(it, expanded = false, focusableForIme = false) }
        fun assertWindow(hidden: Boolean) {
            assertEquals(if (hidden) 0f else 1f, input.alpha, 0f)
            assertEquals(hidden, input.flags and WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE != 0)
        }
        control.setCaptureStealth(true)
        assertWindow(true)
        control.setCaptureStealth(false)
        assertWindow(false)
        control.setCaptureStealth(true)
        assertWindow(true)
        watchdog.run()
        assertWindow(false)

        input = OverlayWindowInput(stealth = true, expanded = true, focusableForIme = true)
        assertWindow(false)
        assertEquals(0, input.flags and WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE)
    }

    @Test
    fun outsideTransparentAreaNeverBlocksTouchesAndStealthCollapsedIsFullyPassThrough() {
        val normal = OverlayWindowTouchPolicy.windowFlags(
            focusableForIme = false,
            captureStealthCollapsed = false,
        )
        assertTrue(normal and WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL != 0)
        assertTrue(normal and WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE != 0)
        assertEquals(0, normal and WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE)

        val ime = OverlayWindowTouchPolicy.windowFlags(
            focusableForIme = true,
            captureStealthCollapsed = false,
        )
        assertTrue(ime and WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL != 0)
        assertEquals(0, ime and WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE)
        assertEquals(0, ime and WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE)

        val stealth = OverlayWindowTouchPolicy.windowFlags(
            focusableForIme = false,
            captureStealthCollapsed = true,
        )
        assertTrue(stealth and WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL != 0)
        assertTrue(stealth and WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE != 0)
        assertTrue(stealth and WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE != 0)
    }

    @Test
    fun preparingRunRestoresInteractionBeforeCollapseWithOneComposition() {
        val pending = ArrayDeque<() -> Unit>()
        val rendered = mutableListOf<Boolean>()
        val control = OverlayCaptureStealth(pending::addLast) { rendered.add(it) }
        control.setCaptureStealth(true)
        control.setCaptureStealth(true)
        assertEquals(1, pending.size)
        pending.removeFirst().invoke()
        assertEquals(listOf(true), rendered)

        // Simulate a previous run ending without its normal cleanup.
        repeat(2) {
            var collapsed = false
            control.prepareRun {
                assertFalse(rendered.last())
                val flags = OverlayWindowTouchPolicy.windowFlags(false, rendered.last())
                assertEquals(0, flags and WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE)
                collapsed = true
            }
            assertEquals(1, pending.size)
            assertFalse(collapsed)
            pending.removeFirst().invoke()
            assertTrue(collapsed)
        }
        // Also reapply the reset if the last request was already false.
        assertEquals(listOf(true, false, false), rendered)
        control.setCaptureStealth(false)
        assertTrue(pending.isEmpty())
    }

    @Test
    fun pendingStealthFromPreviousRunCannotWinOverPreparation() {
        val pending = ArrayDeque<() -> Unit>()
        var hidden = false
        val control = OverlayCaptureStealth(pending::addLast) { hidden = it }
        control.setCaptureStealth(true)
        control.prepareRun { assertFalse(hidden) }
        while (pending.isNotEmpty()) pending.removeFirst().invoke()
        assertFalse(hidden)
        control.setCaptureStealth(true)
        pending.removeFirst().invoke()
        assertTrue(hidden)
    }

    @Test
    fun bannerCannotTakeFocusOrTouchesAndHonorsSystemOpacityLimit() {
        val flags = OverlayWindowTouchPolicy.BANNER_FLAGS
        assertTrue(flags and WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE != 0)
        assertTrue(flags and WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE != 0)
        assertTrue(flags and WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN != 0)
        assertEquals(.8f, OverlayWindowTouchPolicy.bannerOpacity(1f), 0f)
        assertEquals(.6f, OverlayWindowTouchPolicy.bannerOpacity(.6f), 0f)
    }

    @Test
    fun stopToStartTransitionBlocksAccidentalRestartThenAllowsDeliberateStart() {
        var clock = 10_000L
        val guard = OverlayStartGuard(nowMs = { clock }, cooldownMs = 1_500L)

        // Fresh IDLE state allows starting immediately
        assertTrue(guard.allowLaunch())

        // Running -> IDLE (task finished right as user's finger was descending on Stop!)
        guard.onStateChanged(HostRunState.RUNNING)
        clock += 500L
        guard.onStateChanged(HostRunState.IDLE)
        assertFalse(guard.allowLaunch())
        assertEquals(1_500L, guard.remainingCooldownMs())

        // Tap arriving 1,499ms later is still ignored -> zero accidental restart
        clock += 1_499L
        assertFalse(guard.allowLaunch())

        // Tap at 1,500ms is deliberate -> allowed
        clock += 1L
        assertTrue(guard.allowLaunch())

        // Manual stop tap followed by STOPPING -> STOPPED also blocks accidental restart
        guard.onStateChanged(HostRunState.RUNNING)
        guard.onStopRequested()
        guard.onStateChanged(HostRunState.STOPPING)
        clock += 300L
        guard.onStateChanged(HostRunState.STOPPED)
        assertFalse(guard.allowLaunch())
        clock += 1_500L
        assertTrue(guard.allowLaunch())
    }

    @Test fun everyActiveToTerminalTransitionLocksAllLaunchesFor1500Ms() {
        for (state in listOf(HostRunState.RUNNING, HostRunState.PAUSED, HostRunState.WAITING_INPUT, HostRunState.STOPPING)) {
            for (end in listOf(HostRunState.IDLE, HostRunState.STOPPED)) {
                var time = 100L
                val guard = OverlayStartGuard({ time })
                assertEquals(0L, guard.remainingCooldownMs())
                guard.onStateChanged(state)
                guard.onStateChanged(end)
                time += 1499L
                guard.onStateChanged(end)
                assertFalse(guard.allowLaunch())
                time++
                assertTrue(guard.allowLaunch())
            }
        }
    }

    @Test fun openingDuringPlayNeverShowsTheFullPanel() {
        assertEquals(OverlayInteraction.CONSOLE, OverlayInteraction.forOpen(HostRunState.STOPPED, false))
        assertEquals(OverlayInteraction.CONSOLE, OverlayInteraction.forOpen(HostRunState.PAUSED, false))
        assertEquals(OverlayInteraction.INSPECT_HOLD, OverlayInteraction.forOpen(HostRunState.RUNNING, false))
        assertEquals(15_000L, OverlayInteraction.INSPECT_HOLD.timeoutMs)
        assertEquals(4_500L, OverlayInteraction.RACE_PEEK.timeoutMs)
        for (state in listOf(HostRunState.RUNNING, HostRunState.PAUSED, HostRunState.WAITING_INPUT)) {
            assertEquals(OverlayInteraction.RACE_PEEK, OverlayInteraction.forOpen(state, true))
        }
        for (display in listOf(
            OverlayDisplayGeometry.DisplayBounds(3040, 1904, 440, safeLeft = 180, safeRight = 130),
            OverlayDisplayGeometry.DisplayBounds(2800, 1260, 560, safeRight = 210),
            OverlayDisplayGeometry.DisplayBounds(840, 980, 340, safeRight = 55),
        )) {
            val peek = checkNotNull(OverlayDisplayGeometry.racePeek(display))
            assertTrue(peek.x >= display.widthPx / 2 && peek.x >= display.safeLeft)
            assertTrue(peek.x + peek.width <= display.widthPx - display.safeRight)
            assertTrue(peek.y + peek.height < display.heightPx / 2)
        }
    }

    @Test fun chronologicalFilterAndCopiesShareTheBundleRedactor() {
        val lines = listOf(
            "最早 玩家ID12345678 账号u-abcdef 通行证ID9876543",
            "调试",
            "最新 玩家UID10293847 玩家ID：778899 UID10203040 推送webhook_secret=key42 /sdcard/private/log",
        )
        val selected = OverlayLogStream.filter(lines) { it != "调试" }
        assertEquals(listOf(lines.first(), lines.last()), selected)
        val copied = OverlayLogStream.copy(selected)
        assertEquals(DiagnosticBundlePackager.sanitizeLogsForBundle(selected).joinToString("\n"), copied)
        assertTrue(copied.startsWith("最早"))
        assertTrue(copied.contains("\n最新"))
        for (token in listOf("12345678", "u-abcdef", "9876543", "10293847", "778899", "10203040", "key42", "private")) {
            assertFalse(copied.contains(token))
        }
    }

    @Test fun legacyPreferencesAndClipboardJsonCannotRestoreTheRetiredDock() {
        val prefs = com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences()
        val config = com.ma9.host.runtime.OverlayConfigStore(prefs)
        val fresh = OverlayPrefs(prefs)
        assertEquals("ball", fresh.dockMode)
        assertEquals("ball", fresh.runCollapseMode)
        val keys = listOf("overlay_ui_dock_mode", "overlay_ui_run_collapse_mode")
        for (key in keys) prefs.edit().putString(key, "pill").apply()
        val ui = OverlayPrefs(prefs)
        for (key in keys) assertEquals("ball", prefs.getString(key, null))
        val raw = """{"schema":"ma9_overlay_v1","overlay":{"dock_mode":"pill","run_collapse_mode":"pill","panel_alpha":0.78}}"""
        val result = OverlayConfigCodec.importJson(raw, config, ui)
        assertTrue(result.ok)
        assertEquals(.78f, config.panelAlpha, .001f)
        assertEquals("ball", ui.dockMode)
        assertEquals("ball", ui.runCollapseMode)
        val exported = org.json.JSONObject(OverlayConfigCodec.exportJson(config, ui)).getJSONObject("overlay")
        assertEquals("ball", exported.getString("dock_mode"))
        assertEquals("ball", exported.getString("run_collapse_mode"))
    }
}
