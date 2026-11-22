package com.storelimitless.mobile

import android.content.Context
import android.util.Log
import com.chaquo.python.android.AndroidPlatform
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream

/**
 * Owns the in-process CPython runtime and the two loopback servers.
 * The runtime is process-wide so Activity recreation does not restart FastAPI.
 */
internal object EmbeddedPythonRuntime {
    private const val TAG = "StoreLimitlessPython"
    private const val FRONTEND_DIR = "frontend-dist"
    @Volatile private var module: PyObject? = null

    @Synchronized
    fun start(context: Context): PyObject {
        val app = context.applicationContext
        val config: JSONObject = try {
            app.assets.open("mobile-env.json").bufferedReader(Charsets.UTF_8).use { reader ->
                JSONObject(reader.readText())
            }
        } catch (error: Exception) {
            throw IllegalStateException(
                "Android environment values were not bundled. Run 'python3 android/build_android.py' after configuring core/utils/env.py.",
                error
            )
        }

        installFrontendAssets(app)

        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(app))
        }

        val pythonModule = module ?: Python.getInstance().getModule("mobile_runtime").also {
            module = it
        }
        // Android exposes this app-owned directory in the shared
        // Phone storage/Android/media/<package> location. It is visible in
        // file managers without broad storage permissions.
        val publicMediaRoot = app.externalMediaDirs
            .firstOrNull { it != null }
            ?.let { File(it, "logs") }
            ?.takeIf { directory ->
                runCatching { directory.mkdirs() || directory.isDirectory }.getOrDefault(false)
            }
        val logsDirectory = publicMediaRoot ?: File(app.filesDir, "logs").apply {
            check(mkdirs() || isDirectory) { "Could not create the app logs directory." }
        }

        val result = pythonModule.callAttr(
            "start",
            app.filesDir.absolutePath,
            File(app.filesDir, FRONTEND_DIR).absolutePath,
            config.toString(),
            logsDirectory.absolutePath
        )
        Log.i(TAG, "Embedded localhost server start requested: $result")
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
            Log.w(TAG, "Local server shutdown request failed", error)
        }
    }

    private fun installFrontendAssets(context: Context) {
        val destination = File(context.filesDir, FRONTEND_DIR)
        val indexFile = File(destination, "index.html")
        val versionMarker = File(destination, ".storelimitless-version")
        val installedVersion = runCatching {
            context.packageManager.getPackageInfo(context.packageName, 0).versionName.orEmpty()
        }.getOrDefault("unknown")

        if (
            indexFile.isFile &&
            indexFile.length() > 0 &&
            versionMarker.isFile &&
            versionMarker.readText() == installedVersion
        ) {
            return
        }

        destination.deleteRecursively()
        check(destination.mkdirs() || destination.isDirectory) {
            "Could not create app-private frontend directory."
        }

        fun copyAsset(source: String, target: File) {
            val children = context.assets.list(source).orEmpty()
            if (children.isNotEmpty()) {
                check(target.mkdirs() || target.isDirectory)
                children.forEach { child ->
                    val childSource = if (source.isEmpty()) child else "$source/$child"
                    copyAsset(childSource, File(target, child))
                }
            } else {
                target.parentFile?.mkdirs()
                context.assets.open(source).use { input ->
                    FileOutputStream(target).use { output -> input.copyTo(output) }
                }
            }
        }

        val rootAssets = context.assets.list("").orEmpty()
        check(rootAssets.isNotEmpty()) { "The APK does not contain the bundled React frontend." }
        rootAssets.forEach { name -> copyAsset(name, File(destination, name)) }
        check(indexFile.isFile && indexFile.length() > 0) {
            "The bundled React frontend is missing index.html."
        }
        versionMarker.writeText(installedVersion)
    }
}
