package com.ma9.host.overlay

import android.content.Context
import android.content.res.ColorStateList
import android.content.res.Configuration
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorFilter
import android.graphics.Paint
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.RectF
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.StateListDrawable
import android.util.TypedValue
import kotlin.math.cos
import kotlin.math.min
import kotlin.math.sin

/**
 * Solid layered dual-theme (晴空浅色 Light / 静谧深灰 Dark / Follow-System) visual tokens
 * and crisp DPI-independent vector icons for the MA9 Android host & floating console.
 */
internal object OverlayTheme {
    @Volatile
    var isLight: Boolean = false
        private set

    fun resolveIsLight(context: Context, mode: String = OverlayPrefs(context).themeMode): Boolean =
        when (mode) {
            OverlayPrefs.THEME_LIGHT -> true
            OverlayPrefs.THEME_DARK -> false
            else -> {
                val mask = context.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK
                mask != Configuration.UI_MODE_NIGHT_YES
            }
        }

    fun sync(context: Context): Boolean {
        val next = resolveIsLight(context)
        val changed = next != isLight
        isLight = next
        return changed
    }

    // Surfaces (solid layered surfaces, crisp 1px borders, zero neon glow)
    val BG_CONSOLE: String get() = if (isLight) "#F7F4F6F9" else "#F514181F"
    val BG_HEADER: String get() = if (isLight) "#FFFFFFFF" else "#FF181C22"
    val BG_RAIL: String get() = if (isLight) "#FFEEF2F6" else "#FF14181D"
    val BG_CARD: String get() = if (isLight) "#FFFFFFFF" else "#FF1B2028"
    val BG_CARD_ELEVATED: String get() = if (isLight) "#FFF7F9FC" else "#FF222832"
    val BG_CARD_SELECTED: String get() = if (isLight) "#FFE6F2FC" else "#FF1A2B3F"
    val BG_WELL: String get() = if (isLight) "#FFEEF2F6" else "#FF111418"
    val BG_PILL: String get() = if (isLight) "#F2FFFFFF" else "#EE161B22"
    val BG_BALL: String get() = if (isLight) "#F0FFFFFF" else "#EC161B22"

    // Borders
    val BORDER_SUBTLE: String get() = if (isLight) "#FFDCE3EC" else "#FF2B333E"
    val BORDER_CARD: String get() = if (isLight) "#FFC5D0DE" else "#FF333D4B"
    val BORDER_PILL: String get() = if (isLight) "#FFB8C5D6" else "#FF3D4A5C"
    val BORDER_ACTIVE: String get() = if (isLight) "#FF0F6CBD" else "#FF3898EC"

    // Typography
    val TEXT_PRIMARY: String get() = if (isLight) "#FF111827" else "#FFEDF2F7"
    val TEXT_SECONDARY: String get() = if (isLight) "#FF334155" else "#FFC6D0DC"
    val TEXT_MUTED: String get() = if (isLight) "#FF64748B" else "#FF8B98A9"
    val TEXT_DIM: String get() = if (isLight) "#FF7B8A9E" else "#FF677487"

    // Accents & semantic states (MA9 bay-blue & emerald)
    val ACCENT_PRIMARY: String get() = if (isLight) "#FF0F6CBD" else "#FF1B74C4"
    val ACCENT_PRIMARY_PRESSED: String get() = if (isLight) "#FF0C5696" else "#FF155D9E"
    val ACCENT_SKY: String get() = if (isLight) "#FF0C5696" else "#FF5CB0F8"
    val ACCENT_SKY_SOFT: String get() = if (isLight) "#FFE6F2FC" else "#FF172A3D"

    val STATE_RUNNING: String get() = if (isLight) "#FF0D9468" else "#FF10B981"
    val STATE_RUNNING_SOFT: String get() = if (isLight) "#FFECFDF5" else "#FF102820"
    val STATE_RUNNING_TEXT: String get() = if (isLight) "#FF065F46" else "#FF6EE7B7"

    val STATE_PAUSED: String get() = if (isLight) "#FFD97706" else "#FFF59E0B"
    val STATE_PAUSED_SOFT: String get() = if (isLight) "#FFFFFBEB" else "#FF2B2110"
    val STATE_PAUSED_TEXT: String get() = if (isLight) "#FF92400E" else "#FFFCD34D"

    val STATE_STOPPED: String get() = if (isLight) "#FFDC2626" else "#FFEF4444"
    val STATE_STOPPED_PRESSED: String get() = if (isLight) "#FFB91C1C" else "#FFDC2626"
    val STATE_STOPPED_SOFT: String get() = if (isLight) "#FFFEF2F2" else "#FF2C1519"
    val STATE_STOPPED_TEXT: String get() = if (isLight) "#FF991B1B" else "#FFFCA5A5"

    val STATE_IDLE: String get() = if (isLight) "#FF64748B" else "#FF94A3B8"
    val STATE_IDLE_SOFT: String get() = if (isLight) "#FFEEF2F6" else "#FF1F242C"

    val BTN_SECONDARY: String get() = if (isLight) "#FFE8EEF5" else "#FF212730"
    val BTN_SECONDARY_PRESSED: String get() = if (isLight) "#FFD7E1EC" else "#FF2C3440"

    fun color(hex: String): Int = Color.parseColor(hex)

    fun dp(context: Context, value: Float): Int =
        TypedValue.applyDimension(
            TypedValue.COMPLEX_UNIT_DIP,
            value,
            context.resources.displayMetrics,
        ).toInt()

    fun dpF(context: Context, value: Float): Float =
        TypedValue.applyDimension(
            TypedValue.COMPLEX_UNIT_DIP,
            value,
            context.resources.displayMetrics,
        )

    fun roundedBg(
        context: Context,
        fillHex: String,
        radiusDp: Float,
        strokeHex: String? = null,
        strokeDp: Float = 0f,
    ): GradientDrawable = GradientDrawable().apply {
        shape = GradientDrawable.RECTANGLE
        cornerRadius = dpF(context, radiusDp)
        setColor(color(fillHex))
        if (strokeHex != null && strokeDp > 0f) {
            setStroke(dp(context, strokeDp).coerceAtLeast(1), color(strokeHex))
        }
    }

    fun circleBg(
        context: Context,
        fillHex: String,
        strokeHex: String? = null,
        strokeDp: Float = 0f,
    ): GradientDrawable = GradientDrawable().apply {
        shape = GradientDrawable.OVAL
        setColor(color(fillHex))
        if (strokeHex != null && strokeDp > 0f) {
            setStroke(dp(context, strokeDp).coerceAtLeast(1), color(strokeHex))
        }
    }

    fun roundedTopBg(context: Context, fillHex: String, radiusDp: Float): GradientDrawable =
        GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            val r = dpF(context, radiusDp)
            cornerRadii = floatArrayOf(r, r, r, r, 0f, 0f, 0f, 0f)
            setColor(color(fillHex))
        }

    fun roundedBottomBg(context: Context, fillHex: String, radiusDp: Float): GradientDrawable =
        GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            val r = dpF(context, radiusDp)
            cornerRadii = floatArrayOf(0f, 0f, 0f, 0f, r, r, r, r)
            setColor(color(fillHex))
        }

    fun pressableBg(
        context: Context,
        normalHex: String,
        pressedHex: String,
        radiusDp: Float,
        strokeHex: String? = null,
        strokeDp: Float = 0f,
    ): StateListDrawable = StateListDrawable().apply {
        addState(
            intArrayOf(android.R.attr.state_pressed),
            roundedBg(context, pressedHex, radiusDp, strokeHex, strokeDp),
        )
        addState(
            intArrayOf(),
            roundedBg(context, normalHex, radiusDp, strokeHex, strokeDp),
        )
    }

    fun colorStateList(hex: String): ColorStateList = ColorStateList.valueOf(color(hex))
}

internal enum class OverlayIcon {
    TASKS,
    STATS,
    LOGS,
    TOOLS,
    SETTINGS,
    MENU,
    PLAY,
    PAUSE,
    STOP,
    RESTART,
    COLLAPSE_DOWN,
    TO_BALL,
    CHECK,
    LOCK,
    COPY,
    TRASH,
    EXPORT,
    IMPORT,
    BATTERY,
    SUN,
    BELL,
    CAMERA,
    TIMER,
    SHIELD,
    CHEVRON_RIGHT,
    CHEVRON_DOWN,
    WARNING,
    RESET_POS,
}

/**
 * Lightweight vector glyph Drawable rendered on Canvas with crisp 1.8dp stroke geometry.
 */
internal class VectorGlyphDrawable(
    private val context: Context,
    private val glyph: OverlayIcon,
    tintHex: String,
    private val sizeDp: Float = 16f,
    private val strokeDp: Float = 1.75f,
) : Drawable() {

    private var tintColor: Int = OverlayTheme.color(tintHex)

    private val strokePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
        strokeJoin = Paint.Join.ROUND
        color = tintColor
    }

    private val fillPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = tintColor
    }

    fun setTintHex(hex: String) {
        tintColor = OverlayTheme.color(hex)
        strokePaint.color = tintColor
        fillPaint.color = tintColor
        invalidateSelf()
    }

    override fun getIntrinsicWidth(): Int = OverlayTheme.dp(context, sizeDp)

    override fun getIntrinsicHeight(): Int = OverlayTheme.dp(context, sizeDp)

    override fun draw(canvas: Canvas) {
        val b = bounds
        val size = min(b.width(), b.height()).toFloat()
        if (size <= 0f) return
        val cx = b.exactCenterX()
        val cy = b.exactCenterY()
        val s = size / 24f

        strokePaint.strokeWidth = OverlayTheme.dpF(context, strokeDp).coerceAtLeast(size * 0.085f)
        strokePaint.color = tintColor
        fillPaint.color = tintColor

        canvas.save()
        canvas.translate(cx - 12f * s, cy - 12f * s)

        when (glyph) {
            OverlayIcon.TASKS -> {
                // Three checklist bars with check mark on top row
                val p = Path().apply {
                    moveTo(3.5f * s, 6.5f * s)
                    lineTo(5.2f * s, 8.2f * s)
                    lineTo(8.2f * s, 4.8f * s)
                }
                canvas.drawPath(p, strokePaint)
                canvas.drawLine(11f * s, 6.5f * s, 20.5f * s, 6.5f * s, strokePaint)
                canvas.drawCircle(5.5f * s, 12.5f * s, 1.3f * s, fillPaint)
                canvas.drawLine(11f * s, 12.5f * s, 20.5f * s, 12.5f * s, strokePaint)
                canvas.drawCircle(5.5f * s, 18.5f * s, 1.3f * s, fillPaint)
                canvas.drawLine(11f * s, 18.5f * s, 18f * s, 18.5f * s, strokePaint)
            }

            OverlayIcon.STATS -> {
                // Bar chart with baseline
                canvas.drawLine(3.5f * s, 19.5f * s, 20.5f * s, 19.5f * s, strokePaint)
                canvas.drawLine(7f * s, 19.5f * s, 7f * s, 12.5f * s, strokePaint)
                canvas.drawLine(12f * s, 19.5f * s, 12f * s, 6.5f * s, strokePaint)
                canvas.drawLine(17f * s, 19.5f * s, 17f * s, 10f * s, strokePaint)
            }

            OverlayIcon.LOGS -> {
                // Terminal prompt inside rounded frame
                canvas.drawRoundRect(
                    RectF(3f * s, 4.5f * s, 21f * s, 19.5f * s),
                    3f * s,
                    3f * s,
                    strokePaint,
                )
                val p = Path().apply {
                    moveTo(7f * s, 9.5f * s)
                    lineTo(10f * s, 12f * s)
                    lineTo(7f * s, 14.5f * s)
                }
                canvas.drawPath(p, strokePaint)
                canvas.drawLine(12.5f * s, 14.5f * s, 17f * s, 14.5f * s, strokePaint)
            }

            OverlayIcon.TOOLS -> {
                // Sliders / tuning tool glyph
                canvas.drawLine(4f * s, 7f * s, 20f * s, 7f * s, strokePaint)
                canvas.drawLine(4f * s, 12f * s, 20f * s, 12f * s, strokePaint)
                canvas.drawLine(4f * s, 17f * s, 20f * s, 17f * s, strokePaint)
                canvas.drawCircle(9f * s, 7f * s, 2.1f * s, fillPaint)
                canvas.drawCircle(15.5f * s, 12f * s, 2.1f * s, fillPaint)
                canvas.drawCircle(10.5f * s, 17f * s, 2.1f * s, fillPaint)
            }

            OverlayIcon.SETTINGS -> {
                // Clean gear ring + 6 spokes
                canvas.drawCircle(12f * s, 12f * s, 3.6f * s, strokePaint)
                for (i in 0 until 6) {
                    val rad = Math.toRadians(i * 60.0)
                    val x1 = (12.0 + cos(rad) * 6.4).toFloat() * s
                    val y1 = (12.0 + sin(rad) * 6.4).toFloat() * s
                    val x2 = (12.0 + cos(rad) * 9.0).toFloat() * s
                    val y2 = (12.0 + sin(rad) * 9.0).toFloat() * s
                    canvas.drawLine(x1, y1, x2, y2, strokePaint)
                }
                canvas.drawCircle(12f * s, 12f * s, 6.6f * s, strokePaint)
            }

            OverlayIcon.MENU -> {
                canvas.drawLine(4f * s, 7f * s, 20f * s, 7f * s, strokePaint)
                canvas.drawLine(4f * s, 12f * s, 20f * s, 12f * s, strokePaint)
                canvas.drawLine(4f * s, 17f * s, 15.5f * s, 17f * s, strokePaint)
            }

            OverlayIcon.PLAY -> {
                val p = Path().apply {
                    moveTo(7.5f * s, 5.2f * s)
                    lineTo(19f * s, 12f * s)
                    lineTo(7.5f * s, 18.8f * s)
                    close()
                }
                canvas.drawPath(p, fillPaint)
            }

            OverlayIcon.PAUSE -> {
                canvas.drawRoundRect(RectF(6.5f * s, 5.5f * s, 10f * s, 18.5f * s), 1.2f * s, 1.2f * s, fillPaint)
                canvas.drawRoundRect(RectF(14f * s, 5.5f * s, 17.5f * s, 18.5f * s), 1.2f * s, 1.2f * s, fillPaint)
            }

            OverlayIcon.STOP -> {
                canvas.drawRoundRect(RectF(6f * s, 6f * s, 18f * s, 18f * s), 2.2f * s, 2.2f * s, fillPaint)
            }

            OverlayIcon.RESTART -> {
                canvas.drawArc(RectF(5f * s, 5f * s, 19f * s, 19f * s), 35f, 290f, false, strokePaint)
                val p = Path().apply {
                    moveTo(15.2f * s, 5.2f * s)
                    lineTo(19.5f * s, 5.5f * s)
                    lineTo(18.5f * s, 9.8f * s)
                }
                canvas.drawPath(p, strokePaint)
            }

            OverlayIcon.COLLAPSE_DOWN -> {
                canvas.drawLine(5.5f * s, 12f * s, 18.5f * s, 12f * s, strokePaint)
            }

            OverlayIcon.TO_BALL -> {
                // Double left chevron representing minimize-to-dock-ball
                val p = Path().apply {
                    moveTo(11.5f * s, 7f * s)
                    lineTo(6.5f * s, 12f * s)
                    lineTo(11.5f * s, 17f * s)
                    moveTo(17.5f * s, 7f * s)
                    lineTo(12.5f * s, 12f * s)
                    lineTo(17.5f * s, 17f * s)
                }
                canvas.drawPath(p, strokePaint)
            }

            OverlayIcon.CHECK -> {
                val p = Path().apply {
                    moveTo(5.2f * s, 12.5f * s)
                    lineTo(10f * s, 17.2f * s)
                    lineTo(19f * s, 7.2f * s)
                }
                canvas.drawPath(p, strokePaint)
            }

            OverlayIcon.LOCK -> {
                canvas.drawRoundRect(RectF(5.5f * s, 11f * s, 18.5f * s, 20f * s), 2.5f * s, 2.5f * s, strokePaint)
                canvas.drawArc(RectF(8f * s, 4.5f * s, 16f * s, 12.5f * s), 180f, 180f, false, strokePaint)
            }

            OverlayIcon.COPY -> {
                canvas.drawRoundRect(RectF(8.5f * s, 8.5f * s, 19.5f * s, 19.5f * s), 2f * s, 2f * s, strokePaint)
                val p = Path().apply {
                    moveTo(15.5f * s, 8.5f * s)
                    lineTo(15.5f * s, 5.5f * s)
                    lineTo(5.5f * s, 5.5f * s)
                    lineTo(5.5f * s, 15.5f * s)
                    lineTo(8.5f * s, 15.5f * s)
                }
                canvas.drawPath(p, strokePaint)
            }

            OverlayIcon.TRASH -> {
                canvas.drawLine(4.5f * s, 7f * s, 19.5f * s, 7f * s, strokePaint)
                canvas.drawLine(9.5f * s, 4.5f * s, 14.5f * s, 4.5f * s, strokePaint)
                canvas.drawRoundRect(RectF(6.5f * s, 7f * s, 17.5f * s, 19.5f * s), 2f * s, 2f * s, strokePaint)
                canvas.drawLine(10f * s, 11f * s, 10f * s, 16f * s, strokePaint)
                canvas.drawLine(14f * s, 11f * s, 14f * s, 16f * s, strokePaint)
            }

            OverlayIcon.EXPORT -> {
                canvas.drawLine(12f * s, 15f * s, 12f * s, 4.5f * s, strokePaint)
                val p = Path().apply {
                    moveTo(8f * s, 8.5f * s)
                    lineTo(12f * s, 4.5f * s)
                    lineTo(16f * s, 8.5f * s)
                    moveTo(5f * s, 14.5f * s)
                    lineTo(5f * s, 19f * s)
                    lineTo(19f * s, 19f * s)
                    lineTo(19f * s, 14.5f * s)
                }
                canvas.drawPath(p, strokePaint)
            }

            OverlayIcon.IMPORT -> {
                canvas.drawLine(12f * s, 4.5f * s, 12f * s, 15f * s, strokePaint)
                val p = Path().apply {
                    moveTo(8f * s, 11f * s)
                    lineTo(12f * s, 15f * s)
                    lineTo(16f * s, 11f * s)
                    moveTo(5f * s, 14.5f * s)
                    lineTo(5f * s, 19f * s)
                    lineTo(19f * s, 19f * s)
                    lineTo(19f * s, 14.5f * s)
                }
                canvas.drawPath(p, strokePaint)
            }

            OverlayIcon.BATTERY -> {
                canvas.drawRoundRect(RectF(3.5f * s, 7.5f * s, 18.5f * s, 16.5f * s), 2f * s, 2f * s, strokePaint)
                canvas.drawLine(20.5f * s, 10.5f * s, 20.5f * s, 13.5f * s, strokePaint)
                canvas.drawRoundRect(RectF(6.2f * s, 10f * s, 12.5f * s, 14f * s), 1f * s, 1f * s, fillPaint)
            }

            OverlayIcon.SUN -> {
                canvas.drawCircle(12f * s, 12f * s, 4f * s, strokePaint)
                for (i in 0 until 8) {
                    val rad = Math.toRadians(i * 45.0)
                    val x1 = (12.0 + cos(rad) * 6.8).toFloat() * s
                    val y1 = (12.0 + sin(rad) * 6.8).toFloat() * s
                    val x2 = (12.0 + cos(rad) * 9.0).toFloat() * s
                    val y2 = (12.0 + sin(rad) * 9.0).toFloat() * s
                    canvas.drawLine(x1, y1, x2, y2, strokePaint)
                }
            }

            OverlayIcon.BELL -> {
                val p = Path().apply {
                    moveTo(6f * s, 16f * s)
                    lineTo(18f * s, 16f * s)
                    moveTo(7.5f * s, 16f * s)
                    lineTo(7.5f * s, 10.5f * s)
                    arcTo(RectF(7.5f * s, 5f * s, 16.5f * s, 14f * s), 180f, 180f, false)
                    lineTo(16.5f * s, 16f * s)
                }
                canvas.drawPath(p, strokePaint)
                canvas.drawCircle(12f * s, 19f * s, 1.4f * s, fillPaint)
            }

            OverlayIcon.CAMERA -> {
                canvas.drawRoundRect(RectF(3.5f * s, 7f * s, 20.5f * s, 18.5f * s), 2.5f * s, 2.5f * s, strokePaint)
                canvas.drawCircle(12f * s, 12.8f * s, 3.1f * s, strokePaint)
                canvas.drawLine(8.5f * s, 5.2f * s, 15.5f * s, 5.2f * s, strokePaint)
            }

            OverlayIcon.TIMER -> {
                canvas.drawCircle(12f * s, 13f * s, 6.8f * s, strokePaint)
                canvas.drawLine(12f * s, 13f * s, 12f * s, 9.5f * s, strokePaint)
                canvas.drawLine(12f * s, 13f * s, 15f * s, 14.5f * s, strokePaint)
                canvas.drawLine(9.5f * s, 4f * s, 14.5f * s, 4f * s, strokePaint)
            }

            OverlayIcon.SHIELD -> {
                val p = Path().apply {
                    moveTo(12f * s, 4f * s)
                    lineTo(19f * s, 6.8f * s)
                    lineTo(19f * s, 12.2f * s)
                    quadTo(19f * s, 17.2f * s, 12f * s, 20f * s)
                    quadTo(5f * s, 17.2f * s, 5f * s, 12.2f * s)
                    lineTo(5f * s, 6.8f * s)
                    close()
                }
                canvas.drawPath(p, strokePaint)
            }

            OverlayIcon.CHEVRON_RIGHT -> {
                val p = Path().apply {
                    moveTo(9.5f * s, 6.5f * s)
                    lineTo(15f * s, 12f * s)
                    lineTo(9.5f * s, 17.5f * s)
                }
                canvas.drawPath(p, strokePaint)
            }

            OverlayIcon.CHEVRON_DOWN -> {
                val p = Path().apply {
                    moveTo(6.5f * s, 9.5f * s)
                    lineTo(12f * s, 15f * s)
                    lineTo(17.5f * s, 9.5f * s)
                }
                canvas.drawPath(p, strokePaint)
            }

            OverlayIcon.WARNING -> {
                val p = Path().apply {
                    moveTo(12f * s, 4.5f * s)
                    lineTo(20f * s, 18.8f * s)
                    lineTo(4f * s, 18.8f * s)
                    close()
                }
                canvas.drawPath(p, strokePaint)
                canvas.drawLine(12f * s, 9.8f * s, 12f * s, 13.8f * s, strokePaint)
                canvas.drawCircle(12f * s, 16.3f * s, 1.1f * s, fillPaint)
            }

            OverlayIcon.RESET_POS -> {
                canvas.drawCircle(12f * s, 12f * s, 4.2f * s, strokePaint)
                canvas.drawLine(12f * s, 3.5f * s, 12f * s, 6.2f * s, strokePaint)
                canvas.drawLine(12f * s, 17.8f * s, 12f * s, 20.5f * s, strokePaint)
                canvas.drawLine(3.5f * s, 12f * s, 6.2f * s, 12f * s, strokePaint)
                canvas.drawLine(17.8f * s, 12f * s, 20.5f * s, 12f * s, strokePaint)
            }
        }
        canvas.restore()
    }

    override fun setAlpha(alpha: Int) {
        strokePaint.alpha = alpha
        fillPaint.alpha = alpha
    }

    override fun setColorFilter(colorFilter: ColorFilter?) {
        strokePaint.colorFilter = colorFilter
        fillPaint.colorFilter = colorFilter
    }

    @Deprecated("Deprecated in Java")
    override fun getOpacity(): Int = PixelFormat.TRANSLUCENT
}
