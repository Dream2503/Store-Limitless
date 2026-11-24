import {useCallback, useEffect, useMemo, useRef, useState} from "react";
import {useNavigate} from "react-router-dom";
import {API_URL} from "../api.js";
import {endAuthSession, getToken} from "./dashboard/utils.js";

const SHAKA_VERSION = "5.3.6";
const SHAKA_EXPERIMENTAL_URL = "https://cdn.jsdelivr.net/npm/shaka-player@" + SHAKA_VERSION + "/dist/shaka-player.experimental.js";
let shakaLoadPromise = null;

function loadShakaExperimental() {
    if (window.shaka && window.shaka.Player) return Promise.resolve(window.shaka);
    if (shakaLoadPromise) return shakaLoadPromise;

    shakaLoadPromise = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = SHAKA_EXPERIMENTAL_URL;
        script.async = true;
        script.crossOrigin = "anonymous";
        script.onload = () => {
            if (window.shaka && window.shaka.Player) resolve(window.shaka);
            else reject(new Error("The experimental Shaka bundle loaded without exposing window.shaka."));
        };
        script.onerror = () => reject(new Error("Could not load the pinned Shaka experimental bundle from jsDelivr."));
        document.head.appendChild(script);
    }).catch((error) => {
        shakaLoadPromise = null;
        throw error;
    });

    return shakaLoadPromise;
}

function detectBrowser() {
    const ua = navigator.userAgent || "";
    const platform = navigator.userAgentData && navigator.userAgentData.platform
        ? navigator.userAgentData.platform
        : navigator.platform || "Unknown platform";
    let browser = "Unknown browser";
    if (/Edg\//.test(ua)) browser = "Microsoft Edge";
    else if (/Firefox\//.test(ua)) browser = "Firefox";
    else if (/Chrome\//.test(ua) && !/Chromium\//.test(ua)) browser = "Google Chrome";
    else if (/Chromium\//.test(ua)) browser = "Chromium";
    else if (/Safari\//.test(ua)) browser = "Safari";
    return {browser, platform, userAgent: ua};
}

function parseFrameRate(value) {
    if (typeof value !== "string") return Number(value) > 0 ? Number(value) : 30;
    const parts = value.split("/").map(Number);
    if (parts.length === 2 && Number.isFinite(parts[0]) && parts[1] > 0) return parts[0] / parts[1];
    return Number(value) > 0 ? Number(value) : 30;
}

function hevcCodecCandidate(stream) {
    const profile = String(stream.profile || "").toLowerCase();
    const pixelFormat = String(stream.pix_fmt || "").toLowerCase();
    const isMain10 = profile.includes("main 10") || /10le|10be/.test(pixelFormat);
    const level = Number(stream.level);
    const levelIdc = Number.isFinite(level) && level > 0 ? Math.round(level) : 153;
    const tag = stream.codec_tag_string === "hev1" ? "hev1" : "hvc1";
    return {
        codec: isMain10 ? tag + ".2.4.L" + levelIdc + ".B0" : tag + ".1.6.L" + levelIdc + ".B0",
        description: isMain10 ? "HEVC Main 10 (10-bit)" : "HEVC Main / unknown profile",
        confidence: stream.profile || stream.pix_fmt ? "candidate derived from ffprobe metadata" : "generic candidate; SPS/VPS not inspected",
    };
}

function audioCodecString(name) {
    const codecs = {
        aac: "mp4a.40.2",
        ac3: "ac-3",
        eac3: "ec-3",
        opus: "opus",
        mp3: "mp3",
        flac: "flac",
        vorbis: "vorbis",
    };
    return codecs[String(name || "").toLowerCase()] || "";
}

function createManualStream(id, codecType) {
    return {
        id,
        index: String(id - 1),
        codec_type: codecType,
        codec_name: "",
        profile: "",
        pix_fmt: "",
        codec_tag_string: "",
        level: "",
        width: "",
        height: "",
        avg_frame_rate: "",
        bit_rate: "",
        channels: "",
        sample_rate: "",
        language: "",
    };
}

function describeTrack(track, index) {
    const resolution = track.width > 0 && track.height > 0 ? track.width + "×" + track.height : "";
    const channels = track.channelsCount ? track.channelsCount + " ch" : "";
    return [track.label, track.language, resolution, channels, track.codecs]
        .filter(Boolean).join(" · ") || "Track " + (index + 1);
}

function Pill({value}) {
    const text = String(value || "Not tested");
    const lower = text.toLowerCase();
    const color = /fail|unsupported|error|missing/.test(lower)
        ? "border-red-500/30 bg-red-500/10 text-red-200"
        : /not present|not tested|not loaded|not checked|unknown/.test(lower)
            ? "border-amber-500/30 bg-amber-500/10 text-amber-100"
            : /pass|supported|playing|loaded|present/.test(lower)
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-200"
                : "border-amber-500/30 bg-amber-500/10 text-amber-100";
    return <span className={"inline-flex max-w-full items-center rounded-full border px-2 py-1 text-[11px] " + color}>{text}</span>;
}

const inputClass = "mt-1 h-10 w-full rounded-lg border border-white/10 bg-[#0b100d] px-3 text-sm text-white outline-none focus:border-emerald-500/60 disabled:opacity-40";
const buttonClass = "inline-flex h-10 items-center justify-center rounded-lg border border-white/10 bg-white/[0.06] px-4 text-sm font-medium text-white transition hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-40";
const primaryButtonClass = "inline-flex h-10 items-center justify-center rounded-lg border border-emerald-500/40 bg-emerald-700 px-4 text-sm font-semibold text-white transition hover:bg-emerald-600 disabled:cursor-not-allowed disabled:opacity-40";
const panelClass = "rounded-xl border border-white/10 bg-[#111713] p-4";

export default function ShakaMkvLab() {
    const navigate = useNavigate();
    const videoRef = useRef(null);
    const playerRef = useRef(null);
    const metricsTimerRef = useRef(null);

    const [fileId, setFileId] = useState("");
    const [fileName, setFileName] = useState("");
    const [manualUrl, setManualUrl] = useState("");
    const [loading, setLoading] = useState(false);
    const [message, setMessage] = useState("Choose a StoreLimitless file ID to begin.");
    const [error, setError] = useState("");
    const [rangeStatus, setRangeStatus] = useState("Not tested");
    const [loaded, setLoaded] = useState(false);
    const [playing, setPlaying] = useState(false);
    const [hasPlayed, setHasPlayed] = useState(false);
    const [tracks, setTracks] = useState({audio: [], video: [], text: []});
    const [selectedTracks, setSelectedTracks] = useState({audio: "", video: "", text: ""});
    const [inspection, setInspection] = useState(null);
    const [inspectionError, setInspectionError] = useState("");
    const [manualFileName, setManualFileName] = useState("");
    const [manualCues, setManualCues] = useState("unknown");
    const [manualStreams, setManualStreams] = useState([createManualStream(1, "video")]);
    const nextManualStreamId = useRef(2);
    const [capabilities, setCapabilities] = useState([]);
    const [capabilityMessage, setCapabilityMessage] = useState("Enter the file's stream codecs below to query this browser.");
    const [droppedFrames, setDroppedFrames] = useState(null);
    const [decodedFrames, setDecodedFrames] = useState(null);
    const [seekResult, setSeekResult] = useState("Not tested");
    const [audioSwitchResult, setAudioSwitchResult] = useState("Not tested");
    const [videoSwitchResult, setVideoSwitchResult] = useState("Not tested");
    const [textSubtitleResult, setTextSubtitleResult] = useState("Not tested");
    const [audioSyncResult, setAudioSyncResult] = useState("Not tested");
    const [pgsResult, setPgsResult] = useState("Expected unsupported by documented MKV subtitle list");
    const [results, setResults] = useState([]);

    const browser = useMemo(() => detectBrowser(), []);

    const refreshTracks = useCallback(() => {
        const player = playerRef.current;
        if (!player) return;
        const audio = player.getAudioTracks ? player.getAudioTracks() : [];
        const video = player.getVideoTracks ? player.getVideoTracks() : [];
        const text = player.getTextTracks ? player.getTextTracks() : [];
        setTracks({audio, video, text});
        setSelectedTracks({
            audio: String((audio.find((track) => track.active) || {}).id || ""),
            video: String((video.find((track) => track.active) || {}).id || ""),
            text: String((text.find((track) => track.active) || {}).id || ""),
        });
    }, []);

    useEffect(() => {
        return () => {
            if (metricsTimerRef.current) window.clearInterval(metricsTimerRef.current);
            const player = playerRef.current;
            playerRef.current = null;
            if (player) void player.destroy();
        };
    }, []);

    const checkByteRanges = useCallback(async (url) => {
        try {
            const response = await fetch(url, {
                method: "GET",
                headers: {Range: "bytes=0-1"},
                cache: "no-store",
                credentials: "omit",
            });
            const contentRange = response.headers.get("content-range") || "";
            await response.body?.cancel();
            const passed = response.status === 206 && /^bytes 0-1\/\d+$/i.test(contentRange);
            const result = passed
                ? "Pass · HTTP 206 · " + contentRange
                : "Fail · HTTP " + response.status + " · Content-Range " + (contentRange || "not exposed");
            setRangeStatus(result);
            return result;
        } catch (rangeError) {
            const result = "Could not verify · " + (rangeError.message || "CORS or network error");
            setRangeStatus(result);
            return result;
        }
    }, []);

    const runCapabilities = useCallback(async (report) => {
        if (!report) {
            setCapabilityMessage("Load an ffprobe inspection JSON first.");
            return;
        }
        if (!navigator.mediaCapabilities || !navigator.mediaCapabilities.decodingInfo) {
            setCapabilityMessage("navigator.mediaCapabilities.decodingInfo() is unavailable in this browser.");
            setCapabilities([]);
            return;
        }

        const tests = [];
        (report.ffprobe.streams || []).forEach((stream) => {
            if (stream.codec_type === "video") {
                const name = String(stream.codec_name || "").toLowerCase();
                let codec = "";
                let description = name;
                if (name === "hevc") {
                    const candidate = hevcCodecCandidate(stream);
                    codec = candidate.codec;
                    description = candidate.description + " · " + candidate.confidence;
                } else if (name === "h264") {
                    codec = /^avc1/i.test(stream.codec_tag_string || "") ? stream.codec_tag_string : "avc1.640028";
                    description = "H.264 video";
                } else if (name === "av1") {
                    codec = "av01.0.08M.08";
                } else if (name === "vp9") {
                    codec = "vp09.00.40.08";
                } else if (name === "vp8") {
                    codec = "vp8";
                }
                if (!codec) return;
                tests.push({
                    kind: "video",
                    index: stream.index,
                    description,
                    contentType: "video/mp4; codecs=\"" + codec + "\"",
                    config: {
                        width: Number(stream.width) || 1920,
                        height: Number(stream.height) || 1080,
                        bitrate: Number(stream.bit_rate) || 8000000,
                        framerate: parseFrameRate(stream.avg_frame_rate || stream.r_frame_rate),
                    },
                });
            } else if (stream.codec_type === "audio") {
                const codec = audioCodecString(stream.codec_name);
                if (!codec) return;
                const channels = Number(stream.channels) || 2;
                tests.push({
                    kind: "audio",
                    index: stream.index,
                    description: String(stream.codec_name || "audio").toUpperCase() + " audio",
                    contentType: "audio/mp4; codecs=\"" + codec + "\"",
                    config: {
                        channels: String(channels),
                        bitrate: Number(stream.bit_rate) || (channels >= 6 ? 640000 : 192000),
                        samplerate: Number(stream.sample_rate) || 48000,
                    },
                });
            }
        });

        setCapabilityMessage("Querying " + tests.length + " stream codec configurations for MSE playback…");
        const queried = [];
        for (const test of tests) {
            try {
                const result = await navigator.mediaCapabilities.decodingInfo({
                    type: "media-source",
                    [test.kind]: {
                        contentType: test.contentType,
                        ...test.config,
                    },
                });
                queried.push({
                    ...test,
                    supported: Boolean(result.supported),
                    smooth: Boolean(result.smooth),
                    powerEfficient: Boolean(result.powerEfficient),
                    error: "",
                });
            } catch (queryError) {
                queried.push({
                    ...test,
                    supported: false,
                    smooth: false,
                    powerEfficient: false,
                    error: queryError.message || String(queryError),
                });
            }
        }
        setCapabilities(queried);
        setCapabilityMessage(queried.length
            ? "These are MediaSource codec capability estimates, not proof that Shaka can demux or play this MKV. HEVC strings are candidates derived from ffprobe metadata."
            : "No supported audio/video codec strings could be mapped from this ffprobe report.");
    }, []);

    const updateManualStream = (id, field, value) => {
        setManualStreams((current) => current.map((stream) => (
            stream.id === id ? {...stream, [field]: value} : stream
        )));
    };

    const addManualStream = (codecType) => {
        const id = nextManualStreamId.current++;
        setManualStreams((current) => [...current, createManualStream(id, codecType)]);
    };

    const removeManualStream = (id) => {
        setManualStreams((current) => current.filter((stream) => stream.id !== id));
    };

    const applyManualInspection = async () => {
        try {
            const streams = manualStreams
                .filter((stream) => stream.codec_name.trim())
                .map((stream, position) => {
                    const result = {
                        index: Number.isFinite(Number(stream.index)) ? Number(stream.index) : position,
                        codec_type: stream.codec_type,
                        codec_name: stream.codec_name.trim().toLowerCase(),
                    };
                    ["profile", "pix_fmt", "codec_tag_string", "avg_frame_rate", "level"].forEach((field) => {
                        if (stream[field].trim()) result[field] = stream[field].trim();
                    });
                    ["width", "height", "bit_rate", "channels", "sample_rate"].forEach((field) => {
                        if (stream[field].trim() && Number.isFinite(Number(stream[field]))) {
                            result[field] = Number(stream[field]);
                        }
                    });
                    if (stream.language.trim()) result.tags = {language: stream.language.trim()};
                    return result;
                });

            if (!streams.length) {
                throw new Error("Enter at least one video, audio or subtitle codec before applying the file details.");
            }

            const normalized = {
                fileName: manualFileName.trim() || "Manually described MKV",
                fileSize: null,
                cuesPresent: manualCues === "present" ? true : manualCues === "missing" ? false : null,
                cuesEvidence: manualCues === "present"
                    ? "Manually reported as present by the tester."
                    : manualCues === "missing" ? "Manually reported as missing by the tester." : "",
                cuesTool: "Manual browser entry",
                cuesError: "",
                ffprobeError: "",
                ffprobe: {streams},
            };

            setInspection(normalized);
            setInspectionError("");
            setPgsResult(streams.some((stream) => stream.codec_name === "hdmv_pgs_subtitle")
                ? "Expected unsupported by documented MKV subtitle list"
                : "Not present in this file");
            await runCapabilities(normalized);
        } catch (manualError) {
            setInspectionError(manualError.message || String(manualError));
            setCapabilities([]);
        }
    };

    const requestPrivateStream = useCallback(async () => {
        const token = getToken();
        if (!token) throw new Error("Your StoreLimitless login has expired. Sign in again.");
        if (!/^\d+$/.test(fileId.trim())) throw new Error("Enter a numeric StoreLimitless file ID.");
        const response = await fetch(API_URL + "/auth/file/" + encodeURIComponent(fileId.trim()) + "/private-stream-link", {
            method: "POST",
            headers: {Authorization: "Bearer " + token},
            cache: "no-store",
        });
        const data = await response.json().catch(() => ({}));
        if (response.status === 401) {
            endAuthSession(token);
            throw new Error("Your StoreLimitless login expired. Sign in again.");
        }
        if (!response.ok) throw new Error(data.detail || "Could not prepare the private stream (HTTP " + response.status + ").");
        if (!data.public_token) throw new Error("The API did not return a private stream token.");
        return API_URL + "/public/stream/" + encodeURIComponent(data.public_token);
    }, [fileId]);

    const startPlayback = async () => {
        setLoading(true);
        setError("");
        setLoaded(false);
        setPlaying(false);
        setHasPlayed(false);
        setTracks({audio: [], video: [], text: []});
        setSelectedTracks({audio: "", video: "", text: ""});
        setDroppedFrames(null);
        setDecodedFrames(null);
        setSeekResult("Not tested");
        setAudioSwitchResult("Not tested");
        setVideoSwitchResult("Not tested");
        setTextSubtitleResult("Not tested");
        setAudioSyncResult("Not tested");
        setMessage("Preparing a private byte-range stream…");

        try {
            const url = manualUrl.trim() || await requestPrivateStream();
            if (!/^https?:\/\//i.test(url)) throw new Error("The stream URL must use HTTP or HTTPS.");
            setMessage("Checking the server's byte-range response…");
            await checkByteRanges(url);
            setMessage("Loading Shaka Player " + SHAKA_VERSION + " experimental build…");
            const shaka = await loadShakaExperimental();
            shaka.polyfill.installAll();

            if (!videoRef.current) throw new Error("The test video element is not ready.");
            if (metricsTimerRef.current) window.clearInterval(metricsTimerRef.current);
            if (playerRef.current) {
                const previous = playerRef.current;
                playerRef.current = null;
                await previous.destroy();
            }

            const player = new shaka.Player();
            playerRef.current = player;
            await player.attach(videoRef.current);
            player.addEventListener("error", (event) => {
                const detail = event.detail || {};
                const description = "Shaka error " + (detail.code || "unknown")
                    + " · category " + (detail.category || "unknown")
                    + " · " + (detail.message || "Playback error");
                setError(description);
                setMessage("Playback error");
            });
            player.addEventListener("trackschanged", refreshTracks);
            player.addEventListener("variantchanged", refreshTracks);
            player.addEventListener("adaptation", refreshTracks);

            setMessage("Opening the MKV stream…");
            await player.load(url);
            refreshTracks();
            setLoaded(true);
            setMessage("Stream loaded. Press Play, then manually verify track switching and synchronization.");

            metricsTimerRef.current = window.setInterval(() => {
                const element = videoRef.current;
                const currentPlayer = playerRef.current;
                if (!element || !currentPlayer) return;
                const quality = element.getVideoPlaybackQuality ? element.getVideoPlaybackQuality() : null;
                const stats = currentPlayer.getStats ? currentPlayer.getStats() : {};
                const dropped = quality && Number.isFinite(quality.droppedVideoFrames)
                    ? quality.droppedVideoFrames
                    : Number.isFinite(stats.droppedFrames) ? stats.droppedFrames : null;
                const decoded = quality && Number.isFinite(quality.totalVideoFrames)
                    ? quality.totalVideoFrames
                    : Number.isFinite(stats.decodedFrames) ? stats.decodedFrames : null;
                setDroppedFrames(dropped);
                setDecodedFrames(decoded);
                setPlaying(!element.paused && !element.ended);
            }, 1000);
        } catch (playbackError) {
            setError(playbackError.message || String(playbackError));
            setMessage("Could not load this file.");
        } finally {
            setLoading(false);
        }
    };

    const selectTrack = (type, value) => {
        const player = playerRef.current;
        if (!player) return;
        const collection = type === "audio" ? player.getAudioTracks()
            : type === "video" ? player.getVideoTracks()
                : player.getTextTracks();
        const track = collection.find((item) => String(item.id) === String(value));
        if (!track) return;
        try {
            if (type === "audio") {
                player.selectAudioTrack(track, 3);
            } else if (type === "video") {
                player.selectVideoTrack(track, true, 3);
            } else {
                player.selectTextTrack(track);
            }
            setSelectedTracks((current) => ({...current, [type]: String(track.id)}));
            if (type === "audio") setAudioSwitchResult("Requested · verify by listening");
            if (type === "video") setVideoSwitchResult("Requested · verify the picture");
            if (type === "text") setTextSubtitleResult("Selected · verify subtitle rendering");
        } catch (selectionError) {
            setError("Could not select " + type + " track: " + (selectionError.message || String(selectionError)));
        }
    };

    const runSeekTest = async () => {
        const video = videoRef.current;
        if (!video || !Number.isFinite(video.duration) || video.duration < 4) {
            setSeekResult("Cannot test · duration unavailable or too short");
            return;
        }
        const target = Math.min(video.duration - 2, Math.max(2, video.duration * 0.65));
        setSeekResult("Testing…");
        try {
            const seeked = new Promise((resolve) => {
                const timer = window.setTimeout(() => resolve(false), 10000);
                const finish = () => {
                    window.clearTimeout(timer);
                    resolve(true);
                };
                video.addEventListener("seeked", finish, {once: true});
            });
            video.currentTime = target;
            const passed = await seeked && Math.abs(video.currentTime - target) < 1.5;
            setSeekResult(passed ? "Pass · landed at " + video.currentTime.toFixed(1) + "s" : "Fail · seek did not reach the target");
        } catch (seekError) {
            setSeekResult("Fail · " + (seekError.message || String(seekError)));
        }
    };

    const setManualResult = (setter, value) => setter(value);

    const createResult = () => {
        const player = playerRef.current;
        const video = videoRef.current;
        const pgsStreams = inspection ? inspection.ffprobe.streams.filter((stream) => stream.codec_name === "hdmv_pgs_subtitle") : [];
        const audioTracks = player && player.getAudioTracks ? player.getAudioTracks() : [];
        const videoTracks = player && player.getVideoTracks ? player.getVideoTracks() : [];
        const textTracks = player && player.getTextTracks ? player.getTextTracks() : [];
        return {
            recordedAt: new Date().toISOString(),
            browser,
            file: {
                id: fileId || null,
                name: fileName || (inspection && inspection.fileName) || "Unknown file",
                size: inspection && inspection.fileSize,
                cuesPresent: inspection ? inspection.cuesPresent : null,
                cuesEvidence: inspection ? inspection.cuesEvidence : "",
                cuesTool: inspection ? inspection.cuesTool : "",
                cuesError: inspection ? inspection.cuesError : "",
                ffprobeStreams: inspection ? inspection.ffprobe.streams.map((stream) => ({
                    index: stream.index,
                    codecType: stream.codec_type,
                    codec: stream.codec_name,
                    profile: stream.profile,
                    pixelFormat: stream.pix_fmt,
                    width: stream.width,
                    height: stream.height,
                    channels: stream.channels,
                    sampleRate: stream.sample_rate,
                    frameRate: stream.avg_frame_rate,
                })) : [],
            },
            playback: {
                loaded,
                playedAtLeastOnce: hasPlayed,
                playing: Boolean(video && !video.paused && !video.ended),
                rangeStatus,
                seekResult,
                audioSwitchResult,
                videoSwitchResult,
                audioSyncResult,
                textSubtitleResult,
                pgsStreams: pgsStreams.length,
                pgsResult,
                audioTrackCount: audioTracks.length,
                videoTrackCount: videoTracks.length,
                textTrackCount: textTracks.length,
                droppedFrames,
                decodedFrames,
            },
            mediaCapabilities: capabilities.map((item) => ({
                kind: item.kind,
                streamIndex: item.index,
                codec: item.description,
                contentType: item.contentType,
                supported: item.supported,
                smooth: item.smooth,
                powerEfficient: item.powerEfficient,
                error: item.error,
            })),
        };
    };

    const saveCurrentResult = () => setResults((current) => [...current, createResult()]);

    const exportResults = () => {
        const report = {
            prototype: "StoreLimitless Shaka experimental MKV lab",
            shakaVersion: SHAKA_VERSION,
            browser,
            decisionGate: "Do not integrate into production until HEVC, AC-3, track switching, seeking, sync and frame-drop checks pass in target browsers.",
            results,
            current: createResult(),
        };
        const blob = new Blob([JSON.stringify(report, null, 2)], {type: "application/json"});
        const objectUrl = URL.createObjectURL(blob);
        const anchor = document.createElement("a");
        anchor.href = objectUrl;
        anchor.download = "storelimitless-shaka-mkv-report.json";
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        URL.revokeObjectURL(objectUrl);
    };

    const streams = inspection ? inspection.ffprobe.streams : [];
    const pgsPresent = streams.some((stream) => stream.codec_name === "hdmv_pgs_subtitle");

    return <main className="min-h-screen bg-[#090d0a] px-4 py-5 text-white sm:px-6 lg:px-8">
        <div className="mx-auto flex max-w-6xl flex-col gap-5">
            <header className="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <div className="flex items-center gap-2 text-[11px] tracking-wide text-emerald-300">
                        <span className="h-2 w-2 rounded-full bg-emerald-400"/>
                        ISOLATED EXPERIMENT · PRODUCTION PLAYER UNCHANGED
                    </div>
                    <h1 className="mt-2 text-2xl font-semibold tracking-tight">Shaka MKV compatibility lab</h1>
                    <p className="mt-1 text-sm text-white/55">Test actual StoreLimitless byte-range streams in this browser.</p>
                </div>
                <button type="button" className={buttonClass} onClick={() => navigate("/home")}>Back to files</button>
            </header>

            <section className="rounded-xl border border-emerald-500/20 bg-emerald-500/[0.06] p-4 text-sm leading-6 text-emerald-100/90">
                <strong>Sandbox only.</strong> This page loads the pinned Shaka {SHAKA_VERSION} experimental build. It does not replace the website player, alter ViewFile.jsx, touch Android Media3, or modify backend streaming. MKV requires a Cues index, HTTP byte ranges, MSE, and browser support for the selected codecs.
            </section>

            <section className="grid gap-4 rounded-xl border border-white/10 bg-[#111713] p-4 md:grid-cols-2">
                <div className="space-y-3">
                    <h2 className="font-semibold">1. Load a real StoreLimitless file</h2>
                    <label className="block text-xs text-white/65">Numeric file ID (private authenticated stream)
                        <input className={inputClass} value={fileId} onChange={(event) => setFileId(event.target.value)} placeholder="StoreLimitless file ID"/>
                    </label>
                    <label className="block text-xs text-white/65">Display name (optional)
                        <input className={inputClass} value={fileName} onChange={(event) => setFileName(event.target.value)} placeholder="10-bit HEVC / AC-3 sample"/>
                    </label>
                    <div className="text-center text-[11px] text-white/35">OR</div>
                    <label className="block text-xs text-white/65">Existing signed stream URL (kept in memory only)
                        <input className={inputClass} value={manualUrl} onChange={(event) => setManualUrl(event.target.value)} placeholder="https://…/public/stream/…"/>
                    </label>
                    <button type="button" className={primaryButtonClass} disabled={loading || (!fileId.trim() && !manualUrl.trim())} onClick={() => void startPlayback()}>
                        {loading ? "Loading…" : "Prepare and load MKV"}
                    </button>
                    <p className="text-[11px] leading-5 text-white/40">Signed URLs are never included in exported reports or written to local storage.</p>
                </div>
                <div className="space-y-3">
                    <h2 className="font-semibold">2. Enter the file details manually</h2>
                    <label className="block text-xs text-white/65">File name
                        <input className={inputClass} value={manualFileName} onChange={(event) => setManualFileName(event.target.value)} placeholder="Movie name / sample label"/>
                    </label>
                    <label className="block text-xs text-white/65">MKV Cues index
                        <select className={inputClass} value={manualCues} onChange={(event) => setManualCues(event.target.value)}>
                            <option value="unknown">Not checked</option>
                            <option value="present">Present</option>
                            <option value="missing">Missing</option>
                        </select>
                    </label>
                    <div className="space-y-2">
                        {manualStreams.map((stream, index) => (
                            <div key={stream.id} className="rounded-lg border border-white/10 bg-black/20 p-3">
                                <div className="mb-2 flex items-center justify-between gap-2">
                                    <span className="text-xs font-semibold text-white">Stream {index + 1}</span>
                                    <button type="button" className="text-[11px] text-red-300 hover:text-red-200" onClick={() => removeManualStream(stream.id)}>Remove</button>
                                </div>
                                <div className="grid grid-cols-2 gap-2">
                                    <label className="text-[11px] text-white/55">Type
                                        <select className={inputClass} value={stream.codec_type} onChange={(event) => updateManualStream(stream.id, "codec_type", event.target.value)}>
                                            <option value="video">Video</option>
                                            <option value="audio">Audio</option>
                                            <option value="subtitle">Subtitle</option>
                                        </select>
                                    </label>
                                    <label className="text-[11px] text-white/55">Stream index
                                        <input className={inputClass} value={stream.index} onChange={(event) => updateManualStream(stream.id, "index", event.target.value)} placeholder="0"/>
                                    </label>
                                    <label className="col-span-2 text-[11px] text-white/55">Codec name
                                        <input className={inputClass} value={stream.codec_name} onChange={(event) => updateManualStream(stream.id, "codec_name", event.target.value)} placeholder="hevc, ac3, aac, hdmv_pgs_subtitle…"/>
                                    </label>
                                    <label className="text-[11px] text-white/55">Profile
                                        <input className={inputClass} value={stream.profile} onChange={(event) => updateManualStream(stream.id, "profile", event.target.value)} placeholder="Main 10"/>
                                    </label>
                                    <label className="text-[11px] text-white/55">Pixel format
                                        <input className={inputClass} value={stream.pix_fmt} onChange={(event) => updateManualStream(stream.id, "pix_fmt", event.target.value)} placeholder="yuv420p10le"/>
                                    </label>
                                    <label className="text-[11px] text-white/55">Codec tag (video)
                                        <input className={inputClass} value={stream.codec_tag_string} onChange={(event) => updateManualStream(stream.id, "codec_tag_string", event.target.value)} placeholder="hvc1 / hev1"/>
                                    </label>
                                    <label className="text-[11px] text-white/55">Codec level (ffprobe level value)
                                        <input className={inputClass} value={stream.level} onChange={(event) => updateManualStream(stream.id, "level", event.target.value)} placeholder="153"/>
                                    </label>
                                    <label className="text-[11px] text-white/55">Language
                                        <input className={inputClass} value={stream.language} onChange={(event) => updateManualStream(stream.id, "language", event.target.value)} placeholder="eng / hin"/>
                                    </label>
                                    <label className="text-[11px] text-white/55">Width
                                        <input className={inputClass} value={stream.width} onChange={(event) => updateManualStream(stream.id, "width", event.target.value)} placeholder="1920"/>
                                    </label>
                                    <label className="text-[11px] text-white/55">Height
                                        <input className={inputClass} value={stream.height} onChange={(event) => updateManualStream(stream.id, "height", event.target.value)} placeholder="1080"/>
                                    </label>
                                    <label className="text-[11px] text-white/55">Frame rate
                                        <input className={inputClass} value={stream.avg_frame_rate} onChange={(event) => updateManualStream(stream.id, "avg_frame_rate", event.target.value)} placeholder="60/1"/>
                                    </label>
                                    <label className="text-[11px] text-white/55">Bitrate (bps)
                                        <input className={inputClass} value={stream.bit_rate} onChange={(event) => updateManualStream(stream.id, "bit_rate", event.target.value)} placeholder="12000000"/>
                                    </label>
                                    <label className="text-[11px] text-white/55">Channels (audio)
                                        <input className={inputClass} value={stream.channels} onChange={(event) => updateManualStream(stream.id, "channels", event.target.value)} placeholder="6"/>
                                    </label>
                                    <label className="text-[11px] text-white/55">Sample rate (audio)
                                        <input className={inputClass} value={stream.sample_rate} onChange={(event) => updateManualStream(stream.id, "sample_rate", event.target.value)} placeholder="48000"/>
                                    </label>
                                </div>
                            </div>
                        ))}
                    </div>
                    <div className="flex flex-wrap gap-2">
                        <button type="button" className={buttonClass} onClick={() => addManualStream("video")}>+ Video track</button>
                        <button type="button" className={buttonClass} onClick={() => addManualStream("audio")}>+ Audio track</button>
                        <button type="button" className={buttonClass} onClick={() => addManualStream("subtitle")}>+ Subtitle track</button>
                    </div>
                    <button type="button" className={primaryButtonClass} onClick={() => void applyManualInspection()}>Apply details and query codecs</button>
                    <p className="text-[11px] leading-5 text-white/40">Enter values from the file's media information. Add one row for every video, audio and subtitle track. Cues status is a manual observation, not independently verified by the browser.</p>
                    {inspection && <div className="rounded-lg border border-white/10 bg-black/20 p-3 text-xs">
                        <div className="font-medium text-white">{inspection.fileName}</div>
                        <div className="mt-2 flex flex-wrap gap-2">
                            <Pill value={inspection.cuesPresent === true ? "Cues reported present" : inspection.cuesPresent === false ? "Cues reported missing" : "Cues not checked"}/>
                            <Pill value={streams.filter((stream) => stream.codec_type === "audio").length + " audio"}/>
                            <Pill value={streams.filter((stream) => stream.codec_type === "video").length + " video"}/>
                            <Pill value={streams.filter((stream) => stream.codec_type === "subtitle").length + " subtitle"}/>
                        </div>
                    </div>}
                    {inspectionError && <p className="text-xs text-red-300">{inspectionError}</p>}
                </div>
            </section>

            <section className="grid gap-4 lg:grid-cols-[minmax(0,1.5fr)_minmax(280px,1fr)]">
                <div className="overflow-hidden rounded-xl border border-white/10 bg-black">
                    <video
                        ref={videoRef}
                        className="aspect-video w-full bg-black"
                        controls
                        playsInline
                        onPlay={() => setHasPlayed(true)}
                    />
                    <div className="border-t border-white/10 bg-[#111713] p-3 text-xs text-white/60">{message}</div>
                    {error && <div className="border-t border-red-500/20 bg-red-500/10 p-3 text-sm text-red-200">{error}</div>}
                </div>
                <div className="space-y-3 rounded-xl border border-white/10 bg-[#111713] p-4">
                    <h2 className="font-semibold">Browser and transport</h2>
                    <div className="space-y-2 text-xs text-white/60">
                        <p><strong className="text-white/80">Browser:</strong> {browser.browser}</p>
                        <p><strong className="text-white/80">Platform:</strong> {browser.platform}</p>
                        <p><strong className="text-white/80">MSE:</strong> {typeof MediaSource !== "undefined" ? "Available" : "Unavailable"}</p>
                        <p><strong className="text-white/80">WebCodecs:</strong> {typeof VideoDecoder !== "undefined" ? "VideoDecoder" : "No VideoDecoder"} · {typeof VideoEncoder !== "undefined" ? "VideoEncoder" : "No VideoEncoder"}</p>
                        <p className="flex items-center gap-2"><strong className="text-white/80">Range:</strong><Pill value={rangeStatus}/></p>
                        <p className="flex items-center gap-2"><strong className="text-white/80">Playback:</strong><Pill value={loaded ? (playing ? "Playing" : "Loaded") : "Not loaded"}/></p>
                        <p><strong className="text-white/80">Frames:</strong> {decodedFrames === null ? "—" : decodedFrames} decoded · {droppedFrames === null ? "—" : droppedFrames} dropped</p>
                    </div>
                    <div className="border-t border-white/10 pt-3">
                        <h3 className="mb-2 text-sm font-medium">Track switching</h3>
                        {["audio", "video", "text"].map((type) => (
                            <label key={type} className="mb-2 block text-xs capitalize text-white/60">{type === "text" ? "Subtitle tracks" : type + " tracks"}
                                <select className={inputClass} disabled={!loaded || !tracks[type].length} value={selectedTracks[type]} onChange={(event) => selectTrack(type, event.target.value)}>
                                    <option value="">{tracks[type].length ? "Choose track…" : "No tracks discovered"}</option>
                                    {tracks[type].map((track, index) => <option key={type + "-" + track.id} value={String(track.id)}>{describeTrack(track, index)}</option>)}
                                </select>
                            </label>
                        ))}
                        <button type="button" className={buttonClass} disabled={!loaded} onClick={() => {
                            if (playerRef.current) playerRef.current.selectTextTrack(null);
                            setSelectedTracks((current) => ({...current, text: ""}));
                            setTextSubtitleResult("Off");
                        }}>Subtitles Off</button>
                    </div>
                </div>
            </section>

            <section className={panelClass}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <h2 className="font-semibold">3. Media Capabilities · per-stream MSE queries</h2>
                    <button type="button" className={buttonClass} disabled={!inspection} onClick={() => void runCapabilities(inspection)}>Run queries again</button>
                </div>
                <p className="mt-1 text-xs leading-5 text-white/50">{capabilityMessage}</p>
                {capabilities.length > 0 ? <div className="mt-3 overflow-x-auto">
                    <table className="w-full min-w-[650px] text-left text-xs">
                        <thead className="text-white/40"><tr><th className="py-2 pr-3">Stream</th><th className="py-2 pr-3">MSE codec candidate</th><th className="py-2 pr-3">Supported</th><th className="py-2 pr-3">Smooth</th><th className="py-2">Power efficient</th></tr></thead>
                        <tbody>{capabilities.map((item) => <tr key={item.kind + "-" + item.index} className="border-t border-white/10">
                            <td className="py-2 pr-3">{item.kind} #{item.index}<div className="text-white/40">{item.description}</div></td>
                            <td className="max-w-[320px] break-all py-2 pr-3 font-mono text-white/50">{item.contentType}</td>
                            <td className="py-2 pr-3"><Pill value={item.supported ? "Yes" : "No"}/></td>
                            <td className="py-2 pr-3"><Pill value={item.supported ? (item.smooth ? "Yes" : "No") : "N/A"}/></td>
                            <td className="py-2"><Pill value={item.supported ? (item.powerEfficient ? "Yes" : "No") : "N/A"}/></td>
                        </tr>)}</tbody>
                    </table>
                </div> : <p className="mt-3 text-xs text-white/35">No per-stream capability results yet.</p>}
            </section>

            <section className="grid gap-4 lg:grid-cols-2">
                <div className={panelClass + " space-y-3"}>
                    <h2 className="font-semibold">4. Per-file playback checks</h2>
                    <div className="flex flex-wrap gap-2"><Pill value={loaded ? "Playback loaded" : "Playback not tested"}/><Pill value={rangeStatus}/><Pill value={seekResult}/></div>
                    <div className="flex flex-wrap gap-2">
                        <button type="button" className={buttonClass} disabled={!loaded} onClick={() => void runSeekTest()}>Run seek test</button>
                        <button type="button" className={buttonClass} disabled={!loaded} onClick={saveCurrentResult}>Save this browser result</button>
                    </div>
                    <div className="grid gap-3 sm:grid-cols-2">
                        <label className="text-xs text-white/60">Audio switching result
                            <select className={inputClass} value={audioSwitchResult} onChange={(event) => setManualResult(setAudioSwitchResult, event.target.value)}>
                                {["Not tested", "Pass", "Fail", "Requested · verify by listening"].map((value) => <option key={value}>{value}</option>)}
                            </select>
                        </label>
                        <label className="text-xs text-white/60">Video switching result
                            <select className={inputClass} value={videoSwitchResult} onChange={(event) => setManualResult(setVideoSwitchResult, event.target.value)}>
                                {["Not tested", "Pass", "Fail", "Requested · verify the picture"].map((value) => <option key={value}>{value}</option>)}
                            </select>
                        </label>
                        <label className="text-xs text-white/60">Text subtitle rendering
                            <select className={inputClass} value={textSubtitleResult} onChange={(event) => setManualResult(setTextSubtitleResult, event.target.value)}>
                                {["Not tested", "Pass", "Fail", "Selected · verify rendering", "Off"].map((value) => <option key={value}>{value}</option>)}
                            </select>
                        </label>
                        <label className="text-xs text-white/60">Audio / video synchronization (manual)
                            <select className={inputClass} value={audioSyncResult} onChange={(event) => setManualResult(setAudioSyncResult, event.target.value)}>
                                {["Not tested", "Pass", "Fail"].map((value) => <option key={value}>{value}</option>)}
                            </select>
                        </label>
                    </div>
                </div>
                <div className={panelClass + " space-y-3"}>
                    <h2 className="font-semibold">5. Subtitle results</h2>
                    <p className="text-xs leading-5 text-white/50">Text tracks are tested separately from bitmap PGS. PGS is not included in Shaka's published MKV subtitle list, so failure is expected.</p>
                    <div className="flex items-center justify-between gap-3 rounded-lg border border-white/10 p-3 text-sm">
                        <span>Text tracks exposed by Shaka</span><Pill value={tracks.text.length + " discovered"}/>
                    </div>
                    <div className="flex items-center justify-between gap-3 rounded-lg border border-white/10 p-3 text-sm">
                        <span>PGS in ffprobe report</span><Pill value={pgsPresent ? "Present" : inspection ? "Not present" : "Not checked"}/>
                    </div>
                    <label className="block text-xs text-white/60">PGS rendering result
                        <select className={inputClass} value={pgsResult} onChange={(event) => setPgsResult(event.target.value)}>
                            {["Expected unsupported by documented MKV subtitle list", "Not present in this file", "Pass", "Fail", "Not tested"].map((value) => <option key={value}>{value}</option>)}
                        </select>
                    </label>
                </div>
            </section>

            <section className="rounded-xl border border-amber-500/20 bg-amber-500/[0.05] p-4 text-sm leading-6 text-amber-100/85">
                <h2 className="font-semibold">HEVC Main 10 fallback is a separate path</h2>
                <p className="mt-1">The hevc.js core can decode Main 10 in WebAssembly and uses WebCodecs to encode H.264 for MSE. Its Shaka plugin is documented as a transmuxer for HEVC fMP4 segments. This raw-MKV prototype does not enable it because that integration is not documented for Shaka's MKV parser. Native MKV playback is tested first.</p>
                <a className="mt-2 inline-block text-amber-200 underline underline-offset-4" href="https://www.hevcjs.dev/docs/shaka-plugin.html" target="_blank" rel="noreferrer">hevc.js Shaka plugin documentation</a>
            </section>

            <section className={panelClass}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <h2 className="font-semibold">6. Browser test records</h2>
                    <button type="button" className={buttonClass} disabled={!results.length && !loaded} onClick={exportResults}>Download JSON report</button>
                </div>
                <p className="mt-1 text-xs text-white/45">Run the same files in Chrome on Ubuntu and Windows. Add Edge and Firefox where available. Each saved result records browser user agent and platform.</p>
                {results.length ? <div className="mt-3 overflow-x-auto">
                    <table className="w-full min-w-[650px] text-left text-xs">
                        <thead className="text-white/40"><tr><th className="py-2 pr-3">Browser / OS</th><th className="py-2 pr-3">File</th><th className="py-2 pr-3">Playback</th><th className="py-2 pr-3">Seek</th><th className="py-2 pr-3">A/V sync</th><th className="py-2">Dropped</th></tr></thead>
                        <tbody>{results.map((item, index) => <tr key={item.recordedAt + "-" + index} className="border-t border-white/10">
                            <td className="py-2 pr-3">{item.browser.browser}<div className="text-white/40">{item.browser.platform}</div></td>
                            <td className="py-2 pr-3">{item.file.name}</td>
                            <td className="py-2 pr-3">{item.playback.playedAtLeastOnce ? "Played" : item.playback.loaded ? "Loaded, not played" : "Failed to load"}</td>
                            <td className="py-2 pr-3">{item.playback.seekResult}</td>
                            <td className="py-2 pr-3">{item.playback.audioSyncResult}</td>
                            <td className="py-2">{item.playback.droppedFrames === null ? "—" : item.playback.droppedFrames}</td>
                        </tr>)}</tbody>
                    </table>
                </div> : <p className="mt-3 text-xs text-white/35">No runs saved yet.</p>}
            </section>
        </div>
    </main>;
}
