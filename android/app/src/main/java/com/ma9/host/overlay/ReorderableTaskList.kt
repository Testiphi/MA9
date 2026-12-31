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
import androidx.interpolator.view.animation.FastOutSlowInInterpolator
import kotlin.math.roundToInt

/**
 * Pure-JVM drag swap threshold math for [ReorderableTaskList].
 * Computes target index using cached row centers and current dragged translation without relayout.
 */
internal object TaskOrderPhysics {
    data class Row(val top: Int, val bottom: Int, val stride: Int) {
        val center = (top + bottom) / 2f
    }

    fun clampedDy(origin: Row, height: Int, fingerDelta: Float, scrollDelta: Int): Float =
        (fingerDelta + scrollDelta).coerceIn(-origin.top.toFloat(), (height - origin.bottom).toFloat())

    fun neighbourShift(i: Int, from: Int, target: Int, stride: Int) = when {
        i > from && i <= target -> -stride
        i < from && i >= target -> stride
        else -> 0
    }

    // Each boundary keeps the same reference edge on reversal, so crossing it back
    // requires travelling the entire dead band, even while neighbours are animating.
    fun target(rows: List<Row>, from: Int, current: Int, dy: Float, deadBand: Float): Int {
        val bottom = rows[from].bottom + dy
        val top = rows[from].top + dy
        var k = current
        while (k < rows.lastIndex) {
            val crossed = if (k < from) top > rows[k].center + deadBand
                else bottom > rows[k + 1].center + deadBand
            if (!crossed) break
            k++
        }
        while (k > 0) {
            val crossed = if (k > from) bottom < rows[k].center - deadBand
                else top < rows[k - 1].center - deadBand
            if (!crossed) break
            k--
        }
        return k
    }

    fun settleDy(rows: List<Row>, from: Int, target: Int): Float =
        if (target > from) (from + 1..target).sumOf { rows[it].stride }.toFloat()
        else -(target until from).sumOf { rows[it].stride }.toFloat()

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
    private val carLabel: (String) -> String?,
    private val openCars: (String) -> Unit,
    private val onSummaryViewBound: (taskId: String, summaryView: TextView) -> Unit,
) {
    var dragActive = false
        private set
    private val carChips = mutableMapOf<String, TextView>()

    fun refreshCars() {
        carChips.forEach { (id, chip) -> chip.text = carLabel(id) }
    }

    private val sequenceBadges = mutableMapOf<String, TextView>()
    private var manualExpanded = false
    private var drawerExpanded = false
    private var editingTaskId: String? = null
    private var rendering = false

    fun render(listHost: LinearLayout) {
        carChips.clear()
        sequenceBadges.clear()
        rendering = true
        try {
            listHost.safeRemoveAllViews()
        } finally {
            rendering = false
        }
        val (manual, visibleIds) = config.visibleOrderedBusinessTaskIds().partition {
            it in OverlayConfigStore.manualIds && !config.isTaskChecked(it) && it != config.selectedTaskId
        }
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
            clipChildren = false
            clipToPadding = false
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

        if (visibleIds.isEmpty() && manual.isEmpty()) {
            listHost.addView(
                OverlayWidgets.makeNote(context, "所有任务均已隐藏，点击下方「+ 添加任务」即可恢复。"),
                OverlayWidgets.vMargin(context, topDp = 4f, bottomDp = 6f),
            )
        }

        if (manual.isNotEmpty()) {
            listHost.addView(OverlayWidgets.makeButton(
                context, if (manualExpanded) "收起自定义活动 ▴" else "更多 / 自定义非常驻活动 ▾",
                OverlayTheme.BG_WELL, OverlayTheme.BTN_SECONDARY_PRESSED, OverlayTheme.ACCENT_SKY,
            ) {
                manualExpanded = !manualExpanded
                onSelectionOrListChanged()
            }, OverlayWidgets.vMargin(context, topDp = 4f, bottomDp = 4f))
            if (manualExpanded) for (id in manual) {
                listHost.addView(OverlayWidgets.makeButton(
                    context, "+ " + config.displayTitleFor(id), OverlayTheme.BG_CARD,
                    OverlayTheme.BTN_SECONDARY_PRESSED, OverlayTheme.TEXT_PRIMARY,
                ) {
                    config.selectedTaskId = id
                    config.setTaskChecked(id, true)
                    onSelectionOrListChanged()
                    actions.onConfigMutated()
                }, OverlayWidgets.vMargin(context, bottomDp = 4f))
            }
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
        val badge = stats.taskBadgeFor(OverlayConfigStore.storageId(taskId))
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
                    sequenceBadges[taskId] = this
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
        carLabel(taskId)?.let { label ->
            val chip = TextView(context).apply {
                text = label
                textSize = 12f
                gravity = Gravity.CENTER
                minimumHeight = OverlayTheme.dp(context, 32f)
                setTypeface(typeface, android.graphics.Typeface.BOLD)
                setTextColor(OverlayTheme.color(OverlayTheme.ACCENT_SKY))
                background = OverlayTheme.roundedBg(context, OverlayTheme.ACCENT_SKY_SOFT, 16f)
                setOnClickListener { openCars(taskId) }
            }
            carChips[taskId] = chip
            col.addView(chip, OverlayWidgets.vMargin(context, topDp = 3f))
        }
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
        var latestRawY = 0f
        var startScrollY = 0
        var from = -1
        var currentTargetIdx = -1
        var rows = emptyList<TaskOrderPhysics.Row>()
        var tracking = false
        val location = IntArray(2)
        val band = OverlayTheme.dp(context, 4f).toFloat()
        val edge = OverlayTheme.dp(context, 36f).toFloat()
        val speed = OverlayTheme.dp(context, 10f)
        val easing = FastOutSlowInInterpolator()
        val previousBackground = row.background

        fun move() {
            val origin = rows[from]
            val dy = TaskOrderPhysics.clampedDy(origin, rowsHolder.height, latestRawY - startRawY,
                parentScroll.scrollY - startScrollY)
            row.translationY = dy
            val next = TaskOrderPhysics.target(rows, from, currentTargetIdx, dy, band)
            if (next == currentTargetIdx) return
            fun shift(i: Int, target: Int) = TaskOrderPhysics.neighbourShift(i, from, target, origin.stride)
            for (i in rowViews.indices) {
                val offset = shift(i, next)
                if (offset == shift(i, currentTargetIdx)) continue
                rowViews[i].animate().translationY(offset.toFloat()).setDuration(140L).setInterpolator(easing).start()
            }
            currentTargetIdx = next
            var number = 0
            for (id in TaskOrderPhysics.moveItem(activeOrder, from, next)) {
                sequenceBadges[id]?.let { badge ->
                    val label = (++number).toString()
                    if (badge.text != label) badge.text = label
                }
            }
        }

        val frame = object : Runnable {
            override fun run() {
                if (!tracking || !row.isAttachedToWindow) return
                parentScroll.getLocationOnScreen(location)
                val y = latestRawY - location[1]
                val zone = minOf(edge, parentScroll.height / 2f).coerceAtLeast(1f)
                val distance = when {
                    y < zone -> y - zone
                    y > parentScroll.height - zone -> y - parentScroll.height + zone
                    else -> 0f
                }
                if (distance != 0f) {
                    val step = (speed * (distance / zone).coerceIn(-1f, 1f)).roundToInt()
                    parentScroll.scrollBy(0, if (step != 0) step else if (distance < 0) -1 else 1)
                }
                move()
                parentScroll.postOnAnimation(this)
            }
        }

        handle.setOnTouchListener { _, event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    if (dragActive || rowViews.size <= 1) return@setOnTouchListener false
                    from = activeOrder.indexOf(taskId)
                    currentTargetIdx = from
                    startRawY = event.rawY
                    latestRawY = startRawY
                    startScrollY = parentScroll.scrollY
                    rows = rowViews.mapIndexed { i, v ->
                        v.animate().cancel()
                        v.translationY = 0f
                        val margins = v.layoutParams as LinearLayout.LayoutParams
                        val stride = rowViews.getOrNull(i + 1)?.let { it.top - v.top }
                            ?: (v.height + margins.topMargin + margins.bottomMargin)
                        TaskOrderPhysics.Row(v.top, v.bottom, stride)
                    }
                    dragActive = true
                    tracking = true
                    parentScroll.requestDisallowInterceptTouchEvent(true)
                    row.translationZ = OverlayTheme.dp(context, 8f).toFloat()
                    row.background = OverlayTheme.roundedBg(context, OverlayTheme.BG_CARD_SELECTED,
                        10f, OverlayTheme.ACCENT_SKY, 1.5f)
                    parentScroll.postOnAnimation(frame)
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    latestRawY = event.rawY
                    tracking
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    if (!tracking) return@setOnTouchListener false
                    tracking = false
                    parentScroll.removeCallbacks(frame)
                    parentScroll.requestDisallowInterceptTouchEvent(false)
                    if (event.actionMasked == MotionEvent.ACTION_UP) latestRawY = event.rawY
                    move()
                    val settleDy = TaskOrderPhysics.settleDy(rows, from, currentTargetIdx)
                    row.animate().translationY(settleDy).translationZ(0f).setDuration(130L)
                        .setInterpolator(easing).withEndAction {
                            dragActive = false
                            row.background = previousBackground
                            if (currentTargetIdx != from && rowsHolder.isAttachedToWindow) {
                                val moved = TaskOrderPhysics.moveItem(activeOrder, from, currentTargetIdx)
                                config.setBusinessTaskOrder(moved + config.hiddenOrderedBusinessTaskIds())
                                onSelectionOrListChanged()
                                actions.onConfigMutated()
                            }
                        }.start()
                    true
                }
                else -> tracking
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
