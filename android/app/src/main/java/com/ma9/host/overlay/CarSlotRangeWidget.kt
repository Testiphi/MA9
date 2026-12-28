package com.ma9.host.overlay

import android.annotation.SuppressLint
import android.text.InputFilter
import android.view.MotionEvent
import android.view.View
import android.widget.EditText
import android.widget.LinearLayout
import androidx.core.widget.doAfterTextChanged
import com.ma9.host.runtime.CarSlotRangeParser

/**
 * Compact reusable car-slot range input (`1-20` or `1-5, 7, 10-12`) with instant grey parsed preview.
 * Extracted into its own tiny widget file so `OverlayConsoleTabs.kt` stays lean.
 */
@SuppressLint("ClickableViewAccessibility")
internal fun addCarSlotSpecInput(
    host: LinearLayout,
    label: String,
    initialSpec: String,
    setImeFocusable: (Boolean, View?) -> Unit,
    onChanged: (String) -> Unit,
    emptyHint: String = CarSlotRangeParser.DEFAULT_EMPTY_HINT,
    maxSlot: Int = CarSlotRangeParser.DEFAULT_MAX_TOTAL,
) {
    val context = host.context
    host.addView(OverlayWidgets.makeFieldLabel(context, label))
    val initialParsed = CarSlotRangeParser.parse(initialSpec, maxSlot = maxSlot, emptyHint = emptyHint)
    val tvPreview = OverlayWidgets.makeNote(context, initialParsed.summaryZh, OverlayTheme.TEXT_MUTED)
    val input = EditText(context).apply {
        isSingleLine = true
        textSize = 11.5f
        hint = "例如 1-20 或 1-5, 7, 10-12（留空自动）"
        filters = arrayOf(InputFilter.LengthFilter(160))
        setText(initialSpec)
        setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
        setHintTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
        background = OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 8f, OverlayTheme.BORDER_CARD, 1f)
        val hp = OverlayTheme.dp(context, 9f)
        val vp = OverlayTheme.dp(context, 6f)
        setPadding(hp, vp, hp, vp)
        setOnTouchListener { v, ev ->
            if (ev.action == MotionEvent.ACTION_UP) setImeFocusable(true, v)
            false
        }
        doAfterTextChanged { editable ->
            val raw = editable?.toString().orEmpty()
            val parsed = CarSlotRangeParser.parse(raw, maxSlot = maxSlot, emptyHint = emptyHint)
            tvPreview.text = parsed.summaryZh
            onChanged(raw.trim())
        }
    }
    host.addView(input, OverlayWidgets.vMargin(context, topDp = 3f))
    host.addView(tvPreview, OverlayWidgets.vMargin(context, topDp = 3f, bottomDp = 4f))
}
