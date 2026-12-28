package com.ma9.host.overlay

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.graphics.Typeface
import android.provider.Settings
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.TextUtils
import android.text.style.ForegroundColorSpan
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import com.ma9.host.BuildConfig
import com.ma9.host.Ma9Application
import com.ma9.host.input.InputMode
import com.ma9.host.input.Ma9AccessibilityService
import com.ma9.host.runtime.OverlayConfigStore
import org.json.JSONObject

/**
 * Modular 5-tab workspace builder for the MA9 expanded floating console:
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
        fun onClearLogs()
        fun onLoadWebhook(callback: (JSONObject?) -> Unit)
        fun onSaveWebhook(url: String, secret: String, callback: (Boolean, String) -> Unit)
        fun onLoadRouteShareStatus(callback: (JSONObject?) -> Unit) {}
        fun onImportRouteShareCode(code: String, callback: (Boolean, String, JSONObject?) -> Unit) {}
        fun onResetRouteShare(callback: (Boolean, String, JSONObject?) -> Unit) {}
        fun onOpenMainActivity()
        fun onShutdownService()
        fun onRequestShizukuAuth()
        fun onOpenShizukuManager()
        fun onSetImeFocusable(focusable: Boolean, targetInput: View? = null)
        fun onSelectTab(tab: ConsoleTab)
        fun onConfigMutated()
        fun onAlphaChanged(alpha: Float)
        fun onDockPreferenceChanged()
        fun onResetDockPositions()
        fun onThemeChanged() {}
        fun getCaptureSummary(): String
        fun isProjectionReady(): Boolean
        fun getLogsSnapshot(): List<String>
        fun buildDiagnosticSummary(): String
        fun onExportDiagnosticBundle(callback: (Boolean, String) -> Unit) {}
    }

    enum class ConsoleTab(val shortLabel: String, val icon: OverlayIcon) {
        TASKS("任务", OverlayIcon.TASKS),
        STATS("战绩", OverlayIcon.STATS),
        LOGS("日志", OverlayIcon.LOGS),
        TOOLS("工具", OverlayIcon.TOOLS),
        SETTINGS("设置", OverlayIcon.SETTINGS),
    }

    companion object {
        private val QUEUE_TASK_IDS = OverlayConfigStore.BUSINESS_TASK_IDS

        fun rankRewardsParams() = JSONObject().put("event", "rank_rewards").put("mode", "claim").put("rounds", 0)
    }

    // Tab 1 refs
    private var taskListContainer: LinearLayout? = null
    private var taskDetailContainer: LinearLayout? = null
    private var selectedSummary: TextView? = null

    // Tab 2 refs
    private var statsBodyContainer: LinearLayout? = null

    // Tab 3 refs
    private var logFilterHolder: LinearLayout? = null
    private var logBodyView: TextView? = null
    private var logCountView: TextView? = null

    // Tab 4 helper
    private val toolsHelper by lazy {
        OverlayToolsHelper(context, rawContext, config, prefs, actions) {
            refreshTasksUi()
            refreshSettingsUi()
            actions.onAlphaChanged(config.panelAlpha)
            actions.onDockPreferenceChanged()
            actions.onConfigMutated()
        }
    }

    // Tab 5 refs
    private var tvProjStatus: TextView? = null
    private var tvShizukuStatus: TextView? = null
    private var inputSelector: InputModeSelector? = null
    private var tvA11yStatus: TextView? = null
    private var tvBatteryLive: TextView? = null
    private var themeSegmentHolder: LinearLayout? = null
    private var batterySegmentHolder: LinearLayout? = null
    private var conflictSegmentHolder: LinearLayout? = null
    private var dockSegmentHolder: LinearLayout? = null
    private var alphaSegmentHolder: LinearLayout? = null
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

        val leftCol = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = if (isLandscape) {
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 0.44f)
            } else {
                LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 0.46f)
            }
        }

        // Top-level 1-tap continuous multiplayer launcher
        leftCol.addView(
            OverlayCycleHelper.buildQuickContinuousBar(context, config) { payload ->
                actions.onRunSingleTask("basic_cycle", payload)
            },
        )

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
        leftCol.addView(presetBar)

        val listScroll = ScrollView(context).apply {
            layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
            isVerticalScrollBarEnabled = true
        }
        val listHost = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, 0, OverlayTheme.dp(context, 4f), OverlayTheme.dp(context, 4f))
        }
        listScroll.addView(listHost)
        leftCol.addView(listScroll)
        taskListContainer = listHost

        // Right parameter drawer card
        val detailScroll = ScrollView(context).apply {
            layoutParams = if (isLandscape) {
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 0.56f).apply {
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
                OverlayTheme.dp(context, 10f),
            )
        }
        val detailHost = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
        }
        detailScroll.addView(detailHost)
        taskDetailContainer = detailHost

        split.addView(leftCol)
        split.addView(detailScroll)
        return split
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
        val validIds = OverlayConfigStore.ALL_TASK_SLOTS
            .filter { it.taskId in QUEUE_TASK_IDS || !it.unlocked }
            .map { it.taskId }
        if (config.selectedTaskId !in validIds) {
            config.selectedTaskId = "free_rewards"
        }
    }

    fun refreshTasksUi() {
        val listHost = taskListContainer ?: return
        ensureValidSelectedTask()
        listHost.removeAllViews()

        val activeSlots = OverlayConfigStore.ALL_TASK_SLOTS.filter { it.unlocked && it.taskId in QUEUE_TASK_IDS }
        val lockedSlots = OverlayConfigStore.ALL_TASK_SLOTS.filter { !it.unlocked }
        val selectedId = config.selectedTaskId

        // Compute execution sequence indices (1, 2, 3) for checked tasks
        var orderSeq = 0
        val seqMap = mutableMapOf<String, Int>()
        for (slot in activeSlots) {
            if (config.isTaskChecked(slot.taskId)) {
                seqMap[slot.taskId] = orderSeq + 1
                orderSeq += if (slot.taskId == "multiplayer" && config.multiplayerAllSeries) 3 else 1
            }
        }

        var section: String? = null
        for (slot in activeSlots) {
            if (section != slot.category) {
                section = slot.category
                listHost.addView(OverlayWidgets.makeFieldLabel(context, slot.category))
            }
            val isSelected = slot.taskId == selectedId
            val checked = config.isTaskChecked(slot.taskId)
            val badge = stats.taskBadgeFor(slot.taskId)
            val seqNum = seqMap[slot.taskId]

            val row = LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                minimumHeight = OverlayTheme.dp(context, 48f)
                background = if (isSelected) {
                    OverlayTheme.roundedBg(
                        context,
                        OverlayTheme.BG_CARD_SELECTED,
                        10f,
                        OverlayTheme.BORDER_ACTIVE,
                        1.2f,
                    )
                } else {
                    OverlayTheme.pressableBg(
                        context,
                        OverlayTheme.BG_CARD,
                        OverlayTheme.BG_CARD_ELEVATED,
                        10f,
                        OverlayTheme.BORDER_SUBTLE,
                        1f,
                    )
                }
                setPadding(
                    OverlayTheme.dp(context, 8f),
                    OverlayTheme.dp(context, 7f),
                    OverlayTheme.dp(context, 8f),
                    OverlayTheme.dp(context, 7f),
                )
                setOnClickListener {
                    config.selectedTaskId = slot.taskId
                    refreshTasksUi()
                }
            }

            // Generous checkbox touch wrapper
            val checkWrap = LinearLayout(context).apply {
                gravity = Gravity.CENTER
                val w = OverlayTheme.dp(context, 30f)
                val h = OverlayTheme.dp(context, 34f)
                layoutParams = LinearLayout.LayoutParams(w, h)
                setOnClickListener {
                    config.setTaskChecked(slot.taskId, !checked)
                    refreshTasksUi()
                    actions.onConfigMutated()
                }
            }
            checkWrap.addView(OverlayWidgets.makeCheckBoxBadge(context, checked = checked, enabled = true))
            row.addView(checkWrap)

            val col = LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                    marginStart = OverlayTheme.dp(context, 4f)
                    marginEnd = OverlayTheme.dp(context, 6f)
                }
            }

            val topLine = LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
            }
            if (seqNum != null) {
                topLine.addView(
                    TextView(context).apply {
                        text = seqNum.toString()
                        textSize = 9.5f
                        setTypeface(null, Typeface.BOLD)
                        setTextColor(OverlayTheme.color("#FFFFFFFF"))
                        gravity = Gravity.CENTER
                        val sz = OverlayTheme.dp(context, 15f)
                        layoutParams = LinearLayout.LayoutParams(sz, sz).apply {
                            marginEnd = OverlayTheme.dp(context, 5f)
                        }
                        background = OverlayTheme.circleBg(context, OverlayTheme.ACCENT_PRIMARY)
                    },
                )
            }
            topLine.addView(
                TextView(context).apply {
                    text = slot.title
                    textSize = 12.5f
                    setTypeface(null, Typeface.BOLD)
                    setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
                    maxLines = 1
                    ellipsize = TextUtils.TruncateAt.END
                },
            )
            col.addView(topLine)

            col.addView(
                TextView(context).apply {
                    if (slot.taskId == selectedId) selectedSummary = this
                    text = config.badgeSummaryFor(slot.taskId)
                    textSize = 10.5f
                    setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
                    maxLines = 1
                    ellipsize = TextUtils.TruncateAt.END
                    setPadding(0, OverlayTheme.dp(context, 2f), 0, 0)
                },
            )
            row.addView(col)

            // Live MFA-style per-task status pill
            val (tagBg, tagFg) = when (badge.kind) {
                OverlayStatsTracker.TaskStatusKind.RUNNING -> OverlayTheme.STATE_RUNNING_SOFT to OverlayTheme.STATE_RUNNING_TEXT
                OverlayStatsTracker.TaskStatusKind.DONE -> OverlayTheme.ACCENT_SKY_SOFT to OverlayTheme.ACCENT_SKY
                OverlayStatsTracker.TaskStatusKind.ALERT -> OverlayTheme.STATE_STOPPED_SOFT to OverlayTheme.STATE_STOPPED_TEXT
                OverlayStatsTracker.TaskStatusKind.IDLE -> OverlayTheme.BG_WELL to OverlayTheme.TEXT_DIM
            }
            row.addView(OverlayWidgets.makePillTag(context, badge.label, tagBg, tagFg))

            listHost.addView(row, OverlayWidgets.vMargin(context, bottomDp = 6f))
        }

        // Collapsible Phase-2 roadmap accordion (declutters daily task queue!)
        if (lockedSlots.isNotEmpty()) {
            val expanded = prefs.showLockedRoadmap
            val accordionHeader = LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                minimumHeight = OverlayTheme.dp(context, 34f)
                background = OverlayTheme.pressableBg(
                    context,
                    OverlayTheme.BG_WELL,
                    OverlayTheme.BG_CARD,
                    8f,
                    OverlayTheme.BORDER_SUBTLE,
                    1f,
                )
                setPadding(
                    OverlayTheme.dp(context, 8f),
                    OverlayTheme.dp(context, 5f),
                    OverlayTheme.dp(context, 8f),
                    OverlayTheme.dp(context, 5f),
                )
                setOnClickListener {
                    prefs.showLockedRoadmap = !expanded
                    refreshTasksUi()
                }
            }
            accordionHeader.addView(
                OverlayWidgets.makeIconView(
                    context,
                    if (expanded) OverlayIcon.CHEVRON_DOWN else OverlayIcon.CHEVRON_RIGHT,
                    OverlayTheme.TEXT_DIM,
                    sizeDp = 13f,
                ),
            )
            accordionHeader.addView(
                TextView(context).apply {
                    text = "二期竞速路线图（${lockedSlots.size} 项预留）"
                    textSize = 10.5f
                    setTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
                    layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                        marginStart = OverlayTheme.dp(context, 5f)
                    }
                },
            )
            listHost.addView(accordionHeader, OverlayWidgets.vMargin(context, topDp = 2f, bottomDp = 5f))

            if (expanded) {
                for (slot in lockedSlots) {
                    val isSelected = slot.taskId == selectedId
                    val row = LinearLayout(context).apply {
                        orientation = LinearLayout.HORIZONTAL
                        gravity = Gravity.CENTER_VERTICAL
                        minimumHeight = OverlayTheme.dp(context, 38f)
                        background = OverlayTheme.roundedBg(
                            context,
                            if (isSelected) OverlayTheme.BG_CARD_SELECTED else "#FF0D131E",
                            8f,
                            if (isSelected) OverlayTheme.BORDER_ACTIVE else "#FF182233",
                            1f,
                        )
                        setPadding(
                            OverlayTheme.dp(context, 8f),
                            OverlayTheme.dp(context, 6f),
                            OverlayTheme.dp(context, 8f),
                            OverlayTheme.dp(context, 6f),
                        )
                        setOnClickListener {
                            config.selectedTaskId = slot.taskId
                            refreshTasksUi()
                        }
                    }
                    row.addView(OverlayWidgets.makeCheckBoxBadge(context, checked = false, enabled = false))
                    row.addView(
                        TextView(context).apply {
                            text = slot.title
                            textSize = 11.5f
                            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
                            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                                marginStart = OverlayTheme.dp(context, 8f)
                            }
                        },
                    )
                    row.addView(OverlayWidgets.makePillTag(context, "二期锁", "#FF141B29", OverlayTheme.TEXT_DIM))
                    listHost.addView(row, OverlayWidgets.vMargin(context, bottomDp = 4f))
                }
            }
        }

        renderSelectedTaskDetail()
    }

    private fun renderSelectedTaskDetail() {
        val host = taskDetailContainer ?: return
        host.removeAllViews()

        val slot = OverlayConfigStore.ALL_TASK_SLOTS.firstOrNull { it.taskId == config.selectedTaskId }
            ?: OverlayConfigStore.ALL_TASK_SLOTS.first()

        val subtitle = when (slot.taskId) {
            "free_rewards" -> "只领免费项，0蓝币"
            "gauntlet" -> "使用现有挑战券"
            "season_events", "daily_events" -> when (config.raceEvent(slot.taskId)) {
                "hunt" -> "建议从目标赛事详情页或奖励页启动。优先拿图纸，再刷无限包。需通行证时跳过。"
                "hunt_rank" -> "建议从目标赛事详情页或奖励页启动。已有成绩或需通行证时跳过，否则只跑 1 局保底。"
                else -> "只用现有燃油，各赛事单独设置补票"
            }
            else -> null
        }
        val rewardPanel = if (slot.unlocked && slot.taskId == "multiplayer"
            && config.raceEvent(slot.taskId) in setOf("classic", "trial")
        ) rewardSelector.create() else null
        val header = OverlayWidgets.makeSectionHeader(context, slot.title, subtitle)
        if (rewardPanel == null) {
            host.addView(header)
        } else {
            host.addView(LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                addView(header, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
                addView(OverlayWidgets.makeButton(
                    context = context, label = "图纸 / 车贴 ↓",
                    bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                    fgHex = OverlayTheme.ACCENT_SKY, heightDp = 32f, hPadDp = 9f, textSizeSp = 11.5f,
                    onClick = { rewardSelector.reveal(rewardPanel) },
                ))
            })
        }
        host.addView(OverlayWidgets.makeDivider(context, horizontal = true))
        if (slot.taskId == "season_events" || slot.taskId == "gauntlet") {
            host.addView(
                OverlayWidgets.makeNote(
                    context,
                    "首版优先推荐 16:9 / 16:10 平板运行，超宽屏手机实验性适配中",
                ),
                OverlayWidgets.vMargin(context, topDp = 4f),
            )
        }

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

        when (slot.taskId) {
            "free_rewards" -> {
                host.addView(OverlayWidgets.makeFieldLabel(context, "执行模式"))
                host.addView(
                    OverlayWidgets.makeSegmentedControl(
                        context,
                        listOf("claim" to "一键领取", "inspect" to "仅只读巡检"),
                        config.freeRewardsMode,
                    ) { key ->
                        config.freeRewardsMode = key
                        refreshTasksUi()
                        actions.onConfigMutated()
                    },
                )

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
                host.addView(makeSecondarySingleRunRow("仅跑「免费福利」", "free_rewards"))
            }

            in OverlayConfigStore.RACE_OPTIONS -> {
                val events = OverlayConfigStore.RACE_OPTIONS.getValue(slot.taskId).events
                val selected = config.raceEvent(slot.taskId)
                val mode = config.raceMode(slot.taskId)
                val live = if (slot.taskId == "gauntlet") "已进组进攻" else "实车比赛"
                host.addView(OverlayWidgets.makeFieldLabel(context,
                    when (slot.taskId) {
                        "gauntlet" -> "已进组 · 每张券一轮"
                        "multiplayer" -> if (config.multiplayerAllSeries) "队列依次执行上、中、右" else "选择多人模式"
                        else -> "选择赛事 · 切换后先预演"
                    }))
                for (row in events.toList().chunked(5).filter { events.size > 1 }) {
                    host.addView(OverlayWidgets.makeSegmentedControl(context, row, selected) { key ->
                        config.selectRaceEvent(slot.taskId, key)
                        refreshTasksUi()
                        actions.onConfigMutated()
                    })
                }
                addRaceTargetControls(host, config, slot.taskId, selected) {
                    refreshTasksUi()
                    actions.onConfigMutated()
                }
                if (slot.taskId in setOf("daily_events", "season_events")) {
                    addCarSlotSpecInput(
                        host = host,
                        label = "自定义选车顺位（支持 1-20 或 1-5,7，留空自动）",
                        initialSpec = config.carSlotSpecFor(slot.taskId),
                        setImeFocusable = actions::onSetImeFocusable,
                        onChanged = { spec ->
                            config.setCarSlotSpecFor(slot.taskId, spec)
                            actions.onConfigMutated()
                        },
                        maxSlot = if (slot.taskId == "season_events") 200 else 500,
                    )
                }
                host.addView(OverlayWidgets.makeFieldLabel(context, "运行档位"))
                host.addView(OverlayWidgets.makeSegmentedControl(context,
                    listOf("preview" to "预演（不发车）", "race" to live), mode) { key ->
                    config.selectRaceMode(slot.taskId, key, fromTaskPicker = true)
                    refreshTasksUi()
                    actions.onConfigMutated()
                })
                if (mode == "race") {
                    val limits = config.roundOptions(slot.taskId)
                    host.addView(OverlayWidgets.makeSegmentedControl(
                        context, limits.toList(), config.raceRounds(slot.taskId).toString(),
                    ) { key ->
                        config.selectRaceRounds(slot.taskId, key.toInt())
                        refreshTasksUi()
                        actions.onConfigMutated()
                    })
                    addTicketRefillControls(host, config, slot.taskId, selected, actions) { redraw ->
                        if (redraw) refreshTasksUi() else selectedSummary?.text = config.badgeSummaryFor(slot.taskId)
                    }
                }
                if (slot.taskId == "multiplayer" && (selected == "classic" || config.multiplayerAllSeries)) {
                    host.addView(
                        OverlayWidgets.makeSwitchRow(
                            context,
                            title = "本段位无可用车时允许降段选车",
                            subtitle = "当前段位无车或油尽时，自动依次切向下一级可用段位",
                            checked = config.mpAllowLowerLeagueFallback,
                        ) {
                            config.mpAllowLowerLeagueFallback = it
                            refreshTasksUi()
                            actions.onConfigMutated()
                        },
                        OverlayWidgets.vMargin(context, topDp = 8f),
                    )
                }
                if (slot.taskId == "multiplayer" && mode == "race") {
                    host.addView(
                        OverlayWidgets.makeSwitchRow(
                            context,
                            title = "满里程碑后继续刷分",
                            subtitle = null,
                            checked = config.mpContinueAfterMilestone,
                        ) {
                            config.mpContinueAfterMilestone = it
                            refreshTasksUi()
                            actions.onConfigMutated()
                        },
                        OverlayWidgets.vMargin(context, topDp = 8f),
                    )
                }
                val singleRunLabel = when {
                    slot.taskId == "multiplayer" -> if (mode == "race") "仅运行当前系列" else "选车预演"
                    selected in setOf("hunt", "hunt_rank") -> (if (mode == "race") "仅跑" else "预演") + events.getValue(selected)
                    else -> "仅跑「${slot.title}」"
                }
                val lane = makeSecondarySingleRunRow(singleRunLabel, slot.taskId)
                if (slot.taskId == "multiplayer" && mode == "preview" && selected in setOf("classic", "trial") &&
                    BuildConfig.DEBUG) {
                    lane.addView(OverlayWidgets.makeButton(
                        context = context, label = "满分预演（不发车）",
                        bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                        fgHex = OverlayTheme.ACCENT_SKY, heightDp = 32f, hPadDp = 10f, textSizeSp = 11.5f,
                        onClick = {
                            val p = config.buildParamsFor("multiplayer")
                            if (p.optString("mode") == mode && p.optString("event") == selected) {
                                actions.onRunSingleTask("multiplayer", p.put("full_milestone_trial", true))
                            }
                        },
                    ), 0)
                }
                if (slot.taskId == "multiplayer" && selected == "classic" && mode == "preview") {
                    lane.addView(OverlayWidgets.makeButton(
                        context = context, label = "仅续原局卡包（不发车）",
                        bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                        fgHex = OverlayTheme.ACCENT_SKY, heightDp = 32f, hPadDp = 10f, textSizeSp = 11.5f,
                        onClick = {
                            actions.onRunSingleTask("multiplayer", JSONObject()
                                .put("event", "classic").put("mode", "settle").put("rounds", 0))
                        },
                    ), 0)
                }
                if (slot.taskId == "daily_events" && selected in setOf("hunt","D","C","B","A","S") && mode == "preview") {
                    lane.addView(OverlayWidgets.makeButton(
                        context = context, label = "仅续上局结算（不发车）",
                        bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                        fgHex = OverlayTheme.ACCENT_SKY, heightDp = 32f, hPadDp = 10f, textSizeSp = 11.5f,
                        onClick = { actions.onRunSingleTask("daily_events", config.dailySettlementParams(selected)) },
                    ), 0)
                }
                host.addView(lane)
                if (slot.taskId == "daily_events" && mode == "preview") {
                    host.addView(OverlayWidgets.makeButton(
                        context = context, label = "仅领取已结束的排名奖励（不发车）",
                        bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                        fgHex = OverlayTheme.ACCENT_SKY, heightDp = 34f, hPadDp = 8f, textSizeSp = 11.5f,
                        onClick = { actions.onRunSingleTask("daily_events", rankRewardsParams()) },
                    ).apply { filterTouchesWhenObscured = true }, OverlayWidgets.vMargin(context, topDp = 4f))
                }
                if (slot.taskId == "gauntlet") addGauntletDefenseControls(host, actions)
                if (rewardPanel != null) {
                    OverlayCycleHelper.appendMultiplayerCycleSection(
                        context = context,
                        host = host,
                        config = config,
                        mode = mode,
                        currentScope = cycleScope,
                        onScopeChange = { key ->
                            cycleScope = key
                            refreshTasksUi()
                        },
                        onLaunchBasicCycle = { payload ->
                            actions.onRunSingleTask("basic_cycle", payload)
                        },
                    )
                    host.addView(rewardPanel, OverlayWidgets.vMargin(context, topDp = 8f))
                }
            }
            "daily_loot" -> {
                host.addView(OverlayWidgets.makeFieldLabel(context, "优先满星且性能分超过上限 90% 的车，按 KTM → LEAF RC → DS → ZL1 选车。没有时，可用其他有油车辆。"))
                host.addView(OverlayWidgets.makeFieldLabel(context, "运行档位"))
                host.addView(
                    OverlayWidgets.makeSegmentedControl(
                        context,
                        listOf("inspect" to "只读观察", "select" to "选车预演", "race" to "0票实车"),
                        config.dailyLootMode,
                    ) { key ->
                        config.dailyLootMode = key
                        refreshTasksUi()
                        actions.onConfigMutated()
                    },
                )

                if (config.dailyLootMode == "race") {
                    host.addView(OverlayWidgets.makeFieldLabel(context, "实车局数上限"))
                    host.addView(
                        OverlayWidgets.makeSegmentedControl(
                            context,
                            listOf("1" to "1 局", "2" to "2 局", "3" to "3 局", "5" to "5 局", "10" to "10 局", "-1" to "连续"),
                            config.dailyLootRounds.toString(),
                        ) { key ->
                            config.dailyLootRounds = key.toIntOrNull() ?: 1
                            refreshTasksUi()
                            actions.onConfigMutated()
                        },
                    )
                }

                host.addView(
                    OverlayWidgets.makeSwitchRow(
                        context,
                        title = "从主页自动切入每日赛事",
                        subtitle = "按屏幕比例定位赛事卡，无需手填位置",
                        checked = config.dailyLootAutoNavigate,
                    ) {
                        config.dailyLootAutoNavigate = it
                        actions.onConfigMutated()
                    },
                    OverlayWidgets.vMargin(context, topDp = 8f),
                )

                addCarSlotSpecInput(
                    host = host,
                    label = "自定义选车顺位（支持 1-20 或 1-5,7，留空自动）",
                    initialSpec = config.lootCarSlotSpec,
                    setImeFocusable = actions::onSetImeFocusable,
                    onChanged = { spec ->
                        config.lootCarSlotSpec = spec
                        actions.onConfigMutated()
                    },
                )

                if (config.dailyLootMode == "race") {
                    host.addView(OverlayWidgets.makeFieldLabel(context, "发车时限（分钟）· 在途比赛照常结算"))
                    host.addView(OverlayWidgets.makeSegmentedControl(context,
                        listOf("0" to "不限", "15" to "15", "30" to "30", "60" to "60", "120" to "120"),
                        config.lootBudgetMinutes.toString()) { value ->
                        config.lootBudgetMinutes = value.toInt()
                        refreshTasksUi()
                        actions.onConfigMutated()
                    })
                    if (config.dailyLootRounds == -1) {
                        host.addView(OverlayWidgets.makeSwitchRow(context, title = "耗尽后继续队列",
                            subtitle = "打开时耗尽即交给下一项，关闭时等自然回油", checked = config.skipLootCooldown) {
                            config.skipLootCooldown = it
                            actions.onConfigMutated()
                        })
                    }
                }
                val router = Ma9Application.inputRouter
                val canDrive = router.isReady()
                host.addView(
                    OverlayWidgets.makeBanner(
                        context,
                        if (canDrive) OverlayIcon.CHECK else OverlayIcon.WARNING,
                        when {
                            !canDrive -> router.mode.missing
                            router.supportsMultitouch -> "Shizuku 已就绪，可直接开跑。"
                            else -> "无障碍已就绪，可直接开跑。"
                        },
                        if (canDrive) OverlayTheme.STATE_RUNNING_SOFT else OverlayTheme.STATE_PAUSED_SOFT,
                        if (canDrive) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_PAUSED_TEXT,
                    ),
                    OverlayWidgets.vMargin(context, topDp = 8f),
                )
                host.addView(makeSecondarySingleRunRow("仅跑「车辆战利品」", "daily_loot"))
            }
        }
    }

    private val rewardSelector by lazy { RewardSelector(context, config) { actions.onConfigMutated() } }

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
            onClick = { actions.onRunSingleTask(taskId, config.buildParamsFor(taskId)) },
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

    fun refreshStatsUi() {
        val body = statsBodyContainer ?: return
        body.removeAllViews()

        val snap = stats.snapshot()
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
            OverlayPrefs.CONFLICT_30M -> "等待 30 分钟后重连"
            OverlayPrefs.CONFLICT_60M -> "等待 60 分钟后重连"
            else -> "不顶（保留现场安全停机）"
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
                subLabel = if (snap.lootCoinsPerHour > 0) "约 ${snap.lootCoinsPerHour}/时" else "暂无实车记录",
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
                    textSize = 11f
                    setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
                    layoutParams = LinearLayout.LayoutParams(OverlayTheme.dp(context, 92f), LinearLayout.LayoutParams.WRAP_CONTENT)
                },
            )
            addView(
                TextView(context).apply {
                    text = value
                    textSize = 11.5f
                    setTypeface(null, Typeface.BOLD)
                    setTextColor(OverlayTheme.color(valueHex))
                    maxLines = 1
                    ellipsize = TextUtils.TruncateAt.END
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
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                marginEnd = OverlayTheme.dp(context, 6f)
            }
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
                val summary = actions.buildDiagnosticSummary()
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
                val text = filtered.joinToString("\n")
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

        topBar.addView(filterHolder)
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
        holder.removeAllViews()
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

    private fun filteredLogs(): List<String> {
        val newestFirst = actions.getLogsSnapshot().asReversed()
        return when (prefs.logFilter) {
            OverlayPrefs.LOG_FILTER_ALERT -> newestFirst.filter { isAlertLog(it) }
            OverlayPrefs.LOG_FILTER_KEY -> newestFirst.filter { !isVerboseTapLog(it) }
            else -> newestFirst
        }
    }

    fun renderLogText() {
        val tv = logBodyView ?: return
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
    fun buildToolsTab(): LinearLayout = toolsHelper.build()

    fun ensureWebhookLoaded() = toolsHelper.ensureWebhookLoaded()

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

    private fun buildSettingsContent(inner: LinearLayout) {
        inner.removeAllViews()

        // Card 1: Permissions & Input Channels
        val permCard = makeCardContainer()
        permCard.addView(OverlayWidgets.makeSectionHeader(context, "权限与触控通道"))
        inputSelector = InputModeSelector(context, ::refreshEnvironmentValues).also { permCard.addView(it) }

        val projRow = makeStatusActionRow("屏幕画面采集", null, null)
        tvProjStatus = projRow.second
        permCard.addView(projRow.first, OverlayWidgets.vMargin(context, topDp = 2f, bottomDp = 6f))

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
        tvA11yStatus = a11yRow.second
        permCard.addView(a11yRow.first, OverlayWidgets.vMargin(context, bottomDp = 6f))

        val szRow = makeStatusActionRow(
            title = "Shizuku 多指触控",
            primaryLabel = "授权",
            onPrimary = { actions.onRequestShizukuAuth() },
            secondaryLabel = "打开",
            onSecondary = { actions.onOpenShizukuManager() },
        )
        tvShizukuStatus = szRow.second
        permCard.addView(szRow.first, OverlayWidgets.vMargin(context, bottomDp = 2f))

        inner.addView(permCard, OverlayWidgets.vMargin(context, bottomDp = 10f))

        // Card 2: Mobile Hangup Protection (Backlight Dim + Low Battery Stop)
        val guardCard = makeCardContainer()
        guardCard.addView(
            OverlayWidgets.makeSectionHeader(
                context,
                "移动端挂机保护",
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
                actions.onConfigMutated()
            },
            OverlayWidgets.vMargin(context, bottomDp = 8f),
        )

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

        val batHolder = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
        batterySegmentHolder = batHolder
        rebuildBatterySegment()
        guardCard.addView(batHolder, OverlayWidgets.vMargin(context, bottomDp = 10f))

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
        val confHolder = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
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
        uiCard.addView(OverlayWidgets.makeSectionHeader(context, "浮窗形态与主题"))

        uiCard.addView(OverlayWidgets.makeFieldLabel(context, "界面主题"))
        val tHolder = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
        themeSegmentHolder = tHolder
        rebuildThemeSegment()
        uiCard.addView(tHolder, OverlayWidgets.vMargin(context, bottomDp = 6f))

        uiCard.addView(
            OverlayWidgets.makeSwitchRow(
                context,
                title = "任务开始时自动收起面板",
                subtitle = "避免遮挡游戏识别区；全程在游戏内操作，不自动跳回桌面",
                checked = config.autoCollapseOnRun,
            ) {
                config.autoCollapseOnRun = it
                actions.onConfigMutated()
            },
            OverlayWidgets.vMargin(context, bottomDp = 8f),
        )

        uiCard.addView(OverlayWidgets.makeFieldLabel(context, "收起默认形态"))
        val dHolder = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
        dockSegmentHolder = dHolder
        rebuildDockSegment()
        uiCard.addView(dHolder)

        uiCard.addView(OverlayWidgets.makeFieldLabel(context, "展开面板不透明度"))
        val aHolder = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
        alphaSegmentHolder = aHolder
        rebuildAlphaSegment()
        uiCard.addView(aHolder)

        val actRow = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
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
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1f)
            },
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
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1f).apply {
                    marginStart = OverlayTheme.dp(context, 6f)
                }
            },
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
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 0.9f).apply {
                    marginStart = OverlayTheme.dp(context, 6f)
                }
            },
        )
        uiCard.addView(actRow)
        inner.addView(uiCard)
    }

    private fun rebuildBatterySegment() {
        val holder = batterySegmentHolder ?: return
        holder.removeAllViews()
        holder.addView(
            OverlayWidgets.makeSegmentedControl(
                context,
                listOf("0" to "关闭", "20" to "20%", "30" to "30%", "40" to "40%"),
                prefs.lowBatteryStopPct.toString(),
            ) { key ->
                prefs.lowBatteryStopPct = key.toIntOrNull() ?: 0
                rebuildBatterySegment()
                actions.onConfigMutated()
            },
        )
    }

    private fun rebuildConflictSegment() {
        val holder = conflictSegmentHolder ?: return
        holder.removeAllViews()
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
                config.accountConflictPolicy = key
                rebuildConflictSegment()
                actions.onConfigMutated()
            },
        )
    }

    private fun rebuildThemeSegment() {
        val holder = themeSegmentHolder ?: return
        holder.removeAllViews()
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

    private fun rebuildDockSegment() {
        val holder = dockSegmentHolder ?: return
        holder.removeAllViews()
        holder.addView(
            OverlayWidgets.makeSegmentedControl(
                context,
                listOf(
                    OverlayPrefs.DOCK_PILL to "紧凑状态条",
                    OverlayPrefs.DOCK_BALL to "贴边悬浮球",
                ),
                prefs.dockMode,
            ) { key ->
                prefs.dockMode = key
                rebuildDockSegment()
                actions.onDockPreferenceChanged()
            },
        )
    }

    private fun rebuildAlphaSegment() {
        val holder = alphaSegmentHolder ?: return
        holder.removeAllViews()
        val curKey = when {
            config.panelAlpha < 0.84f -> "0.78"
            config.panelAlpha < 0.94f -> "0.90"
            else -> "0.97"
        }
        holder.addView(
            OverlayWidgets.makeSegmentedControl(
                context,
                listOf("0.78" to "78%", "0.90" to "90%", "0.97" to "97%"),
                curKey,
            ) { key ->
                val a = key.toFloatOrNull() ?: 0.94f
                config.panelAlpha = a
                actions.onAlphaChanged(a)
                rebuildAlphaSegment()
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

        tvShizukuStatus?.text = sz.statusLabel()
        tvShizukuStatus?.setTextColor(OverlayTheme.color(if (sz.isReady()) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_PAUSED_TEXT))
        tvA11yStatus?.text = if (mode == InputMode.SHIZUKU) "已选 Shizuku 模式" else if (a11yOk) "已就绪" else "未开启"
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
