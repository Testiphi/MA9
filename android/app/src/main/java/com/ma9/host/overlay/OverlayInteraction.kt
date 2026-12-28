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
