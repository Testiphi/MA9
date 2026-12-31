package com.ma9.host.overlay

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.res.Configuration
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.hardware.display.DisplayManager
import android.hardware.input.InputManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.ContextThemeWrapper
import android.view.Display
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.view.inputmethod.InputMethodManager
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.core.view.doOnPreDraw
import com.ma9.host.BuildConfig
import com.ma9.host.Ma9Application
import com.ma9.host.capture.PrimaryDisplayReader
import com.ma9.host.input.Ma9AccessibilityService
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.HostRunState
import com.ma9.host.runtime.InputChannelSuspendController
import com.ma9.host.runtime.QueueRunPolicy
import com.ma9.host.ui.MainActivity
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.service.Ma9ForegroundService
import org.json.JSONObject
import kotlin.math.abs

internal data class FuelCooldown(val hud: String, val detail: String) {
    companion object {
        fun at(name: String, count: Int, remainingMs: Long): FuelCooldown? {
            if (remainingMs <= 0 || count <= 0) return null
            val seconds = (remainingMs + 999L) / 1000L
            val clock = String.format(java.util.Locale.ROOT, "%02d:%02d", seconds / 60, seconds % 60)
            return FuelCooldown("等回油 $clock", "等待自然回油后自动续刷：$name（$clock 后唤醒，待续刷 $count 项）")
        }
    }
}

internal fun overlayFontScale(scale: Float) = scale.coerceIn(0.85f, 1.15f)

// Android 12+ checks the window's opacity even when every child is transparent.
internal class OverlayWindowInput(stealth: Boolean, expanded: Boolean, focusableForIme: Boolean) {
    private val hidden = stealth && !expanded
    val flags = OverlayWindowTouchPolicy.windowFlags(focusableForIme, hidden)
    val alpha = if (hidden) 0f else 1f
}

/**
 * MA9 Floating Console:
 *   1. Edge-snapping 40dp Dock Ball (unobtrusive translucent orb with semantic status ring)
 *   2. Non-interactive action banner, masked separately from the touchable overlay.
 *   3. Expanded 5-tab Modern Console (Tasks / Stats / Logs / Tools / Settings) with single primary CTA,
 *      live navigation & daily telemetry, clipboard JSON config codec, and mobile hangup protection.
 *
 * Keeps 100% public API compatibility with Ma9ForegroundService.
 */
class FloatingOverlayController(
    private val context: Context,
    private val callbacks: HostCallbacks,
) {
    interface HostCallbacks {
        fun onRunSingleTask(taskId: String, params: JSONObject)
        fun onRunQueue(items: List<OverlayConfigStore.QueuedTask>)
        fun onPauseOrResume()
        fun onInspectionClosed()
        fun finishCycleAction(): (() -> Unit)?
        fun onRestartLast()
        fun onClearLogs()
        fun onOpenMainActivity()
        fun onShutdownService()
        fun onLoadWebhook(callback: (JSONObject?) -> Unit)
        fun onSaveWebhook(url: String, secret: String, callback: (Boolean, String) -> Unit)
        fun onLoadRouteShareStatus(callback: (JSONObject?) -> Unit) {}
        fun onResetRouteShare(callback: (Boolean, String, JSONObject?) -> Unit) {}
        fun getCaptureSummary(): String
        fun isProjectionReady(): Boolean
        fun buildDiagnosticSummary(): String
        fun buildCompactDiagnosticCode(): String = ""
        fun onExportDiagnosticBundle(callback: (Boolean, String) -> Unit) {}
        fun onQueueConfigChanged() {}
    }

    private enum class OverlayMode { BALL, EXPANDED, RACE_PEEK }

    companion object {

        @Volatile
        private var activeInstance: FloatingOverlayController? = null

        internal fun onRulesUpdated() {
            val controller = activeInstance ?: return
            controller.mainHandler.post {
                if (activeInstance !== controller) return@post
                controller.consoleTabs?.refreshSeasonCards()
                controller.callbacks.onQueueConfigChanged()
            }
        }

        internal fun recordFromActivity(): Boolean = runRouteFromActivity(null)

        internal fun runRouteFromActivity(options: JSONObject?): Boolean {
            val controller = activeInstance ?: return false
            if (!controller.callbacks.isProjectionReady() || !controller.allowLaunch()) return false
            controller.mainHandler.post {
                if (activeInstance !== controller) return@post
                if (options == null) controller.callbacks.onRunSingleTask("human_record", JSONObject())
                else controller.callbacks.onRunSingleTask("route_test", options)
            }
            return true
        }

        internal fun runTotals() = activeInstance?.let {
            it.finalTotals ?: it.info.totals(EmergencyStopBus.totalSuspendedMillis())
        }

        /** Controlled direct-cycle trigger from MainActivity while the overlay session is active. */
        internal fun dispatchInteractiveBasicCycle(params: JSONObject): Boolean {
            val controller = activeInstance ?: return false
            if (!controller.callbacks.isProjectionReady()) return false
            val copy = JSONObject(params.toString())
            controller.mainHandler.post {
                if (activeInstance === controller && controller.callbacks.isProjectionReady()) {
                    if (controller.allowLaunch()) controller.callbacks.onRunSingleTask("basic_cycle", copy)
                }
            }
            return true
        }
    }

    private val themedContext = ContextThemeWrapper(
        context.createConfigurationContext(Configuration().apply {
            fontScale = overlayFontScale(context.resources.configuration.fontScale)
        }),
        androidx.appcompat.R.style.Theme_AppCompat_NoActionBar,
    )
    private val windowManager = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager
    private val displayManager = context.getSystemService(Context.DISPLAY_SERVICE) as DisplayManager
    private val primaryDisplayReader = PrimaryDisplayReader(context)
    private val mainHandler = Handler(Looper.getMainLooper())
    private val config = OverlayConfigStore(context)
    private val prefs = OverlayPrefs(context)
    private val stats = OverlayStatsTracker(context, prefs)
    private val hangupGuard = OverlayHangupGuard(context, prefs) { levelPct, thresholdPct ->
        mainHandler.post {
            val msg = "电量 ${levelPct}% 已达低电保护阈值（${thresholdPct}%），已触发安全停机"
            Toast.makeText(context, msg, Toast.LENGTH_LONG).show()
            appendLogLine("[电量保护] $msg")
        }
    }

    @Volatile
    private var rootFrame: FrameLayout? = null
    internal val hostDisplayId get() = rootFrame?.display?.displayId
    private var layoutParams: WindowManager.LayoutParams? = null
    private var dockBall: DockBallView? = null
    private var recoveryHint: String? = null
    private var recordingHint: String? = null
    private var recordingTap: (() -> Unit)? = null
    private val ballHint get() = recoveryHint ?: recordingHint

    internal fun recordingStatus(label: String?, tap: (() -> Unit)? = null) {
        mainHandler.post {
            recordingHint = label
            recordingTap = tap
            renderAllStates()
        }
    }

    private var recoveryView: TextView? = null
    private var fuelHud: String? = null
    private val banner = ActionBanner()
    private var bannerView: LinearLayout? = null
    private var info = RunInfo()
    private var finalTotals: String? = "+0 · 测算中 · 00:00"
    private var stage = "准备中"
    private var track = "竞速中"
    private var action = "行驶"
    private var percent = 0
    private var bannerDisplay: OverlayDisplayGeometry.DisplayBounds? = null
    @Volatile private var bannerBounds: IntArray? = null
    private val bannerTimeout = Runnable { hideActionBanner(reset = false) }
    private var peekCard: View? = null
    private var inspectHint: TextView? = null
    private var expandedContainer: LinearLayout? = null
    private var consoleTabs: OverlayConsoleTabs? = null

    // Expanded chrome views
    private var headerStatePill: TextView? = null
    private var stopHint: TextView? = null
    private var headerChannelChip: TextView? = null
    private var footerTickerText: TextView? = null
    private var footerSecondarySlot: LinearLayout? = null
    private var footerPrimarySlot: LinearLayout? = null

    private data class NavTabHolder(
        val container: LinearLayout,
        val indicator: View?,
        val iconView: ImageView,
        val labelView: TextView,
    )

    private val navTabViews = mutableMapOf<OverlayConsoleTabs.ConsoleTab, NavTabHolder>()
    private val tabRoots = mutableMapOf<OverlayConsoleTabs.ConsoleTab, View>()

    // Runtime UI state
    @Volatile
    private var mode: OverlayMode = OverlayMode.BALL
    private var activeTab: OverlayConsoleTabs.ConsoleTab = OverlayConsoleTabs.ConsoleTab.TASKS
    private var isFocusableForIme: Boolean = false
    @Volatile
    private var hiddenForDialog: Boolean = false
    @Volatile
    private var captureStealth: Boolean = false
    private var builtForLandscape: Boolean = true
    private var builtForCompactChrome: Boolean = false
    private var lastExpandedWidth: Int = 0
    private var lastExpandedHeight: Int = 0
    private var lastDisplay: OverlayDisplayGeometry.DisplayBounds? = null
    private var displayListenerRegistered: Boolean = false

    private val displaySettleRunnable = Runnable { syncDisplayGeometryIfChanged() }
    private val displayListener = object : DisplayManager.DisplayListener {
        override fun onDisplayAdded(displayId: Int) = Unit
        override fun onDisplayRemoved(displayId: Int) = Unit
        override fun onDisplayChanged(displayId: Int) {
            if (displayId != Display.DEFAULT_DISPLAY) return
            syncDisplayGeometryIfChanged()
            mainHandler.removeCallbacks(displaySettleRunnable)
            mainHandler.postDelayed(displaySettleRunnable, 180L)
        }
    }

    private var currentState: HostRunState = HostRunState.IDLE
    private var currentDetail: String = "就绪（点击 MA9 展开控制台）"
    private var canRestart: Boolean = false
    private var queueIndex: Int = 0
    private var queueTotal: Int = 0
    private val startGuard = OverlayStartGuard()

    @Volatile private var raceInFlight = false
    private var inspecting = false
    private var touchingPanel = false
    private val collapseTimer = Runnable {
        if (mode == OverlayMode.RACE_PEEK) collapse()
        else if (inspecting && isExpanded) {
            if (touchingPanel || isEditingText()) resetInspectionTimer() else collapse()
        }
    }

    private fun isEditingText(): Boolean {
        if (!isFocusableForIme) return false
        val root = rootFrame ?: return false
        if (Build.VERSION.SDK_INT >= 30) {
            val visible = root.rootWindowInsets?.isVisible(android.view.WindowInsets.Type.ime())
            if (visible != null) return visible
        }
        return root.findFocus()?.onCheckIsTextEditor() == true
    }

    private fun resetInspectionTimer() {
        if (!inspecting) return
        mainHandler.removeCallbacks(collapseTimer)
        mainHandler.postDelayed(collapseTimer, OverlayInteraction.INSPECT_HOLD.timeoutMs)
    }

    private fun clearInspection() {
        inspecting = false
        touchingPanel = false
        mainHandler.removeCallbacks(collapseTimer)
    }

    private fun openConsole() {
        if (rootFrame == null || isExpanded) return
        when (OverlayInteraction.forOpen(EmergencyStopBus.currentState(), raceInFlight)) {
            OverlayInteraction.RACE_PEEK -> {
                setMode(OverlayMode.RACE_PEEK)
                return
            }
            OverlayInteraction.INSPECT_HOLD -> {
                if (!EmergencyStopBus.pause("overlay_inspect_hold")) return
                inspecting = true
                resetInspectionTimer()
            }
            OverlayInteraction.CONSOLE -> Unit
        }
        setMode(OverlayMode.EXPANDED)
    }

    private fun collapse() {
        val resume = inspecting && EmergencyStopBus.currentState() == HostRunState.PAUSED
        clearInspection()
        setMode(OverlayMode.BALL)
        if (resume) callbacks.onInspectionClosed()
    }

    internal fun setRaceInFlight(inFlight: Boolean) {
        if (raceInFlight == inFlight) return
        raceInFlight = inFlight
        val change: () -> Unit = {
            if (inFlight) {
                info.races++
                percent = 0
                track = "竞速中"
                action = "行驶"
            }
            if (prefs.infoMode == 0) renderInfo() else hideActionBanner()
            when {
                raceInFlight && isExpanded -> collapse()
                !raceInFlight && mode == OverlayMode.RACE_PEEK -> collapse()
            }
        }
        // Let the lower-left mask leave the compositor before reading settlement coins.
        if (!inFlight && bannerBounds != null && EmergencyStopBus.currentState() == HostRunState.RUNNING)
            compose(change)
        else mainHandler.post { change() }
    }

    // Reserve before waking the worker or enqueuing UI work.
    private fun compose(change: () -> Unit = {}) {
        val ticket = EmergencyStopBus.beginComposition()
        mainHandler.post {
            change()
            val root = rootFrame
            if (root == null || !root.isAttachedToWindow || root.visibility != View.VISIBLE) {
                EmergencyStopBus.commitComposition(ticket)
            } else {
                // Post from pre-draw so even a deferred measure/layout finishes before the 220 ms starts.
                root.doOnPreDraw {
                    mainHandler.post { EmergencyStopBus.commitComposition(ticket) }
                }
                root.invalidate()
            }
        }
    }

    internal fun prepareRun() = stealthControl.prepareRun {
        if (!inspecting || EmergencyStopBus.currentState() != HostRunState.PAUSED) {
            clearInspection()
            setMode(OverlayMode.BALL)
        }
    }

    internal fun captureGeometryChanged() = compose {
        primaryDisplayReader.resetCachedWindowManager()
        syncDisplayGeometryIfChanged()
    }

    internal fun allowLaunch(): Boolean {
        if (startGuard.allowLaunch()) return true
        Toast.makeText(context, "刚结束运行，防误触保护中", Toast.LENGTH_SHORT).show()
        return false
    }

    private var panelX: Int = 0
    private var panelY: Int = 0

    private val displayLogs = ArrayDeque<String>()
    private val restoreDialogRunnable = Runnable { restoreAfterDialog() }
    private val elapsedTickRunnable = object : Runnable {
        override fun run() {
            if (rootFrame == null || currentState != HostRunState.RUNNING) return
            if (mode == OverlayMode.EXPANDED && activeTab == OverlayConsoleTabs.ConsoleTab.TASKS) {
                if (!isFocusableForIme) consoleTabs?.refreshTasksUi()
            }
            if (prefs.infoMode == 0) renderInfo()
            mainHandler.postDelayed(this, 1000L)
        }
    }

    private val isExpanded: Boolean
        get() = mode == OverlayMode.EXPANDED

    fun isShowing(): Boolean = rootFrame != null

    // Published on the UI thread. Unlike the interactive root, this uses [left, top, right, bottom].
    fun getActionBannerBoundsInDisplay(): IntArray? = bannerBounds?.copyOf()

    internal fun beginTelemetry(label: String, total: Int) {
        info = RunInfo(label, total)
        finalTotals = null
        stage = "准备中"
    }

    internal fun telemetryTask(label: String, count: Int) {
        mainHandler.post { info.task(label, count) }
    }
    internal fun raceTrack(name: String) { mainHandler.post { track = name.ifBlank { "竞速中" }; if (prefs.infoMode == 0) renderInfo() } }
    internal fun hudProgress(value: Int) {
        mainHandler.post {
            if (raceInFlight && value in (percent + 1)..100) {
                val leaving = percent < 97 && value >= 97
                percent = value
                if (prefs.infoMode == 0 || leaving && bannerBounds != null) renderInfo()
            }
        }
    }
    internal fun raceAction(value: Int, op: String) {
        mainHandler.post {
            action = when (op) {
                "swipe_left" -> "左滑"
                "swipe_right" -> "右滑"
                "hold_drift" -> "漂移"
                "double_tap_360" -> "旋转"
                "tap" -> "点按"
                else -> "氮气"
            }
        }
        hudProgress(value)
    }

    fun showActionBanner(message: String) {
        mainHandler.post {
            if (fuelHud != null || !banner.accept(message, currentState, isExpanded)) return@post
            stage = RunInfo.stage(message)
            renderInfo()
            if (prefs.infoMode == 1) {
                mainHandler.removeCallbacks(bannerTimeout)
                mainHandler.postDelayed(bannerTimeout, ActionBanner.DURATION_MS)
            }
        }
    }

    private fun renderInfo() {
        val compact = prefs.infoMode == 0
        if (rootFrame == null || hiddenForDialog || captureStealth || isExpanded ||
            currentState != HostRunState.RUNNING || prefs.infoMode == 2) return hideActionBanner()
        val view = bannerView ?: LinearLayout(themedContext).apply {
            orientation = LinearLayout.VERTICAL
            background = android.graphics.drawable.GradientDrawable().apply {
                setColor(OverlayTheme.color("#CC141820"))
                setStroke(1, OverlayTheme.color("#50677382"))
                cornerRadius = dp(5f).toFloat()
            }
            importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
            fun line() = TextView(themedContext).apply {
                typeface = Typeface.MONOSPACE
                maxLines = 1
                ellipsize = android.text.TextUtils.TruncateAt.END
                includeFontPadding = false
                gravity = Gravity.CENTER
                setTextColor(OverlayTheme.color("#FFF1F3F5"))
                setAutoSizeTextTypeUniformWithConfiguration(4, 12, 1, android.util.TypedValue.COMPLEX_UNIT_DIP)
            }
            addView(line(), LinearLayout.LayoutParams(-1, 0, 1f))
            addView(View(themedContext).apply {
                setBackgroundColor(OverlayTheme.color("#FF9FB8B6"))
                pivotX = 0f
            }, LinearLayout.LayoutParams(-1, dp(2f)))
            addView(line(), LinearLayout.LayoutParams(-1, 0, 1f))
        }
        val race = fuelHud == null && OverlayDisplayGeometry.driving(raceInFlight, percent)
        val paused = EmergencyStopBus.totalSuspendedMillis()
        val round = info.round()
        (view.getChildAt(0) as TextView).text = fuelHud ?: if (!compact) stage.ifBlank { round } else if (race) "$track  $percent%"
            else listOf(round, stage.ifBlank { info.mode }, info.hourly(paused)).joinToString(" · ")
        view.getChildAt(1).apply {
            visibility = if (compact && race) View.VISIBLE else View.GONE
            scaleX = percent / 100f
        }
        (view.getChildAt(2) as TextView).apply {
            visibility = if (compact && race) View.VISIBLE else View.GONE
            if (race) text = "$round·$action · ${info.totals(paused)}"
        }
        placeActionBanner(view, readDisplayBounds())
    }

    private fun placeActionBanner(view: LinearLayout, display: OverlayDisplayGeometry.DisplayBounds): Boolean {
        val rect = OverlayDisplayGeometry.telemetry(display, OverlayDisplayGeometry.driving(raceInFlight, percent))
        if (!rect.isLandscape || rect.width <= 0 || rect.height <= 0) {
            hideActionBanner()
            return false
        }
        val lp = WindowManager.LayoutParams(
            rect.width, rect.height, WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            OverlayWindowTouchPolicy.BANNER_FLAGS,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.LEFT
            x = rect.x
            y = rect.y
            // Android 12+ checks window opacity, independently of the drawable's alpha.
            val limit = if (Build.VERSION.SDK_INT >= 31) {
                context.getSystemService(InputManager::class.java).maximumObscuringOpacityForTouch
            } else 1f
            alpha = OverlayWindowTouchPolicy.bannerOpacity(limit)
            if (Build.VERSION.SDK_INT >= 30) setFitInsetsTypes(0)
            if (Build.VERSION.SDK_INT >= 28) {
                layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
            }
        }
        view.visibility = View.VISIBLE
        bannerBounds = intArrayOf(lp.x, lp.y, lp.x + lp.width, lp.y + lp.height)
        try {
            if (bannerView == null) windowManager.addView(view, lp)
            else if (bannerDisplay != display || (view.layoutParams as WindowManager.LayoutParams).let {
                    it.x != lp.x || it.y != lp.y || it.height != lp.height || it.width != lp.width
                }) windowManager.updateViewLayout(view, lp)
            bannerView = view
            bannerDisplay = display
        } catch (_: RuntimeException) {
            hideActionBanner()
            return false
        }
        // Some OEMs further inset the window. Publish the actual position before any text is drawn.
        view.doOnPreDraw {
            if (bannerView === view && view.visibility == View.VISIBLE &&
                bannerBounds?.contentEquals(intArrayOf(lp.x, lp.y, lp.x + lp.width, lp.y + lp.height)) == true) {
                val (x, y) = IntArray(2).also(view::getLocationOnScreen)
                if (x != lp.x || y != lp.y || view.width != rect.width || view.height != rect.height)
                    hideActionBanner()
                else bannerBounds = intArrayOf(x, y, x + view.width, y + view.height)
            }
        }
        return true
    }

    private fun hideActionBanner(reset: Boolean = true) {
        mainHandler.removeCallbacks(bannerTimeout)
        bannerView?.visibility = View.GONE
        bannerBounds = null
        if (reset) banner.reset()
    }

    private fun removeActionBanner() {
        hideActionBanner()
        bannerView?.let { runCatching { windowManager.removeViewImmediate(it) } }
        bannerView = null
        bannerDisplay = null
    }

    /**
     * Exact physical bounding box `[x, y, w, h]` of the active visible overlay view so on-device OCR
     * excludes the floating window's own labels without blocking stealth capture passes.
     */
    fun getOverlayBoundsInDisplay(): IntArray? {
        if (hiddenForDialog || (captureStealth && !isExpanded)) return null
        val view = when (mode) {
            OverlayMode.BALL -> dockBall?.root
            OverlayMode.RACE_PEEK -> peekCard
            OverlayMode.EXPANDED -> expandedContainer
        } ?: return null
        if (!view.isAttachedToWindow || view.visibility != View.VISIBLE) return null
        val w = view.width
        val h = view.height
        if (w <= 0 || h <= 0) return null
        val loc = IntArray(2).also { view.getLocationOnScreen(it) }
        return intArrayOf(loc[0], loc[1], w, h)
    }

    /**
     * Zero-flicker transparent stealth used during post-race settlement / pack reveal where
     * top-center banners span the upper band; keeps window VISIBLE so emergency stop stays alive.
     */
    private val stealthControl = OverlayCaptureStealth(::compose,
        schedule = { task, delay -> mainHandler.postDelayed(task, delay) },
        cancel = { mainHandler.removeCallbacks(it) },
    ) { stealth ->
        captureStealth = stealth
        bannerView?.alpha = if (stealth) 0f else 1f
        if (!stealth) rootFrame?.alpha = 1f
        if (stealth) hideActionBanner() else if (prefs.infoMode == 0 || fuelHud != null) renderInfo()
        if (stealth && mode == OverlayMode.RACE_PEEK) collapse()
        syncWindowInput()
    }

    fun isCaptureStealth() = captureStealth && !isExpanded

    internal fun canHideForFrame() = mode == OverlayMode.BALL && !hiddenForDialog

    internal fun restoreAfterFrame() {
        val restored = java.util.concurrent.CountDownLatch(1)
        mainHandler.post {
            try {
                stealthControl.restoreAfterFrame()
            } finally {
                restored.countDown()
            }
        }
        check(restored.await(2, java.util.concurrent.TimeUnit.SECONDS)) { "悬浮窗恢复超时" }
    }

    fun setCaptureStealth(stealth: Boolean) {
        stealthControl.setCaptureStealth(stealth && EmergencyStopBus.currentState() == HostRunState.RUNNING)
        // A pause can win the race between reading RUNNING and scheduling the lease.
        if (stealth && EmergencyStopBus.currentState() != HostRunState.RUNNING) stealthControl.setCaptureStealth(false)
    }

    /**
     * Trigger a visually imperceptible 1/255 alpha nudge on the attached overlay window so
     * SurfaceFlinger composites a fresh live VirtualDisplay frame on static 2D game screens.
     */
    fun nudgeCompositor() {
        mainHandler.post {
            val view = rootFrame ?: return@post
            if (!view.isAttachedToWindow || hiddenForDialog) return@post
            val current = view.alpha
            if (current <= 0.05f) return@post
            view.alpha = if (current >= 0.998f) 0.994f else 1.0f
            layoutParams?.let { runCatching { windowManager.updateViewLayout(view, it) } }
            view.invalidate()
        }
    }

    fun show() {
        activeInstance = this
        mainHandler.post {
            if (rootFrame != null) return@post
            OverlayTheme.sync(context)
            // Ensure diagnostic tools are never left checked inside the daily automation queue
            config.setTaskChecked("latency_probe", false)
            config.setTaskChecked("screen_probe", false)

            val display = readDisplayBounds()
            lastDisplay = display

            val expandedRect = OverlayDisplayGeometry.computeExpandedRect(display, prefs.panelScale)
            builtForLandscape = expandedRect.isLandscape
            builtForCompactChrome = expandedRect.compactChrome
            lastExpandedWidth = expandedRect.width
            lastExpandedHeight = expandedRect.height
            panelX = expandedRect.x
            panelY = expandedRect.y

            val root = object : FrameLayout(themedContext) {
                override fun onConfigurationChanged(newConfig: Configuration) {
                    super.onConfigurationChanged(newConfig)
                    post(displaySettleRunnable)
                }

                override fun dispatchTouchEvent(event: MotionEvent): Boolean {
                    if (inspecting) {
                        touchingPanel = event.actionMasked != MotionEvent.ACTION_UP &&
                            event.actionMasked != MotionEvent.ACTION_CANCEL
                        resetInspectionTimer()
                    }
                    return super.dispatchTouchEvent(event)
                }

                override fun dispatchGenericMotionEvent(event: MotionEvent): Boolean {
                    if (event.actionMasked == MotionEvent.ACTION_SCROLL) resetInspectionTimer()
                    return super.dispatchGenericMotionEvent(event)
                }
            }
            val ball = DockBallView(
                context = themedContext,
                touchListener = createBallTouchListener(),
                onContinue = { if (Ma9ForegroundService.continueAvailable()) callbacks.onPauseOrResume() },
            )
            recoveryView = TextView(themedContext).apply {
                visibility = View.GONE
                textSize = 13f
                gravity = Gravity.CENTER
                setPadding(dp(10f), dp(6f), dp(10f), dp(6f))
                background = OverlayTheme.roundedBg(themedContext, OverlayTheme.STATE_PAUSED_SOFT, 15f)
                setTextColor(OverlayTheme.color(OverlayTheme.STATE_PAUSED_TEXT))
                setOnClickListener {
                    if (recoveryHint == null && recordingTap != null) {
                        recordingTap?.invoke()
                        return@setOnClickListener
                    }
                    when (recoveryHint) {
                        InputChannelSuspendController.PROJECTION_LOST -> {
                            temporarilyHideForDialog()
                            runCatching { MainActivity.reauthorize(context) }.onFailure { restoreAfterDialog() }
                        }
                        com.ma9.host.ui.OnboardingGuideHelper.FROZEN, QueueRunPolicy.GESTURES_BLOCKED -> runCatching {
                            context.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                        }
                        else -> openConsole()
                    }
                }
                ball.root.addView(this)
            }
            val tabs = createTabsController()
            consoleTabs = tabs
            val expanded = buildExpandedConsole(tabs, expandedRect.isLandscape, expandedRect.compactChrome)
            expanded.alpha = config.panelAlpha

            root.addView(ball.root)
            peekCard = buildRacePeek().also { root.addView(it) }
            root.addView(expanded, FrameLayout.LayoutParams(expandedRect.width, expandedRect.height))

            mode = OverlayMode.BALL
            expanded.visibility = View.GONE

            val input = OverlayWindowInput(captureStealth, expanded = false, focusableForIme = false)
            ball.root.alpha = input.alpha
            val lp = WindowManager.LayoutParams(
                WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                input.flags,
                PixelFormat.TRANSLUCENT,
            ).apply {
                alpha = input.alpha
                gravity = Gravity.TOP or Gravity.START
                applyBallLayout(this, ball, display)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    layoutInDisplayCutoutMode =
                        WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
                }
            }

            windowManager.addView(root, lp)
            rootFrame = root
            layoutParams = lp
            dockBall = ball
            expandedContainer = expanded
            isFocusableForIme = false
            if (!displayListenerRegistered) {
                runCatching { displayManager.registerDisplayListener(displayListener, mainHandler) }
                displayListenerRegistered = true
            }

            // Hydrate existing service logs
            displayLogs.clear()
            for (line in Ma9ForegroundService.getRecentLogs()) {
                displayLogs.addLast(line)
            }
            tabs.refreshTasksUi()
            tabs.refreshStatsUi()
            tabs.renderLogText()
            renderAllStates()
        }
    }

    fun toggleExpanded() {
        mainHandler.post {
            setExpanded(!isExpanded && mode != OverlayMode.RACE_PEEK)
        }
    }

    fun setExpanded(expand: Boolean) {
        mainHandler.post {
            if (expand) openConsole() else collapse()
        }
    }

    fun updateState(
        state: HostRunState,
        detail: String?,
        taskLabel: String,
        canRestart: Boolean,
        queueIndex: Int = 0,
        queueTotal: Int = 0,
        cooldownHud: String? = null,
    ) {
        startGuard.onStateChanged(state)
        mainHandler.post {
            // Ignore queued run updates overtaken by a pause or stop on another thread.
            if ((state == HostRunState.RUNNING || state == HostRunState.WAITING_INPUT || state == HostRunState.PAUSED) &&
                EmergencyStopBus.currentState() != state) return@post
            if (state == HostRunState.WAITING_INPUT && mode == OverlayMode.RACE_PEEK) setMode(OverlayMode.BALL)
            val previousHint = recoveryHint
            val captureHint = QueueRunPolicy.capturePauseHint(state)
            if (captureHint != null && captureStealth) setCaptureStealth(false)
            recoveryHint = captureHint ?: detail?.takeIf { it == InputChannelSuspendController.PROJECTION_LOST ||
                it == QueueRunPolicy.GESTURES_BLOCKED || it == com.ma9.host.ui.OnboardingGuideHelper.FROZEN ||
                it == InputChannelSuspendController.GAME_LOST }
            if (recoveryHint != null && previousHint != recoveryHint) {
                clearInspection()
                setMode(OverlayMode.BALL)
            }
            val prevState = currentState
            currentState = state
            if (fuelHud != null && cooldownHud == null) {
                stage = "准备中"
                hideActionBanner()
            }
            fuelHud = cooldownHud
            if (fuelHud != null) mainHandler.removeCallbacks(bannerTimeout)
            (captureHint ?: detail)?.let {
                currentDetail = it
                updateFooterTicker(it)
            }
            this.canRestart = canRestart
            this.queueIndex = queueIndex
            this.queueTotal = queueTotal

            stats.onActiveTaskChanged(
                taskLabel,
                state == HostRunState.RUNNING ||
                    state == HostRunState.PAUSED ||
                    state == HostRunState.WAITING_INPUT,
            )
            hangupGuard.onRunStateChanged(state)

            mainHandler.removeCallbacks(elapsedTickRunnable)
            if (state == HostRunState.RUNNING) {
                mainHandler.postDelayed(elapsedTickRunnable, 1000L)
            }

            if (state != HostRunState.PAUSED && inspecting) clearInspection()
            if (state == HostRunState.RUNNING && prevState != HostRunState.RUNNING) {
                setMode(OverlayMode.BALL)
            }
            if (state == HostRunState.STOPPED || state == HostRunState.IDLE) {
                if (finalTotals == null) finalTotals = info.totals(EmergencyStopBus.totalSuspendedMillis())
                raceInFlight = false
                hideActionBanner()
                if (mode != OverlayMode.BALL && prevState != HostRunState.IDLE && prevState != HostRunState.STOPPED) {
                    collapse()
                }
            }
            if (state != HostRunState.RUNNING) hideActionBanner() else if (prefs.infoMode == 0 || fuelHud != null) renderInfo()
            applyWindowBrightness()
            renderAllStates()
        }
    }

    fun updateStatusLine(message: String) {
        mainHandler.post {
            currentDetail = message
            updateFooterTicker(message)
        }
    }

    fun recordLootProgress(rounds: Int, coins: Int, rate: Int) {
        mainHandler.post {
            if (rounds <= 0 || coins < 0 || coins > 20000L * rounds || rate < 0) return@post
            settle(coins.toLong())
            stats.recordLootProgress(rounds, coins, info.smoothedHourlyRate.toInt())
            if (isExpanded && activeTab == OverlayConsoleTabs.ConsoleTab.STATS) consoleTabs?.refreshStatsUi()
        }
    }

    fun recordLootComplete() {
        mainHandler.post { stats.recordLootComplete() }
    }

    private fun settle(delta: Long) {
        info.settle(delta, EmergencyStopBus.totalSuspendedMillis())
        if (delta > 0 && prefs.infoMode == 0) renderInfo()
    }

    // One engine receipt can deliver several rounds together. They share one elapsed-time anchor.
    fun recordResults(taskId: String, reports: List<JSONObject>, cardId: String = taskId) {
        mainHandler.post {
            var delta = 0L
            for (report in reports) {
                val session = report.opt("session") as? String ?: continue
                if (session.isBlank() || !info.sessions.add("$taskId:$session")) continue
                if (taskId == "daily_events" || taskId == "season_events") {
                    val settlement = report.optJSONObject("settlement") ?: continue
                    val coins = if (taskId == "daily_events" && settlement.opt("coins_known") == false &&
                        settlement.has("coins") && settlement.isNull("coins")) null else settlement.opt("coins") as? Int ?: continue
                    val used = settlement.opt("tickets_used") as? Int ?: continue
                    if (used !in 0..2 || (coins ?: 0) < 0) continue
                    stats.recordTicketResult(taskId, session, coins, used, cardId)
                    delta += coins ?: 0
                } else {
                    val result = report.optJSONObject("stats")
                    val coins = if (taskId == "multiplayer") result?.opt("coins_earned") as? Int ?: continue else 0
                    if (coins < 0) continue
                    stats.recordCompetitiveResult(taskId, session, coins, result?.opt("rating_delta") as? Int)
                    delta += coins
                }
            }
            settle(delta)
            if (isExpanded && activeTab == OverlayConsoleTabs.ConsoleTab.STATS) consoleTabs?.refreshStatsUi()
        }
    }

    fun appendLogLine(line: String) {
        mainHandler.post {
            displayLogs.addLast(line)
            while (displayLogs.size > 150) {
                displayLogs.removeFirst()
            }
            stats.onLogLine(line)
            if (fuelHud == null) updateFooterTicker(line)
            if (isExpanded) {
                when (activeTab) {
                    OverlayConsoleTabs.ConsoleTab.LOGS -> consoleTabs?.renderLogText()
                    OverlayConsoleTabs.ConsoleTab.STATS -> consoleTabs?.refreshStatsUi()
                    OverlayConsoleTabs.ConsoleTab.TASKS -> if (!isFocusableForIme) consoleTabs?.refreshTasksUi()
                    else -> Unit
                }
            }
        }
    }

    fun clearLogDisplay() {
        mainHandler.post {
            displayLogs.clear()
            consoleTabs?.renderLogText()
            updateFooterTicker("日志已清空")
        }
    }

    fun refreshEnvironmentBadges() {
        mainHandler.post {
            refreshEnvironmentViews()
            if (currentState == HostRunState.WAITING_INPUT) renderAllStates()
            if (isExpanded) {
                when (activeTab) {
                    OverlayConsoleTabs.ConsoleTab.TASKS -> if (!isFocusableForIme) consoleTabs?.refreshTasksUi()
                    OverlayConsoleTabs.ConsoleTab.STATS -> consoleTabs?.refreshStatsUi()
                    else -> Unit
                }
            }
        }
    }

    fun temporarilyHideForDialog(timeoutMs: Long = 10_000L) {
        mainHandler.post {
            val view = rootFrame ?: return@post
            setImeFocusable(false)
            hideActionBanner()
            hiddenForDialog = true
            view.visibility = View.GONE
            if (EmergencyStopBus.currentState() == HostRunState.RUNNING) captureGeometryChanged()
            mainHandler.removeCallbacks(restoreDialogRunnable)
            mainHandler.postDelayed(restoreDialogRunnable, timeoutMs)
        }
    }

    fun restoreAfterDialog() {
        mainHandler.post {
            if (!hiddenForDialog) return@post
            hiddenForDialog = false
            mainHandler.removeCallbacks(restoreDialogRunnable)
            rootFrame?.visibility = View.VISIBLE
            if (EmergencyStopBus.currentState() == HostRunState.RUNNING) captureGeometryChanged()
            refreshEnvironmentViews()
        }
    }

    fun refreshTheme() {
        mainHandler.post {
            OverlayTheme.sync(context)
            if (rootFrame == null) return@post
            val wasExpanded = isExpanded
            val prevTab = activeTab
            dismiss()
            show()
            mainHandler.post {
                if (EmergencyStopBus.currentState() == HostRunState.RUNNING) captureGeometryChanged()
                if (wasExpanded) {
                    openConsole()
                    resetInspectionTimer()
                    selectTab(prevTab)
                }
            }
        }
    }

    fun destroy() = dismiss()

    fun dismiss() {
        if (activeInstance === this) activeInstance = null
        mainHandler.post {
            if (activeInstance === this) activeInstance = null
            removeActionBanner()
            mainHandler.removeCallbacks(restoreDialogRunnable)
            mainHandler.removeCallbacks(collapseTimer)
            mainHandler.removeCallbacks(elapsedTickRunnable)
            mainHandler.removeCallbacks(displaySettleRunnable)
            if (displayListenerRegistered) {
                runCatching { displayManager.unregisterDisplayListener(displayListener) }
                displayListenerRegistered = false
            }
            primaryDisplayReader.resetCachedWindowManager()
            hangupGuard.stopMonitoring()
            captureStealth = false
            stealthControl.onDismiss()
            val view = rootFrame ?: return@post
            hiddenForDialog = false
            peekCard = null
            setImeFocusable(false)
            layoutParams?.let { lp ->
                lp.screenBrightness = WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
                runCatching { windowManager.updateViewLayout(view, lp) }
            }
            runCatching { windowManager.removeView(view) }
            rootFrame = null
            layoutParams = null
            dockBall = null
            recoveryView = null
            expandedContainer = null
            consoleTabs = null
            navTabViews.clear()
            tabRoots.clear()
            mode = OverlayMode.BALL
        }
    }

    // -------------------------------------------------------------------------
    // 3-State Transitions & Live Primary-Display Geometry
    // -------------------------------------------------------------------------
    private fun readDisplayBounds(): OverlayDisplayGeometry.DisplayBounds =
        OverlayDisplayGeometry.fromResolved(primaryDisplayReader.readResolvedGeometryOrFallback())

    private fun syncDisplayGeometryIfChanged() {
        val root = rootFrame ?: return
        val lp = layoutParams ?: return
        val display = readDisplayBounds()
        if (display == lastDisplay) return
        lastDisplay = display

        if (EmergencyStopBus.currentState() == HostRunState.RUNNING) compose()
        bannerView?.takeIf { it.visibility == View.VISIBLE }?.let { placeActionBanner(it, display) }
        when (mode) {
            OverlayMode.RACE_PEEK -> {
                val rect = OverlayDisplayGeometry.racePeek(display) ?: return collapse()
                lp.x = rect.x
                lp.y = rect.y
                lp.width = rect.width
                lp.height = rect.height
                runCatching { windowManager.updateViewLayout(root, lp) }.onFailure { collapse() }
            }
            OverlayMode.BALL -> {
                applyBallLayout(lp, dockBall ?: return, display)
                runCatching { windowManager.updateViewLayout(root, lp) }
            }

            OverlayMode.EXPANDED -> {
                setImeFocusable(false)
                val rect = OverlayDisplayGeometry.computeExpandedRect(display, prefs.panelScale)
                panelX = rect.x
                panelY = rect.y
                val needsRebuild = rect.isLandscape != builtForLandscape ||
                    rect.compactChrome != builtForCompactChrome ||
                    rect.width != lastExpandedWidth ||
                    rect.height != lastExpandedHeight
                if (needsRebuild) {
                    rebuildExpandedForGeometry(root, rect, visible = true)
                } else {
                    expandedContainer?.layoutParams = FrameLayout.LayoutParams(rect.width, rect.height)
                }
                lp.width = rect.width
                lp.height = rect.height
                lp.x = panelX
                lp.y = panelY
                runCatching { windowManager.updateViewLayout(root, lp) }
                refreshActiveTab()
                renderAllStates()
            }
        }
    }

    private fun setMode(nextMode: OverlayMode) {
        val root = rootFrame ?: return
        val lp = layoutParams ?: return
        val ball = dockBall ?: return
        val expanded = expandedContainer ?: return

        if (nextMode == mode && mode == OverlayMode.BALL) {
            syncDisplayGeometryIfChanged()
            applyWindowBrightness()
            return
        }
        val display = readDisplayBounds()
        lastDisplay = display

        val expandedRect = OverlayDisplayGeometry.computeExpandedRect(display, prefs.panelScale)
        if (nextMode == OverlayMode.EXPANDED && (
                expandedRect.isLandscape != builtForLandscape ||
                    expandedRect.compactChrome != builtForCompactChrome ||
                    expandedRect.width != lastExpandedWidth ||
                    expandedRect.height != lastExpandedHeight
                )
        ) {
            rebuildExpandedForGeometry(root, expandedRect, visible = (nextMode == mode))
        }
        val activeExpanded = expandedContainer ?: expanded

        if (nextMode == mode) {
            if (nextMode == OverlayMode.EXPANDED) {
                panelX = expandedRect.x
                panelY = expandedRect.y
                activeExpanded.layoutParams = FrameLayout.LayoutParams(expandedRect.width, expandedRect.height)
                lp.width = expandedRect.width
                lp.height = expandedRect.height
                lp.x = panelX
                lp.y = panelY
                runCatching { windowManager.updateViewLayout(root, lp) }
                refreshActiveTab()
                renderAllStates()
            }
            applyWindowBrightness()
            return
        }

        val peek = if (nextMode == OverlayMode.RACE_PEEK) OverlayDisplayGeometry.racePeek(display) ?: return else null
        if (mode == OverlayMode.RACE_PEEK) mainHandler.removeCallbacks(collapseTimer)
        peekCard?.visibility = if (peek != null) View.VISIBLE else View.GONE

        // Save outgoing position before switching mode
        if (mode == OverlayMode.EXPANDED) {
            panelX = lp.x
            panelY = lp.y
        }

        if (nextMode != OverlayMode.EXPANDED) consoleTabs?.closePicker()
        setImeFocusable(false)
        lp.gravity = Gravity.TOP or Gravity.LEFT
        mode = nextMode
        if (isExpanded) hideActionBanner()

        when (nextMode) {
            OverlayMode.RACE_PEEK -> {
                checkNotNull(peek)
                activeExpanded.visibility = View.GONE
                ball.root.visibility = View.GONE
                lp.x = peek.x
                lp.y = peek.y
                lp.width = peek.width
                lp.height = peek.height
                mainHandler.postDelayed(collapseTimer, OverlayInteraction.RACE_PEEK.timeoutMs)
            }
            OverlayMode.EXPANDED -> {
                panelX = expandedRect.x
                panelY = expandedRect.y
                activeExpanded.layoutParams = FrameLayout.LayoutParams(expandedRect.width, expandedRect.height)
                activeExpanded.alpha = config.panelAlpha
                ball.root.visibility = View.GONE
                activeExpanded.visibility = View.VISIBLE
                lp.width = expandedRect.width
                lp.height = expandedRect.height
                lp.x = panelX
                lp.y = panelY
                refreshActiveTab()
                refreshEnvironmentViews()
            }

            OverlayMode.BALL -> {
                activeExpanded.visibility = View.GONE
                ball.root.visibility = View.VISIBLE
                applyBallLayout(lp, ball, display)
                if (fuelHud != null) renderInfo()
            }
        }

        lp.screenBrightness = hangupGuard.desiredWindowBrightness(currentState, isExpanded)
        syncWindowInput()
        renderAllStates()
    }

    private fun buildRacePeek(): View = LinearLayout(themedContext).apply {
        visibility = View.GONE
        orientation = LinearLayout.HORIZONTAL
        background = OverlayTheme.roundedBg(themedContext, OverlayTheme.BG_CONSOLE, 10f)
        fun button(label: String, color: String, click: () -> Unit) {
            addView(TextView(themedContext).apply {
                text = label
                textSize = 13f
                gravity = Gravity.CENTER
                setTextColor(OverlayTheme.color("#FFFFFFFF"))
                background = OverlayTheme.roundedBg(themedContext, color, 8f)
                setOnClickListener { click() }
            }, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 1f))
        }
        button("急停", OverlayTheme.STATE_STOPPED, ::triggerStopFromOverlay)
        button("收起", OverlayTheme.BTN_SECONDARY, ::collapse)
    }

    private fun rebuildExpandedForGeometry(
        root: FrameLayout,
        rect: OverlayDisplayGeometry.PanelRect,
        visible: Boolean,
    ) {
        builtForLandscape = rect.isLandscape
        builtForCompactChrome = rect.compactChrome
        lastExpandedWidth = rect.width
        lastExpandedHeight = rect.height
        expandedContainer?.let { root.removeView(it) }
        val tabs = consoleTabs ?: createTabsController().also { consoleTabs = it }
        val fresh = buildExpandedConsole(tabs, rect.isLandscape, rect.compactChrome)
        fresh.alpha = config.panelAlpha
        fresh.visibility = if (visible) View.VISIBLE else View.GONE
        root.addView(fresh, FrameLayout.LayoutParams(rect.width, rect.height))
        expandedContainer = fresh
    }

    private fun applyWindowBrightness() {
        val root = rootFrame ?: return
        val lp = layoutParams ?: return
        val target = hangupGuard.desiredWindowBrightness(currentState, isExpanded)
        if (lp.screenBrightness != target) {
            lp.screenBrightness = target
            runCatching { windowManager.updateViewLayout(root, lp) }
        }
    }

    private fun applyBallLayout(
        lp: WindowManager.LayoutParams,
        ball: DockBallView,
        display: OverlayDisplayGeometry.DisplayBounds,
    ) {
        val rect = OverlayDisplayGeometry.computeBallRect(display, prefs.ballOnRightEdge, prefs.ballYRatio)
        ball.resize(display, rect.width, recoveryHint == null && currentState == HostRunState.WAITING_INPUT &&
            Ma9ForegroundService.continueAvailable())
        recoveryView?.apply {
            visibility = if (ballHint == null) View.GONE else View.VISIBLE
            text = ballHint
            val recording = recordingHint != null && recoveryHint == null
            background = OverlayTheme.roundedBg(context,
                if (recording) OverlayTheme.ACCENT_SKY_SOFT else OverlayTheme.STATE_PAUSED_SOFT, 15f)
            setTextColor(OverlayTheme.color(if (recording) OverlayTheme.ACCENT_SKY else OverlayTheme.STATE_PAUSED_TEXT))
            if (ballHint != null) {
                maxWidth = minOf(dp(300f), display.widthPx - rect.width - display.safeLeft - display.safeRight)
                minHeight = rect.width
                measure(0, 0)
                layoutParams = FrameLayout.LayoutParams(measuredWidth, measuredHeight).apply { marginStart = rect.width }
                ball.root.layoutParams = FrameLayout.LayoutParams(rect.width + measuredWidth, measuredHeight)
            }
        }
        lp.width = ball.root.layoutParams.width
        lp.height = ball.root.layoutParams.height
        lp.x = if (prefs.ballOnRightEdge) rect.x + rect.width - lp.width else rect.x
        lp.y = rect.y.coerceAtMost((display.heightPx - lp.height).coerceAtLeast(0))
    }

    private fun clampToScreen(
        x: Int,
        y: Int,
        viewW: Int,
        viewH: Int,
        display: OverlayDisplayGeometry.DisplayBounds = readDisplayBounds(),
    ): Pair<Int, Int> =
        OverlayDisplayGeometry.clampToScreen(display, x, y, viewW, viewH)

    // -------------------------------------------------------------------------
    // Expanded Console Chrome (Header + Responsive 5-Tab Rail + Unified Footer)
    // -------------------------------------------------------------------------
    private fun scaledPanelContext() = ContextThemeWrapper(
        themedContext.createConfigurationContext(Configuration().apply {
            fontScale = themedContext.resources.configuration.fontScale * prefs.panelScale / 100f
        }), androidx.appcompat.R.style.Theme_AppCompat_NoActionBar,
    )

    private lateinit var panelContext: Context
    private fun createTabsController(): OverlayConsoleTabs = OverlayConsoleTabs(
        context = scaledPanelContext().also { panelContext = it },
        rawContext = context,
        config = config,
        prefs = prefs,
        stats = stats,
        hangupGuard = hangupGuard,
        actions = object : OverlayConsoleTabs.TabActions {
            override fun onStopScan() {
                if (Ma9ForegroundService.currentSnapshot.activeTaskId == "garage_scan") triggerStopFromOverlay()
            }

            override fun onRunSingleTask(taskId: String, params: JSONObject) {
                if (allowLaunch()) callbacks.onRunSingleTask(taskId, params)
            }

            override fun onClearLogs() = callbacks.onClearLogs()

            override fun onLoadWebhook(callback: (JSONObject?) -> Unit) = callbacks.onLoadWebhook(callback)

            override fun onSaveWebhook(url: String, secret: String, callback: (Boolean, String) -> Unit) =
                callbacks.onSaveWebhook(url, secret, callback)

            override fun onLoadRouteShareStatus(callback: (JSONObject?) -> Unit) =
                callbacks.onLoadRouteShareStatus(callback)


            override fun onResetRouteShare(callback: (Boolean, String, JSONObject?) -> Unit) =
                callbacks.onResetRouteShare(callback)

            override fun onOpenMainActivity() {
                setExpanded(false)
                callbacks.onOpenMainActivity()
            }

            override fun onShutdownService() = callbacks.onShutdownService()

            override fun onRequestShizukuAuth() = handleOverlayShizukuAuth()

            override fun onOpenShizukuManager() {
                setExpanded(false)
                if (!Ma9Application.shizukuBackend.openShizukuManagerApp()) {
                    Toast.makeText(
                        context,
                        "未找到 Shizuku 管理器，请手动打开并在「已授权应用」中勾选 MA9",
                        Toast.LENGTH_LONG,
                    ).show()
                }
            }

            override fun onSetImeFocusable(focusable: Boolean, targetInput: View?) =
                setImeFocusable(focusable, targetInput)

            override fun onSelectTab(tab: OverlayConsoleTabs.ConsoleTab) = selectTab(tab)

            override fun onConfigMutated() {
                applyWindowBrightness()
                renderAllStates()
                callbacks.onQueueConfigChanged()
            }

            override fun onAlphaChanged(alpha: Float) {
                expandedContainer?.alpha = alpha
            }

            override fun onResetDockPositions() {
                prefs.resetDockPositions()
            }

            override fun onUnread(count: Int) {
                unread = count
                updateUnread()
            }

            override fun onPanelScaleChanged() {
                mainHandler.post {
                    if (rootFrame == null) return@post
                    consoleTabs = createTabsController()
                    lastExpandedWidth = -1
                    if (isExpanded) setMode(OverlayMode.EXPANDED)
                }
            }

            override fun onThemeChanged() {
                refreshTheme()
            }

            override fun getCaptureSummary(): String = callbacks.getCaptureSummary()

            override fun isProjectionReady(): Boolean = callbacks.isProjectionReady()

            override fun getLogsSnapshot(): List<String> = displayLogs.toList()

            override fun buildDiagnosticSummary(): String = callbacks.buildDiagnosticSummary()
            override fun buildCompactDiagnosticCode(): String = callbacks.buildCompactDiagnosticCode()

            override fun onExportDiagnosticBundle(callback: (Boolean, String) -> Unit) {
                setExpanded(false)
                callbacks.onExportDiagnosticBundle(callback)
            }
        },
    )

    @SuppressLint("ClickableViewAccessibility")
    private fun buildExpandedConsole(
        tabs: OverlayConsoleTabs,
        landscape: Boolean,
        compactChrome: Boolean = false,
    ): LinearLayout {
        val outer = LinearLayout(themedContext).apply {
            orientation = LinearLayout.VERTICAL
            background = OverlayTheme.roundedBg(
                themedContext,
                OverlayTheme.BG_CONSOLE,
                14f,
                OverlayTheme.BORDER_CARD,
                1f,
            )
        }

        // 1. Sleek draggable Header Bar (compact 36dp on 360dp short landscape, 42dp standard)
        val headerPadV = if (compactChrome) dp(4f) else dp(6f)
        val header = LinearLayout(themedContext).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            minimumHeight = dp(if (compactChrome) 36f else 42f)
            background = OverlayTheme.roundedTopBg(themedContext, OverlayTheme.BG_HEADER, 14f)
            setPadding(dp(12f), headerPadV, dp(10f), headerPadV)
            setOnTouchListener(createPanelDragListener())
        }

        val brandMark = TextView(panelContext).apply {
            text = "MA9"
            textSize = 13.5f
            setTypeface(null, Typeface.BOLD)
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
        }
        val verBadge = OverlayWidgets.makePillTag(
            themedContext,
            (if (BuildConfig.DEBUG) "调试 " else "v") + BuildConfig.VERSION_NAME.substringBefore("-"),
            OverlayTheme.ACCENT_SKY_SOFT,
            OverlayTheme.ACCENT_SKY,
        )
        val statePill = OverlayWidgets.makePillTag(
            themedContext,
            "待命",
            OverlayTheme.STATE_IDLE_SOFT,
            OverlayTheme.STATE_IDLE,
        )
        val spacer = View(themedContext).apply {
            layoutParams = LinearLayout.LayoutParams(0, 1, 1f)
        }
        val channelChip = OverlayWidgets.makePillTag(
            themedContext,
            "检测通道...",
            OverlayTheme.STATE_IDLE_SOFT,
            OverlayTheme.TEXT_SECONDARY,
        ).apply {
            setOnClickListener { selectTab(OverlayConsoleTabs.ConsoleTab.SETTINGS) }
        }
        val headerBtnSize = if (compactChrome) 26f else 28f
        val btnCollapse = OverlayWidgets.makeIconButton(
            themedContext,
            icon = OverlayIcon.COLLAPSE_DOWN,
            tintHex = OverlayTheme.TEXT_PRIMARY,
            bgHex = OverlayTheme.BTN_SECONDARY,
            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
            sizeDp = headerBtnSize,
            iconSizeDp = 14f,
            onClick = { setExpanded(false) },
        )

        header.addView(brandMark)
        header.addView(verBadge, OverlayWidgets.hMargin(themedContext, startDp = 6f))
        header.addView(statePill, OverlayWidgets.hMargin(themedContext, startDp = 6f))
        header.addView(spacer)
        header.addView(channelChip, OverlayWidgets.hMargin(themedContext, endDp = 6f))
        header.addView(btnCollapse)

        headerStatePill = statePill
        headerChannelChip = channelChip

        outer.addView(header, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT))
        outer.addView(OverlayWidgets.makeDivider(themedContext, horizontal = true))

        inspectHint = TextView(themedContext).apply {
            text = OverlayInteraction.HOLD_HINT
            gravity = Gravity.CENTER
            textSize = 12f
            setTextColor(OverlayTheme.color(OverlayTheme.STATE_PAUSED_TEXT))
            visibility = if (inspecting) View.VISIBLE else View.GONE
            outer.addView(this)
        }

        // 2. Responsive Body: Left 58dp Icon Rail (landscape) OR Top Tab Bar (portrait)
        navTabViews.clear()
        tabRoots.clear()

        val body = LinearLayout(themedContext).apply {
            orientation = if (landscape) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        }

        val navBar = buildNavBar(landscape, compactChrome)
        val host = FrameLayout(themedContext).apply {
            layoutParams = if (landscape) {
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 1f)
            } else {
                LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
            }
            if (compactChrome) {
                setPadding(dp(8f), dp(6f), dp(8f), dp(4f))
            } else {
                setPadding(dp(9f), dp(8f), dp(9f), dp(6f))
            }
        }

        val tasksView = tabs.buildTasksTab(landscape)
        val statsView = tabs.buildStatsTab()
        val logsView = tabs.buildLogsTab()
        val toolsView = tabs.buildToolsTab()
        val routesView = tabs.buildRoutesTab()
        val settingsView = tabs.buildSettingsTab()

        tabRoots[OverlayConsoleTabs.ConsoleTab.TASKS] = tasksView
        tabRoots[OverlayConsoleTabs.ConsoleTab.STATS] = statsView
        tabRoots[OverlayConsoleTabs.ConsoleTab.LOGS] = logsView
        tabRoots[OverlayConsoleTabs.ConsoleTab.TOOLS] = toolsView
        tabRoots[OverlayConsoleTabs.ConsoleTab.ROUTES] = routesView
        tabRoots[OverlayConsoleTabs.ConsoleTab.SETTINGS] = settingsView

        for ((_, v) in tabRoots) {
            host.addView(
                v,
                FrameLayout.LayoutParams(
                    FrameLayout.LayoutParams.MATCH_PARENT,
                    FrameLayout.LayoutParams.MATCH_PARENT,
                ),
            )
        }

        body.addView(navBar)
        body.addView(OverlayWidgets.makeDivider(themedContext, horizontal = !landscape))
        body.addView(host)
        outer.addView(body)

        // 3. Unified Persistent Footer Bar: clickable live log ticker + single primary CTA
        outer.addView(OverlayWidgets.makeDivider(themedContext, horizontal = true))
        val footerPadV = if (compactChrome) dp(4f) else dp(6f)
        val footer = LinearLayout(themedContext).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            minimumHeight = dp(if (compactChrome) 40f else 46f)
            background = OverlayTheme.roundedBottomBg(themedContext, OverlayTheme.BG_HEADER, 14f)
            setPadding(dp(10f), footerPadV, dp(10f), footerPadV)
        }

        val tickerBox = LinearLayout(themedContext).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            isClickable = true
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                marginEnd = dp(8f)
            }
            background = OverlayTheme.pressableBg(
                themedContext,
                OverlayTheme.BG_WELL,
                OverlayTheme.BG_CARD,
                8f,
                OverlayTheme.BORDER_SUBTLE,
                1f,
            )
            setPadding(dp(8f), dp(6f), dp(8f), dp(6f))
            setOnClickListener { selectTab(OverlayConsoleTabs.ConsoleTab.LOGS) }
        }
        tickerBox.addView(
            OverlayWidgets.makeIconView(themedContext, OverlayIcon.LOGS, OverlayTheme.TEXT_DIM, sizeDp = 13f).apply {
                (layoutParams as LinearLayout.LayoutParams).marginEnd = dp(6f)
            },
        )
        val tickerTv = TextView(panelContext).apply {
            text = currentDetail
            textSize = 10.5f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
            isSingleLine = false
            maxLines = 2
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        tickerBox.addView(tickerTv)
        footerTickerText = tickerTv

        val secSlot = LinearLayout(themedContext).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val priSlot = LinearLayout(themedContext).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        footerSecondarySlot = secSlot
        footerPrimarySlot = priSlot

        footer.addView(secSlot, OverlayWidgets.hMargin(themedContext, endDp = 6f))
        footer.addView(tickerBox)
        footer.addView(priSlot)
        outer.addView(
            footer,
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ),
        )

        selectTab(activeTab)
        return outer
    }

    private fun buildNavBar(landscape: Boolean, compactChrome: Boolean = false): LinearLayout {
        val bar = LinearLayout(themedContext).apply {
            orientation = if (landscape) LinearLayout.VERTICAL else LinearLayout.HORIZONTAL
            setBackgroundColor(OverlayTheme.color(OverlayTheme.BG_RAIL))
            if (landscape) {
                val vp = if (compactChrome) dp(4f) else dp(6f)
                setPadding(dp(4f), vp, dp(4f), vp)
                layoutParams = LinearLayout.LayoutParams(dp(58f), LinearLayout.LayoutParams.MATCH_PARENT)
            } else {
                setPadding(dp(6f), dp(4f), dp(6f), dp(4f))
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                )
            }
        }

        // In landscape, wrap the tab buttons in a vertical ScrollView so 360dp short landscape
        // phones (or large system font scale) never clip any tab or push out the footer bar.
        val tabHost: LinearLayout = if (landscape) {
            val inner = LinearLayout(themedContext).apply {
                orientation = LinearLayout.VERTICAL
            }
            val railScroll = ScrollView(themedContext).apply {
                isVerticalScrollBarEnabled = false
                overScrollMode = View.OVER_SCROLL_NEVER
                layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
            }
            railScroll.addView(inner)
            bar.addView(railScroll)
            inner
        } else {
            bar
        }

        val itemPadV = if (landscape && compactChrome) dp(4f) else dp(6f)
        val itemBottomMargin = if (compactChrome) dp(2f) else dp(4f)
        val iconSizeDp = if (landscape && compactChrome) 15f else 16f

        for (tab in OverlayConsoleTabs.ConsoleTab.values()) {
            val item = LinearLayout(themedContext).apply {
                orientation = if (landscape) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL
                gravity = Gravity.CENTER
                isClickable = true
                setOnClickListener { selectTab(tab) }
            }

            var indicator: View? = null
            if (landscape) {
                indicator = View(themedContext).apply {
                    layoutParams = LinearLayout.LayoutParams(dp(3f), dp(if (compactChrome) 18f else 22f)).apply {
                        marginEnd = dp(3f)
                    }
                    background = OverlayTheme.roundedBg(themedContext, OverlayTheme.ACCENT_SKY, 2f)
                    visibility = View.INVISIBLE
                }
                item.addView(indicator)
            }

            val contentCol = LinearLayout(themedContext).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER
                setPadding(dp(4f), itemPadV, dp(4f), itemPadV)
                layoutParams = if (landscape) {
                    LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                } else {
                    LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT)
                }
            }
            val iconView = OverlayWidgets.makeIconView(
                themedContext,
                tab.icon,
                OverlayTheme.TEXT_MUTED,
                sizeDp = iconSizeDp,
                strokeDp = 1.7f,
            )
            val labelView = TextView(panelContext).apply {
                text = tab.shortLabel
                textSize = 10f
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
                gravity = Gravity.CENTER
                setPadding(0, dp(if (compactChrome) 2f else 3f), 0, 0)
                maxLines = 1
            }
            contentCol.addView(iconView)
            contentCol.addView(labelView)
            item.addView(contentCol)

            val lp = if (landscape) {
                LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply {
                    bottomMargin = itemBottomMargin
                }
            } else {
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                    marginEnd = dp(3f)
                }
            }
            tabHost.addView(item, lp)
            navTabViews[tab] = NavTabHolder(item, indicator, iconView, labelView)
        }

        if (landscape) {
            bar.addView(
                TextView(themedContext).apply {
                    stopHint = this
                    text = if (Ma9AccessibilityService.isConnected()) "音量下\n急停" else "红键\n停止"
                    textSize = 9f
                    gravity = Gravity.CENTER
                    setTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
                    setPadding(dp(2f), dp(2f), dp(2f), dp(2f))
                },
                LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT),
            )
        }
        return bar
    }

    private var unread = 0
    internal fun refreshAlbum() { mainHandler.post { consoleTabs?.refreshHealth() } }

    private fun updateUnread() {
        val tab = OverlayConsoleTabs.ConsoleTab.TOOLS
        navTabViews[tab]?.labelView?.apply {
            text = if (unread > 0) "工具 ●$unread" else tab.shortLabel
            if (unread > 0) setTextColor(OverlayTheme.color(OverlayTheme.STATE_STOPPED_TEXT))
            else setTextColor(OverlayTheme.color(if (activeTab == tab) OverlayTheme.TEXT_PRIMARY else OverlayTheme.TEXT_MUTED))
        }
    }

    private fun selectTab(tab: OverlayConsoleTabs.ConsoleTab) {
        if (tab != OverlayConsoleTabs.ConsoleTab.TASKS) consoleTabs?.closePicker()
        setImeFocusable(false)
        activeTab = tab
        for ((t, holder) in navTabViews) {
            val active = t == tab
            holder.container.background = if (active) {
                OverlayTheme.roundedBg(themedContext, OverlayTheme.ACCENT_SKY_SOFT, 8f)
            } else {
                OverlayTheme.roundedBg(themedContext, "#00000000", 8f)
            }
            holder.indicator?.visibility = if (active) View.VISIBLE else View.INVISIBLE
            holder.iconView.setImageDrawable(
                VectorGlyphDrawable(
                    themedContext,
                    t.icon,
                    if (active) OverlayTheme.ACCENT_SKY else OverlayTheme.TEXT_MUTED,
                    sizeDp = if (builtForLandscape && builtForCompactChrome) 15f else 16f,
                    strokeDp = if (active) 1.9f else 1.65f,
                ),
            )
            holder.labelView.setTextColor(
                OverlayTheme.color(if (active) OverlayTheme.TEXT_PRIMARY else OverlayTheme.TEXT_MUTED),
            )
            holder.labelView.setTypeface(null, if (active) Typeface.BOLD else Typeface.NORMAL)
        }

        updateUnread()
        for ((t, root) in tabRoots) {
            root.visibility = if (t == tab) View.VISIBLE else View.GONE
        }
        refreshActiveTab()
    }

    private fun refreshActiveTab() {
        val tabs = consoleTabs ?: return
        when (activeTab) {
            OverlayConsoleTabs.ConsoleTab.TASKS -> tabs.refreshTasksUi()
            OverlayConsoleTabs.ConsoleTab.STATS -> tabs.refreshStatsUi()
            OverlayConsoleTabs.ConsoleTab.LOGS -> tabs.renderLogText()
            OverlayConsoleTabs.ConsoleTab.ROUTES -> tabs.refreshRoutesUi()
            OverlayConsoleTabs.ConsoleTab.TOOLS -> tabs.ensureWebhookLoaded()
            OverlayConsoleTabs.ConsoleTab.SETTINGS -> tabs.refreshEnvironmentValues()
        }
    }

    // -------------------------------------------------------------------------
    // Unified State Rendering
    // -------------------------------------------------------------------------
    private fun renderAllStates() {
        val checkedCount = buildBusinessQueue().size
        val qTag = if (queueTotal > 1 && queueIndex > 0) " $queueIndex/$queueTotal" else ""

        dockBall?.render(currentState, queueIndex, queueTotal)
        val ready = currentState == HostRunState.WAITING_INPUT && Ma9ForegroundService.continueAvailable()
        if (mode == OverlayMode.BALL && (dockBall?.showingContinue != ready ||
                recoveryView?.text?.toString().orEmpty() != ballHint.orEmpty())) {
            val lp = layoutParams ?: return
            applyBallLayout(lp, dockBall ?: return, readDisplayBounds())
            rootFrame?.let { runCatching { windowManager.updateViewLayout(it, lp) } }
        }

        val (pillText, pillBg, pillFg) = when (currentState) {
            HostRunState.IDLE -> Triple("待命", OverlayTheme.STATE_IDLE_SOFT, OverlayTheme.STATE_IDLE)
            HostRunState.WAITING_MAINTENANCE -> Triple("维护等待", OverlayTheme.STATE_PAUSED_SOFT, OverlayTheme.STATE_PAUSED_TEXT)
            HostRunState.RUNNING -> Triple("运行中$qTag", OverlayTheme.STATE_RUNNING_SOFT, OverlayTheme.STATE_RUNNING_TEXT)
            HostRunState.PAUSED -> Triple("已暂停$qTag", OverlayTheme.STATE_PAUSED_SOFT, OverlayTheme.STATE_PAUSED_TEXT)
            HostRunState.WAITING_INPUT -> Triple(
                if (ready) "待继续" else if (Ma9ForegroundService.inputReadyForTask()) "待回游戏" else "触控已断开",
                OverlayTheme.STATE_PAUSED_SOFT,
                OverlayTheme.STATE_PAUSED_TEXT,
            )
            HostRunState.STOPPING -> Triple("停止中", OverlayTheme.STATE_PAUSED_SOFT, "#FFFDBA74")
            HostRunState.STOPPED -> Triple("已停止", OverlayTheme.STATE_STOPPED_SOFT, OverlayTheme.STATE_STOPPED_TEXT)
        }
        inspectHint?.visibility = if (inspecting) View.VISIBLE else View.GONE
        val maintenance = com.ma9.host.service.ScheduledWindowAlarmReceiver.host?.maintenanceStatus.orEmpty()
        headerStatePill?.text = when {
            maintenance.contains("正在尝试") -> "进服探测"
            maintenance.isNotEmpty() -> "维护停机"
            inspecting -> "检视挂起"
            else -> pillText
        }
        headerStatePill?.background = OverlayTheme.roundedBg(themedContext, pillBg, 10f)
        headerStatePill?.setTextColor(OverlayTheme.color(pillFg))

        renderFooterControls(checkedCount)
        refreshEnvironmentViews()
    }

    private fun renderFooterControls(checkedCount: Int) {
        val secSlot = footerSecondarySlot ?: return
        val priSlot = footerPrimarySlot ?: return
        val btnH = if (builtForCompactChrome) 30f else 34f
        secSlot.safeRemoveAllViews()
        priSlot.safeRemoveAllViews()

        if (currentState == HostRunState.RUNNING || currentState == HostRunState.PAUSED ||
            currentState == HostRunState.WAITING_INPUT || currentState == HostRunState.WAITING_MAINTENANCE) {
            secSlot.addView(
                OverlayWidgets.makeButton(
                    themedContext,
                    label = "急停",
                    bgHex = OverlayTheme.STATE_STOPPED,
                    pressedHex = OverlayTheme.STATE_STOPPED_PRESSED,
                    fgHex = "#FFFFFFFF",
                    icon = OverlayIcon.STOP,
                    heightDp = btnH,
                    hPadDp = 13f,
                    onClick = { triggerStopFromOverlay() },
                ),
            )
        }
        val host = com.ma9.host.service.ScheduledWindowAlarmReceiver.host
        if (host?.canStartAfterPreventiveStop == true &&
            currentState in setOf(HostRunState.PAUSED, HostRunState.RUNNING, HostRunState.WAITING_MAINTENANCE)) {
            priSlot.addView(OverlayWidgets.makeButton(themedContext, "▶ 开始", OverlayTheme.ACCENT_PRIMARY,
                OverlayTheme.ACCENT_PRIMARY_PRESSED, "#FFFFFFFF", heightDp = btnH) {
                host.startAfterPreventiveStop()
            })
            return
        }
        if (currentState == HostRunState.RUNNING || inspecting) {
            callbacks.finishCycleAction()?.let { finish ->
                priSlot.addView(
                    OverlayWidgets.makeButton(
                        themedContext,
                        label = "在途收尾",
                        bgHex = OverlayTheme.BTN_SECONDARY,
                        pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                        fgHex = OverlayTheme.TEXT_PRIMARY,
                        heightDp = btnH,
                        hPadDp = 9f,
                        onClick = {
                            finish()
                            collapse()
                        },
                    ),
                    OverlayWidgets.hMargin(themedContext, endDp = 6f),
                )
            }
        }

        when (currentState) {
            HostRunState.IDLE, HostRunState.STOPPED -> {
                if (canRestart) {
                    priSlot.addView(
                        OverlayWidgets.makeButton(
                            themedContext,
                            label = "重开",
                            bgHex = OverlayTheme.BTN_SECONDARY,
                            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                            fgHex = OverlayTheme.TEXT_SECONDARY,
                            icon = OverlayIcon.RESTART,
                            heightDp = btnH,
                            hPadDp = 10f,
                            strokeHex = OverlayTheme.BORDER_SUBTLE,
                            strokeDp = 1f,
                            onClick = { launchRestartGuarded() },
                        ),
                    )
                }
                val ctaLabel = if (checkedCount > 0) "开始执行 ($checkedCount)" else "开始执行"
                priSlot.addView(
                    OverlayWidgets.makeButton(
                        themedContext,
                        label = ctaLabel,
                        bgHex = OverlayTheme.ACCENT_PRIMARY,
                        pressedHex = OverlayTheme.ACCENT_PRIMARY_PRESSED,
                        fgHex = "#FFFFFFFF",
                        icon = OverlayIcon.PLAY,
                        heightDp = btnH,
                        hPadDp = 14f,
                        onClick = { launchCheckedQueue() },
                    ),
                )
            }

            HostRunState.RUNNING -> {
                priSlot.addView(
                    OverlayWidgets.makeButton(
                        themedContext,
                        label = "暂停",
                        bgHex = OverlayTheme.STATE_PAUSED_SOFT,
                        pressedHex = "#FF5C3409",
                        fgHex = OverlayTheme.STATE_PAUSED_TEXT,
                        icon = OverlayIcon.PAUSE,
                        heightDp = btnH,
                        hPadDp = 11f,
                        strokeHex = OverlayTheme.STATE_PAUSED,
                        strokeDp = 1f,
                        onClick = { callbacks.onPauseOrResume() },
                    ),
                )
            }

            HostRunState.PAUSED -> {
                if (inspecting && callbacks.finishCycleAction() == null) {
                    priSlot.addView(
                        OverlayWidgets.makeButton(
                            themedContext,
                            label = "保持暂停",
                            bgHex = OverlayTheme.BTN_SECONDARY,
                            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                            fgHex = OverlayTheme.TEXT_PRIMARY,
                            heightDp = btnH,
                            hPadDp = 9f,
                            onClick = { clearInspection(); renderAllStates() },
                        ),
                        OverlayWidgets.hMargin(themedContext, endDp = 6f),
                    )
                }
                priSlot.addView(
                    OverlayWidgets.makeButton(
                        themedContext,
                        label = "继续",
                        bgHex = OverlayTheme.STATE_RUNNING_SOFT,
                        pressedHex = "#FF0A4E3E",
                        fgHex = OverlayTheme.STATE_RUNNING_TEXT,
                        icon = OverlayIcon.PLAY,
                        heightDp = btnH,
                        hPadDp = 11f,
                        strokeHex = OverlayTheme.STATE_RUNNING,
                        strokeDp = 1f,
                        onClick = { callbacks.onPauseOrResume() },
                    ),
                )
            }

            HostRunState.WAITING_INPUT -> {
                val connected = Ma9ForegroundService.inputReadyForTask()
                priSlot.addView(
                    OverlayWidgets.makeButton(
                        themedContext,
                        label = when {
                            Ma9ForegroundService.continueAvailable() -> InputChannelSuspendController.CAPSULE_READY_ZH
                            connected -> "请返回横屏游戏"
                            else -> "配置触控"
                        },
                        bgHex = OverlayTheme.STATE_PAUSED_SOFT,
                        pressedHex = "#FF5C3409",
                        fgHex = OverlayTheme.STATE_PAUSED_TEXT,
                        icon = if (connected) OverlayIcon.PLAY else OverlayIcon.SETTINGS,
                        heightDp = btnH,
                        hPadDp = 10f,
                        strokeHex = OverlayTheme.STATE_PAUSED,
                        strokeDp = 1f,
                        onClick = ::handleSuspendedInputClick,
                    ),
                )
            }

            HostRunState.WAITING_MAINTENANCE -> Unit
            HostRunState.STOPPING -> {
                priSlot.addView(
                    OverlayWidgets.makeButton(
                        themedContext,
                        label = "正在安全收尾...",
                        bgHex = OverlayTheme.STATE_IDLE_SOFT,
                        pressedHex = OverlayTheme.STATE_IDLE_SOFT,
                        fgHex = OverlayTheme.TEXT_MUTED,
                        heightDp = btnH,
                        hPadDp = 12f,
                        onClick = {},
                    ).apply { isEnabled = false },
                )
            }
        }
    }

    private fun updateFooterTicker(rawLine: String) {
        val clean = rawLine.replace(Regex("""^\[\d{2}:\d{2}:\d{2}]\s*"""), "").trim()
        if (clean.isNotEmpty()) {
            footerTickerText?.text = clean
        }
    }

    private fun refreshEnvironmentViews() {
        val sz = Ma9Application.shizukuBackend
        val a11yOk = Ma9Application.inputRouter.mode != com.ma9.host.input.InputMode.SHIZUKU &&
            Ma9AccessibilityService.isConnected()
        stopHint?.text = if (a11yOk) "音量下\n急停" else "红键\n停止"
        val degraded = Ma9Application.inputRouter.isDegradedToAccessibility

        val (chipText, chipBg, chipFg) = when {
            degraded && a11yOk -> Triple("无障碍降级", OverlayTheme.STATE_PAUSED_SOFT, OverlayTheme.STATE_PAUSED_TEXT)
            Ma9Application.inputRouter.mode != com.ma9.host.input.InputMode.ACCESSIBILITY && sz.isReady() ->
                Triple("Shizuku 多指", OverlayTheme.STATE_RUNNING_SOFT, OverlayTheme.STATE_RUNNING_TEXT)
            a11yOk -> Triple("免 Root 无障碍", OverlayTheme.STATE_RUNNING_SOFT, OverlayTheme.STATE_RUNNING_TEXT)
            else -> Triple("触控未就绪", OverlayTheme.STATE_STOPPED_SOFT, OverlayTheme.STATE_STOPPED_TEXT)
        }
        headerChannelChip?.text = chipText
        headerChannelChip?.background = OverlayTheme.roundedBg(themedContext, chipBg, 10f)
        headerChannelChip?.setTextColor(OverlayTheme.color(chipFg))

        consoleTabs?.refreshEnvironmentValues()
    }

    // -------------------------------------------------------------------------
    // Task Launch, Stop & Shizuku Auth Helpers
    // -------------------------------------------------------------------------
    private fun buildBusinessQueue(): List<OverlayConfigStore.QueuedTask> =
        config.buildBusinessQueue()

    private fun launchRestartGuarded() {
        if (!allowLaunch()) return
        callbacks.onRestartLast()
    }

    private fun launchCheckedQueue() {
        if (!allowLaunch()) return
        val queue = buildBusinessQueue()
        if (queue.isEmpty()) {
            selectTab(OverlayConsoleTabs.ConsoleTab.TASKS)
            Toast.makeText(context, "请先在任务队列勾选至少一项任务", Toast.LENGTH_SHORT).show()
            return
        }
        callbacks.onRunQueue(queue)
    }

    private fun handleSuspendedInputClick() {
        if (Ma9ForegroundService.inputReadyForTask()) {
            callbacks.onPauseOrResume()
        } else {
            setMode(OverlayMode.BALL)
            val settings = Intent(context, com.ma9.host.ui.MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            runCatching { context.startActivity(settings) }
        }
    }

    private fun triggerStopFromOverlay() {
        startGuard.onStopRequested()
        if (currentState == HostRunState.RUNNING ||
            currentState == HostRunState.PAUSED ||
            currentState == HostRunState.WAITING_INPUT || currentState == HostRunState.WAITING_MAINTENANCE
        ) {
            EmergencyStopBus.triggerStop("overlay_stop_button")
        }
    }

    private fun handleOverlayShizukuAuth() {
        if (Ma9Application.inputRouter.mode == com.ma9.host.input.InputMode.ACCESSIBILITY) {
            Toast.makeText(context, "请先切换为自动优选或 Shizuku 模式", Toast.LENGTH_SHORT).show()
            return
        }
        val sz = Ma9Application.shizukuBackend
        when {
            !sz.isBinderAlive() -> {
                Toast.makeText(context, "未检测到运行中的 Shizuku 服务，请先启动 Shizuku", Toast.LENGTH_LONG).show()
            }
            sz.isReady() -> {
                Toast.makeText(context, "Shizuku 多指服务已就绪", Toast.LENGTH_SHORT).show()
            }
            sz.hasPermission() -> {
                sz.ensureBound()
                Toast.makeText(context, "Shizuku 已授权，正在绑定多指服务...", Toast.LENGTH_SHORT).show()
            }
            else -> {
                temporarilyHideForDialog(10_000L)
                mainHandler.postDelayed({ sz.requestPermission() }, 120L)
                Toast.makeText(context, "正在调起 Shizuku 授权框（已暂隐浮窗防拦截）", Toast.LENGTH_SHORT).show()
            }
        }
        refreshEnvironmentViews()
    }

    // -------------------------------------------------------------------------
    // Window / IME Focus & Clamped Magnetic Dragging
    // -------------------------------------------------------------------------
    private fun syncWindowInput() {
        val root = rootFrame ?: return
        val lp = layoutParams ?: return
        val input = OverlayWindowInput(captureStealth, isExpanded, isFocusableForIme)
        dockBall?.root?.alpha = input.alpha
        lp.alpha = input.alpha
        lp.flags = input.flags
        // Re-submit even when a previous update changed LayoutParams but failed in WindowManager.
        runCatching { windowManager.updateViewLayout(root, lp) }
    }

    private fun setImeFocusable(focusable: Boolean, targetInput: View? = null) {
        val root = rootFrame ?: return
        if (layoutParams == null) return
        if (focusable == isFocusableForIme) {
            if (focusable && targetInput != null) {
                targetInput.requestFocus()
                val imm = context.getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager
                imm.showSoftInput(targetInput, InputMethodManager.SHOW_IMPLICIT)
            }
            return
        }
        isFocusableForIme = focusable
        resetInspectionTimer()
        syncWindowInput()
        val imm = context.getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager
        if (focusable && targetInput != null) {
            targetInput.post {
                if (!isFocusableForIme || !targetInput.isShown) return@post
                targetInput.requestFocus()
                imm.showSoftInput(targetInput, InputMethodManager.SHOW_IMPLICIT)
            }
        } else {
            runCatching { imm.hideSoftInputFromWindow(root.windowToken, 0) }
        }
    }

    private fun computeExpandedSize(): Pair<Int, Int> =
        OverlayDisplayGeometry.computeExpandedSize(readDisplayBounds())

    @SuppressLint("ClickableViewAccessibility")
    private fun createBallTouchListener(): View.OnTouchListener {
        var downX = 0f
        var downY = 0f
        var startX = 0
        var startY = 0
        var dragged = false
        val slop = dp(7f)
        return View.OnTouchListener { _, event ->
            val lp = layoutParams ?: return@OnTouchListener false
            val root = rootFrame ?: return@OnTouchListener false
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downX = event.rawX
                    downY = event.rawY
                    startX = lp.x
                    startY = lp.y
                    dragged = false
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = (event.rawX - downX).toInt()
                    val dy = (event.rawY - downY).toInt()
                    if (abs(dx) > slop || abs(dy) > slop) {
                        dragged = true
                        val clamped = clampToScreen(startX + dx, startY + dy, root.width, root.height)
                        lp.x = clamped.first
                        lp.y = clamped.second
                        runCatching { windowManager.updateViewLayout(root, lp) }
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (!dragged) {
                        openConsole()
                    } else {
                        // Magnetic snap to nearer left or right physical screen edge & persist
                        val display = readDisplayBounds()
                        val (cx, cy, snapMeta) = OverlayDisplayGeometry.snapBallOnRelease(
                            display = display,
                            currentX = lp.x,
                            currentY = lp.y,
                            ballW = root.width,
                            ballH = root.height,
                        )
                        lp.x = cx
                        lp.y = cy
                        prefs.saveBallPosition(snapMeta.first, snapMeta.second)
                        runCatching { windowManager.updateViewLayout(root, lp) }
                    }
                    true
                }
                else -> false
            }
        }
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun createPanelDragListener(): View.OnTouchListener {
        var downX = 0f
        var downY = 0f
        var startX = 0
        var startY = 0
        return View.OnTouchListener { _, event ->
            val lp = layoutParams ?: return@OnTouchListener false
            val root = rootFrame ?: return@OnTouchListener false
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downX = event.rawX
                    downY = event.rawY
                    startX = lp.x
                    startY = lp.y
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = (event.rawX - downX).toInt()
                    val dy = (event.rawY - downY).toInt()
                    if (abs(dx) > 4 || abs(dy) > 4) {
                        val clamped = clampToScreen(startX + dx, startY + dy, root.width, root.height)
                        lp.x = clamped.first
                        lp.y = clamped.second
                        panelX = lp.x
                        panelY = lp.y
                        runCatching { windowManager.updateViewLayout(root, lp) }
                    }
                    true
                }
                else -> false
            }
        }
    }

    private fun dp(value: Float): Int = OverlayTheme.dp(themedContext, value)
}
