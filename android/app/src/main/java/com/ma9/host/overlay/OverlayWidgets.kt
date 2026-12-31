package com.ma9.host.overlay

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.graphics.Typeface
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.HorizontalScrollView
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView

/**
 * Modern MFA / SukiUI-inspired reusable Android View widgets for the floating console:
 * crisp vector buttons, custom pill toggle switches, segmented controls, and metric cards.
 */
internal object OverlayWidgets {

    class ToggleSwitchView(context: Context, initialChecked: Boolean = false) : View(context) {
        var checked: Boolean = initialChecked
            set(value) {
                if (field != value) {
                    field = value
                    invalidate()
                }
            }

        private val trackPaint = Paint(Paint.ANTI_ALIAS_FLAG)
        private val strokePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.STROKE
            strokeWidth = OverlayTheme.dpF(context, 1f)
        }
        private val thumbPaint = Paint(Paint.ANTI_ALIAS_FLAG)
        private val trackRect = RectF()

        override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
            setMeasuredDimension(OverlayTheme.dp(context, 40f), OverlayTheme.dp(context, 22f))
        }

        override fun onDraw(canvas: Canvas) {
            val w = width.toFloat()
            val h = height.toFloat()
            val pad = OverlayTheme.dpF(context, 1f)
            trackRect.set(pad, pad, w - pad, h - pad)
            val radius = (h - pad * 2f) / 2f

            trackPaint.color = OverlayTheme.color(
                if (checked) OverlayTheme.ACCENT_PRIMARY else OverlayTheme.BTN_SECONDARY,
            )
            strokePaint.color = OverlayTheme.color(
                if (checked) OverlayTheme.ACCENT_SKY else OverlayTheme.BORDER_PILL,
            )
            canvas.drawRoundRect(trackRect, radius, radius, trackPaint)
            canvas.drawRoundRect(trackRect, radius, radius, strokePaint)

            val thumbR = (h / 2f) - OverlayTheme.dpF(context, 3.2f)
            val cx = if (checked) w - h / 2f else h / 2f
            val cy = h / 2f
            thumbPaint.color = OverlayTheme.color(if (checked) "#FFFFFFFF" else OverlayTheme.TEXT_MUTED)
            canvas.drawCircle(cx, cy, thumbR, thumbPaint)
        }
    }

    fun makeIconView(
        context: Context,
        glyph: OverlayIcon,
        tintHex: String,
        sizeDp: Float = 15f,
        strokeDp: Float = 1.75f,
    ): ImageView = ImageView(context).apply {
        val px = OverlayTheme.dp(context, sizeDp)
        layoutParams = LinearLayout.LayoutParams(px, px)
        scaleType = ImageView.ScaleType.CENTER_INSIDE
        setImageDrawable(VectorGlyphDrawable(context, glyph, tintHex, sizeDp, strokeDp))
    }

    /** For action groups inside a vertical scroll view. Remeasure after rotation or a font change. */
    fun actionRow(context: Context): LinearLayout = object : LinearLayout(context) {
        override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
            val gap = OverlayTheme.dp(context, 6f)
            val buttons = (0 until childCount).map { getChildAt(it) }.filter { it.visibility != GONE }
            val widths = buttons.map {
                it.measure(MeasureSpec.UNSPECIFIED, MeasureSpec.UNSPECIFIED)
                it.measuredWidth
            }
            val space = MeasureSpec.getSize(widthMeasureSpec) - paddingLeft - paddingRight
            val stack = MeasureSpec.getMode(widthMeasureSpec) != MeasureSpec.UNSPECIFIED &&
                OverlayDisplayGeometry.stackButtons(space, widths, gap)
            orientation = if (stack) VERTICAL else HORIZONTAL
            buttons.forEachIndexed { index, button ->
                val lp = button.layoutParams as LinearLayout.LayoutParams
                lp.width = if (stack) LayoutParams.MATCH_PARENT else LayoutParams.WRAP_CONTENT
                lp.marginStart = if (!stack && index > 0) gap else 0
                lp.topMargin = if (stack && index > 0) gap else 0
            }
            super.onMeasure(widthMeasureSpec, heightMeasureSpec)
        }
    }

    fun makeButton(
        context: Context,
        label: String,
        bgHex: String,
        pressedHex: String,
        fgHex: String = OverlayTheme.TEXT_PRIMARY,
        icon: OverlayIcon? = null,
        heightDp: Float = 34f,
        hPadDp: Float = 12f,
        radiusDp: Float = 9f,
        strokeHex: String? = null,
        strokeDp: Float = 0f,
        textSizeSp: Float = 12f,
        onClick: () -> Unit,
    ): LinearLayout {
        val row = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT,
            )
            isClickable = true
            isFocusable = false
            minimumHeight = OverlayTheme.dp(context, heightDp)
            background = OverlayTheme.pressableBg(context, bgHex, pressedHex, radiusDp, strokeHex, strokeDp)
            setPadding(
                OverlayTheme.dp(context, hPadDp),
                OverlayTheme.dp(context, 4f),
                OverlayTheme.dp(context, hPadDp),
                OverlayTheme.dp(context, 4f),
            )
            setOnClickListener { onClick() }
        }
        if (icon != null) {
            row.addView(
                makeIconView(context, icon, fgHex, sizeDp = 13.5f, strokeDp = 1.8f).apply {
                    val lp = layoutParams as LinearLayout.LayoutParams
                    if (label.isNotEmpty()) lp.marginEnd = OverlayTheme.dp(context, 5f)
                },
            )
        }
        if (label.isNotEmpty()) {
            val tv = TextView(context).apply {
                text = label
                textSize = textSizeSp
                setTextColor(OverlayTheme.color(fgHex))
                setTypeface(null, Typeface.BOLD)
                gravity = Gravity.CENTER
                isSingleLine = false
            }
            row.addView(tv)
        }
        return row
    }

    fun makeIconButton(
        context: Context,
        icon: OverlayIcon,
        tintHex: String = OverlayTheme.TEXT_SECONDARY,
        bgHex: String = OverlayTheme.BTN_SECONDARY,
        pressedHex: String = OverlayTheme.BTN_SECONDARY_PRESSED,
        sizeDp: Float = 30f,
        iconSizeDp: Float = 14f,
        radiusDp: Float = 8f,
        strokeHex: String? = null,
        onClick: () -> Unit,
    ): LinearLayout = LinearLayout(context).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER
        isClickable = true
        val px = OverlayTheme.dp(context, sizeDp)
        layoutParams = LinearLayout.LayoutParams(px, px)
        background = OverlayTheme.pressableBg(
            context,
            bgHex,
            pressedHex,
            radiusDp,
            strokeHex,
            if (strokeHex != null) 1f else 0f,
        )
        addView(makeIconView(context, icon, tintHex, sizeDp = iconSizeDp))
        setOnClickListener { onClick() }
    }

    fun makeSectionHeader(context: Context, title: String, subtitle: String? = null): LinearLayout {
        val box = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, OverlayTheme.dp(context, 2f), 0, OverlayTheme.dp(context, 6f))
        }
        box.addView(
            TextView(context).apply {
                text = title
                textSize = 13.5f
                setTypeface(null, Typeface.BOLD)
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            },
        )
        if (!subtitle.isNullOrBlank()) {
            box.addView(
                TextView(context).apply {
                    text = subtitle
                    textSize = 11f
                    setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
                    setPadding(0, OverlayTheme.dp(context, 2f), 0, 0)
                },
            )
        }
        return box
    }

    fun makeFieldLabel(context: Context, textStr: String): TextView = TextView(context).apply {
        text = textStr
        textSize = 11f
        setTypeface(null, Typeface.BOLD)
        setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
        setPadding(0, OverlayTheme.dp(context, 8f), 0, OverlayTheme.dp(context, 5f))
    }

    fun makeNote(context: Context, textStr: String, colorHex: String = OverlayTheme.TEXT_MUTED): TextView =
        TextView(context).apply {
            text = textStr
            textSize = 11f
            setTextColor(OverlayTheme.color(colorHex))
            setLineSpacing(OverlayTheme.dpF(context, 2.5f), 1f)
            setPadding(0, OverlayTheme.dp(context, 4f), 0, OverlayTheme.dp(context, 4f))
        }

    fun addChoiceChip(row: LinearLayout, label: String, active: Boolean, weight: Float = 1f, click: () -> Unit) {
        val context = row.context
        val button = makeButton(context, label,
            if (active) OverlayTheme.ACCENT_PRIMARY else OverlayTheme.BTN_SECONDARY,
            OverlayTheme.ACCENT_PRIMARY_PRESSED,
            if (active) "#FFFFFFFF" else OverlayTheme.TEXT_SECONDARY,
            heightDp = 32f, hPadDp = 2f, radiusDp = 16f, textSizeSp = 11f, onClick = click)
        button.isSelected = active
        button.contentDescription = "$label，" + if (active) "已选中" else "未选中"
        row.addView(button, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, weight).apply {
            if (row.childCount > 0) marginStart = OverlayTheme.dp(context, 3f)
        })
    }

    fun makeSwitchRow(
        context: Context,
        title: String,
        subtitle: String? = null,
        checked: Boolean,
        onChange: (Boolean) -> Unit,
    ): LinearLayout {
        val toggle = ToggleSwitchView(context, checked)
        val row = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            isClickable = true
            minimumHeight = OverlayTheme.dp(context, 42f)
            background = OverlayTheme.pressableBg(
                context,
                OverlayTheme.BG_CARD,
                OverlayTheme.BG_CARD_ELEVATED,
                9f,
                OverlayTheme.BORDER_SUBTLE,
                1f,
            )
            setPadding(
                OverlayTheme.dp(context, 10f),
                OverlayTheme.dp(context, 7f),
                OverlayTheme.dp(context, 10f),
                OverlayTheme.dp(context, 7f),
            )
            setOnClickListener {
                val next = !toggle.checked
                toggle.checked = next
                onChange(next)
            }
        }
        val textCol = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                marginEnd = OverlayTheme.dp(context, 10f)
            }
        }
        textCol.addView(
            TextView(context).apply {
                text = title
                textSize = 12f
                setTypeface(null, Typeface.BOLD)
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            },
        )
        if (!subtitle.isNullOrBlank()) {
            textCol.addView(
                TextView(context).apply {
                    text = subtitle
                    textSize = 10.5f
                    setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
                    setPadding(0, OverlayTheme.dp(context, 1.5f), 0, 0)
                },
            )
        }
        row.addView(textCol)
        row.addView(toggle)
        return row
    }

    fun makeSegmentedControl(
        context: Context,
        options: List<Pair<String, String>>,
        selectedKey: String,
        onSelect: (String) -> Unit,
    ): HorizontalScrollView {
        val scroll = HorizontalScrollView(context).apply {
            isHorizontalScrollBarEnabled = false
        }
        val container = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = OverlayTheme.roundedBg(
                context,
                OverlayTheme.BG_WELL,
                10f,
                OverlayTheme.BORDER_SUBTLE,
                1f,
            )
            setPadding(
                OverlayTheme.dp(context, 3f),
                OverlayTheme.dp(context, 3f),
                OverlayTheme.dp(context, 3f),
                OverlayTheme.dp(context, 3f),
            )
        }
        for ((idx, pair) in options.withIndex()) {
            val (key, label) = pair
            val active = key == selectedKey
            val tab = TextView(context).apply {
                text = label
                textSize = 11.5f
                gravity = Gravity.CENTER
                minHeight = OverlayTheme.dp(context, 30f)
                setTypeface(null, if (active) Typeface.BOLD else Typeface.NORMAL)
                setTextColor(OverlayTheme.color(if (active) OverlayTheme.TEXT_PRIMARY else OverlayTheme.TEXT_MUTED))
                background = if (active) {
                    OverlayTheme.roundedBg(
                        context,
                        OverlayTheme.ACCENT_PRIMARY,
                        7.5f,
                        OverlayTheme.ACCENT_SKY,
                        1f,
                    )
                } else {
                    OverlayTheme.roundedBg(context, "#00000000", 7.5f)
                }
                setPadding(
                    OverlayTheme.dp(context, 11f),
                    OverlayTheme.dp(context, 5f),
                    OverlayTheme.dp(context, 11f),
                    OverlayTheme.dp(context, 5f),
                )
                setOnClickListener { onSelect(key) }
            }
            val lp = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply {
                if (idx > 0) marginStart = OverlayTheme.dp(context, 3f)
            }
            container.addView(tab, lp)
        }
        scroll.addView(container)
        return scroll
    }

    fun makeBanner(
        context: Context,
        icon: OverlayIcon,
        message: String,
        bgHex: String,
        fgHex: String,
        borderHex: String? = null,
    ): LinearLayout {
        val row = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = OverlayTheme.roundedBg(
                context,
                bgHex,
                9f,
                borderHex,
                if (borderHex != null) 1f else 0f,
            )
            setPadding(
                OverlayTheme.dp(context, 10f),
                OverlayTheme.dp(context, 8f),
                OverlayTheme.dp(context, 10f),
                OverlayTheme.dp(context, 8f),
            )
        }
        row.addView(
            makeIconView(context, icon, fgHex, sizeDp = 15f).apply {
                (layoutParams as LinearLayout.LayoutParams).marginEnd = OverlayTheme.dp(context, 8f)
            },
        )
        row.addView(
            TextView(context).apply {
                text = message
                textSize = 11f
                setTextColor(OverlayTheme.color(fgHex))
                setLineSpacing(OverlayTheme.dpF(context, 2f), 1f)
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            },
        )
        return row
    }

    fun makeMetricCard(
        context: Context,
        label: String,
        value: String,
        subLabel: String = "",
        accentHex: String = OverlayTheme.ACCENT_SKY,
    ): LinearLayout = LinearLayout(context).apply {
        orientation = LinearLayout.VERTICAL
        background = OverlayTheme.roundedBg(
            context,
            OverlayTheme.BG_CARD,
            10f,
            OverlayTheme.BORDER_SUBTLE,
            1f,
        )
        setPadding(
            OverlayTheme.dp(context, 10f),
            OverlayTheme.dp(context, 8f),
            OverlayTheme.dp(context, 10f),
            OverlayTheme.dp(context, 8f),
        )
        addView(
            TextView(context).apply {
                text = label
                textSize = 10.5f
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
                maxLines = 1
                ellipsize = TextUtils.TruncateAt.END
            },
        )
        addView(
            TextView(context).apply {
                text = value
                textSize = 16f
                setTypeface(null, Typeface.BOLD)
                setTextColor(OverlayTheme.color(accentHex))
                setPadding(0, OverlayTheme.dp(context, 2f), 0, 0)
                maxLines = 1
                ellipsize = TextUtils.TruncateAt.END
            },
        )
        if (subLabel.isNotEmpty()) {
            addView(
                TextView(context).apply {
                    text = subLabel
                    textSize = 10f
                    setTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
                    setPadding(0, OverlayTheme.dp(context, 2f), 0, 0)
                    maxLines = 1
                    ellipsize = TextUtils.TruncateAt.END
                },
            )
        }
    }

    fun makeCheckBoxBadge(
        context: Context,
        checked: Boolean,
        enabled: Boolean = true,
        onToggle: (() -> Unit)? = null,
    ): LinearLayout = LinearLayout(context).apply {
        gravity = Gravity.CENTER
        val boxPx = OverlayTheme.dp(context, 20f)
        layoutParams = LinearLayout.LayoutParams(boxPx, boxPx)
        background = when {
            !enabled -> OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 5.5f, OverlayTheme.BORDER_SUBTLE, 1f)
            checked -> OverlayTheme.roundedBg(context, OverlayTheme.ACCENT_PRIMARY, 5.5f, OverlayTheme.ACCENT_SKY, 1f)
            else -> OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 5.5f, OverlayTheme.BORDER_PILL, 1.2f)
        }
        if (!enabled) {
            addView(makeIconView(context, OverlayIcon.LOCK, OverlayTheme.TEXT_DIM, sizeDp = 11f, strokeDp = 1.6f))
        } else if (checked) {
            addView(makeIconView(context, OverlayIcon.CHECK, "#FFFFFFFF", sizeDp = 12f, strokeDp = 2.2f))
        }
        if (onToggle != null && enabled) {
            isClickable = true
            setOnClickListener { onToggle() }
        }
    }

    fun makePillTag(
        context: Context,
        textStr: String,
        bgHex: String,
        fgHex: String,
        borderHex: String? = null,
    ): TextView = TextView(context).apply {
        text = textStr
        textSize = 10f
        setTypeface(null, Typeface.BOLD)
        setTextColor(OverlayTheme.color(fgHex))
        gravity = Gravity.CENTER
        background = OverlayTheme.roundedBg(
            context,
            bgHex,
            10f,
            borderHex,
            if (borderHex != null) 1f else 0f,
        )
        setPadding(
            OverlayTheme.dp(context, 7f),
            OverlayTheme.dp(context, 2.5f),
            OverlayTheme.dp(context, 7f),
            OverlayTheme.dp(context, 2.5f),
        )
    }

    fun makeDivider(context: Context, horizontal: Boolean): View = View(context).apply {
        setBackgroundColor(OverlayTheme.color(OverlayTheme.BORDER_SUBTLE))
        layoutParams = if (horizontal) {
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, OverlayTheme.dp(context, 1f).coerceAtLeast(1))
        } else {
            LinearLayout.LayoutParams(OverlayTheme.dp(context, 1f).coerceAtLeast(1), LinearLayout.LayoutParams.MATCH_PARENT)
        }
    }

    fun hMargin(context: Context, startDp: Float = 0f, endDp: Float = 0f): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT,
            LinearLayout.LayoutParams.WRAP_CONTENT,
        ).apply {
            marginStart = OverlayTheme.dp(context, startDp)
            marginEnd = OverlayTheme.dp(context, endDp)
        }

    fun vMargin(context: Context, topDp: Float = 0f, bottomDp: Float = 0f): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT,
        ).apply {
            topMargin = OverlayTheme.dp(context, topDp)
            bottomMargin = OverlayTheme.dp(context, bottomDp)
        }
}

/**
 * Prevents Android 11/12 AOSP ViewGroup.removeAllViewsInLayout() NullPointerException:
 * if a child EditText holds focus during removeAllViews(), clearChildFocus() synchronously
 * fires OnFocusChangeListener and rootViewRequestFocus() -> ScrollView.addFocusables()
 * mid-loop while mChildren already contains null entries.
 */
internal fun ViewGroup.safeRemoveAllViews() {
    val prev = descendantFocusability
    descendantFocusability = ViewGroup.FOCUS_BLOCK_DESCENDANTS
    try {
        findFocus()?.let { focused ->
            focused.onFocusChangeListener = null
            focused.clearFocus()
        }
        removeAllViews()
    } finally {
        descendantFocusability = prev
    }
}
