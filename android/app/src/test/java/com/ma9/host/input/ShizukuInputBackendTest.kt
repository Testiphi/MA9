package com.ma9.host.input

import com.ma9.host.input.ShizukuInputBackend.Companion.openManager
import com.ma9.host.input.ShizukuInputBackend.Companion.awaitBinding
import com.ma9.host.input.ShizukuInputBackend.Companion.preferService
import org.junit.Assert.*
import org.junit.Test

class ShizukuInputBackendTest {
    @Test fun unknownOrHeldEmptyFocusCannotSuspendTheGame() {
        val target = BoundGameClient.HUAWEI_GAME
        fun lost(window: String?, held: Boolean = false) = ShizukuInputBackend.leftTarget(target, window, held)
        assertFalse(lost(null))
        assertFalse(lost("", true))
        assertFalse(lost(target))
        assertTrue(lost(""))
        assertTrue(lost(BoundGameClient.MAINLAND_CHANNELS.keys.first { it != target }, true))
    }

    @Test fun idleTimeoutRebindsExactlyOnceAndIgnoresLateReplyForBothPrivileges() {
        for (uid in listOf(0, 2000)) {
            val jobs = mutableMapOf<Long, () -> Unit>()
            var rebinds = 0
            IdleSessionProbe({ true }) { rebinds++ }
                .start(uid, { it() }, { ms, job -> jobs[ms] = job }) { true }
            jobs.getValue(450L)()
            jobs.getValue(0L)()
            assertEquals(1, rebinds)
        }
    }

    @Test fun idleProbeDistinguishesDeadHealthyStaleAndUnprivilegedSessions() {
        fun checkProbe(uid: Int, stale: Boolean, ping: () -> Boolean): Int {
            var same = true
            var rebinds = 0
            val pending = mutableListOf<() -> Unit>()
            IdleSessionProbe({ same }) { rebinds++ }.start(uid, { it() }, { _, job -> pending.add(job) }, ping)
            same = !stale
            pending.forEach { it() }
            return rebinds
        }
        assertEquals(1, checkProbe(0, false) { false })
        assertEquals(1, checkProbe(2000, false) { throw IllegalStateException("dead") })
        assertEquals(0, checkProbe(0, false) { true })
        assertEquals(0, checkProbe(2000, true) { false })
        assertEquals(0, checkProbe(10042, false) { error("unexpected IPC") })
        IdleSessionProbe({ false }) { fail() }.start(0, { fail() }, { _, _ -> fail() }) { false }
    }

    @Test fun onlyRootAndShellCanProvidePrivilegedServices() {
        assertTrue(privilegedUid(0))
        assertTrue(privilegedUid(2000))
        for (uid in listOf(-1, 1000, 10000, 10305, 102000)) assertFalse(privilegedUid(uid))
    }

    @Test fun autoNeedsALiveGrantBeforeWaitingOrLaunching() {
        assertFalse(ShizukuInputBackend.allowStartup(InputMode.AUTO) { false })
        assertFalse(ShizukuInputBackend.allowStartup(InputMode.AUTO) { throw SecurityException() })
        assertTrue(ShizukuInputBackend.allowStartup(InputMode.AUTO) { true })
        var probes = 0
        assertFalse(ShizukuInputBackend.allowStartup(InputMode.ACCESSIBILITY) { probes++; true })
        assertTrue(ShizukuInputBackend.allowStartup(InputMode.SHIZUKU) { probes++; false })
        assertEquals(0, probes)
    }

    private val original = "moe.shizuku.privileged.api"
    private val stellar = "roro.stellar.manager"
    private val calls = mutableListOf<String>()
    private val oppo = "com.aligames.kuang.kybc.nearme.gamecenter"

    @Test fun stellarBindsOnceAndStartsAndReadsOppoWithoutNewProcess() {
        val stellarService = java.lang.reflect.Proxy.newProxyInstance(
            javaClass.classLoader, arrayOf(ITouchInjectorService::class.java),
        ) { _, method, args ->
            when (method.name) {
                "launchGame" -> StartupShell.launch(args.single() as String) {
                    calls.add(it.joinToString(" "))
                    "Starting: Intent"
                }
                "startupWindow" -> StartupShell.window {
                    assertEquals(listOf("dumpsys", "-t", "1", "window", "displays"), it)
                    "mFocusedApp=ActivityRecord{abcd u0 $oppo/.MainActivity t77}"
                }
                else -> error("unexpected touch transaction")
            }
        } as ITouchInjectorService
        var service: ITouchInjectorService? = null
        var binds = 0
        fun connect() = awaitBinding({ service }, { binds++; true }) { service = stellarService }
        fun newProcess(): Nothing = throw UnsupportedOperationException("Stellar")
        val launched = preferService({ connect()?.launchGame(oppo) }, ::newProcess)
        assertEquals(true, launched)
        assertEquals(listOf("cmd activity start-activity --user 0 -a android.intent.action.MAIN " +
            "-c android.intent.category.LAUNCHER -f 0x10200000 -n $oppo/$oppo.MainActivity"), calls)
        val focus = preferService({ connect()?.startupWindow() }, ::newProcess)
        assertEquals(oppo, focus)
        assertEquals(1, binds)
    }

    @Test fun startupFallbackOnlyForUnavailableInterface() {
        assertEquals(oppo, preferService<String>({ throw UnsupportedOperationException() }, { oppo }))
        assertEquals(oppo, preferService(null, { oppo }))
        assertNull(preferService<String?>({ null }, { error("still rotating") }))
        assertEquals("", preferService({ "" }, { error("desktop is a valid result") }))
        assertEquals(false, preferService({ false }, { error("must not launch twice") }))
        assertThrows(SecurityException::class.java) {
            preferService<String>({ throw SecurityException() }, { error("caller rejected") })
        }
    }

    @Test fun missingComponentCanUseOnlySamePackageAndOnlyAfterDefinitiveError() {
        assertTrue(StartupShell.launch(oppo) { args ->
            calls.add(args.takeLast(2).joinToString(" "))
            if (calls.size == 1) "Error type 3" else "Starting"
        })
        assertEquals(listOf("-n $oppo/$oppo.MainActivity", "-p $oppo"), calls)
        assertFalse(StartupShell.launch(oppo) { calls.add("timeout"); null })
        assertEquals(3, calls.size)
    }

    @Test fun windowFallbackDoesNotOverrideUncertainAppOrAnotherUser() {
        val window = "mCurrentFocus=Window{aaaa u0 $oppo/.MainActivity}"
        assertEquals(oppo, StartupShell.window { window })
        assertNull(StartupShell.window { "$window\nmFocusedApp=null" })
        assertEquals("u10:$oppo", StartupShell.window { window.replace("u0", "u10") })
    }

    @Test fun bindingWaitIsBoundedAndPermissionDenialDoesNotWait() {
        var ticks = 0
        assertNull(awaitBinding<String>({ null }, { false }) { error("denied") })
        assertNull(awaitBinding<String>({ null }, { true }) { ticks++ })
        assertEquals(40, ticks)
    }

    @Test fun shellStartsOnlyExplicitKnownComponentsAndRejectsCommandErrors() {
        for ((pkg, entry) in BoundGameClient.MAINLAND_CHANNELS) {
            assertTrue(StartupShell.launch(pkg) { args ->
                assertEquals(listOf("-n", entry.launcherComponent), args.takeLast(2))
                "Warning: Activity not started, its current task has been brought to the front"
            })
        }
        assertFalse(StartupShell.launch("$oppo/.MainActivity") { error("unexpected shell command") })
        assertFalse(StartupShell.launch(oppo) { "Error type 3" })
    }

    @Test fun bothInstalledPreferOriginalAndStop() {
        assertTrue(openManager({ calls.add(it) }, { calls.add("extra") }))
        assertEquals(listOf(original), calls)
    }

    @Test fun missingOriginalFallsBackToStellar() {
        assertTrue(openManager({ calls.add(it); it == stellar }, { false }))
        assertEquals(listOf(original, stellar), calls)
    }

    @Test fun deniedLookupTriesExplicitRouteBeforeChangingPackage() {
        assertTrue(openManager(
            { calls.add("query $it"); throw SecurityException() },
            { calls.add("explicit $it"); it == stellar },
        ))
        assertEquals(listOf("query $original", "explicit $original", "query $stellar", "explicit $stellar"), calls)
    }

    @Test fun neitherLaunchableReturnsFalse() {
        assertFalse(openManager({ false }, { calls.add(it); throw IllegalStateException() }))
        assertEquals(listOf(original, stellar), calls)
    }
}
