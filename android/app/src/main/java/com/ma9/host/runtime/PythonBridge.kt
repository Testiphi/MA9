package com.ma9.host.runtime

import com.chaquo.python.Python
import com.ma9.host.BuildConfig
import com.ma9.host.capture.FRAME_TIMEOUT_MS
import com.ma9.host.capture.DisplayGeometryResolver
import com.ma9.host.capture.PAGE_FRAME_TIMEOUT_MS
import com.ma9.host.capture.ScreenCaptureManager
import com.ma9.host.input.DualInputRouter
import com.ma9.host.input.InputBackend
import com.ma9.host.ocr.RapidOcrEngine
import org.json.JSONObject

/**
 * Privileged game lifecycle operations exposed by ShizukuInputBackend (and test fakes).
 */
internal interface GameLifecyclePort {
    fun inspectCurrentGame(): String
    fun closeCurrentGame(): Boolean
    fun reopenSameGame(): Boolean
}

/**
 * Separates frame-bound game inspection/close from post-close reopen:
 * after [closeCurrentGame] force-stops a landscape game, Android returns to a portrait
 * launcher so [ScreenCaptureManager.isCaptureCurrent] flips false. [reopenSameGame]
 * therefore skips the orientation-sensitive capture check while still enforcing
 * [requiresInput], non-stopping/non-paused state, [InputBackend.isReady], and
 * [com.ma9.host.input.BoundGameClient.reopen]'s foreground safe-surface check.
 */
internal class GameLifecycleGate(
    private val requiresInput: Boolean,
    private val inputBackend: InputBackend,
    private val mayInput: () -> Boolean,
    private val waitIfPausedOrStopping: () -> Boolean = EmergencyStopBus::waitIfPausedOrStopping,
    private val isStopping: () -> Boolean = EmergencyStopBus::isStopping,
    private val frameEpoch: () -> Long = EmergencyStopBus::captureEpoch,
) {
    private var closedAtEpoch = -1L

    private fun lifecyclePort(): GameLifecyclePort? = when (inputBackend) {
        is DualInputRouter -> inputBackend.shizuku as? GameLifecyclePort
        is GameLifecyclePort -> inputBackend
        else -> null
    }

    fun inspectCurrentGame(): String {
        if (!inputBackend.isReady() || !mayInput()) return ""
        return lifecyclePort()?.inspectCurrentGame().orEmpty()
    }

    fun closeCurrentGame(): Boolean {
        val epoch = frameEpoch()
        if (!inputBackend.isReady() || !mayInput() || !EmergencyStopBus.inputStillCurrent(epoch)) return false
        if (lifecyclePort()?.closeCurrentGame() != true) return false
        closedAtEpoch = epoch
        return EmergencyStopBus.inputStillCurrent(epoch)
    }

    fun reopenSameGame(): Boolean {
        val epoch = closedAtEpoch
        closedAtEpoch = -1L
        if (!requiresInput || isStopping() || epoch < 0 || waitIfPausedOrStopping() ||
            !EmergencyStopBus.inputStillCurrent(epoch) || !inputBackend.isReady()
        ) {
            return false
        }
        return lifecyclePort()?.reopenSameGame() == true
    }
}

/**
 * Chaquopy bridge connecting Kotlin host services to ma9_agent.android_host.
 */
class PythonBridge(
    private val sandbox: AssetBundleExtractor.SandboxDirs,
    private val captureManager: ScreenCaptureManager,
    private val ocrEngine: RapidOcrEngine?,
    private val inputBackend: InputBackend,
    private val requiresInput: Boolean = true,
    private val requireMultitouch: Boolean = false,
    private val inputSuspendController: InputChannelSuspendController? = null,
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
        private var inputGeometry: DisplayGeometryResolver.ResolvedDisplayGeometry? = null

        fun captureFrameMeta() = takeFrame(FRAME_TIMEOUT_MS)
        fun capturePageFrameMeta() = takeFrame(PAGE_FRAME_TIMEOUT_MS)

        private fun takeFrame(timeoutMs: Long): IntArray {
            while (true) {
                if (waitIfPausedOrStopping()) error("stopped")
                captureEpoch = -1L
                inputGeometry = null
                lastRgbaBytes = ByteArray(0)
                val epoch = EmergencyStopBus.captureEpoch()
                val frame = try {
                    captureManager.captureFrame(timeoutMs) { !EmergencyStopBus.inputStillCurrent(epoch) }
                } catch (err: IllegalStateException) {
                    if (!EmergencyStopBus.isStopping() && !EmergencyStopBus.inputStillCurrent(epoch)) {
                        continue
                    }
                    throw err
                }
                if (!EmergencyStopBus.inputStillCurrent(epoch)) continue
                // Freeze the overlay area with the frame, before any UI transition.
                val overlay = captureManager.scaleRectToCapture(
                    overlayDisplayBoundsProvider(), cw = frame.width, ch = frame.height
                )
                val meta = intArrayOf(frame.width, frame.height, frame.rowStride,
                    captureManager.safeInsetLeft720p, captureManager.safeInsetRight720p)
                lastRgbaBytes = frame.rgbaBytes
                inputGeometry = captureManager.frameGeometry
                captureEpoch = epoch
                return if (overlay == null) meta else meta + overlay
            }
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

        private fun mayInput(): Boolean {
            if (requiresInput && waitIfPausedOrStopping()) return false
            if (requiresInput && !isRequiredInputReady()) return false
            return inputGeometry != null && inputGeometry == captureManager.frameGeometry &&
                captureManager.isCaptureCurrent() && EmergencyStopBus.inputAllowedSince(captureEpoch)
        }

        private fun frameBackend(multitouch: Boolean = false): InputBackend? {
            if (!mayInput()) return null
            return if (inputBackend is DualInputRouter) {
                inputBackend.selectForInput(captureEpoch, multitouch || requireMultitouch)
            } else if ((requireMultitouch || multitouch) && !inputBackend.supportsMultitouch) {
                null
            } else {
                inputBackend
            }
        }

        private val gameGate = GameLifecycleGate(
            requiresInput = requiresInput,
            inputBackend = inputBackend,
            mayInput = ::mayInput,
            waitIfPausedOrStopping = ::waitIfPausedOrStopping,
            isStopping = ::isStopping,
            frameEpoch = { captureEpoch },
        )

        fun inspectCurrentGame(): String = gameGate.inspectCurrentGame()
        fun closeCurrentGame(): Boolean = gameGate.closeCurrentGame()
        fun reopenSameGame(): Boolean = gameGate.reopenSameGame()

        fun tap(x: Int, y: Int, contact: Int): Boolean {
            if (inputGeometry?.containsInput(x, y) != true) return false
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
            if (inputGeometry?.containsInput(x1, y1) != true || inputGeometry?.containsInput(x2, y2) != true) return false
            val backend = frameBackend() ?: return false
            val dx1 = captureManager.scaleXToDisplay(x1)
            val dy1 = captureManager.scaleYToDisplay(y1)
            val dx2 = captureManager.scaleXToDisplay(x2)
            val dy2 = captureManager.scaleYToDisplay(y2)
            return backend.swipe(dx1, dy1, dx2, dy2, durationMs, contact)
        }

        fun touchDown(x: Int, y: Int, contact: Int): Boolean {
            if (inputGeometry?.containsInput(x, y) != true) return false
            val backend = frameBackend() ?: return false
            return backend.touchDown(
                captureManager.scaleXToDisplay(x),
                captureManager.scaleYToDisplay(y),
                contact,
            )
        }

        fun touchMove(x: Int, y: Int, contact: Int): Boolean {
            if (inputGeometry?.containsInput(x, y) != true) return false
            val backend = frameBackend() ?: return false
            return backend.touchMove(
                captureManager.scaleXToDisplay(x),
                captureManager.scaleYToDisplay(y),
                contact,
            )
        }

        fun touchUp(contact: Int): Boolean = inputBackend.touchUp(contact)

        fun isStopping(): Boolean = EmergencyStopBus.isStopping()

        fun waitIfPausedOrStopping(): Boolean {
            if (requiresInput && inputSuspendController != null) {
                return inputSuspendController.waitIfSuspendedOrStopping()
            }
            return EmergencyStopBus.waitIfPausedOrStopping()
        }

        private fun isRequiredInputReady(): Boolean =
            inputSuspendController?.isCurrentlyReady() ?: when {
                requireMultitouch && inputBackend is DualInputRouter -> inputBackend.isMultitouchReady()
                requireMultitouch -> inputBackend.supportsMultitouch && inputBackend.isReady()
                else -> inputBackend.isReady()
            }

        fun isInputReady(): Boolean =
            !requiresInput || (isRequiredInputReady() && EmergencyStopBus.captureEpoch() >= 0L)

        fun getSuspendedMillis(): Long = EmergencyStopBus.totalSuspendedMillis()

        fun onLog(message: String) = onLogMessage(message)

        fun onLootProgress(session: String, rounds: Int, coins: Int, rate: Int) =
            onLootConfirmed(session, rounds, coins, rate)

        fun getSupportsMultitouch(): Boolean =
            if (requireMultitouch && inputBackend is DualInputRouter) inputBackend.isMultitouchReady()
            else inputBackend.supportsMultitouch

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
        private fun extModule() = Python.getInstance().getModule("ma9_agent.android_host_ext")

        fun ensureLocalDashboardServer(bundleRootPath: String, dataRootPath: String, port: Int = 18391): JSONObject =
            JSONObject(extModule().callAttr("ensure_local_dashboard_server_json", bundleRootPath, dataRootPath, port).toString())

        fun syncDetectedChannels(dataRootPath: String, installedPackages: List<String>): JSONObject {
            val arr = org.json.JSONArray(installedPackages)
            return JSONObject(extModule().callAttr("sync_detected_channels_json", dataRootPath, arr.toString()).toString())
        }

        fun selectTargetChannel(dataRootPath: String, selectedPackage: String): JSONObject =
            JSONObject(extModule().callAttr("select_target_channel_json", dataRootPath, selectedPackage).toString())

        fun getRulePackPanel(dataRootPath: String): JSONObject =
            JSONObject(extModule().callAttr("get_rule_pack_panel_json", dataRootPath).toString())

        fun saveRuleMirrorUrl(dataRootPath: String, url: String): JSONObject =
            JSONObject(extModule().callAttr("save_rule_mirror_url_json", dataRootPath, url).toString())

        fun importLocalRulePack(dataRootPath: String, packPath: String): JSONObject =
            JSONObject(
                extModule().callAttr("import_local_rule_pack_json", dataRootPath, packPath, BuildConfig.VERSION_NAME).toString(),
            )

        fun pullOnlineRulePack(dataRootPath: String, url: String, bundleRoot: String): JSONObject =
            JSONObject(
                extModule().callAttr("pull_online_rule_pack_json", dataRootPath, url, BuildConfig.VERSION_NAME, bundleRoot).toString(),
            )

        fun resetRulePack(dataRootPath: String): JSONObject =
            JSONObject(extModule().callAttr("reset_rule_pack_json", dataRootPath).toString())

        fun getRouteShareStatus(dataRootPath: String): JSONObject =
            JSONObject(extModule().callAttr("get_route_share_status_json", dataRootPath).toString())

        fun importRouteShareCode(bundleRootPath: String, dataRootPath: String, code: String): JSONObject =
            JSONObject(
                extModule().callAttr("import_route_share_code_json", bundleRootPath, dataRootPath, code).toString(),
            )

        fun resetRouteShare(dataRootPath: String): JSONObject =
            JSONObject(extModule().callAttr("reset_route_share_json", dataRootPath).toString())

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
