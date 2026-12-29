package com.ma9.host.ui

import com.ma9.host.input.InputMode
import org.junit.Assert.*
import org.junit.Test
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

class OnboardingGuideHelperTest {
    private val guide = OnboardingGuideHelper

    @Test fun lenovoPhonesAndTabletsHaveBatteryAndRecentTaskInstructions() {
        for (name in listOf("LENOVO", "Legion", "联想", "拯救者", "ZUI", "ZUXOS")) {
            for (text in listOf(guide.backgroundGuide(name, ""), guide.backgroundGuide("", name))) {
                assertTrue("拯救者" in text && "无限制" in text && "最近任务" in text && "锁定" in text)
            }
        }
    }

    @Test fun firstMissingStepWinsAndOnlyNewAndroidPromptsForFullDisplay() {
        assertTrue(guide.nextStep(false, true, true, 37).contains("①"))
        assertTrue(guide.nextStep(true, false, true, 37).startsWith("②"))
        assertTrue(guide.nextStep(true, true, false, 34).contains("整个屏幕"))
        assertFalse(guide.nextStep(true, true, false, 33).contains("整个屏幕"))
        assertTrue(guide.nextStep(true, true, true, 37).startsWith("④"))
    }

    @Test fun defaultGuideNeedsNoShellVocabularyOrWindowReadPermission() {
        for (mode in listOf(InputMode.AUTO, InputMode.ACCESSIBILITY)) {
            assertTrue(guide.inputHint(mode).contains("仅注入手势，零读屏权限"))
            assertTrue(guide.missingInput(mode).contains("开启无障碍触控"))
            assertFalse((guide.inputHint(mode) + guide.missingInput(mode)).contains("Shizuku"))
        }
        assertTrue(guide.missingInput(InputMode.SHIZUKU).contains("Stellar"))
    }

    @Test fun backgroundAdviceRecognizesBrandOrManufacturerAndIncludesTaskLock() {
        for ((names, hint) in listOf(
            "Xiaomi Redmi" to "省电策略", "OPPO OnePlus realme" to "耗电管理",
            "vivo iQOO" to "后台高耗电", "HUAWEI HONOR" to "应用启动管理", "other" to "无限制",
        )) for (name in names.split(" ")) {
            assertTrue(guide.backgroundGuide(name, "").contains(hint))
            assertTrue(guide.backgroundGuide("", name).contains(hint))
            assertTrue(guide.backgroundGuide(name, "").contains("锁定"))
        }
    }

    @Test fun setupButtonsStayInOrderAndAllHomeButtonsCanGrow() {
        val xml = File("src/main/res/layout/activity_main.xml")
        val buttons = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(xml).getElementsByTagName("Button")
        val ids = (0 until buttons.length).map {
            val attrs = buttons.item(it).attributes
            val id = attrs.getNamedItem("android:id").nodeValue.substringAfter('/')
            assertEquals(id, "wrap_content", attrs.getNamedItem("android:layout_height").nodeValue)
            assertNotNull(id, attrs.getNamedItem("android:minHeight"))
            id
        }
        val steps = listOf("btnGrantAccessibility", "btnGrantOverlay", "btnStartProjection", "btnBackgroundGuide")
        assertEquals(steps, ids.filter { it in steps })
    }
}
