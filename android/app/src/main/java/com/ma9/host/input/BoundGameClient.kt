package com.ma9.host.input

/** Local process boundary only. Gallery, day, budget and settlement policy live in Python. */
internal class BoundGameClient(
    private val hostPackage: String,
    private val query: (List<String>) -> String?,
) {
    data class SessionTarget(val userId: Int, val packageName: String) {
        val key get() = "u$userId:$packageName"
    }

    internal data class ChannelSpec(
        val pkg: String,
        val labelZh: String,
        val launcherActivity: String,
        val foregroundActivities: Set<String> = setOf(launcherActivity),
    ) {
        fun fullComponent(activity: String): String =
            pkg + "/" + (if (activity.startsWith(".")) pkg + activity else activity)

        val launcherComponent: String
            get() = fullComponent(launcherActivity)

        val foregroundComponents: Set<String> =
            foregroundActivities.mapTo(linkedSetOf(), ::fullComponent)
    }

    companion object {
        const val MANUAL = "@manual_foreground"
        const val MANUAL_LABEL = "框架分身 / 手动前台（伏羲·双开·共存）"
        private val packagePattern = Regex("""[A-Za-z][\w]*(?:\.[\w]+)+""")
        private val sessionPattern = Regex("""u(\d+):([\w.]+)""")

        fun session(key: String?): SessionTarget? {
            val (user, pkg) = sessionPattern.matchEntire(key ?: return null)?.destructured ?: return null
            if (!packagePattern.matches(pkg)) return null
            return SessionTarget(user.toIntOrNull() ?: return null, pkg)
        }

        fun scoped(target: String?) = target == MANUAL || session(target) != null

        fun manualCandidate(pkg: String?, host: String, home: String?): Boolean {
            if (pkg == null || !packagePattern.matches(pkg) || pkg == host || pkg == home) return false
            val name = pkg.lowercase()
            return !name.startsWith("com.ma9.host") && !name.startsWith("com.android.") &&
                !name.startsWith("com.google.android.") && "gameloft" !in name &&
                name !in setOf("com.tencent.mobileqq", "com.tencent.mm", "com.eg.android.alipaygphone") &&
                !name.contains(".launcher") && !name.endsWith(".home") && !name.contains(".settings") &&
                !transientWindow(pkg, null)
        }

        fun coexistPackage(pkg: String) = packagePattern.matches(pkg) && !pkg.contains("gameloft", true) &&
            (pkg.contains("aligames.kuang", true) || pkg.contains("kybc", true))

        @Volatile private var discovered = emptyMap<String, ChannelSpec>()
        fun discover(pm: android.content.pm.PackageManager) {
            val intent = android.content.Intent(android.content.Intent.ACTION_MAIN)
                .addCategory(android.content.Intent.CATEGORY_LAUNCHER)
            @Suppress("DEPRECATION")
            val activities = pm.queryIntentActivities(intent, 0)
            discovered = activities.mapNotNull { row ->
                val info = row.activityInfo ?: return@mapNotNull null
                val pkg = info.packageName
                if (!info.enabled || !info.exported || !info.applicationInfo.enabled ||
                    pkg in MAINLAND_CHANNELS || !coexistPackage(pkg)) return@mapNotNull null
                pkg to ChannelSpec(pkg, "共存 · ${row.loadLabel(pm)}", info.name)
            }.toMap()
        }

        val channels get() = MAINLAND_CHANNELS + discovered
        fun known(pkg: String?) = pkg in MAINLAND_CHANNELS || pkg in discovered

        const val HUAWEI_GAME = "com.aligames.kuang.kybc.huawei"
        // A non-package result for startupWindow(). Never return raw platform output across IPC.
        const val WINDOW_BLOCKED = "!non_fullscreen"
        private val display = Regex("""(?i)\b(?:m?displayId\s*[:=]\s*|Display\s+#)(-?\d+)""")
        private val partial = Regex(
            """(?i)\b(?:(?:m?windowingMode|mode)\s*[:=]\s*(?:freeform|split[-_]?screen\w*|multi[-_]?window|pinned|pictureInPicture|magic[-_]?window|parallel\w*|[2-6]|10[0-3])\b|(?:isEmbedded|inMultiWindowMode)=true)"""
        )
        private val taskId = Regex("""\bt(\d+)\b""")
        private val taskNumber = Regex("""Task\{[^}]*?#(\d+)\b""")
        private val displayHeader = Regex("""^\s*(?:Display(?:\s+#\d+|:)|m?displayId\s*=)""", RegexOption.IGNORE_CASE)

        fun displayId(line: String): String? = display.find(line)?.groupValues?.get(1)
        fun isDisplayHeader(line: String) = displayHeader.containsMatchIn(line)

        private val baseApk = Regex("""package:/(?:data|mnt/expand/[a-zA-Z0-9-]+)/app/(?:[^/\s]+/)+base\.apk""")
        internal fun installedBase(path: String) = baseApk.matches(path) && "/../" !in path && "/./" !in path

        // Only inspect the game and its focused task. A projection display or an unrelated
        // background freeform task is not evidence that the game is on that display.
        fun unsafeWindow(lines: List<String>, focus: String, pkg: String): Boolean {
            val index = lines.indexOf(focus)
            if (index < 0) return false
            val start = (index downTo 0).firstOrNull { displayHeader.containsMatchIn(lines[it]) } ?: 0
            val id = taskId.find(focus)?.groupValues?.get(1)
            for (i in start until lines.size) {
                val line = lines[i].trimStart()
                val header = displayHeader.containsMatchIn(line)
                if (header && i > index) break
                val gameTask = line.contains("Task{") && when (id) {
                    null -> line.contains("=$pkg ")
                    else -> taskNumber.find(line)?.groupValues?.get(1) == id
                }
                val focused = line.startsWith("mFocusedRootTask=") || line.startsWith("mCurrentFocus=") && "$pkg/" in line
                if (i != index && !header && !gameTask && !focused) continue
                if (displayId(line)?.let { it != "0" } == true || partial.containsMatchIn(line))
                    return true
            }
            return false
        }
        private val hmsCompanions = setOf("com.huawei.hwid", "com.huawei.hms.core", "com.huawei.appmarket")
        private val gameBanners = listOf(
            "com.zui.game", "com.xiaomi.gamecenter", "com.oplus.games", "com.coloros.gamespace",
            "com.samsung.android.game.", "com.asus.gamewidget", "cn.nubia.game",
            "com.blackshark.game", "com.meizu.gamecenter",
            "com.vivo.game", "com.huawei.gameassistant", "com.hihonor.gameassistant",
        )

        fun gameBanner(pkg: String) = gameBanners.any(pkg::startsWith) &&
            !pkg.contains(".launcher") && !pkg.endsWith(".home")

        // Window-state events include transient views. Never turn a banner into proof of a game.
        fun transientWindow(pkg: String, cls: String?): Boolean {
            if (pkg == "com.android.settings" || pkg.contains(".launcher") || pkg.endsWith(".home")) return false
            if (pkg in hmsCompanions || pkg == "android" || pkg == "com.android.systemui" ||
                pkg == "com.miui.securitycenter" || gameBanner(pkg)) return true
            if (cls?.endsWith("Activity") == true) return false
            return cls?.startsWith("android.widget.") == true || cls?.startsWith("android.view.") == true ||
                cls?.startsWith("android.inputmethodservice.") == true || pkg.contains(".inputmethod") ||
                pkg.endsWith(".ime") || pkg.contains(".keyboard.") || pkg == "com.samsung.android.honeyboard"
        }

        // Keep the actual companion identity across IPC. Only the host
        // knows the current run's binding, which may change without a window event.
        fun windowIdentity(pkg: String?, activity: String?): String {
            if (pkg != null && pkg in hmsCompanions && !activity.isNullOrBlank()) return pkg
            return windowGame(pkg, activity)
        }

        fun gameForWindow(identity: String, boundGame: String): String = when {
            boundGame == MANUAL -> if (identity == MANUAL) MANUAL else ""
            session(boundGame) != null -> if (identity == boundGame) session(boundGame)!!.packageName else ""
            known(identity) -> identity
            boundGame == HUAWEI_GAME && identity in hmsCompanions -> HUAWEI_GAME
            else -> ""
        }

        fun windowGame(pkg: String?, activity: String?): String {
            if (pkg in discovered && !activity.isNullOrBlank()) return pkg.orEmpty()
            val spec = MAINLAND_CHANNELS[pkg] ?: return ""
            if (activity.isNullOrBlank()) return ""
            return if (spec.fullComponent(activity) in spec.foregroundComponents) spec.pkg else ""
        }

        /**
         * Exact mainland package and launcher allowlist.
         * International clients (GloftA9HM / GloftA9SS / GloftAKAS) are strictly excluded.
         */
        val MAINLAND_CHANNELS: Map<String, ChannelSpec> = linkedMapOf(
            "com.aligames.kuang.kybc" to ChannelSpec("com.aligames.kuang.kybc", "灵犀官服", ".MainActivity"),
            "com.aligames.kuang.kybc.samsung" to ChannelSpec("com.aligames.kuang.kybc.samsung", "三星", ".MainActivity"),
            "com.aligames.kuang.kybc.lenovo" to ChannelSpec("com.aligames.kuang.kybc.lenovo", "联想", ".MainActivity"),
            HUAWEI_GAME to ChannelSpec(
                pkg = HUAWEI_GAME,
                labelZh = "华为",
                launcherActivity = ".MainActivity",
            ),
            "com.aligames.kuang.kybc.nearme.gamecenter" to ChannelSpec(
                pkg = "com.aligames.kuang.kybc.nearme.gamecenter",
                labelZh = "OPPO",
                launcherActivity = ".MainActivity",
            ),
            "com.aligames.kuang.kybc.mi" to ChannelSpec(
                pkg = "com.aligames.kuang.kybc.mi",
                labelZh = "小米",
                launcherActivity = ".MainActivity",
            ),
            "com.aligames.kuang.kybc.vivo" to ChannelSpec(
                pkg = "com.aligames.kuang.kybc.vivo",
                labelZh = "Vivo",
                launcherActivity = ".MainActivity",
            ),
            "com.aligames.kuang.kybd" to ChannelSpec(
                pkg = "com.aligames.kuang.kybd",
                labelZh = "TapTap",
                launcherActivity = "com.aligames.kuang.kybc.tap.MainActivity",
            ),
            "com.aligames.kuang.kybc.tap" to ChannelSpec(
                pkg = "com.aligames.kuang.kybc.tap",
                labelZh = "TapTap官包",
                launcherActivity = ".MainActivity",
            ),
            "com.aligames.kuang.kybc.aligames" to ChannelSpec(
                pkg = "com.aligames.kuang.kybc.aligames",
                labelZh = "灵犀/九游官服",
                launcherActivity = ".MainActivity",
            ),
            "com.aligames.kuang.kybc.aligamet" to ChannelSpec(
                pkg = "com.aligames.kuang.kybc.aligamet",
                labelZh = "九游",
                launcherActivity = "com.aligames.kuang.kybc.aligames.MainActivity",
            ),
            "com.tencent.tmgp.aligames.kybc" to ChannelSpec(
                pkg = "com.tencent.tmgp.aligames.kybc",
                labelZh = "应用宝",
                launcherActivity = ".MainActivity",
            ),
            "com.aligames.kuang.kybc.m4399" to ChannelSpec(
                pkg = "com.aligames.kuang.kybc.m4399",
                labelZh = "4399",
                launcherActivity = ".CustomSplashActivity",
                foregroundActivities = setOf(".CustomSplashActivity", ".MainActivity"),
            ),
            "com.aligames.kuang.kybc.bilibili" to ChannelSpec(
                pkg = "com.aligames.kuang.kybc.bilibili",
                labelZh = "B服官包",
                launcherActivity = ".MainActivity",
            ),
            "com.aligames.kuang.kybc.bilibilj" to ChannelSpec(
                pkg = "com.aligames.kuang.kybc.bilibilj",
                labelZh = "B服共存",
                launcherActivity = "com.aligames.kuang.kybc.bilibili.MainActivity",
            ),
        )
    }

    private val supported: Map<String, ChannelSpec> = MAINLAND_CHANNELS
    private val main = listOf("-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER")
    private val resolve = listOf("cmd", "package", "resolve-activity", "--brief", "--user")
    private val component = Regex("""([\w.]+)/([\w.$]+)""")
    private val top = Regex("""\b(?:topResumedActivity|mResumedActivity)\s*[:=]\s*ActivityRecord\{[^}\r\n]*?\bu(\d+)\s+([\w.]+/[\w.$]+)""")

    private fun fullName(raw: String): String? {
        val (pkg, activity) = component.matchEntire(raw)?.destructured ?: return null
        return pkg + "/" + (if (activity.startsWith(".")) pkg + activity else activity)
    }

    private fun resolved(user: Int, args: List<String>): String? =
        query(resolve + user.toString() + args)?.lineSequence()?.mapNotNull { fullName(it.trim()) }?.singleOrNull()

    private fun foreground(): Pair<Int, String>? {
        val raw = query(listOf("dumpsys", "activity", "activities")) ?: return null
        val records = top.findAll(raw).toList()
        val user = records.map { it.groupValues[1] }.distinct().singleOrNull()?.toIntOrNull() ?: return null
        val lines = raw.lines()
        if (records.any { record ->
            val focus = lines.firstOrNull { record.value in it } ?: return@any true
            unsafeWindow(lines, focus, record.groupValues[2].substringBefore('/'))
        }) return null
        return records.map { fullName(it.groupValues[2]) }.distinct().singleOrNull()?.let { user to it }
    }

    private fun uid(pkg: String, user: Int): Int? {
        val lines = query(listOf("cmd", "package", "list", "packages", "-U", "--user", user.toString(), pkg)) ?: return null
        val prefix = "package:$pkg uid:"
        return lines.lineSequence().map(String::trim).singleOrNull { it.startsWith(prefix) }
            ?.removePrefix(prefix)?.toIntOrNull()?.takeIf { it / 100000 == user && it % 100000 in 10000..99999 }
    }

    private fun ownerAllowed(owner: Int): Boolean =
        owner % 100000 in 10000..99999 && uid(hostPackage, owner / 100000) == owner &&
            query(listOf("cmd", "activity", "get-current-user"))?.trim()?.toIntOrNull() == owner / 100000

    private fun verifiedInstall(spec: ChannelSpec, user: Int): Boolean {
        val pkg = spec.pkg
        if (resolved(user, main + listOf("-p", pkg)) != spec.launcherComponent) return false
        val home = resolved(user, listOf("-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME"))
            ?: return false
        if (home.substringBefore('/') in supported.keys + hostPackage + "android") return false
        val paths = query(listOf("cmd", "package", "path", "--user", user.toString(), pkg)) ?: return false
        val base = paths.lineSequence().map(String::trim)
            .singleOrNull { installedBase(it) }
        return base != null && uid(pkg, user) != null
    }

    /** The peer cannot submit an application id or command. Always discover the focused game. */
    fun inspect(owner: Int): String {
        if (!ownerAllowed(owner)) return ""
        val (user, current) = foreground() ?: return ""
        val identity = windowIdentity(current.substringBefore('/'), current.substringAfter('/'))
        val spec = supported[if (identity in hmsCompanions) HUAWEI_GAME else identity] ?: return ""
        if (!verifiedInstall(spec, user)) return ""
        return if (user == 0) identity else SessionTarget(user, identity).key
    }
}
