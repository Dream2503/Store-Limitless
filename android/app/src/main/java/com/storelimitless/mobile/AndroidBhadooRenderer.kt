package com.storelimitless.mobile

import android.app.Activity
import android.graphics.Color
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.View
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import org.json.JSONObject
import org.json.JSONTokener
import java.lang.ref.WeakReference
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import java.util.concurrent.locks.ReentrantLock

/**
 * Uses Android System WebView to render JavaScript-driven Bhadoo GDIndex pages.
 *
 * The view is attached behind the app's visible WebView so Chromium's Android
 * renderer has a real window/viewport. Calls are serialized and made from a
 * Python worker thread; all WebView operations stay on Android's main thread.
 */
internal class AndroidBhadooRenderer {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val renderLock = ReentrantLock()
    @Volatile private var activityReference: WeakReference<Activity>? = null
    private var rendererView: WebView? = null
    private var activeCompletion: ((JSONObject) -> Unit)? = null

    fun attach(activity: Activity) {
        activityReference = WeakReference(activity)
    }

    fun detach(activity: Activity) {
        if (Looper.myLooper() == Looper.getMainLooper()) {
            detachOnMainThread(activity)
        } else {
            mainHandler.post { detachOnMainThread(activity) }
        }
    }

    private fun detachOnMainThread(activity: Activity) {
        if (activityReference?.get() !== activity) return
        activeCompletion?.invoke(errorResult("The app screen closed while rendering the directory page."))
        activeCompletion = null
        rendererView?.let { view ->
            (view.parent as? ViewGroup)?.removeView(view)
            view.stopLoading()
            view.removeAllViews()
            view.destroy()
        }
        rendererView = null
        activityReference = null
    }

    /**
     * Render a Bhadoo listing and return JSON containing its final URL, title,
     * HTTP status and rendered HTML. This method must not be called on the UI thread.
     */
    fun renderDirectory(url: String, timeoutMs: Long): String {
        require(Looper.myLooper() != Looper.getMainLooper()) {
            "Bhadoo directory rendering must run outside Android's main thread."
        }
        require(url.startsWith("https://", ignoreCase = true) ||
            url.startsWith("http://", ignoreCase = true)) {
            "Only HTTP(S) directory pages can be rendered."
        }

        val timeout = timeoutMs.coerceIn(30_000L, MAX_RENDER_TIMEOUT_MS)
        if (!renderLock.tryLock(timeout, TimeUnit.MILLISECONDS)) {
            return errorResult("Another Android directory page is already being rendered.").toString()
        }

        try {
            val latch = CountDownLatch(1)
            val result = AtomicReference<JSONObject?>(null)

            fun complete(value: JSONObject) {
                if (result.compareAndSet(null, value)) {
                    latch.countDown()
                }
            }

            mainHandler.post {
                try {
                    val activity = activityReference?.get()
                        ?: throw IllegalStateException("The Android app screen is not available to render the directory.")
                    val view = getOrCreateView(activity)
                    activeCompletion = ::complete
                    var mainFrameStatus = 0
                    var javascriptStarted = false

                    view.webViewClient = object : WebViewClient() {
                        override fun shouldOverrideUrlLoading(
                            view: WebView,
                            request: WebResourceRequest
                        ): Boolean {
                            if (!request.isForMainFrame) return false
                            if (!sameOrigin(url, request.url.toString())) {
                                complete(errorResult("The directory page attempted to navigate to another website."))
                                view.stopLoading()
                                return true
                            }
                            return false
                        }

                        override fun onPageStarted(view: WebView, pageUrl: String, favicon: android.graphics.Bitmap?) {
                            if (!sameOrigin(url, pageUrl)) {
                                complete(errorResult("The directory redirected outside its original website."))
                                view.stopLoading()
                            }
                        }

                        override fun onReceivedHttpError(
                            view: WebView,
                            request: WebResourceRequest,
                            errorResponse: android.webkit.WebResourceResponse
                        ) {
                            if (request.isForMainFrame) {
                                mainFrameStatus = errorResponse.statusCode
                                if (mainFrameStatus >= 400) {
                                    complete(
                                        errorResult(
                                            "Bhadoo directory page returned HTTP $mainFrameStatus.",
                                            mainFrameStatus
                                        )
                                    )
                                    view.stopLoading()
                                }
                            }
                        }

                        override fun onReceivedError(
                            view: WebView,
                            request: WebResourceRequest,
                            error: WebResourceError
                        ) {
                            if (request.isForMainFrame) {
                                complete(
                                    errorResult(
                                        "Android WebView could not load the directory page: ${error.description}"
                                    )
                                )
                            }
                        }

                        override fun onPageFinished(view: WebView, pageUrl: String) {
                            if (result.get() != null || javascriptStarted) return
                            if (!sameOrigin(url, pageUrl)) {
                                complete(errorResult("The directory redirected outside its original website."))
                                return
                            }
                            javascriptStarted = true
                            view.evaluateJavascript(RENDER_DIRECTORY_SCRIPT, null)
                            pollForRenderedPage(
                                view = view,
                                deadline = SystemClock.elapsedRealtime() + timeout,
                                status = { mainFrameStatus },
                                complete = ::complete
                            )
                        }
                    }

                    view.loadUrl(url)
                } catch (error: Exception) {
                    complete(errorResult(error.message ?: error.toString()))
                }
            }

            if (!latch.await(timeout, TimeUnit.MILLISECONDS)) {
                mainHandler.post { rendererView?.stopLoading() }
                return errorResult("Android WebView timed out while rendering the directory page.").toString()
            }
            return (result.get() ?: errorResult("Android WebView returned no directory content.")).toString()
        } catch (error: InterruptedException) {
            Thread.currentThread().interrupt()
            return errorResult("Directory rendering was interrupted.").toString()
        } finally {
            mainHandler.post { activeCompletion = null }
            renderLock.unlock()
        }
    }

    private fun getOrCreateView(activity: Activity): WebView {
        val existing = rendererView
        if (existing != null && existing.context === activity && existing.parent != null) {
            return existing
        }

        existing?.let { old ->
            (old.parent as? ViewGroup)?.removeView(old)
            old.stopLoading()
            old.destroy()
        }

        val content = activity.findViewById<ViewGroup>(android.R.id.content)
            ?: throw IllegalStateException("Android's content view is unavailable.")

        val view = WebView(activity).apply {
            alpha = 0.01f
            setBackgroundColor(Color.WHITE)
            isFocusable = false
            isFocusableInTouchMode = false
            isClickable = false
            importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS
            setOnTouchListener { _, _ -> true }
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                databaseEnabled = true
                allowFileAccess = false
                allowContentAccess = false
                javaScriptCanOpenWindowsAutomatically = false
                setSupportMultipleWindows(false)
                mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                cacheMode = WebSettings.LOAD_DEFAULT
                loadsImagesAutomatically = false
            }
            webChromeClient = WebChromeClient()
        }

        // Add at index zero to keep this transparent renderer underneath the
        // actual StoreLimitless interface while preserving a full mobile viewport.
        content.addView(
            view,
            0,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
        )
        CookieManager.getInstance().setAcceptCookie(true)
        rendererView = view
        return view
    }

    private fun pollForRenderedPage(
        view: WebView,
        deadline: Long,
        status: () -> Int,
        complete: (JSONObject) -> Unit
    ) {
        if (SystemClock.elapsedRealtime() >= deadline) {
            complete(errorResult("The directory page did not finish rendering before the timeout.", status()))
            return
        }

        try {
            view.evaluateJavascript("window.__storeLimitlessBhadooResult || null") { raw ->
                if (raw != null && raw != "null") {
                    val payload = runCatching {
                        JSONTokener(raw).nextValue() as? String
                    }.getOrNull()
                    if (!payload.isNullOrBlank()) {
                        val parsed = runCatching { JSONObject(payload) }.getOrNull()
                        if (parsed != null) {
                            parsed.put("status", status())
                            complete(parsed)
                            return@evaluateJavascript
                        }
                    }
                }
                mainHandler.postDelayed(
                    { pollForRenderedPage(view, deadline, status, complete) },
                    POLL_INTERVAL_MS
                )
            }
        } catch (error: Exception) {
            complete(errorResult("Could not read the rendered directory page: ${error.message}", status()))
        }
    }

    private fun sameOrigin(first: String, second: String): Boolean {
        return runCatching {
            val a = Uri.parse(first)
            val b = Uri.parse(second)
            a.scheme.equals(b.scheme, ignoreCase = true) &&
                a.host.equals(b.host, ignoreCase = true) &&
                effectivePort(a) == effectivePort(b)
        }.getOrDefault(false)
    }

    private fun effectivePort(uri: Uri): Int {
        if (uri.port >= 0) return uri.port
        return if (uri.scheme.equals("https", ignoreCase = true)) 443 else 80
    }

    private fun errorResult(message: String, status: Int = 0): JSONObject {
        return JSONObject()
            .put("error", message)
            .put("status", status)
    }

    companion object {
        private const val POLL_INTERVAL_MS = 250L
        private const val MAX_RENDER_TIMEOUT_MS = 15L * 60L * 1000L

        /**
         * Reproduce the desktop importer: wait for #list, run Bhadoo's own
         * infinite-scroll loader until nextPageToken is empty, then snapshot DOM.
         */
        private val RENDER_DIRECTORY_SCRIPT = """
            window.__storeLimitlessBhadooResult = null;
            (async () => {
                const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms));
                const waitFor = async (predicate, timeout, message) => {
                    const started = Date.now();
                    while (Date.now() - started < timeout) {
                        if (predicate()) return;
                        await sleep(150);
                    }
                    throw new Error(message);
                };

                try {
                    await waitFor(() => {
                        const list = document.querySelector('#list');
                        return Boolean(
                            list && (
                                list.querySelector('.list-group-item') ||
                                list.querySelector('.alert-danger')
                            )
                        );
                    }, 45000, 'The directory page did not finish rendering its file list.');

                    const list = document.querySelector('#list');
                    const errorBox = list.querySelector('.alert-danger');
                    if (errorBox && !list.querySelector('.list-group-item')) {
                        throw new Error((errorBox.innerText || errorBox.textContent || 'The directory site returned an error.').trim());
                    }

                    const jq = window.jQuery;
                    if (!jq) throw new Error('The directory page did not load its required JavaScript library.');

                    let renderedPages = 1;
                    while (true) {
                        const wrapped = jq(list);
                        const nextToken = wrapped.data('nextPageToken');
                        if (nextToken === null || typeof nextToken === 'undefined' || nextToken === '') break;
                        if (renderedPages >= 200) {
                            throw new Error('The directory contains more than 200 rendered listing pages.');
                        }

                        const currentPage = Number(wrapped.data('curPageIndex') ?? 0);
                        window.scrollTo(0, document.body.scrollHeight);
                        window.dispatchEvent(new Event('scroll'));

                        await waitFor(() => {
                            const currentList = document.querySelector('#list');
                            if (!currentList || !window.jQuery) return false;
                            const current = window.jQuery(currentList);
                            const next = current.data('nextPageToken');
                            return Number(current.data('curPageIndex') ?? 0) > currentPage ||
                                next === null || typeof next === 'undefined' || next === '';
                        }, 20000, 'Bhadoo stopped responding while loading the next directory page.');

                        await waitFor(
                            () => !document.querySelector('#spinner'),
                            20000,
                            'Bhadoo did not finish loading the next directory page.'
                        );
                        renderedPages += 1;
                    }

                    window.__storeLimitlessBhadooResult = JSON.stringify({
                        url: location.href,
                        title: document.title || '',
                        html: document.documentElement.outerHTML || '',
                        pages: renderedPages
                    });
                } catch (error) {
                    window.__storeLimitlessBhadooResult = JSON.stringify({
                        url: location.href,
                        title: document.title || '',
                        error: String(error && error.message ? error.message : error)
                    });
                }
            })();
        """.trimIndent()
    }
}
