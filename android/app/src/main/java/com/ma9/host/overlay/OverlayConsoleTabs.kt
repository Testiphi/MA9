package com.ma9.host.overlay

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.graphics.Typeface
import android.provider.Settings
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.style.ForegroundColorSpan
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.core.view.doOnNextLayout
import com.ma9.host.BuildConfig
import com.ma9.host.Ma9Application
import com.ma9.host.input.InputMode
import com.ma9.host.input.Ma9AccessibilityService
import com.ma9.host.runtime.AccountMemoBridge
import com.ma9.host.runtime.CarPriorityOverrides
import com.ma9.host.runtime.CustomEventTapeManager
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.MaintenanceSchedulePolicy
import com.ma9.host.runtime.VehicleCatalogRepository
import com.ma9.host.ui.OnboardingGuideHelper
import org.json.JSONObject

/**
 * Modular 6-tab workspace builder for the MA9 expanded floating console:
 *   1. TASKS    — Clean ordered checkable business queue + collapsible roadmap + Switch/Segmented params
 *   2. STATS    — Live detected nav node, viewport, battery, latency & today's counters + midnight reset
 *   3. LOGS     — Semantic color-coded log viewer with ALL / KEY / ALERT filter pills + 1-tap copy
 *   4. TOOLS    — Consolidated diagnostics (screen probe, latency probe), 9-channel Webhook, JSON config import/export
 *   5. SETTINGS — Permissions, mobile hangup protection (backlight dim + low-battery stop), dock & opacity controls
 */
internal class OverlayConsoleTabs(
    private val context: Context,
    private val rawContext: Context,
    private val config: OverlayConfigStore,
    private val prefs: OverlayPrefs,
    private val stats: OverlayStatsTracker,
    private val hangupGuard: OverlayHangupGuard,
    private val actions: TabActions,
) {
    interface TabActions {
        fun onRunSingleTask(taskId: String, params: JSONObject)
        fun onStopScan()
        fun onClearLogs()
        fun onLoadWebhook(callback: (JSONObject?) -> Unit)
        fun onSaveWebhook(url: String, secret: String, callback: (Boolean, String) -> Unit)
        fun onLoadRouteShareStatus(callback: (JSONObject?) -> Unit) {}
        fun onResetRouteShare(callback: (Boolean, String, JSONObject?) -> Unit) {}
        fun onOpenMainActivity()
        fun onShutdownService()
        fun onRequestShizukuAuth()
        fun onOpenShizukuManager()
        fun onSetImeFocusable(focusable: Boolean, targetInput: View? = null)
        fun onSelectTab(tab: ConsoleTab)
        fun onConfigMutated()
        fun onAlphaChanged(alpha: Float)
        fun onResetDockPositions()
        fun onThemeChanged() {}
        fun onPanelScaleChanged() {}
        fun onUnread(count: Int) {}
        fun getCaptureSummary(): String
        fun isProjectionReady(): Boolean
        fun getLogsSnapshot(): List<String>
        fun buildDiagnosticSummary(): String
        fun buildCompactDiagnosticCode(): String = ""
        fun onExportDiagnosticBundle(callback: (Boolean, String) -> Unit) {}
    }

    enum class ConsoleTab(val shortLabel: String, val icon: OverlayIcon) {
        TASKS("任务", OverlayIcon.TASKS),
        ROUTES("路线", OverlayIcon.IMPORT),
        STATS("战绩", OverlayIcon.STATS),
        LOGS("日志", OverlayIcon.LOGS),
        TOOLS("工具", OverlayIcon.TOOLS),
        SETTINGS("设置", OverlayIcon.SETTINGS),
    }

    companion object {
        private val durationOptions = listOf(
            "0" to "不限时", "30" to "30分", "60" to "60分", "120" to "120分", "custom" to "自定义",
        )

        internal fun durationChoice(minutes: Int, editing: Boolean): String =
            if (!editing && durationOptions.any { it.first == minutes.toString() }) minutes.toString() else "custom"

        fun rankRewardsParams() = JSONObject().put("event", "rank_rewards").put("mode", "claim").put("rounds", 0)
    }

    // Tab 1 refs
    private lateinit var tasksPane: LinearLayout
    private var picker: VehiclePriorityPickerDialog? = null
    private var pickerRequest = 0
    private var taskListContainer: LinearLayout? = null
    private var taskListScroll: ScrollView? = null
    private var reorderableTaskList: ReorderableTaskList? = null
    private var passControls: LinearLayout? = null
    private var maintenanceBar: LinearLayout? = null
    private var scheduleChip: TextView? = null
    private var guardBar: LinearLayout? = null
    private var taskDetailContainer: LinearLayout? = null
    private var lastDetailId: String? = null
    private val expandedDetails = mutableMapOf<String, Boolean>()
    private var editingRounds = false
    private var editingMinutes = false
    private var selectedSummary: TextView? = null

    // Tab 2 refs
    private var statsBodyContainer: LinearLayout? = null

    // Tab 3 refs
    private var logFilterHolder: LinearLayout? = null
    private var logBodyView: TextView? = null
    private var logCountView: TextView? = null
    private var healthView: TextView? = null

    // Tab 4 helper
    private val toolsHelper by lazy {
        OverlayToolsHelper(context, rawContext, config, prefs, actions) {
            expandedDetails.clear()
            editingRounds = false
            editingMinutes = false
            refreshTasksUi()
            refreshSettingsUi()
            actions.onAlphaChanged(config.panelAlpha)
            actions.onConfigMutated()
        }
    }

    // Tab 5 refs
    private var tvProjStatus: TextView? = null
    private var tvShizukuStatus: TextView? = null
    private var shizukuRow: View? = null
    private var inputSelector: InputModeSelector? = null
    private var tvA11yStatus: TextView? = null
    private var tvBatteryLive: TextView? = null
    private var themeSegmentHolder: LinearLayout? = null
    private var conflictSegmentHolder: LinearLayout? = null
    private var settingsScrollInner: LinearLayout? = null

    // =========================================================================
    // Tab 1: TASKS (Ordered queue + per-task parameter card)
    // =========================================================================
    fun buildTasksTab(isLandscape: Boolean): LinearLayout {
        val split = LinearLayout(context).apply {
            orientation = if (isLandscape) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.MATCH_PARENT,
            )
        }

        val listWeight = if (context.resources.configuration.fontScale > 1.15f) 0.50f else 0.44f
        val leftCol = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = if (isLandscape) {
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, listWeight)
            } else {
                LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 0.46f)
            }
        }

        // Let large text scroll with the list instead of squeezing its viewport to zero.
        val content = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        // Preset bar
        val presetBar = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 0, 0, OverlayTheme.dp(context, 6f))
        }
        presetBar.addView(
            makePresetChip("一键日常") {
                config.applyPreset("daily")
                ensureValidSelectedTask()
                refreshTasksUi()
                actions.onConfigMutated()
            },
        )
        presetBar.addView(
            makePresetChip("日常+多人刷分") {
                config.applyPreset("daily_multiplayer")
                ensureValidSelectedTask()
                refreshTasksUi()
                actions.onConfigMutated()
            },
            OverlayWidgets.hMargin(context, startDp = 5f),
        )
        presetBar.addView(
            makePresetChip("清空", muted = true) {
                config.applyPreset("clear")
                refreshTasksUi()
                actions.onConfigMutated()
            },
            OverlayWidgets.hMargin(context, startDp = 5f),
        )
        val schedule = com.ma9.host.service.ScheduledWindowScheduler(rawContext)
        presetBar.addView(makePresetChip("定时启动 · 关") {
            val whenSet = schedule.scheduledAt
            fun configure() {
                rawContext.sendBroadcast(Intent(rawContext, com.ma9.host.service.ScheduledWindowAlarmReceiver::class.java)
                    .setAction(com.ma9.host.service.ScheduledWindowAlarmReceiver.CONFIGURE))
            }
            if (whenSet == 0L) configure() else {
                val time = java.text.SimpleDateFormat("MM-dd HH:mm", java.util.Locale.CHINA).format(java.util.Date(whenSet))
                val dialog = android.app.AlertDialog.Builder(context).setTitle("下次定时 · $time")
                    .setMessage("取消后将同时停止后续重复提醒。")
                    .setNegativeButton("保留", null).setPositiveButton("取消定时") { _, _ ->
                        if (schedule.scheduledAt == whenSet) configure()
                    }.create()
                dialog.window?.setType(android.view.WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
                runCatching { dialog.show() }
            }
        }.also { scheduleChip = it }, OverlayWidgets.hMargin(context, startDp = 5f))
        val slots = LinearLayout(context)
        fun renderSlots() {
            slots.removeAllViews()
            for (slot in 1..4) {
                val preset = config.namedPreset(slot)
                fun save() {
                    val name = android.widget.EditText(context).apply {
                        hint = "如平日收菜、周末冲分"
                        setSingleLine()
                        setText(preset?.name)
                        filters = arrayOf(android.text.InputFilter.LengthFilter(16))
                    }
                    val dialog = android.app.AlertDialog.Builder(context)
                        .setTitle("保存当前勾选与排序 · 槽位 $slot")
                        .setView(name).setNegativeButton("取消", null)
                        .setPositiveButton(if (preset == null) "保存" else "覆盖") { _, _ ->
                            if (name.text.isNotBlank()) {
                                config.savePreset(slot, name.text.toString())
                                renderSlots()
                            }
                        }.create()
                    dialog.window?.setType(android.view.WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
                    dialog.show()
                }
                slots.addView(makePresetChip(preset?.name ?: "＋预设 $slot") {
                    if (preset == null) save() else {
                        config.applyNamedPreset(slot)
                        ensureValidSelectedTask()
                        refreshTasksUi()
                        actions.onConfigMutated()
                    }
                }.apply { setOnLongClickListener { save(); true } }, OverlayWidgets.hMargin(context, startDp = 5f))
            }
        }
        renderSlots()
        presetBar.addView(slots)
        presetBar.addView(OverlayWidgets.makeNote(context, "  长按槽位覆盖"))
        content.addView(android.widget.HorizontalScrollView(context).apply { addView(presetBar) })

        val listScroll = ScrollView(context).apply {
            layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
            isVerticalScrollBarEnabled = true
            clipToPadding = false
            setPadding(0, 0, 0, OverlayTheme.dp(context, 16f))
        }
        val listHost = LinearLayout(context).apply {
            clipChildren = false
            clipToPadding = false
            orientation = LinearLayout.VERTICAL
            setPadding(0, 0, OverlayTheme.dp(context, 4f), OverlayTheme.dp(context, 4f))
        }
        maintenanceBar = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }.also { leftCol.addView(it) }
        passControls = LinearLayout(context).also { content.addView(it) }
        content.addView(listHost)
        val scheduling = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            visibility = View.GONE
            addView(OverlayWidgets.makeFieldLabel(context, "单任务轮转时间片"))
            val choices = LinearLayout(context)
            fun renderSlices() {
                choices.removeAllViews()
                choices.addView(OverlayWidgets.makeSegmentedControl(context, listOf(
                    "0" to "不限(默认)", "40" to "40分", "60" to "60分", "90" to "90分",
                ), config.taskSliceMinutes.toString()) {
                    config.taskSliceMinutes = it.toInt()
                    renderSlices()
                    actions.onConfigMutated()
                })
            }
            renderSlices()
            addView(choices)
            addView(OverlayWidgets.makeSwitchRow(context, "💰 等油空窗期自动刷战利品金币",
                subtitle = "0票多车刷金币 · 主任务回油自动切回", checked = config.idleLootCreditSinkEnabled) {
                config.idleLootCreditSinkEnabled = it
                actions.onConfigMutated()
            })
        }
        val toggle = LinearLayout(context)
        fun renderToggle() {
            val open = scheduling.visibility == View.VISIBLE
            toggle.removeAllViews()
            toggle.addView(OverlayWidgets.makeButton(context, if (open) "高级设置 ▴" else "高级设置 ▾",
                OverlayTheme.BTN_SECONDARY, OverlayTheme.BTN_SECONDARY_PRESSED, OverlayTheme.ACCENT_SKY) {
                scheduling.visibility = if (open) View.GONE else View.VISIBLE
                renderToggle()
            })
        }
        renderToggle()
        content.addView(toggle)
        content.addView(scheduling)
        listScroll.addView(content)
        leftCol.addView(listScroll)
        guardBar = leftCol.inlineRow()
        taskListScroll = listScroll
        taskListContainer = listHost
        reorderableTaskList = ReorderableTaskList(
            context = context,
            rawContext = rawContext,
            config = config,
            stats = stats,
            actions = actions,
            parentScroll = listScroll,
            onSelectionOrListChanged = { refreshTasksUi() },
            carLabel = ::carLabel,
            openCars = ::openCars,
            onSummaryViewBound = { taskId, view ->
                if (taskId == config.selectedTaskId) selectedSummary = view
            },
        )

        // Right parameter drawer card
        val detailScroll = ScrollView(context).apply {
            clipToPadding = false
            layoutParams = if (isLandscape) {
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 1f - listWeight).apply {
                    marginStart = OverlayTheme.dp(context, 8f)
                }
            } else {
                LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 0.54f).apply {
                    topMargin = OverlayTheme.dp(context, 8f)
                }
            }
            background = OverlayTheme.roundedBg(
                context,
                OverlayTheme.BG_CARD,
                11f,
                OverlayTheme.BORDER_SUBTLE,
                1f,
            )
            setPadding(
                OverlayTheme.dp(context, 11f),
                OverlayTheme.dp(context, 10f),
                OverlayTheme.dp(context, 11f),
                OverlayTheme.dp(context, 16f),
            )
        }
        val detailHost = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
        }
        detailScroll.addView(detailHost)
        taskDetailContainer = detailHost

        split.addView(leftCol)
        split.addView(detailScroll)
        tasksPane = LinearLayout(context).apply { addView(split) }
        return tasksPane
    }

    private var priorityCache: Pair<String, CarPriorityOverrides>? = null

    private fun carLabel(taskId: String): String? {
        val id = OverlayConfigStore.storageId(taskId)
        val mode = TaskCarChip.mode(id, config.card(id)?.category) ?: return null
        val json = config.carPriorityOverridesJson
        val data = priorityCache?.takeIf { it.first == json }?.second ?:
            CarPriorityOverrides.decode(JSONObject(json)).also { priorityCache = json to it }
        val custom = mode == "mp1" && (MpCarListStore(rawContext).hasOverrides() ||
            MpLeagueSlotStore(rawContext).hasOverrides())
        val slots = if (id in setOf("daily_credits", "mp_classic", "mp_trial")) "" else config.carSlotSpecFor(id)
        return TaskCarChip.label(mode, data, slots, custom, config.runtimeId(id) == "season_events")
    }

    private fun openCars(taskId: String) {
        val id = OverlayConfigStore.storageId(taskId)
        val mode = TaskCarChip.mode(id, config.card(id)?.category) ?: return
        actions.onSetImeFocusable(false)
        config.selectedTaskId = taskId
        refreshTasksUi()
        // Trial uses its own priority/blacklist, never the classic league file.
        if (mode != "mp1" && mode != "slots") return openPicker(mode)
        val host = taskDetailContainer ?: return
        host.safeRemoveAllViews()
        (host.parent as? ScrollView)?.scrollTo(0, 0)
        host.addView(makePresetChip("‹ 返回 · " + config.displayTitleFor(taskId)) {
            actions.onSetImeFocusable(false)
            refreshTasksUi()
        })
        if (mode == "mp1") {
            host.addView(makePresetChip("按段位设置优先车辆") { openPicker(mode) })
            host.addView(MpCarListPanel(context, rawContext, actions, ::carsChanged).build(expanded = true))
        } else if (id == "mp_weekend") {
            MpCarListPanel.weekend(host, config, actions, ::carsChanged)
        } else {
            addCarSlotSpecInput(host, "选车顺位（留空自动）", config.carSlotSpecFor(id),
                actions::onSetImeFocusable, {
                    config.setCarSlotSpecFor(id, it)
                    carsChanged()
                }, maxSlot = if (id == "season_rampage") 200 else 500)
        }
    }

    private fun carsChanged() {
        reorderableTaskList?.refreshCars()
        actions.onConfigMutated()
    }

    fun closePicker() {
        pickerRequest++
        val active = picker ?: return
        active.releaseInput()
        picker = null
        tasksPane.removeViewAt(1)
        tasksPane.getChildAt(0).visibility = View.VISIBLE
        refreshTasksUi()
    }

    private fun openPicker(mode: String) {
        if (picker != null) return
        actions.onSetImeFocusable(false)
        val request = ++pickerRequest
        val task = config.selectedTaskId
        Thread {
            val catalog = runCatching { VehicleCatalogRepository.load(rawContext) }
            tasksPane.post {
                if (request != pickerRequest) return@post
                if (!tasksPane.isShown || task != config.selectedTaskId) return@post
                val cars = catalog.getOrNull()
                if (cars == null) {
                    Toast.makeText(context, "无法读取内置车表，请检查资源包", Toast.LENGTH_SHORT).show()
                    return@post
                }
                val panel = VehiclePriorityPickerDialog(context, config, actions, mode, cars, ::closePicker,
                    onSaved = ::carsChanged)
                val content = if (mode == "mp1" || mode == "mp2_trial")
                    MpCarListPanel.priorityPanel(context, mode, panel) else panel.build()
                tasksPane.addView(content, LinearLayout.LayoutParams(-1, -1))
                tasksPane.getChildAt(0).visibility = View.GONE
                picker = panel
            }
        }.start()
    }

    private fun tapeControls(host: LinearLayout, id: String) {
        val tapes = CustomEventTapeManager(rawContext.filesDir)
        val saved = tapes.summary(id)
        val enabled = saved != null && config.customTapeEnabledMap[id] == true
        fun record() {
            actions.onSetImeFocusable(false)
            actions.onRunSingleTask("human_record", JSONObject().put("record_event", id))
        }
        val row = LinearLayout(context).apply {
            gravity = Gravity.CENTER_VERTICAL
            addView(OverlayWidgets.makeNote(context, "🎬 跑法  "))
            addView(OverlayWidgets.makeSegmentedControl(context,
                listOf("auto" to "通用策略(默认)", "local" to "本地录制循环"), if (enabled) "local" else "auto") {
                if (it == "local" && saved == null) {
                    Toast.makeText(context, "请先录制一局并完成保存", Toast.LENGTH_SHORT).show()
                } else config.enableTape(id, it == "local")
                renderSelectedTaskDetail()
            })
            if (saved != null) {
                addView(OverlayWidgets.makeNote(context, "  已存录制(${saved.count}步/${saved.seconds}s)  "))
                addView(makePresetChip("清除") {
                    val dialog = android.app.AlertDialog.Builder(context).setTitle("清除此赛事的本地录制？")
                        .setNegativeButton("取消", null).setPositiveButton("清除") { _, _ ->
                            runCatching { tapes.clear(id, config) }.onFailure {
                                Toast.makeText(context, "清除失败", Toast.LENGTH_SHORT).show()
                            }
                            renderSelectedTaskDetail()
                        }.create()
                    dialog.window?.setType(android.view.WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
                    runCatching { dialog.show() }
                })
            }
        }
        host.addView(OverlayWidgets.makeButton(context, if (saved == null) "● 开启录制" else "● 重新录制",
            OverlayTheme.ACCENT_SKY_SOFT, OverlayTheme.BTN_SECONDARY_PRESSED, OverlayTheme.ACCENT_SKY) { record() })
        host.addView(OverlayWidgets.makeNote(context, "发车前开启 → 手动进局开跑 → 冲线或点悬浮球旁的状态条，确认保存"))
        host.addView(android.widget.HorizontalScrollView(context).apply { addView(row) })
    }

    private fun makePresetChip(label: String, muted: Boolean = false, onClick: () -> Unit): TextView =
        TextView(context).apply {
            text = label
            textSize = 10.5f
            setTypeface(null, Typeface.BOLD)
            setTextColor(OverlayTheme.color(if (muted) OverlayTheme.TEXT_MUTED else OverlayTheme.TEXT_SECONDARY))
            gravity = Gravity.CENTER
            minHeight = OverlayTheme.dp(context, 26f)
            background = OverlayTheme.pressableBg(
                context,
                if (muted) OverlayTheme.BG_WELL else OverlayTheme.BG_CARD_ELEVATED,
                OverlayTheme.BTN_SECONDARY_PRESSED,
                8f,
                OverlayTheme.BORDER_SUBTLE,
                1f,
            )
            setPadding(
                OverlayTheme.dp(context, 9f),
                OverlayTheme.dp(context, 3f),
                OverlayTheme.dp(context, 9f),
                OverlayTheme.dp(context, 3f),
            )
            setOnClickListener { onClick() }
        }

    fun ensureValidSelectedTask() {
        val visibleIds = config.visibleOrderedBusinessTaskIds()
        if (config.selectedTaskId !in visibleIds) {
            config.selectedTaskId = visibleIds.firstOrNull() ?: "free_rewards"
        }
    }

    fun refreshSeasonCards() {
        if (reorderableTaskList?.dragActive == true) {
            taskListContainer?.postDelayed({ refreshSeasonCards() }, 150L)
        } else refreshTasksUi()
    }

    private fun refreshGuardBar() {
        val row = guardBar ?: return
        row.removeAllViews()
        fun commit() {
            refreshGuardBar()
            refreshSettingsUi()
            actions.onConfigMutated()
        }
        OverlayWidgets.addChoiceChip(row, "🌙 挂机暗屏护屏", prefs.dimScreenOnRun) {
            prefs.dimScreenOnRun = !prefs.dimScreenOnRun
            commit()
        }
        val pct = prefs.lowBatteryStopPct
        val label = if (pct > 0) "🔋 低电自动停机 $pct%" else "🔋 低电自动停机"
        OverlayWidgets.addChoiceChip(row, label, pct > 0) {
            prefs.lowBatteryStopPct = if (prefs.lowBatteryStopPct > 0) 0 else prefs.preferredBatteryThreshold
            commit()
        }
    }

    fun refreshTasksUi() {
        if (picker != null || reorderableTaskList?.dragActive == true) return
        val listHost = taskListContainer ?: return
        refreshGuardBar()
        scheduleChip?.text = if (config.scheduledStartEnabled) "定时启动 · ${config.scheduledStartTime}" else "定时启动 · 关"
        maintenanceBar?.apply {
            removeAllViews()
            val status = com.ma9.host.service.ScheduledWindowAlarmReceiver.host?.maintenanceStatus.orEmpty()
            if (status.isNotBlank()) {
                addView(OverlayWidgets.makeNote(context, status, OverlayTheme.STATE_PAUSED_TEXT))
                if (!config.maintenanceReconnectConfirmed) addView(makePresetChip(
                    "点击确认开服后尝试进服") { confirmMaintenance() })
            }
        }
        passControls?.apply {
            removeAllViews()
            addView(OverlayWidgets.makeSwitchRow(context, "👑 至尊通行证免广告权益",
                "仅限已开通至尊通行证：自动点击纯免费回油、纯免费补1票与赛后免广告3倍金币；严守零看广告、零花蓝币",
                config.passFreePerksEnabled) {
                config.passFreePerksEnabled = it
                if (it) runCatching { AccountMemoBridge.onPassToggleEnabled(rawContext.filesDir) }
                    .onFailure { Toast.makeText(context, "通行证记忆未能刷新，请检查记忆文件", Toast.LENGTH_LONG).show() }
                renderSelectedTaskDetail()
                actions.onConfigMutated()
            })
        }
        ensureValidSelectedTask()
        selectedSummary = null
        reorderableTaskList?.render(listHost)
        renderSelectedTaskDetail()
    }

    private fun renderSelectedTaskDetail() {
        val host = taskDetailContainer ?: return
        host.safeRemoveAllViews()

        val panel = config.taskSlots().firstOrNull { it.taskId == config.selectedTaskId }
            ?: OverlayConfigStore.ALL_TASK_SLOTS.first()
        val id = OverlayConfigStore.storageId(panel.taskId)
        val slot = panel.copy(taskId = id)
        val live = config.card(id)
        if (lastDetailId != id) {
            (host.parent as? ScrollView)?.scrollTo(0, 0)
            lastDetailId = id
            editingRounds = false
            editingMinutes = false
        }
        fun updated() {
            selectedSummary?.text = config.badgeSummaryFor(id)
            actions.onConfigMutated()
        }
        fun carFilters() {
            host.addView(OverlayWidgets.makeFieldLabel(context, "选车偏好 · 留空自动"))
            val row = host.inlineRow()
            row.field("优先车名关键词", config.option(id, "car_keyword"), actions, null) {
                config.option(id, "car_keyword", it)
                updated()
            }
            row.field("最低性能分", config.option(id, "min_rank"), actions) {
                config.option(id, "min_rank", it)
                updated()
            }
        }
        val priorityMode = TaskCarChip.mode(id, live?.category)?.takeUnless { it == "slots" }
        fun advanced(
            custom: Boolean, initiallyOpen: Boolean = false, title: String = "高级设置", body: () -> Unit = {},
        ) {
            val open = expandedDetails[id] ?: initiallyOpen
            val label = title + (if (!open && custom) "（已自定义）" else "") + if (open) " ▴" else " ▾"
            host.addView(OverlayWidgets.makeButton(context, label, OverlayTheme.BTN_SECONDARY,
                OverlayTheme.BTN_SECONDARY_PRESSED, OverlayTheme.ACCENT_SKY) {
                actions.onSetImeFocusable(false)
                expandedDetails[id] = !open
                renderSelectedTaskDetail()
            }, OverlayWidgets.vMargin(context, topDp = 6f))
            if (open) {
                val runLabel = when (id) {
                    "daily_hunt" -> "仅跑" + OverlayConfigStore.DAILY_EVENTS.getValue(config.raceEvent(id))
                    "daily_credits" -> "仅跑每日金币赛"
                    "daily_loot" -> "仅跑「车辆战利品」"
                    else -> "仅跑「${config.displayTitleFor(id)}」"
                }
                if (priorityMode != null) {
                    val data = CarPriorityOverrides.decode(JSONObject(config.carPriorityOverridesJson))
                    val pickerLabel = VehiclePriorityPickerDialog.summary(priorityMode, data)
                    host.addView(OverlayWidgets.makeButton(context, pickerLabel, OverlayTheme.ACCENT_SKY_SOFT,
                        OverlayTheme.BTN_SECONDARY_PRESSED, OverlayTheme.ACCENT_SKY, radiusDp = 16f) {
                        openPicker(priorityMode)
                    }, OverlayWidgets.vMargin(context, topDp = 5f))
                    if (data.group(priorityMode).values.all { it.ordered.isEmpty() })
                        host.addView(OverlayWidgets.makeNote(context, "智能选车（推荐）"))
                }
                host.addView(makeSecondarySingleRunRow(runLabel, id))
                body()
            }
        }
        fun rounds(loot: Boolean = false) {
            val current = if (loot) config.dailyLootRounds else config.raceRounds(id)
            val fixed = if (loot) OverlayConfigStore.ROUND_OPTIONS else config.roundOptions(id)
            val allowed = fixed.size > 1
            val custom = allowed && (editingRounds || current.toString() !in fixed)
            val unit = if (id == "gauntlet") "进攻券数" else "比赛局数"
            fun save(n: Int) {
                if (loot) config.dailyLootRounds = n else config.selectRaceRounds(id, n)
            }
            host.addView(OverlayWidgets.makeFieldLabel(context, unit))
            val options = if (allowed) fixed.toList() + ("custom" to "自定义") else fixed.toList()
            host.addView(OverlayWidgets.makeSegmentedControl(context, options,
                if (custom) "custom" else current.toString()) { key ->
                actions.onSetImeFocusable(false)
                editingRounds = key == "custom"
                if (!editingRounds) save(key.toInt()) else if (current == -1) save(1)
                refreshTasksUi()
                actions.onConfigMutated()
            })
            if (custom) {
                val row = host.inlineRow()
                val max = OverlayConfigStore.MAX_CUSTOM_ROUNDS
                row.addView(OverlayWidgets.makeNote(context, "$unit（1～$max）"))
                row.field(unit, current.toString(), actions, max) {
                    save(it.toIntOrNull()?.coerceIn(1, max) ?: 1)
                    updated()
                }
            }
        }
        fun timeLimit(continuous: Boolean) {
            if (continuous) {
                host.addView(OverlayWidgets.makeNote(context, "油尽自动先跑下一任务，跑空后等回油自动折返续刷"))
            }
            val minutes = config.taskBudgetMinutes(id)
            val choice = durationChoice(minutes, editingMinutes)
            host.addView(OverlayWidgets.makeFieldLabel(context, "挂机时长"))
            host.addView(OverlayWidgets.makeSegmentedControl(context, durationOptions, choice) { key ->
                actions.onSetImeFocusable(false)
                editingMinutes = key == "custom"
                if (!editingMinutes) config.setTaskBudgetMinutes(id, key.toInt())
                refreshTasksUi()
                if (!editingMinutes) actions.onConfigMutated()
            }.apply {
                if (choice == "custom" || choice == "120") doOnNextLayout { scrollTo(getChildAt(0).width, 0) }
            })
            if (choice == "custom") {
                val row = host.inlineRow()
                row.addView(OverlayWidgets.makeNote(context, "分钟"))
                row.field("留空不限", if (minutes > 0) minutes.toString() else "", actions,
                    OverlayConfigStore.MAX_BUDGET_MINUTES) {
                    config.setTaskBudgetMinutes(id, it.toIntOrNull() ?: 0)
                    updated()
                }
            }
        }
        fun carSlots() {
            addCarSlotSpecInput(host, "选车顺位（留空自动）", config.carSlotSpecFor(id),
                actions::onSetImeFocusable, { spec ->
                    config.setCarSlotSpecFor(id, spec)
                    reorderableTaskList?.refreshCars()
                    updated()
                }, maxSlot = if (slot.runtimeTaskId == "season_events") 200 else 500)
        }
        fun filtersChanged() = config.option(id, "car_keyword") != live?.priorityCars?.firstOrNull().orEmpty() ||
            config.option(id, "min_rank").isNotBlank()
        fun recovery(task: String, params: JSONObject) {
            host.addView(OverlayWidgets.makeButton(context, "仅续上局结算（不发车）",
                OverlayTheme.BTN_SECONDARY, OverlayTheme.BTN_SECONDARY_PRESSED, OverlayTheme.ACCENT_SKY) {
                actions.onRunSingleTask(task, params)
            })
        }
        val subtitle = slot.subtitle.takeIf { it.isNotBlank() } ?: when (slot.taskId) {
            "free_rewards" -> "只领免费项，0蓝币"
            "gauntlet" -> "使用现有挑战券"
            "daily_credits" -> "每日 1 次自动选最高分有油车刷金币争夺战"
            "season_events", in OverlayConfigStore.DAILY_TASK_IDS -> when (config.raceEvent(slot.taskId)) {
                "cups_all" -> "按 D 到 S 的顺序轮流刷所选杯赛，目标已满、油尽或未开放时切换下一杯。"
                "hunt" -> "建议从目标赛事详情页或奖励页启动。优先拿图纸，再刷无限包。需通行证时跳过。"
                "hunt_rank" -> "建议从目标赛事详情页或奖励页启动。已有成绩或需通行证时跳过，否则只跑 1 局保底。"
                else -> "只用现有燃油，各赛事单独设置补票"
            }
            else -> null
        }
        host.addView(OverlayWidgets.makeSectionHeader(context, config.displayTitleFor(id),
            subtitle.takeUnless { id == "daily_hunt" || id == "daily_cups" }))
        host.addView(OverlayWidgets.makeDivider(context, horizontal = true))

        if (!slot.unlocked) {
            host.addView(
                OverlayWidgets.makeBanner(
                    context,
                    OverlayIcon.LOCK,
                    slot.lockedHint.ifEmpty { "该模式将于二期竞速闭环验收通过后逐步解锁。" },
                    OverlayTheme.BG_WELL,
                    OverlayTheme.TEXT_SECONDARY,
                    OverlayTheme.BORDER_SUBTLE,
                ),
                OverlayWidgets.vMargin(context, topDp = 10f),
            )
            host.addView(
                OverlayWidgets.makeNote(
                    context,
                    "安全策略：二期局内模式将在「车辆战利品（0 票试点）」端侧真机多指实车验收稳定后分批开放，确保零失控、零误消费。",
                ),
                OverlayWidgets.vMargin(context, topDp = 8f),
            )
            return
        }

        if (id == "daily_loot" || id in OverlayConfigStore.DAILY_TASK_IDS ||
            id in setOf("season_events", "season_rampage") || live?.category in setOf("hunt", "hunt_rank", "condition", "special")) {
            // Recording is manual, even when the automation card is still in inspection mode.
            val keyParams = config.buildParamsFor(id).put("mode", "race")
            CustomEventTapeManager.taskKey(config.runtimeId(id), keyParams)?.let { tapeControls(host, it) }
        }
        when (slot.taskId) {
            "free_rewards" -> {
                host.addView(OverlayWidgets.makeFieldLabel(context, "领取范围（默认仅领商店免费包，其余可按需开启）"))
                host.addView(
                    OverlayWidgets.makeSwitchRow(
                        context,
                        title = "商店免费包",
                        subtitle = "4 类安全白名单，绝不触碰车联与付费包",
                        checked = config.freeIncludeShop,
                    ) {
                        config.freeIncludeShop = it
                        refreshTasksUi()
                        actions.onConfigMutated()
                    },
                    OverlayWidgets.vMargin(context, bottomDp = 6f),
                )
                host.addView(
                    OverlayWidgets.makeSwitchRow(
                        context,
                        title = "每日目标",
                        subtitle = "默认关闭，需要时可手动开启（2 帧稳定态确认防误点）",
                        checked = config.freeIncludeDaily,
                    ) {
                        config.freeIncludeDaily = it
                        refreshTasksUi()
                        actions.onConfigMutated()
                    },
                    OverlayWidgets.vMargin(context, bottomDp = 6f),
                )
                host.addView(
                    OverlayWidgets.makeSwitchRow(
                        context,
                        title = "顺带领俱乐部里程碑",
                        subtitle = "默认关闭，避免卡奖励溢出",
                        checked = config.freeIncludeClub,
                    ) {
                        config.freeIncludeClub = it
                        refreshTasksUi()
                        actions.onConfigMutated()
                    },
                    OverlayWidgets.vMargin(context, bottomDp = 6f),
                )
                host.addView(
                    OverlayWidgets.makeSwitchRow(
                        context,
                        title = "顺带领传奇通行证",
                        subtitle = "默认关闭，仅领取免费档位",
                        checked = config.freeIncludePass,
                    ) {
                        config.freeIncludePass = it
                        refreshTasksUi()
                        actions.onConfigMutated()
                    },
                )
                val inspect = config.freeRewardsMode == "inspect"
                advanced(inspect, inspect, if (inspect) "高级设置 · 仅只读巡检" else "高级设置") {
                    host.addView(OverlayWidgets.makeSegmentedControl(context,
                        listOf("claim" to "一键领取", "inspect" to "仅只读巡检"), config.freeRewardsMode) {
                        config.freeRewardsMode = it
                        expandedDetails[id] = it == "inspect"
                        refreshTasksUi()
                        actions.onConfigMutated()
                    })
                }
            }

            in OverlayConfigStore.MP_TASK_TO_EVENT -> {
                MpSeriesDetailControls.append(host, config, id, actions, ::refreshTasksUi) {
                    selectedSummary?.text = config.badgeSummaryFor(id)
                }
                timeLimit(config.mpRoundsMode(id) == "-1")
                if (id == "mp_trial") {
                    host.addView(OverlayCycleHelper.buildQuickContinuousBar(context, config) {
                        actions.onSetImeFocusable(false)
                        actions.onRunSingleTask("basic_cycle", it)
                    }, OverlayWidgets.vMargin(context, topDp = 6f))
                }
                val custom = filtersChanged() || MpSeriesDetailControls.hasAdvancedCarOptions(config, id) || when (id) {
                    "mp_weekend" -> config.mpWeekendCarSlotSpec.isNotBlank()
                    "mp_trial" -> cycleScope != OverlayCycleHelper.SCOPE_ALL
                    else -> config.mpClassicRankFallbackPolicy != OverlayConfigStore.DEFAULT_MP_CLASSIC_RANK_FALLBACK ||
                        config.rewardChoices().length() > 0 || MpCarListStore(rawContext).hasOverrides() ||
                        MpLeagueSlotStore(rawContext).hasOverrides()
                }
                advanced(custom) {
                    MpSeriesDetailControls.appendAdvancedCarOptions(host, config, id) {
                        actions.onSetImeFocusable(false)
                        refreshTasksUi()
                        actions.onConfigMutated()
                    }
                    carFilters()
                    when (id) {
                        "mp_weekend" -> carSlots()
                        "mp_classic" -> {
                            recovery("multiplayer", JSONObject().put("event", "classic").put("mode", "settle").put("rounds", 0))
                            host.addView(MpCarListPanel(context, rawContext, actions, ::carsChanged).build())
                            host.addView(rewardSelector.create(), OverlayWidgets.vMargin(context, topDp = 8f))
                        }
                        "mp_trial" -> OverlayCycleHelper.appendMultiplayerCycleSection(context, host, config,
                            cycleScope, { cycleScope = it; refreshTasksUi() }, actions) {
                            actions.onRunSingleTask("basic_cycle", it)
                        }
                    }
                }
            }

            "gauntlet" -> {
                rounds()
                addSandbagControl(host, config, ::updated)
                timeLimit(continuous = false)
                val sunday = java.util.Calendar.getInstance().get(java.util.Calendar.DAY_OF_WEEK) == java.util.Calendar.SUNDAY
                val custom = config.gauntletLeadSeconds != com.ma9.host.runtime.GauntletDefensePolicy.DEFAULT_LEAD
                advanced(custom, sunday, "高级设置 · 卡擂台晚进场与提前防守") {
                    addGauntletDefenseControls(host, config, actions)
                }
            }
            "daily_credits" -> advanced(custom = false)
            in OverlayConfigStore.RACE_OPTIONS, live?.slotId -> {
                val selected = config.raceEvent(slot.taskId)
                val events = requireNotNull(config.raceOptions(id)).events.filterKeys {
                    id != "season_events" || it == "special" || it == selected
                }
                val eventRows = if (id != "daily_cups" && events.size > 1) {
                    host.addView(OverlayWidgets.makeFieldLabel(context, "选择赛事"))
                    events.toList().chunked(5)
                } else emptyList()
                for (row in eventRows) {
                    host.addView(OverlayWidgets.makeSegmentedControl(context, row, selected) { key ->
                        editingRounds = false
                        editingMinutes = false
                        config.selectRaceEvent(slot.taskId, key)
                        refreshTasksUi()
                        actions.onConfigMutated()
                    })
                }
                addRaceTargetControls(host, config, id, selected) {
                    refreshTasksUi()
                    actions.onConfigMutated()
                }
                if (selected == "hunt") {
                    host.inlineRow().field("指定寻车目标车名（留空自动）", config.option(id, "hunt_target"), actions, null) {
                        config.option(id, "hunt_target", it)
                        updated()
                    }
                    host.addView(OverlayWidgets.makeSwitchRow(context, "🔄 自动连刷全部开放寻车（①/②号双寻车轮转）",
                        subtitle = "填写目标车名时只刷指定车辆", checked = config.huntAllOpen) {
                        config.huntAllOpen = it
                        updated()
                    })
                    host.addView(OverlayWidgets.makeSegmentedControl(context, listOf(
                        "" to "自动", "finite" to "图纸满即停", "repeat" to "继续刷重复包",
                    ), config.option(id, "hunt_strategy")) {
                        config.option(id, "hunt_strategy", it)
                        refreshTasksUi()
                        updated()
                    })
                }
                addTicketRefillControls(host, config, id, selected, actions) { redraw ->
                    if (redraw) refreshTasksUi() else selectedSummary?.text = config.badgeSummaryFor(id)
                }
                rounds()
                if (selected != "hunt_rank") timeLimit(config.raceRounds(id) == -1)
                if (id == "daily_hunt") {
                    host.addView(OverlayWidgets.makeButton(
                        context = context, label = "仅领取已结束的排名奖励（不发车）",
                        bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                        fgHex = OverlayTheme.ACCENT_SKY, heightDp = 34f, hPadDp = 8f, textSizeSp = 11.5f,
                        onClick = { actions.onRunSingleTask("daily_events", rankRewardsParams()) },
                    ).apply { filterTouchesWhenObscured = true }, OverlayWidgets.vMargin(context, topDp = 4f))
                }
                val filters = id != "daily_cups"
                val targetChanged = when (selected) {
                    "condition" -> if (live == null) config.conditionTarget.isNotBlank()
                        else config.option(id, "condition_keyword") != live.keyword
                    "special" -> config.stageFor(id) != (live?.stage ?: 0)
                    else -> false
                }
                advanced(targetChanged || config.carSlotSpecFor(id).isNotBlank() || filters && filtersChanged()) {
                    if (id == "daily_hunt" || id == "daily_cups") subtitle?.let {
                        host.addView(OverlayWidgets.makeNote(context, it))
                    }
                    addRaceTargetInputs(host, config, id, selected, actions)
                    carSlots()
                    if (filters) carFilters()
                    if (id in OverlayConfigStore.DAILY_TASK_IDS && selected in setOf("hunt", "D", "C", "B", "A", "S"))
                        recovery("daily_events", config.dailySettlementParams(selected))
                }
            }
            "daily_loot" -> {
                val inspect = config.dailyLootMode == "inspect"
                if (!inspect) {
                    rounds(loot = true)
                    timeLimit(config.dailyLootRounds == -1)
                }
                val router = Ma9Application.inputRouter
                if (!router.isReady()) {
                    host.addView(OverlayWidgets.makeBanner(context, OverlayIcon.WARNING,
                        OnboardingGuideHelper.missingInput(router.mode),
                        OverlayTheme.STATE_PAUSED_SOFT, OverlayTheme.STATE_PAUSED_TEXT,
                    ), OverlayWidgets.vMargin(context, topDp = 8f))
                }
                advanced(inspect || config.lootCarSlotSpec.isNotBlank(), inspect,
                    if (inspect) "高级设置 · 只读观察" else "高级设置") {
                    host.addView(OverlayWidgets.makeSegmentedControl(context,
                        listOf("race" to "0票实车", "inspect" to "只读观察"), config.dailyLootMode) {
                        config.dailyLootMode = it
                        expandedDetails[id] = it == "inspect"
                        refreshTasksUi()
                        actions.onConfigMutated()
                    })
                    if (!inspect) {
                        carSlots()
                        host.addView(OverlayWidgets.makeNote(context,
                            "优先满星且性能分超过上限 90% 的车，按 KTM → LEAF RC → DS → ZL1 选车。没有时，可用其他有油车辆。"))
                    }
                }
            }
        }
    }

    private val rewardSelector by lazy {
        RewardSelector(
            context = context,
            config = config,
            dataRoot = java.io.File(rawContext.filesDir, "ma9_data"),
        ) { actions.onConfigMutated() }
    }

    // Direct worker cycle scope state (UI rendering delegated to OverlayCycleHelper).
    private var cycleScope = OverlayCycleHelper.SCOPE_ALL

    private fun makeSecondarySingleRunRow(label: String, taskId: String) = LinearLayout(context).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.END
        setPadding(0, OverlayTheme.dp(context, 12f), 0, 0)
        addView(OverlayWidgets.makeButton(
            context = context, label = label,
            bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
            fgHex = OverlayTheme.ACCENT_SKY, icon = OverlayIcon.PLAY, heightDp = 32f, hPadDp = 12f,
            strokeHex = OverlayTheme.BORDER_PILL, strokeDp = 1f, textSizeSp = 11.5f,
            onClick = { actions.onRunSingleTask(config.runtimeId(taskId), config.buildParamsFor(taskId)) },
        ))
    }

    // =========================================================================
    // Tab 2: STATS (Today's counters + live navigation & hardware overview)
    // =========================================================================
    fun buildStatsTab(): LinearLayout {
        val scroll = ScrollView(context).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.MATCH_PARENT,
            )
        }
        val body = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(
                OverlayTheme.dp(context, 2f),
                OverlayTheme.dp(context, 2f),
                OverlayTheme.dp(context, 2f),
                OverlayTheme.dp(context, 8f),
            )
        }
        scroll.addView(body)
        statsBodyContainer = body

        val wrap = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        wrap.addView(scroll)
        return wrap
    }

    private var historyCard: LinearLayout? = null
    private var historyPending = false
    private var lastHistory = 0L

    private fun history(snap: OverlayStatsTracker.DailyStatsSnapshot): LinearLayout {
        val card = historyCard ?: makeCardContainer().also { historyCard = it }
        (card.parent as? android.view.ViewGroup)?.removeView(card)
        val now = android.os.SystemClock.elapsedRealtime()
        if (historyPending || lastHistory > 0 && now - lastHistory < 3000) return card
        historyPending = true
        lastHistory = now
        com.ma9.host.runtime.PythonBridge.statsHistory(java.io.File(context.filesDir, "ma9_data").absolutePath) { data ->
            historyPending = false
            card.removeAllViews()
            card.addView(OverlayWidgets.makeSectionHeader(context, "跨天战绩 · 北京时间"))
            val rows = runCatching {
                listOf("today", "week", "total").map { RaceTotals.read(requireNotNull(data).getJSONObject(it)) }
            }.getOrNull()
            if (rows == null) {
                val races = snap.mpRaces + snap.dailyRaces + snap.seasonRaces + snap.lootRaces + snap.duelRaces
                val coins = snap.mpCoins + snap.dailyCoins + snap.seasonCoins + snap.lootCoins
                card.addView(OverlayWidgets.makeNote(context, "本机今日 $races 局 · $coins 金币，跨天账本暂不可用"))
            } else {
                listOf("今日", "本周", "累计").zip(rows).forEach { (label, totals) ->
                    card.addView(OverlayWidgets.makeNote(context, "$label    ${totals.line}", OverlayTheme.TEXT_PRIMARY))
                }
                card.addView(OverlayWidgets.makeNote(context, "≈ 含固定奖励估算，仅用于展示。缺失收益不计入金币。"))
                card.addView(OverlayWidgets.makeButton(context, "生成脱敏战绩分享卡",
                    OverlayTheme.ACCENT_PRIMARY, OverlayTheme.ACCENT_PRIMARY_PRESSED, "#FFFFFFFF") {
                    StatsShareCard.preview(context, rows.last())
                })
            }
        }
        return card
    }

    fun refreshStatsUi() {
        val body = statsBodyContainer ?: return
        body.safeRemoveAllViews()

        val snap = stats.snapshot()
        body.addView(history(snap), OverlayWidgets.vMargin(context, bottomDp = 10f))
        val bat = hangupGuard.readBatteryStatus()
        val batText = if (bat.levelPct >= 0) {
            "${bat.levelPct}%${if (bat.isCharging) " · 充电中" else " · 放电"}"
        } else {
            "未知"
        }

        // Top live environment & nav card
        body.addView(
            OverlayWidgets.makeSectionHeader(
                context,
                "实时导航与设备状态",
                "统计日期：${snap.dateKey}（由 MA9 本地日志与会话快照实时同步）",
            ),
        )

        val liveCard = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            background = OverlayTheme.roundedBg(context, OverlayTheme.BG_CARD, 10f, OverlayTheme.BORDER_SUBTLE, 1f)
            setPadding(
                OverlayTheme.dp(context, 10f),
                OverlayTheme.dp(context, 8f),
                OverlayTheme.dp(context, 10f),
                OverlayTheme.dp(context, 8f),
            )
        }
        liveCard.addView(makeKeyValueLine("最近识别页面", snap.lastNodeLabel, OverlayTheme.ACCENT_SKY))
        liveCard.addView(makeKeyValueLine("等比画布 / 录屏", "${snap.lastViewportLabel} · ${actions.getCaptureSummary()}", OverlayTheme.TEXT_PRIMARY))
        liveCard.addView(makeKeyValueLine("延迟校准参考", snap.lastLatencySummary, OverlayTheme.TEXT_SECONDARY))
        liveCard.addView(makeKeyValueLine("电池与低电保护", "$batText（阈值：${if (prefs.lowBatteryStopPct > 0) "${prefs.lowBatteryStopPct}%" else "未开启"}）", OverlayTheme.TEXT_SECONDARY))
        val conflictDesc = when (prefs.accountConflictPolicy) {
            OverlayPrefs.CONFLICT_IMMEDIATE -> "立刻重连续跑"
            OverlayPrefs.CONFLICT_STOP -> "不顶（保留现场安全停机）"
            else -> "等待 ${prefs.accountConflictPolicy.dropLast(1)} 分钟后重连"
        }
        liveCard.addView(makeKeyValueLine("异地顶号处理", conflictDesc, OverlayTheme.TEXT_SECONDARY))
        body.addView(liveCard, OverlayWidgets.vMargin(context, bottomDp = 10f))

        // Today metric grid (2 rows x 3 cards)
        body.addView(OverlayWidgets.makeSectionHeader(context, "今日战绩统计"))

        val row1 = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
        row1.addView(
            OverlayWidgets.makeMetricCard(
                context,
                label = "免费福利领取",
                value = "${snap.shopPacks + snap.dailyGoals}",
                subLabel = "商店 ${snap.shopPacks} · 目标 ${snap.dailyGoals}",
                accentHex = OverlayTheme.STATE_RUNNING_TEXT,
            ),
            metricLp(startDp = 0f),
        )
        row1.addView(
            OverlayWidgets.makeMetricCard(
                context,
                label = "战利品完赛",
                value = "${snap.lootRaces} 局",
                subLabel = if (snap.lootCoinsPerHour > 0) RunInfo.formatHourly(snap.lootCoinsPerHour.toDouble()) else "测算中",
                accentHex = OverlayTheme.STATE_PAUSED_TEXT,
            ),
            metricLp(startDp = 6f),
        )
        body.addView(row1, OverlayWidgets.vMargin(context, bottomDp = 6f))

        val row2 = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
        row2.addView(
            OverlayWidgets.makeMetricCard(
                context,
                label = "战利品金币",
                value = if (snap.lootCoins > 0) "${snap.lootCoins}" else "0",
                subLabel = "今日累计结算",
                accentHex = OverlayTheme.TEXT_PRIMARY,
            ),
            metricLp(startDp = 0f),
        )
        row2.addView(
            OverlayWidgets.makeMetricCard(
                context,
                label = "任务完成次数",
                value = "${snap.runsCompleted}",
                subLabel = "成功收尾统计",
                accentHex = OverlayTheme.STATE_RUNNING_TEXT,
            ),
            metricLp(startDp = 6f),
        )
        row2.addView(
            OverlayWidgets.makeMetricCard(
                context,
                label = "安全停机拦截",
                value = "${snap.safetyStops}",
                subLabel = "零误消费保护触发",
                accentHex = if (snap.safetyStops > 0) OverlayTheme.STATE_STOPPED_TEXT else OverlayTheme.TEXT_MUTED,
            ),
            metricLp(startDp = 6f),
        )
        fun raceTotals(rounds: Int, coins: Long, used: Int): String =
            if (rounds == 0) "已结算 0 局" else "${rounds} 局 · 金币 +${coins} · 用 ${used} 票"
        body.addView(makeKeyValueLine("每日赛事", raceTotals(snap.dailyRaces, snap.dailyCoins, snap.dailyTickets), OverlayTheme.TEXT_PRIMARY))
        body.addView(makeKeyValueLine("擂台日常", "已核验 ${snap.duelRaces} 场", OverlayTheme.TEXT_PRIMARY))
        val lastScore = snap.mpLastRatingDelta?.let { " · 上局评级 " + (if (it > 0) "+" else "") + it }.orEmpty()
        val mpSummary = if (snap.mpRaces == 0) "已结算 0 局"
            else "${snap.mpRaces} 局 · 金币 +${snap.mpCoins}$lastScore"
        body.addView(makeKeyValueLine("多人游戏", mpSummary, OverlayTheme.TEXT_PRIMARY))
        body.addView(makeKeyValueLine("赛季特赛", raceTotals(snap.seasonRaces, snap.seasonCoins, snap.seasonTickets), OverlayTheme.TEXT_PRIMARY))
        body.addView(row2, OverlayWidgets.vMargin(context, bottomDp = 10f))

        // Daily reset controls
        body.addView(
            OverlayWidgets.makeSwitchRow(
                context,
                title = "每日零点自动清零计数",
                subtitle = "跨天后自动重置今日战绩与完成徽章，保持状态清爽",
                checked = prefs.autoResetDailyStats,
            ) {
                prefs.autoResetDailyStats = it
                actions.onConfigMutated()
            },
            OverlayWidgets.vMargin(context, bottomDp = 8f),
        )

        val btnRow = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.END
        }
        btnRow.addView(
            OverlayWidgets.makeButton(
                context,
                label = "手动重置今日计数",
                bgHex = OverlayTheme.BTN_SECONDARY,
                pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.TEXT_SECONDARY,
                icon = OverlayIcon.TRASH,
                heightDp = 32f,
                strokeHex = OverlayTheme.BORDER_SUBTLE,
                strokeDp = 1f,
                onClick = {
                    stats.resetToday()
                    refreshStatsUi()
                    refreshTasksUi()
                    Toast.makeText(rawContext, "已重置今日战绩计数", Toast.LENGTH_SHORT).show()
                },
            ),
        )
        body.addView(btnRow)
    }

    private fun metricLp(startDp: Float): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
            marginStart = OverlayTheme.dp(context, startDp)
        }

    private fun makeKeyValueLine(key: String, value: String, valueHex: String): LinearLayout =
        LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, OverlayTheme.dp(context, 3f), 0, OverlayTheme.dp(context, 3f))
            addView(
                TextView(context).apply {
                    text = key
                    isSingleLine = false
                    textSize = 11f
                    setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
                    minWidth = OverlayTheme.dp(context, 92f)
                    layoutParams = LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT,
                    )
                },
            )
            addView(
                TextView(context).apply {
                    text = value
                    textSize = 11.5f
                    setTypeface(null, Typeface.BOLD)
                    setTextColor(OverlayTheme.color(valueHex))
                    isSingleLine = false
                    layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                },
            )
        }

    // =========================================================================
    // Tab 3: LOGS (Semantic color-coded stream + filter pills)
    // =========================================================================
    fun buildLogsTab(): LinearLayout {
        val root = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.MATCH_PARENT,
            )
        }

        val topBar = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 0, 0, OverlayTheme.dp(context, 6f))
        }

        val filterHolder = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        logFilterHolder = filterHolder
        rebuildLogFilterBar()

        val countTv = TextView(context).apply {
            text = "0 条"
            textSize = 10.5f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
            gravity = Gravity.END
            layoutParams = OverlayWidgets.hMargin(context, startDp = 4f, endDp = 6f)
        }
        logCountView = countTv

        val btnDiag = OverlayWidgets.makeButton(
            context,
            label = "复制诊断摘要",
            bgHex = OverlayTheme.ACCENT_SKY_SOFT,
            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
            fgHex = OverlayTheme.ACCENT_SKY,
            icon = OverlayIcon.SHIELD,
            heightDp = 28f,
            hPadDp = 8f,
            strokeHex = OverlayTheme.BORDER_ACTIVE,
            strokeDp = 1f,
            textSizeSp = 11f,
            onClick = {
                val summary = OverlayDiagnosticSummary.sanitizeDiagnosticText(actions.buildDiagnosticSummary())
                val cm = rawContext.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("MA9诊断摘要", summary))
                Toast.makeText(rawContext, "已复制脱敏诊断摘要", Toast.LENGTH_SHORT).show()
            },
        )
        val btnExportBundle = OverlayWidgets.makeButton(
            context,
            label = "导出诊断包(.zip)",
            bgHex = OverlayTheme.BTN_SECONDARY,
            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
            fgHex = OverlayTheme.STATE_RUNNING_TEXT,
            icon = OverlayIcon.EXPORT,
            heightDp = 28f,
            hPadDp = 8f,
            strokeHex = OverlayTheme.BORDER_PILL,
            strokeDp = 1f,
            textSizeSp = 11f,
            onClick = {
                Toast.makeText(rawContext, "正在本地打包脱敏诊断包...", Toast.LENGTH_SHORT).show()
                actions.onExportDiagnosticBundle { _, msg ->
                    Toast.makeText(rawContext, msg, Toast.LENGTH_LONG).show()
                }
            },
        )
        val btnCopy = OverlayWidgets.makeButton(
            context,
            label = "复制",
            bgHex = OverlayTheme.BTN_SECONDARY,
            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
            fgHex = OverlayTheme.ACCENT_SKY,
            icon = OverlayIcon.COPY,
            heightDp = 28f,
            hPadDp = 9f,
            textSizeSp = 11f,
            onClick = {
                val filtered = filteredLogs()
                val text = OverlayLogStream.copy(filtered)
                val cm = rawContext.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("MA9运行日志", text))
                Toast.makeText(rawContext, "已复制 ${filtered.size} 条日志", Toast.LENGTH_SHORT).show()
            },
        )
        val btnClear = OverlayWidgets.makeIconButton(
            context,
            icon = OverlayIcon.TRASH,
            tintHex = OverlayTheme.TEXT_MUTED,
            bgHex = OverlayTheme.BTN_SECONDARY,
            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
            sizeDp = 28f,
            iconSizeDp = 13.5f,
            onClick = { actions.onClearLogs() },
        )

        topBar.addView(filterHolder, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        topBar.addView(countTv)
        topBar.addView(btnClear)
        root.addView(topBar)

        val actionBar = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.END or Gravity.CENTER_VERTICAL
            setPadding(0, 0, 0, OverlayTheme.dp(context, 6f))
        }
        actionBar.addView(btnDiag, OverlayWidgets.hMargin(context, endDp = 5f))
        actionBar.addView(btnExportBundle, OverlayWidgets.hMargin(context, endDp = 5f))
        if (BuildConfig.DEBUG) {
            // The log shortcut never opens the credentials panel or reads saved addresses.
            actionBar.addView(OverlayWidgets.makeButton(
                context,
                label = "本地模拟",
                bgHex = OverlayTheme.BTN_SECONDARY,
                pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY,
                icon = OverlayIcon.BELL,
                heightDp = 28f,
                hPadDp = 7f,
                textSizeSp = 11f,
                onClick = { actions.onRunSingleTask("webhook_test", JSONObject().put("local_simulation", true)) },
            ), OverlayWidgets.hMargin(context, endDp = 5f))
        }
        actionBar.addView(btnCopy)
        val actionScroll = android.widget.HorizontalScrollView(context).apply {
            isHorizontalScrollBarEnabled = false
            isFillViewport = true
            addView(actionBar)
        }
        root.addView(actionScroll)
        healthView = TextView(context).apply {
            textSize = 11f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_SECONDARY))
            root.addView(this)
        }

        val scroll = ScrollView(context).apply {
            layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
            background = OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 10f, OverlayTheme.BORDER_SUBTLE, 1f)
            setPadding(
                OverlayTheme.dp(context, 9f),
                OverlayTheme.dp(context, 8f),
                OverlayTheme.dp(context, 9f),
                OverlayTheme.dp(context, 8f),
            )
        }
        val tvBody = TextView(context).apply {
            typeface = Typeface.MONOSPACE
            textSize = 10.5f
            setLineSpacing(OverlayTheme.dpF(context, 2.5f), 1f)
            setTextIsSelectable(false)
            text = "等待日志..."
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_SECONDARY))
        }
        scroll.addView(tvBody)
        logBodyView = tvBody
        root.addView(scroll)
        return root
    }

    private fun rebuildLogFilterBar() {
        val holder = logFilterHolder ?: return
        holder.safeRemoveAllViews()
        holder.addView(
            OverlayWidgets.makeSegmentedControl(
                context,
                listOf(
                    OverlayPrefs.LOG_FILTER_ALL to "全部",
                    OverlayPrefs.LOG_FILTER_KEY to "关键",
                    OverlayPrefs.LOG_FILTER_ALERT to "告警",
                ),
                prefs.logFilter,
            ) { key ->
                prefs.logFilter = key
                rebuildLogFilterBar()
                renderLogText()
            },
        )
    }

    private fun filteredLogs(): List<String> = OverlayLogStream.filter(actions.getLogsSnapshot()) { line ->
        when (prefs.logFilter) {
            OverlayPrefs.LOG_FILTER_ALERT -> isAlertLog(line)
            OverlayPrefs.LOG_FILTER_KEY -> !isVerboseTapLog(line)
            else -> true
        }
    }

    fun renderLogText() {
        healthView?.text = OverlayDiagnosticSummary.liveIndicators().joinToString("\n")
        val tv = logBodyView ?: return
        val scroll = tv.parent as? ScrollView
        val follow = scroll != null && !scroll.canScrollVertically(1)
        val lines = filteredLogs()
        logCountView?.text = "${lines.size} 条"
        if (lines.isEmpty()) {
            tv.text = when (prefs.logFilter) {
                OverlayPrefs.LOG_FILTER_ALERT -> "暂无告警或安全停机记录。"
                OverlayPrefs.LOG_FILTER_KEY -> "暂无关键节点日志。"
                else -> "暂无运行日志。"
            }
            return
        }
        val sb = SpannableStringBuilder()
        for ((idx, line) in lines.withIndex()) {
            val start = sb.length
            sb.append(line)
            val end = sb.length

            // Dim timestamp "[HH:mm:ss]"
            val tsEnd = if (line.startsWith("[") && line.length >= 10 && line[9] == ']') 10 else 0
            if (tsEnd > 0) {
                sb.setSpan(
                    ForegroundColorSpan(OverlayTheme.color(OverlayTheme.TEXT_DIM)),
                    start,
                    start + tsEnd,
                    Spanned.SPAN_EXCLUSIVE_EXCLUSIVE,
                )
            }
            val bodyColor = when {
                isAlertLog(line) -> OverlayTheme.STATE_STOPPED_TEXT
                line.contains("[暂停]") -> OverlayTheme.STATE_PAUSED_TEXT
                line.contains("完成") || line.contains("已就绪") -> OverlayTheme.STATE_RUNNING_TEXT
                line.contains("[启动]") || line.contains("[队列") || line.contains("[继续]") -> OverlayTheme.ACCENT_SKY
                isVerboseTapLog(line) -> OverlayTheme.TEXT_DIM
                else -> OverlayTheme.TEXT_SECONDARY
            }
            sb.setSpan(
                ForegroundColorSpan(OverlayTheme.color(bodyColor)),
                start + tsEnd,
                end,
                Spanned.SPAN_EXCLUSIVE_EXCLUSIVE,
            )
            if (idx < lines.lastIndex) sb.append("\n")
        }
        tv.text = sb
        if (follow && scroll != null) {
            scroll.doOnNextLayout { scroll.scrollTo(0, tv.bottom) }
        }
    }

    private fun isAlertLog(line: String): Boolean =
        line.contains("安全停机") ||
            line.contains("失败") ||
            line.contains("异常") ||
            line.contains("终止原因") ||
            line.contains("低电量") ||
            line.contains("未连续确认") ||
            line.contains("[停止中]")

    private fun isVerboseTapLog(line: String): Boolean =
        line.contains("] 点击 ") || line.contains("点击 ") && !isAlertLog(line)

    // =========================================================================
    // Tab 4: TOOLS (Delegated to OverlayToolsHelper)
    // =========================================================================
    private var routesHost: LinearLayout? = null
    fun buildRoutesTab(): ScrollView = ScrollView(context).apply {
        addView(LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            routesHost = this
        })
    }

    fun refreshRoutesUi() {
        val host = routesHost ?: return
        host.safeRemoveAllViews()
        host.addView(OverlayRouteShareUi.workspace(context, actions))
        host.addView(OverlayWidgets.makeButton(context, "还原全部默认路线", OverlayTheme.BTN_SECONDARY,
            OverlayTheme.BTN_SECONDARY_PRESSED, OverlayTheme.ACCENT_SKY) {
            actions.onResetRouteShare { ok, message, _ -> host.post {
                Toast.makeText(context, message, Toast.LENGTH_SHORT).show()
                if (ok && host === routesHost) refreshRoutesUi()
            } }
        })
    }

    fun buildToolsTab(): LinearLayout = toolsHelper.build()

    fun refreshHealth() = toolsHelper.refreshHealth()
    fun ensureWebhookLoaded() {
        refreshHealth()
        toolsHelper.ensureWebhookLoaded()
    }

    // =========================================================================
    // Tab 5: SETTINGS (Permissions + Hangup Protection + Overlay Ergonomics)
    // =========================================================================
    fun buildSettingsTab(): LinearLayout {
        val scroll = ScrollView(context).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.MATCH_PARENT,
            )
        }
        val inner = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(
                OverlayTheme.dp(context, 2f),
                OverlayTheme.dp(context, 2f),
                OverlayTheme.dp(context, 2f),
                OverlayTheme.dp(context, 10f),
            )
        }
        settingsScrollInner = inner
        buildSettingsContent(inner)
        scroll.addView(inner)

        val wrap = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        wrap.addView(scroll)
        return wrap
    }

    private fun maintenanceChanged() {
        com.ma9.host.service.ScheduledWindowAlarmReceiver.host?.maintenanceChanged()
        refreshSettingsUi()
        refreshTasksUi()
    }

    private fun confirmMaintenance(time: String = config.maintenanceTargetOpenHhmm) {
        actions.onSetImeFocusable(false)
        val dialog = android.app.AlertDialog.Builder(context).setTitle("确认维护后尝试进服？")
            .setMessage("周四 15:30 预防性停机，其他日期遇维护公告也会停机。确认后将从北京时间 ${MaintenanceSchedulePolicy.probeTime(time)} 起尝试进服，公告延期时顺延。未开服按 5/10 分钟间隔轮询，最晚 21:30 停止。")
            .setNegativeButton("取消", null).setPositiveButton("确认") { _, _ ->
                config.maintenanceTargetOpenHhmm = time
                config.maintenanceReconnectConfirmed = true
            }.create()
        dialog.setOnDismissListener { maintenanceChanged() }
        dialog.window?.setType(android.view.WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
        runCatching { dialog.show() }.onFailure { refreshSettingsUi() }
    }

    private fun editReconnectTime() {
        val input = android.widget.EditText(context).apply {
            setSingleLine()
            setText(config.maintenanceTargetOpenHhmm)
            selectAll()
        }
        val dialog = android.app.AlertDialog.Builder(context).setTitle("规定开服时间 · 北京时间")
            .setMessage("输入 00:00 至 21:29。17、18、19 点整自动延后 5 分钟，其他时刻按原值起探。")
            .setView(input).setNegativeButton("取消", null).setPositiveButton("确定", null).create()
        dialog.window?.setType(android.view.WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
        runCatching { dialog.show() }.onFailure { return }
        dialog.getButton(android.app.AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val text = input.text.toString()
            if (!com.ma9.host.runtime.MaintenanceSchedulePolicy.validReconnect(text)) {
                input.error = "请输入 00:00 至 21:29 的 HH:mm"
                return@setOnClickListener
            }
            dialog.dismiss()
            config.maintenanceTargetOpenHhmm = text
            maintenanceChanged()
        }
    }

    private fun buildSettingsContent(inner: LinearLayout) {
        inner.safeRemoveAllViews()

        // Card 1: Permissions & Input Channels
        val permCard = makeCardContainer()
        permCard.addView(OverlayWidgets.makeSectionHeader(context, "权限与触控通道"))
        inputSelector = InputModeSelector(context, ::refreshEnvironmentValues).also { permCard.addView(it) }

        val a11yRow = makeStatusActionRow(
            title = "无障碍触控（单指）",
            primaryLabel = "系统设置",
            onPrimary = {
                val intent = Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                runCatching { rawContext.startActivity(intent) }
            },
        )
        tvA11yStatus = a11yRow.second.apply {
            setOnClickListener {
                runCatching { rawContext.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
            }
        }
        permCard.addView(a11yRow.first, OverlayWidgets.vMargin(context, bottomDp = 6f))

        val szRow = makeStatusActionRow(
            title = "Shizuku 多指触控",
            primaryLabel = "授权",
            onPrimary = { actions.onRequestShizukuAuth() },
            secondaryLabel = "打开",
            onSecondary = { actions.onOpenShizukuManager() },
        )
        tvShizukuStatus = szRow.second
        shizukuRow = szRow.first
        permCard.addView(szRow.first, OverlayWidgets.vMargin(context, bottomDp = 2f))

        val projRow = makeStatusActionRow("屏幕画面采集", null, null)
        tvProjStatus = projRow.second
        permCard.addView(projRow.first, OverlayWidgets.vMargin(context, topDp = 2f, bottomDp = 6f))

        inner.addView(permCard, OverlayWidgets.vMargin(context, bottomDp = 10f))
        val choices = android.widget.RadioGroup(context)
        choices.addView(OverlayWidgets.makeSectionHeader(context, "运行信息"))
        listOf("紧凑信息窗（默认）", "极简字幕", "关闭").forEachIndexed { index, label ->
            choices.addView(android.widget.RadioButton(context).apply {
                text = label
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
                isChecked = prefs.infoMode == index
                setOnClickListener { prefs.infoMode = index }
            })
        }
        inner.addView(choices)

        // Card 2: Mobile Hangup Protection (Backlight Dim + Low Battery Stop)
        val guardCard = makeCardContainer()
        guardCard.addView(
            OverlayWidgets.makeSectionHeader(
                context,
                "挂机安全与定时守护",
                "针对手机 / 平板长挂场景优化续航与屏幕寿命",
            ),
        )
        guardCard.addView(
            OverlayWidgets.makeSwitchRow(
                context,
                title = "挂机时自动调暗背光",
                subtitle = "仅压低物理屏幕亮度防烧屏，不影响录屏像素识别；展开面板或停机即恢复",
                checked = prefs.dimScreenOnRun,
            ) {
                prefs.dimScreenOnRun = it
                refreshGuardBar()
                actions.onConfigMutated()
            },
            OverlayWidgets.vMargin(context, bottomDp = 8f),
        )

        guardCard.addView(OverlayWidgets.makeSwitchRow(context, "维护后尝试进服",
            "周四 15:30 预防停机 · 仅确认后轮询，最晚 21:30 结束", config.maintenanceReconnectConfirmed) {
            if (it) confirmMaintenance() else {
                config.maintenanceReconnectConfirmed = false
                maintenanceChanged()
            }
        })
        val target = config.maintenanceTargetOpenHhmm
        guardCard.addView(OverlayWidgets.makeFieldLabel(context, "规定开服时间 · 北京时间"))
        val times = MaintenanceSchedulePolicy.targets.map {
            it to if (it == MaintenanceSchedulePolicy.DEFAULT_TARGET) "$it 默认" else it
        } + ("custom" to if (target in MaintenanceSchedulePolicy.targets) "自定义" else "$target ▾")
        guardCard.addView(OverlayWidgets.makeSegmentedControl(context, times,
            if (target in MaintenanceSchedulePolicy.targets) target else "custom") {
            if (it == "custom") editReconnectTime() else {
                config.maintenanceTargetOpenHhmm = it
                maintenanceChanged()
            }
        })
        guardCard.addView(OverlayWidgets.makeNote(context,
            "首次尝试 ${config.maintenanceReconnectTime}，公告延期则顺延。自适应前 6 次间隔 5 分钟，之后每 10 分钟。"))
        guardCard.addView(OverlayWidgets.makeSegmentedControl(context, listOf(
            "0" to "自适应 5→10 分钟(默认)", "5" to "每 5 分钟", "10" to "每 10 分钟"
        ), config.maintenancePollMinutes.toString()) {
            config.maintenancePollMinutes = it.toInt()
            maintenanceChanged()
        })
        guardCard.addView(OverlayWidgets.makeSwitchRow(context, "🌅 跨日自动刷新日常计数",
            subtitle = "每天 08:00 自动重跑免费包/战利品首胜/金币赛", checked = config.dailyResetRerunEnabled) {
            config.dailyResetRerunEnabled = it
            actions.onConfigMutated()
        })
        val batHeader = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        batHeader.addView(
            TextView(context).apply {
                text = "低电量自动安全停机（充电中不触发）"
                textSize = 11.5f
                setTypeface(null, Typeface.BOLD)
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            },
        )
        val batLive = TextView(context).apply {
            text = ""
            textSize = 10.5f
            setTextColor(OverlayTheme.color(OverlayTheme.ACCENT_SKY))
        }
        tvBatteryLive = batLive
        batHeader.addView(batLive)
        guardCard.addView(batHeader, OverlayWidgets.vMargin(context, bottomDp = 5f))

        var threshold = prefs.preferredBatteryThreshold
        val battery = LinearLayout(context)
        battery.visibility = if (prefs.lowBatteryStopPct > 0) View.VISIBLE else View.GONE
        guardCard.addView(OverlayWidgets.makeSwitchRow(context, "开启低电量保护", checked = prefs.lowBatteryStopPct > 0) {
            prefs.lowBatteryStopPct = if (it) threshold else 0
            refreshGuardBar()
            battery.visibility = if (it) View.VISIBLE else View.GONE
            actions.onConfigMutated()
        })
        battery.slider(10..60, threshold, "%", onRelease = { refreshGuardBar() }) {
            threshold = it
            prefs.lowBatteryStopPct = it
        }
        guardCard.addView(battery)
        guardCard.addView(OverlayWidgets.makeFieldLabel(context, "任务切换 / 单局间休息（0 秒连续运行）"))
        guardCard.slider(0..300, prefs.restSeconds, " 秒") { prefs.restSeconds = it }
        guardCard.addView(OverlayWidgets.makeSwitchRow(context, "23:58 ~ 00:05 跨日零点静默",
            subtitle = "北京时间，当前单局结束后等待刷新", checked = prefs.quietMidnight) { prefs.quietMidnight = it })
        guardCard.addView(OverlayWidgets.makeFieldLabel(context, "整轮队列循环休息分钟数"))
        guardCard.slider(0..120, prefs.lapRestMinutes, " 分") { prefs.lapRestMinutes = it }
        guardCard.addView(OverlayWidgets.makeSwitchRow(context, "云机兼容：选车改用详情页右箭头单点翻车",
            checked = config.detailArrow) {
            config.detailArrow = it
            actions.onConfigMutated()
        })

        guardCard.addView(
            TextView(context).apply {
                text = "异地登录 / 顶号处理"
                textSize = 11.5f
                setTypeface(null, Typeface.BOLD)
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            },
        )
        guardCard.addView(
            OverlayWidgets.makeNote(
                context,
                "检测到其他设备登录时，默认等 30 分钟再重连。每轮队列最多重连一次，等待期间可暂停或停止。",
            ),
            OverlayWidgets.vMargin(context, topDp = 2f, bottomDp = 5f),
        )
        val confHolder = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        conflictSegmentHolder = confHolder
        rebuildConflictSegment()
        guardCard.addView(confHolder, OverlayWidgets.vMargin(context, bottomDp = 10f))
        guardCard.addView(
            OverlayWidgets.makeSwitchRow(
                context,
                title = "允许免费补 1 格燃油",
                subtitle = "默认关闭。仅右格纯「免费」、无广告和蓝币时补 1 格，每车最多 12 次，无变化自动换车",
                checked = config.allowFreeFuelFastForward,
            ) {
                config.allowFreeFuelFastForward = it
                actions.onConfigMutated()
            },
        )
        inner.addView(guardCard, OverlayWidgets.vMargin(context, bottomDp = 10f))

        // Card 3: Floating Window Ergonomics & Appearance
        val uiCard = makeCardContainer()
        uiCard.addView(OverlayWidgets.makeSectionHeader(context, "浮窗外观"))

        uiCard.addView(OverlayWidgets.makeFieldLabel(context, "主控面板缩放 · 不影响局内显示"))
        uiCard.slider(80..135, prefs.panelScale, "%", onRelease = { actions.onPanelScaleChanged() }) { prefs.panelScale = it }
        uiCard.addView(OverlayWidgets.makeFieldLabel(context, "界面主题"))
        val tHolder = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
        themeSegmentHolder = tHolder
        rebuildThemeSegment()
        uiCard.addView(tHolder, OverlayWidgets.vMargin(context, bottomDp = 6f))

        uiCard.addView(OverlayWidgets.makeFieldLabel(context, "展开面板不透明度"))
        uiCard.slider(60..100, Math.round(config.panelAlpha * 100), "%") {
            config.panelAlpha = it / 100f
            actions.onAlphaChanged(config.panelAlpha)
        }

        val actRow = OverlayWidgets.actionRow(context).apply {
            gravity = Gravity.CENTER_HORIZONTAL
            layoutParams = OverlayWidgets.vMargin(context, topDp = 10f)
        }
        actRow.addView(
            OverlayWidgets.makeButton(
                context,
                label = "重置安全位",
                bgHex = OverlayTheme.BTN_SECONDARY,
                pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.TEXT_SECONDARY,
                icon = OverlayIcon.RESET_POS,
                heightDp = 32f,
                hPadDp = 10f,
                strokeHex = OverlayTheme.BORDER_SUBTLE,
                strokeDp = 1f,
                textSizeSp = 11f,
                onClick = {
                    actions.onResetDockPositions()
                    Toast.makeText(rawContext, "已恢复浮窗默认安全停靠位", Toast.LENGTH_SHORT).show()
                },
            ),
        )
        actRow.addView(
            OverlayWidgets.makeButton(
                context,
                label = "主界面",
                bgHex = OverlayTheme.BTN_SECONDARY,
                pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.TEXT_PRIMARY,
                heightDp = 32f,
                hPadDp = 10f,
                strokeHex = OverlayTheme.BORDER_SUBTLE,
                strokeDp = 1f,
                textSizeSp = 11f,
                onClick = { actions.onOpenMainActivity() },
            ),
        )
        actRow.addView(
            OverlayWidgets.makeButton(
                context,
                label = "退出服务",
                bgHex = OverlayTheme.STATE_STOPPED_SOFT,
                pressedHex = "#FF5F1A22",
                fgHex = OverlayTheme.STATE_STOPPED_TEXT,
                heightDp = 32f,
                hPadDp = 10f,
                strokeHex = "#FF7F1D1D",
                strokeDp = 1f,
                textSizeSp = 11f,
                onClick = { actions.onShutdownService() },
            ),
        )
        uiCard.addView(actRow)
        inner.addView(uiCard)
    }

    private fun rebuildConflictSegment() {
        val holder = conflictSegmentHolder ?: return
        holder.safeRemoveAllViews()
        holder.addView(
            OverlayWidgets.makeSegmentedControl(
                context,
                listOf(
                    OverlayPrefs.CONFLICT_STOP to "不顶",
                    OverlayPrefs.CONFLICT_IMMEDIATE to "立刻",
                    OverlayPrefs.CONFLICT_30M to "30分钟",
                    OverlayPrefs.CONFLICT_60M to "60分钟",
                ),
                prefs.accountConflictPolicy,
            ) { key ->
                prefs.accountConflictPolicy = key
                rebuildConflictSegment()
                actions.onConfigMutated()
            },
        )
        val value = prefs.accountConflictPolicy.takeIf { it.endsWith("m") }?.dropLast(1).orEmpty()
        holder.inlineRow().field("等待分钟数 · 留空不顶", value, actions) {
            prefs.accountConflictPolicy = if (it.isBlank()) "stop" else "${it}m"
            actions.onConfigMutated()
        }
    }

    private fun rebuildThemeSegment() {
        val holder = themeSegmentHolder ?: return
        holder.safeRemoveAllViews()
        holder.addView(
            OverlayWidgets.makeSegmentedControl(
                context,
                listOf(
                    OverlayPrefs.THEME_LIGHT to "浅色",
                    OverlayPrefs.THEME_DARK to "深色",
                    OverlayPrefs.THEME_SYSTEM to "跟随系统",
                ),
                prefs.themeMode,
            ) { key ->
                prefs.themeMode = key
                actions.onThemeChanged()
            },
        )
    }

    fun refreshSettingsUi() {
        settingsScrollInner?.let { buildSettingsContent(it) }
        refreshEnvironmentValues()
    }

    fun refreshEnvironmentValues() {
        inputSelector?.refresh()
        val mode = Ma9Application.inputRouter.mode
        val sz = Ma9Application.shizukuBackend
        val a11yOk = mode != InputMode.SHIZUKU && Ma9AccessibilityService.isConnected()
        val projOk = actions.isProjectionReady()

        tvProjStatus?.text = if (projOk) "运行中 · ${actions.getCaptureSummary()}" else "未启动（请回主界面开启）"
        tvProjStatus?.setTextColor(OverlayTheme.color(if (projOk) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_STOPPED_TEXT))

        val showShell = sz.allowStartup(mode)
        shizukuRow?.visibility = if (showShell) View.VISIBLE else View.GONE
        if (showShell) {
            tvShizukuStatus?.text = sz.statusLabel()
            tvShizukuStatus?.setTextColor(OverlayTheme.color(if (sz.isReady()) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_PAUSED_TEXT))
        }
        tvA11yStatus?.text = if (mode == InputMode.SHIZUKU) "已选 Shizuku 模式" else if (a11yOk) "已就绪"
            else if (OnboardingGuideHelper.frozen(rawContext)) OnboardingGuideHelper.FROZEN
            else if (Ma9AccessibilityService.gesturesBlocked()) "手势被拦截，请重新开启" else "未开启"
        tvA11yStatus?.setTextColor(OverlayTheme.color(if (a11yOk) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.TEXT_MUTED))

        val bat = hangupGuard.readBatteryStatus()
        tvBatteryLive?.text = if (bat.levelPct >= 0) {
            "当前 ${bat.levelPct}%${if (bat.isCharging) "（充电中）" else ""}"
        } else {
            ""
        }
    }

    // =========================================================================
    // Shared Internal Helpers
    // =========================================================================
    private fun makeCardContainer(): LinearLayout = LinearLayout(context).apply {
        orientation = LinearLayout.VERTICAL
        background = OverlayTheme.roundedBg(
            context,
            OverlayTheme.BG_CARD,
            11f,
            OverlayTheme.BORDER_SUBTLE,
            1f,
        )
        setPadding(
            OverlayTheme.dp(context, 11f),
            OverlayTheme.dp(context, 10f),
            OverlayTheme.dp(context, 11f),
            OverlayTheme.dp(context, 10f),
        )
    }

    private fun makeStatusActionRow(
        title: String,
        primaryLabel: String?,
        onPrimary: (() -> Unit)?,
        secondaryLabel: String? = null,
        onSecondary: (() -> Unit)? = null,
    ): Pair<LinearLayout, TextView> {
        val row = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 9f, OverlayTheme.BORDER_SUBTLE, 1f)
            setPadding(
                OverlayTheme.dp(context, 10f),
                OverlayTheme.dp(context, 7f),
                OverlayTheme.dp(context, 8f),
                OverlayTheme.dp(context, 7f),
            )
        }
        val col = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        col.addView(
            TextView(context).apply {
                text = title
                textSize = 11.5f
                setTypeface(null, Typeface.BOLD)
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            },
        )
        val tvSub = TextView(context).apply {
            text = "检测中..."
            textSize = 10.5f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
            setPadding(0, OverlayTheme.dp(context, 1.5f), 0, 0)
        }
        col.addView(tvSub)
        row.addView(col)

        if (secondaryLabel != null && onSecondary != null) {
            row.addView(
                OverlayWidgets.makeButton(
                    context,
                    label = secondaryLabel,
                    bgHex = OverlayTheme.BTN_SECONDARY,
                    pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                    fgHex = OverlayTheme.TEXT_SECONDARY,
                    heightDp = 28f,
                    hPadDp = 8f,
                    textSizeSp = 10.5f,
                    onClick = onSecondary,
                ),
                OverlayWidgets.hMargin(context, startDp = 6f),
            )
        }
        if (primaryLabel != null && onPrimary != null) {
            row.addView(
                OverlayWidgets.makeButton(
                    context,
                    label = primaryLabel,
                    bgHex = OverlayTheme.ACCENT_SKY_SOFT,
                    pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                    fgHex = OverlayTheme.ACCENT_SKY,
                    heightDp = 28f,
                    hPadDp = 10f,
                    strokeHex = OverlayTheme.BORDER_ACTIVE,
                    strokeDp = 1f,
                    textSizeSp = 10.5f,
                    onClick = onPrimary,
                ),
                OverlayWidgets.hMargin(context, startDp = 6f),
            )
        }
        return row to tvSub
    }
}
