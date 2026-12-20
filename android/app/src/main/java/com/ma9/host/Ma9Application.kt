package com.ma9.host

import android.app.Application
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.ma9.host.input.AccessibilityInputBackend
import com.ma9.host.input.DualInputRouter
import com.ma9.host.input.ShizukuInputBackend

class Ma9Application : Application() {

    companion object {
        const val PREFS_NAME = "ma9_host_prefs"
        const val KEY_INCLUDE_CLUB = "free_rewards_include_club"
        const val KEY_INCLUDE_PASS = "free_rewards_include_pass"

        lateinit var shizukuBackend: ShizukuInputBackend
            private set

        lateinit var inputRouter: DualInputRouter
            private set
    }

    override fun onCreate() {
        super.onCreate()
        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(this))
        }
        shizukuBackend = ShizukuInputBackend(this).apply {
            registerLifecycleListeners()
            if (hasPermission()) {
                ensureBound()
            }
        }
        inputRouter = DualInputRouter(
            shizuku = shizukuBackend,
            accessibility = AccessibilityInputBackend(),
        )
    }
}
