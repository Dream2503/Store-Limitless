package com.storelimitless.mobile

import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import android.media.MediaMuxer
import android.os.Build
import java.io.File
import java.io.IOException
import java.nio.ByteBuffer
import kotlin.math.max

/**
 * Joins the AVC video-only MP4 and AAC audio-only M4A files selected by yt-dlp.
 *
 * This is container muxing only: encoded samples are copied without decoding or
 * re-encoding, so Android does not need a bundled FFmpeg executable.
 */
object YouTubeMediaMuxer {
    private const val DEFAULT_SAMPLE_BUFFER_BYTES = 16 * 1024 * 1024
    private const val MAX_SAMPLE_BUFFER_BYTES = 64 * 1024 * 1024

    private data class Sample(
        val size: Int,
        val presentationTimeUs: Long,
        val codecFlags: Int,
    )

    /**
     * Mux one AVC video track and one AAC audio track into an MP4 file.
     *
     * The input files must be progressive MP4/M4A files readable by Android's
     * MediaExtractor. Unsupported or encrypted source formats fail explicitly.
     */
    @JvmStatic
    @Throws(IOException::class)
    fun muxAvcAac(videoPath: String, audioPath: String, outputPath: String): String {
        // Android platform MediaMuxer gained MP4 B-frame support in API 26.
        // YouTube AVC streams commonly contain B-frames, so do not create a
        // potentially invalid file on older API 24/25 devices.
        if (Build.VERSION.SDK_INT < 26) {
            throw IOException(
                "Merging separate YouTube streams requires Android 8.0 (API 26) or newer."
            )
        }

        val videoFile = File(videoPath)
        val audioFile = File(audioPath)
        val outputFile = File(outputPath)

        require(videoFile.isFile && videoFile.length() > 0L) {
            "The downloaded YouTube video stream is missing or empty."
        }
        require(audioFile.isFile && audioFile.length() > 0L) {
            "The downloaded YouTube audio stream is missing or empty."
        }

        outputFile.parentFile?.mkdirs()
        if (outputFile.exists() && !outputFile.delete()) {
            throw IOException("Could not replace the temporary merged YouTube file.")
        }

        val videoExtractor = MediaExtractor()
        val audioExtractor = MediaExtractor()
        var muxer: MediaMuxer? = null
        var muxerStarted = false
        var completed = false

        try {
            videoExtractor.setDataSource(videoFile.absolutePath)
            audioExtractor.setDataSource(audioFile.absolutePath)

            val videoTrack = findTrack(videoExtractor, MediaFormat.MIMETYPE_VIDEO_AVC)
            val audioTrack = findTrack(audioExtractor, MediaFormat.MIMETYPE_AUDIO_AAC)
            require(videoTrack >= 0) {
                "Android could not read an AVC video track from the downloaded MP4 stream."
            }
            require(audioTrack >= 0) {
                "Android could not read an AAC audio track from the downloaded M4A stream."
            }

            val videoFormat = videoExtractor.getTrackFormat(videoTrack)
            val audioFormat = audioExtractor.getTrackFormat(audioTrack)

            val activeMuxer = MediaMuxer(
                outputFile.absolutePath,
                MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4,
            )
            muxer = activeMuxer
            val outputVideoTrack = activeMuxer.addTrack(videoFormat)
            val outputAudioTrack = activeMuxer.addTrack(audioFormat)

            val rotation = if (videoFormat.containsKey(MediaFormat.KEY_ROTATION)) {
                videoFormat.getInteger(MediaFormat.KEY_ROTATION)
            } else {
                0
            }
            if (rotation == 90 || rotation == 180 || rotation == 270) {
                activeMuxer.setOrientationHint(rotation)
            }

            activeMuxer.start()
            muxerStarted = true

            videoExtractor.selectTrack(videoTrack)
            audioExtractor.selectTrack(audioTrack)

            val videoBuffer = ByteBuffer.allocateDirect(sampleBufferSize(videoFormat))
            val audioBuffer = ByteBuffer.allocateDirect(sampleBufferSize(audioFormat))
            val videoInfo = MediaCodec.BufferInfo()
            val audioInfo = MediaCodec.BufferInfo()

            var videoSample = readNextSample(videoExtractor, videoBuffer)
            var audioSample = readNextSample(audioExtractor, audioBuffer)

            // Keep samples interleaved by presentation timestamp. Each track's
            // timestamps remain in their original timebase (microseconds).
            while (videoSample != null || audioSample != null) {
                val pendingVideo = videoSample
                val pendingAudio = audioSample
                val writeVideo = pendingVideo != null &&
                    (pendingAudio == null ||
                        pendingVideo.presentationTimeUs <= pendingAudio.presentationTimeUs)

                if (writeVideo) {
                    val sample = checkNotNull(pendingVideo)
                    writeSample(activeMuxer, outputVideoTrack, videoBuffer, videoInfo, sample)
                    videoExtractor.advance()
                    videoSample = readNextSample(videoExtractor, videoBuffer)
                } else {
                    val sample = checkNotNull(pendingAudio)
                    writeSample(activeMuxer, outputAudioTrack, audioBuffer, audioInfo, sample)
                    audioExtractor.advance()
                    audioSample = readNextSample(audioExtractor, audioBuffer)
                }
            }

            activeMuxer.stop()
            muxerStarted = false

            if (!outputFile.isFile || outputFile.length() <= 0L) {
                throw IOException("Android finished merging YouTube streams but produced an empty MP4 file.")
            }

            completed = true
            return "Merged AVC/AAC streams into " + outputFile.length() + " bytes."
        } finally {
            if (muxerStarted) {
                try {
                    muxer?.stop()
                } catch (_: Exception) {
                    // The incomplete output is removed below.
                }
            }
            try {
                muxer?.release()
            } catch (_: Exception) {
                // Release must not hide the original muxing error.
            }
            videoExtractor.release()
            audioExtractor.release()

            if (!completed) {
                outputFile.delete()
            }
        }
    }

    private fun findTrack(extractor: MediaExtractor, expectedMime: String): Int {
        for (index in 0 until extractor.trackCount) {
            val mime = extractor.getTrackFormat(index).getString(MediaFormat.KEY_MIME)
            if (mime == expectedMime) {
                return index
            }
        }
        return -1
    }

    private fun sampleBufferSize(format: MediaFormat): Int {
        val reportedSize = try {
            if (format.containsKey(MediaFormat.KEY_MAX_INPUT_SIZE)) {
                format.getInteger(MediaFormat.KEY_MAX_INPUT_SIZE)
            } else {
                0
            }
        } catch (_: RuntimeException) {
            0
        }

        val requestedSize = max(DEFAULT_SAMPLE_BUFFER_BYTES, reportedSize)
        require(requestedSize <= MAX_SAMPLE_BUFFER_BYTES) {
            "The YouTube stream requires an unusually large encoded sample buffer."
        }
        return requestedSize
    }

    private fun readNextSample(extractor: MediaExtractor, buffer: ByteBuffer): Sample? {
        buffer.clear()
        val size = extractor.readSampleData(buffer, 0)
        if (size < 0) {
            return null
        }

        val presentationTimeUs = extractor.sampleTime
        if (presentationTimeUs < 0L) {
            return null
        }

        val sampleFlags = extractor.sampleFlags
        if ((sampleFlags and MediaExtractor.SAMPLE_FLAG_ENCRYPTED) != 0) {
            throw IOException("Encrypted YouTube samples cannot be copied into an MP4 without decryption.")
        }

        // MediaExtractor and MediaCodec use different flag sets. Translate only
        // the sample properties which have matching BufferInfo representations.
        var codecFlags = 0
        if ((sampleFlags and MediaExtractor.SAMPLE_FLAG_SYNC) != 0) {
            codecFlags = codecFlags or MediaCodec.BUFFER_FLAG_KEY_FRAME
        }
        if (
            Build.VERSION.SDK_INT >= 26 &&
            (sampleFlags and MediaExtractor.SAMPLE_FLAG_PARTIAL_FRAME) != 0
        ) {
            throw IOException(
                "Android returned a partial encoded frame which cannot be safely muxed as a complete MP4 sample."
            )
        }

        return Sample(size, presentationTimeUs, codecFlags)
    }

    private fun writeSample(
        muxer: MediaMuxer,
        outputTrack: Int,
        buffer: ByteBuffer,
        bufferInfo: MediaCodec.BufferInfo,
        sample: Sample,
    ) {
        buffer.position(0)
        buffer.limit(sample.size)
        bufferInfo.set(0, sample.size, sample.presentationTimeUs, sample.codecFlags)
        muxer.writeSampleData(outputTrack, buffer, bufferInfo)
    }
}
