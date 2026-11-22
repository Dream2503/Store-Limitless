package com.storelimitless.mobile

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.util.Log
import android.view.Gravity
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.TextView
import android.widget.Toast
import androidx.webkit.WebViewAssetLoader
import com.chaquo.python.AndroidPlatform
import com.chaquo.python.Python
import com.chaquo.python.PyObject
import java.io.ByteArrayInputStream
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

class MainActivity : Activity() {
    private lateinit var webView: WebView
    private val pythonExecutor: ExecutorService = Executors.newSingleThreadExecutor()
    private var pythonRuntime: PyObject? = null
    private var fileChooserCallback: ValueCallback<Array<Uri>>? = null

    private val fileChooserRequestCode = 4107
    private val appOrigin = "https://appassets.androidplatform.net"
    private val apiOrigin = "http://127.0.0.1:8000"

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        webView = WebView(this)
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

        webView.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                webView: WebView,
                filePathCallback: ValueCallback<Array<Uri>>,
                fileChooserParams: FileChooserParams
            ): Boolean {
                fileChooserCallback?.onReceiveValue(null)
                fileChooserCallback = filePathCallback

                val acceptedTypes = fileChooserParams.acceptTypes
                    .flatMap { it.split(",") }
                    .map { it.trim() }
                    .filter { it.isNotEmpty() }

                val picker = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = if (acceptedTypes.size == 1) acceptedTypes[0] else "*/*"
                    if (acceptedTypes.size > 1) {
                        putExtra(Intent.EXTRA_MIME_TYPES, acceptedTypes.toTypedArray())
                    }
                    putExtra(
                        Intent.EXTRA_ALLOW_MULTIPLE,
                        fileChooserParams.mode == FileChooserParams.MODE_OPEN_MULTIPLE
                    )
                    addFlags(
                        Intent.FLAG_GRANT_READ_URI_PERMISSION or
                            Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
                    )
                }

                return try {
                    startActivityForResult(picker, fileChooserRequestCode)
                    true
                } catch (error: Exception) {
                    Log.e(TAG, "Could not open Android document picker", error)
                    fileChooserCallback?.onReceiveValue(null)
                    fileChooserCallback = null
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

        showStartupMessage("Starting StoreLimitless backend…")
        startEmbeddedBackend()
    }

    private fun startEmbeddedBackend() {
        pythonExecutor.execute {
            try {
                if (!Python.isStarted()) {
                    Python.start(AndroidPlatform(applicationContext))
                }

                val module = Python.getInstance().getModule("mobile_runtime")
                pythonRuntime = module
                val result = module.callAttr(
                    "start",
                    filesDir.absolutePath,
                    appOrigin
                )
                Log.i(TAG, "Embedded backend startup requested: $result")

                val deadline = System.currentTimeMillis() + 45_000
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
                            runOnUiThread {
                                showStartupMessage(
                                    "StoreLimitless could not start its local backend.\\n\\n" +
                                        status.removePrefix("failed:").trim() +
                                        "\\n\\nOpen Android Studio Logcat and inspect files/mobile-startup.log."
                                )
                            }
                            return@execute
                        }
                    }
                    Thread.sleep(250)
                }

                runOnUiThread {
                    showStartupMessage(
                        "StoreLimitless backend startup timed out.\\n\\n" +
                            "Check Android Studio Logcat and files/mobile-startup.log."
                    )
                }
            } catch (error: Exception) {
                Log.e(TAG, "Embedded Python backend could not start", error)
                runOnUiThread {
                    showStartupMessage(
                        "StoreLimitless could not initialize its embedded Python runtime.\n\n" +
                            (error.message ?: error.toString()) +
                            "\n\nCheck Android Studio Logcat for the full error."
                    )
                }
            }
        }
    }

    private fun showStartupMessage(message: String) {
        val statusView = TextView(this).apply {
            text = message
            textSize = 15f
            gravity = Gravity.CENTER
            setPadding(32, 32, 32, 32)
            setTextColor(0xFF202020.toInt())
        }
        setContentView(statusView)
    }

    @Deprecated("Deprecated in Android API")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != fileChooserRequestCode) return

        val callback = fileChooserCallback ?: return
        fileChooserCallback = null

        if (resultCode != RESULT_OK || data == null) {
            callback.onReceiveValue(null)
            return
        }

        val uris = mutableListOf<Uri>()
        data.clipData?.let { clip ->
            for (index in 0 until clip.itemCount) {
                uris += clip.getItemAt(index).uri
            }
        } ?: data.data?.let { uris += it }

        uris.distinct().forEach { uri ->
            try {
                contentResolver.takePersistableUriPermission(
                    uri,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION
                )
            } catch (error: SecurityException) {
                // Some document providers grant transient-only access.
                Log.d(TAG, "Document provider did not grant persistent URI access: $uri")
            }
        }

        callback.onReceiveValue(uris.takeIf { it.isNotEmpty() }?.toTypedArray())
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
        pythonExecutor.execute {
            try {
                pythonRuntime?.callAttr("stop")
            } catch (error: Exception) {
                Log.w(TAG, "Embedded backend shutdown was not clean", error)
            }
        }
        pythonExecutor.shutdown()
        if (::webView.isInitialized) {
            webView.stopLoading()
            webView.destroy()
        }
        super.onDestroy()
    }

    companion object {
        private const val TAG = "StoreLimitlessMobile"
    }
}
