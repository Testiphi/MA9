package com.ma9.host

import android.app.Application
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.ma9.host.input.AccessibilityInputBackend
import com.ma9.host.input.DualInputRouter
import com.ma9.host.input.InputMode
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

        fun savedInputMode(context: android.content.Context): InputMode = InputMode.parse(
            context.getSharedPreferences(PREFS_NAME, MODE_PRIVATE).getString(InputMode.PREF, null),
        )

        fun chooseInput(context: android.content.Context, mode: InputMode): Boolean {
            if (!inputRouter.selectMode(mode)) return false
            context.getSharedPreferences(PREFS_NAME, MODE_PRIVATE).edit().putString(InputMode.PREF, mode.key).apply()
            shizukuBackend.setEnabled(mode != InputMode.ACCESSIBILITY)
            return true
        }
    }

    override fun onCreate() {
        super.onCreate()
        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(this))
        }
        val mode = savedInputMode(this)
        shizukuBackend = ShizukuInputBackend(this)
        inputRouter = DualInputRouter(
            shizuku = shizukuBackend,
            accessibility = AccessibilityInputBackend(),
            initialMode = mode,
        )
        shizukuBackend.onDisconnected = { inputRouter.backendDisconnected(shizukuBackend) }
        shizukuBackend.setEnabled(mode != InputMode.ACCESSIBILITY)
    }
}
