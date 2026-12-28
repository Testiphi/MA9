package com.ma9.host.runtime

import com.ma9.host.input.ITouchInjectorService
import com.ma9.host.input.Ma9ShizukuProvider
import com.ma9.host.input.ShizukuTouchUserService
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Contract test ensuring R8 keep rules cover every Chaquopy reflection surface,
 * Shizuku Binder/UserService/Provider boundary, and ONNX Runtime JNI entrypoint.
 */
class ProguardRulesContractTest {
    private fun findProguardFile(): File {
        val candidates = listOf(
            File("proguard-rules.pro"),
            File("app/proguard-rules.pro"),
            File("android/app/proguard-rules.pro"),
        )
        return candidates.first { it.isFile }
    }

    @Test
    fun proguardRulesKeepChaquopyShizukuBinderAndOnnxRuntime() {
        val text = findProguardFile().readText(Charsets.UTF_8)
        val required = listOf(
            "-keepattributes Signature,InnerClasses,EnclosingMethod,Exceptions,RuntimeVisibleAnnotations",
            "-keep class com.chaquo.python.** { *; }",
            "-keep class com.ma9.host.runtime.PythonBridge\$KotlinHostCallbacks { *; }",
            "-keep class com.ma9.host.input.ShizukuTouchUserService { *; }",
            "-keep class com.ma9.host.input.ITouchInjectorService** { *; }",
            "-keep class com.ma9.host.input.Ma9ShizukuProvider { *; }",
            "-keep class rikka.shizuku.** { *; }",
            "-keep class moe.shizuku.** { *; }",
            "-keep class ai.onnxruntime.** { *; }",
        )
        for (rule in required) {
            assertTrue("Missing R8 keep rule: $rule", rule in text)
        }
    }

    @Test
    fun chaquopyHostCallbacksAndShizukuBinderEntrypointsAreResolvableByReflection() {
        val callbackNames = PythonBridge.KotlinHostCallbacks::class.java.methods.map { it.name }.toSet()
        val expectedPythonCalls = setOf(
            "captureFrameMeta",
            "capturePageFrameMeta",
            "takeLastRgbaBytes",
            "getDisplaySize",
            "ocrDetectBgr",
            "ocrLinesBgr",
            "inspectCurrentGame",
            "tap",
            "swipe",
            "touchDown",
            "touchMove",
            "touchUp",
            "isStopping",
            "waitIfPausedOrStopping",
            "isInputReady",
            "getSuspendedMillis",
            "onLog",
            "onLootProgress",
            "onRaceStart",
            "onRaceAction",
            "getSupportsMultitouch",
            "getInputBackendName",
            "getSafeInsetLeft",
            "getSafeInsetRight",
            "setOverlayStealth",
        )
        for (name in expectedPythonCalls) {
            assertTrue("Missing KotlinHostCallbacks method required by Python: $name", name in callbackNames)
        }

        // Shizuku UserService requires no-arg and Context constructors + AIDL methods.
        val userServiceCtors = ShizukuTouchUserService::class.java.constructors
        assertTrue("ShizukuTouchUserService must expose no-arg ctor", userServiceCtors.any { it.parameterCount == 0 })
        assertTrue("ShizukuTouchUserService must expose 1-arg Context ctor", userServiceCtors.any { it.parameterCount == 1 })
        val aidlMethods = ITouchInjectorService::class.java.methods.map { it.name }.toSet()
        for (m in listOf("ping", "getUid", "tap", "swipe", "touchDown", "touchMove", "touchUp", "inspectCurrentGame")) {
            assertTrue("Missing AIDL method on ITouchInjectorService: $m", m in aidlMethods)
        }
        assertTrue(Ma9ShizukuProvider::class.java.constructors.any { it.parameterCount == 0 })
    }
}
