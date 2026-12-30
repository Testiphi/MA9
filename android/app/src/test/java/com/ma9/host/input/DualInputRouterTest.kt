package com.ma9.host.input

import com.ma9.host.runtime.EmergencyStopBus
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test

class DualInputRouterTest {
    private class Fake(override val name: String) : InputBackend {
        var ready = true
        var accepted = true
        var probe: () -> Unit = {}
        var during: (String) -> Unit = {}
        val sent = mutableListOf<String>()
        override var supportsMultitouch = name == "primary"
        override fun isReady(): Boolean { probe(); return ready }
        private fun record(op: String): Boolean { sent.add(op); during(op); return accepted }
        override fun tap(x: Int, y: Int, contact: Int) = record("tap")
        override fun swipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int, contact: Int) = record("swipe")
        override fun touchDown(x: Int, y: Int, contact: Int) = record("down")
        override fun touchMove(x: Int, y: Int, contact: Int) = record("move")
        override fun touchUp(contact: Int) = record("up")
        override fun releaseAll() { record("release") }
    }

    private var nowMs = 1_000L
    private val logs = mutableListOf<String>()
    private val primary = Fake("primary")
    private val fallback = Fake("fallback")
    private val router = DualInputRouter(
        shizuku = primary,
        accessibility = fallback,
        failureThreshold = 2,
        cooldownMs = 30_000L,
        clockMs = { nowMs },
        logSink = { logs.add(it) },
    )
    private val bus = EmergencyStopBus

    @Before fun start() {
        nowMs = 1_000L
        logs.clear()
        bus.resetForNewRun()
    }

    @After fun finish() = bus.markIdle()

    @Test fun bothChannelsWaitOnlyTheRemainingGapOnTheSelectedBackend() {
        for (mode in listOf(InputMode.SHIZUKU, InputMode.ACCESSIBILITY)) {
            val waits = mutableListOf<Long>()
            val selected = DualInputRouter(primary, fallback, initialMode = mode, clockMs = { nowMs },
                sleeper = { waits.add(it); nowMs += it }).selectForInput()!!
            for ((delay, slot) in listOf(0L to 2, 13L to 0, 40L to 2, 5L to 3)) {
                assertTrue(selected.touchDown(1, 1, 1))
                assertTrue(selected.touchUp(1))
                nowMs += delay
                assertTrue(selected.tap(2, 2, slot))
                assertTrue(selected.tap(2, 2, slot))
            }
            assertEquals(listOf(40L, 27L), waits)
        }
    }

    @Test fun customGapAlsoAppliesToNitroDownButNeverAfterAnUnownedRelease() {
        val waits = mutableListOf<Long>()
        val r = DualInputRouter(primary, fallback, preNitroReleaseGapMs = 32L,
            clockMs = { nowMs }, sleeper = { waits.add(it); nowMs += it })
        assertTrue(r.touchUp(1))
        assertTrue(r.tap(2, 2, 2))
        assertTrue(r.touchDown(1, 1, 1))
        assertTrue(r.touchUp(1))
        assertTrue(r.touchDown(2, 2, 2))
        assertTrue(r.touchUp(2))
        assertEquals(listOf(32L), waits)
    }

    @Test fun releaseDuringGapCancelsTapAndDoesNotTripTheBreaker() {
        lateinit var r: DualInputRouter
        r = DualInputRouter(primary, fallback, clockMs = { nowMs }, sleeper = { r.releaseAll() })
        assertTrue(r.touchDown(1, 1, 1))
        assertTrue(r.touchUp(1))
        assertFalse(r.tap(2, 2, 2))
        assertFalse("tap" in primary.sent)
        assertEquals(0, r.consecutiveFailureCount)
    }

    @Test fun accessibilityCanOwnAllSlotsWhilePrimaryIsOfflineOrCoolingDown() {
        fallback.supportsMultitouch = true
        primary.ready = false
        assertTrue(router.isMultitouchReady())
        assertTrue(router.supportsMultitouch)
        assertEquals(fallback.name, router.selectForInput(multitouch = true)?.name)
        primary.ready = true
        primary.accepted = false
        repeat(2) { assertFalse(router.tap(1, 2)) }
        assertTrue(router.isDegradedToAccessibility)
        assertTrue(router.supportsMultitouch)
        val drift = requireNotNull(router.selectForInput(multitouch = true))
        assertTrue(drift.touchDown(1, 2, 1))
        nowMs += 30_001
        primary.accepted = true
        val route = requireNotNull(router.selectForInput(multitouch = true))
        assertTrue(route.tap(3, 4, 3))
        assertTrue(router.swipe(3, 4, 5, 6, 200, 3))
        assertTrue(drift.touchUp(1))
        assertEquals(listOf("down", "tap", "swipe", "up"), fallback.sent)
        assertEquals(listOf("tap", "tap"), primary.sent)
    }

    @Test fun accessibilityNeverProbesShizukuEvenDuringReadinessChecksAndRelease() {
        primary.probe = { error("Shizuku must stay dormant") }
        val only = DualInputRouter(primary, fallback, initialMode = InputMode.ACCESSIBILITY)
        assertTrue(only.isReady())
        assertFalse(only.supportsMultitouch)
        assertFalse(only.isMultitouchReady())
        assertNull(only.selectForInput(multitouch = true))
        assertEquals(fallback.name, only.name)
        assertTrue(only.touchDown(3, 4))
        assertTrue(only.touchUp())
        assertTrue(only.tap(8, 9))
        only.releaseAll()
        fallback.ready = false
        assertFalse(only.isReady())
        assertFalse(only.swipe(1, 2, 3, 4, 150))
        assertTrue(primary.sent.isEmpty())
        assertEquals(listOf("down", "up", "tap", "release"), fallback.sent)
    }

    @Test fun shizukuFailuresNeverSwitchOrProbeAccessibilityInPinnedMode() {
        fallback.probe = { error("accessibility must not be consulted") }
        val only = DualInputRouter(primary, fallback, initialMode = InputMode.SHIZUKU)
        assertTrue(only.supportsMultitouch)
        assertTrue(only.isMultitouchReady())
        primary.accepted = false
        repeat(3) { assertFalse(only.tap(4, 5)) }
        assertFalse(only.isDegradedToAccessibility)
        primary.ready = false
        assertFalse(only.isReady())
        assertNull(only.selectForInput())
        only.releaseAll()
        assertEquals(listOf("tap", "tap", "tap", "release"), primary.sent)
        assertTrue(fallback.sent.isEmpty())
    }

    @Test fun modeSelectionIsPersistentByKeyAndCannotMigrateAnActiveGesture() {
        for (mode in InputMode.entries) assertEquals(mode, InputMode.parse(mode.key))
        assertEquals(InputMode.AUTO, InputMode.parse("unknown"))
        assertEquals(InputMode.AUTO, InputMode.parse(null))
        val previouslySelected = router.selectForInput()!!
        assertFalse(router.selectMode(InputMode.ACCESSIBILITY))
        bus.markIdle()
        assertTrue(router.selectMode(InputMode.ACCESSIBILITY))
        bus.resetForNewRun()
        assertFalse(previouslySelected.tap(1, 2))
        assertTrue(router.tap(2, 3))
        assertTrue(primary.sent.isEmpty())
        assertEquals(listOf("tap"), fallback.sent)
    }

    @Test fun failedTapAcknowledgementDoesNotResend() {
        primary.accepted = false
        assertFalse(router.tap(1, 2))
        assertEquals(listOf("tap"), primary.sent)
        assertTrue(fallback.sent.isEmpty())
    }

    @Test fun failedSwipeAcknowledgementDoesNotResend() {
        primary.accepted = false
        assertFalse(router.swipe(1, 2, 3, 4, 260))
        assertEquals(listOf("swipe"), primary.sent)
        assertTrue(fallback.sent.isEmpty())
    }

    @Test fun primaryOfflineBeforeDispatchCanUseAccessibilityOnce() {
        primary.ready = false
        assertFalse(router.supportsMultitouch)
        assertTrue(router.tap(1, 2))
        assertTrue(router.swipe(1, 2, 3, 4, 260))
        assertTrue(router.touchDown(1, 2, 1))
        assertTrue(router.touchMove(1, 2, 1))
        assertTrue(router.touchUp(1))
        assertEquals(listOf("tap", "swipe", "down", "move", "up"), fallback.sent)
        assertTrue(primary.sent.isEmpty())
    }

    @Test fun shizukuOnlyCanDispatchAndRequiredMultitouchCannotUseAccessibility() {
        fallback.ready = false
        assertTrue(router.isReady())
        assertTrue(router.tap(1, 2))
        assertEquals(listOf("tap"), primary.sent)
        assertTrue(fallback.sent.isEmpty())

        fallback.ready = true
        primary.ready = false
        assertTrue(router.isReady())
        assertFalse(router.isMultitouchReady())
        assertNull(router.selectForInput(multitouch = true))
        assertTrue(fallback.sent.isEmpty())
    }

    @Test fun selectedBackendRejectsEveryInputFromBeforeDisconnectEvenAfterContinue() {
        val selected = requireNotNull(router.selectForInput())
        assertTrue(bus.suspendForInputDisconnect())
        assertTrue(bus.resumeFromInputDisconnect())

        assertFalse(selected.tap(1, 2))
        assertFalse(selected.swipe(1, 2, 3, 4, 260))
        assertFalse(selected.touchDown(1, 2))
        assertFalse(selected.touchMove(1, 2))
        assertTrue(primary.sent.isEmpty() && fallback.sent.isEmpty())
    }

    @Test fun disconnectedHoldIsNeverMovedOrReleasedOnAnotherBackend() {
        assertTrue(router.touchDown(1, 2, 1))
        primary.ready = false

        assertFalse(router.touchMove(2, 3, 1))
        assertTrue(router.touchUp(1))
        assertTrue(router.tap(4, 5))
        assertEquals(listOf("down", "up"), primary.sent)
        assertEquals(listOf("tap"), fallback.sent)
    }

    @Test fun pauseDuringBackendProbeInvalidatesEvenAResumedAction() {
        primary.probe = { check(bus.pause()); check(bus.resume()) }
        for (online in listOf(true, false)) {
            primary.ready = online
            assertFalse(router.tap(1, 2))
            assertFalse(router.swipe(1, 2, 3, 4, 260))
            assertFalse(router.touchDown(1, 2, 1))
            assertFalse(router.touchMove(1, 2, 1))
        }
        assertTrue(primary.sent.isEmpty() && fallback.sent.isEmpty())
    }

    @Test fun stopAllowsReleaseOnly() {
        assertTrue(router.touchDown(1, 2, 1))
        assertTrue(router.touchMove(3, 4, 1))
        bus.triggerStop()
        assertFalse(router.tap(1, 2))
        assertFalse(router.swipe(1, 2, 3, 4, 260))
        assertFalse(router.touchDown(1, 2, 1))
        assertFalse(router.touchMove(1, 2, 1))
        assertTrue(router.touchUp(1))
        router.releaseAll()
        assertEquals(listOf("down", "move", "up", "release"), primary.sent)
        assertEquals(listOf("release"), fallback.sent)
    }

    @Test fun inactiveTasksCannotDispatchViaEitherBackend() {
        for (online in listOf(true, false)) {
            primary.ready = online
            bus.resetForNewRun()
            bus.pause()
            assertFalse(router.tap(1, 2))
            bus.markStopped()
            assertFalse(router.swipe(1, 2, 3, 4, 260))
            bus.markIdle()
            assertFalse(router.tap(1, 2))
        }
        assertTrue(primary.sent.isEmpty() && fallback.sent.isEmpty())
    }

    @Test fun knownGoodActionsAreNotDuplicated() {
        assertTrue(router.tap(1, 2))
        assertTrue(router.swipe(1, 2, 3, 4, 260))
        assertEquals(listOf("tap", "swipe"), primary.sent)
        assertTrue(fallback.sent.isEmpty())
    }

    @Test fun consecutiveTapAndSwipeFailuresTripCircuitBreakerToAccessibilityAndLog() {
        primary.accepted = false
        assertFalse(router.tap(10, 20))
        assertFalse(router.isDegradedToAccessibility)
        assertEquals(1, router.consecutiveFailureCount)
        assertTrue(logs.isEmpty())

        assertFalse(router.swipe(10, 20, 30, 40, 260))
        assertTrue(router.isDegradedToAccessibility)
        assertEquals("fallback", router.name)
        assertFalse(router.supportsMultitouch)
        assertEquals(listOf("tap", "swipe"), primary.sent)
        assertTrue(fallback.sent.isEmpty()) // Never double-sends the failing dispatch itself.
        assertEquals(1, logs.size)
        assertTrue(logs.single().contains("降级"))

        // During cooldown, subsequent inputs go directly to accessibility without calling primary.
        nowMs += 5_000L
        assertTrue(router.tap(11, 22))
        assertTrue(router.swipe(11, 22, 33, 44, 260))
        assertEquals(listOf("tap", "swipe"), primary.sent)
        assertEquals(listOf("tap", "swipe"), fallback.sent)
    }

    @Test fun successBetweenFailuresResetsConsecutiveStreak() {
        primary.accepted = false
        assertFalse(router.tap(1, 2))
        assertEquals(1, router.consecutiveFailureCount)

        primary.accepted = true
        assertTrue(router.swipe(1, 2, 3, 4, 260))
        assertEquals(0, router.consecutiveFailureCount)
        assertFalse(router.isDegradedToAccessibility)

        primary.accepted = false
        assertFalse(router.tap(1, 2))
        assertEquals(1, router.consecutiveFailureCount)
        assertFalse(router.isDegradedToAccessibility)
        assertTrue(logs.isEmpty())
    }

    @Test fun doesNotDegradeWhenAccessibilityIsNotReady() {
        primary.accepted = false
        fallback.ready = false
        assertFalse(router.tap(1, 2))
        assertFalse(router.swipe(1, 2, 3, 4, 260))
        assertFalse(router.isDegradedToAccessibility)
        assertTrue(logs.isEmpty())
        assertTrue(fallback.sent.isEmpty())

        // Once accessibility becomes ready, the next primary failure trips the circuit breaker.
        fallback.ready = true
        assertFalse(router.tap(1, 2))
        assertTrue(router.isDegradedToAccessibility)
        assertEquals(1, logs.size)
        assertTrue(router.tap(5, 6))
        assertEquals(listOf("tap"), fallback.sent)
    }

    @Test fun cooldownExpiryProbesShizukuAndRecoversOnSuccess() {
        primary.accepted = false
        assertFalse(router.tap(1, 2))
        assertFalse(router.tap(1, 2))
        assertTrue(router.isDegradedToAccessibility)

        // Before cooldown expires, stays on accessibility even if primary recovers.
        primary.accepted = true
        nowMs += 29_999L
        assertTrue(router.tap(3, 4))
        assertEquals(listOf("tap", "tap"), primary.sent)
        assertEquals(listOf("tap"), fallback.sent)
        assertTrue(router.isDegradedToAccessibility)

        // At cooldown expiry, half-open probes primary and restores primary on success.
        nowMs += 1L
        assertTrue(router.swipe(1, 2, 3, 4, 260))
        assertFalse(router.isDegradedToAccessibility)
        assertEquals("primary", router.name)
        assertTrue(router.supportsMultitouch)
        assertEquals(listOf("tap", "tap", "swipe"), primary.sent)
        assertEquals(2, logs.size)
        assertTrue(logs.last().contains("恢复"))

        // Subsequent inputs stay on primary.
        assertTrue(router.tap(5, 6))
        assertEquals(listOf("tap", "tap", "swipe", "tap"), primary.sent)
        assertEquals(listOf("tap"), fallback.sent)
    }

    @Test fun failedRecoveryProbeAfterCooldownReopensCircuit() {
        primary.accepted = false
        assertFalse(router.tap(1, 2))
        assertFalse(router.tap(1, 2))
        assertTrue(router.isDegradedToAccessibility)

        // Cooldown expires while primary still rejects taps -> single failed probe extends cooldown.
        nowMs += 30_000L
        assertFalse(router.tap(3, 4))
        assertTrue(router.isDegradedToAccessibility)
        assertEquals(listOf("tap", "tap", "tap"), primary.sent)
        assertEquals(2, logs.size)
        assertTrue(logs.last().contains("探活失败"))

        // Next call during extended cooldown routes directly to accessibility.
        nowMs += 10_000L
        assertTrue(router.tap(5, 6))
        assertEquals(listOf("tap", "tap", "tap"), primary.sent)
        assertEquals(listOf("tap"), fallback.sent)
    }

    @Test fun offlinePrimaryAtCooldownExpiryExtendsCooldownWithoutFailingAction() {
        primary.accepted = false
        assertFalse(router.tap(1, 2))
        assertFalse(router.tap(1, 2))
        assertTrue(router.isDegradedToAccessibility)

        primary.ready = false
        nowMs += 30_000L
        assertTrue(router.tap(3, 4))
        assertTrue(router.isDegradedToAccessibility)
        assertEquals(listOf("tap"), fallback.sent)
        assertEquals(listOf("tap", "tap"), primary.sent)
        assertEquals(2, logs.size)
        assertTrue(logs.last().contains("未就绪"))

        // Cooldown was extended by another 30s; even if primary comes back 10s later, wait for next window.
        primary.ready = true
        primary.accepted = true
        nowMs += 10_000L
        assertTrue(router.tap(5, 6))
        assertEquals(listOf("tap", "tap"), fallback.sent)
        assertTrue(router.isDegradedToAccessibility)

        // After the extended cooldown expires, probe succeeds and restores primary.
        nowMs += 20_000L
        assertTrue(router.tap(7, 8))
        assertFalse(router.isDegradedToAccessibility)
        assertEquals(listOf("tap", "tap", "tap"), primary.sent)
    }

    @Test fun pythonBridgeSelectForInputPathParticipatesInCircuitBreakerAndRecovery() {
        primary.accepted = false
        val diagEvents = mutableListOf<String>()
        router.addDiagListener { diagEvents.add(it) }

        val epoch = bus.captureEpoch()
        assertFalse(router.selectForInput(epoch)?.tap(1, 2) == true)
        assertFalse(router.selectForInput(epoch)?.swipe(1, 2, 3, 4, 260) == true)
        assertTrue(router.isDegradedToAccessibility)
        assertEquals(1, diagEvents.size)

        // Shizuku remains available for a required multi-touch task while basic input cools down.
        assertTrue(router.isMultitouchReady())
        assertEquals("primary", router.selectForInput(epoch, multitouch = true)?.name)
        assertTrue(router.selectForInput(epoch)?.tap(9, 9) == true)
        assertEquals(listOf("tap"), fallback.sent)

        // Active accessibility touch hold is not hijacked mid-gesture even if cooldown expires.
        assertTrue(router.selectForInput(epoch)?.touchDown(10, 10, 0) == true)
        nowMs += 30_000L
        primary.accepted = true
        assertTrue(router.selectForInput(epoch)?.touchMove(12, 12, 0) == true)
        assertTrue(router.touchUp(0))
        assertEquals(listOf("tap", "down", "move", "up"), fallback.sent)

        // Once released, next selectForInput probes primary and recovers.
        assertTrue(router.selectForInput(epoch)?.tap(20, 20) == true)
        assertFalse(router.isDegradedToAccessibility)
        assertEquals(2, diagEvents.size)
        assertTrue(diagEvents.last().contains("恢复"))
    }

    @Test fun halfOpenProbeDoesNotTriggerOnTouchDownOrTouchMoveAndStaysOnAccessibility() {
        primary.accepted = false
        assertFalse(router.tap(1, 2))
        assertFalse(router.tap(1, 2))
        assertTrue(router.isDegradedToAccessibility)

        // Cooldown expires and primary is ready & accepting, but caller initiates touchDown/touchMove
        // (e.g. TouchDrive drift hold). Half-open probe must NOT fire on touchDown/touchMove.
        nowMs += 30_000L
        primary.accepted = true
        val epoch = bus.captureEpoch()
        assertTrue(router.touchDown(100, 200, 0))
        assertTrue(router.touchMove(110, 200, 0))
        assertTrue(router.selectForInput(epoch)?.touchMove(120, 200, 0) == true)
        // Even a tap while touch hold is active must stay on accessibility and not probe primary.
        assertTrue(router.tap(300, 400))
        assertTrue(router.isDegradedToAccessibility)
        assertEquals(listOf("tap", "tap"), primary.sent)
        assertEquals(listOf("down", "move", "move", "tap"), fallback.sent)

        // Release hold; only now (no active touch) does an idle tap/swipe probe primary and recover.
        assertTrue(router.touchUp(0))
        assertEquals(listOf("down", "move", "move", "tap", "up"), fallback.sent)
        assertTrue(router.isDegradedToAccessibility)

        assertTrue(router.swipe(10, 20, 30, 40, 260))
        assertFalse(router.isDegradedToAccessibility)
        assertEquals(listOf("tap", "tap", "swipe"), primary.sent)
        assertEquals(2, logs.size)
        assertTrue(logs.last().contains("恢复"))
    }

    @Test fun lateDownAndMoveRepliesReleaseOnlyTheOriginalBackend() {
        for (operation in listOf("down", "move")) {
            primary.sent.clear()
            primary.during = { if (it == operation) router.releaseAll() }
            if (operation == "move") {
                assertTrue(router.touchDown(5, 6, 9))
                assertFalse(router.touchMove(6, 7, 9))
            } else assertFalse(router.touchDown(5, 6, 9))
            assertEquals(listOf("release", "up"), primary.sent.takeLast(2))
            assertFalse(fallback.sent.contains("up"))
            assertTrue(router.touchUp(9))
            assertEquals(1, primary.sent.count { it == "up" })
        }
    }

    @Test fun invalidEpochDuringDownCannotPinOrReuseTheSlot() {
        primary.during = { if (it == "down") { bus.pause(); bus.resume() } }
        assertFalse(router.touchDown(1, 2, 0))
        assertEquals(listOf("down", "up"), primary.sent)
        primary.during = {}
        assertTrue(router.touchDown(1, 2, 0))
        assertFalse(router.touchDown(1, 2, 10))
        assertFalse(router.touchDown(1, 2, -1))
        bus.pause()
        assertEquals(listOf("down", "up", "down", "up"), primary.sent)
    }

    @Test fun binderTimeoutDoesNotQueueSubsequentInputBehindStuckCall() {
        val latch = java.util.concurrent.CountDownLatch(1)
        try {
            assertThrows(java.util.concurrent.TimeoutException::class.java) {
                BinderDeadline.call(40L) {
                    while (latch.count != 0L) {
                        try { latch.await() } catch (_: InterruptedException) { /* Binder can ignore interruption. */ }
                    }
                }
            }
            assertTrue(BinderDeadline.call(1_000L) { true })
        } finally {
            latch.countDown()
        }
    }

    @Test fun concurrentReleaseDuringDownKeepsSlotReservedUntilLateUp() {
        val entered = java.util.concurrent.CountDownLatch(1)
        val reply = java.util.concurrent.CountDownLatch(1)
        val executor = java.util.concurrent.Executors.newSingleThreadExecutor()
        primary.during = { if (it == "down") { entered.countDown(); reply.await() } }
        try {
            val result = executor.submit<Boolean> { router.touchDown(1, 2, 5) }
            assertTrue(entered.await(2, java.util.concurrent.TimeUnit.SECONDS))
            router.releaseAll()
            assertFalse(router.touchDown(2, 3, 5))
            reply.countDown()
            assertFalse(result.get(2, java.util.concurrent.TimeUnit.SECONDS))
            assertEquals(listOf("down", "release", "up"), primary.sent)
        } finally {
            reply.countDown()
            executor.shutdownNow()
        }
    }

    @Test fun geometryInvalidationReleasesEverySlotWithoutWaitingForAnotherDispatch() {
        for (slot in 0..9) assertTrue(router.touchDown(1, 2, slot))
        bus.beginComposition()
        assertEquals(10, primary.sent.count { it == "up" })
        assertTrue(fallback.sent.isEmpty())
    }

    @Test fun releaseDuringReadinessProbeAlsoCancelsAnAlreadySelectedDown() {
        val selected = checkNotNull(router.selectForInput())
        primary.probe = router::releaseAll
        assertFalse(router.touchDown(10, 10, 0))
        assertFalse(selected.touchDown(10, 10, 0))
        assertFalse(primary.sent.contains("down"))
        primary.probe = {}
        assertTrue(router.touchDown(10, 10, 0))
        assertTrue(router.touchUp(0))
    }
}
