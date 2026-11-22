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

## Android startup configuration

The Android app does not show an environment setup screen. On launch it reads
the configuration asset bundled into the APK and immediately starts the
embedded FastAPI server and React frontend.

The local build script reads these values from `core/utils/env.py`:

- `DATABASE_URL`
- `SECRET_KEY`
- `GOOGLE_API_KEY`
- `DISCORD_TOKEN` and `DISCORD_FILE_DUMP_ID`
- `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `TELEGRAM_TOKEN`, and
  `TELEGRAM_FILE_DUMP_ID`
- `TELEGRAM_USER_SESSION_STRING`
- `STORELIMITLESS_PROXY_TOKEN`

Values must be literal Python assignments, for example
`DATABASE_URL: str = "postgresql://..."` or
`DISCORD_FILE_DUMP_ID: int = 123456789`. The build script parses the Python
syntax without executing the file. Dynamic expressions such as
`os.environ.get(...)` are not extracted.

At least `DATABASE_URL`, a `SECRET_KEY` of 32 or more characters, and one
complete storage provider (Discord or Telegram) are required. Google API key,
Telegram user session, and proxy token are optional.

**Security warning:** the generated `mobile-env.json` is packaged inside the
APK. APK contents can be extracted, so all credentials in `core/utils/env.py`
become recoverable by anyone who obtains the APK. This is intended only for
your private testing builds. Do not publish or share these APKs. Keep the
credential-bearing local `env.py` out of commits and back it up before pulling
changes that touch that file.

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

Install these tools on your build computer:

1. JDK 17.
2. Android Studio / Android SDK Platform 36 and Build Tools 36.
3. Gradle 8.13.
4. Python 3.10 or newer.
5. Node.js 22.13 or newer and npm.

Set `ANDROID_HOME` (or `ANDROID_SDK_ROOT`) to your Android SDK directory,
and ensure the SDK's `platform-tools` directory is on `PATH` if you want to
install the APK with `adb`.

## Build the Android release APK locally

Run these commands from the repository root on Ubuntu/Linux:

```bash
git checkout mobile-development
git pull origin mobile-development
python3 android/build_android.py
```

The script reads the literal values from `core/utils/env.py`, validates the
database and storage-provider settings, generates the private build-only
`mobile-env.json` asset under `android/app/build/`, invokes Gradle's
`assembleRelease` task, and copies the installable APK to:

```text
releases/android/StoreLimitless.apk
```

Install it on a connected Android device with:

```bash
adb devices
adb install -r releases/android/StoreLimitless.apk
```

To rebuild after changing any values in `core/utils/env.py`, run
`python3 android/build_android.py` again. The release variant is signed with
the standard local debug key for personal testing. Use your own private
keystore before distributing it to anyone else.

Do not build by invoking `gradle assembleRelease` directly: use the Python
script so the configuration asset is generated first and the APK is copied
into `releases/android/`.

## Startup diagnostics

The app writes the Python bootstrap traceback to
`files/mobile-startup.log` in its application-private storage. Runtime logs
are written to `files/logs.log`. Use Android Studio's Logcat and Device File
Explorer to inspect them when the local servers fail to start.
