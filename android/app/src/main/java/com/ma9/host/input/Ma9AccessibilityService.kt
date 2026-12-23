package com.ma9.host.input

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.accessibilityservice.GestureDescription
import android.graphics.Path
import android.view.KeyEvent
import android.view.accessibility.AccessibilityEvent
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.HostRunState
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * AccessibilityService providing:
 *   1. Single-touch tap & swipe injection via dispatchGesture (no root/Shizuku required for Phase 1).
 *   2. Hardware-priority Emergency Stop on physical Volume-Down key press (requires
 *      android:canRequestFilterKeyEvents="true" in accessibility_service_config.xml).
 */
class Ma9AccessibilityService : AccessibilityService() {

    companion object {
        @Volatile
        var instance: Ma9AccessibilityService? = null
            private set

        fun isConnected(): Boolean = instance != null
    }

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
        // Explicitly assert key-event filtering flag at runtime for Android 12-15 compatibility
        runCatching {
            serviceInfo = serviceInfo?.apply {
                flags = flags or AccessibilityServiceInfo.FLAG_REQUEST_FILTER_KEY_EVENTS
            }
        }
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        // Window content retrieval is intentionally disabled (canRetrieveWindowContent = false).
    }

    override fun onInterrupt() {
        EmergencyStopBus.triggerStop("accessibility_interrupted")
    }

    override fun onDestroy() {
        if (instance === this) {
            instance = null
        }
        super.onDestroy()
    }

    override fun onKeyEvent(event: KeyEvent?): Boolean {
        if (event != null &&
            event.keyCode == KeyEvent.KEYCODE_VOLUME_DOWN &&
            event.action == KeyEvent.ACTION_DOWN
        ) {
            val state = EmergencyStopBus.currentState()
            if (state == HostRunState.RUNNING || state == HostRunState.PAUSED) {
                EmergencyStopBus.triggerStop("hardware_volume_down")
                return true
            }
        }
        return super.onKeyEvent(event)
    }

    fun performTap(x: Int, y: Int, holdMs: Long = 55L): Boolean {
        val epoch = EmergencyStopBus.captureEpoch()
        if (epoch < 0L) return false
        val path = Path().apply { moveTo(x.toFloat(), y.toFloat()) }
        val stroke = GestureDescription.StrokeDescription(path, 0L, holdMs.coerceIn(25L, 300L))
        return dispatchBlocking(GestureDescription.Builder().addStroke(stroke).build(), holdMs + 1500L, epoch)
    }

    fun performSwipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int): Boolean {
        val epoch = EmergencyStopBus.captureEpoch()
        if (epoch < 0L) return false
        val dur = durationMs.toLong().coerceIn(80L, 2500L)
        val path = Path().apply {
            moveTo(x1.toFloat(), y1.toFloat())
            lineTo(x2.toFloat(), y2.toFloat())
        }
        // For UI list/carousel drags (dur >= 260ms), hold stationary 110ms at the end via continueStroke
        // so Unity ScrollRect release velocity drops to zero (eliminates inertial fling overshoot).
        if (dur >= 260L) {
            val dragStroke = GestureDescription.StrokeDescription(path, 0L, dur, true)
            val drag = GestureDescription.Builder().addStroke(dragStroke).build()
            if (!dispatchBlocking(drag, dur + 2000L, epoch)) return false
            // Finish this accepted stroke even if paused. Never start another stroke.
            val holdPath = Path().apply { moveTo(x2.toFloat(), y2.toFloat()) }
            val holdStroke = dragStroke.continueStroke(holdPath, 0L, 110L, false)
            val end = GestureDescription.Builder().addStroke(holdStroke).build()
            val released = dispatchBlocking(end, 1500L, null)
            return released && EmergencyStopBus.inputStillCurrent(epoch)
        }
        val stroke = GestureDescription.StrokeDescription(path, 0L, dur)
        return dispatchBlocking(GestureDescription.Builder().addStroke(stroke).build(), dur + 2000L, epoch)
    }

    private fun dispatchBlocking(gesture: GestureDescription, timeoutMs: Long, epoch: Long?): Boolean {
        if (epoch != null && !EmergencyStopBus.inputStillCurrent(epoch)) return false
        val latch = CountDownLatch(1)
        val completed = AtomicBoolean(false)
        val accepted = dispatchGesture(
            gesture,
            object : GestureResultCallback() {
                override fun onCompleted(gestureDescription: GestureDescription?) {
                    completed.set(true)
                    latch.countDown()
                }

                override fun onCancelled(gestureDescription: GestureDescription?) {
                    completed.set(false)
                    latch.countDown()
                }
            },
            null,
        )
        if (!accepted) return false
        return latch.await(timeoutMs, TimeUnit.MILLISECONDS) && completed.get()
    }
}
