package com.ma9.host.overlay

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorFilter
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.drawable.Drawable
import android.os.Handler
import android.os.Looper
import android.os.Process
import android.util.LruCache
import android.widget.ImageView
import com.ma9.host.service.Ma9ForegroundService
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

/**
 * A+B Hybrid Zero-Jank Reward Thumbnail Pipeline:
 *
 * Lookup priority:
 *   1. Bounded `3 MB` in-memory `LruCache<String, Bitmap>` (0 ms synchronous hit)
 *   2. Layer-B hot-update / local cache override:
 *      - `<dataRoot>/rule_overrides/ui/rewards/<id>_<kind>.webp`
 *      - `<dataRoot>/overrides/resource/image/ui/rewards/<id>_<kind>.png`
 *      - `<dataRoot>/reward_thumbs/<id>_<kind>.webp`
 *   3. Layer-A built-in Clean-Room pre-scaled WebP asset (`assets/ma9_bundle/assets/resource/image/ui/rewards/<id>_<kind>.webp`)
 *   4. Instant procedural Canvas grade-badge vector drawable fallback
 *
 * Performance & safety iron rules:
 * - Zero main-thread disk or network I/O (low-priority single-thread `ioExecutor`, bounded `inSampleSize`);
 * - When `Ma9ForegroundService.isTaskRunning == true`, ALL network fetches and heavy disk batch decodes are
 *   strictly suspended so active racing / OCR never suffers frame drops or GC jitter.
 */
internal object RewardThumbnailLoader {
    const val MAX_CACHE_BYTES = 3 * 1024 * 1024
    const val MAX_REMOTE_THUMB_BYTES = 64 * 1024
    const val DEFAULT_REMOTE_BASE_URL = "https://racepick.cn/ma9-rules/ui/rewards"
    private const val TARGET_W = 112
    private const val TARGET_H = 64

    private val CAR_ID_RE = Regex("car_[0-9a-f]{16}")
    private val VALID_KINDS = setOf("blueprint", "decal")

    private val mainHandler by lazy { Handler(Looper.getMainLooper()) }
    private val ioExecutor by lazy {
        Executors.newSingleThreadExecutor { runnable ->
            Thread({
                runCatching { Process.setThreadPriority(Process.THREAD_PRIORITY_BACKGROUND) }
                runnable.run()
            }, "ma9-reward-thumb-io").apply { isDaemon = true }
        }
    }

    private val cache: LruCache<String, Bitmap> by lazy {
        object : LruCache<String, Bitmap>(MAX_CACHE_BYTES) {
            override fun sizeOf(key: String, value: Bitmap): Int =
                value.allocationByteCount.coerceAtLeast(1)
        }
    }

    /** Pure-JVM helper: enforce zero background decode/fetch while an active task is running. */
    fun shouldAllowBackgroundWork(isTaskRunning: Boolean): Boolean = !isTaskRunning

    /** Pure-JVM helper: validate WebP RIFF or PNG signature before saving/decoding. */
    fun isValidWebpOrPng(bytes: ByteArray): Boolean {
        if (bytes.size < 16 || bytes.size > MAX_REMOTE_THUMB_BYTES * 4) return false
        val isWebp = bytes[0] == 'R'.code.toByte() && bytes[1] == 'I'.code.toByte() &&
            bytes[2] == 'F'.code.toByte() && bytes[3] == 'F'.code.toByte() &&
            bytes[8] == 'W'.code.toByte() && bytes[9] == 'E'.code.toByte() &&
            bytes[10] == 'B'.code.toByte() && bytes[11] == 'P'.code.toByte()
        val isPng = bytes[0] == 0x89.toByte() && bytes[1] == 0x50.toByte() &&
            bytes[2] == 0x4E.toByte() && bytes[3] == 0x47.toByte()
        return isWebp || isPng
    }

    /** Pure-JVM helper: resolve Layer-B disk override in exact priority order. */
    fun resolveDiskOverrideFile(dataRoot: File?, carId: String, kind: String): File? {
        if (dataRoot == null || !CAR_ID_RE.matches(carId) || kind !in VALID_KINDS) return null
        val candidates = listOf(
            File(dataRoot, "rule_overrides/ui/rewards/${carId}_${kind}.webp"),
            File(dataRoot, "overrides/resource/image/ui/rewards/${carId}_${kind}.png"),
            File(dataRoot, "reward_thumbs/${carId}_${kind}.webp"),
        )
        return candidates.firstOrNull { it.isFile && it.length() in 16L..(MAX_REMOTE_THUMB_BYTES * 4L) }
    }

    fun cacheKey(carId: String, kind: String): String = "${carId}_${kind}"

    fun bindCarThumb(imageView: ImageView, context: Context, dataRoot: File, carId: String, grade: String) =
        bind(imageView, context, dataRoot, carId, grade, "car")

    internal fun carSources(dataRoot: File, carId: String): List<File> {
        if (!CAR_ID_RE.matches(carId)) return emptyList()
        return listOf(File(dataRoot, "cache/car_thumbs/$carId.webp"),
            File(dataRoot, "reward_thumbs/${carId}_blueprint.webp"))
    }

    fun bind(
        imageView: ImageView,
        context: Context,
        dataRoot: File?,
        carId: String,
        grade: String,
        kind: String,
        allowRemoteIdleFetch: Boolean = false,
        isTaskRunningProvider: () -> Boolean = { Ma9ForegroundService.isTaskRunning },
    ) {
        val key = cacheKey(carId, kind)
        imageView.tag = key
        val memHit = cache.get(key)
        if (memHit != null && !memHit.isRecycled) {
            imageView.setImageBitmap(memHit)
            return
        }
        // Always paint instant 0ms Canvas vector grade badge immediately (zero blank flash).
        imageView.setImageDrawable(GradeBadgeDrawable(grade, kind))

        if (!CAR_ID_RE.matches(carId) || kind !in VALID_KINDS && kind != "car") return
        // Iron rule: NEVER touch disk decode or network while a race/task is running!
        if (!shouldAllowBackgroundWork(isTaskRunningProvider())) return

        val appCtx = context.applicationContext
        ioExecutor.execute {
            if (!shouldAllowBackgroundWork(isTaskRunningProvider())) return@execute
            val bmp = cache.get(key) ?: decodeLocalLayers(appCtx, dataRoot, carId, kind)
                ?: if (allowRemoteIdleFetch && shouldAllowBackgroundWork(isTaskRunningProvider())) {
                    fetchRemoteOverrideToCache(dataRoot, carId, kind, isTaskRunningProvider)
                } else {
                    null
                }
            if (bmp != null) {
                cache.put(key, bmp)
                mainHandler.post {
                    if (imageView.tag == key) {
                        imageView.setImageBitmap(bmp)
                    }
                }
            }
        }
    }

    private fun decodeLocalLayers(context: Context, dataRoot: File?, carId: String, kind: String): Bitmap? {
        val files = if (kind == "car" && dataRoot != null) carSources(dataRoot, carId)
            else listOfNotNull(resolveDiskOverrideFile(dataRoot, carId, kind))
        for (file in files) {
            if (!file.isFile || file.length() !in 16L..(MAX_REMOTE_THUMB_BYTES * 4L)) continue
            val bytes = runCatching { file.readBytes() }.getOrNull() ?: continue
            if (isValidWebpOrPng(bytes)) decodeBounded(bytes)?.let { return it }
        }
        val name = cacheKey(carId, if (kind == "car") "blueprint" else kind)
        val assetPaths = listOf(
            "ma9_bundle/assets/resource/image/ui/rewards/$name.webp",
            "ma9_bundle/ui/rewards/$name.webp",
        )
        for (path in assetPaths) {
            val bytes = runCatching { context.assets.open(path).use { it.readBytes() } }.getOrNull() ?: continue
            if (isValidWebpOrPng(bytes)) {
                decodeBounded(bytes)?.let { return it }
            }
        }
        return null
    }

    private fun decodeBounded(bytes: ByteArray): Bitmap? {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null
        var sample = 1
        while (bounds.outWidth / (sample * 2) >= TARGET_W && bounds.outHeight / (sample * 2) >= TARGET_H) {
            sample *= 2
        }
        val opts = BitmapFactory.Options().apply {
            inSampleSize = sample
            inPreferredConfig = Bitmap.Config.ARGB_8888
        }
        return runCatching { BitmapFactory.decodeByteArray(bytes, 0, bytes.size, opts) }.getOrNull()
    }

    private fun fetchRemoteOverrideToCache(
        dataRoot: File?,
        carId: String,
        kind: String,
        isTaskRunningProvider: () -> Boolean,
    ): Bitmap? {
        if (dataRoot == null || !CAR_ID_RE.matches(carId) || kind !in VALID_KINDS) return null
        if (!shouldAllowBackgroundWork(isTaskRunningProvider())) return null
        val url = "$DEFAULT_REMOTE_BASE_URL/${carId}_${kind}.webp"
        val bytes = runCatching {
            val conn = (URL(url).openConnection() as HttpURLConnection).apply {
                connectTimeout = 2500
                readTimeout = 2500
                instanceFollowRedirects = false
                requestMethod = "GET"
            }
            try {
                if (conn.responseCode != 200) return@runCatching null
                val raw = conn.inputStream.use { it.readBytes() }
                if (raw.size <= MAX_REMOTE_THUMB_BYTES && isValidWebpOrPng(raw)) raw else null
            } finally {
                conn.disconnect()
            }
        }.getOrNull() ?: return null
        val dst = File(dataRoot, "reward_thumbs/${carId}_${kind}.webp")
        runCatching {
            dst.parentFile?.mkdirs()
            val tmp = File(dst.parentFile, "${dst.name}.tmp")
            tmp.writeBytes(bytes)
            if (dst.exists()) dst.delete()
            if (!tmp.renameTo(dst)) tmp.delete()
        }
        return decodeBounded(bytes)
    }

    /** Instant 0ms Canvas vector grade-badge fallback (zero bitmap allocation, zero GC churn). */
    internal class GradeBadgeDrawable(
        private val grade: String,
        private val kind: String,
    ) : Drawable() {
        private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG)
        private val strokePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.STROKE
            strokeWidth = 2f
        }
        private val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            textAlign = Paint.Align.CENTER
            isFakeBoldText = true
        }
        private val rect = RectF()
        private val carPath = Path()

        private fun gradeColors(): Pair<Int, Int> = when (grade.uppercase()) {
            "D" -> Color.parseColor("#FF3882C4") to Color.parseColor("#FF15365C")
            "C" -> Color.parseColor("#FF8A58BE") to Color.parseColor("#FF3E2252")
            "B" -> Color.parseColor("#FF2AA2E4") to Color.parseColor("#FF103E60")
            "A" -> Color.parseColor("#FFE0607C") to Color.parseColor("#FF622438")
            "S" -> Color.parseColor("#FFF5B840") to Color.parseColor("#FF764E22")
            else -> Color.parseColor("#FF56D498") to Color.parseColor("#FF1E5840")
        }

        override fun draw(canvas: Canvas) {
            val b = bounds
            if (b.width() <= 0 || b.height() <= 0) return
            val (hi, lo) = gradeColors()
            rect.set(b.left.toFloat(), b.top.toFloat(), b.right.toFloat(), b.bottom.toFloat())
            bgPaint.shader = LinearGradient(rect.left, rect.bottom, rect.right, rect.top, lo, hi, Shader.TileMode.CLAMP)
            canvas.drawRoundRect(rect, 10f, 10f, bgPaint)
            bgPaint.shader = null

            // Minimalist silhouette accent
            val w = rect.width()
            val h = rect.height()
            carPath.reset()
            carPath.moveTo(rect.left + w * 0.14f, rect.top + h * 0.74f)
            carPath.lineTo(rect.left + w * 0.34f, rect.top + h * 0.46f)
            carPath.lineTo(rect.left + w * 0.68f, rect.top + h * 0.44f)
            carPath.lineTo(rect.left + w * 0.88f, rect.top + h * 0.68f)
            carPath.lineTo(rect.left + w * 0.88f, rect.top + h * 0.76f)
            carPath.close()
            bgPaint.color = Color.argb(190, 16, 20, 30)
            canvas.drawPath(carPath, bgPaint)
            strokePaint.color = hi
            canvas.drawPath(carPath, strokePaint)

            textPaint.color = Color.WHITE
            textPaint.textSize = h * 0.30f
            val tag = if (kind == "car") grade.take(1) else "${grade.uppercase().take(1)} · ${if (kind == "decal") "贴" else "图"}"
            canvas.drawText(tag, rect.centerX(), rect.top + h * 0.36f, textPaint)
        }

        override fun setAlpha(alpha: Int) { bgPaint.alpha = alpha }
        override fun setColorFilter(colorFilter: ColorFilter?) { bgPaint.colorFilter = colorFilter }
        @Deprecated("Deprecated in Java")
        override fun getOpacity(): Int = PixelFormat.TRANSLUCENT
    }
}
