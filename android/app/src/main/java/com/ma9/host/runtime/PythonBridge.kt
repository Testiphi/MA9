package com.ma9.host.runtime

import com.chaquo.python.Python
import com.ma9.host.capture.FRAME_TIMEOUT_MS
import com.ma9.host.capture.PAGE_FRAME_TIMEOUT_MS
import com.ma9.host.capture.ScreenCaptureManager
import com.ma9.host.input.InputBackend
import com.ma9.host.input.DualInputRouter
import com.ma9.host.input.ShizukuInputBackend
import com.ma9.host.ocr.RapidOcrEngine
import org.json.JSONObject

/**
 * Chaquopy bridge connecting Kotlin host services to ma9_agent.android_host.
 */
class PythonBridge(
    private val sandbox: AssetBundleExtractor.SandboxDirs,
    private val captureManager: ScreenCaptureManager,
    private val ocrEngine: RapidOcrEngine?,
    private val inputBackend: InputBackend,
    private val overlayDisplayBoundsProvider: () -> IntArray? = { null },
    private val overlayStealthSetter: (Boolean) -> Unit = {},
    private val onLootConfirmed: (String, Int, Int, Int) -> Unit = { _, _, _, _ -> },
    private val onLogMessage: (String) -> Unit,
) {
    /**
     * Exposed to Python via Chaquopy reflection (kept by proguard-rules.pro).
     */
    inner class KotlinHostCallbacks {
        @Volatile
        private var lastRgbaBytes: ByteArray = ByteArray(0)

        private var captureEpoch = -1L

        fun captureFrameMeta() = takeFrame(FRAME_TIMEOUT_MS)
        fun capturePageFrameMeta() = takeFrame(PAGE_FRAME_TIMEOUT_MS)

        private fun takeFrame(timeoutMs: Long): IntArray {
            captureEpoch = -1L
            lastRgbaBytes = ByteArray(0)
            val epoch = EmergencyStopBus.captureEpoch()
            val frame = captureManager.captureFrame(timeoutMs, EmergencyStopBus::isStopping)
            // Freeze the overlay area with the frame, before any UI transition.
            val overlay = captureManager.scaleRectToCapture(
                overlayDisplayBoundsProvider(), cw = frame.width, ch = frame.height
            )
            val meta = intArrayOf(frame.width, frame.height, frame.rowStride,
                captureManager.safeInsetLeft720p, captureManager.safeInsetRight720p)
            lastRgbaBytes = frame.rgbaBytes
            captureEpoch = epoch
            return if (overlay == null) meta else meta + overlay
        }

        fun takeLastRgbaBytes(): ByteArray = lastRgbaBytes

        fun getDisplaySize(): IntArray = intArrayOf(
            captureManager.displayWidth,
            captureManager.displayHeight,
        )

        fun ocrDetectBgr(pixels: ByteArray, width: Int, height: Int, threshold: Double): ByteArray =
            checkNotNull(ocrEngine) { "OCR 未就绪" }.detectBgr(pixels, width, height, threshold.toFloat())

        fun ocrLinesBgr(
            pixels: ByteArray,
            widths: IntArray,
            padded: Int,
            model: String,
            classes: Int,
        ): ByteArray = checkNotNull(ocrEngine) { "OCR 未就绪" }.linesBgr(pixels, widths, padded, model, classes)

        private fun mayInput(): Boolean =
            captureManager.isCaptureCurrent() && EmergencyStopBus.inputAllowedSince(captureEpoch)

        private fun frameBackend(multitouch: Boolean = false): InputBackend? {
            if (!mayInput()) return null
            return if (inputBackend is DualInputRouter) inputBackend.selectForInput(captureEpoch, multitouch)
            else inputBackend
        }

        private fun gamePort(): ShizukuInputBackend? {
            if (!mayInput()) return null
            return when (inputBackend) {
                is DualInputRouter -> inputBackend.shizuku as? ShizukuInputBackend
                is ShizukuInputBackend -> inputBackend
                else -> null
            }
        }

        fun inspectCurrentGame(): String = gamePort()?.inspectCurrentGame().orEmpty()
        fun closeCurrentGame(): Boolean = gamePort()?.closeCurrentGame() == true
        fun reopenSameGame(): Boolean = gamePort()?.reopenSameGame() == true

        fun tap(x: Int, y: Int, contact: Int): Boolean {
            val backend = frameBackend() ?: return false
            val dx = captureManager.scaleXToDisplay(x)
            val dy = captureManager.scaleYToDisplay(y)
            return backend.tap(dx, dy, contact)
        }

        fun swipe(
            x1: Int,
            y1: Int,
            x2: Int,
            y2: Int,
            durationMs: Int,
            contact: Int,
        ): Boolean {
            val backend = frameBackend() ?: return false
            val dx1 = captureManager.scaleXToDisplay(x1)
            val dy1 = captureManager.scaleYToDisplay(y1)
            val dx2 = captureManager.scaleXToDisplay(x2)
            val dy2 = captureManager.scaleYToDisplay(y2)
            return backend.swipe(dx1, dy1, dx2, dy2, durationMs, contact)
        }

        fun touchDown(x: Int, y: Int, contact: Int): Boolean {
            val backend = frameBackend(multitouch = true) ?: return false
            return backend.touchDown(
                captureManager.scaleXToDisplay(x),
                captureManager.scaleYToDisplay(y),
                contact,
            )
        }

        fun touchMove(x: Int, y: Int, contact: Int): Boolean {
            val backend = frameBackend(multitouch = true) ?: return false
            return backend.touchMove(
                captureManager.scaleXToDisplay(x),
                captureManager.scaleYToDisplay(y),
                contact,
            )
        }

        fun touchUp(contact: Int): Boolean = inputBackend.touchUp(contact)

        fun isStopping(): Boolean = EmergencyStopBus.isStopping()

        fun waitIfPausedOrStopping(): Boolean = EmergencyStopBus.waitIfPausedOrStopping()

        fun onLog(message: String) = onLogMessage(message)

        fun onLootProgress(session: String, rounds: Int, coins: Int, rate: Int) =
            onLootConfirmed(session, rounds, coins, rate)

        fun getSupportsMultitouch(): Boolean = inputBackend.supportsMultitouch

        fun getInputBackendName(): String = inputBackend.name

        fun getSafeInsetLeft(): Int = captureManager.safeInsetLeft720p

        fun getSafeInsetRight(): Int = captureManager.safeInsetRight720p

        fun setOverlayStealth(stealth: Boolean) = overlayStealthSetter(stealth)
    }

    fun runTask(taskId: String, params: JSONObject = JSONObject(), cycle: com.chaquo.python.PyObject? = null): JSONObject {
        val py = Python.getInstance()
        val mod = py.getModule("ma9_agent.android_host")
        val rawJson = mod.callAttr(
            "run_chaquopy_task",
            sandbox.bundleRoot.absolutePath,
            sandbox.dataRoot.absolutePath,
            taskId,
            params.toString(),
            KotlinHostCallbacks(),
            cycle,
        ).toString()
        return JSONObject(rawJson)
    }

    companion object {
        fun getWebhookConfig(dataRootPath: String): JSONObject {
            val py = Python.getInstance()
            val mod = py.getModule("ma9_agent.android_host")
            return JSONObject(mod.callAttr("get_webhook_config_json", dataRootPath).toString())
        }

        fun saveWebhookConfig(dataRootPath: String, config: JSONObject): JSONObject {
            val py = Python.getInstance()
            val mod = py.getModule("ma9_agent.android_host")
            return JSONObject(
                mod.callAttr("save_webhook_config_json", dataRootPath, config.toString()).toString()
            )
        }

        fun notifySafetyStop(dataRootPath: String, reason: String, taskLabel: String): JSONObject {
            val py = Python.getInstance()
            val mod = py.getModule("ma9_agent.android_host")
            return JSONObject(
                mod.callAttr("notify_safety_stop_json", dataRootPath, reason, taskLabel).toString()
            )
        }
    }
}
