package com.ma9.host.overlay

import android.widget.LinearLayout
import com.ma9.host.runtime.OverlayConfigStore

internal fun addRaceTargetControls(
    host: LinearLayout,
    config: OverlayConfigStore,
    taskId: String,
    selected: String,
    changed: () -> Unit,
) {
    val context = host.context
    if (taskId == "daily_events" && selected == "condition") {
        host.addView(OverlayWidgets.makeFieldLabel(context, "条件赛范围 · 仅用现有票券"))
        host.addView(OverlayWidgets.makeSegmentedControl(
            context, OverlayConfigStore.CONDITION_TARGETS.toList(), config.conditionTarget,
        ) {
            config.conditionTarget = it
            changed()
        })
    }
    if (taskId == "season_events" && selected == "special") {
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
            changed()
        })
    }
}
