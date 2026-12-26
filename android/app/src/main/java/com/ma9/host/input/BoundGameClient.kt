package com.ma9.host.input

/** Local process boundary only. Gallery, day, budget and settlement policy live in Python. */
internal class BoundGameClient(
    private val hostPackage: String,
    private val clock: () -> Long,
    private val query: (List<String>) -> String?,
) {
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

        val launchTargetArg: String
            get() = "$pkg/$launcherActivity"
    }

    companion object {
        /**
         * Exact 9-channel (12 real packages) mainland whitelist verified on Y700 & MuMu.
         * International clients (GloftA9HM / GloftA9SS / GloftAKAS) are strictly excluded.
         */
        val MAINLAND_CHANNELS: Map<String, ChannelSpec> = linkedMapOf(
            "com.aligames.kuang.kybc.huawei" to ChannelSpec(
                pkg = "com.aligames.kuang.kybc.huawei",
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
                labelZh = "九游官包",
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

    private data class Game(val pkg: String, val uid: Int, val base: String, val home: String)
    private data class Binding(val game: Game, val owner: Int, val until: Long)
    private var inspected: Binding? = null
    private var stopped: Binding? = null

    private val supported: Map<String, ChannelSpec> = MAINLAND_CHANNELS
    private val main = listOf("-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER")
    private val resolve = listOf("cmd", "package", "resolve-activity", "--brief", "--user", "0")
    private val component = Regex("""([\w.]+)/([\w.$]+)""")
    private val top = Regex("""\b(?:topResumedActivity|mResumedActivity)\s*[:=]\s*ActivityRecord\{[^}\r\n]*?\bu(\d+)\s+([\w.]+/[\w.$]+)""")

    private fun fullName(raw: String): String? {
        val (pkg, activity) = component.matchEntire(raw)?.destructured ?: return null
        return pkg + "/" + (if (activity.startsWith(".")) pkg + activity else activity)
    }

    private fun resolved(args: List<String>): String? =
        query(resolve + args)?.lineSequence()?.mapNotNull { fullName(it.trim()) }?.singleOrNull()

    private fun foreground(): String? {
        val raw = query(listOf("dumpsys", "activity", "activities")) ?: return null
        val records = top.findAll(raw).toList()
        if (records.isEmpty() || records.any { it.groupValues[1] != "0" }) return null
        return records.map { fullName(it.groupValues[2]) }.distinct().singleOrNull()
    }

    private fun uid(pkg: String): Int? {
        val lines = query(listOf("cmd", "package", "list", "packages", "-U", "--user", "0", pkg)) ?: return null
        val prefix = "package:$pkg uid:"
        return lines.lineSequence().map(String::trim).singleOrNull { it.startsWith(prefix) }
            ?.removePrefix(prefix)?.toIntOrNull()?.takeIf { it in 10000..99999 }
    }

    private fun ownerAllowed(owner: Int): Boolean =
        owner in 10000..99999 && uid(hostPackage) == owner &&
            query(listOf("cmd", "activity", "get-current-user"))?.trim() == "0"

    private fun identity(pkg: String): Game? {
        val spec = supported[pkg] ?: return null
        if (resolved(main + listOf("-p", pkg)) != spec.launcherComponent) return null
        val home = resolved(listOf("-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME"))
            ?: return null
        if (home.substringBefore('/') in supported.keys + hostPackage + "android") return null
        val paths = query(listOf("cmd", "package", "path", "--user", "0", pkg)) ?: return null
        val base = paths.lineSequence().map(String::trim)
            .singleOrNull { it.startsWith("package:/data/app/") && it.endsWith("/base.apk") } ?: return null
        return Game(pkg, uid(pkg) ?: return null, base, home)
    }

    /** The peer cannot submit an application id or command. Always discover the focused game. */
    fun inspect(owner: Int): String {
        inspected = null
        if (!ownerAllowed(owner)) return ""
        val current = foreground() ?: return ""
        val pkg = current.substringBefore('/')
        val spec = supported[pkg] ?: return ""
        if (current !in spec.foregroundComponents) return ""
        val game = identity(pkg) ?: return ""
        inspected = Binding(game, owner, clock() + 15000)
        return pkg
    }

    fun closeCurrent(owner: Int): Boolean {
        val ticket = inspected ?: return false
        inspected = null
        stopped = null
        val pkg = ticket.game.pkg
        val spec = supported[pkg] ?: return false
        if (owner != ticket.owner || !ownerAllowed(owner) || identity(pkg) != ticket.game ||
            foreground() !in spec.foregroundComponents || clock() > ticket.until) return false
        if (query(listOf("am", "force-stop", "--user", "0", pkg))?.trim() != "") return false
        stopped = ticket.copy(until = clock() + 15000)
        return true
    }

    /** Consume on the first attempt, even if Android declines to return to the launcher. */
    fun reopen(owner: Int): Boolean {
        val ticket = stopped ?: return false
        stopped = null
        val pkg = ticket.game.pkg
        val spec = supported[pkg] ?: return false
        val fg = foreground()
        val safeSurface = fg != null && (fg == ticket.game.home || fg.substringBefore('/') == hostPackage)
        if (owner != ticket.owner || !ownerAllowed(owner) || identity(pkg) != ticket.game ||
            !safeSurface || clock() > ticket.until) return false
        val out = query(listOf("am", "start", "--user", "0") + main + listOf("-n", spec.launchTargetArg))
            ?: return false
        return out.trim().startsWith("Starting: Intent") && !out.contains("Error") && !out.contains("Warning")
    }
}
