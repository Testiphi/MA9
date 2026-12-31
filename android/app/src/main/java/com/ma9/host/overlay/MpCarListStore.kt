package com.ma9.host.overlay

import android.content.Context
import android.util.AtomicFile
import android.util.JsonReader
import android.util.JsonToken
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileNotFoundException
import java.io.StringReader

internal class MpCarListStore(context: Context) {
    private val bundle = File(context.noBackupFilesDir, "ma9_bundle/data")
    private val local = File(context.filesDir, "ma9_data/config/mp_car_selection_strategy.json")
    private val overrideFile = AtomicFile(local)

    private val base by lazy { readObject(File(bundle, "sources/mp_car_selection_strategy.json")) }
    private val leagueNames by lazy {
        base.getJSONObject(PRIORITY).keys().asSequence().toList().also {
            check(it.size == 9) { "内置段位数据不完整" }
        }
    }
    private val defaults by lazy { readLeagueMap(base.getJSONObject(PRIORITY)) }

    private val duelNicknamesById: Map<String, String> by lazy {
        runCatching {
            val file = File(bundle, "generated/duel_mea_strategy.json")
            if (!file.isFile) return@runCatching emptyMap()
            val obj = readObject(file).optJSONObject("id_to_nickname") ?: return@runCatching emptyMap()
            buildMap {
                val keys = obj.keys()
                while (keys.hasNext()) {
                    val id = keys.next()
                    val nick = obj.optString(id, "").trim()
                    if (nick.isNotEmpty()) put(id, nick)
                }
            }
        }.getOrDefault(emptyMap())
    }

    private val filesDir = context.filesDir
    fun ownedIds() = com.ma9.host.runtime.VehicleCatalogRepository.ownedIds(filesDir,
        catalog.carsById.mapValues { it.value.name })

    val catalog: MpCarCatalog by lazy {
        val vehicleDoc = readObject(File(bundle, "generated/vehicle_catalog.json"))
        val termsFile = File(bundle, "sources/planner_names.json")
        val terms = if (termsFile.isFile) readObject(termsFile) else JSONObject()
        val vehicles = vehicleDoc.getJSONArray("vehicles").objects().map { item ->
            val id = item.getString("id")
            val name = item.getString("title")
            val mergedTerms = linkedSetOf<String>()
            for (t in terms.optJSONArray(name).names()) {
                val clean = t.trim()
                if (clean.isNotEmpty()) mergedTerms.add(clean)
            }
            duelNicknamesById[id]?.takeIf { it.isNotEmpty() }?.let { mergedTerms.add(it) }
            MpCar(id, name, item.getString("league"), mergedTerms.toList(), item.optString("class", "?"))
        }
        val configuredAliases = mergedAliases(readLocal())
        val entries = configuredAliases.keys().asSequence().associateWith { configuredAliases.getString(it) }
        MpCarCatalog(leagueNames, vehicles, defaults, entries)
    }

    val racePick: MpRacePickNames by lazy {
        val map = runCatching {
            val reference = readObject(File(bundle, "generated/duel_mea_strategy.json"))
            require(reference.optString("server") == "cn")
            val cars = reference.getJSONArray("cars").objects()
            val ids = cars.groupingBy { it.getString("vehicle_id") }.eachCount()
            val names = cars.groupingBy { it.optString("nickname") }.eachCount()
            val idToNickname = reference.getJSONObject("id_to_nickname")
            val nicknameToId = reference.getJSONObject("nickname_to_id")
            buildMap {
                for (row in cars) {
                    val id = row.getString("vehicle_id")
                    val nick = row.optString("nickname")
                    val zones = row.optJSONArray("zones").names()
                    val stars = row.optJSONObject("star_rule")
                    val low = stars?.optInt("min", 1) ?: 1
                    val high = stars?.optInt("max", 6) ?: 6
                    if (ids[id] == 1 && names[nick] == 1 && MpRacePickNames.validNickname(nick) &&
                        idToNickname.optString(id) == nick && nicknameToId.optString(nick) == id &&
                        ("五区" in zones || "四区" in zones) && low in 1..high && high <= 6 &&
                        id in catalog.carsById
                    ) {
                        put(id, nick)
                    }
                }
            }
        }.getOrDefault(emptyMap())
        MpRacePickNames(map)
    }

    fun hasOverrides() = local.isFile

    fun load(): MpCarLists = synchronized(writeLock) { lists(readLocal()) }

    fun save(expected: MpCarLists, next: MpCarLists) = synchronized(writeLock) {
        val original = readLocal()
        check(lists(original) == expected) { "车单已更新，请重新打开后再试" }
        for (league in leagueNames) validateLeague(league, next.preferred(league), next.excluded(league))
        val result = JSONObject(base.toString())
        original?.let { overlayKeys(result, it) }
        result.put("name_aliases", mergedAliases(original))
        val preferred = result.optJSONObject(PRIORITY) ?: JSONObject()
        val disabled = result.optJSONObject(DISABLED) ?: JSONObject()
        for (league in leagueNames) {
            preferred.put(league, JSONArray(next.preferred(league)))
            disabled.put(league, JSONArray(next.excluded(league)))
        }
        result.put(PRIORITY, preferred)
        result.put(DISABLED, disabled)
        val output = overrideFile.startWrite()
        try {
            output.write((result.toString(2) + "\n").toByteArray(Charsets.UTF_8))
            overrideFile.finishWrite(output)
        } catch (err: Exception) {
            overrideFile.failWrite(output)
            throw err
        }
        check(lists(readLocal()) == next) { "车单未能保存，请重试" }
    }

    fun share(lists: MpCarLists): Pair<String, Int> {
        var omitted = 0
        fun publicLists(source: (String) -> List<String>): JSONObject = JSONObject().apply {
            for (league in leagueNames) {
                val names = source(league)
                val allowed = names.mapNotNull { catalog.publicName(it, league) }
                omitted += names.size - allowed.size
                put(league, JSONArray(allowed))
            }
        }
        val data = JSONObject()
            .put("schema_version", 1)
            .put(PRIORITY, publicLists(lists::preferred))
            .put(DISABLED, publicLists(lists::excluded))
        return data.toString(2) to omitted
    }

    fun readShare(text: String): MpCarLists {
        val keys = mutableSetOf<String>()
        var priority: Map<String, List<String>>? = null
        var disabled: Map<String, List<String>>? = null
        JsonReader(StringReader(text)).use { reader ->
            reader.beginObject()
            while (reader.hasNext()) {
                val field = reader.nextName()
                require(keys.add(field)) { "车单有重复字段" }
                when (field) {
                    "schema_version" -> require(reader.peek() == JsonToken.NUMBER && reader.nextString() == "1") {
                        "车单版本不支持"
                    }
                    PRIORITY -> priority = readShareLists(reader)
                    DISABLED -> disabled = readShareLists(reader)
                    else -> throw IllegalArgumentException("车单包含不支持的字段")
                }
            }
            reader.endObject()
            require(reader.peek() == JsonToken.END_DOCUMENT && "schema_version" in keys &&
                priority != null && disabled != null) { "车单格式不完整" }
        }
        val next = MpCarLists(checkNotNull(priority), checkNotNull(disabled))
        for (league in leagueNames) validateLeague(league, next.preferred(league), next.excluded(league))
        return next
    }

    private fun readShareLists(reader: JsonReader): Map<String, List<String>> = buildMap {
        reader.beginObject()
        while (reader.hasNext()) {
            val league = reader.nextName()
            require(league in leagueNames && !containsKey(league)) { "车单有未知或重复段位" }
            val names = buildList {
                reader.beginArray()
                while (reader.hasNext()) {
                    require(size < 500 && reader.peek() == JsonToken.STRING) { "车单条目格式有误" }
                    val name = reader.nextString()
                    require(catalog.publicName(name, league) != null) { "车单包含未收录的车辆" }
                    add(name)
                }
                reader.endArray()
            }
            put(league, names)
        }
        reader.endObject()
        require(keys == leagueNames.toSet()) { "车单未包含全部九个段位" }
    }

    private fun validateLeague(league: String, preferred: List<String>, excluded: List<String>) {
        val identities = (preferred + excluded).map { catalog.identity(it, league) }
        require(identities.size == identities.toSet().size) { "车单有重复车辆或同时启用和禁用的车辆" }
    }

    private fun lists(document: JSONObject?): MpCarLists {
        val preferred = document?.optJSONObject(PRIORITY)
        val disabled = readLeagueMap(document?.optJSONObject(DISABLED) ?: JSONObject())
        val nextPriority = leagueNames.associateWith { league ->
            val entries = preferred?.optJSONArray(league)?.names() ?: defaults[league].orEmpty()
            val blocked = disabled[league].orEmpty().mapTo(hashSetOf()) { catalog.identity(it, league) }
            entries.distinctBy { catalog.identity(it, league) }.filterNot { catalog.identity(it, league) in blocked }
        }
        val nextDisabled = disabled.mapValues { (league, names) ->
            names.distinctBy { catalog.identity(it, league) }
        }
        return MpCarLists(nextPriority, nextDisabled)
    }

    private fun readLeagueMap(document: JSONObject): Map<String, List<String>> =
        leagueNames.associateWith { document.optJSONArray(it).names() }

    private fun mergedAliases(original: JSONObject?): JSONObject =
        JSONObject((base.optJSONObject("name_aliases") ?: JSONObject()).toString()).also { aliases ->
            original?.optJSONObject("name_aliases")?.let { overlayKeys(aliases, it) }
        }

    private fun readLocal(): JSONObject? = try {
        overrideFile.openRead().bufferedReader(Charsets.UTF_8).use { JSONObject(it.readText()) }
    } catch (err: FileNotFoundException) {
        if (local.exists()) throw err
        null
    }

    private fun readObject(file: File): JSONObject = JSONObject(file.readText(Charsets.UTF_8))

    private fun overlayKeys(target: JSONObject, additions: JSONObject) {
        for (key in additions.keys()) target.put(key, additions.get(key))
    }

    private fun JSONArray?.names(): List<String> =
        if (this == null) emptyList() else List(length()) { getString(it) }

    private fun JSONArray.objects(): List<JSONObject> = List(length()) { getJSONObject(it) }

    private companion object {
        val writeLock = Any()
        const val PRIORITY = "leagues"
        const val DISABLED = "disabled_by_league"
    }
}
