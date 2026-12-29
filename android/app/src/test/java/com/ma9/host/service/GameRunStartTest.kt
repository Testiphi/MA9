package com.ma9.host.service

import com.ma9.host.input.BoundGameClient
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class GameRunStartTest {
    @get:Rule val temp = TemporaryFolder()
    private val game = BoundGameClient.HUAWEI_GAME
    private val vivo = "com.aligames.kuang.kybc.vivo"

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
