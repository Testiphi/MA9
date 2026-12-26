package com.ma9.host.overlay

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files
import java.util.zip.ZipFile

class DiagnosticBundlePackagerTest {

    @Test
    fun packOpaqueTightRgbaStripsRowPaddingAndForcesOpaqueAlpha() {
        val width = 3
        val height = 2
        val rowStride = width * 4 + 8 // 8 bytes GPU row alignment padding
        val raw = ByteArray(rowStride * height)

        // Row 0 pixel (0,0) = (10,20,30,0), pixel (2,0) = (40,50,60,128)
        raw[0] = 10; raw[1] = 20; raw[2] = 30; raw[3] = 0
        raw[8] = 40; raw[9] = 50; raw[10] = 60; raw[11] = 128.toByte()
        // Row 1 pixel (1,1) = (70,80,90,0)
        val r1 = rowStride
        raw[r1 + 4] = 70; raw[r1 + 5] = 80; raw[r1 + 6] = 90; raw[r1 + 7] = 0

        val tight = DiagnosticBundlePackager.packOpaqueTightRgba(raw, width, height, rowStride)
        assertNotNull(tight)
        tight!!
        assertEquals(width * height * 4, tight.size)

        // Row 0 pixel 0
        assertEquals(10, tight[0].toInt() and 0xFF)
        assertEquals(20, tight[1].toInt() and 0xFF)
        assertEquals(30, tight[2].toInt() and 0xFF)
        assertEquals(255, tight[3].toInt() and 0xFF)
        // Row 0 pixel 2
        assertEquals(40, tight[8].toInt() and 0xFF)
        assertEquals(50, tight[9].toInt() and 0xFF)
        assertEquals(60, tight[10].toInt() and 0xFF)
        assertEquals(255, tight[11].toInt() and 0xFF)
        // Row 1 pixel 1
        val dstR1 = width * 4
        assertEquals(70, tight[dstR1 + 4].toInt() and 0xFF)
        assertEquals(80, tight[dstR1 + 5].toInt() and 0xFF)
        assertEquals(90, tight[dstR1 + 6].toInt() and 0xFF)
        assertEquals(255, tight[dstR1 + 7].toInt() and 0xFF)

        // Invalid dimensions or truncated buffers return null safely
        assertNull(DiagnosticBundlePackager.packOpaqueTightRgba(ByteArray(4), 3, 2, rowStride))
        assertNull(DiagnosticBundlePackager.packOpaqueTightRgba(raw, 0, 2, rowStride))
        assertNull(DiagnosticBundlePackager.packOpaqueTightRgba(raw, 3, 2, 8))
    }

    @Test
    fun writeDiagnosticZipBundlesSanitizedSummaryLogsAndOriginalPng() {
        val dir = Files.createTempDirectory("ma9-bundle-test").toFile()
        try {
            val fakePng = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 1, 2, 3, 4)
            val outZip = File(dir, "ma9-diag-20261227-010000.zip")
            val result = DiagnosticBundlePackager.writeDiagnosticZip(
                outputFile = outZip,
                summaryText = "【MA9 诊断摘要】\n屏幕：2800×1260 / 560dpi\n蓝币 42,066 https://secret.example/hook",
                rawLogs = listOf(
                    "[01:00:01] [宿主] 蓝币 42,066 金币 28,633,314 secret=TopSecret99",
                    "   ",
                    "[01:00:02] [推送] webhook=https://qyapi.weixin.qq.com/send?key=abc123 serial=HA29ERJX",
                ),
                pngBytes = fakePng,
                frameWidth = 1600,
                frameHeight = 720,
            )

            assertTrue(result.file.isFile)
            assertTrue(result.sizeBytes > 0L)
            assertTrue(result.hasScreenshot)
            assertEquals(2, result.sanitizedLogCount)
            assertEquals(1600, result.frameWidth)
            assertEquals(720, result.frameHeight)

            ZipFile(outZip).use { zf ->
                val summaryEntry = zf.getEntry(DiagnosticBundlePackager.ENTRY_SUMMARY)
                val logsEntry = zf.getEntry(DiagnosticBundlePackager.ENTRY_RECENT_LOGS)
                val pngEntry = zf.getEntry(DiagnosticBundlePackager.ENTRY_LATEST_FRAME)
                assertNotNull(summaryEntry)
                assertNotNull(logsEntry)
                assertNotNull(pngEntry)
                assertNull(zf.getEntry(DiagnosticBundlePackager.ENTRY_FRAME_NOTE))

                val summary = zf.getInputStream(summaryEntry).readBytes().toString(Charsets.UTF_8)
                val logs = zf.getInputStream(logsEntry).readBytes().toString(Charsets.UTF_8)
                val png = zf.getInputStream(pngEntry).readBytes()

                assertTrue(summary.contains("2800×1260 / 560dpi"))
                assertFalse(summary.contains("42,066"))
                assertFalse(summary.contains("secret.example"))

                assertFalse(logs.contains("42,066"))
                assertFalse(logs.contains("28,633,314"))
                assertFalse(logs.contains("TopSecret99"))
                assertFalse(logs.contains("abc123"))
                assertFalse(logs.contains("HA29ERJX"))
                assertTrue(logs.contains("[已隐藏余额]"))
                assertTrue(logs.contains("[已隐藏密钥]"))
                assertArrayEquals(fakePng, png)
            }
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun writeDiagnosticZipHandlesMissingFrameAndPrunesOlderBundles() {
        val dir = Files.createTempDirectory("ma9-bundle-prune").toFile()
        try {
            val unrelated = File(dir, "keep-me.txt").apply { writeText("ok") }
            for (i in 1..7) {
                val f = File(dir, "ma9-diag-20261227-01000$i.zip")
                DiagnosticBundlePackager.writeDiagnosticZip(
                    outputFile = f,
                    summaryText = "summary-$i",
                    rawLogs = emptyList(),
                    pngBytes = null,
                    maxRetained = 3,
                )
                f.setLastModified(1_700_000_000_000L + i * 1000L)
            }

            val remaining = dir.listFiles()
                ?.filter { it.name.startsWith("ma9-diag-") && it.name.endsWith(".zip") }
                ?.map { it.name }
                ?.sorted()
                .orEmpty()
            assertEquals(3, remaining.size)
            assertTrue(remaining.contains("ma9-diag-20261227-010007.zip"))
            assertTrue(unrelated.isFile)

            ZipFile(File(dir, "ma9-diag-20261227-010007.zip")).use { zf ->
                assertNull(zf.getEntry(DiagnosticBundlePackager.ENTRY_LATEST_FRAME))
                assertNotNull(zf.getEntry(DiagnosticBundlePackager.ENTRY_FRAME_NOTE))
            }
        } finally {
            dir.deleteRecursively()
        }
    }
}
