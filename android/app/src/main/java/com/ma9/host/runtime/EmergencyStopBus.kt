package com.ma9.host.runtime

import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference

/**
 * Explicit lifecycle states so overlay and MainActivity clearly distinguish:
 *   - IDLE: projection ready, no task running
 *   - RUNNING: task actively executing
 *   - PAUSED: task cooperatively suspended (zero capture/OCR/tap; can resume or stop)
 *   - STOPPING: stop requested, worker thread winding down current step safely
 *   - STOPPED: worker finished after stop/completion, ready to restart immediately
 */
enum class HostRunState {
    IDLE,
    RUNNING,
    PAUSED,
    STOPPING,
    STOPPED,
}

/**
 * Hardware-priority stop & cooperative pause bus shared by:
 *   1. Physical Volume-Down key (AccessibilityService + volume-drop observer)
 *   2. Floating overlay Pause / Resume / Stop / Restart controls
 *   3. Persistent notification Stop action & MainActivity controls
 *   4. Python CallableDevicePort.stopping() / waitIfPausedOrStopping() callbacks
 */
object EmergencyStopBus {
    private val stopping = AtomicBoolean(false)
    private val paused = AtomicBoolean(false)
    private val stateRef = AtomicReference(HostRunState.IDLE)
    private val pauseLock = Object()
    private val pauseEpoch = AtomicLong()

    fun captureEpoch(): Long = pauseEpoch.get()

    fun inputAllowedSince(capturedAt: Long): Boolean {
        if (waitIfPausedOrStopping()) return false
        return capturedAt == pauseEpoch.get()
    }

    @Volatile
    var lastReason: String? = null
        private set

    private val listeners = CopyOnWriteArrayList<(String) -> Unit>()
    private val stateListeners = CopyOnWriteArrayList<(HostRunState, String?) -> Unit>()

    fun currentState(): HostRunState = stateRef.get()

    fun isStopping(): Boolean = stopping.get()

    fun isPaused(): Boolean = paused.get() && !stopping.get()

    fun resetForNewRun() {
        lastReason = null
        paused.set(false)
        stopping.set(false)
        synchronized(pauseLock) {
            pauseLock.notifyAll()
        }
        setState(HostRunState.RUNNING, null)
    }

    fun reset() {
        lastReason = null
        paused.set(false)
        stopping.set(false)
        synchronized(pauseLock) {
            pauseLock.notifyAll()
        }
    }

    fun markIdle() {
        paused.set(false)
        stopping.set(false)
        setState(HostRunState.IDLE, null)
    }

    fun markStopped(reason: String? = null) {
        paused.set(false)
        setState(HostRunState.STOPPED, reason)
    }

    fun pause(reason: String = "user_pause"): Boolean {
        if (stopping.get() || stateRef.get() != HostRunState.RUNNING) {
            return false
        }
        if (paused.compareAndSet(false, true)) {
            pauseEpoch.incrementAndGet()
            setState(HostRunState.PAUSED, reason)
            return true
        }
        return false
    }

    fun resume(reason: String = "user_resume"): Boolean {
        if (stopping.get()) return false
        if (paused.compareAndSet(true, false)) {
            synchronized(pauseLock) {
                pauseLock.notifyAll()
            }
            setState(HostRunState.RUNNING, reason)
            return true
        }
        return false
    }

    /**
     * Called by Python worker thread before capture/OCR/tap/sleep.
     * Suspends cleanly with zero CPU while PAUSED; wakes immediately on resume() or triggerStop().
     * Returns true if stop has been requested.
     */
    fun waitIfPausedOrStopping(): Boolean {
        if (stopping.get()) return true
        if (!paused.get()) return false
        synchronized(pauseLock) {
            while (paused.get() && !stopping.get()) {
                try {
                    pauseLock.wait(250L)
                } catch (_: InterruptedException) {
                    return true
                }
            }
        }
        return stopping.get()
    }

    fun triggerStop(reason: String = "user_stop") {
        lastReason = reason
        paused.set(false)
        val firstTrigger = !stopping.getAndSet(true)
        synchronized(pauseLock) {
            pauseLock.notifyAll()
        }
        if (stateRef.get() == HostRunState.RUNNING || stateRef.get() == HostRunState.PAUSED) {
            setState(HostRunState.STOPPING, reason)
        }
        if (firstTrigger) {
            for (listener in listeners) {
                runCatching { listener(reason) }
            }
        }
    }

    private fun setState(newState: HostRunState, detail: String?) {
        stateRef.set(newState)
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
