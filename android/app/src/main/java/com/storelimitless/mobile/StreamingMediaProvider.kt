package com.storelimitless.mobile

import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.database.MatrixCursor
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.ParcelFileDescriptor
import android.os.ProxyFileDescriptorCallback
import android.os.storage.StorageManager
import android.provider.OpenableColumns
import android.system.ErrnoException
import android.system.OsConstants
import androidx.annotation.RequiresApi
import java.io.FileNotFoundException
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.util.LinkedHashMap
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap

/**
 * Read-only virtual media files. Android grants the chosen player access to
 * one opaque content URI; the backend capability stays inside StoreLimitless.
 */
class StreamingMediaProvider : ContentProvider() {
    private data class Source(val url: Uri, val name: String, val mime: String,
                              val length: Long, val etag: String?, val created: Long)
    companion object {
        private const val BLOCK = 1024 * 1024
        private const val CACHE_BLOCKS = 8
        private const val MAX_ENTRIES = 64
        private const val TTL = 24L * 60 * 60 * 1000
        private val sources = ConcurrentHashMap<String, Source>()

        private fun connection(uri: Uri): HttpURLConnection =
            (URL(uri.toString()).openConnection() as HttpURLConnection).apply {
                instanceFollowRedirects = false
                connectTimeout = 15_000
                readTimeout = 60_000
                useCaches = false
                setRequestProperty("Accept-Encoding", "identity")
            }

        /** Validate an actual one-byte range, not just a HEAD advertisement. */
        internal fun prepare(context: Context, uri: Uri, name: String, mime: String): Uri {
            val probe = connection(uri)
            val source: Source
            try {
                probe.setRequestProperty("Range", "bytes=0-0")
                if (probe.responseCode != 206) throw IOException("Media range unavailable")
                val match = Regex("bytes 0-0/([0-9]+)", RegexOption.IGNORE_CASE)
                    .matchEntire(probe.getHeaderField("Content-Range").orEmpty())
                    ?: throw IOException("Invalid media range")
                val length = match.groupValues[1].toLong()
                if (length <= 0) throw IOException("Empty media")
                probe.inputStream.use { input ->
                    if (input.read() == -1 || input.read() != -1) throw IOException("Invalid media probe")
                }
                source = Source(uri, name, mime, length, probe.getHeaderField("ETag"), System.currentTimeMillis())
            } finally { probe.disconnect() }
            val id = UUID.randomUUID().toString()
            synchronized(sources) {
                val now = System.currentTimeMillis()
                sources.entries.removeAll { now - it.value.created > TTL }
                while (sources.size >= MAX_ENTRIES) {
                    val oldest = sources.entries.minByOrNull { it.value.created } ?: break
                    sources.remove(oldest.key)
                }
                sources[id] = source
            }
            return Uri.Builder().scheme("content").authority(context.packageName + ".streamingmedia")
                .appendPath(id).appendPath(name).build()
        }

        private fun readBlock(source: Source, start: Long): ByteArray {
            val end = start + minOf(BLOCK.toLong(), source.length - start) - 1
            val size = (end - start + 1).toInt()
            repeat(3) { attempt ->
                val request = connection(source.url)
                try {
                    request.setRequestProperty("Range", "bytes=$start-$end")
                    source.etag?.let { request.setRequestProperty("If-Range", it) }
                    val status = request.responseCode
                    if (status == 401 || status == 403 || status == 404 || status == 416)
                        throw FileNotFoundException("Media link is no longer available")
                    if (status != 206) throw IOException("Media range HTTP $status")
                    val expected = "bytes $start-$end/${source.length}"
                    if (!expected.equals(request.getHeaderField("Content-Range"), ignoreCase = true))
                        throw FileNotFoundException("Media changed or returned an invalid range")
                    if (source.etag != null && request.getHeaderField("ETag") != source.etag)
                        throw FileNotFoundException("Media changed")
                    val bytes = ByteArray(size)
                    request.inputStream.use { input ->
                        var received = 0
                        while (received < size) {
                            val n = input.read(bytes, received, size - received)
                            if (n < 0) throw IOException("Incomplete media range")
                            received += n
                        }
                        if (input.read() != -1) throw IOException("Unexpected media range length")
                    }
                    return bytes
                } catch (error: FileNotFoundException) { throw error }
                catch (error: IOException) {
                    if (attempt == 2) throw error
                    Thread.sleep(500L * (attempt + 1))
                } finally { request.disconnect() }
            }
            throw IOException("Media range unavailable")
        }
    }

    private fun source(uri: Uri): Source {
        val segments = uri.pathSegments
        if (segments.size != 2) throw FileNotFoundException("Invalid media URI")
        val value = sources[segments[0]] ?: throw FileNotFoundException("Media link expired; reopen from StoreLimitless")
        if (segments[1] != value.name || System.currentTimeMillis() - value.created > TTL)
            throw FileNotFoundException("Media link expired")
        return value
    }

    override fun onCreate() = true
    override fun getType(uri: Uri): String? = try { source(uri).mime } catch (_: FileNotFoundException) { null }
    override fun query(uri: Uri, projection: Array<out String>?, selection: String?, selectionArgs: Array<out String>?, sortOrder: String?): Cursor {
        val item = source(uri)
        val columns = projection?.map { it }?.toTypedArray() ?: arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE)
        return MatrixCursor(columns).apply {
            addRow(columns.map { when (it) {
                OpenableColumns.DISPLAY_NAME -> item.name
                OpenableColumns.SIZE -> item.length
                else -> null
            } })
        }
    }

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        if (mode != "r" || Build.VERSION.SDK_INT < Build.VERSION_CODES.O)
            throw FileNotFoundException("Media is read-only and requires Android 8 or later")
        return openProxy(source(uri))
    }

    @RequiresApi(Build.VERSION_CODES.O)
    private fun openProxy(item: Source): ParcelFileDescriptor {
        val storage = context?.getSystemService(StorageManager::class.java)
            ?: throw FileNotFoundException("Storage service unavailable")
        val thread = HandlerThread("StoreLimitless-media-range").apply { start() }
        val blocks = object : LinkedHashMap<Long, ByteArray>(CACHE_BLOCKS, 0.75f, true) {
            override fun removeEldestEntry(eldest: MutableMap.MutableEntry<Long, ByteArray>?): Boolean = size > CACHE_BLOCKS
        }
        try {
            return storage.openProxyFileDescriptor(ParcelFileDescriptor.MODE_READ_ONLY,
                object : ProxyFileDescriptorCallback() {
                    override fun onGetSize(): Long = item.length
                    override fun onRead(offset: Long, size: Int, data: ByteArray): Int {
                        if (offset < 0 || size < 0 || size > data.size) throw ErrnoException("read", OsConstants.EINVAL)
                        if (offset >= item.length || size == 0) return 0
                        val wanted = minOf(size.toLong(), item.length - offset).toInt()
                        var copied = 0
                        try {
                            while (copied < wanted) {
                                val position = offset + copied
                                val start = position / BLOCK * BLOCK
                                val block = blocks[start] ?: readBlock(item, start).also { blocks[start] = it }
                                val within = (position - start).toInt()
                                val count = minOf(wanted - copied, block.size - within)
                                if (count <= 0) throw IOException("Invalid media block")
                                System.arraycopy(block, within, data, copied, count)
                                copied += count
                            }
                            return copied
                        } catch (_: Exception) {
                            if (copied > 0) return copied
                            throw ErrnoException("read", OsConstants.EIO)
                        }
                    }
                    override fun onRelease() { blocks.clear(); thread.quitSafely() }
                }, Handler(thread.looper))
        } catch (error: Exception) {
            thread.quitSafely()
            throw FileNotFoundException("Could not open virtual media file").apply { initCause(error) }
        }
    }
    override fun insert(uri: Uri, values: ContentValues?): Uri? = throw UnsupportedOperationException("Read only")
    override fun update(uri: Uri, values: ContentValues?, selection: String?, selectionArgs: Array<out String>?): Int = throw UnsupportedOperationException("Read only")
    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?): Int = throw UnsupportedOperationException("Read only")
}
