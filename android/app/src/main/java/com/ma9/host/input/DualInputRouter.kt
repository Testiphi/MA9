package com.ma9.host.input

import android.util.Log
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.HostRunState
import java.util.concurrent.CopyOnWriteArrayList

enum class InputMode(val key: String, val title: String, val hint: String) {
    AUTO("auto", "自动优选", "优先使用 Shizuku，未连接时使用无障碍。"),
    ACCESSIBILITY("accessibility", "无障碍模式", "无需 Root，单独开启 MA9 无障碍即可运行全部任务。"),
    SHIZUKU("shizuku", "Shizuku 模式", "单独授权 Shizuku 即可运行全部任务，无需开启无障碍。");

    val missing: String get() = when (this) {
        ACCESSIBILITY -> "请开启 MA9 无障碍服务"
        SHIZUKU -> "请连接并授权 Shizuku"
        AUTO -> "请连接 Shizuku 或开启 MA9 无障碍服务"
    }

    companion object {
        const val PREF = "input_mode"
        fun parse(key: String?) = entries.firstOrNull { it.key == key } ?: AUTO
    }
}

/**
 * Choose one backend before dispatch. A missing reply cannot prove non-delivery.
 *
 * When Shizuku fails consecutive tap/swipe dispatches up to [failureThreshold] and
 * [accessibility] is ready, opens a circuit breaker to route input through [accessibility]
 * for [cooldownMs], then half-open probes Shizuku once the cooldown expires.
 */
class DualInputRouter(
    val shizuku: InputBackend,
    val accessibility: InputBackend,
    private val failureThreshold: Int = DEFAULT_FAILURE_THRESHOLD,
    private val cooldownMs: Long = DEFAULT_COOLDOWN_MS,
    private val clockMs: () -> Long = { System.nanoTime() / 1_000_000L },
    private val logSink: (String) -> Unit = { msg -> runCatching { Log.w(TAG, msg) } },
    initialMode: InputMode = InputMode.AUTO,
) : InputBackend {

    companion object {
        private const val TAG = "DualInputRouter"
        const val DEFAULT_FAILURE_THRESHOLD = 2
        const val DEFAULT_COOLDOWN_MS = 60_000L
    }

    init {
        require(failureThreshold >= 1) { "failureThreshold must be >= 1" }
        require(cooldownMs >= 0L) { "cooldownMs must be >= 0" }
    }

    private val stateLock = Any()
    private val diagListeners = CopyOnWriteArrayList<(String) -> Unit>()

    private var consecutiveShizukuFailures: Int = 0
    private var degradedToAccessibility: Boolean = false
    private var degradedUntilMs: Long = Long.MIN_VALUE
    private var probeInFlight: Boolean = false

    private class HeldContact(val backend: InputBackend, val epoch: Long)

    private val heldContacts = mutableMapOf<Int, HeldContact>()

    @Volatile var mode = initialMode
        private set

    internal fun selectMode(next: InputMode): Boolean = synchronized(stateLock) {
        if (mode == next) return true
        if (heldContacts.isNotEmpty() || EmergencyStopBus.currentState() !in
            setOf(HostRunState.IDLE, HostRunState.STOPPED)) return false
        mode = next
        degradedToAccessibility = false
        consecutiveShizukuFailures = 0
        degradedUntilMs = Long.MIN_VALUE
        probeInFlight = false
        true
    }

    private fun pinned(): InputBackend? = when (mode) {
        InputMode.ACCESSIBILITY -> accessibility
        InputMode.SHIZUKU -> shizuku
        InputMode.AUTO -> null
    }

    private fun heldBackend(epoch: Long): InputBackend? = synchronized(stateLock) {
        heldContacts.values.firstOrNull { it.epoch == epoch }?.backend
    }

    val isDegradedToAccessibility: Boolean
        get() = synchronized(stateLock) { degradedToAccessibility }

    val consecutiveFailureCount: Int
        get() = synchronized(stateLock) { consecutiveShizukuFailures }

    fun addDiagListener(listener: (String) -> Unit) {
        diagListeners.addIfAbsent(listener)
    }

    fun removeDiagListener(listener: (String) -> Unit) {
        diagListeners.remove(listener)
    }

    private fun emitLog(message: String) {
        runCatching { logSink(message) }
        for (listener in diagListeners) {
            runCatching { listener(message) }
        }
    }

    internal fun active(): InputBackend {
        pinned()?.let { return it }
        val degraded = synchronized(stateLock) { degradedToAccessibility }
        if (degraded && accessibility.isReady()) return accessibility
        return if (shizuku.isReady()) shizuku else accessibility
    }

    override val name: String
        get() = active().name

    override val supportsMultitouch: Boolean
        get() {
            pinned()?.let { return it.supportsMultitouch && it.isReady() }
            val degraded = synchronized(stateLock) { degradedToAccessibility }
            if (degraded && accessibility.isReady()) return false
            return shizuku.isReady() && shizuku.supportsMultitouch
        }

    override fun isReady(): Boolean = pinned()?.isReady() ?: (shizuku.isReady() || accessibility.isReady())

    fun isMultitouchReady(): Boolean = mode != InputMode.ACCESSIBILITY && shizuku.supportsMultitouch && shizuku.isReady()

    internal fun selectForInput(
        capturedAt: Long = EmergencyStopBus.captureEpoch(),
        multitouch: Boolean = false,
    ): InputBackend? {
        if (!EmergencyStopBus.inputStillCurrent(capturedAt)) return null
        pinned()?.let { only ->
            if ((multitouch && !only.supportsMultitouch) || !canDispatch(only, capturedAt)) return null
            return wrapSelected(only, capturedAt)
        }

        heldBackend(capturedAt)?.let { held ->
            val ready = held.isReady()
            if (!EmergencyStopBus.inputStillCurrent(capturedAt)) return null
            if (ready) {
                if (multitouch && held !== shizuku) return null
                return wrapSelected(held, capturedAt)
            }
            synchronized(stateLock) {
                heldContacts.values.removeAll { it.epoch == capturedAt && it.backend === held }
            }
        }

        if (multitouch) {
            if (!isMultitouchReady() || !EmergencyStopBus.inputStillCurrent(capturedAt)) return null
            return wrapSelected(shizuku, capturedAt)
        }

        val (degraded, cooldownExpired) = synchronized(stateLock) {
            val now = clockMs()
            val expired = degradedToAccessibility && now >= degradedUntilMs && !probeInFlight
            degradedToAccessibility to expired
        }

        if (degraded) {
            if (cooldownExpired) {
                val shizukuReady = shizuku.isReady()
                if (!EmergencyStopBus.inputStillCurrent(capturedAt)) return null
                if (shizukuReady) {
                    return wrapHalfOpenProbe(capturedAt)
                }
                val a11yReady = accessibility.isReady()
                if (!EmergencyStopBus.inputStillCurrent(capturedAt)) return null
                if (a11yReady) {
                    val nextUntil = clockMs() + cooldownMs
                    synchronized(stateLock) {
                        if (degradedToAccessibility) {
                            degradedUntilMs = nextUntil
                        }
                    }
                    emitLog(
                        "[输入探活] Shizuku 冷却到期仍未就绪，继续使用 ${accessibility.name}" +
                            "（${cooldownMs / 1000}s 后重试）",
                    )
                    return wrapSelected(accessibility, capturedAt)
                }
                return null
            }

            val a11yReady = accessibility.isReady()
            if (!EmergencyStopBus.inputStillCurrent(capturedAt)) return null
            if (a11yReady) {
                return wrapSelected(accessibility, capturedAt)
            }
            val shizukuReady = shizuku.isReady()
            if (!EmergencyStopBus.inputStillCurrent(capturedAt) || !shizukuReady) return null
            return wrapSelected(shizuku, capturedAt)
        }

        val shizukuReady = shizuku.isReady() // Binder readiness can block across a pause or stop.
        if (!EmergencyStopBus.inputStillCurrent(capturedAt)) return null
        if (shizukuReady) {
            return wrapSelected(shizuku, capturedAt)
        }
        val a11yReady = accessibility.isReady()
        if (!EmergencyStopBus.inputStillCurrent(capturedAt) || !a11yReady) return null
        return wrapSelected(accessibility, capturedAt)
    }

    /**
     * Half-open probe wrapper after cooldown expiry:
     *   - Only idle [tap] / [swipe] (no active touch hold) may probe [shizuku].
     *   - [touchDown] / [touchMove] stay on [accessibility] so in-race holds never jitter across channels.
     */
    private fun wrapHalfOpenProbe(capturedAt: Long): InputBackend = object : InputBackend {
        override val name: String get() = accessibility.name
        override val supportsMultitouch: Boolean get() = false
        override fun isReady(): Boolean = shizuku.isReady() || accessibility.isReady()

        override fun tap(x: Int, y: Int, contact: Int): Boolean {
            if (heldBackend(capturedAt) === accessibility) {
                if (!EmergencyStopBus.inputStillCurrent(capturedAt) || !accessibility.isReady()) return false
                return wrapSelected(accessibility, capturedAt).tap(x, y, contact)
            }
            return dispatchPrimaryTracked(shizuku, capturedAt, isProbe = true, "tap") {
                shizuku.tap(x, y, contact)
            }
        }

        override fun swipe(
            x1: Int,
            y1: Int,
            x2: Int,
            y2: Int,
            durationMs: Int,
            contact: Int,
        ): Boolean {
            if (heldBackend(capturedAt) === accessibility) {
                if (!EmergencyStopBus.inputStillCurrent(capturedAt) || !accessibility.isReady()) return false
                return wrapSelected(accessibility, capturedAt).swipe(x1, y1, x2, y2, durationMs, contact)
            }
            return dispatchPrimaryTracked(shizuku, capturedAt, isProbe = true, "swipe") {
                shizuku.swipe(x1, y1, x2, y2, durationMs, contact)
            }
        }

        override fun touchDown(x: Int, y: Int, contact: Int): Boolean =
            wrapSelected(accessibility, capturedAt).touchDown(x, y, contact)

        override fun touchMove(x: Int, y: Int, contact: Int): Boolean =
            wrapSelected(accessibility, capturedAt).touchMove(x, y, contact)

        override fun touchUp(contact: Int): Boolean = this@DualInputRouter.touchUp(contact)

        override fun releaseAll() = this@DualInputRouter.releaseAll()
    }

    private fun wrapSelected(
        backend: InputBackend,
        capturedAt: Long,
    ): InputBackend = object : InputBackend {
        override val name: String get() = backend.name
        override val supportsMultitouch: Boolean get() = backend.supportsMultitouch
        override fun isReady(): Boolean = backend.isReady()

        override fun tap(x: Int, y: Int, contact: Int): Boolean =
            dispatchPrimaryTracked(backend, capturedAt, isProbe = false, "tap") {
                backend.tap(x, y, contact)
            }

        override fun swipe(
            x1: Int,
            y1: Int,
            x2: Int,
            y2: Int,
            durationMs: Int,
            contact: Int,
        ): Boolean = dispatchPrimaryTracked(backend, capturedAt, isProbe = false, "swipe") {
            backend.swipe(x1, y1, x2, y2, durationMs, contact)
        }

        override fun touchDown(x: Int, y: Int, contact: Int): Boolean {
            if (!canDispatch(backend, capturedAt)) return false
            val hold = synchronized(stateLock) {
                val owner = heldBackend(capturedAt)
                if (owner != null && owner !== backend) return false
                HeldContact(backend, capturedAt).also { heldContacts[contact] = it }
            }
            val accepted = EmergencyStopBus.inputStillCurrent(capturedAt) && backend.touchDown(x, y, contact)
            if (!accepted) {
                synchronized(stateLock) { heldContacts.remove(contact, hold) }
            }
            return accepted
        }

        override fun touchMove(x: Int, y: Int, contact: Int): Boolean {
            if (!canDispatch(backend, capturedAt)) return false
            val hold = synchronized(stateLock) { heldContacts[contact] } ?: return false
            return hold.backend === backend && hold.epoch == capturedAt &&
                EmergencyStopBus.inputStillCurrent(capturedAt) && backend.touchMove(x, y, contact)
        }

        override fun touchUp(contact: Int): Boolean = this@DualInputRouter.touchUp(contact)

        override fun releaseAll() = this@DualInputRouter.releaseAll()
    }

    private fun canDispatch(backend: InputBackend, capturedAt: Long): Boolean =
        EmergencyStopBus.inputStillCurrent(capturedAt) && (pinned() ?: backend) === backend && backend.isReady() &&
            EmergencyStopBus.inputStillCurrent(capturedAt)

    private inline fun dispatchPrimaryTracked(
        backend: InputBackend,
        capturedAt: Long,
        isProbe: Boolean,
        op: String,
        action: () -> Boolean,
    ): Boolean {
        if (!canDispatch(backend, capturedAt)) return false
        if (backend !== shizuku || mode != InputMode.AUTO) {
            return action()
        }
        if (isProbe) {
            synchronized(stateLock) { probeInFlight = true }
        }
        var ok = false
        try {
            if (!EmergencyStopBus.inputStillCurrent(capturedAt)) return false
            ok = action()
            return ok
        } finally {
            recordShizukuOutcome(op = op, success = ok, capturedAt = capturedAt, isProbe = isProbe)
        }
    }

    private fun recordShizukuOutcome(
        op: String,
        success: Boolean,
        capturedAt: Long,
        isProbe: Boolean,
    ) {
        if (success) {
            val recovered: Boolean
            synchronized(stateLock) {
                consecutiveShizukuFailures = 0
                recovered = degradedToAccessibility
                degradedToAccessibility = false
                degradedUntilMs = Long.MIN_VALUE
                if (isProbe) {
                    probeInFlight = false
                }
            }
            if (recovered) {
                emitLog("[输入恢复] Shizuku 冷却后探活成功（$op），已恢复主通道 ${shizuku.name}")
            }
            return
        }

        if (!EmergencyStopBus.inputStillCurrent(capturedAt)) {
            if (isProbe) {
                synchronized(stateLock) { probeInFlight = false }
            }
            return
        }

        if (isProbe) {
            val a11yReady = accessibility.isReady()
            val nextUntil = clockMs() + cooldownMs
            synchronized(stateLock) {
                probeInFlight = false
                if (a11yReady) {
                    degradedToAccessibility = true
                    degradedUntilMs = nextUntil
                    consecutiveShizukuFailures = failureThreshold
                } else {
                    degradedToAccessibility = false
                    degradedUntilMs = Long.MIN_VALUE
                    consecutiveShizukuFailures = 0
                }
            }
            if (a11yReady) {
                emitLog(
                    "[输入降级] Shizuku 冷却后探活失败（$op），继续使用 ${accessibility.name}" +
                        "（冷却 ${cooldownMs / 1000}s）",
                )
            } else {
                emitLog("[输入降级] Shizuku 冷却后探活失败（$op），但 ${accessibility.name} 未就绪")
            }
            return
        }

        val failures = synchronized(stateLock) {
            consecutiveShizukuFailures += 1
            consecutiveShizukuFailures
        }
        if (failures >= failureThreshold) {
            val a11yReady = accessibility.isReady()
            val nextUntil = clockMs() + cooldownMs
            var trippedNow = false
            synchronized(stateLock) {
                if (!degradedToAccessibility && consecutiveShizukuFailures >= failureThreshold && a11yReady) {
                    degradedToAccessibility = true
                    degradedUntilMs = nextUntil
                    trippedNow = true
                }
            }
            if (trippedNow) {
                emitLog(
                    "[输入降级] Shizuku 连续 $failures 次点击/滑动失败（最近：$op），" +
                        "已自动熔断降级至 ${accessibility.name}（冷却 ${cooldownMs / 1000}s 后探活恢复）",
                )
            }
        }
    }

    override fun tap(x: Int, y: Int, contact: Int): Boolean =
        selectForInput()?.tap(x, y, contact) == true

    override fun swipe(
        x1: Int,
        y1: Int,
        x2: Int,
        y2: Int,
        durationMs: Int,
        contact: Int,
    ): Boolean = selectForInput()?.swipe(x1, y1, x2, y2, durationMs, contact) == true

    override fun touchDown(x: Int, y: Int, contact: Int): Boolean =
        selectForInput()?.touchDown(x, y, contact) == true

    override fun touchMove(x: Int, y: Int, contact: Int): Boolean =
        selectForInput()?.touchMove(x, y, contact) == true

    override fun touchUp(contact: Int): Boolean {
        val hold = synchronized(stateLock) { heldContacts.remove(contact) }
        return hold?.backend?.touchUp(contact) ?: true
    }

    override fun releaseAll() {
        synchronized(stateLock) { heldContacts.clear() }
        // Auto can have outstanding contacts on either backend. Pinned modes never cross channels.
        if (mode != InputMode.SHIZUKU) runCatching { accessibility.releaseAll() }
        if (mode != InputMode.ACCESSIBILITY) runCatching { shizuku.releaseAll() }
    }
}
