# StoreLimitless Android

This is a **standalone Android build** of StoreLimitless. The APK contains the
React frontend, a Chaquopy Python 3.12 runtime, the FastAPI backend, its
Android-compatible dependencies, and the Android native shell.

It does not use the hosted Vercel frontend or hosted StoreLimitless API.

## Local-server architecture

When the APK opens, it starts both StoreLimitless servers inside the Android
application process:

| Component | Local address |
|---|---|
| React frontend (served from bundled Vite build) | `http://127.0.0.1:5173` |
| FastAPI backend | `http://127.0.0.1:8000` |
| Redis-compatible cache and job state | App-private SQLite database |

The WebView opens the local frontend at port 5173. The frontend's runtime
`/config.js` endpoint points its API calls to port 8000, matching the desktop
`HOST = "LOCAL"` behaviour.

Android does not run the desktop process manager in `core/main.py`. That
process manager starts desktop Vite, a Redis server, FTP, Cloudflare Tunnel,
and other operating-system processes which are not part of the Android app.
Instead, `mobile_runtime.py` starts the API and bundled static frontend
directly on loopback, initializes the SQLite state adapter, and keeps their
lifecycle in the Android app process.

## First-run configuration

On first launch, enter the same backend configuration values used by your
StoreLimitless LOCAL installation:

- **PostgreSQL connection URL** (`DATABASE_URL`), for example a Supabase
  PostgreSQL connection string with TLS enabled.
- **JWT signing secret** (`SECRET_KEY`), at least 32 characters.
- At least one complete storage provider:
  - Discord bot token and file-dump channel ID; or
  - Telegram API ID, API hash, bot token, and file-dump chat/channel ID.

Google API key, Telegram user session string, and proxy token are optional.

The values are encrypted at rest with AES-GCM using an Android Keystore key.
They are decrypted only when the embedded Python server starts. The app
connects directly from the phone to the configured PostgreSQL database and
Discord/Telegram provider. The APK does not contain your personal server
credentials.

You can change these values later using **Local server settings** in the
dashboard sidebar. Saving new settings restarts the app process so all Python
modules are re-imported with the updated environment.

## Android-specific backend adaptations

- The existing PostgreSQL model layer uses the pure-Python `pg8000` adapter
  on Android. The same PostgreSQL schema initialization and migration script
  runs on first boot and subsequent app starts. Windows/Linux continue using
  the existing `psycopg_pool` path.
- The existing Redis facade uses `SQLiteRedisClient` on Android. The desktop
  Redis server and redis-py client remain unchanged.
- The embedded backend uses the bundled frontend files in app-private storage
  and runs both HTTP listeners on loopback only.
- Pydantic 1.10 is used in the Android package to avoid a compiled
  `pydantic-core` dependency. A compatibility base model preserves the small
  Pydantic v2 API surface used by the existing database models.
- Android document and folder pickers use the Storage Access Framework.
  Nested folder paths are preserved during upload. Folder enumeration is
  limited to 5,000 files.
- Android 14+ uses a User-Initiated Data Transfer Job while earlier versions
  use a foreground `dataSync` service for transfers.

## Features not yet native on Android

The standalone app runs its own local API, but not every desktop-only optional
service has an Android implementation yet:

- Python `libtorrent` is a native desktop extension and is not included in this
  Chaquopy build. The API can start normally, but torrent preview/download
  endpoints report that the Android torrent engine is unavailable. An
  Android-ABI libtorrent build and bridge are still required.
- The desktop FTP server, Playwright/browser automation, Cloudflare Tunnel
  manager, and desktop Redis server are not bundled. They are not required for
  local WebView access to the API and ordinary file uploads/downloads.
- Android background scheduling keeps the app process eligible while
  transfers are active. A WebView upload still owns browser File handles, so a
  force-stop or process death can interrupt an in-flight upload. This build
  does not yet provide native, process-death-resumable transfer workers.

## Build prerequisites

Install:

1. Android Studio with Android SDK Platform 36 and Build Tools 36.
2. JDK 17.
3. Gradle 8.13 (or open the project in Android Studio and use its Gradle
   integration).
4. Node.js 22.13 or newer and npm.

Chaquopy embeds Python 3.12 and installs the Android-specific package list from
`android/requirements-mobile.txt`. Python does not need to be installed
separately on the build machine.

## Build a debug APK

Open the `android/` directory in Android Studio and run
`app > Tasks > build > assembleDebug`.

Or from the `android/` directory:

```bash
gradle --no-daemon assembleDebug
```

The APK is written to:

```text
app/build/outputs/apk/debug/app-debug.apk
```

## GitHub Actions build

The **Build StoreLimitless Android APK** workflow runs for changes to the
Android, backend, core, frontend, or workflow sources. It can also be started
manually from the Actions tab on the `mobile-development` branch.

The workflow tests the SQLite state adapter, builds the Vite frontend,
assembles the standalone debug APK, and uploads
`storelimitless-android-debug` as an artifact.

## Startup diagnostics

The app writes the Python bootstrap traceback to
`files/mobile-startup.log` in its application-private storage. Runtime logs
are written to `files/logs.log`. Use Android Studio's Logcat and Device File
Explorer to inspect them when the local servers fail to start.

## Automated build validation

The standalone Android build workflow runs on pushes, pull requests targeting
`mobile-development`, and manual workflow dispatches. It compiles the Python
backend, tests the SQLite and PostgreSQL adapters, and assembles the APK.
