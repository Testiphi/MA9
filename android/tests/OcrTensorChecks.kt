package com.ma9.host.ocr

import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import kotlin.math.abs

private fun floats(vararg values: Float) = FloatBuffer.wrap(values)

fun main() {
    val bgr = byteArrayOf(1, 60, 127, 250.toByte(), 255.toByte(), 32)
    val det = OcrTensorCodec.detectorInput(bgr, 2, 1)
    val mean = floatArrayOf(.485f, .456f, .406f)
    val std = floatArrayOf(.229f, .224f, .225f)
    for (k in 0..2) for (x in 0..1) {
        val expected = ((bgr[3*x+k].toInt() and 255) / 255f - mean[k]) / std[k]
        check(abs(det[k*2+x]-expected) < .00001)
    }
    val probs = floats(.2f,.3f,.95f,.28f)
    val sparse = OcrTensorCodec.detectorOutput(probs,.3f)
    val read = ByteBuffer.wrap(sparse).order(ByteOrder.LITTLE_ENDIAN)
    check(read.int == 1 && read.float == .3f && read.int == 2 && read.float == .95f && !read.hasRemaining())
    check(OcrTensorCodec.detectorOutput(floats(.1f,.0f),.3f).isEmpty())
    val observed = mutableListOf<Float>()
    val noise = OcrTensorCodec.detectorOutput(floats(-5.9604645e-8f,.3f,.95f,-1e-6f),.3f) { observed.add(it) }
    check(noise.contentEquals(sparse))
    check(observed == listOf(-1e-6f))
    val capped = OcrTensorCodec.detectorOutput(floats(1.000001f),.3f)
    check(ByteBuffer.wrap(capped).order(ByteOrder.LITTLE_ENDIAN).getFloat(4) == 1f)
    for (bad in listOf(Float.NaN, Float.POSITIVE_INFINITY, Float.NEGATIVE_INFINITY, -.00001f, 1.001f)) {
        check(runCatching { OcrTensorCodec.detectorOutput(floats(.85f,bad,.1f), .3f) }.isFailure)
    }

    val normalized = OcrTensorCodec.lineInput(bgr+bgr+bgr, intArrayOf(1,2),2,8)
    check(normalized.size == 2*3*8*2)
    check(abs(normalized[0] - (2f/255f-1f)) < 1e-6)
    check(abs(normalized[8] - (500f/255f-1f)) < 1e-6)
    check(normalized[1] == 0f && normalized[7] == 0f)
    check(normalized[48] == normalized[0] && normalized[49] == normalized[8])
    check(runCatching { OcrTensorCodec.lineInput(bgr, intArrayOf(2),2,8) }.isFailure)
    val results = OcrTensorCodec.lineOutput(floats(.2f,.2f,.1f,1f,.3f,.9f),2) {}
    val ctc = ByteBuffer.wrap(results).order(ByteOrder.LITTLE_ENDIAN)
    check(ctc.int == 0 && ctc.float == .2f && ctc.int == 1 && ctc.float == 1f)
    check(ctc.int == 1 && ctc.float == .9f && !ctc.hasRemaining())
    check(runCatching { OcrTensorCodec.lineOutput(floats(1f,.5f,.1f),2) {} }.isFailure)
    check(runCatching { OcrTensorCodec.lineOutput(floats(1f,.5f),2) { error("stopped") } }.isFailure)
    println("OCR tensor checks OK")
}
