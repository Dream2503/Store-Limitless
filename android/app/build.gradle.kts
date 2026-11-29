import org.gradle.api.tasks.Sync

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

val repositoryRoot = rootProject.projectDir.parentFile
val appVersionCode = providers.gradleProperty("storelimitlessVersionCode").orNull?.toIntOrNull() ?: 4
val appVersionName = providers.gradleProperty("storelimitlessVersionName").orNull ?: "0.3.3"
val frontendDirectory = repositoryRoot.resolve("build/android/frontend")
val generatedPythonDirectory = layout.buildDirectory.dir("generated/chaquopy")
val generatedMobileAssets = repositoryRoot.resolve("build/android/generated/mobile-assets")
val generatedFrontendAssets = repositoryRoot.resolve("build/android/generated/frontend-assets")

android {
    namespace = "com.storelimitless.mobile"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.storelimitless.mobile"
        minSdk = 24
        targetSdk = 36
        // android/build_android.py supplies a monotonically increasing build number
        // so Android accepts every APK published to the single GitHub release.
        versionCode = appVersionCode
        versionName = appVersionName

        ndk {
            // ARM64 is the first supported device target. x86_64 is retained
            // for Android Studio emulators.
            abiFilters += listOf("arm64-v8a", "x86_64")
        }
    }

    buildTypes {
        debug {
            applicationIdSuffix = ".debug"
            versionNameSuffix = "-debug"
        }
        release {
            // Personal/local installable APK. Sign with the standard debug key;
            // replace this with a private release keystore before distribution.
            signingConfig = signingConfigs.getByName("debug")
            isMinifyEnabled = false
            isShrinkResources = false
        }
    }

    sourceSets {
        getByName("main") {
            assets.srcDir(generatedMobileAssets)
            assets.srcDir(generatedFrontendAssets)
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    packaging {
        jniLibs {
            useLegacyPackaging = false
        }
    }
}

chaquopy {
    defaultConfig {
        version = "3.12"
        // Match the host interpreter to the app runtime. The unified build.sh
        // orchestrator invokes the internal Android builder which installs it.
        buildPython(System.getenv("CHAQUOPY_BUILD_PYTHON") ?: "python3.12")
        pip {
            install("-r", rootProject.file("requirements-mobile.txt").absolutePath)
        }
    }
    sourceSets {
        getByName("main") {
            srcDir(generatedPythonDirectory)
        }
    }
}

dependencies {
    implementation("androidx.core:core:1.15.0")
    implementation("androidx.webkit:webkit:1.18.0")
    implementation("androidx.media3:media3-exoplayer:1.11.1")
    implementation("androidx.media3:media3-decoder:1.11.1")
    implementation("androidx.media3:media3-ui:1.11.1")
    // LGPL FFmpeg extension adds AC-3, E-AC-3, DTS and MP3 audio decoders
    // when the Android platform has no decoder for the selected track.
    implementation("io.github.linusbjorklund.glimt:media3-ffmpeg-decoder:1.11.1-1@aar")
}

// Compile the existing React app and put the production output at the root of
// the WebView asset domain. npm install preserves the workspace's dependency
// cache; Gradle skips this task entirely when its lockfile/output are current.
tasks.register<Exec>("installFrontendDependencies") {
    workingDir(frontendDirectory)
    commandLine("npm", "install", "--prefer-offline", "--no-audit", "--no-fund")
    inputs.files(
        frontendDirectory.resolve("package.json"),
        frontendDirectory.resolve("package-lock.json"),
    )
    outputs.dir(frontendDirectory.resolve("node_modules"))
}

tasks.register<Exec>("buildFrontend") {
    dependsOn("installFrontendDependencies")
    workingDir(frontendDirectory)
    commandLine("npm", "run", "build")
    inputs.files(
        frontendDirectory.resolve("package.json"),
        frontendDirectory.resolve("package-lock.json"),
        fileTree(frontendDirectory.resolve("src")),
        fileTree(frontendDirectory.resolve("public")),
        frontendDirectory.resolve("index.html"),
        frontendDirectory.resolve("vite.config.js"),
    )
    outputs.dir(frontendDirectory.resolve("dist"))
}

tasks.register<Sync>("syncFrontendAssets") {
    dependsOn("buildFrontend")
    from(frontendDirectory.resolve("dist"))
    into(generatedFrontendAssets)
}


tasks.register<Sync>("preparePythonSources") {
    from(repositoryRoot) {
        include("backend/**/*.py")
        include("core/**/*.py")
        exclude("**/__pycache__/**")
        exclude("**/*.pyc")
    }
    into(generatedPythonDirectory)
}

tasks.named("preBuild").configure {
    dependsOn("syncFrontendAssets", "preparePythonSources")
}

 // Chaquopy's source merge task reads generatedPythonDirectory. Wire it
 // directly to the task which creates that directory for reliable task ordering.
tasks.configureEach {
    if (name.startsWith("merge") && name.endsWith("Assets")) {
        dependsOn("syncFrontendAssets")
    }
    if (name.startsWith("merge") && name.endsWith("PythonSources")) {
        dependsOn("preparePythonSources")
    }
}
