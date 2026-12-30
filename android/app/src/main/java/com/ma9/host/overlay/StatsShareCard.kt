package com.ma9.host.overlay

import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Shader
import android.graphics.Typeface
import android.view.WindowManager
import android.widget.ImageView
import android.widget.Toast
import androidx.core.content.FileProvider
import com.ma9.host.BuildConfig
import org.json.JSONObject
import java.io.File
import java.util.Locale
import kotlin.math.roundToLong

/** Only scalar earnings cross this boundary. No raw history, session metadata or screenshots. */
internal data class RaceTotals(
    val rounds: Long, val earned: Long, val seconds: Double, val estimated: Boolean, val unknown: Long,
) {
    private fun amount(n: Long) = (if (estimated) "≈" else "") + String.format(Locale.US, "%,d", n)
    val coins get() = amount(earned)
    val rate get() = if (seconds > 0) amount((earned * 3600.0 / seconds).roundToLong()) + " /时" else "— /时"
    val duration get() = seconds.toLong().let { String.format(Locale.ROOT, "%02d:%02d:%02d", it / 3600, it / 60 % 60, it % 60) }
    val line get() = "$rounds 局 · $coins 金币" + if (unknown > 0) "（$unknown 局收益缺失）" else ""

    companion object {
        fun read(row: JSONObject) = RaceTotals(row.getLong("rounds"),
            row.getLong("coins") + row.optLong("estimated_coins"), row.getDouble("runtime_s"),
            row.optBoolean("est"), row.optLong("unknown_rounds"))
    }
}

internal object StatsShareCard {
    private val io by lazy { java.util.concurrent.Executors.newSingleThreadExecutor() }

    private fun draw(totals: RaceTotals): Bitmap {
        val card = Bitmap.createBitmap(1080, 1152, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(card)
        val ink = Paint(Paint.ANTI_ALIAS_FLAG)
        val mint = Color.rgb(98, 242, 200)
        val muted = Color.rgb(172, 197, 221)
        ink.shader = LinearGradient(0f, 0f, 1080f, 1152f,
            Color.rgb(15, 26, 54), Color.rgb(21, 65, 82), Shader.TileMode.CLAMP)
        canvas.drawPaint(ink)
        ink.shader = null
        ink.color = 0x1645F6CF
        for (i in 0..4) canvas.drawOval(550f+i*48, -220f, 1280f+i*48, 510f, ink)
        ink.color = 0x19FFFFFF
        canvas.drawRoundRect(68f, 466f, 1012f, 948f, 48f, 48f, ink)
        fun label(text: String, x: Float, y: Float, size: Float, color: Int, space: Float = 860f) {
            ink.typeface = if (size >= 48) Typeface.DEFAULT_BOLD else Typeface.DEFAULT
            ink.color = color
            ink.textSize = size
            if (ink.measureText(text) > space) ink.textSize *= space / ink.measureText(text)
            canvas.drawText(text, x, y, ink)
        }
        label("MA9   /   RACE REPORT", 88f, 112f, 39f, mint)
        label("累计完赛  ·  局", 88f, 234f, 40f, muted)
        label(totals.rounds.toString(), 78f, 397f, 164f, Color.WHITE)
        label("获得金币", 120f, 555f, 38f, muted)
        label(totals.coins, 116f, 672f, 102f, mint)
        label("平均时薪", 120f, 789f, 36f, muted)
        label("运行时长", 612f, 789f, 36f, muted)
        label(totals.rate, 120f, 875f, 62f, Color.WHITE, 450f)
        label(totals.duration, 612f, 875f, 62f, Color.WHITE, 350f)
        val notes = listOfNotNull(if (totals.estimated) "≈ 含估算收益" else null,
            if (totals.unknown > 0) "未计入 ${totals.unknown} 局缺失收益" else null)
        label(notes.joinToString(" · "), 88f, 1020f, 31f, muted)
        label("MA9   v" + BuildConfig.VERSION_NAME, 88f, 1094f, 32f, muted)
        return card
    }

    fun preview(context: Context, totals: RaceTotals) {
        io.execute {
            val generated = runCatching {
                val bitmap = draw(totals)
                val dir = File(context.cacheDir, "diagnostics").apply { mkdirs() }
                dir.listFiles()?.filter { it.name.startsWith("race-") && it.extension == "png" }
                    ?.sortedByDescending { it.lastModified() }?.drop(4)?.forEach { it.delete() }
                val file = File.createTempFile("race-", ".png", dir)
                file.outputStream().use { check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, it)) }
                bitmap to FileProvider.getUriForFile(context, context.packageName + ".fileprovider", file)
            }.getOrNull()
            android.os.Handler(android.os.Looper.getMainLooper()).post {
                if (generated == null) {
                    Toast.makeText(context, "生成失败，请检查可用空间", Toast.LENGTH_SHORT).show()
                    return@post
                }
                val (bitmap, uri) = generated
                val dialog = android.app.AlertDialog.Builder(context)
                    .setView(ImageView(context).apply { adjustViewBounds = true; setImageBitmap(bitmap) })
                    .setNegativeButton("关闭", null)
                    .setPositiveButton("分享战绩图") { _, _ ->
                        val send = Intent(Intent.ACTION_SEND).setType("image/png")
                            .putExtra(Intent.EXTRA_STREAM, uri).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                        send.clipData = ClipData.newUri(context.contentResolver, "MA9 战绩", uri)
                        runCatching { context.startActivity(Intent.createChooser(send, "分享战绩图")
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
                            .onFailure { Toast.makeText(context, "未找到分享应用", Toast.LENGTH_SHORT).show() }
                    }.create()
                dialog.window?.setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
                runCatching { dialog.show() }
            }
        }
    }
}
