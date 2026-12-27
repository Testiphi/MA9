package com.ma9.host.service

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class HuntAdviceTest {
    @Test fun skipNullEmptyAndInvisibleValues() {
        for (v in listOf(null, JSONObject.NULL, 1, false, "", " \n\t", "\u200b\u3000\u202e\u0000")) {
            assertNull(HuntAdvice.message(v))
        }
    }

    @Test fun ordinaryMessageIsPlainAndTrimmed() {
        assertEquals("没有匹配的车辆。 请检查车库。", HuntAdvice.message("  没有匹配的车辆。\n\t请检查车库。 "))
    }

    @Test fun lengthLimitPreservesCharacters() {
        val text = "车".repeat(178) + "🏁" + "检查"
        assertEquals("车".repeat(178) + "🏁…", HuntAdvice.message(text))
    }
}
