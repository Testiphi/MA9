package com.ma9.host.ocr

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import java.util.Random

/**
 * Verifies lossless bit-exact parity against OcrTensorCodec, big.LITTLE thread
 * selection policies, fail-closed guards, and codec latency/allocation speedup.
 */
class RapidOcrEngineTest {

    @Test
    fun bigLittleThreadPolicyTargetsPerformanceCores() {
        // 1+3+4 flagship (e.g., Snapdragon 8+ Gen 1 / Y700) -> 4 performance cores
        val sd8PlusGen1 = listOf(2016000, 2016000, 2016000, 2016000, 2745600, 2745600, 2745600, 3187200)
        assertEquals(4, RapidOcrEngine.resolveIntraThreads(8, sd8PlusGen1))

        // 2+6 mid-range SoC -> 2 big cores (avoids barrier stalls on 6 slow little cores)
        val midRange2Plus6 = listOf(1800000, 1800000, 1800000, 1800000, 1800000, 1800000, 2400000, 2400000)
        assertEquals(2, RapidOcrEngine.resolveIntraThreads(8, midRange2Plus6))

        // 1+5+2 flagship -> capped at 4 so game & capture keep headroom
        val sd8Gen3 = listOf(2265600, 2265600, 2956800, 2956800, 3148800, 3148800, 3148800, 3302400)
        assertEquals(4, RapidOcrEngine.resolveIntraThreads(8, sd8Gen3))

        // Homogeneous or unavailable sysfs -> safe fallback
        assertEquals(4, RapidOcrEngine.resolveIntraThreads(8, null))
        assertEquals(2, RapidOcrEngine.resolveIntraThreads(4, listOf(2000000, 2000000, 2000000, 2000000)))
        assertEquals(1, RapidOcrEngine.resolveIntraThreads(1, null))
    }

    @Test
    fun detectorInputAndOutputAreBitExactWithBaselineCodec() {
        val rng = Random(42L)
        val scratch = RapidOcrEngine.OcrScratchBuffers()
        for ((w, h) in listOf(64 to 32, 320 to 192, 960 to 544)) {
            val bgr = ByteArray(w * h * 3)
            rng.nextBytes(bgr)

            val expectedIn = OcrTensorCodec.detectorInput(bgr, w, h)
            val actualBuf = scratch.fillDetectorInput(bgr, w, h)
            assertTrue("Detector input must be a direct buffer for zero-copy JNI", actualBuf.isDirect)
            assertEquals(expectedIn.size, actualBuf.remaining())
            val actualIn = FloatArray(actualBuf.remaining())
            actualBuf.get(actualIn)
            assertArrayEquals("Detector input mismatch for ${w}x$h", expectedIn, actualIn, 0f)

            // Test detectorOutput including slight negative roundoff and >1.0 clamping
            val rawScores = FloatArray(w * h) { i ->
                when {
                    i == 3 -> -5e-7f
                    i % 19 == 0 -> 1.000005f
                    i % 7 == 0 -> 0.30f + (i % 60) * 0.01f
                    else -> (i % 29) * 0.01f
                }
            }
            val directScores = ByteBuffer.allocateDirect(rawScores.size * 4)
                .order(ByteOrder.nativeOrder()).asFloatBuffer()
            directScores.put(rawScores).flip()

            var expectedLow = 0f
            val expectedOut = OcrTensorCodec.detectorOutput(directScores.duplicate(), 0.30f) { expectedLow = it }
            var actualLow = 0f
            val actualOut = scratch.extractDetectorOutput(directScores.duplicate(), 0.30f) { actualLow = it }
            assertEquals(expectedLow, actualLow, 0f)
            assertArrayEquals("Detector output mismatch for ${w}x$h", expectedOut, actualOut)
        }
    }

    @Test
    fun lineInputAndOutputAreBitExactAcrossVariableBatchesAndVocabs() {
        val rng = Random(1234L)
        val scratch = RapidOcrEngine.OcrScratchBuffers()
        val cases = listOf(
            Triple(intArrayOf(40, 96, 128, 256), 256, 18385),
            Triple(intArrayOf(24, 32), 64, 97), // Shrinks after large zh_cn batch: tests zeroing & class slice!
            Triple(intArrayOf(640, 17, 300, 120, 88, 512, 48, 200), 640, 512),
        )
        for ((widths, padded, classes) in cases) {
            val bgr = ByteArray(widths.sum() * RapidOcrEngine.REC_IMG_HEIGHT * 3)
            rng.nextBytes(bgr)

            val expectedIn = OcrTensorCodec.lineInput(bgr, widths, RapidOcrEngine.REC_IMG_HEIGHT, padded)
            val actualBuf = scratch.fillLineInput(bgr, widths, RapidOcrEngine.REC_IMG_HEIGHT, padded)
            assertTrue("Line input must be a direct buffer for zero-copy JNI", actualBuf.isDirect)
            assertEquals(expectedIn.size, actualBuf.remaining())
            val actualIn = FloatArray(actualBuf.remaining())
            actualBuf.get(actualIn)
            assertArrayEquals("Line input mismatch for padded=$padded", expectedIn, actualIn, 0f)

            val steps = 6
            val rawLogits = FloatArray(steps * classes) { rng.nextFloat() }
            // Plant exact ties to verify first-winner tie-break parity
            rawLogits[2] = 0.9999f
            rawLogits[5] = 0.9999f
            val directLogits = ByteBuffer.allocateDirect(rawLogits.size * 4)
                .order(ByteOrder.nativeOrder()).asFloatBuffer()
            directLogits.put(rawLogits).flip()

            var baseChecks = 0
            val expectedOut = OcrTensorCodec.lineOutput(directLogits.duplicate(), classes) { baseChecks++ }
            var optChecks = 0
            val actualOut = scratch.extractLineOutput(directLogits.duplicate(), classes) { optChecks++ }
            assertEquals(baseChecks, optChecks)
            assertArrayEquals("Line output mismatch for classes=$classes", expectedOut, actualOut)
        }
    }

    @Test
    fun corruptDetectorAndLineScoresFailClosed() {
        val scratch = RapidOcrEngine.OcrScratchBuffers()
        val badDet = FloatBuffer.wrap(floatArrayOf(0.1f, Float.NaN, 0.5f))
        try {
            scratch.extractDetectorOutput(badDet, 0.3f)
            fail("Expected NaN detector score to fail closed")
        } catch (_: IllegalStateException) {
            // expected
        }
        val badRec = FloatBuffer.wrap(floatArrayOf(0.1f, -0.01f, 0.2f, 0.3f))
        try {
            scratch.extractLineOutput(badRec, 2) {}
            fail("Expected negative class score to fail closed")
        } catch (_: IllegalStateException) {
            // expected
        }
    }

    @Test
    fun losslessScratchCodecOutperformsBaselineCodecInMicrobenchmark() {
        val w = 960
        val h = 544
        val rng = Random(77L)
        val detBgr = ByteArray(w * h * 3)
        rng.nextBytes(detBgr)

        val detScoresArr = FloatArray(w * h) { if (it % 23 == 0) 0.72f else 0.04f }
        val detScoresDirect = ByteBuffer.allocateDirect(detScoresArr.size * 4)
            .order(ByteOrder.nativeOrder()).asFloatBuffer()
        detScoresDirect.put(detScoresArr).flip()

        val widths = intArrayOf(48, 84, 112, 160, 200, 240, 288, 320)
        val padded = 320
        val lineBgr = ByteArray(widths.sum() * RapidOcrEngine.REC_IMG_HEIGHT * 3)
        rng.nextBytes(lineBgr)

        val scratch = RapidOcrEngine.OcrScratchBuffers()
        // Warmup JIT
        repeat(8) {
            OcrTensorCodec.detectorInput(detBgr, w, h)
            OcrTensorCodec.detectorOutput(detScoresDirect.duplicate(), 0.30f)
            OcrTensorCodec.lineInput(lineBgr, widths, RapidOcrEngine.REC_IMG_HEIGHT, padded)
            scratch.fillDetectorInput(detBgr, w, h)
            scratch.extractDetectorOutput(detScoresDirect.duplicate(), 0.30f)
            scratch.fillLineInput(lineBgr, widths, RapidOcrEngine.REC_IMG_HEIGHT, padded)
        }

        val iters = 25
        val tBase0 = System.nanoTime()
        var baseSink = 0
        repeat(iters) {
            val dIn = OcrTensorCodec.detectorInput(detBgr, w, h)
            val dOut = OcrTensorCodec.detectorOutput(detScoresDirect.duplicate(), 0.30f)
            val lIn = OcrTensorCodec.lineInput(lineBgr, widths, RapidOcrEngine.REC_IMG_HEIGHT, padded)
            baseSink += dIn.size + dOut.size + lIn.size
        }
        val baseMs = (System.nanoTime() - tBase0) / 1_000_000.0

        val tOpt0 = System.nanoTime()
        var optSink = 0
        repeat(iters) {
            val dIn = scratch.fillDetectorInput(detBgr, w, h)
            val dOut = scratch.extractDetectorOutput(detScoresDirect.duplicate(), 0.30f)
            val lIn = scratch.fillLineInput(lineBgr, widths, RapidOcrEngine.REC_IMG_HEIGHT, padded)
            optSink += dIn.remaining() + dOut.size + lIn.remaining()
        }
        val optMs = (System.nanoTime() - tOpt0) / 1_000_000.0

        assertEquals(baseSink, optSink)
        val speedup = baseMs / optMs.coerceAtLeast(0.001)
        println(
            String.format(
                "[MA9-OCR-BENCH] %d frames (960x544 det + 8x320 rec): baseline=%.2fms (%.2fms/f) vs opt=%.2fms (%.2fms/f) -> %.2fx",
                iters, baseMs, baseMs / iters, optMs, optMs / iters, speedup,
            ),
        )
        assertTrue(
            "Expected optimized scratch codec (${optMs}ms) to beat baseline (${baseMs}ms)",
            optMs < baseMs,
        )
    }
}
