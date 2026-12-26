package com.ma9.host.input

import org.junit.Assert.*
import org.junit.Test

class BoundGameClientTest {
    private val host = "com.ma9.host.debug"
    private var game = "com.aligames.kuang.kybc.vivo"
    private val user = 10336
    private var foreground = "$game/.MainActivity"
    private var launcher = foreground
    private var second = ""
    private var who = "0"
    private var gameUid = 10512
    private var apk = "package:/data/app/abc/base.apk"
    private var home = "launcher/.Desktop"
    private var now = 200L
    private val operations = mutableListOf<List<String>>()

    private val client = BoundGameClient(host, { now }) { a ->
        when {
            a == listOf("cmd", "activity", "get-current-user") -> who
            a == listOf("dumpsys", "activity", "activities") ->
                "topResumedActivity=ActivityRecord{f99 u0 $foreground t33}\n$second"
            a.take(3) == listOf("cmd", "package", "resolve-activity") ->
                when (a.last()) {
                    game -> launcher
                    "android.intent.category.HOME" -> home
                    else -> null
                }
            a.take(3) == listOf("cmd", "package", "list") ->
                when (a.last()) {
                    host -> "package:$host uid:$user"
                    game -> "package:$game uid:$gameUid"
                    else -> null
                }
            a.take(3) == listOf("cmd", "package", "path") -> apk
            a.first() == "am" -> {
                operations.add(a)
                if (a[1] == "force-stop") "" else "Starting: Intent { cmp=${a.last()} }"
            }
            else -> error("Unexpected operation")
        }
    }

    @Test fun exactSameClientAndSingleUse() {
        assertFalse(client.closeCurrent(user))
        assertFalse(client.reopen(user))
        assertEquals(game, client.inspect(user))
        assertTrue(client.closeCurrent(user))
        foreground = home
        assertTrue(client.reopen(user))
        assertFalse(client.reopen(user))
        assertFalse(client.closeCurrent(user))
        assertEquals(listOf("am", "force-stop", "--user", "0", game), operations.first())
        assertEquals(listOf("am", "start", "--user", "0", "-a", "android.intent.action.MAIN",
            "-c", "android.intent.category.LAUNCHER", "-n", "$game/.MainActivity"), operations.last())
        assertEquals(2, operations.size)
    }

    @Test fun supportAllTwelveMainlandPackagesAndRejectInternational() {
        assertEquals(12, BoundGameClient.MAINLAND_CHANNELS.size)
        assertTrue("com.aligames.kuang.kybc.bilibilj" in BoundGameClient.MAINLAND_CHANNELS)
        assertTrue("com.aligames.kuang.kybc.bilibili" in BoundGameClient.MAINLAND_CHANNELS)
        assertTrue("com.aligames.kuang.kybc.tap" in BoundGameClient.MAINLAND_CHANNELS)
        for ((pkg, spec) in BoundGameClient.MAINLAND_CHANNELS) {
            for (fgAct in spec.foregroundActivities) {
                operations.clear()
                game = pkg
                launcher = "$pkg/${spec.launcherActivity}"
                foreground = "$pkg/$fgAct"
                assertEquals(pkg, client.inspect(user))
                assertTrue(client.closeCurrent(user))
                foreground = home
                assertTrue(client.reopen(user))
                assertEquals("$pkg/${spec.launcherActivity}", operations.last().last())
            }
        }
        for (intl in listOf(
            "com.gameloft.android.ANMP.GloftA9HM",
            "com.gameloft.android.ANMP.GloftA9SS",
            "com.gameloft.android.ANMP.GloftAKAS",
        )) {
            game = intl
            launcher = "$intl/.MainActivity"
            foreground = launcher
            assertEquals("", client.inspect(user))
        }
    }

    @Test fun rejectForeignOwnerOrOtherUser() {
        assertEquals("", client.inspect(2000))
        assertEquals("", client.inspect(user + 1))
        who = "10"
        assertEquals("", client.inspect(user))
        who = "0"
        second = "mResumedActivity: ActivityRecord{f u10 $foreground t3}"
        assertEquals("", client.inspect(user))
        assertTrue(operations.isEmpty())
    }

    @Test fun rejectChangedForegroundIdentityAndStaleReview() {
        assertEquals(game, client.inspect(user))
        foreground = "com.android.settings/.Settings"
        assertFalse(client.closeCurrent(user))
        assertEquals("", client.inspect(user))
        foreground = "$game/.MainActivity"
        assertEquals(game, client.inspect(user))
        launcher = "$game/.Proxy"
        assertFalse(client.closeCurrent(user))
        assertEquals("", client.inspect(user))
        launcher = foreground
        assertEquals(game, client.inspect(user))
        now += 15001
        assertFalse(client.closeCurrent(user))
        assertEquals(game, client.inspect(user))
        gameUid++
        assertFalse(client.closeCurrent(user))
        assertEquals(game, client.inspect(user))
        second = "mResumedActivity: ActivityRecord{f u0 $home t3}"
        assertFalse(client.closeCurrent(user))
        assertTrue(operations.isEmpty())
    }

    @Test fun noRelaunchFromAnotherAppOrAfterAnUpgrade() {
        assertEquals(game, client.inspect(user))
        assertTrue(client.closeCurrent(user))
        foreground = "other/.Main"
        assertFalse(client.reopen(user))
        foreground = home
        assertFalse(client.reopen(user))
        foreground = launcher
        assertEquals(game, client.inspect(user))
        assertTrue(client.closeCurrent(user))
        foreground = home
        apk = "package:/data/app/new/base.apk"
        assertFalse(client.reopen(user))
        assertTrue(operations.all { it[1] == "force-stop" })
    }

    @Test fun reopenAllowedFromOwnHostPackage() {
        assertEquals(game, client.inspect(user))
        assertTrue(client.closeCurrent(user))
        foreground = "$host/com.ma9.host.ui.MainActivity"
        assertTrue(client.reopen(user))
        assertEquals(2, operations.size)
        assertEquals("start", operations.last()[1])
    }
}
