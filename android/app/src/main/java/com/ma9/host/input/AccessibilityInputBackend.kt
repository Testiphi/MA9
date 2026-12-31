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

internal inline fun tapHoldMs(contact: Int, menuTimeout: () -> Long): Long =
    if (contact > 0) 45L else menuTimeout()

internal fun concurrentGestures(sdk: Int, scheduler: AccessibilityMultiTouchScheduler?) =
    sdk >= 26 && scheduler?.active == true

// PythonBridge already mapped the canvas point to the rotated default display.
private fun ResolvedDisplayGeometry.containsTap(x: Int, y: Int) =
    displayWidth > displayHeight && x in 0 until displayWidth && y in 0 until displayHeight

internal fun confirmedTap(
    screen: ResolvedDisplayGeometry, x: Int, y: Int, current: () -> Boolean,
    timeoutMs: Long = 2200L, send: ((Boolean) -> Unit) -> Boolean,
): String {
    if (!screen.containsTap(x, y)) return "bounds"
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
 * Only advertise concurrency while a continuation-capable service is bound.
 */
class AccessibilityInputBackend : InputBackend, GameLifecyclePort {
    private val callbacks by lazy { Handler(HandlerThread("ma9-gesture-results").apply { start() }.looper) }
    private var display: PrimaryDisplayReader? = null
    override fun inspectCurrentGame(boundGame: String): String =
        BoundGameClient.gameForWindow(Ma9AccessibilityService.instance?.windowFor(boundGame).orEmpty(), boundGame)

    override val name: String = "accessibility"
    override val supportsMultitouch: Boolean
        get() = concurrentGestures(Build.VERSION.SDK_INT, Ma9AccessibilityService.instance?.scheduler)

    override fun isReady(): Boolean = Ma9AccessibilityService.isConnected()

    override fun tap(x: Int, y: Int, contact: Int): Boolean {
        val epoch = EmergencyStopBus.captureEpoch()
        val service = Ma9AccessibilityService.instance ?: return false
        if (epoch < 0 || Looper.myLooper() == Looper.getMainLooper()) return false
        val reader = display ?: PrimaryDisplayReader(service.applicationContext).also { display = it }
        val status = try {
            val capabilities = service.serviceInfo?.capabilities ?: 0
            if (capabilities and AccessibilityServiceInfo.CAPABILITY_CAN_PERFORM_GESTURES == 0) return false
            val screen = reader.readResolvedGeometry()
            if (!screen.containsTap(x, y)) return false
            val safeY = SwipeGeometry.tapY(screen.displayHeight, y)
            val holdMs = tapHoldMs(contact) { ViewConfiguration.getTapTimeout().toLong() }
            if (Build.VERSION.SDK_INT >= 26) {
                val done = service.performTap(x, safeY, holdMs, contact, epoch)
                return finishAccessibilityGesture(done) { Ma9AccessibilityService.instance === service }
            }
            val path = Path().apply { moveTo(x.toFloat(), safeY.toFloat()) }
            val stroke = GestureDescription.StrokeDescription(path, 0, holdMs)
            val gesture = GestureDescription.Builder().apply {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) setDisplayId(Display.DEFAULT_DISPLAY)
            }.addStroke(stroke).build()
            confirmedTap(screen, x, y, {
                Ma9AccessibilityService.instance === service && EmergencyStopBus.inputStillCurrent(epoch)
            }) { finish ->
                val observe = service.gestureObserver()
                val started = System.nanoTime()
                fun result(ok: Boolean) {
                    observe(epoch, ok, System.nanoTime() - started)
                    finish(ok)
                }
                service.dispatchGesture(gesture, object : AccessibilityService.GestureResultCallback() {
                    override fun onCompleted(gestureDescription: GestureDescription?) = result(true)
                    override fun onCancelled(gestureDescription: GestureDescription?) = result(false)
                }, callbacks).also { if (!it) observe(epoch, false, 0L) }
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
        val completed = service.performSwipe(x1, y1, x2, y2, durationMs, contact)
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
