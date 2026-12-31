package com.ma9.host.runtime

import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference

/**
 * Explicit lifecycle states so overlay and MainActivity clearly distinguish:
 *   - IDLE: projection ready, no task running
 *   - RUNNING: task actively executing
 *   - PAUSED: task cooperatively suspended by user (zero capture/OCR/tap; can resume or stop)
 *   - WAITING_INPUT: suspended until input reconnects and the user continues
 *   - STOPPING: stop requested, worker thread winding down current step safely
 *   - STOPPED: worker finished after stop/completion, ready to restart immediately
 */
enum class HostRunState {
    IDLE,
    RUNNING,
    PAUSED,
    WAITING_INPUT,
    WAITING_MAINTENANCE, // Published by the service while the worker owns a maintenance wait.
    STOPPING,
    STOPPED,
}

/**
 * Hardware-priority stop & cooperative pause/input-suspend bus shared by:
 *   1. Physical Volume-Down key (AccessibilityService + volume-drop observer)
 *   2. Floating overlay Pause / Resume / Stop / Restart controls
 *   3. Persistent notification Stop action & MainActivity controls
 *   4. InputChannelSuspendController (graceful suspend when required input disconnects)
 *   5. Python CallableDevicePort.stopping() / waitIfPausedOrStopping() callbacks
 */
object EmergencyStopBus {
    private val stopping = AtomicBoolean(false)
    private val paused = AtomicBoolean(false)
    private val waitingInput = AtomicBoolean(false)
    private val stateRef = AtomicReference(HostRunState.IDLE)
    private val pauseLock = Object()
    private val inputEpoch = AtomicLong()

    // Invalidate before posting UI work. Only the newest layout commit can reopen capture.
    internal const val COMPOSITION_DELAY_NS = 220_000_000L
    private var compositionTicket = 0L
    @Volatile private var frameFloorNs = Long.MIN_VALUE

    internal fun beginComposition(): Long {
        val ticket = synchronized(pauseLock) {
            frameFloorNs = Long.MAX_VALUE
            inputEpoch.incrementAndGet()
            ++compositionTicket
        }
        notifyInvalidated()
        return ticket
    }

    internal fun commitComposition(ticket: Long, nowNs: Long = System.nanoTime()) = synchronized(pauseLock) {
        if (ticket == compositionTicket && frameFloorNs == Long.MAX_VALUE) {
            frameFloorNs = nowNs + COMPOSITION_DELAY_NS
            pauseLock.notifyAll()
        }
    }

    internal fun acceptsFrame(timestampNs: Long, nowNs: Long = System.nanoTime()): Boolean {
        val floor = frameFloorNs
        return floor == Long.MIN_VALUE || (nowNs >= floor && timestampNs >= floor && timestampNs <= nowNs)
    }

    internal fun awaitComposition() = synchronized(pauseLock) {
        val started = System.nanoTime()
        while (!stopping.get() && stateRef.get() == HostRunState.RUNNING) {
            val floor = frameFloorNs
            if (floor == Long.MIN_VALUE) break
            // Detached or frozen UI must fail closed without wedging the worker forever.
            check(System.nanoTime() - started < 5_000_000_000L) { "等待悬浮窗布局超时" }
            val pending = floor == Long.MAX_VALUE
            val remainingNs = if (pending) 200_000_000L else floor - System.nanoTime()
            if (remainingNs <= 0L) break
            pauseLock.wait((remainingNs + 999_999L) / 1_000_000L)
        }
    }

    @Volatile
    internal var clockMs: () -> Long = { System.nanoTime() / 1_000_000L }

    private var accumulatedSuspendedMs: Long = 0L
    private var suspendedStartMs: Long = -1L

    // The frame must originate in this run and uninterrupted RUNNING interval.
    fun captureEpoch(): Long {
        val epoch = inputEpoch.get()
        return if (
            stateRef.get() == HostRunState.RUNNING &&
            !paused.get() &&
            !waitingInput.get() &&
            !stopping.get() && System.nanoTime() >= frameFloorNs
        ) epoch else -1L
    }

    fun inputStillCurrent(capturedAt: Long): Boolean = capturedAt >= 0L && capturedAt == captureEpoch()

    fun inputAllowedSince(capturedAt: Long): Boolean {
        if (capturedAt < 0L || waitIfPausedOrStopping()) return false
        return inputStillCurrent(capturedAt)
    }

    @Volatile
    var lastReason: String? = null
        private set

    // Includes invalidations without a lifecycle transition (rotation and stealth).
    private val invalidationListeners = CopyOnWriteArrayList<() -> Unit>()

    internal fun addInvalidationListener(listener: () -> Unit) {
        invalidationListeners.addIfAbsent(listener)
    }

    internal fun removeInvalidationListener(listener: () -> Unit) {
        invalidationListeners.remove(listener)
    }

    private fun notifyInvalidated() {
        for (listener in invalidationListeners) runCatching { listener() }
    }

    private val listeners = CopyOnWriteArrayList<(String) -> Unit>()
    private val stateListeners = CopyOnWriteArrayList<(HostRunState, String?) -> Unit>()

    fun currentState(): HostRunState = stateRef.get()

    fun isStopping(): Boolean = stopping.get()

    fun isPaused(): Boolean = paused.get() && !stopping.get()

    fun isWaitingForInput(): Boolean = waitingInput.get() && !stopping.get()

    fun totalSuspendedMillis(): Long = synchronized(pauseLock) {
        val live = if (suspendedStartMs >= 0L) (clockMs() - suspendedStartMs).coerceAtLeast(0L) else 0L
        accumulatedSuspendedMs + live
    }

    private fun startSuspendClockLocked() {
        if (suspendedStartMs < 0L) {
            suspendedStartMs = clockMs()
        }
    }

    private fun finishSuspendClockLocked() {
        if (suspendedStartMs >= 0L) {
            accumulatedSuspendedMs += (clockMs() - suspendedStartMs).coerceAtLeast(0L)
            suspendedStartMs = -1L
        }
    }

    fun resetForNewRun() {
        reset()
        setState(HostRunState.RUNNING, null)
    }

    fun reset() {
        inputEpoch.incrementAndGet()
        notifyInvalidated()
        lastReason = null
        synchronized(pauseLock) {
            paused.set(false)
            waitingInput.set(false)
            stopping.set(false)
            compositionTicket++
            frameFloorNs = Long.MIN_VALUE
            accumulatedSuspendedMs = 0L
            suspendedStartMs = -1L
            pauseLock.notifyAll()
        }
    }

    fun markIdle() {
        synchronized(pauseLock) {
            paused.set(false)
            waitingInput.set(false)
            stopping.set(false)
            finishSuspendClockLocked()
            pauseLock.notifyAll()
        }
        setState(HostRunState.IDLE, null)
    }

    fun markStopped(reason: String? = null) {
        synchronized(pauseLock) {
            paused.set(false)
            waitingInput.set(false)
            finishSuspendClockLocked()
            pauseLock.notifyAll()
        }
        setState(HostRunState.STOPPED, reason)
    }

    @Volatile internal var pauseReason: String? = null
        private set

    fun pause(reason: String = "user_pause"): Boolean = pauseIfCurrent(reason, null)

    internal fun pauseIfCurrent(reason: String, epoch: Long?): Boolean {
        val transitioned = synchronized(pauseLock) {
            if (stopping.get() || stateRef.get() != HostRunState.RUNNING ||
                epoch != null && !inputStillCurrent(epoch)) {
                false
            } else if (paused.compareAndSet(false, true)) {
                pauseReason = reason
                inputEpoch.incrementAndGet()
                startSuspendClockLocked()
                stateRef.set(HostRunState.PAUSED)
                true
            } else {
                false
            }
        }
        if (transitioned) {
            publishState(HostRunState.PAUSED, reason)
        }
        return transitioned
    }

    fun resume(reason: String = "user_resume"): Boolean {
        val nextState: HostRunState? = synchronized(pauseLock) {
            if (stopping.get()) {
                null
            } else if (paused.compareAndSet(true, false)) {
                if (waitingInput.get()) {
                    HostRunState.WAITING_INPUT
                } else {
                    finishSuspendClockLocked()
                    pauseLock.notifyAll()
                    HostRunState.RUNNING
                }
            } else {
                null
            }?.also(stateRef::set)
        }
        if (nextState != null) {
            publishState(nextState, reason)
            return true
        }
        return false
    }

    /**
     * Suspend execution in place when required input goes offline.
     * Invalidates active capture epochs so pre-disconnect frames cannot dispatch input after reconnect.
     */
    fun suspendForInputDisconnect(reason: String = "input_channel_disconnected"): Boolean {
        val transitioned = synchronized(pauseLock) {
            val current = stateRef.get()
            if (stopping.get() || (current != HostRunState.RUNNING && current != HostRunState.PAUSED)) {
                false
            } else if (waitingInput.compareAndSet(false, true)) {
                paused.set(false)
                inputEpoch.incrementAndGet()
                startSuspendClockLocked()
                stateRef.set(HostRunState.WAITING_INPUT)
                true
            } else {
                false
            }
        }
        if (transitioned) {
            publishState(HostRunState.WAITING_INPUT, reason)
        }
        return transitioned
    }

    /**
     * Resume after the user confirms they are ready to continue.
     */
    fun resumeFromInputDisconnect(reason: String = "input_channel_recovered"): Boolean {
        val resumedToRunning = synchronized(pauseLock) {
            if (stopping.get()) {
                false
            } else if (waitingInput.compareAndSet(true, false)) {
                if (!paused.get()) {
                    finishSuspendClockLocked()
                    stateRef.set(HostRunState.RUNNING)
                    pauseLock.notifyAll()
                    true
                } else {
                    false
                }
            } else {
                false
            }
        }
        if (resumedToRunning) {
            publishState(HostRunState.RUNNING, reason)
        }
        return resumedToRunning
    }

    /**
     * Called by Python worker thread before capture/OCR/tap/sleep.
     * Suspends cleanly with zero CPU while PAUSED or WAITING_INPUT; wakes immediately on resume() or triggerStop().
     * Returns true if stop has been requested.
     */
    fun waitIfPausedOrStopping(): Boolean = waitIfPausedOrStopping(null)

    fun waitIfPausedOrStopping(onWaitTick: (() -> Unit)?): Boolean {
        if (stopping.get()) return true
        while ((paused.get() || waitingInput.get()) && !stopping.get()) {
            onWaitTick?.invoke()
            if ((!paused.get() && !waitingInput.get()) || stopping.get()) break
            synchronized(pauseLock) {
                if ((paused.get() || waitingInput.get()) && !stopping.get()) {
                    try {
                        pauseLock.wait(200L)
                    } catch (_: InterruptedException) {
                        return true
                    }
                }
            }
        }
        return stopping.get()
    }

    fun triggerStop(reason: String = "user_stop") {
        lastReason = reason
        val firstTrigger: Boolean
        val changedState: Boolean
        synchronized(pauseLock) {
            firstTrigger = !stopping.getAndSet(true)
            paused.set(false)
            waitingInput.set(false)
            finishSuspendClockLocked()
            val previous = stateRef.get()
            changedState = previous == HostRunState.RUNNING ||
                previous == HostRunState.PAUSED || previous == HostRunState.WAITING_INPUT
            if (changedState) stateRef.set(HostRunState.STOPPING)
            pauseLock.notifyAll()
        }
        if (changedState) publishState(HostRunState.STOPPING, reason)
        if (firstTrigger) {
            for (listener in listeners) {
                runCatching { listener(reason) }
            }
        }
    }

    private fun setState(newState: HostRunState, detail: String?) {
        stateRef.set(newState)
        publishState(newState, detail)
    }

    private fun publishState(newState: HostRunState, detail: String?) {
        if (stateRef.get() != newState) return
        notifyInvalidated()
        for (listener in stateListeners) {
            runCatching { listener(newState, detail) }
        }
    }

    fun addListener(listener: (String) -> Unit) {
        listeners.addIfAbsent(listener)
    }

    fun removeListener(listener: (String) -> Unit) {
        listeners.remove(listener)
    }

    fun addStateListener(listener: (HostRunState, String?) -> Unit) {
        stateListeners.addIfAbsent(listener)
    }

    fun removeStateListener(listener: (HostRunState, String?) -> Unit) {
        stateListeners.remove(listener)
    }
}
