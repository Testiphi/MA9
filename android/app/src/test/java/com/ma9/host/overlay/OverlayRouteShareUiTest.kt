package com.ma9.host.overlay

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Pure JVM checks for MA9R1 clipboard extraction and plain-Chinese status copy. */
class OverlayRouteShareUiTest {
    @Test
    fun copiesOnlyAnExplicitValidExportAndLeavesTheClipboardAloneOnFailure() {
        val captured = mutableListOf<String>()
        val code = "MA9R1:abc_DEF-012"
        val msg = OverlayRouteShareUi.copyCurrent(true, code, "未来之路") { captured.add(it) }
        assertEquals("已复制「未来之路」路线码", msg)
        for (bad in listOf("", "说明 $code", "$code!", "MA9R1:", "MA9R1:" + "x".repeat(24571))) {
            assertFalse(OverlayRouteShareUi.copyCurrent(true, bad, "") { captured.add(it) }.contains("已复制"))
        }
        OverlayRouteShareUi.copyCurrent(false, code, "") { captured.add(it) }
        assertEquals(listOf(code), captured)
        val failed = OverlayRouteShareUi.copyCurrent(true, code, "") { error("denied") }
        assertEquals("复制失败，请稍后重试", failed)
    }

    @Test
    fun extractsDirectAndChatWrappedCodesWithoutTruncatingMalformedPrefix() {
        assertEquals(
            "MA9R1:Abc_123-xyz",
            OverlayRouteShareUi.extractCodeInput("  MA9R1:Abc_123-xyz  ", "ignored"),
        )
        assertEquals(
            "MA9R1:Abc_123-xyz",
            OverlayRouteShareUi.extractCodeInput("", "冰火岛推荐路线：\nMA9R1:Abc_123-xyz\n直接复制导入"),
        )
        // Malformed code starting with MA9R1: stays verbatim so Python fails closed.
        assertEquals(
            "MA9R1:Abc!tampered",
            OverlayRouteShareUi.extractCodeInput("MA9R1:Abc!tampered", ""),
        )
        assertEquals("", OverlayRouteShareUi.extractCodeInput("   ", "  "))
    }

    @Test
    fun formatsPlainChineseStatusWithoutDeveloperJargon() {
        val defaultLine = OverlayRouteShareUi.formatStatusLine(
            active = false,
            valid = true,
            strategyTracks = 0,
            lootRoutes = 0,
            fileCount = 0,
            packVersion = "builtin",
        )
        assertEquals("当前使用内置默认路线（未覆写赛道 / 战利品）", defaultLine)

        val importedLine = OverlayRouteShareUi.formatStatusLine(
            active = true,
            valid = true,
            strategyTracks = 3,
            lootRoutes = 2,
            fileCount = 2,
            packVersion = "route-20261227-abcd1234",
        )
        assertEquals("已生效：覆写赛道 3 条 · 战利品路线 2 条", importedLine)

        val packOnlyLine = OverlayRouteShareUi.formatStatusLine(
            active = true,
            valid = true,
            strategyTracks = 0,
            lootRoutes = 0,
            fileCount = 18,
            packVersion = "0.1.0",
        )
        assertTrue(packOnlyLine.contains("0.1.0"))
        assertTrue(packOnlyLine.contains("18 项"))

        val invalidLine = OverlayRouteShareUi.formatStatusLine(
            active = false,
            valid = false,
            strategyTracks = 0,
            lootRoutes = 0,
            fileCount = 0,
            packVersion = "broken",
        )
        assertTrue(invalidLine.contains("内置默认路线"))

        val forbidden = listOf("SHA-256", "JSON", "base64", "zlib", "strategy_v2", "daily_loot", "overrides")
        for (line in listOf(defaultLine, importedLine, packOnlyLine, invalidLine)) {
            for (term in forbidden) {
                assertFalse("unexpected jargon $term in $line", line.contains(term, ignoreCase = true))
            }
        }
    }
}
