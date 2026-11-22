package com.storelimitless.mobile

import android.Manifest
import android.app.Activity
import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Intent
import android.content.pm.PackageManager
import android.database.Cursor
import android.net.Uri
import android.os.Bundle
import android.os.Build
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import android.text.InputType
import android.util.Log
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

class MainActivity : Activity() {
    private lateinit var webView: WebView
    private val startupExecutor: ExecutorService = Executors.newSingleThreadExecutor()
    private var fileChooserCallback: ValueCallback<Array<Uri>>? = null
    @Volatile private var folderPickerNext = false
    private var folderPickerRequest = false
    private var appLoaded = false
    private var showingConfigScreen = false

    private val fileChooserRequestCode = 4107
    private val folderChooserRequestCode = 4108
    private val frontendUrl = "http://127.0.0.1:5173"

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        webView = WebView(this)
        configureWebView()

        val savedConfig = EncryptedConfigStore.load(this)
        if (!isConfigurationComplete(savedConfig)) {
            showConfigScreen(savedConfig)
        } else {
            startLocalBackend()
        }

        MobileTransferScheduler.restoreActiveState(this)
        requestNotificationPermission()
    }

    private fun isConfigurationComplete(config: JSONObject?): Boolean {
        if (config == null) return false
        val databaseUrl = config.optString("DATABASE_URL").trim()
        val secret = config.optString("SECRET_KEY").trim()
        val hasDiscord = config.optString("DISCORD_TOKEN").isNotBlank() &&
            config.optString("DISCORD_FILE_DUMP_ID").toLongOrNull()?.let { it > 0L } == true
        val hasTelegram = config.optString("TELEGRAM_API_ID").toIntOrNull()?.let { it > 0 } == true &&
            config.optString("TELEGRAM_API_HASH").isNotBlank() &&
            config.optString("TELEGRAM_TOKEN").isNotBlank() &&
            config.optString("TELEGRAM_FILE_DUMP_ID").toLongOrNull()?.let { it != 0L } == true
        return (databaseUrl.startsWith("postgresql://", true) || databaseUrl.startsWith("postgres://", true)) &&
            secret.length >= 32 && (hasDiscord || hasTelegram)
    }

    private fun configureWebView() {
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            // SAF content:// grants are required for the Android document picker.
            allowContentAccess = true
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            javaScriptCanOpenWindowsAutomatically = false
            setSupportMultipleWindows(false)
        }

        webView.addJavascriptInterface(NativeTransfersBridge(), "AndroidTransfers")

        webView.webChromeClient = object : WebChromeClient() {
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
            override fun shouldOverrideUrlLoading(
                view: WebView,
                request: WebResourceRequest
            ): Boolean {
                val uri = request.url
                if (uri.host == "127.0.0.1" || uri.host == "localhost") {
                    return false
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

    private fun showConfigScreen(existing: JSONObject?) {
        showingConfigScreen = true
        val scroll = ScrollView(this)
        val container = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(28), dp(24), dp(32))
            setBackgroundColor(0xFF171717.toInt())
        }

        container.addView(TextView(this).apply {
            text = "Configure StoreLimitless Local Server"
            textSize = 23f
            setTextColor(0xFFF5F5F5.toInt())
        })

        container.addView(TextView(this).apply {
            text = "This APK runs its own FastAPI server on this phone. Enter the PostgreSQL and storage-provider settings used by your StoreLimitless LOCAL installation. The bundled React interface runs at localhost:5173 and its API runs at localhost:8000."
            textSize = 14f
            setTextColor(0xFFB5B5B5.toInt())
            setPadding(0, dp(10), 0, dp(20))
        })

        val fields = linkedMapOf<String, EditText>()
        fun field(key: String, label: String, hint: String, secret: Boolean = false): EditText {
            container.addView(TextView(this).apply {
                text = label
                textSize = 13f
                setTextColor(0xFFD0D0D0.toInt())
                setPadding(0, dp(12), 0, dp(6))
            })

            val input = EditText(this).apply {
                setSingleLine(true)
                textSize = 14f
                setTextColor(0xFFF5F5F5.toInt())
                setHintTextColor(0xFF777777.toInt())
                this.hint = hint
                setPadding(dp(12), dp(10), dp(12), dp(10))
                setBackgroundColor(0xFF262626.toInt())
                inputType = if (secret) {
                    InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
                } else {
                    InputType.TYPE_CLASS_TEXT
                }
                val oldValue = existing?.optString(key).orEmpty()
                if (oldValue.isNotBlank()) setText(oldValue)
            }
            container.addView(input)
            fields[key] = input
            return input
        }

        field("DATABASE_URL", "Supabase / PostgreSQL connection URL", "postgresql://postgres:password@host:5432/postgres")
        field("SECRET_KEY", "JWT signing secret", "Use the SECRET_KEY from your LOCAL server configuration", true)

        container.addView(TextView(this).apply {
            text = "Discord storage provider"
            textSize = 18f
            setTextColor(0xFFF5F5F5.toInt())
            setPadding(0, dp(24), 0, dp(4))
        })
        field("DISCORD_TOKEN", "Discord bot token", "Discord bot token", true)
        field("DISCORD_FILE_DUMP_ID", "Discord file-dump channel ID", "Numeric Discord channel ID")

        container.addView(TextView(this).apply {
            text = "Telegram storage provider"
            textSize = 18f
            setTextColor(0xFFF5F5F5.toInt())
            setPadding(0, dp(24), 0, dp(4))
        })
        field("TELEGRAM_API_ID", "Telegram API ID", "Numeric Telegram API ID")
        field("TELEGRAM_API_HASH", "Telegram API hash", "Telegram API hash", true)
        field("TELEGRAM_TOKEN", "Telegram bot token", "Telegram bot token", true)
        field("TELEGRAM_FILE_DUMP_ID", "Telegram file-dump chat/channel ID", "Numeric Telegram chat ID")

        container.addView(TextView(this).apply {
            text = "Optional integrations"
            textSize = 18f
            setTextColor(0xFFF5F5F5.toInt())
            setPadding(0, dp(24), 0, dp(4))
        })
        field("GOOGLE_API_KEY", "Google API key", "For Google Drive imports", true)
        field("TELEGRAM_USER_SESSION_STRING", "Telegram user session string", "Optional: Telegram message-link imports", true)
        field("STORELIMITLESS_PROXY_TOKEN", "StoreLimitless proxy token", "Optional proxy token", true)

        container.addView(TextView(this).apply {
            text = "The API server runs inside this APK and connects directly to PostgreSQL and the selected storage provider. At least one complete Discord or Telegram provider is required for uploads."
            textSize = 12f
            setTextColor(0xFF9B9B9B.toInt())
            setPadding(0, dp(18), 0, dp(18))
        })

        container.addView(Button(this).apply {
            text = if (appLoaded) "Save settings and restart" else "Save configuration and start local server"
            setOnClickListener {
                val config = JSONObject()
                fields.forEach { (key, input) -> config.put(key, input.text.toString().trim()) }

                val databaseUrl = config.optString("DATABASE_URL")
                val secret = config.optString("SECRET_KEY")
                val hasDiscord = config.optString("DISCORD_TOKEN").isNotBlank() &&
                    config.optString("DISCORD_FILE_DUMP_ID").toLongOrNull()?.let { it > 0L } == true
                val hasTelegram = config.optString("TELEGRAM_API_ID").toIntOrNull()?.let { it > 0 } == true &&
                    config.optString("TELEGRAM_API_HASH").isNotBlank() &&
                    config.optString("TELEGRAM_TOKEN").isNotBlank() &&
                    config.optString("TELEGRAM_FILE_DUMP_ID").toLongOrNull()?.let { it != 0L } == true

                when {
                    !(databaseUrl.startsWith("postgresql://", true) || databaseUrl.startsWith("postgres://", true)) ->
                        showMessage("Enter a valid PostgreSQL connection URL.")
                    secret.length < 32 ->
                        showMessage("JWT signing secret must contain at least 32 characters.")
                    !hasDiscord && !hasTelegram ->
                        showMessage("Configure Discord or Telegram as a storage provider.")
                    else -> {
                        try {
                            EncryptedConfigStore.save(this@MainActivity, config)
                            if (appLoaded) {
                                showMessage("Configuration saved. Restarting the local server.")
                                restartApplication()
                            } else {
                                startLocalBackend()
                            }
                        } catch (error: Exception) {
                            Log.e(TAG, "Could not save local server configuration", error)
                            showMessage(error.message ?: "Could not save configuration.")
                        }
                    }
                }
            }
        })

        if (appLoaded) {
            container.addView(Button(this).apply {
                text = "Cancel"
                setOnClickListener {
                    showingConfigScreen = false
                    setContentView(webView)
                }
            })
        }

        scroll.addView(container)
        setContentView(scroll)
    }

    private fun startLocalBackend() {
        showStartupMessage("Starting StoreLimitless localhost servers…")
        startupExecutor.execute {
            try {
                val module = EmbeddedPythonRuntime.start(this)
                val deadline = System.currentTimeMillis() + 120_000
                while (System.currentTimeMillis() < deadline) {
                    val status = module.callAttr("status_text").toString()
                    when {
                        status.startsWith("running:") -> {
                            runOnUiThread { launchApp() }
                            return@execute
                        }
                        status.startsWith("failed:") -> {
                            runOnUiThread { showStartupFailure(status.removePrefix("failed:").trim()) }
                            return@execute
                        }
                    }
                    Thread.sleep(250)
                }
                runOnUiThread { showStartupFailure("The localhost servers did not become ready within 120 seconds.") }
            } catch (error: Exception) {
                Log.e(TAG, "Embedded StoreLimitless server could not start", error)
                runOnUiThread { showStartupFailure(error.message ?: error.toString()) }
            }
        }
    }

    private fun launchApp() {
        showingConfigScreen = false
        appLoaded = true
        setContentView(webView)
        webView.loadUrl(frontendUrl)
    }

    private fun restartApplication() {
        val launchIntent = packageManager.getLaunchIntentForPackage(packageName)
            ?: run {
                showMessage("Close and reopen StoreLimitless to apply the new server settings.")
                return
            }
        launchIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK)
        val pendingIntent = PendingIntent.getActivity(
            this,
            4110,
            launchIntent,
            PendingIntent.FLAG_CANCEL_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        getSystemService(AlarmManager::class.java)?.set(
            AlarmManager.RTC,
            System.currentTimeMillis() + 750L,
            pendingIntent
        )
        finishAffinity()
        android.os.Process.killProcess(android.os.Process.myPid())
    }

    private fun showStartupFailure(detail: String) {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = android.view.Gravity.CENTER
            setPadding(dp(28), dp(28), dp(28), dp(28))
            setBackgroundColor(0xFF171717.toInt())
        }
        root.addView(TextView(this).apply {
            text = "Local StoreLimitless server could not start"
            textSize = 21f
            setTextColor(0xFFF5F5F5.toInt())
        })
        root.addView(TextView(this).apply {
            text = detail + "\n\nInspect files/mobile-startup.log and logs.log in app-private storage for the full traceback."
            textSize = 14f
            setTextColor(0xFFB5B5B5.toInt())
            setPadding(0, dp(16), 0, dp(20))
        })
        root.addView(Button(this).apply {
            text = "Edit local server configuration"
            setOnClickListener { showConfigScreen(EncryptedConfigStore.load(this@MainActivity)) }
        })
        setContentView(root)
    }

    private fun showStartupMessage(message: String) {
        val statusView = TextView(this).apply {
            text = message
            textSize = 15f
            gravity = android.view.Gravity.CENTER
            setPadding(dp(32), dp(32), dp(32), dp(32))
            setTextColor(0xFF202020.toInt())
        }
        setContentView(statusView)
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

    @Deprecated("Deprecated in Android API")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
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

    private inner class NativeTransfersBridge {
        @JavascriptInterface
        fun beginTransfer() {
            MobileTransferScheduler.begin(this@MainActivity)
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
        fun openSettings() {
            runOnUiThread {
                showConfigScreen(EncryptedConfigStore.load(this@MainActivity))
            }
        }
    }

    @Deprecated("Deprecated in Android API")
    override fun onBackPressed() {
        if (showingConfigScreen && appLoaded) {
            showingConfigScreen = false
            setContentView(webView)
            return
        }

        if (MobileTransferScheduler.hasActiveTransfers(this)) {
            moveTaskToBack(true)
            showMessage("Transfers are running in the background. Reopen StoreLimitless to monitor them.")
            return
        }

        if (::webView.isInitialized && webView.canGoBack()) {
            webView.goBack()
        } else {
            super.onBackPressed()
        }
    }

    override fun onDestroy() {
        fileChooserCallback?.onReceiveValue(null)
        fileChooserCallback = null
        startupExecutor.shutdown()
        if (::webView.isInitialized) {
            webView.stopLoading()
            webView.removeJavascriptInterface("AndroidTransfers")
            webView.destroy()
        }
        // Do not stop Python here. Android transfer jobs/services own the
        // backend lifetime while an upload or download is in progress.
        super.onDestroy()
    }

    companion object {
        private const val TAG = "StoreLimitlessMobile"
        private const val MAX_FOLDER_FILES = 5_000
        private const val NOTIFICATION_PERMISSION_REQUEST = 4109
    }
}
