package com.ma9.host.runtime

import java.text.Normalizer

/**
 * Pure-JVM car slot range parser aligned with Python ``engine/car_picker/slot_ranges.py``.
 *
 * Supports mixed single slots and ranges (e.g. ``1-20``, ``1-5, 7, 10-12``),
 * ASCII & fullwidth separators (``, ， 、 ; ；`` + whitespace), and dashes
 * (``- － – — ~ ～``). Order-preserving deduplication; ignores reversed/zero/invalid
 * tokens in lenient UI mode with instant human-readable feedback.
 */
object CarSlotRangeParser {
    const val DEFAULT_MAX_PER_RANGE = 200
    const val DEFAULT_MAX_TOTAL = 500
    const val DEFAULT_EMPTY_HINT = "留空=自动挑选有油可用车"

    private val DASH_REGEX = Regex("""\s*[-－–—~～]\s*""")
    private val SEP_REGEX = Regex("""[,，、;；\s]+""")
    private val POS_INT_REGEX = Regex("""^[1-9][0-9]*$""")

    data class ParseResult(
        val slots: List<Int>,
        val ignoredTokens: List<String>,
        val truncated: Boolean,
        val summaryZh: String,
    )

    fun parse(
        raw: String?,
        maxPerRange: Int = DEFAULT_MAX_PER_RANGE,
        maxTotal: Int = DEFAULT_MAX_TOTAL,
        maxSlot: Int = maxTotal,
        emptyHint: String = DEFAULT_EMPTY_HINT,
    ): ParseResult {
        if (raw.isNullOrBlank()) {
            return ParseResult(emptyList(), emptyList(), false, emptyHint)
        }
        val normalized = DASH_REGEX.replace(
            Normalizer.normalize(raw, Normalizer.Form.NFKC).trim(),
            "-",
        )
        if (normalized.isEmpty()) {
            return ParseResult(emptyList(), emptyList(), false, emptyHint)
        }
        val out = ArrayList<Int>()
        val seen = HashSet<Int>()
        val ignored = ArrayList<String>()
        var truncated = false

        for (rawTok in SEP_REGEX.split(normalized)) {
            val tok = rawTok.trim()
            if (tok.isEmpty()) continue
            if ('-' in tok) {
                val parts = tok.split('-')
                if (parts.size != 2 || !POS_INT_REGEX.matches(parts[0]) || !POS_INT_REGEX.matches(parts[1])) {
                    ignored.add(tok)
                    continue
                }
                val lo = parts[0].toIntOrNull()
                val hi = parts[1].toIntOrNull()
                if (lo == null || hi == null || lo > hi || lo > maxSlot) {
                    ignored.add(tok)
                    continue
                }
                val cappedHi = minOf(hi, maxSlot, lo + maxPerRange - 1)
                if (cappedHi < hi) truncated = true
                for (v in lo..cappedHi) {
                    if (seen.add(v)) {
                        if (out.size >= maxTotal) {
                            truncated = true
                            break
                        }
                        out.add(v)
                    }
                }
            } else if (POS_INT_REGEX.matches(tok)) {
                val v = tok.toIntOrNull()
                if (v == null || v > maxSlot) {
                    ignored.add(tok)
                    continue
                }
                if (seen.add(v)) {
                    if (out.size >= maxTotal) {
                        truncated = true
                        continue
                    }
                    out.add(v)
                }
            } else {
                ignored.add(tok)
            }
        }
        return ParseResult(
            slots = out,
            ignoredTokens = ignored,
            truncated = truncated,
            summaryZh = formatSummaryZh(out, ignored.size, truncated, emptyHint),
        )
    }

    fun formatCompactSpec(slots: List<Int>): String {
        if (slots.isEmpty()) return ""
        return collapseRuns(slots).joinToString(",") { it.replace("~", "-") }
    }

    fun formatSummaryZh(
        slots: List<Int>,
        ignoredCount: Int = 0,
        truncated: Boolean = false,
        emptyHint: String = DEFAULT_EMPTY_HINT,
    ): String {
        if (slots.isEmpty()) {
            return if (ignoredCount > 0) "未识别到有效顺位（已忽略 $ignoredCount 处无效输入），将自动选车" else emptyHint
        }
        val runs = collapseRuns(slots)
        val shown = runs.take(8).joinToString(", ") + if (runs.size > 8) ", ..." else ""
        val extra = buildString {
            if (truncated) append("（已按上限截断）")
            if (ignoredCount > 0) append("（已略过 $ignoredCount 处无效项）")
        }
        return "已解析 ${slots.size} 个顺位：$shown$extra"
    }

    private fun collapseRuns(slots: List<Int>): List<String> {
        if (slots.isEmpty()) return emptyList()
        val parts = ArrayList<String>()
        var start = slots[0]
        var prev = slots[0]
        for (i in 1 until slots.size) {
            val cur = slots[i]
            if (cur == prev + 1) {
                prev = cur
            } else {
                parts.add(if (prev > start) "$start~$prev" else "$start")
                start = cur
                prev = cur
            }
        }
        parts.add(if (prev > start) "$start~$prev" else "$start")
        return parts
    }
}
