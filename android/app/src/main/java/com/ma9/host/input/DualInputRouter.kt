package com.ma9.host.input

import android.util.Log
import com.ma9.host.runtime.EmergencyStopBus
import java.util.concurrent.CopyOnWriteArrayList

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

    private fun active(): InputBackend {
        val degraded = synchronized(stateLock) { degradedToAccessibility }
        if (degraded && accessibility.isReady()) return accessibility
        return if (shizuku.isReady()) shizuku else accessibility
    }

    override val name: String
        get() = active().name

    override val supportsMultitouch: Boolean
        get() {
            val degraded = synchronized(stateLock) { degradedToAccessibility }
            if (degraded && accessibility.isReady()) return false
            return shizuku.isReady() && shizuku.supportsMultitouch
        }

    override fun isReady(): Boolean = shizuku.isReady() || accessibility.isReady()

    fun isMultitouchReady(): Boolean = shizuku.supportsMultitouch && shizuku.isReady()

    internal fun selectForInput(
        capturedAt: Long = EmergencyStopBus.captureEpoch(),
        multitouch: Boolean = false,
    ): InputBackend? {
        if (!EmergencyStopBus.inputStillCurrent(capturedAt)) return null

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
        EmergencyStopBus.inputStillCurrent(capturedAt) && backend.isReady() &&
            EmergencyStopBus.inputStillCurrent(capturedAt)

    private inline fun dispatchPrimaryTracked(
        backend: InputBackend,
        capturedAt: Long,
        isProbe: Boolean,
        op: String,
        action: () -> Boolean,
    ): Boolean {
        if (!canDispatch(backend, capturedAt)) return false
        if (backend !== shizuku) {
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
        // Readiness can disappear while an input is in flight. Ask both backends to release.
        runCatching { accessibility.releaseAll() }
        runCatching { shizuku.releaseAll() }
    }
}
