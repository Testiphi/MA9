package com.ma9.host.overlay

import android.content.Context
import android.text.Editable
import android.text.InputFilter
import android.text.InputType
import android.text.TextWatcher
import android.view.Gravity
import android.view.View
import android.widget.EditText
import android.widget.LinearLayout
import com.ma9.host.BuildConfig
import com.ma9.host.runtime.OverlayConfigStore
import org.json.JSONObject

/**
 * Extracted MFA-style independent detail controls for the 3 first-class multiplayer tasks:
 * - `mp_classic` (多人上)
 * - `mp_trial`   (多人中)
 * - `mp_weekend` (多人下·周末)
 *
 * Keeps `OverlayConsoleTabs.kt` compact while giving each multiplayer series its own
 * independent mode, round limit (including custom 1~999), stop target, and car selection options.
 */
internal object MpSeriesDetailControls {

    fun append(
        context: Context,
        rawContext: Context,
        host: LinearLayout,
        config: OverlayConfigStore,
        taskId: String,
        actions: OverlayConsoleTabs.TabActions,
        rewardPanel: LinearLayout?,
        cycleScope: String,
        onCycleScopeChange: (String) -> Unit,
        onRefresh: () -> Unit,
        onSummaryRefresh: () -> Unit,
    ) {
        val event = OverlayConfigStore.MP_TASK_TO_EVENT.getValue(taskId)
        val mode = config.mpMode(taskId)
        val roundsMode = config.mpRoundsMode(taskId)

        // 1. Execution mode
        host.addView(OverlayWidgets.makeFieldLabel(context, "执行模式"))
        host.addView(
            OverlayWidgets.makeSegmentedControl(
                context,
                listOf("preview" to "仅选车预演", "race" to "实车开赛"),
                mode,
            ) { key ->
                config.setMpMode(taskId, key)
                onRefresh()
                actions.onConfigMutated()
            },
        )

        // 2. Round limit (1 / 5 / use available / custom 1~999) when live
        if (mode == "race") {
            host.addView(OverlayWidgets.makeFieldLabel(context, "局数设置"))
            host.addView(
                OverlayWidgets.makeSegmentedControl(
                    context,
                    OverlayConfigStore.MP_ROUND_MODES.toList(),
                    roundsMode,
                ) { key ->
                    config.setMpRoundsMode(taskId, key)
                    onRefresh()
                    actions.onConfigMutated()
                },
            )
            if (roundsMode == "custom") {
                appendCustomRoundsInput(context, host, config, taskId, actions) {
                    onSummaryRefresh()
                    actions.onConfigMutated()
                }
            }
        }

        // 3. Series-specific MFA options
        when (taskId) {
            "mp_classic" -> appendClassicOptions(
                context, rawContext, host, config, mode, actions, onRefresh,
            )
            "mp_trial" -> appendTrialOptions(
                context, host, config, mode, actions, onRefresh,
            )
            "mp_weekend" -> appendWeekendOptions(
                context, host, config, mode, actions, onRefresh,
            )
        }

        // 4. Single-run action lane (+ preview helpers)
        val lane = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.END
            setPadding(0, OverlayTheme.dp(context, 10f), 0, 0)
        }
        if (taskId == "mp_classic" && mode == "preview") {
            lane.addView(
                OverlayWidgets.makeButton(
                    context = context,
                    label = "仅续原局卡包（不发车）",
                    bgHex = OverlayTheme.BTN_SECONDARY,
                    pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                    fgHex = OverlayTheme.ACCENT_SKY,
                    heightDp = 32f,
                    hPadDp = 10f,
                    textSizeSp = 11.5f,
                    onClick = {
                        actions.onRunSingleTask(
                            "multiplayer",
                            JSONObject().put("event", "classic").put("mode", "settle").put("rounds", 0),
                        )
                    },
                ),
            )
        }
        if (mode == "preview" && event in setOf("classic", "trial") && BuildConfig.DEBUG) {
            lane.addView(
                OverlayWidgets.makeButton(
                    context = context,
                    label = "满分预演（不发车）",
                    bgHex = OverlayTheme.BTN_SECONDARY,
                    pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                    fgHex = OverlayTheme.ACCENT_SKY,
                    heightDp = 32f,
                    hPadDp = 10f,
                    textSizeSp = 11.5f,
                    onClick = {
                        val p = config.buildParamsFor(taskId)
                        if (p.optString("mode") == "preview" && p.optString("event") == event) {
                            actions.onRunSingleTask("multiplayer", p.put("full_milestone_trial", true))
                        }
                    },
                ),
                OverlayWidgets.hMargin(context, startDp = if (lane.childCount > 0) 6f else 0f),
            )
        }
        val runLabel = if (mode == "race") "仅跑「${config.displayTitleFor(taskId)}」" else "选车预演"
        lane.addView(
            OverlayWidgets.makeButton(
                context = context,
                label = runLabel,
                bgHex = OverlayTheme.BTN_SECONDARY,
                pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY,
                icon = OverlayIcon.PLAY,
                heightDp = 32f,
                hPadDp = 12f,
                strokeHex = OverlayTheme.BORDER_PILL,
                strokeDp = 1f,
                textSizeSp = 11.5f,
                onClick = { actions.onRunSingleTask("multiplayer", config.buildParamsFor(taskId)) },
            ),
            OverlayWidgets.hMargin(context, startDp = if (lane.childCount > 0) 6f else 0f),
        )
        host.addView(lane)

        // 5. Continuous cycle controls on mp_trial (2h rotation)
        if (taskId == "mp_trial") {
            OverlayCycleHelper.appendMultiplayerCycleSection(
                context = context,
                host = host,
                config = config,
                mode = mode,
                currentScope = cycleScope,
                onScopeChange = onCycleScopeChange,
                actions = actions,
                onLaunchBasicCycle = { payload -> actions.onRunSingleTask("basic_cycle", payload) },
            )
        }

        // 6. UX-3 milestone reward selector on mp_classic
        if (taskId == "mp_classic" && rewardPanel != null) {
            host.addView(rewardPanel, OverlayWidgets.vMargin(context, topDp = 8f))
        }
    }

    private fun appendClassicOptions(
        context: Context,
        rawContext: Context,
        host: LinearLayout,
        config: OverlayConfigStore,
        mode: String,
        actions: OverlayConsoleTabs.TabActions,
        onRefresh: () -> Unit,
    ) {
        if (mode == "race") {
            host.addView(OverlayWidgets.makeFieldLabel(context, "达标停止"))
            host.addView(
                OverlayWidgets.makeSegmentedControl(
                    context,
                    OverlayConfigStore.MP_CLASSIC_STOP_RULES.toList(),
                    config.mpClassicStopRule,
                ) { key ->
                    config.mpClassicStopRule = key
                    onRefresh()
                    actions.onConfigMutated()
                },
            )
            if (config.mpClassicStopRule == "target_league") {
                host.addView(OverlayWidgets.makeFieldLabel(context, "目标停止段位"))
                for (chunk in OverlayConfigStore.MP_LEAGUES.chunked(5)) {
                    host.addView(
                        OverlayWidgets.makeSegmentedControl(
                            context,
                            chunk.map { it to it },
                            config.mpClassicTargetLeague,
                        ) { league ->
                            config.mpClassicTargetLeague = league
                            onRefresh()
                            actions.onConfigMutated()
                        },
                        OverlayWidgets.vMargin(context, topDp = 3f),
                    )
                }
            }
        }

        host.addView(
            OverlayWidgets.makeSwitchRow(
                context,
                title = "本段位无可用车时允许降段选车",
                subtitle = "当前段位无车或油尽时，自动依次切向下一级可用段位",
                checked = config.mpAllowLowerLeagueFallback,
            ) {
                config.mpAllowLowerLeagueFallback = it
                onRefresh()
                actions.onConfigMutated()
            },
            OverlayWidgets.vMargin(context, topDp = 8f),
        )

        // Direct inline access to My MP Car List & per-league 1-20 slot order
        host.addView(
            MpCarListPanel(context, rawContext, actions::onSetImeFocusable).build(),
            OverlayWidgets.vMargin(context, topDp = 8f),
        )
    }

    private fun appendTrialOptions(
        context: Context,
        host: LinearLayout,
        config: OverlayConfigStore,
        mode: String,
        actions: OverlayConsoleTabs.TabActions,
        onRefresh: () -> Unit,
    ) {
        if (mode == "race") {
            host.addView(
                OverlayWidgets.makeSwitchRow(
                    context,
                    title = "刷满里程碑即停",
                    subtitle = "关闭后达到 6000 分里程碑上限仍继续刷分",
                    checked = config.mpTrialStopAtMilestone,
                ) {
                    config.mpTrialStopAtMilestone = it
                    onRefresh()
                    actions.onConfigMutated()
                },
                OverlayWidgets.vMargin(context, topDp = 8f),
            )
        }
        host.addView(
            OverlayWidgets.makeSwitchRow(
                context,
                title = "允许弱车兜底",
                subtitle = "默认关闭；开启后高分试驾车耗尽时可使用其余有油车辆兜底",
                checked = config.mpTrialAllowWeakFallback,
            ) {
                config.mpTrialAllowWeakFallback = it
                onRefresh()
                actions.onConfigMutated()
            },
            OverlayWidgets.vMargin(context, topDp = 6f),
        )
    }

    private fun appendWeekendOptions(
        context: Context,
        host: LinearLayout,
        config: OverlayConfigStore,
        mode: String,
        actions: OverlayConsoleTabs.TabActions,
        onRefresh: () -> Unit,
    ) {
        if (mode == "race") {
            host.addView(
                OverlayWidgets.makeSwitchRow(
                    context,
                    title = "刷满里程碑即停",
                    subtitle = "关闭后达到 3000 分里程碑上限仍继续刷分",
                    checked = config.mpWeekendStopAtMilestone,
                ) {
                    config.mpWeekendStopAtMilestone = it
                    onRefresh()
                    actions.onConfigMutated()
                },
                OverlayWidgets.vMargin(context, topDp = 8f),
            )
        }
        addCarSlotSpecInput(
            host = host,
            label = "自定义选车顺位（支持 1-20 或 1-5,7，留空自动）",
            initialSpec = config.mpWeekendCarSlotSpec,
            setImeFocusable = actions::onSetImeFocusable,
            onChanged = { spec ->
                config.mpWeekendCarSlotSpec = spec
                actions.onConfigMutated()
            },
        )
    }

    private fun appendCustomRoundsInput(
        context: Context,
        host: LinearLayout,
        config: OverlayConfigStore,
        taskId: String,
        actions: OverlayConsoleTabs.TabActions,
        onChanged: () -> Unit,
    ) {
        val row = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        row.addView(
            OverlayWidgets.makeNote(context, "自定义局数（1~999）："),
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT),
        )
        val edit = EditText(context).apply {
            setText(config.mpCustomRounds(taskId).toString())
            hint = "1~999"
            textSize = 11.5f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            setHintTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
            isSingleLine = true
            inputType = InputType.TYPE_CLASS_NUMBER
            filters = arrayOf(InputFilter.LengthFilter(3))
            gravity = Gravity.CENTER
            background = OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 7f, OverlayTheme.BORDER_SUBTLE, 1f)
            val hp = OverlayTheme.dp(context, 8f)
            val vp = OverlayTheme.dp(context, 4f)
            setPadding(hp, vp, hp, vp)
            minHeight = OverlayTheme.dp(context, 32f)
            layoutParams = LinearLayout.LayoutParams(
                OverlayTheme.dp(context, 78f),
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply { marginStart = OverlayTheme.dp(context, 6f) }
            setOnFocusChangeListener { v, hasFocus ->
                if (hasFocus) actions.onSetImeFocusable(true, v) else actions.onSetImeFocusable(false, null)
            }
            setOnClickListener { v ->
                actions.onSetImeFocusable(true, v)
                v.requestFocus()
            }
            addTextChangedListener(object : TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
                override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = Unit
                override fun afterTextChanged(s: Editable?) {
                    val v = s?.toString()?.trim()?.toIntOrNull()
                    if (v != null && v in 1..999) {
                        config.setMpCustomRounds(taskId, v)
                        onChanged()
                    }
                }
            })
        }
        row.addView(edit)
        row.addView(
            OverlayWidgets.makeNote(context, "局"),
            OverlayWidgets.hMargin(context, startDp = 6f),
        )
        host.addView(row, OverlayWidgets.vMargin(context, topDp = 6f))
    }
}
