package com.ma9.host.input

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.accessibilityservice.GestureDescription
import android.content.Intent
import android.graphics.Path
import android.graphics.Point
import android.os.Build
import android.os.Looper
import android.view.Display
import android.view.KeyEvent
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.HostRunState
import com.ma9.host.ui.MainActivity
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

// Startup only needs package identity. Keep the stricter activity checks for in-run actions.
internal fun startupEventPackage(previous: String, host: String, hostVisible: Boolean, pkg: String?, cls: String?): String =
    when {
        pkg == host && !hostVisible && cls?.substringAfterLast('.') != "MainActivity" -> previous
        pkg in BoundGameClient.MAINLAND_CHANNELS -> pkg.orEmpty()
        else -> ""
    }

internal fun startupApplication(
    host: String, cached: String, windows: Sequence<Pair<Int, () -> String?>>, active: () -> String?,
): String? {
    fun ignored(pkg: String?) = pkg == host || pkg == "com.android.systemui"
    fun game(pkg: String?) = pkg?.takeIf { it in BoundGameClient.MAINLAND_CHANNELS }
    // Windows arrive in descending layer order. Never search behind another application.
    for ((type, read) in windows) {
        if (type != AccessibilityWindowInfo.TYPE_APPLICATION) continue
        val pkg = read() ?: break
        if (!ignored(pkg)) return game(pkg)
    }
    val pkg = active()
    if (pkg != null && !ignored(pkg)) return game(pkg)
    return game(cached).orEmpty()
}

// The host's focusable overlay can emit a window change when opening or closing the IME.
// A real keyboard/system package still goes through the normal foreground check.
internal fun accessibilityWindowIdentity(
    previous: String,
    hostPackage: String,
    mainActivityForeground: Boolean,
    eventPackage: String?,
    eventClass: String?,
): String {
    if (eventPackage == hostPackage && !mainActivityForeground &&
        eventClass?.substringAfterLast('.') != "MainActivity") return previous
    return BoundGameClient.windowIdentity(eventPackage, eventClass)
}

/**
 * AccessibilityService providing:
 *   1. Non-root single-touch tap, anti-fling swipe, AND continuous single-finger hold/move/release
 *      (via chained `continueStroke` slices) so TouchDrive brake/drift & carousels work out-of-the-box.
 *   2. Hardware-priority Emergency Stop on physical Volume-Down key press.
 */
class Ma9AccessibilityService : AccessibilityService() {

    companion object {
        private const val HOLD_SLICE_MS = 65L

        @Volatile
        var instance: Ma9AccessibilityService? = null
            private set
        @Volatile internal var lastObservedTargetPackage: String? = null
            private set

        private val connectionListeners = CopyOnWriteArrayList<(Boolean) -> Unit>()

        fun isConnected(): Boolean = instance != null

        fun addConnectionListener(listener: (Boolean) -> Unit) {
            connectionListeners.addIfAbsent(listener)
        }

        fun removeConnectionListener(listener: (Boolean) -> Unit) {
            connectionListeners.remove(listener)
        }

        internal fun notifyConnectionChanged(connected: Boolean) {
            for (listener in connectionListeners) {
                runCatching { listener(connected) }
            }
        }
    }

    private val holdLock = Any()
    private var heldContact: Int = -1
    private var holdEpoch: Long = -1L
    private var curX: Float = 0f
    private var curY: Float = 0f
    private var targetX: Float = 0f
    private var targetY: Float = 0f
    private var releasing: Boolean = false
    private var releaseLatch: CountDownLatch? = null

    override fun onServiceConnected() {
        super.onServiceConnected()
        canReadWindows = false
        runCatching {
            serviceInfo = serviceInfo?.apply {
                flags = flags or AccessibilityServiceInfo.FLAG_REQUEST_FILTER_KEY_EVENTS
                canReadWindows = capabilities and AccessibilityServiceInfo.CAPABILITY_CAN_RETRIEVE_WINDOW_CONTENT != 0
                if (canReadWindows) {
                    flags = flags or AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS
                }
            }
        }
        instance = this
        notifyConnectionChanged(true)
    }

    @Volatile internal var foregroundWindow = ""
        private set
    @Volatile private var startupEvent = ""
    private var canReadWindows = false

    @Suppress("DEPRECATION")
    private fun AccessibilityNodeInfo.readPackage(): String? =
        try { packageName?.toString() } finally { recycle() }

    @Suppress("DEPRECATION")
    internal fun startupGame(): String? {
        if (instance !== this || MainActivity.isForeground) return null
        if (!canReadWindows) return startupEvent
        val current = runCatching { windows }.getOrNull().orEmpty()
        try {
            val layers = current.asSequence().map { window ->
                window.type to {
                    runCatching {
                        val root = if (Build.VERSION.SDK_INT >= 33) window.getRoot(0) else window.root
                        root?.readPackage()
                    }.getOrNull()
                }
            }
            val result = startupApplication(packageName, startupEvent, layers) {
                if (current.any { it.isActive && it.type != AccessibilityWindowInfo.TYPE_APPLICATION })
                    return@startupApplication null
                runCatching {
                    val root = if (Build.VERSION.SDK_INT >= 33) getRootInActiveWindow(0) else rootInActiveWindow
                    root?.readPackage()
                }.getOrNull()
            }
            return result.takeIf { instance === this && !MainActivity.isForeground }
        } finally {
            current.forEach { it.recycle() }
        }
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event?.eventType != AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) return
        val pkg = event.packageName?.toString()
        val cls = event.className?.toString()
        startupEvent = startupEventPackage(startupEvent, packageName, MainActivity.isForeground, pkg, cls)
        foregroundWindow = accessibilityWindowIdentity(
            foregroundWindow, packageName, MainActivity.isForeground, pkg, cls,
        )
        if (foregroundWindow in BoundGameClient.MAINLAND_CHANNELS) lastObservedTargetPackage = foregroundWindow
    }

    override fun onInterrupt() {
        releaseAllTouches()
        if (instance === this) notifyConnectionChanged(true)
    }

    override fun onUnbind(intent: Intent?): Boolean {
        disconnect()
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        disconnect()
        super.onDestroy()
    }

    private fun disconnect() {
        startupEvent = ""
        foregroundWindow = ""
        releaseAllTouches()
        if (instance === this) {
            instance = null
            notifyConnectionChanged(false)
        }
    }

    override fun onKeyEvent(event: KeyEvent?): Boolean {
        if (instance === this && event != null &&
            event.keyCode == KeyEvent.KEYCODE_VOLUME_DOWN &&
            event.action == KeyEvent.ACTION_DOWN
        ) {
            val state = EmergencyStopBus.currentState()
            if (state == HostRunState.RUNNING ||
                state == HostRunState.PAUSED ||
                state == HostRunState.WAITING_INPUT
            ) {
                releaseAllTouches()
                EmergencyStopBus.triggerStop("hardware_volume_down")
                return true
            }
        }
        return super.onKeyEvent(event)
    }

    private fun newGestureBuilder(): GestureDescription.Builder =
        GestureDescription.Builder().apply {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                setDisplayId(Display.DEFAULT_DISPLAY)
            }
        }

    fun performTap(x: Int, y: Int, holdMs: Long = 55L): Boolean {
        val epoch = EmergencyStopBus.captureEpoch()
        if (epoch < 0L) return false
        releaseAllTouches()
        val path = Path().apply { moveTo(x.toFloat(), y.toFloat()) }
        val stroke = GestureDescription.StrokeDescription(path, 0L, holdMs.coerceIn(25L, 300L))
        return dispatchBlocking(newGestureBuilder().addStroke(stroke).build(), holdMs + 1500L, epoch)
    }

    @Suppress("DEPRECATION")
    fun performSwipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int): Boolean {
        val epoch = EmergencyStopBus.captureEpoch()
        if (epoch < 0L) return false
        releaseAllTouches()
        val dur = durationMs.toLong().coerceIn(80L, 2500L)
        val bounds = Point()
        getSystemService(WindowManager::class.java).defaultDisplay.getRealSize(bounds)
        val points = SwipeGeometry.points(bounds.x, bounds.y, x1, y1, x2, y2, dur)
        if (points.isEmpty()) return false
        val path = Path().apply {
            moveTo(points[0], points[1])
            for (i in 2 until points.size step 2) lineTo(points[i], points[i + 1])
        }
        val stroke = GestureDescription.StrokeDescription(path, 0L, dur)
        return dispatchBlocking(newGestureBuilder().addStroke(stroke).build(), dur + 2000L, epoch)
    }

    fun performTouchDown(x: Int, y: Int, contact: Int): Boolean {
        val epoch = EmergencyStopBus.captureEpoch()
        if (epoch < 0L || !EmergencyStopBus.inputStillCurrent(epoch)) return false
        releaseAllTouches()
        val fx = x.toFloat()
        val fy = y.toFloat()
        val startedLatch = CountDownLatch(1)
        val doneLatch = CountDownLatch(1)
        val acceptedFlag = AtomicBoolean(false)

        val initPath = Path().apply {
            moveTo(fx, fy)
            lineTo(fx, fy)
        }
        val initStroke = GestureDescription.StrokeDescription(initPath, 0L, HOLD_SLICE_MS, true)
        synchronized(holdLock) {
            heldContact = contact
            holdEpoch = epoch
            curX = fx
            curY = fy
            targetX = fx
            targetY = fy
            releasing = false
            releaseLatch = doneLatch
        }
        val ok = dispatchHoldSlice(initStroke, doneLatch, epoch, startedLatch, acceptedFlag)
        if (!ok) {
            clearHoldState(doneLatch)
            return false
        }
        startedLatch.await(150L, TimeUnit.MILLISECONDS)
        return acceptedFlag.get() && EmergencyStopBus.inputStillCurrent(epoch)
    }

    fun performTouchMove(x: Int, y: Int, contact: Int): Boolean {
        synchronized(holdLock) {
            if (heldContact != contact || releasing || !EmergencyStopBus.inputStillCurrent(holdEpoch)) {
                return false
            }
            targetX = x.toFloat()
            targetY = y.toFloat()
            return true
        }
    }

    fun performTouchUp(contact: Int): Boolean {
        val latch: CountDownLatch?
        synchronized(holdLock) {
            if (heldContact < 0 || (contact >= 0 && heldContact != contact)) return true
            releasing = true
            latch = releaseLatch
        }
        latch?.await(260L, TimeUnit.MILLISECONDS)
        return true
    }

    fun releaseAllTouches() {
        val latch: CountDownLatch?
        synchronized(holdLock) {
            if (heldContact < 0) return
            releasing = true
            latch = releaseLatch
        }
        if (Looper.myLooper() != Looper.getMainLooper()) {
            latch?.await(260L, TimeUnit.MILLISECONDS)
        }
    }

    private fun clearHoldState(latch: CountDownLatch?) {
        synchronized(holdLock) {
            if (releaseLatch === latch) {
                heldContact = -1
                holdEpoch = -1L
                releasing = false
                releaseLatch = null
            }
        }
        latch?.countDown()
    }

    private fun dispatchHoldSlice(
        stroke: GestureDescription.StrokeDescription,
        latch: CountDownLatch,
        epoch: Long,
        startedLatch: CountDownLatch? = null,
        acceptedFlag: AtomicBoolean? = null,
    ): Boolean {
        if (instance !== this || !EmergencyStopBus.inputStillCurrent(epoch)) return false
        val gesture = newGestureBuilder().addStroke(stroke).build()
        val dispatched = dispatchGesture(
            gesture,
            object : GestureResultCallback() {
                override fun onCompleted(gestureDescription: GestureDescription?) {
                    acceptedFlag?.set(true)
                    startedLatch?.countDown()
                    chainNextHoldSlice(stroke, latch, epoch)
                }

                override fun onCancelled(gestureDescription: GestureDescription?) {
                    acceptedFlag?.set(false)
                    startedLatch?.countDown()
                    clearHoldState(latch)
                }
            },
            null,
        )
        if (dispatched) {
            acceptedFlag?.set(true)
            startedLatch?.countDown()
        }
        return dispatched
    }

    private fun chainNextHoldSlice(
        prevStroke: GestureDescription.StrokeDescription,
        latch: CountDownLatch,
        epoch: Long,
    ) {
        if (instance !== this) {
            clearHoldState(latch)
            return
        }
        val segPath: Path
        val finishNow: Boolean
        synchronized(holdLock) {
            if (releaseLatch !== latch) return
            finishNow = releasing || !EmergencyStopBus.inputStillCurrent(epoch)
            val nextX = if (finishNow) curX else targetX
            val nextY = if (finishNow) curY else targetY
            segPath = Path().apply {
                moveTo(curX, curY)
                lineTo(nextX, nextY)
            }
            curX = nextX
            curY = nextY
        }
        if (finishNow) {
            val endStroke = runCatching { prevStroke.continueStroke(segPath, 0L, 20L, false) }.getOrNull()
            if (endStroke != null && instance === this) {
                val dispatched = dispatchGesture(
                    newGestureBuilder().addStroke(endStroke).build(),
                    object : GestureResultCallback() {
                        override fun onCompleted(gestureDescription: GestureDescription?) = clearHoldState(latch)
                        override fun onCancelled(gestureDescription: GestureDescription?) = clearHoldState(latch)
                    },
                    null,
                )
                if (!dispatched) clearHoldState(latch)
            } else {
                clearHoldState(latch)
            }
            return
        }
        val nextStroke = runCatching { prevStroke.continueStroke(segPath, 0L, HOLD_SLICE_MS, true) }.getOrNull()
        if (nextStroke == null || !dispatchHoldSlice(nextStroke, latch, epoch)) {
            clearHoldState(latch)
        }
    }

    private fun dispatchBlocking(gesture: GestureDescription, timeoutMs: Long, epoch: Long?): Boolean {
        if (instance !== this || (epoch != null && !EmergencyStopBus.inputStillCurrent(epoch))) return false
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
