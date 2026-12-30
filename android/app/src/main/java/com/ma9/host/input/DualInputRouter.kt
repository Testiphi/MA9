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
    private val preNitroReleaseGapMs: Long = 40L,
    private val sleeper: (Long) -> Unit = { Thread.sleep(it) },
) : InputBackend {
    internal fun humanInput() = (shizuku as? ShizukuInputBackend)?.humanInput()

    companion object {
        private const val TAG = "DualInputRouter"
        const val DEFAULT_FAILURE_THRESHOLD = 2
        const val DEFAULT_COOLDOWN_MS = 60_000L
    }

    init {
        require(failureThreshold >= 1) { "failureThreshold must be >= 1" }
        require(cooldownMs >= 0L) { "cooldownMs must be >= 0" }
        require(preNitroReleaseGapMs >= 0)
    }

    private val stateLock = Any()
    private val diagListeners = CopyOnWriteArrayList<(String) -> Unit>()

    private var consecutiveShizukuFailures: Int = 0
    private var degradedToAccessibility: Boolean = false
    private var degradedUntilMs: Long = Long.MIN_VALUE
    private var probeInFlight: Boolean = false

    private class HeldContact(val backend: InputBackend, val epoch: Long) {
        var busy = false
        var cancelled = false
    }

    private var releasesInProgress = 0
    @Volatile private var releaseVersion = 0L
    private var driftEpoch = -1L
    private var driftReleasedAt = 0L
    private val invalidationListener: () -> Unit = {
        releaseMatching { !EmergencyStopBus.inputStillCurrent(it.epoch) }
    }

    private val heldContacts = mutableMapOf<Int, HeldContact>()

    @Volatile var mode = initialMode
        private set

    internal fun selectMode(next: InputMode): Boolean = synchronized(stateLock) {
        if (mode == next) return true
        if (releasesInProgress != 0 || heldContacts.isNotEmpty() || EmergencyStopBus.currentState() !in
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
            val backend = heldBackend(EmergencyStopBus.captureEpoch()) ?: active()
            return backend.supportsMultitouch && backend.isReady()
        }

    override fun isReady(): Boolean = pinned()?.isReady() ?: (shizuku.isReady() || accessibility.isReady())

    private fun multiBackend(): InputBackend? {
        fun InputBackend.available() = supportsMultitouch && isReady()
        (pinned() ?: heldBackend(EmergencyStopBus.captureEpoch()))?.let { return it.takeIf { it.available() } }
        if (isDegradedToAccessibility && accessibility.available()) return accessibility
        return if (shizuku.available()) shizuku else accessibility.takeIf { it.available() }
    }

    fun isMultitouchReady(): Boolean = multiBackend() != null

    internal fun selectForInput(
        capturedAt: Long = EmergencyStopBus.captureEpoch(),
        multitouch: Boolean = false,
    ): InputBackend? {
        val beforeProbe = synchronized(stateLock) {
            if (releasesInProgress != 0) return null
            releaseVersion
        }
        val selected = chooseBackend(capturedAt, multitouch)
        return selected?.takeIf { releaseVersion == beforeProbe }
    }

    private fun chooseBackend(capturedAt: Long, multitouch: Boolean): InputBackend? {
        releaseMatching { !EmergencyStopBus.inputStillCurrent(it.epoch) }
        if (!EmergencyStopBus.inputStillCurrent(capturedAt)) return null
        pinned()?.let { only ->
            if (!only.isReady()) {
                releaseMatching { it.backend === only && it.epoch == capturedAt }
                return null
            }
            if ((multitouch && !only.supportsMultitouch) || !EmergencyStopBus.inputStillCurrent(capturedAt)) return null
            return wrapSelected(only, capturedAt)
        }

        heldBackend(capturedAt)?.let { held ->
            val ready = held.isReady()
            if (!EmergencyStopBus.inputStillCurrent(capturedAt)) return null
            if (ready) {
                if (multitouch && !held.supportsMultitouch) return null
                return wrapSelected(held, capturedAt)
            }
            releaseMatching { it.epoch == capturedAt && it.backend === held }
        }

        if (multitouch) {
            val backend = multiBackend() ?: return null
            if (!EmergencyStopBus.inputStillCurrent(capturedAt)) return null
            return wrapSelected(backend, capturedAt)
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
        private val version = releaseVersion
        override val name: String get() = accessibility.name
        override val supportsMultitouch: Boolean get() = accessibility.supportsMultitouch
        override fun isReady(): Boolean = shizuku.isReady() || accessibility.isReady()

        override fun tap(x: Int, y: Int, contact: Int): Boolean {
            if (heldBackend(capturedAt) === accessibility) {
                if (!EmergencyStopBus.inputStillCurrent(capturedAt) || !accessibility.isReady()) return false
                return wrapSelected(accessibility, capturedAt).tap(x, y, contact)
            }
            return dispatchPrimaryTracked(shizuku, capturedAt, true, "tap", version, contact) {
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
            return dispatchPrimaryTracked(shizuku, capturedAt, true, "swipe", version) {
                shizuku.swipe(x1, y1, x2, y2, durationMs, contact)
            }
        }

        override fun touchDown(x: Int, y: Int, contact: Int): Boolean =
            dispatchContact(accessibility, capturedAt, version, contact, down = true) { accessibility.touchDown(x, y, contact) }

        override fun touchMove(x: Int, y: Int, contact: Int): Boolean =
            dispatchContact(accessibility, capturedAt, version, contact, down = false) { accessibility.touchMove(x, y, contact) }

        override fun touchUp(contact: Int): Boolean = this@DualInputRouter.touchUp(contact)

        override fun releaseAll() = this@DualInputRouter.releaseAll()
    }

    private fun wrapSelected(
        backend: InputBackend,
        capturedAt: Long,
    ): InputBackend = object : InputBackend {
        private val version = releaseVersion
        override val name: String get() = backend.name
        override val supportsMultitouch: Boolean get() = backend.supportsMultitouch
        override fun isReady(): Boolean = backend.isReady()

        override fun tap(x: Int, y: Int, contact: Int): Boolean =
            dispatchPrimaryTracked(backend, capturedAt, false, "tap", version, contact) {
                backend.tap(x, y, contact)
            }

        override fun swipe(
            x1: Int,
            y1: Int,
            x2: Int,
            y2: Int,
            durationMs: Int,
            contact: Int,
        ): Boolean = dispatchPrimaryTracked(backend, capturedAt, false, "swipe", version) {
            backend.swipe(x1, y1, x2, y2, durationMs, contact)
        }

        override fun touchDown(x: Int, y: Int, contact: Int): Boolean =
            dispatchContact(backend, capturedAt, version, contact, down = true) { backend.touchDown(x, y, contact) }

        override fun touchMove(x: Int, y: Int, contact: Int): Boolean =
            dispatchContact(backend, capturedAt, version, contact, down = false) { backend.touchMove(x, y, contact) }

        override fun touchUp(contact: Int): Boolean = this@DualInputRouter.touchUp(contact)

        override fun releaseAll() = this@DualInputRouter.releaseAll()
    }

    private fun canDispatch(backend: InputBackend, capturedAt: Long): Boolean =
        EmergencyStopBus.inputStillCurrent(capturedAt) && (pinned() ?: backend) === backend && backend.isReady() &&
            EmergencyStopBus.inputStillCurrent(capturedAt)

    // Time from confirmed brake UP, including any time already spent selecting a backend.
    // Never hold the routing lock over a sleep. The caller rechecks stop and release after it.
    private fun waitForDriftRelease(epoch: Long, contact: Int): Boolean {
        if (contact != 0 && contact != 2) return true
        val remaining = synchronized(stateLock) {
            if (driftEpoch != epoch) return true
            preNitroReleaseGapMs - (clockMs() - driftReleasedAt).coerceAtLeast(0L)
        }
        try {
            if (remaining > 0) sleeper(remaining)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            return false
        }
        return true
    }

    private inline fun dispatchPrimaryTracked(
        backend: InputBackend,
        capturedAt: Long,
        isProbe: Boolean,
        op: String,
        version: Long,
        contact: Int = -1,
        action: () -> Boolean,
    ): Boolean {
        if (version != releaseVersion || !EmergencyStopBus.inputStillCurrent(capturedAt) ||
            !waitForDriftRelease(capturedAt, contact) || !canDispatch(backend, capturedAt) ||
            version != releaseVersion) return false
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

    // Reserve a slot across IPC. Never hold stateLock while calling a backend: releaseAll
    // must still be able to cancel a DOWN whose Binder reply has not yet arrived.
    private fun dispatchContact(
        backend: InputBackend, epoch: Long, version: Long, slot: Int, down: Boolean, send: () -> Boolean,
    ): Boolean {
        if (version != releaseVersion || slot !in 0..9) return false
        if (down && slot == 2 && !waitForDriftRelease(epoch, slot)) return false
        if (!canDispatch(backend, epoch)) {
            if (version != releaseVersion) return false
            releaseMatching { it.backend === backend && it.epoch == epoch }
            return false
        }
        val hold = synchronized(stateLock) {
            if (version != releaseVersion || releasesInProgress != 0 || !EmergencyStopBus.inputStillCurrent(epoch)) return false
            val previous = heldContacts[slot]
            if (down) {
                if (previous != null || heldContacts.values.any { it.backend !== backend }) return false
                EmergencyStopBus.addInvalidationListener(invalidationListener)
                HeldContact(backend, epoch).also { heldContacts[slot] = it }
            } else {
                if (previous == null || previous.cancelled || previous.busy ||
                    previous.epoch != epoch || previous.backend !== backend) return false
                previous
            }.also { it.busy = true }
        }
        val sent = runCatching { EmergencyStopBus.inputStillCurrent(epoch) && send() }.getOrDefault(false)
        synchronized(stateLock) {
            hold.busy = false
            if (sent && version == releaseVersion && !hold.cancelled && EmergencyStopBus.inputStillCurrent(epoch)) return true
            hold.cancelled = true
        }
        releaseSlot(slot, hold)
        return false
    }

    private fun releaseSlot(slot: Int, hold: HeldContact, explicit: Boolean = false): Boolean {
        val version = releaseVersion
        synchronized(stateLock) {
            if (heldContacts[slot] !== hold) return true
            hold.cancelled = true
            if (hold.busy) return true // dispatchContact owns the compensating UP.
            hold.busy = true
        }
        try {
            val ok = runCatching { hold.backend.touchUp(slot) }.getOrDefault(false)
            if (ok && explicit && slot == 1) synchronized(stateLock) {
                if (version == releaseVersion && releasesInProgress == 0) {
                    driftReleasedAt = clockMs()
                    driftEpoch = hold.epoch
                }
            }
            return ok
        } finally {
            synchronized(stateLock) {
                heldContacts.remove(slot, hold)
                if (heldContacts.isEmpty()) EmergencyStopBus.removeInvalidationListener(invalidationListener)
            }
        }
    }

    private fun releaseMatching(matches: (HeldContact) -> Boolean) {
        val cancelled = synchronized(stateLock) {
            if (heldContacts.isEmpty()) return
            heldContacts.filterValues(matches).also { contacts ->
                contacts.values.forEach { it.cancelled = true }
            }
        }
        cancelled.forEach { (slot, hold) -> releaseSlot(slot, hold) }
    }

    internal fun backendDisconnected(backend: InputBackend) = releaseMatching { it.backend === backend }

    override fun touchUp(contact: Int): Boolean {
        if (contact !in 0..9) return false
        val hold = synchronized(stateLock) { heldContacts[contact] } ?: return true
        return releaseSlot(contact, hold, explicit = true)
    }

    override fun releaseAll() {
        synchronized(stateLock) {
            releaseVersion++
            driftEpoch = -1L
            releasesInProgress++
        }
        try {
            if (mode != InputMode.SHIZUKU) runCatching { accessibility.releaseAll() }
            releaseMatching { true }
            if (mode != InputMode.ACCESSIBILITY) runCatching { shizuku.releaseAll() }
        } finally {
            synchronized(stateLock) { releasesInProgress-- }
        }
    }
}
