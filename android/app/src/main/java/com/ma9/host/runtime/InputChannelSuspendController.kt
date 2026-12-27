package com.ma9.host.runtime

/**
 * Suspends the current task when its required input channel disconnects.
 * Reconnection makes Continue available. A connection that stays offline for [timeoutMs]
 * requests a safe stop.
 */
class InputChannelSuspendController(
    private val isInputReady: () -> Boolean,
    private val releaseInputs: () -> Unit = {},
    private val timeoutMs: Long = DEFAULT_TIMEOUT_MS,
    private val clockMs: () -> Long = { System.nanoTime() / 1_000_000L },
    private val onLog: (String) -> Unit = {},
) {
    companion object {
        const val DEFAULT_TIMEOUT_MS = 300_000L
        const val REASON_DISCONNECTED = "input_channel_disconnected"
        const val REASON_RECOVERED = "input_channel_recovered"
        const val REASON_TIMEOUT = "input_channel_timeout"
        const val CAPSULE_PROMPT_ZH = "无障碍已断开，请打开设置重新开启"
        const val CAPSULE_READY_ZH = "无障碍已恢复，请回到游戏后点「继续」"
        const val TIMEOUT_STOP_ZH = "无障碍断开超时，已安全停机"
    }

    init {
        require(timeoutMs >= 0L) { "timeoutMs must be >= 0" }
    }

    private val lock = Any()

    @Volatile
    var activeRunRequiresInput: Boolean = false
        private set

    private var disconnectedSinceMs: Long = Long.MIN_VALUE

    fun beginRun(requiresInput: Boolean) {
        synchronized(lock) {
            activeRunRequiresInput = requiresInput
            if (!EmergencyStopBus.isWaitingForInput()) disconnectedSinceMs = Long.MIN_VALUE
        }
    }

    fun endRun() {
        synchronized(lock) {
            activeRunRequiresInput = false
            disconnectedSinceMs = Long.MIN_VALUE
        }
    }

    fun isCurrentlyReady(): Boolean = runCatching { isInputReady() }.getOrDefault(false)

    fun waitingPrompt(): String =
        if (isCurrentlyReady()) CAPSULE_READY_ZH else CAPSULE_PROMPT_ZH

    fun resumeByUser(): Boolean {
        if (!isCurrentlyReady()) {
            evaluateNow()
            return false
        }
        val resumed = when (EmergencyStopBus.currentState()) {
            HostRunState.WAITING_INPUT -> EmergencyStopBus.resumeFromInputDisconnect(REASON_RECOVERED)
            HostRunState.PAUSED -> EmergencyStopBus.resume("user_resume")
            else -> false
        }
        if (resumed && !isCurrentlyReady()) return evaluateNow()
        return resumed
    }

    /**
     * Evaluate current input readiness against active run state.
     * Returns true when execution may proceed, false when suspended or stopping.
     */
    fun evaluateNow(): Boolean {
        if (!activeRunRequiresInput && !EmergencyStopBus.isWaitingForInput()) {
            return !EmergencyStopBus.isStopping()
        }
        if (EmergencyStopBus.isStopping()) return false

        val ready = isCurrentlyReady()
        if (ready) {
            synchronized(lock) { disconnectedSinceMs = Long.MIN_VALUE }
            return !EmergencyStopBus.isWaitingForInput()
        }

        when (EmergencyStopBus.currentState()) {
            HostRunState.RUNNING, HostRunState.PAUSED -> {
                synchronized(lock) {
                    if (disconnectedSinceMs == Long.MIN_VALUE) {
                        disconnectedSinceMs = clockMs()
                    }
                }
                if (EmergencyStopBus.suspendForInputDisconnect(REASON_DISCONNECTED)) {
                    runCatching { releaseInputs() }
                    onLog("[输入挂起] $CAPSULE_PROMPT_ZH（超时 ${timeoutMs / 1000L}s 后安全停机）")
                }
                return false
            }

            HostRunState.WAITING_INPUT -> {
                val waitedMs = synchronized(lock) {
                    if (disconnectedSinceMs == Long.MIN_VALUE) {
                        disconnectedSinceMs = clockMs()
                    }
                    (clockMs() - disconnectedSinceMs).coerceAtLeast(0L)
                }
                if (waitedMs >= timeoutMs) {
                    synchronized(lock) { disconnectedSinceMs = Long.MIN_VALUE }
                    onLog("[安全停机] 无障碍已断开超过 ${timeoutMs / 1000L}s 未恢复，已安全停机（未重启游戏）")
                    EmergencyStopBus.triggerStop(REASON_TIMEOUT)
                }
                return false
            }

            else -> return false
        }
    }

    /** Called by Accessibility / Shizuku lifecycle listeners on any channel connect or disconnect. */
    fun onChannelStateChanged() {
        evaluateNow()
    }

    /**
     * Cooperative worker barrier invoked before capture / OCR / tap / sleep.
     * Suspends in place while paused or waiting for input recovery; returns true only if stopping.
     */
    fun waitIfSuspendedOrStopping(): Boolean {
        if (EmergencyStopBus.isStopping()) return true
        evaluateNow()
        return EmergencyStopBus.waitIfPausedOrStopping { evaluateNow() }
    }
}
