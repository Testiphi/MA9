package com.ma9.host.runtime

import kotlin.math.abs
import kotlin.math.roundToInt

/** One race, one display geometry. Times are MotionEvent uptime, including HUD sample timestamps. */
internal class HumanRouteGestureSampler(
    private val viewport: Viewport,
    private val startedAt: Long,
    private val emit: (LightweightRouteRecorder.RecordedStep) -> Unit,
    private val tape: ((CustomEventTapeManager.Step) -> Unit)? = null,
) {
    data class Canvas(val width: Int, val height: Int, val activeLeft: Int, val activeRight: Int)

    /** Rotate raw coordinates clockwise into landscape BEFORE applying logical safe insets.
     * Android monitor events already use display coordinates, so normally use zero degrees.
     */
    data class Viewport(
        val width: Int,
        val height: Int,
        val left: Int = 0,
        val right: Int = 0,
        val rotation: Int = 0,
        val top: Int = 0,
        val bottom: Int = 0,
        val canvas: Canvas? = null,
        val overlay: () -> IntArray? = { null },
    ) {
        private val w = if (rotation % 180 == 0) width else height
        private val h = if (rotation % 180 == 0) height else width

        init {
            require(rotation in setOf(0, 90, 180, 270) && w > h && h > 0)
            require(left in 0 until w && right in 0 until w - left)
            require(top in 0 until h && bottom in 0 until h - top)
        }

        fun normalize(x: Long, y: Long): Pair<Double, Double>? {
            // Ignore the floating controls, including the tap which requests a manual finish.
            overlay()?.let { (left, top, width, height) ->
                if (x >= left && x < left + width && y >= top && y < top + height) return null
            }
            val (u, v) = when (rotation) {
                90 -> (height - 1 - y) to x
                180 -> (width - 1 - x) to (height - 1 - y)
                270 -> y to (width - 1 - x)
                else -> x to y
            }
            if (u < left || u >= w - right || v < top || v >= h - bottom) return null
            return (u - left).toDouble() / (w - left - right) to (v - top).toDouble() / (h - top - bottom)
        }

        // Invert ViewportLayout's center anchors. Insets filter touches, never scale the game.
        fun tap(x: Double, y: Double): Pair<Int, Int>? {
            val u = x * (w - left - right) + left
            val v = y * (h - top - bottom) + top
            val scale = maxOf(1280.0 / w, 720.0 / h)
            val cx = if (canvas == null) (u - (w + left - right) / 2.0) * scale
                else u * canvas.width / w - (canvas.activeLeft + canvas.activeRight) / 2.0
            val cy = if (canvas == null) (v - (h + top - bottom) / 2.0) * scale
                else v * canvas.height / h - canvas.height / 2.0
            val tx = (640 + cx).roundToInt()
            val ty = (360 + cy).roundToInt()
            return if (tx in 0..1279 && ty in 0..719) tx to ty else null
        }
    }

    private data class Touch(
        val at: Long, val progress: Int, val x: Double, val y: Double,
        var maxDx: Double = 0.0, var maxDy: Double = 0.0,
    )

    private enum class Button(val single: String, val pair: String, val window: Long) {
        DRIFT("nitro_cut", "double_tap_360", 600L),
        NITRO("nitro_yellow", "nitro_pair", 350L),
    }

    private val hud = ArrayDeque<Pair<Long, Int>>()
    private val fingers = mutableMapOf<Int, Touch>()
    private val pending = mutableMapOf<Button, Touch>()
    private var lastTime = startedAt

    fun progress(at: Long, value: Int) {
        val last = hud.lastOrNull()
        if (at < startedAt || value !in 0..100 || last != null && (at < last.first || value < last.second)) return
        if (hud.size == 128) hud.removeFirst()
        hud.addLast(at to value)
    }

    /** Consume only drained samples, never MotionEvent objects. Missing or stale HUD fails closed. */
    fun accept(rows: LongArray, now: Long) {
        if (rows.size % 5 != 0) {
            cancel()
            return
        }
        for (i in rows.indices step 5) {
            val at = rows[i]
            if (at < lastTime || rows[i + 2] !in 0L..31L) {
                cancel()
                continue
            }
            lastTime = at
            val id = rows[i + 2].toInt()
            val action = rows[i + 1].toInt()
            val point = viewport.normalize(rows[i + 3], rows[i + 4])
            if (action == 3) cancel()
            else if (point == null) fingers.remove(id)
            else when (action) {
                0, 5 -> {
                    if (action == 0) fingers.clear()
                    fingers.remove(id)
                    val sample = hud.lastOrNull { it.first <= at } ?: continue
                    if (at - sample.first <= 1500) fingers[id] = Touch(at, sample.second, point.first, point.second)
                }
                1, 2, 6 -> {
                    val down = fingers[id] ?: continue
                    val dx = point.first - down.x
                    val dy = point.second - down.y
                    down.maxDx = maxOf(down.maxDx, abs(dx))
                    down.maxDy = maxOf(down.maxDy, abs(dy))
                    if (action != 2) {
                        fingers.remove(id)
                        val duration = at - down.at
                        if (tape != null) {
                            val kind = when {
                                abs(dx) > .045 || abs(dy) > .075 -> "swipe"
                                duration >= 220 -> "hold"
                                else -> "tap"
                            }
                            tape.invoke(CustomEventTapeManager.Step(down.at - startedAt, kind, down.x, down.y,
                                point.first, point.second, duration))
                        } else classify(down, dx, dy, duration)
                    }
                }
                else -> cancel()
            }
        }
        // A second finger may still be down at the pairing deadline.
        if (fingers.isEmpty()) flush(now)
    }

    private fun classify(down: Touch, dx: Double, dy: Double, duration: Long) {
        if (abs(dx) >= .10 && abs(dx) >= 1.5 * abs(dy) && down.maxDy <= .22) {
            save(down, if (dx < 0) "swipe_left" else "swipe_right", duration)
            return
        }
        if (down.maxDx > .045 || down.maxDy > .075) return
        val button = when {
            down.y >= .55 && down.x <= .33 -> Button.DRIFT
            down.y >= .55 && down.x >= .67 -> Button.NITRO
            else -> {
                if (duration < 220 && down.x in 0.22..0.78 && down.y in 0.08..0.50) {
                    viewport.tap(down.x, down.y)?.let { save(down, "tap", target = it) }
                }
                return
            }
        }
        if (duration >= 220) {
            if (button == Button.DRIFT) save(down, "hold_drift", duration.coerceAtMost(8000))
            return
        }
        val first = pending.remove(button)
        if (first != null) {
            if (down.at - first.at in 1..button.window) {
                save(first, button.pair, down.at - first.at)
                return
            }
            save(first, button.single)
        }
        pending[button] = down
    }

    private fun save(down: Touch, action: String, duration: Long = 0, target: Pair<Int, Int>? = null) {
        emit(LightweightRouteRecorder.RecordedStep(
            down.progress, down.at - startedAt, action, duration, target, "human_sampled",
        ))
    }

    private fun flush(now: Long) {
        for ((button, down) in pending.toMap()) {
            if (now - down.at > button.window) {
                pending.remove(button)
                save(down, button.single)
            }
        }
    }

    private fun cancel() {
        fingers.clear()
        pending.clear()
    }

    fun finish() {
        flush(Long.MAX_VALUE)
        cancel()
    }
}
