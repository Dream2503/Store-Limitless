import {useEffect, useRef, useState} from "react";
import {useNavigate} from "react-router-dom";
import {API_URL} from "../api.js";
import {endAuthSession, getToken} from "./dashboard/utils.js";

const SHAKA_VERSION = "5.3.6";
const SHAKA_URL = "https://cdn.jsdelivr.net/npm/shaka-player@" + SHAKA_VERSION + "/dist/shaka-player.experimental.js";
let shakaLoadPromise = null;

function loadShaka() {
    if (window.shaka?.Player) return Promise.resolve(window.shaka);
    if (shakaLoadPromise) return shakaLoadPromise;

    shakaLoadPromise = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = SHAKA_URL;
        script.async = true;
        script.crossOrigin = "anonymous";
        script.onload = () => {
            if (window.shaka?.Player) resolve(window.shaka);
            else reject(new Error("Shaka loaded but window.shaka.Player was not found."));
        };
        script.onerror = () => reject(new Error("Could not download the Shaka experimental player bundle."));
        document.head.appendChild(script);
    }).catch((error) => {
        shakaLoadPromise = null;
        throw error;
    });

    return shakaLoadPromise;
}

function browserDetails() {
    const ua = navigator.userAgent || "";
    let browser = "Unknown browser";
    if (/Edg\//.test(ua)) browser = "Microsoft Edge";
    else if (/Firefox\//.test(ua)) browser = "Firefox";
    else if (/Chrome\//.test(ua)) browser = "Google Chrome";
    else if (/Safari\//.test(ua)) browser = "Safari";
    const platform = navigator.userAgentData?.platform || navigator.platform || "Unknown platform";
    return {browser, platform, userAgent: ua};
}

function cleanLogValue(value) {
    let text = String(value);
    if (typeof value !== "string") {
        try {
            const serialized = JSON.stringify(value);
            text = serialized === undefined ? String(value) : serialized;
        } catch {
            text = String(value);
        }
    }
    return text
        .replace(/https?:\/\/[^\s"'<>]+/gi, "[URL redacted]")
        .replace(/Bearer\s+\S+/gi, "Bearer [redacted]")
        .replace(/(public_token|access_token|refresh_token|authorization)(["']?\s*[:=]\s*["']?)[^,\s}"']+/gi, "$1$2[redacted]");
}

function trackLabel(track, kind, index) {
    const resolution = track.width && track.height ? track.width + "x" + track.height : "";
    const channels = track.channelsCount ? track.channelsCount + " channels" : "";
    return [
        track.label || (kind + " track " + (index + 1)),
        track.language,
        track.codecs,
        resolution,
        channels,
    ].filter(Boolean).join(" · ");
}

function enumLabel(enumObject, value) {
    const match = Object.entries(enumObject || {}).find(([, enumValue]) => enumValue === value);
    return match ? match[0] + " (" + value + ")" : String(value ?? "unknown");
}

function requestTypeLabel(shaka, value) {
    return enumLabel(shaka?.net?.NetworkingEngine?.RequestType, value);
}

function safeErrorValue(value) {
    if (typeof value === "string" && (value.startsWith("http://") || value.startsWith("https://"))) return "[private stream URL redacted]";
    if (value instanceof Error || (value && typeof value === "object" && value.message && value.name)) {
        return {name: value.name || "Error", message: value.message || String(value)};
    }
    if (Array.isArray(value)) return value.map(safeErrorValue);
    if (value && typeof value === "object") {
        return Object.fromEntries(Object.entries(value).map(([key, item]) => [
            key,
            /uri|url|token|authorization|cookie/i.test(key) ? "[redacted]" : safeErrorValue(item),
        ]));
    }
    return value;
}

function shakaErrorDetails(error, shaka) {
    const data = Array.isArray(error?.data) ? error.data : [];
    const codeEnum = shaka?.util?.Error?.Code;
    const categoryEnum = shaka?.util?.Error?.Category;
    const severityEnum = shaka?.util?.Error?.Severity;
    return {
        name: error?.name || "ShakaError",
        code: error?.code ?? null,
        codeName: enumLabel(codeEnum, error?.code),
        category: error?.category ?? null,
        categoryName: enumLabel(categoryEnum, error?.category),
        severity: error?.severity ?? null,
        severityName: enumLabel(severityEnum, error?.severity),
        message: error?.message || "No Shaka error message was provided.",
        requestType: data.length > 1 ? requestTypeLabel(shaka, data[1]) : "not included",
        data: data.map(safeErrorValue),
    };
}

function responseHeader(headers, wantedName) {
    const key = Object.keys(headers || {}).find((name) => name.toLowerCase() === wantedName.toLowerCase());
    return key ? headers[key] : "";
}

async function inspectMkvTracks(shaka, streamUrl, appendLog) {
    const IndexParser = shaka?.mkv?.MatroskaIndexParser;
    const CodecTools = shaka?.mkv?.MatroskaCodecs;
    if (!IndexParser?.parseHeader || !CodecTools?.getCodecs || !CodecTools?.getContentType) {
        appendLog("WARN", "Shaka's internal Matroska metadata parser is not exposed by this experimental bundle.");
        return;
    }

    appendLog("INFO", "Reading the first 64 KiB to inspect the actual MKV track metadata.");
    try {
        const response = await fetch(streamUrl, {
            method: "GET",
            headers: {Range: "bytes=0-65535"},
            cache: "no-store",
            credentials: "omit",
        });
        const contentRange = response.headers.get("content-range") || "";
        if (response.status !== 206) {
            await response.body?.cancel().catch(() => {});
            throw new Error("MKV header probe expected HTTP 206 but received HTTP " + response.status + ".");
        }

        const buffer = await response.arrayBuffer();
        const header = IndexParser.parseHeader(buffer);
        const trackType = (value) => ({
            1: "VIDEO",
            2: "AUDIO",
            17: "SUBTITLE",
        }[value] || "UNKNOWN (" + value + ")");

        appendLog("SUCCESS", "Shaka parsed the actual Matroska header.", {
            requestedBytes: 65536,
            receivedBytes: buffer.byteLength,
            contentRange,
            durationSeconds: header.duration ?? null,
            cuesOffset: header.cuesOffset ?? null,
            firstClusterOffset: header.firstClusterOffset ?? null,
            timecodeScale: header.timecodeScale,
            tracksFound: header.tracks.length,
        });

        if (!header.tracks.length) {
            appendLog("ERROR", "The parsed MKV header contains no complete TrackEntry records.");
            return;
        }

        for (const track of header.tracks) {
            const contentType = CodecTools.getContentType(track);
            const codecs = CodecTools.getCodecs(track);
            const usesWebm = CodecTools.usesWebm?.(track.codecId) === true;
            const item = {
                trackNumber: track.number,
                trackType: trackType(track.type),
                codecId: track.codecId || "missing",
                codecString: codecs || null,
                contentType: contentType || null,
                language: track.language || "und",
                name: track.name || "",
                enabled: Boolean(track.enabled),
                default: Boolean(track.isDefault),
                width: track.width ?? null,
                height: track.height ?? null,
                channels: track.channels ?? null,
                sampleRate: track.sampleRate ?? null,
                codecPrivateBytes: track.codecPrivate?.byteLength ?? 0,
                unsupportedEncoding: Boolean(track.unsupportedEncoding),
                hasDolbyVisionConfig: Boolean(track.dolbyVisionConfig),
                usesWebmContainer: usesWebm,
            };

            if (!codecs) {
                appendLog("WARN", "Shaka cannot create a supported codec string for this MKV track.", item);
                continue;
            }

            appendLog("TRACK", "Actual MKV track discovered.", item);

            if (contentType !== "audio" && contentType !== "video") continue;
            const mime = contentType + (usesWebm ? "/webm" : "/mp4")
                + '; codecs="' + codecs + '"';
            let mseSupported = false;
            try {
                const mse = window.ManagedMediaSource || window.MediaSource;
                mseSupported = Boolean(mse?.isTypeSupported?.(mime));
            } catch (error) {
                appendLog("WARN", "Exact MKV track MediaSource check threw an exception.", {
                    trackNumber: track.number,
                    mime,
                    error: error?.message || String(error),
                });
            }

            appendLog(mseSupported ? "SUCCESS" : "ERROR", "Exact MKV track MediaSource support.", {
                trackNumber: track.number,
                trackType: contentType,
                mime,
                supported: mseSupported,
            });

            if (navigator.mediaCapabilities?.decodingInfo) {
                const config = {contentType: mime};
                if (contentType === "video") {
                    Object.assign(config, {
                        width: Number(track.width) || 1920,
                        height: Number(track.height) || 1080,
                        bitrate: 20000000,
                        framerate: 60,
                    });
                } else {
                    Object.assign(config, {
                        channels: String(track.channels || 2),
                        bitrate: (track.channels || 2) >= 6 ? 640000 : 192000,
                        samplerate: Number(track.sampleRate) || 48000,
                    });
                }

                try {
                    const result = await navigator.mediaCapabilities.decodingInfo({
                        type: "media-source",
                        [contentType]: config,
                    });
                    appendLog(result.supported ? "SUCCESS" : "ERROR", "Exact MKV track MediaCapabilities estimate.", {
                        trackNumber: track.number,
                        codecId: track.codecId,
                        mime,
                        supported: Boolean(result.supported),
                        smooth: Boolean(result.smooth),
                        powerEfficient: Boolean(result.powerEfficient),
                    });
                } catch (error) {
                    appendLog("WARN", "Exact MKV track MediaCapabilities query failed.", {
                        trackNumber: track.number,
                        mime,
                        error: error?.message || String(error),
                    });
                }
            }
        }

        appendLog("INFO", "Track inspection is based on Shaka's own Matroska parser and codec mapping, not guessed codec candidates.");
    } catch (error) {
        appendLog("ERROR", "Could not inspect MKV track metadata before playback.", {
            name: error?.name || "Error",
            message: error?.message || String(error),
        });
    }
}

async function runBrowserCodecPreflight(appendLog) {
    const mediaSource = window.ManagedMediaSource || window.MediaSource;
    appendLog("INFO", "Checking this browser's MediaSource codec support before parsing the MKV.", {
        secureContext: window.isSecureContext,
        mediaSourceAvailable: Boolean(mediaSource),
        mediaSourceTypeCheckAvailable: Boolean(mediaSource?.isTypeSupported),
        mediaCapabilitiesAvailable: Boolean(navigator.mediaCapabilities?.decodingInfo),
        videoDecoderAvailable: typeof window.VideoDecoder === "function",
        userAgent: navigator.userAgent,
    });

    if (!mediaSource?.isTypeSupported) {
        appendLog("ERROR", "MediaSource.isTypeSupported() is unavailable in this browser.");
        return;
    }

    const candidates = [
        {kind: "video", label: "HEVC Main 8-bit", codec: "hvc1.1.6.L120.B0"},
        {kind: "video", label: "HEVC Main 10-bit · level 4.1", codec: "hvc1.2.4.L123.B0"},
        {kind: "video", label: "HEVC Main 10-bit · level 4.2", codec: "hvc1.2.4.L126.B0"},
        {kind: "video", label: "HEVC Main 10-bit · level 5.1", codec: "hvc1.2.4.L153.B0"},
        {kind: "video", label: "H.264 High", codec: "avc1.640028"},
        {kind: "video", label: "VP9 Profile 0", codec: "vp09.00.40.08"},
        {kind: "audio", label: "AC-3", codec: "ac-3"},
        {kind: "audio", label: "E-AC-3", codec: "ec-3"},
        {kind: "audio", label: "AAC-LC", codec: "mp4a.40.2"},
        {kind: "audio", label: "Opus", codec: "opus"},
        {kind: "audio", label: "MP3", codec: "mp3"},
        {kind: "audio", label: "FLAC", codec: "flac"},
        {kind: "audio", label: "Vorbis", codec: "vorbis"},
    ];

    for (const candidate of candidates) {
        const mimeType = candidate.kind + '/mp4; codecs="' + candidate.codec + '"';
        let mseSupported = false;
        try {
            mseSupported = Boolean(mediaSource.isTypeSupported(mimeType));
        } catch (error) {
            appendLog("WARN", "MediaSource codec check threw an exception.", {
                codec: candidate.label,
                mimeType,
                error: error?.message || String(error),
            });
        }

        appendLog(mseSupported ? "SUCCESS" : "WARN", "MediaSource codec support candidate.", {
            codec: candidate.label,
            mimeType,
            supported: mseSupported,
        });

        if (!navigator.mediaCapabilities?.decodingInfo) continue;
        const codecConfig = {contentType: mimeType};
        if (candidate.kind === "video") {
            Object.assign(codecConfig, {
                width: 1920,
                height: 1080,
                bitrate: 20000000,
                framerate: 60,
            });
        } else {
            Object.assign(codecConfig, {
                channels: candidate.codec === "ac-3" || candidate.codec === "ec-3" ? "6" : "2",
                bitrate: candidate.codec === "ac-3" || candidate.codec === "ec-3" ? 640000 : 192000,
                samplerate: 48000,
            });
        }

        try {
            const result = await navigator.mediaCapabilities.decodingInfo({
                type: "media-source",
                [candidate.kind]: codecConfig,
            });
            appendLog(result.supported ? "SUCCESS" : "WARN", "MediaCapabilities codec estimate.", {
                codec: candidate.label,
                supported: Boolean(result.supported),
                smooth: Boolean(result.smooth),
                powerEfficient: Boolean(result.powerEfficient),
            });
        } catch (error) {
            appendLog("WARN", "MediaCapabilities query could not evaluate this candidate.", {
                codec: candidate.label,
                error: error?.message || String(error),
            });
        }
    }

    appendLog("INFO", "Codec preflight uses standard MP4/MSE codec candidates because Shaka repackages MKV tracks for browser playback. These are browser capability probes, not extracted metadata from this file.");
}

const inputClass = "h-11 min-w-0 flex-1 rounded-lg border border-white/10 bg-[#0b100d] px-3 text-sm text-white outline-none placeholder:text-white/30 focus:border-emerald-500/60 disabled:opacity-40";
const buttonClass = "inline-flex h-11 items-center justify-center rounded-lg border border-white/10 bg-white/[0.07] px-4 text-sm font-medium text-white transition hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-40";
const primaryButtonClass = "inline-flex h-11 items-center justify-center rounded-lg border border-emerald-500/40 bg-emerald-700 px-5 text-sm font-semibold text-white transition hover:bg-emerald-600 disabled:cursor-not-allowed disabled:opacity-40";

export default function ShakaMkvLab() {
    const navigate = useNavigate();
    const videoRef = useRef(null);
    const playerRef = useRef(null);
    const logAreaRef = useRef(null);
    const logsRef = useRef([]);
    const metricsTimerRef = useRef(null);

    const [fileId, setFileId] = useState("");
    const [loading, setLoading] = useState(false);
    const [loaded, setLoaded] = useState(false);
    const [logs, setLogs] = useState([]);
    const [tracks, setTracks] = useState({audio: [], video: [], text: []});
    const [selectedTracks, setSelectedTracks] = useState({audio: "", video: "", text: ""});
    const [rangeStatus, setRangeStatus] = useState("Not tested");
    const [decodedFrames, setDecodedFrames] = useState(null);
    const [droppedFrames, setDroppedFrames] = useState(null);
    const [playing, setPlaying] = useState(false);

    const appendLog = (level, message, details) => {
        const timestamp = new Date().toISOString();
        const extra = details === undefined ? "" : " | " + cleanLogValue(details);
        const line = "[" + timestamp + "] [" + level + "] " + cleanLogValue(message) + extra;
        logsRef.current = [...logsRef.current, line].slice(-600);
        setLogs(logsRef.current);
    };

    const refreshTracks = (player, announce) => {
        const audio = player.getAudioTracks ? player.getAudioTracks() : [];
        const video = player.getVideoTracks ? player.getVideoTracks() : [];
        const text = player.getTextTracks ? player.getTextTracks() : [];
        setTracks({audio, video, text});
        const activeAudio = audio.find((track) => track.active);
        const activeVideo = video.find((track) => track.active);
        const activeText = text.find((track) => track.active);
        setSelectedTracks({
            audio: activeAudio ? String(activeAudio.id) : "",
            video: activeVideo ? String(activeVideo.id) : "",
            text: activeText ? String(activeText.id) : "",
        });

        if (announce) {
            appendLog("INFO", "Tracks reported by Shaka", {
                audio: audio.length,
                video: video.length,
                subtitles: text.length,
            });
            [...video.map((track, index) => ({track, kind: "video", index})),
                ...audio.map((track, index) => ({track, kind: "audio", index})),
                ...text.map((track, index) => ({track, kind: "subtitle", index}))].forEach((item) => {
                const track = item.track;
                appendLog("TRACK", item.kind + " #" + (track.id ?? item.index), {
                    label: track.label || "",
                    language: track.language || "",
                    codecs: track.codecs || "",
                    mimeType: track.mimeType || "",
                    width: track.width || null,
                    height: track.height || null,
                    channels: track.channelsCount || null,
                    active: Boolean(track.active),
                    roles: track.roles || [],
                });
            });

            if (!audio.length) appendLog("WARN", "Shaka did not expose an audio track for this file.");
            if (!video.length) appendLog("ERROR", "Shaka did not expose a video track for this file.");
            if (!text.length) appendLog("WARN", "Shaka exposed no text subtitle tracks. Bitmap PGS subtitles may not be supported by this MKV parser; this does not prove the file contains no subtitles.");
        }

        return {audio, video, text};
    };

    const checkByteRanges = async (streamUrl) => {
        appendLog("INFO", "Checking HTTP byte-range support.");
        const response = await fetch(streamUrl, {
            method: "GET",
            headers: {Range: "bytes=0-1"},
            cache: "no-store",
            credentials: "omit",
        });
        const contentRange = response.headers.get("content-range") || "";
        const contentLength = response.headers.get("content-length") || "";
        await response.body?.cancel().catch(() => {});

        if (response.status === 206 && /^bytes 0-1\/\d+$/i.test(contentRange)) {
            setRangeStatus("Pass · HTTP 206");
            appendLog("SUCCESS", "Byte-range request passed.", {status: response.status, contentRange, contentLength});
            return;
        }

        setRangeStatus("Failed · HTTP " + response.status);
        appendLog(response.ok ? "WARN" : "ERROR", "Byte-range response was not the expected HTTP 206.", {
            status: response.status,
            contentRange: contentRange || "missing",
            contentLength: contentLength || "not provided",
        });
        if (!response.ok) throw new Error("The stream endpoint returned HTTP " + response.status + " to the byte-range request.");
    };

    const runMediaCapabilities = async (discovered) => {
        if (!navigator.mediaCapabilities?.decodingInfo) {
            appendLog("WARN", "MediaCapabilities API is unavailable in this browser.");
            return;
        }

        const candidates = [
            ...discovered.video.map((track, index) => ({kind: "video", index, track})),
            ...discovered.audio.map((track, index) => ({kind: "audio", index, track})),
        ];

        if (!candidates.length) {
            appendLog("WARN", "No audio/video tracks were available for MediaCapabilities checks.");
            return;
        }

        appendLog("INFO", "Checking browser codec capability estimates.", {streams: candidates.length});
        for (const candidate of candidates) {
            const track = candidate.track;
            const mimeType = track.mimeType || (candidate.kind === "video" ? "video/mp4" : "audio/mp4");
            const codecs = track.codecs || "";
            if (!codecs) {
                appendLog("WARN", candidate.kind + " track has no codec string; MediaCapabilities check skipped.", {
                    trackId: track.id,
                    mimeType,
                });
                continue;
            }

            const contentType = mimeType.includes("codecs=")
                ? mimeType
                : mimeType + '; codecs="' + codecs + '"';
            const config = {contentType};
            if (candidate.kind === "video") {
                config.width = Number(track.width) || 1920;
                config.height = Number(track.height) || 1080;
                config.bitrate = Number(track.bandwidth) || 8000000;
                config.framerate = Number(track.frameRate) || 30;
            } else {
                config.channels = String(track.channelsCount || 2);
                config.bitrate = Number(track.bandwidth) || 192000;
                config.samplerate = Number(track.audioSamplingRate) || 48000;
            }

            try {
                const result = await navigator.mediaCapabilities.decodingInfo({
                    type: "media-source",
                    [candidate.kind]: config,
                });
                appendLog(result.supported ? "SUCCESS" : "WARN", candidate.kind + " codec capability estimate.", {
                    trackId: track.id,
                    contentType,
                    supported: Boolean(result.supported),
                    smooth: Boolean(result.smooth),
                    powerEfficient: Boolean(result.powerEfficient),
                });
            } catch (error) {
                appendLog("WARN", candidate.kind + " MediaCapabilities query failed.", {
                    trackId: track.id,
                    contentType,
                    error: error.message || String(error),
                });
            }
        }
        appendLog("INFO", "MediaCapabilities results are estimates. They do not prove that the MKV demuxer or actual playback will work.");
    };

    const runSeekTest = async () => {
        const video = videoRef.current;
        if (!video || !Number.isFinite(video.duration) || video.duration < 4) {
            appendLog("WARN", "Automatic seek test skipped because the browser did not expose a usable duration.");
            return;
        }

        const originalTime = Number.isFinite(video.currentTime) ? video.currentTime : 0;
        const target = Math.max(1, Math.min(video.duration - 1, video.duration * 0.6));
        appendLog("INFO", "Attempting automatic seek test.", {
            durationSeconds: Math.round(video.duration),
            targetSeconds: Math.round(target),
        });

        try {
            const seeked = new Promise((resolve) => {
                let settled = false;
                const finish = (value) => {
                    if (settled) return;
                    settled = true;
                    window.clearTimeout(timer);
                    resolve(value);
                };
                const timer = window.setTimeout(() => finish(false), 10000);
                video.addEventListener("seeked", () => finish(true), {once: true});
            });

            video.currentTime = target;
            const passed = await seeked && Math.abs(video.currentTime - target) < 2;
            if (passed) {
                appendLog("SUCCESS", "Automatic seek test passed.", {landedAtSeconds: Number(video.currentTime.toFixed(2))});
                video.currentTime = originalTime;
            } else {
                appendLog("ERROR", "Automatic seek test failed or timed out.", {
                    requestedSeconds: Number(target.toFixed(2)),
                    actualSeconds: Number(video.currentTime.toFixed(2)),
                });
            }
        } catch (error) {
            appendLog("ERROR", "Automatic seek test threw an error.", error.message || String(error));
        }
    };

    const runTest = async () => {
        const id = fileId.trim();
        logsRef.current = [];
        setLogs([]);
        setLoading(true);
        setLoaded(false);
        setPlaying(false);
        setTracks({audio: [], video: [], text: []});
        setSelectedTracks({audio: "", video: "", text: ""});
        setRangeStatus("Checking…");
        setDecodedFrames(null);
        setDroppedFrames(null);

        appendLog("INFO", "StoreLimitless Shaka MKV test started.", {
            fileId: id,
            browser: browserDetails(),
            shakaVersion: SHAKA_VERSION,
        });

        if (!/^\d+$/.test(id)) {
            appendLog("ERROR", "Enter a numeric StoreLimitless file ID.");
            setLoading(false);
            return;
        }

        try {
            if (metricsTimerRef.current) {
                window.clearInterval(metricsTimerRef.current);
                metricsTimerRef.current = null;
            }
            if (playerRef.current) {
                const oldPlayer = playerRef.current;
                playerRef.current = null;
                await oldPlayer.destroy();
                appendLog("INFO", "Previous Shaka player instance was released.");
            }
            if (videoRef.current) {
                videoRef.current.pause();
                videoRef.current.removeAttribute("src");
                videoRef.current.load();
            }

            const token = getToken();
            if (!token) throw new Error("Your StoreLimitless login has expired. Sign in again.");

            appendLog("INFO", "Requesting an authenticated private stream link for file " + id + ".");
            const linkResponse = await fetch(API_URL + "/auth/file/" + encodeURIComponent(id) + "/private-stream-link", {
                method: "POST",
                headers: {Authorization: "Bearer " + token},
                cache: "no-store",
            });
            const linkData = await linkResponse.json().catch(() => ({}));

            if (linkResponse.status === 401) {
                endAuthSession(token);
                throw new Error("StoreLimitless returned HTTP 401. Sign in again.");
            }
            if (!linkResponse.ok) {
                throw new Error(linkData.detail || "Could not prepare the private stream (HTTP " + linkResponse.status + ").");
            }
            if (!linkData.public_token) throw new Error("The API response did not contain a private stream token.");

            appendLog("SUCCESS", "Private stream link created. The signed token is intentionally hidden from logs.");
            const streamUrl = API_URL + "/public/stream/" + encodeURIComponent(linkData.public_token);

            await checkByteRanges(streamUrl);

            appendLog("INFO", "Loading Shaka Player " + SHAKA_VERSION + " experimental MKV build.");
            const shaka = await loadShaka();
            shaka.polyfill.installAll();
            appendLog("SUCCESS", "Shaka experimental bundle loaded.");

            await runBrowserCodecPreflight(appendLog);
            await inspectMkvTracks(shaka, streamUrl, appendLog);

            if (!videoRef.current) throw new Error("The test video element is not mounted.");
            const player = new shaka.Player();
            playerRef.current = player;
            await player.attach(videoRef.current);
            appendLog("SUCCESS", "Shaka attached to the browser video element.");

            const networkingEngine = player.getNetworkingEngine?.();
            if (networkingEngine?.registerRequestFilter) {
                networkingEngine.registerRequestFilter((type, request) => {
                    const rangeHeader = Object.entries(request.headers || {})
                        .find(([name]) => name.toLowerCase() === "range");
                    appendLog("NETWORK", "Shaka request started.", {
                        requestType: requestTypeLabel(shaka, type),
                        method: request.method || "GET",
                        range: rangeHeader ? rangeHeader[1] : "no Range header",
                    });
                });
            }
            if (networkingEngine?.registerResponseFilter) {
                networkingEngine.registerResponseFilter((type, response) => {
                    const byteLength = response.data?.byteLength ?? response.data?.length ?? null;
                    appendLog(response.status >= 200 && response.status < 300 ? "NETWORK" : "WARN",
                        "Shaka network response received.", {
                            requestType: requestTypeLabel(shaka, type),
                            status: response.status ?? null,
                            contentRange: responseHeader(response.headers, "content-range") || "not provided",
                            contentLength: responseHeader(response.headers, "content-length") || "not provided",
                            acceptRanges: responseHeader(response.headers, "accept-ranges") || "not provided",
                            contentType: responseHeader(response.headers, "content-type") || "not provided",
                            receivedBytes: byteLength,
                        });
                });
            } else {
                appendLog("WARN", "Shaka response filters are unavailable; response status and byte counts may not be logged.");
            }

            if (networkingEngine?.addEventListener) {
                networkingEngine.addEventListener("retry", (event) => {
                    appendLog("WARN", "Shaka is retrying a network request.", {
                        error: shakaErrorDetails(event.error || {}, shaka),
                    });
                });
            }

            player.addEventListener("error", (event) => {
                appendLog("ERROR", "Shaka emitted a playback error.", shakaErrorDetails(event.detail || {}, shaka));
            });
            player.addEventListener("trackschanged", () => refreshTracks(player, true));
            player.addEventListener("variantchanged", () => refreshTracks(player, false));
            player.addEventListener("adaptation", () => refreshTracks(player, false));
            player.addEventListener("loading", () => appendLog("INFO", "Shaka started loading the MKV stream."));
            player.addEventListener("streaming", () => appendLog("INFO", "Shaka entered streaming state."));

            appendLog("INFO", "Calling Shaka load() for the MKV stream. The signed URL is not logged.");
            await player.load(streamUrl);
            setLoaded(true);
            appendLog("SUCCESS", "Shaka load() completed successfully.", {
                durationSeconds: Number.isFinite(videoRef.current.duration) ? Math.round(videoRef.current.duration) : null,
                readyState: videoRef.current.readyState,
            });

            const discovered = refreshTracks(player, true);
            await runMediaCapabilities(discovered);
            await runSeekTest();

            appendLog("INFO", "Automatic checks completed. Press Play in the player to verify audible sound; the browser cannot confirm what comes out of your speakers.");
            appendLog("INFO", "Check audio and subtitle selectors below. Subtitle tracks not exposed by Shaka cannot be selected here; PGS bitmap subtitles may be absent from the MKV parser.");
            metricsTimerRef.current = window.setInterval(() => {
                const video = videoRef.current;
                const currentPlayer = playerRef.current;
                if (!video || !currentPlayer) return;
                const quality = video.getVideoPlaybackQuality ? video.getVideoPlaybackQuality() : null;
                const stats = currentPlayer.getStats ? currentPlayer.getStats() : {};
                const decoded = quality && Number.isFinite(quality.totalVideoFrames)
                    ? quality.totalVideoFrames
                    : Number.isFinite(stats.decodedFrames) ? stats.decodedFrames : null;
                const dropped = quality && Number.isFinite(quality.droppedVideoFrames)
                    ? quality.droppedVideoFrames
                    : Number.isFinite(stats.droppedFrames) ? stats.droppedFrames : null;
                setDecodedFrames(decoded);
                setDroppedFrames(dropped);
            }, 2000);
        } catch (error) {
            const isShakaError = error && typeof error === "object"
                && (typeof error.code === "number" || Array.isArray(error.data));
            appendLog("ERROR", "Test stopped because a step failed.", isShakaError
                ? shakaErrorDetails(error, window.shaka)
                : {name: error?.name || "Error", message: error?.message || String(error)});
            setRangeStatus((current) => current === "Checking…" ? "Not completed" : current);
        } finally {
            setLoading(false);
        }
    };

    const selectTrack = (kind, value) => {
        const player = playerRef.current;
        if (!player) return;
        const collection = kind === "audio" ? player.getAudioTracks()
            : kind === "video" ? player.getVideoTracks()
                : player.getTextTracks();

        try {
            if (kind === "text" && !value) {
                player.selectTextTrack(null);
                setSelectedTracks((current) => ({...current, text: ""}));
                appendLog("SUCCESS", "Subtitles turned off.");
                return;
            }

            const track = collection.find((item) => String(item.id) === String(value));
            if (!track) throw new Error("The selected track ID is no longer available.");

            if (kind === "audio") player.selectAudioTrack(track, 3);
            else if (kind === "video") player.selectVideoTrack(track, true, 3);
            else {
                player.selectTextTrack(track);
                player.setTextTrackVisibility?.(true);
            }

            setSelectedTracks((current) => ({...current, [kind]: String(track.id)}));
            appendLog("SUCCESS", "Requested " + kind + " track selection.", {
                trackId: track.id,
                language: track.language || "",
                codecs: track.codecs || "",
                label: track.label || "",
            });
        } catch (error) {
            appendLog("ERROR", "Could not select " + kind + " track.", error.message || String(error));
        }
    };

    const copyLogs = async () => {
        const text = logsRef.current.join("\n");
        if (!text) return;
        try {
            await navigator.clipboard.writeText(text);
            appendLog("SUCCESS", "Logs copied to clipboard.");
        } catch {
            if (logAreaRef.current) {
                logAreaRef.current.focus();
                logAreaRef.current.select();
                const copied = document.execCommand("copy");
                appendLog(copied ? "SUCCESS" : "WARN", copied
                    ? "Logs copied to clipboard using the compatibility fallback."
                    : "Clipboard access was blocked. Select the log text and copy it manually.");
            }
        }
    };

    const clearLogs = () => {
        logsRef.current = [];
        setLogs([]);
    };

    useEffect(() => () => {
        if (metricsTimerRef.current) window.clearInterval(metricsTimerRef.current);
        const player = playerRef.current;
        playerRef.current = null;
        if (player) void player.destroy();
    }, []);

    const onVideoPlaying = () => {
        setPlaying(true);
        appendLog("SUCCESS", "Video playback started.", {
            currentTimeSeconds: Number((videoRef.current?.currentTime || 0).toFixed(2)),
            muted: Boolean(videoRef.current?.muted),
            volume: videoRef.current?.volume ?? null,
        });
    };

    const onVideoPause = () => {
        setPlaying(false);
        appendLog("INFO", "Video playback paused.");
    };

    const onVideoError = () => {
        const mediaError = videoRef.current?.error;
        appendLog("ERROR", "Browser media element reported an error.", {
            code: mediaError?.code ?? null,
            message: mediaError?.message || "No browser media error message was provided.",
        });
    };

    const onVideoWaiting = () => appendLog("WARN", "Browser video element is waiting for media data.");
    const onVideoCanPlay = () => appendLog("SUCCESS", "Browser video element reports canplay.");

    return <main className="min-h-screen bg-[#090d0a] px-4 py-5 text-white sm:px-6">
        <div className="mx-auto flex max-w-5xl flex-col gap-4">
            <header className="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <div className="flex items-center gap-2 text-[11px] tracking-wide text-emerald-300">
                        <span className="h-2 w-2 rounded-full bg-emerald-400"/>
                        ISOLATED TEST · PRODUCTION PLAYER UNCHANGED
                    </div>
                    <h1 className="mt-2 text-2xl font-semibold tracking-tight">MKV playback test</h1>
                    <p className="mt-1 text-sm text-white/55">Enter a file ID. The page runs the checks and records the results.</p>
                </div>
                <button type="button" className={buttonClass} onClick={() => navigate("/home")}>Back to files</button>
            </header>

            <section className="rounded-xl border border-white/10 bg-[#111713] p-4">
                <label className="mb-2 block text-sm font-medium text-white/80" htmlFor="shaka-file-id">StoreLimitless file ID</label>
                <div className="flex flex-col gap-2 sm:flex-row">
                    <input
                        id="shaka-file-id"
                        className={inputClass}
                        value={fileId}
                        onChange={(event) => setFileId(event.target.value)}
                        placeholder="Enter file ID"
                        inputMode="numeric"
                        disabled={loading}
                    />
                    <button type="button" className={primaryButtonClass} disabled={loading || !fileId.trim()} onClick={() => void runTest()}>
                        {loading ? "Testing…" : "Run test"}
                    </button>
                </div>
                <p className="mt-2 text-xs leading-5 text-white/40">Uses your current StoreLimitless login. The private stream token and signed URL are never written to the log.</p>
            </section>

            <section className="overflow-hidden rounded-xl border border-white/10 bg-black">
                <video
                    ref={videoRef}
                    className="aspect-video max-h-[65vh] w-full bg-black"
                    controls
                    playsInline
                    onPlaying={onVideoPlaying}
                    onPause={onVideoPause}
                    onError={onVideoError}
                    onWaiting={onVideoWaiting}
                    onCanPlay={onVideoCanPlay}
                />
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/10 bg-[#111713] px-4 py-3 text-xs text-white/60">
                    <span>{loaded ? (playing ? "Playing" : "Stream loaded") : loading ? "Test in progress" : "No test loaded"}</span>
                    <span>Range: {rangeStatus}</span>
                    <span>Frames: {decodedFrames ?? "—"} decoded · {droppedFrames ?? "—"} dropped</span>
                </div>
            </section>

            {loaded && <section className="rounded-xl border border-white/10 bg-[#111713] p-4">
                <h2 className="mb-3 text-sm font-semibold">Tracks discovered by Shaka</h2>
                <div className="grid gap-3 sm:grid-cols-3">
                    {[
                        {kind: "audio", title: "Audio", options: tracks.audio},
                        {kind: "video", title: "Video", options: tracks.video},
                        {kind: "text", title: "Subtitles", options: tracks.text},
                    ].map((item) => (
                        <label key={item.kind} className="block text-xs text-white/60">
                            {item.title} · {item.options.length} found
                            <select
                                className="mt-1 h-10 w-full rounded-lg border border-white/10 bg-[#0b100d] px-2 text-sm text-white outline-none focus:border-emerald-500/60"
                                value={selectedTracks[item.kind]}
                                onChange={(event) => selectTrack(item.kind, event.target.value)}
                            >
                                {item.kind === "text"
                                    ? <option value="">Off</option>
                                    : <option value="">Choose track…</option>}
                                {item.options.map((track, index) => (
                                    <option key={item.kind + "-" + track.id} value={String(track.id)}>
                                        {trackLabel(track, item.title, index)}
                                    </option>
                                ))}
                            </select>
                        </label>
                    ))}
                </div>
                <p className="mt-3 text-xs leading-5 text-white/40">Press Play and listen to verify sound. The browser can report track discovery and player errors, but it cannot confirm that sound physically reaches your speakers.</p>
            </section>}

            <section className="rounded-xl border border-white/10 bg-[#111713] p-4">
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                    <div>
                        <h2 className="font-semibold">Test log</h2>
                        <p className="mt-1 text-xs text-white/45">Successes, warnings, discovered tracks, and errors appear here.</p>
                    </div>
                    <div className="flex gap-2">
                        <button type="button" className={buttonClass} disabled={!logs.length} onClick={() => void copyLogs()}>Copy logs</button>
                        <button type="button" className={buttonClass} disabled={!logs.length || loading} onClick={clearLogs}>Clear</button>
                    </div>
                </div>
                <textarea
                    ref={logAreaRef}
                    className="min-h-[320px] w-full resize-y rounded-lg border border-white/10 bg-[#080b09] p-3 font-mono text-xs leading-5 text-emerald-100/90 outline-none focus:border-emerald-500/50"
                    value={logs.join("\n")}
                    readOnly
                    spellCheck={false}
                    placeholder="Run a test and its detailed log will appear here."
                    rows={18}
                />
                <p className="mt-2 text-[11px] text-white/35">The log is kept in this page only. Copy it and paste it into the chat when a test fails.</p>
            </section>

            <p className="text-center text-[11px] leading-5 text-white/30">Shaka Player {SHAKA_VERSION} experimental build. This is a separate test page and does not change the production player, backend streaming, or Android Media3.</p>
        </div>
    </main>;
}
