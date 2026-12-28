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

    @Test
    fun displayLabelPrioritizesChinesePlayerNicknamesWhileKeepingEnglishPersistenceKeys() {
        val ioniq = MpCar("car_5n", "Hyundai IONIQ 5 N", "青铜", listOf("5n"))
        val mistral = MpCar("car_mistral", "Bugatti Mistral", "宗师", listOf("风龙"))
        val gemera = MpCar("car_gemera", "Koenigsegg Gemera", "宗师", listOf("杰弟"))
        val nevera = MpCar("car_nevera", "Rimac Nevera", "宗师", listOf("c2", "兔子"))
        val p919 = MpCar("car_919", "Porsche 919 Street", "钻石", listOf("919"))
        val venomF5 = MpCar("car_f5", "Hennessey Venom F5", "传奇", listOf("f5"))
        val venomF5Rev = MpCar("car_f5r", "Hennessey Venom F5 Revolution", "传奇", listOf("f5r"))
        val fp1 = MpCar("car_fp1", "Ford Team Fordzilla P1", "精英", listOf("fp1", "福特p1"))
        val plain = MpCar("car_plain", "Aston Martin DBS Superleggera", "白金", emptyList())

        val richCatalog = MpCarCatalog(
            listOf("青铜", "白金", "钻石", "精英", "宗师", "传奇"),
            listOf(e1400, ioniq, mistral, gemera, nevera, p919, venomF5, venomF5Rev, fp1, plain),
            mapOf(
                "青铜" to listOf("E1400", "IONIQ 5 N"),
                "宗师" to listOf("MISTRAL", "GEMERA", "NEVERA"),
                "精英" to listOf("FP1"),
                "传奇" to listOf("VENOM F5"),
            ),
            mapOf("MACH-E1400" to "E1400"),
        )

        // Chinese nicknames displayed first; ASCII abbreviations promoted when distinct, not duplicated
        assertEquals("电马 · E1400", richCatalog.displayLabel("E1400", "青铜"))
        assertEquals("5N · IONIQ 5 N", richCatalog.displayLabel("IONIQ 5 N", "青铜"))
        assertEquals("风龙 · MISTRAL", richCatalog.displayLabel("MISTRAL", "宗师"))
        assertEquals("杰弟 · GEMERA", richCatalog.displayLabel("GEMERA", "宗师"))
        assertEquals("兔子 · NEVERA", richCatalog.displayLabel("NEVERA", "宗师"))
        assertEquals("919 STREET", richCatalog.displayLabel("919 STREET", "钻石"))
        assertEquals("福特p1 · FP1", richCatalog.displayLabel("FP1", "精英"))
        assertEquals("F5 · VENOM F5", richCatalog.displayLabel("VENOM F5", "传奇"))
        assertEquals(venomF5, richCatalog.car("VENOM F5", "传奇"))
        assertEquals("DBS SUPERLEGGERA", richCatalog.displayLabel("DBS SUPERLEGGERA", "白金"))

        // Search works seamlessly for both Chinese nicknames and English titles
        assertEquals(listOf(e1400), richCatalog.search("电马", "宗师"))
        assertEquals(listOf(ioniq), richCatalog.search("5n", "青铜"))
        assertEquals(listOf(ioniq), richCatalog.search("5N", "青铜"))
        assertEquals(listOf(mistral), richCatalog.search("风龙", "青铜"))
        assertEquals(listOf(gemera), richCatalog.search("杰弟", "青铜"))
        assertEquals(listOf(nevera), richCatalog.search("兔子", "宗师"))
        assertEquals(listOf(mistral), richCatalog.search("mistral", "宗师"))
        assertEquals("风龙 · Bugatti Mistral", richCatalog.displayCar(mistral))

        // Underlying persisted keys remain standard English keys (never Chinese display labels!)
        val lists = MpCarLists(mapOf("宗师" to listOf("MISTRAL")), emptyMap())
        val updated = lists.append("宗师", listOf(gemera.name), richCatalog)
        assertEquals(listOf("MISTRAL", "Koenigsegg Gemera"), updated.preferred("宗师"))
        assertFalse(updated.preferred("宗师").any { it.contains("风龙") || it.contains("杰弟") })
    }
}
