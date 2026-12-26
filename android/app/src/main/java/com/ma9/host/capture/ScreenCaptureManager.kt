package com.ma9.host.capture

import android.content.Context
import android.content.Intent
import android.graphics.PixelFormat
import android.graphics.Point
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.util.DisplayMetrics
import android.view.Display
import android.view.DisplayCutout
import android.view.Surface
import android.view.WindowManager
import com.ma9.host.overlay.OverlayDiagnosticSummary
import kotlin.math.max
import kotlin.math.roundToInt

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
    private val onProjectionRevoked: (() -> Unit)? = null,
) {

    data class RgbaFrame(
        val width: Int,
        val height: Int,
        val rowStride: Int,
        val rgbaBytes: ByteArray,
        val timestampNs: Long,
    )

    private val displayManager = context.getSystemService(Context.DISPLAY_SERVICE) as DisplayManager
    private val windowManager = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager
    private val projectionManager =
        context.getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager

    @Volatile private var defaultDisplayWindowManager: WindowManager? = null
    @Volatile private var projection: MediaProjection? = null
    private var virtualDisplay: VirtualDisplay? = null
    @Volatile private var imageReader: ImageReader? = null
    private var handlerThread: HandlerThread? = null
    private var handler: Handler? = null

    private val frames = FrameGate<RgbaFrame>()
    @Volatile private var orientation = -1
    @Volatile private var lastCapturedFrame: RgbaFrame? = null

    fun isCaptureCurrent(): Boolean {
        if (!isActive()) return false
        val current = readResolvedGeometry()
        return !DisplayGeometryResolver.needsReconfigure(
            currentDisplayWidth = displayWidth,
            currentDisplayHeight = displayHeight,
            currentRotation = orientation,
            next = current,
        )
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
        val (cw, ch) = computeIsotropicCaptureSize(geometry.displayWidth, geometry.displayHeight)
        applyGeometry(geometry, cw, ch)

        val thread = HandlerThread("ma9-capture").apply { start() }
        handlerThread = thread
        val bgHandler = Handler(thread.looper)
        handler = bgHandler

        val mediaProjection = projectionManager.getMediaProjection(resultCode, data)
        mediaProjection.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                synchronized(this@ScreenCaptureManager) {
                    if (projection !== mediaProjection) return
                    stop()
                }
                runCatching { onProjectionRevoked?.invoke() }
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
            null,
            bgHandler,
        )
    }

    private fun createOnDemandReader(cw: Int, ch: Int, bgHandler: Handler): ImageReader {
        val reader = ImageReader.newInstance(cw, ch, PixelFormat.RGBA_8888, 2)
        var previousTimestamp = Long.MIN_VALUE
        reader.setOnImageAvailableListener({ r ->
            // Always drain, including updates arriving while the worker is running OCR.
            val request = frames.waiting(r)
            val img = runCatching { r.acquireLatestImage() }.getOrNull() ?: return@setOnImageAvailableListener
            try {
                if (request == null || r !== imageReader) return@setOnImageAvailableListener
                if (img.width != cw || img.height != ch) return@setOnImageAvailableListener
                val stamp = img.timestamp
                if (stamp > 0L && stamp <= previousTimestamp) return@setOnImageAvailableListener
                val plane = img.planes[0]
                if (plane.pixelStride != 4) return@setOnImageAvailableListener
                val buffer = plane.buffer
                val bytes = ByteArray(buffer.remaining())
                buffer.get(bytes)
                val frame = RgbaFrame(cw, ch, plane.rowStride, bytes, stamp)
                if (frames.complete(request, frame) && stamp > 0L) previousTimestamp = stamp
            } finally {
                img.close()
            }
        }, bgHandler)
        return reader
    }

    fun cancelPendingCapture() = frames.cancel()

    /** A timeout or orientation change must not turn a cached observation into a second proof. */
    fun captureFrame(timeoutMs: Long = FRAME_TIMEOUT_MS, stopping: () -> Boolean = { false }): RgbaFrame {
        val geometry = readResolvedGeometry()
        if (DisplayGeometryResolver.needsReconfigure(displayWidth, displayHeight, orientation, geometry)) {
            reconfigureVirtualDisplay(geometry)
        } else {
            safeInsetLeft720p = geometry.safeInsetLeft720p
            safeInsetRight720p = geometry.safeInsetRight720p
        }
        val reader = imageReader ?: error("录屏未就绪")
        val request = frames.request(reader)
        val frame = frames.await(request, timeoutMs, stopping)
            ?: error(if (stopping()) "录屏等待已停止" else "等待录屏新帧超时，未使用旧画面")
        check(reader === imageReader && frame.width == captureWidth && frame.height == captureHeight) {
            "录屏尺寸已变化，请重新确认画面"
        }
        lastCapturedFrame = frame
        return frame
    }

    /** Read-only 3-region RGB/luminance summary of the latest captured frame (never used for OCR/input). */
    internal fun sampleLatestFrameDiagnostics(): OverlayDiagnosticSummary.FrameSampleSummary? {
        val snap = lastCapturedFrame ?: return null
        return OverlayDiagnosticSummary.sampleRgbaFrame(
            rgbaBytes = snap.rgbaBytes,
            width = snap.width,
            height = snap.height,
            rowStride = snap.rowStride,
        )
    }

    @Synchronized
    private fun reconfigureVirtualDisplay(geometry: DisplayGeometryResolver.ResolvedDisplayGeometry) {
        val mp = projection ?: return
        val bg = handler ?: return
        frames.cancel()
        val oldReader = imageReader

        val (newCapW, newCapH) = computeIsotropicCaptureSize(geometry.displayWidth, geometry.displayHeight)
        applyGeometry(geometry, newCapW, newCapH)

        val scaledDpi = max(
            120,
            (geometry.displayDpi * (newCapW.toDouble() / max(1, geometry.displayWidth).toDouble())).roundToInt(),
        )
        val reader = createOnDemandReader(newCapW, newCapH, bg)
        imageReader = reader

        val existing = virtualDisplay
        if (existing != null) {
            // Reuse VirtualDisplay on rotation (required by Android 14+ single-use MediaProjection)
            existing.surface = reader.surface
            existing.resize(newCapW, newCapH, scaledDpi)
        } else {
            virtualDisplay = mp.createVirtualDisplay(
                "MA9Capture",
                newCapW,
                newCapH,
                scaledDpi,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
                reader.surface,
                null,
                bg,
            )
        }
        runCatching { oldReader?.close() }
    }

    private fun applyGeometry(
        geometry: DisplayGeometryResolver.ResolvedDisplayGeometry,
        capW: Int,
        capH: Int,
    ) {
        displayWidth = geometry.displayWidth
        displayHeight = geometry.displayHeight
        displayDpi = geometry.displayDpi
        captureWidth = capW
        captureHeight = capH
        orientation = geometry.rotation
        safeInsetLeft720p = geometry.safeInsetLeft720p
        safeInsetRight720p = geometry.safeInsetRight720p
    }

    private fun computeIsotropicCaptureSize(dispW: Int, dispH: Int) =
        CaptureGeometry.surfaceSize(dispW, dispH)

    private fun resolvePrimaryDisplay(): Display? =
        displayManager.getDisplay(Display.DEFAULT_DISPLAY)
            ?: @Suppress("DEPRECATION") runCatching { windowManager.defaultDisplay }.getOrNull()

    private fun resolveWindowManagerForDisplay(display: Display?): WindowManager {
        defaultDisplayWindowManager?.let { return it }
        val resolved = if (display != null) {
            when {
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.S -> runCatching {
                    context.createWindowContext(
                        display,
                        WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                        null,
                    ).getSystemService(WindowManager::class.java)
                }.getOrNull()
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.R -> runCatching {
                    context.createDisplayContext(display)
                        .createWindowContext(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY, null)
                        .getSystemService(WindowManager::class.java)
                }.getOrNull()
                else -> null
            }
        } else {
            null
        } ?: windowManager
        defaultDisplayWindowManager = resolved
        return resolved
    }

    private fun readDefaultDisplaySnapshot(): DisplayGeometryResolver.RawDisplaySnapshot {
        val display = resolvePrimaryDisplay()
        val liveRotation = display?.rotation ?: Surface.ROTATION_0
        val mode = display?.mode
        val modeW = mode?.physicalWidth ?: 0
        val modeH = mode?.physicalHeight ?: 0

        val realSize = Point()
        val realMetrics = DisplayMetrics()
        if (display != null) {
            @Suppress("DEPRECATION")
            runCatching { display.getRealSize(realSize) }
            @Suppress("DEPRECATION")
            runCatching { display.getRealMetrics(realMetrics) }
        }
        val dpi = if (realMetrics.densityDpi > 0) {
            realMetrics.densityDpi
        } else {
            context.resources.displayMetrics.densityDpi
        }

        var maxBoundsW = 0
        var maxBoundsH = 0
        var metricsCutout: DisplayCutout? = null
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            runCatching {
                val maxMetrics = resolveWindowManagerForDisplay(display).maximumWindowMetrics
                maxBoundsW = maxMetrics.bounds.width()
                maxBoundsH = maxMetrics.bounds.height()
                metricsCutout = maxMetrics.windowInsets.displayCutout
            }
        }

        val liveCutout: DisplayCutout? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            runCatching { display?.cutout }.getOrNull() ?: metricsCutout
        } else {
            metricsCutout
        }
        val rawCutout = liveCutout?.let {
            DisplayGeometryResolver.RawCutoutInsets(
                left = it.safeInsetLeft,
                top = it.safeInsetTop,
                right = it.safeInsetRight,
                bottom = it.safeInsetBottom,
            )
        }

        return DisplayGeometryResolver.RawDisplaySnapshot(
            rotation = liveRotation,
            modeWidth = modeW,
            modeHeight = modeH,
            realWidth = realSize.x,
            realHeight = realSize.y,
            maxBoundsWidth = maxBoundsW,
            maxBoundsHeight = maxBoundsH,
            densityDpi = dpi,
            cutout = rawCutout,
        )
    }

    private fun readResolvedGeometry(): DisplayGeometryResolver.ResolvedDisplayGeometry =
        DisplayGeometryResolver.resolve(readDefaultDisplaySnapshot())

    @Synchronized
    fun stop() {
        val oldProjection = projection
        val oldReader = imageReader
        imageReader = null
        projection = null
        defaultDisplayWindowManager = null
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
