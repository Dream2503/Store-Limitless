package com.storelimitless.mobile

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.util.Log
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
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

        setContentView(webView)
        webView.loadUrl("$appOrigin/index.html")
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
            } catch (error: Exception) {
                Log.e(TAG, "Embedded Python backend could not start", error)
                runOnUiThread {
                    Toast.makeText(
                        this,
                        "StoreLimitless backend could not start. See Android logs.",
                        Toast.LENGTH_LONG
                    ).show()
                }
            }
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
