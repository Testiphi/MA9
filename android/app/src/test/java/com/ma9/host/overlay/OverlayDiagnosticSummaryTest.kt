package com.ma9.host.overlay

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

class OverlayDiagnosticSummaryTest {
    @Test fun indicatorsDistinguishUnverifiedFromFailureAndNeverInventLatency() {
        assertEquals(listOf("窗口全屏归位态：未核实", "触控通道存活/延迟：在线，延迟未测"),
            DiagnosticEnvironmentHealth.indicators(null, true, null))
        val blocked = DiagnosticEnvironmentHealth.indicators(false, false, 15)
        assertTrue("副屏" in blocked.first() && blocked.last().endsWith("离线"))
        val healthy = DiagnosticEnvironmentHealth.indicators(true, true, 3)
        assertTrue("未见异常" in healthy.first() && "<10ms" in healthy.last())
    }

    @Test fun environmentChecksUseOnlyCoarseWarningsAndHandleUnavailableSignals() {
        val warning = DiagnosticEnvironmentHealth.describe(5, true, 1600, 720, intArrayOf(200, 0, 800, 500))
        assertTrue("过低" in warning[0] && "虚拟屏" in warning[1] && "可能遮挡" in warning[2])
        val clear = DiagnosticEnvironmentHealth.describe(100, false, 1600, 720, intArrayOf(1500, 300, 64, 64))
        assertTrue(clear.all { "未" in it })
        val missing = DiagnosticEnvironmentHealth.describe(null, null, 0, 0, null)
        assertTrue(missing.all { "未能" in it })
        val sanitized = OverlayDiagnosticSummary.sanitizeDiagnosticText("138 0013 8000 123456789012345 /mnt/user/secret")
        assertFalse("secret" in sanitized)
        assertFalse(sanitized.any { it.isDigit() })
    }


    private fun makeRgbaFrame(
        width: Int,
        height: Int,
        extraRowPadBytes: Int = 0,
        pixelColor: (x: Int, y: Int) -> Triple<Int, Int, Int>,
    ): Pair<ByteArray, Int> {
        val rowStride = width * 4 + extraRowPadBytes
        val buf = ByteArray(rowStride * height)
        for (y in 0 until height) {
            val rowBase = y * rowStride
            for (x in 0 until width) {
                val (r, g, b) = pixelColor(x, y)
                val off = rowBase + x * 4
                buf[off] = r.toByte()
                buf[off + 1] = g.toByte()
                buf[off + 2] = b.toByte()
                buf[off + 3] = 255.toByte()
            }
        }
        return buf to rowStride
    }

    @Test
    fun sampleRgbaFrameComputesThreeZoneRgbAndLuminanceWithRowStridePadding() {
        val (bytes, stride) = makeRgbaFrame(width = 200, height = 100, extraRowPadBytes = 24) { x, y ->
            when {
                y < 8 -> Triple(20, 40, 60)          // topBar: luma = 0.299*20 + 0.587*40 + 0.114*60 = 36.3 -> 36
                x in 60 until 140 && y in 30 until 70 -> Triple(100, 150, 200) // center: luma = 141
                x in 150 until 196 && y in 78 until 96 -> Triple(200, 250, 40) // bottomRight: luma = 211
                else -> Triple(0, 0, 0)
            }
        }
        val sample = OverlayDiagnosticSummary.sampleRgbaFrame(bytes, 200, 100, stride)
        assertNotNull(sample)
        sample!!
        assertEquals(200, sample.width)
        assertEquals(100, sample.height)
        assertEquals(OverlayDiagnosticSummary.FrameRegionStats(20, 40, 60, 36), sample.topBar)
        assertEquals(OverlayDiagnosticSummary.FrameRegionStats(100, 150, 200, 141), sample.center)
        assertEquals(OverlayDiagnosticSummary.FrameRegionStats(200, 250, 40, 211), sample.bottomRight)

        // All-black frame yields 0 luminance across all 3 zones (easy black-screen diagnosis)
        val black = ByteArray(100 * 50 * 4)
        val blackSample = OverlayDiagnosticSummary.sampleRgbaFrame(black, 100, 50)
        assertNotNull(blackSample)
        assertEquals(0, blackSample!!.topBar.avgLuma)
        assertEquals(0, blackSample.center.avgLuma)
        assertEquals(0, blackSample.bottomRight.avgLuma)

        // Short / invalid buffers return null safely
        assertNull(OverlayDiagnosticSummary.sampleRgbaFrame(ByteArray(10), 100, 50))
        assertNull(OverlayDiagnosticSummary.sampleRgbaFrame(ByteArray(100), 0, 50))
    }

    @Test
    fun normalizedCanvasSizeMatchesAllSupportedAspectRatios() {
        assertEquals(1280 to 720, OverlayDiagnosticSummary.normalizedCanvasSize(1600, 900))
        assertEquals(1600 to 720, OverlayDiagnosticSummary.normalizedCanvasSize(2400, 1080))
        assertEquals(1280 to 802, OverlayDiagnosticSummary.normalizedCanvasSize(3040, 1904))
        assertEquals(720 to 1600, OverlayDiagnosticSummary.normalizedCanvasSize(1080, 2400))
    }

    @Test
    fun resolveInputChannelLabelCoversAllChannelStates() {
        assertEquals(
            "Shizuku 多指",
            OverlayDiagnosticSummary.resolveInputChannelLabel(shizukuReady = true, accessibilityReady = true),
        )
        assertEquals(
            "免 Root 无障碍",
            OverlayDiagnosticSummary.resolveInputChannelLabel(shizukuReady = false, accessibilityReady = true),
        )
        assertEquals(
            "免 Root 无障碍（主通道降级）",
            OverlayDiagnosticSummary.resolveInputChannelLabel(
                shizukuReady = true,
                accessibilityReady = true,
                degradedToAccessibility = true,
            ),
        )
        assertEquals(
            "未连接",
            OverlayDiagnosticSummary.resolveInputChannelLabel(shizukuReady = false, accessibilityReady = false),
        )
    }

    @Test
    fun sanitizeDiagnosticTextScrubsBalancesWebhookSecretsSerialsAndPaths() {
        val dirty = listOf(
            "[页面自检] 蓝币 42,066 · 金币 28,633,314 · 42,066 蓝币 · 只领免费项，0蓝币",
            "[账本] blue_tokens=42066 coins=28633314 before=[42023, 28607514] after=[42066, 28633314]",
            "[推送] 失败 https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc123 secret=TopSecret99 密钥：myKey88 Authorization: Bearer eyJhbGciOiJIUzI1NiJ9",
            "[设备] serial=HA29ERJX device HA29ERJX R5CR30ABC12 uid=88776655 账号:player001 192.168.1.42:5555 127.0.0.1:16384",
            "[路径] /data/user/0/com.ma9.host/files/ma9_data/config/webhook.json C:\\Users\\alice\\ma9\\secret.json",
        ).joinToString("\n")

        val clean = OverlayDiagnosticSummary.sanitizeDiagnosticText(dirty)

        for (leaked in listOf(
            "42,066", "42066", "42023", "28,633,314", "28633314", "28607514",
            "qyapi.weixin.qq.com", "abc123", "TopSecret99", "myKey88", "eyJhbGciOiJIUzI1NiJ9",
            "HA29ERJX", "R5CR30ABC12", "88776655", "player001", "192.168.1.42", "alice", "webhook.json",
        )) {
            assertFalse("Sensitive token leaked: $leaked\n$clean", clean.contains(leaked))
        }
        // Zero-spend copy & harmless placeholders remain readable
        assertTrue(clean.contains("0蓝币"))
        assertTrue(clean.contains("[已隐藏链接]"))
        assertTrue(clean.contains("[已隐藏密钥]"))
        assertTrue(clean.contains("[已隐藏余额]"))
        assertTrue(clean.contains("[本地回环]"))
    }

    @Test
    fun formatSummaryCardIncludesRequiredFieldsAndCapsAt15SanitizedKeyLogs() {
        val rawLogs = mutableListOf<String>()
        for (i in 1..20) {
            rawLogs.add("[18:00:${String.format("%02d", i)}] [步骤$i] 蓝币 42,066 推进")
            rawLogs.add("[18:00:${String.format("%02d", i)}] 点击 (640, 360)") // verbose tap should be filtered out
        }
        rawLogs.add("[18:01:01] [推送] webhook=https://example.com/hook secret=xyz999")
        rawLogs.add("[18:01:02] [安全停机] serial=HA29ERJX 无障碍断开超时")

        val frameSample = OverlayDiagnosticSummary.FrameSampleSummary(
            width = 1600,
            height = 720,
            topBar = OverlayDiagnosticSummary.FrameRegionStats(28, 34, 42, 33),
            center = OverlayDiagnosticSummary.FrameRegionStats(112, 126, 145, 124),
            bottomRight = OverlayDiagnosticSummary.FrameRegionStats(195, 248, 40, 211),
        )
        val card = OverlayDiagnosticSummary.formatSummaryCard(
            OverlayDiagnosticSummary.DiagnosticInput(
                versionName = "0.5.76-gui",
                versionCode = 101,
                manufacturer = "Xiaomi",
                model = "Xiaomi 2304FPN6DC",
                androidRelease = "14",
                sdkInt = 34,
                displayWidth = 2400,
                displayHeight = 1080,
                displayDpi = 440,
                captureWidth = 1600,
                captureHeight = 720,
                inputChannelLabel = "免 Root 无障碍",
                touchOnline = true,
                gamePackage = "com.aligames.kuang.kybc.huawei",
                gameChannelLabel = "华为",
                frameSample = frameSample,
                lastStopReason = "无障碍断开超时，已安全停机（蓝币 42,066）",
                recentLogs = rawLogs,
            ),
        )

        assertTrue(card.contains("【MA9 诊断摘要】"))
        assertTrue("窗口全屏归位态" in card && "触控通道存活/延迟：在线" in card)
        assertTrue(card.contains("版本：0.5.76-gui (101)"))
        assertTrue(card.contains("机型：Xiaomi 2304FPN6DC · Android 14 (API 34)"))
        assertTrue(card.contains("屏幕：2400×1080 / 440dpi → 归一 1600×720"))
        assertTrue(card.contains("输入通道：免 Root 无障碍"))
        assertTrue(card.contains("游戏渠道：华为（com.aligames.kuang.kybc.huawei）"))
        assertTrue(card.contains("顶栏 RGB(28,34,42)/亮33 · 中区 RGB(112,126,145)/亮124 · 右下 RGB(195,248,40)/亮211"))
        assertTrue(card.contains("最近停机：无障碍断开超时，已安全停机"))
        assertTrue(card.contains("最近关键日志（共 15 条）："))
        assertFalse(card.contains("点击 (640, 360)"))
        assertFalse(card.contains("步骤1]"))
        assertTrue(card.contains("步骤20]"))
        assertFalse(card.contains("42,066"))
        assertFalse(card.contains("example.com"))
        assertFalse(card.contains("xyz999"))
        assertFalse(card.contains("HA29ERJX"))
    }

    @Test
    fun readsSelectedGameChannelAndSanitizedPlayerStopFromDisk() {
        val dir = Files.createTempDirectory("ma9-diag-test").toFile()
        try {
            File(dir, "config").mkdirs()
            File(dir, "debug").mkdirs()
            File(dir, "config/game_channel.json").writeText(
                """{"selected_package":"com.aligames.kuang.kybc.huawei","selected_channel":"华为"}""",
                Charsets.UTF_8,
            )
            File(dir, "debug/player-stop.json").writeText(
                """{"reason":"画面未确认","advice":"回主页重试 https://evil.example/a","code":"stopped"}""",
                Charsets.UTF_8,
            )
            val (pkg, label) = OverlayDiagnosticSummary.readSelectedGameChannel(dir)
            assertEquals("com.aligames.kuang.kybc.huawei", pkg)
            assertEquals("华为", label)

            val stop = OverlayDiagnosticSummary.readLastPlayerStopReason(dir)
            assertTrue(stop.contains("画面未确认"))
            assertFalse(stop.contains("evil.example"))
        } finally {
            dir.deleteRecursively()
        }
    }
}
