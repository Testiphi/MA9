# Python calls the host callbacks by their JVM names. Chaquopy also resolves the
# bundled Java/Python interface and JNI entry points at runtime.
-keep class com.chaquo.python.** { *; }
# Shizuku looks up the UserService class and constructor across the Binder boundary.
-keep class com.ma9.host.runtime.PythonBridge$KotlinHostCallbacks { *; }
-keep class com.ma9.host.input.ShizukuTouchUserService { *; }
-keep class com.ma9.host.input.ITouchInjectorService** { *; }
-keep class ai.onnxruntime.** { *; }
