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

    @Test fun portraitGrantRefreshesOnceBeforeFirstFrameEvenAfterLongSdkSplash() {
        val portrait = tablet(DisplayGeometryResolver.ROTATION_0)
        val landscape = tablet(DisplayGeometryResolver.ROTATION_90)
        assertEquals(720 to 1150, portrait.captureWidth to portrait.captureHeight)
        for (rotateAt in listOf(450L, 3300L, 12300L)) {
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
            assertTrue(GameRunStart.awaitScreenReady(vivo, host, ::poll, { false }, { false },
                { true }, { error("must not relaunch during SDK rotation") }) { elapsed += it })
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

    private var elapsed = 0L
    private val calls = mutableListOf<String>()
    private fun start(
        target: String = game,
        hostUntil: Long = Long.MAX_VALUE,
        portraitUntil: Long = Long.MAX_VALUE,
        stopAt: Long = Long.MAX_VALUE,
        observed: Boolean = false,
        observedAt: Long = Long.MAX_VALUE,
        accepted: Boolean = true,
        authorized: Boolean = false,
    ): Boolean {
        elapsed = 0L
        calls.clear()
        return GameRunStart.awaitScreenReady(
            target, { elapsed < hostUntil }, { elapsed >= portraitUntil }, { elapsed >= stopAt },
            { observed || elapsed >= observedAt },
            { calls.add("host $it"); accepted }, { calls.add("fallback $it"); authorized },
        ) {
            assertEquals(150L, it)
            elapsed += it
        }
    }

    @Test fun invalidPackageNeverReachesEitherLauncher() {
        for (pkg in listOf("", "com.tencent.mm")) {
            assertFalse(start(pkg, authorized = true))
            assertTrue(calls.isEmpty())
            assertEquals(0L, elapsed)
        }
    }

    @Test fun launchWaitEndsOnceBothHostIsGoneAndCaptureIsLandscape() {
        for ((hostUntil, portraitUntil) in listOf(150L to 450L, 450L to 150L)) {
            assertTrue(start(hostUntil = hostUntil, portraitUntil = portraitUntil))
            assertEquals(listOf("host $game"), calls)
            assertEquals(450L, elapsed)
        }
    }

    @Test fun stoppingPreventsLaunchAndInterruptsStartupWait() {
        assertFalse(start(stopAt = 0L))
        assertTrue(calls.isEmpty())
        for (stop in listOf(300L, 3000L, 7500L)) {
            assertFalse(start(hostUntil = 3150L, stopAt = stop))
            assertEquals(stop, elapsed)
            assertEquals(1, calls.count { it.startsWith("host") })
            if (stop <= 3000L) assertEquals(1, calls.size)
        }
    }

    @Test fun onlyNonScreenTasksSkipTheGuard() {
        assertFalse(GameRunStart.requiresScreen("clear_interrupted"))
        assertFalse(GameRunStart.requiresScreen("webhook_test"))
        for (task in listOf("screen_probe", "latency_probe", "daily_loot", "engine_preview")) {
            assertTrue(GameRunStart.requiresScreen(task))
        }
    }

    @Test fun explicitFailureFallsBackOnceAndWaitsForRotation() {
        assertTrue(start(vivo, 300L, 8100L, accepted = false, authorized = true))
        assertEquals(listOf("host $vivo", "fallback $vivo"), calls)
        assertEquals(8100L, elapsed)
        assertFalse(start(accepted = false))
        assertEquals(0L, elapsed)
    }

    @Test fun silentFailureRetriesOnlyWhileHostRemainsResumed() {
        assertTrue(start(hostUntil = 3600L, portraitUntil = 4500L, authorized = true))
        assertEquals(listOf("host $game", "fallback $game"), calls)
        assertEquals(4500L, elapsed)
    }

    @Test fun observedGameWithoutHostGetsFullRotationWindowWithoutRelaunch() {
        for (delay in listOf(0L, 9000L, 15000L)) {
            assertTrue(start(hostUntil = 0, portraitUntil = delay, observed = true))
            assertTrue(calls.isEmpty())
            assertEquals(delay, elapsed)
        }
    }

    @Test fun temporarySdkWindowDoesNotCauseSecondLaunchOrCountAsGame() {
        val ready = GameRunStart.awaitScreenReady(
            vivo, { false }, { elapsed >= 4500L }, { false },
            gameForeground = { elapsed == 0L || elapsed >= 5250L },
            launch = { error("already outside MA9") },
            fallback = { error("game observed before SDK window") },
        ) { elapsed += it }
        assertTrue(ready)
        assertEquals(5250L, elapsed)
    }

    @Test fun desktopNeedsAuthorizedFallbackEvenWhenAlreadyLandscape() {
        assertFalse(start(hostUntil = 0, portraitUntil = 0))
        assertEquals(1500L, elapsed)
        assertEquals(listOf("fallback $game"), calls)
        assertTrue(start(hostUntil = 0, portraitUntil = 6600L, observedAt = 6550L, authorized = true))
        assertEquals(listOf("fallback $game"), calls)
        assertEquals(6600L, elapsed)
    }

    @Test fun acceptedFallbackDoesNotMakeLandscapeDesktopReady() {
        assertFalse(start(hostUntil = 0, portraitUntil = 0, authorized = true))
        assertEquals(listOf("fallback $game"), calls)
        assertEquals(15000L, elapsed)
        assertTrue(start(hostUntil = 0, portraitUntil = 0, observedAt = 2200L, authorized = true))
        assertEquals(2250L, elapsed)
    }

    @Test fun stuckHostOrPortraitTimesOutWithoutStartingTasks() {
        assertFalse(start(portraitUntil = 0))
        assertEquals(15000L, elapsed)
        assertFalse(start(hostUntil = 300L, portraitUntil = 15001L))
        assertEquals(15000L, elapsed)
        assertEquals(listOf("host $game"), calls)
    }
}
