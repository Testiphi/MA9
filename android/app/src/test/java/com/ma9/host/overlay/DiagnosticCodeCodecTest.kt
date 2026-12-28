package com.ma9.host.overlay

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DiagnosticCodeCodecTest {
    @Test
    fun encodesSanitizedSummaryJournalAndAnomalyWithin3800CharCap() {
        val summary = """
            【MA9 诊断摘要】
            版本 0.2.0-beta (108) · Android API 36
            构建编号 caa024c
            屏幕 3040×1904 / 440dpi · 识别画布 1280×802
            输入通道 Shizuku 多指
            游戏渠道 华为
            不该出现的密钥 secret=abc12345 蓝币=99999
        """.trimIndent()
        val journalLines = buildList {
            add("""{"event":"bundle_context","schema_version":1,"canvas_width":1280,"canvas_height":802,"revision":"caa024c"}""")
            for (i in 1..40) {
                add("""{"event":"stage_result","page":"loot_garage","stage":"page","confirmed":true,"ocr_ms":${300 + i}}""")
            }
        }.joinToString("\n")
        val anomaly = JSONObject()
            .put("reason", "detail_spend_risk")
            .put("note", "https://secret.example/hook 蓝币 18458")
            .put("blue_tokens", 18458)
            .put("serial", "HA29ERJX")
            .toString()

        val code = DiagnosticCodeCodec.encode(summary, journalLines, anomaly)
        assertTrue(code.startsWith(DiagnosticCodeCodec.PREFIX))
        assertTrue("code length ${code.length} must be <= ${DiagnosticCodeCodec.MAX_CODE_CHARS}", code.length <= DiagnosticCodeCodec.MAX_CODE_CHARS)

        val decoded = DiagnosticCodeCodec.decode(code)
        assertEquals(1, decoded.getInt("v"))
        assertTrue(decoded.getString("summary").contains("Shizuku 多指"))
        assertFalse(decoded.getString("summary").contains("abc12345"))
        assertEquals(25, decoded.getJSONArray("journal").length())
        val decAnomaly = decoded.getJSONObject("anomaly")
        assertFalse(decAnomaly.has("blue_tokens"))
        assertFalse(decAnomaly.has("serial"))
        assertFalse(decAnomaly.getString("note").contains("secret.example"))
        assertFalse(decAnomaly.getString("note").contains("18458"))
    }

    @Test
    fun adaptiveTruncationGuaranteesCapEvenUnderHugeJournals() {
        val summary = "【MA9 诊断摘要】\n版本 0.2.0-beta (108) · Android API 32\n构建编号 caa024c\n屏幕 1600×900 / 240dpi · 识别画布 1280×720\n输入通道 免 Root 无障碍\n游戏渠道 华为"
        val hugeJournal = (1..200).joinToString("\n") { i ->
            """{"event":"stage_result","page":"p_$i","cause":"c_${i}_abcdefghij_${i * 97}","confirmed":false,"ocr_ms":${i * 17}}"""
        }
        val code = DiagnosticCodeCodec.encode(summary, hugeJournal, null)
        assertTrue(code.startsWith("MA9D1:"))
        assertTrue("code length ${code.length} exceeded cap", code.length <= DiagnosticCodeCodec.MAX_CODE_CHARS)
        val decoded = DiagnosticCodeCodec.decode(code)
        assertEquals(1, decoded.getInt("v"))
    }
}
