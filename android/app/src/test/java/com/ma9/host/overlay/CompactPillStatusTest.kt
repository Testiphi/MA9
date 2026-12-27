package com.ma9.host.overlay

import com.ma9.host.runtime.HostRunState
import org.junit.Assert.assertEquals
import org.junit.Test

class CompactPillStatusTest {

    @Test
    fun collapsedLabelUsesOnlyStateAndQueueProgress() {
        assertEquals("待命", compactStatusText(HostRunState.IDLE, false, 0, 0, 0))
        assertEquals("待命 · 已选2项", compactStatusText(HostRunState.IDLE, false, 0, 2, 2))
        assertEquals("运行中", compactStatusText(HostRunState.RUNNING, false, 1, 1, 1))
        assertEquals("运行中 1/2", compactStatusText(HostRunState.RUNNING, false, 1, 2, 2))
        assertEquals("已暂停 1/2", compactStatusText(HostRunState.PAUSED, false, 1, 2, 2))
        assertEquals("停止中", compactStatusText(HostRunState.STOPPING, false, 1, 2, 2))
        assertEquals("已停止", compactStatusText(HostRunState.STOPPED, false, 1, 2, 2))
    }

    @Test
    fun waitingForInputDistinguishesDisconnectedFromReadyToContinue() {
        assertEquals(
            "无障碍已断开，请打开设置重新开启",
            compactStatusText(HostRunState.WAITING_INPUT, false, 1, 2, 2),
        )
        assertEquals(
            "无障碍已恢复，请回到游戏后点「继续」",
            compactStatusText(HostRunState.WAITING_INPUT, true, 1, 2, 2),
        )
    }
}
