# StoreLimitless Android

This directory contains the first Android application shell for the existing
StoreLimitless React frontend and Python backend.

## Current implementation

- Native Android application module using Kotlin.
- Chaquopy embeds Python 3.12 in the APK.
- The existing React frontend is built with Vite during the Android Gradle build
  and copied into the APK assets.
- Android WebView serves the bundled frontend using AndroidX WebKit's
  `WebViewAssetLoader`.
- The frontend receives a runtime API URL of `http://127.0.0.1:8000`.
- `mobile_runtime.py` starts a loopback-only Uvicorn/FastAPI server without
  running the desktop process manager in `core/main.py`.
- Android-specific writable data is directed to the app-private files directory.

## Build prerequisites

Install:

1. Android Studio with Android SDK Platform 36 and Build Tools 36.
2. JDK 17.
3. Gradle 8.13 or a compatible Android Studio Gradle installation.
4. Node.js 22.12+ and npm.
5. Python 3.12 on the build machine (Chaquopy uses it for Python source packaging).

## Build a debug APK

Open this `android/` directory in Android Studio and allow Gradle sync to finish.
Then run the **app > Tasks > build > assembleDebug** Gradle task.

Alternatively, from this directory, run:

```bash
gradle --no-daemon assembleDebug
```

The APK output is:

```
app/build/outputs/apk/debug/app-debug.apk
```

Install it on an ARM64 Android device. An x86_64 emulator is also configured for
development.

## Important: this is the Android foundation, not yet a complete port

The native APK project and bundled frontend are in place, but the existing
backend cannot yet be assumed to run on Android. Before the APK can provide
working StoreLimitless features, the following backend work is still required:

- Complete the SQLite implementation behind the existing `Redis` facade and
  route all Android Redis operations to it, including atomic ingestion-queue
  operations and locks.
- Replace or redesign direct `psycopg`/PostgreSQL access for Android. Do not put
  a privileged Supabase database password or service-role credential in the APK.
- Package and validate Android-compatible wheels for FastAPI's dependency chain
  and every backend dependency actually imported by the API.
- Build and integrate an ARM64 Android libtorrent implementation.
- Replace unsupported desktop-only integrations (including Playwright/browser
  automation and process spawning) with Android-compatible implementations or
  disable those individual features on Android.
- Add Android-managed transfer lifecycle support so uploads and downloads can
  continue safely when the UI is backgrounded. The current bootstrap does not
  yet register a transfer foreground service or user-initiated transfer job.

The backend bootstrap writes its Python traceback to
`files/mobile-startup.log` inside the app's private data directory. Use
Android Studio's Logcat and Device File Explorer to inspect it during
development. Never copy desktop secrets or a privileged `.env` file into the
APK.
