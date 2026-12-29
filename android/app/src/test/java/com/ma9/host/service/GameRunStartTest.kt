package com.ma9.host.service

import com.ma9.host.capture.DisplayGeometryResolver
import com.ma9.host.input.BoundGameClient
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class GameRunStartTest {
    @get:Rule val temp = TemporaryFolder()
    private val game = BoundGameClient.HUAWEI_GAME
    private val vivo = "com.aligames.kuang.kybc.vivo"

    private fun tablet(rotation: Int) = DisplayGeometryResolver.resolve(
        DisplayGeometryResolver.RawDisplaySnapshot(
            rotation = rotation, modeWidth = 1904, modeHeight = 3040,
            realWidth = 1904, realHeight = 3040, // Real size can lag the live rotation.
        ),
    )

    @Test fun portraitGrantRefreshesOnceBeforeFirstFrameInEitherStartupWait() {
        val portrait = tablet(DisplayGeometryResolver.ROTATION_0)
        val landscape = tablet(DisplayGeometryResolver.ROTATION_90)
        assertEquals(720 to 1150, portrait.captureWidth to portrait.captureHeight)
        for (rotateAt in listOf(450L, 3300L)) {
            var elapsed = 0L
            var cached = portrait
            var changes = 0
            fun poll(): Boolean {
                val live = if (elapsed < rotateAt) portrait else landscape
                return live.refreshLandscape(true, cached) {
                    cached = it
                    changes++
                }
            }
            val host = { elapsed < 150L }
            GameRunStart.bringToFront(game, host, ::poll, { false }, { elapsed += it }) { true }
            assertEquals(minOf(3000L, rotateAt), elapsed)
            assertTrue(GameRunStart.awaitScreenReady(host, { !poll() }, { false }) { elapsed += it })
            assertEquals(rotateAt, elapsed)
            assertEquals(landscape, cached)
            assertEquals(1280 to 802, cached.captureWidth to cached.captureHeight)
            assertTrue(poll())
            assertEquals(1, changes)
        }
    }

    @Test fun inactiveCaptureUsesLiveDisplayAndActivePortraitNeverResizes() {
        val portrait = tablet(DisplayGeometryResolver.ROTATION_0)
        val landscape = tablet(DisplayGeometryResolver.ROTATION_90)
        assertTrue(landscape.refreshLandscape(false, null) { fail() })
        assertFalse(portrait.refreshLandscape(false, null) { fail() })
        assertFalse(portrait.refreshLandscape(true, landscape) { fail() })
        val changed = landscape.copy(displayDpi = 480)
        var applied = landscape
        assertTrue(changed.refreshLandscape(true, applied) { applied = it })
        assertEquals(changed, applied)
    }

    @Test fun preferInstalledSelectionThenRecentThenOnlyInstalledChannel() {
        val root = temp.root
        val both = listOf(game, vivo)
        assertEquals("", GameRunStart.target(root, both))
        assertEquals(vivo, GameRunStart.target(root, both, vivo))
        assertEquals("", GameRunStart.target(root, both, "uninstalled"))
        assertEquals("", GameRunStart.target(root, emptyList()))
        assertEquals(game, GameRunStart.target(root, listOf(game)))
        val config = temp.newFolder("config").resolve("game_channel.json")
        config.writeText("""{"selected_package":"$game"}""")
        assertEquals(game, GameRunStart.target(root, both, vivo))
        assertEquals(vivo, GameRunStart.target(root, listOf(vivo), game))
        config.writeText("""{"selected_package":"com.android.settings"}""")
        assertEquals("", GameRunStart.target(root, both))
        assertEquals(game, GameRunStart.target(root, both, game))
        config.writeText("{")
        assertEquals(game, GameRunStart.target(root, listOf(game)))
        assertEquals(vivo, GameRunStart.target(root, both, vivo))
    }

    @Test fun onlyForegroundHostLaunchesAndOnlySuccessfulLaunchWaits() {
        val launches = mutableListOf<String>()
        val waits = mutableListOf<Long>()
        fun start(target: String = game, foreground: Boolean = true, success: Boolean = true) {
            GameRunStart.bringToFront(target, { foreground }, { true }, { false }, { waits.add(it) }) {
                launches.add(it)
                success
            }
        }
        start(foreground = false)
        start("")
        start("com.tencent.mm")
        assertTrue(launches.isEmpty())
        start(success = false)
        assertTrue(waits.isEmpty())
        start()
        assertEquals(listOf(game, game), launches)
        assertEquals(List(20) { 150L }, waits)
    }

    @Test fun launchWaitEndsOnceBothHostIsGoneAndCaptureIsLandscape() {
        for ((hostUntil, portraitUntil) in listOf(150L to 450L, 450L to 150L)) {
            var elapsed = 0L
            GameRunStart.bringToFront(game, { elapsed < hostUntil }, { elapsed >= portraitUntil },
                { false }, { elapsed += it }) { true }
            assertEquals(450L, elapsed)
        }
    }

    @Test fun stoppingPreventsLaunchAndInterruptsStartupWait() {
        var elapsed = 0L
        var launches = 0
        repeat(2) {
            GameRunStart.bringToFront(game, { true }, { false }, { elapsed >= 300L }, { elapsed += it }) {
                launches++
                true
            }
        }
        assertEquals(1, launches)
        assertEquals(300L, elapsed)
    }

    @Test fun onlyNonScreenTasksSkipTheGuard() {
        assertFalse(GameRunStart.requiresScreen("clear_interrupted"))
        assertFalse(GameRunStart.requiresScreen("webhook_test"))
        for (task in listOf("screen_probe", "latency_probe", "daily_loot", "engine_preview")) {
            assertTrue(GameRunStart.requiresScreen(task))
        }
    }

    @Test fun screenGuardRejectsHostAndWaitsAtMostTenTicksForRotation() {
        var elapsed = 0L
        fun ready(host: Boolean, portraitUntil: Long, stopAt: Long = Long.MAX_VALUE): Boolean {
            elapsed = 0L
            return GameRunStart.awaitScreenReady({ host }, { elapsed < portraitUntil }, { elapsed >= stopAt }) {
                assertEquals(150L, it)
                elapsed += it
            }
        }
        assertFalse(ready(true, 0))
        assertEquals(0L, elapsed)
        assertTrue(ready(false, 0))
        assertEquals(0L, elapsed)
        assertTrue(ready(false, 300))
        assertEquals(300L, elapsed)
        assertTrue(ready(false, 1500))
        assertFalse(ready(false, 1501))
        assertEquals(1500L, elapsed)
        assertFalse(ready(false, 1500, stopAt = 450))
        assertEquals(450L, elapsed)
    }
}
