package com.ma9.host.input

import android.content.Context
import android.os.Binder
import android.os.Process
import android.os.SystemClock
import android.view.InputDevice
import android.view.InputEvent
import android.view.MotionEvent
import androidx.annotation.Keep
import com.ma9.host.BuildConfig
import java.lang.reflect.Method
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import kotlin.math.max
import kotlin.system.exitProcess

internal object StartupShell {
    fun launch(pkg: String, query: (List<String>) -> String?): Boolean {
        val args = ShizukuInputBackend.launcherCommand(pkg) ?: return false
        val command = listOf("cmd", "activity", "start-activity") + args.drop(2)
        val first = query(command) ?: return false
        // Only retry a definite missing component, never an uncertain dispatch or a denial.
        val output = if ("Error type 3" in first)
            query(command.dropLast(2) + listOf("-p", pkg)) ?: return false
        else first
        return !output.contains("Error", ignoreCase = true) && !output.contains("Exception")
    }

    fun window(query: (List<String>) -> String?): String? {
        val text = query(listOf("dumpsys", "-t", "1", "window", "displays")) ?: return null
        return ShizukuInputBackend.focusedGame(text.lineSequence())
    }
}

/**
 * Privileged Shizuku UserService (shell uid=2000 or root uid=0) synthesizing spec-compliant
 * Android multi-touch MotionEvents via InputManagerGlobal / InputManager.injectInputEvent.
 *
 * Supports simultaneous 3+ contact slots required by MA9 TouchDrive:
 *   - contact 1: Brake / Drift hold
 *   - contact 2: Nitro tap / double-tap
 *   - contact 3: Route swipe left / right
 */
@Keep
class ShizukuTouchUserService() : ITouchInjectorService.Stub() {

    @Keep
    constructor(@Suppress("UNUSED_PARAMETER") context: Context) : this()

    private data class PointerState(
        val pointerId: Int,
        var x: Float,
        var y: Float,
    )

    private val lock = Any()
    private val activePointers = LinkedHashMap<Int, PointerState>()
    private var downTimeMs: Long = 0L

    private val injectorInstance: Any? by lazy { resolveInputManagerInstance() }
    private val injectMethod: Method? by lazy { resolveInjectMethod(injectorInstance) }
    private val setDisplayIdMethod: Method? by lazy {
        runCatching {
            MotionEvent::class.java.getMethod("setDisplayId", Int::class.javaPrimitiveType)
        }.getOrNull()
    }

    override fun ping(): Boolean = privilegedUid(Process.myUid()) && injectorInstance != null && injectMethod != null

    override fun getUid(): Int = Process.myUid()

    // Require an authorized privileged service and an idle input stream.
    private val client = BoundGameClient(BuildConfig.APPLICATION_ID) { localQuery(it) }

    override fun inspectCurrentGame(): String = synchronized(lock) {
        if (!privilegedUid(Process.myUid()) || activePointers.isNotEmpty()) ""
        else client.inspect(Binder.getCallingUid())
    }

    // Keep the old binder transaction IDs fail-closed for clients from an earlier build.
    override fun closeCurrentGame(): Boolean = false

    override fun reopenSameGame(): Boolean = false

    // Startup never holds the contact lock and exposes no general-purpose shell transaction.
    private fun checkStartupCaller() {
        val uid = Binder.getCallingUid()
        val pkg = BuildConfig.APPLICATION_ID
        if (!privilegedUid(Process.myUid()) || uid !in 10000..99999 ||
            localQuery(listOf("cmd", "package", "list", "packages", "-U", "--user", "0", pkg), 400)
                ?.lineSequence()?.any { it.trim() == "package:$pkg uid:$uid" } != true ||
            localQuery(listOf("cmd", "activity", "get-current-user"), 400)?.trim() != "0")
            throw SecurityException("Invalid startup caller or user")
    }

    override fun launchGame(pkg: String): Boolean {
        checkStartupCaller()
        val deadline = SystemClock.elapsedRealtime() + 1200
        return StartupShell.launch(pkg) { args ->
            val remaining = deadline - SystemClock.elapsedRealtime()
            if (remaining > 0) localQuery(args, remaining) else null
        }
    }

    override fun startupWindow(): String? {
        checkStartupCaller()
        return StartupShell.window { localQuery(it, 1000) }
    }

    private fun localQuery(args: List<String>, timeoutMs: Long = 2500L): String? = runCatching {
        val binary = when (args.first()) {
            "cmd" -> "/system/bin/cmd"
            "dumpsys" -> "/system/bin/dumpsys"
            else -> return null
        }
        val proc = ProcessBuilder(listOf(binary) + args.drop(1)).redirectErrorStream(true).start()
        val output = FutureTask {
            proc.inputStream.bufferedReader().use { reader ->
                val text = StringBuilder()
                for (line in reader.lineSequence()) {
                    if (text.length + line.length > 2_000_000) error("Oversized platform response")
                    text.appendLine(line)
                }
                text.toString()
            }
        }
        try {
            Thread(output, "ma9-client-state").apply { isDaemon = true }.start()
            if (!proc.waitFor(timeoutMs, TimeUnit.MILLISECONDS) || proc.exitValue() != 0) null
            else output.get(if (timeoutMs == 2500L) 500L else 100L, TimeUnit.MILLISECONDS)
        } finally {
            if (proc.isAlive) proc.destroyForcibly()
            output.cancel(true)
        }
    }.getOrNull()

    // A timed gesture can outlive releaseAll(). Only its original pointer may move or finish.
    private inline fun gesture(
        x: Int, y: Int, contact: Int, body: (PointerState) -> Boolean,
    ): Boolean {
        val held = synchronized(lock) {
            if (contact in activePointers || !touchDown(x, y, contact)) return false
            activePointers.getValue(contact)
        }
        val released: Boolean
        val completed = try {
            body(held)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            false
        } finally {
            released = synchronized(lock) { activePointers[contact] === held && touchUp(contact) }
        }
        return completed && released
    }

    override fun tap(x: Int, y: Int, contact: Int): Boolean = gesture(x, y, contact) {
        Thread.sleep(32L)
        true
    }

    override fun swipe(
        x1: Int,
        y1: Int,
        x2: Int,
        y2: Int,
        durationMs: Int,
        contact: Int,
    ): Boolean = gesture(x1, y1, contact) { held ->
        fun move(x: Int, y: Int): Boolean = synchronized(lock) {
            activePointers[contact] === held && touchMove(x, y, contact)
        }
        val clampedMs = durationMs.coerceIn(30, 3000)
        val steps = (clampedMs / 12).coerceIn(4, 48)
        val stepMs = max(8L, clampedMs.toLong() / steps.toLong())
        for (i in 1..steps) {
            Thread.sleep(stepMs)
            val t = i.toFloat() / steps.toFloat()
            val cx = (x1 + (x2 - x1) * t).toInt()
            val cy = (y1 + (y2 - y1) * t).toInt()
            if (!move(cx, cy)) return@gesture false
        }
        // For UI scroll drags (durationMs >= 260), pause ~100ms at the destination with two stationary
        // MOVE ticks so Unity ScrollRect zeroes release velocity (no inertial fling overshoot).
        if (clampedMs >= 260) {
            Thread.sleep(48L)
            if (!move(x2, y2)) return@gesture false
            Thread.sleep(52L)
            if (!move(x2, y2)) return@gesture false
        }
        true
    }

    override fun touchDown(x: Int, y: Int, contact: Int): Boolean {
        synchronized(lock) {
            val now = SystemClock.uptimeMillis()
            val existing = activePointers[contact]
            if (existing != null) {
                existing.x = x.toFloat()
                existing.y = y.toFloat()
                return dispatchLocked(MotionEvent.ACTION_MOVE, now)
            }
            val wasEmpty = activePointers.isEmpty()
            if (wasEmpty) {
                downTimeMs = now
            }
            val ptrId = contact.coerceIn(0, 9)
            activePointers[contact] = PointerState(ptrId, x.toFloat(), y.toFloat())
            val action = if (wasEmpty) {
                MotionEvent.ACTION_DOWN
            } else {
                val newIdx = activePointers.size - 1
                MotionEvent.ACTION_POINTER_DOWN or (newIdx shl MotionEvent.ACTION_POINTER_INDEX_SHIFT)
            }
            val sent = dispatchLocked(action, now)
            if (!sent) touchUp(contact)
            return sent
        }
    }

    override fun touchMove(x: Int, y: Int, contact: Int): Boolean {
        synchronized(lock) {
            val existing = activePointers[contact] ?: return false
            existing.x = x.toFloat()
            existing.y = y.toFloat()
            return dispatchLocked(MotionEvent.ACTION_MOVE, SystemClock.uptimeMillis())
        }
    }

    override fun touchUp(contact: Int): Boolean {
        synchronized(lock) {
            val idx = activePointers.keys.indexOf(contact)
            if (idx < 0) return true
            val now = SystemClock.uptimeMillis()
            val isLast = activePointers.size == 1
            val action = if (isLast) {
                MotionEvent.ACTION_UP
            } else {
                MotionEvent.ACTION_POINTER_UP or (idx shl MotionEvent.ACTION_POINTER_INDEX_SHIFT)
            }
            val ok = dispatchLocked(action, now)
            activePointers.remove(contact)
            if (activePointers.isEmpty()) {
                downTimeMs = 0L
            }
            return ok
        }
    }

    override fun releaseAll() {
        synchronized(lock) {
            val keys = activePointers.keys.toList().asReversed()
            for (k in keys) {
                touchUp(k)
            }
            activePointers.clear()
            downTimeMs = 0L
        }
    }

    override fun destroy() {
        runCatching { releaseAll() }
        exitProcess(0)
    }

    private fun dispatchLocked(action: Int, eventTime: Long): Boolean {
        val mgr = injectorInstance ?: return false
        val method = injectMethod ?: return false
        val count = activePointers.size
        if (count <= 0) return false

        val props = Array(count) { MotionEvent.PointerProperties() }
        val coords = Array(count) { MotionEvent.PointerCoords() }
        var i = 0
        for (state in activePointers.values) {
            props[i].id = state.pointerId
            props[i].toolType = MotionEvent.TOOL_TYPE_FINGER
            coords[i].x = state.x
            coords[i].y = state.y
            coords[i].pressure = 1.0f
            coords[i].size = 1.0f
            i++
        }

        val dt = if (downTimeMs > 0L) downTimeMs else eventTime
        val event = MotionEvent.obtain(
            dt,
            eventTime,
            action,
            count,
            props,
            coords,
            0,
            0,
            1.0f,
            1.0f,
            0,
            0,
            InputDevice.SOURCE_TOUCHSCREEN,
            0,
        )
        return try {
            runCatching { setDisplayIdMethod?.invoke(event, 0) }
            // INJECT_INPUT_EVENT_MODE_ASYNC = 0
            method.invoke(mgr, event, 0) == true
        } catch (_: Throwable) {
            false
        } finally {
            event.recycle()
        }
    }

    private fun resolveInputManagerInstance(): Any? {
        // Android 14+ (API 34+): android.hardware.input.InputManagerGlobal.getInstance()
        val global = runCatching {
            val cls = Class.forName("android.hardware.input.InputManagerGlobal")
            cls.getMethod("getInstance").invoke(null)
        }.getOrNull()
        if (global != null) return global

        // Android 8-13: android.hardware.input.InputManager.getInstance()
        return runCatching {
            val cls = Class.forName("android.hardware.input.InputManager")
            cls.getMethod("getInstance").invoke(null)
        }.getOrNull()
    }

    private fun resolveInjectMethod(instance: Any?): Method? {
        if (instance == null) return null
        return runCatching {
            instance.javaClass.getMethod(
                "injectInputEvent",
                InputEvent::class.java,
                Int::class.javaPrimitiveType,
            )
        }.getOrNull()
    }
}
