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
- A dashboard reload or Android pull-to-refresh calls the authenticated
  `GET /auth/tree` endpoint and reads the existing SQLite-backed metadata cache.
  The refresh icon beside the clipboard/theme controls explicitly calls
  `GET /auth/tree?refresh=true` to rebuild the signed-in account's directory
  and file hashes from PostgreSQL. A successful login performs the same rebuild.
  Upload jobs, progress, sessions, and unrelated SQLite state are preserved.
- The embedded backend uses the bundled frontend files in app-private storage
  and runs both HTTP listeners on loopback only.
- The native Media3 video surface is fitted to the React player bounds with
  explicit centered child dimensions. Portrait and square videos therefore
  retain their source aspect ratio and show equal black side bars when the
  player rectangle is wider than the video.
- Pydantic 1.10 is used in the Android package to avoid a compiled
  `pydantic-core` dependency. A compatibility base model preserves the small
  Pydantic v2 API surface used by the existing database models.
- Android document and folder pickers use the Storage Access Framework.
  Nested folder paths are preserved during upload. Folder enumeration is
  limited to 5,000 files.
- Android 14+ uses a User-Initiated Data Transfer Job while earlier versions
  use a foreground `dataSync` service for transfers.

## YouTube importing

Android YouTube imports use the bundled `yt-dlp` runtime without installing the
desktop FFmpeg/FFprobe command-line tools. The downloader first prefers a
progressive file which already contains both audio and video. When the source
exposes only adaptive streams, it downloads an AVC video-only MP4 and an AAC
audio-only M4A independently, then calls
`com.storelimitless.mobile.YouTubeMediaMuxer` through Chaquopy.

The Kotlin helper uses Android `MediaExtractor` to read encoded samples and
`MediaMuxer` to interleave them into a single MP4. It does not decode or
re-encode the tracks, and it does not use the Media3 FFmpeg audio-decoder
extension as a command-line tool. This fallback requires both compatible AVC
and AAC source formats. MP4 B-frame muxing is supported by the Android platform
from API 26, so separate-stream merging is limited to Android 8.0 and newer;
the existing single-file path remains available on older devices when the
source provides a suitable progressive format.

## Native Android video playback

Android keeps the **same React video player interface** used by the website.
The existing controls, styling, seek bar, gestures, keyboard shortcuts,
playback speed, volume, fullscreen, and feedback remain in
`frontend/src/pages/dashboard/components/ViewFile.jsx`. AndroidX Media3
(ExoPlayer) is embedded as the playback/demuxing engine behind that interface;
it does not open a separate player screen and does not provide a second set of
visible playback controls.

`NativeMedia3Controller.kt` owns the progressive Media3 player and a native
TextureView positioned behind the transparent WebView. The React player
synchronizes play/pause, seeking, volume, speed, fullscreen, and track choices
through the `AndroidTransfers` JavaScript bridge. The compact **AUDIO**,
**VIDEO** (when multiple video tracks are discovered), and **CC** controls open
track menus styled with the existing player.

Media3 1.11.1's progressive extractor demuxes the original signed StoreLimitless
stream while bytes are received. It does not download the complete file first
or create separate audio, video, or subtitle files. The native player fills the
available viewer area so the video and its controls use one clean surface; the
dashboard remains mounted for cached state and transfers but is hidden while a
viewer route is active.

Media3 uses Android platform decoders first and enables decoder fallback. The
pinned FFmpeg audio extension
(`io.github.linusbjorklund.glimt:media3-ffmpeg-decoder:1.11.1-1`) adds AC-3,
E-AC-3, DTS and MP3 audio decoding when no platform decoder is available. It is
built from Media3 1.11.1 and FFmpeg 6.0.2 in an LGPL 2.1-or-later configuration.
Its release checksum, build record and license are documented under
`android/app/src/main/assets/licenses/`. This extension is for audio only:
video decoding still uses Android MediaCodec, so HEVC Main10 playback remains
dependent on the decoders supplied by the device. Decoder fallback allows
Media3 to try alternate platform codecs but cannot add a video codec the device
does not provide.

The engine handles audio focus and headset removal. Text subtitle cues continue
through the StoreLimitless React caption overlay, preserving the existing visual
style. Bitmap subtitle cues (including PGS and VobSub) are rendered by a native
Media3 `SubtitleView` layered above the TextureView and kept inside the measured
video frame. The native bitmap overlay is cleared when subtitles are turned off,
another text track is selected, or the player is released. The initial buffer
threshold is 2.5 seconds, the rebuffer threshold is 6 seconds, and the configured
buffer window is 15–90 seconds.

Track counts and menus include every track Media3 extracts from the container,
not only tracks marked supported by the current device. An unsupported track
remains visible with an unavailable note and cannot be selected on that
device. This distinction matters for alternate audio tracks: for example, a
Hindi track must not disappear merely because its codec is not supported by
the current Android decoder. Track availability still depends on what the
extractor discovers from the actual file. If Media3 discovers only one audio
track, inspect its extractor diagnostics and the file itself rather than
assuming the other language is selectable. Container/extractor support and
hardware decoder availability still apply; this is not a promise of VLC's full
codec coverage. Complex ASS styling still depends on the cue properties
supported by Media3's subtitle renderer. Desktop playback continues to use the
existing browser HTML media player and is not routed through Media3.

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

## Android update and runtime refresh

Every Android APK now contains `assets/runtime/build-info.json`, generated
from deterministic fingerprints of the bundled backend/Python sources,
Android runtime sources, dependencies, and frontend sources. On startup the
app compares those fingerprints with the last successfully installed build.

- A changed frontend fingerprint forces a complete replacement of the
  extracted `files/frontend-dist` directory. It does not depend on the
  human-readable `versionName`, which may remain unchanged between builds.
- A changed backend/runtime fingerprint clears disposable Python bytecode,
  WebView/application cache, and the temporary Python `.cache`, `.tmp`, and
  `.home` directories before the backend is imported and started.
- The update checker bypasses HTTP caches, validates the APK SHA-256 when
  GitHub supplies it, checks the package name/version/signing certificate,
  and refuses to install a lower or equal Android `versionCode`.
- The embedded API is asked to shut down before Android's package installer
  replaces the APK. On the next launch, the new build fingerprints are checked
  again before the local servers start.

This is intentionally a **clean runtime refresh, not an uninstall/data wipe**.
The app preserves the shared StoreLimitless files, transfer records, SQLite
job/session state, backups, logs, and WebView login storage. Those are user
state, not caches. Android's package installer still requires the normal
system confirmation for an APK update; an ordinary app cannot silently
uninstall/reinstall itself.

The app writes the Python bootstrap traceback to
`files/mobile-startup.log` in its application-private storage. Runtime logs
are written to `files/logs.log`. Use Android Studio's Logcat and Device File
Explorer to inspect them when the local servers fail to start.

### In-app update checks

The app checks its configured GitHub release when opened and approximately every 90 seconds while visible, with shorter bounded retries for temporary errors and longer waits when GitHub rate-limits requests. Asset metadata is revalidated using ETag when available. A new APK downloads automatically with progress and checksum verification, followed by a themed Install update / Later dialog. Android's system installer still requires confirmation. Existing app data is not cleared. The updater cannot detect an APK until GitHub has finished publishing the replacement asset.


### Colab-assisted startup

The APK first checks the hosted registry and backend health. An active local transfer retains its local backend. If the hosted service is unavailable, the app opens the configured notebook in the system browser. Sign in to Google if necessary, choose Runtime > Run all, and return to StoreLimitless. The app shows an indeterminate progress bar with elapsed time, polls the hosted registry and health, and selects the hosted backend when ready. Choose Start local server instead to skip the wait, or wait up to approximately three minutes (plus any in-flight health request). Local startup then uses the existing 120-second readiness check. Android may suspend the activity in the background, so return to the app after initiating execution.

The notebook can be shared as Viewer. Public Editor access is unsafe. The APK does not execute notebook code, store Google credentials, inject browser JavaScript, or bypass Google authorization. Official Colab CLI currently supports Linux/macOS, not Android; unattended execution requires a separately authorized, supported launcher. Colab usage remains subject to Google's runtime terms.

Standalone JVM check (from the repository root, with Kotlin installed):

```sh
kotlinc android/app/src/main/java/com/storelimitless/mobile/ColabStartupWait.kt android/tests/ColabStartupWaitTest.kt -include-runtime -d /tmp/colab-startup-test.jar
java -jar /tmp/colab-startup-test.jar
```
