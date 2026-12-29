package com.ma9.host.overlay

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.hardware.display.DisplayManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.text.TextUtils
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
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.service.Ma9ForegroundService
import org.json.JSONObject
import kotlin.math.abs

/**
 * Full MA9 Floating Console Framework (3-state Racing Dark Glass architecture):
 *   1. Edge-snapping 40dp Dock Ball (unobtrusive translucent orb with semantic status ring)
 *   2. Scoreboard/HUD-safe Compact Status Pill (vector icons, strict width cap, capture stealth)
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
        fun onImportRouteShareCode(code: String, callback: (Boolean, String, JSONObject?) -> Unit) {}
        fun onResetRouteShare(callback: (Boolean, String, JSONObject?) -> Unit) {}
        fun getCaptureSummary(): String
        fun isProjectionReady(): Boolean
        fun buildDiagnosticSummary(): String
        fun buildCompactDiagnosticCode(): String = ""
        fun onExportDiagnosticBundle(callback: (Boolean, String) -> Unit) {}
        fun onQueueConfigChanged() {}
    }

    private enum class OverlayMode { BALL, PILL, EXPANDED, RACE_PEEK }

    companion object {

        @Volatile
        private var activeInstance: FloatingOverlayController? = null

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
        context,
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
    private var layoutParams: WindowManager.LayoutParams? = null
    private var compactPill: CompactPillView? = null
    private var dockBall: DockBallView? = null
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
    private var mode: OverlayMode = OverlayMode.PILL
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

    private fun collapsedMode(running: Boolean = currentState != HostRunState.IDLE && currentState != HostRunState.STOPPED): OverlayMode {
        val preference = if (running) prefs.runCollapseMode else prefs.dockMode
        return if (preference == OverlayPrefs.DOCK_BALL) OverlayMode.BALL else OverlayMode.PILL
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
        setMode(collapsedMode())
        if (resume) callbacks.onInspectionClosed()
    }

    internal fun setRaceInFlight(inFlight: Boolean) {
        if (raceInFlight == inFlight) return
        raceInFlight = inFlight
        mainHandler.post {
            when {
                raceInFlight && isExpanded -> collapse()
                !raceInFlight && mode == OverlayMode.RACE_PEEK -> collapse()
                else -> keepTitleClear()
            }
        }
    }

    // Reserve before waking the worker or enqueuing UI work.
    private fun compose(change: () -> Unit) {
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

    internal fun prepareRun() = compose {
        if (!inspecting || EmergencyStopBus.currentState() != HostRunState.PAUSED) {
            clearInspection()
            setMode(collapsedMode(running = true))
        }
    }

    internal fun captureGeometryChanged() = compose { syncDisplayGeometryIfChanged() }

    internal fun allowLaunch(): Boolean {
        if (startGuard.allowLaunch()) return true
        Toast.makeText(context, "刚结束运行，防误触保护中", Toast.LENGTH_SHORT).show()
        return false
    }

    private var pillX: Int = 0
    private var pillY: Int = 0
    private var panelX: Int = 0
    private var panelY: Int = 0

    private val displayLogs = ArrayDeque<String>()
    private val restoreDialogRunnable = Runnable { restoreAfterDialog() }
    private val elapsedTickRunnable = object : Runnable {
        override fun run() {
            if (rootFrame == null || currentState != HostRunState.RUNNING) return
            if (mode == OverlayMode.EXPANDED && activeTab == OverlayConsoleTabs.ConsoleTab.TASKS) {
                consoleTabs?.refreshTasksUi()
            }
            mainHandler.postDelayed(this, 1000L)
        }
    }

    private val isExpanded: Boolean
        get() = mode == OverlayMode.EXPANDED

    fun isShowing(): Boolean = rootFrame != null

    /**
     * Exact physical bounding box `[x, y, w, h]` of the active visible overlay view so on-device OCR
     * excludes the floating window's own labels without blocking stealth capture passes.
     */
    fun getOverlayBoundsInDisplay(): IntArray? {
        if (hiddenForDialog || (captureStealth && !isExpanded)) return null
        val view = rootFrame ?: return null
        if (!view.isAttachedToWindow) return null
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
    @Volatile private var requestedStealth = false

    @Synchronized
    fun setCaptureStealth(stealth: Boolean) {
        if (requestedStealth == stealth) return
        requestedStealth = stealth
        compose {
            captureStealth = stealth
            if (stealth && mode == OverlayMode.RACE_PEEK) collapse()
            applyCollapsedAlpha()
            syncWindowTouchFlags()
        }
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

            val expandedRect = OverlayDisplayGeometry.computeExpandedRect(display)
            builtForLandscape = expandedRect.isLandscape
            builtForCompactChrome = expandedRect.compactChrome
            lastExpandedWidth = expandedRect.width
            lastExpandedHeight = expandedRect.height
            panelX = expandedRect.x
            panelY = expandedRect.y
            val pillFits = resolveInitialPillPosition(display)

            val root = object : FrameLayout(themedContext) {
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
            val pill = CompactPillView(
                context = themedContext,
                onExpandConsole = ::openConsole,
                onMinimizeToBall = { setMode(OverlayMode.BALL) },
                onPrimaryAction = { handleCompactPrimaryClick() },
                onStopAction = { triggerStopFromOverlay() },
                dragListener = createPillDragListener(),
            )
            val ball = DockBallView(
                context = themedContext,
                touchListener = createBallTouchListener(),
            )
            val tabs = createTabsController()
            consoleTabs = tabs
            val expanded = buildExpandedConsole(tabs, expandedRect.isLandscape, expandedRect.compactChrome)
            expanded.alpha = config.panelAlpha

            root.addView(
                pill.root,
                FrameLayout.LayoutParams(
                    FrameLayout.LayoutParams.WRAP_CONTENT,
                    FrameLayout.LayoutParams.WRAP_CONTENT,
                ),
            )
            root.addView(
                ball.root,
                FrameLayout.LayoutParams(
                    FrameLayout.LayoutParams.WRAP_CONTENT,
                    FrameLayout.LayoutParams.WRAP_CONTENT,
                ),
            )
            peekCard = buildRacePeek().also { root.addView(it) }
            root.addView(expanded, FrameLayout.LayoutParams(expandedRect.width, expandedRect.height))

            val startMode = if (!pillFits) OverlayMode.BALL else collapsedMode()
            // The queue label and run controls can change the measured width after first layout.
            pill.root.addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> keepTitleClear() }
            mode = startMode
            pill.root.visibility = if (startMode == OverlayMode.PILL) View.VISIBLE else View.GONE
            ball.root.visibility = if (startMode == OverlayMode.BALL) View.VISIBLE else View.GONE
            expanded.visibility = View.GONE

            val (initX, initY) = if (startMode == OverlayMode.BALL) {
                computeBallPosition(display)
            } else {
                pillX to pillY
            }
            val lp = WindowManager.LayoutParams(
                WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                OverlayWindowTouchPolicy.windowFlags(
                    focusableForIme = false,
                    captureStealthCollapsed = captureStealth && startMode != OverlayMode.EXPANDED,
                ),
                PixelFormat.TRANSLUCENT,
            ).apply {
                gravity = Gravity.TOP or Gravity.START
                x = initX
                y = initY
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    layoutInDisplayCutoutMode =
                        WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
                }
            }

            windowManager.addView(root, lp)
            rootFrame = root
            layoutParams = lp
            compactPill = pill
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
    ) {
        startGuard.onStateChanged(state)
        mainHandler.post {
            // Ignore queued run updates overtaken by a pause or stop on another thread.
            if (state == HostRunState.RUNNING && EmergencyStopBus.currentState() != state) return@post
            val prevState = currentState
            currentState = state
            if (detail != null) currentDetail = detail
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
                setMode(collapsedMode(running = true))
            }
            if (state == HostRunState.STOPPED || state == HostRunState.IDLE) {
                raceInFlight = false
                if (mode == OverlayMode.RACE_PEEK) collapse()
                else if (!isExpanded && prevState != HostRunState.IDLE && prevState != HostRunState.STOPPED) {
                    setMode(collapsedMode(running = false))
                }
            }
            applyWindowBrightness()
            renderAllStates()
            keepTitleClear()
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
            stats.recordLootProgress(rounds, coins, rate)
            if (isExpanded && activeTab == OverlayConsoleTabs.ConsoleTab.STATS) consoleTabs?.refreshStatsUi()
        }
    }

    fun recordLootComplete() {
        mainHandler.post { stats.recordLootComplete() }
    }

    fun recordCompetitiveResult(taskId: String, report: JSONObject) {
        val session = report.opt("session") as? String ?: return
        val result = report.optJSONObject("stats")
        val coins = if (taskId == "multiplayer") result?.opt("coins_earned") as? Int ?: return else 0
        val delta = result?.opt("rating_delta") as? Int
        mainHandler.post {
            stats.recordCompetitiveResult(taskId, session, coins, delta)
            if (isExpanded && activeTab == OverlayConsoleTabs.ConsoleTab.STATS) consoleTabs?.refreshStatsUi()
        }
    }

    fun recordTicketResult(taskId: String, report: JSONObject) {
        val settlement = report.optJSONObject("settlement") ?: return
        val session = report.opt("session") as? String ?: return
        val coins = if (taskId == "daily_events" && settlement.opt("coins_known") == false &&
            settlement.has("coins") && settlement.isNull("coins")) null else settlement.opt("coins") as? Int ?: return
        val used = settlement.opt("tickets_used") as? Int ?: return
        mainHandler.post {
            stats.recordTicketResult(taskId, session, coins, used)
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
            updateFooterTicker(line)
            if (isExpanded) {
                when (activeTab) {
                    OverlayConsoleTabs.ConsoleTab.LOGS -> consoleTabs?.renderLogText()
                    OverlayConsoleTabs.ConsoleTab.STATS -> consoleTabs?.refreshStatsUi()
                    OverlayConsoleTabs.ConsoleTab.TASKS -> consoleTabs?.refreshTasksUi()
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
                    OverlayConsoleTabs.ConsoleTab.TASKS -> consoleTabs?.refreshTasksUi()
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

    fun dismiss() {
        if (activeInstance === this) activeInstance = null
        mainHandler.post {
            if (activeInstance === this) activeInstance = null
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
            val view = rootFrame ?: return@post
            hiddenForDialog = false
            captureStealth = false
            requestedStealth = false
            peekCard = null
            setImeFocusable(false)
            layoutParams?.let { lp ->
                lp.screenBrightness = WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
                runCatching { windowManager.updateViewLayout(view, lp) }
            }
            runCatching { windowManager.removeView(view) }
            rootFrame = null
            layoutParams = null
            compactPill = null
            dockBall = null
            expandedContainer = null
            consoleTabs = null
            navTabViews.clear()
            tabRoots.clear()
            mode = OverlayMode.PILL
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

        if (EmergencyStopBus.currentState() == HostRunState.RUNNING) compose { keepTitleClear() }
        when (mode) {
            OverlayMode.RACE_PEEK -> {
                val rect = OverlayDisplayGeometry.racePeek(display) ?: return collapse()
                lp.x = rect.x
                lp.y = rect.y
                lp.width = rect.width
                lp.height = rect.height
                runCatching { windowManager.updateViewLayout(root, lp) }.onFailure { collapse() }
            }
            OverlayMode.PILL -> {
                if (!resolveInitialPillPosition(display)) return setMode(OverlayMode.BALL)
                lp.width = WindowManager.LayoutParams.WRAP_CONTENT
                lp.height = WindowManager.LayoutParams.WRAP_CONTENT
                lp.x = pillX
                lp.y = pillY
                runCatching { windowManager.updateViewLayout(root, lp) }
            }

            OverlayMode.BALL -> {
                val ballSize = dockBall?.root?.width?.takeIf { it > 0 } ?: display.dp(40f)
                val (bx, by) = computeBallPosition(display, ballSize)
                val clamped = clampToScreen(bx, by, ballSize, ballSize, display)
                lp.width = WindowManager.LayoutParams.WRAP_CONTENT
                lp.height = WindowManager.LayoutParams.WRAP_CONTENT
                lp.x = clamped.first
                lp.y = clamped.second
                runCatching { windowManager.updateViewLayout(root, lp) }
            }

            OverlayMode.EXPANDED -> {
                setImeFocusable(false)
                val rect = OverlayDisplayGeometry.computeExpandedRect(display)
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
        val pill = compactPill ?: return
        val ball = dockBall ?: return
        val expanded = expandedContainer ?: return

        val display = readDisplayBounds()
        lastDisplay = display

        val expandedRect = OverlayDisplayGeometry.computeExpandedRect(display)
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
        if (mode == OverlayMode.PILL) {
            pillX = lp.x
            pillY = lp.y
        } else if (mode == OverlayMode.EXPANDED) {
            panelX = lp.x
            panelY = lp.y
        }

        setImeFocusable(false)
        lp.gravity = Gravity.TOP or Gravity.LEFT
        mode = nextMode

        when (nextMode) {
            OverlayMode.RACE_PEEK -> {
                checkNotNull(peek)
                activeExpanded.visibility = View.GONE
                pill.root.visibility = View.GONE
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
                pill.root.visibility = View.GONE
                ball.root.visibility = View.GONE
                activeExpanded.visibility = View.VISIBLE
                lp.width = expandedRect.width
                lp.height = expandedRect.height
                lp.x = panelX
                lp.y = panelY
                refreshActiveTab()
                refreshEnvironmentViews()
            }

            OverlayMode.PILL -> {
                activeExpanded.visibility = View.GONE
                ball.root.visibility = View.GONE
                pill.root.visibility = View.VISIBLE
                applyCollapsedAlpha()
                if (!resolveInitialPillPosition(display)) return setMode(OverlayMode.BALL)
                lp.width = WindowManager.LayoutParams.WRAP_CONTENT
                lp.height = WindowManager.LayoutParams.WRAP_CONTENT
                lp.x = pillX
                lp.y = pillY
            }

            OverlayMode.BALL -> {
                activeExpanded.visibility = View.GONE
                pill.root.visibility = View.GONE
                ball.root.visibility = View.VISIBLE
                applyCollapsedAlpha()
                val ballSize = ball.root.width.takeIf { it > 0 } ?: display.dp(40f)
                val (bx, by) = computeBallPosition(display, ballSize)
                lp.width = WindowManager.LayoutParams.WRAP_CONTENT
                lp.height = WindowManager.LayoutParams.WRAP_CONTENT
                lp.x = bx
                lp.y = by
            }
        }

        lp.flags = OverlayWindowTouchPolicy.windowFlags(
            focusableForIme = isFocusableForIme,
            captureStealthCollapsed = captureStealth && !isExpanded,
        )
        lp.screenBrightness = hangupGuard.desiredWindowBrightness(currentState, isExpanded)
        runCatching { windowManager.updateViewLayout(root, lp) }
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

    private fun applyCollapsedAlpha() {
        val alpha = if (captureStealth && !isExpanded) 0f else 1f
        compactPill?.root?.alpha = alpha
        dockBall?.root?.alpha = alpha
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

    private fun resolveInitialPillPosition(display: OverlayDisplayGeometry.DisplayBounds = readDisplayBounds()): Boolean {
        val saved = prefs.getSavedPillPosition(display.isLandscape)
        val pillW = compactPill?.root?.width?.takeIf { it > 0 } ?: display.dp(260f)
        val pillH = compactPill?.root?.height?.takeIf { it > 0 } ?: display.dp(36f)
        val (x, y) = OverlayDisplayGeometry.resolvePillPosition(display, saved, pillW, pillH)
        val resolved = OverlayDisplayGeometry.preferredPill(display, currentState, x, y, pillW, pillH, raceInFlight) ?: return false
        pillX = resolved.first
        pillY = resolved.second
        return true
    }

    private fun keepTitleClear() {
        if (mode != OverlayMode.PILL) return
        val lp = layoutParams ?: return
        val root = rootFrame ?: return
        val pill = compactPill?.root ?: return
        if (pill.width <= 0 || pill.height <= 0) return
        val (x, y) = OverlayDisplayGeometry.preferredPill(
            readDisplayBounds(), currentState, lp.x, lp.y, pill.width, pill.height, raceInFlight,
        ) ?: return setMode(OverlayMode.BALL)
        if (lp.x == x && lp.y == y) return
        pillX = x
        pillY = y
        lp.x = x
        lp.y = y
        runCatching { windowManager.updateViewLayout(root, lp) }
    }

    private fun computeBallPosition(
        display: OverlayDisplayGeometry.DisplayBounds = readDisplayBounds(),
        ballPx: Int = display.dp(40f),
    ): Pair<Int, Int> =
        OverlayDisplayGeometry.computeBallPosition(
            display = display,
            onRightEdge = prefs.ballOnRightEdge,
            yRatio = prefs.ballYRatio,
            ballSizePx = ballPx,
        )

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
    private fun createTabsController(): OverlayConsoleTabs = OverlayConsoleTabs(
        context = themedContext,
        rawContext = context,
        config = config,
        prefs = prefs,
        stats = stats,
        hangupGuard = hangupGuard,
        actions = object : OverlayConsoleTabs.TabActions {
            override fun onRunSingleTask(taskId: String, params: JSONObject) {
                if (allowLaunch()) callbacks.onRunSingleTask(taskId, params)
            }

            override fun onClearLogs() = callbacks.onClearLogs()

            override fun onLoadWebhook(callback: (JSONObject?) -> Unit) = callbacks.onLoadWebhook(callback)

            override fun onSaveWebhook(url: String, secret: String, callback: (Boolean, String) -> Unit) =
                callbacks.onSaveWebhook(url, secret, callback)

            override fun onLoadRouteShareStatus(callback: (JSONObject?) -> Unit) =
                callbacks.onLoadRouteShareStatus(callback)

            override fun onImportRouteShareCode(code: String, callback: (Boolean, String, JSONObject?) -> Unit) =
                callbacks.onImportRouteShareCode(code, callback)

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

            override fun onDockPreferenceChanged() {
                if (!isExpanded) {
                    setMode(collapsedMode())
                }
            }

            override fun onResetDockPositions() {
                prefs.resetDockPositions()
                resolveInitialPillPosition()
                if (!isExpanded) {
                    setMode(collapsedMode())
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

        val brandMark = TextView(themedContext).apply {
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
        val btnToBall = OverlayWidgets.makeIconButton(
            themedContext,
            icon = OverlayIcon.TO_BALL,
            tintHex = OverlayTheme.TEXT_MUTED,
            bgHex = OverlayTheme.BTN_SECONDARY,
            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
            sizeDp = headerBtnSize,
            iconSizeDp = 14f,
            onClick = { if (inspecting) collapse() else setMode(OverlayMode.BALL) },
        )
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
        header.addView(btnToBall, OverlayWidgets.hMargin(themedContext, endDp = 5f))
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
        val settingsView = tabs.buildSettingsTab()

        tabRoots[OverlayConsoleTabs.ConsoleTab.TASKS] = tasksView
        tabRoots[OverlayConsoleTabs.ConsoleTab.STATS] = statsView
        tabRoots[OverlayConsoleTabs.ConsoleTab.LOGS] = logsView
        tabRoots[OverlayConsoleTabs.ConsoleTab.TOOLS] = toolsView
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
        val tickerTv = TextView(themedContext).apply {
            text = currentDetail
            textSize = 10.5f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
            maxLines = 1
            ellipsize = TextUtils.TruncateAt.END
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

        // In landscape, wrap the 5 tab buttons in a vertical ScrollView so 360dp short landscape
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
            val labelView = TextView(themedContext).apply {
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

    private fun selectTab(tab: OverlayConsoleTabs.ConsoleTab) {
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

        compactPill?.render(
            state = currentState,
            canRestart = canRestart,
            queueIndex = queueIndex,
            queueTotal = queueTotal,
            checkedCount = checkedCount,
        )
        dockBall?.render(currentState, queueIndex, queueTotal)

        val (pillText, pillBg, pillFg) = when (currentState) {
            HostRunState.IDLE -> Triple("待命", OverlayTheme.STATE_IDLE_SOFT, OverlayTheme.STATE_IDLE)
            HostRunState.RUNNING -> Triple("运行中$qTag", OverlayTheme.STATE_RUNNING_SOFT, OverlayTheme.STATE_RUNNING_TEXT)
            HostRunState.PAUSED -> Triple("已暂停$qTag", OverlayTheme.STATE_PAUSED_SOFT, OverlayTheme.STATE_PAUSED_TEXT)
            HostRunState.WAITING_INPUT -> Triple(
                if (Ma9ForegroundService.inputReadyForTask()) "待继续" else "触控已断开",
                OverlayTheme.STATE_PAUSED_SOFT,
                OverlayTheme.STATE_PAUSED_TEXT,
            )
            HostRunState.STOPPING -> Triple("停止中", OverlayTheme.STATE_PAUSED_SOFT, "#FFFDBA74")
            HostRunState.STOPPED -> Triple("已停止", OverlayTheme.STATE_STOPPED_SOFT, OverlayTheme.STATE_STOPPED_TEXT)
        }
        inspectHint?.visibility = if (inspecting) View.VISIBLE else View.GONE
        headerStatePill?.text = if (inspecting) "检视挂起" else pillText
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
            currentState == HostRunState.WAITING_INPUT) {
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
                        label = if (connected) "继续" else "配置触控",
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
            sz.isReady() -> Triple("Shizuku 多指", OverlayTheme.STATE_RUNNING_SOFT, OverlayTheme.STATE_RUNNING_TEXT)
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
            setMode(OverlayMode.PILL)
            val settings = Intent(context, com.ma9.host.ui.MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            runCatching { context.startActivity(settings) }
        }
    }

    private fun handleCompactPrimaryClick() {
        when (currentState) {
            HostRunState.RUNNING, HostRunState.PAUSED -> callbacks.onPauseOrResume()
            HostRunState.WAITING_INPUT -> handleSuspendedInputClick()
            HostRunState.IDLE, HostRunState.STOPPED -> {
                if (!allowLaunch()) return
                if (currentState == HostRunState.STOPPED && canRestart) {
                    callbacks.onRestartLast()
                    return
                }
                val queue = buildBusinessQueue()
                when {
                    queue.isNotEmpty() -> callbacks.onRunQueue(queue)
                    canRestart -> callbacks.onRestartLast()
                    else -> {
                        activeTab = OverlayConsoleTabs.ConsoleTab.TASKS
                        openConsole()
                        Toast.makeText(context, "请先勾选要执行的任务", Toast.LENGTH_SHORT).show()
                    }
                }
            }
            HostRunState.STOPPING -> Unit
        }
    }

    private fun triggerStopFromOverlay() {
        startGuard.onStopRequested()
        if (currentState == HostRunState.RUNNING ||
            currentState == HostRunState.PAUSED ||
            currentState == HostRunState.WAITING_INPUT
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
    private fun syncWindowTouchFlags() {
        val root = rootFrame ?: return
        val lp = layoutParams ?: return
        val desired = OverlayWindowTouchPolicy.windowFlags(
            focusableForIme = isFocusableForIme,
            captureStealthCollapsed = captureStealth && !isExpanded,
        )
        if (lp.flags != desired) {
            lp.flags = desired
            runCatching { windowManager.updateViewLayout(root, lp) }
        }
    }

    private fun setImeFocusable(focusable: Boolean, targetInput: View? = null) {
        val root = rootFrame ?: return
        val lp = layoutParams ?: return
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
        lp.flags = OverlayWindowTouchPolicy.windowFlags(
            focusableForIme = focusable,
            captureStealthCollapsed = captureStealth && !isExpanded,
        )
        runCatching { windowManager.updateViewLayout(root, lp) }
        val imm = context.getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager
        if (focusable && targetInput != null) {
            targetInput.post {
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
    private fun createPillDragListener(): View.OnTouchListener {
        var downX = 0f
        var downY = 0f
        var startX = 0
        var startY = 0
        var dragged = false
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
                    if (abs(dx) > 5 || abs(dy) > 5) {
                        dragged = true
                        val clamped = OverlayDisplayGeometry.pillForState(
                            readDisplayBounds(), currentState, startX + dx, startY + dy, root.width, root.height, raceInFlight,
                        ) ?: run {
                            dragged = false
                            setMode(OverlayMode.BALL)
                            return@OnTouchListener true
                        }
                        lp.x = clamped.first
                        lp.y = clamped.second
                        pillX = lp.x
                        pillY = lp.y
                        runCatching { windowManager.updateViewLayout(root, lp) }
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (dragged) {
                        val display = readDisplayBounds()
                        prefs.savePillPosition(display.isLandscape, lp.x, lp.y)
                    } else if (mode == OverlayMode.PILL) {
                        openConsole()
                    }
                    true
                }
                else -> false
            }
        }
    }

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
