package com.ma9.host.overlay

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Typeface
import android.text.InputFilter
import android.text.InputType
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.inputmethod.EditorInfo
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import com.ma9.host.runtime.OverlayConfigStore
import kotlin.math.abs

/**
 * Pure-JVM drag swap threshold math for [ReorderableTaskList].
 * Computes target index using cached row centers and current dragged translation without relayout.
 */
internal object TaskOrderPhysics {
    fun targetIndexForTranslation(
        fromIndex: Int,
        translationY: Float,
        rowCenters: FloatArray,
    ): Int {
        if (rowCenters.isEmpty() || fromIndex !in rowCenters.indices) return fromIndex
        val visualCenter = rowCenters[fromIndex] + translationY
        var target = fromIndex
        if (translationY > 0f) {
            while (target < rowCenters.lastIndex && visualCenter > rowCenters[target + 1]) {
                target += 1
            }
        } else if (translationY < 0f) {
            while (target > 0 && visualCenter < rowCenters[target - 1]) {
                target -= 1
            }
        }
        return target
    }

    fun <T> moveItem(items: List<T>, fromIndex: Int, toIndex: Int): List<T> {
        if (fromIndex == toIndex || fromIndex !in items.indices || toIndex !in items.indices) {
            return items.toList()
        }
        val out = items.toMutableList()
        val moved = out.removeAt(fromIndex)
        out.add(toIndex, moved)
        return out
    }
}

/**
 * Flat, category-free reorderable business task list with:
 * - Zero-jank `translationY` drag reordering via per-row `≡` handle (no `requestLayout` during drag);
 * - Single-tap title inline rename (<= 20 chars, blank restores default, decoupled from QueueHotSync);
 * - On-demand row hiding into a collapsible bottom `+ 添加任务` / order-reset drawer.
 */
internal class ReorderableTaskList(
    private val context: Context,
    private val rawContext: Context,
    private val config: OverlayConfigStore,
    private val stats: OverlayStatsTracker,
    private val actions: OverlayConsoleTabs.TabActions,
    private val parentScroll: ScrollView,
    private val onSelectionOrListChanged: () -> Unit,
    private val onSummaryViewBound: (taskId: String, summaryView: TextView) -> Unit,
) {
    private var drawerExpanded = false
    private var editingTaskId: String? = null
    private var rendering = false

    fun render(listHost: LinearLayout) {
        rendering = true
        try {
            listHost.safeRemoveAllViews()
        } finally {
            rendering = false
        }
        val visibleIds = config.visibleOrderedBusinessTaskIds()
        val hiddenIds = config.hiddenOrderedBusinessTaskIds()
        val selectedId = config.selectedTaskId

        // Compute execution sequence indices (1, 2, 3) in current visual order
        var orderSeq = 0
        val seqMap = mutableMapOf<String, Int>()
        for (taskId in visibleIds) {
            if (config.isTaskChecked(taskId)) {
                orderSeq += 1
                seqMap[taskId] = orderSeq
            }
        }

        val rowsHolder = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
        }
        val rowViews = mutableListOf<View>()
        val activeOrder = visibleIds.toMutableList()

        for (taskId in visibleIds) {
            val row = buildTaskRow(
                taskId = taskId,
                isSelected = taskId == selectedId,
                checked = config.isTaskChecked(taskId),
                seqNum = seqMap[taskId],
                rowsHolder = rowsHolder,
                rowViews = rowViews,
                activeOrder = activeOrder,
            )
            rowViews.add(row)
            rowsHolder.addView(row, OverlayWidgets.vMargin(context, bottomDp = 6f))
        }
        listHost.addView(rowsHolder)

        if (visibleIds.isEmpty()) {
            listHost.addView(
                OverlayWidgets.makeNote(context, "所有任务均已隐藏，点击下方「+ 添加任务」即可恢复。"),
                OverlayWidgets.vMargin(context, topDp = 4f, bottomDp = 6f),
            )
        }

        appendManageDrawer(listHost, hiddenIds)
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun buildTaskRow(
        taskId: String,
        isSelected: Boolean,
        checked: Boolean,
        seqNum: Int?,
        rowsHolder: LinearLayout,
        rowViews: MutableList<View>,
        activeOrder: MutableList<String>,
    ): LinearLayout {
        val badge = stats.taskBadgeFor(taskId)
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
                OverlayTheme.dp(context, 7f),
                OverlayTheme.dp(context, 6f),
                OverlayTheme.dp(context, 6f),
                OverlayTheme.dp(context, 6f),
            )
            setOnClickListener {
                if (editingTaskId != null && editingTaskId != taskId) {
                    editingTaskId = null
                    actions.onSetImeFocusable(false, null)
                }
                config.selectedTaskId = taskId
                onSelectionOrListChanged()
            }
        }

        // 1. Checkbox touch area
        val checkWrap = LinearLayout(context).apply {
            gravity = Gravity.CENTER
            minimumHeight = OverlayTheme.dp(context, 34f)
            layoutParams = LinearLayout.LayoutParams(
                OverlayTheme.dp(context, 28f),
                LinearLayout.LayoutParams.WRAP_CONTENT,
            )
            setOnClickListener {
                config.setTaskChecked(taskId, !checked)
                onSelectionOrListChanged()
                actions.onConfigMutated()
            }
        }
        checkWrap.addView(OverlayWidgets.makeCheckBoxBadge(context, checked = checked, enabled = true))
        row.addView(checkWrap)

        // 2. Title (tap title to inline-rename!) + summary
        val col = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                marginStart = OverlayTheme.dp(context, 4f)
                marginEnd = OverlayTheme.dp(context, 4f)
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

        if (editingTaskId == taskId) {
            topLine.addView(buildInlineTitleEditor(taskId))
        } else {
            val titleView = TextView(context).apply {
                text = config.displayTitleFor(taskId)
                textSize = 12.5f
                setTypeface(null, Typeface.BOLD)
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
                isSingleLine = false
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                setOnClickListener {
                    if (config.selectedTaskId == taskId) {
                        editingTaskId = taskId
                    } else {
                        config.selectedTaskId = taskId
                        editingTaskId = null
                        actions.onSetImeFocusable(false, null)
                    }
                    onSelectionOrListChanged()
                }
            }
            topLine.addView(titleView)
        }
        col.addView(topLine)

        val summaryView = TextView(context).apply {
            text = config.badgeSummaryFor(taskId)
            textSize = 10.5f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
            isSingleLine = false
            setPadding(0, OverlayTheme.dp(context, 2f), 0, 0)
        }
        onSummaryViewBound(taskId, summaryView)
        col.addView(summaryView)
        row.addView(col)

        // 3. Live per-task status pill
        val (tagBg, tagFg) = when (badge.kind) {
            OverlayStatsTracker.TaskStatusKind.RUNNING -> OverlayTheme.STATE_RUNNING_SOFT to OverlayTheme.STATE_RUNNING_TEXT
            OverlayStatsTracker.TaskStatusKind.DONE -> OverlayTheme.ACCENT_SKY_SOFT to OverlayTheme.ACCENT_SKY
            OverlayStatsTracker.TaskStatusKind.ALERT -> OverlayTheme.STATE_STOPPED_SOFT to OverlayTheme.STATE_STOPPED_TEXT
            OverlayStatsTracker.TaskStatusKind.IDLE -> OverlayTheme.BG_WELL to OverlayTheme.TEXT_DIM
        }
        row.addView(OverlayWidgets.makePillTag(context, badge.label, tagBg, tagFg))

        // 4. Compact hide button (−)
        val hideBtn = TextView(context).apply {
            text = "−"
            textSize = 12f
            setTypeface(null, Typeface.BOLD)
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
            gravity = Gravity.CENTER
            contentDescription = "隐藏任务"
            minHeight = OverlayTheme.dp(context, 30f)
            layoutParams = LinearLayout.LayoutParams(
                OverlayTheme.dp(context, 22f),
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply {
                marginStart = OverlayTheme.dp(context, 3f)
            }
            setOnClickListener {
                val label = config.displayTitleFor(taskId)
                config.setTaskHidden(taskId, true)
                if (config.selectedTaskId == taskId) {
                    config.selectedTaskId = config.visibleOrderedBusinessTaskIds().firstOrNull() ?: "free_rewards"
                }
                Toast.makeText(rawContext, "已隐藏「$label」，可在底部「+ 添加任务」恢复", Toast.LENGTH_SHORT).show()
                onSelectionOrListChanged()
                actions.onConfigMutated()
            }
        }
        row.addView(hideBtn)

        // 5. Zero-jank translationY drag handle (≡)
        val handle = TextView(context).apply {
            text = "≡"
            textSize = 15f
            setTypeface(null, Typeface.BOLD)
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
            gravity = Gravity.CENTER
            contentDescription = "拖动调整顺序"
            minHeight = OverlayTheme.dp(context, 34f)
            layoutParams = LinearLayout.LayoutParams(
                OverlayTheme.dp(context, 24f),
                LinearLayout.LayoutParams.WRAP_CONTENT,
            )
        }
        attachDragHandle(handle, row, taskId, rowsHolder, rowViews, activeOrder)
        row.addView(handle)

        return row
    }

    private fun buildInlineTitleEditor(taskId: String): EditText {
        var committed = false
        val edit = EditText(context).apply {
            setText(config.customTitleFor(taskId).ifEmpty { config.defaultTitleFor(taskId) })
            hint = config.defaultTitleFor(taskId)
            textSize = 12f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            setHintTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
            isSingleLine = true
            inputType = InputType.TYPE_CLASS_TEXT
            imeOptions = EditorInfo.IME_ACTION_DONE
            filters = arrayOf(InputFilter.LengthFilter(OverlayConfigStore.MAX_CUSTOM_TITLE_LEN))
            background = OverlayTheme.roundedBg(
                context,
                OverlayTheme.BG_WELL,
                6f,
                OverlayTheme.BORDER_ACTIVE,
                1f,
            )
            val hp = OverlayTheme.dp(context, 6f)
            val vp = OverlayTheme.dp(context, 2f)
            setPadding(hp, vp, hp, vp)
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            setSelection(text.length)
        }
        fun commit() {
            if (committed) return
            committed = true
            val entered = edit.text?.toString().orEmpty()
            config.setCustomTitle(taskId, entered)
            editingTaskId = null
            actions.onSetImeFocusable(false, null)
            onSelectionOrListChanged()
        }
        edit.setOnEditorActionListener { _, actionId, _ ->
            if (actionId == EditorInfo.IME_ACTION_DONE || actionId == EditorInfo.IME_NULL) {
                commit()
                true
            } else {
                false
            }
        }
        edit.setOnFocusChangeListener { _, hasFocus ->
            if (!hasFocus && editingTaskId == taskId && !rendering) {
                edit.post {
                    if (editingTaskId == taskId) commit()
                }
            }
        }
        edit.post {
            actions.onSetImeFocusable(true, edit)
            edit.requestFocus()
        }
        return edit
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun attachDragHandle(
        handle: View,
        row: View,
        taskId: String,
        rowsHolder: LinearLayout,
        rowViews: MutableList<View>,
        activeOrder: MutableList<String>,
    ) {
        var startRawY = 0f
        var startIdx = -1
        var currentTargetIdx = -1
        var centers = FloatArray(0)
        var heights = FloatArray(0)
        var dragging = false
        val gapPx = OverlayTheme.dp(context, 6f).toFloat()

        handle.setOnTouchListener { _, event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    startIdx = activeOrder.indexOf(taskId)
                    if (startIdx < 0 || rowViews.size <= 1) return@setOnTouchListener false
                    dragging = true
                    currentTargetIdx = startIdx
                    startRawY = event.rawY
                    centers = FloatArray(rowViews.size) { i ->
                        rowViews[i].top + rowViews[i].height / 2f
                    }
                    heights = FloatArray(rowViews.size) { i ->
                        rowViews[i].height + gapPx
                    }
                    parentScroll.requestDisallowInterceptTouchEvent(true)
                    row.elevation = OverlayTheme.dp(context, 8f).toFloat()
                    row.alpha = 0.94f
                    row.bringToFront()
                    true
                }

                MotionEvent.ACTION_MOVE -> {
                    if (!dragging) return@setOnTouchListener false
                    val dy = event.rawY - startRawY
                    row.translationY = dy
                    val nextTarget = TaskOrderPhysics.targetIndexForTranslation(startIdx, dy, centers)
                    if (nextTarget != currentTargetIdx) {
                        currentTargetIdx = nextTarget
                        val shift = heights[startIdx]
                        for (i in rowViews.indices) {
                            if (i == startIdx) continue
                            val offset = when {
                                currentTargetIdx > startIdx && i in (startIdx + 1)..currentTargetIdx -> -shift
                                currentTargetIdx < startIdx && i in currentTargetIdx until startIdx -> shift
                                else -> 0f
                            }
                            if (abs(rowViews[i].translationY - offset) > 0.5f) {
                                rowViews[i].animate().translationY(offset).setDuration(110L).start()
                            }
                        }
                    }
                    true
                }

                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    if (!dragging) return@setOnTouchListener false
                    dragging = false
                    parentScroll.requestDisallowInterceptTouchEvent(false)
                    for (v in rowViews) {
                        v.animate().cancel()
                        v.translationY = 0f
                        v.elevation = 0f
                        v.alpha = 1f
                    }
                    if (currentTargetIdx != startIdx && currentTargetIdx in activeOrder.indices) {
                        val movedVisible = TaskOrderPhysics.moveItem(activeOrder, startIdx, currentTargetIdx)
                        val hiddenSuffix = config.hiddenOrderedBusinessTaskIds()
                        config.setBusinessTaskOrder(movedVisible + hiddenSuffix)
                        onSelectionOrListChanged()
                        actions.onConfigMutated()
                    } else {
                        // Restore z-order cleanly without full relayout when order unchanged
                        rowsHolder.invalidate()
                    }
                    true
                }

                else -> false
            }
        }
    }

    private fun appendManageDrawer(listHost: LinearLayout, hiddenIds: List<String>) {
        val label = if (hiddenIds.isNotEmpty()) {
            "+ 添加任务（${hiddenIds.size} 项已隐藏 · 管理顺序）"
        } else {
            "管理任务与顺序（恢复默认）"
        }
        val header = LinearLayout(context).apply {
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
                drawerExpanded = !drawerExpanded
                onSelectionOrListChanged()
            }
        }
        header.addView(
            OverlayWidgets.makeIconView(
                context,
                if (drawerExpanded) OverlayIcon.CHEVRON_DOWN else OverlayIcon.CHEVRON_RIGHT,
                OverlayTheme.ACCENT_SKY,
                sizeDp = 13f,
            ),
        )
        header.addView(
            TextView(context).apply {
                text = label
                textSize = 10.5f
                setTypeface(null, Typeface.BOLD)
                setTextColor(OverlayTheme.color(if (hiddenIds.isNotEmpty()) OverlayTheme.ACCENT_SKY else OverlayTheme.TEXT_MUTED))
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                    marginStart = OverlayTheme.dp(context, 5f)
                }
            },
        )
        listHost.addView(header, OverlayWidgets.vMargin(context, topDp = 3f, bottomDp = 5f))

        if (!drawerExpanded) return

        for (hiddenId in hiddenIds) {
            val row = LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                minimumHeight = OverlayTheme.dp(context, 36f)
                background = OverlayTheme.roundedBg(
                    context,
                    OverlayTheme.BG_WELL,
                    8f,
                    OverlayTheme.BORDER_SUBTLE,
                    1f,
                )
                setPadding(
                    OverlayTheme.dp(context, 9f),
                    OverlayTheme.dp(context, 5f),
                    OverlayTheme.dp(context, 7f),
                    OverlayTheme.dp(context, 5f),
                )
            }
            row.addView(
                TextView(context).apply {
                    text = config.displayTitleFor(hiddenId)
                    textSize = 11.5f
                    setTextColor(OverlayTheme.color(OverlayTheme.TEXT_SECONDARY))
                    isSingleLine = false
                    layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                },
            )
            row.addView(
                OverlayWidgets.makeButton(
                    context = context,
                    label = "+ 添加",
                    bgHex = OverlayTheme.ACCENT_SKY_SOFT,
                    pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                    fgHex = OverlayTheme.ACCENT_SKY,
                    heightDp = 26f,
                    hPadDp = 9f,
                    textSizeSp = 10.5f,
                    strokeHex = OverlayTheme.BORDER_ACTIVE,
                    strokeDp = 1f,
                    onClick = {
                        config.setTaskHidden(hiddenId, false)
                        config.selectedTaskId = hiddenId
                        onSelectionOrListChanged()
                        actions.onConfigMutated()
                    },
                ),
            )
            listHost.addView(row, OverlayWidgets.vMargin(context, bottomDp = 4f))
        }

        val actionBar = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.END
        }
        if (hiddenIds.isNotEmpty()) {
            actionBar.addView(
                OverlayWidgets.makeButton(
                    context = context,
                    label = "全部显示",
                    bgHex = OverlayTheme.BTN_SECONDARY,
                    pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                    fgHex = OverlayTheme.ACCENT_SKY,
                    heightDp = 28f,
                    hPadDp = 9f,
                    textSizeSp = 10.5f,
                    onClick = {
                        config.unhideAllTasks()
                        onSelectionOrListChanged()
                        actions.onConfigMutated()
                    },
                ),
            )
        }
        actionBar.addView(
            OverlayWidgets.makeButton(
                context = context,
                label = "恢复默认顺序",
                bgHex = OverlayTheme.BTN_SECONDARY,
                pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.TEXT_SECONDARY,
                heightDp = 28f,
                hPadDp = 9f,
                textSizeSp = 10.5f,
                onClick = {
                    config.resetBusinessTaskOrder()
                    Toast.makeText(rawContext, "已恢复默认任务顺序", Toast.LENGTH_SHORT).show()
                    onSelectionOrListChanged()
                    actions.onConfigMutated()
                },
            ),
            OverlayWidgets.hMargin(context, startDp = if (hiddenIds.isNotEmpty()) 6f else 0f),
        )
        listHost.addView(actionBar, OverlayWidgets.vMargin(context, topDp = 2f, bottomDp = 4f))
    }
}
