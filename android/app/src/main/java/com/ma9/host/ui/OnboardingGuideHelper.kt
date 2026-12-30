package com.ma9.host.ui

import com.ma9.host.input.InputMode

internal object OnboardingGuideHelper {
    const val FROZEN = "系统无障碍开关虽开但已被系统省电冻结，请点此进无障碍将 MA9 关闭再重开一次"
    enum class AccessibilityState { OFF, FROZEN, BOUND }

    fun accessibilityState(services: String?, component: String, bound: Boolean): AccessibilityState {
        if (bound) return AccessibilityState.BOUND
        val short = component.replace("/" + component.substringBefore('/') + ".", "/.")
        return if (services.orEmpty().split(':').any { it == component || it == short })
            AccessibilityState.FROZEN else AccessibilityState.OFF
    }

    fun frozen(context: android.content.Context): Boolean {
        val component = android.content.ComponentName(context, com.ma9.host.input.Ma9AccessibilityService::class.java)
        val enabled = runCatching {
            android.provider.Settings.Secure.getString(context.contentResolver,
                android.provider.Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES)
        }.getOrNull()
        return accessibilityState(enabled, component.flattenToString(),
            com.ma9.host.input.Ma9AccessibilityService.instance != null) == AccessibilityState.FROZEN
    }

    fun inputHint(mode: InputMode): String = when (mode) {
        InputMode.SHIZUKU -> "① 授权并连接 Shizuku 或 Stellar 多指服务，无需开启无障碍。"
        else -> "① 开启无障碍触控，选择「MA9 触控与急停服务」。\n触控仅注入手势，零读屏权限。音量下键可急停，游戏画面由第③步单独授权。"
    }

    fun missingInput(mode: InputMode): String = when (mode) {
        InputMode.SHIZUKU -> "触控尚未就绪，请先启动 Shizuku 或 Stellar，授权 MA9 并等待连接。"
        else -> "触控尚未就绪，请先点「① 开启无障碍触控」，打开「MA9 触控与急停服务」后再试。"
    }

    fun nextStep(input: Boolean, overlay: Boolean, projection: Boolean, sdk: Int): String = when {
        !input -> "请先完成第①步，连接触控通道。"
        !overlay -> "② 允许 MA9 在其他应用上层显示，方便在游戏中控制任务。"
        !projection -> "③ 授权屏幕捕获" + if (sdk >= 34) "，在系统弹窗选择「整个屏幕」。" else "，在系统弹窗中确认。"
        else -> "④ 建议设置后台运行。切回游戏后，在悬浮窗点「开始执行」。"
    }

    fun backgroundGuide(brand: String, manufacturer: String): String {
        val device = "$brand $manufacturer".lowercase()
        fun matches(vararg names: String) = names.any { it in device }
        val battery = when {
            matches("lenovo", "legion", "联想", "拯救者", "zui", "zuxos") ->
                "联想 / 拯救者（ZUI / ZUXOS）：在手机或平板上长按 MA9 图标，打开「应用信息」→「电池」或「省电策略」，选择「无限制」，允许后台运行。"
            matches("xiaomi", "redmi", "小米", "红米") ->
                "小米 / 红米：在 MA9 应用信息的「省电策略」中选「无限制」，并允许后台自启动。"
            matches("oppo", "oplus", "oneplus", "realme", "一加", "真我") ->
                "OPPO / 一加 / 真我：在 MA9 应用信息的「耗电管理」中允许后台活动和自启动。"
            matches("vivo", "iqoo") ->
                "vivo / iQOO：在电池设置的「后台耗电管理」中找到 MA9，选择「允许后台高耗电」。"
            matches("huawei", "honor", "华为", "荣耀") ->
                "华为 / 荣耀：在「应用启动管理」中将 MA9 改为手动管理，允许自启动和后台活动。"
            else -> "在 MA9 应用信息的电池设置中选择「无限制」或允许后台运行。"
        }
        return "$battery\n\n再打开最近任务，长按或下拉 MA9 卡片，选择「锁定」。菜单名称因系统版本而异。"
    }
}
