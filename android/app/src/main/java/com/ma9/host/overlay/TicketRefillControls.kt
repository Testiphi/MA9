package com.ma9.host.overlay

import android.annotation.SuppressLint
import android.text.InputType
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.inputmethod.EditorInfo
import android.widget.EditText
import android.widget.LinearLayout
import androidx.core.view.doOnPreDraw
import androidx.core.widget.doAfterTextChanged
import com.ma9.host.runtime.OverlayConfigStore

/** Inline controls in the existing scrollable race detail pane. */
internal fun addTicketRefillControls(
    host: LinearLayout,
    config: OverlayConfigStore,
    taskId: String,
    event: String,
    actions: OverlayConsoleTabs.TabActions,
    changed: (redraw: Boolean) -> Unit,
) {
    if (!config.canRefill(taskId, event)) return
    val context = host.context
    val name = if (taskId == "daily_cups") OverlayConfigStore.cupLabel(config.dailyCupGrades)
        else requireNotNull(config.raceOptions(taskId)).events.getValue(event)
    val limit = config.refillChoice(taskId, event)
    val mode = when (limit) {
        null -> "off"
        0 -> "free"
        else -> "blue"
    }
    fun choose(value: Int?, redraw: Boolean = true) {
        if (redraw) actions.onSetImeFocusable(false)
        config.selectTicketRefill(taskId, event, value)
        changed(redraw)
        actions.onConfigMutated()
    }
    host.addView(OverlayWidgets.makeFieldLabel(context, "$name · 门票不足时"))
    val options = OverlayWidgets.makeSegmentedControl(
        context, listOf("off" to "不补", "free" to "仅免费补满", "blue" to "免费优先+蓝币"), mode,
    ) { key ->
        when (key) {
            "off" -> choose(null)
            "free" -> choose(0)
            "blue" -> choose(config.savedRefillLimit(taskId, event)?.takeIf { it > 0 } ?: 1)
        }
    }
    host.addView(options)
    if (mode == "blue") options.doOnPreDraw { options.scrollTo(options.getChildAt(0).width, 0) }
    val left = when (mode) {
        "free" -> "只点左侧免费补满。"
        "blue" -> "只点左侧补满，优先用免费次数。"
        else -> return
    }
    val pass = config.passFreePerksEnabled && config.runtimeId(taskId) == "daily_events"
    host.addView(OverlayWidgets.makeNote(context, left +
        if (pass) "通行证仅补免广告免费单票，蓝币补满仍需单独授权。" else "右侧一律不点，包括免费单票和广告。"))
    if (mode != "blue" || limit == null) return

    host.addView(OverlayWidgets.makeSwitchRow(
        context, "本次蓝币补票不限次", checked = limit == -1,
    ) { unlimited -> choose(if (unlimited) -1 else 1) })
    val cost = OverlayWidgets.makeNote(context, "", OverlayTheme.STATE_PAUSED_TEXT)
    fun showCost(count: Int?) {
        cost.text = when (count) {
            null -> "请输入 1 至 ${OverlayConfigStore.MAX_TICKET_REFILL_LIMIT} 的整数。当前不补票。"
            else -> when (val cap = config.ticketRefillLimit(taskId, event)) {
                null -> "未启用补票"
                -1 -> "每次最多 50 蓝币，本次任务不设总额上限。"
                0 -> "预算不足 50 蓝币，仅免费补满。"
                else -> "按每次 50 蓝币预留，最多 $cap 次，共 ${cap * OverlayConfigStore.BLUE_PER_REFILL} 蓝币。"
            }
        }
    }
    if (limit > 0) {
        val row = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        row.addView(OverlayWidgets.makeNote(context, "本次最多", OverlayTheme.TEXT_SECONDARY))
        val field = refillCountInput(host, limit, actions::onSetImeFocusable) { count ->
            // Invalid or empty text removes the old limit immediately, including from the queue.
            choose(count, redraw = false)
            showCost(count)
        }
        row.addView(field, OverlayWidgets.hMargin(context, startDp = 6f, endDp = 6f))
        row.addView(OverlayWidgets.makeNote(context, "次", OverlayTheme.TEXT_SECONDARY))
        host.addView(row, OverlayWidgets.vMargin(context, topDp = 6f))
    }
    host.inlineRow().field("本次总蓝币上限 · 留空仅限次数", config.blueBudget(taskId, event), actions) {
        config.blueBudget(taskId, event, it)
        showCost(config.refillChoice(taskId, event))
        changed(false)
        actions.onConfigMutated()
    }
    showCost(limit)
    host.addView(cost)
}

@SuppressLint("ClickableViewAccessibility")
private fun refillCountInput(
    host: LinearLayout,
    initial: Int,
    keyboard: (Boolean, View?) -> Unit,
    onValue: (Int?) -> Unit,
): EditText = EditText(host.context).apply {
    isSingleLine = true
    isSaveEnabled = false
    setRawInputType(InputType.TYPE_CLASS_NUMBER)
    // Reject overlong pasted amounts as a whole instead of accepting a paid prefix.
    val digits = OverlayConfigStore.MAX_TICKET_REFILL_LIMIT.toString().length
    filters = arrayOf(android.text.InputFilter { _, start, end, dest, from, to ->
        if (dest.length - (to - from) + end - start > digits) dest.subSequence(from, to) else null
    })
    imeOptions = EditorInfo.IME_ACTION_DONE or EditorInfo.IME_FLAG_NO_EXTRACT_UI
    contentDescription = "本次蓝币补票次数，1 至 ${OverlayConfigStore.MAX_TICKET_REFILL_LIMIT}"
    minWidth = OverlayTheme.dp(context, 66f)
    minHeight = OverlayTheme.dp(context, 34f)
    gravity = Gravity.CENTER
    textSize = 13f
    hint = "1–${OverlayConfigStore.MAX_TICKET_REFILL_LIMIT}"
    setSelectAllOnFocus(true)
    setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
    setHintTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
    background = OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 8f, OverlayTheme.BORDER_CARD, 1f)
    setText(initial.toString())
    setOnTouchListener { view, event ->
        if (event.action == MotionEvent.ACTION_UP) keyboard(true, view)
        false
    }
    setOnEditorActionListener { view, action, _ ->
        if (action != EditorInfo.IME_ACTION_DONE) return@setOnEditorActionListener false
        view.clearFocus()
        keyboard(false, null)
        true
    }
    setOnFocusChangeListener { _, focused -> if (!focused) keyboard(false, null) }
    doAfterTextChanged { text ->
        if (isAttachedToWindow) onValue(OverlayConfigStore.parseBlueRefillLimit(text.toString()))
    }
}
