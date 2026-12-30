package com.ma9.host.input

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.accessibilityservice.GestureDescription
import android.content.Intent
import android.graphics.Path
import android.graphics.Point
import android.os.Build
import android.os.Handler
import android.os.Looper
import com.ma9.host.input.AccessibilityMultiTouchScheduler.Op
import android.view.Display
import android.view.KeyEvent
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.HostRunState
import com.ma9.host.ui.MainActivity
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

// Identity distinguishes two real events even when both packages are redacted to "<other>".
internal class StartupObservation(val pkg: String? = null) {
    fun next(host: String, hostVisible: Boolean, app: String?, cls: String?): StartupObservation = when {
        app.isNullOrBlank() -> this
        app == host && (pkg == null || !hostVisible && cls?.substringAfterLast('.') != "MainActivity") -> this
        app != host && BoundGameClient.transientWindow(app, cls) -> this
        else -> StartupObservation(if (BoundGameClient.known(app)) app else "<other>")
    }

    // Ignore stale history only for this overlay attempt. Never erase a newer service event.
    fun packageSince(click: StartupObservation?, host: String): String? =
        if (this === click && (pkg == "<other>" || pkg == host)) null else pkg
}

internal fun startupEventPackage(previous: String?, host: String, hostVisible: Boolean, pkg: String?, cls: String?): String? =
    StartupObservation(previous).next(host, hostVisible, pkg, cls).pkg

// The host's focusable overlay can emit a window change when opening or closing the IME.
internal fun accessibilityWindowIdentity(
    previous: String,
    hostPackage: String,
    mainActivityForeground: Boolean,
    eventPackage: String?,
    eventClass: String?,
): String {
    if (eventPackage == hostPackage && !mainActivityForeground &&
        eventClass?.substringAfterLast('.') != "MainActivity") return previous
    if (eventPackage != null && eventPackage != hostPackage &&
        BoundGameClient.transientWindow(eventPackage, eventClass)) return previous
    return BoundGameClient.windowIdentity(eventPackage, eventClass)
}

// Process-local only. A system overlay invalidates live focus, not the last candidate.
// Only an explicit landscape start may reuse the candidate after projection approval.
internal class ManualSessionWindow {
    private var candidate = ""
    private var blocked = false
    private var tokenOwner: String? = null
    @Volatile var focus = ""
        private set

    @Synchronized fun observe(pkg: String, host: String, home: String?, user: Int) {
        if (pkg == "com.android.systemui") return obscure()
        val launcher = pkg == home || pkg.contains(".launcher") || pkg.endsWith(".home")
        if (launcher || pkg == host) candidate = ""
        val allowed = BoundGameClient.manualCandidate(pkg, host, home)
        blocked = !allowed && pkg != host
        focus = if (allowed) BoundGameClient.SessionTarget(user, pkg).key else ""
        if (allowed) {
            candidate = focus
            // Pin an initially anonymous run to its first actual window event.
            if (tokenOwner == "") tokenOwner = focus
        } else if (tokenOwner == "") tokenOwner = null
    }

    @Synchronized fun obscure() {
        focus = ""
    }

    @Synchronized fun start(): String? {
        if (blocked) return null
        focus = candidate.ifEmpty { BoundGameClient.MANUAL }
        tokenOwner = if (candidate.isEmpty()) "" else null
        return focus
    }

    @Synchronized fun current(target: String): String =
        if (target == BoundGameClient.MANUAL && tokenOwner != null && focus.isNotEmpty() &&
            (focus == BoundGameClient.MANUAL || focus == tokenOwner)) target
        else focus
}

/** Gesture injection and hardware emergency stop. No window content access. */
class Ma9AccessibilityService : AccessibilityService() {

    companion object {
        @Volatile
        var instance: Ma9AccessibilityService? = null
            private set
        @Volatile internal var lastObservedTargetPackage: String? = null
            private set

        private val connectionListeners = CopyOnWriteArrayList<(Boolean) -> Unit>()

        @Volatile internal var windowListener: ((Boolean) -> Unit)? = null
        fun isConnected(): Boolean = instance?.rejections?.blocked == false
        internal fun gesturesBlocked() = instance?.rejections?.blocked == true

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

    @Volatile internal var scheduler: AccessibilityMultiTouchScheduler? = null
        private set
    private val invalidate: () -> Unit = { releaseAllTouches() }

    @Volatile private var rejections = GestureRejections()
    internal fun gestureObserver(): (Long, Boolean, Long) -> Unit {
        val binding = rejections
        return { epoch, ok, elapsed ->
            if (binding === rejections && instance === this && EmergencyStopBus.inputStillCurrent(epoch) &&
                binding.record(epoch, ok, elapsed)) notifyConnectionChanged(false)
        }
    }

    private fun createScheduler(): AccessibilityMultiTouchScheduler {
        val handler = Handler(Looper.getMainLooper())
        var previous = mapOf<Int, GestureDescription.StrokeDescription>()
        return AccessibilityMultiTouchScheduler(
            current = { instance === this && isConnected() && EmergencyStopBus.inputStillCurrent(it) },
            observe = gestureObserver(),
            post = { delay, work -> handler.postDelayed({ work() }, delay) },
        ) { frame, finish ->
            val next = mutableMapOf<Int, GestureDescription.StrokeDescription>()
            val builder = newGestureBuilder()
            for (part in frame) {
                val p = part.points
                val path = Path().apply {
                    moveTo(p[0], p[1])
                    for (i in 2 until p.size step 2) lineTo(p[i], p[i + 1])
                }
                val stroke = if (part.continued) {
                    previous.getValue(part.slot).continueStroke(path, 0L, part.duration, part.keep)
                } else GestureDescription.StrokeDescription(path, part.startMs, part.duration, part.keep)
                builder.addStroke(stroke)
                if (part.keep) next[part.slot] = stroke
            }
            val gesture = builder.build()
            finish.markSent()
            val accepted = dispatchGesture(gesture, object : GestureResultCallback() {
                override fun onCompleted(gestureDescription: GestureDescription?) = finish(true)
                override fun onCancelled(gestureDescription: GestureDescription?) = finish(false)
            }, handler)
            if (accepted) previous = next
            accepted
        }
    }

    override fun onServiceConnected() {
        super.onServiceConnected()
        startupObservation = StartupObservation()
        foregroundWindow = ""
        manualWindow = ManualSessionWindow()
        homePackage = runCatching {
            Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME)
                .resolveActivity(packageManager)?.packageName?.takeUnless { it == "android" }
        }.getOrNull()
        runCatching {
            serviceInfo = serviceInfo?.apply {
                flags = flags or AccessibilityServiceInfo.FLAG_REQUEST_FILTER_KEY_EVENTS
            }
        }
        scheduler?.close()
        rejections = GestureRejections()
        val capabilities = serviceInfo?.capabilities ?: 0
        scheduler = if (Build.VERSION.SDK_INT >= 26 &&
            capabilities and AccessibilityServiceInfo.CAPABILITY_CAN_PERFORM_GESTURES != 0
        ) createScheduler() else null
        EmergencyStopBus.addInvalidationListener(invalidate)
        instance = this
        notifyConnectionChanged(true)
    }

    private var homePackage: String? = null
    @Volatile internal var manualWindow = ManualSessionWindow()
        private set

    internal fun windowFor(target: String?) =
        if (target != null && BoundGameClient.scoped(target)) manualWindow.current(target) else foregroundWindow

    @Volatile internal var foregroundWindow = ""
        private set
    @Volatile internal var startupObservation = StartupObservation()
        private set

    internal fun dismissShade(): Boolean {
        if (Build.VERSION.SDK_INT < 31 || instance !== this) return false
        // Require a fresh focus event. A cached game window predating the shade is not evidence.
        foregroundWindow = ""
        manualWindow.obscure()
        return runCatching { performGlobalAction(GLOBAL_ACTION_DISMISS_NOTIFICATION_SHADE) }.getOrDefault(false)
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event?.eventType != AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) return
        val pkg = event.packageName?.toString()
        if (pkg == "com.android.systemui" && instance === this) {
            val name = event.className?.toString().orEmpty()
            if (!name.contains("VolumeDialog") && !name.contains("Toast")) {
                foregroundWindow = ""
                manualWindow.observe(pkg, packageName, homePackage, 0)
                startupObservation = StartupObservation("<other>")
                windowListener?.invoke(true)
            }
            return
        }
        if (pkg != null && pkg == homePackage) {
            startupObservation = StartupObservation("<other>")
            foregroundWindow = ""
            manualWindow.observe(pkg, packageName, homePackage, android.os.Process.myUid() / 100000)
            windowListener?.invoke(false)
            return
        }
        val cls = event.className?.toString()
        val overlay = pkg == packageName && !MainActivity.isForeground &&
            cls?.substringAfterLast('.') != "MainActivity"
        val excluded = pkg == "com.tencent.mobileqq" || pkg == "com.android.settings" || pkg == packageName
        if (!overlay && pkg != null && (excluded || !BoundGameClient.transientWindow(pkg, cls))) {
            // Accessibility window events have no public owner UID. Scope to the service profile.
            manualWindow.observe(pkg, packageName, homePackage, android.os.Process.myUid() / 100000)
        }
        startupObservation = startupObservation.next(packageName, MainActivity.isForeground, pkg, cls)
        foregroundWindow = accessibilityWindowIdentity(
            foregroundWindow, packageName, MainActivity.isForeground, pkg, cls,
        )
        if (foregroundWindow in BoundGameClient.MAINLAND_CHANNELS) lastObservedTargetPackage = foregroundWindow
        if (!overlay && pkg != null && (excluded || !BoundGameClient.transientWindow(pkg, cls))) windowListener?.invoke(false)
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
        startupObservation = StartupObservation()
        foregroundWindow = ""
        manualWindow = ManualSessionWindow()
        EmergencyStopBus.removeInvalidationListener(invalidate)
        scheduler?.close()
        scheduler = null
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

    fun performTap(x: Int, y: Int, holdMs: Long = 55L, contact: Int = 0,
                   epoch: Long = EmergencyStopBus.captureEpoch()): Boolean {
        if (epoch < 0L || Looper.myLooper() == Looper.getMainLooper()) return false
        if (Build.VERSION.SDK_INT >= 26) return scheduler?.perform(
            Op.TAP, contact, epoch, floatArrayOf(x.toFloat(), y.toFloat()), holdMs.coerceIn(25L, 300L)
        ) == true
        val path = Path().apply { moveTo(x.toFloat(), y.toFloat()) }
        val stroke = GestureDescription.StrokeDescription(path, 0L, holdMs.coerceIn(25L, 300L))
        return dispatchBlocking(newGestureBuilder().addStroke(stroke).build(), holdMs + 1500L, epoch)
    }

    @Suppress("DEPRECATION")
    fun performSwipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int, contact: Int = 0): Boolean {
        val epoch = EmergencyStopBus.captureEpoch()
        if (epoch < 0L || Looper.myLooper() == Looper.getMainLooper()) return false
        val dur = durationMs.toLong().coerceIn(80L, 2500L)
        val bounds = Point()
        getSystemService(WindowManager::class.java).defaultDisplay.getRealSize(bounds)
        if (SwipeGeometry.pullsShade(bounds.y, y1, y2)) return false
        val points = SwipeGeometry.points(bounds.x, bounds.y, x1, y1, x2, y2, dur)
        if (points.isEmpty()) return false
        if (Build.VERSION.SDK_INT >= 26) return scheduler?.perform(Op.SWIPE, contact, epoch, points, dur) == true
        val path = Path().apply {
            moveTo(points[0], points[1])
            for (i in 2 until points.size step 2) lineTo(points[i], points[i + 1])
        }
        val stroke = GestureDescription.StrokeDescription(path, 0L, dur)
        return dispatchBlocking(newGestureBuilder().addStroke(stroke).build(), dur + 2000L, epoch)
    }

    private fun contact(op: Op, slot: Int, x: Int, y: Int): Boolean {
        if (Looper.myLooper() == Looper.getMainLooper()) return false
        return scheduler?.perform(op, slot, EmergencyStopBus.captureEpoch(), floatArrayOf(x.toFloat(), y.toFloat())) == true
    }

    fun performTouchDown(x: Int, y: Int, contact: Int) = contact(Op.DOWN, contact, x, y)
    fun performTouchMove(x: Int, y: Int, contact: Int) = contact(Op.MOVE, contact, x, y)
    fun performTouchUp(contact: Int) = contact(Op.UP, contact, 0, 0)

    fun releaseAllTouches() {
        scheduler?.releaseAll()
    }

    private fun dispatchBlocking(gesture: GestureDescription, timeoutMs: Long, epoch: Long?): Boolean {
        if (instance !== this || (epoch != null && !EmergencyStopBus.inputStillCurrent(epoch))) return false
        val latch = CountDownLatch(1)
        val completed = AtomicBoolean(false)
        val observe = gestureObserver()
        val started = System.nanoTime()
        val accepted = dispatchGesture(
            gesture,
            object : GestureResultCallback() {
                override fun onCompleted(gestureDescription: GestureDescription?) {
                    observe(epoch ?: -1, true, System.nanoTime() - started)
                    completed.set(true)
                    latch.countDown()
                }

                override fun onCancelled(gestureDescription: GestureDescription?) {
                    observe(epoch ?: -1, false, System.nanoTime() - started)
                    completed.set(false)
                    latch.countDown()
                }
            },
            null,
        )
        if (!accepted) {
            observe(epoch ?: -1, false, 0L)
            return false
        }
        return latch.await(timeoutMs, TimeUnit.MILLISECONDS) && completed.get()
    }
}
