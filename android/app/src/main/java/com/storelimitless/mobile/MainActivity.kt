package com.storelimitless.mobile

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ActivityInfo
import android.content.res.Configuration
import android.database.Cursor
import android.net.Uri
import android.os.Bundle
import android.os.Build
import android.graphics.drawable.GradientDrawable
import android.content.res.ColorStateList
import android.view.Gravity
import android.view.OrientationEventListener
import android.view.Surface
import android.view.View
import android.view.WindowInsets
import android.widget.FrameLayout
import android.widget.ProgressBar
import android.provider.DocumentsContract
import android.provider.Settings
import android.provider.OpenableColumns
import android.util.Log
import androidx.core.content.FileProvider
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.ConsoleMessage
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.net.URI
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

class MainActivity : Activity() {
    private lateinit var webView: WebView
    private lateinit var contentRoot: FrameLayout
    private lateinit var nativeMedia3Controller: NativeMedia3Controller;
    private val startupExecutor: ExecutorService = Executors.newSingleThreadExecutor()
    @Volatile private var startupCancelled = false
    private var appUpdater: AppUpdater? = null
    private var updateDialog: AppUpdateDialog? = null
    private var updateProgress: UpdateProgress? = null
    private var readyUpdate: AppUpdate? = null
    private var dismissedBuild: Long? = null
    private var updateChecking = false
    private var updateForeground = false
    private var updateFailures = 0
    private var nextUpdateCheckAt = 0L
    private var lastUpdateError: String? = null
    private val updateHandler = Handler(Looper.getMainLooper())
    private val updateCheckTask = Runnable { checkForAppUpdate() }
    private var pendingUpdateApk: File? = null
    private var fileChooserCallback: ValueCallback<Array<Uri>>? = null
    private var fullscreenCustomView: View? = null
    private var fullscreenCustomViewCallback: WebChromeClient.CustomViewCallback? = null
    private var fullscreenOriginalSystemUiVisibility = 0
    private var fullscreenOriginalOrientation = android.content.pm.ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
    private var fullscreenOriginalPadding = intArrayOf(0, 0, 0, 0)
    private var fullscreenRotationActive = false
    private var fullscreenNaturalPortrait = true
    private val fullscreenRotationListener by lazy {
        object : OrientationEventListener(this) {
            override fun onOrientationChanged(orientation: Int) {
                if (!fullscreenRotationActive || orientation == ORIENTATION_UNKNOWN) return
                // Only commit near a cardinal angle; the gaps prevent rotation
                // jitter while the user is moving between orientations.
                val next = if (fullscreenNaturalPortrait) {
                    when (orientation) {
                        in 0..30, in 330..359 -> ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
                        in 60..120 -> ActivityInfo.SCREEN_ORIENTATION_REVERSE_LANDSCAPE
                        in 240..300 -> ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
                        else -> return // Keep last allowed orientation, including at 180 degrees.
                    }
                } else {
                    when (orientation) {
                        in 0..30, in 330..359 -> ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
                        in 150..210 -> ActivityInfo.SCREEN_ORIENTATION_REVERSE_LANDSCAPE
                        in 240..300 -> ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
                        else -> return
                    }
                }
                if (requestedOrientation != next) requestedOrientation = next
            }
        }
    }
    @Volatile private var folderPickerNext = false
    private var folderPickerRequest = false
    private data class NativeDownloadRequest(val fileId: Long, val filename: String, val accessToken: String)
    private data class NativeZipDownloadRequest(
        val fileIdsJson: String,
        val folderIdsJson: String,
        val filename: String,
        val accessToken: String
    )
    private var pendingNativeDownload: NativeDownloadRequest? = null
    private var pendingNativeZipDownload: NativeZipDownloadRequest? = null
    private val fileChooserRequestCode = 4107
    private val folderChooserRequestCode = 4108
    private val frontendUrl: String get() = BackendSelection.frontendOrigin
    private var pendingAppLink: String? = null
    private var appPageReady = false
    private var appLaunched = false
    private var backNavigationPending = false

    // Never load incoming external HTML into a WebView that has native bridges.
    // Convert trusted frontend links to paths on the selected APK-owned origin.
    private fun appLinkRoute(raw: String?): String? {
        if (raw == null || raw.length > 16384) return null
        val uri = runCatching { URI(raw) }.getOrNull() ?: return null
        val scheme = uri.scheme?.lowercase()
        val host = uri.host?.lowercase()
        if (scheme !in setOf("https", "http") ||
            host !in setOf("storelimitless.vercel.app", "cdn.storelimitless.workers.dev") ||
            uri.userInfo != null || (uri.port != -1 && uri.port != (if (scheme == "https") 443 else 80))) return null
        val path = uri.path.orEmpty().ifEmpty { "/" }
        val rawPath = uri.rawPath.orEmpty().ifEmpty { "/" }
        if (!path.startsWith("/") || path.startsWith("//") ||
            path.any { it == '\\' || it.code < 32 || it.code == 127 } ||
            path.split('/').any { it == "." || it == ".." } ||
            Regex("%2f|%5c", RegexOption.IGNORE_CASE).containsMatchIn(rawPath)) return null
        val supported = path == "/" || path in setOf("/home", "/guide", "/login", "/signup",
            "/upload", "/upload-tray", "/clipboard", "/dashboard") ||
            path.startsWith("/home/") || path.startsWith("/guide/") ||
            Regex("/(?:s|f|view)/[^/]+/?").matches(path)
        if (!supported) return null
        // The legacy CDN host serves API and raw media, not the full SPA.
        if (host == "cdn.storelimitless.workers.dev" &&
            !Regex("/(?:s|f|view)/[^/]+/?").matches(path)) return null
        return rawPath + (uri.rawQuery?.let { "?$it" } ?: "") +
            (uri.rawFragment?.let { "#$it" } ?: "")
    }

    private fun acceptAppLink(intent: Intent?) {
        if (intent?.action != Intent.ACTION_VIEW) return
        val route = appLinkRoute(intent.dataString) ?: return
        pendingAppLink = route
        deliverAppLink()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        acceptAppLink(intent)
    }

    private fun deliverAppLink() {
        val route = pendingAppLink ?: return
        if (!appLaunched || !appPageReady || !::webView.isInitialized ||
            !BackendSelection.isFrontendUrl(Uri.parse(webView.url.orEmpty()))) return
        if (fullscreenCustomView != null) hideFullscreenCustomView()
        if (::nativeMedia3Controller.isInitialized) nativeMedia3Controller.handleBack()
        pendingAppLink = null
        val quoted = JSONObject.quote(route)
        webView.evaluateJavascript(
            "window.__storeLimitlessPendingLink=$quoted;" +
                "window.dispatchEvent(new Event('storelimitless:app-link'));",
            null
        )
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        acceptAppLink(intent)
        configureSystemBars()
        createContentRoot()

        webView = WebView(this)
        // The WebView is transparent so Media3 can render behind the existing
        // React player without replacing its controls or visual styling.
        webView.setLayerType(View.LAYER_TYPE_HARDWARE, null)
        webView.setBackgroundColor(android.graphics.Color.TRANSPARENT)
        configureWebView()
        nativeMedia3Controller = NativeMedia3Controller(this, contentRoot, webView)

        appUpdater = AppUpdater(applicationContext)
        startPreferredBackend()

        MobileTransferScheduler.restoreActiveState(this)
        requestNotificationPermission()
    }

    private fun configureWebView() {
        val webViewVersion = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            WebView.getCurrentWebViewPackage()?.versionName ?: "unknown"
        } else {
            "pre-26"
        }
        Log.i(
            TAG,
            "Android media runtime SDK=${Build.VERSION.SDK_INT} " +
                "device=${Build.MANUFACTURER} ${Build.MODEL} WebView=$webViewVersion"
        )

        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            // SAF content:// grants are required for the Android document picker.
            allowContentAccess = true
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            // Video play requests are still initiated by the player's user
            // controls, but do not block WebView's media pipeline on a second
            // device-specific gesture policy.
            mediaPlaybackRequiresUserGesture = false
            javaScriptCanOpenWindowsAutomatically = false
            setSupportMultipleWindows(false)
        }

        webView.addJavascriptInterface(NativeTransfersBridge(), "AndroidTransfers")
        webView.addJavascriptInterface(NativeAuthBridge(), "AndroidAuth")

        webView.webChromeClient = object : WebChromeClient() {
            override fun onConsoleMessage(message: ConsoleMessage): Boolean {
                val text = message.message()
                if (
                    text.contains("media", ignoreCase = true) ||
                    text.contains("video", ignoreCase = true) ||
                    text.contains("decode", ignoreCase = true)
                ) {
                    Log.w(TAG, "WebView console ${message.messageLevel()} at ${message.sourceId()}:${message.lineNumber()}: $text")
                }
                return true
            }

            override fun onShowCustomView(view: View, callback: WebChromeClient.CustomViewCallback) {
                if (fullscreenCustomView != null) {
                    callback.onCustomViewHidden()
                    return
                }

                fullscreenCustomView = view
                fullscreenCustomViewCallback = callback
                fullscreenOriginalSystemUiVisibility = window.decorView.systemUiVisibility
                fullscreenOriginalOrientation = requestedOrientation
                fullscreenOriginalPadding = intArrayOf(
                    contentRoot.paddingLeft,
                    contentRoot.paddingTop,
                    contentRoot.paddingRight,
                    contentRoot.paddingBottom
                )

                // WebView's HTML Fullscreen API is bridged through this callback.
                // Put Chromium's video surface above the app and hide system bars.
                webView.visibility = View.GONE
                contentRoot.setPadding(0, 0, 0, 0)
                contentRoot.addView(
                    view,
                    FrameLayout.LayoutParams(
                        FrameLayout.LayoutParams.MATCH_PARENT,
                        FrameLayout.LayoutParams.MATCH_PARENT
                    )
                )
                beginFullscreenVideoRotation()
                window.decorView.systemUiVisibility = (
                    View.SYSTEM_UI_FLAG_FULLSCREEN or
                        View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or
                        View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or
                        View.SYSTEM_UI_FLAG_LAYOUT_STABLE or
                        View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN or
                        View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                    )
            }

            override fun onHideCustomView() {
                hideFullscreenCustomView()
            }

            override fun onShowFileChooser(
                webView: WebView,
                filePathCallback: ValueCallback<Array<Uri>>,
                fileChooserParams: FileChooserParams
            ): Boolean {
                fileChooserCallback?.onReceiveValue(null)
                fileChooserCallback = filePathCallback

                val wantsFolder = folderPickerNext
                folderPickerNext = false
                folderPickerRequest = wantsFolder

                val acceptedTypes = fileChooserParams.acceptTypes
                    .flatMap { it.split(",") }
                    .map { it.trim() }
                    .filter { it.isNotEmpty() }

                val picker = if (wantsFolder) {
                    Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
                } else {
                    Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = if (acceptedTypes.size == 1) acceptedTypes[0] else "*/*"
                        if (acceptedTypes.size > 1) {
                            putExtra(Intent.EXTRA_MIME_TYPES, acceptedTypes.toTypedArray())
                        }
                        putExtra(
                            Intent.EXTRA_ALLOW_MULTIPLE,
                            fileChooserParams.mode == FileChooserParams.MODE_OPEN_MULTIPLE
                        )
                    }
                }.apply {
                    addFlags(
                        Intent.FLAG_GRANT_READ_URI_PERMISSION or
                            Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
                    )
                }

                return try {
                    startActivityForResult(
                        picker,
                        if (wantsFolder) folderChooserRequestCode else fileChooserRequestCode
                    )
                    true
                } catch (error: Exception) {
                    Log.e(TAG, "Could not open Android document picker", error)
                    fileChooserCallback?.onReceiveValue(null)
                    fileChooserCallback = null
                    folderPickerRequest = false
                    false
                }
            }
        }

        webView.webViewClient = object : WebViewClient() {
            override fun onPageStarted(view: WebView, url: String?, favicon: android.graphics.Bitmap?) {
                appPageReady = false
                super.onPageStarted(view, url, favicon)
            }

            override fun onPageFinished(view: WebView, url: String?) {
                super.onPageFinished(view, url)
                appPageReady = appLaunched && BackendSelection.isFrontendUrl(Uri.parse(url.orEmpty()))
                deliverAppLink()
            }

            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
                // Serve the APK's React build from the established production frontend
                // origin (already permitted by hosted CORS). Never load hosted HTML
                // or expose private runtime assets to the native JavaScript bridge.
                return BackendSelection.bundledResponse(this@MainActivity, request)
                    ?: super.shouldInterceptRequest(view, request)
            }

            override fun onReceivedError(
                view: WebView,
                request: WebResourceRequest,
                error: android.webkit.WebResourceError
            ) {
                if (request.url.path?.contains("/public/stream/") == true) {
                    Log.e(
                        TAG,
                        "Video stream network error code=${error.errorCode} " +
                            "description=${error.description}"
                    )
                }
            }

            override fun onReceivedHttpError(
                view: WebView,
                request: WebResourceRequest,
                response: android.webkit.WebResourceResponse
            ) {
                if (request.url.path?.contains("/public/stream/") == true) {
                    Log.e(
                        TAG,
                        "Video stream HTTP error status=${response.statusCode} " +
                            "reason=${response.reasonPhrase}"
                    )
                }
            }

            override fun shouldOverrideUrlLoading(
                view: WebView,
                request: WebResourceRequest
            ): Boolean {
                val uri = request.url
                if (BackendSelection.isFrontendUrl(uri)) {
                    return false
                }
                if (request.isForMainFrame) {
                    val route = appLinkRoute(uri.toString())
                    if (route != null) {
                        pendingAppLink = route
                        deliverAppLink()
                        return true
                    }
                }

                return try {
                    startActivity(Intent(Intent.ACTION_VIEW, uri))
                    true
                } catch (error: Exception) {
                    Log.w(TAG, "Could not open external URL: $uri", error)
                    true
                }
            }
        }
    }

    /** Keep upright portrait and both landscapes; never request reverse portrait. */
    @Suppress("DEPRECATION")
    internal fun beginFullscreenVideoRotation() {
        if (fullscreenRotationActive) return
        val rotation = windowManager.defaultDisplay.rotation
        val portrait = resources.configuration.orientation != Configuration.ORIENTATION_LANDSCAPE
        val sideways = rotation == Surface.ROTATION_90 || rotation == Surface.ROTATION_270
        fullscreenNaturalPortrait = portrait != sideways
        fullscreenRotationActive = true
        requestedOrientation = if (portrait) {
            ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
        } else if (rotation == (if (fullscreenNaturalPortrait) Surface.ROTATION_270 else Surface.ROTATION_180)) {
            ActivityInfo.SCREEN_ORIENTATION_REVERSE_LANDSCAPE
        } else {
            ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
        }
        if (updateForeground && fullscreenRotationListener.canDetectOrientation()) fullscreenRotationListener.enable()
    }

    internal fun endFullscreenVideoRotation() {
        if (!fullscreenRotationActive) return
        fullscreenRotationActive = false
        fullscreenRotationListener.disable()
        if (::contentRoot.isInitialized) contentRoot.post { contentRoot.requestApplyInsets() }
    }

    private fun hideFullscreenCustomView() {
        val view = fullscreenCustomView ?: return
        contentRoot.removeView(view)
        fullscreenCustomView = null

        contentRoot.setPadding(
            fullscreenOriginalPadding[0],
            fullscreenOriginalPadding[1],
            fullscreenOriginalPadding[2],
            fullscreenOriginalPadding[3]
        )
        window.decorView.systemUiVisibility = fullscreenOriginalSystemUiVisibility
        endFullscreenVideoRotation()
        requestedOrientation = fullscreenOriginalOrientation
        webView.visibility = View.VISIBLE
        showInContent(webView)

        val callback = fullscreenCustomViewCallback
        fullscreenCustomViewCallback = null
        callback?.onCustomViewHidden()
    }

    private fun startPreferredBackend() {
        showStartupMessage("Checking hosted StoreLimitless backend…")
        startupExecutor.execute {
            try {
                // A running local transfer must stay on its original backend.
                val keepLocal = MobileTransferScheduler.hasActiveTransfers(this) &&
                    !BackendSelection.wasRemote(this)
                val selected = if (keepLocal) null else BackendSelection.discoverHosted()

                if (startupCancelled) return@execute
                if (selected != null) {
                    BackendSelection.select(this, selected)
                    runOnUiThread { if (!isDestroyed && !isFinishing) launchApp() }
                    return@execute
                }

                BackendSelection.select(this, BackendSelection.LOCAL_API)
                runOnUiThread {
                    if (!isDestroyed && !isFinishing) showStartupMessage("Starting local servers…")
                }
                val module = EmbeddedPythonRuntime.start(this)
                val deadline = System.currentTimeMillis() + 120_000
                while (!startupCancelled && System.currentTimeMillis() < deadline) {
                    val status = module.callAttr("status_text").toString()
                    when {
                        status.startsWith("running:") -> {
                            runOnUiThread { if (!isDestroyed && !isFinishing) launchApp() }
                            return@execute
                        }
                        status.startsWith("failed:") -> {
                            runOnUiThread { if (!isDestroyed && !isFinishing) showStartupFailure(status.removePrefix("failed:").trim()) }
                            return@execute
                        }
                    }
                    Thread.sleep(250)
                }
                runOnUiThread { if (!isDestroyed && !isFinishing) showStartupFailure("The localhost servers did not become ready within 120 seconds.") }
            } catch (error: Exception) {
                Log.e(TAG, "StoreLimitless startup failed", error)
                runOnUiThread { if (!isDestroyed && !isFinishing) showStartupFailure(error.message ?: error.toString()) }
            }
        }
    }

    private fun configureSystemBars() {
        // Match the Supabase-inspired dark workspace while keeping Android's
        // status and gesture-navigation areas visually continuous with the app.
        window.statusBarColor = COLOR_PAGE
        window.navigationBarColor = COLOR_PAGE
        window.decorView.systemUiVisibility = 0
        if (Build.VERSION.SDK_INT >= 29) {
            window.isStatusBarContrastEnforced = false
            window.isNavigationBarContrastEnforced = false
        }
    }

    private fun createContentRoot() {
        contentRoot = FrameLayout(this).apply {
            setBackgroundColor(COLOR_PAGE)
            // Android 15+ enforces edge-to-edge for targetSdk 35+. Apply the
            // system-bar/cutout insets to the native root so the WebView's
            // viewport starts below the status bar instead of hiding its toolbar.
            setOnApplyWindowInsetsListener { view, insets ->
                // Transient status/navigation bars overlay fullscreen video;
                // revealing them must not shrink the WebView or video surface.
                if (fullscreenRotationActive) {
                    view.setPadding(0, 0, 0, 0)
                    return@setOnApplyWindowInsetsListener WindowInsets.CONSUMED
                }
                val topInset: Int
                val bottomInset: Int
                if (Build.VERSION.SDK_INT >= 30) {
                    val safeInsets = insets.getInsets(
                        WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout()
                    )
                    topInset = safeInsets.top
                    bottomInset = safeInsets.bottom
                } else {
                    @Suppress("DEPRECATION")
                    run {
                        topInset = insets.systemWindowInsetTop
                        bottomInset = insets.systemWindowInsetBottom
                    }
                }
                view.setPadding(0, topInset, 0, bottomInset)
                WindowInsets.CONSUMED
            }
        }
        setContentView(contentRoot)
        contentRoot.requestApplyInsets()
    }

    private fun showInContent(view: View) {
        contentRoot.removeAllViews()
        contentRoot.addView(
            view,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
        )
    }

    private fun launchApp() {
        showInContent(webView)
        appLaunched = true
        appPageReady = false
        val route = pendingAppLink ?: "/"
        pendingAppLink = null
        webView.loadUrl(frontendUrl + route)
    }

    private fun showStartupFailure(detail: String) {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(dp(28), dp(28), dp(28), dp(28))
            setBackgroundColor(COLOR_PAGE)
        }
        root.addView(TextView(this).apply {
            text = "StoreLimitless couldn't start"
            textSize = 21f
            gravity = Gravity.CENTER
            setTextColor(COLOR_TEXT)
        })
        root.addView(TextView(this).apply {
            text = detail + "\n\nFull logs: Phone storage/Android/media/${packageName}/mobile-startup.log and logs.log."
            textSize = 14f
            gravity = Gravity.CENTER
            setTextColor(COLOR_MUTED)
            setPadding(0, dp(16), 0, dp(20))
        })
        root.addView(Button(this).apply {
            text = "Retry startup"
            setOnClickListener { startPreferredBackend() }
        })
        showInContent(root)
    }

    private fun showStartupMessage(message: String) {
        val screen = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(dp(24), dp(24), dp(24), dp(24))
            background = GradientDrawable(
                GradientDrawable.Orientation.TOP_BOTTOM,
                intArrayOf(COLOR_PAGE, 0xFF101713.toInt(), COLOR_PAGE)
            )
        }

        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(dp(28), dp(34), dp(28), dp(30))
            background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                setColor(COLOR_SURFACE)
                setStroke(dp(1), COLOR_BORDER)
                cornerRadius = dp(22).toFloat()
            }
        }

        val mark = TextView(this).apply {
            text = "S"
            textSize = 34f
            gravity = Gravity.CENTER
            setTextColor(0xFFFFFFFF.toInt())
            typeface = android.graphics.Typeface.create("sans-serif", android.graphics.Typeface.BOLD)
            background = GradientDrawable(
                GradientDrawable.Orientation.TL_BR,
                intArrayOf(0xFF1B8A5A.toInt(), 0xFF075333.toInt())
            ).apply { cornerRadius = dp(19).toFloat() }
        }
        card.addView(mark, LinearLayout.LayoutParams(dp(68), dp(68)).apply {
            bottomMargin = dp(22)
        })

        card.addView(TextView(this).apply {
            text = "StoreLimitless"
            textSize = 25f
            gravity = Gravity.CENTER
            typeface = android.graphics.Typeface.create("sans-serif", android.graphics.Typeface.BOLD)
            setTextColor(COLOR_TEXT)
        })

        card.addView(TextView(this).apply {
            text = "YOUR PRIVATE CLOUD WORKSPACE"
            textSize = 10f
            letterSpacing = 0.18f
            gravity = Gravity.CENTER
            setTextColor(COLOR_ACCENT)
            setPadding(0, dp(9), 0, dp(26))
        })

        val progress = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
            isIndeterminate = true
            indeterminateTintList = ColorStateList.valueOf(COLOR_ACCENT)
            progressTintList = ColorStateList.valueOf(COLOR_ACCENT)
            backgroundTintList = ColorStateList.valueOf(COLOR_BORDER)
        }
        card.addView(progress, LinearLayout.LayoutParams(dp(176), dp(4)).apply {
            bottomMargin = dp(20)
        })

        val status = TextView(this).apply {
            text = message.replace("…", "...")
            textSize = 13f
            gravity = Gravity.CENTER
            setTextColor(COLOR_MUTED)
        }
        card.addView(status)

        screen.addView(card, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        ))
        showInContent(screen)
    }

    override fun onStart() {
        super.onStart()
        updateForeground = true
        if (fullscreenRotationActive && fullscreenRotationListener.canDetectOrientation()) fullscreenRotationListener.enable()
        renderUpdateDialog()
        scheduleUpdateCheck()
    }

    override fun onStop() {
        updateForeground = false
        if (fullscreenRotationActive) fullscreenRotationListener.disable()
        updateHandler.removeCallbacks(updateCheckTask)
        updateDialog?.dismiss()
        updateDialog = null
        super.onStop()
    }

    private fun scheduleUpdateCheck() {
        updateHandler.removeCallbacks(updateCheckTask)
        if (!updateForeground || updateChecking || readyUpdate != null || pendingUpdateApk != null || isFinishing || isDestroyed) return
        val delay = (nextUpdateCheckAt - SystemClock.elapsedRealtime()).coerceAtLeast(0L)
        updateHandler.postDelayed(updateCheckTask, delay)
    }

    private fun checkForAppUpdate() {
        val updater = appUpdater ?: return
        if (!updateForeground || updateChecking || readyUpdate != null || pendingUpdateApk != null || isFinishing || isDestroyed) return
        updateChecking = true
        updater.checkForUpdate(
            onProgress = { progress ->
                if (isFinishing || isDestroyed) return@checkForUpdate
                updateProgress = progress
                renderUpdateDialog()
            },
            onComplete = { result ->
                if (isFinishing || isDestroyed) return@checkForUpdate
                updateChecking = false
                updateProgress = null
                val delay = when (result) {
                    is AppUpdateCheckResult.Failed -> {
                        updateFailures = (updateFailures + 1).coerceAtMost(5)
                        Log.w(TAG, "Automatic update check failed: ${result.reason}")
                        val reason = result.reason
                        if (updateForeground && reason != lastUpdateError &&
                            listOf("versionCode", "signing key", "SHA-256", "Android package", "belongs to")
                                .any { reason.contains(it, ignoreCase = true) }) {
                            showMessage("StoreLimitless update could not be installed: $reason")
                        }
                        lastUpdateError = reason
                        // Transient checks retry early; respect GitHub rate limits.
                        if (result.permanentForAsset) UPDATE_INTERVAL_MS
                        else maxOf(result.retryAfterMs, (15_000L shl (updateFailures - 1)).coerceAtMost(240_000L))
                    }
                    else -> {
                        updateFailures = 0
                        lastUpdateError = null
                        if (result is AppUpdateCheckResult.Available && result.update.versionCode != dismissedBuild) {
                            readyUpdate = result.update
                        }
                        UPDATE_INTERVAL_MS
                    }
                }
                nextUpdateCheckAt = SystemClock.elapsedRealtime() + delay
                renderUpdateDialog()
                scheduleUpdateCheck()
            }
        )
    }

    private fun renderUpdateDialog() {
        if (!updateForeground || isFinishing || isDestroyed) return
        val update = readyUpdate
        val progress = updateProgress
        if (update == null && progress == null) {
            updateDialog?.dismiss()
            updateDialog = null
            return
        }
        val light = getSharedPreferences(APPEARANCE_PREFERENCES, MODE_PRIVATE)
            .getString(APPEARANCE_THEME, "dark") == "light"
        val dialog = updateDialog ?: AppUpdateDialog(this, light).also {
            updateDialog = it
            it.show()
        }
        if (update != null) {
            dialog.ready(update, formatUpdateTimestamp(update.assetUpdatedAt),
                onInstall = {
                    dismissedBuild = update.versionCode
                    readyUpdate = null
                    renderUpdateDialog()
                    installAppUpdate(update.apkFile)
                    scheduleUpdateCheck()
                },
                onLater = {
                    dismissedBuild = update.versionCode
                    readyUpdate = null
                    renderUpdateDialog()
                    scheduleUpdateCheck()
                })
        } else if (progress != null) {
            dialog.progress(progress)
        }
    }

    private fun formatUpdateTimestamp(value: String): String {
        return try {
            val parser = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).apply {
                timeZone = TimeZone.getTimeZone("UTC")
            }
            val date = parser.parse(value) ?: return value
            SimpleDateFormat("dd MMM yyyy, hh:mm a", Locale.getDefault()).format(date)
        } catch (_: Exception) {
            value
        }
    }

    private fun installAppUpdate(apkFile: File) {
        if (!apkFile.isFile) {
            showMessage("The downloaded update is missing. Reopen StoreLimitless to check again.")
            return
        }

        if (
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            !packageManager.canRequestPackageInstalls()
        ) {
            pendingUpdateApk = apkFile
            try {
                startActivityForResult(
                    Intent(
                        Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:$packageName")
                    ),
                    UPDATE_INSTALL_PERMISSION_REQUEST
                )
            } catch (error: Exception) {
                pendingUpdateApk = null
                Log.e(TAG, "Could not open Android's unknown-app installation settings.", error)
                showMessage("Android could not open the setting needed to install updates.")
            }
            return
        }

        launchUpdateInstaller(apkFile)
    }

    private fun launchUpdateInstaller(apkFile: File) {
        try {
            // Drop only Chromium's disposable response cache before handing
            // control to Android's package installer. Do not stop the live API
            // here: the user may cancel installation, in which case this process
            // must remain usable. Android terminates the old process if the APK
            // replacement succeeds; the next process verifies build fingerprints.
            if (::webView.isInitialized) {
                webView.stopLoading()
                webView.clearCache(true)
            }

            val apkUri = FileProvider.getUriForFile(
                this,
                "$packageName.fileprovider",
                apkFile
            )
            val installIntent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(apkUri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            startActivity(installIntent)
        } catch (error: Exception) {
            Log.e(TAG, "Could not launch Android's package installer.", error)
            showMessage("Android could not open the package installer. The downloaded APK is still available in the app cache.")
        }
    }

    private fun requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(
                arrayOf(Manifest.permission.POST_NOTIFICATIONS),
                NOTIFICATION_PERMISSION_REQUEST
            )
        }
    }

    private fun showMessage(message: String) {
        android.widget.Toast.makeText(this, message, android.widget.Toast.LENGTH_LONG).show()
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != DOWNLOAD_PERMISSION_REQUEST) return

        val fileRequest = pendingNativeDownload
        val zipRequest = pendingNativeZipDownload
        pendingNativeDownload = null
        pendingNativeZipDownload = null
        if (fileRequest == null && zipRequest == null) return

        if (grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED) {
            if (fileRequest != null) {
                MobileFileDownloader.download(this, fileRequest.fileId, fileRequest.filename, fileRequest.accessToken)
            } else if (zipRequest != null) {
                MobileFileDownloader.downloadZip(
                    this,
                    zipRequest.fileIdsJson,
                    zipRequest.folderIdsJson,
                    zipRequest.filename,
                    zipRequest.accessToken
                )
            }
        } else {
            showMessage("Storage permission was denied. StoreLimitless cannot save the download to Downloads.")
        }
    }

    private fun startNativeDownload(fileId: String, filename: String, accessToken: String) {
        val parsedId = fileId.toLongOrNull()
        if (parsedId == null || parsedId <= 0L) {
            runOnUiThread { showMessage("This file has an invalid ID and cannot be downloaded.") }
            return
        }
        if (accessToken.isBlank()) {
            runOnUiThread { showMessage("Your login session is missing. Sign in again.") }
            return
        }

        val request = NativeDownloadRequest(
            fileId = parsedId,
            filename = filename.ifBlank { "StoreLimitless-$parsedId" },
            accessToken = accessToken
        )

        if (
            Build.VERSION.SDK_INT < Build.VERSION_CODES.Q &&
            checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED
        ) {
            pendingNativeDownload = request
            runOnUiThread {
                if (pendingNativeDownload == request) {
                    requestPermissions(
                        arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE),
                        DOWNLOAD_PERMISSION_REQUEST
                    )
                }
            }
            return
        }

        MobileFileDownloader.download(this, request.fileId, request.filename, request.accessToken)
    }

    private fun startNativeZipDownload(
        fileIdsJson: String,
        folderIdsJson: String,
        filename: String,
        accessToken: String
    ) {
        if (accessToken.isBlank()) {
            runOnUiThread { showMessage("Your login session is missing. Sign in again.") }
            return
        }

        val request = NativeZipDownloadRequest(
            fileIdsJson = fileIdsJson,
            folderIdsJson = folderIdsJson,
            filename = filename.ifBlank { "StoreLimitless-files.zip" },
            accessToken = accessToken
        )

        if (
            Build.VERSION.SDK_INT < Build.VERSION_CODES.Q &&
            checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED
        ) {
            pendingNativeZipDownload = request
            runOnUiThread {
                if (pendingNativeZipDownload == request) {
                    requestPermissions(
                        arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE),
                        DOWNLOAD_PERMISSION_REQUEST
                    )
                }
            }
            return
        }

        MobileFileDownloader.downloadZip(
            this,
            request.fileIdsJson,
            request.folderIdsJson,
            request.filename,
            request.accessToken
        )
    }

    private fun requestTransferCacheClear(accessToken: String) {
        if (BackendSelection.isRemote) return
        Thread({
            var connection: HttpURLConnection? = null
            try {
                if (BackendSelection.isRemote) return@Thread
                connection = (URL("${BackendSelection.LOCAL_API}/auth/cache").openConnection() as HttpURLConnection).apply {
                    requestMethod = "DELETE"
                    connectTimeout = 10_000
                    readTimeout = 30_000
                    setRequestProperty("Authorization", "Bearer $accessToken")
                    setRequestProperty("Accept", "application/json")
                }

                val status = connection.responseCode
                val stream = if (status in 200..299) connection.inputStream else connection.errorStream
                val body = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
                val payload = runCatching { JSONObject(body) }.getOrElse { JSONObject() }
                if (status !in 200..299) {
                    throw IllegalStateException(
                        payload.optString("detail").ifBlank { "The selected backend returned HTTP $status." }
                    )
                }

                val count = payload.optInt("cleared_files", 0)
                val bytes = payload.optLong("cleared_bytes", 0L)
                runOnUiThread {
                    showMessage(
                        if (count == 0) {
                            "Transfer cache is already empty. SQLite and active transfers were left untouched."
                        } else {
                            "Cleared $count cached chunks (${formatCacheSize(bytes)}). SQLite and active transfers were kept."
                        }
                    )
                }
            } catch (error: Exception) {
                Log.e(TAG, "Could not clear the downloaded transfer cache.", error)
                runOnUiThread {
                    showMessage("Could not clear transfer cache: ${error.message ?: "backend unavailable"}")
                }
            } finally {
                connection?.disconnect()
            }
        }, "storelimitless-clear-cache").start()
    }

    private fun formatCacheSize(bytes: Long): String {
        if (bytes < 1024L) return "$bytes B"
        val units = arrayOf("KB", "MB", "GB", "TB")
        var value = bytes.toDouble()
        var unit = -1
        do {
            value /= 1024.0
            unit += 1
        } while (value >= 1024.0 && unit < units.lastIndex)
        return String.format(Locale.getDefault(), "%.1f %s", value, units[unit])
    }

    @Deprecated("Deprecated in Android API")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)

        if (requestCode == UPDATE_INSTALL_PERMISSION_REQUEST) {
            val apkFile = pendingUpdateApk
            pendingUpdateApk = null
            if (
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
                packageManager.canRequestPackageInstalls() &&
                apkFile?.isFile == true
            ) {
                launchUpdateInstaller(apkFile)
            } else {
                showMessage("Allow StoreLimitless to install unknown apps in Android settings, then try the update again.")
            }
            scheduleUpdateCheck()
            return
        }

        val callback = fileChooserCallback ?: return

        if (requestCode != fileChooserRequestCode && requestCode != folderChooserRequestCode) return
        fileChooserCallback = null

        if (resultCode != RESULT_OK || data == null) {
            folderPickerRequest = false
            callback.onReceiveValue(null)
            return
        }

        if (requestCode == folderChooserRequestCode || folderPickerRequest) {
            folderPickerRequest = false
            val treeUri = data.data
            if (treeUri == null) {
                callback.onReceiveValue(null)
                return
            }
            try {
                contentResolver.takePersistableUriPermission(
                    treeUri,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION
                )
                val files = collectFolderFiles(treeUri)
                if (files.isEmpty()) {
                    showMessage("The selected folder contains no files.")
                    callback.onReceiveValue(null)
                    return
                }
                val mapping = JSONArray()
                files.forEach { file ->
                    mapping.put(JSONObject().put("relativePath", file.second))
                }
                val uriArray = files.map { it.first }.toTypedArray()
                // Install relative-path metadata before Chromium dispatches the input change event.
                webView.evaluateJavascript(
                    "window.__storeLimitlessFolderPaths = ${mapping.toString()};"
                ) {
                    callback.onReceiveValue(uriArray)
                }
            } catch (error: Exception) {
                Log.e(TAG, "Could not enumerate the selected folder", error)
                showMessage(error.message ?: "Could not read the selected folder.")
                callback.onReceiveValue(null)
            }
            return
        }

        val uris = mutableListOf<Uri>()
        data.clipData?.let { clip ->
            for (index in 0 until clip.itemCount) uris += clip.getItemAt(index).uri
        } ?: data.data?.let { uris += it }

        uris.distinct().forEach { uri ->
            try {
                contentResolver.takePersistableUriPermission(
                    uri,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION
                )
            } catch (error: SecurityException) {
                Log.d(TAG, "Document provider did not grant persistent URI access: $uri")
            }
        }
        callback.onReceiveValue(uris.takeIf { it.isNotEmpty() }?.toTypedArray())
    }

    private fun collectFolderFiles(treeUri: Uri): List<Pair<Uri, String>> {
        val result = mutableListOf<Pair<Uri, String>>()
        val rootDocumentId = DocumentsContract.getTreeDocumentId(treeUri)
        walkDocuments(treeUri, rootDocumentId, "", result, 0)
        return result
    }

    private fun walkDocuments(
        treeUri: Uri,
        parentDocumentId: String,
        parentPath: String,
        output: MutableList<Pair<Uri, String>>,
        depth: Int
    ) {
        require(depth <= 32) { "Selected folder is nested too deeply." }
        require(output.size <= MAX_FOLDER_FILES) { "Selected folder contains more than $MAX_FOLDER_FILES files." }

        val childrenUri = DocumentsContract.buildChildDocumentsUriUsingTree(treeUri, parentDocumentId)
        val projection = arrayOf(
            DocumentsContract.Document.COLUMN_DOCUMENT_ID,
            DocumentsContract.Document.COLUMN_DISPLAY_NAME,
            DocumentsContract.Document.COLUMN_MIME_TYPE
        )
        val cursor: Cursor = contentResolver.query(childrenUri, projection, null, null, null) ?: return
        cursor.use {
            val idIndex = it.getColumnIndexOrThrow(DocumentsContract.Document.COLUMN_DOCUMENT_ID)
            val nameIndex = it.getColumnIndexOrThrow(DocumentsContract.Document.COLUMN_DISPLAY_NAME)
            val mimeIndex = it.getColumnIndexOrThrow(DocumentsContract.Document.COLUMN_MIME_TYPE)
            while (it.moveToNext()) {
                val documentId = it.getString(idIndex) ?: continue
                val name = it.getString(nameIndex).orEmpty().ifBlank { "file" }
                val mime = it.getString(mimeIndex).orEmpty()
                val relativePath = if (parentPath.isBlank()) name else "$parentPath/$name"

                if (mime == DocumentsContract.Document.MIME_TYPE_DIR) {
                    walkDocuments(treeUri, documentId, relativePath, output, depth + 1)
                } else {
                    if (output.size >= MAX_FOLDER_FILES) {
                        throw IllegalStateException("Selected folder contains more than $MAX_FOLDER_FILES files.")
                    }
                    val uri = DocumentsContract.buildDocumentUriUsingTree(treeUri, documentId)
                    output += uri to relativePath
                }
            }
        }
    }

    /**
     * Keep the signed-in token in app-private storage as a durable fallback for WebView
     * DOM storage. SharedPreferences survives Activity/process restarts and APK updates.
     */
    private fun authTokenKey(): String = if (BackendSelection.isRemote) "${AUTH_TOKEN_KEY}_hosted" else AUTH_TOKEN_KEY

    private inner class NativeAuthBridge {
        @JavascriptInterface
        fun getSavedToken(): String {
            return this@MainActivity
                .getSharedPreferences(AUTH_PREFERENCES, Activity.MODE_PRIVATE)
                .getString(authTokenKey(), "")
                .orEmpty()
        }

        @JavascriptInterface
        fun saveToken(token: String) {
            if (token.isBlank() || token.length > MAX_AUTH_TOKEN_LENGTH) return
            val saved = this@MainActivity
                .getSharedPreferences(AUTH_PREFERENCES, Activity.MODE_PRIVATE)
                .edit()
                .putString(authTokenKey(), token)
                .commit()
            if (!saved) Log.e(TAG, "Could not persist the Android login session.")
        }

        @JavascriptInterface
        fun clearToken() {
            this@MainActivity
                .getSharedPreferences(AUTH_PREFERENCES, Activity.MODE_PRIVATE)
                .edit()
                .remove(authTokenKey())
                .commit()
        }
    }

    private inner class NativeTransfersBridge {
        @JavascriptInterface
        fun setAppTheme(theme: String) {
            if (theme != "light" && theme != "dark") return
            getSharedPreferences(APPEARANCE_PREFERENCES, MODE_PRIVATE).edit().putString(APPEARANCE_THEME, theme).apply()
        }

        @JavascriptInterface
        fun downloadFile(fileId: String, filename: String, accessToken: String) {
            startNativeDownload(fileId, filename, accessToken)
        }

        @JavascriptInterface
        fun downloadZip(fileIdsJson: String, folderIdsJson: String, filename: String, accessToken: String) {
            startNativeZipDownload(fileIdsJson, folderIdsJson, filename, accessToken)
        }

        @JavascriptInterface
        fun openNativeVideo(streamUrl: String, filename: String) {
            nativeMedia3Controller.open(streamUrl, filename.take(512))
        }

        @JavascriptInterface
        fun openNativeVideoAt(streamUrl: String, filename: String, positionSeconds: Double) {
            nativeMedia3Controller.open(streamUrl, filename.take(512), positionSeconds)
        }

        @JavascriptInterface
        fun isHostedBackend(): Boolean = BackendSelection.isRemote

        @JavascriptInterface
        fun closeNativeVideo() {
            nativeMedia3Controller.close()
        }

        @JavascriptInterface
        fun playNativeVideo() {
            nativeMedia3Controller.play()
        }

        @JavascriptInterface
        fun pauseNativeVideo() {
            nativeMedia3Controller.pause()
        }

        @JavascriptInterface
        fun seekNativeVideo(seconds: Double) {
            nativeMedia3Controller.seekTo(seconds)
        }

        @JavascriptInterface
        fun setNativeVideoVolume(volume: Float, muted: Boolean) {
            nativeMedia3Controller.setVolume(volume, muted)
        }

        @JavascriptInterface
        fun setNativeVideoPlaybackRate(rate: Float) {
            nativeMedia3Controller.setPlaybackRate(rate)
        }

        @JavascriptInterface
        fun retryNativeVideo() {
            nativeMedia3Controller.retry()
        }

        @JavascriptInterface
        fun setNativeVideoBounds(x: Float, y: Float, width: Float, height: Float) {
            nativeMedia3Controller.updateBounds(x, y, width, height)
        }

        @JavascriptInterface
        fun setNativeVideoFullscreen(enabled: Boolean) {
            nativeMedia3Controller.setFullscreen(enabled)
        }

        @JavascriptInterface
        fun selectNativeVideoTrack(type: String, groupIndex: Int, trackIndex: Int) {
            nativeMedia3Controller.selectTrack(type, groupIndex, trackIndex)
        }

        @JavascriptInterface
        fun openExternalFile(streamUrl: String, filename: String, mimeType: String, streamMedia: Boolean) {
            if (streamMedia) nativeMedia3Controller.pause()
            ExternalFileOpener.open(this@MainActivity, streamUrl, filename, mimeType, streamMedia)
        }

        @JavascriptInterface
        fun openVideoExternally(streamUrl: String) {
            val uri = runCatching { Uri.parse(streamUrl) }.getOrNull()
            if (
                uri == null ||
                !BackendSelection.isStreamUrl(uri)
            ) {
                runOnUiThread { showMessage("This video link cannot be opened outside StoreLimitless.") }
                return
            }

            runOnUiThread {
                try {
                    val openIntent = Intent(Intent.ACTION_VIEW).apply {
                        setDataAndType(uri, "video/*")
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    }
                    startActivity(Intent.createChooser(openIntent, "Open video with"))
                } catch (error: Exception) {
                    Log.e(TAG, "No external video player could open the stream", error)
                    showMessage("No compatible video player was found. Install a player such as VLC and try again.")
                }
            }
        }

        @JavascriptInterface
        fun beginTransfer() {
            MobileTransferScheduler.begin(this@MainActivity)
        }

        @JavascriptInterface
        fun updateTransferProgress(title: String, detail: String, progress: Int, indeterminate: Boolean) {
            MobileTransferScheduler.updateProgress(this@MainActivity, title, detail, progress, indeterminate)
        }

        @JavascriptInterface
        fun notifyTransferFinished(completed: Int, failed: Int, cancelled: Int) {
            MobileTransferScheduler.showFinished(this@MainActivity, completed, failed, cancelled)
        }

        @JavascriptInterface
        fun finishTransfer() {
            MobileTransferScheduler.finish(this@MainActivity)
        }

        @JavascriptInterface
        fun prepareFolderPicker() {
            folderPickerNext = true
        }

        @JavascriptInterface
        fun clearTransferCache(accessToken: String) {
            if (BackendSelection.isRemote) return
            if (accessToken.isBlank()) {
                runOnUiThread { showMessage("Sign in before clearing the transfer cache.") }
                return
            }

            runOnUiThread {
                if (BackendSelection.isRemote) return@runOnUiThread
                AlertDialog.Builder(this@MainActivity)
                    .setTitle("Clear transfer cache?")
                    .setMessage(
                        "This removes reusable downloaded storage chunks from transfer/cached. " +
                            "This affects only the local server on this phone. " +
                            "SQLite, backups, active transfer files, upload/download sessions, and stored files are kept."
                    )
                    .setNegativeButton("Cancel", null)
                    .setPositiveButton("Clear cache") { _, _ ->
                        requestTransferCacheClear(accessToken)
                    }
                    .show()
            }
        }
    }

    @Deprecated("Deprecated in Android API")
    override fun onBackPressed() {
        if (fullscreenCustomView != null) {
            hideFullscreenCustomView()
            return
        }

        if (::nativeMedia3Controller.isInitialized && nativeMedia3Controller.handleBack()) {
            return
        }

        if (backNavigationPending) return

        if (appLaunched && ::webView.isInitialized &&
            BackendSelection.isFrontendUrl(Uri.parse(webView.url.orEmpty()))) {
            // React Router owns SPA history. Native WebView history can skip
            // entries created after a session-restoration redirect.
            backNavigationPending = true
            webView.evaluateJavascript(
                "(function(){return typeof window.__storeLimitlessHandleBack==='function'" +
                    "?window.__storeLimitlessHandleBack():null;})()"
            ) { result ->
                backNavigationPending = false
                if (!isFinishing && !isDestroyed) {
                    when (result) {
                        "true" -> Unit
                        "false" -> leaveAppFromBack()
                        else -> fallbackWebViewBack()
                    }
                }
            }
            return
        }
        fallbackWebViewBack()
    }

    // Compatibility with an older frontend or a document still bootstrapping.
    private fun fallbackWebViewBack() {
        if (::webView.isInitialized && webView.canGoBack()) {
            webView.goBack()
        } else {
            leaveAppFromBack()
        }
    }

    private fun leaveAppFromBack() {
        // Minimize for active transfers only after in-app navigation is exhausted.
        if (MobileTransferScheduler.hasActiveTransfers(this)) {
            moveTaskToBack(true)
            showMessage("Transfers are running in the background. Reopen StoreLimitless to monitor them.")
        } else {
            super.onBackPressed()
        }
    }

    override fun onDestroy() {
        startupCancelled = true
        if (fullscreenCustomView != null) hideFullscreenCustomView()
        if (::nativeMedia3Controller.isInitialized) nativeMedia3Controller.release()
        endFullscreenVideoRotation()
        fileChooserCallback?.onReceiveValue(null)
        fileChooserCallback = null
        EmbeddedPythonRuntime.detachDirectoryRenderer(this)
        startupExecutor.shutdown()
        appUpdater?.shutdown()
        appUpdater = null
        updateHandler.removeCallbacks(updateCheckTask)
        updateDialog?.dismiss()
        updateDialog = null
        if (::webView.isInitialized) {
            webView.stopLoading()
            webView.removeJavascriptInterface("AndroidTransfers")
            webView.removeJavascriptInterface("AndroidAuth")
            webView.destroy()
        }
        // Do not stop Python here. Android transfer jobs/services own the
        // backend lifetime while an upload or download is in progress.
        super.onDestroy()
    }

    companion object {
        private const val TAG = "StoreLimitlessMobile"
        private const val AUTH_PREFERENCES = "storelimitless_auth"
        private const val AUTH_TOKEN_KEY = "access_token"
        private const val MAX_AUTH_TOKEN_LENGTH = 8_192
        private const val MAX_FOLDER_FILES = 5_000
        private const val NOTIFICATION_PERMISSION_REQUEST = 4109
        private const val DOWNLOAD_PERMISSION_REQUEST = 4110
        private const val UPDATE_INSTALL_PERMISSION_REQUEST = 4111
        private const val UPDATE_INTERVAL_MS = 90_000L
        private const val APPEARANCE_PREFERENCES = "storelimitless_appearance"
        private const val APPEARANCE_THEME = "theme"
        private const val COLOR_PAGE = 0xFF0B0E0C.toInt()
        private const val COLOR_SURFACE = 0xFF171D19.toInt()
        private const val COLOR_BORDER = 0xFF2E3A32.toInt()
        private const val COLOR_TEXT = 0xFFF5F7F6.toInt()
        private const val COLOR_MUTED = 0xFF9AA79E.toInt()
        private const val COLOR_ACCENT = 0xFF3ECF8E.toInt()
    }
}
