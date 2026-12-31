package com.ma9.host.overlay

import android.content.Context
import android.text.Editable
import android.text.InputFilter
import android.text.InputType
import android.text.TextWatcher
import android.view.Gravity
import android.widget.EditText
import android.widget.LinearLayout
import com.ma9.host.runtime.OverlayConfigStore
import android.view.inputmethod.EditorInfo

/**
 * Extracted MFA-style independent detail controls for the 3 first-class multiplayer tasks:
 * - `mp_classic` (多人上)
 * - `mp_trial`   (多人中)
 * - `mp_weekend` (周末对决)
 *
 * Keeps `OverlayConsoleTabs.kt` compact while giving each multiplayer series its own
 * independent round limit (including custom counts), stop target, and car selection options.
 */
internal object MpSeriesDetailControls {
    fun append(
        host: LinearLayout,
        config: OverlayConfigStore,
        taskId: String,
        actions: OverlayConsoleTabs.TabActions,
        onRefresh: () -> Unit,
        onSummaryRefresh: () -> Unit,
    ) {
        val context = host.context
        fun changed() {
            actions.onSetImeFocusable(false)
            onRefresh()
            actions.onConfigMutated()
        }
        host.addView(OverlayWidgets.makeFieldLabel(context, "达标停止"))
        if (taskId == "mp_classic") {
            host.addView(OverlayWidgets.makeSegmentedControl(context, listOf(
                "series_full" to "刷满里程碑", "target_league" to "目标段位", "none" to "持续刷",
            ), config.mpClassicStopRule) {
                config.mpClassicStopRule = it
                changed()
            })
            if (config.mpClassicStopRule == "target_league") {
                for (chunk in OverlayConfigStore.MP_LEAGUES.chunked(5)) {
                    host.addView(OverlayWidgets.makeSegmentedControl(context, chunk.map { it to it },
                        config.mpClassicTargetLeague) {
                        config.mpClassicTargetLeague = it
                        changed()
                    })
                }
            }
        } else {
            val trial = taskId == "mp_trial"
            val stop = if (trial) config.mpTrialStopAtMilestone else config.mpWeekendStopAtMilestone
            val score = if (trial) 6000 else 3000
            host.addView(OverlayWidgets.makeSegmentedControl(context,
                listOf("stop" to "刷满里程碑（${score}分）", "keep" to "持续刷"), if (stop) "stop" else "keep") {
                if (trial) config.mpTrialStopAtMilestone = it == "stop" else config.mpWeekendStopAtMilestone = it == "stop"
                changed()
            })
        }

        val roundsMode = config.mpRoundsMode(taskId)
        host.addView(OverlayWidgets.makeFieldLabel(context, "比赛局数"))
        host.addView(OverlayWidgets.makeSegmentedControl(context, OverlayConfigStore.MP_ROUND_MODES.toList(), roundsMode) {
            config.setMpRoundsMode(taskId, it)
            changed()
        })
        if (roundsMode == "custom") {
            appendCustomRoundsInput(context, host, config, taskId, actions) {
                onSummaryRefresh()
                actions.onConfigMutated()
            }
        }
    }

    fun hasAdvancedCarOptions(config: OverlayConfigStore, taskId: String): Boolean =
        config.favoriteGroup(taskId) > 0 || when (taskId) {
            "mp_classic" -> !config.mpAllowLowerLeagueFallback
            "mp_trial" -> config.mpTrialAllowWeakFallback
            else -> false
        }

    fun appendAdvancedCarOptions(
        host: LinearLayout,
        config: OverlayConfigStore,
        taskId: String,
        changed: () -> Unit,
    ) {
        val context = host.context
        host.addView(OverlayWidgets.makeFieldLabel(context, "红心收藏车组"))
        val fav = config.favoriteGroup(taskId)
        for (group in (0..7).chunked(4)) {
            val row = host.inlineRow()
            for (index in group) {
                val active = index == fav
                row.addView(OverlayWidgets.makeButton(context, if (index == 0) "不限" else "❤$index",
                    if (active) OverlayTheme.ACCENT_PRIMARY else OverlayTheme.BTN_SECONDARY,
                    OverlayTheme.BTN_SECONDARY_PRESSED,
                    if (active) OverlayTheme.TEXT_PRIMARY else OverlayTheme.TEXT_SECONDARY,
                    heightDp = 32f, hPadDp = 2f) {
                    config.setFavoriteGroup(taskId, index)
                    changed()
                }.apply { isSelected = active }, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                    .apply { if (index != group.first()) marginStart = OverlayTheme.dp(context, 3f) })
            }
        }
        when (taskId) {
            "mp_classic" -> {
                host.addView(OverlayWidgets.makeSwitchRow(context,
                    title = "无可用车时允许降段选车", checked = config.mpAllowLowerLeagueFallback) {
                    config.mpAllowLowerLeagueFallback = it
                    changed()
                })
                host.addView(OverlayWidgets.makeFieldLabel(context, "低车库兜底策略"))
                host.addView(OverlayWidgets.makeSegmentedControl(context,
                    OverlayConfigStore.MP_CLASSIC_RANK_FALLBACK_POLICIES.toList(), config.mpClassicRankFallbackPolicy) {
                    config.mpClassicRankFallbackPolicy = it
                    changed()
                })
                host.addView(OverlayWidgets.makeNote(context,
                    "自动兜底：拥有90%主力车时等主力回油，全库无90%车时自动按最高分选车循环"))
            }
            "mp_trial" -> host.addView(OverlayWidgets.makeSwitchRow(context,
                title = "高分试驾车耗尽时允许弱车兜底", checked = config.mpTrialAllowWeakFallback) {
                config.mpTrialAllowWeakFallback = it
                changed()
            })
        }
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
            OverlayWidgets.makeNote(context, "自定义局数（1~${OverlayConfigStore.MAX_CUSTOM_ROUNDS}）："),
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT),
        )
        val edit = EditText(context).apply {
            setText(config.mpCustomRounds(taskId).toString())
            hint = "1~${OverlayConfigStore.MAX_CUSTOM_ROUNDS}"
            textSize = 11.5f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            setHintTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
            isSingleLine = true
            inputType = InputType.TYPE_CLASS_NUMBER
            imeOptions = EditorInfo.IME_ACTION_DONE or EditorInfo.IME_FLAG_NO_EXTRACT_UI
            filters = arrayOf(InputFilter.LengthFilter(OverlayConfigStore.MAX_CUSTOM_ROUNDS.toString().length))
            gravity = Gravity.CENTER
            background = OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 7f, OverlayTheme.BORDER_SUBTLE, 1f)
            val hp = OverlayTheme.dp(context, 8f)
            val vp = OverlayTheme.dp(context, 4f)
            setPadding(hp, vp, hp, vp)
            minHeight = OverlayTheme.dp(context, 32f)
            minWidth = OverlayTheme.dp(context, 78f)
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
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
                    if (v != null && v in 1..OverlayConfigStore.MAX_CUSTOM_ROUNDS) {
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
