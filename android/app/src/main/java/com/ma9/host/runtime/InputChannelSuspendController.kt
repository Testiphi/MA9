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
    private val isMultitouchReady: () -> Boolean = { false },
    private val usesAccessibility: () -> Boolean = { true },
) {
    companion object {
        const val DEFAULT_TIMEOUT_MS = 300_000L
        const val REASON_DISCONNECTED = "input_channel_disconnected"
        const val REASON_BLOCKED = "accessibility_gestures_blocked"
        const val GAME_LOST = "已切出目标游戏，请切回横屏游戏后点击继续运行"
        const val PROJECTION_LOST = "画面采集被系统录屏中断，关闭系统录屏后点此重新授权"
        const val REASON_RECOVERED = "input_channel_recovered"
        const val REASON_TIMEOUT = "input_channel_timeout"
        const val CAPSULE_PROMPT_ZH = QueueRunPolicy.ACCESSIBILITY_LOST
        const val CAPSULE_READY_ZH = "触控已恢复，点击继续运行"
        const val RETURN_TO_GAME = "触控已恢复，请回到主屏全屏横屏游戏"
        const val TIMEOUT_STOP_ZH = "输入通道断开超时，已安全停机"
        const val MULTITOUCH_PROMPT_ZH = "Shizuku 多指输入已断开，请重新连接 Shizuku"
    }

    init {
        require(timeoutMs >= 0L) { "timeoutMs must be >= 0" }
    }

    private val lock = Any()

    private enum class InputRequirement { NONE, BASIC, MULTITOUCH }

    @Volatile
    private var inputRequirement = InputRequirement.NONE

    val activeRunRequiresInput: Boolean get() = inputRequirement != InputRequirement.NONE
    val activeRunRequiresMultitouch: Boolean get() = inputRequirement == InputRequirement.MULTITOUCH

    private var disconnectedSinceMs: Long? = null
    private var stableSince: Long? = null
    private var lastGame: Any? = null
    private var generation = 0L
    @Volatile private var stable = false
    @Volatile internal var gesturesBlocked = false
        private set
    @Volatile private var leftGame = false

    internal fun accessibilityChanged(rejected: Boolean, rebound: Boolean) = synchronized(lock) {
        if (rebound) gesturesBlocked = false
        if (rejected && activeRunRequiresInput) {
            gesturesBlocked = true
            evaluateNow()
        }
    }

    internal fun suspendForRecovery(reason: String) = synchronized(lock) {
        if (EmergencyStopBus.currentState() !in setOf(HostRunState.RUNNING, HostRunState.PAUSED,
                HostRunState.WAITING_INPUT)) return@synchronized
        invalidateGame()
        leftGame = true
        if (EmergencyStopBus.suspendForInputDisconnect(reason)) runCatching { releaseInputs() }
    }

    private fun invalidateGame() {
        generation++
        stable = false
        stableSince = null
        lastGame = null
    }

    fun probeGeneration() = synchronized(lock) { generation }
    fun canContinue() = EmergencyStopBus.isWaitingForInput() && stable

    // The key includes the game and live rotation. A sample can only arm the prompt.
    internal fun observeGame(ticket: Long, key: Any?): Boolean = synchronized(lock) {
        if (ticket != generation || !EmergencyStopBus.isWaitingForInput()) return@synchronized false
        if (key == null || !isCurrentlyReady()) {
            invalidateGame()
            return@synchronized false
        }
        val now = clockMs()
        if (key != lastGame) {
            generation++
            stableSince = now
        }
        lastGame = key
        stable = now - (stableSince ?: now) >= 750L
        stable
    }

    fun beginRun(requiresInput: Boolean, requiresMultitouch: Boolean = false) {
        synchronized(lock) {
            inputRequirement = when {
                requiresMultitouch -> InputRequirement.MULTITOUCH
                requiresInput -> InputRequirement.BASIC
                else -> InputRequirement.NONE
            }
            if (!EmergencyStopBus.isWaitingForInput()) disconnectedSinceMs = null
        }
    }

    fun endRun() {
        synchronized(lock) {
            inputRequirement = InputRequirement.NONE
            leftGame = false
            gesturesBlocked = false
            invalidateGame()
            disconnectedSinceMs = null
        }
    }

    fun isCurrentlyReady(): Boolean = !gesturesBlocked && runCatching {
        if (activeRunRequiresMultitouch) isMultitouchReady() else isInputReady()
    }.getOrDefault(false)

    private fun disconnectedPrompt(): String =
        if (gesturesBlocked) QueueRunPolicy.GESTURES_BLOCKED
        else if (activeRunRequiresMultitouch || !usesAccessibility()) MULTITOUCH_PROMPT_ZH else CAPSULE_PROMPT_ZH

    fun waitingPrompt(): String =
        if (!isCurrentlyReady()) disconnectedPrompt() else if (canContinue()) CAPSULE_READY_ZH
        else if (leftGame) GAME_LOST else RETURN_TO_GAME

    fun resumeByUser(): Boolean = synchronized(lock) {
        if (!isCurrentlyReady()) {
            evaluateNow()
            return@synchronized false
        }
        val resumed = when (EmergencyStopBus.currentState()) {
            HostRunState.WAITING_INPUT -> {
                if (!canContinue()) return@synchronized false
                invalidateGame()
                leftGame = false
                EmergencyStopBus.resumeFromInputDisconnect(REASON_RECOVERED)
            }
            HostRunState.PAUSED -> EmergencyStopBus.resume("user_resume")
            else -> false
        }
        if (resumed && !isCurrentlyReady()) return@synchronized evaluateNow()
        resumed
    }

    /**
     * Evaluate current input readiness against active run state.
     * Returns true when execution may proceed, false when suspended or stopping.
     */
    fun evaluateNow(): Boolean = synchronized(lock) {
        if (!activeRunRequiresInput && !EmergencyStopBus.isWaitingForInput()) {
            return@synchronized !EmergencyStopBus.isStopping()
        }
        if (EmergencyStopBus.isStopping()) return@synchronized false

        if (isCurrentlyReady()) {
            disconnectedSinceMs = null
            return@synchronized !EmergencyStopBus.isWaitingForInput()
        }

        if (disconnectedSinceMs == null || lastGame != null) invalidateGame()
        val startedAt = disconnectedSinceMs ?: clockMs().also { disconnectedSinceMs = it }
        when (EmergencyStopBus.currentState()) {
            HostRunState.RUNNING, HostRunState.PAUSED -> {
                if (EmergencyStopBus.suspendForInputDisconnect(if (gesturesBlocked) REASON_BLOCKED else REASON_DISCONNECTED)) {
                    runCatching { releaseInputs() }
                    onLog("[输入挂起] ${disconnectedPrompt()}（超时 ${timeoutMs / 1000L}s 后安全停机）")
                }
            }

            HostRunState.WAITING_INPUT -> {
                if ((clockMs() - startedAt).coerceAtLeast(0L) >= timeoutMs) {
                    disconnectedSinceMs = null
                    EmergencyStopBus.triggerStop(if (gesturesBlocked) REASON_BLOCKED else REASON_TIMEOUT)
                    onLog("[安全停机] $TIMEOUT_STOP_ZH（未重启游戏）")
                }
            }

            else -> Unit
        }
        false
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
