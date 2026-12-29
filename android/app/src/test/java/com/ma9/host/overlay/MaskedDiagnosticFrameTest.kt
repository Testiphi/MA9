package com.ma9.host.overlay

import com.ma9.host.capture.ScreenCaptureManager
import java.io.File
import java.nio.file.Files
import java.util.zip.ZipFile
import java.io.InputStream
import org.junit.Assert.*
import org.junit.Test

class MaskedDiagnosticFrameTest {
    private fun capture(width: Int, height: Int, pad: Int): ScreenCaptureManager.RgbaFrame {
        val stride = width * 4 + pad
        // Final row need not have trailing GPU padding.
        val bytes = ByteArray(stride * height - pad) { 0x5a }
        for (y in 0 until height) {
            for (x in 0 until width) {
                val off = y * stride + x * 4
                bytes[off] = 0x11
                bytes[off + 1] = 0x45
                bytes[off + 2] = 0x67
                bytes[off + 3] = 0
            }
        }
        return ScreenCaptureManager.RgbaFrame(width, height, stride, bytes, 0L)
    }

    @Test fun opaqueMaskStripsPaddingAndDoesNotChangeTheSource() {
        val f = capture(11, 7, 19)
        val original = f.rgbaBytes.copyOf()
        val out = DiagnosticBundlePackager.maskTopBarRgba(f.rgbaBytes, f.width, f.height, f.rowStride)!!
        assertArrayEquals(original, f.rgbaBytes)
        assertEquals(11 * 7 * 4, out.size)
        for (y in 0 until 7) for (x in 0 until 11) {
            val off = (y * 11 + x) * 4
            val expected = if (x >= 2 && y < 2) byteArrayOf(0, 0, 0, -1) else byteArrayOf(17, 69, 103, -1)
            assertArrayEquals(expected, out.copyOfRange(off, off + 4))
        }
        assertNull(DiagnosticBundlePackager.maskTopBarRgba(original.copyOf(original.size - 1), 11, 7, f.rowStride))
        assertNull(DiagnosticBundlePackager.maskTopBarRgba(original, Int.MAX_VALUE, 1, 8))
        assertNull(DiagnosticBundlePackager.maskTopBarRgba(original, 11, 7, 42))
    }

    @Test fun explicitZipContainsOnlyTheMaskedReplayablePngAndAllowedFieldsAcrossLayouts() {
        val root = Files.createTempDirectory("ma9-masked").toFile()
        try {
            for ((w, h) in listOf(1280 to 720, 1280 to 802, 1600 to 720)) {
                val frame = capture(w, h, 44)
                val canvas = DiagnosticEngineJournal.Canvas(w, h, 0, 0, "0.2.1", 106)
                val out = File(root, "masked-$w-$h.zip")
                val summary = "【MA9 诊断摘要】\nPrivateUser99\n余额 4321999\n游戏渠道 华为"
                val result = DiagnosticBundlePackager.writeMaskedFrameZip(out, summary, root, canvas, frame)
                assertTrue(result.hasScreenshot && result.topBarMasked)
                assertEquals(w to h, result.frameWidth to result.frameHeight)
                ZipFile(out).use { zip ->
                    // Android's compile classpath excludes java.desktop. The JVM test runner supplies ImageIO.
                    val read = Class.forName("javax.imageio.ImageIO").getMethod("read", InputStream::class.java)
                    val image = zip.getInputStream(zip.getEntry("latest_frame.png")).use { read.invoke(null, it) }
                    val rgb = image.javaClass.getMethod("getRGB", Integer.TYPE, Integer.TYPE)
                    assertEquals(w, image.javaClass.getMethod("getWidth").invoke(image))
                    assertEquals(h, image.javaClass.getMethod("getHeight").invoke(image))
                    val cutoff = (h + 4) / 5
                    for (xy in listOf(w / 4 to 0, w - 1 to 0, w - 1 to cutoff - 1, w / 2 to cutoff - 1)) {
                        assertEquals(0xff000000.toInt(), rgb.invoke(image, xy.first, xy.second))
                    }
                    for (xy in listOf(w / 4 - 1 to 0, w - 1 to cutoff, w - 1 to h - 1)) {
                        assertEquals(0xff114567.toInt(), rgb.invoke(image, xy.first, xy.second))
                    }
                    assertNull(zip.getEntry("frame_note.txt"))
                    assertEquals(listOf("latest_frame.png"), zip.entries().asSequence()
                        .map { it.name }.filter { it.endsWith(".png") }.toList())
                    val text = zip.getInputStream(zip.getEntry("summary.txt")).bufferedReader().use { it.readText() }
                    assertEquals("【MA9 诊断摘要】\n游戏渠道 华为\n暂无可导出的发车记录\n最近状态变化（由早到晚，最多 6 次）：暂无记录", text)
                }
                assertEquals(0x11, frame.rgbaBytes[(w - 1) * 4].toInt())
                val plain = DiagnosticBundlePackager.writeShareableZip(File(root, "plain.zip"), summary, root, canvas)
                assertFalse(plain.hasScreenshot || plain.topBarMasked)
                ZipFile(plain.file).use { assertNull(it.getEntry("latest_frame.png")) }
            }
        } finally {
            root.deleteRecursively()
        }
    }

    @Test fun portraitAndIncompleteBuffersCannotWriteEvenOneByte() {
        val root = Files.createTempDirectory("ma9-invalid-diag").toFile()
        try {
            val output = File(root, "invalid.zip")
            for (frame in listOf(capture(9, 16, 0), capture(16, 9, 0).copy(rgbaBytes = ByteArray(5)))) {
                val canvas = DiagnosticEngineJournal.Canvas(frame.width, frame.height, 0, 0, "0.2.1", 106)
                val call = runCatching {
                    DiagnosticBundlePackager.writeMaskedFrameZip(output, "", root, canvas, frame)
                }
                assertTrue(call.isFailure)
                assertFalse(output.exists())
            }
        } finally {
            root.deleteRecursively()
        }
    }
}
