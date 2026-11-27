const SHAKA_VERSION = "5.3.6";
const SHAKA_URL = "https://cdn.jsdelivr.net/npm/shaka-player@" + SHAKA_VERSION + "/dist/shaka-player.experimental.js";
const MATROSKA_VIDEO_MIME_TYPE = "video/x-matroska";

let shakaLoadPromise = null;

export function isMatroskaVideo(name) {
    return /\.(mkv|mk3d)$/i.test(String(name || ""));
}

async function loadShaka() {
    if (window.shaka?.Player) return window.shaka;
    if (shakaLoadPromise) return shakaLoadPromise;

    shakaLoadPromise = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = SHAKA_URL;
        script.async = true;
        script.crossOrigin = "anonymous";
        script.onload = () => {
            if (window.shaka?.Player) resolve(window.shaka);
            else reject(new Error("Shaka loaded, but its Player API was unavailable."));
        };
        script.onerror = () => reject(new Error("The browser could not load the MKV playback engine."));
        document.head.appendChild(script);
    }).catch((error) => {
        shakaLoadPromise = null;
        throw error;
    });

    return shakaLoadPromise;
}

function normalizeLanguage(value) {
    const language = String(value || "und").trim().toLowerCase().split(/[-_]/, 1)[0];
    const aliases = {
        eng: "en", hin: "hi", jpn: "ja", fra: "fr", fre: "fr",
        deu: "de", ger: "de", spa: "es", por: "pt", ita: "it",
        zho: "zh", chi: "zh", und: "und",
    };
    return aliases[language] || language || "und";
}

function languageLabel(value) {
    const language = normalizeLanguage(value);
    const labels = {
        en: "English", hi: "Hindi", ja: "Japanese", ko: "Korean", zh: "Chinese",
        fr: "French", de: "German", es: "Spanish", pt: "Portuguese",
        it: "Italian", ru: "Russian", und: "Unknown language",
    };
    return labels[language] || (language === "und" ? "Unknown language" : language.toUpperCase());
}

function subtitleCodecLabel(codecId) {
    const value = String(codecId || "").toUpperCase();
    const labels = {
        "S_TEXT/UTF8": "application/x-subrip",
        "S_TEXT/ASS": "text/x-ssa",
        "S_TEXT/SSA": "text/x-ssa",
        "S_TEXT/WEBVTT": "text/vtt",
        "S_HDMV/PGS": "application/pgs",
        "S_VOBSUB": "application/vobsub",
    };
    return labels[value] || codecId || "Unknown subtitle format";
}

function getSourceKind(track) {
    if (Number(track.type) === 1) return "video";
    if (Number(track.type) === 2) return "audio";
    if (Number(track.type) === 17) return "text";
    return "";
}

function buildSourceInventory(shaka, header) {
    const codecTools = shaka?.mkv?.MatroskaCodecs;
    if (!Array.isArray(header?.tracks) || !codecTools?.getCodecs || !codecTools?.getContentType) return [];

    const mediaSource = window.ManagedMediaSource || window.MediaSource;
    return header.tracks.map((track, index) => {
        const kind = getSourceKind(track);
        if (!kind) return null;

        const codecs = codecTools.getCodecs(track) || "";
        const contentType = kind === "text" ? "text" : codecTools.getContentType(track) || kind;
        const usesWebm = codecTools.usesWebm?.(track.codecId) === true;
        const usesRawMpegAudio = codecTools.usesRawMpegAudio?.(track.codecId) === true;
        let mimeType = "";

        if (kind === "audio" || kind === "video") {
            mimeType = usesRawMpegAudio
                ? "audio/mpeg"
                : contentType + (usesWebm ? "/webm" : "/mp4") + (codecs ? '; codecs="' + codecs + '"' : "");
        }

        let mseSupported = kind === "text";
        if (kind !== "text" && mimeType) {
            try {
                mseSupported = Boolean(mediaSource?.isTypeSupported?.(mimeType));
            } catch {
                mseSupported = false;
            }
        }

        return {
            id: "source-" + kind + "-" + String(track.number ?? index + 1) + "-" + index,
            kind,
            number: track.number ?? index + 1,
            name: String(track.name || "").trim(),
            language: track.language || "und",
            codecId: track.codecId || "",
            codecs,
            mimeType,
            mseSupported,
            enabled: Boolean(track.enabled),
            isDefault: Boolean(track.isDefault),
            channels: Number(track.channels) || 0,
            width: Number(track.width) || 0,
            height: Number(track.height) || 0,
            unsupportedEncoding: Boolean(track.unsupportedEncoding),
        };
    }).filter(Boolean);
}

function readEbmlVint(bytes, offset, keepMarker) {
    if (offset >= bytes.length) return null;
    const first = bytes[offset];
    let mask = 0x80;
    let length = 1;
    while (length <= 8 && !(first & mask)) { mask >>= 1; length += 1; }
    if (length > 8 || offset + length > bytes.length) return null;
    let value = BigInt(keepMarker ? first : first & (mask - 1));
    for (let index = 1; index < length; index += 1) value = (value << 8n) | BigInt(bytes[offset + index]);
    const unknownSize = !keepMarker && value === ((1n << BigInt(7 * length)) - 1n);
    if (!unknownSize && value > BigInt(Number.MAX_SAFE_INTEGER)) return null;
    return {value: unknownSize ? 0 : Number(value), length, unknownSize};
}

function readEbmlElement(bytes, offset) {
    const id = readEbmlVint(bytes, offset, true);
    if (!id) return null;
    const size = readEbmlVint(bytes, offset + id.length, false);
    if (!size) return null;
    const dataStart = offset + id.length + size.length;
    if (dataStart > bytes.length) return null;
    return {id: id.value, dataStart, end: size.unknownSize ? Infinity : dataStart + size.value};
}

function readEbmlUint(bytes, start, end) {
    if (end <= start || end - start > 8) return null;
    let value = 0n;
    for (let index = start; index < end; index += 1) value = (value << 8n) | BigInt(bytes[index]);
    return Number(value);
}

function readEbmlString(bytes, start, end) {
    return new TextDecoder("utf-8").decode(bytes.subarray(start, end)).replace(/\0+$/g, "");
}

function readEbmlFloat(bytes, start, end) {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    if (end - start === 4) return view.getFloat32(start, false);
    if (end - start === 8) return view.getFloat64(start, false);
    return null;
}

function parseMatroskaAacCodec(codecPrivate) {
    if (!codecPrivate?.length) return "";
    let audioObjectType = (codecPrivate[0] >> 3) & 0x1f;
    if (audioObjectType === 31 && codecPrivate.length > 1) {
        audioObjectType = 32 + ((codecPrivate[0] & 0x07) << 3) + (codecPrivate[1] >> 5);
    }
    if (!audioObjectType) return "";
    return audioObjectType === 5 || audioObjectType === 29 ? "mp4a.40.5" : "mp4a.40." + audioObjectType;
}

function parseMatroskaAudioTrackEntry(bytes, entry) {
    const track = {
        number: null, type: null, codecId: "", name: "", language: "und",
        enabled: true, isDefault: true, channels: null, sampleRate: null, codecPrivate: null,
    };
    let bcp47Language = "";
    let position = entry.dataStart;
    while (position < entry.end) {
        const field = readEbmlElement(bytes, position);
        if (!field || field.end > entry.end || field.end > bytes.length) return null;
        const readUint = () => readEbmlUint(bytes, field.dataStart, field.end);
        switch (field.id) {
            case 0xD7: track.number = readUint(); break;
            case 0x83: track.type = readUint(); break;
            case 0xB9: track.enabled = readUint() !== 0; break;
            case 0x88: track.isDefault = readUint() !== 0; break;
            case 0x86: track.codecId = readEbmlString(bytes, field.dataStart, field.end); break;
            case 0x536E: track.name = readEbmlString(bytes, field.dataStart, field.end); break;
            case 0x22B59C: track.language = readEbmlString(bytes, field.dataStart, field.end); break;
            case 0x22B59D: bcp47Language = readEbmlString(bytes, field.dataStart, field.end); break;
            case 0x63A2: track.codecPrivate = bytes.slice(field.dataStart, field.end); break;
            case 0xE1: {
                let audioPosition = field.dataStart;
                while (audioPosition < field.end) {
                    const audioField = readEbmlElement(bytes, audioPosition);
                    if (!audioField || audioField.end > field.end || audioField.end > bytes.length) return null;
                    if (audioField.id === 0x9F) track.channels = readEbmlUint(bytes, audioField.dataStart, audioField.end);
                    else if (audioField.id === 0xB5) track.sampleRate = readEbmlFloat(bytes, audioField.dataStart, audioField.end);
                    audioPosition = audioField.end;
                }
                break;
            }
        }
        position = field.end;
    }
    if (bcp47Language) track.language = bcp47Language;
    if (track.type !== 2) return {notAudio: true};
    switch (track.codecId) {
        case "A_EAC3": track.codecString = "ec-3"; break;
        case "A_AC3": track.codecString = "ac-3"; break;
        case "A_AAC": track.codecString = parseMatroskaAacCodec(track.codecPrivate); break;
        case "A_OPUS": track.codecString = "opus"; break;
        case "A_MPEG/L3": track.codecString = "mp3"; break;
        case "A_FLAC": track.codecString = "flac"; break;
        case "A_VORBIS": track.codecString = "vorbis"; break;
        default: track.codecString = ""; break;
    }
    const usesWebm = ["A_OPUS", "A_VORBIS"].includes(track.codecId);
    track.mimeType = track.codecString
        ? (track.codecId === "A_MPEG/L3" ? "audio/mpeg" : "audio/" + (usesWebm ? "webm" : "mp4") + '; codecs="' + track.codecString + '"')
        : "";
    return track;
}

function parseMatroskaAudioTrackHeader(bytes) {
    const ebml = readEbmlElement(bytes, 0);
    if (!ebml || ebml.id !== 0x1A45DFA3 || ebml.end > bytes.length) return {complete: false, tracks: []};
    const segment = readEbmlElement(bytes, ebml.end);
    if (!segment || segment.id !== 0x18538067) return {complete: false, tracks: []};
    const segmentEnd = Math.min(segment.end, bytes.length);
    let position = segment.dataStart;
    while (position < segmentEnd) {
        const element = readEbmlElement(bytes, position);
        if (!element || element.end > segmentEnd) return {complete: false, tracks: []};
        if (element.id === 0x1F43B675) return {complete: true, tracks: []};
        if (element.id === 0x1654AE6B) {
            const tracks = [];
            let trackPosition = element.dataStart;
            while (trackPosition < element.end) {
                const entry = readEbmlElement(bytes, trackPosition);
                if (!entry || entry.end > element.end || entry.end > bytes.length) return {complete: false, tracks: []};
                if (entry.id === 0xAE) {
                    const track = parseMatroskaAudioTrackEntry(bytes, entry);
                    if (!track) return {complete: false, tracks: []};
                    if (!track.notAudio) {
                        track.audioIndex = tracks.length;
                        tracks.push(track);
                    }
                }
                trackPosition = entry.end;
            }
            return {complete: true, tracks};
        }
        position = element.end;
    }
    return {complete: false, tracks: []};
}

async function inspectMatroskaSourceTracks(shaka, streamUrl) {
    const parser = shaka?.mkv?.MatroskaIndexParser;
    const mediaSource = window.ManagedMediaSource || window.MediaSource;
    const maxHeaderBytes = 4 * 1024 * 1024;

    for (let requestedBytes = 65536; requestedBytes <= maxHeaderBytes; requestedBytes *= 2) {
        try {
            const requestController = new AbortController();
            const requestTimeout = window.setTimeout(() => requestController.abort(), 20000);
            let bytes;
            try {
                const response = await fetch(streamUrl, {
                    method: "GET",
                    headers: {Range: "bytes=0-" + (requestedBytes - 1)},
                    cache: "no-store",
                    credentials: "omit",
                    signal: requestController.signal,
                });
                if (response.status !== 206) {
                    await response.body?.cancel().catch(() => {});
                    throw new Error("MKV track inventory expected HTTP 206 but received HTTP " + response.status + ".");
                }
                bytes = new Uint8Array(await response.arrayBuffer());
            } finally {
                window.clearTimeout(requestTimeout);
            }
            const parsed = parseMatroskaAudioTrackHeader(bytes);
            if (!parsed.complete) {
                if (bytes.byteLength < requestedBytes) break;
                continue;
            }

            const audioTracks = parsed.tracks.map((track, index) => {
                let mseSupported = false;
                if (track.codecString && track.mimeType) {
                    try {
                        mseSupported = Boolean(mediaSource?.isTypeSupported?.(track.mimeType));
                    } catch {
                        mseSupported = false;
                    }
                }
                return {
                    id: "source-audio-" + String(track.number ?? index + 1) + "-" + index,
                    kind: "audio",
                    number: track.number ?? index + 1,
                    name: String(track.name || "").trim(),
                    language: track.language || "und",
                    codecId: track.codecId || "",
                    codecs: track.codecString || "",
                    mimeType: track.mimeType || "",
                    mseSupported,
                    enabled: Boolean(track.enabled),
                    isDefault: Boolean(track.isDefault),
                    channels: Number(track.channels) || 0,
                    width: 0,
                    height: 0,
                    unsupportedEncoding: false,
                };
            });

            let otherTracks = [];
            if (parser?.parseHeader) {
                try {
                    otherTracks = buildSourceInventory(shaka, parser.parseHeader(bytes))
                        .filter((track) => track.kind !== "audio");
                } catch (error) {
                    console.warn("StoreLimitless could not inspect MKV video/subtitle entries:", error);
                }
            }
            return [...audioTracks, ...otherTracks];
        } catch (error) {
            console.warn("StoreLimitless could not inspect MKV source tracks:", error);
            return [];
        }
    }
    console.warn("StoreLimitless could not find a complete Matroska Tracks element within the 4 MiB scan limit.");
    return [];
}
function getShakaTrackLists(player) {
    return {
        audio: player.getAudioTracks?.() || [],
        video: player.getVideoTracks?.() || [],
        text: player.getTextTracks?.() || [],
    };
}

function describeShakaTrack(track, kind, index) {
    const language = languageLabel(track.language);
    const parts = [track.label, language !== "Unknown language" ? language : ""].filter(Boolean);
    if (kind === "audio" && Number(track.channelsCount) > 0) parts.push(Number(track.channelsCount) + "ch");
    if (kind === "video" && track.width && track.height) parts.push(track.width + "×" + track.height);

    return {
        id: "shaka-" + kind + "-" + String(track.id ?? index),
        label: parts.join(" · ") || (kind[0].toUpperCase() + kind.slice(1) + " track " + (index + 1)),
        language: track.language || "",
        codec: track.codecs || track.mimeType || "",
        supported: true,
        selected: Boolean(track.active),
        playerTrack: track,
        reason: "",
    };
}

function sourceTrackMatches(source, candidate) {
    const sourceLanguage = normalizeLanguage(source.language);
    const candidateLanguage = normalizeLanguage(candidate.language);
    const languageMatches = sourceLanguage === "und" || candidateLanguage === "und" || sourceLanguage === candidateLanguage;
    const sourceCodec = String(source.codecs || "").toLowerCase();
    const candidateCodec = String(candidate.codecs || "").toLowerCase();
    const codecMatches = sourceCodec && candidateCodec && sourceCodec === candidateCodec;
    const labelMatches = source.name && candidate.label && source.name.toLowerCase() === String(candidate.label).toLowerCase();

    if (!languageMatches) return false;
    return Boolean(codecMatches || labelMatches || !sourceCodec);
}

function mapSourceTracks(sourceTracks, playerTracks) {
    const result = {audio: [], video: [], text: []};

    for (const kind of ["audio", "video", "text"]) {
        const sources = sourceTracks.filter((track) => track.kind === kind);
        const available = playerTracks[kind] || [];
        const used = new Set();

        if (!sources.length) {
            result[kind] = available.map((track, index) => describeShakaTrack(track, kind, index));
            continue;
        }

        result[kind] = sources.map((source, index) => {
            const candidates = available
                .map((track, candidateIndex) => ({track, candidateIndex}))
                .filter(({track, candidateIndex}) => !used.has(candidateIndex) && sourceTrackMatches(source, track));

            let match = candidates.length === 1 ? candidates[0] : candidates.find(({track}) => track.active);
            if (!match && available.length === sources.length && !used.has(index)) {
                match = {track: available[index], candidateIndex: index};
            }
            if (!match && sources.length === 1 && available.length === 1) {
                match = {track: available[0], candidateIndex: 0};
            }

            if (match) used.add(match.candidateIndex);
            const playerTrack = match?.track || null;
            const bitmapSubtitle = kind === "text"
                && /^(S_HDMV\/PGS|S_VOBSUB)$/i.test(String(source.codecId || ""));
            const supported = Boolean(playerTrack)
                && !bitmapSubtitle
                && (kind === "text" || source.mseSupported)
                && !source.unsupportedEncoding;
            const language = languageLabel(source.language);
            const labelParts = [source.name, language !== "Unknown language" ? language : ""];
            if (kind === "audio" && source.channels > 0) labelParts.push(source.channels + "ch");
            if (kind === "video" && source.width > 0 && source.height > 0) labelParts.push(source.width + "×" + source.height);

            return {
                id: source.id,
                label: labelParts.filter(Boolean).join(" · ") || (kind[0].toUpperCase() + kind.slice(1) + " track " + (index + 1)),
                language: source.language,
                codec: kind === "text" ? subtitleCodecLabel(source.codecId) : (source.codecs || source.codecId || "Unknown codec"),
                supported,
                selected: Boolean(playerTrack?.active),
                playerTrack,
                reason: supported
                    ? ""
                    : source.unsupportedEncoding
                        ? "This Matroska track uses an encoding feature that Shaka cannot process in this browser."
                        : bitmapSubtitle
                            ? "This browser's current playback path cannot render embedded bitmap subtitles such as PGS or VobSub."
                            : kind === "text"
                                ? "The browser playback engine did not expose this embedded subtitle track for selection."
                                : !source.codecs
                                    ? "The browser's Matroska playback path has no supported codec mapping for " + (source.codecId || "this audio format") + "."
                                    : !source.mseSupported
                                        ? "This browser does not support " + (source.codecs || source.codecId || "this codec") + " through MediaSource for the Matroska playback path."
                                        : "MediaSource reports this codec as supported, but Shaka did not expose this source track for browser playback.",
                sourceTrack: source,
            };
        });
    }

    return result;
}

/**
 * Build a visible inventory when the Matroska source was parsed but Shaka
 * could not finish loading its MediaSource presentation. The source tracks
 * remain listed, but none can be selected through the failed Shaka instance.
 */
export function mapDetectedSourceTracks(sourceTracks) {
    return mapSourceTracks(
        Array.isArray(sourceTracks) ? sourceTracks : [],
        {audio: [], video: [], text: []},
    );
}

export function readNativeVideoTracks(video) {
    if (!video) return {audio: [], video: [], text: []};

    const mapList = (list, kind) => Array.from(list || []).map((track, index) => ({
        id: String(track.id || (kind + "-" + index)),
        label: track.label || track.language || (kind[0].toUpperCase() + kind.slice(1) + " track " + (index + 1)),
        language: track.language || "",
        codec: track.codec || track.kind || "",
        supported: true,
        selected: kind === "audio"
            ? Boolean(track.enabled)
            : kind === "video"
                ? Boolean(track.selected)
                : track.mode === "showing",
        nativeTrack: track,
    }));

    return {
        audio: mapList(video.audioTracks, "audio"),
        video: mapList(video.videoTracks, "video"),
        text: mapList(Array.from(video.textTracks || []).filter((track) => track.kind === "captions" || track.kind === "subtitles"), "text"),
    };
}

export function selectNativeVideoTrack(video, kind, selectedId = null) {
    if (!video) return false;

    if (kind === "audio") {
        const tracks = Array.from(video.audioTracks || []);
        const selected = tracks.find((track, index) => String(track.id || ("audio-" + index)) === String(selectedId));
        if (!selected) return false;
        tracks.forEach((track) => { track.enabled = track === selected; });
        return true;
    }

    if (kind === "video") {
        const tracks = Array.from(video.videoTracks || []);
        const selected = tracks.find((track, index) => String(track.id || ("video-" + index)) === String(selectedId));
        if (!selected) return false;
        tracks.forEach((track) => { track.selected = track === selected; });
        return true;
    }

    if (kind === "text") {
        const tracks = Array.from(video.textTracks || []).filter((track) => track.kind === "captions" || track.kind === "subtitles");
        const selected = selectedId === null
            ? null
            : tracks.find((track, index) => String(track.id || ("text-" + index)) === String(selectedId));
        if (selectedId !== null && !selected) return false;
        tracks.forEach((track) => { track.mode = track === selected ? "showing" : "disabled"; });
        return true;
    }

    return false;
}

export async function attachBrowserMatroskaPlayer(video, streamUrl, onTracksChanged, onPlaybackError, {guest = false, party = false} = {}) {
    if (!video) throw new Error("The video element is not ready.");

    const shaka = await loadShaka();
    shaka.polyfill?.installAll?.();

    const player = new shaka.Player();
    await player.attach(video);

    let sourceTracks = [];
    let streamingRecoveryAttempts = 0;
    let destroyed = false;
    const retryParameters = {
        timeout: 45000,
        stallTimeout: 12000,
        connectionTimeout: 15000,
        maxAttempts: 4,
        baseDelay: 1000,
        backoffFactor: 2,
        fuzzFactor: 0.5,
    };

    const publishTracks = () => {
        const mapped = mapSourceTracks(sourceTracks, getShakaTrackLists(player));
        onTracksChanged?.(mapped);
        return mapped;
    };

    const handleStreamingFailure = (error) => {
        if (destroyed) return;

        if (streamingRecoveryAttempts < 2) {
            streamingRecoveryAttempts += 1;
            const retryDelay = Math.min(4, streamingRecoveryAttempts * 1.5);
            const resumed = player.retryStreaming?.(retryDelay);
            if (resumed) {
                console.warn("StoreLimitless is retrying a stalled MKV stream.", {
                    attempt: streamingRecoveryAttempts,
                    retryDelay,
                    severity: error?.severity,
                    errorCode: error?.code,
                });
                return;
            }
        }

        console.error("StoreLimitless could not automatically recover the MKV stream:", error);
        onPlaybackError?.(error);
    };

    const handleTracksChanged = () => publishTracks();
    const handleVideoPlaying = () => { streamingRecoveryAttempts = 0; };
    const loadWithTimeout = async (startTime) => {
        let timeoutId = null;
        // Private stream URLs contain an opaque token rather than an .mkv
        // filename. Supply the known Matroska MIME type explicitly so Shaka
        // selects its Matroska parser without issuing a HEAD request to guess
        // the type. Some Colab/Quick Tunnel backends still answer HEAD with 405.
        const loadPromise = player.load(streamUrl, startTime, MATROSKA_VIDEO_MIME_TYPE);
        const timeoutPromise = new Promise((_, reject) => {
            timeoutId = window.setTimeout(() => {
                reject(new Error("The MKV player did not finish loading within 90 seconds."));
            }, 90000);
        });
        try {
            await Promise.race([loadPromise, timeoutPromise]);
        } finally {
            if (timeoutId !== null) window.clearTimeout(timeoutId);
        }
    };
    player.addEventListener("trackschanged", handleTracksChanged);
    player.addEventListener("variantchanged", handleTracksChanged);
    player.addEventListener("adaptation", handleTracksChanged);
    video.addEventListener("playing", handleVideoPlaying);

    try {
        player.configure({
            manifest: {retryParameters},
            streaming: {
                retryParameters,
                bufferingGoal: party ? 45 : guest ? 30 : 20,
                rebufferingGoal: party ? 8 : guest ? 3 : 4,
                bufferBehind: party ? 45 : 30,
                stallEnabled: true,
                stallThreshold: 3,
                stallSkip: 0,
                failureCallback: handleStreamingFailure,
            },
        });

        try {
            await loadWithTimeout(undefined);
        } catch (error) {
            if (Number(error?.code) !== 4032) throw error;

            // 4032 is CONTENT_UNSUPPORTED_BY_BROWSER. Collect a best-effort
            // codec inventory for the fallback error message, but do not delay
            // native <video> fallback while the extra range request is running.
            const diagnosticError = new Error("The browser does not support the codecs in this Matroska file.");
            diagnosticError.code = error.code;
            diagnosticError.severity = error.severity;
            diagnosticError.data = error.data;
            diagnosticError.trackDiagnosticsPromise = inspectMatroskaSourceTracks(shaka, streamUrl);
            throw diagnosticError;
        }
        publishTracks();

        let inventoryGeneration = 0;
        const refreshSourceInventory = async () => {
            const generation = ++inventoryGeneration;
            const discoveredTracks = await inspectMatroskaSourceTracks(shaka, streamUrl);
            if (destroyed || generation !== inventoryGeneration) return;
            sourceTracks = discoveredTracks;
            publishTracks();
        };
        // Track inventory is optional metadata work. Do not hold player attachment
        // open while a large range request is being inspected.
        void refreshSourceInventory();

        const reload = async (startTime = 0) => {
            const safeStartTime = Number.isFinite(Number(startTime))
                ? Math.max(0, Number(startTime))
                : 0;
            streamingRecoveryAttempts = 0;
            await loadWithTimeout(safeStartTime);
            publishTracks();
            void refreshSourceInventory();
        };

        const destroy = () => {
            destroyed = true;
            inventoryGeneration += 1;
            player.removeEventListener("trackschanged", handleTracksChanged);
            player.removeEventListener("variantchanged", handleTracksChanged);
            player.removeEventListener("adaptation", handleTracksChanged);
            video.removeEventListener("playing", handleVideoPlaying);
            return player.destroy();
        };

        return {player, refreshTracks: publishTracks, reload, destroy};
    } catch (error) {
        destroyed = true;
        player.removeEventListener("trackschanged", handleTracksChanged);
        player.removeEventListener("variantchanged", handleTracksChanged);
        player.removeEventListener("adaptation", handleTracksChanged);
        video.removeEventListener("playing", handleVideoPlaying);
        await player.destroy().catch(() => {});
        throw error;
    }
}
