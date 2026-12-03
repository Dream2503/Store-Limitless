package com.storelimitless.mobile

import android.graphics.Color
import android.media.audiofx.LoudnessEnhancer
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import android.view.Gravity
import android.view.TextureView
import android.view.WindowManager
import android.widget.FrameLayout
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.TrackGroup
import androidx.media3.common.TrackSelectionOverride
import androidx.media3.common.Tracks
import androidx.media3.common.VideoSize
import androidx.media3.common.text.CueGroup
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.datasource.TransferListener
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.extractor.DefaultExtractorsFactory
import androidx.media3.extractor.mkv.MatroskaExtractor
import androidx.media3.ui.SubtitleView
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.Locale
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong
import kotlin.math.max
import kotlin.math.log10
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Media3 playback engine embedded behind the existing React video player.
 *
 * React owns the visible controls and styling. This class only owns the native
 * video surface, progressive demuxing, playback state, and track selection.
 * The Media3 controller UI is deliberately not used.
 */
@OptIn(androidx.media3.common.util.UnstableApi::class)
internal class NativeMedia3Controller(
    private val activity: MainActivity,
    private val contentRoot: FrameLayout,
    private val webView: android.webkit.WebView,
) {
    private data class TrackChoice(
        val type: Int,
        val groupIndex: Int,
        val trackIndex: Int,
        val trackGroup: TrackGroup,
        val supported: Boolean,
    )

    private val mainHandler = Handler(Looper.getMainLooper())
    private var player: ExoPlayer? = null
    private var surfaceContainer: FrameLayout? = null
    private var textureView: TextureView? = null
    private var subtitleView: SubtitleView? = null
    private var videoAspectRatio = 0f
    private var activeUrl: String? = null
    private var savedSystemUiVisibility: Int? = null
    private var savedRootPadding: IntArray? = null
    private var savedOrientation: Int? = null
    private var isFullscreen = false
    private var baseVolume = 1f
    private var muted = false
    private var loudnessEnhancer: LoudnessEnhancer? = null
    private var loudnessEnhancerAttemptedSessionId = 0
    private var activeAudioSessionId = 0
    private var playbackRate = 1f
    private val trackChoices = mutableMapOf<String, TrackChoice>()

    private val stateTicker = object : Runnable {
        override fun run() {
            val current = player ?: return
            if (baseVolume > 1f && loudnessEnhancer == null) applyVolume()
            dispatchEvent(EVENT_STATE, buildState(current))
            mainHandler.postDelayed(this, STATE_INTERVAL_MS)
        }
    }

    fun open(streamUrl: String, filename: String, positionSeconds: Double = 0.0) {
        val startMs = if (positionSeconds.isFinite()) (positionSeconds.coerceIn(0.0, 315360000.0) * 1000.0).toLong() else 0L
        activity.runOnUiThread {
            if (!isAllowedStreamUrl(streamUrl)) {
                dispatchEvent(EVENT_ERROR, JSONObject().put("message", "This video link cannot be played by StoreLimitless.").toString())
                return@runOnUiThread
            }

            if (activeUrl == streamUrl && player != null) {
                val current = player
                current?.seekTo(startMs)
                current?.play()
                current?.let {
                    publishTracks(it.currentTracks)
                    dispatchEvent(EVENT_STATE, buildState(it))
                }
                updateSurfaceVisibility(true)
                return@runOnUiThread
            }

            releasePlayer(keepSurface = true)
            videoAspectRatio = 0f
            ensureSurface()
            updateVideoSurfaceLayout()
            activeUrl = streamUrl
            val playbackStartedAtMs = SystemClock.elapsedRealtime()
            val playbackSessionId = UUID.randomUUID().toString()
            val transferredBytes = AtomicLong(0L)
            val transferRequests = AtomicInteger(0)
            val firstResponseByteReported = AtomicBoolean(false)
            val transferLogs = AtomicInteger(0)
            var firstFrameReported = false
            var hasReachedReady = false
            var rebufferStartedAtMs: Long? = null
            var rebufferCount = 0
            var totalRebufferMs = 0L
            var tracksDiscoveryReported = false

            Log.i(
                TAG,
                "STREAM_METRIC event=playback_button_pressed playbackId=" + playbackSessionId,
            )
            Log.i(
                TAG,
                "STREAM_METRIC event=native_player_initialization_started playbackId=" + playbackSessionId,
            )

            try {
                val transferListener = object : TransferListener {
                    override fun onTransferInitializing(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {
                        // The transfer-start callback below records each opened request.
                    }

                    override fun onTransferStart(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {
                        val requestNumber = transferRequests.incrementAndGet()
                        if (transferLogs.getAndIncrement() < 24) {
                            val requestedLength = if (dataSpec.length == C.LENGTH_UNSET.toLong()) {
                                "open"
                            } else {
                                dataSpec.length.toString()
                            }
                            Log.d(
                                TAG,
                                "STREAM_METRIC event=http_request_started playbackId=" + playbackSessionId +
                                    " request=" + requestNumber +
                                    " position=" + dataSpec.position +
                                    " length=" + requestedLength,
                            )
                        }
                    }

                    override fun onBytesTransferred(
                        source: DataSource,
                        dataSpec: DataSpec,
                        isNetwork: Boolean,
                        bytesTransferred: Int,
                    ) {
                        transferredBytes.addAndGet(bytesTransferred.toLong())
                        if (bytesTransferred > 0 && firstResponseByteReported.compareAndSet(false, true)) {
                            Log.i(
                                TAG,
                                "STREAM_METRIC event=first_response_byte_received playbackId=" + playbackSessionId +
                                    " elapsedMs=" + (SystemClock.elapsedRealtime() - playbackStartedAtMs) +
                                    " firstReadBytes=" + bytesTransferred,
                            )
                        }
                    }

                    override fun onTransferEnd(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {
                        // The cumulative counter is sampled when the first frame is rendered.
                    }
                }

                val httpFactory = DefaultHttpDataSource.Factory()
                    .setDefaultRequestProperties(
                        mapOf(
                            "X-StoreLimitless-Player" to "Media3",
                            "X-StoreLimitless-Playback-Id" to playbackSessionId,
                        ),
                    )
                    .setTransferListener(transferListener)
                    .setConnectTimeoutMs(20_000)
                    .setReadTimeoutMs(30_000)
                    .setAllowCrossProtocolRedirects(false)
                    .setUserAgent("StoreLimitless-Android-Media3")

                val mediaItem = MediaItem.Builder()
                    .setUri(streamUrl)
                    .setMediaId(filename.take(512))
                    .build()

                val loadControl = DefaultLoadControl.Builder()
                    .setBufferDurationsMs(
                        5_000,
                        30_000,
                        500,
                        2_000,
                    )
                    .setPrioritizeTimeOverSizeThresholdsForStreaming(true)
                    .build()

                // Keep platform decoders first, then let the FFmpeg extension
                // handle audio formats such as AC-3 when Android has no decoder.
                // Decoder fallback also allows Media3 to try another platform
                // decoder when the first matching codec cannot be initialized.
                val renderersFactory = DefaultRenderersFactory(activity)
                    .setExtensionRendererMode(DefaultRenderersFactory.EXTENSION_RENDERER_MODE_ON)
                    .setEnableDecoderFallback(true)

                val exo = ExoPlayer.Builder(activity, renderersFactory)
                    .setLoadControl(loadControl)
                    .setAudioAttributes(AudioAttributes.DEFAULT, true)
                    .setHandleAudioBecomingNoisy(true)
                    .build()

                Log.i(
                    TAG,
                    "STREAM_METRIC event=native_player_initialized playbackId=" + playbackSessionId +
                        " elapsedMs=" + (SystemClock.elapsedRealtime() - playbackStartedAtMs),
                )
                player = exo
                textureView?.let(exo::setVideoTextureView)
                exo.volume = if (muted) 0f else min(baseVolume, 1f)
                exo.setPlaybackSpeed(playbackRate)
                exo.addListener(object : Player.Listener {
                    override fun onTracksChanged(tracks: Tracks) {
                        if (!tracksDiscoveryReported && tracks.groups.isNotEmpty()) {
                            tracksDiscoveryReported = true
                            val elapsedMs = SystemClock.elapsedRealtime() - playbackStartedAtMs
                            val audioTrackCount = tracks.groups
                                .filter { it.type == C.TRACK_TYPE_AUDIO }
                                .sumOf { it.length }
                            val subtitleTrackCount = tracks.groups
                                .filter { it.type == C.TRACK_TYPE_TEXT }
                                .sumOf { it.length }
                            Log.i(
                                TAG,
                                "STREAM_METRIC event=tracks_discovered playbackId=" + playbackSessionId +
                                    " groups=" + tracks.groups.size +
                                    " audioTracks=" + audioTrackCount +
                                    " subtitleTracks=" + subtitleTrackCount +
                                    " elapsedMs=" + elapsedMs,
                            )
                        }
                        publishTracks(tracks)
                        dispatchEvent(EVENT_STATE, buildState(exo))
                    }

                    override fun onPlaybackStateChanged(playbackState: Int) {
                        val now = SystemClock.elapsedRealtime()
                        val elapsedMs = now - playbackStartedAtMs
                        val stateName = when (playbackState) {
                            Player.STATE_IDLE -> "IDLE"
                            Player.STATE_BUFFERING -> "BUFFERING"
                            Player.STATE_READY -> "READY"
                            Player.STATE_ENDED -> "ENDED"
                            else -> "UNKNOWN"
                        }
                        if (playbackState == Player.STATE_BUFFERING && hasReachedReady && rebufferStartedAtMs == null) {
                            rebufferStartedAtMs = now
                            rebufferCount += 1
                        } else if (playbackState == Player.STATE_READY) {
                            hasReachedReady = true
                            rebufferStartedAtMs?.let { started ->
                                totalRebufferMs += (now - started).coerceAtLeast(0L)
                                rebufferStartedAtMs = null
                            }
                        }
                        Log.d(
                            TAG,
                            "STREAM_METRIC event=playback_state playbackId=" + playbackSessionId +
                                " state=" + stateName +
                                " elapsedMs=" + elapsedMs +
                                " rebufferCount=" + rebufferCount +
                                " totalRebufferMs=" + totalRebufferMs,
                        )
                        dispatchEvent(EVENT_STATE, buildState(exo))
                    }

                    override fun onIsPlayingChanged(isPlaying: Boolean) {
                        setKeepScreenOn(isPlaying)
                        dispatchEvent(EVENT_STATE, buildState(exo))
                    }

                    override fun onAudioSessionIdChanged(audioSessionId: Int) {
                        activeAudioSessionId = audioSessionId
                        if (baseVolume > 1f) applyVolume(audioSessionId)
                    }

                    override fun onRenderedFirstFrame() {
                        if (!firstFrameReported) {
                            firstFrameReported = true
                            val startupMs = SystemClock.elapsedRealtime() - playbackStartedAtMs
                            val androidBytes = transferredBytes.get()
                            val androidRequestCount = transferRequests.get()
                            Log.i(
                                TAG,
                                "STREAM_METRIC event=first_frame playbackId=" + playbackSessionId +
                                    " firstFrameMs=" + startupMs +
                                    " androidBytesBeforeFirstFrame=" + androidBytes +
                                    " androidRequestsBeforeFirstFrame=" + androidRequestCount +
                                    " rebufferCount=" + rebufferCount +
                                    " totalRebufferMs=" + totalRebufferMs +
                                    " video=" + exo.videoSize.width + "x" + exo.videoSize.height,
                            )
                            reportFirstFrameMetrics(
                                streamUrl,
                                playbackSessionId,
                                startupMs,
                                androidBytes,
                                androidRequestCount,
                            )
                        }
                    }

                    override fun onVideoSizeChanged(videoSize: VideoSize) {
                        val width = videoSize.width.toFloat()
                        val height = videoSize.height.toFloat()
                        if (width > 0f && height > 0f) {
                            val ratio = width * videoSize.pixelWidthHeightRatio / height
                            // Size the native TextureView itself to the fitted
                            // video rectangle. Centering is explicit instead of
                            // relying on AspectRatioFrameLayout's child placement,
                            // which could leave portrait output anchored to one side.
                            videoAspectRatio = if (videoSize.unappliedRotationDegrees % 180 == 0) ratio else 1f / ratio
                            updateVideoSurfaceLayout()
                            dispatchEvent(EVENT_STATE, buildState(exo))
                        }
                    }

                    override fun onCues(cueGroup: CueGroup) {
                        // PGS and VobSub are bitmap subtitle formats. The React
                        // caption overlay only accepts text, so render bitmap cues
                        // natively over the TextureView using Media3's SubtitleView.
                        val bitmapCues = cueGroup.cues.filter { it.bitmap != null }
                        subtitleView?.setCues(bitmapCues)
                        if (bitmapCues.isNotEmpty()) {
                            Log.d(TAG, "Rendering ${bitmapCues.size} bitmap subtitle cue(s)")
                        }

                        // Preserve the existing StoreLimitless caption styling for
                        // text cues. Do not send bitmap cues to React as empty text.
                        val captions = JSONArray()
                        cueGroup.cues.forEach { cue ->
                            if (cue.bitmap != null) return@forEach
                            val text = cue.text?.toString()?.trim().orEmpty()
                            if (text.isNotEmpty()) captions.put(text)
                        }
                        dispatchEvent(EVENT_CAPTIONS, JSONObject().put("lines", captions).toString())
                    }

                    override fun onPlayerError(error: PlaybackException) {
                        Log.e(TAG, "Native Media3 playback failed: code=${error.errorCodeName}", error)
                        dispatchEvent(
                            EVENT_ERROR,
                            JSONObject()
                                .put("message", "Playback error: ${error.errorCodeName}")
                                .put("code", error.errorCodeName)
                                .toString(),
                        )
                    }
                })

                val extractorsFactory = DefaultExtractorsFactory()
                if (DISABLE_MKV_CUE_SEEK_FOR_DIAGNOSTICS) {
                    extractorsFactory.setMatroskaExtractorFlags(MatroskaExtractor.FLAG_DISABLE_SEEK_FOR_CUES)
                }
                val source = ProgressiveMediaSource.Factory(httpFactory, extractorsFactory)
                    .createMediaSource(mediaItem)
                exo.setMediaSource(source, startMs)
                exo.playWhenReady = true
                Log.i(
                    TAG,
                    "STREAM_METRIC event=prepare_called playbackId=" + playbackSessionId +
                        " elapsedMs=" + (SystemClock.elapsedRealtime() - playbackStartedAtMs) +
                        " mkvCueSeekDisabled=" + DISABLE_MKV_CUE_SEEK_FOR_DIAGNOSTICS,
                )
                exo.prepare()
                updateSurfaceVisibility(true)
                mainHandler.removeCallbacks(stateTicker)
                mainHandler.post(stateTicker)
            } catch (error: Exception) {
                Log.e(TAG, "Could not initialize embedded Media3 playback", error)
                dispatchEvent(
                    EVENT_ERROR,
                    JSONObject().put("message", error.message ?: error.javaClass.simpleName).toString(),
                )
            }
        }
    }

    private fun reportFirstFrameMetrics(
        streamUrl: String,
        playbackSessionId: String,
        firstFrameMs: Long,
        androidBytes: Long,
        androidRequests: Int,
    ) {
        val metricsUrl = runCatching {
            Uri.parse(streamUrl).buildUpon().appendPath("metrics").build().toString()
        }.getOrNull() ?: return

        Thread({
            var connection: HttpURLConnection? = null
            try {
                connection = URL(metricsUrl).openConnection() as HttpURLConnection
                connection.requestMethod = "POST"
                connection.connectTimeout = 3_000
                connection.readTimeout = 3_000
                connection.doOutput = true
                connection.setRequestProperty("Content-Type", "application/json")
                val payload = JSONObject()
                    .put("playback_id", playbackSessionId)
                    .put("first_frame_ms", firstFrameMs)
                    .put("android_bytes_before_first_frame", androidBytes)
                    .put("android_requests_before_first_frame", androidRequests)
                    .toString()
                    .toByteArray(Charsets.UTF_8)
                connection.outputStream.use { output -> output.write(payload) }
                val status = connection.responseCode
                Log.d(
                    TAG,
                    "STREAM_METRIC event=backend_first_frame_report status=" + status +
                        " playbackId=" + playbackSessionId,
                )
            } catch (error: Exception) {
                Log.w(
                    TAG,
                    "STREAM_METRIC event=backend_first_frame_report_failed error=" +
                        error.javaClass.simpleName,
                )
            } finally {
                connection?.disconnect()
            }
        }, "StoreLimitlessPlaybackMetrics").apply {
            isDaemon = true
            start()
        }
    }

    fun close() {
        activity.runOnUiThread {
            releasePlayer(keepSurface = false)
            activeUrl = null
            setFullscreenInternal(false)
            dispatchEvent(EVENT_STATE, JSONObject().put("playing", false).toString())
        }
    }

    fun play() = onMain { player?.play() }
    fun pause() = onMain { player?.pause() }

    fun seekTo(seconds: Double) = onMain {
        val current = player ?: return@onMain
        if (!seconds.isFinite() || current.duration == C.TIME_UNSET) return@onMain
        val targetMs = (seconds.coerceAtLeast(0.0) * 1_000.0).toLong()
        current.seekTo(targetMs.coerceAtMost(current.duration.coerceAtLeast(0L)))
        dispatchEvent(EVENT_STATE, buildState(current))
    }

    fun setVolume(value: Float, isMuted: Boolean) = onMain {
        if (!value.isFinite()) return@onMain
        baseVolume = value.coerceIn(0f, 2f)
        muted = isMuted
        applyVolume()
    }

    private fun applyVolume(sessionIdOverride: Int? = null) {
        val current = player ?: return
        val requestedVolume = baseVolume.coerceIn(0f, 2f)
        current.volume = if (muted) 0f else min(requestedVolume, 1f)

        val targetGainMillibels = if (!muted && requestedVolume > 1f) {
            (2000.0 * log10(requestedVolume.toDouble())).roundToInt()
        } else {
            0
        }

        val existingEnhancer = loudnessEnhancer
        if (existingEnhancer != null) {
            runCatching {
                existingEnhancer.setTargetGain(targetGainMillibels)
                if (!existingEnhancer.enabled && targetGainMillibels > 0) {
                    existingEnhancer.enabled = true
                }
            }.onFailure { error ->
                Log.w(TAG, "Could not update native volume boost", error)
            }
            return
        }

        if (targetGainMillibels <= 0) return

        val sessionId = sessionIdOverride ?: activeAudioSessionId
        if (sessionId <= 0 || sessionId == loudnessEnhancerAttemptedSessionId) return

        loudnessEnhancerAttemptedSessionId = sessionId
        try {
            val enhancer = LoudnessEnhancer(sessionId)
            enhancer.setTargetGain(targetGainMillibels)
            enhancer.enabled = true
            loudnessEnhancer = enhancer
        } catch (error: Exception) {
            Log.w(TAG, "Could not enable native volume boost for audio session $sessionId", error)
        }
    }

    fun setPlaybackRate(value: Float) = onMain {
        if (!value.isFinite()) return@onMain
        playbackRate = value.coerceIn(0.25f, 2f)
        player?.setPlaybackSpeed(playbackRate)
    }

    fun retry() = onMain {
        player?.let {
            it.prepare()
            it.playWhenReady = true
        }
    }

    fun updateBounds(x: Float, y: Float, width: Float, height: Float) = onMain {
        val container = surfaceContainer ?: return@onMain
        if (!x.isFinite() || !y.isFinite() || !width.isFinite() || !height.isFinite() || width <= 0f || height <= 0f) {
            container.visibility = android.view.View.GONE
            return@onMain
        }

        val density = activity.resources.displayMetrics.density
        // DOM coordinates are relative to the WebView viewport. Both the
        // WebView and native surface are direct children of contentRoot.
        // FrameLayout already adds its padding when laying out child margins,
        // so subtract that padding from the WebView's actual child position.
        // Adding it again shifts video down by the status-bar inset.
        val left = webView.left - contentRoot.paddingLeft + (x * density).roundToInt()
        val top = webView.top - contentRoot.paddingTop + (y * density).roundToInt()
        val pixelWidth = (width * density).roundToInt().coerceAtLeast(1)
        val pixelHeight = (height * density).roundToInt().coerceAtLeast(1)
        val params = (container.layoutParams as? FrameLayout.LayoutParams)
            ?: FrameLayout.LayoutParams(pixelWidth, pixelHeight)
        if (params.width == pixelWidth && params.height == pixelHeight &&
            params.leftMargin == left && params.topMargin == top &&
            container.visibility == android.view.View.VISIBLE) return@onMain
        params.width = pixelWidth
        params.height = pixelHeight
        params.leftMargin = left
        params.topMargin = top
        params.gravity = Gravity.TOP or Gravity.LEFT
        container.layoutParams = params
        container.visibility = if (player != null) android.view.View.VISIBLE else android.view.View.GONE
        container.post { updateVideoSurfaceLayout() }
    }

    /**
     * Fit the video and bitmap-subtitle surfaces inside the React player bounds.
     * The native container stays full-size and black; the two content surfaces
     * get identical, explicitly centered dimensions so portrait/square videos
     * have equal blank bars on their left and right instead of hugging an edge.
     */
    private fun updateVideoSurfaceLayout() {
        val container = surfaceContainer ?: return
        val containerWidth = container.width
        val containerHeight = container.height
        if (containerWidth <= 0 || containerHeight <= 0) return

        val ratio = videoAspectRatio
        val (contentWidth, contentHeight) = if (ratio.isFinite() && ratio > 0f) {
            val containerRatio = containerWidth.toFloat() / containerHeight.toFloat()
            if (containerRatio > ratio) {
                (containerHeight * ratio).roundToInt().coerceAtLeast(1) to containerHeight
            } else {
                containerWidth to (containerWidth / ratio).roundToInt().coerceAtLeast(1)
            }
        } else {
            containerWidth to containerHeight
        }

        textureView?.layoutParams = FrameLayout.LayoutParams(
            contentWidth,
            contentHeight,
            Gravity.CENTER,
        )
        subtitleView?.layoutParams = FrameLayout.LayoutParams(
            contentWidth,
            contentHeight,
            Gravity.CENTER,
        )
    }

    fun setFullscreen(enabled: Boolean) = onMain { setFullscreenInternal(enabled) }

    /** Let Android's Back action leave native fullscreen before navigating away. */
    fun handleBack(): Boolean {
        if (!isFullscreen) return false
        setFullscreenInternal(false)
        return true
    }

    fun selectTrack(typeName: String, groupIndex: Int, trackIndex: Int) = onMain {
        val current = player ?: return@onMain
        val type = trackType(typeName) ?: return@onMain

        if (typeName == "text" && groupIndex < 0) {
            subtitleView?.setCues(emptyList())
            current.trackSelectionParameters = current.trackSelectionParameters.buildUpon()
                .clearOverridesOfType(type)
                .setTrackTypeDisabled(type, true)
                .build()
            return@onMain
        }

        val choice = trackChoices["$groupIndex:$trackIndex"]
        if (choice == null || choice.type != type) return@onMain
        if (!choice.supported) {
            dispatchEvent(
                EVENT_ERROR,
                JSONObject().put("message", "This track is present in the file, but this device does not support its codec.").toString(),
            )
            return@onMain
        }

        if (type == C.TRACK_TYPE_TEXT) {
            // Clear the previous bitmap cue immediately while the newly selected
            // subtitle track seeks to its next cue boundary.
            subtitleView?.setCues(emptyList())
        }
        current.trackSelectionParameters = current.trackSelectionParameters.buildUpon()
            .clearOverridesOfType(type)
            .setTrackTypeDisabled(type, false)
            .addOverride(TrackSelectionOverride(choice.trackGroup, listOf(choice.trackIndex)))
            .build()
    }

    fun release() {
        activity.runOnUiThread {
            releasePlayer(keepSurface = false)
            setFullscreenInternal(false)
        }
    }

    private fun onMain(action: () -> Unit) {
        if (Looper.myLooper() == Looper.getMainLooper()) action()
        else activity.runOnUiThread(action)
    }

    private fun ensureSurface() {
        if (surfaceContainer != null) return

        val texture = TextureView(activity).apply {
            // TextureView does not support background drawables. Keep it
            // transparent through isOpaque=false and let its parent own the
            // background color.
            isOpaque = false
            isClickable = false
            isFocusable = false
        }
        val captions = SubtitleView(activity).apply {
            // Bitmap formats such as PGS must be rendered by a native subtitle
            // view. Keep the view transparent and non-interactive so the React
            // player controls remain the only visible controls.
            setApplyEmbeddedStyles(true)
            setApplyEmbeddedFontSizes(true)
            setUserDefaultTextSize()
            setBottomPaddingFraction(SUBTITLE_BOTTOM_PADDING_FRACTION)
            isClickable = false
            isFocusable = false
            importantForAccessibility = android.view.View.IMPORTANT_FOR_ACCESSIBILITY_NO
        }
        val container = FrameLayout(activity).apply {
            // Keep the complete React player rectangle opaque black. The video
            // and native bitmap subtitle surfaces are separately fitted/centered
            // inside it by updateVideoSurfaceLayout().
            setBackgroundColor(Color.BLACK)
            clipChildren = true
            clipToPadding = true
            isClickable = false
            isFocusable = false
            addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ ->
                updateVideoSurfaceLayout()
            }
            addView(
                texture,
                FrameLayout.LayoutParams(
                    FrameLayout.LayoutParams.MATCH_PARENT,
                    FrameLayout.LayoutParams.MATCH_PARENT,
                    Gravity.CENTER,
                ),
            )
            // Add captions after the TextureView so bitmap cues draw above
            // video frames, while the transparent WebView keeps StoreLimitless'
            // existing React controls on top.
            addView(
                captions,
                FrameLayout.LayoutParams(
                    FrameLayout.LayoutParams.MATCH_PARENT,
                    FrameLayout.LayoutParams.MATCH_PARENT,
                    Gravity.CENTER,
                ),
            )
            visibility = android.view.View.GONE
        }

        textureView = texture
        subtitleView = captions
        surfaceContainer = container
        contentRoot.addView(
            container,
            0,
            FrameLayout.LayoutParams(1, 1, Gravity.TOP or Gravity.LEFT),
        )
    }

    private fun updateSurfaceVisibility(visible: Boolean) {
        surfaceContainer?.visibility = if (visible) android.view.View.VISIBLE else android.view.View.GONE
    }

    private fun setKeepScreenOn(enabled: Boolean) {
        if (enabled) activity.window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else activity.window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    private fun releasePlayer(keepSurface: Boolean) {
        mainHandler.removeCallbacks(stateTicker)
        loudnessEnhancer?.let { enhancer ->
            runCatching { enhancer.enabled = false }
            runCatching { enhancer.release() }
        }
        loudnessEnhancer = null
        loudnessEnhancerAttemptedSessionId = 0
        activeAudioSessionId = 0
        player?.let { current ->
            runCatching { current.clearVideoTextureView(textureView) }
            runCatching { current.release() }
        }
        player = null
        setKeepScreenOn(false)
        trackChoices.clear()
        subtitleView?.setCues(emptyList())
        dispatchEvent(EVENT_TRACKS, JSONObject()
            .put("audio", JSONArray())
            .put("video", JSONArray())
            .put("text", JSONArray())
            .toString())
        dispatchEvent(EVENT_CAPTIONS, JSONObject().put("lines", JSONArray()).toString())

        if (!keepSurface) {
            surfaceContainer?.let(contentRoot::removeView)
            surfaceContainer = null
            textureView = null
            subtitleView = null
            videoAspectRatio = 0f
        } else {
            videoAspectRatio = 0f
            updateVideoSurfaceLayout()
            updateSurfaceVisibility(false)
        }
    }

    private fun publishTracks(tracks: Tracks) {
        trackChoices.clear()
        val result = JSONObject()
        listOf(
            "audio" to C.TRACK_TYPE_AUDIO,
            "video" to C.TRACK_TYPE_VIDEO,
            "text" to C.TRACK_TYPE_TEXT,
        ).forEach { (name, type) ->
            val entries = JSONArray()
            tracks.groups.forEachIndexed { groupIndex, group ->
                if (group.type != type) return@forEachIndexed
                for (trackIndex in 0 until group.length) {
                    val format = group.getTrackFormat(trackIndex)
                    val supported = group.isTrackSupported(trackIndex)
                    val selected = group.isTrackSelected(trackIndex)
                    val id = "$groupIndex:$trackIndex"
                    trackChoices[id] = TrackChoice(
                        type,
                        groupIndex,
                        trackIndex,
                        group.mediaTrackGroup,
                        supported,
                    )
                    entries.put(
                        JSONObject()
                            .put("id", id)
                            .put("groupIndex", groupIndex)
                            .put("trackIndex", trackIndex)
                            .put("label", describeTrack(format, trackIndex))
                            .put("language", languageName(format.language))
                            .put("codec", format.codecs ?: format.sampleMimeType.orEmpty())
                            .put("supported", supported)
                            .put("selected", selected)
                            .put("channels", format.channelCount)
                            .put("width", format.width)
                            .put("height", format.height)
                    )
                    Log.i(
                        TAG,
                        "Track discovered type=$name group=$groupIndex index=$trackIndex " +
                            "language=${format.language} label=${format.label} " +
                            "codec=${format.codecs ?: format.sampleMimeType} supported=$supported selected=$selected",
                    )
                }
            }
            result.put(name, entries)
        }
        dispatchEvent(EVENT_TRACKS, result.toString())
    }

    private fun describeTrack(format: Format, index: Int): String {
        val language = languageName(format.language)
        val label = format.label?.takeIf { it.isNotBlank() && !it.equals("und", true) }
        val codec = (format.codecs ?: format.sampleMimeType)?.substringBefore('.')?.uppercase()
        val channels = format.channelCount.takeIf { it > 0 }?.let { "${it}ch" }
        val resolution = if (format.width > 0 && format.height > 0) "${format.width}×${format.height}" else null
        return listOfNotNull(label, language.takeUnless { it == "Unknown" || it == label }, channels, resolution, codec)
            .distinct()
            .joinToString(" · ")
            .ifBlank { "Track ${index + 1}" }
    }

    private fun languageName(value: String?): String {
        val language = value?.trim()?.lowercase().orEmpty()
        return when (language) {
            "", "und", "unknown" -> "Unknown"
            "en", "eng" -> "English"
            "hi", "hin" -> "Hindi"
            "ja", "jpn" -> "Japanese"
            "ko", "kor" -> "Korean"
            "zh", "zho", "chi" -> "Chinese"
            "fr", "fra", "fre" -> "French"
            "de", "deu", "ger" -> "German"
            "es", "spa" -> "Spanish"
            "pt", "por" -> "Portuguese"
            "it", "ita" -> "Italian"
            "ru", "rus" -> "Russian"
            else -> Locale.forLanguageTag(language).getDisplayLanguage(Locale.getDefault())
                .takeIf { it.isNotBlank() }
                ?.replaceFirstChar { char -> if (char.isLowerCase()) char.titlecase(Locale.getDefault()) else char.toString() }
                ?: value?.takeIf { it.isNotBlank() }
                ?: "Unknown"
        }
    }

    private fun trackType(value: String): Int? = when (value.lowercase()) {
        "audio" -> C.TRACK_TYPE_AUDIO
        "video" -> C.TRACK_TYPE_VIDEO
        "text", "subtitle", "subtitles" -> C.TRACK_TYPE_TEXT
        else -> null
    }

    private fun buildState(current: ExoPlayer): String {
        val durationMs = current.duration
        val duration = if (durationMs == C.TIME_UNSET || durationMs < 0L) 0.0 else durationMs / 1_000.0
        return JSONObject()
            .put("currentTime", current.currentPosition.coerceAtLeast(0L) / 1_000.0)
            .put("duration", duration)
            .put("videoAspectRatio", if (videoAspectRatio.isFinite() && videoAspectRatio > 0f) videoAspectRatio.toDouble() else 0.0)
            .put("bufferedPercent", current.bufferedPercentage.coerceIn(0, 100))
            .put("bufferedPosition", current.bufferedPosition.coerceAtLeast(0L) / 1_000.0)
            .put("playWhenReady", current.playWhenReady)
            .put("ready", current.playbackState == Player.STATE_READY)
            .put("playing", current.isPlaying)
            .put("buffering", current.playbackState == Player.STATE_BUFFERING)
            .put("ended", current.playbackState == Player.STATE_ENDED)
            .put("fullscreen", isFullscreen)
            .put("volume", baseVolume)
            .put("muted", muted)
            .put("playbackRate", current.playbackParameters.speed)
            .toString()
    }

    private fun setFullscreenInternal(enabled: Boolean) {
        if (enabled == isFullscreen) return
        isFullscreen = enabled
        if (enabled) {
            savedSystemUiVisibility = activity.window.decorView.systemUiVisibility
            savedRootPadding = intArrayOf(
                contentRoot.paddingLeft,
                contentRoot.paddingTop,
                contentRoot.paddingRight,
                contentRoot.paddingBottom,
            )
            savedOrientation = activity.requestedOrientation
            contentRoot.setPadding(0, 0, 0, 0)
            activity.beginFullscreenVideoRotation()
            activity.window.decorView.systemUiVisibility =
                android.view.View.SYSTEM_UI_FLAG_FULLSCREEN or
                    android.view.View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or
                    android.view.View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or
                    android.view.View.SYSTEM_UI_FLAG_LAYOUT_STABLE or
                    android.view.View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN or
                    android.view.View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
        } else {
            savedRootPadding?.let { padding ->
                contentRoot.setPadding(padding[0], padding[1], padding[2], padding[3])
            }
            savedRootPadding = null
            savedSystemUiVisibility?.let { activity.window.decorView.systemUiVisibility = it }
            savedSystemUiVisibility = null
            activity.endFullscreenVideoRotation()
            savedOrientation?.let { activity.requestedOrientation = it }
            savedOrientation = null
        }
        player?.let { dispatchEvent(EVENT_STATE, buildState(it)) }
            ?: dispatchEvent(EVENT_STATE, JSONObject().put("fullscreen", isFullscreen).toString())
    }

    private fun dispatchEvent(name: String, payload: String) {
        val quoted = JSONObject.quote(payload)
        webView.post {
            runCatching {
                webView.evaluateJavascript(
                    "window.dispatchEvent(new CustomEvent('$name',{detail:JSON.parse($quoted)}));",
                    null,
                )
            }.onFailure { error -> Log.w(TAG, "Could not dispatch native video event '$name'", error) }
        }
    }

    private fun isAllowedStreamUrl(value: String): Boolean {
        val uri = runCatching { Uri.parse(value) }.getOrNull() ?: return false
        return BackendSelection.isStreamUrl(uri)
    }

    companion object {
        private const val TAG = "StoreLimitlessMedia3"
        // Diagnostic-only A/B switch. Keep cue seeking enabled in normal playback,
        // since disabling it makes some MKV files unseekable when cues follow a cluster.
        private const val DISABLE_MKV_CUE_SEEK_FOR_DIAGNOSTICS = false
        private const val EVENT_STATE = "storelimitless:native-video-state"
        private const val EVENT_TRACKS = "storelimitless:native-video-tracks"
        private const val EVENT_CAPTIONS = "storelimitless:native-video-captions"
        private const val EVENT_ERROR = "storelimitless:native-video-error"
        // Match the browser WebVTT and React caption overlays: 10% from video bottom.
        private const val SUBTITLE_BOTTOM_PADDING_FRACTION = 0.10f
        private const val STATE_INTERVAL_MS = 250L
    }
}
