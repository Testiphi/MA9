package com.ma9.host.overlay

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.text.TextUtils
import android.view.ContextThemeWrapper
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.view.inputmethod.InputMethodManager
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import com.ma9.host.BuildConfig
import com.ma9.host.Ma9Application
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
    }

    private enum class OverlayMode { BALL, PILL, EXPANDED }

    companion object {
        private val BUSINESS_TASK_IDS = OverlayConfigStore.BUSINESS_TASK_IDS

        @Volatile
        private var activeInstance: FloatingOverlayController? = null

        /** Controlled direct-cycle trigger from MainActivity while the overlay session is active. */
        internal fun dispatchInteractiveBasicCycle(params: JSONObject): Boolean {
            val controller = activeInstance ?: return false
            if (!controller.callbacks.isProjectionReady()) return false
            val copy = JSONObject(params.toString())
            controller.mainHandler.post {
                if (activeInstance === controller && controller.callbacks.isProjectionReady()) {
                    controller.callbacks.onRunSingleTask("basic_cycle", copy)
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

    private var rootFrame: FrameLayout? = null
    private var layoutParams: WindowManager.LayoutParams? = null
    private var compactPill: CompactPillView? = null
    private var dockBall: DockBallView? = null
    private var expandedContainer: LinearLayout? = null
    private var consoleTabs: OverlayConsoleTabs? = null

    // Expanded chrome views
    private var headerStatePill: TextView? = null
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
    private var mode: OverlayMode = OverlayMode.PILL
    private var activeTab: OverlayConsoleTabs.ConsoleTab = OverlayConsoleTabs.ConsoleTab.TASKS
    private var isFocusableForIme: Boolean = false
    private var hiddenForDialog: Boolean = false
    private var captureStealth: Boolean = false
    private var builtForLandscape: Boolean = true

    private var currentState: HostRunState = HostRunState.IDLE
    private var currentDetail: String = "就绪（点击 MA9 展开控制台）"
    private var currentTaskLabel: String = ""
    private var canRestart: Boolean = false
    private var queueIndex: Int = 0
    private var queueTotal: Int = 0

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
        val lp = layoutParams ?: return null
        val w = view.width
        val h = view.height
        if (w <= 0 || h <= 0) return null
        return intArrayOf(lp.x, lp.y, w, h)
    }

    /**
     * Zero-flicker transparent stealth used during post-race settlement / pack reveal where
     * top-center banners span the upper band; keeps window VISIBLE so emergency stop stays alive.
     */
    fun setCaptureStealth(stealth: Boolean) {
        mainHandler.post {
            if (captureStealth == stealth) return@post
            captureStealth = stealth
            applyCollapsedAlpha()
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

            val dm = context.resources.displayMetrics
            builtForLandscape = dm.widthPixels >= dm.heightPixels
            resolveInitialPillPosition()

            val (pw, ph) = computeExpandedSize()
            panelX = ((dm.widthPixels - pw) / 2).coerceAtLeast(dp(8f))
            panelY = ((dm.heightPixels - ph) / 2).coerceAtLeast(dp(8f))

            val root = FrameLayout(themedContext)
            val pill = CompactPillView(
                context = themedContext,
                onExpandConsole = { setMode(OverlayMode.EXPANDED) },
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
            val expanded = buildExpandedConsole(tabs, builtForLandscape)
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
            root.addView(expanded, FrameLayout.LayoutParams(pw, ph))

            val startMode = if (prefs.dockMode == OverlayPrefs.DOCK_BALL) OverlayMode.BALL else OverlayMode.PILL
            mode = startMode
            pill.root.visibility = if (startMode == OverlayMode.PILL) View.VISIBLE else View.GONE
            ball.root.visibility = if (startMode == OverlayMode.BALL) View.VISIBLE else View.GONE
            expanded.visibility = View.GONE

            val (initX, initY) = if (startMode == OverlayMode.BALL) computeBallPosition() else (pillX to pillY)
            val lp = WindowManager.LayoutParams(
                WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                    WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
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
            setExpanded(!isExpanded)
        }
    }

    fun setExpanded(expand: Boolean) {
        mainHandler.post {
            if (expand) {
                setMode(OverlayMode.EXPANDED)
            } else {
                val collapsedTarget = if (prefs.dockMode == OverlayPrefs.DOCK_BALL) OverlayMode.BALL else OverlayMode.PILL
                setMode(collapsedTarget)
            }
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
        mainHandler.post {
            val prevState = currentState
            currentState = state
            if (detail != null) currentDetail = detail
            currentTaskLabel = taskLabel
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

            // Auto-collapse expanded console right when a run begins so OCR & touches stay unobstructed
            if (state == HostRunState.RUNNING && prevState != HostRunState.RUNNING && isExpanded && config.autoCollapseOnRun) {
                val target = if (prefs.dockMode == OverlayPrefs.DOCK_BALL) OverlayMode.BALL else OverlayMode.PILL
                setMode(target)
            } else {
                applyWindowBrightness()
            }
            renderAllStates()
        }
    }

    fun updateStatusLine(message: String) {
        mainHandler.post {
            currentDetail = message
            compactPill?.updateDetailOnly(
                state = currentState,
                detail = message,
                taskLabel = currentTaskLabel,
                queueIndex = queueIndex,
                queueTotal = queueTotal,
                checkedCount = buildBusinessQueue().size,
            )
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
        val coins = settlement.opt("coins") as? Int ?: return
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
                if (wasExpanded) {
                    setMode(OverlayMode.EXPANDED)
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
            mainHandler.removeCallbacks(elapsedTickRunnable)
            hangupGuard.stopMonitoring()
            val view = rootFrame ?: return@post
            hiddenForDialog = false
            captureStealth = false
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
    // 3-State Transitions & Safe Dock Geometry
    // -------------------------------------------------------------------------
    private fun setMode(nextMode: OverlayMode) {
        val root = rootFrame ?: return
        val lp = layoutParams ?: return
        val pill = compactPill ?: return
        val ball = dockBall ?: return
        val expanded = expandedContainer ?: return

        val dm = context.resources.displayMetrics
        val nowLandscape = dm.widthPixels >= dm.heightPixels
        if (nextMode == OverlayMode.EXPANDED && nowLandscape != builtForLandscape) {
            rebuildExpandedForOrientation(root, nowLandscape)
        }
        val activeExpanded = expandedContainer ?: expanded

        if (nextMode == mode) {
            if (nextMode == OverlayMode.EXPANDED) {
                refreshActiveTab()
                refreshEnvironmentViews()
            }
            applyWindowBrightness()
            return
        }

        // Save outgoing position before switching mode
        if (mode == OverlayMode.PILL) {
            pillX = lp.x
            pillY = lp.y
        } else if (mode == OverlayMode.EXPANDED) {
            panelX = lp.x
            panelY = lp.y
        }

        setImeFocusable(false)
        mode = nextMode

        when (nextMode) {
            OverlayMode.EXPANDED -> {
                val (pw, ph) = computeExpandedSize()
                panelX = ((dm.widthPixels - pw) / 2).coerceAtLeast(dp(8f))
                panelY = ((dm.heightPixels - ph) / 2).coerceAtLeast(dp(8f))
                activeExpanded.layoutParams = FrameLayout.LayoutParams(pw, ph)
                activeExpanded.alpha = config.panelAlpha
                pill.root.visibility = View.GONE
                ball.root.visibility = View.GONE
                activeExpanded.visibility = View.VISIBLE
                lp.width = pw
                lp.height = ph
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
                resolveInitialPillPosition()
                val clamped = clampToScreen(pillX, pillY, dp(260f), dp(36f))
                pillX = clamped.first
                pillY = clamped.second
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
                val (bx, by) = computeBallPosition()
                lp.width = WindowManager.LayoutParams.WRAP_CONTENT
                lp.height = WindowManager.LayoutParams.WRAP_CONTENT
                lp.x = bx
                lp.y = by
            }
        }

        lp.screenBrightness = hangupGuard.desiredWindowBrightness(currentState, isExpanded)
        runCatching { windowManager.updateViewLayout(root, lp) }
        renderAllStates()
    }

    private fun rebuildExpandedForOrientation(root: FrameLayout, landscape: Boolean) {
        builtForLandscape = landscape
        expandedContainer?.let { root.removeView(it) }
        val tabs = consoleTabs ?: createTabsController().also { consoleTabs = it }
        val (pw, ph) = computeExpandedSize()
        val fresh = buildExpandedConsole(tabs, landscape)
        fresh.alpha = config.panelAlpha
        fresh.visibility = View.GONE
        root.addView(fresh, FrameLayout.LayoutParams(pw, ph))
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

    private fun resolveInitialPillPosition() {
        val dm = context.resources.displayMetrics
        val sw = dm.widthPixels
        val sh = dm.heightPixels
        val isLand = sw >= sh
        val saved = prefs.getSavedPillPosition(isLand)
        if (saved != null) {
            val clamped = clampToScreen(saved.first, saved.second, dp(240f), dp(36f))
            pillX = clamped.first
            pillY = clamped.second
            return
        }
        val longSide = maxOf(sw, sh)
        val shortSide = minOf(sw, sh)
        // Verified zero-collision upper-left-center gap (x≈307..665, y≈64..97 on 1280×802):
        // clear of top currency bar, nitro bar, progress counter, shop sidebar, and right ticket counter.
        val yRatio = if (longSide.toFloat() / maxOf(1, shortSide).toFloat() >= 1.75f) 0.086f else 0.080f
        pillX = if (isLand) {
            (longSide * 0.24f).toInt().coerceAtLeast(dp(12f))
        } else {
            dp(12f)
        }
        pillY = (shortSide * yRatio).toInt().coerceAtLeast(dp(36f))
    }

    private fun computeBallPosition(): Pair<Int, Int> {
        val dm = context.resources.displayMetrics
        val sw = dm.widthPixels
        val sh = dm.heightPixels
        val ballPx = dp(40f)
        val margin = dp(6f)
        val bx = if (prefs.ballOnRightEdge) (sw - ballPx - margin).coerceAtLeast(margin) else margin
        val by = (sh * prefs.ballYRatio).toInt().coerceIn(dp(44f), (sh - ballPx - dp(24f)).coerceAtLeast(dp(44f)))
        return bx to by
    }

    private fun clampToScreen(x: Int, y: Int, viewW: Int, viewH: Int): Pair<Int, Int> {
        val dm = context.resources.displayMetrics
        val pad = dp(4f)
        val maxX = (dm.widthPixels - viewW.coerceAtLeast(dp(40f)) - pad).coerceAtLeast(pad)
        val maxY = (dm.heightPixels - viewH.coerceAtLeast(dp(34f)) - pad).coerceAtLeast(pad)
        return x.coerceIn(pad, maxX) to y.coerceIn(pad, maxY)
    }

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
                callbacks.onRunSingleTask(taskId, params)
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
            }

            override fun onAlphaChanged(alpha: Float) {
                expandedContainer?.alpha = alpha
            }

            override fun onDockPreferenceChanged() {
                if (!isExpanded) {
                    val target = if (prefs.dockMode == OverlayPrefs.DOCK_BALL) OverlayMode.BALL else OverlayMode.PILL
                    setMode(target)
                }
            }

            override fun onResetDockPositions() {
                prefs.resetDockPositions()
                resolveInitialPillPosition()
                if (!isExpanded) {
                    val target = if (prefs.dockMode == OverlayPrefs.DOCK_BALL) OverlayMode.BALL else OverlayMode.PILL
                    setMode(target)
                }
            }

            override fun onThemeChanged() {
                refreshTheme()
            }

            override fun getCaptureSummary(): String = callbacks.getCaptureSummary()

            override fun isProjectionReady(): Boolean = callbacks.isProjectionReady()

            override fun getLogsSnapshot(): List<String> = displayLogs.toList()

            override fun buildDiagnosticSummary(): String = callbacks.buildDiagnosticSummary()
        },
    )

    @SuppressLint("ClickableViewAccessibility")
    private fun buildExpandedConsole(tabs: OverlayConsoleTabs, landscape: Boolean): LinearLayout {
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

        // 1. Sleek draggable Header Bar (42dp)
        val header = LinearLayout(themedContext).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            minimumHeight = dp(42f)
            background = OverlayTheme.roundedTopBg(themedContext, OverlayTheme.BG_HEADER, 14f)
            setPadding(dp(12f), dp(6f), dp(10f), dp(6f))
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
            "v${BuildConfig.VERSION_NAME.substringBefore("-")}",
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
        val btnToBall = OverlayWidgets.makeIconButton(
            themedContext,
            icon = OverlayIcon.TO_BALL,
            tintHex = OverlayTheme.TEXT_MUTED,
            bgHex = OverlayTheme.BTN_SECONDARY,
            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
            sizeDp = 28f,
            iconSizeDp = 14f,
            onClick = { setMode(OverlayMode.BALL) },
        )
        val btnCollapse = OverlayWidgets.makeIconButton(
            themedContext,
            icon = OverlayIcon.COLLAPSE_DOWN,
            tintHex = OverlayTheme.TEXT_PRIMARY,
            bgHex = OverlayTheme.BTN_SECONDARY,
            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
            sizeDp = 28f,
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

        // 2. Responsive Body: Left 58dp Icon Rail (landscape) OR Top Tab Bar (portrait)
        navTabViews.clear()
        tabRoots.clear()

        val body = LinearLayout(themedContext).apply {
            orientation = if (landscape) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        }

        val navBar = buildNavBar(landscape)
        val host = FrameLayout(themedContext).apply {
            layoutParams = if (landscape) {
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 1f)
            } else {
                LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
            }
            setPadding(dp(9f), dp(8f), dp(9f), dp(6f))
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
        val footer = LinearLayout(themedContext).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            minimumHeight = dp(46f)
            background = OverlayTheme.roundedBottomBg(themedContext, OverlayTheme.BG_HEADER, 14f)
            setPadding(dp(10f), dp(6f), dp(10f), dp(6f))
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

        footer.addView(tickerBox)
        footer.addView(secSlot, OverlayWidgets.hMargin(themedContext, endDp = 6f))
        footer.addView(priSlot)
        outer.addView(footer)

        selectTab(activeTab)
        return outer
    }

    private fun buildNavBar(landscape: Boolean): LinearLayout {
        val bar = LinearLayout(themedContext).apply {
            orientation = if (landscape) LinearLayout.VERTICAL else LinearLayout.HORIZONTAL
            setBackgroundColor(OverlayTheme.color(OverlayTheme.BG_RAIL))
            if (landscape) {
                setPadding(dp(4f), dp(6f), dp(4f), dp(6f))
                layoutParams = LinearLayout.LayoutParams(dp(58f), LinearLayout.LayoutParams.MATCH_PARENT)
            } else {
                setPadding(dp(6f), dp(4f), dp(6f), dp(4f))
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                )
            }
        }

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
                    layoutParams = LinearLayout.LayoutParams(dp(3f), dp(22f)).apply {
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
                setPadding(dp(4f), dp(6f), dp(4f), dp(6f))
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
                sizeDp = 16f,
                strokeDp = 1.7f,
            )
            val labelView = TextView(themedContext).apply {
                text = tab.shortLabel
                textSize = 10f
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
                gravity = Gravity.CENTER
                setPadding(0, dp(3f), 0, 0)
                maxLines = 1
            }
            contentCol.addView(iconView)
            contentCol.addView(labelView)
            item.addView(contentCol)

            val lp = if (landscape) {
                LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply {
                    bottomMargin = dp(4f)
                }
            } else {
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                    marginEnd = dp(3f)
                }
            }
            bar.addView(item, lp)
            navTabViews[tab] = NavTabHolder(item, indicator, iconView, labelView)
        }

        if (landscape) {
            bar.addView(View(themedContext).apply { layoutParams = LinearLayout.LayoutParams(1, 0, 1f) })
            bar.addView(
                TextView(themedContext).apply {
                    text = "音量下\n急停"
                    textSize = 9f
                    gravity = Gravity.CENTER
                    setTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
                    setPadding(dp(2f), dp(4f), dp(2f), dp(2f))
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
                    sizeDp = 16f,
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
            detail = currentDetail,
            taskLabel = currentTaskLabel,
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
            HostRunState.WAITING_INPUT -> Triple("等待无障碍", OverlayTheme.STATE_PAUSED_SOFT, OverlayTheme.STATE_PAUSED_TEXT)
            HostRunState.STOPPING -> Triple("停止中", OverlayTheme.STATE_PAUSED_SOFT, "#FFFDBA74")
            HostRunState.STOPPED -> Triple("已停止", OverlayTheme.STATE_STOPPED_SOFT, OverlayTheme.STATE_STOPPED_TEXT)
        }
        headerStatePill?.text = pillText
        headerStatePill?.background = OverlayTheme.roundedBg(themedContext, pillBg, 10f)
        headerStatePill?.setTextColor(OverlayTheme.color(pillFg))

        renderFooterControls(checkedCount)
        refreshEnvironmentViews()
    }

    private fun renderFooterControls(checkedCount: Int) {
        val secSlot = footerSecondarySlot ?: return
        val priSlot = footerPrimarySlot ?: return
        secSlot.removeAllViews()
        priSlot.removeAllViews()

        when (currentState) {
            HostRunState.IDLE, HostRunState.STOPPED -> {
                if (canRestart) {
                    secSlot.addView(
                        OverlayWidgets.makeButton(
                            themedContext,
                            label = "重开",
                            bgHex = OverlayTheme.BTN_SECONDARY,
                            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                            fgHex = OverlayTheme.TEXT_SECONDARY,
                            icon = OverlayIcon.RESTART,
                            heightDp = 34f,
                            hPadDp = 10f,
                            strokeHex = OverlayTheme.BORDER_SUBTLE,
                            strokeDp = 1f,
                            onClick = { callbacks.onRestartLast() },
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
                        heightDp = 34f,
                        hPadDp = 14f,
                        onClick = { launchCheckedQueue() },
                    ),
                )
            }

            HostRunState.RUNNING -> {
                callbacks.finishCycleAction()?.let { finish ->
                    secSlot.addView(
                        OverlayWidgets.makeButton(
                            themedContext,
                            label = "在途收尾",
                            bgHex = OverlayTheme.BTN_SECONDARY,
                            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                            fgHex = OverlayTheme.TEXT_PRIMARY,
                            hPadDp = 9f,
                            onClick = {
                                finish()
                                setMode(if (prefs.dockMode == OverlayPrefs.DOCK_BALL) OverlayMode.BALL else OverlayMode.PILL)
                            },
                        ),
                        OverlayWidgets.hMargin(themedContext, endDp = 6f),
                    )
                }
                secSlot.addView(
                    OverlayWidgets.makeButton(
                        themedContext,
                        label = "暂停",
                        bgHex = OverlayTheme.STATE_PAUSED_SOFT,
                        pressedHex = "#FF5C3409",
                        fgHex = OverlayTheme.STATE_PAUSED_TEXT,
                        icon = OverlayIcon.PAUSE,
                        heightDp = 34f,
                        hPadDp = 11f,
                        strokeHex = OverlayTheme.STATE_PAUSED,
                        strokeDp = 1f,
                        onClick = { callbacks.onPauseOrResume() },
                    ),
                )
                priSlot.addView(
                    OverlayWidgets.makeButton(
                        themedContext,
                        label = "急停",
                        bgHex = OverlayTheme.STATE_STOPPED,
                        pressedHex = OverlayTheme.STATE_STOPPED_PRESSED,
                        fgHex = "#FFFFFFFF",
                        icon = OverlayIcon.STOP,
                        heightDp = 34f,
                        hPadDp = 13f,
                        onClick = { triggerStopFromOverlay() },
                    ),
                )
            }

            HostRunState.PAUSED -> {
                secSlot.addView(
                    OverlayWidgets.makeButton(
                        themedContext,
                        label = "继续",
                        bgHex = OverlayTheme.STATE_RUNNING_SOFT,
                        pressedHex = "#FF0A4E3E",
                        fgHex = OverlayTheme.STATE_RUNNING_TEXT,
                        icon = OverlayIcon.PLAY,
                        heightDp = 34f,
                        hPadDp = 11f,
                        strokeHex = OverlayTheme.STATE_RUNNING,
                        strokeDp = 1f,
                        onClick = { callbacks.onPauseOrResume() },
                    ),
                )
                priSlot.addView(
                    OverlayWidgets.makeButton(
                        themedContext,
                        label = "急停",
                        bgHex = OverlayTheme.STATE_STOPPED,
                        pressedHex = OverlayTheme.STATE_STOPPED_PRESSED,
                        fgHex = "#FFFFFFFF",
                        icon = OverlayIcon.STOP,
                        heightDp = 34f,
                        hPadDp = 13f,
                        onClick = { triggerStopFromOverlay() },
                    ),
                )
            }

            HostRunState.WAITING_INPUT -> {
                secSlot.addView(
                    OverlayWidgets.makeButton(
                        themedContext,
                        label = "开启无障碍",
                        bgHex = OverlayTheme.STATE_PAUSED_SOFT,
                        pressedHex = "#FF5C3409",
                        fgHex = OverlayTheme.STATE_PAUSED_TEXT,
                        icon = OverlayIcon.SETTINGS,
                        heightDp = 34f,
                        hPadDp = 10f,
                        strokeHex = OverlayTheme.STATE_PAUSED,
                        strokeDp = 1f,
                        onClick = {
                            setMode(OverlayMode.PILL)
                            val intent = Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).apply {
                                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                            }
                            runCatching { context.startActivity(intent) }
                        },
                    ),
                )
                priSlot.addView(
                    OverlayWidgets.makeButton(
                        themedContext,
                        label = "急停",
                        bgHex = OverlayTheme.STATE_STOPPED,
                        pressedHex = OverlayTheme.STATE_STOPPED_PRESSED,
                        fgHex = "#FFFFFFFF",
                        icon = OverlayIcon.STOP,
                        heightDp = 34f,
                        hPadDp = 13f,
                        onClick = { triggerStopFromOverlay() },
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
                        heightDp = 34f,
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
        val a11yOk = Ma9AccessibilityService.isConnected()
        val degraded = Ma9Application.inputRouter.isDegradedToAccessibility

        val (chipText, chipBg, chipFg) = when {
            degraded && a11yOk -> Triple("无障碍降级", OverlayTheme.STATE_PAUSED_SOFT, OverlayTheme.STATE_PAUSED_TEXT)
            sz.isReady() -> Triple("Shizuku 多指", OverlayTheme.STATE_RUNNING_SOFT, OverlayTheme.STATE_RUNNING_TEXT)
            a11yOk -> Triple("免 Root 无障碍", OverlayTheme.STATE_PAUSED_SOFT, OverlayTheme.STATE_PAUSED_TEXT)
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
        config.buildCheckedQueue().filter { it.taskId in BUSINESS_TASK_IDS }

    private fun launchCheckedQueue() {
        val queue = buildBusinessQueue()
        if (queue.isEmpty()) {
            selectTab(OverlayConsoleTabs.ConsoleTab.TASKS)
            Toast.makeText(context, "请先在任务队列勾选至少一项任务", Toast.LENGTH_SHORT).show()
            return
        }
        callbacks.onRunQueue(queue)
    }

    private fun handleCompactPrimaryClick() {
        when (currentState) {
            HostRunState.RUNNING, HostRunState.PAUSED, HostRunState.WAITING_INPUT -> callbacks.onPauseOrResume()
            HostRunState.IDLE, HostRunState.STOPPED -> {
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
                        setMode(OverlayMode.EXPANDED)
                        Toast.makeText(context, "请先勾选要执行的任务", Toast.LENGTH_SHORT).show()
                    }
                }
            }
            HostRunState.STOPPING -> Unit
        }
    }

    private fun triggerStopFromOverlay() {
        if (currentState == HostRunState.RUNNING ||
            currentState == HostRunState.PAUSED ||
            currentState == HostRunState.WAITING_INPUT
        ) {
            EmergencyStopBus.triggerStop("overlay_stop_button")
        }
    }

    private fun handleOverlayShizukuAuth() {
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
        lp.flags = if (focusable) {
            WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
                WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL
        } else {
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
        }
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

    private fun computeExpandedSize(): Pair<Int, Int> {
        val dm = context.resources.displayMetrics
        val sw = dm.widthPixels
        val sh = dm.heightPixels
        return if (sw >= sh) {
            val w = minOf((sw * 0.86f).toInt(), dp(740f)).coerceAtLeast(dp(440f))
            val h = minOf((sh * 0.85f).toInt(), dp(465f)).coerceAtLeast(dp(300f))
            w to h
        } else {
            val w = minOf((sw * 0.94f).toInt(), dp(460f)).coerceAtLeast(dp(300f))
            val h = minOf((sh * 0.76f).toInt(), dp(600f)).coerceAtLeast(dp(380f))
            w to h
        }
    }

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
                        val clamped = clampToScreen(startX + dx, startY + dy, root.width, root.height)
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
                        val dm = context.resources.displayMetrics
                        prefs.savePillPosition(dm.widthPixels >= dm.heightPixels, lp.x, lp.y)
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
            val dm = context.resources.displayMetrics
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
                        // Single tap expands dock ball to compact status pill
                        setMode(OverlayMode.PILL)
                    } else {
                        // Magnetic snap to nearer left or right screen edge & persist
                        val ballW = root.width.coerceAtLeast(dp(40f))
                        val centerX = lp.x + ballW / 2
                        val snapRight = centerX >= dm.widthPixels / 2
                        val margin = dp(6f)
                        lp.x = if (snapRight) (dm.widthPixels - ballW - margin).coerceAtLeast(margin) else margin
                        val clamped = clampToScreen(lp.x, lp.y, ballW, root.height)
                        lp.x = clamped.first
                        lp.y = clamped.second
                        prefs.ballOnRightEdge = snapRight
                        prefs.ballYRatio = (lp.y.toFloat() / maxOf(1, dm.heightPixels).toFloat()).coerceIn(0.10f, 0.84f)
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
