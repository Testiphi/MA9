package com.ma9.host.ui

import android.Manifest
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.LauncherApps
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Color
import android.media.projection.MediaProjectionConfig
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.util.TypedValue
import android.view.View
import android.webkit.WebView
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import com.ma9.host.Ma9Application
import com.ma9.host.input.InputMode
import com.ma9.host.overlay.InputModeSelector
import com.ma9.host.R
import com.ma9.host.input.Ma9AccessibilityService
import com.ma9.host.overlay.FloatingOverlayController
import com.ma9.host.overlay.OverlayPrefs
import com.ma9.host.overlay.OverlayTheme
import com.ma9.host.runtime.AssetBundleExtractor
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.HostRunState
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.OverlayConfigStore.HomePreset
import com.ma9.host.runtime.PythonBridge
import com.ma9.host.runtime.QueueRunPolicy
import com.ma9.host.runtime.RunningMarker
import com.ma9.host.service.Ma9ForegroundService
import org.json.JSONObject
import java.io.File
import java.lang.ref.WeakReference
import java.net.URI
import java.util.concurrent.Executors
import com.ma9.host.overlay.DiagnosticBundlePackager
import com.ma9.host.overlay.DiagnosticBundleExporter
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit

/**
 * Open-Beta dual-theme Android host main screen:
 *   - First-run permissions (overlay, either input backend, and screen capture) & channel picker;
 *   - 3 flagship pure-engine entries on the primary screen + collapsible experimental fold;
 *   - Dual-channel pure-data rule-pack hot-updater + loopback-only LocalDashboardWebView.
 */
class MainActivity : AppCompatActivity() {

    companion object {
        internal const val PICK_CHANNEL = "com.ma9.host.action.PICK_CHANNEL"
        @Volatile internal var isForeground = false
        private set
        @Volatile private var startedActivity: WeakReference<MainActivity>? = null
        private var pendingCapture: String? = null
        // The exported activity accepts only a one-use ticket issued by the local exporter.
        private var pendingZip: Pair<String, DiagnosticBundlePackager.BundleResult>? = null
        private var savingZip: DiagnosticBundlePackager.BundleResult? = null

        internal fun requestZipSave(context: Context, bundle: DiagnosticBundlePackager.BundleResult): Boolean {
            if (pendingZip != null || savingZip != null || !bundle.file.isFile ||
                bundle.hasScreenshot && !bundle.topBarMasked) return false
            val ticket = java.util.UUID.randomUUID().toString()
            pendingZip = ticket to bundle
            return runCatching {
                context.startActivity(Intent(context, MainActivity::class.java)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                    .putExtra("save_zip_ticket", ticket))
                true
            }.getOrElse { pendingZip = null; false }
        }

        internal fun reauthorize(context: Context) {
            val ticket = java.util.UUID.randomUUID().toString()
            pendingCapture = ticket
            context.startActivity(Intent(context, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                .putExtra("capture_ticket", ticket))
        }

        fun startExternalActivityIfForeground(intent: Intent): Boolean {
            val activity = startedActivity?.get() ?: return false
            val epoch = EmergencyStopBus.captureEpoch()
            val launch = FutureTask {
                if (!isForeground || startedActivity?.get() !== activity || activity.isFinishing ||
                    activity.isDestroyed || !EmergencyStopBus.inputStillCurrent(epoch)) return@FutureTask false
                try {
                    activity.startActivity(intent)
                } catch (_: ActivityNotFoundException) {
                    val launcher = activity.getSystemService(LauncherApps::class.java) ?: return@FutureTask false
                    if (!EmergencyStopBus.inputStillCurrent(epoch)) return@FutureTask false
                    launcher.startMainActivity(requireNotNull(intent.component), android.os.Process.myUserHandle(), null, null)
                }
                true
            }
            // The overlay can lose focus a frame after its collapse is committed.
            activity.runOnUiThread(object : Runnable {
                override fun run() {
                    if (launch.isDone) return
                    if (isForeground && !activity.hasWindowFocus() && EmergencyStopBus.inputStillCurrent(epoch)) {
                        activity.window.decorView.postDelayed(this, 40L)
                    } else launch.run()
                }
            })
            return try {
                launch.get(1, TimeUnit.SECONDS)
            } finally {
                launch.cancel(false)
            }
        }
    }

    private lateinit var rootScroll: ScrollView
    private lateinit var cardRunState: LinearLayout
    private lateinit var cardPermissions: LinearLayout
    private lateinit var inputModeSelector: InputModeSelector
    private lateinit var cardFlagships: LinearLayout
    private lateinit var cardRulePack: LinearLayout
    private lateinit var cardAppUpdate: LinearLayout
    private lateinit var tvAppUpdateStatus: TextView
    private lateinit var btnAppUpdate: Button
    private lateinit var btnAppUpdatePage: Button
    private lateinit var btnAppUpdateGroup: Button
    private lateinit var cardDashboardWeb: LinearLayout
    private lateinit var panelExperimental: LinearLayout

    private lateinit var tvRunStateTitle: TextView
    private lateinit var tvRunStateDetail: TextView
    private lateinit var tvPermissionSummary: TextView
    private lateinit var tvChannelSummary: TextView
    private lateinit var tvEmergencyStopHint: TextView
    private lateinit var tvRulePackStatus: TextView
    private lateinit var tvRunTotals: TextView
    private val refreshTotals = object : Runnable {
        override fun run() {
            tvRunTotals.text = "本轮金币 " + (FloatingOverlayController.runTotals() ?: "+0 · 测算中 · 00:00")
            if (Ma9ForegroundService.isTaskRunning) tvRunTotals.postDelayed(this, 1000L)
        }
    }
    private lateinit var tvLogOutput: TextView

    private lateinit var cbInspectOnly: CheckBox
    private lateinit var cbIncludeClub: CheckBox
    private lateinit var cbIncludePass: CheckBox
    private lateinit var etRuleMirrorUrl: EditText
    private lateinit var etWebhookUrl: EditText
    private lateinit var etWebhookSecret: EditText

    private lateinit var btnThemeLight: Button
    private lateinit var btnThemeDark: Button
    private lateinit var btnThemeSystem: Button
    private lateinit var btnScreenProbe: Button
    private lateinit var btnFreeRewards: Button
    private lateinit var btnTreasureHunt: Button
    private lateinit var btnLatencyProbe: Button
    private lateinit var btnLootRaceOne: Button
    private lateinit var btnMpTrialContinuous: Button
    private lateinit var btnMpTrialLive: Button
    private lateinit var btnMpClassicLive: Button
    private lateinit var btnPauseResume: Button
    private lateinit var btnRestartLast: Button
    private lateinit var btnEmergencyStop: Button
    private lateinit var btnToggleExperimental: Button

    private var dashboardWebView: WebView? = null
    private var localDashboardPort: Int = 0
    private var latestChannelSync: JSONObject = JSONObject()

    private val ioExecutor = Executors.newSingleThreadExecutor()
    private val updateExecutor = Executors.newSingleThreadExecutor()
    private val appUpdates by lazy { AppUpdateClient(this) }
    private var appRelease: AppUpdateClient.Release? = null

    private val saveZip = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        val bundle = savingZip ?: return@registerForActivityResult
        savingZip = null
        val uri = result.data?.data?.takeIf { result.resultCode == RESULT_OK && it.scheme == "content" }
            ?: return@registerForActivityResult
        ioExecutor.execute {
            val saved = runCatching {
                checkNotNull(contentResolver.openOutputStream(uri, "wt")).use { output ->
                    bundle.file.inputStream().use { check(it.copyTo(output) == bundle.sizeBytes) }
                }
            }.isSuccess
            runOnUiThread {
                Toast.makeText(this, if (saved) "诊断包已保存" else "无法写入该位置，请重新导出", Toast.LENGTH_LONG).show()
            }
        }
    }

    private val appInstallPermission = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) {
        val release = appRelease
        if (release != null && release.apk != null && packageManager.canRequestPackageInstalls()) {
            startAppDownload(release)
        } else {
            appUpdateStatus("允许安装后可继续更新")
        }
    }
    private val logLines = ArrayDeque<String>()

    private val notificationPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { _ -> launchMediaProjectionPrompt() }

    private val projectionLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val recovering = Ma9ForegroundService.projectionLost
        if (recovering) startService(Intent(this, Ma9ForegroundService::class.java)
            .setAction(Ma9ForegroundService.ACTION_RESTORE_OVERLAY))
        if (result.resultCode == Activity.RESULT_OK && result.data != null && (recovering || requireTouch())) {
            val svc = Intent(this, Ma9ForegroundService::class.java).apply {
                action = Ma9ForegroundService.ACTION_START_PROJECTION
                putExtra(Ma9ForegroundService.EXTRA_RESULT_CODE, result.resultCode)
                putExtra(Ma9ForegroundService.EXTRA_RESULT_DATA, result.data)
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(svc)
            } else {
                startService(svc)
            }
            if (recovering) moveTaskToBack(true)
            else Toast.makeText(this, "悬浮台正在启动，就绪后可切回游戏点开始", Toast.LENGTH_LONG).show()
        }
        refreshPermissions()
    }

    private val rulePackFileLauncher = registerForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri != null) {
            Toast.makeText(this, "正在校验并导入规则包...", Toast.LENGTH_SHORT).show()
            ioExecutor.execute {
                runCatching {
                    AssetBundleExtractor(this).ensurePrepared()
                    val res = HostChannelAndRulesHelper.importRulePackFromUri(this, dataRootPath(), uri)
                    if (res.optBoolean("ok")) PythonBridge.refreshSeasonRules(applicationContext)
                    runOnUiThread {
                        Toast.makeText(this, res.optString("message_zh", "导入结束"), Toast.LENGTH_LONG).show()
                        renderRulePackStatus(res.optJSONObject("status"))
                        dashboardWebView?.reload()
                    }
                }.onFailure { err ->
                    runOnUiThread {
                        Toast.makeText(this, "导入失败：${err.message}", Toast.LENGTH_LONG).show()
                    }
                }
            }
        }
    }

    private val logListener: (String) -> Unit = { line ->
        runOnUiThread {
            if (line == "__CLEAR__") {
                logLines.clear()
                renderLogText()
            } else {
                appendLog(line)
            }
            refreshPermissions()
        }
    }

    private val statusListener: (Ma9ForegroundService.StatusSnapshot) -> Unit = { snap ->
        runOnUiThread {
            renderStatusBanner(snap)
            refreshPermissions()
        }
    }

    private val shizukuStatusListener: () -> Unit = {
        runOnUiThread { refreshPermissions() }
    }

    private val accessibilityListener: (Boolean) -> Unit = {
        runOnUiThread { refreshPermissions() }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        val path = filesDir.absolutePath
        if (savedInstanceState == null && (listOf("/virtual/", "fuxi", "io.va").any { path.contains(it, true) } ||
                packageName !in path.split('/') && !Ma9AccessibilityService.isConnected())) {
            AlertDialog.Builder(this).setTitle("请在系统桌面打开 MA9")
                .setMessage("检测到 MA9 运行在虚拟框架/多开沙盒内（系统无障碍无法在沙盒内生效）。请直接在真机桌面打开本体 MA9，将游戏渠道切换为「框架分身 / 手动前台」，再切入伏羲/分身内的游戏从悬浮窗点击开始。")
                .setPositiveButton("知道了", null).show()
        }

        rootScroll = findViewById(R.id.rootScroll)
        cardRunState = findViewById(R.id.cardRunState)
        cardPermissions = findViewById(R.id.cardPermissions)
        inputModeSelector = InputModeSelector(this, ::refreshPermissions)
        cardPermissions.addView(inputModeSelector, 1, LinearLayout.LayoutParams(-1, -2))
        cardFlagships = findViewById(R.id.cardFlagships)
        cardRulePack = findViewById(R.id.cardRulePack)
        cardAppUpdate = findViewById(R.id.cardAppUpdate)
        tvAppUpdateStatus = findViewById(R.id.tvAppUpdateStatus)
        btnAppUpdate = findViewById(R.id.btnAppUpdate)
        bindAppUpdateActions()
        cardDashboardWeb = findViewById(R.id.cardDashboardWeb)
        panelExperimental = findViewById(R.id.panelExperimental)

        tvRunStateTitle = findViewById(R.id.tvRunStateTitle)
        tvRunStateDetail = findViewById(R.id.tvRunStateDetail)
        tvPermissionSummary = findViewById(R.id.tvPermissionSummary)
        tvChannelSummary = findViewById(R.id.tvChannelSummary)
        tvEmergencyStopHint = findViewById(R.id.tvEmergencyStopHint)
        tvRulePackStatus = findViewById(R.id.tvRulePackStatus)
        tvRunTotals = findViewById(R.id.tvRunTotals)
        tvLogOutput = findViewById(R.id.tvLogOutput)

        cbInspectOnly = findViewById(R.id.cbInspectOnly)
        cbIncludeClub = findViewById(R.id.cbIncludeClub)
        cbIncludePass = findViewById(R.id.cbIncludePass)
        etRuleMirrorUrl = findViewById(R.id.etRuleMirrorUrl)
        etWebhookUrl = findViewById(R.id.etWebhookUrl)
        etWebhookSecret = findViewById(R.id.etWebhookSecret)

        btnThemeLight = findViewById(R.id.btnThemeLight)
        btnThemeDark = findViewById(R.id.btnThemeDark)
        btnThemeSystem = findViewById(R.id.btnThemeSystem)
        btnScreenProbe = findViewById(R.id.btnScreenProbe)
        btnFreeRewards = findViewById(R.id.btnFreeRewards)
        btnTreasureHunt = findViewById(R.id.btnTreasureHunt)
        btnTreasureHunt.visibility = View.GONE
        btnTreasureHunt.isEnabled = false
        btnLatencyProbe = findViewById(R.id.btnLatencyProbe)
        btnLootRaceOne = findViewById(R.id.btnLootRaceOne)
        btnMpTrialContinuous = findViewById(R.id.btnMpTrialContinuous)
        btnMpTrialLive = findViewById(R.id.btnMpTrialLive)
        btnMpClassicLive = findViewById(R.id.btnMpClassicLive)
        btnPauseResume = findViewById(R.id.btnPauseResume)
        btnRestartLast = findViewById(R.id.btnRestartLast)
        btnEmergencyStop = findViewById(R.id.btnEmergencyStop)
        btnToggleExperimental = findViewById(R.id.btnToggleExperimental)

        val webSlot = findViewById<LinearLayout>(R.id.webDashboardSlot)
        runCatching {
            val wv = LocalDashboardWebView.create(this)
            webSlot.addView(wv)
            dashboardWebView = wv
        }

        val prefs = getSharedPreferences(Ma9Application.PREFS_NAME, MODE_PRIVATE)
        cbIncludeClub.isChecked = prefs.getBoolean(Ma9Application.KEY_INCLUDE_CLUB, false)
        cbIncludePass.isChecked = prefs.getBoolean(Ma9Application.KEY_INCLUDE_PASS, false)
        cbIncludeClub.setOnCheckedChangeListener { _, checked ->
            prefs.edit().putBoolean(Ma9Application.KEY_INCLUDE_CLUB, checked).apply()
        }
        cbIncludePass.setOnCheckedChangeListener { _, checked ->
            prefs.edit().putBoolean(Ma9Application.KEY_INCLUDE_PASS, checked).apply()
        }

        btnThemeLight.setOnClickListener { switchTheme(OverlayPrefs.THEME_LIGHT) }
        btnThemeDark.setOnClickListener { switchTheme(OverlayPrefs.THEME_DARK) }
        btnThemeSystem.setOnClickListener { switchTheme(OverlayPrefs.THEME_SYSTEM) }

        tvChannelSummary.setOnClickListener {
            HostChannelAndRulesHelper.showChannelPicker(this, latestChannelSync) { pkg ->
                ioExecutor.execute {
                    val updated = runCatching {
                        HostChannelAndRulesHelper.saveChannels(File(dataRootPath()),
                            HostChannelAndRulesHelper.detectInstalledMainlandPackages(this), pkg)
                    }.getOrNull()
                    runOnUiThread {
                        if (updated == null || updated.optString("selected_package") != pkg) {
                            Toast.makeText(this, "未保存游戏版本，请检查安装情况后重新选择", Toast.LENGTH_LONG).show()
                            return@runOnUiThread
                        }
                        latestChannelSync = updated
                        tvChannelSummary.text = HostChannelAndRulesHelper.formatChannelSummary(updated)
                        dashboardWebView?.reload()
                    }
                }
            }
        }

        findViewById<Button>(R.id.btnGrantOverlay).setOnClickListener {
            openPermissionSettings(
                Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")), "悬浮窗权限"
            )
        }
        findViewById<Button>(R.id.btnBackgroundGuide).setOnClickListener {
            AlertDialog.Builder(this)
                .setTitle(R.string.background_guide)
                .setMessage(OnboardingGuideHelper.backgroundGuide(Build.BRAND, Build.MANUFACTURER))
                .setPositiveButton("打开应用信息") { _, _ ->
                    openPermissionSettings(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                        Uri.parse("package:$packageName")), "应用信息")
                }
                .setNegativeButton("知道了", null).show()
        }
        findViewById<Button>(R.id.btnGrantAccessibility).setOnClickListener {
            openPermissionSettings(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS), "无障碍设置")
        }
        findViewById<Button>(R.id.btnRestrictedSettingsHelp).apply {
            visibility = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) View.VISIBLE else View.GONE
            setOnClickListener { showRestrictedSettingsHelp() }
        }
        findViewById<Button>(R.id.btnGrantShizuku).setOnClickListener { handleShizukuClick() }
        findViewById<Button>(R.id.btnGrantShizuku).setOnLongClickListener {
            openInputManager()
            true
        }

        findViewById<Button>(R.id.btnStartProjection).setOnClickListener {
            if (!requireTouch()) return@setOnClickListener
            if (!Settings.canDrawOverlays(this)) {
                Toast.makeText(this, "请先点「悬浮窗权限」开启权限", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) !=
                PackageManager.PERMISSION_GRANTED
            ) {
                notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            } else {
                launchMediaProjectionPrompt()
            }
        }

        findViewById<Button>(R.id.btnToggleOverlayConsole).setOnClickListener {
            if (!Ma9ForegroundService.isProjectionReady) {
                Toast.makeText(this, "请先点「授权屏幕捕获」", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            startService(
                Intent(this, Ma9ForegroundService::class.java).apply {
                    action = Ma9ForegroundService.ACTION_TOGGLE_OVERLAY_CONSOLE
                }
            )
        }

        // Flagship task controls.
        btnLootRaceOne.setOnClickListener { launchHomeTask(HomePreset.LOOT) }
        btnMpTrialContinuous.setOnClickListener { launchHomeTask(HomePreset.TRIAL_TWO_HOURS) }
        btnMpTrialLive.setOnClickListener { launchHomeTask(HomePreset.TRIAL_ONE) }
        btnMpClassicLive.setOnClickListener { launchHomeTask(HomePreset.CLASSIC_ONE) }

        findViewById<Button>(R.id.mirrorToggle).setOnClickListener {
            showMirror(findViewById<View>(R.id.mirrorOptions).visibility != View.VISIBLE)
        }
        findViewById<Button>(R.id.routeManager).setOnClickListener {
            com.ma9.host.overlay.OverlayRouteShareUi.show(this)
        }
        findViewById<Button>(R.id.btnPullOnlineRules).setOnClickListener { button ->
            button.isEnabled = false
            val customUrl = etRuleMirrorUrl.text.toString().trim()
            Toast.makeText(this, "正在检查在线规则更新...", Toast.LENGTH_SHORT).show()
            ioExecutor.execute {
                runCatching {
                    val bundle = AssetBundleExtractor(this).ensurePrepared().bundleRoot
                    val res = PythonBridge.pullOnlineRulePack(dataRootPath(), customUrl, bundle.absolutePath)
                    if (res.optBoolean("ok")) PythonBridge.refreshSeasonRules(applicationContext)
                    runOnUiThread {
                        button.isEnabled = true
                        Toast.makeText(this, res.optString("message_zh", "检查完成"), Toast.LENGTH_LONG).show()
                        renderRulePackStatus(res.optJSONObject("status"))
                        dashboardWebView?.reload()
                    }
                }.onFailure {
                    runOnUiThread {
                        button.isEnabled = true
                        Toast.makeText(this, "规则更新失败，可继续使用现有规则", Toast.LENGTH_SHORT).show()
                    }
                }
            }
        }
        findViewById<Button>(R.id.btnImportLocalRules).setOnClickListener {
            rulePackFileLauncher.launch(arrayOf("application/zip", "application/octet-stream", "*/*"))
        }
        findViewById<Button>(R.id.btnResetBuiltinRules).setOnClickListener {
            ioExecutor.execute {
                runCatching {
                    val res = PythonBridge.resetRulePack(dataRootPath())
                    if (res.optBoolean("ok")) PythonBridge.refreshSeasonRules(applicationContext)
                    runOnUiThread {
                        Toast.makeText(this, res.optString("message_zh", "已恢复默认"), Toast.LENGTH_SHORT).show()
                        renderRulePackStatus(res.optJSONObject("status"))
                        dashboardWebView?.reload()
                    }
                }
            }
        }
        findViewById<Button>(R.id.btnSaveRuleMirror).setOnClickListener {
            val url = etRuleMirrorUrl.text.toString().trim()
            ioExecutor.execute {
                runCatching {
                    val res = PythonBridge.saveRuleMirrorUrl(dataRootPath(), url)
                    runOnUiThread {
                        Toast.makeText(this, res.optString("message_zh", "已保存"), Toast.LENGTH_SHORT).show()
                        renderRulePackStatus(res.optJSONObject("status"))
                    }
                }
            }
        }

        findViewById<Button>(R.id.btnRefreshDashboard).setOnClickListener {
            dashboardWebView?.reload()
        }

        btnToggleExperimental.setOnClickListener {
            val expand = panelExperimental.visibility != View.VISIBLE
            panelExperimental.visibility = if (expand) View.VISIBLE else View.GONE
            btnToggleExperimental.text = if (expand) "收起更多 / 实验功能 ▴" else "更多 / 实验功能 ▾"
        }

        // Experimental / Secondary Tasks
        btnScreenProbe.setOnClickListener { launchTaskWithFeedback("screen_probe", JSONObject()) }
        btnFreeRewards.setOnClickListener {
            val cfg = OverlayConfigStore(this)
            val mode = if (cbInspectOnly.isChecked) "inspect" else "claim"
            val params = cfg.buildParamsFor("free_rewards")
                .put("mode", mode)
                .put("include_club", cbIncludeClub.isChecked)
                .put("include_pass", cbIncludePass.isChecked)
            launchTaskWithFeedback("free_rewards", params)
        }
        btnLatencyProbe.setOnClickListener {
            launchTaskWithFeedback("latency_probe", JSONObject().put("samples", 12))
        }

        btnPauseResume.setOnClickListener {
            if (EmergencyStopBus.isWaitingForInput() && !Ma9ForegroundService.inputReadyForTask()) {
                showMissingInput()
                return@setOnClickListener
            }
            startService(Intent(this, Ma9ForegroundService::class.java).apply {
                action = Ma9ForegroundService.ACTION_PAUSE_OR_RESUME
            })
        }
        btnRestartLast.setOnClickListener {
            if (promptIfAmbiguous() || !requireTouch()) return@setOnClickListener
            if (Ma9ForegroundService.currentSnapshot.lastTaskLabel.isEmpty()) {
                Toast.makeText(this, "暂无上次记录", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            startService(Intent(this, Ma9ForegroundService::class.java).apply {
                action = Ma9ForegroundService.ACTION_RESTART_LAST
            })
        }
        btnEmergencyStop.setOnClickListener {
            EmergencyStopBus.triggerStop("main_activity_stop")
            Toast.makeText(this, "正在安全停止...", Toast.LENGTH_SHORT).show()
        }

        findViewById<Button>(R.id.btnSaveWebhook).setOnClickListener { saveWebhookSettings() }
        findViewById<Button>(R.id.btnMockWechat).setOnClickListener {
            launchTaskWithFeedback("webhook_test", JSONObject().put("local_simulation", true))
        }
        findViewById<Button>(R.id.btnTestWebhook).setOnClickListener {
            launchTaskWithFeedback("webhook_test", JSONObject().put("dry_run", false))
        }

        applyHostTheme()
        bootstrapPythonPanels()
        checkAppUpdate()
    }

    private fun bindAppUpdateActions() {
        btnAppUpdate.setOnClickListener {
            val release = appRelease
            when {
                release == null -> checkAppUpdate()
                release.apk != null -> requestAppInstall(release)
                release.page != null -> openAppUpdatePage(release.page)
                release.groupNumber != null -> copyAppUpdateGroup(release.groupNumber)
            }
        }
        btnAppUpdatePage = addAppUpdateButton("打开下载页面") {
            appRelease?.page?.let(::openAppUpdatePage)
        }
        btnAppUpdateGroup = addAppUpdateButton("复制群号") {
            appRelease?.groupNumber?.let(::copyAppUpdateGroup)
        }
    }

    private fun addAppUpdateButton(label: String, action: () -> Unit): Button =
        Button(this).apply {
            text = label
            setTextSize(TypedValue.COMPLEX_UNIT_PX, btnAppUpdate.textSize)
            isSingleLine = false
            ellipsize = null
            minimumHeight = btnAppUpdate.minimumHeight
            visibility = View.GONE
            setOnClickListener { action() }
            cardAppUpdate.addView(this, LinearLayout.LayoutParams(btnAppUpdate.layoutParams as LinearLayout.LayoutParams).apply {
                height = LinearLayout.LayoutParams.WRAP_CONTENT
            })
        }

    private fun openAppUpdatePage(page: URI) {
        val intent = Intent(Intent.ACTION_VIEW, Uri.parse(page.toString()).normalizeScheme())
            .addCategory(Intent.CATEGORY_BROWSABLE)
        runCatching { startActivity(intent) }
            .onFailure { appUpdateStatus("暂时无法打开下载页面") }
    }

    private fun copyAppUpdateGroup(group: String) {
        runCatching {
            val clipboard = checkNotNull(getSystemService(ClipboardManager::class.java))
            clipboard.setPrimaryClip(ClipData.newPlainText("MA9 更新群号", group))
        }.onSuccess { appUpdateStatus("已复制群号") }
            .onFailure { appUpdateStatus("暂时无法复制群号") }
    }

    private fun appUpdateStatus(message: String, busy: Boolean = false) {
        val revision = com.ma9.host.BuildConfig.SOURCE_REVISION
        val suffix = if (revision.isEmpty()) "" else " · $revision"
        tvAppUpdateStatus.text = "当前版本 ${appUpdates.installedVersionName}$suffix · $message"
        val release = appRelease
        btnAppUpdate.text = when {
            release?.apk != null -> "下载并安装"
            release?.page != null -> "打开下载页面"
            release?.groupNumber != null -> "复制群号"
            else -> "检查更新"
        }
        btnAppUpdatePage.visibility = if (release?.apk != null && release.page != null) View.VISIBLE else View.GONE
        btnAppUpdateGroup.visibility =
            if (release?.groupNumber != null && (release.apk != null || release.page != null)) View.VISIBLE else View.GONE
        for (button in listOf(btnAppUpdate, btnAppUpdatePage, btnAppUpdateGroup)) {
            button.isEnabled = !busy
        }
    }

    private fun checkAppUpdate() {
        if (com.ma9.host.BuildConfig.DEBUG) {
            appUpdateStatus("开发版", busy = true)
            return
        }
        appUpdateStatus("正在检查", busy = true)
        updateExecutor.execute {
            val result = runCatching { appUpdates.check() }
            runOnUiThread {
                if (isDestroyed || isFinishing) return@runOnUiThread
                appRelease = result.getOrNull()
                val release = appRelease
                appUpdateStatus(if (release == null) "当前已是最新公测版" else "发现新版本 ${release.versionName}")
            }
        }
    }

    private fun requestAppInstall(release: AppUpdateClient.Release) {
        if (Ma9ForegroundService.isTaskRunning) {
            appUpdateStatus("请先停止当前任务再安装")
            return
        }
        if (packageManager.canRequestPackageInstalls()) {
            startAppDownload(release)
        } else {
            val permission = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName"))
            runCatching {
                appUpdateStatus("请在系统设置允许 MA9 安装更新", busy = true)
                appInstallPermission.launch(permission)
            }.onFailure { appUpdateStatus("系统安装设置暂不可用") }
        }
    }

    private fun startAppDownload(release: AppUpdateClient.Release) {
        appUpdateStatus("正在下载并验证更新", busy = true)
        updateExecutor.execute {
            val result = runCatching { appUpdates.download(release) }
            runOnUiThread {
                val archive = result.getOrNull()
                if (isDestroyed || isFinishing) {
                    archive?.delete()
                    return@runOnUiThread
                }
                if (archive == null) {
                    appUpdateStatus("下载或验证失败，可重试")
                } else if (Ma9ForegroundService.isTaskRunning) {
                    archive.delete()
                    appUpdateStatus("请先停止当前任务再安装")
                } else {
                    showSystemInstaller(archive)
                }
            }
        }
    }

    @Suppress("DEPRECATION")
    private fun showSystemInstaller(archive: File) {
        runCatching {
            val uri = FileProvider.getUriForFile(this, "$packageName.fileprovider", archive)
            val install = Intent(Intent.ACTION_INSTALL_PACKAGE, uri)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            val handler = packageManager.resolveActivity(install, PackageManager.MATCH_SYSTEM_ONLY)
                ?.activityInfo ?: error("system installer unavailable")
            install.component = ComponentName(handler.packageName, handler.name)
            startActivity(install)
            appUpdateStatus("请在系统界面确认安装")
        }.onFailure {
            archive.delete()
            appUpdateStatus("系统安装界面无法打开")
        }
    }

    override fun onStart() {
        super.onStart()
        startedActivity = WeakReference(this)
        syncExistingLogs()
        Ma9ForegroundService.addLogListener(logListener)
        Ma9ForegroundService.addStatusListener(statusListener)
        Ma9AccessibilityService.addConnectionListener(accessibilityListener)
        Ma9Application.shizukuBackend.addStatusListener(shizukuStatusListener)
        if (Ma9Application.shizukuBackend.hasPermission()) {
            Ma9Application.shizukuBackend.ensureBound()
        }
        refreshPermissions()
    }

    override fun onPause() {
        isForeground = false
        super.onPause()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
    }

    override fun onResume() {
        super.onResume()
        isForeground = true
        pendingZip?.takeIf { it.first == intent.getStringExtra("save_zip_ticket") }?.let { (_, bundle) ->
            pendingZip = null
            intent.removeExtra("save_zip_ticket")
            savingZip = bundle
            runCatching {
                saveZip.launch(Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                    .setType("application/zip").putExtra(Intent.EXTRA_TITLE, bundle.file.name))
            }.onFailure {
                savingZip = null
                if (!DiagnosticBundleExporter.launchShareChooser(this, bundle))
                    Toast.makeText(this, "系统未提供文件保存或分享方式", Toast.LENGTH_LONG).show()
            }
        }
        if (pendingCapture != null && pendingCapture == intent.getStringExtra("capture_ticket")) {
            pendingCapture = null
            intent.removeExtra("capture_ticket")
            if (Ma9ForegroundService.projectionLost) {
                requestScreenCapture()
                return
            }
        }
        if (Ma9ForegroundService.isProjectionReady) {
            startService(Intent(this, Ma9ForegroundService::class.java).apply {
                action = Ma9ForegroundService.ACTION_RESTORE_OVERLAY
            })
        }
        Ma9Application.shizukuBackend.refreshOnForeground()
        applyHostTheme()
        checkUncleanExitRecovery()
        refreshPermissions()
        val pick = intent.action == PICK_CHANNEL
        if (pick) intent.action = null
        refreshChannelsAsync(pick)
        dashboardWebView?.reload()
    }

    private fun checkUncleanExitRecovery() {
        val fromService = Ma9ForegroundService.consumePendingUncleanExitNotice()
        val fromDisk = if (fromService == null && !Ma9ForegroundService.isTaskRunning) {
            RunningMarker.consumeUncleanExit(
                File(dataRootPath()),
                android.os.Process.myPid(),
                allowSamePidWhenIdle = true,
            )?.also { Ma9ForegroundService.recordUncleanExitNotice(it) }
        } else {
            null
        }
        val notice = fromService ?: fromDisk ?: return
        tvRunStateDetail.text = notice.messageZh
        Toast.makeText(this, notice.messageZh, Toast.LENGTH_LONG).show()
    }

    override fun onStop() {
        tvRunTotals.removeCallbacks(refreshTotals)
        if (startedActivity?.get() === this) startedActivity = null
        Ma9ForegroundService.removeLogListener(logListener)
        Ma9ForegroundService.removeStatusListener(statusListener)
        Ma9AccessibilityService.removeConnectionListener(accessibilityListener)
        Ma9Application.shizukuBackend.removeStatusListener(shizukuStatusListener)
        super.onStop()
    }

    private fun switchTheme(mode: String) {
        val op = OverlayPrefs(this)
        op.themeMode = mode
        applyHostTheme()
        LocalDashboardWebView.syncTheme(dashboardWebView, op.themeMode)
        if (Ma9ForegroundService.isProjectionReady) {
            startService(Intent(this, Ma9ForegroundService::class.java).apply {
                action = Ma9ForegroundService.ACTION_REFRESH_THEME
            })
        }
    }

    private fun applyHostTheme() {
        OverlayTheme.sync(this)
        inputModeSelector.refresh()
        val mode = OverlayPrefs(this).themeMode
        val light = OverlayTheme.isLight
        val pageBg = Color.parseColor(if (light) "#F4F6F9" else "#111418")
        val textPri = OverlayTheme.color(OverlayTheme.TEXT_PRIMARY)
        val textMut = OverlayTheme.color(OverlayTheme.TEXT_MUTED)

        rootScroll.setBackgroundColor(pageBg)
        for (card in listOf(cardPermissions, cardFlagships, cardRulePack, cardAppUpdate, cardDashboardWeb, panelExperimental)) {
            card.background = OverlayTheme.roundedBg(this, OverlayTheme.BG_CARD, 12f, OverlayTheme.BORDER_SUBTLE, 1f)
        }
        for (id in listOf(
            R.id.tvBrandTitle, R.id.tvPermHeader, R.id.tvFlagshipHeader,
            R.id.tvRuleHeader, R.id.tvAppUpdateHeader, R.id.tvWebHeader, R.id.tvChannelSummary,
        )) {
            findViewById<TextView>(id).setTextColor(textPri)
        }
        for (id in listOf(
            R.id.tvRunTotals, R.id.tvQuickSteps, R.id.tvPermissionSummary, R.id.tvEmergencyStopHint,
            R.id.tvRulePackStatus, R.id.tvAppUpdateStatus, R.id.ruleSourceInfo,
        )) {
            findViewById<TextView>(id).setTextColor(textMut)
        }
        tvLogOutput.background = OverlayTheme.roundedBg(this, OverlayTheme.BG_WELL, 8f, OverlayTheme.BORDER_SUBTLE, 1f)
        tvLogOutput.setTextColor(textPri)

        val activeTint = ColorStateList.valueOf(OverlayTheme.color(OverlayTheme.ACCENT_PRIMARY))
        val idleTint = ColorStateList.valueOf(OverlayTheme.color(OverlayTheme.BTN_SECONDARY))
        val idleFg = OverlayTheme.color(OverlayTheme.TEXT_PRIMARY)
        for ((btn, key) in listOf(
            btnThemeLight to OverlayPrefs.THEME_LIGHT,
            btnThemeDark to OverlayPrefs.THEME_DARK,
            btnThemeSystem to OverlayPrefs.THEME_SYSTEM,
        )) {
            val active = mode == key
            btn.backgroundTintList = if (active) activeTint else idleTint
            btn.setTextColor(if (active) Color.WHITE else idleFg)
        }
        for (secId in listOf(
            R.id.btnGrantOverlay, R.id.btnGrantAccessibility, R.id.btnRestrictedSettingsHelp,
            R.id.btnToggleOverlayConsole, R.id.btnBackgroundGuide,
            R.id.btnGrantShizuku, R.id.btnMpTrialLive, R.id.btnMpClassicLive,
            R.id.btnAppUpdate, R.id.btnPullOnlineRules, R.id.btnImportLocalRules, R.id.btnResetBuiltinRules,
            R.id.btnSaveRuleMirror, R.id.btnRefreshDashboard, R.id.btnToggleExperimental, R.id.routeManager, R.id.mirrorToggle,
        )) {
            findViewById<Button>(secId).apply {
                backgroundTintList = idleTint
                setTextColor(idleFg)
            }
        }
        for (button in listOf(btnAppUpdatePage, btnAppUpdateGroup)) {
            button.backgroundTintList = idleTint
            button.setTextColor(idleFg)
        }
        etRuleMirrorUrl.setTextColor(textPri)
        etRuleMirrorUrl.setHintTextColor(textMut)
        renderStatusBanner(Ma9ForegroundService.currentSnapshot)
    }

    private fun showRestrictedSettingsHelp() {
        AlertDialog.Builder(this)
            .setTitle("遇到受限设置？")
            .setMessage(
                "Android 13 及以上的部分手机可能限制开启无障碍服务。MA9 无障碍可模拟游戏内点击和滑动，" +
                    "也能在任务运行时监听音量下键以便急停。这是敏感权限，请确认用途后在系统设置中手动授权。\n\n" +
                    "在 MA9 的应用信息页，点右上角三个点 → 允许受限制的设置 → 按系统提示验证身份，" +
                    "然后返回无障碍设置开启 MA9。各品牌的菜单名称和位置可能不同。\n\n" +
                    "如果应用信息页没有这个选项，请先到无障碍设置尝试开启一次 MA9，再回应用信息页查看。",
            )
            .setPositiveButton("打开应用信息") { _, _ ->
                openPermissionSettings(
                    Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")),
                    "应用信息",
                )
            }
            .setNeutralButton("打开无障碍设置") { _, _ ->
                openPermissionSettings(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS), "无障碍设置")
            }
            .show()
    }

    private fun openPermissionSettings(intent: Intent, label: String) {
        try {
            startActivity(intent)
        } catch (_: ActivityNotFoundException) {
            Toast.makeText(this, "请在系统设置中手动打开${label}", Toast.LENGTH_LONG).show()
        } catch (_: SecurityException) {
            Toast.makeText(this, "请在系统设置中手动打开${label}", Toast.LENGTH_LONG).show()
        }
    }

    private fun openInputManager() {
        if (!Ma9Application.shizukuBackend.openShizukuManagerApp(this)) {
            Toast.makeText(this, "无法打开 Shizuku 或 Stellar 管理器", Toast.LENGTH_SHORT).show()
        }
    }

    private fun handleShizukuClick() {
        val sz = Ma9Application.shizukuBackend
        when {
            sz.isReady() -> openInputManager()
            !sz.isBinderAlive() -> {
                val opened = sz.openShizukuManagerApp(this)
                val message = if (opened) "请启动 Shizuku 服务或 Stellar 兼容层，再返回 MA9 授权"
                    else "请先安装并启动 Shizuku 或 Stellar，或使用无障碍输入"
                Toast.makeText(this, message, Toast.LENGTH_LONG).show()
            }
            sz.hasPermission() -> {
                sz.ensureBound(force = true)
                Toast.makeText(this, "正在连接 Shizuku 输入…", Toast.LENGTH_SHORT).show()
            }
            sz.shouldShowRationale() -> {
                Toast.makeText(this, "请在 Shizuku 或 Stellar 中勾选 MA9", Toast.LENGTH_LONG).show()
                if (!sz.openShizukuManagerApp(this)) sz.requestPermission()
            }
            else -> {
                if (Ma9ForegroundService.isProjectionReady) {
                    startService(Intent(this, Ma9ForegroundService::class.java).apply {
                        action = Ma9ForegroundService.ACTION_TEMP_HIDE_OVERLAY
                    })
                }
                window.decorView.postDelayed({ sz.requestPermission() }, 120L)
            }
        }
        refreshPermissions()
    }

    private fun syncExistingLogs() {
        val existing = Ma9ForegroundService.getRecentLogs()
        if (existing.isNotEmpty()) {
            logLines.clear()
            for (line in existing) logLines.addLast(line)
            renderLogText()
        }
    }

    private fun launchMediaProjectionPrompt() {
        if (!requireTouch()) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            AlertDialog.Builder(this)
                .setTitle("系统弹窗请务必选择【整个屏幕】")
                .setMessage("请勿选择单个应用。MA9 需要在你切回游戏后持续识别游戏画面。")
                .setPositiveButton("继续授权") { _, _ -> requestScreenCapture() }
                .setNegativeButton("取消", null)
                .show()
        } else {
            requestScreenCapture()
        }
    }

    private fun requestScreenCapture() {
        if (!Ma9ForegroundService.projectionLost && !requireTouch()) return
        val pm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val intent = if (Build.VERSION.SDK_INT >= 34) runCatching {
            pm.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
        }.getOrNull() else null
        projectionLauncher.launch(intent ?: pm.createScreenCaptureIntent())
    }

    private fun requireTouch(): Boolean {
        if (Ma9Application.inputRouter.isReady()) return true
        showMissingInput()
        return false
    }

    private fun showMissingInput() {
        Toast.makeText(this, OnboardingGuideHelper.missingInput(Ma9Application.inputRouter.mode), Toast.LENGTH_LONG).show()
        rootScroll.smoothScrollTo(0, cardPermissions.top)
    }

    private fun launchHomeTask(preset: HomePreset) {
        val task = OverlayConfigStore(this).homeTask(preset)
        if (preset == HomePreset.LOOT) {
            for ((id, key) in listOf(R.id.lootRounds to "rounds", R.id.lootMinutes to "budget_minutes")) {
                val field = findViewById<EditText>(id)
                if (field.text.isBlank()) continue
                val value = field.text.toString().toIntOrNull() ?: 0
                if (value < 1 || key == "rounds" && value > 999) {
                    field.error = if (key == "rounds") "请输入 1～999 局" else "请输入有效分钟数"
                    return
                }
                task.params.put(key, value)
            }
        }
        launchTaskWithFeedback(task.taskId, task.params, preset.limitMs)
    }

    private fun launchTaskWithFeedback(taskId: String, params: JSONObject, limitMs: Long = 0) {
        if (taskId != "webhook_test" && promptIfAmbiguous()) return
        val label = Ma9ForegroundService.taskLabelOf(taskId, params)
        val snap = Ma9ForegroundService.currentSnapshot
        if (taskId != "webhook_test" && !requireTouch()) return
        if (taskId != "webhook_test" && !snap.projectionReady) {
            Toast.makeText(this, "请先点「授权屏幕捕获」", Toast.LENGTH_SHORT).show()
            return
        }
        if (snap.state == HostRunState.RUNNING ||
            snap.state == HostRunState.PAUSED ||
            snap.state == HostRunState.WAITING_INPUT
        ) {
            Toast.makeText(this, "请先点「■ 停止」结束当前任务", Toast.LENGTH_SHORT).show()
            return
        }
        if (snap.state == HostRunState.STOPPING) {
            Toast.makeText(this, "正在收尾，请稍候 1 秒", Toast.LENGTH_SHORT).show()
            return
        }
        val title = if (limitMs > 0) "连续挂多人中（2 小时）" else label
        Toast.makeText(this, "▶ 已启动：$title（请切回游戏查看）", Toast.LENGTH_SHORT).show()
        startService(Intent(this, Ma9ForegroundService::class.java).apply {
            action = Ma9ForegroundService.ACTION_RUN_TASK
            putExtra(Ma9ForegroundService.EXTRA_TASK_ID, taskId)
            putExtra(Ma9ForegroundService.EXTRA_PARAMS_JSON, params.toString())
        })
        if (limitMs > 0) watchHomeTrial(label, limitMs)
    }

    private fun renderStatusBanner(snap: Ma9ForegroundService.StatusSnapshot) {
        val canStart = snap.state == HostRunState.IDLE || snap.state == HostRunState.STOPPED
        for (btn in listOf(
            btnScreenProbe, btnFreeRewards, btnLatencyProbe,
            btnLootRaceOne, btnMpTrialContinuous, btnMpTrialLive, btnMpClassicLive,
        )) {
            btn.isEnabled = canStart
        }

        val hasLast = !snap.lastTaskId.isNullOrBlank()
        btnRestartLast.isEnabled = canStart && hasLast
        btnRestartLast.text = if (hasLast) "↻ ${snap.lastTaskLabel.take(4)}" else "↻ 重开"

        val (bgHex, fgHex, title) = when (snap.state) {
            HostRunState.IDLE -> Triple(
                OverlayTheme.STATE_IDLE_SOFT,
                OverlayTheme.TEXT_PRIMARY,
                if (snap.projectionReady) "● 待命（悬浮窗已就绪）" else "● 待命（未启动悬浮窗）",
            )
            HostRunState.RUNNING -> Triple(
                OverlayTheme.STATE_RUNNING_SOFT,
                OverlayTheme.STATE_RUNNING_TEXT,
                "● 运行中：${snap.activeTaskLabel}",
            )
            HostRunState.PAUSED -> Triple(
                OverlayTheme.STATE_PAUSED_SOFT,
                OverlayTheme.STATE_PAUSED_TEXT,
                "● 已暂停：${snap.activeTaskLabel}",
            )
            HostRunState.WAITING_MAINTENANCE -> Triple(
                OverlayTheme.STATE_PAUSED_SOFT, OverlayTheme.STATE_PAUSED_TEXT, "● 维护等待",
            )
            HostRunState.WAITING_INPUT -> Triple(
                OverlayTheme.STATE_PAUSED_SOFT,
                OverlayTheme.STATE_PAUSED_TEXT,
                "● 已挂起：${snap.activeTaskLabel}",
            )
            HostRunState.STOPPING -> Triple(
                OverlayTheme.STATE_PAUSED_SOFT,
                OverlayTheme.STATE_PAUSED_TEXT,
                "● 正在安全停止...",
            )
            HostRunState.STOPPED -> Triple(
                OverlayTheme.STATE_STOPPED_SOFT,
                OverlayTheme.STATE_STOPPED_TEXT,
                if (hasLast) "● 已停止：${snap.lastTaskLabel}" else "● 已停止",
            )
        }
        cardRunState.background = OverlayTheme.roundedBg(this, bgHex, 12f, OverlayTheme.BORDER_SUBTLE, 1f)
        tvRunStateTitle.text = title
        tvRunStateTitle.setTextColor(OverlayTheme.color(fgHex))
        tvRunStateDetail.text = QueueRunPolicy.capturePauseHint(snap.state) ?: snap.detail
        tvRunTotals.removeCallbacks(refreshTotals)
        tvRunTotals.post(refreshTotals)
        tvRunStateDetail.setTextColor(OverlayTheme.color(OverlayTheme.TEXT_SECONDARY))

        btnPauseResume.isEnabled = snap.state == HostRunState.WAITING_MAINTENANCE &&
            com.ma9.host.service.ScheduledWindowAlarmReceiver.host?.canStartAfterPreventiveStop == true ||
            snap.state in setOf(
            HostRunState.RUNNING, HostRunState.PAUSED, HostRunState.WAITING_INPUT,
        )
        btnPauseResume.text = when (snap.state) {
            HostRunState.WAITING_MAINTENANCE, HostRunState.WAITING_INPUT, HostRunState.PAUSED -> "▶ 继续"
            else -> "⏸ 暂停"
        }
        btnEmergencyStop.isEnabled = snap.state == HostRunState.RUNNING || snap.state == HostRunState.WAITING_MAINTENANCE ||
            snap.state == HostRunState.PAUSED ||
            snap.state == HostRunState.WAITING_INPUT
        btnEmergencyStop.text = if (snap.state == HostRunState.STOPPING) "停止中" else "■ 停止"
    }

    private fun refreshPermissions() {
        val overlayOk = Settings.canDrawOverlays(this)
        inputModeSelector.refresh()
        val mode = Ma9Application.inputRouter.mode
        val showShell = Ma9Application.shizukuBackend.allowStartup(mode)
        findViewById<Button>(R.id.btnGrantShizuku).visibility = if (showShell) View.VISIBLE else View.GONE
        findViewById<Button>(R.id.btnGrantAccessibility).visibility =
            if (mode == InputMode.SHIZUKU) View.GONE else View.VISIBLE
        val a11yOk = mode != InputMode.SHIZUKU && Ma9AccessibilityService.isConnected()
        val projOk = Ma9ForegroundService.isProjectionReady
        val shizukuOk = showShell && Ma9Application.shizukuBackend.isReady()
        val inputDetail = when {
            Ma9Application.inputRouter.isDegradedToAccessibility && a11yOk -> "正在使用无障碍"
            shizukuOk && a11yOk -> "Shizuku 和无障碍均已就绪，优先使用 Shizuku"
            shizukuOk -> "Shizuku 已就绪"
            a11yOk -> "无障碍已就绪"
            else -> "待连接"
        }
        val frozen = mode != InputMode.SHIZUKU && !a11yOk && OnboardingGuideHelper.frozen(this)
        findViewById<TextView>(R.id.tvQuickSteps).apply {
            text = if (frozen) OnboardingGuideHelper.FROZEN else
                OnboardingGuideHelper.nextStep(a11yOk || shizukuOk, overlayOk, projOk, Build.VERSION.SDK_INT)
            setOnClickListener(if (frozen) View.OnClickListener {
                openPermissionSettings(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS), "无障碍设置")
            } else null)
        }
        tvPermissionSummary.text =
            "触控：$inputDetail\n悬浮窗：${if (overlayOk) "已授权" else "待授权"}" +
                " · 屏幕捕获：${if (projOk) "运行中" else "待授权"}"

        val stopControls = if (a11yOk) "音量下键、悬浮红键" else "悬浮红键"
        tvEmergencyStopHint.text = if (NotificationManagerCompat.from(this).areNotificationsEnabled()) {
            "任务急停：$stopControls、通知栏「停止」"
        } else {
            "任务急停：$stopControls。允许 MA9 通知后，也可在通知栏点「停止」。"
        }
    }

    private fun dataRootPath(): String = File(filesDir, "ma9_data").apply { mkdirs() }.absolutePath

    private fun promptIfAmbiguous(): Boolean {
        if (!HostChannelAndRulesHelper.needsChoice(latestChannelSync)) return false
        Toast.makeText(this, QueueRunPolicy.MULTIPLE_CHANNELS, Toast.LENGTH_LONG).show()
        tvChannelSummary.performClick()
        return true
    }

    private fun refreshChannelsAsync(pick: Boolean) {
        ioExecutor.execute {
            runCatching {
                val synced = HostChannelAndRulesHelper.syncChannels(this, dataRootPath())
                runOnUiThread {
                    latestChannelSync = synced
                    tvChannelSummary.text = HostChannelAndRulesHelper.formatChannelSummary(synced)
                    if (pick && isForeground && !isFinishing && !isDestroyed) tvChannelSummary.performClick()
                }
            }
        }
    }

    private fun showMirror(open: Boolean) {
        findViewById<View>(R.id.mirrorOptions).visibility = if (open) View.VISIBLE else View.GONE
        findViewById<Button>(R.id.mirrorToggle).text = if (open) "自定义镜像源 ▴" else "自定义镜像源 ▾"
    }

    private fun renderRulePackStatus(st: JSONObject?) {
        if (st == null) return
        val lbl = st.optString("label_zh", "内置默认规则")
        val cnt = st.optInt("file_count", 0)
        val upd = st.optString("updated_at", "")
        val mirror = st.optString("mirror_url", "")
        val suffix = buildString {
            if (cnt > 0) append(" · ${cnt}项")
            if (upd.isNotEmpty()) append(" · $upd")
        }
        tvRulePackStatus.text = "当前规则：$lbl$suffix"
        if (etRuleMirrorUrl.text.isNullOrEmpty() && mirror.isNotEmpty()) {
            etRuleMirrorUrl.setText(mirror)
            showMirror(true)
        }
    }

    private fun bootstrapPythonPanels() {
        ioExecutor.execute {
            runCatching {
                val sandbox = AssetBundleExtractor(this).ensurePrepared()
                val dRoot = sandbox.dataRoot.absolutePath
                val bRoot = sandbox.bundleRoot.absolutePath
                val synced = HostChannelAndRulesHelper.syncChannels(this, dRoot)
                val ruleSt = PythonBridge.getRulePackPanel(dRoot)
                val whCfg = PythonBridge.getWebhookConfig(dRoot)
                val srv = PythonBridge.ensureLocalDashboardServer(bRoot, dRoot, 18391)
                val port = srv.optInt("port", 0)
                val theme = OverlayPrefs(this).themeMode
                runOnUiThread {
                    latestChannelSync = synced
                    tvChannelSummary.text = HostChannelAndRulesHelper.formatChannelSummary(synced)
                    renderRulePackStatus(ruleSt)
                    etWebhookUrl.setText(whCfg.optString("url", ""))
                    etWebhookSecret.setText(whCfg.optString("secret", ""))
                    if (port > 0) {
                        localDashboardPort = port
                        dashboardWebView?.let { LocalDashboardWebView.bindLoopbackPort(it, port, theme) }
                    }
                }
            }.onFailure { err ->
                runOnUiThread { appendLog("[提示] 初始化提示：${err.message}") }
            }
        }
    }

    private fun saveWebhookSettings() {
        val url = etWebhookUrl.text.toString().trim()
        val secret = etWebhookSecret.text.toString().trim()
        ioExecutor.execute {
            runCatching {
                val payload = JSONObject()
                    .put("enabled", url.isNotEmpty())
                    .put("provider", "auto")
                    .put("url", url)
                    .put("secret", secret)
                PythonBridge.saveWebhookConfig(dataRootPath(), payload)
                runOnUiThread {
                    Toast.makeText(this, "推送设置已保存", Toast.LENGTH_SHORT).show()
                }
            }
        }
    }

    private fun appendLog(line: String) {
        logLines.addLast(line)
        while (logLines.size > 50) logLines.removeFirst()
        renderLogText()
    }

    private fun renderLogText() {
        tvLogOutput.text = logLines.asReversed().joinToString("\n")
    }

    override fun onDestroy() {
        dashboardWebView?.destroy()
        dashboardWebView = null
        ioExecutor.shutdownNow()
        updateExecutor.shutdownNow()
        super.onDestroy()
    }
}

// The standalone engine's available-fuel budget can last six hours. Keep this cap
// independent of the Activity lifecycle and cancel it when the accepted run ends.
private fun watchHomeTrial(label: String, limitMs: Long) {
    val handler = Handler(Looper.getMainLooper())
    lateinit var limit: HomeTrialLimit
    limit = HomeTrialLimit(label, onStart = {
        handler.removeCallbacksAndMessages(null)
        handler.postDelayed({
            if (limit.close() && Ma9ForegroundService.isTaskRunning) {
                EmergencyStopBus.triggerStop("多人中已到 2 小时上限")
            }
        }, limitMs)
    }, onClose = {
        Ma9ForegroundService.removeStatusListener(limit)
        handler.removeCallbacksAndMessages(null)
    })
    handler.postDelayed({ limit.close() }, 5_000L) // Disarm if the service rejects the request.
    Ma9ForegroundService.addStatusListener(limit)
}

internal class HomeTrialLimit(
    private val label: String,
    private val onStart: () -> Unit,
    private val onClose: () -> Unit,
) : (Ma9ForegroundService.StatusSnapshot) -> Unit {
    private var started = false
    private var closed = false

    @Synchronized override fun invoke(snap: Ma9ForegroundService.StatusSnapshot) {
        if (closed) return
        if (snap.state == HostRunState.IDLE || snap.state == HostRunState.STOPPED) {
            if (started) close()
            return
        }
        if (snap.state == HostRunState.STOPPING || snap.queueTotal != 1 ||
            snap.activeTaskId != "multiplayer" || snap.activeTaskLabel != label) {
            close()
            return
        }
        if (started) return
        started = true
        onStart()
    }

    @Synchronized fun close(): Boolean {
        if (closed) return false
        closed = true
        onClose()
        return true
    }
}
