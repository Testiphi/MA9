package com.ma9.host.runtime

import com.ma9.host.input.DualInputRouter
import com.ma9.host.input.InputBackend
import com.ma9.host.input.InputMode
import com.ma9.host.input.finishAccessibilityGesture
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

class InputChannelSuspendControllerTest {

    private class FakeBackend(override val name: String) : InputBackend {
        @Volatile var ready = false
        var swipeResult: () -> Boolean = { true }
        val releases = mutableListOf<String>()
        override val supportsMultitouch: Boolean = name == "shizuku"
        override fun isReady(): Boolean = ready
        override fun tap(x: Int, y: Int, contact: Int): Boolean = ready
        override fun swipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int, contact: Int) =
            ready && swipeResult()
        override fun touchDown(x: Int, y: Int, contact: Int): Boolean = ready
        override fun touchMove(x: Int, y: Int, contact: Int): Boolean = ready
        override fun touchUp(contact: Int): Boolean = true
        override fun releaseAll() { releases.add("release") }
    }

    @Volatile private var nowMs = 10_000L
    private val logs = mutableListOf<String>()
    private val shizuku = FakeBackend("shizuku")
    private val a11y = FakeBackend("accessibility")
    private val router = DualInputRouter(
        shizuku = shizuku,
        accessibility = a11y,
        clockMs = { nowMs },
        logSink = {},
    )
    private lateinit var controller: InputChannelSuspendController

    @Test fun recoveredTouchNeedsStableGameAndExplicitConsentAndRejectsStaleSamples() {
        a11y.ready = false
        controller.evaluateNow()
        a11y.ready = true
        controller.onChannelStateChanged()
        assertEquals(InputChannelSuspendController.RETURN_TO_GAME, controller.waitingPrompt())
        assertFalse(controller.resumeByUser())
        fun sample(key: String?) = controller.observeGame(controller.probeGeneration(), key)
        assertFalse(sample(null))
        assertFalse(sample("game90"))
        nowMs += 750
        assertFalse(sample("game270"))
        nowMs += 749
        assertFalse(sample("game270"))
        nowMs++
        assertTrue(sample("game270"))
        assertEquals("触控已恢复，点击继续运行", controller.waitingPrompt())
        assertTrue(EmergencyStopBus.isWaitingForInput())
        val stale = controller.probeGeneration()
        assertFalse(sample(null))
        assertFalse(controller.observeGame(stale, "game270"))
        assertFalse(controller.resumeByUser())
        assertFalse(sample("game270"))
        nowMs += 1000
        assertTrue(sample("game270"))
        assertTrue(controller.resumeByUser())
        assertEquals(HostRunState.RUNNING, EmergencyStopBus.currentState())
    }

    @Test fun blockedGesturesRequireRealRebindEvenWithOtherChannelAvailable() {
        shizuku.ready = true
        val epoch = EmergencyStopBus.captureEpoch()
        controller.accessibilityChanged(true, false)
        assertTrue(EmergencyStopBus.isWaitingForInput())
        assertFalse(EmergencyStopBus.inputStillCurrent(epoch))
        assertEquals(QueueRunPolicy.GESTURES_BLOCKED, controller.waitingPrompt())
        assertFalse(controller.observeGame(controller.probeGeneration(), "game"))
        controller.accessibilityChanged(false, true)
        returnToStableGame()
        assertTrue(controller.resumeByUser())
        assertFalse(EmergencyStopBus.inputStillCurrent(epoch))
    }

    @Test fun blockedTimeoutKeepsExactStopHint() {
        controller.accessibilityChanged(true, false)
        nowMs += 60_000
        controller.evaluateNow()
        assertTrue(EmergencyStopBus.isStopping())
        assertEquals(QueueRunPolicy.GESTURES_BLOCKED, QueueRunPolicy.stopHint(EmergencyStopBus.lastReason!!))
    }

    @Test fun losingProjectionInvalidatesEarlierFocusRecoveryConsent() {
        controller.suspendForRecovery("game_focus_lost")
        assertEquals(InputChannelSuspendController.GAME_LOST, controller.waitingPrompt())
        assertTrue(a11y.releases.isNotEmpty())
        returnToStableGame()
        controller.suspendForRecovery("projection_revoked")
        assertFalse(controller.resumeByUser())
        returnToStableGame()
        assertTrue(controller.resumeByUser())
    }

    private fun returnToStableGame() {
        assertFalse(controller.resumeByUser())
        assertFalse(controller.observeGame(controller.probeGeneration(), "game"))
        nowMs += 750L
        assertTrue(controller.observeGame(controller.probeGeneration(), "game"))
    }

    @Before
    fun setUp() {
        nowMs = 10_000L
        logs.clear()
        shizuku.ready = false
        a11y.ready = true
        EmergencyStopBus.clockMs = { nowMs }
        EmergencyStopBus.resetForNewRun()
        controller = InputChannelSuspendController(
            isInputReady = router::isReady,
            isMultitouchReady = router::isMultitouchReady,
            releaseInputs = { router.releaseAll() },
            timeoutMs = 60_000L,
            clockMs = { nowMs },
            onLog = { logs.add(it) },
        )
        controller.beginRun(requiresInput = true)
    }

    @After
    fun tearDown() {
        controller.endRun()
        EmergencyStopBus.markIdle()
        EmergencyStopBus.clockMs = { System.nanoTime() / 1_000_000L }
    }

    @Test
    fun cancelledSwipeDoesNotDisconnectOrReplayButUnbindingImmediatelySuspends() {
        EmergencyStopBus.markIdle()
        assertTrue(router.selectMode(InputMode.ACCESSIBILITY))
        EmergencyStopBus.resetForNewRun()
        var attempts = 0
        a11y.swipeResult = { finishAccessibilityGesture(++attempts == 2) { a11y.ready } }
        fun swipe() = router.swipe(1145, 585, 425, 585, 320)
        assertFalse(swipe())
        assertEquals(1, attempts)
        assertTrue(controller.evaluateNow())
        assertEquals(HostRunState.RUNNING, EmergencyStopBus.currentState())
        assertTrue(a11y.releases.isEmpty() && logs.isEmpty())
        assertTrue(swipe())
        assertEquals(2, attempts)

        a11y.swipeResult = {
            a11y.ready = false
            controller.onChannelStateChanged()
            finishAccessibilityGesture(false) { a11y.ready }
        }
        assertFalse(swipe())
        assertEquals(HostRunState.WAITING_INPUT, EmergencyStopBus.currentState())
        assertFalse(controller.isCurrentlyReady())
        assertEquals(listOf("release"), a11y.releases)
        assertFalse(controller.resumeByUser())
    }

    @Test
    fun inspectionHoldsBothSwipeOutcomesUntilTheNextReadinessProbeIsSafe() {
        for (completed in listOf(true, false)) {
            val epoch = EmergencyStopBus.captureEpoch()
            val callback = CountDownLatch(1)
            val probed = CountDownLatch(1)
            a11y.swipeResult = {
                check(EmergencyStopBus.pause("overlay_inspect_hold"))
                finishAccessibilityGesture(completed) { callback.countDown(); a11y.ready }
            }
            val worker = FutureTask {
                val sent = router.swipe(1145, 585, 425, 585, 320)
                EmergencyStopBus.awaitComposition()
                val ready = controller.isCurrentlyReady() && EmergencyStopBus.captureEpoch() >= 0
                probed.countDown()
                sent to ready
            }
            Thread(worker).apply { isDaemon = true }.start()
            try {
                assertTrue(callback.await(2, TimeUnit.SECONDS))
                assertFalse(probed.await(80, TimeUnit.MILLISECONDS))
                assertEquals(-1L, EmergencyStopBus.captureEpoch())
                assertTrue(controller.isCurrentlyReady())
                controller.onChannelStateChanged()
                assertEquals(HostRunState.PAUSED, EmergencyStopBus.currentState())
                assertTrue(logs.isEmpty())
                assertTrue(controller.resumeByUser())
                assertEquals(completed to true, worker.get(2, TimeUnit.SECONDS))
                assertFalse(EmergencyStopBus.inputStillCurrent(epoch))
            } finally {
                worker.cancel(true)
            }
        }
    }

    @Test
    fun unbindingDuringInspectionSuspendsImmediatelyAndStopWakesGestureWorker() {
        assertTrue(EmergencyStopBus.pause("overlay_inspect_hold"))
        val callback = CountDownLatch(1)
        val worker = FutureTask { finishAccessibilityGesture(true) { callback.countDown(); a11y.ready } }
        Thread(worker).apply { isDaemon = true }.start()
        try {
            assertTrue(callback.await(2, TimeUnit.SECONDS))
            a11y.ready = false
            controller.onChannelStateChanged()
            assertEquals(HostRunState.WAITING_INPUT, EmergencyStopBus.currentState())
            assertFalse(controller.resumeByUser())
            EmergencyStopBus.triggerStop("overlay_stop_button")
            assertFalse(worker.get(2, TimeUnit.SECONDS))
        } finally {
            worker.cancel(true)
        }
    }

    @Test
    fun disconnectTransitionsToWaitingInputWithPlainPromptAndInvalidatesCaptureEpoch() {
        val beforeEpoch = EmergencyStopBus.captureEpoch()
        assertTrue(beforeEpoch >= 0L)
        assertTrue(controller.evaluateNow())

        a11y.ready = false
        assertFalse(router.isReady())
        assertFalse(controller.evaluateNow())

        assertEquals(HostRunState.WAITING_INPUT, EmergencyStopBus.currentState())
        assertTrue(EmergencyStopBus.isWaitingForInput())
        assertFalse(EmergencyStopBus.isStopping())
        assertEquals(-1L, EmergencyStopBus.captureEpoch())
        assertFalse(EmergencyStopBus.inputStillCurrent(beforeEpoch))
        assertEquals(listOf("release"), a11y.releases)
        assertEquals(listOf("release"), shizuku.releases)
        assertTrue(logs.any { it.contains(InputChannelSuspendController.CAPSULE_PROMPT_ZH) })
        val text = logs.joinToString() + controller.waitingPrompt()
        assertTrue("MA9 无障碍触控服务" in text && "省电" in text)
        assertFalse("Shizuku" in text || "Stellar" in text)
    }

    @Test fun explicitMultitouchConnectionKeepsItsOwnGuidance() {
        val pinned = InputChannelSuspendController({ false }, usesAccessibility = { false })
        assertEquals(InputChannelSuspendController.MULTITOUCH_PROMPT_ZH, pinned.waitingPrompt())
    }

    @Test
    fun disconnectOfOneChannelLeavesBasicRunWithOtherChannel() {
        shizuku.ready = true
        val beforeEpoch = EmergencyStopBus.captureEpoch()

        a11y.ready = false
        controller.onChannelStateChanged()
        assertTrue(controller.evaluateNow())

        a11y.ready = true
        shizuku.ready = false
        controller.onChannelStateChanged()
        assertTrue(controller.evaluateNow())
        assertEquals(beforeEpoch, EmergencyStopBus.captureEpoch())
        assertEquals(HostRunState.RUNNING, EmergencyStopBus.currentState())
        assertTrue(a11y.releases.isEmpty())
        assertTrue(shizuku.releases.isEmpty())
    }

    @Test
    fun shizukuOnlyRunSuspendsAndWaitsForUserAfterAccessibilityTakesOver() {
        shizuku.ready = true
        a11y.ready = false
        assertTrue(controller.evaluateNow())
        val beforeEpoch = EmergencyStopBus.captureEpoch()

        shizuku.ready = false
        controller.onChannelStateChanged()
        assertEquals(HostRunState.WAITING_INPUT, EmergencyStopBus.currentState())
        assertEquals(listOf("release"), shizuku.releases)

        a11y.ready = true
        controller.onChannelStateChanged()
        assertEquals(HostRunState.WAITING_INPUT, EmergencyStopBus.currentState())
        returnToStableGame()
        assertEquals(InputChannelSuspendController.CAPSULE_READY_ZH, controller.waitingPrompt())
        assertTrue(controller.resumeByUser())
        assertFalse(EmergencyStopBus.inputStillCurrent(beforeEpoch))
    }

    @Test
    fun requiredMultitouchWaitsForShizukuEvenWithAccessibilityConnected() {
        shizuku.ready = true
        controller.beginRun(requiresInput = true, requiresMultitouch = true)
        assertTrue(controller.activeRunRequiresMultitouch)
        assertTrue(controller.evaluateNow())

        shizuku.ready = false
        controller.onChannelStateChanged()
        assertTrue(router.isReady())
        assertEquals(HostRunState.WAITING_INPUT, EmergencyStopBus.currentState())
        assertEquals(InputChannelSuspendController.MULTITOUCH_PROMPT_ZH, controller.waitingPrompt())
        assertFalse(controller.resumeByUser())

        shizuku.ready = true
        controller.onChannelStateChanged()
        assertEquals(HostRunState.WAITING_INPUT, EmergencyStopBus.currentState())
        returnToStableGame()
        assertTrue(controller.resumeByUser())
    }

    @Test
    fun reconnectAwaitsUserContinueAndInvalidatesOldFrame() {
        val beforeEpoch = EmergencyStopBus.captureEpoch()
        a11y.ready = false
        assertFalse(controller.evaluateNow())
        assertEquals(HostRunState.WAITING_INPUT, EmergencyStopBus.currentState())

        val started = CountDownLatch(1)
        val finished = CountDownLatch(1)
        val returnedStopping = AtomicBoolean(true)
        val worker = Thread {
            started.countDown()
            returnedStopping.set(controller.waitIfSuspendedOrStopping())
            finished.countDown()
        }
        worker.start()
        assertTrue(started.await(2, TimeUnit.SECONDS))
        assertFalse(finished.await(80, TimeUnit.MILLISECONDS))

        // 45 seconds pass while user re-enables Accessibility
        nowMs += 45_000L
        a11y.ready = true
        controller.onChannelStateChanged()
        assertFalse(finished.await(80, TimeUnit.MILLISECONDS))
        assertEquals(HostRunState.WAITING_INPUT, EmergencyStopBus.currentState())
        returnToStableGame()
        assertEquals(InputChannelSuspendController.CAPSULE_READY_ZH, controller.waitingPrompt())
        assertTrue(controller.resumeByUser())

        assertTrue(finished.await(2, TimeUnit.SECONDS))
        assertFalse(returnedStopping.get())
        assertEquals(HostRunState.RUNNING, EmergencyStopBus.currentState())
        // The task stays parked throughout both permission repair and the stable-screen interval.
        assertEquals(45_000L + 750L, EmergencyStopBus.totalSuspendedMillis())
        // Stale frame from before disconnect remains rejected; fresh capture succeeds.
        assertFalse(EmergencyStopBus.inputAllowedSince(beforeEpoch))
        assertTrue(EmergencyStopBus.inputAllowedSince(EmergencyStopBus.captureEpoch()))
        assertTrue(logs.any { it.contains("输入挂起") })
    }

    @Test
    fun disconnectExceedingTimeoutTriggersSafeStopAndWakesWorker() {
        a11y.ready = false
        assertFalse(controller.evaluateNow())

        val finished = CountDownLatch(1)
        val returnedStopping = AtomicBoolean(false)
        val worker = Thread {
            returnedStopping.set(controller.waitIfSuspendedOrStopping())
            finished.countDown()
        }
        worker.start()

        // Just before timeout: still waiting, not stopped
        nowMs += 59_000L
        assertFalse(controller.evaluateNow())
        assertEquals(HostRunState.WAITING_INPUT, EmergencyStopBus.currentState())
        assertFalse(EmergencyStopBus.isStopping())

        // Cross timeout threshold -> safe stop (never game restart)
        nowMs += 2_000L
        assertFalse(controller.evaluateNow())
        assertTrue(EmergencyStopBus.isStopping())
        assertEquals(InputChannelSuspendController.REASON_TIMEOUT, EmergencyStopBus.lastReason)
        assertTrue(finished.await(2, TimeUnit.SECONDS))
        assertTrue(returnedStopping.get())
        assertTrue(logs.any { it.contains("安全停机") && it.contains("未重启游戏") })
    }

    @Test
    fun manualUserPauseIsNeverOverriddenByChannelReconnect() {
        assertTrue(EmergencyStopBus.pause("user_pause"))
        assertEquals(HostRunState.PAUSED, EmergencyStopBus.currentState())

        a11y.ready = false
        controller.onChannelStateChanged()
        assertEquals(HostRunState.WAITING_INPUT, EmergencyStopBus.currentState())
        assertFalse(controller.resumeByUser())

        a11y.ready = true
        controller.onChannelStateChanged()
        assertEquals(HostRunState.WAITING_INPUT, EmergencyStopBus.currentState())
    }

    @Test
    fun readOnlyRunDoesNotSuspendWhenInputChannelIsOffline() {
        controller.beginRun(requiresInput = false)
        a11y.ready = false
        assertFalse(router.isReady())
        assertTrue(controller.evaluateNow())
        assertEquals(HostRunState.RUNNING, EmergencyStopBus.currentState())
        assertFalse(controller.waitIfSuspendedOrStopping())
    }

    @Test
    fun userStopDuringWaitingInputWakesBlockedWorkerImmediately() {
        a11y.ready = false
        assertFalse(controller.evaluateNow())

        val finished = CountDownLatch(1)
        val returnedStopping = AtomicBoolean(false)
        Thread {
            returnedStopping.set(controller.waitIfSuspendedOrStopping())
            finished.countDown()
        }.start()

        EmergencyStopBus.triggerStop("overlay_stop_button")
        assertTrue(finished.await(2, TimeUnit.SECONDS))
        assertTrue(returnedStopping.get())
        assertEquals(HostRunState.STOPPING, EmergencyStopBus.currentState())
    }
}
