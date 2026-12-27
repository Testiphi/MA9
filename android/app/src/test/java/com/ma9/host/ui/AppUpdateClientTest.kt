package com.ma9.host.ui

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.URI

class AppUpdateClientTest {
    @Test
    fun onlyDirectHttpsReleaseApkOnOfficialOriginIsAccepted() {
        val base = URI("https://racepick.cn/ma9-rules/app_latest.json")
        assertTrue(AppUpdateClient.isApkUri(base, URI("https://racepick.cn/ma9-rules/ma9-103.apk")))
        for (candidate in listOf(
            "http://racepick.cn/ma9-rules/ma9-103.apk",
            "https://mirror.example/ma9-rules/ma9-103.apk",
            "https://racepick.cn:9000/ma9-rules/ma9-103.apk",
            "https://other@racepick.cn/ma9-rules/ma9-103.apk",
            "https://racepick.cn/ma9-rules/ma9-103.apk?redirect=true",
            "https://racepick.cn/ma9-rules/ma9-103.apk#download",
            "https://racepick.cn/ma9-rules/%2E%2E/ma9-103.apk",
            "https://racepick.cn/ma9-rules/ma9-103.zip",
        )) {
            assertFalse(candidate, AppUpdateClient.isApkUri(base, URI(candidate)))
        }
    }
}
