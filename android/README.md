# StoreLimitless Android

The Android app is a native Kotlin shell around the existing React interface. It
packages the production Vite build into the APK and connects to the existing
authenticated StoreLimitless API. Database access and Discord/Telegram provider
credentials remain on the server; they are not copied into the APK.

## Mobile architecture

- Kotlin `MainActivity` hosts the bundled React app in Android WebView.
- The app uses the stable API proxy `https://cdn-storelimitless.vercel.app` by default.
- WebView serves the bundled interface under the virtual origin
  `https://storelimitless.vercel.app`. This matches the origin permitted by
  the current stable API proxy's CORS configuration. The origin is virtual:
  assets are loaded from the APK through AndroidX WebKit's
  `WebViewAssetLoader`; the app does not fetch the website's HTML.
- First-run setup stores only the HTTPS API base URL, encrypted with AES-GCM
  using a non-exportable Android Keystore key. The user can change it later
  from **API settings** in the dashboard sidebar.
- The frontend keeps using its existing login, upload, download, copy, queue,
  and streaming endpoints. User authentication remains the existing bearer-token
  flow.
- Android's Storage Access Framework handles multi-file and folder selection.
  Folder relative paths are passed to the React upload flow so nested folders
  are recreated on the server. Folder enumeration is limited to 5,000 files.
- The React upload queue informs the Android layer when work becomes active.
  Android 14+ schedules a User-Initiated Data Transfer Job; earlier versions use
  a `dataSync` foreground service with a persistent notification.
- The transfer component keeps the app process eligible to run while the app is
  backgrounded. The current upload body still runs in WebView and depends on
  the selected browser `File` handles. Android cannot resume a transfer after a
  force-stop, data clear, or process loss that destroys those handles; users
  must reopen the app and submit the affected files again.

## API configuration

The default API URL is:

`https://cdn-storelimitless.vercel.app`

The Vercel proxy uses the backend's current upstream registration, so a new
Cloudflare Quick Tunnel can be registered without rebuilding the APK.

A custom API base URL must:

1. Use HTTPS and point to the root of the StoreLimitless API.
2. Implement the same `/auth/*` and `/public/*` routes used by the frontend.
3. Allow the WebView app origin `https://storelimitless.vercel.app` in its CORS
   policy, including `Authorization`, `Content-Type`, and upload headers.

Do not enter database credentials, Supabase service-role keys, JWT signing
secrets, or storage-provider tokens in the app. Configure those only on the
trusted backend server. The encrypted Android setting is a server address, not
a secret store for backend infrastructure credentials.

## Build prerequisites

Install:

1. Android Studio with Android SDK Platform 36 and Build Tools 36.
2. JDK 17.
3. Gradle 8.13 (or open the project in Android Studio and use its Gradle wrapper).
4. Node.js 22.12 or newer and npm.

Python is not required to build the APK. The GitHub Actions workflow still sets
up Python to run the repository's standalone SQLite adapter tests.

## Build a debug APK

Open the `android/` directory in Android Studio, let Gradle sync, then run
`app > Tasks > build > assembleDebug`.

Or from the `android/` directory:

```bash
gradle --no-daemon assembleDebug
```

The APK is written to:

```text
app/build/outputs/apk/debug/app-debug.apk
```

## Build it on GitHub

The workflow **Build StoreLimitless Android APK** runs on pushes affecting the
Android or frontend project and can also be started manually:

1. Open the repository's **Actions** tab.
2. Select **Build StoreLimitless Android APK**.
3. Select `mobile-development` and choose **Run workflow**.
4. Download the `storelimitless-android-debug` artifact after a successful run.

The workflow runs the existing SQLite adapter tests, builds the Vite frontend,
assembles the debug APK, and uploads the APK as a build artifact.

## Known limits

This APK is a remote API client, not a port of the desktop process manager.
Desktop-only components such as Playwright, FTP, Cloudflare process management,
and the Python torrent engine run on the configured backend and are not bundled
into the Android package. Torrent imports work only when the connected server
supports them. The mobile app does not currently ship a local Android-native
libtorrent engine or a process-death-resumable native transfer worker.
