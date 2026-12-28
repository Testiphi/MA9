# Preserve reflection metadata required by Chaquopy JNI/Java bridge and AIDL/Parcelable lookups.
-keepattributes Signature,InnerClasses,EnclosingMethod,Exceptions,RuntimeVisibleAnnotations

# Chaquopy Python <-> JVM runtime and host callbacks called by name from Python.
-keep class com.chaquo.python.** { *; }
-keep class com.ma9.host.runtime.PythonBridge { *; }
-keep class com.ma9.host.runtime.PythonBridge$KotlinHostCallbacks { *; }
-keep class com.ma9.host.runtime.PythonBridge$Companion { *; }

# Shizuku Binder, ContentProvider, UserService constructor/methods, and AIDL interfaces.
-keep class com.ma9.host.input.ShizukuTouchUserService { *; }
-keep class com.ma9.host.input.ITouchInjectorService** { *; }
-keep class com.ma9.host.input.Ma9ShizukuProvider { *; }
-keep class rikka.shizuku.** { *; }
-keep class rikka.sui.** { *; }
-keep class moe.shizuku.** { *; }
-keepclassmembers class * implements android.os.Parcelable {
    public static final android.os.Parcelable$Creator CREATOR;
}

# ONNX Runtime Android JNI entrypoints.
-keep class ai.onnxruntime.** { *; }
