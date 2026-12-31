package com.ma9.host.service

import com.ma9.host.capture.DisplayGeometryResolver
import com.ma9.host.input.BoundGameClient
import com.ma9.host.input.InputMode
import com.ma9.host.input.ShizukuInputBackend
import com.ma9.host.input.startupEventPackage
import com.ma9.host.input.StartupObservation
import com.ma9.host.overlay.DiagnosticEnvironmentHealth
import com.ma9.host.ui.HostChannelAndRulesHelper
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class GameRunStartTest {
    @get:Rule val temp = TemporaryFolder()
    private val game = BoundGameClient.HUAWEI_GAME
    private val vivo = "com.aligames.kuang.kybc.vivo"

    @Test fun multipleInstallsRequireAnExplicitCurrentChoiceBeforeForegroundHeuristics() {
        val base = "com.aligames.kuang.kybc"
        val samsung = "$base.samsung"
        val config = temp.newFolder("config").resolve("game_channel.json")
        val both = listOf(base, samsung)
        fun doc(installed: List<String> = both) = HostChannelAndRulesHelper.channelDoc(temp.root, installed)
        assertFalse(HostChannelAndRulesHelper.needsChoice(doc(listOf(base, base, "other.app"))))
        for (content in listOf("{}", "{", """{"selected_package":"$game"}""")) {
            config.writeText(content)
            assertTrue(HostChannelAndRulesHelper.needsChoice(doc()))
            assertEquals("检测到多个渠道服，请先点击选择要运行的游戏版本", HostChannelAndRulesHelper.formatChannelSummary(doc()))
        }
        config.writeText("""{"selected_package":"$samsung"}""")
        assertFalse(HostChannelAndRulesHelper.needsChoice(doc()))
        assertTrue("三星" in HostChannelAndRulesHelper.formatChannelSummary(doc()))
        assertEquals(samsung, GameRunStart.target(temp.root, both, base, base))
    }

    private fun landscapeStart(
        target: String = game, installed: Boolean = true, accepted: Boolean = true,
        hostVisible: () -> Boolean = { false }, wide: () -> Boolean = { true },
        mode: InputMode = InputMode.ACCESSIBILITY,
        fromOverlay: Boolean = false,
        window: () -> String? = { "" },
    ): Boolean {
        val channels = GameRunStart.Channels(mode, true) { check(mode == InputMode.AUTO); -1 }
        elapsed = 0
        calls.clear()
        return GameRunStart.awaitScreenReady(
            target, hostVisible, wide, { false },
            { channels.foreground(target, window()) { error("shell probe") } },
            { calls.add(it); accepted }, { error("shell launch") }, { elapsed },
            accessibilityOnly = channels.accessibilityOnly, autoAccessibility = channels.autoAccessibility,
            targetInstalled = installed, fromOverlay = fromOverlay,
        ) { elapsed += it }
    }

    @Test fun staleOtherAtOverlayClickNeedsNoRebindEvenWhenLaunchIsRejected() {
        val host = "com.ma9.host"
        for (mode in listOf(InputMode.AUTO, InputMode.ACCESSIBILITY)) {
            for (accepted in listOf(true, false)) {
                val click = StartupObservation().next(host, false, "com.android.settings", ".Settings")
                assertEquals("<other>", click.pkg)
                assertEquals("<other>", click.packageSince(null, host))
                val after = click.next(host, false, host, "android.widget.FrameLayout")
                    .next(host, false, "com.zui.gameassistant", ".Banner")
                assertNull(after.packageSince(click, host))
                assertTrue(landscapeStart(mode = mode, fromOverlay = true, accepted = accepted) {
                    after.packageSince(click, host).orEmpty()
                })
                assertEquals(750L, elapsed)
                assertEquals(listOf(game), calls)
                assertFalse(landscapeStart(mode = mode, fromOverlay = true, accepted = accepted, wide = { false }) {
                    after.packageSince(click, host).orEmpty()
                })
            }
        }
        val current = StartupObservation(game)
        assertEquals(game, current.packageSince(current, host))
        val self = StartupObservation(host)
        assertNull(self.packageSince(self, host))
    }

    @Test fun freshOtherDuringPreflightOrAtLastPollCannotBeClearedByOldClick() {
        val host = "com.ma9.host"
        val click = StartupObservation("<other>")
        for (app in listOf("com.zui.launcher", "com.android.settings", "other.app")) {
            val fresh = click.next(host, false, app, ".MainActivity")
            assertEquals("<other>", fresh.packageSince(click, host))
            for (at in listOf(0L, 300L, 750L)) {
                assertFalse(landscapeStart(mode = InputMode.AUTO, fromOverlay = true) {
                    (if (elapsed >= at) fresh else click).packageSince(click, host).orEmpty()
                })
            }
        }
        var reads = 0
        assertFalse(landscapeStart(fromOverlay = true) { if (++reads == 1) game else "<other>" })
    }

    @Test fun autoWithOnlyAccessibilityUsesTheSameFastEventsAndStableWindow() {
        for (mode in listOf(InputMode.AUTO, InputMode.ACCESSIBILITY)) {
            assertTrue(landscapeStart(mode = mode) { if (elapsed >= 300L) game else "" })
            assertEquals(300L, elapsed)
            assertTrue(landscapeStart(mode = mode))
            assertEquals(900L, elapsed)
            assertEquals(listOf(game), calls)
            assertTrue(landscapeStart(mode = mode, wide = { elapsed >= 3600L }))
            assertEquals(4350L, elapsed)
            assertFalse(landscapeStart(mode = mode, installed = false, wide = { elapsed > 0 }))
            assertFalse(landscapeStart(mode = mode) { if (elapsed == 300L) vivo else "" })
            assertFalse(landscapeStart(mode = mode) { null })
            assertFalse(landscapeStart(mode = mode, accepted = false, wide = { false }))
        }
    }

    @Test fun y700OverlaySurvivesRejectedBringToFrontWithNoGameEventAndNoShell() {
        val canvas = tablet(DisplayGeometryResolver.ROTATION_90)
        assertEquals(1280 to 802, canvas.captureWidth to canvas.captureHeight)
        val host = "com.ma9.host"
        val banner = startupEventPackage(null, host, false, "com.zui.gameassistant", ".Banner")
        val hms = startupEventPackage(banner, host, false, "com.huawei.hwid", ".TransparentActivity")
        assertNull(hms)
        for (mode in listOf(InputMode.AUTO, InputMode.ACCESSIBILITY)) {
            assertTrue(landscapeStart(mode = mode, fromOverlay = true, accepted = false,
                wide = { canvas.captureWidth > canvas.captureHeight }) { hms.orEmpty() })
            assertEquals(750L, elapsed)
            assertEquals(listOf(game), calls)
            assertTrue(landscapeStart(mode = mode, fromOverlay = true, accepted = false) { game })
            assertTrue(calls.isEmpty())
            assertEquals(0L, elapsed)
        }
    }

    @Test fun rejectedOverlayCannotOverrideLauncherSettingsPortraitOrLostAccessibility() {
        fun start(wide: Boolean = true, installed: Boolean = true, window: () -> String? = { "" }) =
            landscapeStart(installed = installed, accepted = false, wide = { wide },
                mode = InputMode.AUTO, fromOverlay = true, window = window)
        for (pkg in listOf("com.zui.launcher", "com.android.settings", "other.app")) {
            val foreign = startupEventPackage(game, "com.ma9.host", false, pkg, ".MainActivity")
            assertFalse(start { foreign })
            assertFalse(start { if (elapsed >= 750L) foreign else "" })
        }
        assertFalse(start(wide = false))
        assertFalse(start(installed = false))
        assertFalse(start { null })
        assertFalse(landscapeStart(accepted = false, fromOverlay = true, hostVisible = { elapsed == 0L }))
        assertTrue(landscapeStart(accepted = false, fromOverlay = true, wide = { elapsed != 300L }))
        assertEquals(1200L, elapsed)
    }

    @Test fun blockedStartupLeavesOneSanitizedRingEntryEvenBeforeTheFirstEngineEvent() {
        val health = DiagnosticEnvironmentHealth
        try {
            health.recordStartup(DiagnosticEnvironmentHealth.StartBlock.LANDSCAPE)
            assertEquals("页面 启动前 · 风险 未确认横屏游戏 · 动作 启动拦截", health.transitions("").single())
            val events = (1..6).joinToString("\n") { """{"event":"state","name":"step$it"}""" }
            val ring = health.transitions(events)
            assertEquals(6, ring.size)
            assertTrue("step2" in ring.first() && "启动拦截" in ring.last())
        } finally {
            health.recordStartup(null)
        }
        assertTrue(health.transitions("").isEmpty())
    }

    @Test fun noHistoryNeedsOneAcceptedLaunchOfInstalledGameAndStableLandscape() {
        assertTrue(landscapeStart())
        assertEquals(listOf(game), calls)
        assertEquals(900L, elapsed)
        assertFalse(landscapeStart(installed = false))
        assertFalse(landscapeStart(accepted = false))
        assertFalse(landscapeStart { null }) // disconnected
        assertFalse(landscapeStart(hostVisible = { true }))
        assertFalse(landscapeStart(wide = { false }))
        assertTrue(landscapeStart(wide = { elapsed >= 12300L }))
        assertEquals(13050L, elapsed)
        assertFalse(landscapeStart(wide = { elapsed >= 14700L }))
    }

    @Test fun targetEventIsImmediateAndAnyOtherAppPreventsBlindAdmission() {
        assertTrue(landscapeStart { game })
        assertEquals(0L, elapsed)
        assertTrue(calls.isEmpty())
        val other = startupEventPackage(null, "com.ma9.host", false, "com.android.launcher3", ".Home")
        assertFalse(landscapeStart { other })
        assertFalse(landscapeStart { if (elapsed == 600L) vivo else "" })
        assertTrue(landscapeStart { if (elapsed < 1200L) other else game })
        assertEquals(1200L, elapsed)
        assertEquals(listOf(game), calls)
    }

    @Test fun returningToPortraitOrHostRestartsLandscapeStabilityWindow() {
        assertTrue(landscapeStart(wide = { elapsed != 600L }))
        assertEquals(1500L, elapsed)
        assertTrue(landscapeStart(hostVisible = { elapsed == 600L }))
        assertEquals(1500L, elapsed)
    }

    @Test fun delayedWindowAfterRejectedBringToFrontCanStillConfirmExistingGame() {
        assertTrue(landscapeStart(accepted = false) { if (elapsed == 0L) "" else game })
        assertEquals(listOf(game), calls)
        assertEquals(150L, elapsed)
    }

    @Test fun pinnedAccessibilityNeverReadsStellarOrRetriesThroughIt() {
        val oppo = "com.aligames.kuang.kybc.nearme.gamecenter"
        fun ready(accepted: Boolean, window: () -> String?) =
            landscapeStart(oppo, accepted = accepted, wide = { elapsed >= 5100 }, window = window)
        assertTrue(ready(true) { if (elapsed >= 6000) oppo else vivo })
        assertEquals(6000L, elapsed)
        assertEquals(listOf(oppo), calls)
        assertTrue(ready(true) { "" })
        assertEquals(5850L, elapsed)
        assertFalse(ready(true) { null }) // unbound is never evidence of foreground
        assertFalse(ready(false) { "" })
        assertEquals(listOf(oppo), calls)
    }

    @Test fun shizukuAndAutoCanStillRetryAndVerifyTheTarget() {
        for (mode in listOf(InputMode.SHIZUKU, InputMode.AUTO)) {
            val channels = GameRunStart.Channels(mode, true) { 2000 }
            var launched = false
            elapsed = 0
            assertTrue(GameRunStart.awaitScreenReady(
                game, { false }, { true }, { false },
                { channels.foreground(game, "") { if (launched) game else "" } },
                { true }, { check(!launched); launched = true; true }, { elapsed },
                accessibilityOnly = channels.accessibilityOnly, autoAccessibility = channels.autoAccessibility,
            ) { elapsed += it })
            assertTrue(launched)
        }
    }

    @Test fun oppoHiddenQueriesAndSilentOverlayDenialStillRequireMatchingLandscape() {
        val oppo = "com.aligames.kuang.kybc.nearme.gamecenter"
        temp.newFolder("config").resolve("game_channel.json").writeText("""{"selected_package":"$oppo"}""")
        val target = GameRunStart.target(temp.root, emptyList()) { throw SecurityException() }
        assertEquals(oppo, target)
        assertTrue(start(target, hostUntil = 0, portraitUntil = 5100, observedAt = 3000, authorized = true))
        assertEquals(listOf("overlay $oppo", "fallback $oppo"), calls)
        assertEquals(5100L, elapsed)
        assertTrue(start(target, hostUntil = 0, portraitUntil = 0, observed = true))
        assertTrue(calls.isEmpty())
    }

    @Test fun onlySamePackageLaunchersPrecedeTheExplicitFallback() {
        val entries = BoundGameClient.MAINLAND_CHANNELS
        assertEquals(15, entries.size)
        for ((pkg, entry) in entries) {
            val fallback = listOf(entry.launcherComponent)
            assertEquals(fallback, GameRunStart.launchers(pkg, null))
            assertEquals(fallback, GameRunStart.launchers(pkg, "other/.Main"))
            assertEquals(fallback, GameRunStart.launchers(pkg, entry.launcherComponent))
            assertEquals(listOf("$pkg/.Launcher") + fallback, GameRunStart.launchers(pkg, "$pkg/.Launcher"))
        }
        assertTrue(GameRunStart.launchers("other", "other/.Main").isEmpty())
    }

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
            assertTrue(GameRunStart.awaitScreenReady(vivo, host, ::poll, { false }, { !host() },
                { true }, { error("must not relaunch during SDK rotation") }, { elapsed }) { elapsed += it })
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

    @Test fun hiddenLauncherUsesOnlyUniqueComponentOrObservedGame() {
        assertEquals(game, GameRunStart.target(temp.root, emptyList()) {
            if (it == "$game/$game.MainActivity") true else throw SecurityException()
        })
        assertEquals("", GameRunStart.target(temp.root, listOf(vivo)) { it.startsWith("$game/") })
        assertEquals(game, GameRunStart.target(temp.root, listOf(vivo), vivo, foreground = game))
        assertTrue(start(target = "", hostUntil = 0, portraitUntil = 0, observedAt = 750))
        assertTrue(calls.isEmpty())
    }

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
            { calls.add(if (hostUntil > 0) "host $it" else "overlay $it"); accepted },
            { calls.add("fallback $it"); authorized }, nowMs = { elapsed },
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
            assertTrue(start(hostUntil = hostUntil, portraitUntil = portraitUntil, observedAt = hostUntil))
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
        assertTrue(start(vivo, 300L, 8100L, observedAt = 300L, accepted = false, authorized = true))
        assertEquals(listOf("host $vivo", "fallback $vivo"), calls)
        assertEquals(8100L, elapsed)
        assertFalse(start(accepted = false))
        assertEquals(0L, elapsed)
    }

    @Test fun silentFailureRetriesOnlyWhileHostRemainsResumed() {
        assertTrue(start(hostUntil = 3600L, portraitUntil = 4500L, observedAt = 3600L, authorized = true))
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
            nowMs = { elapsed },
        ) { elapsed += it }
        assertTrue(ready)
        assertEquals(5250L, elapsed)
    }

    @Test fun desktopNeedsAuthorizedFallbackEvenWhenAlreadyLandscape() {
        assertFalse(start(hostUntil = 0, portraitUntil = 0, accepted = false))
        assertEquals(0L, elapsed)
        assertEquals(listOf("overlay $game", "fallback $game"), calls)
        assertTrue(start(hostUntil = 0, portraitUntil = 6600L, observedAt = 6550L, authorized = true))
        assertEquals(listOf("overlay $game", "fallback $game"), calls)
        assertEquals(6600L, elapsed)
    }

    @Test fun acceptedFallbackDoesNotMakeLandscapeDesktopReady() {
        assertFalse(start(hostUntil = 0, portraitUntil = 0, authorized = true))
        assertEquals(listOf("overlay $game", "fallback $game"), calls)
        assertEquals(15000L, elapsed)
        assertTrue(start(hostUntil = 0, portraitUntil = 0, observedAt = 2200L, authorized = true))
        assertEquals(2250L, elapsed)
    }

    @Test fun stuckHostOrPortraitTimesOutWithoutStartingTasks() {
        assertFalse(start(portraitUntil = 0))
        assertEquals(15000L, elapsed)
        assertFalse(start(hostUntil = 300L, portraitUntil = 15001L, observedAt = 300L))
        assertEquals(15000L, elapsed)
        assertEquals(listOf("host $game"), calls)
    }

    @Test fun zuiDeniedHostQueryCannotBlockWhitelistedShellCommand() {
        assertArrayEquals(arrayOf("/system/bin/am", "start", "--user", "0", "-a",
            "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", "-f",
            "0x10200000", "-n", "$game/$game.MainActivity"), ShizukuInputBackend.launcherCommand(game))
        assertEquals("com.aligames.kuang.kybd/com.aligames.kuang.kybc.tap.MainActivity",
            ShizukuInputBackend.launcherCommand("com.aligames.kuang.kybd")!!.last())
        assertNull(ShizukuInputBackend.launcherCommand("com.android.settings"))
        assertNull(ShizukuInputBackend.launcherCommand("$game/.MainActivity"))
    }

    @Test fun portraitDesktopSilentDenialRetriesOnceThenWaitsForBothSignals() {
        var retryAt: Long? = null
        val ready = GameRunStart.awaitScreenReady(
            game, { false }, { elapsed >= 12000L }, { false },
            gameForeground = { retryAt != null && elapsed >= 5100L },
            launch = { true },
            fallback = { assertNull(retryAt); retryAt = elapsed; true },
            nowMs = { elapsed },
        ) { elapsed += it }
        assertTrue(ready)
        assertEquals(1500L, retryAt)
        assertEquals(12000L, elapsed)
    }

    @Test fun overlayCanLaunchWithoutShizukuWhileRotationIsStillPending() {
        assertTrue(start(hostUntil = 0, portraitUntil = 9300L, observedAt = 600L))
        assertEquals(listOf("overlay $game"), calls)
        assertEquals(9300L, elapsed)
    }

    @Test fun leavingHostForLandscapeLauncherNeverCountsAsGame() {
        assertFalse(start(hostUntil = 150L, portraitUntil = 300L, authorized = true))
        assertEquals(listOf("host $game", "fallback $game"), calls)
        assertEquals(15000L, elapsed)
    }

    @Test fun stoppingOnDesktopBeforeRetrySuppressesShellLaunch() {
        assertFalse(start(hostUntil = 0, stopAt = 1500L, authorized = true))
        assertEquals(listOf("overlay $game"), calls)
    }

    @Test fun rotationDuringForegroundReadInvalidatesEarlierLandscape() {
        var wide = true
        val ready = GameRunStart.awaitScreenReady(
            game, { false }, { wide }, { false },
            gameForeground = { wide = elapsed >= 900L; true },
            launch = { error("already in game") }, fallback = { error("already in game") },
            nowMs = { elapsed },
        ) { elapsed += it; wide = elapsed >= 900L }
        assertTrue(ready)
        assertEquals(900L, elapsed)
    }

    @Test fun foregroundLookupTimeCountsAgainstDeadline() {
        assertFalse(GameRunStart.awaitScreenReady(
            game, { false }, { true }, { false },
            gameForeground = { elapsed += 15001L; true },
            launch = { error("deadline passed") }, fallback = { error("deadline passed") },
            nowMs = { elapsed },
        ) { error("deadline passed") })
    }

    private val huaweiFocus = "  mFocusedApp=ActivityRecord{233607036 u0 $game/.MainActivity t367, isEmbedded=false}"

    @Test fun settingsOverTheLastGameActivityCannotAuthorizeContinue() {
        val focus = "mCurrentFocus=Window{abc u0 com.android.settings/.Settings}"
        assertEquals("", ShizukuInputBackend.focusedGame(sequenceOf(huaweiFocus, focus)))
        assertFalse(GameRunStart.recoveryAllowed(game, "", 0, false, 1600, 720))
        assertFalse(GameRunStart.recoveryAllowed(game, vivo, 0, false, 1600, 720))
        assertFalse(GameRunStart.recoveryAllowed(game, game, 1, false, 1600, 720))
        assertFalse(GameRunStart.recoveryAllowed(game, game, 0, true, 1600, 720))
        assertFalse(GameRunStart.recoveryAllowed(game, game, 0, false, 720, 1600))
        assertTrue(GameRunStart.recoveryAllowed(game, game, 0, false, 1600, 720))
    }

    @Test fun nonFullscreenFocusCannotFallThroughToLaunchOrCachedGame() {
        fun read(vararg lines: String) = ShizukuInputBackend.focusedGame(lines.asSequence())
        val blocked = BoundGameClient.WINDOW_BLOCKED
        assertEquals(game, read("Display: mDisplayId=0", huaweiFocus, "Display: mDisplayId=4", "mFocusedApp=null"))
        assertEquals(blocked, read("Display: mDisplayId=4", huaweiFocus))
        assertEquals(blocked, read(huaweiFocus.replace("false", "true")))
        assertEquals(blocked, read(huaweiFocus, "mFocusedRootTask=Task{abc #367 mode=split-screen}"))
        assertTrue(GameRunStart.blocked(1, false, null))
        assertTrue(GameRunStart.blocked(0, true, null))
        val channels = GameRunStart.Channels(InputMode.SHIZUKU, true) { 0 }
        var window: String? = null
        assertFalse(GameRunStart.awaitScreenReady(game, { false }, { true }, { false },
            { channels.foreground(game, game) { blocked.also { window = it } } },
            { error("launch") }, { error("retry") }, windowBlocked = { GameRunStart.blocked(0, false, window) }
        ) { error("wait") })
        assertEquals(blocked, window)
    }

    @Test fun y700AlreadyFocusedGameRefreshesPortraitGrantAndStartsAgainWithoutAnyLaunch() {
        var cached = tablet(DisplayGeometryResolver.ROTATION_0)
        val live = tablet(DisplayGeometryResolver.ROTATION_90)
        var resizes = 0
        repeat(2) {
            val ready = GameRunStart.awaitScreenReady(
                game, { false }, { live.refreshLandscape(true, cached) { cached = it; resizes++ } },
                { false }, {
                    val lines = sequenceOf("mFocusedApp=null", huaweiFocus)
                    ShizukuInputBackend.focusedGame(lines) == game
                },
                { error("already in Huawei lobby") }, { error("no shell launch") },
            ) { error("no polling delay for confirmed game") }
            assertTrue(ready)
            assertEquals(1280 to 802, cached.captureWidth to cached.captureHeight)
        }
        assertEquals(1, resizes)
    }

    @Test fun missingFocusDuringCompositionIsNeitherDesktopNorPermissionToRun() {
        var reads = 0
        assertTrue(GameRunStart.awaitScreenReady(
            game, { false }, { true }, { false }, { if (++reads == 1) null else true },
            { error("no relaunch") }, { error("no fallback") }, { elapsed },
        ) { elapsed += it })
        assertEquals(2, reads)
        assertEquals(750L, elapsed)
        assertFalse(GameRunStart.awaitScreenReady(
            game, { false }, { true }, { false }, { null },
            { error("unverified focus") }, { error("unverified focus") }, { elapsed },
        ) { elapsed += it })
    }

    @Test fun windowFocusPreservesUserAndRejectsDesktopAndAmbiguousDisplays() {
        fun read(vararg lines: String) = ShizukuInputBackend.focusedGame(lines.asSequence())
        val home = "mFocusedApp=ActivityRecord{150632174 u0 com.zui.launcher/.drawer.NormalLauncher t6, isEmbedded=false}"
        assertEquals("", read(home))
        assertNull(read("mFocusedApp=null"))
        assertNull(read(home, huaweiFocus))
        assertEquals("u10:$game", read(huaweiFocus.replace("u0 ", "u10 ")))
        assertEquals("", read(huaweiFocus.replace(".MainActivity", ".NotTheGame")))
        assertEquals(game, read(huaweiFocus.replace("/.MainActivity", "/$game.MainActivity")))
    }
}
