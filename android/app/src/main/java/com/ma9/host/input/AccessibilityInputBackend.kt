package com.ma9.host.input

import com.ma9.host.runtime.EmergencyStopBus

/**
 * Phase 1 active input backend backed by Ma9AccessibilityService.
 * Reports supportsMultitouch = false so MA9's TouchDrive actuator (Phase 2 fallback)
 * automatically uses single-gesture release-and-rehold coordination when needed.
 */
class AccessibilityInputBackend : InputBackend {
    override val name: String = "accessibility"
    override val supportsMultitouch: Boolean = false

    override fun isReady(): Boolean = Ma9AccessibilityService.isConnected()

    override fun tap(x: Int, y: Int, contact: Int): Boolean {
        if (EmergencyStopBus.isStopping()) return false
        return Ma9AccessibilityService.instance?.performTap(x, y) ?: false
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
        return Ma9AccessibilityService.instance?.performSwipe(x1, y1, x2, y2, durationMs) ?: false
    }
}
