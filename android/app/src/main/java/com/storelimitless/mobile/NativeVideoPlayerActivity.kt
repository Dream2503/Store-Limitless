package com.storelimitless.mobile

import android.app.Activity
import android.app.AlertDialog
import android.graphics.Color
import android.os.Bundle
import android.util.Log
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.TrackSelectionOverride
import androidx.media3.common.Tracks
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.PlayerView

/**
 * Native progressive player. Media3 reads the original multiplexed file over
 * HTTP and demuxes samples as they arrive; StoreLimitless never creates
 * temporary audio/video/subtitle files.
 */
@OptIn(UnstableApi::class)
class NativeVideoPlayerActivity : Activity() {
    private var player: ExoPlayer? = null
    private lateinit var playerView: PlayerView
    private lateinit var audioButton: Button
    private lateinit var subtitleButton: Button
    private lateinit var statusText: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        window.statusBarColor = Color.BLACK
        window.navigationBarColor = Color.BLACK
        window.decorView.systemUiVisibility =
            View.SYSTEM_UI_FLAG_FULLSCREEN or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or View.SYSTEM_UI_FLAG_LAYOUT_STABLE

        val streamUrl = intent.getStringExtra(EXTRA_STREAM_URL)
        val filename = intent.getStringExtra(EXTRA_FILENAME).orEmpty().ifBlank { "StoreLimitless video" }
        if (!isAllowedStreamUrl(streamUrl)) {
            finish()
            return
        }
        buildPlayerUi(filename)
        try {
            initializePlayer(streamUrl!!)
        } catch (error: Exception) {
            Log.e(TAG, "Could not initialize native media playback", error)
            statusText.visibility = View.VISIBLE
            statusText.text = "Could not start playback: ${error.message ?: error.javaClass.simpleName}"
        }
    }

    private fun buildPlayerUi(filename: String) {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.BLACK)
        }
        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(12), dp(8), dp(12), dp(8))
        }
        val back = Button(this).apply {
            text = "‹"
            textSize = 28f
            setTextColor(Color.WHITE)
            setBackgroundColor(Color.TRANSPARENT)
            setOnClickListener { finish() }
        }
        header.addView(back, LinearLayout.LayoutParams(dp(48), dp(48)))
        val title = TextView(this).apply {
            text = filename
            textSize = 14f
            setTextColor(Color.WHITE)
            maxLines = 1
            ellipsize = android.text.TextUtils.TruncateAt.MIDDLE
        }
        header.addView(title, LinearLayout.LayoutParams(0, dp(48), 1f))
        root.addView(header)

        playerView = PlayerView(this).apply {
            useController = true
            controllerAutoShow = true
            resizeMode = AspectRatioFrameLayout.RESIZE_MODE_FIT
            setShowBuffering(PlayerView.SHOW_BUFFERING_WHEN_PLAYING)
            setKeepContentOnPlayerReset(true)
            setBackgroundColor(Color.BLACK)
        }
        root.addView(playerView, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f
        ))

        val trackBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            setPadding(dp(12), dp(8), dp(12), dp(12))
        }
        audioButton = Button(this).apply {
            text = "Audio"
            isAllCaps = false
            setOnClickListener { showTrackDialog(C.TRACK_TYPE_AUDIO) }
        }
        subtitleButton = Button(this).apply {
            text = "Subtitles"
            isAllCaps = false
            setOnClickListener { showTrackDialog(C.TRACK_TYPE_TEXT) }
        }
        trackBar.addView(audioButton, LinearLayout.LayoutParams(0, dp(48), 1f).apply {
            marginEnd = dp(6)
        })
        trackBar.addView(subtitleButton, LinearLayout.LayoutParams(0, dp(48), 1f).apply {
            marginStart = dp(6)
        })
        root.addView(trackBar)
        statusText = TextView(this).apply {
            textSize = 11f
            setTextColor(0xFF9AA79E.toInt())
            gravity = Gravity.CENTER
            setPadding(dp(8), 0, dp(8), dp(8))
            visibility = View.GONE
        }
        root.addView(statusText)
        setContentView(root)
    }

    private fun initializePlayer(url: String) {
        val httpFactory = DefaultHttpDataSource.Factory()
            .setDefaultRequestProperties(mapOf("X-StoreLimitless-Player" to "Media3"))
            .setConnectTimeoutMs(20_000)
            .setReadTimeoutMs(30_000)
            .setAllowCrossProtocolRedirects(false)
            .setUserAgent("StoreLimitless-Android-Media3")
        val mediaItem = MediaItem.Builder()
            .setUri(url)
            .build()
        val loadControl = DefaultLoadControl.Builder()
            // Start without waiting for a huge download, then keep a useful
            // reserve for variable mobile/Wi-Fi throughput.
            .setBufferDurationsMs(
                15_000, // minimum buffer
                90_000, // maximum buffer
                2_500,  // initial playback
                6_000   // playback after rebuffer
            )
            .build()
        val exo = ExoPlayer.Builder(this)
            .setLoadControl(loadControl)
            .setAudioAttributes(AudioAttributes.DEFAULT, true)
            .setHandleAudioBecomingNoisy(true)
            .build()
        player = exo
        playerView.player = exo
        exo.addListener(object : Player.Listener {
            override fun onTracksChanged(tracks: Tracks) {
                refreshTrackButtons(tracks)
            }

            override fun onPlaybackStateChanged(playbackState: Int) {
                if (playbackState == Player.STATE_READY) {
                    statusText.visibility = View.GONE
                    statusText.isClickable = false
                    statusText.setOnClickListener(null)
                }
            }

            override fun onPlayerError(error: PlaybackException) {
                Log.e(TAG, "Native playback failed: code=${error.errorCodeName}", error)
                statusText.visibility = View.VISIBLE
                statusText.text = "Playback error: ${error.errorCodeName}. Tap here to retry."
                statusText.isClickable = true
                statusText.setOnClickListener {
                    exo.prepare()
                    exo.playWhenReady = true
                }
            }
        })
        // The signed localhost URL authorizes the stream. Explicitly configure
        // the HTTP source so buffering and byte-range seeking use one connection
        // policy without browser JavaScript or MediaSource.
        exo.setMediaSource(
            androidx.media3.exoplayer.source.ProgressiveMediaSource.Factory(httpFactory)
                .createMediaSource(mediaItem)
        )
        exo.prepare()
        exo.playWhenReady = true
    }

    private fun refreshTrackButtons(tracks: Tracks) {
        val audioCount = tracks.groups.filter { it.type == C.TRACK_TYPE_AUDIO }
            .sumOf { group -> (0 until group.length).count { group.isTrackSupported(it) } }
        val textCount = tracks.groups.filter { it.type == C.TRACK_TYPE_TEXT }
            .sumOf { group -> (0 until group.length).count { group.isTrackSupported(it) } }
        audioButton.text = if (audioCount > 0) "Audio ($audioCount)" else "Audio"
        subtitleButton.text = if (textCount > 0) "Subtitles ($textCount)" else "Subtitles"
        audioButton.isEnabled = audioCount > 0
        subtitleButton.isEnabled = textCount > 0
    }

    private data class TrackChoice(
        val group: Tracks.Group,
        val trackIndex: Int,
        val format: Format,
        val label: String
    )

    private fun showTrackDialog(trackType: Int) {
        val exo = player ?: return
        val choices = exo.currentTracks.groups
            .filter { it.type == trackType }
            .flatMap { group ->
                (0 until group.length).filter { group.isTrackSupported(it) }.map { index ->
                    val format = group.getTrackFormat(index)
                    TrackChoice(group, index, format, describeFormat(format, index))
                }
            }
        if (choices.isEmpty()) {
            showMessage(if (trackType == C.TRACK_TYPE_AUDIO) "No supported audio tracks were found." else "No supported subtitle tracks were found.")
            return
        }

        val subtitle = trackType == C.TRACK_TYPE_TEXT
        val labels = buildList {
            if (subtitle) add("Off")
            choices.forEach { add(it.label) }
        }.toTypedArray()
        val selectedChoiceIndex = choices.indexOfFirst { it.group.isTrackSelected(it.trackIndex) }
        val selectedIndex = when {
            selectedChoiceIndex >= 0 -> selectedChoiceIndex + if (subtitle) 1 else 0
            subtitle -> 0
            else -> -1
        }

        AlertDialog.Builder(this)
            .setTitle(if (subtitle) "Subtitle track" else "Audio track")
            .setSingleChoiceItems(labels, selectedIndex) { dialog, which ->
                if (subtitle && which == 0) {
                    val parameters = exo.trackSelectionParameters.buildUpon()
                        .clearOverridesOfType(C.TRACK_TYPE_TEXT)
                        .setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true)
                        .build()
                    exo.trackSelectionParameters = parameters
                } else {
                    val choice = choices[which - if (subtitle) 1 else 0]
                    val parameters = exo.trackSelectionParameters.buildUpon()
                        .clearOverridesOfType(trackType)
                        .setTrackTypeDisabled(trackType, false)
                        .addOverride(TrackSelectionOverride(choice.group.mediaTrackGroup, listOf(choice.trackIndex)))
                        .build()
                    exo.trackSelectionParameters = parameters
                }
                dialog.dismiss()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun describeFormat(format: Format, index: Int): String {
        val language = format.language?.takeUnless { it == "und" }?.let { java.util.Locale.forLanguageTag(it).displayName }
        val label = format.label?.takeIf { it.isNotBlank() }
        val codec = format.codecs?.substringBefore('.')?.uppercase()
        val channels = format.channelCount.takeIf { it > 0 }?.let { "${it}ch" }
        val resolution = if (format.width > 0 && format.height > 0) "${format.width}×${format.height}" else null
        return listOfNotNull(label ?: language, resolution, channels, codec)
            .distinct()
            .joinToString(" · ")
            .ifBlank { "Track ${index + 1}" }
    }

    private fun showMessage(message: String) {
        android.widget.Toast.makeText(this, message, android.widget.Toast.LENGTH_SHORT).show()
    }

    private fun isAllowedStreamUrl(value: String?): Boolean {
        val uri = runCatching { android.net.Uri.parse(value) }.getOrNull() ?: return false
        return uri.scheme == "http" &&
            uri.host in setOf("127.0.0.1", "localhost") &&
            uri.port == 8000 &&
            uri.userInfo == null &&
            uri.path.orEmpty().startsWith("/public/stream/")
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    private var resumeAfterStop = false

    override fun onStop() {
        resumeAfterStop = player?.playWhenReady == true
        player?.pause()
        super.onStop()
    }

    override fun onStart() {
        super.onStart()
        if (resumeAfterStop) {
            resumeAfterStop = false
            player?.play()
        }
    }

    override fun onDestroy() {
        if (::playerView.isInitialized) playerView.player = null
        player?.release()
        player = null
        window.clearFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        super.onDestroy()
    }

    companion object {
        const val EXTRA_STREAM_URL = "com.storelimitless.mobile.extra.STREAM_URL"
        const val EXTRA_FILENAME = "com.storelimitless.mobile.extra.FILENAME"
        private const val TAG = "StoreLimitlessMedia3"
    }
}
