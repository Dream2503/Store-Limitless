package com.storelimitless.mobile

import android.content.Context
import android.util.Log
import com.chaquo.python.AndroidPlatform
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import org.json.JSONObject

/**
 * One process-wide entry point shared by the Activity and Android transfer JobService.
 * The local API is not tied to the WebView Activity lifecycle.
 */
internal object EmbeddedPythonRuntime {
    private const val TAG = "StoreLimitlessPython"
    private var module: PyObject? = null

    @Synchronized
    fun start(context: Context, appOrigin: String = "https://appassets.androidplatform.net"): PyObject {
        val config: JSONObject = EncryptedConfigStore.load(context)
            ?: throw IllegalStateException("StoreLimitless has not been configured")

        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(context.applicationContext))
        }

        val pythonModule = module ?: Python.getInstance().getModule("mobile_runtime").also {
            module = it
        }
        val result = pythonModule.callAttr(
            "start",
            context.applicationContext.filesDir.absolutePath,
            appOrigin,
            config.toString()
        )
        Log.i(TAG, "Embedded runtime start requested: $result")
        return pythonModule
    }

    @Synchronized
    fun statusText(context: Context): String {
        return start(context).callAttr("status_text").toString()
    }

    @Synchronized
    fun stop() {
        try {
            module?.callAttr("stop")
        } catch (error: Exception) {
            Log.w(TAG, "Embedded runtime shutdown failed", error)
        }
    }
}
