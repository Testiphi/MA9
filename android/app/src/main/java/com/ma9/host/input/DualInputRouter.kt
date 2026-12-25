package com.ma9.host.input

import com.ma9.host.runtime.EmergencyStopBus

/** Choose one backend before dispatch. A missing reply cannot prove non-delivery. */
class DualInputRouter(
    val shizuku: InputBackend,
    val accessibility: InputBackend,
) : InputBackend {

    @Volatile
    private var touchedAccessibility: Boolean = false

    private fun active(): InputBackend = if (shizuku.isReady()) shizuku else accessibility

    override val name: String
        get() = active().name

    override val supportsMultitouch: Boolean
        get() = shizuku.isReady()

    override fun isReady(): Boolean = shizuku.isReady() || accessibility.isReady()

    internal fun selectForInput(
        capturedAt: Long = EmergencyStopBus.captureEpoch(),
        multitouch: Boolean = false,
    ): InputBackend? {
        if (!EmergencyStopBus.inputStillCurrent(capturedAt)) return null
        val backend = active() // Binder readiness can block across a pause or stop.
        if (multitouch && backend !== shizuku) return null
        return backend.takeIf { EmergencyStopBus.inputStillCurrent(capturedAt) && it.isReady() }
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

    override fun touchDown(x: Int, y: Int, contact: Int): Boolean {
        val backend = selectForInput() ?: return false
        if (backend === accessibility) touchedAccessibility = true
        return backend.touchDown(x, y, contact)
    }

    override fun touchMove(x: Int, y: Int, contact: Int): Boolean =
        selectForInput()?.touchMove(x, y, contact) == true

    override fun touchUp(contact: Int): Boolean {
        if (touchedAccessibility) {
            touchedAccessibility = false
            return accessibility.touchUp(contact)
        }
        return if (shizuku.isReady()) shizuku.touchUp(contact) else accessibility.touchUp(contact)
    }

    override fun releaseAll() {
        val hadA11y = touchedAccessibility
        touchedAccessibility = false
        if (hadA11y) {
            accessibility.releaseAll()
        }
        if (shizuku.isReady()) {
            shizuku.releaseAll()
        } else if (!hadA11y) {
            accessibility.releaseAll()
        }
    }
}
