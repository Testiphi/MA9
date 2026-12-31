package com.ma9.host.overlay

import java.text.Normalizer
import java.util.Locale

internal data class MpCarLists(
    val priority: Map<String, List<String>>,
    val disabled: Map<String, List<String>>,
) {
    fun preferred(league: String): List<String> = priority[league].orEmpty()
    fun excluded(league: String): List<String> = disabled[league].orEmpty()

    fun setLeague(league: String, preferred: List<String>, excluded: List<String>): MpCarLists =
        copy(priority = priority + (league to preferred), disabled = disabled + (league to excluded))

    fun move(league: String, from: Int, to: Int): MpCarLists {
        val cars = preferred(league).toMutableList()
        require(from in cars.indices && to in cars.indices)
        cars.add(to, cars.removeAt(from))
        return setLeague(league, cars, excluded(league))
    }

    fun disable(league: String, name: String, catalog: MpCarCatalog): MpCarLists =
        setLeague(
            league,
            preferred(league).filterNot { catalog.same(it, name, league) },
            (excluded(league) + name).distinctBy { catalog.identity(it, league) },
        )

    fun restore(league: String, name: String, catalog: MpCarCatalog): MpCarLists =
        setLeague(
            league,
            (preferred(league) + name).distinctBy { catalog.identity(it, league) },
            excluded(league).filterNot { catalog.same(it, name, league) },
        )

    fun append(league: String, names: List<String>, catalog: MpCarCatalog): MpCarLists {
        val blocked = excluded(league).mapTo(hashSetOf()) { catalog.identity(it, league) }
        val candidates = names.filterNot { catalog.identity(it, league) in blocked }
        val next = (preferred(league) + candidates).distinctBy { catalog.identity(it, league) }
        return setLeague(league, next, excluded(league))
    }
}

internal data class MpCar(val id: String, val name: String, val league: String, val terms: List<String>, val grade: String = "?") {
    /**
     * Primary player-facing nickname, prioritizing Chinese community nicknames (CJK)
     * from `planner_names.json` / `duel_mea_strategy.json`, falling back to short aliases.
     */
    val primaryNickname: String
        get() {
            val clean = terms.map { it.trim() }.filter { it.isNotEmpty() }
            if (clean.isEmpty()) return ""
            val cjk = clean.firstOrNull { term -> term.any { ch -> ch in '\u4e00'..'\u9fff' } }
            return cjk ?: clean.first()
        }
}

internal class MpCarCatalog(
    val leagueNames: List<String>,
    private val cars: List<MpCar>,
    private val defaults: Map<String, List<String>>,
    aliases: Map<String, String>,
) {
    private val aliases = aliases.map { (old, new) -> normal(old) to normal(new) }
        .filter { (old, new) -> old.isNotEmpty() && new.isNotEmpty() }
    private val keysById = cars.associate { it.id to key(it.name) }
    private val carsByKey = cars.groupBy { keysById.getValue(it.id) }
    private val carsByName = cars.associateBy { it.name }
    val carsById = cars.associateBy { it.id }

    fun car(name: String, league: String): MpCar? {
        carsByName[name]?.let { return it }
        val normalized = key(name)
        if (normalized.isEmpty()) return null
        carsByKey[normalized]?.let { exact ->
            return exact.singleOrNull() ?: exact.singleOrNull { it.league == league }
        }
        val wantedLego = isLego(normalized)
        val entry = if (wantedLego) normalized.replace(legoTokens, " ").trim() else normalized
        val compactEntry = compact(entry)
        if (compactEntry.isEmpty()) return null
        val candidates = cars.filter { car ->
            val title = keysById.getValue(car.id)
            isLego(title) == wantedLego && when {
                compactEntry.length <= 3 -> " $title ".contains(" $entry ")
                else -> compact(title).contains(compactEntry)
            }
        }
        val inLeague = candidates.filter { it.league == league }
        inLeague.singleOrNull()?.let { return it }
        // Tie-break exact suffix within the same league (e.g. "VENOM F5" -> "Hennessey Venom F5"
        // instead of colliding with "Hennessey Venom F5 Revolution"; "TUATARA" -> "SSC Tuatara").
        if (inLeague.size > 1) {
            inLeague.filter { keysById.getValue(it.id).endsWith(" $entry") }.singleOrNull()?.let { return it }
        }
        candidates.singleOrNull()?.let { return it }
        if (candidates.size > 1) {
            candidates.filter { keysById.getValue(it.id).endsWith(" $entry") }.singleOrNull()?.let { return it }
        }
        // Fallback: exact alias/term match (e.g. "FP1" -> "Ford Team Fordzilla P1").
        val byTerm = cars.filter { car ->
            car.terms.any { compact(normal(it)) == compactEntry }
        }
        return byTerm.singleOrNull { it.league == league } ?: byTerm.singleOrNull()
    }

    /**
     * Format a persisted English key (`"E1400"`, `"MISTRAL"`, `"IONIQ 5 N"`, or full catalog title)
     * with its Chinese player nickname first for UI display (e.g. `"电马 · E1400"`, `"风龙 · MISTRAL"`,
     * `"5N · IONIQ 5 N"`), while never altering the underlying English key persisted to disk.
     */
    fun displayLabel(rawName: String, league: String): String {
        val trimmed = rawName.trim()
        if (trimmed.isEmpty()) return rawName
        val resolved = car(trimmed, league) ?: return trimmed
        return formatWithNickname(resolved.primaryNickname, trimmed)
    }

    /** Format a catalog vehicle for search suggestions / import checkboxes with Chinese nickname first. */
    fun displayCar(car: MpCar): String = formatWithNickname(car.primaryNickname, car.name)

    fun identity(name: String, league: String): String =
        car(name, league)?.id ?: key(name).ifEmpty { name.trim().lowercase(Locale.ROOT) }

    fun same(first: String, second: String, league: String): Boolean =
        identity(first, league) == identity(second, league)

    // Sharing admits public catalog titles and bundled default spellings only.
    fun publicName(name: String, league: String): String? =
        carsByName[name]?.name ?: defaults[league].orEmpty().firstOrNull { it == name }

    fun candidates(query: String, league: String, lists: MpCarLists, owned: Set<String>?): List<MpCar> {
        val listed = (lists.preferred(league) + lists.excluded(league)).mapTo(hashSetOf()) { identity(it, league) }
        val matches = if (query.isBlank()) cars.sortedByDescending { it.league == league } else search(query, league)
        return matches.filter { it.id !in listed && (owned == null || it.id in owned) }
    }

    fun search(query: String, league: String): List<MpCar> {
        val text = query.trim()
        if (text.isEmpty()) return emptyList()
        val token = compact(normal(text))
        val compactQuery = text.replace(spaces, "")
        return cars.asSequence().filter { car ->
            (token.isNotEmpty() && compact(keysById.getValue(car.id)).contains(token)) ||
                car.terms.any { term ->
                    term.contains(text, ignoreCase = true) ||
                        (compactQuery.isNotEmpty() && term.replace(spaces, "").contains(compactQuery, ignoreCase = true)) ||
                        (token.isNotEmpty() && compact(normal(term)).contains(token))
                }
        }.sortedWith(
            compareBy<MpCar>(
                { car -> !car.terms.any { it.equals(text, ignoreCase = true) } },
                { it.league != league },
                { it.primaryNickname.isEmpty() },
                { it.name },
            ),
        ).toList()
    }

    private fun formatWithNickname(rawNick: String, baseLabel: String): String {
        val nick = rawNick.trim()
        if (nick.isEmpty()) return baseLabel
        if (baseLabel.equals(nick, ignoreCase = true)) return baseLabel
        val hasCjk = nick.any { it in '\u4e00'..'\u9fff' }
        val prettyNick = if (!hasCjk && nick.length <= 6 && nick.all { it.isLetterOrDigit() }) {
            nick.uppercase(Locale.ROOT)
        } else {
            nick
        }
        if (!hasCjk) {
            val normBase = compact(normal(baseLabel))
            val normNick = compact(normal(prettyNick))
            if (normNick.isNotEmpty() && normBase.startsWith(normNick)) {
                return baseLabel
            }
        }
        return "$prettyNick · $baseLabel"
    }

    private fun key(text: String): String =
        aliases.fold(normal(text)) { result, (old, new) -> result.replace(old, new) }
            .replace(spaces, " ").trim()

    private fun isLego(text: String): Boolean = legoTokens.containsMatchIn(text)
    private fun compact(text: String): String = text.replace(" ", "")

    private companion object {
        val spaces = Regex("""\s+""")
        val marks = Regex("""\p{M}+""")
        val nonAlnum = Regex("[^A-Z0-9]+")
        val legoTokens = Regex("""\b(?:LEGO|TECHNIC)\b""")
        fun normal(text: String): String = Normalizer.normalize(text, Normalizer.Form.NFKD)
            .replace(marks, "").replace("™", "").replace("®", "").replace("©", "")
            .uppercase(Locale.ROOT).replace(nonAlnum, " ").trim()
    }
}

internal class MpRacePickNames(private val nicknamesById: Map<String, String>) {
    internal data class Import(val cars: List<MpCar>, val unmapped: Int)
    internal data class Export(val text: String, val count: Int, val unmapped: Int)

    private val idsByNickname = nicknamesById.entries.associate { (id, nick) -> nick to id }

    fun import(text: String, catalog: MpCarCatalog): Import {
        require(text.startsWith(PREFIX)) { "请使用 RacePick 国服车单" }
        val entries = text.removePrefix(PREFIX).split(',')
        require(entries.size <= 500) { "车单条目过多" }
        val cars = linkedMapOf<String, MpCar>()
        var unknown = 0
        for (entry in entries) {
            val parts = entry.split(':', limit = 3)
            require(validNickname(parts[0]) && (parts.size == 1 ||
                (parts.size == 2 && parts[1].length == 1 && parts[1][0] in '1'..'6'))
            ) { "RacePick 车单格式有误" }
            val car = idsByNickname[parts[0]]?.let { catalog.carsById[it] }
            if (car == null) unknown++ else cars[car.id] = car
        }
        return Import(cars.values.toList(), unknown)
    }

    fun export(names: List<String>, league: String, catalog: MpCarCatalog): Export {
        val nicknames = linkedSetOf<String>()
        var unknown = 0
        for (name in names) {
            val nick = catalog.publicName(name, league)
                ?.let { catalog.car(it, league) }
                ?.let { nicknamesById[it.id] }
            if (nick == null) unknown++ else nicknames += nick
        }
        val code = if (nicknames.isEmpty()) "" else PREFIX + nicknames.joinToString(",")
        return Export(code, nicknames.size, unknown)
    }

    companion object {
        const val PREFIX = "RP1:cn|"
        fun validNickname(value: String): Boolean = value.isNotEmpty() && value.length <= 80 &&
            value.trim() == value && value.none { it.isISOControl() || it in ",，、;；|:" }
    }
}
