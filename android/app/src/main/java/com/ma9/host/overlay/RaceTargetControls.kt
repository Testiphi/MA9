package com.ma9.host.overlay

import android.text.InputType
import android.view.MotionEvent
import android.view.inputmethod.EditorInfo
import android.widget.EditText
import android.widget.SeekBar
import androidx.core.widget.doAfterTextChanged
import android.widget.LinearLayout
import com.ma9.host.runtime.OverlayConfigStore

internal fun LinearLayout.inlineRow() = LinearLayout(context).also {
    it.gravity = android.view.Gravity.CENTER_VERTICAL
    addView(it, OverlayWidgets.vMargin(context, topDp = 3f))
}

internal fun LinearLayout.field(
    label: String, initial: String, actions: OverlayConsoleTabs.TabActions,
    max: Int? = Int.MAX_VALUE, update: (String) -> Unit,
): EditText {
    val box = EditText(context).apply {
        isSingleLine = true
        isSaveEnabled = false
        hint = label
        contentDescription = label
        textSize = 12f
        setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
        setHintTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
        minHeight = OverlayTheme.dp(context, 34f)
        inputType = if (max == null) InputType.TYPE_CLASS_TEXT else InputType.TYPE_CLASS_NUMBER
        imeOptions = EditorInfo.IME_ACTION_DONE or EditorInfo.IME_FLAG_NO_EXTRACT_UI
        setSelectAllOnFocus(true)
        if (max != null && max != Int.MAX_VALUE) {
            filters = arrayOf(android.text.InputFilter.LengthFilter(max.toString().length))
        }
        setText(initial)
        setOnTouchListener { v, event ->
            if (event.action == MotionEvent.ACTION_UP) actions.onSetImeFocusable(true, v)
            false
        }
        setOnEditorActionListener { v, _, _ -> v.clearFocus(); actions.onSetImeFocusable(false); true }
        setOnFocusChangeListener { _, focused -> if (!focused) actions.onSetImeFocusable(false) }
        doAfterTextChanged {
            val raw = it.toString()
            val invalid = max != null && raw.isNotEmpty() && (raw.toIntOrNull() ?: 0) !in 1..max
            error = if (invalid) "请输入 1～$max" else null
            update(if (invalid) "0" else raw.take(60))
        }
    }
    addView(box, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
    return box
}

internal fun LinearLayout.slider(range: IntRange, value: Int, unit: String, onRelease: () -> Unit = {}, change: (Int) -> Unit) {
    val row = inlineRow()
    val label = OverlayWidgets.makeNote(context, "$value$unit")
    row.addView(SeekBar(context).apply {
        min = range.first
        max = range.last
        progress = value
        contentDescription = "$value$unit"
        setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(bar: SeekBar, n: Int, user: Boolean) {
                if (user) {
                    label.text = "$n$unit"
                    bar.contentDescription = label.text
                    change(n)
                }
            }
            override fun onStartTrackingTouch(bar: SeekBar) = Unit
            override fun onStopTrackingTouch(bar: SeekBar) = onRelease()
        })
    }, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
    row.addView(label)
}

internal fun addRaceTargetControls(
    host: LinearLayout,
    config: OverlayConfigStore,
    taskId: String,
    selected: String,
    changed: () -> Unit,
) {
    val context = host.context
    if (taskId == "daily_cups") {
        val grades = config.dailyCupGrades
        val all = OverlayConfigStore.CUP_GRADES
        host.addView(OverlayWidgets.makeFieldLabel(context, "选择杯赛 · 可多选，至少保留一杯"))
        val row = host.inlineRow()
        OverlayWidgets.addChoiceChip(row, "全选(D~S)", grades.size == all.size, 2.6f) {
            config.selectDailyCupGrade("cups_all")
            changed()
        }
        for (grade in all) {
            OverlayWidgets.addChoiceChip(row, grade, grade in grades) {
                val next = if (grade in grades) grades - grade else grades + grade
                if (next.isNotEmpty()) {
                    config.dailyCupGrades = next
                    changed()
                }
            }
        }
        host.addView(OverlayWidgets.makeSwitchRow(context, "蓝币拿满后继续刷卡牌包",
            checked = config.cupsContinueForPacks) {
            config.cupsContinueForPacks = it
            changed()
        })
    }
    if (taskId == "daily_condition" && selected == "condition") {
        host.addView(OverlayWidgets.makeFieldLabel(context, "条件赛范围"))
        host.addView(OverlayWidgets.makeSegmentedControl(
            context, OverlayConfigStore.CONDITION_TARGETS.toList(), config.conditionTarget,
        ) {
            config.conditionTarget = it
            changed()
        })
    }
    if (selected == "special") {
        val position = config.stageFor(taskId)
        host.addView(OverlayWidgets.makeFieldLabel(context, "目标阶段 · 1～${OverlayConfigStore.MAX_SPECIAL_STAGE}，留空按断点"))
        host.addView(OverlayWidgets.makeSegmentedControl(context, listOf(
            "resume" to "按断点", "prev" to "−", "pin" to (if (position > 0) config.stageLabel(taskId) else "指定 1"),
            "next" to "＋",
        ), if (position > 0) "pin" else "resume") { key ->
            val current = config.stageFor(taskId)
            config.setStageFor(taskId, when (key) {
                "resume" -> 0
                "prev" -> (current - 1).coerceAtLeast(0)
                "next" -> (current + 1).coerceAtMost(OverlayConfigStore.MAX_SPECIAL_STAGE)
                else -> current.coerceAtLeast(1)
            })
            changed()
        })
    }
}

internal fun addRaceTargetInputs(
    host: LinearLayout, config: OverlayConfigStore, taskId: String, selected: String,
    actions: OverlayConsoleTabs.TabActions,
) {
    val context = host.context
    if (taskId == "daily_condition" && selected == "condition") {
        host.inlineRow().field("赛事名关键词 · 留空全部", config.conditionTarget, actions, null) {
            config.conditionTarget = it
            actions.onConfigMutated()
        }
    }
    if (config.card(taskId) != null && selected == "condition") {
        host.addView(OverlayWidgets.makeFieldLabel(context, "条件赛关键词"))
        host.inlineRow().field("赛事名关键词", config.option(taskId, "condition_keyword"), actions, null) {
            config.option(taskId, "condition_keyword", it)
            actions.onConfigMutated()
        }
    }
    if (selected == "special") {
        val position = config.stageFor(taskId)
        host.inlineRow().field("直达阶段", if (position > 0) "$position" else "", actions, OverlayConfigStore.MAX_SPECIAL_STAGE) {
            config.setStageFor(taskId, it.toIntOrNull() ?: 0)
            actions.onConfigMutated()
        }
    }
}
