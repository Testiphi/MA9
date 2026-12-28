package com.ma9.host.ui

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.URI

class AppUpdateClientTest {
    private val packageName = "com.ma9.host"
    private val apkUrl = "https://downloads.example:8443/object?signature=signed%2Bvalue"
    private val pageUrl = "https://github.com/example/project/releases#latest"
    private val sha = "a".repeat(64)

    private fun manifest() = JSONObject()
        .put("schema_version", 1)
        .put("package_name", packageName)
        .put("version_code", 103)
        .put("version_name", "0.2.0-beta")

    private fun directManifest() = manifest()
        .put("apk_url", apkUrl)
        .put("apk_bytes", 1024)
        .put("sha256", sha)

    @Test
    fun externalHttpsUrlsAcceptQueriesAndRejectUnsafeAuthorities() {
        assertTrue(AppUpdateClient.isHttpsUri(URI(apkUrl)))
        assertTrue(AppUpdateClient.isHttpsUri(URI(pageUrl)))
        assertTrue(AppUpdateClient.isHttpsUri(URI("HTTPS://download.example/")))
        for (candidate in listOf(
            "http://download.example/ma9.apk",
            "javascript:alert(1)",
            "//download.example/ma9.apk",
            "https:/missing-host.apk",
            "https://other@download.example/ma9.apk",
            "https://download.example:0/ma9.apk",
            "https://download.example:65536/ma9.apk",
        )) {
            assertFalse(candidate, AppUpdateClient.isHttpsUri(URI(candidate)))
        }
    }

    @Test
    fun handlesPageAndGroupWithoutADirectDownload() {
        val external = AppUpdateClient.parseRelease(
            manifest().put("page_url", pageUrl), packageName, 102,
        )!!
        assertEquals(URI(pageUrl), external.page)
        assertNull(external.apk)
        val group = AppUpdateClient.parseRelease(
            manifest().put("group_number", "123456"), packageName, 102,
        )!!
        assertEquals("123456", group.groupNumber)
        assertNull(group.apk)
        assertNull(AppUpdateClient.parseRelease(manifest(), packageName, 103))
    }

    @Test
    fun requiresCompleteIntegrityFieldsForDirectDownloads() {
        val release = AppUpdateClient.parseRelease(
            directManifest().put("page_url", pageUrl).put("group_number", "123456"), packageName, 102,
        )!!
        assertEquals(AppUpdateClient.Apk(URI(apkUrl), 1024, sha), release.apk)
        assertNotNull(release.page)
        assertEquals("123456", release.groupNumber)
        for (broken in listOf(
            manifest(),
            manifest().put("group_number", 123456),
            manifest().put("page_url", "http://example.com"),
            manifest().put("apk_url", apkUrl).put("apk_bytes", 1024),
            directManifest().put("apk_url", "$apkUrl#section"),
            directManifest().put("apk_bytes", "1024"),
            directManifest().put("apk_bytes", 250 * 1024 * 1024 + 1),
            directManifest().put("sha256", "invalid"),
            directManifest().put("package_name", "com.ma9.host.debug"),
        )) {
            assertThrows(IllegalArgumentException::class.java) {
                AppUpdateClient.parseRelease(broken, packageName, 102)
            }
        }
    }

    @Test
    fun getRedirectsIncludeModernCdnResponsesAndKeepTheHttpsHopBudget() {
        val origin = URI("https://example.org/releases/start")
        val expected = setOf(301, 302, 303, 307, 308)
        for (status in 200..399) {
            assertEquals(status in expected, AppUpdateClient.isGetRedirect(status))
        }
        for (status in expected) {
            assertTrue(AppUpdateClient.isGetRedirect(status))
            assertEquals(URI(apkUrl), AppUpdateClient.apkRedirect(origin, apkUrl, 1))
            assertThrows(IllegalArgumentException::class.java) { AppUpdateClient.apkRedirect(origin, apkUrl, 0) }
            assertThrows(IllegalArgumentException::class.java) {
                AppUpdateClient.apkRedirect(origin, "http://example.org/build.apk", 5)
            }
        }
    }

    @Test
    fun redirectsAllowHttpsCrossOriginAndRelativeLocationsWithALimit() {
        val origin = URI("https://github.com/example/releases/ma9.apk")
        assertEquals(URI(apkUrl), AppUpdateClient.apkRedirect(origin, apkUrl, 5))
        assertEquals(
            URI("https://github.com/example/releases/ma9.apk?token=next"),
            AppUpdateClient.apkRedirect(origin, "?token=next", 4),
        )
        assertEquals(
            URI("https://github.com/example/assets/ma9.apk"),
            AppUpdateClient.apkRedirect(origin, "../assets/ma9.apk", 4),
        )
        assertEquals(
            URI("https://cdn.example/object"),
            AppUpdateClient.apkRedirect(origin, "//cdn.example/object", 1),
        )
        for (location in listOf(null, "", "http://cdn.example/object", "https://user@cdn.example/object",
            "#fragment", origin.toString())) {
            assertThrows(IllegalArgumentException::class.java) { AppUpdateClient.apkRedirect(origin, location, 5) }
        }
        assertThrows(IllegalArgumentException::class.java) { AppUpdateClient.apkRedirect(origin, apkUrl, 0) }
    }

    @Suppress("DEPRECATION")
    @Test fun archiveFallbackIsLimitedToMissingSigningInfoOnPieThroughAndroid12L() {
        val legacy = android.content.pm.PackageManager.GET_SIGNATURES
        val modern = android.content.pm.PackageManager.GET_SIGNING_CERTIFICATES
        assertEquals(legacy, AppUpdateClient.signatureFlags(27))
        val pair = setOf("A", "B")
        for (api in 28..32) {
            assertEquals(modern or legacy, AppUpdateClient.signatureFlags(api))
            assertEquals(pair, AppUpdateClient.effectiveSigners(api, null, pair))
            assertEquals(emptySet<String>(), AppUpdateClient.effectiveSigners(api, emptySet(), pair))
            assertEquals(setOf("new"), AppUpdateClient.effectiveSigners(api, setOf("new"), setOf("old")))
            assertFalse(pair == AppUpdateClient.effectiveSigners(api, setOf("A"), pair))
        }
        assertEquals(modern, AppUpdateClient.signatureFlags(33))
        assertTrue(AppUpdateClient.effectiveSigners(33, null, pair).isEmpty())
    }
}
