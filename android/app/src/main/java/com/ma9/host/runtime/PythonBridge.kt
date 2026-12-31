package com.ma9.host.runtime

import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.ma9.host.BuildConfig
import com.ma9.host.capture.FRAME_TIMEOUT_MS
import com.ma9.host.capture.DisplayGeometryResolver
import com.ma9.host.capture.PAGE_FRAME_TIMEOUT_MS
import com.ma9.host.capture.ScreenCaptureManager
import com.ma9.host.input.DualInputRouter
import com.ma9.host.input.InputBackend
import com.ma9.host.input.SwipeGeometry
import com.ma9.host.ocr.RapidOcrEngine
import org.json.JSONObject

/** Read-only inspection of the currently focused mainland game. */
internal interface GameLifecyclePort {
    fun inspectCurrentGame(boundGame: String): String
}

// Python uses false to report a disconnected channel. Pausing or recomposing the
// overlay only invalidates frames; takeFrame and mayInput enforce those barriers.
internal fun bridgeInputReady(requiresInput: Boolean, connected: () -> Boolean): Boolean {
    if (!requiresInput) return true
    if (EmergencyStopBus.isStopping() || !connected()) return false
    return when (EmergencyStopBus.currentState()) {
        HostRunState.RUNNING, HostRunState.PAUSED -> !EmergencyStopBus.isStopping()
        else -> false
    }
}

/** A single unreadable digit or a late frame must not end a human recording. */
internal class HumanFinish {
    var lastHud = 0L
        private set
    private var progress = 0
    private var missingSince: Long? = null

    fun reached(value: Int, alive: Boolean, now: Long): Boolean {
        if (value in 0..100) {
            progress = value
            lastHud = now
        }
        missingSince = if (alive || value >= 0) null else missingSince ?: now
        return progress == 100 || progress == 99 && now - lastHud < 6000 &&
            missingSince?.let { now - it >= 700 } == true
    }
}

internal class GameLifecycleGate(
    private val inputBackend: InputBackend,
    private val mayInput: () -> Boolean,
) {
    private fun lifecyclePort(): GameLifecyclePort? = when (inputBackend) {
        is DualInputRouter -> inputBackend.active() as? GameLifecyclePort
        is GameLifecyclePort -> inputBackend
        else -> null
    }

    fun inspectCurrentGame(boundGame: String = ""): String {
        if (!inputBackend.isReady() || !mayInput()) return ""
        return lifecyclePort()?.inspectCurrentGame(boundGame).orEmpty()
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
    private val prioritySource: () -> String,
    private val tapeSource: () -> Map<String, Boolean> = { emptyMap() },
    private val probeAllowed: (() -> Boolean)? = null,
    private val maintenanceBoundary: () -> Boolean = { false },
    private val maintenanceInterrupted: () -> Boolean = { false },
    private val boundGame: String = "",
    private val channelPackage: String = boundGame,
    private val requiresInput: Boolean = true,
    private val inputSuspendController: InputChannelSuspendController? = null,
    private val overlayDisplayBoundsProvider: () -> IntArray? = { null },
    private val actionBannerBoundsProvider: () -> IntArray? = { null },
    private val captureStealth: () -> Boolean = { false },
    private val overlayStealthSetter: (Boolean) -> Unit = {},
    private val canHideForFrame: () -> Boolean = { false },
    private val restoreAfterFrame: () -> Unit = { overlayStealthSetter(false) },
    private val garageProgress: (Int) -> Unit = {},
    private val onLootConfirmed: (String, Int, Int, Int) -> Unit = { _, _, _, _ -> },
    private val raceInFlightChanged: (Boolean) -> Unit = {},
    private val onRaceStart: (String, String) -> Unit = { _, _ -> },
    private val onRaceAction: (Int, String, Int) -> Unit = { _, _, _ -> },
    private val hudProgress: (Int) -> Unit = {},
    private val observing: Boolean = false,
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
        private var hud: com.chaquo.python.PyObject? = null
        private var nextRead = 0L
        private var racing = false

        fun captureFrameMeta() = takeFrame(FRAME_TIMEOUT_MS)
        fun capturePageFrameMeta() = takeFrame(PAGE_FRAME_TIMEOUT_MS)

        // Optional critical ROI uses capture pixels, LTRB, not display XYWH.
        fun captureRegionFrameMeta(left: Int, top: Int, right: Int, bottom: Int) =
            takeFrame(PAGE_FRAME_TIMEOUT_MS, intArrayOf(left, top, right, bottom))

        private fun takeFrame(timeoutMs: Long, roi: IntArray? = null): IntArray {
            var hiddenAfter: Long? = null
            try {
                return captureFresh(timeoutMs, roi) { stamp ->
                    hiddenAfter = stamp
                    setOverlayStealth(true)
                }
            } finally {
                if (hiddenAfter != null) restoreAfterFrame()
            }
        }

        private fun captureFresh(timeoutMs: Long, roi: IntArray?, hide: (Long) -> Unit): IntArray {
            var rejectedStamp = Long.MIN_VALUE
            while (true) {
                if (probeAllowed != null) check(probeAllowed.invoke())
                else if (waitIfPausedOrStopping()) error("stopped")
                captureEpoch = -1L
                inputGeometry = null
                lastRgbaBytes = ByteArray(0)
                EmergencyStopBus.awaitComposition()
                val epoch = EmergencyStopBus.captureEpoch()
                if (epoch < 0L) {
                    when (EmergencyStopBus.currentState()) {
                        HostRunState.PAUSED, HostRunState.WAITING_INPUT, HostRunState.RUNNING -> continue
                        else -> error("stopped")
                    }
                }
                // The timer can hide the banner while its last frame is still in flight.
                val clean = captureStealth()
                val geometry = captureManager.frameGeometry
                val ballAtRequest = if (clean) null else overlayDisplayBoundsProvider()
                val bannerAtRequest = if (clean) null else actionBannerBoundsProvider()
                val frame = try {
                    captureManager.captureFrame(timeoutMs) { !EmergencyStopBus.inputStillCurrent(epoch) }
                } catch (_: ScreenCaptureManager.FreshFrameTimeout) {
                    continue // Only retry fresh frame requests. No input or cached frame is replayed.
                } catch (err: IllegalStateException) {
                    if (!EmergencyStopBus.isStopping() && !EmergencyStopBus.inputStillCurrent(epoch)) {
                        continue
                    }
                    throw err
                }
                if (!EmergencyStopBus.inputStillCurrent(epoch) || !EmergencyStopBus.acceptsFrame(frame.timestampNs)) continue
                if (geometry != captureManager.frameGeometry || !captureManager.isCaptureCurrent() ||
                    frame.timestampNs <= rejectedStamp || clean != captureStealth()) continue
                if (rejectedStamp != Long.MIN_VALUE && !clean) error("capture_stale")
                if (!clean && (!racing || roi != null) && canHideForFrame()) {
                    val bounds = listOfNotNull(ballAtRequest, overlayDisplayBoundsProvider(),
                        bannerAtRequest?.let(::bannerDisplayRect), actionBannerBoundsProvider()?.let(::bannerDisplayRect))
                    if (bounds.any {
                        val rect = captureManager.scaleRectToCapture(it, cw = frame.width, ch = frame.height)
                        obstructs(rect, frame.width, frame.height, roi)
                    }) {
                        rejectedStamp = frame.timestampNs
                        hide(rejectedStamp)
                        continue // awaitComposition enforces pre-draw + timestamp floor on the new epoch.
                    }
                }
                // Freeze the overlay area with the frame, before any UI transition.
                val overlay = captureManager.scaleRectToCapture(
                    overlayDisplayBoundsProvider(), cw = frame.width, ch = frame.height
                )
                val meta = intArrayOf(frame.width, frame.height, frame.rowStride,
                    captureManager.safeInsetLeft720p, captureManager.safeInsetRight720p)
                val pixels = recognitionPixels(frame, captureStealth(), bannerAtRequest, actionBannerBoundsProvider) { bounds ->
                    captureManager.scaleRectToCapture(bannerDisplayRect(bounds), cw = frame.width, ch = frame.height)
                }
                lastRgbaBytes = pixels
                val now = android.os.SystemClock.uptimeMillis()
                if (racing && now >= nextRead) {
                    nextRead = now + 150
                    runCatching {
                        val reader = hud ?: Python.getInstance().getModule("ma9_companion")
                            .callAttr("Hud", sandbox.bundleRoot.absolutePath).also { hud = it }
                        val progress = reader.callAttr("progress", pixels, meta, now).toInt()
                        if (progress in 0..100) hudProgress(progress)
                    }.onFailure { nextRead = now + 3000 }
                }
                if (!EmergencyStopBus.inputStillCurrent(epoch) || geometry != captureManager.frameGeometry) continue
                inputGeometry = geometry
                captureEpoch = epoch
                return if (overlay == null) meta else meta + overlay
            }
        }

        private fun requireCurrentFrame() {
            check((probeAllowed?.invoke() ?: !EmergencyStopBus.waitIfPausedOrStopping()) &&
                EmergencyStopBus.inputStillCurrent(captureEpoch) && inputGeometry == captureManager.frameGeometry &&
                captureManager.isCaptureCurrent()) { "capture_stale" }
        }

        fun takeLastRgbaBytes(): ByteArray {
            requireCurrentFrame()
            return lastRgbaBytes
        }

        fun getDisplaySize(): IntArray = intArrayOf(
            captureManager.displayWidth,
            captureManager.displayHeight,
        )

        fun ocrDetectBgr(pixels: ByteArray, width: Int, height: Int, threshold: Double): ByteArray {
            requireCurrentFrame()
            return checkNotNull(ocrEngine) { "OCR 未就绪" }.detectBgr(pixels, width, height, threshold.toFloat())
        }

        fun ocrLinesBgr(
            pixels: ByteArray,
            widths: IntArray,
            padded: Int,
            model: String,
            classes: Int,
        ): ByteArray {
            requireCurrentFrame()
            return checkNotNull(ocrEngine) { "OCR 未就绪" }.linesBgr(pixels, widths, padded, model, classes)
        }

        private fun mayInput(): Boolean {
            if (observing) return false
            if (requiresInput && waitIfPausedOrStopping()) return false
            if (requiresInput && !isRequiredInputReady()) return false
            return inputGeometry != null && inputGeometry == captureManager.frameGeometry &&
                captureManager.isCaptureCurrent() && EmergencyStopBus.inputAllowedSince(captureEpoch)
        }

        private fun frameBackend(): InputBackend? {
            if (!mayInput()) return null
            return if (inputBackend is DualInputRouter) inputBackend.selectForInput(captureEpoch) else inputBackend
        }

        private val gameGate = GameLifecycleGate(inputBackend, ::mayInput)

        fun inspectCurrentGame(): String = gameGate.inspectCurrentGame(boundGame)

        // Park if suspension raced the dispatch. Return only the original verdict, never resend.
        private fun Boolean.afterDispatch(): Boolean {
            if (EmergencyStopBus.isWaitingForInput() && waitIfPausedOrStopping()) return false
            return this
        }

        fun tap(x: Int, y: Int, contact: Int): Boolean {
            if (inputGeometry?.containsInput(x, y) != true) return false
            val backend = frameBackend() ?: return false
            val dx = captureManager.scaleXToDisplay(x)
            val dy = captureManager.scaleYToDisplay(y)
            return backend.tap(dx, SwipeGeometry.tapY(captureManager.displayHeight, dy), contact).afterDispatch()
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
            if (SwipeGeometry.pullsShade(captureManager.captureHeight, y1, y2)) return false
            val dx1 = captureManager.scaleXToDisplay(x1)
            val dy1 = captureManager.scaleYToDisplay(y1)
            val dx2 = captureManager.scaleXToDisplay(x2)
            val dy2 = captureManager.scaleYToDisplay(y2)
            if (SwipeGeometry.pullsShade(captureManager.displayHeight, dy1, dy2)) return false
            return backend.swipe(dx1, dy1, dx2, dy2, durationMs, contact).afterDispatch()
        }

        fun touchDown(x: Int, y: Int, contact: Int): Boolean {
            if (inputGeometry?.containsInput(x, y) != true) return false
            val backend = frameBackend() ?: return false
            return backend.touchDown(
                captureManager.scaleXToDisplay(x),
                captureManager.scaleYToDisplay(y),
                contact,
            ).afterDispatch()
        }

        fun touchMove(x: Int, y: Int, contact: Int): Boolean {
            if (inputGeometry?.containsInput(x, y) != true) return false
            val backend = frameBackend() ?: return false
            return backend.touchMove(
                captureManager.scaleXToDisplay(x),
                captureManager.scaleYToDisplay(y),
                contact,
            ).afterDispatch()
        }

        fun touchUp(contact: Int): Boolean = !observing && inputBackend.touchUp(contact)

        fun isStopping(): Boolean = EmergencyStopBus.isStopping() || maintenanceInterrupted()

        fun waitIfPausedOrStopping(): Boolean {
            if (isStopping()) return true
            if (!racing && maintenanceBoundary()) {
                // Never dispatch against a frame captured before the maintenance break.
                inputGeometry = null
                captureEpoch = -1L
            }
            if (requiresInput && inputSuspendController != null) {
                return inputSuspendController.waitIfSuspendedOrStopping()
            }
            return EmergencyStopBus.waitIfPausedOrStopping()
        }

        private fun isRequiredInputReady(): Boolean =
            inputSuspendController?.isCurrentlyReady() ?: inputBackend.isReady()

        fun isInputReady(): Boolean = bridgeInputReady(requiresInput, ::isRequiredInputReady)

        fun getSuspendedMillis(): Long = EmergencyStopBus.totalSuspendedMillis()

        fun onLog(message: String) = onLogMessage(message)

        fun onGarageProgress(count: Int) = garageProgress(count.coerceAtLeast(0))

        fun onLootProgress(session: String, rounds: Int, coins: Int, rate: Int) =
            onLootConfirmed(session, rounds, coins, rate)

        fun onRaceInFlight(inFlight: Boolean) {
            if (!inFlight) hud = null
            racing = inFlight
            raceInFlightChanged(inFlight)
        }

        fun onRaceStart(city: String, track: String) {
            onRaceInFlight(true)
            onRaceStart.invoke(city, track)
        }

        fun onRaceAction(progress: Int, action: String, durationMs: Int) =
            onRaceAction.invoke(progress, action, durationMs)

        fun getSupportsMultitouch(): Boolean = inputBackend.supportsMultitouch

        fun getInputBackendName(): String = inputBackend.name

        fun getSafeInsetLeft(): Int = captureManager.safeInsetLeft720p

        fun getSafeInsetRight(): Int = captureManager.safeInsetRight720p

        fun setOverlayStealth(stealth: Boolean) = overlayStealthSetter(stealth)
    }

    internal fun probeMaintenance(): String {
        check(observing && probeAllowed?.invoke() == true)
        return Python.getInstance().getModule("ma9_companion")
            .callAttr("maintenance_probe", sandbox.bundleRoot.absolutePath, KotlinHostCallbacks()).toString()
    }

    internal fun recordHuman(
        recorder: LightweightRouteRecorder, channel: LightweightRouteRecorder.HumanInput,
        control: RecordingSession, count: () -> Int,
    ): JSONObject {
        check(observing)
        val callbacks = KotlinHostCallbacks()
        val session = Python.getInstance().getModule("ma9_companion").callAttr("Companion",
            sandbox.bundleRoot.absolutePath, sandbox.dataRoot.absolutePath, callbacks)
        val clock = android.os.SystemClock::uptimeMillis
        val deadline = clock() + 300_000L
        var start = 0L
        val finish = HumanFinish()
        var geometry = captureManager.frameGeometry
        try {
            while (!EmergencyStopBus.isStopping() && clock() < deadline &&
                control.phase != RecordingSession.Phase.CANCELLED) {
                val meta = callbacks.captureFrameMeta()
                val now = clock()
                val sample = JSONObject(session.callAttr("observe", callbacks.takeLastRgbaBytes(), meta, now).toString())
                val p = sample.getInt("progress")
                if (start == 0L) {
                    if (p !in 0..10) { Thread.sleep(60); continue }
                    val city = sample.getString("city")
                    val track = sample.getString("track")
                    geometry = captureManager.frameGeometry
                    val width = captureManager.displayWidth
                    check((inputBackend as DualInputRouter).shizuku.let {
                        (it as? com.ma9.host.input.ShizukuInputBackend)?.recoveryWindow(EmergencyStopBus.captureEpoch()) == boundGame
                    })
                    // Freeze the engine's actual pillarbox span once, on the first accepted HUD frame.
                    val frame = session.callAttr("frame", callbacks.takeLastRgbaBytes(), meta)
                    val layout = Python.getInstance().getModule("ma9_agent.viewport").callAttr("layout_of_frame", frame)
                    fun field(name: String) = checkNotNull(layout.get(name)).toInt()
                    val canvas = HumanRouteGestureSampler.Canvas(field("canvas_width"), field("canvas_height"),
                        field("active_left"), field("active_right"))
                    val view = HumanRouteGestureSampler.Viewport(width, captureManager.displayHeight,
                        (canvas.activeLeft + field("safe_inset_left")) * width / canvas.width,
                        (canvas.width - canvas.activeRight + field("safe_inset_right")) * width / canvas.width,
                        canvas = canvas, overlay = overlayDisplayBoundsProvider)
                    if (control.phase == RecordingSession.Phase.CANCELLED) break
                    check(recorder.startHuman(city, track, view, p, channel)) { "sampling_failed" }
                    start = now
                    raceInFlightChanged(true)
                    onRaceStart(city, track)
                }
                check(geometry == captureManager.frameGeometry && recorder.onHudProgress(p, now))
                if (p in 0..100) hudProgress(p)
                control.sampled(count())
                val manual = control.phase == RecordingSession.Phase.FINISHING
                if (manual || finish.reached(p, sample.getBoolean("alive"), now)) {
                    val (city, track) = recorder.currentTrack()
                    val ms = (if (manual) now else finish.lastHud) - start
                    raceInFlightChanged(false)
                    val steps = recorder.stop()
                    check(!EmergencyStopBus.isStopping())
                    if (recorder.tapeSink != null) return JSONObject().put("ok", true)
                        .put("title", "$city · $track").put("duration_ms", ms)
                    check(steps.isNotEmpty())
                    return encodeRecordedRouteShare(city, track, recorder.toEventsJson(), notes = "HUD 用时 ${ms}ms")
                        .put("title", "$city · $track  ${ms / 1000.0} 秒（HUD 计时）")
                }
                check(now - finish.lastHud < 6000)
                Thread.sleep(40)
            }
            error("未确认冲线")
        } finally { recorder.stop() }
    }

    /**
     * v0.3.4 tools returns (ok, summary), while AndroidHostSession immediately reads
     * AndroidTaskResult fields. Its lazy import gives this serial worker a single handoff
     * point. Restore the module binding before driving, even if the run is cancelled.
     */
    @androidx.annotation.Keep
    class DirectRouteResult(private val module: PyObject, private val host: PyObject) {
        private val name = "run_in_race_route_test"
        private val original = checkNotNull(module.get(name))
        private var adapterId = 0L

        private fun restore() {
            if (module.get(name)?.id() == adapterId) module.put(name, original)
        }

        fun runOnce(run: () -> JSONObject): JSONObject {
            val adapter = checkNotNull(PyObject.fromJava(this).get("dispatch"))
            adapterId = adapter.id()
            module.put(name, adapter)
            return try { run() } finally { restore() }
        }

        fun dispatch(context: PyObject, bundle: PyObject, data: PyObject, logs: PyObject, options: PyObject): PyObject {
            restore()
            val started = System.nanoTime()
            val result = original.call(context, bundle, data, logs, options)
            val builtins = Python.getInstance().getBuiltins()
            if (result.type() != builtins.get("tuple")) return result
            val parts = result.asList()
            require(parts.size == 2 && parts[0].type() == builtins.get("bool") && parts[1].type() == builtins.get("str"))
            val ok = parts[0].toBoolean()
            val status = directStatus(ok, EmergencyStopBus.isStopping())
            return host.callAttr("AndroidTaskResult", status == "completed", "route_test", status, parts[1],
                if (status == "completed") null else parts[1], (System.nanoTime() - started) / 1e9)
        }
    }

    fun runTask(taskId: String, params: JSONObject = JSONObject(), cycle: PyObject? = null): JSONObject {
        val py = Python.getInstance()
        if (taskId == "garage_scan") {
            require(cycle == null && params.length() == 0 && channelPackage.contains('.'))
            val scope = JSONObject().put("channel_package", channelPackage).put("target_package", channelPackage)
            return JSONObject(py.getModule("ma9_agent.android_host").callAttr("run_chaquopy_task",
                sandbox.bundleRoot.absolutePath, sandbox.dataRoot.absolutePath, taskId,
                scope.toString(), KotlinHostCallbacks(), null).toString())
        }
        val files = requireNotNull(sandbox.dataRoot.parentFile)
        val tapes = CustomEventTapeManager(files)
        val options = tapes.prepare(
            taskId, priorityOptions(taskId, params, AccountMemoBridge.publish(files, prioritySource)), tapeSource())
        val credits = taskId == "daily_events" && params.opt("event") == "credits"
        val mod = py.getModule(if (credits) "ma9_credits" else "ma9_agent.android_host")
        fun dispatch() = JSONObject(mod.callAttr(
            "run_chaquopy_task",
            sandbox.bundleRoot.absolutePath,
            sandbox.dataRoot.absolutePath,
            taskId,
            options.toString(),
            KotlinHostCallbacks(),
            cycle,
        ).toString())
        if (taskId != "route_test") return try {
            dispatch()
        } finally {
            if (options.optBoolean("use_custom_tape")) tapes.deactivate()
        }
        require(cycle == null)
        val routes = py.getModule("ma9_agent.route_direct_test")
        return DirectRouteResult(routes, mod).runOnce(::dispatch)
    }

    companion object {
        internal fun configureChannel(dataRoot: java.io.File, channelPackage: String) {
            val path = AccountMemoBridge.bindChannel(requireNotNull(dataRoot.parentFile), channelPackage)
            val env = checkNotNull(Python.getInstance().getModule("os").get("environ"))
            env.callAttr("__setitem__", "MA9_ACCOUNT_MEMO_PATH", path.absolutePath)
        }

        internal fun configureState(dataRoot: java.io.File) {
            val env = checkNotNull(Python.getInstance().getModule("os").get("environ"))
            env.callAttr("__setitem__", "MA9_DATA_DIR", dataRoot.absolutePath)
            env.callAttr("__setitem__", "MA9_ACCOUNT_MEMO_PATH", dataRoot.resolve("state/account_memo.json").absolutePath)
        }

        internal fun priorityOptions(taskId: String, params: JSONObject, latest: JSONObject): JSONObject {
            // Claim-only and defense tasks have strict argument whitelists.
            if (taskId !in setOf("daily_loot", "daily_events", "season_events", "multiplayer", "basic_cycle") ||
                params.opt("mode") == "claim" || params.opt("event") == "rank_rewards") return params
            val options = JSONObject(params.toString()).put("car_priority_overrides", latest)
            if (taskId == "daily_events" && params.opt("event") == "credits") {
                // The one-attempt credits session rejects generic refill and browsing switches.
                options.remove("allow_pass_free_refill")
                options.remove("car_browse_mode")
            }
            return options
        }

        // scaleRectToCapture expects display [x, y, width, height] and returns capture LTRB.
        internal inline fun recognitionPixels(
            frame: ScreenCaptureManager.RgbaFrame, stealth: Boolean, initial: IntArray?,
            current: () -> IntArray?, scale: (IntArray) -> IntArray?,
        ): ByteArray {
            if (stealth) return frame.rgbaBytes
            var pixels = frame.rgbaBytes
            for (bounds in listOfNotNull(initial, current()).distinctBy { it.toList() }) {
                pixels = maskActionBanner(frame.copy(rgbaBytes = pixels), scale(bounds))
            }
            return pixels
        }

        internal fun obstructs(rect: IntArray?, width: Int, height: Int, roi: IntArray? = null): Boolean {
            if (rect == null || rect.size != 4 || rect[0] >= rect[2] || rect[1] >= rect[3]) return false
            fun overlaps(l: Int, t: Int, r: Int, b: Int) = l < r && t < b &&
                rect[0] < r && rect[2] > l && rect[1] < b && rect[3] > t
            return overlaps(0, 0, width, (height * 24 + 99) / 100) ||
                roi != null && roi.size == 4 && overlaps(roi[0], roi[1], roi[2], roi[3])
        }

        internal fun bannerDisplayRect(bounds: IntArray): IntArray? {
            if (bounds.size != 4 || bounds[2] <= bounds[0] || bounds[3] <= bounds[1]) return null
            return intArrayOf(bounds[0], bounds[1], bounds[2] - bounds[0], bounds[3] - bounds[1])
        }

        /** Keep the original for diagnostics. The non-interactive banner never enters touch metadata. */
        internal fun maskActionBanner(frame: ScreenCaptureManager.RgbaFrame, rect: IntArray?): ByteArray {
            val source = frame.rgbaBytes
            if (rect == null || rect.size != 4) return source
            val left = maxOf(0, rect[0])
            val top = maxOf(0, rect[1])
            val right = minOf(frame.width, rect[2])
            val bottom = minOf(frame.height, rect[3])
            if (left >= right || top >= bottom) return source
            val masked = source.copyOf()
            for (y in top until bottom) {
                var i = y * frame.rowStride + left * 4
                for (x in left until right) {
                    masked[i++] = 20
                    masked[i++] = 24
                    masked[i++] = 32
                    masked[i++] = 255.toByte()
                }
            }
            return masked
        }

        internal fun directStatus(ok: Boolean, stopping: Boolean) = when {
            stopping -> "stopped"
            ok -> "completed"
            else -> "safety_stopped"
        }

        private fun extModule() = Python.getInstance().getModule("ma9_agent.android_host_ext")
        internal fun statsHistory(dataRoot: String, done: (JSONObject?) -> Unit) {
            configIo.execute {
                val history = runCatching {
                    JSONObject(extModule().callAttr("get_stats_history_json", dataRoot).toString())
                }.getOrNull()
                android.os.Handler(android.os.Looper.getMainLooper()).post { done(history) }
            }
        }

        internal fun routes(context: android.content.Context, op: String, row: JSONObject, delta: Int,
                            done: (JSONObject) -> Unit) {
            configIo.execute {
                done(runCatching {
                    if (op !in setOf("list_route_overrides", "export_route_override") &&
                        com.ma9.host.service.Ma9ForegroundService.isTaskRunning)
                        return@runCatching JSONObject().put("message_zh", "请先停止任务再修改路线")
                    val dirs = AssetBundleExtractor(context).ensurePrepared()
                    val bundle = dirs.bundleRoot.absolutePath
                    val data = dirs.dataRoot.absolutePath
                    val companion = Python.getInstance().getModule("ma9_companion")
                    when {
                        op == "reset" -> resetRouteShare(data)
                        // v0.3.3 manages disabled records even when no override is active.
                        op == "import" && companion.get("import_route_share") == null ->
                            importRouteShareCode(bundle, data, row.getString("code"))
                        else -> JSONObject(companion.callAttr(
                            "manage", bundle, data, op, row.toString(), delta).toString())
                    }
                }.getOrElse { JSONObject().put("message_zh", "当前版本无法操作该路线，请刷新列表或更新应用") })
            }
        }
        private val configIo by lazy { java.util.concurrent.Executors.newSingleThreadExecutor() }

        fun experienceMode(config: OverlayConfigStore, root: String, mode: String?, done: (String?) -> Unit) {
            configIo.execute {
                val result = runCatching {
                    config.experienceMode(mode) { extModule().callAttr("experience_mode", root, it).toString() }
                }
                done(result.getOrNull())
            }
        }

        fun ensureLocalDashboardServer(bundleRootPath: String, dataRootPath: String, port: Int = 18391): JSONObject =
            JSONObject(extModule().callAttr("ensure_local_dashboard_server_json", bundleRootPath, dataRootPath, port).toString())

        fun syncDetectedChannels(dataRootPath: String, installedPackages: List<String>): JSONObject {
            val arr = org.json.JSONArray(installedPackages)
            return JSONObject(extModule().callAttr("sync_detected_channels_json", dataRootPath, arr.toString()).toString())
        }

        fun selectTargetChannel(dataRootPath: String, selectedPackage: String): JSONObject =
            JSONObject(extModule().callAttr("select_target_channel_json", dataRootPath, selectedPackage).toString())

        fun syncSeasonRules(context: android.content.Context, done: (String) -> Unit) {
            configIo.execute {
                val message = runCatching {
                    val dirs = AssetBundleExtractor(context).ensurePrepared()
                    val res = pullOnlineRulePack(dirs.dataRoot.absolutePath, "", dirs.bundleRoot.absolutePath)
                    if (res.optBoolean("ok")) refreshSeasonRules(context)
                    res.optString("message_zh", if (res.optBoolean("ok")) "赛季规则已同步" else "同步失败，继续使用现有规则")
                }.getOrDefault("同步失败，请检查网络后重试")
                android.os.Handler(android.os.Looper.getMainLooper()).post { done(message) }
            }
        }

        fun refreshSeasonRules(context: android.content.Context) {
            com.ma9.host.overlay.LiveEventsRegistry.load(context, refresh = true)
            com.ma9.host.overlay.FloatingOverlayController.onRulesUpdated()
        }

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

        fun exportCurrentRouteShare(bundleRootPath: String, dataRootPath: String, done: (JSONObject?) -> Unit) {
            configIo.execute {
                val result = runCatching {
                    JSONObject(extModule().callAttr("export_current_route_share_json", bundleRootPath, dataRootPath).toString())
                }
                done(result.getOrNull())
            }
        }

        fun importRouteShareCode(bundleRootPath: String, dataRootPath: String, code: String): JSONObject =
            JSONObject(
                extModule().callAttr("import_route_share_code_json", bundleRootPath, dataRootPath, code).toString(),
            )

        fun resetRouteShare(dataRootPath: String): JSONObject =
            JSONObject(extModule().callAttr("reset_route_share_json", dataRootPath).toString())

        fun encodeRecordedRouteShare(
            city: String,
            track: String,
            eventsJson: String,
            kind: String = "strategy_v2",
            eventId: Int = 0,
            title: String = "",
            notes: String = "",
        ): JSONObject = JSONObject(
            extModule().callAttr(
                "encode_recorded_route_share_json",
                city, track, eventsJson, kind, eventId, title, notes,
            ).toString(),
        )

        fun encodeRecordedRouteShareAsync(
            city: String,
            track: String,
            eventsJson: String,
            kind: String = "strategy_v2",
            eventId: Int = 0,
            title: String = "",
            notes: String = "",
            done: (JSONObject?) -> Unit,
        ) {
            configIo.execute {
                val result = runCatching {
                    encodeRecordedRouteShare(city, track, eventsJson, kind, eventId, title, notes)
                }
                done(result.getOrNull())
            }
        }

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
