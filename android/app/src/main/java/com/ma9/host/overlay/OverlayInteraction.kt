package com.ma9.host.overlay

import com.ma9.host.runtime.HostRunState

internal enum class OverlayInteraction(val timeoutMs: Long) {
    CONSOLE(0L), INSPECT_HOLD(15_000L), RACE_PEEK(4_500L);

    companion object {
        const val HOLD_HINT = "展开检视挂起中 · 15s 无操作自动收起续跑"

        fun forOpen(state: HostRunState, raceInFlight: Boolean) = when {
            raceInFlight && state != HostRunState.IDLE && state != HostRunState.STOPPED -> RACE_PEEK
            state == HostRunState.RUNNING -> INSPECT_HOLD
            else -> CONSOLE
        }
    }
}

internal object OverlayLogStream {
    fun filter(snapshot: List<String>, keep: (String) -> Boolean) = snapshot.filter(keep)
    fun copy(lines: List<String>) = lines.joinToString("\n") { OverlayDiagnosticSummary.sanitizeDiagnosticText(it) }
}

/** A run's consecutive duplicate progress messages must not keep the window alive. */
internal class ActionBanner {
    companion object {
        const val DURATION_MS = 2_000L
        private val stage = Regex("""^\[([^\[\]]{1,18})]\s*(.+)$""")
        private val whitespace = Regex("""[\s\p{Zs}]+""")
        private val noise = Regex("""debug|trace|dump|诊断|调试|堆栈|shizuku|^ocr$|^宿主$""", RegexOption.IGNORE_CASE)

        fun summary(message: String): String? {
            if (message.length > 512 || '\n' in message || '\r' in message) return null
            val (tag, body) = stage.matchEntire(message.trim())?.destructured ?: return null
            if (tag.isBlank() || noise.containsMatchIn(tag) || body.startsWith("{") ||
                body.startsWith("Traceback") || body.startsWith("at ") || body.contains("Exception:")) return null
            val text = whitespace.replace("[$tag] $body", " ").trim()
            if (text.length <= 38) return text
            return text.take(37).dropLastWhile { it.isHighSurrogate() } + "…"
        }
    }

    private var last: String? = null

    fun accept(message: String, state: HostRunState, expanded: Boolean): Boolean {
        if (expanded || state == HostRunState.IDLE || state == HostRunState.STOPPED ||
            message.isBlank() || message == last) return false
        last = message
        return true
    }

    fun reset() { last = null }
}
