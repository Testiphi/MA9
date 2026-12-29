package com.ma9.host.input

import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.GameLifecyclePort

/**
 * Default non-root input backend backed by Ma9AccessibilityService.
 * Reports supportsMultitouch = false so MA9's TouchDrive actuator automatically uses
 * single-gesture release-and-rehold coordination around concurrent nitro/route inputs.
 */
class AccessibilityInputBackend : InputBackend, GameLifecyclePort {
    override fun inspectCurrentGame(boundGame: String): String =
        BoundGameClient.gameForWindow(Ma9AccessibilityService.instance?.foregroundWindow.orEmpty(), boundGame)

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

    override fun touchDown(x: Int, y: Int, contact: Int): Boolean {
        if (EmergencyStopBus.isStopping()) return false
        return Ma9AccessibilityService.instance?.performTouchDown(x, y, contact) ?: false
    }

    override fun touchMove(x: Int, y: Int, contact: Int): Boolean {
        if (EmergencyStopBus.isStopping()) return false
        return Ma9AccessibilityService.instance?.performTouchMove(x, y, contact) ?: false
    }

    override fun touchUp(contact: Int): Boolean =
        Ma9AccessibilityService.instance?.performTouchUp(contact) ?: true

    override fun releaseAll() {
        Ma9AccessibilityService.instance?.releaseAllTouches()
    }
}
