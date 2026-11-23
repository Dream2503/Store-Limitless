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
- `STORELIMITLESS_PROXY_TOKEN`

Values must be literal Python assignments, for example
`DATABASE_URL: str = "postgresql://..."` or
`DISCORD_FILE_DUMP_ID: int = 123456789`. The build script parses the Python
syntax without executing the file. Dynamic expressions such as
`os.environ.get(...)` are not extracted.

At least `DATABASE_URL`, a `SECRET_KEY` of 32 or more characters, `DISCORD_TOKEN`, and a positive `DISCORD_FILE_DUMP_ID` are required. Google API key and proxy token are optional.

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

## Native Android video playback

Video previews on Android are handed off from the React/WebView interface to
a dedicated native AndroidX Media3 (ExoPlayer) screen. The player reads the
original signed StoreLimitless stream URL progressively. It does not download
the complete file first and does not create separate audio, video, or subtitle
files.

Media3 1.11.1's progressive extractor demuxes the original container while
bytes are being received. The native player exposes separate audio and
embedded subtitle track selectors, uses Android's platform decoders where
available, and renders supported subtitle tracks in the native video surface.
The player also handles audio focus and headset removal. The initial buffer
threshold is 2.5 seconds, the rebuffer threshold is 6 seconds, and the
configured buffer window is 15–90 seconds.

The stream endpoint already supports HTTP byte ranges, so Media3 can request
metadata and seek ranges without the browser MediaSource implementation. The
track menus list tracks Media3 reports as supported by the current device.
Container/extractor support and hardware decoder availability still apply;
this is not a promise of VLC's full codec coverage. Complex ASS styling and
bitmap subtitle variants should be validated against real files and devices.
The desktop website continues to use its existing browser player; this change
does not alter desktop playback.

## Features not yet native on Android

The standalone app runs its own local API, but not every desktop-only optional
service has an Android implementation yet:

- Python `libtorrent` is a native desktop extension and is not included in this
  Chaquopy build. The API can start normally, but torrent preview/download
  endpoints report that the Android torrent engine is unavailable. An
  Android-ABI libtorrent build and bridge are still required.
- The desktop FTP server, Playwright/browser automation, Cloudflare Tunnel
  manager, and desktop Redis server are not bundled. They are not required for
  local WebView access to the API and ordinary file uploads/downloads. Playwright's
  managed Chromium binaries target desktop operating systems; this APK uses
  Android's native System WebView instead. JavaScript-rendered Bhadoo GDIndex
  folders are rendered by a hidden native WebView, including the site's
  JavaScript-driven pagination. The rendered DOM is then passed to the same
  Python row parser and folder-import pipeline used by desktop builds.
  Standard HTTP directory indexes continue to use the Android-compatible parser.
- Android background scheduling keeps the app process eligible while
  transfers are active. A WebView upload still owns browser File handles, so a
  force-stop or process death can interrupt an in-flight upload. This build
  does not yet provide native, process-death-resumable transfer workers.

## Build prerequisites

The one-command builder automatically checks and installs missing tools on
Ubuntu/Debian Linux. It requires internet access and sudo access when system
packages such as JDK 17 must be installed.

It prepares:

- JDK 17 (via the system package manager)
- Gradle 8.13 (downloaded into `~/.local/opt/storelimitless-android`)
- Node.js 22.13+ and npm (downloaded locally when needed)
- Android SDK command-line tools, Platform 36, Build Tools 36.0.0, and
  platform-tools (under `$ANDROID_HOME`, defaulting to `~/Android/Sdk`)
- Python 3.10+ (uses the system interpreter; installs the Ubuntu/Debian
  Python packages if missing)

The SDK installer accepts the Android SDK licences non-interactively.

## Build the Android release APK locally

From the repository root, update `main` and run the unified build in frontend mode. This deploys the Vercel frontend, builds the APK, and replaces only the Android asset on the GitHub release:

```bash
git switch main
git pull --ff-only origin main
./build.sh frontend
```

The builder reads literal values from your local `core/utils/env.py`,
validates the database and Discord storage configuration, generates the
private build-only `mobile-env.json` asset, invokes Gradle's
`assembleRelease` task, verifies the resulting APK, and writes:

```text
releases/android/StoreLimitless.apk
```

The toolchains and downloads are cached between runs, so subsequent builds
reuse them and proceed directly to the build if everything is already
installed.

Install the APK on a connected Android device with:

```bash
adb devices
adb install -r releases/android/StoreLimitless.apk
```

After changing any literal values in `core/utils/env.py`, run
`./build.sh frontend` again. The release variant is signed with the standard
local debug key for personal testing. Use your own private keystore before
distributing it to anyone else.

For advanced use, `python3 android/build_android.py` still runs the APK
builder directly, but it expects Gradle, Node.js/npm, JDK 17, and the Android
SDK to already be configured.

## Startup diagnostics

The app writes the Python bootstrap traceback to
`files/mobile-startup.log` in its application-private storage. Runtime logs
are written to `files/logs.log`. Use Android Studio's Logcat and Device File
Explorer to inspect them when the local servers fail to start.
