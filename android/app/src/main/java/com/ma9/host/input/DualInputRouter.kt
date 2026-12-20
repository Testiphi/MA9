package com.ma9.host.input

import com.ma9.host.runtime.EmergencyStopBus

/**
 * Dual-tier input router:
 *   1. Prefers ShizukuInputBackend (true 3-slot multi-touch) whenever authorized & bound.
 *   2. Seamlessly falls back to AccessibilityInputBackend (single-gesture) when Shizuku is offline.
 */
class DualInputRouter(
    val shizuku: ShizukuInputBackend,
    val accessibility: AccessibilityInputBackend,
) : InputBackend {

    private fun active(): InputBackend = if (shizuku.isReady()) shizuku else accessibility

    override val name: String
        get() = active().name

    override val supportsMultitouch: Boolean
        get() = shizuku.isReady()

    override fun isReady(): Boolean = shizuku.isReady() || accessibility.isReady()

    override fun tap(x: Int, y: Int, contact: Int): Boolean {
        if (EmergencyStopBus.isStopping()) return false
        if (shizuku.isReady() && shizuku.tap(x, y, contact)) return true
        return accessibility.tap(x, y, contact)
    }

    override fun swipe(
        x1: Int,
        y1: Int,
        x2: Int,
        y2: Int,
        durationMs: Int,
        contact: Int,
    ): Boolean {
        if (EmergencyStopBus.isStopping()) return false
        if (shizuku.isReady() && shizuku.swipe(x1, y1, x2, y2, durationMs, contact)) return true
        return accessibility.swipe(x1, y1, x2, y2, durationMs, contact)
    }

    override fun touchDown(x: Int, y: Int, contact: Int): Boolean {
        if (EmergencyStopBus.isStopping()) return false
        return if (shizuku.isReady()) shizuku.touchDown(x, y, contact) else false
    }

    override fun touchMove(x: Int, y: Int, contact: Int): Boolean {
        if (EmergencyStopBus.isStopping()) return false
        return if (shizuku.isReady()) shizuku.touchMove(x, y, contact) else false
    }

    override fun touchUp(contact: Int): Boolean {
        return if (shizuku.isReady()) shizuku.touchUp(contact) else false
    }

    override fun releaseAll() {
        shizuku.releaseAll()
    }
}
