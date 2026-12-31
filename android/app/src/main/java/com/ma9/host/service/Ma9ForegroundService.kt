package com.ma9.host.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.widget.Toast
import androidx.core.app.NotificationCompat
import com.ma9.host.Ma9Application
import com.ma9.host.R
import com.ma9.host.capture.ScreenCaptureManager
import com.ma9.host.input.BoundGameClient
import com.ma9.host.input.InputBackend
import com.ma9.host.input.InputMode
import com.ma9.host.overlay.DiagnosticEnvironmentHealth
import com.ma9.host.overlay.DiagnosticEnvironmentHealth.StartBlock
import com.ma9.host.input.Ma9AccessibilityService
import com.ma9.host.input.StartupObservation
import com.ma9.host.ocr.RapidOcrEngine
import com.ma9.host.overlay.ActionBanner
import com.ma9.host.overlay.DiagnosticBundleExporter
import com.ma9.host.overlay.DiagnosticCodeCodec
import com.ma9.host.overlay.MaskedDiagnosticExport
import com.ma9.host.overlay.FloatingOverlayController
import com.ma9.host.overlay.FuelCooldown
import com.ma9.host.overlay.OverlayDiagnosticSummary
import com.ma9.host.runtime.AssetBundleExtractor
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.FirstAnomalyFreezer
import com.ma9.host.runtime.GauntletDefensePolicy
import com.ma9.host.runtime.HostRunState
import com.ma9.host.runtime.InputChannelSuspendController
import com.ma9.host.runtime.LightweightRouteRecorder
import com.ma9.host.runtime.RecordingSession
import com.ma9.host.runtime.TaskExecutionGuard
import com.ma9.host.runtime.CustomEventTapeManager
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.PythonBridge
import com.ma9.host.runtime.LootRunLedger
import com.ma9.host.runtime.MaintenanceSchedulePolicy
import com.ma9.host.runtime.QueueHotSync
import com.ma9.host.runtime.QueueResultProof
import com.ma9.host.runtime.AndroidTaskResult
import com.ma9.host.runtime.QueueRunPolicy
import com.ma9.host.runtime.RaceBatches
import com.ma9.host.overlay.OverlayPrefs
import com.ma9.host.runtime.RunningMarker
import com.ma9.host.runtime.TicketRefillPolicy
import com.ma9.host.ui.HostChannelAndRulesHelper
import com.ma9.host.ui.MainActivity
import com.ma9.host.ui.OnboardingGuideHelper
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.time.Instant
import java.time.OffsetDateTime
import java.util.Date
import java.util.Locale
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Foreground MediaProjection service coordinating capture, batched ONNX OCR,
 * sequential task queues, Volume-Down hardware stop, and the full MA9 Floating Console.
 */
class Ma9ForegroundService : Service(), MaskedDiagnosticExport {

    data class StatusSnapshot(
        val state: HostRunState,
        val activeTaskId: String?,
        val activeTaskLabel: String,
        val lastTaskId: String?,
        val lastTaskLabel: String,
        val detail: String,
        val projectionReady: Boolean,
        val queueIndex: Int = 0,
        val queueTotal: Int = 0,
    )

    companion object {
        const val ACTION_START_PROJECTION = "com.ma9.host.action.START_PROJECTION"
        const val ACTION_RUN_TASK = "com.ma9.host.action.RUN_TASK"
        const val ACTION_RUN_QUEUE = "com.ma9.host.action.RUN_QUEUE"
        const val ACTION_PAUSE_OR_RESUME = "com.ma9.host.action.PAUSE_OR_RESUME"
        const val ACTION_RESTART_LAST = "com.ma9.host.action.RESTART_LAST"
        const val ACTION_EMERGENCY_STOP = "com.ma9.host.action.EMERGENCY_STOP"
        const val ACTION_TOGGLE_OVERLAY_CONSOLE = "com.ma9.host.action.TOGGLE_OVERLAY_CONSOLE"
        const val ACTION_TEMP_HIDE_OVERLAY = "com.ma9.host.action.TEMP_HIDE_OVERLAY"
        const val ACTION_RESTORE_OVERLAY = "com.ma9.host.action.RESTORE_OVERLAY"
        const val ACTION_REFRESH_THEME = "com.ma9.host.action.REFRESH_THEME"
        const val ACTION_SHUTDOWN = "com.ma9.host.action.SHUTDOWN"

        const val EXTRA_RESULT_CODE = "result_code"
        const val EXTRA_RESULT_DATA = "result_data"
        const val EXTRA_TASK_ID = "task_id"
        const val EXTRA_PARAMS_JSON = "params_json"
        const val EXTRA_QUEUE_JSON = "queue_json"
        const val EXTRA_START_DELAY_MS = "start_delay_ms"

        private const val CHANNEL_ID = "ma9_host_running"
        private const val NOTIFICATION_ID = 9001
        private const val MAX_LOG_LINES = 150

        @Volatile private var activeInput: InputChannelSuspendController? = null
        internal fun continueAvailable() = isProjectionReady && activeInput?.canContinue() == true
        @Volatile internal var projectionLost = false
            private set
        fun inputReadyForTask(): Boolean = activeInput?.isCurrentlyReady() ?: Ma9Application.inputRouter.isReady()

        @Volatile internal var pendingRoute: JSONObject? = null
            private set

        @Synchronized internal fun markRouteApplied(code: String) {
            if (pendingRoute?.optString("code") == code) pendingRoute = null
        }

        @Volatile internal var routeRecorder = LightweightRouteRecorder()
            private set

        @Volatile
        private var pendingUncleanExitNotice: RunningMarker.UncleanExitNotice? = null

        internal fun consumePendingUncleanExitNotice(): RunningMarker.UncleanExitNotice? {
            val current = pendingUncleanExitNotice
            pendingUncleanExitNotice = null
            return current
        }

        internal fun recordUncleanExitNotice(notice: RunningMarker.UncleanExitNotice) {
            broadcastLog("[系统回收] ${notice.messageZh}")
            if (!isTaskRunning) {
                broadcastSnapshot(currentSnapshot.copy(detail = notice.messageZh))
            }
        }

        @Volatile
        var isProjectionReady: Boolean = false
            private set

        @Volatile
        var isTaskRunning: Boolean = false
            private set

        @Volatile
        var currentSnapshot: StatusSnapshot = StatusSnapshot(
            state = HostRunState.IDLE,
            activeTaskId = null,
            activeTaskLabel = "",
            lastTaskId = null,
            lastTaskLabel = "",
            detail = "等待启动录屏悬浮",
            projectionReady = false,
        )
            private set

        private val logListeners = CopyOnWriteArrayList<(String) -> Unit>()
        private val statusListeners = CopyOnWriteArrayList<(StatusSnapshot) -> Unit>()
        private val recentLogs = ArrayDeque<String>()
        private val logLock = Any()

        internal fun validDirectTest(params: JSONObject) = params.length() == 1 &&
            ((params.opt("track_key") as? String)?.isNotBlank() == true ||
                (params.opt("route_code") as? String)?.let { it.length <= 24576 && it.matches(Regex("MA9R1:[A-Za-z0-9_-]+")) } == true)

        fun taskLabelOf(taskId: String?, params: JSONObject? = null): String {
            val mode = params?.optString("mode", "") ?: ""
            val suffix = if (mode == "inspect") "（只读巡检）" else ""
            val n = params?.optInt("custom_rounds", params.optInt("rounds", 1)) ?: 1
            val budget = if (n == -1) "现有票油" else "$n 局"
            return when (taskId) {
                "screen_probe" -> "页面自检"
                "clear_interrupted" -> "清除中断锁"
                "latency_probe" -> "延迟与多指校准"
                "engine_preview" -> "引擎诊断"
                "gauntlet" -> when {
                    params?.opt("event") == GauntletDefensePolicy.PREPARE -> "擂台提前跑防守"
                    params?.opt("event") == GauntletDefensePolicy.HOLD -> "卡擂台"
                    params?.optString("event") == "qualifier" -> "擂台资格赛"
                    mode == "race" -> "擂台（${params?.optInt("rounds", 1)} 券）"
                    else -> "擂台"
                }
                "basic_cycle" -> when {
                    mode == "race" && (params?.optInt("target_races", 0) ?: 0) > 0 ->
                        "三项轮转（满 ${params?.optInt("target_races")} 局停）"
                    else -> "三项轮转"
                }
                "multiplayer" -> {
                    val event = when (params?.optString("event")) {
                        "classic" -> "多人上"
                        "trial" -> "多人中"
                        "weekend" -> OverlayConfigStore.WEEKEND_TITLE
                        else -> "多人游戏"
                    }
                    event + when (mode) {
                        "race" -> "（$budget）"
                        "settle" -> "（仅续卡包）"
                        else -> ""
                    }
                }
                "season_events" -> if (params?.optString("event") == "rampage") "周末爆冲（$budget）"
                    else if (mode == "race") "赛季特赛（$budget）" else "赛季特赛"
                "daily_events" -> {
                    val name = when (params?.opt("event")) {
                        "condition" -> "每日条件赛事"
                        "credits" -> "每日金币赛"
                        "cups_all" -> if (params.has("cup_grades")) runCatching {
                            OverlayConfigStore.cupLabel(OverlayConfigStore.cupSubset(params))
                        }.getOrDefault("杯赛组合无效") else "全部杯赛连刷"
                        "D", "C", "B", "A", "S" -> "${params.optString("event")}杯蓝币"
                        "hunt_rank" -> "寻车排名"
                        "hunt" -> "寻车条件"
                        "rank_rewards" -> "已结算排名奖励"
                        else -> "每日赛事"
                    }
                    name + when (mode) {
                        "race" -> "（$budget）"
                        "claim" -> "（仅领取）"
                        "settle" -> "（仅续结算）"
                        else -> ""
                    }
                }
                "daily_loot" -> when (mode) {
                    "race" -> "车辆战利品（$budget）"
                    else -> "车辆战利品（巡检）"
                }
                "free_rewards" -> "免费福利$suffix"
                "treasure_hunt" -> "狂飙寻宝$suffix"
                "webhook_test" -> if (params?.optBoolean("local_simulation") == true) "微信本地模拟" else "推送测试"
                "route_test" -> "局内直测"
                "garage_scan" -> "扫描本号车库建档"
                "queue" -> "任务队列"
                null, "" -> ""
                else -> taskId
            }
        }

        fun reasonLabelOf(reason: String?): String = when (reason) {
            "hardware_volume_down", "volume_down_key" -> "实体音量下键"
            "overlay_stop_button" -> "悬浮窗停止键"
            "main_activity_stop" -> "主界面停止键"
            "notification_stop" -> "通知栏停止键"
            "queue_current_removed" -> "当前任务已从队列移除"
            "accessibility_interrupted", "input_channel_disconnected", InputChannelSuspendController.REASON_TIMEOUT ->
                QueueRunPolicy.stopHint(reason)
            "service_shutdown", "service_destroyed" -> "服务关闭"
            "projection_revoked" -> "屏幕捕获已关闭，请重新授权整个屏幕"
            null, "", "user_stop", "manual_stop" -> "用户停止"
            else -> QueueRunPolicy.stopHint(reason, reason)
        }

        fun getRecentLogs(): List<String> = synchronized(logLock) { recentLogs.toList() }

        fun clearLogs() {
            synchronized(logLock) { recentLogs.clear() }
            for (listener in logListeners) {
                runCatching { listener("__CLEAR__") }
            }
        }

        fun addLogListener(listener: (String) -> Unit) {
            logListeners.addIfAbsent(listener)
        }

        fun removeLogListener(listener: (String) -> Unit) {
            logListeners.remove(listener)
        }

        fun addStatusListener(listener: (StatusSnapshot) -> Unit) {
            statusListeners.addIfAbsent(listener)
            runCatching { listener(currentSnapshot) }
        }

        fun removeStatusListener(listener: (StatusSnapshot) -> Unit) {
            statusListeners.remove(listener)
        }

        private fun diagnostic(raw: String) {
            android.util.Log.w("MA9-Task", OverlayDiagnosticSummary.sanitizeDiagnosticText(raw))
        }

        private fun userText(raw: String) = QueueRunPolicy.displaySummary(raw, "运行详情已记录，请查看任务结果").also {
            if (it != raw) diagnostic(raw)
        }

        private fun broadcastLog(msg: String) {
            val ts = SimpleDateFormat("HH:mm:ss", Locale.US).format(Date())
            val line = "[$ts] ${userText(msg)}"
            synchronized(logLock) {
                recentLogs.addLast(line)
                while (recentLogs.size > MAX_LOG_LINES) {
                    recentLogs.removeFirst()
                }
            }
            for (listener in logListeners) {
                runCatching { listener(line) }
            }
        }

        private fun broadcastSnapshot(snapshot: StatusSnapshot) {
            currentSnapshot = snapshot
            for (listener in statusListeners) {
                runCatching { listener(snapshot) }
            }
        }
    }

    private lateinit var captureManager: ScreenCaptureManager
    private lateinit var overlayController: FloatingOverlayController
    private lateinit var sandbox: AssetBundleExtractor.SandboxDirs
    private lateinit var inputSuspendController: InputChannelSuspendController
    private var ocrEngine: RapidOcrEngine? = null
    private val inputBackend: InputBackend
        get() = Ma9Application.inputRouter
    private val mainHandler = Handler(Looper.getMainLooper())
    private val scheduled by lazy { ScheduledWindowScheduler(this) }
    private var stopObservingQueue: (() -> Unit)? = null
    private val syncPanel = Runnable { syncRunningQueueFromConfig() }

    private val worker: ExecutorService = Executors.newSingleThreadExecutor { runnable ->
        Thread({
            try {
                android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_DISPLAY)
            } catch (e: SecurityException) {
                diagnostic("Worker priority unchanged: $e")
            }
            runnable.run()
        }, "ma9-worker")
    }
    private val focusMonitor = Executors.newSingleThreadScheduledExecutor()

    private val windowListener: (Boolean) -> Unit = listener@{ shade ->
        val target = recoveryTarget ?: return@listener
        if (shade) {
            if (EmergencyStopBus.isWaitingForInput() && !inputSuspendController.shadeActive)
                inputSuspendController.noteDeparture()
            else recoverShade()
        }
        else if (EmergencyStopBus.isWaitingForInput()) {
            val game = Ma9AccessibilityService.instance?.windowFor(target)
            val matches = if (target.isEmpty()) BoundGameClient.known(game) else game == target
            if (!matches) inputSuspendController.noteDeparture()
        }
    }

    private fun recoverShade() {
        if (recoveryTarget == null || activeInput !== inputSuspendController || !inputSuspendController.beginShade()) return
        val ticket = inputSuspendController.probeGeneration()
        mainHandler.post { dismissShade(ticket, 1) }
    }

    private fun dismissShade(ticket: Long, attempt: Int) {
        val controller = inputSuspendController
        if (!controller.shadeActive || controller.probeGeneration() != ticket || !EmergencyStopBus.isWaitingForInput()) return
        fun current() = controller.shadeActive && controller.probeGeneration() == ticket &&
            EmergencyStopBus.isWaitingForInput() && activeInput === controller
        fun verifyLater() = mainHandler.postDelayed({ if (current()) checkRecovery(false, attempt) }, 600L)
        if (Ma9AccessibilityService.instance?.dismissShade() == true) verifyLater()
        else configExecutor.execute {
            Ma9Application.shizukuBackend.collapseShade(::current)
            verifyLater()
        }
    }

    @Volatile private var maintenance: MaintenanceWait? = null
    internal val maintenanceStatus get() = maintenance?.status.orEmpty()
    internal fun maintenanceChanged() { maintenance?.wake() }
    internal val canStartAfterPreventiveStop get() = maintenance?.canStartManually == true
    internal fun startAfterPreventiveStop() {
        if (maintenance?.startManually() != true) return
        if (EmergencyStopBus.isPaused()) togglePauseOrResume() else overlayController.prepareRun()
    }

    private fun checkRunningFocus() {
        if (maintenance?.sleeping == true) return
        val target = recoveryTarget ?: return
        val epoch = EmergencyStopBus.captureEpoch()
        if (epoch < 0 || !inputSuspendController.activeRunRequiresInput) return
        val accessibility = usesAccessibility()
        val lost = if (accessibility) {
            if (!BoundGameClient.scoped(target)) return
            MainActivity.isForeground || Ma9AccessibilityService.instance?.windowFor(target) != target
        } else Ma9Application.shizukuBackend.targetLost(target, epoch, ::recoverShade)
        if (lost && recoveryTarget == target && accessibility == usesAccessibility() &&
            EmergencyStopBus.inputStillCurrent(epoch))
            inputSuspendController.suspendForRecovery("game_focus_lost")
    }
    private val configExecutor: ExecutorService = Executors.newSingleThreadExecutor()
    private val runningFlag = AtomicBoolean(false)
    private var bindingForStart: Any? = null
    private var checkingChannels = false
    private val refillConfirmation by lazy { TicketRefillConfirmation(this) }
    private val defenseConfirmation by lazy { DefenseConfirmation(this) }
    private val huntAdvice by lazy { HuntAdvice(this) }
    @Volatile private var cycleFinish: AtomicBoolean? = null
    @Volatile private var lastStopReason: String = ""
    @Volatile private var userShutdownRequested: Boolean = false

    @Volatile private var recoveryTarget: String? = null
    private var probing = false
    @Volatile private var visibleHost: MainActivity? = null
    private val hostWindows = object : android.app.Application.ActivityLifecycleCallbacks {
        override fun onActivityResumed(a: android.app.Activity) { if (a is MainActivity) visibleHost = a }
        override fun onActivityStopped(a: android.app.Activity) { if (visibleHost === a) visibleHost = null }
        override fun onActivityDestroyed(a: android.app.Activity) = onActivityStopped(a)
        override fun onActivityCreated(a: android.app.Activity, b: android.os.Bundle?) = Unit
        override fun onActivitySaveInstanceState(a: android.app.Activity, b: android.os.Bundle) = Unit
        override fun onActivityStarted(a: android.app.Activity) = Unit
        override fun onActivityPaused(a: android.app.Activity) = Unit
    }

    private fun windowBlocked(window: String? = null): Boolean {
        val host = visibleHost
        return GameRunStart.blocked(overlayController.hostDisplayId, host?.isInMultiWindowMode == true, window) ||
            GameRunStart.blocked(host?.window?.decorView?.display?.displayId, false, null)
    }

    // The engine worker is parked. Sample only display/focus on a separate worker, including
    // a fresh sample for manual resume and the bounded automatic recovery paths.
    private fun checkRecovery(byUser: Boolean, shadeAttempt: Int = 0) {
        if (projectionLost || !isProjectionReady) return
        val controller = inputSuspendController
        if (controller.shadeActive != (shadeAttempt > 0)) return
        if (byUser && !controller.canContinue()) {
            Toast.makeText(this, controller.waitingPrompt(), Toast.LENGTH_SHORT).show()
            return
        }
        if (!byUser && probing && shadeAttempt == 0) return
        if (!byUser) probing = true
        val ticket = controller.probeGeneration()
        val requestedAt = android.os.SystemClock.elapsedRealtime()
        val target = recoveryTarget
        val router = Ma9Application.inputRouter
        val mode = router.mode
        configExecutor.execute {
            val shell = Ma9Application.shizukuBackend
            val accessibility = GameRunStart.Channels(mode, Ma9AccessibilityService.isConnected()) {
                if (router.isDegradedToAccessibility) -1 else shell.remoteUid()
            }.usesAccessibility
            val game = runCatching {
                if (target == null || !EmergencyStopBus.isWaitingForInput() || MainActivity.isForeground ||
                    !controller.isCurrentlyReady()) return@runCatching null
                if (accessibility) Ma9AccessibilityService.instance?.windowFor(target) else shell.recoveryWindow(target = target)
            }.getOrNull()
            mainHandler.post {
                if (!byUser) probing = false
                if (activeInput !== controller || !EmergencyStopBus.isWaitingForInput() ||
                    ticket != controller.probeGeneration()) return@post
                val blocked = windowBlocked(game)
                val geometry = runCatching { captureManager.readLiveDisplayGeometry() }.getOrNull()
                val interactive = !getSystemService(android.app.KeyguardManager::class.java).isKeyguardLocked &&
                    getSystemService(android.os.PowerManager::class.java).isInteractive
                if (shadeAttempt == 0 && (MainActivity.isForeground || blocked || !interactive ||
                        geometry == null || geometry.displayWidth <= geometry.displayHeight)) {
                    controller.noteDeparture()
                    return@post
                }
                val verified = geometry != null && target == recoveryTarget && router.mode == mode &&
                    GameRunStart.recoveryAllowed(target, game, overlayController.hostDisplayId, blocked,
                        geometry.displayWidth, geometry.displayHeight) &&
                    !MainActivity.isForeground && isProjectionReady && captureManager.isActive() &&
                    interactive && android.os.SystemClock.elapsedRealtime() - requestedAt < 3000L &&
                    (if (accessibility) Ma9AccessibilityService.instance?.windowFor(target) == game
                    else shell.remoteUid() >= 0 && !router.isDegradedToAccessibility)
                DiagnosticEnvironmentHealth.recordWindow(blocked, verified && !accessibility)
                if (shadeAttempt > 0) {
                    if (!verified && shadeAttempt < 2) dismissShade(ticket, shadeAttempt + 1)
                    else if (!controller.finishShade(ticket, verified) && EmergencyStopBus.isWaitingForInput()) {
                        publishState(HostRunState.WAITING_INPUT, "通知栏未确认收起，已安全暂停，请手动收起后继续")
                    }
                    return@post
                }
                val stable = controller.observeGame(ticket, if (verified) Triple(game, geometry, accessibility) else null)
                if (!byUser && stable && (controller.autoResume() || EmergencyStopBus.isStopping())) return@post
                if (byUser && stable) {
                    overlayController.prepareRun()
                    if (controller.resumeByUser()) return@post
                }
                val hint = if (blocked && controller.isCurrentlyReady()) GameRunStart.FULLSCREEN_REQUIRED else controller.waitingPrompt()
                if (hint != currentSnapshot.detail) publishState(HostRunState.WAITING_INPUT, hint)
            }
        }
    }

    private val inputWatchdogRunnable: Runnable = object : Runnable {
        override fun run() {
            if (!::inputSuspendController.isInitialized) return
            if (EmergencyStopBus.currentState() == HostRunState.WAITING_INPUT) {
                inputSuspendController.evaluateNow()
                if (EmergencyStopBus.currentState() == HostRunState.WAITING_INPUT) {
                    checkRecovery(false)
                    mainHandler.postDelayed(this, 1000L)
                }
            }
        }
    }

    @Volatile
    private var activeTaskId: String? = null

    @Volatile
    private var activeParams: JSONObject = JSONObject()

    private fun defenseActive(): Boolean = activeTaskId == "gauntlet" &&
        GauntletDefensePolicy.isDefense(activeParams.opt("event"))

    @Volatile
    private var activeQueueIndex: Int = 0

    @Volatile
    private var activeQueueTotal: Int = 0

    @Volatile
    private var activeHotQueue: QueueHotSync? = null

    private val firstAnomalyFreezer = FirstAnomalyFreezer()

    @Volatile
    private var lastQueue: List<OverlayConfigStore.QueuedTask> = emptyList()

    @Volatile
    private var lastTaskId: String? = null

    @Volatile
    private var lastTaskLabelCache: String = ""

    @Volatile private var raceInFlight = false

    private fun updateRaceInFlight(inFlight: Boolean) {
        if (raceInFlight && !inFlight) maintenance?.raceFinished()
        raceInFlight = inFlight && runningFlag.get() && !EmergencyStopBus.isStopping()
        overlayController.setRaceInFlight(raceInFlight)
    }

    private val stateBusListener: (HostRunState, String?) -> Unit = state@{ newState, detail ->
        activeHotQueue?.wake()
        if (newState == HostRunState.STOPPING) maintenance?.wake()
        if (newState != HostRunState.RUNNING) overlayController.setCaptureStealth(false)
        if (activeTaskId == "human_record" && newState in setOf(HostRunState.PAUSED, HostRunState.WAITING_INPUT)) {
            EmergencyStopBus.triggerStop("录制中断")
            return@state
        }
        if (newState == HostRunState.STOPPING || newState == HostRunState.STOPPED || newState == HostRunState.IDLE) {
            updateRaceInFlight(false)
        }
        val taskLbl = currentActiveLabel().ifEmpty { lastTaskLabelCache }
        when (newState) {
            HostRunState.WAITING_MAINTENANCE -> Unit // Service-only state, never emitted by the input bus.
            HostRunState.PAUSED -> {
                captureManager.cancelPendingCapture()
                mainHandler.removeCallbacks(inputWatchdogRunnable)
                runCatching { inputBackend.releaseAll() }
                val msg = if (detail == "overlay_inspect_hold") com.ma9.host.overlay.OverlayInteraction.HOLD_HINT
                    else "已暂停：$taskLbl（点▶继续或■停止）"
                publishState(HostRunState.PAUSED, msg)
                broadcastLog("[暂停] $msg")
            }
            HostRunState.WAITING_INPUT -> {
                captureManager.cancelPendingCapture()
                publishState(HostRunState.WAITING_INPUT, inputSuspendController.waitingPrompt())
                mainHandler.removeCallbacks(inputWatchdogRunnable)
                mainHandler.postDelayed(inputWatchdogRunnable, 1000L)
            }
            HostRunState.RUNNING -> {
                mainHandler.removeCallbacks(inputWatchdogRunnable)
                val parked = maintenanceStatus
                if (parked.isNotEmpty()) {
                    publishState(HostRunState.WAITING_MAINTENANCE, parked, parked)
                    maintenanceChanged()
                } else if (detail == "user_resume") {
                    val msg = "已恢复运行：$taskLbl"
                    publishState(HostRunState.RUNNING, msg)
                    broadcastLog("[继续] $msg")
                } else if (detail == InputChannelSuspendController.REASON_RECOVERED) {
                    val msg = "已继续，正在重新确认游戏画面：$taskLbl"
                    publishState(HostRunState.RUNNING, msg)
                    broadcastLog("[继续] $msg")
                }
            }
            HostRunState.STOPPING -> {
                mainHandler.post {
                    refillConfirmation.cancel()
                    defenseConfirmation.cancel()
                }
                mainHandler.removeCallbacks(inputWatchdogRunnable)
                captureManager.cancelPendingCapture()
                if (activeTaskId != "human_record") runCatching { inputBackend.releaseAll() }
                val why = reasonLabelOf(detail)
                val msg = "正在安全停止（$why）..."
                publishState(HostRunState.STOPPING, msg)
                broadcastLog("[停止中] 收到「$why」停止指令，正在安全收尾...")
            }
            HostRunState.STOPPED -> {
                mainHandler.removeCallbacks(inputWatchdogRunnable)
                val msg = detail ?: "已停止（点↻重开 $lastTaskLabelCache）"
                publishState(HostRunState.STOPPED, msg)
            }
            HostRunState.IDLE -> {
                mainHandler.removeCallbacks(inputWatchdogRunnable)
                val msg = detail ?: "就绪（点击 ☰ MA9 展开全量悬浮控制台）"
                publishState(HostRunState.IDLE, msg)
            }
        }
    }

    private fun channelChanged() {
        if (!::inputSuspendController.isInitialized) return
        val wasWaiting = EmergencyStopBus.isWaitingForInput()
        inputSuspendController.onChannelStateChanged()
        if (wasWaiting && EmergencyStopBus.isWaitingForInput()) {
            publishState(HostRunState.WAITING_INPUT, inputSuspendController.waitingPrompt())
        }
        if (::overlayController.isInitialized) overlayController.refreshEnvironmentBadges()
    }

    private val shizukuStatusListener: () -> Unit = {
        if (Ma9Application.inputRouter.mode != InputMode.ACCESSIBILITY) {
            channelChanged()
            if (::overlayController.isInitialized) overlayController.restoreAfterDialog()
        }
    }
    private val a11yConnectionListener: (Boolean) -> Unit = {
        inputSuspendController.accessibilityChanged(Ma9AccessibilityService.gesturesBlocked(),
            it && Ma9AccessibilityService.isConnected())
        channelChanged()
    }

    private fun usesAccessibility() = with(Ma9Application.inputRouter) {
        mode == InputMode.ACCESSIBILITY || mode == InputMode.AUTO &&
            (isDegradedToAccessibility || Ma9Application.shizukuBackend.remoteUid() < 0)
    }
    private val shizukuDiagListener: (String) -> Unit = { line ->
        if (!usesAccessibility() && Ma9Application.shizukuBackend.allowStartup(Ma9Application.inputRouter.mode)) broadcastLog(line)
    }

    private val overlayLogListener: (String) -> Unit = { line ->
        if (::overlayController.isInitialized) {
            if (line == "__CLEAR__") {
                overlayController.clearLogDisplay()
            } else {
                overlayController.appendLogLine(line)
                // broadcastLog prepends [HH:mm:ss]. Keep the full line in the console only.
                ActionBanner.summary(line.substringAfter("] "))?.let(overlayController::showActionBanner)
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        application.registerActivityLifecycleCallbacks(hostWindows)
        createNotificationChannel()
        inputSuspendController = InputChannelSuspendController(
            usesAccessibility = ::usesAccessibility,
            frozen = { OnboardingGuideHelper.frozen(this) },
            isInputReady = Ma9Application.inputRouter::isReady,
            releaseInputs = { runCatching { inputBackend.releaseAll() } },
            onLog = { line -> broadcastLog(line) },
        )
        activeInput = inputSuspendController
        captureManager = ScreenCaptureManager(
            context = this,
            onPokeDisplay = {
                if (::overlayController.isInitialized) {
                    overlayController.nudgeCompositor()
                }
            },
            onGeometryChanged = { overlayController.captureGeometryChanged() },
            onProjectionRevoked = {
                mainHandler.post {
                    refillConfirmation.cancel()
                    defenseConfirmation.cancel()
                }
                if (isProjectionReady) {
                    projectionLost = true
                    inputSuspendController.suspendForRecovery("projection_revoked")
                    overlayController.restoreAfterDialog()
                    overlayController.setCaptureStealth(false)
                    publishState(EmergencyStopBus.currentState(), InputChannelSuspendController.PROJECTION_LOST)
                    isProjectionReady = false
                    broadcastLog("[宿主] ${InputChannelSuspendController.PROJECTION_LOST}")
                }
            },
        )
        overlayController = FloatingOverlayController(
            context = this,
            callbacks = object : FloatingOverlayController.HostCallbacks {
                override fun onRunSingleTask(taskId: String, params: JSONObject) {
                    if (taskId == "human_record") return startHumanRecording(params.opt("record_event") as? String)
                    enqueueQueue(listOf(OverlayConfigStore.QueuedTask(taskId, params)), fromOverlay = true)
                }

                override fun onRunQueue(items: List<OverlayConfigStore.QueuedTask>) {
                    enqueueQueue(items, fromTaskPicker = true)
                }

                override fun onPauseOrResume() {
                    togglePauseOrResume()
                }

                override fun onInspectionClosed() {
                    // Auto-collapse must never acknowledge a WAITING_INPUT recovery or toggle a running task.
                    if (EmergencyStopBus.currentState() != HostRunState.PAUSED) return
                    overlayController.prepareRun()
                    if (!inputSuspendController.activeRunRequiresInput || inputSuspendController.evaluateNow()) {
                        EmergencyStopBus.resume("user_resume")
                    }
                }

                override fun finishCycleAction(): (() -> Unit)? {
                    val signal = cycleFinish ?: return null
                    if (signal.get()) return null
                    return {
                        if (cycleFinish === signal && !EmergencyStopBus.isStopping() &&
                            signal.compareAndSet(false, true)) {
                            broadcastLog("[轮转] 已请求在途收尾，结算当前局后停止，不再发车")
                        }
                    }
                }

                override fun onRestartLast() {
                    restartLastTask(fromOverlay = true)
                }

                override fun onClearLogs() {
                    clearLogs()
                }

                override fun onOpenMainActivity() {
                    val intent = Intent(this@Ma9ForegroundService, MainActivity::class.java).apply {
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_REORDER_TO_FRONT)
                    }
                    runCatching { startActivity(intent) }
                }

                override fun onShutdownService() {
                    scheduled.cancel()
                    userShutdownRequested = true
                    RunningMarker.clear(File(dataRootPath()))
                    EmergencyStopBus.triggerStop("service_shutdown")
                    stopSelf()
                }

                override fun onLoadWebhook(callback: (JSONObject?) -> Unit) {
                    configExecutor.execute {
                        val cfg = runCatching {
                            if (!::sandbox.isInitialized) {
                                sandbox = AssetBundleExtractor(this@Ma9ForegroundService).ensurePrepared()
                            }
                            PythonBridge.getWebhookConfig(dataRootPath())
                        }.getOrNull()
                        callback(cfg)
                    }
                }

                override fun onSaveWebhook(url: String, secret: String, callback: (Boolean, String) -> Unit) {
                    configExecutor.execute {
                        runCatching {
                            if (!::sandbox.isInitialized) {
                                sandbox = AssetBundleExtractor(this@Ma9ForegroundService).ensurePrepared()
                            }
                            val payload = JSONObject()
                                .put("enabled", url.isNotBlank())
                                .put("provider", "auto")
                                .put("url", url)
                                .put("secret", secret)
                            PythonBridge.saveWebhookConfig(dataRootPath(), payload)
                        }.onSuccess { res ->
                            val msg = userText("已保存推送配置（渠道：${res.optString("provider", "auto")}）")
                            broadcastLog("[推送] $msg")
                            callback(true, msg)
                        }.onFailure { err ->
                            android.util.Log.e("MA9-Task", "Save failed: ${err.javaClass.simpleName}")
                            val msg = "保存失败，请检查推送设置后重试"
                            broadcastLog("[推送] $msg")
                            callback(false, msg)
                        }
                    }
                }

                override fun onLoadRouteShareStatus(callback: (JSONObject?) -> Unit) {
                    configExecutor.execute {
                        val st = runCatching {
                            if (!::sandbox.isInitialized) {
                                sandbox = AssetBundleExtractor(this@Ma9ForegroundService).ensurePrepared()
                            }
                            PythonBridge.getRouteShareStatus(dataRootPath())
                        }.getOrNull()
                        callback(st)
                    }
                }

                override fun onResetRouteShare(callback: (Boolean, String, JSONObject?) -> Unit) {
                    PythonBridge.routes(applicationContext, "reset", JSONObject(), 0) { res ->
                        callback(res.optBoolean("ok"), res.optString("message_zh", "还原路线失败"), res.optJSONObject("status"))
                    }
                }

                override fun getCaptureSummary(): String {
                    return if (isProjectionReady) {
                        "${captureManager.captureWidth}×${captureManager.captureHeight}"
                    } else {
                        "未启动"
                    }
                }

                override fun isProjectionReady(): Boolean = isProjectionReady

                override fun buildDiagnosticSummary(): String =
                    OverlayDiagnosticSummary.buildForAndroidHost(
                        context = this@Ma9ForegroundService,
                        captureManager = captureManager,
                        dataRoot = File(dataRootPath()),
                        overlayBounds = diagnosticBounds(),
                    )

                override fun buildCompactDiagnosticCode(): String =
                    DiagnosticCodeCodec.buildForHost(
                        context = this@Ma9ForegroundService,
                        captureManager = captureManager,
                        dataRoot = File(dataRootPath()),
                    )

                override fun onExportDiagnosticBundle(callback: (Boolean, String) -> Unit) =
                    exportDiagnostic(false, callback)

                override fun onQueueConfigChanged() {
                    syncRunningQueueFromConfig()
                }
            },
        )
        ScheduledWindowAlarmReceiver.host = this
        stopObservingQueue = OverlayConfigStore(this).observeQueue {
            // A preset can change several preferences synchronously. Read the final list.
            mainHandler.removeCallbacks(syncPanel)
            mainHandler.post(syncPanel)
        }
        EmergencyStopBus.addStateListener(stateBusListener)
        Ma9Application.shizukuBackend.addStatusListener(shizukuStatusListener)
        Ma9Application.shizukuBackend.addDiagListener(shizukuDiagListener)
        Ma9Application.inputRouter.addDiagListener(shizukuDiagListener)
        Ma9AccessibilityService.windowListener = windowListener
        Ma9AccessibilityService.addConnectionListener(a11yConnectionListener)
        addLogListener(overlayLogListener)
        RunningMarker.consumeUncleanExit(
            File(dataRootPath()),
            android.os.Process.myPid(),
            allowSamePidWhenIdle = !isTaskRunning,
        )?.let { notice ->
            lastStopReason = notice.messageZh
            pendingUncleanExitNotice = notice
            recordUncleanExitNotice(notice)
        }
    }

    override fun exportMaskedDiagnostic(done: (String) -> Unit) =
        exportDiagnostic(true) { _, message -> done(message) }

    private fun diagnosticBounds(): IntArray? = runCatching {
        check(Looper.myLooper() == Looper.getMainLooper())
        overlayController.getOverlayBoundsInDisplay() ?: IntArray(4)
    }.getOrNull()

    private fun exportDiagnostic(withFrame: Boolean, callback: (Boolean, String) -> Unit) {
        val bounds = diagnosticBounds()
        configExecutor.execute {
            val bundle = runCatching {
                val data = File(dataRootPath())
                if (withFrame) DiagnosticBundleExporter.createLocalBundleWithMaskedFrame(this, captureManager, data, bounds, getRecentLogs())
                else DiagnosticBundleExporter.createLocalBundle(this, captureManager, data, bounds, getRecentLogs())
            }.getOrElse {
                val message = if (withFrame) "无法导出画面，请先在横屏游戏中运行页面自检，或改用无图导出"
                    else "生成诊断包失败，请检查可用空间"
                mainHandler.post { callback(false, message) }
                return@execute
            }
            val saved = DiagnosticBundleExporter.saveToDownloads(this, bundle)
            val label = if (bundle.hasScreenshot) "已遮挡顶栏" else "不含截图"
            broadcastLog("[诊断] 已本地打包 ${bundle.file.name}（${bundle.sizeBytes / 1024}KB，$label）")
            mainHandler.post {
                val document = !saved && DiagnosticBundleExporter.requestDocument(this, bundle)
                val chooser = !saved && !document && runCatching {
                    DiagnosticBundleExporter.launchShareChooser(this, bundle)
                }.getOrDefault(false)
                val status = when {
                    saved -> "已保存到 下载/MA9/${bundle.file.name}"
                    document -> "请选择诊断包保存位置"
                    chooser -> "已生成诊断包（$label），请选择保存方式"
                    else -> "系统未找到保存或分享诊断包的应用"
                }
                callback(saved || document || chooser, status + if ((saved || document || chooser) && withFrame) "，发送前请检查画面" else "")
            }
        }
    }

    private fun dataRootPath(): String = File(filesDir, "ma9_data").apply { mkdirs() }.absolutePath

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START_PROJECTION -> {
                val notif = buildNotification(HostRunState.IDLE, "MA9 正在初始化录屏与本地识别...")
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    startForeground(
                        NOTIFICATION_ID,
                        notif,
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION,
                    )
                } else {
                    startForeground(NOTIFICATION_ID, notif)
                }
                val resultCode = intent.getIntExtra(EXTRA_RESULT_CODE, 0)
                @Suppress("DEPRECATION")
                val data = intent.getParcelableExtra<Intent>(EXTRA_RESULT_DATA)
                if (resultCode != 0 && data != null) {
                    // The sole Python worker can be parked inside captureFrame's caller.
                    val recovering = projectionLost
                    (if (recovering) configExecutor else worker).execute {
                        runCatching {
                            if (!recovering) {
                                broadcastLog("[宿主] 正在初始化本地识别引擎...")
                                sandbox = AssetBundleExtractor(this).ensurePrepared()
                                ocrEngine?.close()
                                ocrEngine = RapidOcrEngine(sandbox.ocrModelDir)
                            }
                            synchronized(captureManager) {
                                if (activeInput !== inputSuspendController || recovering && !projectionLost) return@execute
                                captureManager.start(resultCode, data)
                                projectionLost = false
                                isProjectionReady = true
                            }
                            if (!runningFlag.get()) EmergencyStopBus.markIdle()
                            overlayController.restoreAfterDialog()
                            overlayController.show()
                            val readyMsg = "就绪 ${captureManager.displayWidth}×${captureManager.displayHeight}→${captureManager.captureWidth}×${captureManager.captureHeight}"
                            publishState(EmergencyStopBus.currentState(), if (EmergencyStopBus.isWaitingForInput())
                                inputSuspendController.waitingPrompt() else readyMsg)
                            broadcastLog("[宿主] 悬浮控制台已就绪（$readyMsg），请手动切至游戏后在悬浮窗内操作")
                        }.onFailure { err ->
                            captureManager.stop()
                            isProjectionReady = false
                            overlayController.restoreAfterDialog()
                            diagnostic(err.stackTraceToString())
                            val errMsg = "启动失败，请重新授权录制整个屏幕后再试"
                            publishState(EmergencyStopBus.currentState(), errMsg)
                            broadcastLog("[宿主] $errMsg")
                        }
                    }
                }
            }

            ACTION_RUN_TASK -> {
                val taskId = intent.getStringExtra(EXTRA_TASK_ID) ?: return START_NOT_STICKY
                val paramsJson = intent.getStringExtra(EXTRA_PARAMS_JSON) ?: "{}"
                val params = runCatching { JSONObject(paramsJson) }.getOrDefault(JSONObject())
                enqueueQueue(listOf(OverlayConfigStore.QueuedTask(taskId, params)))
            }

            ACTION_RUN_QUEUE -> {
                val raw = intent.getStringExtra(EXTRA_QUEUE_JSON)
                val items = OverlayConfigStore.deserializeQueue(raw)
                enqueueQueue(items)
            }

            ACTION_TOGGLE_OVERLAY_CONSOLE -> {
                if (isProjectionReady) {
                    overlayController.show()
                    overlayController.toggleExpanded()
                } else {
                    broadcastLog("[宿主] 尚未启动录屏权限，请先点击「启动录屏与悬浮窗」")
                }
            }

            ACTION_TEMP_HIDE_OVERLAY -> {
                defenseConfirmation.cancel()
                if (::overlayController.isInitialized) {
                    overlayController.temporarilyHideForDialog()
                }
            }

            ACTION_RESTORE_OVERLAY -> {
                if (::overlayController.isInitialized) {
                    overlayController.restoreAfterDialog()
                }
            }

            ACTION_REFRESH_THEME -> {
                if (::overlayController.isInitialized) {
                    overlayController.refreshTheme()
                }
            }

            ACTION_PAUSE_OR_RESUME -> togglePauseOrResume()

            ACTION_RESTART_LAST -> restartLastTask()

            ACTION_EMERGENCY_STOP -> {
                scheduled.cancel()
                refillConfirmation.cancel()
                defenseConfirmation.cancel()
                EmergencyStopBus.triggerStop("notification_stop")
            }

            ACTION_SHUTDOWN -> {
                scheduled.cancel()
                userShutdownRequested = true
                RunningMarker.clear(File(dataRootPath()))
                EmergencyStopBus.triggerStop("service_shutdown")
                stopSelf()
            }
        }
        return START_NOT_STICKY
    }

    private fun windowReady() = isProjectionReady && captureManager.isActive() && !userShutdownRequested &&
        !runningFlag.get() && !checkingChannels && bindingForStart == null &&
        !refillConfirmation.showing && !defenseConfirmation.showing &&
        EmergencyStopBus.currentState() in setOf(HostRunState.IDLE, HostRunState.STOPPED)

    private fun windowStatus(message: String) {
        broadcastLog("[定时] $message")
        Toast.makeText(this, message, Toast.LENGTH_LONG).show()
        val state = EmergencyStopBus.currentState()
        if (state == HostRunState.IDLE || state == HostRunState.STOPPED) publishState(state, message)
    }

    internal fun configureWindow() = scheduled.configure(::windowReady, ::windowStatus)

    internal fun openWindow(trigger: ScheduledWindowScheduler.Trigger, open: Boolean) {
        if (!open) return windowStatus("已错过定时窗口，本次未运行")
        if (!windowReady()) return windowStatus("当前正在运行或未就绪，请检查录屏授权后手动开始")
        if (getSystemService(android.app.KeyguardManager::class.java).isKeyguardLocked ||
            !getSystemService(android.os.PowerManager::class.java).isInteractive
        ) return windowStatus("屏幕已锁定或熄灭，请解锁后手动开始")
        if (trigger.slot == ScheduledWindowScheduler.DEFENSE && trigger.plan == "prepare") {
            val request = GauntletDefensePolicy.Request(GauntletDefensePolicy.PREPARE)
            if (Instant.now().atOffset(GauntletDefensePolicy.beijing).dayOfWeek != java.time.DayOfWeek.SUNDAY ||
                request.issue(Instant.now()) != null) return windowStatus("已错过本周资格赛准备时间")
            enqueueQueue(listOf(OverlayConfigStore.QueuedTask("gauntlet", request.params())),
                fromOverlay = true, click = null, scheduledStart = true)
            return
        }
        val store = OverlayConfigStore(this)
        val items = when (trigger.slot) {
            0 -> store.buildBusinessQueue()
            in 1..4 -> store.shadowQueue(trigger.slot)
            else -> return
        }
        if (trigger.plan != ScheduledWindowScheduler.plan(items)) return windowStatus("定时队列已更改，请核对后手动开始")
        windowStatus("定时窗口已到，正在核对启动条件")
        enqueueQueue(items, fromTaskPicker = true, click = null, scheduledStart = true)
    }

    private fun togglePauseOrResume() {
        if (currentSnapshot.state == HostRunState.WAITING_MAINTENANCE) {
            startAfterPreventiveStop()
            return
        }
        if (defenseActive() && EmergencyStopBus.currentState() == HostRunState.RUNNING) {
            EmergencyStopBus.triggerStop("擂台已停止，请核对进度后重新启动")
            return
        }
        when (EmergencyStopBus.currentState()) {
            HostRunState.RUNNING -> EmergencyStopBus.pause("user_pause")
            HostRunState.PAUSED -> {
                overlayController.prepareRun()
                if (inputSuspendController.activeRunRequiresInput) inputSuspendController.resumeByUser()
                else EmergencyStopBus.resume("user_resume")
            }
            HostRunState.WAITING_INPUT -> checkRecovery(true)
            else -> Unit
        }
    }

    private fun taskRequiresInput(taskId: String, params: JSONObject): Boolean =
        taskId !in setOf("screen_probe", "clear_interrupted", "latency_probe", "webhook_test") &&
            params.optString("mode") != "inspect"

    private fun restartLastTask(fromOverlay: Boolean = false) {
        if (lastQueue.isEmpty()) {
            broadcastLog("[宿主] 暂无上次任务记录，请在悬浮控制台勾选任务后点击运行")
            return
        }
        val currentPolicy = OverlayConfigStore(this).accountConflictPolicy
        enqueueQueue(lastQueue.map {
            val params = JSONObject(it.params.toString())
            if (params.has("account_conflict_policy")) params.put("account_conflict_policy", currentPolicy)
            it.copy(params = params)
        }, fromOverlay = fromOverlay, fromTaskPicker = false, replay = true)
    }

    private fun startHumanRecording(eventId: String?) {
        val channel = Ma9Application.inputRouter.humanInput()
        val missing = RecordingSession.missing(isProjectionReady && captureManager.isActive(),
            Ma9AccessibilityService.isConnected(), channel != null)
        if (missing != null || channel == null || !windowReady() || !runningFlag.compareAndSet(false, true)) {
            Toast.makeText(this, missing ?: "请先结束当前任务或等待启动检查完成，再点开启录制", Toast.LENGTH_LONG).show()
            return
        }
        val control = RecordingSession(overlayController::recordingStatus)
        activeTaskId = "human_record"
        isTaskRunning = true
        EmergencyStopBus.resetForNewRun()
        overlayController.prepareRun()
        overlayController.beginTelemetry("录制", 1)
        control.arm()
        publishState(HostRunState.RUNNING, "待进局录制，请在游戏内手动开跑")
        worker.execute {
            val recording = LightweightRouteRecorder(android.os.SystemClock::uptimeMillis)
            val steps = mutableListOf<CustomEventTapeManager.Step>()
            if (eventId != null) recording.tapeSink = { step ->
                check(steps.size < 4096)
                steps.add(step)
            }
            var failure = "未取得完整路线，请在进入加载页前开启录制并保持游戏在前台"
            val result = runCatching {
                EmergencyStopBus.awaitComposition()
                if (!::sandbox.isInitialized) sandbox = AssetBundleExtractor(this).ensurePrepared()
                val deadline = android.os.SystemClock.uptimeMillis() + 120_000
                var game: String? = null
                while (control.phase == RecordingSession.Phase.ARMED && !EmergencyStopBus.isStopping() &&
                    android.os.SystemClock.uptimeMillis() < deadline) {
                    game = Ma9Application.shizukuBackend.recoveryWindow(EmergencyStopBus.captureEpoch())
                    if (game in BoundGameClient.MAINLAND_CHANNELS) break
                    Thread.sleep(300)
                }
                check(game in BoundGameClient.MAINLAND_CHANNELS && !EmergencyStopBus.isStopping()) { "game_missing" }
                val engine = ocrEngine ?: RapidOcrEngine(sandbox.ocrModelDir).also { ocrEngine = it }
                PythonBridge(sandbox, captureManager, engine, inputBackend,
                    prioritySource = { OverlayConfigStore(this).carPriorityOverridesJson }, boundGame = checkNotNull(game), requiresInput = false,
                    observing = true, overlayDisplayBoundsProvider = overlayController::getOverlayBoundsInDisplay,
                    actionBannerBoundsProvider = overlayController::getActionBannerBoundsInDisplay,
                    captureStealth = overlayController::isCaptureStealth,
                    raceInFlightChanged = ::updateRaceInFlight, hudProgress = overlayController::hudProgress,
                    onRaceStart = { _, track -> overlayController.raceTrack(track) }, onLogMessage = {})
                    .recordHuman(recording, channel, control) {
                        if (eventId == null) recording.eventCount() else steps.size
                    }
            }.onFailure {
                diagnostic(it.javaClass.simpleName)
                failure = when (it.message) {
                    "sampling_failed" -> "未能读取触控，请重新连接 Shizuku 再录制"
                    "game_missing" -> "未检测到游戏，请切到国服游戏菜单后重新开启录制"
                    else -> failure
                }
            }.getOrNull()?.takeIf {
                it.optBoolean("ok") && !EmergencyStopBus.isStopping() && (eventId == null || steps.isNotEmpty())
            }
            updateRaceInFlight(false)
            activeTaskId = null
            if (result != null && eventId == null) {
                routeRecorder = recording
                pendingRoute = result
            }
            isTaskRunning = false
            val message = when {
                result != null -> "本局录制完成"
                control.phase == RecordingSession.Phase.CANCELLED -> "已取消待命录制"
                projectionLost -> "截屏授权已断开，请回 MA9 首页重新授权"
                control.phase == RecordingSession.Phase.FINISHING && steps.isEmpty() && eventId != null ->
                    "尚未记录到操作，请重新录制并在进局后手动操作"
                else -> failure
            }
            control.close()
            overlayController.recordingStatus(null)
            EmergencyStopBus.markStopped(message)
            runningFlag.set(false)
            mainHandler.post {
                if (activeInput !== inputSuspendController || runningFlag.get()) return@post
                if (result != null && eventId != null) {
                    com.ma9.host.overlay.OverlayRouteShareUi.finishTape(this, eventId, result, steps)
                } else if (result != null) com.ma9.host.overlay.OverlayRouteShareUi.show(this, result)
                else Toast.makeText(this, message, Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun currentActiveLabel(): String {
        if (activeTaskId == "human_record") return "实操录制本局"
        if (activeParams.opt("credit_sink_mode") == true) return "等油刷战利品金币"
        val base = activeHotQueue?.currentDisplayName().orEmpty().ifEmpty { taskLabelOf(activeTaskId, activeParams) }
        if (base.isEmpty()) return ""
        return if (activeQueueTotal > 1 && activeQueueIndex > 0) {
            "[$activeQueueIndex/$activeQueueTotal] $base"
        } else {
            base
        }
    }

    private fun queueSummaryLabel(items: List<OverlayConfigStore.QueuedTask>): String {
        if (items.isEmpty()) return ""
        if (items.size == 1) return items[0].displayName.ifEmpty { taskLabelOf(items[0].taskId, items[0].params) }
        return "队列（${items.size}项）"
    }

    private fun launchGame(pkg: String, overlay: Boolean): Boolean {
        val entry = BoundGameClient.channels[pkg] ?: return false
        val resolved = runCatching { packageManager.getLaunchIntentForPackage(pkg)?.component?.flattenToString() }.getOrNull()
        val host = MainActivity.isForeground
        val sent = GameRunStart.launchers(pkg, resolved).any { name ->
            val component = android.content.ComponentName.unflattenFromString(name) ?: return@any false
            val intent = Intent.makeMainActivity(component)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED)
            runCatching {
                if (host) MainActivity.startExternalActivityIfForeground(intent)
                else if (overlay && android.provider.Settings.canDrawOverlays(this) && EmergencyStopBus.captureEpoch() >= 0L) {
                    startActivity(intent)
                    true
                } else false
            }.onFailure {
                android.util.Log.w("MA9-Start", "Launcher: ${(it.cause ?: it).javaClass.simpleName}")
            }.getOrDefault(false)
        }
        android.util.Log.i("MA9-Start", "target=$pkg host=$host overlay=$overlay requested=$sent")
        val source = if (host) "主界面" else "悬浮窗"
        broadcastLog("[启动] $source → ${entry.labelZh}：${if (sent) "已请求，等待前台" else "未发出"}")
        return sent
    }

    private fun enqueueQueue(
        requested: List<OverlayConfigStore.QueuedTask>,
        fromOverlay: Boolean = false,
        fromTaskPicker: Boolean = fromOverlay,
        confirmed: List<TicketRefillPolicy.Request>? = null,
        confirmedDue: OffsetDateTime? = null,
        bindingAttempted: Boolean = false,
        checkedPackages: List<String>? = null,
        // Capture before any asynchronous package checks, binding or queue confirmations.
        click: StartupObservation? = if (fromOverlay || fromTaskPicker)
            Ma9AccessibilityService.instance?.startupObservation else null,
        replay: Boolean = false,
        scheduledStart: Boolean = false,
        manualStartAt: Long? = if (scheduledStart) null else System.currentTimeMillis(),
    ) {
        val mode = Ma9Application.inputRouter.mode
        val shell = Ma9Application.shizukuBackend
        if (bindingForStart != null && (!shell.allowStartup(mode) ||
                (mode == InputMode.AUTO && Ma9AccessibilityService.isConnected()))) bindingForStart = null
        if (bindingForStart != null || checkingChannels) return
        if (!overlayController.allowLaunch()) return
        if (refillConfirmation.showing || defenseConfirmation.showing) return
        huntAdvice.cancel()
        val defense = runCatching { GauntletDefensePolicy.request(requested, fromOverlay) }.getOrElse {
            broadcastLog("[擂台] 请在北京时间周末从悬浮窗单独启动防守，卡擂台需重新确认")
            return
        }
        val garageScan = requested.any { it.taskId == "garage_scan" }
        if (garageScan && (!fromOverlay || requested.size != 1 || scheduledStart || replay ||
                requested.single().params.length() != 0)) return
        val directTest = requested.any { it.taskId == "route_test" }
        if (directTest && (!fromOverlay || requested.size != 1 || scheduledStart || replay ||
                !validDirectTest(requested.single().params))) return
        val cycleRequest = requested.firstOrNull { it.taskId == "basic_cycle" }?.params
        if (cycleRequest != null) {
            val kind = cycleRequest.optString("kind")
            val live = kind in setOf("once", "regular", "night", "test")
            val scope = cycleRequest.opt("scope")
            val scopeValid = scope == "all" || (
                kind != "test" && scope is String &&
                    scope in setOf("skip_classic", "skip_trial", "loot_only")
            )
            val hasTarget = cycleRequest.has("target_races") && !cycleRequest.isNull("target_races")
            val rawTarget = if (hasTarget) cycleRequest.opt("target_races") else null
            val targetValid = !hasTarget || (
                rawTarget is Int && rawTarget in 1..100 && kind in setOf("once", "regular", "night")
            )
            if (!fromOverlay || requested.size != 1 || !live || !targetValid || !scopeValid ||
                (kind == "test" && !com.ma9.host.BuildConfig.DEBUG) ||
                cycleRequest.opt("mode") != "race") {
                broadcastLog("[轮转] 请从悬浮窗多人项目单独启动")
                return
            }
        }
        if (requested.isEmpty()) {
            broadcastLog("[宿主] 未勾选任何可执行任务，请在任务列表至少勾选一项")
            return
        }
        if (requested.distinctBy { it.taskInstanceId }.size != requested.size) {
            windowStatus("同一任务重复加入队列，请检查任务列表")
            return
        }
        val recoverInterrupted = requested.any { it.taskId == "clear_interrupted" }
        if (recoverInterrupted && (!fromOverlay || requested.size != 1 || requested[0].params.length() != 0)) {
            broadcastLog("[上局核对] 请从悬浮窗工具页单独启动")
            return
        }
        val qualifier = requested.any { it.taskId == "gauntlet" && it.params.opt("event") == "qualifier" }
        val rankClaim = requested.any { it.params.opt("event") == "rank_rewards" }
        if (rankClaim && (!fromOverlay || requested.size != 1 ||
                !QueueResultProof.isRankRewardsRequest(requested[0].taskId, requested[0].params))) {
            broadcastLog("[领奖] 请从每日赛事单独启动领取，不能附带发车或补票")
            return
        }
        if (qualifier && (!fromOverlay || requested.size != 1 || requested[0].params.opt("mode") != "race" ||
                    requested[0].params.opt("rounds") != 1)) {
            broadcastLog("[擂台] 请从任务页单独启动资格赛，结束后停在结果页")
            return
        }
        // Skip closed slots before opening the game or asking for a paid refill grant.
        val store = OverlayConfigStore(this)
        if (!requested.all(store::validCupSelection)) {
            broadcastLog("[杯赛] 杯赛组合无效或补票范围已变化，请重新选择")
            return
        }
        val launchTime = Instant.now()
        val items = requested.filterNot { item ->
            val closed = store.isClosed(item, launchTime)
            if (closed) broadcastLog("[队列] ${taskLabelOf(item.taskId, item.params)} 当前非开放日，已自动跳过")
            closed
        }
        if (items.isEmpty()) {
            Toast.makeText(this, "活动未开放或已结束，已自动跳过", Toast.LENGTH_SHORT).show()
            return
        }
        val needsScreen = items.any { GameRunStart.requiresScreen(it.taskId) }
        fun inputsOffline() = GameRunStart.inputsOffline(Ma9AccessibilityService.isConnected(), shell.remoteUid())
        if (needsScreen && inputsOffline()) {
            DiagnosticEnvironmentHealth.recordStartup(StartBlock.INPUT)
            broadcastLog("[启动] ${GameRunStart.INPUT_OFFLINE}")
            Toast.makeText(this, GameRunStart.INPUT_OFFLINE, Toast.LENGTH_LONG).show()
            return
        }
        if (needsScreen && windowBlocked()) {
            DiagnosticEnvironmentHealth.recordStartup(StartBlock.WINDOW)
            DiagnosticEnvironmentHealth.recordWindow(true, false)
            broadcastLog(GameRunStart.FULLSCREEN_REQUIRED)
            Toast.makeText(this, GameRunStart.FULLSCREEN_REQUIRED, Toast.LENGTH_LONG).show()
            return
        }
        // Resolve packages off the UI thread before any binding, confirmation or run is started.
        if (needsScreen && checkedPackages == null) {
            if (runningFlag.get()) {
                broadcastLog("[宿主] 上一任务尚未结束，请先停止")
                return
            }
            val snapshot = items.map { it.snapshot() }
            checkingChannels = true
            val state = EmergencyStopBus.currentState()
            val stopping = EmergencyStopBus.isStopping()
            worker.execute {
                val selection = runCatching {
                    val packages = HostChannelAndRulesHelper.detectInstalledMainlandPackages(this)
                    val doc = HostChannelAndRulesHelper.channelDoc(File(dataRootPath()), packages)
                    Triple(packages, HostChannelAndRulesHelper.needsChoice(doc),
                        doc.optString("selected_package") == BoundGameClient.MANUAL)
                }.getOrNull()
                mainHandler.post {
                    checkingChannels = false
                    if (worker.isShutdown || userShutdownRequested || runningFlag.get() || mode != Ma9Application.inputRouter.mode ||
                        state != EmergencyStopBus.currentState() || stopping != EmergencyStopBus.isStopping()) return@post
                    if (selection == null) {
                        DiagnosticEnvironmentHealth.recordStartup(StartBlock.CHANNEL)
                        Toast.makeText(this, "无法核对游戏版本，请返回主界面检查游戏渠道", Toast.LENGTH_LONG).show()
                        return@post
                    }
                    val (packages, ambiguous, manual) = selection
                    if (manual && (scheduledStart || !(fromOverlay || fromTaskPicker) || MainActivity.isForeground)) {
                        broadcastLog(GameRunStart.MANUAL_HINT)
                        Toast.makeText(this, GameRunStart.MANUAL_HINT, Toast.LENGTH_LONG).show()
                        return@post
                    }
                    if (ambiguous) {
                        DiagnosticEnvironmentHealth.recordStartup(StartBlock.CHANNEL)
                        broadcastLog("[启动] ${QueueRunPolicy.MULTIPLE_CHANNELS}")
                        Toast.makeText(this, QueueRunPolicy.MULTIPLE_CHANNELS, Toast.LENGTH_LONG).show()
                        overlayController.setExpanded(false)
                        runCatching {
                            startActivity(Intent(this, MainActivity::class.java).setAction(MainActivity.PICK_CHANNEL)
                                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP))
                        }
                    } else enqueueQueue(snapshot, fromOverlay, fromTaskPicker, confirmed, confirmedDue, bindingAttempted, packages, click, replay, scheduledStart, manualStartAt)
                }
            }
            return
        }
        val installed = checkedPackages.orEmpty()
        // Pre-flight validation across the whole queue before claiming the worker slot.
        for (item in items) {
            val lbl = taskLabelOf(item.taskId, item.params)
            if (item.taskId != "webhook_test" && !isProjectionReady) {
                DiagnosticEnvironmentHealth.recordStartup(StartBlock.PROJECTION)
                broadcastLog("[宿主] 无法启动「$lbl」：请先在主界面点击「启动录屏与悬浮窗」")
                return
            }
            if (item.taskId == "engine_preview" || item.params.opt("mode") == "preview" ||
                item.taskId == "daily_loot" && item.params.opt("mode") == "select") {
                broadcastLog("[宿主] 该运行档位已移除，请重新选择任务")
                return
            }
            if (GameRunStart.requiresScreen(item.taskId) && !inputBackend.isReady()) {
                if (!bindingAttempted && !runningFlag.get() && shell.allowStartup(mode) && shell.remoteUid() < 0) {
                    val request = Any()
                    bindingForStart = request
                    val state = EmergencyStopBus.currentState()
                    val stopping = EmergencyStopBus.isStopping()
                    configExecutor.execute {
                        if (mode == Ma9Application.inputRouter.mode) shell.awaitStartupBinding(mode)
                        mainHandler.post {
                            if (bindingForStart !== request) return@post
                            bindingForStart = null
                            if (mode == Ma9Application.inputRouter.mode && !worker.isShutdown && !userShutdownRequested && !runningFlag.get() &&
                                state == EmergencyStopBus.currentState() && stopping == EmergencyStopBus.isStopping())
                                enqueueQueue(items, fromOverlay, fromTaskPicker, confirmed, confirmedDue, true, click = click, replay = replay, scheduledStart = scheduledStart, manualStartAt = manualStartAt)
                        }
                    }
                    return
                }
                val hint = if (mode != InputMode.SHIZUKU && OnboardingGuideHelper.frozen(this))
                    OnboardingGuideHelper.FROZEN else OnboardingGuideHelper.missingInput(mode)
                DiagnosticEnvironmentHealth.recordStartup(StartBlock.INPUT)
                broadcastLog("[宿主] 无法启动「$lbl」，$hint")
                Toast.makeText(this, hint, Toast.LENGTH_LONG).show()
                return
            }
        }

        val grants = runCatching {
            for (item in items) {
                val live = item.params.opt("live_card_id") as? String ?: continue
                val card = requireNotNull(store.card("live:$live"))
                require(card.runtimeTaskId == item.taskId &&
                    (card.category == "treasure" || card.eventKey == item.params.opt("event")))
            }
            TicketRefillPolicy.requests(items, fromTaskPicker, replay, store::ticketRefillLimit)
        }.getOrElse {
            broadcastLog("[补票] 设置与本次任务不符，请在对应赛事重新选择")
            return
        }
        if (confirmed != null && confirmed != grants) return
        if (defense?.hold == true) {
            if (confirmedDue == null) {
                if (runningFlag.get()) {
                    broadcastLog("[擂台] 上一任务正在运行，请先停止")
                    return
                }
                if (!defenseConfirmation.ask(defense) { due ->
                        enqueueQueue(listOf(OverlayConfigStore.QueuedTask("gauntlet", defense.params())),
                            fromOverlay = true, confirmedDue = due, checkedPackages = checkedPackages, click = click, manualStartAt = manualStartAt)
                    }) broadcastLog("[擂台] 无法在前台确认进组，任务未启动")
                return
            }
            if (!defenseConfirmation.consume(defense) || defense.due(Instant.now()) != confirmedDue) return
        } else if (confirmedDue != null) return
        if (grants.any { it.paid } && confirmed == null) {
            if (runningFlag.get()) {
                broadcastLog("[补票] 上一任务正在运行，请先停止")
                return
            }
            val snapshot = items.map { it.snapshot() }
            val shown = refillConfirmation.ask(grants) {
                enqueueQueue(snapshot, fromOverlay, fromTaskPicker, confirmed = grants, click = click, scheduledStart = scheduledStart, manualStartAt = manualStartAt)
            }
            if (!shown) broadcastLog("[补票] 无法显示蓝币授权，任务未启动")
            return
        }
        if (!runningFlag.compareAndSet(false, true)) {
            val curState = EmergencyStopBus.currentState()
            val hint = when (curState) {
                HostRunState.STOPPING -> "上一任务正在收尾，请稍候 1 秒后再点"
                HostRunState.PAUSED -> "当前任务已暂停，请先点「继续」或「停止」"
                HostRunState.WAITING_INPUT -> "当前任务正在等待触控恢复，请先点「继续」或「停止」"
                else -> "当前「${currentActiveLabel()}」正在运行，请先停止后再切任务"
            }
            broadcastLog("[宿主] $hint")
            return
        }

        val queueCopy = items.map { it.snapshot() }
        val hotSyncEligible = !scheduledStart && fromTaskPicker && !fromOverlay && defense == null && cycleRequest == null &&
            !qualifier && !rankClaim && !recoverInterrupted
        val hotQueue = if (cycleRequest == null) QueueHotSync(queueCopy, hotSyncEligible) else null
        activeHotQueue = hotQueue
        isTaskRunning = true
        lastQueue = if (!garageScan && !scheduledStart && !directTest && !recoverInterrupted && QueueRunPolicy.canReuseRequests(grants, defense)) queueCopy else emptyList()
        // Overlay-only requests must still pass the overlay launch guards on replay.
        lastTaskId = when {
            lastQueue.isEmpty() || defense != null || cycleRequest != null || qualifier || rankClaim -> null
            queueCopy.size == 1 -> queueCopy[0].taskId
            else -> "queue"
        }
        lastTaskLabelCache = queueSummaryLabel(queueCopy)
        activeQueueTotal = queueCopy.size
        activeQueueIndex = 1
        activeTaskId = queueCopy[0].taskId
        activeParams = queueCopy[0].params
        // The worker owns the journal. Never call Python from the overlay UI thread.
        val finishSignal = if (cycleRequest?.optString("mode") == "race") AtomicBoolean(false) else null
        cycleFinish = finishSignal
        EmergencyStopBus.resetForNewRun()
        updateRaceInFlight(false)
        // Restore ball visibility and touchability inside the same barrier as the launch collapse.
        overlayController.prepareRun()
        inputSuspendController.beginRun(taskRequiresInput(queueCopy[0].taskId, queueCopy[0].params))

        val startLabel = currentActiveLabel()
        overlayController.beginTelemetry(startLabel, queueCopy.first().params.optInt("rounds"))
        if (inputSuspendController.evaluateNow()) {
            publishState(HostRunState.RUNNING, "运行中：$startLabel")
        }
        if (queueCopy.size > 1) {
            val names = queueCopy.joinToString(" → ") { it.displayName.ifEmpty { taskLabelOf(it.taskId, it.params) } }
            broadcastLog("[队列] ▶ 开始顺序执行 ${queueCopy.size} 项任务：$names")
        } else {
            val stop = if (Ma9AccessibilityService.isConnected()) "音量下键、悬浮窗或通知栏" else "悬浮窗或通知栏"
            broadcastLog("[启动] ▶ 已开始「$startLabel」（可通过${stop}停止）")
        }

        worker.execute {
            var focusCheck: java.util.concurrent.ScheduledFuture<*>? = null
            var finalDetail = "已结束"
            var isolatedSkips = 0
            var huntMessage: String? = null
            var offerHold = false
            val policy = QueueRunPolicy()
            var rotation: com.chaquo.python.PyObject? = null
            var rotationEmergency = false
            var rotationStopReason: String? = null
            try {
                firstAnomalyFreezer.beginRun(File(dataRootPath()))
                EmergencyStopBus.awaitComposition()
                val channels = GameRunStart.Channels(mode, Ma9AccessibilityService.isConnected()) {
                    if (Ma9Application.inputRouter.isDegradedToAccessibility || !shell.allowStartup(mode)) -1
                    else shell.remoteUid()
                }
                val initialService = Ma9AccessibilityService.instance
                fun startupWindow(): String? {
                    val service = Ma9AccessibilityService.instance ?: return null
                    if (!needsScreen || !channels.usesAccessibility)
                        return service.foregroundWindow
                    // A rebind during launch loses history; require a fresh game event.
                    return service.startupObservation.packageSince(click, packageName)
                        ?: if (service === initialService) "" else null
                }
                val selectedGame = GameRunStart.target(
                    File(dataRootPath()), installed,
                    Ma9AccessibilityService.lastObservedTargetPackage,
                    startupWindow(),
                )
                val manual = selectedGame == BoundGameClient.MANUAL
                val scoped = manual || selectedGame !in BoundGameClient.MAINLAND_CHANNELS && BoundGameClient.known(selectedGame)
                val home = if (scoped) runCatching {
                    Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME).resolveActivity(packageManager)?.packageName
                }.getOrNull() else null
                var boundSessionTarget: String? = null
                var shellFocus: String? = null
                var blocked = false
                var offline = needsScreen && inputsOffline()
                fun screenReady(allowed: () -> Boolean = { true }) = !needsScreen || !offline && GameRunStart.awaitScreenReady(
                    selectedGame, { MainActivity.isForeground }, {
                        // Resize schedules another overlay composition and invalidates the input epoch.
                        val wide = captureManager.refreshGeometryAndCheckLandscape()
                        EmergencyStopBus.awaitComposition()
                        isProjectionReady && captureManager.isActive() && if (manual) {
                            wide || captureManager.hasFreshLandscapeFrame()
                        } else wide && captureManager.captureWidth > captureManager.captureHeight
                    },
                    stopping = {
                        offline = inputsOffline() || channels.usesAccessibility && !Ma9AccessibilityService.isConnected()
                        EmergencyStopBus.isStopping() || offline || !allowed()
                    },
                    paused = EmergencyStopBus::isPaused,
                    gameForeground = {
                        if (scoped) {
                            val window = if (channels.usesAccessibility) {
                                val service = Ma9AccessibilityService.instance
                                when {
                                    !manual -> service?.manualWindow?.focus
                                    service == null || MainActivity.isForeground || !isProjectionReady -> null
                                    boundSessionTarget != null -> service.windowFor(boundSessionTarget)
                                    else -> service.manualWindow.start()
                                }
                            } else shell.startupWindow(mode, scoped = true).also { shellFocus = it }
                            val candidate = GameRunStart.bindSession(window, selectedGame, packageName, home)
                            if (candidate != null && boundSessionTarget == null) boundSessionTarget = candidate
                            candidate != null && candidate == boundSessionTarget
                        } else channels.foreground(selectedGame, startupWindow()) {
                            shell.startupWindow(mode).also { shellFocus = it }
                        }
                    },
                    accessibilityOnly = channels.accessibilityOnly,
                    autoAccessibility = channels.autoAccessibility,
                    targetInstalled = !directTest && selectedGame in installed,
                    fromOverlay = fromOverlay || fromTaskPicker,
                    windowBlocked = { windowBlocked(shellFocus).also { blocked = it } },
                    launch = { !directTest && launchGame(it, fromOverlay || fromTaskPicker) },
                    fallback = retry@{
                        if (directTest || !shell.allowStartup(mode)) return@retry false
                        val sent = shell.launchGame(it, mode)
                        if (directTest || !shell.allowStartup(mode)) return@retry false
                        android.util.Log.i("MA9-Start", "target=$it shizukuRequested=$sent")
                        broadcastLog("[启动] Shizuku 补拉${if (sent) "已请求，等待前台" else "未确认，请检查授权或手动打开游戏"}")
                        sent
                    },
                )
                var parkedMs = 0L
                fun queueClock() = System.nanoTime() / 1_000_000L - parkedMs
                val guard = MaintenanceWait(store)
                if (needsScreen && !directTest) guard.beginQueue(manualStartAt)
                maintenance = guard
                if (!::sandbox.isInitialized) sandbox = AssetBundleExtractor(this).ensurePrepared()
                PythonBridge.configureState(sandbox.dataRoot)
                fun probe(deadline: Long): Boolean {
                    fun allowed() = store.maintenanceReconnectConfirmed && System.currentTimeMillis() < deadline &&
                        !EmergencyStopBus.isStopping() && !EmergencyStopBus.isPaused() && !EmergencyStopBus.isWaitingForInput()
                    if (!allowed()) return false
                    if (!manual) launchGame(selectedGame, true)
                    offline = inputsOffline()
                    if (!allowed() || !screenReady(::allowed)) return false
                    val observer = PythonBridge(sandbox, captureManager,
                        ocrEngine ?: RapidOcrEngine(sandbox.ocrModelDir).also { ocrEngine = it },
                        inputBackend, { store.carPriorityOverridesJson }, boundGame = boundSessionTarget ?: selectedGame,
                        requiresInput = false, observing = true, probeAllowed = ::allowed,
                        captureStealth = overlayController::isCaptureStealth,
                        overlayStealthSetter = overlayController::setCaptureStealth,
                        canHideForFrame = overlayController::canHideForFrame,
                        restoreAfterFrame = overlayController::restoreAfterFrame,
                        actionBannerBoundsProvider = overlayController::getActionBannerBoundsInDisplay,
                        overlayDisplayBoundsProvider = overlayController::getOverlayBoundsInDisplay, onLogMessage = {})
                    while (allowed()) {
                        val state = observer.probeMaintenance()
                        when {
                            state.startsWith("maintenance:") -> {
                                guard.notice(state.substringAfter(':'))
                                return false
                            }
                            state == "blocked" -> return false
                            state == "home" -> return allowed()
                        }
                        Thread.sleep(1500)
                    }
                    return false
                }
                fun park(): Boolean {
                    if (!needsScreen || directTest || !guard.due(raceInFlight)) return false
                    val before = queueClock()
                    recoveryTarget = null
                    inputBackend.releaseAll()
                    overlayController.setCaptureStealth(false)
                    val resumed = guard.await(raceInFlight, { message ->
                        if (EmergencyStopBus.currentState() == HostRunState.RUNNING)
                            publishState(HostRunState.WAITING_MAINTENANCE, message, message)
                        broadcastLog(message)
                    }) { deadline ->
                        runCatching { probe(deadline) }.onFailure { diagnostic(it.javaClass.simpleName) }.getOrDefault(false)
                    }
                    parkedMs += queueClock() - before
                    if (resumed && guard.manualRunOverrideForEpoch) {
                        check(screenReady()) { QueueRunPolicy.LANDSCAPE }
                        val message = "[周四维护] 已手动继续，恢复运行，遇维护公告仍会停机"
                        publishState(HostRunState.RUNNING, message)
                        broadcastLog(message)
                    } else if (resumed) {
                        val message = "[维护] 已进入主页，恢复原队列"
                        publishState(HostRunState.RUNNING, message)
                        broadcastLog(message)
                        PythonBridge.syncSeasonRules(applicationContext) { broadcastLog("[维护避让] $it") }
                    }
                    return resumed
                }
                val ready = (park() || !EmergencyStopBus.isStopping() && screenReady())
                val boundGame = boundSessionTarget ?: shellFocus?.takeIf { BoundGameClient.session(it) != null } ?: selectedGame
                val channelPackage = BoundGameClient.session(boundGame)?.packageName ?: boundGame
                if (ready && needsScreen && channelPackage.contains('.')) {
                    PythonBridge.configureChannel(sandbox.dataRoot, channelPackage)
                }
                if (garageScan && ready) check(channelPackage.contains('.')) { "请先锁定游戏渠道" }
                if (needsScreen) {
                    recoveryTarget = boundGame
                    DiagnosticEnvironmentHealth.recordWindow(blocked, ready && !channels.usesAccessibility && !shellFocus.isNullOrBlank())
                    android.util.Log.i("MA9-Start", "target=$selectedGame ready=$ready")
                }
                if (EmergencyStopBus.isStopping()) {
                    finalDetail = "已停止（${reasonLabelOf(EmergencyStopBus.lastReason)}）· 点↻可重开"
                    return@execute
                }
                if (!ready) {
                    val (reason, hint) = when {
                        blocked -> StartBlock.WINDOW to GameRunStart.FULLSCREEN_REQUIRED
                        offline -> StartBlock.INPUT to if (inputsOffline()) GameRunStart.INPUT_OFFLINE else QueueRunPolicy.ACCESSIBILITY_LOST
                        manual -> StartBlock.LANDSCAPE to GameRunStart.MANUAL_HINT
                        else -> StartBlock.LANDSCAPE to QueueRunPolicy.LANDSCAPE
                    }
                    DiagnosticEnvironmentHealth.recordStartup(reason)
                    finalDetail = hint
                    broadcastLog("[启动] $finalDetail")
                    return@execute
                }
                if (needsScreen) {
                    DiagnosticEnvironmentHealth.recordStartup(null)
                    focusCheck = focusMonitor.scheduleWithFixedDelay({
                        runCatching { checkRunningFocus() }.onFailure { diagnostic(it.toString()) }
                    }, 1500, 1500, java.util.concurrent.TimeUnit.MILLISECONDS)
                }
                fun maintenanceBoundary(): Boolean {
                    val parked = park()
                    if (parked) recoveryTarget = boundGame
                    return parked
                }
                val rhythm = OverlayPrefs(this)
                val rest = rhythm.restSeconds
                val quiet = rhythm.quietMidnight && !directTest && defense == null
                fun waitForBoundary(minutes: Int = 0, expired: () -> Boolean = { false }) {
                    val until = android.os.SystemClock.elapsedRealtime() + minutes * 60_000L
                    var previous = ""
                    while (!EmergencyStopBus.waitIfPausedOrStopping() && !expired()) {
                        maintenanceBoundary()
                        val label = when {
                            quiet && QueueRunPolicy.quietAt(java.time.LocalTime.now(GauntletDefensePolicy.beijing)) ->
                                "跨日静默中，等待北京时间 00:05 刷新"
                            android.os.SystemClock.elapsedRealtime() < until && finishSignal?.get() != true ->
                                "本轮完成，休息 $minutes 分钟"
                            else -> break
                        }
                        if (label != previous) overlayController.updateStatusLine(label)
                        previous = label
                        Thread.sleep(250L)
                    }
                }
                fun restBetween(expired: () -> Boolean = { false }) {
                    if (rest == 0 || EmergencyStopBus.isStopping()) return
                    overlayController.updateStatusLine("休息 $rest 秒，可随时停止")
                    val until = android.os.SystemClock.elapsedRealtime() + rest * 1000L
                    while (!EmergencyStopBus.waitIfPausedOrStopping() && !expired() && finishSignal?.get() != true) {
                        maintenanceBoundary()
                        val remaining = until - android.os.SystemClock.elapsedRealtime()
                        if (remaining <= 0) break
                        Thread.sleep(minOf(remaining, 150L))
                    }
                }
                val tasks = if (cycleRequest == null) {
                    val hq = checkNotNull(hotQueue)
                    sequence {
                        var cooling: FuelCooldown? = null
                        var refreshAt = 0L
                        var triedSinkUntil = 0L
                        while (!EmergencyStopBus.waitIfPausedOrStopping()) {
                            maintenanceBoundary()
                            if (EmergencyStopBus.isStopping()) break
                            val now = System.currentTimeMillis()
                            if (store.dailyResetRerunEnabled && hq.dailyDue(now))
                                broadcastLog("[跨日刷新] 北京时间已过 08:00，重新执行日常任务")
                            when (val next = hq.poll(now, queueClock(), store.dailyResetRerunEnabled)) {
                                null -> {
                                    if (cooling != null) finalDetail = "队列已结束，没有待续刷的任务"
                                    break
                                }
                                is QueueHotSync.Step.Wait -> {
                                    val readySec = next.readyAtMs / 1000
                                    if (store.idleLootCreditSinkEnabled && readySec != triedSinkUntil) {
                                        val sink = MaintenanceSchedulePolicy.creditSink(true, now / 1000, readySec,
                                            store.buildParamsFor("daily_loot"))
                                        if (sink != null) {
                                            triedSinkUntil = readySec
                                            store.addPassPerks(sink.taskId, sink.params)
                                            broadcastLog("[等油] 空窗期临时刷战利品金币，主车回油后切回")
                                            yield(QueueHotSync.Step.Run(0, sink, null, readySec))
                                            cooling = null
                                            continue
                                        }
                                    }
                                    if (cooling == null || now >= refreshAt || cooling.detail != currentSnapshot.detail) {
                                        activeTaskId = next.task.taskId
                                        activeParams = next.task.params
                                        activeQueueIndex = 0
                                        val name = next.task.displayName.ifBlank { taskLabelOf(next.task.taskId, next.task.params) }
                                        cooling = FuelCooldown.at(name, next.count, next.readyAtMs - now)
                                        if (cooling != null && EmergencyStopBus.currentState() == HostRunState.RUNNING) {
                                            publishState(HostRunState.RUNNING, cooling.detail, cooling.hud)
                                            refreshAt = now + 5000L
                                        }
                                    }
                                    hq.awaitFuel(next.readyAtMs)
                                }
                                is QueueHotSync.Step.Run -> {
                                    triedSinkUntil = 0
                                    if (cooling != null && EmergencyStopBus.currentState() == HostRunState.RUNNING)
                                        publishState(HostRunState.RUNNING, "回到任务队列，准备继续运行")
                                    cooling = null
                                    yield(next)
                                }
                            }
                        }
                        if (EmergencyStopBus.isStopping())
                            finalDetail = "已停止（${reasonLabelOf(EmergencyStopBus.lastReason)}）"
                    }
                } else {
                    val targetRaces: Int? = if (cycleRequest.has("target_races") && !cycleRequest.isNull("target_races")) {
                        cycleRequest.optInt("target_races", 0).takeIf { it > 0 }
                    } else null
                    val cycle = com.chaquo.python.Python.getInstance().getModule("ma9_agent.basic_cycle")
                        .callAttr("new_cycle", sandbox.dataRoot.absolutePath, cycleRequest.getString("kind"),
                            QueueRunPolicy.enginePolicy(cycleRequest.getString("account_conflict_policy")), com.ma9.host.BuildConfig.DEBUG,
                            targetRaces, finishSignal, cycleRequest.optJSONObject("reward_choices")?.toString(),
                            cycleRequest.getString("scope"))
                    rotation = cycle
                    val minutes = cycleRequest.optInt("budget_minutes", 0)
                    if (minutes > 0 && cycleRequest.opt("kind") == "regular")
                        cycle.callAttr("__setattr__", "duration", minutes * 60L)
                    sequence {
                        var lastLap = 0
                        var pendingRest = false
                        while (true) {
                            if (EmergencyStopBus.waitIfPausedOrStopping()) {
                                rotationEmergency = true
                                rotationStopReason = EmergencyStopBus.lastReason ?: "user_stop"
                                runCatching { cycle.callAttr("emergency_stop", rotationStopReason) }
                                finalDetail = "[急停] 轮转已停止（${reasonLabelOf(rotationStopReason)}）"
                                break
                            }
                            if (pendingRest) restBetween { cycle.callAttr("expired").toBoolean() }
                            pendingRest = false
                            val lap = checkNotNull(cycle.get("laps")).toInt() + 1
                            val cooldown = if (lastLap > 0 && lap > lastLap) rhythm.lapRestMinutes else 0
                            waitForBoundary(cooldown) { cycle.callAttr("expired").toBoolean() }
                            lastLap = lap
                            if (EmergencyStopBus.isStopping()) continue
                            val next = JSONObject(cycle.callAttr("take_json").toString())
                            if (next.optBoolean("done")) {
                                finalDetail = userText(next.getString("summary"))
                                broadcastLog("[轮转] $finalDetail")
                                break
                            }
                            if (next.has("wait")) {
                                val ms = (next.getDouble("wait") * 1000).toLong().coerceIn(1L, 5000L)
                                if (!EmergencyStopBus.isStopping()) Thread.sleep(ms)
                                continue
                            }
                            val task = OverlayConfigStore.QueuedTask(next.getString("task_id"), next.getJSONObject("params"))
                            store.addPassPerks(task.taskId, task.params)
                            if (store.detailArrow) task.params.put("car_browse_mode", "detail_arrow")
                            if (task.taskId == "multiplayer") {
                                val series = OverlayConfigStore.MP_EVENT_TO_TASK[task.params.optString("event")]
                                if (series != null) task.params.put("favorite_group", store.favoriteGroup(series))
                            }
                            broadcastLog("[轮转] 第${next.getInt("lap")}轮 · ${taskLabelOf(task.taskId, task.params)}")
                            yield(task)
                            pendingRest = true
                        }
                    }.mapIndexed { index, task -> QueueHotSync.Step.Run(index + 1, task, null) }
                }
                var retryAfterMaintenance: Boolean
                var verified: JSONObject?
                val dispatch = sequence {
                    var deferred = false
                    for ((index, current) in tasks.withIndex()) {
                        val original = current.task
                        if (rotation != null) {
                            do {
                                retryAfterMaintenance = false
                                yield(index to original)
                            } while (retryAfterMaintenance && !EmergencyStopBus.isStopping())
                            continue
                        }
                        val hq = checkNotNull(hotQueue)
                        val sinkUntil = current.sinkUntil
                        fun preemptSink() = sinkUntil != null && (!store.idleLootCreditSinkEnabled ||
                            !hq.sinkStillIdle(sinkUntil, System.currentTimeMillis()))
                        fun resetDue() = store.dailyResetRerunEnabled && hq.dailyDue(System.currentTimeMillis())
                        if (index > 0 && !deferred && current.priorDeadline == null && sinkUntil == null) restBetween()
                        deferred = false
                        waitForBoundary()
                        val slice = if (hq.totalCount() > 1 && sinkUntil == null) store.taskSliceMinutes else 0
                        val started = queueClock()
                        // Ask for one verified receipt per race when the host must be able to yield.
                        val batches = RaceBatches(original, rest, current.priorDeadline, singleRound = true, now = ::queueClock)
                        if (batches.expired()) {
                            finalDetail = "本项运行时间已到，结束等待"
                            continue
                        }
                        if (store.isClosed(original, Instant.now())) {
                            val name = original.displayName.ifBlank { taskLabelOf(original.taskId, original.params) }
                            finalDetail = "$name 当前非开放日，已自动跳过"
                            broadcastLog("[队列] $finalDetail")
                            continue
                        }
                        if (current.fuelReturn) {
                            val name = original.displayName.ifBlank { taskLabelOf(original.taskId, original.params) }
                            broadcastLog("[队列] 前序任务车辆已回油，自动折返续刷：$name")
                        }
                        var handedOff = false
                        verified = null
                        while (!batches.expired() && !EmergencyStopBus.isStopping() && !preemptSink()) {
                            if (sinkUntil == null && !hq.applyBoundary(batches)) break
                            if (verified != null && sinkUntil == null && hq.handoffIfReordered(batches)) {
                                handedOff = true
                                break
                            }
                            if (verified != null) {
                                val rotate = MaintenanceSchedulePolicy.rotate(slice, hq.totalCount(),
                                    queueClock() - started, raceInFlight)
                                if (rotate || resetDue()) {
                                    if (sinkUntil == null) hq.yieldActive(batches, queueClock())
                                    if (rotate) broadcastLog("[时间片轮转] 已刷满 $slice 分钟，切换下一任务")
                                    handedOff = true
                                    break
                                }
                            }
                            verified = null
                            val batch = batches.next()
                            if (slice > 0 && batch.params.opt("mode") == "race" && batch.params.opt("event") != "credits")
                                batch.params.put("task_slice_minutes", slice)
                            retryAfterMaintenance = false
                            yield((current.index - 1) to batch)
                            if (retryAfterMaintenance) continue
                            var admitted = true
                            val more = batches.more(verified) {
                                if (sinkUntil == null) admitted = hq.applyBoundary(batches)
                            }
                            if (!more || !admitted) break
                            fun interrupt() = batches.expired() || preemptSink() || resetDue()
                            restBetween(::interrupt)
                            waitForBoundary(expired = ::interrupt)
                            if (store.isClosed(original, Instant.now())) break
                        }
                        if (sinkUntil != null || handedOff) continue
                        if (verified != null && !EmergencyStopBus.isStopping()) {
                            val label = currentActiveLabel()
                            deferred = hq.deferFuel(batches)
                            if (deferred) {
                                finalDetail = "本趟完成 ${batches.completed} 局，等车辆回油后自动续刷"
                                broadcastLog("[队列] $label · $finalDetail")
                            } else if (batches.split && batches.completed > 0) {
                                finalDetail = "本趟完成 ${batches.completed} 局"
                                broadcastLog("[队列] $finalDetail")
                            }
                        }
                    }
                }
                val execution = TaskExecutionGuard(getSharedPreferences("queue_execution", MODE_PRIVATE))
                var manualReentry = !scheduledStart && manualStartAt != null && (fromOverlay || fromTaskPicker || replay)
                for ((idx, item) in dispatch) {
                    val requiresInput = taskRequiresInput(item.taskId, item.params)
                    inputSuspendController.beginRun(requiresInput)
                    if (inputSuspendController.waitIfSuspendedOrStopping()) {
                        rotationEmergency = true
                        rotationStopReason = EmergencyStopBus.lastReason ?: "user_stop"
                        runCatching { rotation?.callAttr("emergency_stop", rotationStopReason) }
                        finalDetail = "已停止（${reasonLabelOf(EmergencyStopBus.lastReason)}）· 点↻可重开"
                        break
                    }
                    guard.beforeDispatch { publishState(HostRunState.RUNNING, it, it) }
                    maintenanceBoundary()
                    if (EmergencyStopBus.isStopping()) break
                    if (idx < 0 && !checkNotNull(hotQueue).sinkStillIdle(
                            item.params.getLong("preempt_at_epoch"), System.currentTimeMillis())) continue
                    activeQueueIndex = idx + 1
                    activeQueueTotal = hotQueue?.totalCount() ?: activeQueueTotal
                    activeTaskId = item.taskId
                    activeParams = item.params
                    val startStepLabel = currentActiveLabel()
                    overlayController.telemetryTask(startStepLabel, item.params.optInt("rounds"))
                    RunningMarker.markRunning(
                        File(dataRootPath()),
                        item.taskId,
                        if (idx < 0) item.displayName else hotQueue?.currentDisplayName().orEmpty()
                            .ifEmpty { taskLabelOf(item.taskId, item.params) },
                        android.os.Process.myPid(),
                    )
                    if (EmergencyStopBus.currentState() == HostRunState.RUNNING) {
                        publishState(HostRunState.RUNNING, "运行中：$startStepLabel")
                    }
                    if (activeQueueTotal > 1) {
                        broadcastLog("[队列] 开始「$startStepLabel」")
                    }

                    val engine = if (item.taskId == "webhook_test") {
                        ocrEngine
                    } else {
                        ocrEngine ?: RapidOcrEngine(sandbox.ocrModelDir).also { ocrEngine = it }
                    }
                    val defenseStep = item.taskId == "gauntlet" && GauntletDefensePolicy.isDefense(item.params.opt("event"))
                    val params = if (defenseStep) {
                        val request = checkNotNull(defense)
                        check(rotation == null && idx == 0 && request.event == item.params.opt("event"))
                        val now = Instant.now()
                        request.issue(now)?.let { error(it) }
                        check(request.due(now) == confirmedDue) { "进组日期已变化，请重新核对后启动" }
                        request.workerParams(confirmedDue)
                    } else JSONObject(item.params.toString())
                    if (params.opt("event") == "rank_rewards") {
                        check(rankClaim && rotation == null && QueueResultProof.isRankRewardsRequest(item.taskId, params))
                    }
                    // The Android loot flow must never opt into generic driving through a stale gray flag.
                    if (item.taskId == "daily_loot") params.put("use_state_engine", true)
                    val recovering = item.taskId in setOf("daily_events", "multiplayer") && params.optString("mode") == "settle"
                    val live = params.optString("mode") == "race" || recovering
                    val loot = if (live && item.taskId == "daily_loot") {
                        LootRunLedger(params.optInt("rounds", 1), overlayController::recordLootProgress)
                    } else null
                    var sawRace = false
                    val bridge = PythonBridge(
                        sandbox = sandbox,
                        // AccountMemoBridge publishes and freezes the latest priorities under the picker lock.
                        prioritySource = { store.carPriorityOverridesJson },
                        maintenanceBoundary = { guard.preventiveDue() && maintenanceBoundary() },
                        maintenanceInterrupted = guard::interruptTask,
                        tapeSource = { store.customTapeEnabledMap },
                        captureManager = captureManager,
                        ocrEngine = engine,
                        inputBackend = inputBackend,
                        boundGame = boundGame,
                        channelPackage = channelPackage,
                        requiresInput = requiresInput,
                        inputSuspendController = inputSuspendController,
                        overlayDisplayBoundsProvider = overlayController::getOverlayBoundsInDisplay,
                        actionBannerBoundsProvider = overlayController::getActionBannerBoundsInDisplay,
                        captureStealth = overlayController::isCaptureStealth,
                        overlayStealthSetter = overlayController::setCaptureStealth,
                        canHideForFrame = overlayController::canHideForFrame,
                        restoreAfterFrame = overlayController::restoreAfterFrame,
                        garageProgress = { count ->
                            if (garageScan && EmergencyStopBus.currentState() == HostRunState.RUNNING)
                                publishState(HostRunState.RUNNING, "扫描建档中… 已建档 $count 辆")
                        },
                        onLootConfirmed = { session, rounds, coins, rate ->
                            if (loot?.confirmed(session, rounds, coins, rate) == true && rotation != null &&
                                rounds < params.optInt("rounds")) {
                                restBetween { rotation.callAttr("expired").toBoolean() }
                                waitForBoundary { rotation.callAttr("expired").toBoolean() }
                            }
                        },
                        raceInFlightChanged = { racing ->
                            if (racing) sawRace = true
                            updateRaceInFlight(racing)
                        },
                        hudProgress = overlayController::hudProgress,
                        onRaceStart = { city, track ->
                            routeRecorder.start(city, track)
                            overlayController.raceTrack(track)
                        },
                        onRaceAction = { progress, action, durationMs ->
                            overlayController.raceAction(progress, action)
                            routeRecorder.record(progress, action, durationMs.toLong())
                        },
                        onLogMessage = { raw ->
                            if (raw.contains("system_shade_overlay") || raw.contains("通知栏或控制中心遮罩")) {
                                recoverShade()
                                inputSuspendController.waitIfSuspendedOrStopping()
                            }
                            val line = userText(raw)
                            if (EmergencyStopBus.currentState() == HostRunState.RUNNING) {
                                overlayController.updateStatusLine(line)
                                broadcastSnapshot(currentSnapshot.copy(detail = line))
                            }
                            broadcastLog(line)
                        },
                    )
                    val cyclePolicy = cycleRequest?.optString("account_conflict_policy")
                    if (cyclePolicy != null && params.opt("account_conflict_policy") != "stop")
                        params.put("account_conflict_policy", cyclePolicy)
                    policy.configureConflict(params)
                    policy.begin(item.taskId, if (recovering) "race" else params.optString("mode"))
                    val recovery = if (recoverInterrupted || manualReentry && live && !recovering) {
                        execution.recoverInterrupted(channelPackage, onlyIfPending = !recoverInterrupted) {
                            bridge.runTask("clear_interrupted")
                        }
                    } else null
                    manualReentry = false
                    if (!recoverInterrupted && recovery != null) {
                        broadcastLog("[上局核对] " + recovery.optString("summary"))
                        if (EmergencyStopBus.isStopping()) break
                    }
                    val rawResult = if (recoverInterrupted) checkNotNull(recovery) else execution.execute(channelPackage, item.taskInstanceId, params) {
                        try {
                            policy.withConflictWait(params) { bridge.runTask(item.taskId, params, rotation) }
                        } catch (error: Exception) {
                            // Only an interrupted engine call can be normalized for maintenance.
                            if (EmergencyStopBus.isStopping() || !guard.interruptTask()) throw error
                            diagnostic(error.javaClass.simpleName)
                            JSONObject().put("task_id", item.taskId).put("ok", false).put("status", "stopped")
                        } finally {
                            updateRaceInFlight(false)
                        }
                    }
                    val violation = QueueResultProof.violation(item.taskId, params, rawResult)
                    if (violation != null) {
                        EmergencyStopBus.triggerStop(violation)
                        lastStopReason = violation
                        rotationEmergency = true
                        rotationStopReason = violation
                        runCatching { rotation?.callAttr("emergency_stop", violation) }
                        finalDetail = violation
                        broadcastLog("[安全停机] $violation")
                        break
                    }
                    if (!EmergencyStopBus.isStopping() && guard.taskNotice(rawResult)) {
                        val resumed = maintenanceBoundary()
                        if (!resumed || EmergencyStopBus.isStopping()) {
                            rotationEmergency = true
                            rotationStopReason = EmergencyStopBus.lastReason ?: "server_maintenance"
                            finalDetail = "维护停机 · ${reasonLabelOf(rotationStopReason)}"
                            break
                        }
                        // A signal can also arrive alongside an already successful receipt.
                        if (MaintenanceSchedulePolicy.serverMaintenance(rawResult) || rawResult.opt("ok") != true) {
                            if (!sawRace && !recovering && !defenseStep && !params.has("ticket_refill") &&
                                MaintenanceSchedulePolicy.safeMaintenanceRetry(item.taskId, rawResult)) {
                                retryAfterMaintenance = true
                                continue
                            }
                            rotationEmergency = true
                            rotationStopReason = "server_maintenance"
                            finalDetail = "维护打断任务，发车或消费状态未核实，请手动检查后继续"
                            broadcastLog(finalDetail)
                            break
                        }
                    }
                    val result = if (rotation == null && !EmergencyStopBus.isStopping())
                        QueueRunPolicy.resolveTicketExhaustion(item.taskId, params, rawResult, sawRace)
                    else rawResult
                    val report = result.optJSONObject("report")
                    val status = result.optString("status")
                    val receiptMatches = result.opt("task_id") == item.taskId &&
                        TicketRefillPolicy.resultMatches(item.taskId, params, report)
                    val proof = when {
                        !receiptMatches -> false
                        defenseStep -> GauntletDefensePolicy.resultMatches(params, report, status)
                        loot != null -> loot.matchesFinal(report)
                        report?.opt("race_in_flight") == true || report?.opt("suspected_start") == true -> false
                        recovering && item.taskId == "daily_events" -> ticketReportMatches(params, report, status)
                        recovering && item.taskId == "multiplayer" ->
                            competitiveReportMatches(item.taskId, params, report, status)
                        item.taskId in setOf("daily_events", "season_events", "multiplayer", "gauntlet") ->
                            QueueResultProof.matches(item.taskId, params, report, status)
                        else -> true
                    }
                    val ok = policy.accept(
                        item.taskId, result.opt("task_id"), if (proof) result.opt("ok") else false, result.opt("status"),
                        report?.optInt("conflict_detections", 0) ?: 0,
                        report?.opt("race_in_flight"), report?.let(QueueResultProof::settled),
                    )
                    if (!ok) diagnostic(result.optString("summary"))
                    val summary = userText(when {
                        garageScan && result.optString("summary").startsWith("已建档") -> result.getString("summary")
                        !ok && result.opt("ok") != false && defenseStep -> "防守结果未通过核对，请在游戏内查看，未自动重试"
                        !ok -> QueueRunPolicy.stopHint(result.optString("stop_reason").ifBlank { status },
                            result.optString("summary"), result.opt("ok") != false,
                            report?.optString("cause").orEmpty(), channels.usesAccessibility)
                        else -> result.optString("summary", status)
                    })
                    val stepLabel = currentActiveLabel()
                    val wasStopped = EmergencyStopBus.isStopping() || status == "stopped"
                    if (ok && proof && !wasStopped && item.taskId == "daily_events" &&
                        params.opt("event") == "hunt" && params.opt("mode") == "race") {
                        HuntAdvice.message(report?.opt("hunt_advice"))?.let { huntMessage = it }
                    }

                    if (wasStopped) {
                        val stopWhy = EmergencyStopBus.lastReason
                        val reasonZh = if (channels.usesAccessibility && stopWhy == InputChannelSuspendController.REASON_TIMEOUT)
                            QueueRunPolicy.ACCESSIBILITY_LOST else reasonLabelOf(stopWhy)
                        lastStopReason = reasonZh
                        rotationEmergency = true
                        rotationStopReason = stopWhy ?: "user_stop"
                        runCatching { rotation?.callAttr("emergency_stop", rotationStopReason) }
                        finalDetail = if (garageScan) "已停止扫描 · $summary" else "已停止（$reasonZh）· 点↻可重开"
                        broadcastLog("[已停止] $stepLabel · $finalDetail")
                        val notifyReason = stopWhy?.startsWith("低电量保护(") == true ||
                            stopWhy == InputChannelSuspendController.REASON_TIMEOUT ||
                            stopWhy == InputChannelSuspendController.REASON_BLOCKED
                        if (item.taskId != "webhook_test" && notifyReason) {
                            runCatching {
                                PythonBridge.notifySafetyStop(sandbox.dataRoot.absolutePath, reasonZh, stepLabel)
                            }
                        }
                        break
                    }
                    if (!ok) {
                        if (rotation == null && !recovering && !defenseStep && !params.has("ticket_refill") &&
                            MaintenanceSchedulePolicy.connectionFailed(item.taskId, result) && guard.connectionLost() &&
                            maintenanceBoundary()) {
                            retryAfterMaintenance = true
                            continue
                        }
                        val remaining = (hotQueue?.totalCount() ?: queueCopy.size) -
                            (hotQueue?.completedCount() ?: idx) - (if (idx < 0) 0 else 1)
                        val failure = AndroidTaskResult(status, result.opt("stop_reason") as? String)
                        if (receiptMatches && result.opt("ok") == false &&
                            QueueRunPolicy.canIsolateTaskFailure(failure, report, remaining,
                                rotation != null, defenseStep, recovering || recoverInterrupted)) {
                            val detail = QueueRunPolicy.displaySummary(result.optString("summary"), "菜单导航或选车未完成")
                            freezeFirstAnomalySnapshot(item.taskId, status, failure.stopReason ?: status, detail)
                            isolatedSkips++
                            finalDetail = "[单任务跳过] $stepLabel · $detail（零发车与消费风险，已跳过本项并继续后续任务）"
                            broadcastLog(finalDetail)
                            continue
                        }
                        lastStopReason = summary
                        rotationEmergency = true
                        rotationStopReason = result.optString("stop_reason").ifBlank { status }
                        runCatching { rotation?.callAttr("emergency_stop", rotationStopReason) }
                        freezeFirstAnomalySnapshot(item.taskId, status, rotationStopReason ?: status, summary)
                        finalDetail = summary
                        broadcastLog("[安全停机] $stepLabel · $summary")
                        if (item.taskId != "webhook_test") runCatching {
                            PythonBridge.notifySafetyStop(sandbox.dataRoot.absolutePath, summary, stepLabel)
                        }
                        if (remaining > 0) {
                            broadcastLog("[队列] 因「$stepLabel」安全停机，已中止后续 $remaining 项任务")
                        }
                        break
                    }
                    if (recovering && proof) execution.verifiedSettlement(channelPackage, item.taskInstanceId, params)
                    offerHold = scheduledStart && defense?.event == GauntletDefensePolicy.PREPARE &&
                        status == "completed" && report?.opt("hold_screen") == true
                    verified = report.takeIf { status == "completed" || status == "skipped" }
                    if (status == "completed" && loot != null && idx >= 0) overlayController.recordLootComplete()
                    if (status == "completed" && live &&
                        item.taskId in setOf("daily_events", "season_events") && report != null) {
                        if (recovering && report.opt("terminal") == "finished_without_income") {
                            broadcastLog("[寻车] 只结束原局，未新增比赛或收入")
                        } else {
                            val receipts = if (recovering) listOf(report) else QueueResultProof.ticketStats(item.taskId, report)
                            val card = when {
                                params.has("live_card_id") -> "live:${params.optString("live_card_id")}"
                                params.opt("event") == "rampage" -> "season_rampage"
                                else -> OverlayConfigStore.dailyCard(params.optString("event")) ?: item.taskId
                            }
                            overlayController.recordResults(item.taskId, receipts, card)
                        }
                    }
                    if (status == "completed" && live &&
                        item.taskId in setOf("multiplayer", "gauntlet") && report != null) {
                        when {
                            recovering -> overlayController.recordResults(item.taskId, listOf(report))
                            !qualifier && !defenseStep -> overlayController.recordResults(
                                item.taskId, QueueResultProof.competitiveStats(item.taskId, report))
                        }
                    }
                    if (rotation != null) {
                        val protection = rotation.callAttr("accept_json", result.toString()).toString()
                        if (protection.isNotBlank()) broadcastLog("[轮转] $protection")
                    }
                    val outcome = when {
                        report?.opt("fuel_exhausted") == true -> "缺油"
                        status == "skipped" -> "跳过"
                        else -> "完成"
                    }
                    broadcastLog("[$outcome] $stepLabel · $summary")
                    lastStopReason = ""
                    if (idx < 0) continue
                    val totalNow = hotQueue?.totalCount() ?: queueCopy.size
                    activeQueueTotal = totalNow
                    finalDetail = if (totalNow > 1) {
                        "队列完成（${(hotQueue?.completedCount() ?: idx) + 1}/$totalNow）：$summary"
                    } else {
                        "已完成：$summary"
                    }
                }
            } catch (exc: Exception) {
                diagnostic(exc.stackTraceToString())
                val msg = exc.message ?: exc.javaClass.simpleName
                rotationEmergency = true
                rotationStopReason = if (EmergencyStopBus.isStopping()) {
                    EmergencyStopBus.lastReason ?: "user_stop"
                } else msg
                runCatching { rotation?.callAttr("emergency_stop", rotationStopReason) }
                val stepLabel = currentActiveLabel().ifEmpty { lastTaskLabelCache }
                finalDetail = if (EmergencyStopBus.isStopping()) {
                    val reasonZh = reasonLabelOf(EmergencyStopBus.lastReason)
                    lastStopReason = reasonZh
                    "已停止（$reasonZh）· 点↻可重开"
                } else {
                    val hint = QueueRunPolicy.stopHint(msg, msg)
                    lastStopReason = hint
                    freezeFirstAnomalySnapshot(activeTaskId ?: "unknown", "exception", exc.javaClass.simpleName, hint)
                    hint
                }
                broadcastLog("[异常] $stepLabel · $finalDetail")
            } finally {
                // Do not let a failed journal or cycle cleanup leave the ball untouchable.
                runCatching { overlayController.setCaptureStealth(false) }
                if (userShutdownRequested || RunningMarker.shouldClearOnExit(EmergencyStopBus.lastReason)) {
                    RunningMarker.clear(File(dataRootPath()))
                }
                maintenance = null
                focusCheck?.cancel(false)
                recoveryTarget = null
                val inputBlockedAtExit = inputSuspendController.gesturesBlocked
                inputSuspendController.endRun()
                mainHandler.removeCallbacks(inputWatchdogRunnable)
                runCatching { rotation?.callAttr("close", rotationStopReason, rotationEmergency) }.onFailure {
                    finalDetail = "轮转记录未保存，请核对战绩"
                    broadcastLog("[轮转] $finalDetail")
                }
                runCatching { inputBackend.releaseAll() }
                cycleFinish = null
                activeHotQueue = null
                activeTaskId = null
                activeQueueIndex = 0
                activeQueueTotal = 0
                if (!policy.canReplay || lastQueue.isEmpty()) {
                    lastQueue = emptyList()
                    lastTaskId = null
                    if (offerHold) finalDetail = "防守成绩已就绪，请确认本次卡点进组"
                    else if (!garageScan && !directTest && finalDetail !in listOf(QueueRunPolicy.LANDSCAPE, QueueRunPolicy.ACCESSIBILITY_LOST, GameRunStart.FULLSCREEN_REQUIRED)) {
                        finalDetail = finalDetail.removeSuffix("· 点↻可重开").trimEnd() + " · 请从任务页重新选择"
                    }
                }
                if (EmergencyStopBus.lastReason == InputChannelSuspendController.REASON_BLOCKED ||
                    inputBlockedAtExit) finalDetail = QueueRunPolicy.GESTURES_BLOCKED
                if (isolatedSkips > 0) finalDetail += "（其中 ${isolatedSkips} 项异常已自动跳过）"
                isTaskRunning = false
                EmergencyStopBus.markStopped(finalDetail)
                runningFlag.set(false)
                // Respect the stop-to-start accidental tap guard before offering the one-time grant.
                if (offerHold && !rotationEmergency && !EmergencyStopBus.isStopping()) mainHandler.postDelayed({
                    val hold = GauntletDefensePolicy.Request(GauntletDefensePolicy.HOLD,
                        GauntletDefensePolicy.clockForLead(store.gauntletLeadSeconds))
                    if (activeInput === inputSuspendController && windowReady() && !EmergencyStopBus.isStopping() && hold.issue(Instant.now()) == null)
                        enqueueQueue(listOf(OverlayConfigStore.QueuedTask("gauntlet", hold.params())), fromOverlay = true, manualStartAt = null)
                }, 1600L)
                huntMessage?.let { message ->
                    mainHandler.post {
                        if (!runningFlag.get() && !refillConfirmation.showing && !defenseConfirmation.showing) huntAdvice.show(message)
                    }
                }
            }
        }
    }

    private fun freezeFirstAnomalySnapshot(
        taskId: String,
        status: String,
        reasonCode: String,
        summary: String,
    ) {
        val data = File(dataRootPath())
        val (cw, ch) = OverlayDiagnosticSummary.normalizedCanvasSize(
            captureManager.captureWidth,
            captureManager.captureHeight,
        )
        val matching = captureManager.isCaptureCurrent()
        val canvas = com.ma9.host.overlay.DiagnosticEngineJournal.Canvas(
            width = cw,
            height = ch,
            safeLeft = if (matching) captureManager.safeInsetLeft720p else -1,
            safeRight = if (matching) captureManager.safeInsetRight720p else -1,
            versionName = com.ma9.host.BuildConfig.VERSION_NAME,
            versionCode = com.ma9.host.BuildConfig.VERSION_CODE,
            revision = com.ma9.host.BuildConfig.SOURCE_REVISION,
        )
        val frozen = firstAnomalyFreezer.freezeOnce(
            dataRoot = data,
            taskId = taskId,
            status = status,
            reasonCode = reasonCode,
            summaryText = summary,
            canvas = canvas,
            rgbaFrame = captureManager.latestCapturedFrameSnapshot(),
        )
        if (frozen) {
            overlayController.refreshAlbum()
            broadcastLog("[诊断] 已冻结首次异常脱敏证据（导出带图诊断包时将一并附带）")
        }
    }

    private fun syncRunningQueueFromConfig() {
        if (!runningFlag.get() || EmergencyStopBus.isStopping()) return
        val hot = activeHotQueue ?: return
        if (!hot.hotSyncEnabled) return
        val checked = OverlayConfigStore(this).buildBusinessQueue()
        val outcome = hot.syncFromCheckedQueue(checked, finishInFlight = true)
        if (outcome.changed || outcome.titlesChanged) {
            activeQueueTotal = hot.totalCount()
            val note = if (outcome.skippedPaid > 0) "（已忽略 ${outcome.skippedPaid} 项需蓝币确认的任务）" else ""
            if (outcome.changed) broadcastLog("[队列热同步] 配置将在局间生效，后续 ${outcome.remainingCount} 项$note")
            when (val state = EmergencyStopBus.currentState()) {
                HostRunState.RUNNING -> publishState(state, "运行中：${currentActiveLabel()}")
                HostRunState.PAUSED, HostRunState.WAITING_INPUT -> {
                    val previous = currentSnapshot
                    publishState(state, if (previous.activeTaskLabel.isBlank()) previous.detail
                        else previous.detail.replace(previous.activeTaskLabel, currentActiveLabel()))
                }
                else -> Unit
            }
        }
    }

    private fun competitiveReportMatches(
        task: String, params: JSONObject, report: JSONObject?, status: String,
    ): Boolean {
        val mode = params.optString("mode")
        if (task == "multiplayer" && mode == "settle") {
            val session = report?.opt("session") as? String ?: return false
            val stats = report.optJSONObject("stats") ?: return false
            return status == "completed" && params.opt("event") == "classic" && params.opt("rounds") == 0 &&
                report.opt("mode") == "settle" && report.opt("event") == "classic" &&
                report.opt("starts") == 0 && report.opt("resumed_from") == session &&
                report.opt("dedup_recorded") == true && session.isNotBlank() &&
                stats.opt("session_id") == session && stats.opt("start_operations") == 0 &&
                stats.opt("matches_completed") == 1 && stats.opt("balance_confidence") == "sampled" &&
                stats.opt("blue_tokens_spent") == 0 && (stats.opt("coins_earned") as? Int ?: -1) >= 0
        }
        return false
    }

    private fun ticketReportMatches(params: JSONObject, report: JSONObject?, status: String): Boolean {
        val session = report?.opt("session") as? String ?: return false
        if (params.opt("mode") != "settle" || params.opt("rounds") != 0 ||
            params.opt("event") !in setOf("hunt", "D", "C", "B", "A", "S") ||
            report.opt("mode") != "settle" || report.opt("event") != params.opt("event") ||
            status != "completed" || session.isBlank() || report.opt("resumed_from") != session) return false
        if (report.opt("terminal") == "finished_without_income") {
            return params.opt("event") == "hunt" && report.opt("phase") == "uncredited" &&
                report.opt("credited") == false && report.opt("starts_sent") == 0 &&
                report.opt("rounds_settled") == 0 && report.opt("race_in_flight") == false &&
                !report.has("settlement") && !report.has("ticket_refill") &&
                (report.opt("start_id") as? Int ?: 0) > 0
        }
        val receipts = report.optJSONArray("receipts") ?: return false
        val row = receipts.optJSONObject(0) ?: return false
        val settlement = report.optJSONObject("settlement") ?: return false
        val used = settlement.opt("tickets_used") as? Int ?: return false
        return receipts.length() == 1 && row.opt("resumed_from") == session &&
            row.opt("event") == "race_receipt" && used in 1..2
    }

    private fun publishState(requested: HostRunState, rawDetail: String, cooldownHud: String? = null) {
        val parked = maintenanceStatus.takeIf { requested == HostRunState.RUNNING && it.isNotBlank() }
        val state = if (parked == null) requested else HostRunState.WAITING_MAINTENANCE
        val detail = if (projectionLost) InputChannelSuspendController.PROJECTION_LOST else userText(parked ?: rawDetail)
        val activeLbl = currentActiveLabel()
        val snap = StatusSnapshot(
            state = state,
            activeTaskId = activeTaskId,
            activeTaskLabel = activeLbl,
            lastTaskId = lastTaskId,
            lastTaskLabel = lastTaskLabelCache,
            detail = detail,
            projectionReady = isProjectionReady && !projectionLost,
            queueIndex = activeQueueIndex,
            queueTotal = activeQueueTotal,
        )
        broadcastSnapshot(snap)
        overlayController.updateState(
            state = state,
            detail = detail,
            taskLabel = if (activeLbl.isNotEmpty()) activeLbl else lastTaskLabelCache,
            canRestart = lastQueue.isNotEmpty(),
            queueIndex = activeQueueIndex,
            queueTotal = activeQueueTotal,
            cooldownHud = cooldownHud,
        )
        if (isProjectionReady || projectionLost) {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            runCatching { nm.notify(NOTIFICATION_ID, buildNotification(state, detail)) }
        }
    }

    private fun createNotificationChannel() {
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val channel = NotificationChannel(
            CHANNEL_ID,
            getString(R.string.notif_channel_name),
            NotificationManager.IMPORTANCE_LOW,
        )
        manager.createNotificationChannel(channel)
    }

    private fun buildNotification(state: HostRunState, detailText: String): Notification {
        val openIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE,
        )
        val pauseResumeIntent = PendingIntent.getService(
            this,
            2,
            Intent(this, Ma9ForegroundService::class.java).setAction(ACTION_PAUSE_OR_RESUME),
            PendingIntent.FLAG_IMMUTABLE,
        )
        val stopIntent = PendingIntent.getService(
            this,
            1,
            Intent(this, Ma9ForegroundService::class.java).setAction(ACTION_EMERGENCY_STOP),
            PendingIntent.FLAG_IMMUTABLE,
        )
        val title = when (state) {
            HostRunState.RUNNING -> "MA9 运行中 · ${currentActiveLabel()}"
            HostRunState.PAUSED -> "MA9 已暂停 · ${currentActiveLabel()}"
            HostRunState.WAITING_MAINTENANCE -> "MA9 维护等待"
            HostRunState.WAITING_INPUT -> "MA9 已挂起"
            HostRunState.STOPPING -> "MA9 正在安全停止..."
            HostRunState.STOPPED -> "MA9 已停止（可重新开始）"
            HostRunState.IDLE -> getString(R.string.notif_running_title)
        }
        val builder = NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_media_play)
            .setContentTitle(title)
            .setContentText(detailText)
            .setStyle(NotificationCompat.BigTextStyle().bigText(detailText))
            .setContentIntent(openIntent)
            .setOngoing(true)
        if (state == HostRunState.RUNNING) {
            builder.addAction(android.R.drawable.ic_media_pause, "暂停", pauseResumeIntent)
            builder.addAction(android.R.drawable.ic_delete, getString(R.string.action_stop), stopIntent)
        } else if (state == HostRunState.PAUSED) {
            builder.addAction(android.R.drawable.ic_media_play, "继续", pauseResumeIntent)
            builder.addAction(android.R.drawable.ic_delete, getString(R.string.action_stop), stopIntent)
        } else if (state == HostRunState.WAITING_MAINTENANCE) {
            if (canStartAfterPreventiveStop)
                builder.addAction(android.R.drawable.ic_media_play, "继续", pauseResumeIntent)
            builder.addAction(android.R.drawable.ic_delete, getString(R.string.action_stop), stopIntent)
        } else if (state == HostRunState.WAITING_INPUT) {
            if (continueAvailable()) {
                builder.addAction(android.R.drawable.ic_media_play, "继续", pauseResumeIntent)
            } else {
                builder.addAction(android.R.drawable.ic_menu_preferences, "配置触控", openIntent)
            }
            builder.addAction(android.R.drawable.ic_delete, getString(R.string.action_stop), stopIntent)
        }
        if (isProjectionReady && (state == HostRunState.IDLE || state == HostRunState.STOPPED ||
                scheduled.scheduledAt != 0L)) {
            val configure = PendingIntent.getBroadcast(this, 39,
                Intent(this, ScheduledWindowAlarmReceiver::class.java).setAction(ScheduledWindowAlarmReceiver.CONFIGURE),
                PendingIntent.FLAG_IMMUTABLE)
            builder.addAction(android.R.drawable.ic_lock_idle_alarm,
                if (scheduled.scheduledAt == 0L) "定时运行" else "取消定时", configure)
        }
        return builder.build()
    }

    override fun onDestroy() {
        if (ScheduledWindowAlarmReceiver.host === this) ScheduledWindowAlarmReceiver.host = null
        scheduled.dismiss()
        stopObservingQueue?.invoke()
        mainHandler.removeCallbacks(syncPanel)
        application.unregisterActivityLifecycleCallbacks(hostWindows)
        visibleHost = null
        if (activeInput === inputSuspendController) activeInput = null
        huntAdvice.close()
        refillConfirmation.cancel()
        defenseConfirmation.cancel()
        mainHandler.removeCallbacks(inputWatchdogRunnable)
        if (::inputSuspendController.isInitialized) {
            inputSuspendController.endRun()
        }
        EmergencyStopBus.removeStateListener(stateBusListener)
        Ma9Application.shizukuBackend.removeStatusListener(shizukuStatusListener)
        Ma9Application.shizukuBackend.removeDiagListener(shizukuDiagListener)
        Ma9Application.inputRouter.removeDiagListener(shizukuDiagListener)
        if (Ma9AccessibilityService.windowListener === windowListener) Ma9AccessibilityService.windowListener = null
        Ma9AccessibilityService.removeConnectionListener(a11yConnectionListener)
        removeLogListener(overlayLogListener)
        if (userShutdownRequested) {
            if (!EmergencyStopBus.isStopping()) {
                EmergencyStopBus.triggerStop("service_shutdown")
            }
            RunningMarker.clear(File(dataRootPath()))
        } else {
            EmergencyStopBus.triggerStop("service_destroyed")
        }
        isProjectionReady = false
        projectionLost = false
        isTaskRunning = false
        overlayController.destroy()
        captureManager.stop()
        ocrEngine?.close()
        focusMonitor.shutdownNow()
        worker.shutdownNow()
        configExecutor.shutdownNow()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
