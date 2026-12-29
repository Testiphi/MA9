package com.ma9.host.overlay

import com.ma9.host.runtime.HostRunState
import org.junit.Assert.*
import org.junit.Test

class ActionBannerTest {
    @Test fun oneLineProgressOnly() {
        assertEquals("[车辆战利品] 第 2 局 +4200", ActionBanner.summary(" [车辆战利品] 第  2\t局   +4200 "))
        for (tag in listOf("每日赛事", "多人游戏", "启动", "继续", "停止中", "队列 2/3")) {
            assertEquals("[$tag] 进度", ActionBanner.summary("[$tag]进度"))
        }
        val shortened = requireNotNull(ActionBanner.summary("[启动] " + "继续".repeat(30)))
        assertEquals(38, shortened.length)
        assertTrue(shortened.endsWith("…"))
        for (line in listOf("raw log", "[任务]  ", "[DEBUG] dump", "[诊断] 记录", "[OCR] 25ms",
                "[任务] Traceback …", "[任务] {\"raw\":true}", "[任务] first\nsecond", "[任务] java.lang.Exception: oh")) {
            assertNull(line, ActionBanner.summary(line))
        }
    }

    @Test fun onlyNewStagesGetTwoSecondsAndOnlyOutsideTheConsoleDuringRuns() {
        assertEquals(2000L, ActionBanner.DURATION_MS)
        val banner = ActionBanner()
        for (state in HostRunState.values()) {
            assertFalse(banner.accept("领取", state, expanded = true))
            if (state == HostRunState.IDLE || state == HostRunState.STOPPED) {
                assertFalse(banner.accept("领取", state, expanded = false))
            } else {
                assertTrue(banner.accept("领取", state, expanded = false))
                assertFalse(banner.accept("领取", state, expanded = false))
                assertTrue(banner.accept("结算", state, expanded = false))
            }
            banner.reset()
        }
    }
}
