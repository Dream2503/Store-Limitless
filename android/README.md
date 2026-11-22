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
- WebView file inputs use Android's system document picker for single- and
  multi-file selection. Folder selection is not yet bridged from the Android
  Storage Access Framework.
- A SQLite-backed Redis command adapter is selected automatically by the
  existing `Redis` facade on Android. Desktop Windows/Linux still use the
  existing Redis server and `redis.asyncio` client.
- The SQLite adapter covers the current string, hash, set and sorted-set
  commands used by the app, including the ingestion queue's known Lua scripts
  as equivalent atomic SQLite transactions. Its lock implementation is local
  to the one embedded API process.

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

## Build it on GitHub

The repository also includes a manual GitHub Actions workflow:

1. Open the repository's **Actions** tab.
2. Select **Build StoreLimitless Android APK**.
3. Select the `mobile-development` branch and choose **Run workflow**.
4. When the workflow succeeds, download the `storelimitless-android-debug`
   artifact from the run summary.

The workflow runs the SQLite adapter tests before assembling the debug APK.

## Run the SQLite adapter tests

From the repository root, with Python 3.12 available:

```bash
python -m unittest discover -s tests -p 'test_*.py' -v
```

## Important: this is the Android foundation, not yet a complete port

The native APK project and bundled frontend are in place, but the existing
backend cannot yet be assumed to run on Android. Before the APK can provide
working StoreLimitless features, the following backend work is still required:

- Run the SQLite adapter tests and verify the adapter on real Android devices.
  SQLite locks are process-local and do not coordinate separate app processes.
- Replace or redesign direct `psycopg`/PostgreSQL access for Android. The
  existing connection module creates a PostgreSQL pool during import, while
  the app's `core.utils.env` values are not shipped as application secrets.
  Do not put a privileged Supabase database password or service-role credential
  in the APK. A trusted remote database/API bridge or authenticated Supabase
  access with correct RLS is required before the embedded API can start.
- Package and validate Android-compatible wheels for FastAPI's dependency chain
  and every backend dependency actually imported by the API.
- Build and integrate an ARM64 Android libtorrent implementation.
- Replace unsupported desktop-only integrations (including Playwright/browser
  automation and process spawning) with Android-compatible implementations or
  disable those individual features on Android.
- Add Android-managed transfer lifecycle support so uploads and downloads can
  continue safely when the UI is backgrounded. The current bootstrap does not
  yet register a transfer foreground service or user-initiated transfer job.
- Add a native folder picker/bridge for the frontend's `webkitdirectory`
  folder-upload flow. The current document picker only selects files.
- Configure and package a verified set of Python wheels. The current Gradle
  module embeds Python source but intentionally does not attempt to install the
  entire desktop `requirements.txt`, which includes packages with native or
  desktop-only requirements.

The backend bootstrap writes its Python traceback to
`files/mobile-startup.log` inside the app's private data directory. Use
Android Studio's Logcat and Device File Explorer to inspect it during
development. Never copy desktop secrets or a privileged `.env` file into the
APK.
