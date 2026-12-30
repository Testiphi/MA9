package com.ma9.host.capture

import android.content.Context
import android.content.Intent
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Handler
import android.os.HandlerThread
import com.ma9.host.overlay.OverlayDiagnosticSummary
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.QueueRunPolicy
import kotlin.math.max
import kotlin.math.roundToInt

// Preserve ordinary pipeline latency so pre-composition frames still fail the floor check.
internal fun frameTimeNs(stamp: Long, received: Long): Long =
    if (stamp <= 0L || stamp > received || received - stamp > 1_000_000_000L) received else stamp

/**
 * High-efficiency on-demand MediaProjection capture:
 *   1. GPU-downscales VirtualDisplay directly to an isotropic 720p-class canvas
 *      (e.g. 3040x1904 16:10 tablet -> 1280x802, cutting frame bytes by 5.6x with zero distortion).
 *   2. Zero background VSync ByteArray copy storm: idle frames are released without copying;
 *      only frames explicitly requested by [captureFrame] are copied into managed memory.
 *   3. Reads live primary physical display geometry and rotation directly from
 *      `DisplayManager.getDisplay(Display.DEFAULT_DISPLAY)` reconciled via [DisplayGeometryResolver],
 *      preventing stale non-UI `Service` `WindowMetrics` lag on Android 12-15 OEM ROMs and cloud phones.
 *   4. Maps canvas touch coordinates back to full physical display coordinates via
 *      [scaleXToDisplay] / [scaleYToDisplay], and reports DisplayCutout safe insets.
 */
class ScreenCaptureManager(
    private val context: Context,
    private val onPokeDisplay: (() -> Unit)? = null,
    private val onGeometryChanged: () -> Unit = {},
    private val onProjectionRevoked: (() -> Unit)? = null,
) {

    // Only call while a request is registered. Idle reader callbacks can drain every
    // collapse frame before the worker even starts waiting on a static page.
    internal class DisplayPoke(private val poke: () -> Unit) {
        private var lastPokeNs: Long? = null

        fun request(lastFrameNs: Long, force: Boolean = false, nowNs: Long = System.nanoTime()) {
            if (!EmergencyStopBus.acceptsFrame(nowNs, nowNs)) return
            if (!force && EmergencyStopBus.acceptsFrame(lastFrameNs, nowNs)) return
            if (lastPokeNs?.let { nowNs - it < 150_000_000L } == true) return
            lastPokeNs = nowNs
            runCatching { poke() }
        }
    }

    private val displayPoke = onPokeDisplay?.let { DisplayPoke(it) }

    data class RgbaFrame(
        val width: Int,
        val height: Int,
        val rowStride: Int,
        val rgbaBytes: ByteArray,
        val timestampNs: Long,
    )

    private val primaryDisplayReader = PrimaryDisplayReader(context)
    private val projectionManager =
        context.getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager

    @Volatile private var projection: MediaProjection? = null
    private var virtualDisplay: VirtualDisplay? = null
    @Volatile private var imageReader: ImageReader? = null
    private var handlerThread: HandlerThread? = null
    private var handler: Handler? = null

    private val frames = FrameGate<RgbaFrame>()
    internal class FreshFrameTimeout(message: String) : IllegalStateException(message)
    internal class TimeoutStreak {
        private var epoch = -1L
        private var count = 0
        fun record(at: Long, timedOut: Boolean): Boolean {
            if (epoch != at) count = 0
            epoch = at
            count = if (at >= 0 && timedOut) count + 1 else 0
            return count >= 3
        }
    }
    private val misses = TimeoutStreak()

    internal class CaptureGuard(private var size: Pair<Int, Int>? = null) {
        private var visible = true
        private var epoch = -1L
        private var firstMs = 0L
        private var count = 0

        fun resetFrames() { count = 0 }

        fun resize(width: Int, height: Int): Boolean {
            val next = width to height
            if (width <= 0 || height <= 0 || size == next) return false
            size = next
            return true
        }

        fun visibility(value: Boolean) {
            visible = value
            if (!value) {
                resetFrames()
                EmergencyStopBus.pause(QueueRunPolicy.HIDDEN)
            }
        }

        fun requireVisible() {
            if (!visible) {
                EmergencyStopBus.pause(QueueRunPolicy.HIDDEN)
                error(QueueRunPolicy.HIDDEN)
            }
        }

        fun observe(frame: RgbaFrame, at: Long, nowMs: Long, alphaFirst: Boolean) {
            if (epoch != at) count = 0
            epoch = at
            if (!EmergencyStopBus.inputStillCurrent(at) || !frame.black(alphaFirst)) {
                count = 0
                return
            }
            if (count++ == 0) firstMs = nowMs
            if (count >= 5 && nowMs - firstMs >= 1800L &&
                EmergencyStopBus.pauseIfCurrent(QueueRunPolicy.BLACK, at)) error(QueueRunPolicy.BLACK)
        }

        // The reader validates plane bounds. Ignore alpha and row padding, exit on the first lit pixel.
        private fun RgbaFrame.black(alphaFirst: Boolean): Boolean {
            for (y in 0 until height) {
                var i = y * rowStride + if (alphaFirst) 1 else 0
                val end = i + width * 4
                while (i < end) {
                    if ((rgbaBytes[i].toInt() or rgbaBytes[i + 1].toInt() or rgbaBytes[i + 2].toInt()) !in 0..7)
                        return false
                    i += 4
                }
            }
            return true
        }
    }
    private var guard = CaptureGuard()

    private fun revoke() {
        stop()
        runCatching { onProjectionRevoked?.invoke() }
    }
    @Volatile internal var frameGeometry: DisplayGeometryResolver.ResolvedDisplayGeometry? = null
        private set
    @Volatile private var lastCapturedFrame: RgbaFrame? = null
    @Volatile private var landscapeFrameNs = 0L

    // The reader drains frames before the engine requests pixels. Retain only orientation
    // evidence from this reader and the current overlay composition.
    internal fun hasFreshLandscapeFrame(): Boolean {
        val stamp = landscapeFrameNs
        val now = System.nanoTime()
        return stamp > 0 && now - stamp in 0L..1_000_000_000L && EmergencyStopBus.acceptsFrame(stamp, now)
    }

    @Volatile private var lastUpdateMs = 0L
    private val channelTracker = CaptureGeometry.ChannelEvidenceTracker()

    fun isCaptureCurrent(): Boolean {
        if (!isActive()) return false
        return frameGeometry == readResolvedGeometry()
    }

    @Volatile
    var displayWidth: Int = 0
        private set

    @Volatile
    var displayHeight: Int = 0
        private set

    @Volatile
    var displayDpi: Int = 0
        private set

    @Volatile
    var captureWidth: Int = 0
        private set

    @Volatile
    var captureHeight: Int = 0
        private set

    @Volatile
    var safeInsetLeft720p: Int = 0
        private set

    @Volatile
    var safeInsetRight720p: Int = 0
        private set

    fun isActive(): Boolean = projection != null && imageReader != null

    // Startup polls before the first frame. Use the same lifecycle lock as captureFrame and stop.
    @Synchronized
    fun refreshGeometryAndCheckLandscape(): Boolean =
        readResolvedGeometry().refreshLandscape(isActive(), frameGeometry) { reconfigureVirtualDisplay() }

    fun scaleXToDisplay(canvasX: Int): Int =
        CaptureGeometry.toDisplay(canvasX, captureWidth, displayWidth)

    fun scaleYToDisplay(canvasY: Int): Int =
        CaptureGeometry.toDisplay(canvasY, captureHeight, displayHeight)

    /**
     * Map a physical display rect `[x, y, w, h]` to capture-canvas `[x0, y0, x1, y1]` with margin.
     */
    fun scaleRectToCapture(
        displayRect: IntArray?, marginPx: Int = 3, cw: Int = captureWidth, ch: Int = captureHeight,
    ): IntArray? {
        if (displayRect == null || displayRect.size < 4) return null
        val dw = displayWidth
        val dh = displayHeight
        if (dw <= 0 || dh <= 0 || cw <= 0 || ch <= 0) return null
        val sx = cw.toDouble() / dw.toDouble()
        val sy = ch.toDouble() / dh.toDouble()
        val x0 = (displayRect[0] * sx).roundToInt() - marginPx
        val y0 = (displayRect[1] * sy).roundToInt() - marginPx
        val x1 = ((displayRect[0] + displayRect[2]) * sx).roundToInt() + marginPx
        val y1 = ((displayRect[1] + displayRect[3]) * sy).roundToInt() + marginPx
        return intArrayOf(
            x0.coerceIn(0, cw),
            y0.coerceIn(0, ch),
            x1.coerceIn(0, cw),
            y1.coerceIn(0, ch),
        )
    }

    @Synchronized
    fun start(resultCode: Int, data: Intent) {
        stop()
        val geometry = readResolvedGeometry()
        guard = CaptureGuard(geometry.displayWidth to geometry.displayHeight)
        val (cw, ch) = computeIsotropicCaptureSize(geometry.displayWidth, geometry.displayHeight)
        applyGeometry(geometry, cw, ch)

        val thread = HandlerThread("ma9-capture").apply { start() }
        handlerThread = thread
        val bgHandler = Handler(thread.looper)
        handler = bgHandler

        val mediaProjection = projectionManager.getMediaProjection(resultCode, data)
        fun current(action: () -> Unit) = synchronized(this@ScreenCaptureManager) {
            if (projection === mediaProjection) action()
        }
        mediaProjection.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() = current { revoke() }
            override fun onCapturedContentVisibilityChanged(isVisible: Boolean) = current {
                guard.visibility(isVisible)
            }
            override fun onCapturedContentResize(width: Int, height: Int) = current {
                if (guard.resize(width, height)) reconfigureVirtualDisplay(force = true)
            }
        }, bgHandler)
        projection = mediaProjection

        val reader = createOnDemandReader(cw, ch, bgHandler)
        imageReader = reader
        val scaledDpi = max(
            120,
            (geometry.displayDpi * (cw.toDouble() / max(1, geometry.displayWidth).toDouble())).roundToInt(),
        )

        virtualDisplay = mediaProjection.createVirtualDisplay(
            "MA9Capture",
            cw,
            ch,
            scaledDpi,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
            reader.surface,
            object : VirtualDisplay.Callback() {
                override fun onStopped() = current { revoke() }
            },
            bgHandler,
        )
    }

    private fun createOnDemandReader(cw: Int, ch: Int, bgHandler: Handler): ImageReader {
        val reader = ImageReader.newInstance(cw, ch, PixelFormat.RGBA_8888, 2)
        var previousTimestamp = Long.MIN_VALUE
        reader.setOnImageAvailableListener({ r ->
            // Never close an ImageReader while an acquired plane is still being copied.
            synchronized(this@ScreenCaptureManager) {
                if (r !== imageReader) return@setOnImageAvailableListener
                // Always drain, including updates arriving while the worker is running OCR.
                val request = frames.waiting(r)
                val img = runCatching { r.acquireLatestImage() }.getOrNull() ?: return@setOnImageAvailableListener
                try {
                    lastUpdateMs = android.os.SystemClock.elapsedRealtime()
                    landscapeFrameNs = if (img.width > img.height && img.height > 0)
                        frameTimeNs(img.timestamp, System.nanoTime()) else 0L
                    if (request == null) return@setOnImageAvailableListener
                    if (img.width != cw || img.height != ch) {
                        request.dropped = "capture_size"
                        return@setOnImageAvailableListener
                    }
                    if (img.format != PixelFormat.RGBA_8888 || img.planes.size != 1) {
                        request.dropped = "capture_format"
                        return@setOnImageAvailableListener
                    }
                    val stamp = frameTimeNs(img.timestamp, System.nanoTime())
                    if (!EmergencyStopBus.acceptsFrame(stamp) || (stamp > 0L && stamp <= previousTimestamp)) {
                        request.dropped = "capture_stale"
                        return@setOnImageAvailableListener
                    }
                    val plane = img.planes[0]
                    val buffer = plane.buffer
                    CaptureGeometry.planeError(cw, ch, plane.pixelStride, plane.rowStride, buffer.remaining())?.let {
                        request.dropped = it
                        return@setOnImageAvailableListener
                    }
                    val bytes = ByteArray(buffer.remaining())
                    buffer.get(bytes)
                    val frame = RgbaFrame(cw, ch, plane.rowStride, bytes, stamp)
                    if (frames.complete(request, frame) && stamp > 0L) previousTimestamp = stamp
                } finally {
                    img.close()
                }
            }
        }, bgHandler)
        return reader
    }

    fun cancelPendingCapture() = frames.cancel()

    /** A timeout or orientation change must not turn a cached observation into a second proof. */
    fun captureFrame(timeoutMs: Long = FRAME_TIMEOUT_MS, stopping: () -> Boolean = { false }): RgbaFrame {
        // Register under the lifecycle lock, but never hold it during a latch wait.
        val geometry: DisplayGeometryResolver.ResolvedDisplayGeometry
        val reader: ImageReader
        val first: FrameGate.Request<RgbaFrame>
        val epoch = EmergencyStopBus.captureEpoch()
        synchronized(this) {
            guard.requireVisible()
            if (frameGeometry != readResolvedGeometry()) reconfigureVirtualDisplay()
            geometry = frameGeometry ?: error("录屏未就绪")
            reader = imageReader ?: error("录屏未就绪")
            check(!stopping()) { "录屏等待已停止" }
            first = frames.request(reader)
        }
        val firstTimeout = if (onPokeDisplay != null && timeoutMs > 1000L) 1000L else timeoutMs
        val lastStamp = lastCapturedFrame?.timestampNs ?: 0L
        fun await(request: FrameGate.Request<RgbaFrame>, budget: Long, force: Boolean): RgbaFrame? {
            if (!stopping()) displayPoke?.request(lastStamp, force)
            return frames.await(request, budget, onWait = {
                displayPoke?.request(lastStamp, force = request.dropped == "capture_stale")
            }, stopping = stopping).also {
                if (it == null && request.ready.count == 0L) synchronized(this) {
                    // A cancelled latch is not a deadline. Let any concurrent revocation finish first.
                    error("录屏等待已停止")
                }
            }
        }
        val firstFrame = await(first, firstTimeout, android.os.SystemClock.elapsedRealtime() - lastUpdateMs > 350L)
        val frame = firstFrame ?: if (onPokeDisplay != null && timeoutMs > firstTimeout && !stopping()) {
            val retryReq = synchronized(this) {
                check(reader === imageReader && !stopping()) { "录屏等待已停止" }
                frames.request(reader)
            }
            await(retryReq, timeoutMs - firstTimeout, force = true).also {
                if (retryReq.dropped != null) first.dropped = retryReq.dropped
            }
        } else {
            null
        } ?: synchronized(this) {
            check(reader === imageReader && !stopping()) { "录屏等待已停止" }
            val message = "等待录屏新帧超时，未使用旧画面" + first.dropped?.let { " ($it)" }.orEmpty()
            if (!EmergencyStopBus.inputStillCurrent(epoch)) error(message)
            if (misses.record(epoch, true)) {
                revoke()
                error(message)
            }
            throw FreshFrameTimeout(message)
        }
        synchronized(this) {
            if (reader === imageReader) misses.record(epoch, false)
            val live = readResolvedGeometry()
            if (reader === imageReader && geometry != live) {
                reconfigureVirtualDisplay()
            }
            check(reader === imageReader && frame.width == captureWidth && frame.height == captureHeight &&
                geometry == frameGeometry && !stopping() && EmergencyStopBus.acceptsFrame(frame.timestampNs)) {
                "录屏尺寸已变化，请重新确认画面"
            }
            lastCapturedFrame = frame
            channelTracker.observe(frame.rgbaBytes, frame.width, frame.height, frame.rowStride)
            guard.observe(frame, epoch, android.os.SystemClock.elapsedRealtime(), channelTracker.alphaFirstConfirmed)
        }
        return frame
    }

    /** Read-only 3-region RGB/luminance summary of the latest captured frame (never used for OCR/input). */
    @Synchronized
    internal fun sampleLatestFrameDiagnostics(): OverlayDiagnosticSummary.FrameSampleSummary? {
        val snap = lastCapturedFrame ?: return null
        val note = when {
            channelTracker.alphaFirstConfirmed -> "alpha_first_confirmed"
            else -> channelTracker.lastInspection?.note.orEmpty()
        }
        return OverlayDiagnosticSummary.sampleRgbaFrame(
            rgbaBytes = snap.rgbaBytes,
            width = snap.width,
            height = snap.height,
            rowStride = snap.rowStride,
            channelNote = note,
        )
    }

    /** Immutable snapshot of the latest captured RGBA frame for local diagnostic bundle export. */
    fun latestCapturedFrameSnapshot(): RgbaFrame? = lastCapturedFrame

    /** Live physical display geometry directly from Display.DEFAULT_DISPLAY (never stale Service metrics). */
    internal fun readLiveDisplayGeometry(): DisplayGeometryResolver.ResolvedDisplayGeometry =
        primaryDisplayReader.readResolvedGeometryOrFallback()

    @Synchronized
    private fun reconfigureVirtualDisplay(force: Boolean = false) {
        val existing = virtualDisplay ?: return
        val bg = handler ?: return
        // Callback dimensions may describe one app. Physical input always uses the fresh primary display.
        primaryDisplayReader.resetCachedWindowManager()
        val geometry = try {
            readResolvedGeometry()
        } catch (_: RuntimeException) {
            return revoke()
        }
        if (!force && frameGeometry == geometry) return
        frames.cancel()
        val oldReader = imageReader
        misses.record(-1, false)

        val (newCapW, newCapH) = computeIsotropicCaptureSize(geometry.displayWidth, geometry.displayHeight)
        applyGeometry(geometry, newCapW, newCapH)

        val scaledDpi = max(
            120,
            (geometry.displayDpi * (newCapW.toDouble() / max(1, geometry.displayWidth).toDouble())).roundToInt(),
        )
        try {
            val reader = createOnDemandReader(newCapW, newCapH, bg)
            imageReader = reader
            existing.surface = reader.surface
            existing.resize(newCapW, newCapH, scaledDpi)
            onGeometryChanged()
        } catch (_: RuntimeException) {
            revoke()
        } finally {
            runCatching { oldReader?.close() }
        }
    }

    private fun applyGeometry(
        geometry: DisplayGeometryResolver.ResolvedDisplayGeometry,
        capW: Int,
        capH: Int,
    ) {
        landscapeFrameNs = 0L
        lastCapturedFrame = null
        lastUpdateMs = 0L
        guard.resetFrames()
        channelTracker.reset()
        displayWidth = geometry.displayWidth
        displayHeight = geometry.displayHeight
        displayDpi = geometry.displayDpi
        captureWidth = capW
        captureHeight = capH
        safeInsetLeft720p = geometry.safeInsetLeft720p
        safeInsetRight720p = geometry.safeInsetRight720p
        frameGeometry = geometry
    }

    private fun computeIsotropicCaptureSize(dispW: Int, dispH: Int) =
        CaptureGeometry.surfaceSize(dispW, dispH)

    private fun readResolvedGeometry(): DisplayGeometryResolver.ResolvedDisplayGeometry =
        primaryDisplayReader.readResolvedGeometry()

    @Synchronized
    fun stop() {
        misses.record(-1, false)
        val oldProjection = projection
        val oldReader = imageReader
        imageReader = null
        projection = null
        frameGeometry = null
        primaryDisplayReader.resetCachedWindowManager()
        landscapeFrameNs = 0L
        lastCapturedFrame = null
        frames.cancel()
        runCatching { virtualDisplay?.release() }
        virtualDisplay = null
        runCatching { oldReader?.close() }
        runCatching { oldProjection?.stop() }
        runCatching { handlerThread?.quitSafely() }
        handlerThread = null
        handler = null
    }
}
