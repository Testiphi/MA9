package com.ma9.host.overlay

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MpCarListsTest {
    private val e1400 = MpCar("mustang", "Ford Mustang Mach-E1400", "青铜", listOf("电马"))
    private val lego = MpCar("lego", "Lego Lamborghini Revuelto", "翡翠", listOf("乐高大牛"))
    private val revuelto = MpCar("revuelto", "Lamborghini Revuelto", "翡翠", listOf("大牛"))
    private val catalog = MpCarCatalog(
        listOf("青铜", "翡翠", "白金"),
        listOf(e1400, lego, revuelto),
        mapOf("青铜" to listOf("E1400"), "翡翠" to listOf("REVUELTO", "LEGO REVUELTO")),
        mapOf("MACH-E1400" to "E1400"),
    )

    @Test
    fun disabledAliasCannotBeAddedAgainUntilExplicitRestore() {
        val initial = MpCarLists(mapOf("青铜" to listOf("E1400")), emptyMap())
        val changed = initial.disable("青铜", "E1400", catalog)
        assertEquals(emptyList<String>(), changed.preferred("青铜"))
        assertEquals(listOf("E1400"), changed.excluded("青铜"))
        assertEquals(changed, changed.append("青铜", listOf(e1400.name), catalog))
        assertEquals(initial.preferred("青铜"), changed.restore("青铜", "E1400", catalog).preferred("青铜"))
        assertEquals(emptyList<String>(), changed.restore("青铜", e1400.name, catalog).excluded("青铜"))
    }

    @Test
    fun listMovesDoNotTouchOtherLeaguesAndLegoModelsStaySeparate() {
        val initial = MpCarLists(
            mapOf("翡翠" to listOf("REVUELTO", "LEGO REVUELTO"), "青铜" to listOf("E1400")),
            emptyMap(),
        )
        assertFalse(catalog.same("REVUELTO", lego.name, "翡翠"))
        val next = initial.move("翡翠", 1, 0)
        assertEquals(listOf("LEGO REVUELTO", "REVUELTO"), next.preferred("翡翠"))
        assertEquals(initial.preferred("青铜"), next.preferred("青铜"))
        assertEquals(
            listOf("LEGO REVUELTO", "REVUELTO"),
            next.append("翡翠", listOf(revuelto.name), catalog).preferred("翡翠"),
        )
        assertEquals(listOf(e1400), catalog.search("电马", "翡翠"))
        assertEquals(e1400, catalog.car("E1400", "青铜"))
        assertNull(catalog.publicName("my-private-note", "青铜"))
    }

    @Test
    fun racePickImportKeepsOnlyKnownCarNamesAndNoStars() {
        val protocol = MpRacePickNames(mapOf(e1400.id to "电马", lego.id to "乐高牛"))
        val result = protocol.import("RP1:cn|电马:3,未收录,电马:6,乐高牛", catalog)
        assertEquals(listOf(e1400, lego), result.cars)
        assertEquals(1, result.unmapped)
        assertEquals("RP1:cn|电马", protocol.export(listOf("E1400"), "青铜", catalog).text)
        val mixed = protocol.export(listOf("LEGO REVUELTO", "REVUELTO", "my-private-note"), "翡翠", catalog)
        assertEquals("RP1:cn|乐高牛", mixed.text)
        assertEquals(1, mixed.count)
        assertEquals(2, mixed.unmapped)
    }

    @Test
    fun racePickRejectsForeignServerAndMalformedTokens() {
        val protocol = MpRacePickNames(mapOf(e1400.id to "电马"))
        for (text in listOf("RP1:gl|电马", "RP1:cn|电马:7", "RP1:cn|电马:6:5", "RP1:cn|电马,", "RP1:cn|电马;昵称")) {
            assertTrue(text, runCatching { protocol.import(text, catalog) }.isFailure)
        }
    }
}
