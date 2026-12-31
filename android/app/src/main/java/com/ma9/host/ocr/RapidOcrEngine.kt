package com.ma9.host.ocr

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import com.ma9.host.runtime.EmergencyStopBus
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import java.util.Arrays
import java.util.Collections
import kotlin.math.max
import kotlin.math.min

/** ONNX inference only. ocr_pipeline.py owns geometry, masks, vocabulary and CTC. */
class RapidOcrEngine(modelDir: File) : AutoCloseable {
    companion object {
        const val DET_INPUT_NAME = "x"
        const val DET_OUTPUT_NAME = "fetch_name_0"
        const val REC_INPUT_NAME = "x"
        const val REC_OUTPUT_NAME = "fetch_name_0"
        const val REC_IMG_HEIGHT = 48
        const val REC_BATCH_SIZE = 8

        private val DET_MEANS = floatArrayOf(.485f, .456f, .406f)
        private val DET_DEVS = floatArrayOf(.229f, .224f, .225f)

        // Bit-exact IEEE-754 lookup tables matching OcrTensorCodec normalization.
        private val DET_LUT_0 = buildDetLut(0)
        private val DET_LUT_1 = buildDetLut(1)
        private val DET_LUT_2 = buildDetLut(2)
        private val REC_LUT = FloatArray(256) { v -> v * (2f / 255f) - 1f }

        private fun buildDetLut(channel: Int): FloatArray {
            val scale = 1f / (255f * DET_DEVS[channel])
            val bias = -DET_MEANS[channel] / DET_DEVS[channel]
            return FloatArray(256) { v -> v * scale + bias }
        }

        /**
         * Pick optimal intra-op thread count for big.LITTLE Android SoCs without spilling
         * onto slow efficiency cores that stall conv barrier syncs.
         */
        internal fun resolveIntraThreads(
            availableProcessors: Int,
            cpuMaxFreqKhz: List<Int>?,
        ): Int {
            val avail = max(1, availableProcessors)
            val fallback = min(6, max(2, avail - 1)).coerceAtMost(avail)
            val valid = cpuMaxFreqKhz?.filter { it > 0 }.orEmpty()
            if (valid.size < 2) return fallback
            val maxFreq = valid.max()
            val minFreq = valid.min()
            if (maxFreq <= minFreq) return fallback
            val cutoff = (maxFreq * 70L / 100L).toInt()
            val perfCores = valid.count { it > minFreq && it >= cutoff }
            return if (perfCores > 0) min(4, max(2, perfCores)).coerceAtMost(avail) else fallback
        }

        private fun readCpuMaxFreqsKhz(): List<Int>? = runCatching {
            val cpuRoot = File("/sys/devices/system/cpu")
            val dirs = cpuRoot.listFiles { f ->
                f.isDirectory && f.name.startsWith("cpu") && f.name.substring(3).all(Char::isDigit)
            } ?: return null
            val freqs = ArrayList<Int>(dirs.size)
            for (dir in dirs) {
                val freqFile = File(dir, "cpufreq/cpuinfo_max_freq")
                if (freqFile.isFile) {
                    val v = freqFile.readText().trim().toIntOrNull()
                    if (v != null && v > 0) freqs.add(v)
                }
            }
            freqs.takeIf { it.isNotEmpty() }
        }.getOrNull()
    }

    /**
     * Reusable direct-buffer & scratch codec avoiding multi-MB per-frame heap allocations,
     * JNI heap-array copies, and repeated direct-buffer element-by-element reads.
     */
    internal class OcrScratchBuffers {
        private var detInArray = FloatArray(0)
        private var detDirectBuf: FloatBuffer? = null
        private var detOutArray = FloatArray(0)
        private var detPairsBuf = ByteBuffer.allocate(4096 * 8).order(ByteOrder.LITTLE_ENDIAN)

        private var recInArray = FloatArray(0)
        private var recDirectBuf: FloatBuffer? = null
        private var recOutArray = FloatArray(0)

        fun fillDetectorInput(bgr: ByteArray, width: Int, height: Int): FloatBuffer {
            require(width > 0 && height > 0 && width.toLong() * height * 3 == bgr.size.toLong())
            val plane = width * height
            val total = plane * 3
            if (detInArray.size < total) detInArray = FloatArray(total)
            val arr = detInArray
            val lut0 = DET_LUT_0
            val lut1 = DET_LUT_1
            val lut2 = DET_LUT_2
            val p1 = plane
            val p2 = plane * 2
            var src = 0
            var dst = 0
            while (dst < plane) {
                arr[dst] = lut0[bgr[src].toInt() and 255]
                arr[p1 + dst] = lut1[bgr[src + 1].toInt() and 255]
                arr[p2 + dst] = lut2[bgr[src + 2].toInt() and 255]
                src += 3
                dst++
            }
            val direct = detDirectBuf?.takeIf { it.capacity() >= total }
                ?: ByteBuffer.allocateDirect(total * 4).order(ByteOrder.nativeOrder()).asFloatBuffer().also {
                    detDirectBuf = it
                }
            direct.clear()
            direct.put(arr, 0, total)
            direct.flip()
            return direct
        }

        fun extractDetectorOutput(
            scores: FloatBuffer,
            threshold: Float,
            onRoundoff: (Float) -> Unit = {},
        ): ByteArray {
            require(threshold > 0f && threshold <= 1f)
            val total = scores.remaining()
            if (detOutArray.size < total) detOutArray = FloatArray(total)
            val buf = detOutArray
            scores.get(buf, 0, total)
            var lowest = 0f
            var out = detPairsBuf
            out.clear()
            for (index in 0 until total) {
                val value = buf[index]
                // Some CPU kernels round the sigmoid just below zero. Such pixels
                // are always background. Never forgive nonfinite or corrupt logits.
                check(value in -1e-6f..1.00001f) { "Invalid OCR detection score $value" }
                if (value < lowest) lowest = value
                if (value >= threshold) {
                    if (out.remaining() < 8) {
                        val grown = ByteBuffer.allocate(out.capacity() * 2).order(ByteOrder.LITTLE_ENDIAN)
                        grown.put(out.array(), 0, out.position())
                        out = grown
                        detPairsBuf = grown
                    }
                    out.putInt(index).putFloat(if (value > 1f) 1f else value)
                }
            }
            if (lowest < 0f) onRoundoff(lowest)
            return out.array().copyOf(out.position())
        }

        fun fillLineInput(bgr: ByteArray, widths: IntArray, height: Int, padded: Int): FloatBuffer {
            require(widths.isNotEmpty() && height > 0 && widths.all { it in 1..padded })
            var expectedPixels = 0L
            for (w in widths) expectedPixels += w.toLong()
            require(expectedPixels * height * 3 == bgr.size.toLong())
            val plane = height * padded
            val stride = plane * 3
            val total = widths.size * stride
            if (recInArray.size < total) recInArray = FloatArray(total)
            val arr = recInArray
            val lut = REC_LUT
            var p = 0
            for (index in widths.indices) {
                val width = widths[index]
                val base0 = index * stride
                val base1 = base0 + plane
                val base2 = base1 + plane
                for (y in 0 until height) {
                    val rowOff = y * padded
                    var d0 = base0 + rowOff
                    var d1 = base1 + rowOff
                    var d2 = base2 + rowOff
                    val rowEnd = d0 + width
                    while (d0 < rowEnd) {
                        arr[d0++] = lut[bgr[p].toInt() and 255]
                        arr[d1++] = lut[bgr[p + 1].toInt() and 255]
                        arr[d2++] = lut[bgr[p + 2].toInt() and 255]
                        p += 3
                    }
                    if (width < padded) {
                        val pad = padded - width
                        Arrays.fill(arr, d0, d0 + pad, 0f)
                        Arrays.fill(arr, d1, d1 + pad, 0f)
                        Arrays.fill(arr, d2, d2 + pad, 0f)
                    }
                }
            }
            val direct = recDirectBuf?.takeIf { it.capacity() >= total }
                ?: ByteBuffer.allocateDirect(total * 4).order(ByteOrder.nativeOrder()).asFloatBuffer().also {
                    recDirectBuf = it
                }
            direct.clear()
            direct.put(arr, 0, total)
            direct.flip()
            return direct
        }

        fun extractLineOutput(scores: FloatBuffer, classes: Int, checkStop: () -> Unit): ByteArray {
            val totalFloats = scores.remaining()
            require(classes > 1 && totalFloats > 0 && totalFloats % classes == 0)
            val steps = totalFloats / classes
            if (recOutArray.size < totalFloats) recOutArray = FloatArray(totalFloats)
            val buf = recOutArray
            scores.get(buf, 0, totalFloats)
            val result = ByteBuffer.allocate(steps * 8).order(ByteOrder.LITTLE_ENDIAN)
            for (step in 0 until steps) {
                checkStop()
                val base = step * classes
                var winner = 0
                var best = -1f
                for (i in 0 until classes) {
                    val prob = buf[base + i]
                    if (!(prob >= 0f && prob <= 1.00001f)) throw IllegalStateException("Invalid OCR class score")
                    if (prob > best) {
                        best = prob
                        winner = i
                    }
                }
                result.putInt(winner).putFloat(best)
            }
            return result.array()
        }

        fun release() {
            detInArray = FloatArray(0)
            detDirectBuf = null
            detOutArray = FloatArray(0)
            detPairsBuf = ByteBuffer.allocate(0).order(ByteOrder.LITTLE_ENDIAN)
            recInArray = FloatArray(0)
            recDirectBuf = null
            recOutArray = FloatArray(0)
        }
    }

    private var reportedRoundoff = false
    private val scratch = OcrScratchBuffers()
    private val env = OrtEnvironment.getEnvironment()
    private val detSession = open(File(modelDir, "det.onnx"))
    private val primary = try {
        open(File(modelDir, "rec.onnx"))
    } catch (error: Throwable) {
        detSession.close()
        throw error
    }
    private val english = lazy { open(File(modelDir, "english_v4/rec.onnx")) }

    private fun open(file: File): OrtSession {
        require(file.isFile) { "missing OCR asset: ${file.name}" }
        val threads = resolveIntraThreads(Runtime.getRuntime().availableProcessors(), readCpuMaxFreqsKhz())
        return OrtSession.SessionOptions().use { options ->
            options.setIntraOpNumThreads(threads)
            options.setInterOpNumThreads(1)
            options.setExecutionMode(OrtSession.SessionOptions.ExecutionMode.SEQUENTIAL)
            options.setOptimizationLevel(OrtSession.SessionOptions.OptLevel.ALL_OPT)
            options.setMemoryPatternOptimization(true)
            options.setCPUArenaAllocator(true)
            env.createSession(file.absolutePath, options)
        }
    }

    // All session access, including lazy English initialization and destruction, owns scratch.
    private var closed = false

    private fun checkStop() {
        check(!closed) { "OCR already closed" }
        check(!EmergencyStopBus.isStopping()) { "stopped" }
    }

    fun detectBgr(pixels: ByteArray, w: Int, h: Int, threshold: Float): ByteArray = synchronized(scratch) {
        checkStop()
        require(w in 32..2048 && h in 32..2048 && w % 32 == 0 && h % 32 == 0)
        val inputBuf = scratch.fillDetectorInput(pixels, w, h)
        val shape = longArrayOf(1, 3, h.toLong(), w.toLong())
        OnnxTensor.createTensor(env, inputBuf, shape).use { input ->
            detSession.run(Collections.singletonMap(DET_INPUT_NAME, input)).use { output ->
                checkStop()
                val tensor = output[0] as OnnxTensor
                check(tensor.info.shape.contentEquals(longArrayOf(1, 1, h.toLong(), w.toLong())))
                scratch.extractDetectorOutput(tensor.floatBuffer, threshold) { low ->
                    if (!reportedRoundoff) {
                        android.util.Log.d("MA9-OCR", "detector background min=$low")
                        reportedRoundoff = true
                    }
                }
            }
        }
    }

    fun linesBgr(pixels: ByteArray, widths: IntArray, padded: Int, model: String, classes: Int): ByteArray =
        synchronized(scratch) {
            checkStop()
            require(widths.size in 1..REC_BATCH_SIZE && padded in 16..640 && padded % 8 == 0)
            val session = when (model) {
                "" -> primary
                "english_v4" -> english.value
                else -> error("Unknown OCR model")
            }
            val inputBuf = scratch.fillLineInput(pixels, widths, REC_IMG_HEIGHT, padded)
            val shape = longArrayOf(widths.size.toLong(), 3, REC_IMG_HEIGHT.toLong(), padded.toLong())
            OnnxTensor.createTensor(env, inputBuf, shape).use { input ->
                session.run(Collections.singletonMap(REC_INPUT_NAME, input)).use { output ->
                    checkStop()
                    val tensor = output[0] as OnnxTensor
                    val dims = tensor.info.shape
                    check(dims.size == 3 && dims[0].toInt() == widths.size && dims[1] > 0)
                    check(dims[2].toInt() == classes) { "OCR vocabulary and model mismatch" }
                    scratch.extractLineOutput(tensor.floatBuffer, classes, ::checkStop)
                }
            }
        }

    override fun close() {
        synchronized(scratch) {
            if (closed) return
            closed = true
            scratch.release()
            runCatching { detSession.close() }
            runCatching { primary.close() }
            if (english.isInitialized()) runCatching { english.value.close() }
        }
    }
}
