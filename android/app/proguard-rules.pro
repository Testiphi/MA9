# Keep Chaquopy Python bridge methods, ONNX Runtime JNI, and Shizuku UserService AIDL
-keep class com.ma9.host.runtime.PythonBridge$KotlinHostCallbacks { *; }
-keep class com.ma9.host.input.ShizukuTouchUserService { *; }
-keep class com.ma9.host.input.ITouchInjectorService** { *; }
-keep class ai.onnxruntime.** { *; }
