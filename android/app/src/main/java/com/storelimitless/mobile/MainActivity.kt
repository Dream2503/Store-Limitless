package com.storelimitless.mobile

import android.app.Activity
import android.content.Intent
import android.database.Cursor
import android.net.Uri
import android.os.Bundle
import android.os.Build
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import android.text.InputType
import android.util.Log
import android.view.Gravity
import android.view.View
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.webkit.WebViewAssetLoader
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

class MainActivity : Activity() {
    private lateinit var webView: WebView
    private val pythonExecutor: ExecutorService = Executors.newSingleThreadExecutor()
    private var fileChooserCallback: ValueCallback<Array<Uri>>? = null
    @Volatile private var folderPickerNext = false
    private var folderPickerRequest = false

    private val fileChooserRequestCode = 4107
    private val folderChooserRequestCode = 4108
    private val appOrigin = "https://appassets.androidplatform.net"
    private val apiOrigin = "http://127.0.0.1:8000"

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        webView = WebView(this)
        configureWebView()

        val config = EncryptedConfigStore.load(this)
        if (config == null) {
            showConfigScreen(null)
        } else {
            startEmbeddedBackend()
        }
        MobileTransferScheduler.restoreActiveState(this)
    }

    private fun configureWebView() {
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            allowContentAccess = false
            mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            javaScriptCanOpenWindowsAutomatically = false
            setSupportMultipleWindows(false)
        }

        val assetLoader = WebViewAssetLoader.Builder()
            .setDomain("appassets.androidplatform.net")
            .addPathHandler("/", WebViewAssetLoader.AssetsPathHandler(this))
            .build()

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
            override fun shouldInterceptRequest(
                view: WebView,
                request: WebResourceRequest
            ): WebResourceResponse? {
                val uri = request.url
                if (uri.host == "appassets.androidplatform.net" && uri.path == "/config.js") {
                    val config = """
                        window.STORELIMITLESS_CONFIG = {
                            API_URL: "$apiOrigin",
                            PLATFORM: "android"
                        };
                    """.trimIndent()
                    return WebResourceResponse(
                        "application/javascript",
                        "UTF-8",
                        ByteArrayInputStream(config.toByteArray(Charsets.UTF_8))
                    )
                }
                return assetLoader.shouldInterceptRequest(uri)
            }

            override fun shouldOverrideUrlLoading(
                view: WebView,
                request: WebResourceRequest
            ): Boolean {
                val uri = request.url
                if (uri.host == "appassets.androidplatform.net" ||
                    uri.host == "127.0.0.1" ||
                    uri.host == "localhost"
                ) {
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
        val scroll = ScrollView(this)
        val container = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(28), dp(24), dp(32))
            setBackgroundColor(0xFF171717.toInt())
        }

        val heading = TextView(this).apply {
            text = "Configure StoreLimitless"
            textSize = 24f
            setTextColor(0xFFF5F5F5.toInt())
        }
        container.addView(heading)

        val subtitle = TextView(this).apply {
            text = "Enter the same backend and storage-provider settings used by your StoreLimitless server. Values are stored encrypted on this device."
            textSize = 14f
            setTextColor(0xFFB5B5B5.toInt())
            setPadding(0, dp(10), 0, dp(20))
        }
        container.addView(subtitle)

        val fields = linkedMapOf<String, EditText>()
        fun field(key: String, label: String, hint: String, secret: Boolean = false): EditText {
            val title = TextView(this).apply {
                text = label
                textSize = 13f
                setTextColor(0xFFD0D0D0.toInt())
                setPadding(0, dp(12), 0, dp(6))
            }
            container.addView(title)
            val input = EditText(this).apply {
                setSingleLine(true)
                textSize = 14f
                setTextColor(0xFFF5F5F5.toInt())
                setHintTextColor(0xFF777777.toInt())
                setHint(hint)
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

        field("DATABASE_URL", "Supabase/PostgreSQL connection URL", "postgresql://user:password@host:5432/database")
        field("SECRET_KEY", "JWT signing secret", "Use the SECRET_KEY configured by your server", true)

        val providerHeading = TextView(this).apply {
            text = "Storage providers"
            textSize = 18f
            setTextColor(0xFFF5F5F5.toInt())
            setPadding(0, dp(24), 0, dp(4))
        }
        container.addView(providerHeading)
        field("DISCORD_TOKEN", "Discord bot token", "Discord bot token", true)
        field("DISCORD_FILE_DUMP_ID", "Discord file-dump channel ID", "Numeric Discord channel ID")
        field("TELEGRAM_API_ID", "Telegram API ID", "Numeric Telegram API ID")
        field("TELEGRAM_API_HASH", "Telegram API hash", "Telegram API hash", true)
        field("TELEGRAM_TOKEN", "Telegram bot token", "Telegram bot token", true)
        field("TELEGRAM_FILE_DUMP_ID", "Telegram file-dump chat/channel ID", "Numeric Telegram chat ID")

        val optionalHeading = TextView(this).apply {
            text = "Optional integrations"
            textSize = 18f
            setTextColor(0xFFF5F5F5.toInt())
            setPadding(0, dp(24), 0, dp(4))
        }
        container.addView(optionalHeading)
        field("GOOGLE_API_KEY", "Google API key", "For Google Drive imports", true)
        field("TELEGRAM_USER_SESSION_STRING", "Telegram user session string", "Optional: Telegram message-link imports", true)
        field("STORELIMITLESS_PROXY_TOKEN", "StoreLimitless proxy token", "Optional: authenticated proxy registration", true)

        val note = TextView(this).apply {
            text = "At least one storage provider is required. The app connects directly to PostgreSQL over TLS; make sure your database endpoint accepts the device's network connection. Do not paste a dashboard URL here."
            textSize = 12f
            setTextColor(0xFF9B9B9B.toInt())
            setPadding(0, dp(18), 0, dp(18))
        }
        container.addView(note)

        val saveButton = Button(this).apply {
            text = "Save configuration and start"
            setOnClickListener {
                val config = JSONObject()
                fields.forEach { (key, input) -> config.put(key, input.text.toString().trim()) }

                val databaseUrl = config.optString("DATABASE_URL")
                val secret = config.optString("SECRET_KEY")
                val hasDiscord = config.optString("DISCORD_TOKEN").isNotBlank() &&
                    config.optString("DISCORD_FILE_DUMP_ID").toLongOrNull()?.let { it > 0 } == true
                val hasTelegram = config.optString("TELEGRAM_API_ID").toIntOrNull()?.let { it > 0 } == true &&
                    config.optString("TELEGRAM_API_HASH").isNotBlank() &&
                    config.optString("TELEGRAM_TOKEN").isNotBlank() &&
                    config.optString("TELEGRAM_FILE_DUMP_ID").toLongOrNull()?.let { it != 0L } == true

                val validDatabase = databaseUrl.startsWith("postgresql://", true) ||
                    databaseUrl.startsWith("postgres://", true)
                when {
                    !validDatabase -> showMessage("Enter a valid PostgreSQL connection URL.")
                    secret.length < 32 -> showMessage("JWT signing secret must contain at least 32 characters.")
                    !hasDiscord && !hasTelegram -> showMessage("Configure Discord or Telegram as a storage provider.")
                    else -> {
                        try {
                            EncryptedConfigStore.save(this@MainActivity, config)
                            startEmbeddedBackend()
                        } catch (error: Exception) {
                            Log.e(TAG, "Could not save app configuration", error)
                            showMessage(error.message ?: "Could not save configuration.")
                        }
                    }
                }
            }
        }
        container.addView(saveButton)
        scroll.addView(container)
        setContentView(scroll)
    }

    private fun startEmbeddedBackend() {
        showStartupMessage("Starting StoreLimitless backend…")
        pythonExecutor.execute {
            try {
                val module = EmbeddedPythonRuntime.start(this, appOrigin)
                val deadline = System.currentTimeMillis() + 90_000
                while (System.currentTimeMillis() < deadline) {
                    val status = module.callAttr("status_text").toString()
                    when {
                        status.startsWith("running:") -> {
                            runOnUiThread {
                                setContentView(webView)
                                webView.loadUrl("$appOrigin/index.html")
                            }
                            return@execute
                        }
                        status.startsWith("failed:") -> {
                            runOnUiThread { showStartupFailure(status.removePrefix("failed:").trim()) }
                            return@execute
                        }
                    }
                    Thread.sleep(250)
                }
                runOnUiThread { showStartupFailure("Backend startup timed out. Check mobile-startup.log.") }
            } catch (error: Exception) {
                Log.e(TAG, "Embedded backend could not start", error)
                runOnUiThread { showStartupFailure(error.message ?: error.toString()) }
            }
        }
    }

    private fun showStartupFailure(detail: String) {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(dp(28), dp(28), dp(28), dp(28))
            setBackgroundColor(0xFF171717.toInt())
        }
        root.addView(TextView(this).apply {
            text = "StoreLimitless could not start"
            textSize = 21f
            setTextColor(0xFFF5F5F5.toInt())
        })
        root.addView(TextView(this).apply {
            text = detail + "\n\nInspect files/mobile-startup.log and Android Studio Logcat for the full traceback."
            textSize = 14f
            setTextColor(0xFFB5B5B5.toInt())
            setPadding(0, dp(16), 0, dp(20))
        })
        root.addView(Button(this).apply {
            text = "Edit configuration"
            setOnClickListener { showConfigScreen(EncryptedConfigStore.load(this@MainActivity)) }
        })
        setContentView(root)
    }

    private fun showStartupMessage(message: String) {
        val statusView = TextView(this).apply {
            text = message
            textSize = 15f
            gravity = Gravity.CENTER
            setPadding(dp(32), dp(32), dp(32), dp(32))
            setTextColor(0xFF202020.toInt())
        }
        setContentView(statusView)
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
                    "window.__storeLimitlessFolderPaths = $mapping.toString();"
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
    }

    @Deprecated("Deprecated in Android API")
    override fun onBackPressed() {
        if (::webView.isInitialized && webView.canGoBack()) {
            webView.goBack()
        } else {
            super.onBackPressed()
        }
    }

    override fun onDestroy() {
        fileChooserCallback?.onReceiveValue(null)
        fileChooserCallback = null
        pythonExecutor.shutdown()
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
    }
}
