package com.storelimitless.mobile

import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ComponentName
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.webkit.MimeTypeMap
import androidx.core.content.FileProvider
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.util.UUID
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/** Native app handoff via one read-granted content URI, or a signed media URL. */
internal object ExternalFileOpener {
    private val executor = Executors.newFixedThreadPool(2)
    private fun message(activity: Activity, text: String) {
        activity.runOnUiThread {
            if (!activity.isFinishing && !activity.isDestroyed)
                android.widget.Toast.makeText(activity, text, android.widget.Toast.LENGTH_LONG).show()
        }
    }
    private fun safeName(value: String): String {
        val clean = value.substringAfterLast('/').substringAfterLast('\\')
            .map { if (it.code < 32 || it.code == 127) '_' else it }.joinToString("").trim().take(200)
        return clean.takeUnless { it.isBlank() || it == "." || it == ".." } ?: "file"
    }
    private fun mime(name: String, fallback: String): String {
        val ext = name.substringAfterLast('.', "").lowercase(Locale.ROOT)
        return when (ext) {
            "docx" -> "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            "pptx" -> "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            "xlsx" -> "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            "pdf" -> "application/pdf"
            "mkv" -> "video/x-matroska"
            "m4v" -> "video/mp4"
            "mov" -> "video/quicktime"
            "mka" -> "audio/x-matroska"
            "eac3" -> "audio/eac3"
            else -> MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext)
                ?: fallback.substringBefore(';').takeIf { it in listOf("video/*", "audio/*") || Regex("[a-zA-Z0-9.+_-]+/[a-zA-Z0-9.+_-]+").matches(it) }
                ?: "application/octet-stream"
        }
    }
    fun open(activity: Activity, streamUrl: String, filename: String, mimeType: String, streamMedia: Boolean) {
        executor.execute {
            val uri = Uri.parse(streamUrl)
            if (!BackendSelection.refreshStreamOrigin(activity, uri) ||
                uri.pathSegments.size != 3 || uri.pathSegments[0] != "public" || uri.pathSegments[1] != "stream") {
                message(activity, "This file link cannot be opened outside StoreLimitless.")
                return@execute
            }
            val name = safeName(filename)
            val type = mime(name, mimeType)
            if (streamMedia && (type.startsWith("video/") || type.startsWith("audio/"))) {
                // VLC and other local-file players can seek a proxy descriptor
                // without relying on their HTTP client or exposing the signed URL.
                val direct = uri.buildUpon().appendQueryParameter("external", "1").build()
                val mediaUri = try {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        StreamingMediaProvider.prepare(activity, direct, name, type)
                    } else {
                        uri.buildUpon().appendPath(name).appendQueryParameter("external", "1").build()
                    }
                } catch (error: Exception) {
                    message(activity, "Could not connect to the video stream. Check that the backend is running and try again.")
                    return@execute
                }
                activity.runOnUiThread {
                    if (activity.isFinishing || activity.isDestroyed) return@runOnUiThread
                    try {
                        val intent = Intent(Intent.ACTION_VIEW).setDataAndType(mediaUri, type).apply {
                            putExtra(Intent.EXTRA_TITLE, name)
                            putExtra("title", name)
                            if (mediaUri.scheme == "content") {
                                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                                clipData = ClipData.newRawUri(name, mediaUri)
                            }
                        }
                        showAppChooser(activity, intent, name, onSelected = { selected ->
                            val app = selected.activityInfo
                            try {
                                activity.startActivity(Intent(intent).setComponent(ComponentName(app.packageName, app.name)))
                            } catch (_: Exception) {
                                message(activity, "The selected app could not open this file.")
                            }
                        })
                    } catch (_: Exception) { message(activity, "No compatible streaming player was found.") }
                }
                return@execute
            }
            var temporary: File? = null
            try {
                val root = File(activity.cacheDir, "open-with").apply { mkdirs() }
                val cutoff = System.currentTimeMillis() - 24L * 60 * 60 * 1000
                root.listFiles()?.filter { it.lastModified() < cutoff }?.forEach { it.deleteRecursively() }
                val dir = File(root, UUID.randomUUID().toString()).apply { mkdirs() }
                temporary = dir
                val file = File(dir, name)
                check(file.createNewFile())
                val contentUri = FileProvider.getUriForFile(activity, activity.packageName + ".fileprovider", file)
                val intent = Intent(Intent.ACTION_VIEW).setDataAndType(contentUri, type).apply {
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    clipData = ClipData.newRawUri(name, contentUri)
                }
                activity.runOnUiThread {
                    if (activity.isFinishing || activity.isDestroyed) { dir.deleteRecursively(); return@runOnUiThread }
                    showAppChooser(
                        activity,
                        intent,
                        name,
                        onSelected = { selected ->
                            val app = selected.activityInfo
                            downloadAndOpen(
                                activity,
                                uri,
                                dir,
                                file,
                                Intent(intent).setComponent(ComponentName(app.packageName, app.name))
                            )
                        },
                        onCancelled = { dir.deleteRecursively() }
                    )
                }
            } catch (_: Exception) { temporary?.deleteRecursively(); message(activity, "Could not prepare this file.") }
        }
    }
    private fun showAppChooser(
        activity: Activity,
        intent: Intent,
        filename: String,
        onSelected: (android.content.pm.ResolveInfo) -> Unit,
        onCancelled: () -> Unit = {}
    ) {
        val packageManager = activity.packageManager
        val apps = runCatching {
            packageManager.queryIntentActivities(intent, android.content.pm.PackageManager.MATCH_DEFAULT_ONLY)
                .filter { it.activityInfo.packageName != activity.packageName }
                .distinctBy { it.activityInfo.packageName + "/" + it.activityInfo.name }
                .sortedWith(
                    compareBy<android.content.pm.ResolveInfo> {
                        it.loadLabel(packageManager).toString().lowercase(Locale.ROOT)
                    }.thenBy { it.activityInfo.packageName.lowercase(Locale.ROOT) }
                )
        }.getOrDefault(emptyList())

        if (apps.isEmpty()) {
            onCancelled()
            message(activity, "No installed app supports this file type.")
            return
        }

        ExternalAppChooserDialog(activity, filename, apps, onSelected, onCancelled).show()
    }

    private fun downloadAndOpen(activity: Activity, uri: Uri, dir: File, file: File, intent: Intent) {
        val cancelled = AtomicBoolean(false)
        val current = AtomicReference<HttpURLConnection?>()
        val dialog = AlertDialog.Builder(activity).setTitle("Preparing file")
            .setMessage("Downloading a temporary copy…")
            .setNegativeButton("Cancel") { _, _ -> cancelled.set(true); current.get()?.disconnect() }
            .setOnCancelListener { cancelled.set(true); current.get()?.disconnect() }.create()
        dialog.show()
        executor.execute {
            var success = false
            try {
                if (cancelled.get()) return@execute
                val url = uri.buildUpon().encodedPath(uri.encodedPath!!.replaceFirst("/public/stream/", "/public/download/")).clearQuery().build().toString()
                val connection = URL(url).openConnection() as HttpURLConnection
                current.set(connection)
                try {
                    connection.instanceFollowRedirects = false
                    connection.connectTimeout = 20_000
                    connection.readTimeout = 120_000
                    connection.useCaches = false
                    connection.setRequestProperty("Accept-Encoding", "identity")
                    require(connection.responseCode == 200)
                    val length = connection.contentLengthLong
                    require(length < 0 || length <= dir.usableSpace) { "Not enough free space." }
                    var received = 0L
                    var lastUpdate = 0L
                    connection.inputStream.use { input ->
                        file.outputStream().buffered().use { output ->
                            val buffer = ByteArray(256 * 1024)
                            while (!cancelled.get()) {
                                val n = input.read(buffer)
                                if (n < 0) break
                                output.write(buffer, 0, n)
                                received += n
                                val now = System.currentTimeMillis()
                                if (now-lastUpdate >= 500) {
                                    val label = if (length > 0) "${(100.0*received/length).toInt().coerceIn(0,100)}%" else "${received/1024} KiB"
                                    activity.runOnUiThread { if (dialog.isShowing) dialog.setMessage("Preparing ${file.name}: $label") }
                                    lastUpdate=now
                                }
                            }
                        }
                    }
                    require(!cancelled.get() && (length < 0 || received == length))
                    success = true
                } finally { connection.disconnect(); current.set(null) }
            } catch (_: Exception) {
                if (!cancelled.get()) message(activity, "Could not prepare the file. Check the connection and free space.")
            } finally {
                if (!success || cancelled.get()) dir.deleteRecursively()
                val ready = success && !cancelled.get()
                activity.runOnUiThread {
                    if (dialog.isShowing) dialog.dismiss()
                    if (!ready) return@runOnUiThread
                    if (activity.isFinishing || activity.isDestroyed) { dir.deleteRecursively(); return@runOnUiThread }
                    try { activity.startActivity(intent) }
                    catch (_: Exception) { dir.deleteRecursively(); message(activity, "The selected app could not open this file.") }
                }
            }
        }
    }
}
