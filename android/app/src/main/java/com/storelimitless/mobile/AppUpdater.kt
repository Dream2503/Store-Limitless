package com.storelimitless.mobile

import android.content.Context
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import org.json.JSONObject
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.util.Locale
import java.util.concurrent.Executors

internal data class AppUpdate(
    val apkFile: File,
    val versionName: String,
    val versionCode: Long,
    val assetUpdatedAt: String,
    val releasePageUrl: String
)

internal sealed class AppUpdateCheckResult {
    data class Available(val update: AppUpdate) : AppUpdateCheckResult()
    data object UpToDate : AppUpdateCheckResult()
    data object NoReleaseAsset : AppUpdateCheckResult()
    data class Failed(val reason: String) : AppUpdateCheckResult()
}

/**
 * Checks the one configured GitHub release and downloads its StoreLimitless.apk
 * only when its SHA-256 differs from the installed APK. The activity remains
 * responsible for asking Android to install the downloaded package.
 */
internal class AppUpdater(context: Context) {
    private val appContext = context.applicationContext
    private val executor = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "storelimitless-app-updater").apply { isDaemon = true }
    }
    private val mainHandler = Handler(Looper.getMainLooper())

    fun checkForUpdate(
        onProgress: (Int) -> Unit,
        onComplete: (AppUpdateCheckResult) -> Unit
    ) {
        executor.execute {
            val result = try {
                checkAndDownload(onProgress)
            } catch (error: Exception) {
                Log.w(TAG, "Update check failed: ${error.message}", error)
                AppUpdateCheckResult.Failed(error.message ?: "Unknown update error")
            }
            mainHandler.post { onComplete(result) }
        }
    }

    fun shutdown() {
        executor.shutdown()
    }

    private fun checkAndDownload(onProgress: (Int) -> Unit): AppUpdateCheckResult {
        val asset = fetchReleaseAsset() ?: return AppUpdateCheckResult.NoReleaseAsset
        val packageManager = appContext.packageManager
        val signatureFlags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            PackageManager.GET_SIGNING_CERTIFICATES
        } else {
            @Suppress("DEPRECATION")
            PackageManager.GET_SIGNATURES
        }
        val installedPackage = packageManager.getPackageInfo(appContext.packageName, signatureFlags)
        val installedApkPath = installedPackage.applicationInfo?.sourceDir
            ?: throw IllegalStateException("Android could not locate the installed APK.")
        val installedApk = File(installedApkPath)
        if (!installedApk.isFile) {
            throw IllegalStateException("The installed APK could not be read.")
        }

        val installedDigest = getCachedInstalledDigest(installedApk)
        if (asset.sha256 != null && installedDigest.equals(asset.sha256, ignoreCase = true)) {
            Log.i(TAG, "The installed APK matches the GitHub release asset.")
            return AppUpdateCheckResult.UpToDate
        }

        val updateDirectory = File(appContext.cacheDir, "updates").apply { mkdirs() }
        val cacheKey = asset.sha256 ?: asset.updatedAt.replace(Regex("[^A-Za-z0-9]"), "_")
        val downloadedApk = File(updateDirectory, "StoreLimitless-$cacheKey.apk")
        // Without GitHub's immutable SHA-256 digest, never trust a previously
        // cached APK merely because its byte count happens to match.
        val cachedFileIsUsable = asset.sha256 != null &&
            downloadedApk.isFile &&
            downloadedApk.length() > 0L &&
            (asset.size <= 0L || downloadedApk.length() == asset.size)

        if (!cachedFileIsUsable) {
            downloadedApk.delete()
            downloadAsset(asset, downloadedApk, onProgress)
        } else {
            postProgress(onProgress, 100)
        }

        val downloadedDigest = sha256(downloadedApk)
        if (asset.sha256 != null && !downloadedDigest.equals(asset.sha256, ignoreCase = true)) {
            downloadedApk.delete()
            throw IllegalStateException("The downloaded APK failed GitHub's SHA-256 verification.")
        }
        if (downloadedDigest.equals(installedDigest, ignoreCase = true)) {
            downloadedApk.delete()
            return AppUpdateCheckResult.UpToDate
        }

        val candidatePackage = packageManager.getPackageArchiveInfo(downloadedApk.absolutePath, signatureFlags)
            ?: throw IllegalStateException("GitHub's APK is not a valid Android package.")

        if (candidatePackage.packageName != appContext.packageName) {
            downloadedApk.delete()
            throw IllegalStateException(
                "The downloaded APK belongs to ${candidatePackage.packageName}, not ${appContext.packageName}."
            )
        }

        val currentVersionCode = packageVersionCode(installedPackage)
        val candidateVersionCode = packageVersionCode(candidatePackage)
        Log.i(
            TAG,
            "Verified release candidate version=${candidatePackage.versionName} " +
                "versionCode=$candidateVersionCode sha256=$downloadedDigest; " +
                "installed version=${installedPackage.versionName} versionCode=$currentVersionCode sha256=$installedDigest"
        )
        if (candidateVersionCode <= currentVersionCode) {
            downloadedApk.delete()
            throw IllegalStateException(
                "GitHub has a different APK, but its Android versionCode ($candidateVersionCode) " +
                    "is not newer than the installed version ($currentVersionCode). " +
                    "Build and upload it again so the versionCode increases."
            )
        }

        val installedSignatures = packageSignatures(installedPackage)
        val candidateSignatures = packageSignatures(candidatePackage)
        if (
            installedSignatures.isEmpty() ||
            candidateSignatures.isEmpty() ||
            !sameSignatures(installedSignatures, candidateSignatures)
        ) {
            downloadedApk.delete()
            throw IllegalStateException(
                "The update was signed with a different Android signing key. " +
                    "Build updates with the same signing key used for the installed app."
            )
        }

        return AppUpdateCheckResult.Available(
            AppUpdate(
                apkFile = downloadedApk,
                versionName = candidatePackage.versionName ?: "new version",
                versionCode = candidateVersionCode,
                assetUpdatedAt = asset.updatedAt,
                releasePageUrl = asset.releasePageUrl
            )
        )
    }

    private fun fetchReleaseAsset(): ReleaseAsset? {
        val endpoint = "$API_BASE/repos/$REPOSITORY/releases/tags/$RELEASE_TAG"
        val connection = (URL(endpoint).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = CONNECT_TIMEOUT_MS
            readTimeout = READ_TIMEOUT_MS
            instanceFollowRedirects = true
            setRequestProperty("Accept", "application/vnd.github+json")
            setRequestProperty("Cache-Control", "no-cache, no-store")
            setRequestProperty("Pragma", "no-cache")
            setRequestProperty("X-GitHub-Api-Version", "2022-11-28")
            setRequestProperty("User-Agent", "StoreLimitless-Android-Updater")
        }

        try {
            val status = connection.responseCode
            if (status == HttpURLConnection.HTTP_NOT_FOUND) return null
            if (status != HttpURLConnection.HTTP_OK) {
                throw IllegalStateException("GitHub returned HTTP $status while checking the release.")
            }

            val release = connection.inputStream.bufferedReader(Charsets.UTF_8).use { JSONObject(it.readText()) }
            if (
                release.optString("tag_name") != RELEASE_TAG ||
                release.optBoolean("draft") ||
                release.optBoolean("prerelease")
            ) {
                return null
            }
            val assets = release.optJSONArray("assets") ?: return null
            for (index in 0 until assets.length()) {
                val asset = assets.optJSONObject(index) ?: continue
                if (
                    asset.optString("name") != APK_ASSET_NAME ||
                    asset.optString("state") != "uploaded"
                ) {
                    continue
                }

                val downloadUrl = asset.optString("browser_download_url")
                val parsedDownloadUrl = URL(downloadUrl)
                if (parsedDownloadUrl.protocol != "https" || parsedDownloadUrl.host != "github.com") {
                    throw IllegalStateException("GitHub returned an unexpected APK download URL.")
                }

                val digestValue = asset.optString("digest").trim()
                val digest = when {
                    digestValue.isBlank() || digestValue == "null" -> null
                    digestValue.startsWith("sha256:", ignoreCase = true) -> {
                        digestValue.substringAfter(':').lowercase(Locale.US).also {
                            if (!it.matches(Regex("[a-f0-9]{64}"))) {
                                throw IllegalStateException("GitHub returned an invalid SHA-256 digest.")
                            }
                        }
                    }
                    else -> throw IllegalStateException("GitHub returned an unsupported APK digest format.")
                }

                return ReleaseAsset(
                    downloadUrl = downloadUrl,
                    sha256 = digest,
                    size = asset.optLong("size", 0L),
                    updatedAt = asset.optString("updated_at"),
                    releasePageUrl = release.optString(
                        "html_url",
                        "https://github.com/$REPOSITORY/releases/tag/$RELEASE_TAG"
                    )
                )
            }
            return null
        } finally {
            connection.disconnect()
        }
    }

    private fun downloadAsset(
        asset: ReleaseAsset,
        destination: File,
        onProgress: (Int) -> Unit
    ) {
        val temporaryFile = File(destination.parentFile, destination.name + ".part")
        temporaryFile.delete()

        val connection = (URL(asset.downloadUrl).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = CONNECT_TIMEOUT_MS
            readTimeout = DOWNLOAD_READ_TIMEOUT_MS
            instanceFollowRedirects = true
            setRequestProperty("Accept", "application/octet-stream")
            setRequestProperty("Cache-Control", "no-cache, no-store")
            setRequestProperty("Pragma", "no-cache")
            setRequestProperty("User-Agent", "StoreLimitless-Android-Updater")
        }

        try {
            val status = connection.responseCode
            if (status != HttpURLConnection.HTTP_OK) {
                throw IllegalStateException("GitHub returned HTTP $status while downloading the APK.")
            }
            if (connection.url.protocol != "https") {
                throw IllegalStateException("GitHub redirected the APK download to an insecure URL.")
            }

            val totalBytes = connection.contentLengthLong.takeIf { it > 0L } ?: asset.size
            var downloadedBytes = 0L
            var lastProgress = -1
            postProgress(onProgress, 0)

            connection.inputStream.use { input ->
                FileOutputStream(temporaryFile).use { output ->
                    val buffer = ByteArray(DEFAULT_BUFFER_SIZE)
                    while (true) {
                        val count = input.read(buffer)
                        if (count < 0) break
                        output.write(buffer, 0, count)
                        downloadedBytes += count

                        if (totalBytes > 0L) {
                            val progress = ((downloadedBytes * 100L) / totalBytes)
                                .coerceIn(0L, 100L)
                                .toInt()
                            if (progress != lastProgress) {
                                lastProgress = progress
                                postProgress(onProgress, progress)
                            }
                        } else if (downloadedBytes > 0L && lastProgress != -1) {
                            lastProgress = -1
                            postProgress(onProgress, -1)
                        }
                    }
                    output.fd.sync()
                }
            }

            if (asset.size > 0L && downloadedBytes != asset.size) {
                throw IllegalStateException(
                    "The APK download was incomplete ($downloadedBytes of ${asset.size} bytes)."
                )
            }
            if (!temporaryFile.renameTo(destination)) {
                temporaryFile.copyTo(destination, overwrite = true)
                temporaryFile.delete()
            }
            postProgress(onProgress, 100)
        } catch (error: Exception) {
            temporaryFile.delete()
            destination.delete()
            throw error
        } finally {
            connection.disconnect()
        }
    }

    private fun getCachedInstalledDigest(apk: File): String {
        val preferences = appContext.getSharedPreferences(PREFERENCES_NAME, Context.MODE_PRIVATE)
        val fileFingerprint = "${apk.absolutePath}:${apk.length()}:${apk.lastModified()}"
        val cachedFingerprint = preferences.getString(KEY_INSTALLED_APK_FINGERPRINT, null)
        val cachedDigest = preferences.getString(KEY_INSTALLED_APK_SHA256, null)
        if (fileFingerprint == cachedFingerprint && !cachedDigest.isNullOrBlank()) {
            return cachedDigest
        }

        val digest = sha256(apk)
        preferences.edit()
            .putString(KEY_INSTALLED_APK_FINGERPRINT, fileFingerprint)
            .putString(KEY_INSTALLED_APK_SHA256, digest)
            .apply()
        return digest
    }

    private fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        FileInputStream(file).use { input ->
            val buffer = ByteArray(256 * 1024)
            while (true) {
                val count = input.read(buffer)
                if (count < 0) break
                digest.update(buffer, 0, count)
            }
        }
        return digest.digest().joinToString("") { byte -> "%02x".format(byte) }
    }

    private fun packageVersionCode(info: PackageInfo): Long {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            info.longVersionCode
        } else {
            @Suppress("DEPRECATION")
            info.versionCode.toLong()
        }
    }

    private fun packageSignatures(info: PackageInfo): List<ByteArray> {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            info.signingInfo?.apkContentsSigners?.map { it.toByteArray() }.orEmpty()
        } else {
            @Suppress("DEPRECATION")
            info.signatures?.map { it.toByteArray() }.orEmpty()
        }
    }

    private fun sameSignatures(first: List<ByteArray>, second: List<ByteArray>): Boolean {
        if (first.size != second.size) return false
        return first.all { firstSignature ->
            second.any { secondSignature -> MessageDigest.isEqual(firstSignature, secondSignature) }
        }
    }

    private fun postProgress(callback: (Int) -> Unit, progress: Int) {
        mainHandler.post { callback(progress) }
    }

    private data class ReleaseAsset(
        val downloadUrl: String,
        val sha256: String?,
        val size: Long,
        val updatedAt: String,
        val releasePageUrl: String
    )

    companion object {
        private const val TAG = "StoreLimitlessUpdater"
        private const val API_BASE = "https://api.github.com"
        private const val REPOSITORY = "Dream2503/Store-Limitless"
        private const val RELEASE_TAG = "v0.1.0"
        private const val APK_ASSET_NAME = "StoreLimitless.apk"
        private const val PREFERENCES_NAME = "storelimitless_updater"
        private const val KEY_INSTALLED_APK_FINGERPRINT = "installed_apk_fingerprint"
        private const val KEY_INSTALLED_APK_SHA256 = "installed_apk_sha256"
        private const val CONNECT_TIMEOUT_MS = 15_000
        private const val READ_TIMEOUT_MS = 20_000
        private const val DOWNLOAD_READ_TIMEOUT_MS = 60_000
    }
}
