package com.ma9.host.overlay

import android.annotation.SuppressLint
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.graphics.Typeface
import android.provider.Settings
import android.text.InputType
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.TextUtils
import android.text.style.ForegroundColorSpan
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import com.ma9.host.Ma9Application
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
        fun getCaptureSummary(): String
        fun isProjectionReady(): Boolean
        fun getLogsSnapshot(): List<String>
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
    }

    // Tab 1 refs
    private var taskListContainer: LinearLayout? = null
    private var taskDetailContainer: LinearLayout? = null

    // Tab 2 refs
    private var statsBodyContainer: LinearLayout? = null

    // Tab 3 refs
    private var logFilterHolder: LinearLayout? = null
    private var logBodyView: TextView? = null
    private var logCountView: TextView? = null

    // Tab 4 refs
    private var etWebhookUrl: EditText? = null
    private var etWebhookSecret: EditText? = null
    private var tvWebhookFeedback: TextView? = null
    private var etImportJson: EditText? = null
    private var tvImportFeedback: TextView? = null
    private var latencySamplesHolder: LinearLayout? = null
    private var webhookLoaded = false

    // Tab 5 refs
    private var tvProjStatus: TextView? = null
    private var tvShizukuStatus: TextView? = null
    private var tvShizukuDiag: TextView? = null
    private var tvA11yStatus: TextView? = null
    private var tvBatteryLive: TextView? = null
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

        // Preset bar
        val presetBar = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 0, 0, OverlayTheme.dp(context, 6f))
        }
        presetBar.addView(
            makePresetChip("一键收菜") {
                config.applyPreset("harvest")
                ensureValidSelectedTask()
                refreshTasksUi()
                actions.onConfigMutated()
            },
        )
        presetBar.addView(
            makePresetChip("收菜+战利品") {
                config.applyPreset("all_unlocked")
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
                orderSeq++
                seqMap[slot.taskId] = orderSeq
            }
        }

        for (slot in activeSlots) {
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
            "free_rewards" -> "零消费安全白名单 · 无需手填卡位序号"
            "treasure_hunt" -> "自动收任务币并投掷普通随机币至 3/3"
            "gauntlet" -> "仅限已进组 · 不刷新、不补券"
            "multiplayer" -> "仅现有燃油 · 单局即停，实车有掉分风险"
            "season_events" -> "不领取阶段奖励 · 不进入车联"
            "daily_events" -> "仅用现有票油 · 不补票、不买油"
            "daily_loot" -> "0 票刷金币试点 · 已适配 16:10 / 20:9"
            else -> "二期竞速扩展槽位"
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

                host.addView(OverlayWidgets.makeFieldLabel(context, "领取范围（默认保留俱乐部/通行证防溢出）"))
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
                        subtitle = "多设备切换 2 帧稳定态确认防误点",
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

            "treasure_hunt" -> {
                host.addView(OverlayWidgets.makeFieldLabel(context, "执行模式"))
                host.addView(
                    OverlayWidgets.makeSegmentedControl(
                        context,
                        listOf("run" to "自动投普通币至 3/3", "inspect" to "仅只读巡检"),
                        config.treasureHuntMode,
                    ) { key ->
                        config.treasureHuntMode = key
                        refreshTasksUi()
                        actions.onConfigMutated()
                    },
                )
                host.addView(
                    OverlayWidgets.makeBanner(
                        context,
                        OverlayIcon.SHIELD,
                        "先收任务随机币 → 投普通币直至当日 3/3 达标 → 回领 3/3 奖励；全程禁用蓝币跳过与购买入口。",
                        OverlayTheme.BG_WELL,
                        OverlayTheme.TEXT_SECONDARY,
                        OverlayTheme.BORDER_SUBTLE,
                    ),
                    OverlayWidgets.vMargin(context, topDp = 10f),
                )
                host.addView(makeSecondarySingleRunRow("仅跑「狂飙寻宝」", "treasure_hunt"))
            }

            in OverlayConfigStore.RACE_OPTIONS -> {
                val events = OverlayConfigStore.RACE_OPTIONS.getValue(slot.taskId).events
                val selected = config.raceEvent(slot.taskId)
                val mode = config.raceMode(slot.taskId)
                val live = when (slot.taskId) {
                    "gauntlet" -> "扣 1 券跑首场"
                    "multiplayer" -> "现有燃油 1 局"
                    else -> "现有票油 1 局"
                }
                host.addView(OverlayWidgets.makeFieldLabel(context,
                    when (slot.taskId) {
                        "gauntlet" -> "预演不扣券 · 实车需端侧车库，首场后停"
                        "multiplayer" -> "上栏系列赛 · 中栏试驾挑战 · 右栏周末对决"
                        else -> "选择赛事 · 切换后先预演"
                    }))
                for (row in events.toList().chunked(5).filter { events.size > 1 }) {
                    host.addView(OverlayWidgets.makeSegmentedControl(context, row, selected) { key ->
                        config.selectRaceEvent(slot.taskId, key)
                        refreshTasksUi()
                        actions.onConfigMutated()
                    })
                }
                if (slot.taskId == "season_events" && selected == "special") {
                    val position = config.specialStage
                    host.addView(OverlayWidgets.makeFieldLabel(context, "目标阶段 · 更改后先预演"))
                    host.addView(OverlayWidgets.makeSegmentedControl(context, listOf(
                        "resume" to "按断点", "prev" to "−", "pin" to (if (position > 0) config.stageLabel() else "指定 1"),
                        "next" to "＋",
                    ), if (position > 0) "pin" else "resume") { key ->
                        config.specialStage = when (key) {
                            "resume" -> 0
                            "prev" -> (position - 1).coerceAtLeast(0)
                            "next" -> (position + 1).coerceAtMost(25)
                            else -> position.coerceAtLeast(1)
                        }
                        refreshTasksUi()
                        actions.onConfigMutated()
                    })
                }
                host.addView(OverlayWidgets.makeFieldLabel(context, "运行档位"))
                host.addView(OverlayWidgets.makeSegmentedControl(context,
                    listOf("preview" to "预演（不发车）", "race" to live), mode) { key ->
                    config.selectRaceMode(slot.taskId, key)
                    refreshTasksUi()
                    actions.onConfigMutated()
                })
                val lane = makeSecondarySingleRunRow("仅跑「${slot.title}」", slot.taskId)
                if (slot.taskId == "multiplayer" && mode == "preview" && selected in setOf("classic", "trial") &&
                    (context.applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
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
                        onClick = {
                            actions.onRunSingleTask("daily_events", config.buildParamsFor("daily_events")
                                .put("event", selected).put("mode", "settle").put("rounds", 0))
                        },
                    ), 0)
                }
                host.addView(lane)
                if (rewardPanel != null) {
                    appendBasicCycle(host, mode)
                    host.addView(rewardPanel, OverlayWidgets.vMargin(context, topDp = 8f))
                }
            }
            "daily_loot" -> {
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
                val szReady = Ma9Application.shizukuBackend.isReady()
                host.addView(
                    OverlayWidgets.makeBanner(
                        context,
                        if (szReady) OverlayIcon.CHECK else OverlayIcon.WARNING,
                        if (szReady) {
                            "Shizuku 多指通道已就绪，可直接试跑 0 票实车。"
                        } else {
                            "当前 Shizuku 未就绪（${Ma9Application.shizukuBackend.statusLabel()}）：可运行选车预演，实车需先授权。"
                        },
                        if (szReady) OverlayTheme.STATE_RUNNING_SOFT else OverlayTheme.STATE_PAUSED_SOFT,
                        if (szReady) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_PAUSED_TEXT,
                    ),
                    OverlayWidgets.vMargin(context, topDp = 8f),
                )
                if (!szReady && config.dailyLootMode == "race") {
                    host.addView(
                        OverlayWidgets.makeButton(
                            context,
                            label = "前往设置页授权 Shizuku",
                            bgHex = OverlayTheme.STATE_PAUSED_SOFT,
                            pressedHex = "#FF5C3409",
                            fgHex = OverlayTheme.STATE_PAUSED_TEXT,
                            icon = OverlayIcon.SETTINGS,
                            heightDp = 32f,
                            strokeHex = OverlayTheme.STATE_PAUSED,
                            strokeDp = 1f,
                            onClick = { actions.onSelectTab(ConsoleTab.SETTINGS) },
                        ),
                        OverlayWidgets.vMargin(context, topDp = 6f),
                    )
                }
                host.addView(makeSecondarySingleRunRow("仅跑「车辆战利品」", "daily_loot"))
            }
        }
    }

    private val rewardSelector by lazy { RewardSelector(context, config) { actions.onConfigMutated() } }

    // These are direct worker commands. A saved plan, preset or restart cannot include them.
    private var cycleScope = "all"

    private fun appendBasicCycle(host: LinearLayout, mode: String) {
        val scope = cycleScope
        val debug = com.ma9.host.BuildConfig.DEBUG && scope == "all"
        val order = when (scope) {
            "skip_classic" -> if (mode == "preview") "多人中 → 0 票战利品" else "多人中＋0 票战利品"
            "skip_trial" -> "多人上 1 → 0 票战利品 2"
            "loot_only" -> "0 票战利品 2"
            else -> "多人上 1 → 多人中 1 → 0 票战利品 2"
        }
        host.addView(OverlayWidgets.makeFieldLabel(context, "轮转范围 · $order"))
        host.addView(OverlayWidgets.makeSegmentedControl(context, listOf(
            "all" to "全三项", "skip_classic" to "跳过多人上",
            "skip_trial" to "跳过多人中", "loot_only" to "仅战利品",
        ), scope) { key ->
            cycleScope = key
            refreshTasksUi()
        })
        if (scope != "all") {
            val note = if (scope == "skip_classic" && mode == "race") {
                "十局和两小时优先跑多人中。缺油或无合适车先跑 2 局每日，满分或掉分保护后只跑每日。指定跳项不解锁八小时。"
            } else {
                "手动跳过项目的两小时记录不解锁八小时轮转"
            }
            host.addView(OverlayWidgets.makeNote(context, note))
        }
        val row = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.END
        }
        fun add(kind: String, label: String, dst: LinearLayout = row, targetRaces: Int? = null) {
            dst.addView(OverlayWidgets.makeButton(
                context = context, label = label,
                bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY, heightDp = 32f, hPadDp = 10f, textSizeSp = 11.5f,
                onClick = {
                    if (scope == cycleScope && config.buildParamsFor("multiplayer").optString("mode") == mode) {
                        val payload = JSONObject().put("mode", mode).put("kind", kind)
                            .put("scope", scope)
                            .put("account_conflict_policy", config.accountConflictPolicy)
                        if (mode == "race") payload.put("reward_choices", config.rewardChoices())
                        if (targetRaces != null) payload.put("target_races", targetRaces)
                        actions.onRunSingleTask("basic_cycle", payload)
                    }
                },
            ))
        }
        if (mode == "preview") {
            add("check", "三项预演（不发车）")
            if (debug) {
                add("preview", "三项满分预演（不发车）")
            }
            host.addView(row)
        } else {
            val row2 = LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.END
            }
            add("once", "常规一轮", row)
            add("regular", "满 10 局停", row, targetRaces = 10)
            add("regular", "常规 2 小时", row2)
            add("night", "常规 8 小时", row2)
            host.addView(row)
            host.addView(row2, OverlayWidgets.vMargin(context, topDp = 6f))
        }
        if (mode == "race" && debug) {
            host.addView(OverlayWidgets.makeFieldLabel(context, "仅本次可越过满分 · 掉分停该项 · 需预演"))
            add("test", "满分保护测试 2 小时（仅一次）", host)
        }
    }

    private fun makeSecondarySingleRunRow(label: String, taskId: String): LinearLayout {
        val wrap = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.END
            setPadding(0, OverlayTheme.dp(context, 12f), 0, 0)
        }
        wrap.addView(
            OverlayWidgets.makeButton(
                context = context,
                label = label,
                bgHex = OverlayTheme.BTN_SECONDARY,
                pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY,
                icon = OverlayIcon.PLAY,
                heightDp = 32f,
                hPadDp = 12f,
                strokeHex = OverlayTheme.BORDER_PILL,
                strokeDp = 1f,
                textSizeSp = 11.5f,
                onClick = { actions.onRunSingleTask(taskId, config.buildParamsFor(taskId)) },
            ),
        )
        return wrap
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
                label = "狂飙寻宝投币",
                value = "${snap.treasureTosses}",
                subLabel = "当日普通随机币累计",
                accentHex = OverlayTheme.ACCENT_SKY,
            ),
            metricLp(startDp = 6f),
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
        // The log shortcut never opens the credentials panel or reads saved addresses.
        topBar.addView(OverlayWidgets.makeButton(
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
        topBar.addView(btnCopy, OverlayWidgets.hMargin(context, endDp = 5f))
        topBar.addView(btnClear)
        root.addView(topBar)

        val scroll = ScrollView(context).apply {
            layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
            background = OverlayTheme.roundedBg(context, "#FF060A12", 10f, OverlayTheme.BORDER_SUBTLE, 1f)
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
    // Tab 4: TOOLS (Diagnostics + 9-Channel Webhook + JSON Config Import/Export)
    // =========================================================================
    @SuppressLint("ClickableViewAccessibility")
    fun buildToolsTab(): LinearLayout {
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

        // Card 1: Consolidated Diagnostic Tools
        val diagCard = makeCardContainer()
        diagCard.addView(
            OverlayWidgets.makeSectionHeader(
                context,
                "诊断与校准工具",
                "只读检测与零触控测速，不再与日常任务队列混排",
            ),
        )
        val diagBtns = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = OverlayWidgets.vMargin(context, topDp = 4f, bottomDp = 8f)
        }
        diagBtns.addView(
            OverlayWidgets.makeButton(
                context,
                label = "页面自检",
                bgHex = OverlayTheme.BTN_SECONDARY,
                pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY,
                icon = OverlayIcon.CAMERA,
                heightDp = 34f,
                strokeHex = OverlayTheme.BORDER_PILL,
                strokeDp = 1f,
                onClick = { actions.onRunSingleTask("screen_probe", JSONObject()) },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 34f), 1f)
            },
        )
        diagBtns.addView(
            OverlayWidgets.makeButton(
                context,
                label = "延迟与多指校准",
                bgHex = OverlayTheme.BTN_SECONDARY,
                pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY,
                icon = OverlayIcon.TIMER,
                heightDp = 34f,
                strokeHex = OverlayTheme.BORDER_PILL,
                strokeDp = 1f,
                onClick = {
                    actions.onRunSingleTask("latency_probe", JSONObject().put("samples", config.latencySamples))
                },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 34f), 1f).apply {
                    marginStart = OverlayTheme.dp(context, 8f)
                }
            },
        )
        diagCard.addView(diagBtns)
        if (com.ma9.host.BuildConfig.DEBUG) {
            diagCard.addView(
                OverlayWidgets.makeButton(
                    context,
                    label = "新引擎预演（零发车 · Debug）",
                    bgHex = OverlayTheme.BTN_SECONDARY,
                    pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                    fgHex = OverlayTheme.ACCENT_SKY,
                    icon = OverlayIcon.PLAY,
                    heightDp = 34f,
                    strokeHex = OverlayTheme.BORDER_PILL,
                    strokeDp = 1f,
                    onClick = {
                        actions.onRunSingleTask(
                            "engine_preview",
                            JSONObject()
                                .put("preview", true)
                                .put("hours", 0.25)
                                .put("conflict", config.accountConflictPolicy),
                        )
                    },
                ).apply {
                    layoutParams = OverlayWidgets.vMargin(context, topDp = 0f, bottomDp = 8f)
                },
            )
        }

        val sampleRow = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        sampleRow.addView(
            TextView(context).apply {
                text = "延迟校准采样帧数"
                textSize = 11f
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            },
        )
        val samplesHolder = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
        latencySamplesHolder = samplesHolder
        rebuildLatencySamplesControl()
        sampleRow.addView(samplesHolder)
        diagCard.addView(sampleRow)
        inner.addView(diagCard, OverlayWidgets.vMargin(context, bottomDp = 10f))

        // Card 2: Native 9-Channel Webhook Push
        val pushCard = makeCardContainer()
        pushCard.addView(
            OverlayWidgets.makeSectionHeader(
                context,
                "挂机推送配置（9 通道原生直连）",
                "支持企微 / 飞书 / 钉钉 / Bark / ntfy / ServerChan 等",
            ),
        )
        val etUrl = makeDarkEditText("HTTPS Webhook 地址", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        val etSec = makeDarkEditText("可选签名密钥 Secret（飞书 / 钉钉加签）", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        val tvFb = OverlayWidgets.makeNote(context, "点击输入框自动弹出软键盘；保存或切页后自动归还游戏按键焦点")

        val pushBtns = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = OverlayWidgets.vMargin(context, topDp = 6f)
        }
        pushBtns.addView(
            OverlayWidgets.makeButton(
                context,
                label = "保存配置",
                bgHex = OverlayTheme.ACCENT_PRIMARY,
                pressedHex = OverlayTheme.ACCENT_PRIMARY_PRESSED,
                fgHex = "#FFFFFFFF",
                icon = OverlayIcon.CHECK,
                heightDp = 32f,
                onClick = {
                    actions.onSetImeFocusable(false)
                    val url = etUrl.text.toString().trim()
                    val sec = etSec.text.toString().trim()
                    tvFb.text = "正在保存..."
                    tvFb.setTextColor(OverlayTheme.color(OverlayTheme.TEXT_SECONDARY))
                    actions.onSaveWebhook(url, sec) { ok, msg ->
                        tvFb.post {
                            tvFb.text = msg
                            tvFb.setTextColor(
                                OverlayTheme.color(if (ok) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_STOPPED_TEXT),
                            )
                        }
                    }
                },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1f)
            },
        )
        pushBtns.addView(
            OverlayWidgets.makeButton(
                context,
                label = "发送测试",
                bgHex = OverlayTheme.BTN_SECONDARY,
                pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.STATE_RUNNING_TEXT,
                icon = OverlayIcon.BELL,
                heightDp = 32f,
                strokeHex = OverlayTheme.BORDER_PILL,
                strokeDp = 1f,
                onClick = {
                    actions.onSetImeFocusable(false)
                    actions.onRunSingleTask("webhook_test", JSONObject().put("dry_run", false))
                },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1f).apply {
                    marginStart = OverlayTheme.dp(context, 6f)
                }
            },
        )
        pushBtns.addView(
            OverlayWidgets.makeButton(
                context,
                label = "收起键盘",
                bgHex = OverlayTheme.BG_WELL,
                pressedHex = OverlayTheme.BTN_SECONDARY,
                fgHex = OverlayTheme.TEXT_MUTED,
                heightDp = 32f,
                hPadDp = 9f,
                strokeHex = OverlayTheme.BORDER_SUBTLE,
                strokeDp = 1f,
                textSizeSp = 11f,
                onClick = { actions.onSetImeFocusable(false) },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    OverlayTheme.dp(context, 32f),
                ).apply {
                    marginStart = OverlayTheme.dp(context, 6f)
                }
            },
        )

        pushCard.addView(
            OverlayWidgets.makeButton(
                context,
                label = "微信本地模拟 · 无需地址，不联网",
                bgHex = OverlayTheme.BTN_SECONDARY,
                pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY,
                icon = OverlayIcon.BELL,
                heightDp = 34f,
                onClick = {
                    actions.onSetImeFocusable(false)
                    actions.onRunSingleTask("webhook_test", JSONObject().put("local_simulation", true))
                },
            ),
            OverlayWidgets.vMargin(context, topDp = 6f),
        )
        pushCard.addView(etUrl, OverlayWidgets.vMargin(context, topDp = 4f))
        pushCard.addView(etSec, OverlayWidgets.vMargin(context, topDp = 6f))
        pushCard.addView(tvFb, OverlayWidgets.vMargin(context, topDp = 4f))
        pushCard.addView(pushBtns)
        etWebhookUrl = etUrl
        etWebhookSecret = etSec
        tvWebhookFeedback = tvFb
        inner.addView(pushCard, OverlayWidgets.vMargin(context, bottomDp = 10f))

        // Card 3: One-Tap Clipboard JSON Config Import / Export (auto-redacts Webhook secrets)
        val codecCard = makeCardContainer()
        codecCard.addView(
            OverlayWidgets.makeSectionHeader(
                context,
                "方案配置导入 / 导出",
                "仅导出任务队列与浮窗保护参数，自动剔除推送地址与密钥，可安全分享或换机复用",
            ),
        )
        val etImp = makeDarkEditText("可选：手动粘贴配置 JSON（或直接点下方「从剪贴板导入」）", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE).apply {
            maxLines = 3
            minLines = 2
            gravity = Gravity.TOP or Gravity.START
        }
        val tvImpFb = OverlayWidgets.makeNote(context, "支持校验参数范围并自动列出本次改动清单")

        val codecBtns = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = OverlayWidgets.vMargin(context, topDp = 6f)
        }
        codecBtns.addView(
            OverlayWidgets.makeButton(
                context,
                label = "导出到剪贴板",
                bgHex = OverlayTheme.BTN_SECONDARY,
                pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY,
                icon = OverlayIcon.EXPORT,
                heightDp = 32f,
                strokeHex = OverlayTheme.BORDER_PILL,
                strokeDp = 1f,
                onClick = {
                    actions.onSetImeFocusable(false)
                    val json = OverlayConfigCodec.exportJson(config, prefs)
                    val cm = rawContext.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    cm.setPrimaryClip(ClipData.newPlainText("MA9配置方案", json))
                    tvImpFb.text = "已导出当前方案到剪贴板（${json.length} 字符，已剔除推送密钥）"
                    tvImpFb.setTextColor(OverlayTheme.color(OverlayTheme.STATE_RUNNING_TEXT))
                    Toast.makeText(rawContext, "配置方案已复制到剪贴板", Toast.LENGTH_SHORT).show()
                },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1f)
            },
        )
        codecBtns.addView(
            OverlayWidgets.makeButton(
                context,
                label = "从剪贴板导入",
                bgHex = OverlayTheme.ACCENT_PRIMARY,
                pressedHex = OverlayTheme.ACCENT_PRIMARY_PRESSED,
                fgHex = "#FFFFFFFF",
                icon = OverlayIcon.IMPORT,
                heightDp = 32f,
                onClick = {
                    val applyImportSource: (String) -> Unit = { source ->
                        actions.onSetImeFocusable(false)
                        val result = OverlayConfigCodec.importJson(source, config, prefs)
                        if (result.ok) {
                            etImp.setText("")
                            val details = if (result.diffs.isEmpty()) {
                                result.summary
                            } else {
                                "${result.summary}：\n• " + result.diffs.joinToString("\n• ")
                            }
                            tvImpFb.text = details
                            tvImpFb.setTextColor(OverlayTheme.color(OverlayTheme.STATE_RUNNING_TEXT))
                            refreshTasksUi()
                            refreshSettingsUi()
                            rebuildLatencySamplesControl()
                            actions.onAlphaChanged(config.panelAlpha)
                            actions.onDockPreferenceChanged()
                            actions.onConfigMutated()
                            Toast.makeText(rawContext, result.summary, Toast.LENGTH_SHORT).show()
                        } else {
                            tvImpFb.text = result.summary
                            tvImpFb.setTextColor(OverlayTheme.color(OverlayTheme.STATE_STOPPED_TEXT))
                        }
                    }

                    val boxText = etImp.text.toString().trim()
                    if (boxText.isNotEmpty()) {
                        applyImportSource(boxText)
                    } else {
                        // Android 10+ denies ClipboardManager.getPrimaryClip() to FLAG_NOT_FOCUSABLE overlay windows;
                        // temporarily grant window focus without opening IME, read clipboard, then release focus.
                        actions.onSetImeFocusable(true, null)
                        etImp.postDelayed(
                            {
                                val cm = rawContext.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                val clipText = runCatching {
                                    cm.primaryClip?.getItemAt(0)?.coerceToText(rawContext)?.toString().orEmpty()
                                }.getOrDefault("")
                                applyImportSource(clipText)
                            },
                            140L,
                        )
                    }
                },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1f).apply {
                    marginStart = OverlayTheme.dp(context, 8f)
                }
            },
        )

        codecCard.addView(etImp, OverlayWidgets.vMargin(context, topDp = 4f))
        codecCard.addView(tvImpFb, OverlayWidgets.vMargin(context, topDp = 4f))
        codecCard.addView(codecBtns)
        etImportJson = etImp
        tvImportFeedback = tvImpFb
        inner.addView(codecCard)

        scroll.addView(inner)
        val wrap = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        wrap.addView(scroll)
        return wrap
    }

    private fun rebuildLatencySamplesControl() {
        val holder = latencySamplesHolder ?: return
        holder.removeAllViews()
        holder.addView(
            OverlayWidgets.makeSegmentedControl(
                context,
                listOf("12" to "12 帧", "20" to "20 帧"),
                config.latencySamples.toString(),
            ) { key ->
                config.latencySamples = key.toIntOrNull() ?: 12
                rebuildLatencySamplesControl()
            },
        )
    }

    fun ensureWebhookLoaded() {
        if (webhookLoaded) return
        actions.onLoadWebhook { cfg ->
            etWebhookUrl?.post {
                webhookLoaded = true
                if (cfg != null) {
                    etWebhookUrl?.setText(cfg.optString("url", ""))
                    etWebhookSecret?.setText(cfg.optString("secret", ""))
                    tvWebhookFeedback?.text = "已加载本地推送配置（渠道：${cfg.optString("provider", "auto")}）"
                    tvWebhookFeedback?.setTextColor(OverlayTheme.color(OverlayTheme.TEXT_SECONDARY))
                }
            }
        }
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

    private fun buildSettingsContent(inner: LinearLayout) {
        inner.removeAllViews()

        // Card 1: Permissions & Input Channels
        val permCard = makeCardContainer()
        permCard.addView(OverlayWidgets.makeSectionHeader(context, "权限与触控通道"))

        val projRow = makeStatusActionRow("MediaProjection 录屏", null, null)
        tvProjStatus = projRow.second
        permCard.addView(projRow.first, OverlayWidgets.vMargin(context, topDp = 2f, bottomDp = 6f))

        val szRow = makeStatusActionRow(
            title = "Shizuku 多指通道",
            primaryLabel = "授权/重连",
            onPrimary = { actions.onRequestShizukuAuth() },
            secondaryLabel = "打开 Shizuku",
            onSecondary = { actions.onOpenShizukuManager() },
        )
        tvShizukuStatus = szRow.second
        permCard.addView(szRow.first, OverlayWidgets.vMargin(context, bottomDp = 2f))

        val szDiag = TextView(context).apply {
            text = ""
            textSize = 9.5f
            typeface = Typeface.MONOSPACE
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
            setPadding(OverlayTheme.dp(context, 6f), OverlayTheme.dp(context, 2f), OverlayTheme.dp(context, 6f), OverlayTheme.dp(context, 6f))
        }
        tvShizukuDiag = szDiag
        permCard.addView(szDiag)

        val a11yRow = makeStatusActionRow(
            title = "无障碍单指兜底通道",
            primaryLabel = "系统设置",
            onPrimary = {
                val intent = Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                runCatching { rawContext.startActivity(intent) }
            },
        )
        tvA11yStatus = a11yRow.second
        permCard.addView(a11yRow.first)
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
        guardCard.addView(confHolder)
        inner.addView(guardCard, OverlayWidgets.vMargin(context, bottomDp = 10f))

        // Card 3: Floating Window Ergonomics & Appearance
        val uiCard = makeCardContainer()
        uiCard.addView(OverlayWidgets.makeSectionHeader(context, "浮窗形态与外观"))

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
                label = "宿主主界面",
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
        val sz = Ma9Application.shizukuBackend
        val a11yOk = Ma9AccessibilityService.isConnected()
        val projOk = actions.isProjectionReady()

        tvProjStatus?.text = if (projOk) "运行中 · ${actions.getCaptureSummary()}" else "未启动（请回宿主主界面开启）"
        tvProjStatus?.setTextColor(OverlayTheme.color(if (projOk) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_STOPPED_TEXT))

        tvShizukuStatus?.text = sz.statusLabel()
        tvShizukuStatus?.setTextColor(OverlayTheme.color(if (sz.isReady()) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_PAUSED_TEXT))
        tvShizukuDiag?.text = sz.diagnosticSummary()

        tvA11yStatus?.text = if (a11yOk) "已开启（单指兜底可用）" else "未开启"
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

    @SuppressLint("ClickableViewAccessibility")
    private fun makeDarkEditText(hintStr: String, inputTypeFlags: Int): EditText =
        EditText(context).apply {
            hint = hintStr
            setHintTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            textSize = 11.5f
            inputType = inputTypeFlags
            background = OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 8f, OverlayTheme.BORDER_CARD, 1f)
            setPadding(
                OverlayTheme.dp(context, 10f),
                OverlayTheme.dp(context, 8f),
                OverlayTheme.dp(context, 10f),
                OverlayTheme.dp(context, 8f),
            )
            setOnTouchListener { v, event ->
                if (event.action == MotionEvent.ACTION_UP) {
                    actions.onSetImeFocusable(true, targetInput = v)
                }
                false
            }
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
                    pressedHex = "#FF1C3C61",
                    fgHex = OverlayTheme.ACCENT_SKY,
                    heightDp = 28f,
                    hPadDp = 10f,
                    strokeHex = "#FF224E7D",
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
