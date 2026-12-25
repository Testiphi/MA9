package com.ma9.host.input

/** Local process boundary only. Gallery, day, budget and settlement policy live in Python. */
internal class BoundGameClient(
    private val hostPackage: String,
    private val clock: () -> Long,
    private val query: (List<String>) -> String?,
) {
    private data class Game(val pkg: String, val uid: Int, val base: String, val home: String)
    private data class Binding(val game: Game, val owner: Int, val until: Long)
    private var inspected: Binding? = null
    private var stopped: Binding? = null

    private val supported = setOf("com.aligames.kuang.kybc.vivo", "com.aligames.kuang.kybc.huawei")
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
        if (pkg !in supported || resolved(main + listOf("-p", pkg)) != "$pkg/$pkg.MainActivity") return null
        val home = resolved(listOf("-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME"))
            ?: return null
        if (home.substringBefore('/') in supported + hostPackage + "android") return null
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
        if (current != "$pkg/$pkg.MainActivity") return ""
        val game = identity(pkg) ?: return ""
        inspected = Binding(game, owner, clock() + 15000)
        return pkg
    }

    fun closeCurrent(owner: Int): Boolean {
        val ticket = inspected ?: return false
        inspected = null
        stopped = null
        val pkg = ticket.game.pkg
        if (owner != ticket.owner || !ownerAllowed(owner) || identity(pkg) != ticket.game ||
            foreground() != "$pkg/$pkg.MainActivity" || clock() > ticket.until) return false
        if (query(listOf("am", "force-stop", "--user", "0", pkg))?.trim() != "") return false
        stopped = ticket.copy(until = clock() + 15000)
        return true
    }

    /** Consume on the first attempt, even if Android declines to return to the launcher. */
    fun reopen(owner: Int): Boolean {
        val ticket = stopped ?: return false
        stopped = null
        val pkg = ticket.game.pkg
        if (owner != ticket.owner || !ownerAllowed(owner) || identity(pkg) != ticket.game ||
            foreground() != ticket.game.home || clock() > ticket.until) return false
        val out = query(listOf("am", "start", "--user", "0") + main + listOf("-n", "$pkg/.MainActivity"))
            ?: return false
        return out.trim().startsWith("Starting: Intent") && !out.contains("Error") && !out.contains("Warning")
    }
}
