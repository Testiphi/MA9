package com.ma9.host.service

import com.ma9.host.input.BoundGameClient
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class GameRunStartTest {
    @get:Rule val temp = TemporaryFolder()
    private val game = BoundGameClient.HUAWEI_GAME
    private val vivo = "com.aligames.kuang.kybc.vivo"

    @Test fun onlySelectAnInstalledMainlandGameWithoutGuessingTheChannel() {
        val root = temp.root
        val both = listOf(game, vivo)
        assertEquals("", GameRunStart.target(root, both))
        assertEquals("", GameRunStart.target(root, emptyList()))
        assertEquals(game, GameRunStart.target(root, listOf(game)))
        val config = temp.newFolder("config").resolve("game_channel.json")
        config.writeText("""{"selected_package":"$game"}""")
        assertEquals(game, GameRunStart.target(root, both))
        assertEquals("", GameRunStart.target(root, listOf(vivo)))
        config.writeText("""{"selected_package":"com.android.settings"}""")
        assertEquals("", GameRunStart.target(root, both + "com.android.settings"))
        config.writeText("{")
        assertEquals("", GameRunStart.target(root, listOf(game)))
    }

    @Test fun onlyForegroundHostLaunchesAndOnlySuccessfulLaunchWaits() {
        val launches = mutableListOf<String>()
        val waits = mutableListOf<Long>()
        fun start(target: String = game, foreground: Boolean = true, success: Boolean = true) {
            GameRunStart.bringToFront(target, foreground, { false }, { waits.add(it) }) {
                launches.add(it)
                success
            }
        }
        start(foreground = false)
        start("")
        start("com.tencent.mm")
        assertTrue(launches.isEmpty())
        start(success = false)
        assertTrue(waits.isEmpty())
        start()
        assertEquals(listOf(game, game), launches)
        assertEquals(List(10) { 150L }, waits)
    }

    @Test fun stoppingPreventsLaunchAndInterruptsStartupWait() {
        var elapsed = 0L
        var launches = 0
        repeat(2) {
            GameRunStart.bringToFront(game, true, { elapsed >= 300L }, { elapsed += it }) {
                launches++
                true
            }
        }
        assertEquals(1, launches)
        assertEquals(300L, elapsed)
    }
}
