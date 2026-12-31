package com.ma9.host.overlay

import android.view.WindowManager
import com.ma9.host.runtime.HostRunState
import kotlin.math.max

/**
 * Pure window-flag policy guaranteeing transparent regions outside the floating window
 * (and stealth-invisible collapsed windows) never intercept game touches.
 */
internal object OverlayWindowTouchPolicy {
    const val BANNER_FLAGS = WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
        WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN

    fun bannerOpacity(systemLimit: Float): Float = systemLimit.coerceIn(0f, .8f)

    fun windowFlags(focusableForIme: Boolean, captureStealthCollapsed: Boolean): Int {
        val base = WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
            WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL
        if (captureStealthCollapsed) {
            return base or
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
        }
        return if (focusableForIme) {
            base
        } else {
            base or WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
        }
    }
}

/** Reserve one composition barrier for both restoring interaction and collapsing the console. */
internal class OverlayCaptureStealth(
    private val compose: (() -> Unit) -> Unit,
    private val schedule: (Runnable, Long) -> Unit = { _, _ -> },
    private val cancel: (Runnable) -> Unit = {},
    private val render: (Boolean) -> Unit,
) {
    private var requested = false
    private var expiry: Runnable? = null

    fun prepareRun(collapse: () -> Unit) = setCaptureStealth(false, collapse)

    @Synchronized
    fun setCaptureStealth(stealth: Boolean, prepare: (() -> Unit)? = null) {
        expiry?.let(cancel)
        expiry = null
        if (stealth) {
            val watchdog = object : Runnable {
                override fun run() = synchronized(this@OverlayCaptureStealth) {
                    if (expiry === this) setCaptureStealth(false)
                }
            }
            expiry = watchdog
            schedule(watchdog, 12_000L)
        }
        // An interrupted run can leave the window out of sync with the cached request.
        if (requested == stealth && prepare == null) return
        requested = stealth
        compose {
            render(stealth)
            prepare?.invoke()
        }
    }

    // UI thread only. Restoring the same collapsed window changes no game geometry.
    // A normal compose here would invalidate the clean frame before Python could read it.
    @Synchronized fun restoreAfterFrame() {
        if (!requested) return
        expiry?.let(cancel)
        expiry = null
        requested = false
        render(false)
    }

    @Synchronized fun onDismiss() {
        expiry?.let(cancel)
        expiry = null
        requested = false
    }
}

/**
 * Prevents accidental restarts when a manual tap aimed at the Stop button arrives right
 * as a task transitions from active/stopping to IDLE/STOPPED and the Stop slot morphs to Start.
 */
internal class OverlayStartGuard(
    private val nowMs: () -> Long = { System.nanoTime() / 1_000_000L },
    private val cooldownMs: Long = 1_500L,
) {
    private var lastState: HostRunState = HostRunState.IDLE
    private var blockedUntilMs: Long = Long.MIN_VALUE

    private fun isActiveOrStopping(state: HostRunState): Boolean =
        state == HostRunState.RUNNING ||
            state == HostRunState.PAUSED ||
            state == HostRunState.WAITING_MAINTENANCE || state == HostRunState.WAITING_INPUT ||
            state == HostRunState.STOPPING

    private fun isLaunchable(state: HostRunState): Boolean =
        state == HostRunState.IDLE || state == HostRunState.STOPPED

    @Synchronized fun onStateChanged(nextState: HostRunState) {
        if (isActiveOrStopping(lastState) && isLaunchable(nextState)) {
            blockedUntilMs = max(blockedUntilMs, nowMs() + cooldownMs)
        }
        lastState = nextState
    }

    @Synchronized fun onStopRequested() {
        blockedUntilMs = max(blockedUntilMs, nowMs() + cooldownMs)
    }

    @Synchronized fun allowLaunch(): Boolean = nowMs() >= blockedUntilMs

    @Synchronized fun remainingCooldownMs(): Long {
        val now = nowMs()
        return if (now >= blockedUntilMs) 0L else blockedUntilMs - now
    }
}
