package com.ma9.host.runtime

import android.content.Context
import java.io.File
import java.util.Locale
import org.json.JSONArray
import org.json.JSONObject

internal data class CarRef(val id: String, val title: String)

internal class VehicleCatalogRepository private constructor(val vehicles: List<Vehicle>) {
    data class Vehicle(
        val car: CarRef, val grade: String, val league: String, val alias: String,
        val tokens: Set<String>, val owned: Boolean = false, val stars: Int = 0, val rank: Int = 0,
    ) {
        val badge get() = if (!owned) "" else buildString {
            append("★ 已拥有")
            if (stars > 0) append(" · $stars 星")
            if (rank > 0) append(" · $rank 分")
        }
    }

    fun ownedCount(grade: String?, league: String?) = vehicles.count {
        it.owned && (grade == null || it.grade == grade) && (league == null || it.league == league)
    }

    fun search(query: String, grade: String? = null, onlyOwned: Boolean = false, league: String? = null): List<Vehicle> {
        val key = normalize(query)
        val restrict = onlyOwned && ownedCount(grade, league) > 0
        val matches = vehicles.filter { v ->
            (!restrict || v.owned && (league == null || league == v.league)) && (grade == null || grade == v.grade) &&
                (key.isEmpty() || v.tokens.any { key in it })
        }
        return if (key.isEmpty()) matches else matches.sortedByDescending { key in it.tokens }
    }

    companion object {
        const val NO_OWNED = "跑一局或扫描车库后自动点亮本号已有 ★"

        internal fun ownedIds(filesDir: File, cars: Map<String, String>): Set<String> {
            val owned = AccountMemoBridge.profile(filesDir)?.optJSONObject("owned_vehicles") ?: return emptySet()
            return cars.filter { (id, title) -> isOwned(owned.opt(id) ?: owned.opt(title)) }.keys
        }

        internal fun isOwned(record: Any?) = record == true || record is JSONObject &&
            record.opt("owned") != false && record.opt("confirmed") != false && record.opt("locked") != true

        private val brands = mapOf(
            "BMW" to "宝马 bm", "Mercedes-Benz" to "奔驰 bc", "Porsche" to "保时捷 bsj",
            "Ferrari" to "法拉利 fll", "Lamborghini" to "兰博基尼 lbjn", "McLaren" to "迈凯伦 mkl",
            "Aston Martin" to "阿斯顿马丁 asdmd", "Bugatti" to "布加迪 bjd",
            "Koenigsegg" to "柯尼塞格 knsg", "Pagani" to "帕加尼 pjn", "Nissan" to "日产 rc",
            "Chevrolet" to "雪佛兰 xfl", "Ford" to "福特 ft", "Hyundai" to "现代 xd",
            "Lotus" to "莲花 lh", "Peugeot" to "标致 bz PS龙 psl", "Volkswagen" to "大众 dz",
        )
        private val aliases = mapOf(
            "DS Automobiles DS E-Tense" to "电驴 dl",
            "Lotus Elise Sprint 220" to "小莲花 xlh", "Lotus Evora Sport 410" to "大莲花 dlh",
            "KTM X-Bow GTX" to "KTM", "Chevrolet Camaro LT" to "大黄蜂 dhf",
            "Chevrolet Corvette Grand Sport" to "五菱 wl 科尔维特 考维特 kwt kewt",
            "Lamborghini Huracan EVO Spyder" to "飓风 小牛 jf xn",
            "Lamborghini Veneno" to "毒药 dy", "Lamborghini Terzo Millennio" to "千年牛 qnn",
            "Bugatti Chiron" to "肥龙 凯龙 fl kl", "Koenigsegg Jesko" to "杰斯科 宝石哥 jsk bsg",
            "Pagani Huayra BC" to "风神 fs bc", "Ferrari LaFerrari" to "拉法 lf",
            "Nissan GT-R Nismo" to "战神 zs gtr", "Volkswagen Electric R" to "大众电R dzdr idr",
            "Aston Martin Vulcan" to "火神 hs", "Ajlani Drakuma" to "中东龙 zdl",
        )

        fun shortName(car: CarRef) = aliases[car.title]?.substringBefore(' ')
            ?: cached?.firstOrNull { it.car == car }?.alias?.takeIf { it.isNotBlank() }
            ?: car.title.substringAfter(' ').take(14)

        private fun normalize(s: String) = s.lowercase(Locale.ROOT).filter(Char::isLetterOrDigit)

        // GB2312 level-one Hanzi are grouped by pinyin. Explicit tokens cover exceptions.
        private val starts = "啊芭擦搭蛾发噶哈击喀垃妈拿哦啪期然撒塌挖昔压匝".map(::gbCode)
        private fun gbCode(c: Char): Int {
            val bytes = c.toString().toByteArray(charset("GB2312"))
            return if (bytes.size == 2) (bytes[0].toInt() and 255) * 256 + (bytes[1].toInt() and 255) else 0
        }

        private fun initials(word: String) = buildString {
            for (c in word) {
                val code = gbCode(c)
                if (code in 0xb0a1..0xd7f9) append("abcdefghjklmnopqrstwxyz"[starts.indexOfLast { it <= code }])
                else append(c)
            }
        }

        private fun tokens(value: Any?): List<String> = when (value) {
            is String -> listOf(value)
            is JSONArray -> (0 until value.length()).mapNotNull { value.opt(it) as? String }
            is JSONObject -> listOf("aliases", "nicknames", "search_tokens").flatMap { tokens(value.opt(it)) }
            else -> emptyList()
        }

        internal fun parse(catalog: String, planner: JSONObject = JSONObject(), extra: JSONObject = JSONObject()): List<Vehicle> {
            val rows = JSONObject(catalog).getJSONArray("vehicles")
            return List(rows.length()) { index ->
                val row = rows.getJSONObject(index)
                val car = CarRef(row.getString("id"), row.getString("title"))
                val title = car.title
                val names = buildList {
                    aliases[title]?.let { addAll(it.split(' ')) }
                    if (title.startsWith("Lamborghini Aventador")) addAll(listOf("大牛", "dn"))
                    addAll(tokens(planner.opt(title)))
                    for (source in listOfNotNull(extra, extra.optJSONObject("vehicles"))) {
                        addAll(tokens(source.opt(car.id)))
                        addAll(tokens(source.opt(title)))
                    }
                }
                val keys = buildSet {
                    add(normalize(title))
                    add(normalize(title.split(' ').joinToString("") { it.take(1) }))
                    for (name in names) {
                        add(normalize(name))
                        if (name.any { it.code > 127 }) add(normalize(initials(name)))
                    }
                    for ((brand, words) in brands) if (title.removePrefix("LEGO Technic ").startsWith("$brand ")) {
                        val model = normalize(title.substringAfter("$brand "))
                        for (word in words.split(' ')) {
                            add(normalize(word))
                            add(normalize(word) + model)
                        }
                    }
                }
                Vehicle(car, row.getString("class"), row.getString("league"), names.firstOrNull().orEmpty(), keys)
            }
        }

        internal fun withMemo(cars: List<Vehicle>, filesDir: File): VehicleCatalogRepository {
            val owned = AccountMemoBridge.profile(filesDir)?.optJSONObject("owned_vehicles")
            return VehicleCatalogRepository(cars.map { v ->
                val record = owned?.opt(v.car.id) ?: owned?.opt(v.car.title)
                val info = record as? JSONObject
                if (!isOwned(record)) v
                else v.copy(owned = true, stars = info?.optInt("stars") ?: 0, rank = info?.optInt("rank") ?: 0)
            }.sortedByDescending { it.owned })
        }

        @Volatile private var cached: List<Vehicle>? = null

        @Synchronized
        fun load(context: Context): VehicleCatalogRepository {
            fun read(path: String) = context.assets.open("ma9_bundle/data/$path").bufferedReader().use { it.readText() }
            fun optional(name: String) = runCatching { JSONObject(read("sources/$name.json")) }.getOrElse { JSONObject() }
            val cars = cached ?: parse(read("generated/vehicle_catalog.json"), optional("planner_names"),
                optional("vehicle_cn_nicknames")).also { cached = it }
            return withMemo(cars, context.filesDir)
        }
    }
}
