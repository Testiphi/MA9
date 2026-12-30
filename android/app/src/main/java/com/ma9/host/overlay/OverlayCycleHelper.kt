package com.ma9.host.overlay

import android.content.Context
import android.view.Gravity
import android.widget.LinearLayout
import com.ma9.host.BuildConfig
import com.ma9.host.runtime.OverlayConfigStore
import org.json.JSONObject

/**
 * Pure specification + extracted floating UI builder for direct `basic_cycle` launches.
 * Keeps `OverlayConsoleTabs.kt` and `FloatingOverlayController.kt` slim while giving both
 * MainActivity and the overlay a single source of truth for continuous multiplayer runs.
 */
internal data class BasicCycleSpec(
    val mode: String,
    val kind: String,
    val scope: String,
    val accountConflictPolicy: String,
    val targetRaces: Int? = null,
) {
    fun toFieldMap(): Map<String, Any> = buildMap {
        put("mode", mode)
        put("kind", kind)
        put("scope", scope)
        put("account_conflict_policy", accountConflictPolicy)
        if (targetRaces != null) put("target_races", targetRaces)
    }
}

internal object OverlayCycleHelper {
    const val LABEL_TRIAL_CONTINUOUS = "连续挂多人中（2 小时）"
    const val LABEL_SINGLE_TRIAL = "单局试跑 · 中（1 局）"
    const val LABEL_SINGLE_CLASSIC = "单局试跑 · 上（1 局）"
    const val LABEL_SINGLE_RUN_OVERLAY = "单局试跑（1 局）"

    const val SCOPE_ALL = "all"
    const val SCOPE_SKIP_CLASSIC = "skip_classic"
    const val SCOPE_SKIP_TRIAL = "skip_trial"
    const val SCOPE_LOOT_ONLY = "loot_only"

    private val LIVE_KINDS = setOf("once", "regular", "night", "test")
    private val PREVIEW_KINDS = setOf("check", "preview")
    private val EXTRA_SCOPES = setOf(SCOPE_SKIP_CLASSIC, SCOPE_SKIP_TRIAL, SCOPE_LOOT_ONLY)
    private val TARGET_KINDS = setOf("once", "regular", "night")
    fun normalizeConflictPolicy(policy: String): String =
        if (OverlayConfigStore.validConflict(policy)) policy else OverlayConfigStore.DEFAULT_CONFLICT_POLICY

    fun trialContinuousSpec(conflictPolicy: String): BasicCycleSpec = BasicCycleSpec(
        mode = "race",
        kind = "regular",
        scope = SCOPE_SKIP_CLASSIC,
        accountConflictPolicy = normalizeConflictPolicy(conflictPolicy),
    )

    fun isValidSpec(spec: BasicCycleSpec, isDebug: Boolean = false): Boolean {
        val live = spec.kind in LIVE_KINDS
        val preview = spec.kind in PREVIEW_KINDS
        if (!live && !preview) return false
        if (spec.mode != (if (live) "race" else "preview")) return false
        if (!isDebug && spec.kind in setOf("test", "preview")) return false
        if (!OverlayConfigStore.validConflict(spec.accountConflictPolicy)) return false
        val scopeOk = spec.scope == SCOPE_ALL || (spec.kind !in setOf("test", "preview") && spec.scope in EXTRA_SCOPES)
        if (!scopeOk) return false
        val target = spec.targetRaces
        return target == null || (target in 1..100 && spec.kind in TARGET_KINDS)
    }

    fun scopeOrderLabel(scope: String, mode: String): String = when (scope) {
        SCOPE_SKIP_CLASSIC -> if (mode == "preview") "多人中 → 战利品" else "多人中＋战利品"
        SCOPE_SKIP_TRIAL -> "多人上 1 → 战利品 2"
        SCOPE_LOOT_ONLY -> "仅战利品"
        else -> "多人上 1 → 多人中 1 → 战利品 2"
    }

    fun buildPayload(spec: BasicCycleSpec, rewardChoices: JSONObject? = null): JSONObject =
        JSONObject().apply {
            put("mode", spec.mode)
            put("kind", spec.kind)
            put("scope", spec.scope)
            put("account_conflict_policy", spec.accountConflictPolicy)
            if (spec.mode == "race" && rewardChoices != null) {
                put("reward_choices", JSONObject(rewardChoices.toString()))
            }
            if (spec.targetRaces != null) {
                put("target_races", spec.targetRaces)
            }
        }

    fun buildTrialContinuousPayload(config: OverlayConfigStore): JSONObject =
        buildPayload(trialContinuousSpec(config.accountConflictPolicy), config.rewardChoices())

    /** Top-level 1-tap continuous multiplayer launcher shown directly on the overlay Tasks tab. */
    fun buildQuickContinuousBar(
        context: Context,
        config: OverlayConfigStore,
        onLaunchBasicCycle: (JSONObject) -> Unit,
    ): LinearLayout = LinearLayout(context).apply {
        orientation = LinearLayout.HORIZONTAL
        setPadding(0, 0, 0, OverlayTheme.dp(context, 6f))
        addView(
            OverlayWidgets.makeButton(
                context = context,
                label = LABEL_TRIAL_CONTINUOUS,
                bgHex = OverlayTheme.STATE_RUNNING,
                pressedHex = "#FF059669",
                fgHex = "#FFFFFFFF",
                icon = OverlayIcon.PLAY,
                heightDp = 34f,
                hPadDp = 10f,
                textSizeSp = 11.5f,
                onClick = { onLaunchBasicCycle(buildTrialContinuousPayload(config)) },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                )
            },
        )
    }

    /** Extracted multiplayer continuous-cycle controls for the right-hand detail card. */
    fun appendMultiplayerCycleSection(
        context: Context,
        host: LinearLayout,
        config: OverlayConfigStore,
        mode: String,
        currentScope: String,
        onScopeChange: (String) -> Unit,
        actions: OverlayConsoleTabs.TabActions,
        onLaunchBasicCycle: (JSONObject) -> Unit,
    ) {
        val debug = BuildConfig.DEBUG && currentScope == SCOPE_ALL
        if (mode == "race") {
            host.addView(OverlayWidgets.makeFieldLabel(context, "连续挂机"))
            host.addView(
                OverlayWidgets.makeButton(
                    context = context,
                    label = LABEL_TRIAL_CONTINUOUS,
                    bgHex = OverlayTheme.STATE_RUNNING,
                    pressedHex = "#FF059669",
                    fgHex = "#FFFFFFFF",
                    icon = OverlayIcon.PLAY,
                    heightDp = 34f,
                    hPadDp = 12f,
                    textSizeSp = 12f,
                    onClick = {
                        if (config.mpMode("mp_trial") == mode) {
                            onLaunchBasicCycle(buildTrialContinuousPayload(config))
                        }
                    },
                ).apply {
                    layoutParams = LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT,
                        LinearLayout.LayoutParams.WRAP_CONTENT,
                    )
                },
            )
        }

        val scopeTitle = if (mode == "race") {
            "更多轮转 · ${scopeOrderLabel(currentScope, mode)}"
        } else {
            "轮转预演 · ${scopeOrderLabel(currentScope, mode)}"
        }
        host.addView(OverlayWidgets.makeFieldLabel(context, scopeTitle))
        host.addView(
            OverlayWidgets.makeSegmentedControl(
                context,
                listOf(
                    SCOPE_ALL to "全三项",
                    SCOPE_SKIP_CLASSIC to "跳过多人上",
                    SCOPE_SKIP_TRIAL to "跳过多人中",
                    SCOPE_LOOT_ONLY to "仅战利品",
                ),
                currentScope,
                onScopeChange,
            ),
        )

        val row = OverlayWidgets.actionRow(context).apply { gravity = Gravity.END }
        fun addCycleBtn(kind: String, label: String, dst: LinearLayout = row, targetRaces: Int? = null) {
            dst.addView(
                OverlayWidgets.makeButton(
                    context = context,
                    label = label,
                    bgHex = OverlayTheme.BTN_SECONDARY,
                    pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                    fgHex = OverlayTheme.ACCENT_SKY,
                    heightDp = 32f,
                    hPadDp = 10f,
                    textSizeSp = 11.5f,
                    onClick = {
                        if (config.mpMode("mp_trial") == mode) {
                            val spec = BasicCycleSpec(
                                mode = mode,
                                kind = kind,
                                scope = currentScope,
                                accountConflictPolicy = normalizeConflictPolicy(config.accountConflictPolicy),
                                targetRaces = targetRaces,
                            )
                            val rewards = if (mode == "race") config.rewardChoices() else null
                            onLaunchBasicCycle(buildPayload(spec, rewards))
                        }
                    },
                ),
            )
        }

        if (mode == "preview") {
            addCycleBtn("check", "三项预演")
            if (debug) addCycleBtn("preview", "满分预演")
            host.addView(row, OverlayWidgets.vMargin(context, topDp = 6f))
        } else {
            val row2 = OverlayWidgets.actionRow(context).apply { gravity = Gravity.END }
            addCycleBtn("once", "常规一轮", row)
            addCycleBtn("regular", "满 10 局停", row, targetRaces = 10)
            addCycleBtn("regular", "常规 2 小时", row2)
            addCycleBtn("night", "常规 8 小时", row2)
            host.addView(row, OverlayWidgets.vMargin(context, topDp = 6f))
            host.addView(row2, OverlayWidgets.vMargin(context, topDp = 6f))
            host.addView(OverlayWidgets.makeFieldLabel(context, "自定义轮转 · 总分钟 / 目标局数，先到即停"))
            val fields = host.inlineRow()
            var minutes = ""
            var target = ""
            fields.field("总分钟", "", actions) { minutes = it }
            fields.field("1～100 局", "", actions, 100) { target = it }
            host.addView(OverlayWidgets.makeButton(context, "启动自定义轮转",
                OverlayTheme.BTN_SECONDARY, OverlayTheme.BTN_SECONDARY_PRESSED) {
                if (config.mpMode("mp_trial") != "race" || minutes == "0" || target == "0" ||
                    minutes.isBlank() && target.isBlank()) {
                    android.widget.Toast.makeText(context, "请填写有效分钟数或目标局数", 0).show()
                } else {
                    val spec = BasicCycleSpec(mode, "regular", currentScope, config.accountConflictPolicy, target.toIntOrNull())
                    onLaunchBasicCycle(buildPayload(spec, config.rewardChoices()).put("budget_minutes", minutes.toIntOrNull()))
                }
            })
        }
        if (mode == "race" && debug) {
            host.addView(OverlayWidgets.makeFieldLabel(context, "调试测试"))
            addCycleBtn("test", "满分保护 2 小时", host)
        }
    }
}
