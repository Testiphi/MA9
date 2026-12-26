package com.ma9.host.capture

import android.content.Context
import android.content.Intent
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.util.DisplayMetrics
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
 *   3. Maps canvas touch coordinates back to full physical display coordinates via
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

    private val windowManager = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager
    private val projectionManager =
        context.getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager

    @Volatile private var projection: MediaProjection? = null
    private var virtualDisplay: VirtualDisplay? = null
    @Volatile private var imageReader: ImageReader? = null
    private var handlerThread: HandlerThread? = null
    private var handler: Handler? = null

    private val frames = FrameGate<RgbaFrame>()
    @Volatile private var orientation = -1
    @Volatile private var lastCapturedFrame: RgbaFrame? = null

    @Suppress("DEPRECATION")
    private fun rotation() = windowManager.defaultDisplay.rotation

    fun isCaptureCurrent(): Boolean {
        if (!isActive()) return false
        if (rotation() != orientation) return false
        val (w, h) = readDisplayGeometry()
        return w == displayWidth && h == displayHeight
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
        val (dw, dh, dpi) = readDisplayGeometry()
        val (cw, ch) = computeIsotropicCaptureSize(dw, dh)
        displayWidth = dw
        displayHeight = dh
        displayDpi = dpi
        captureWidth = cw
        captureHeight = ch
        orientation = rotation()
        updateSafeInsets(dw, dh)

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
        val scaledDpi = max(120, (dpi * (cw.toDouble() / max(1, dw).toDouble())).roundToInt())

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
        val (curW, curH) = readDisplayGeometry()
        if (curW != displayWidth || curH != displayHeight || rotation() != orientation) {
            reconfigureVirtualDisplay(curW, curH)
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
    private fun reconfigureVirtualDisplay(newDispW: Int, newDispH: Int) {
        val mp = projection ?: return
        val bg = handler ?: return
        frames.cancel()
        val oldReader = imageReader

        val (newCapW, newCapH) = computeIsotropicCaptureSize(newDispW, newDispH)
        displayWidth = newDispW
        displayHeight = newDispH
        captureWidth = newCapW
        captureHeight = newCapH
        orientation = rotation()
        updateSafeInsets(newDispW, newDispH)

        val (_, _, dpi) = readDisplayGeometry()
        displayDpi = dpi
        val scaledDpi = max(120, (dpi * (newCapW.toDouble() / max(1, newDispW).toDouble())).roundToInt())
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

    private fun computeIsotropicCaptureSize(dispW: Int, dispH: Int) =
        CaptureGeometry.surfaceSize(dispW, dispH)

    private fun readDisplayGeometry(): Triple<Int, Int, Int> {
        val dpi = context.resources.displayMetrics.densityDpi
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val bounds = windowManager.currentWindowMetrics.bounds
            Triple(bounds.width(), bounds.height(), dpi)
        } else {
            val metrics = DisplayMetrics()
            @Suppress("DEPRECATION")
            windowManager.defaultDisplay.getRealMetrics(metrics)
            Triple(metrics.widthPixels, metrics.heightPixels, dpi)
        }
    }

    private fun updateSafeInsets(rawW: Int, rawH: Int) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R && rawH > 0) {
            val cutout = windowManager.currentWindowMetrics.windowInsets.displayCutout
            if (cutout != null && rawW > rawH) {
                safeInsetLeft720p = CaptureGeometry.edgeInset(cutout.safeInsetLeft, rawW, captureWidth, captureHeight)
                safeInsetRight720p = CaptureGeometry.edgeInset(cutout.safeInsetRight, rawW, captureWidth, captureHeight)
                return
            }
        }
        safeInsetLeft720p = 0
        safeInsetRight720p = 0
    }

    @Synchronized
    fun stop() {
        val oldProjection = projection
        val oldReader = imageReader
        imageReader = null
        projection = null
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
