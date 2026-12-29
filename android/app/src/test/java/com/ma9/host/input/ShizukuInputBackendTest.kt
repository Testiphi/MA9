package com.ma9.host.input

import com.ma9.host.input.ShizukuInputBackend.Companion.openManager
import org.junit.Assert.*
import org.junit.Test

class ShizukuInputBackendTest {
    private val original = "moe.shizuku.privileged.api"
    private val stellar = "roro.stellar.manager"
    private val calls = mutableListOf<String>()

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
