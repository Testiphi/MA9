import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

val localProps = Properties().apply {
    val file = rootProject.file("local.properties")
    if (file.isFile) {
        file.inputStream().use { load(it) }
    }
}
fun resolveLocalOrEnv(propKey: String, envKey: String): String? =
    (project.findProperty(propKey) as String?)?.trim()?.takeIf { it.isNotEmpty() }
        ?: localProps.getProperty(propKey)?.trim()?.takeIf { it.isNotEmpty() }
        ?: System.getenv(envKey)?.trim()?.takeIf { it.isNotEmpty() }

val configuredBuildPython = resolveLocalOrEnv("ma9.buildPython", "MA9_BUILD_PYTHON")
// Several local candidates can share one public version. Include only the short source revision.
val sourceRevision = providers.gradleProperty("ma9.revision").orNull ?: runCatching {
    providers.exec {
        workingDir(rootProject.projectDir.parentFile)
        commandLine("git", "--no-optional-locks", "rev-parse", "--short=7", "HEAD")
        isIgnoreExitValue = true
    }.standardOutput.asText.get().trim()
}.getOrDefault("")
val revision = sourceRevision.takeIf { it.matches(Regex("[0-9a-f]{7,12}")) }.orEmpty()
// Enable the shrinker for local release verification before promoting it to the device-tested release path.
val shrinkRelease = providers.gradleProperty("ma9.shrinkRelease").orNull == "true"

// Release signing credentials are supplied exclusively via local.properties / Gradle properties / env vars.
val releaseStoreFile = resolveLocalOrEnv("ma9.release.storeFile", "MA9_RELEASE_STORE_FILE")
val releaseStorePassword = resolveLocalOrEnv("ma9.release.storePassword", "MA9_RELEASE_STORE_PASSWORD")
val releaseKeyAlias = resolveLocalOrEnv("ma9.release.keyAlias", "MA9_RELEASE_KEY_ALIAS")
val releaseKeyPassword = resolveLocalOrEnv("ma9.release.keyPassword", "MA9_RELEASE_KEY_PASSWORD")
val hasReleaseSigning = !releaseStoreFile.isNullOrBlank() &&
    !releaseStorePassword.isNullOrBlank() &&
    !releaseKeyAlias.isNullOrBlank() &&
    !releaseKeyPassword.isNullOrBlank()

android {
    namespace = "com.ma9.host"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.ma9.host"
        minSdk = 26
        targetSdk = 34
        versionCode = 128
        versionName = "0.3.10-beta"
        buildConfigField("String", "SOURCE_REVISION", "\"$revision\"")

        ndk {
            // Modern Android phones & tablets (keeps APK size compact with Chaquopy + ONNX Runtime)
            abiFilters += listOf("arm64-v8a")
        }
    }

    signingConfigs {
        if (hasReleaseSigning) {
            create("release") {
                storeFile = rootProject.file(releaseStoreFile!!)
                storePassword = releaseStorePassword
                keyAlias = releaseKeyAlias
                keyPassword = releaseKeyPassword
                enableV1Signing = true
                enableV2Signing = true
            }
        }
    }

    buildTypes {
        release {
            if (hasReleaseSigning) {
                signingConfig = signingConfigs.getByName("release")
            }
            isMinifyEnabled = shrinkRelease
            isShrinkResources = shrinkRelease
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
        debug {
            applicationIdSuffix = ".debug"
            versionNameSuffix = "-debug"
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        viewBinding = true
        buildConfig = true
        aidl = true
    }

    packaging {
        jniLibs {
            // Compress the download; Android extracts the native libraries during installation.
            useLegacyPackaging = true
        }
    }
    // Model assets can be deflated: AssetBundleExtractor already copies them to private files.
}

chaquopy {
    defaultConfig {
        // Python 3.10 matches Chaquopy's official prebuilt arm64-v8a opencv-python-headless wheel
        version = "3.10"
        if (!configuredBuildPython.isNullOrBlank()) {
            buildPython(configuredBuildPython)
        }
        pip {
            install("numpy==1.26.2")
            install("opencv-python-headless==4.5.1.48")
        }
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("com.google.android.material:material:1.12.0")
    implementation("androidx.constraintlayout:constraintlayout:2.1.4")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.4")

    // On-device PP-OCRv5 inference (assets/ma9_bundle/ocr/{det.onnx, rec.onnx, keys.txt})
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.19.2")

    // Stage 2 (Real-Time Racing): Shizuku 3-slot multi-touch UserService (auto-fallback to Accessibility)
    implementation("dev.rikka.shizuku:api:13.1.5")
    implementation("dev.rikka.shizuku:provider:13.1.5")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20160810")
}
