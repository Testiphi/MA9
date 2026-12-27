package com.ma9.host.overlay

/**
 * Pure JVM helper for MA9R1 clipboard extraction and plain-Chinese status copy (zero jargon).
 */
internal object OverlayRouteShareUi {
    private val TOKEN_REGEX = Regex("""MA9R1:[A-Za-z0-9_-]+""")

    fun extractCodeInput(boxText: String, clipText: String): String {
        val raw = boxText.trim().ifEmpty { clipText.trim() }
        if (raw.isEmpty() || raw.startsWith("MA9R1:")) return raw
        val token = TOKEN_REGEX.find(raw)?.value
        return token ?: raw
    }

    fun copyCurrent(ok: Boolean, code: String, title: String, write: (String) -> Unit): String {
        if (!ok || code.length > 24_576 || !TOKEN_REGEX.matches(code)) return "暂无可复制的路线，请先导入有效路线码"
        return runCatching {
            write(code)
            if (title.isBlank()) "已复制路线码" else "已复制「$title」路线码"
        }.getOrDefault("复制失败，请稍后重试")
    }

    fun formatStatusLine(
        active: Boolean,
        valid: Boolean,
        strategyTracks: Int,
        lootRoutes: Int,
        fileCount: Int,
        packVersion: String,
        statusZh: String = "",
    ): String {
        if (statusZh.isNotBlank()) return statusZh
        if (!valid) return "路线文件校验异常，已回退内置默认路线"
        if (strategyTracks > 0 || lootRoutes > 0) {
            val parts = buildList {
                if (strategyTracks > 0) add("覆写赛道 $strategyTracks 条")
                if (lootRoutes > 0) add("战利品路线 $lootRoutes 条")
            }
            return "已生效：${parts.joinToString(" · ")}"
        }
        if (active) {
            val ver = packVersion.ifBlank { "自定义" }
            return "已启用外置规则包（$ver，$fileCount 项），暂无单独导入路线"
        }
        return "当前使用内置默认路线（未覆写赛道 / 战利品）"
    }
}
