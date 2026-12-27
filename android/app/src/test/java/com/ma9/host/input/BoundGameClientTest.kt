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

    private val client = BoundGameClient(host) { a ->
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
            else -> error("Unexpected operation")
        }
    }

    @Test fun inspectionUsesQueriesOnlyAndDoesNotRetainStaleIdentity() {
        assertEquals(game, client.inspect(user))
        foreground = home
        assertEquals("", client.inspect(user))
        foreground = launcher
        assertEquals(game, client.inspect(user))
    }

    @Test fun supportAllTwelveMainlandPackagesAndRejectInternational() {
        assertEquals(12, BoundGameClient.MAINLAND_CHANNELS.size)
        assertTrue("com.aligames.kuang.kybc.bilibilj" in BoundGameClient.MAINLAND_CHANNELS)
        assertTrue("com.aligames.kuang.kybc.bilibili" in BoundGameClient.MAINLAND_CHANNELS)
        assertTrue("com.aligames.kuang.kybc.tap" in BoundGameClient.MAINLAND_CHANNELS)
        for ((pkg, spec) in BoundGameClient.MAINLAND_CHANNELS) {
            for (fgAct in spec.foregroundActivities) {
                game = pkg
                launcher = "$pkg/${spec.launcherActivity}"
                foreground = "$pkg/$fgAct"
                assertEquals(pkg, client.inspect(user))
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
    }

    @Test fun rejectAmbiguousForegroundAndUnverifiedInstall() {
        assertEquals(game, client.inspect(user))
        foreground = "com.android.settings/.Settings"
        assertEquals("", client.inspect(user))
        foreground = launcher
        second = "mResumedActivity: ActivityRecord{f u0 $home t3}"
        assertEquals("", client.inspect(user))
        second = ""
        launcher = "$game/.Proxy"
        assertEquals("", client.inspect(user))
        launcher = foreground
        apk = "package:/data/local/tmp/base.apk"
        assertEquals("", client.inspect(user))
        apk = "package:/data/app/abc/base.apk"
        gameUid = 2000
        assertEquals("", client.inspect(user))
    }
}
