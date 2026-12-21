package com.ma9.host.ocr

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import com.ma9.host.runtime.EmergencyStopBus
import java.io.File
import java.nio.FloatBuffer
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
    }

    private var reportedRoundoff = false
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
        val threads = min(4, max(2, Runtime.getRuntime().availableProcessors() / 2))
        return OrtSession.SessionOptions().use { options ->
            options.setIntraOpNumThreads(threads)
            options.setOptimizationLevel(OrtSession.SessionOptions.OptLevel.ALL_OPT)
            env.createSession(file.absolutePath, options)
        }
    }

    private fun checkStop() {
        check(!EmergencyStopBus.isStopping()) { "stopped" }
    }

    fun detectBgr(pixels: ByteArray, w: Int, h: Int, threshold: Float): ByteArray {
        checkStop()
        require(w in 32..2048 && h in 32..2048 && w % 32 == 0 && h % 32 == 0)
        val data = OcrTensorCodec.detectorInput(pixels, w, h)
        val shape = longArrayOf(1, 3, h.toLong(), w.toLong())
        OnnxTensor.createTensor(env, FloatBuffer.wrap(data), shape).use { input ->
            detSession.run(mapOf(DET_INPUT_NAME to input)).use { output ->
                checkStop()
                val tensor = output[0] as OnnxTensor
                check(tensor.info.shape.contentEquals(longArrayOf(1, 1, h.toLong(), w.toLong())))
                return OcrTensorCodec.detectorOutput(tensor.floatBuffer, threshold) { low ->
                    if (!reportedRoundoff) {
                        android.util.Log.d("MA9-OCR", "detector background min=$low")
                        reportedRoundoff = true
                    }
                }
            }
        }
    }

    fun linesBgr(pixels: ByteArray, widths: IntArray, padded: Int, model: String, classes: Int): ByteArray {
        checkStop()
        require(widths.size in 1..REC_BATCH_SIZE && padded in 16..640 && padded % 8 == 0)
        val session = when (model) {
            "" -> primary
            "english_v4" -> english.value
            else -> error("Unknown OCR model")
        }
        val data = OcrTensorCodec.lineInput(pixels, widths, REC_IMG_HEIGHT, padded)
        val shape = longArrayOf(widths.size.toLong(), 3, REC_IMG_HEIGHT.toLong(), padded.toLong())
        OnnxTensor.createTensor(env, FloatBuffer.wrap(data), shape).use { input ->
            session.run(mapOf(REC_INPUT_NAME to input)).use { output ->
                checkStop()
                val tensor = output[0] as OnnxTensor
                val dims = tensor.info.shape
                check(dims.size == 3 && dims[0].toInt() == widths.size && dims[1] > 0)
                check(dims[2].toInt() == classes) { "OCR vocabulary and model mismatch" }
                return OcrTensorCodec.lineOutput(tensor.floatBuffer, classes, ::checkStop)
            }
        }
    }

    override fun close() {
        runCatching { detSession.close() }
        runCatching { primary.close() }
        if (english.isInitialized()) runCatching { english.value.close() }
    }
}
