package com.ma9.host.input

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.accessibilityservice.GestureDescription
import android.graphics.Path
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.view.Display
import android.view.ViewConfiguration
import com.ma9.host.capture.DisplayGeometryResolver.ResolvedDisplayGeometry
import com.ma9.host.capture.PrimaryDisplayReader
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.GameLifecyclePort
import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException

// PythonBridge already mapped the canvas point to the rotated default display.
internal fun confirmedTap(
    screen: ResolvedDisplayGeometry, x: Int, y: Int, current: () -> Boolean,
    timeoutMs: Long = 2200L, send: ((Boolean) -> Unit) -> Boolean,
): String {
    if (screen.displayWidth <= screen.displayHeight || x !in 0 until screen.displayWidth ||
        y !in 0 until screen.displayHeight) return "bounds"
    val result = CompletableFuture<Boolean>()
    if (!current()) return "stale"
    if (!send { result.complete(it) }) return "rejected"
    return try {
        when {
            !result.get(timeoutMs, TimeUnit.MILLISECONDS) -> "cancelled"
            !current() -> "stale"
            else -> "completed"
        }
    } catch (_: TimeoutException) { "timeout" }
}

// A gesture can finish while the overlay pauses the worker. Hand the original result
// back after inspection so the next frame probe doesn't see the paused capture epoch.
// Never retry here: Android may already have delivered the gesture.
internal fun finishAccessibilityGesture(completed: Boolean, sameService: () -> Boolean): Boolean {
    if (!sameService()) return false
    if (EmergencyStopBus.isPaused() && EmergencyStopBus.waitIfPausedOrStopping()) return false
    return completed && !EmergencyStopBus.isStopping() && sameService()
}

/**
 * Default non-root input backend backed by Ma9AccessibilityService.
 * Reports supportsMultitouch = false so MA9's TouchDrive actuator automatically uses
 * single-gesture release-and-rehold coordination around concurrent nitro/route inputs.
 */
class AccessibilityInputBackend : InputBackend, GameLifecyclePort {
    private val callbacks by lazy { Handler(HandlerThread("ma9-gesture-results").apply { start() }.looper) }
    private var display: PrimaryDisplayReader? = null
    override fun inspectCurrentGame(boundGame: String): String =
        BoundGameClient.gameForWindow(Ma9AccessibilityService.instance?.foregroundWindow.orEmpty(), boundGame)

    override val name: String = "accessibility"
    override val supportsMultitouch: Boolean = false

    override fun isReady(): Boolean = Ma9AccessibilityService.isConnected()

    override fun tap(x: Int, y: Int, contact: Int): Boolean {
        val epoch = EmergencyStopBus.captureEpoch()
        val service = Ma9AccessibilityService.instance ?: return false
        if (epoch < 0 || Looper.myLooper() == Looper.getMainLooper()) return false
        val reader = display ?: PrimaryDisplayReader(service.applicationContext).also { display = it }
        val status = try {
            val capabilities = service.serviceInfo?.capabilities ?: 0
            if (capabilities and AccessibilityServiceInfo.CAPABILITY_CAN_PERFORM_GESTURES == 0) return false
            service.releaseAllTouches()
            val screen = reader.readResolvedGeometry()
            val path = Path().apply { moveTo(x.toFloat(), y.toFloat()) }
            val stroke = GestureDescription.StrokeDescription(path, 0, ViewConfiguration.getTapTimeout().toLong())
            val gesture = GestureDescription.Builder().apply {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) setDisplayId(Display.DEFAULT_DISPLAY)
            }.addStroke(stroke).build()
            confirmedTap(screen, x, y, {
                Ma9AccessibilityService.instance === service && EmergencyStopBus.inputStillCurrent(epoch)
            }) { finish ->
                service.dispatchGesture(gesture, object : AccessibilityService.GestureResultCallback() {
                    override fun onCompleted(gestureDescription: GestureDescription?) = finish(true)
                    override fun onCancelled(gestureDescription: GestureDescription?) = finish(false)
                }, callbacks)
            }
        } catch (e: InterruptedException) {
            Thread.currentThread().interrupt()
            return false
        } catch (e: RuntimeException) { e.javaClass.simpleName }
        if (status != "completed") android.util.Log.w("MA9-Input", "Accessibility tap: $status")
        return finishAccessibilityGesture(status == "completed") { Ma9AccessibilityService.instance === service }
    }

    override fun swipe(
        x1: Int,
        y1: Int,
        x2: Int,
        y2: Int,
        durationMs: Int,
        contact: Int,
    ): Boolean {
        if (EmergencyStopBus.isStopping() || Looper.myLooper() == Looper.getMainLooper()) return false
        val service = Ma9AccessibilityService.instance ?: return false
        val completed = service.performSwipe(x1, y1, x2, y2, durationMs)
        return finishAccessibilityGesture(completed) { Ma9AccessibilityService.instance === service }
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
