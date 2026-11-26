package com.storelimitless.mobile

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.net.Uri
import android.util.Log
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.text.Normalizer
import java.util.concurrent.Executors

/**
 * Streams a private StoreLimitless file from the embedded API into Android's
 * public Downloads collection. The WebView never has to handle the file bytes.
 */
internal object MobileFileDownloader {
    private const val TAG = "StoreLimitlessDownload"
    private const val CHANNEL_ID = "storelimitless-file-downloads"
    private const val PROGRESS_NOTIFICATION_ID = 44026
    private const val RESULT_NOTIFICATION_ID = 44027
    private val executor = Executors.newFixedThreadPool(2)

    private class DownloadDestination(
        val output: OutputStream,
        val openIntent: Intent,
        private val publish: () -> Unit,
        private val remove: () -> Unit,
    ) {
        fun commit() = publish()
        fun discard() = remove()
    }

    fun download(context: Context, fileId: Long, filename: String, accessToken: String) {
        val app = context.applicationContext
        val apiBase = BackendSelection.apiBase
        executor.execute {
            try {
                require(fileId > 0) { "Invalid file ID." }
                require(accessToken.isNotBlank()) { "Your login session is missing. Sign in again." }
                val safeName = safeFilename(filename, fileId)
                showProgress(app, "Preparing $safeName", "Connecting to StoreLimitless", 0, true)
                val downloadToken = requestDownloadToken(apiBase, fileId, accessToken)
                downloadStream(app, safeName, URL("$apiBase/public/download/$downloadToken"))
            } catch (error: Exception) {
                Log.e(TAG, "File download failed: ${error.message}", error)
                showFailed(app, error.message ?: "Could not download the file.")
            }
        }
    }

    /**
     * Create a session-bound ZIP URL natively, then stream the archive into Downloads.
     * This avoids WebView CORS/fetch failures for multi-file and folder downloads.
     */
    fun downloadZip(
        context: Context,
        fileIdsJson: String,
        folderIdsJson: String,
        filename: String,
        accessToken: String
    ) {
        val app = context.applicationContext
        val apiBase = BackendSelection.apiBase
        executor.execute {
            try {
                require(accessToken.isNotBlank()) { "Your login session is missing. Sign in again." }
                val archiveName = safeZipFilename(filename)
                showProgress(app, "Preparing $archiveName", "Building your ZIP archive", 0, true)
                val fileIds = parsePositiveIds(fileIdsJson, "file")
                val folderIds = parsePositiveIds(folderIdsJson, "folder")
                val selectedCount = fileIds.size + folderIds.size
                require(selectedCount in 1..500) { "Select between 1 and 500 files or folders." }
                require(folderIds.isNotEmpty() || fileIds.size >= 2) {
                    "Select a folder or at least two files to download as a ZIP."
                }

                val zipToken = requestZipDownloadToken(apiBase, fileIds, folderIds, accessToken)
                val encodedName = java.net.URLEncoder.encode(archiveName, "UTF-8")
                val zipUrl = URL("$apiBase/public/download-zip/$zipToken?filename=$encodedName")
                downloadStream(app, archiveName, zipUrl)
            } catch (error: Exception) {
                Log.e(TAG, "ZIP download failed: ${error.message}", error)
                showFailed(app, error.message ?: "Could not download the ZIP archive.")
            }
        }
    }

    private fun downloadStream(context: Context, filename: String, url: URL) {
        var destination: DownloadDestination? = null
        var connection: HttpURLConnection? = null
        try {
            val downloadConnection = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 20_000
                // Multi-part files and virtual ZIPs can stall briefly while storage responds.
                readTimeout = 0
                useCaches = false
                setRequestProperty("Accept-Encoding", "identity")
                setRequestProperty("Cache-Control", "no-store")
            }
            connection = downloadConnection

            val responseCode = downloadConnection.responseCode
            if (responseCode !in 200..299) {
                throw IOExceptionWithResponse(responseMessage(downloadConnection, responseCode))
            }

            val totalBytes = downloadConnection.contentLengthLong
            val mimeType = if (filename.endsWith(".zip", ignoreCase = true)) {
                "application/zip"
            } else {
                downloadConnection.contentType?.substringBefore(';')?.trim()
                    ?.takeIf { it.isNotBlank() } ?: "application/octet-stream"
            }
            val currentDestination = createDestination(context, filename, mimeType)
            destination = currentDestination

            var downloaded = 0L
            var lastPercent = -1
            var lastUpdate = 0L
            downloadConnection.inputStream.buffered().use { input ->
                currentDestination.output.buffered().use { output ->
                    val buffer = ByteArray(DEFAULT_BUFFER_SIZE * 8)
                    while (true) {
                        val count = input.read(buffer)
                        if (count < 0) break
                        if (count == 0) continue
                        output.write(buffer, 0, count)
                        downloaded += count

                        val percent = if (totalBytes > 0L) {
                            ((downloaded * 100L) / totalBytes).toInt().coerceIn(0, 100)
                        } else {
                            -1
                        }
                        val now = System.currentTimeMillis()
                        if (percent != lastPercent || now - lastUpdate >= 750L) {
                            val detail = if (totalBytes > 0L) {
                                "${formatBytes(downloaded)} of ${formatBytes(totalBytes)} • $percent%"
                            } else {
                                "${formatBytes(downloaded)} downloaded"
                            }
                            showProgress(context, "Downloading $filename", detail, percent.coerceAtLeast(0), totalBytes <= 0L)
                            lastPercent = percent
                            lastUpdate = now
                        }
                    }
                    output.flush()
                }
            }

            if (totalBytes > 0L && downloaded != totalBytes) {
                throw IllegalStateException(
                    "The download was incomplete (${formatBytes(downloaded)} of ${formatBytes(totalBytes)})."
                )
            }

            currentDestination.commit()
            destination = null
            showFinished(context, filename, downloaded, currentDestination.openIntent)
            Log.i(TAG, "Saved $filename to Downloads (${downloaded} bytes)")
        } catch (error: Exception) {
            destination?.discard()
            Log.e(TAG, "Download stream failed for $filename: ${error.message}", error)
            showFailed(context, error.message ?: "Could not download the file.")
        } finally {
            connection?.disconnect()
        }
    }

    private fun parsePositiveIds(json: String, label: String): List<Long> {
        val values = org.json.JSONArray(json)
        val result = ArrayList<Long>(values.length())
        for (index in 0 until values.length()) {
            val value = values.optString(index).toLongOrNull() ?: -1L
            require(value > 0L) { "The selected $label list contains an invalid ID." }
            if (value !in result) result += value
        }
        return result
    }

    private fun safeZipFilename(value: String): String {
        val normalized = safeFilename(value, 0L)
        return if (normalized.endsWith(".zip", ignoreCase = true)) {
            normalized.take(180)
        } else {
            "${normalized.take(176)}.zip"
        }
    }

    private fun requestDownloadToken(apiBase: String, fileId: Long, accessToken: String): String {
        val connection = (URL("$apiBase/auth/file/$fileId/download-link").openConnection() as HttpURLConnection)
        try {
            connection.requestMethod = "POST"
            connection.connectTimeout = 20_000
            connection.readTimeout = 20_000
            connection.useCaches = false
            connection.setRequestProperty("Authorization", "Bearer $accessToken")
            connection.setRequestProperty("Accept", "application/json")

            val status = connection.responseCode
            val body = readResponseBody(connection, status)
            if (status !in 200..299) {
                val detail = runCatching { JSONObject(body).optString("detail") }.getOrNull()
                throw IOExceptionWithResponse(detail?.takeIf { it.isNotBlank() } ?: "Could not prepare the download (HTTP $status).")
            }

            val token = JSONObject(body).optString("public_token")
            if (token.isBlank()) throw IOExceptionWithResponse("The server did not return a download token.")
            return token
        } finally {
            connection.disconnect()
        }
    }

    private fun requestZipDownloadToken(
        apiBase: String,
        fileIds: List<Long>,
        folderIds: List<Long>,
        accessToken: String
    ): String {
        val connection = (URL("$apiBase/auth/files/zip-link").openConnection() as HttpURLConnection)
        try {
            connection.requestMethod = "POST"
            connection.connectTimeout = 20_000
            // Creating a ZIP token may validate many selected files and folders.
            connection.readTimeout = 0
            connection.useCaches = false
            connection.doOutput = true
            connection.setRequestProperty("Authorization", "Bearer $accessToken")
            connection.setRequestProperty("Accept", "application/json")
            connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")

            val payload = JSONObject()
                .put("file_ids", org.json.JSONArray(fileIds))
                .put("folder_ids", org.json.JSONArray(folderIds))
                .toString()
                .toByteArray(Charsets.UTF_8)
            connection.setFixedLengthStreamingMode(payload.size)
            connection.outputStream.use { it.write(payload) }

            val status = connection.responseCode
            val body = readResponseBody(connection, status)
            if (status !in 200..299) {
                val detail = runCatching { JSONObject(body).optString("detail") }.getOrNull()
                throw IOExceptionWithResponse(
                    detail?.takeIf { it.isNotBlank() } ?: "Could not prepare the ZIP download (HTTP $status)."
                )
            }

            val token = JSONObject(body).optString("public_token")
            if (token.isBlank()) throw IOExceptionWithResponse("The server did not return a ZIP download token.")
            return token
        } finally {
            connection.disconnect()
        }
    }

    private fun readResponseBody(connection: HttpURLConnection, status: Int): String {
        val stream = if (status in 200..299) connection.inputStream else connection.errorStream
        return stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
    }

    private fun responseMessage(connection: HttpURLConnection, status: Int): String {
        val body = runCatching { readResponseBody(connection, status) }.getOrDefault("")
        val detail = runCatching { JSONObject(body).optString("detail") }.getOrNull()
        return detail?.takeIf { it.isNotBlank() } ?: "The file server returned HTTP $status."
    }

    private fun createDestination(context: Context, filename: String, mimeType: String): DownloadDestination {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val values = ContentValues().apply {
                put(MediaStore.MediaColumns.DISPLAY_NAME, filename)
                put(MediaStore.MediaColumns.MIME_TYPE, mimeType)
                put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
                put(MediaStore.MediaColumns.IS_PENDING, 1)
            }
            val uri = context.contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: throw IllegalStateException("Android could not create a file in the Downloads folder.")
            val output = context.contentResolver.openOutputStream(uri, "w")
                ?: run {
                    context.contentResolver.delete(uri, null, null)
                    throw IllegalStateException("Android could not open the new Downloads file.")
                }
            return DownloadDestination(
                output = output,
                openIntent = Intent(Intent.ACTION_VIEW).apply {
                    setDataAndType(uri, mimeType)
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                },
                publish = {
                    val completed = ContentValues().apply { put(MediaStore.MediaColumns.IS_PENDING, 0) }
                    context.contentResolver.update(uri, completed, null, null)
                    Unit
                },
                remove = { context.contentResolver.delete(uri, null, null); Unit },
            )
        }

        @Suppress("DEPRECATION")
        val downloadsDirectory = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
        if (!downloadsDirectory.exists() && !downloadsDirectory.mkdirs()) {
            throw IllegalStateException("Could not create the Downloads folder.")
        }
        val target = nextAvailableFile(downloadsDirectory, filename)
        return DownloadDestination(
            output = FileOutputStream(target),
            openIntent = Intent(android.app.DownloadManager.ACTION_VIEW_DOWNLOADS),
            publish = { Unit },
            remove = { target.delete(); Unit },
        )
    }

    private fun nextAvailableFile(directory: File, filename: String): File {
        val original = File(directory, filename)
        if (!original.exists()) return original
        val dot = filename.lastIndexOf('.')
        val stem = if (dot > 0) filename.substring(0, dot) else filename
        val extension = if (dot > 0) filename.substring(dot) else ""
        var index = 1
        while (true) {
            val candidate = File(directory, "$stem ($index)$extension")
            if (!candidate.exists()) return candidate
            index++
        }
    }

    private fun safeFilename(value: String, fileId: Long): String {
        val normalized = Normalizer.normalize(value.trim(), Normalizer.Form.NFC)
            .substringAfterLast('/')
            .substringAfterLast('\\')
            .replace(Regex("[\\u0000-\\u001f\\u007f<>:\"|?*]"), "_")
            .trim(' ', '.')
            .take(180)
        return normalized.ifBlank { "StoreLimitless-$fileId" }
    }

    private fun formatBytes(value: Long): String {
        if (value < 1024L) return "$value B"
        val units = arrayOf("KB", "MB", "GB", "TB")
        var amount = value.toDouble()
        var index = -1
        do {
            amount /= 1024.0
            index++
        } while (amount >= 1024.0 && index < units.lastIndex)
        return String.format(java.util.Locale.US, "%.1f %s", amount, units[index])
    }

    private fun createChannel(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        if (manager.getNotificationChannel(CHANNEL_ID) == null) {
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL_ID, "File downloads", NotificationManager.IMPORTANCE_LOW).apply {
                    description = "Progress and completion notifications for files saved to Downloads"
                }
            )
        }
    }

    private fun notificationBuilder(context: Context): Notification.Builder {
        val launchIntent = context.packageManager.getLaunchIntentForPackage(context.packageName)
        val pendingIntent = launchIntent?.let {
            PendingIntent.getActivity(
                context, 44027, it,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
        }
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(context, CHANNEL_ID)
        } else {
            Notification.Builder(context)
        }
        return builder
            .setSmallIcon(android.R.drawable.stat_sys_download)
            .setColor(Color.rgb(45, 190, 125))
            .setContentIntent(pendingIntent)
    }

    private fun showProgress(context: Context, title: String, detail: String, percent: Int, indeterminate: Boolean) {
        createChannel(context)
        val notification = notificationBuilder(context)
            .setContentTitle(title.take(80))
            .setContentText(detail.take(140))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setCategory(Notification.CATEGORY_PROGRESS)
            .setProgress(100, percent.coerceIn(0, 100), indeterminate)
            .build()
        context.getSystemService(NotificationManager::class.java)?.notify(PROGRESS_NOTIFICATION_ID, notification)
    }

    private fun showFinished(context: Context, filename: String, bytes: Long, openIntent: Intent) {
        createChannel(context)
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        manager.cancel(PROGRESS_NOTIFICATION_ID)
        val openPendingIntent = PendingIntent.getActivity(
            context,
            RESULT_NOTIFICATION_ID,
            openIntent.apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            },
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val notification = notificationBuilder(context)
            .setContentTitle("Download complete")
            .setContentText("$filename • Saved to Downloads (${formatBytes(bytes)})".take(140))
            .setContentIntent(openPendingIntent)
            .setAutoCancel(true)
            .setOngoing(false)
            .setCategory(Notification.CATEGORY_STATUS)
            .build()
        manager.notify(RESULT_NOTIFICATION_ID, notification)
    }

    private fun showFailed(context: Context, message: String) {
        createChannel(context)
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        manager.cancel(PROGRESS_NOTIFICATION_ID)
        val notification = notificationBuilder(context)
            .setContentTitle("Download failed")
            .setContentText(message.take(140))
            .setAutoCancel(true)
            .setOngoing(false)
            .setCategory(Notification.CATEGORY_ERROR)
            .build()
        manager.notify(RESULT_NOTIFICATION_ID, notification)
    }

    private class IOExceptionWithResponse(message: String) : Exception(message)
}
