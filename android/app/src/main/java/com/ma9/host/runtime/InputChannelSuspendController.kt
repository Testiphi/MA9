package com.ma9.host.runtime

/**
 * Coordinates graceful in-place suspension when all touch input channels
 * (`DualInputRouter.isReady() == false`, i.e., neither Shizuku nor Accessibility is connected)
 * drop mid-run:
 *   - Transitions [EmergencyStopBus] to [HostRunState.WAITING_INPUT] with a clear plain-Chinese prompt
 *     instead of letting failed taps escalate into `client_restart` game restarts;
 *   - Automatically resumes as soon as an input channel reconnects before [timeoutMs];
 *   - Triggers a safe stop ([REASON_TIMEOUT]) if still disconnected after [timeoutMs].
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
        const val CAPSULE_PROMPT_ZH = "无障碍已断开，重新开启后自动继续"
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
            disconnectedSinceMs = Long.MIN_VALUE
        }
    }

    fun endRun() {
        synchronized(lock) {
            activeRunRequiresInput = false
            disconnectedSinceMs = Long.MIN_VALUE
        }
    }

    fun isCurrentlyReady(): Boolean = runCatching { isInputReady() }.getOrDefault(false)

    /**
     * Evaluate current input readiness against active run state.
     * Returns true when execution may proceed, false when suspended or stopping.
     */
    fun evaluateNow(): Boolean {
        if (!activeRunRequiresInput) return !EmergencyStopBus.isStopping()
        if (EmergencyStopBus.isStopping()) return false

        val ready = isCurrentlyReady()
        if (ready) {
            if (EmergencyStopBus.isWaitingForInput()) {
                val waitedSec = synchronized(lock) {
                    val since = disconnectedSinceMs
                    disconnectedSinceMs = Long.MIN_VALUE
                    if (since != Long.MIN_VALUE) ((clockMs() - since).coerceAtLeast(0L) / 1000L) else 0L
                }
                if (EmergencyStopBus.resumeFromInputDisconnect(REASON_RECOVERED)) {
                    onLog("[输入恢复] 输入通道已恢复（等待 ${waitedSec}s），自动继续当前任务")
                }
            } else {
                synchronized(lock) { disconnectedSinceMs = Long.MIN_VALUE }
            }
            return true
        }

        when (EmergencyStopBus.currentState()) {
            HostRunState.RUNNING -> {
                runCatching { releaseInputs() }
                synchronized(lock) {
                    if (disconnectedSinceMs == Long.MIN_VALUE) {
                        disconnectedSinceMs = clockMs()
                    }
                }
                if (EmergencyStopBus.suspendForInputDisconnect(REASON_DISCONNECTED)) {
                    onLog("[输入挂起] $CAPSULE_PROMPT_ZH（超时 ${timeoutMs / 1000L}s 后安全停机，不重启游戏）")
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
        if (activeRunRequiresInput) {
            evaluateNow()
        }
    }

    /**
     * Cooperative worker barrier invoked before capture / OCR / tap / sleep.
     * Suspends in place while paused or waiting for input recovery; returns true only if stopping.
     */
    fun waitIfSuspendedOrStopping(): Boolean {
        if (EmergencyStopBus.isStopping()) return true
        if (activeRunRequiresInput) {
            evaluateNow()
        }
        return EmergencyStopBus.waitIfPausedOrStopping {
            if (activeRunRequiresInput) {
                evaluateNow()
            }
        }
    }
}
