package com.ma9.host.ocr

import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer

/** Native tensor layout and lossless reduction for the Python OCR pipeline. */
internal object OcrTensorCodec {
    private val means = floatArrayOf(.485f, .456f, .406f)
    private val deviations = floatArrayOf(.229f, .224f, .225f)

    fun detectorInput(bgr: ByteArray, width: Int, height: Int): FloatArray {
        require(width > 0 && height > 0 && width.toLong() * height * 3 == bgr.size.toLong())
        val plane = width * height
        val out = FloatArray(bgr.size)
        for (channel in 0..2) {
            val scale = 1f / (255f * deviations[channel])
            val bias = -means[channel] / deviations[channel]
            var src = channel
            var dst = plane * channel
            while (src < bgr.size) {
                out[dst++] = (bgr[src].toInt() and 255) * scale + bias
                src += 3
            }
        }
        return out
    }

    /** The shared box extractor only uses scores on foreground pixels. */
    fun detectorOutput(
        scores: FloatBuffer, threshold: Float, onRoundoff: (Float) -> Unit = {},
    ): ByteArray {
        require(threshold > 0f && threshold <= 1f)
        val start = scores.position()
        var count = 0
        var lowest = 0f
        while (scores.hasRemaining()) {
            val value = scores.get()
            // Some CPU kernels round the sigmoid just below zero. Such pixels
            // are always background. Never forgive nonfinite or corrupt logits.
            check(value in -1e-6f..1.00001f) { "Invalid OCR detection score $value" }
            if (value < lowest) lowest = value
            if (value >= threshold) count++
        }
        if (lowest < 0f) onRoundoff(lowest)
        scores.position(start)
        val result = ByteBuffer.allocate(count * 8).order(ByteOrder.LITTLE_ENDIAN)
        var index = 0
        while (scores.hasRemaining()) {
            val value = scores.get()
            if (value >= threshold) result.putInt(index).putFloat(value.coerceAtMost(1f))
            index++
        }
        return result.array()
    }

    /** Each strip has an independent width. Padding is zero after normalization. */
    fun lineInput(bgr: ByteArray, widths: IntArray, height: Int, padded: Int): FloatArray {
        require(widths.isNotEmpty() && height > 0 && widths.all { it in 1..padded })
        require(widths.sumOf { it.toLong() } * height * 3 == bgr.size.toLong())
        val plane = height * padded
        val result = FloatArray(widths.size * plane * 3)
        var p = 0
        for ((index, width) in widths.withIndex()) {
            for (y in 0 until height) {
                var dst = index * 3 * plane + y * padded
                repeat(width) {
                    result[dst] = (bgr[p++].toInt() and 255) * (2f/255f) - 1f
                    result[dst + plane] = (bgr[p++].toInt() and 255) * (2f/255f) - 1f
                    result[dst + 2*plane] = (bgr[p++].toInt() and 255) * (2f/255f) - 1f
                    dst++
                }
            }
        }
        return result
    }

    /** Emit the first maximum and score for every step, including CTC blanks. */
    fun lineOutput(scores: FloatBuffer, classes: Int, checkStop: () -> Unit): ByteArray {
        require(classes > 1 && scores.remaining() > 0 && scores.remaining() % classes == 0)
        val values = FloatArray(classes)
        val result = ByteBuffer.allocate(scores.remaining() / classes * 8).order(ByteOrder.LITTLE_ENDIAN)
        while (scores.hasRemaining()) {
            checkStop()
            scores.get(values)
            var winner = 0
            var best = -1f
            for (i in values.indices) {
                val prob = values[i]
                check(prob in 0f..1.00001f) { "Invalid OCR class score" }
                if (prob > best) {
                    best = prob
                    winner = i
                }
            }
            result.putInt(winner).putFloat(best)
        }
        return result.array()
    }
}
