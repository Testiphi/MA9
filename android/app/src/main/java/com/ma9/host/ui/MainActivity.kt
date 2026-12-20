package com.ma9.host.ui

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Color
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import com.ma9.host.Ma9Application
import com.ma9.host.R
import com.ma9.host.input.Ma9AccessibilityService
import com.ma9.host.runtime.AssetBundleExtractor
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.HostRunState
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.PythonBridge
import com.ma9.host.service.Ma9ForegroundService
import org.json.JSONObject
import java.io.File
import java.util.concurrent.Executors

/**
 * MVP Phase 1 control console with live 5-state status banner, instant Toast feedback,
 * and synchronized Pause / Resume / Restart / Emergency Stop controls.
 */
class MainActivity : AppCompatActivity() {

    private lateinit var cardRunState: LinearLayout
    private lateinit var tvRunStateTitle: TextView
    private lateinit var tvRunStateDetail: TextView
    private lateinit var tvPermissionSummary: TextView
    private lateinit var tvLogOutput: TextView
    private lateinit var cbInspectOnly: CheckBox
    private lateinit var cbIncludeClub: CheckBox
    private lateinit var cbIncludePass: CheckBox
    private lateinit var etWebhookUrl: EditText
    private lateinit var etWebhookSecret: EditText

    private lateinit var btnScreenProbe: Button
    private lateinit var btnFreeRewards: Button
    private lateinit var btnTreasureHunt: Button
    private lateinit var btnLatencyProbe: Button
    private lateinit var btnLootDryRun: Button
    private lateinit var btnLootRaceOne: Button
    private lateinit var btnPauseResume: Button
    private lateinit var btnRestartLast: Button
    private lateinit var btnEmergencyStop: Button

    private val ioExecutor = Executors.newSingleThreadExecutor()
    private val logLines = ArrayDeque<String>()

    private val notificationPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (!granted) {
            appendLog("[权限] 未授予通知权限，状态栏急停按钮可能被系统折叠")
        }
        launchMediaProjectionPrompt()
    }

    private val projectionLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        if (result.resultCode == Activity.RESULT_OK && result.data != null) {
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
            appendLog("[权限] 已获取 MediaProjection 授权，正在启动悬浮控制台（请手动切至游戏使用，不自动跳转）...")
            Toast.makeText(this, "悬浮控制台启动中，请手动切回游戏操作", Toast.LENGTH_LONG).show()
        } else {
            appendLog("[权限] 用户取消了录屏授权")
        }
        refreshPermissions()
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
        runOnUiThread {
            refreshPermissions()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        cardRunState = findViewById(R.id.cardRunState)
        tvRunStateTitle = findViewById(R.id.tvRunStateTitle)
        tvRunStateDetail = findViewById(R.id.tvRunStateDetail)
        tvPermissionSummary = findViewById(R.id.tvPermissionSummary)
        tvLogOutput = findViewById(R.id.tvLogOutput)
        cbInspectOnly = findViewById(R.id.cbInspectOnly)
        cbIncludeClub = findViewById(R.id.cbIncludeClub)
        cbIncludePass = findViewById(R.id.cbIncludePass)
        etWebhookUrl = findViewById(R.id.etWebhookUrl)
        etWebhookSecret = findViewById(R.id.etWebhookSecret)

        btnScreenProbe = findViewById(R.id.btnScreenProbe)
        btnFreeRewards = findViewById(R.id.btnFreeRewards)
        btnTreasureHunt = findViewById(R.id.btnTreasureHunt)
        btnLatencyProbe = findViewById(R.id.btnLatencyProbe)
        btnLootDryRun = findViewById(R.id.btnLootDryRun)
        btnLootRaceOne = findViewById(R.id.btnLootRaceOne)
        btnPauseResume = findViewById(R.id.btnPauseResume)
        btnRestartLast = findViewById(R.id.btnRestartLast)
        btnEmergencyStop = findViewById(R.id.btnEmergencyStop)

        val prefs = getSharedPreferences(Ma9Application.PREFS_NAME, MODE_PRIVATE)
        cbIncludeClub.isChecked = prefs.getBoolean(Ma9Application.KEY_INCLUDE_CLUB, false)
        cbIncludePass.isChecked = prefs.getBoolean(Ma9Application.KEY_INCLUDE_PASS, false)
        cbIncludeClub.setOnCheckedChangeListener { _, checked ->
            prefs.edit().putBoolean(Ma9Application.KEY_INCLUDE_CLUB, checked).apply()
        }
        cbIncludePass.setOnCheckedChangeListener { _, checked ->
            prefs.edit().putBoolean(Ma9Application.KEY_INCLUDE_PASS, checked).apply()
        }

        findViewById<Button>(R.id.btnGrantOverlay).setOnClickListener {
            val intent = Intent(
                Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                Uri.parse("package:$packageName"),
            )
            startActivity(intent)
        }

        findViewById<Button>(R.id.btnGrantAccessibility).setOnClickListener {
            startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
        }

        findViewById<Button>(R.id.btnGrantShizuku).setOnClickListener {
            val sz = Ma9Application.shizukuBackend
            appendLog("[Shizuku] ${sz.diagnosticSummary()}")
            when {
                !sz.isBinderAlive() -> {
                    Toast.makeText(this, "未检测到运行中的 Shizuku 服务，请先在 Shizuku / Scene 中启动", Toast.LENGTH_LONG).show()
                    appendLog("[Shizuku] 未检测到运行中的 Shizuku 服务")
                }
                sz.isReady() -> {
                    Toast.makeText(this, "Shizuku 多指服务已就绪（${sz.statusLabel()}）", Toast.LENGTH_SHORT).show()
                    appendLog("[Shizuku] ${sz.statusLabel()}")
                }
                sz.hasPermission() -> {
                    sz.ensureBound(force = true)
                    Toast.makeText(this, "Shizuku 已授权，正在绑定多指服务...", Toast.LENGTH_SHORT).show()
                    appendLog("[Shizuku] 正在绑定三槽多指 UserService...")
                }
                sz.shouldShowRationale() -> {
                    Toast.makeText(this, "请在 Shizuku「已授权应用」中手动开启 MA9", Toast.LENGTH_LONG).show()
                    if (!sz.openShizukuManagerApp()) {
                        sz.requestPermission()
                    }
                }
                else -> {
                    if (Ma9ForegroundService.isProjectionReady) {
                        startService(
                            Intent(this, Ma9ForegroundService::class.java).apply {
                                action = Ma9ForegroundService.ACTION_TEMP_HIDE_OVERLAY
                            }
                        )
                    }
                    window.decorView.postDelayed({ sz.requestPermission() }, 120L)
                    Toast.makeText(this, "已发起 Shizuku 授权请求（长按此键可直开 Shizuku）", Toast.LENGTH_LONG).show()
                }
            }
            refreshPermissions()
        }
        findViewById<Button>(R.id.btnGrantShizuku).setOnLongClickListener {
            val ok = Ma9Application.shizukuBackend.openShizukuManagerApp()
            if (!ok) {
                Toast.makeText(this, "未找到 Shizuku 管理器应用", Toast.LENGTH_SHORT).show()
            }
            true
        }

        findViewById<Button>(R.id.btnStartProjection).setOnClickListener {
            if (!Settings.canDrawOverlays(this)) {
                Toast.makeText(this, "请先授予悬浮窗权限", Toast.LENGTH_SHORT).show()
                appendLog("[权限] 请先授予悬浮窗权限")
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
                Toast.makeText(this, "请先点击「启动录屏」开启悬浮控制台", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            val svc = Intent(this, Ma9ForegroundService::class.java).apply {
                action = Ma9ForegroundService.ACTION_TOGGLE_OVERLAY_CONSOLE
            }
            startService(svc)
        }

        btnScreenProbe.setOnClickListener {
            launchTaskWithFeedback("screen_probe", JSONObject())
        }

        btnFreeRewards.setOnClickListener {
            val mode = if (cbInspectOnly.isChecked) "inspect" else "claim"
            val params = JSONObject()
                .put("mode", mode)
                .put("include_club", cbIncludeClub.isChecked)
                .put("include_pass", cbIncludePass.isChecked)
                .put("account_conflict_policy", OverlayConfigStore(this).accountConflictPolicy)
            launchTaskWithFeedback("free_rewards", params)
        }

        btnTreasureHunt.setOnClickListener {
            val mode = if (cbInspectOnly.isChecked) "inspect" else "run"
            launchTaskWithFeedback(
                "treasure_hunt",
                JSONObject()
                    .put("mode", mode)
                    .put("account_conflict_policy", OverlayConfigStore(this).accountConflictPolicy),
            )
        }

        btnLatencyProbe.setOnClickListener {
            launchTaskWithFeedback("latency_probe", JSONObject().put("samples", 12))
        }

        btnLootDryRun.setOnClickListener {
            val mode = if (cbInspectOnly.isChecked) "inspect" else "select"
            launchTaskWithFeedback(
                "daily_loot",
                JSONObject()
                    .put("mode", mode)
                    .put("rounds", 1)
                    .put("account_conflict_policy", OverlayConfigStore(this).accountConflictPolicy),
            )
        }

        btnLootRaceOne.setOnClickListener {
            if (!Ma9Application.shizukuBackend.isReady()) {
                Toast.makeText(this, "请先点「Shizuku」完成多指授权后再开启实车驾驶", Toast.LENGTH_LONG).show()
                appendLog("[车辆战利品] 未检测到 Shizuku 多指就绪，已阻止发车")
                return@setOnClickListener
            }
            launchTaskWithFeedback(
                "daily_loot",
                JSONObject()
                    .put("mode", "race")
                    .put("rounds", 1)
                    .put("account_conflict_policy", OverlayConfigStore(this).accountConflictPolicy),
            )
        }

        btnPauseResume.setOnClickListener {
            val svc = Intent(this, Ma9ForegroundService::class.java).apply {
                action = Ma9ForegroundService.ACTION_PAUSE_OR_RESUME
            }
            startService(svc)
        }

        btnRestartLast.setOnClickListener {
            val snap = Ma9ForegroundService.currentSnapshot
            val lastLbl = snap.lastTaskLabel
            if (lastLbl.isEmpty()) {
                Toast.makeText(this, "暂无上次任务记录", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            Toast.makeText(this, "↻ 已触发重新开始：$lastLbl（不自动跳转）", Toast.LENGTH_SHORT).show()
            val svc = Intent(this, Ma9ForegroundService::class.java).apply {
                action = Ma9ForegroundService.ACTION_RESTART_LAST
            }
            startService(svc)
        }

        btnEmergencyStop.setOnClickListener {
            EmergencyStopBus.triggerStop("main_activity_stop")
            Toast.makeText(this, "已发送停止指令，正在安全收尾...", Toast.LENGTH_SHORT).show()
        }

        findViewById<Button>(R.id.btnSaveWebhook).setOnClickListener {
            saveWebhookSettings()
        }

        findViewById<Button>(R.id.btnMockWechat).setOnClickListener {
            launchTaskWithFeedback("webhook_test", JSONObject().put("local_simulation", true))
        }

        findViewById<Button>(R.id.btnTestWebhook).setOnClickListener {
            launchTaskWithFeedback("webhook_test", JSONObject().put("dry_run", false))
        }

        loadWebhookSettings()
    }

    override fun onStart() {
        super.onStart()
        syncExistingLogs()
        Ma9ForegroundService.addLogListener(logListener)
        Ma9ForegroundService.addStatusListener(statusListener)
        Ma9Application.shizukuBackend.addStatusListener(shizukuStatusListener)
        if (Ma9Application.shizukuBackend.hasPermission()) {
            Ma9Application.shizukuBackend.ensureBound()
        }
        refreshPermissions()
    }

    override fun onResume() {
        super.onResume()
        if (Ma9ForegroundService.isProjectionReady) {
            startService(
                Intent(this, Ma9ForegroundService::class.java).apply {
                    action = Ma9ForegroundService.ACTION_RESTORE_OVERLAY
                }
            )
        }
        Ma9Application.shizukuBackend.refreshOnForeground()
        refreshPermissions()
    }

    override fun onStop() {
        Ma9ForegroundService.removeLogListener(logListener)
        Ma9ForegroundService.removeStatusListener(statusListener)
        Ma9Application.shizukuBackend.removeStatusListener(shizukuStatusListener)
        super.onStop()
    }

    private fun syncExistingLogs() {
        val existing = Ma9ForegroundService.getRecentLogs()
        if (existing.isNotEmpty()) {
            logLines.clear()
            for (line in existing) {
                logLines.addLast(line)
            }
            renderLogText()
        }
    }

    private fun launchMediaProjectionPrompt() {
        val pm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        projectionLauncher.launch(pm.createScreenCaptureIntent())
    }

    private fun launchTaskWithFeedback(taskId: String, params: JSONObject) {
        val label = Ma9ForegroundService.taskLabelOf(taskId, params)
        val snap = Ma9ForegroundService.currentSnapshot
        if (taskId != "webhook_test" && !snap.projectionReady) {
            Toast.makeText(this, "请先点击「启动录屏悬浮」", Toast.LENGTH_SHORT).show()
            return
        }
        if (taskId in setOf("free_rewards", "treasure_hunt", "daily_loot", "daily_events", "season_events", "multiplayer", "gauntlet") &&
            params.optString("mode") != "inspect" &&
            !Ma9Application.inputRouter.isReady()
        ) {
            Toast.makeText(this, "请先授权 Shizuku 或开启无障碍服务", Toast.LENGTH_SHORT).show()
            return
        }
        if (snap.state == HostRunState.RUNNING || snap.state == HostRunState.PAUSED) {
            Toast.makeText(this, "当前任务尚未停止，请先点「■ 停止」", Toast.LENGTH_SHORT).show()
            return
        }
        if (snap.state == HostRunState.STOPPING) {
            Toast.makeText(this, "正在收尾上一任务，请稍候 1 秒后再点", Toast.LENGTH_SHORT).show()
            return
        }
        val hint = when {
            params.optBoolean("local_simulation") -> "正在本地模拟微信推送，不联网"
            taskId == "webhook_test" -> "▶ 正在发送推送测试..."
            else -> "▶ 已启动：$label（不自动跳端，建议切回游戏并在悬浮窗内操作）"
        }
        Toast.makeText(this, hint, Toast.LENGTH_SHORT).show()
        val svc = Intent(this, Ma9ForegroundService::class.java).apply {
            action = Ma9ForegroundService.ACTION_RUN_TASK
            putExtra(Ma9ForegroundService.EXTRA_TASK_ID, taskId)
            putExtra(Ma9ForegroundService.EXTRA_PARAMS_JSON, params.toString())
        }
        startService(svc)
    }

    private fun renderStatusBanner(snap: Ma9ForegroundService.StatusSnapshot) {
        val canStart = snap.state == HostRunState.IDLE || snap.state == HostRunState.STOPPED
        btnScreenProbe.isEnabled = canStart
        btnFreeRewards.isEnabled = canStart
        btnTreasureHunt.isEnabled = canStart
        btnLatencyProbe.isEnabled = canStart
        btnLootDryRun.isEnabled = canStart
        btnLootRaceOne.isEnabled = canStart

        val hasLast = !snap.lastTaskId.isNullOrBlank()
        btnRestartLast.isEnabled = canStart && hasLast
        btnRestartLast.text = if (hasLast) "↻ 重开：${snap.lastTaskLabel.take(4)}" else "↻ 重开上次"

        when (snap.state) {
            HostRunState.IDLE -> {
                cardRunState.setBackgroundColor(Color.parseColor("#1E293B"))
                tvRunStateTitle.text = if (snap.projectionReady) "● 待命（录屏已就绪，可启动任务）" else "● 待命（尚未启动录屏悬浮）"
                tvRunStateTitle.setTextColor(Color.parseColor("#E2E8F0"))
                btnPauseResume.isEnabled = false
                btnPauseResume.text = "⏸ 暂停"
                btnEmergencyStop.isEnabled = false
                btnEmergencyStop.text = "■ 停止"
            }
            HostRunState.RUNNING -> {
                cardRunState.setBackgroundColor(Color.parseColor("#064E3B"))
                tvRunStateTitle.text = "● 运行中：${snap.activeTaskLabel}"
                tvRunStateTitle.setTextColor(Color.parseColor("#6EE7B7"))
                btnPauseResume.isEnabled = true
                btnPauseResume.text = "⏸ 暂停"
                btnPauseResume.backgroundTintList = ColorStateList.valueOf(Color.parseColor("#D97706"))
                btnEmergencyStop.isEnabled = true
                btnEmergencyStop.text = "■ 停止"
            }
            HostRunState.PAUSED -> {
                cardRunState.setBackgroundColor(Color.parseColor("#78350F"))
                tvRunStateTitle.text = "● 已暂停：${snap.activeTaskLabel}"
                tvRunStateTitle.setTextColor(Color.parseColor("#FDE68A"))
                btnPauseResume.isEnabled = true
                btnPauseResume.text = "▶ 继续"
                btnPauseResume.backgroundTintList = ColorStateList.valueOf(Color.parseColor("#059669"))
                btnEmergencyStop.isEnabled = true
                btnEmergencyStop.text = "■ 停止"
            }
            HostRunState.STOPPING -> {
                cardRunState.setBackgroundColor(Color.parseColor("#7C2D12"))
                tvRunStateTitle.text = "● 正在安全停止..."
                tvRunStateTitle.setTextColor(Color.parseColor("#FDBA74"))
                btnPauseResume.isEnabled = false
                btnPauseResume.text = "⏸ 暂停"
                btnEmergencyStop.isEnabled = false
                btnEmergencyStop.text = "停止中..."
            }
            HostRunState.STOPPED -> {
                cardRunState.setBackgroundColor(Color.parseColor("#3F1D2B"))
                tvRunStateTitle.text = if (hasLast) "● 已停止：${snap.lastTaskLabel}（可重新开始）" else "● 已停止（可重新开始）"
                tvRunStateTitle.setTextColor(Color.parseColor("#FCA5A5"))
                btnPauseResume.isEnabled = false
                btnPauseResume.text = "⏸ 暂停"
                btnEmergencyStop.isEnabled = false
                btnEmergencyStop.text = "■ 停止"
            }
        }
        tvRunStateDetail.text = snap.detail
    }

    private fun refreshPermissions() {
        val overlayOk = Settings.canDrawOverlays(this)
        val a11yOk = Ma9AccessibilityService.isConnected()
        val projOk = Ma9ForegroundService.isProjectionReady
        val sz = Ma9Application.shizukuBackend
        val szLabel = sz.statusLabel()
        tvPermissionSummary.text = buildString {
            append("悬浮窗：${if (overlayOk) "已授权" else "未授权"}  |  ")
            append("无障碍：${if (a11yOk) "已开启" else "未开启"}\n")
            append("Shizuku：$szLabel  |  ")
            append("录屏：${if (projOk) "运行中" else "未启动"}")
            if (sz.isBinderAlive() && !sz.isReady()) {
                append("\nShizuku 诊断：${sz.diagnosticSummary()}")
            }
        }
    }

    private fun dataRootPath(): String = File(filesDir, "ma9_data").apply { mkdirs() }.absolutePath

    private fun loadWebhookSettings() {
        ioExecutor.execute {
            runCatching {
                AssetBundleExtractor(this).ensurePrepared()
                val cfg = PythonBridge.getWebhookConfig(dataRootPath())
                runOnUiThread {
                    etWebhookUrl.setText(cfg.optString("url", ""))
                    etWebhookSecret.setText(cfg.optString("secret", ""))
                    appendLog("[宿主] 已加载本地推送配置（渠道：${cfg.optString("provider", "auto")}）")
                }
            }.onFailure { err ->
                runOnUiThread { appendLog("[宿主] 配置读取提示：${err.message}") }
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
                val res = PythonBridge.saveWebhookConfig(dataRootPath(), payload)
                runOnUiThread {
                    Toast.makeText(this, "推送配置已保存", Toast.LENGTH_SHORT).show()
                    appendLog("[推送] 配置已保存（渠道：${res.optString("provider", "auto")}）")
                }
            }.onFailure { err ->
                runOnUiThread { appendLog("[推送] 保存失败：${err.message}") }
            }
        }
    }

    private fun appendLog(line: String) {
        logLines.addLast(line)
        while (logLines.size > 50) {
            logLines.removeFirst()
        }
        renderLogText()
    }

    private fun renderLogText() {
        // Show newest log lines on top so user sees fresh feedback without scrolling down
        tvLogOutput.text = logLines.asReversed().joinToString("\n")
    }

    override fun onDestroy() {
        ioExecutor.shutdownNow()
        super.onDestroy()
    }
}
