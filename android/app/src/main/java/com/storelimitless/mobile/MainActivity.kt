package com.storelimitless.mobile

import android.Manifest
import android.app.Activity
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

class MainActivity : Activity() {
    private lateinit var webView: WebView
    private var fileChooserCallback: ValueCallback<Array<Uri>>? = null
    @Volatile private var folderPickerNext = false
    private var folderPickerRequest = false
    private var apiOrigin = DEFAULT_API_URL
    private var appLoaded = false
    private var showingConfigScreen = false

    private val fileChooserRequestCode = 4107
    private val folderChooserRequestCode = 4108
    // Match the production frontend origin allowed by the stable API proxy's CORS policy.
    private val appOrigin = "https://storelimitless.vercel.app"

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        webView = WebView(this)
        configureWebView()

        val savedConfig = EncryptedConfigStore.load(this)
        val configuredEndpoint = normalizeApiUrl(savedConfig?.optString("API_URL").orEmpty())
        if (configuredEndpoint == null) {
            // Clear credentials left by the earlier embedded-server setup.
            // Android now stores only the public API base URL.
            if (savedConfig != null) {
                EncryptedConfigStore.save(this, JSONObject().put("API_URL", DEFAULT_API_URL))
            }
            showConfigScreen(JSONObject().put("API_URL", DEFAULT_API_URL))
        } else {
            apiOrigin = configuredEndpoint
            // Older scaffold builds stored database/provider secrets locally.
            // Replace those settings with only the public API endpoint.
            if (savedConfig?.length() != 1 || savedConfig?.optString("API_URL") != configuredEndpoint) {
                EncryptedConfigStore.save(this, JSONObject().put("API_URL", configuredEndpoint))
            }
            launchApp()
        }

        MobileTransferScheduler.restoreActiveState(this)
        requestNotificationPermission()
    }

    private fun configureWebView() {
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            // SAF content:// grants are required for file uploads. Unrestricted
            // file:// access remains disabled.
            allowContentAccess = true
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            javaScriptCanOpenWindowsAutomatically = false
            setSupportMultipleWindows(false)
        }

        val assetLoader = WebViewAssetLoader.Builder()
            .setDomain(Uri.parse(appOrigin).host ?: "storelimitless.vercel.app")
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
                if (uri.host == Uri.parse(appOrigin).host && uri.path == "/config.js") {
                    val config = """
                        window.STORELIMITLESS_CONFIG = {
                            API_URL: ${JSONObject.quote(apiOrigin)},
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
                if (uri.host == Uri.parse(appOrigin).host ||
                    uri.host == Uri.parse(apiOrigin).host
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
        showingConfigScreen = true
        val scroll = ScrollView(this)
        val container = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(28), dp(24), dp(32))
            setBackgroundColor(0xFF171717.toInt())
        }

        container.addView(TextView(this).apply {
            text = "Connect to StoreLimitless"
            textSize = 24f
            setTextColor(0xFFF5F5F5.toInt())
        })

        container.addView(TextView(this).apply {
            text = "Enter the HTTPS address of your StoreLimitless API. The default uses the existing stable API proxy. Database and storage-provider credentials remain on the server."
            textSize = 14f
            setTextColor(0xFFB5B5B5.toInt())
            setPadding(0, dp(10), 0, dp(20))
        })

        val endpoint = EditText(this).apply {
            setSingleLine(true)
            textSize = 14f
            setTextColor(0xFFF5F5F5.toInt())
            setHintTextColor(0xFF777777.toInt())
            hint = DEFAULT_API_URL
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setPadding(dp(12), dp(10), dp(12), dp(10))
            setBackgroundColor(0xFF262626.toInt())
            setText(existing?.optString("API_URL").orEmpty().ifBlank { DEFAULT_API_URL })
        }
        container.addView(endpoint)

        container.addView(TextView(this).apply {
            text = "Custom API hosts must implement the StoreLimitless API and allow the app origin https://storelimitless.vercel.app in their CORS policy. Only this API URL is stored encrypted on this device."
            textSize = 12f
            setTextColor(0xFF9B9B9B.toInt())
            setPadding(0, dp(16), 0, dp(18))
        })

        container.addView(Button(this).apply {
            text = "Connect"
            setOnClickListener {
                val normalized = normalizeApiUrl(endpoint.text.toString())
                if (normalized == null) {
                    showMessage("Enter a valid HTTPS API URL without credentials, query parameters or a fragment.")
                    return@setOnClickListener
                }

                try {
                    EncryptedConfigStore.save(
                        this@MainActivity,
                        JSONObject().put("API_URL", normalized)
                    )
                    apiOrigin = normalized
                    launchApp()
                } catch (error: Exception) {
                    Log.e(TAG, "Could not save the API endpoint", error)
                    showMessage(error.message ?: "Could not save the API endpoint.")
                }
            }
        })

        scroll.addView(container)
        setContentView(scroll)
    }

    private fun normalizeApiUrl(value: String): String? {
        val candidate = value.trim()
        if (candidate.isBlank()) return null
        val uri = Uri.parse(candidate)
        if (!uri.scheme.equals("https", ignoreCase = true) ||
            uri.host.isNullOrBlank() ||
            !uri.userInfo.isNullOrBlank() ||
            !uri.query.isNullOrBlank() ||
            !uri.fragment.isNullOrBlank() ||
            (!uri.path.isNullOrBlank() && uri.path != "/")
        ) {
            return null
        }
        return candidate.trimEnd('/')
    }

    private fun launchApp() {
        showingConfigScreen = false
        appLoaded = true
        setContentView(webView)
        webView.loadUrl("$appOrigin/index.html")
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
        private const val DEFAULT_API_URL = "https://cdn-storelimitless.vercel.app"
        private const val MAX_FOLDER_FILES = 5_000
        private const val NOTIFICATION_PERMISSION_REQUEST = 4109
    }
}
