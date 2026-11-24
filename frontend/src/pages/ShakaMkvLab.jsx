import {useEffect, useRef, useState} from "react";
import {useNavigate} from "react-router-dom";
import {API_URL} from "../api.js";
import {endAuthSession, getToken} from "./dashboard/utils.js";

const SHAKA_VERSION = "5.3.6";
const AUDIO_SEGMENT_SECONDS = 10;
const AUDIO_SEGMENTS_AHEAD = 2;
const AUDIO_MSE_MIME = 'audio/mp4; codecs="mp4a.40.2"';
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

function matroskaCodecLabel(codecId) {
    const labels = {
        A_EAC3: "E-AC-3",
        A_AC3: "AC-3",
        A_AAC: "AAC",
        A_OPUS: "Opus",
        "A_MPEG/L3": "MP3",
        A_FLAC: "FLAC",
        A_VORBIS: "Vorbis",
    };
    return labels[codecId] || codecId || "Unknown codec";
}

function matroskaLanguageLabel(language) {
    const labels = {
        en: "English", eng: "English",
        hi: "Hindi", hin: "Hindi",
        ja: "Japanese", jpn: "Japanese",
        fr: "French", fra: "French", fre: "French",
        de: "German", deu: "German", ger: "German",
        es: "Spanish", spa: "Spanish",
        und: "Unknown language",
    };
    const value = String(language || "und").toLowerCase();
    return labels[value] || value;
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


function getResponseHeader(headers, name) {
    if (headers?.get) return headers.get(name) || "";
    return responseHeader(headers, name) || "";
}

function filenameFromHeaders(headers) {
    const disposition = getResponseHeader(headers, "content-disposition");
    const encoded = disposition.match(/filename\*\s*=\s*UTF-8''([^;]+)/i);
    if (encoded) {
        try {
            return decodeURIComponent(encoded[1].trim().replace(/^["']|["']$/g, ""));
        } catch {
            return encoded[1].trim().replace(/^["']|["']$/g, "");
        }
    }
    const quoted = disposition.match(/filename\s*=\s*"([^"]+)"/i);
    if (quoted) return quoted[1];
    const plain = disposition.match(/filename\s*=\s*([^;]+)/i);
    return plain ? plain[1].trim().replace(/^["']|["']$/g, "") : "";
}

const AUDIO_FILE_EXTENSIONS = new Set([
    "aac", "ac3", "eac3", "mp3", "mp2", "m4a", "m4b", "m4p",
    "mka", "oga", "ogg", "opus", "flac", "wav", "wave", "aif",
    "aiff", "caf", "amr", "wma",
]);
const VIDEO_FILE_EXTENSIONS = new Set([
    "mkv", "mk3d", "mp4", "m4v", "mov", "webm", "ogv", "avi",
    "mpg", "mpeg", "m2v", "ts", "mts", "m2ts", "3gp", "3g2",
    "flv", "wmv",
]);

function classifyMediaStream(contentType, filename) {
    const mimeType = String(contentType || "application/octet-stream")
        .split(";")[0].trim().toLowerCase();
    const safeFilename = String(filename || "").split(/[?#]/, 1)[0];
    const extensionMatch = safeFilename.toLowerCase().match(/\.([a-z0-9]+)$/);
    const extension = extensionMatch ? extensionMatch[1] : "";

    const isMatroska = /matroska|x-mkv/i.test(mimeType)
        || ["mkv", "mka", "mks", "mk3d"].includes(extension);
    const isManifest = /application\/dash\+xml|application\/vnd\.apple\.mpegurl|application\/x-mpegurl/i.test(mimeType)
        || ["mpd", "m3u8", "m3u"].includes(extension);

    const isAudio = mimeType.startsWith("audio/")
        || (AUDIO_FILE_EXTENSIONS.has(extension) && !mimeType.startsWith("video/"));
    const isVideo = mimeType.startsWith("video/")
        || (VIDEO_FILE_EXTENSIONS.has(extension) && !isAudio);
    const isMedia = isMatroska || isManifest || isAudio || isVideo;

    return {
        mimeType,
        filename: safeFilename,
        extension,
        mediaKind: isAudio && !isVideo ? "audio" : "video",
        strategy: isMatroska || isManifest ? "shaka" : "native",
        isMatroska,
        isManifest,
        isMedia,
    };
}

function waitForMediaMetadata(element, timeoutMs = 60000) {
    if (!element) return Promise.resolve(false);
    return new Promise((resolve) => {
        let settled = false;
        const finish = (ready) => {
            if (settled) return;
            settled = true;
            window.clearTimeout(timer);
            element.removeEventListener("loadedmetadata", onLoaded);
            element.removeEventListener("canplay", onCanPlay);
            element.removeEventListener("error", onError);
            element.removeEventListener("abort", onCancelled);
            element.removeEventListener("emptied", onCancelled);
            resolve(ready);
        };
        const onLoaded = () => finish(true);
        const onCanPlay = () => finish(true);
        const onError = () => finish(false);
        const onCancelled = () => {
            // "emptied" is expected while load() installs a new URL. It means
            // cancellation only after the src attribute has actually been removed.
            if (!element.getAttribute("src")) finish(false);
        };
        const timer = window.setTimeout(() => finish(false), timeoutMs);
        element.addEventListener("loadedmetadata", onLoaded, {once: true});
        element.addEventListener("canplay", onCanPlay, {once: true});
        element.addEventListener("error", onError, {once: true});
        element.addEventListener("abort", onCancelled);
        element.addEventListener("emptied", onCancelled);
    });
}

function waitForMediaBuffer(element, minimumAheadSeconds = 1.5, timeoutMs = 45000) {
    if (!element) return Promise.resolve(false);
    return new Promise((resolve) => {
        let settled = false;
        const hasBuffer = () => {
            const current = Number.isFinite(element.currentTime) ? element.currentTime : 0;
            let ahead = 0;
            for (let index = 0; index < element.buffered.length; index += 1) {
                const start = element.buffered.start(index);
                const end = element.buffered.end(index);
                if (current >= start - 0.25 && current <= end) {
                    ahead = Math.max(ahead, end - current);
                }
            }
            // Do not treat a single decodable packet as a useful prebuffer.
            // Require a real forward TimeRange so the video does not race ahead
            // while the independent transcoded stream is still catching up.
            return ahead >= minimumAheadSeconds;
        };
        const finish = (ready) => {
            if (settled) return;
            settled = true;
            window.clearTimeout(timer);
            element.removeEventListener("progress", check);
            element.removeEventListener("loadeddata", check);
            element.removeEventListener("canplay", check);
            element.removeEventListener("timeupdate", check);
            resolve(ready);
        };
        const check = () => {
            if (hasBuffer()) finish(true);
        };
        const timer = window.setTimeout(() => finish(hasBuffer()), timeoutMs);
        element.addEventListener("progress", check);
        element.addEventListener("loadeddata", check);
        element.addEventListener("canplay", check);
        element.addEventListener("timeupdate", check);
        check();
    });
}





function waitForMediaSeek(element, targetTime, timeoutMs = 45000) {
    if (!element) return Promise.resolve(false);
    const maximum = Number.isFinite(element.duration) && element.duration > 0
        ? Math.max(0, element.duration - 0.05)
        : Math.max(0, targetTime);
    const target = Math.min(Math.max(0, targetTime), maximum);
    if (Math.abs((element.currentTime || 0) - target) < 0.2 && element.readyState >= 2) {
        return Promise.resolve(true);
    }

    return new Promise((resolve) => {
        let settled = false;
        const finish = (success) => {
            if (settled) return;
            settled = true;
            window.clearTimeout(timer);
            element.removeEventListener("seeked", onSeeked);
            element.removeEventListener("error", onError);
            resolve(success);
        };
        const onSeeked = () => finish(true);
        const onError = () => finish(false);
        const timer = window.setTimeout(() => finish(
            Math.abs((element.currentTime || 0) - target) < 0.75 && element.readyState >= 2
        ), timeoutMs);
        element.addEventListener("seeked", onSeeked, {once: true});
        element.addEventListener("error", onError, {once: true});
        try {
            element.currentTime = target;
        } catch {
            finish(false);
        }
    });
}

function waitForBufferedRange(element, targetTime, minimumAheadSeconds = 0.25, timeoutMs = 30000) {
    if (!element) return Promise.resolve(false);
    return new Promise((resolve) => {
        let settled = false;
        const hasBuffer = () => {
            for (let index = 0; index < element.buffered.length; index += 1) {
                const start = element.buffered.start(index);
                const end = element.buffered.end(index);
                if (targetTime >= start - 0.15 && targetTime <= end) {
                    return end - targetTime >= minimumAheadSeconds;
                }
            }
            return false;
        };
        const finish = (ready) => {
            if (settled) return;
            settled = true;
            window.clearTimeout(timer);
            for (const name of ["progress", "loadeddata", "canplay", "timeupdate", "seeked"]) {
                element.removeEventListener(name, check);
            }
            resolve(ready);
        };
        const check = () => {
            if (hasBuffer()) finish(true);
        };
        const timer = window.setTimeout(() => finish(hasBuffer()), timeoutMs);
        for (const name of ["progress", "loadeddata", "canplay", "timeupdate", "seeked"]) {
            element.addEventListener(name, check);
        }
        check();
    });
}


function readEbmlVint(bytes, offset, keepMarker) {
    if (offset >= bytes.length) return null;
    const first = bytes[offset];
    let mask = 0x80;
    let length = 1;
    while (length <= 8 && !(first & mask)) {
        mask >>= 1;
        length += 1;
    }
    if (length > 8 || offset + length > bytes.length) return null;

    let value = BigInt(keepMarker ? first : first & (mask - 1));
    for (let index = 1; index < length; index += 1) {
        value = (value << 8n) | BigInt(bytes[offset + index]);
    }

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

    return {
        id: id.value,
        dataStart,
        end: size.unknownSize ? Infinity : dataStart + size.value,
        unknownSize: size.unknownSize,
    };
}

function readEbmlUint(bytes, start, end) {
    if (end <= start || end - start > 8) return null;
    let value = 0n;
    for (let index = start; index < end; index += 1) {
        value = (value << 8n) | BigInt(bytes[index]);
    }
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
    return audioObjectType === 5 || audioObjectType === 29
        ? "mp4a.40.5"
        : "mp4a.40." + audioObjectType;
}

function parseMatroskaTrackEntry(bytes, entry) {
    const track = {
        number: null,
        type: null,
        codecId: "",
        name: "",
        language: "und",
        enabled: true,
        isDefault: true,
        channels: null,
        sampleRate: null,
        codecPrivate: null,
    };
    let bcp47Language = "";
    let position = entry.dataStart;

    while (position < entry.end) {
        const field = readEbmlElement(bytes, position);
        if (!field || field.end > entry.end || field.end > bytes.length) return null;
        const readUint = () => readEbmlUint(bytes, field.dataStart, field.end);

        switch (field.id) {
            case 0xD7:
                track.number = readUint();
                break;
            case 0x83:
                track.type = readUint();
                break;
            case 0xB9:
                track.enabled = readUint() !== 0;
                break;
            case 0x88:
                track.isDefault = readUint() !== 0;
                break;
            case 0x86:
                track.codecId = readEbmlString(bytes, field.dataStart, field.end);
                break;
            case 0x536E:
                track.name = readEbmlString(bytes, field.dataStart, field.end);
                break;
            case 0x22B59C:
                track.language = readEbmlString(bytes, field.dataStart, field.end);
                break;
            case 0x22B59D:
                bcp47Language = readEbmlString(bytes, field.dataStart, field.end);
                break;
            case 0x63A2:
                track.codecPrivate = bytes.slice(field.dataStart, field.end);
                break;
            case 0xE1: {
                let audioPosition = field.dataStart;
                while (audioPosition < field.end) {
                    const audioField = readEbmlElement(bytes, audioPosition);
                    if (!audioField || audioField.end > field.end || audioField.end > bytes.length) return null;
                    if (audioField.id === 0x9F) {
                        track.channels = readEbmlUint(bytes, audioField.dataStart, audioField.end);
                    } else if (audioField.id === 0xB5) {
                        track.sampleRate = readEbmlFloat(bytes, audioField.dataStart, audioField.end);
                    }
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

    const usesWebmContainer = ["A_OPUS", "A_VORBIS"].includes(track.codecId);
    const usesRawMpegAudio = track.codecId === "A_MPEG/L3";
    track.mimeType = usesRawMpegAudio
        ? "audio/mpeg"
        : "audio/" + (usesWebmContainer ? "webm" : "mp4") + (track.codecString
            ? '; codecs="' + track.codecString + '"'
            : "");

    return track;
}

function parseMatroskaAudioTrackHeader(bytes) {
    const ebml = readEbmlElement(bytes, 0);
    if (!ebml || ebml.id !== 0x1A45DFA3 || ebml.end > bytes.length) {
        return {complete: false, tracks: []};
    }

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
            let audioIndex = 0;
            while (trackPosition < element.end) {
                const entry = readEbmlElement(bytes, trackPosition);
                if (!entry || entry.end > element.end || entry.end > bytes.length) {
                    return {complete: false, tracks: []};
                }
                if (entry.id === 0xAE) {
                    const track = parseMatroskaTrackEntry(bytes, entry);
                    if (!track) return {complete: false, tracks: []};
                    if (!track.notAudio) {
                        track.audioIndex = audioIndex++;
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

async function inspectMatroskaAudioTracks(streamUrl, appendLog) {
    const mediaSource = window.ManagedMediaSource || window.MediaSource;
    const maxHeaderBytes = 1024 * 1024;

    for (let requestedBytes = 65536; requestedBytes <= maxHeaderBytes; requestedBytes *= 2) {
        const response = await fetch(streamUrl, {
            method: "GET",
            headers: {Range: "bytes=0-" + (requestedBytes - 1)},
            cache: "no-store",
            credentials: "omit",
        });
        if (response.status !== 206) {
            await response.body?.cancel().catch(() => {});
            throw new Error("Matroska track inventory expected HTTP 206 but received HTTP " + response.status + ".");
        }

        const bytes = new Uint8Array(await response.arrayBuffer());
        const parsed = parseMatroskaAudioTrackHeader(bytes);
        if (!parsed.complete) {
            if (bytes.byteLength < requestedBytes) break;
            continue;
        }

        const tracks = parsed.tracks.map((track) => {
            const supported = Boolean(track.mimeType && mediaSource?.isTypeSupported?.(track.mimeType));
            return {
                ...track,
                mseSupported: supported,
                needsAacConversion: !supported,
            };
        });

        appendLog("SUCCESS", "Independent Matroska EBML scan found every audio TrackEntry, including tracks Shaka omits when the browser cannot decode them.", {
            requestedBytes,
            receivedBytes: bytes.byteLength,
            audioTracksFound: tracks.length,
            audioTracks: tracks.map((track) => ({
                audioIndex: track.audioIndex,
                trackNumber: track.number,
                name: track.name,
                language: track.language,
                codecId: track.codecId,
                codecString: track.codecString || "unmapped",
                channels: track.channels,
                sampleRate: track.sampleRate,
                enabledInFile: track.enabled,
                defaultInFile: track.isDefault,
                mseSupported: track.mseSupported,
                needsAacConversion: track.needsAacConversion,
            })),
        });
        return tracks;
    }

    appendLog("WARN", "Could not read a complete Matroska Tracks element within the 1 MiB metadata scan limit.");
    return [];
}

function normalizeAudioLanguage(language) {
    const value = String(language || "und").trim().toLowerCase();
    const primary = value.split(/[-_]/, 1)[0] || "und";
    const aliases = {
        eng: "en",
        hin: "hi",
        jpn: "ja",
        fra: "fr",
        fre: "fr",
        deu: "de",
        ger: "de",
        spa: "es",
        und: "und",
    };
    return aliases[primary] || primary;
}

function matchSourceAudioTrack(sourceTrack, shakaTracks) {
    const sourceLanguage = normalizeAudioLanguage(sourceTrack.language);
    const codec = sourceTrack.codecString;
    const candidates = shakaTracks.filter((track) => {
        const languageMatches = normalizeAudioLanguage(track.language) === sourceLanguage;
        const codecMatches = codec && String(track.codecs || "").toLowerCase() === codec.toLowerCase();
        const labelMatches = sourceTrack.name && track.label === sourceTrack.name;
        return languageMatches && (codecMatches || labelMatches);
    });
    if (candidates.length === 1) return candidates[0];
    if (candidates.length > 1) {
        const active = candidates.find((track) => track.active);
        if (active) return active;
    }
    return null;
}

async function inspectMkvTracks(shaka, streamUrl, appendLog) {
    const IndexParser = shaka?.mkv?.MatroskaIndexParser;
    const CodecTools = shaka?.mkv?.MatroskaCodecs;
    if (!IndexParser?.parseHeader || !CodecTools?.getCodecs || !CodecTools?.getContentType) {
        appendLog("INFO", "Shaka's internal Matroska metadata parser is not exposed; the lab's independent EBML TrackEntry scanner is used to inventory all source audio tracks.");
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
            const usesRawMpegAudio = CodecTools.usesRawMpegAudio?.(track.codecId) === true;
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
                usesRawMpegAudio,
            };

            if (!codecs) {
                appendLog("WARN", "Shaka cannot create a supported codec string for this MKV track.", item);
                continue;
            }

            appendLog("TRACK", "Actual MKV track discovered.", item);

            if (contentType !== "audio" && contentType !== "video") continue;
            const mime = usesRawMpegAudio
                ? "audio/mpeg"
                : contentType + (usesWebm ? "/webm" : "/mp4") + '; codecs="' + codecs + '"';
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
    appendLog("INFO", "Checking browser playback capabilities with container-correct codec probes.", {
        secureContext: window.isSecureContext,
        mediaSourceAvailable: Boolean(mediaSource),
        mediaSourceTypeCheckAvailable: Boolean(mediaSource?.isTypeSupported),
        mediaCapabilitiesAvailable: Boolean(navigator.mediaCapabilities?.decodingInfo),
        videoDecoderAvailable: typeof window.VideoDecoder === "function",
        userAgent: navigator.userAgent,
    });

    const candidates = [
        {kind: "video", label: "H.264 High in MP4", nativeMime: 'video/mp4; codecs="avc1.640028"', mseMime: 'video/mp4; codecs="avc1.640028"'},
        {kind: "video", label: "HEVC Main 8-bit in MP4", nativeMime: 'video/mp4; codecs="hvc1.1.6.L120.B0"', mseMime: 'video/mp4; codecs="hvc1.1.6.L120.B0"'},
        {kind: "video", label: "HEVC Main 10-bit in MP4", nativeMime: 'video/mp4; codecs="hvc1.2.4.L123.B0"', mseMime: 'video/mp4; codecs="hvc1.2.4.L123.B0"'},
        {kind: "video", label: "VP9 in WebM", nativeMime: 'video/webm; codecs="vp09.00.40.08"', mseMime: 'video/webm; codecs="vp09.00.40.08"'},
        {kind: "video", label: "VP8 in WebM", nativeMime: 'video/webm; codecs="vp8"', mseMime: 'video/webm; codecs="vp8"'},
        {kind: "video", label: "AV1 in MP4", nativeMime: 'video/mp4; codecs="av01.0.08M.08"', mseMime: 'video/mp4; codecs="av01.0.08M.08"'},
        {kind: "audio", label: "AAC-LC in MP4", nativeMime: 'audio/mp4; codecs="mp4a.40.2"', mseMime: 'audio/mp4; codecs="mp4a.40.2"'},
        {kind: "audio", label: "HE-AAC in MP4", nativeMime: 'audio/mp4; codecs="mp4a.40.5"', mseMime: 'audio/mp4; codecs="mp4a.40.5"'},
        {kind: "audio", label: "Opus in WebM", nativeMime: 'audio/webm; codecs="opus"', mseMime: 'audio/webm; codecs="opus"'},
        {kind: "audio", label: "AC-3 in MP4", nativeMime: 'audio/mp4; codecs="ac-3"', mseMime: 'audio/mp4; codecs="ac-3"'},
        {kind: "audio", label: "E-AC-3 in MP4", nativeMime: 'audio/mp4; codecs="ec-3"', mseMime: 'audio/mp4; codecs="ec-3"'},
        {kind: "audio", label: "MP3", nativeMime: "audio/mpeg", mseMime: "audio/mpeg"},
        {kind: "audio", label: "FLAC", nativeMime: "audio/flac", mseMime: 'audio/mp4; codecs="flac"'},
        {kind: "audio", label: "Vorbis in Ogg/WebM", nativeMime: 'audio/ogg; codecs="vorbis"', mseMime: 'audio/webm; codecs="vorbis"'},
    ];

    for (const candidate of candidates) {
        const nativeElement = candidate.kind === "video"
            ? document.createElement("video")
            : document.createElement("audio");
        let nativeCanPlay = "";
        let mseSupported = null;

        try {
            nativeCanPlay = nativeElement.canPlayType(candidate.nativeMime);
        } catch (error) {
            appendLog("WARN", "Native codec capability probe threw an exception.", {
                codec: candidate.label,
                mimeType: candidate.nativeMime,
                error: error?.message || String(error),
            });
        }

        if (mediaSource?.isTypeSupported) {
            try {
                mseSupported = Boolean(mediaSource.isTypeSupported(candidate.mseMime));
            } catch (error) {
                appendLog("WARN", "MediaSource codec capability probe threw an exception.", {
                    codec: candidate.label,
                    mimeType: candidate.mseMime,
                    error: error?.message || String(error),
                });
            }
        }

        appendLog(nativeCanPlay || mseSupported ? "SUCCESS" : "WARN", "Codec capability probe.", {
            codec: candidate.label,
            nativeMimeType: candidate.nativeMime,
            nativeCanPlay: nativeCanPlay || "no",
            mseMimeType: candidate.mseMime,
            mseSupported: mseSupported === null ? "unavailable" : mseSupported,
        });

        if (!mseSupported || !navigator.mediaCapabilities?.decodingInfo) continue;
        const config = {
            contentType: candidate.mseMime,
            ...(candidate.kind === "video"
                ? {width: 1920, height: 1080, bitrate: 12000000, framerate: 30}
                : {
                    channels: candidate.label === "AC-3 in MP4" || candidate.label === "E-AC-3 in MP4" ? "6" : "2",
                    bitrate: candidate.mseMime.includes("ac-3") || candidate.mseMime.includes("ec-3") ? 640000 : 192000,
                    samplerate: 48000,
                }),
        };

        try {
            const result = await navigator.mediaCapabilities.decodingInfo({
                type: "media-source",
                [candidate.kind]: config,
            });
            appendLog(result.supported ? "SUCCESS" : "WARN", "MediaCapabilities estimate for codec/container pair.", {
                codec: candidate.label,
                mimeType: candidate.mseMime,
                supported: Boolean(result.supported),
                smooth: Boolean(result.smooth),
                powerEfficient: Boolean(result.powerEfficient),
            });
        } catch (error) {
            appendLog("WARN", "MediaCapabilities query could not evaluate this codec/container pair.", {
                codec: candidate.label,
                mimeType: candidate.mseMime,
                error: error?.message || String(error),
            });
        }
    }

    appendLog("INFO", "Native canPlayType and MediaSource checks are separate hints. A codec is not globally unsupported merely because one container/API combination returns false; actual file playback remains the definitive test.");
}

const inputClass = "h-11 min-w-0 flex-1 rounded-lg border border-white/10 bg-[#0b100d] px-3 text-sm text-white outline-none placeholder:text-white/30 focus:border-emerald-500/60 disabled:opacity-40";
const buttonClass = "inline-flex h-11 items-center justify-center rounded-lg border border-white/10 bg-white/[0.07] px-4 text-sm font-medium text-white transition hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-40";
const primaryButtonClass = "inline-flex h-11 items-center justify-center rounded-lg border border-emerald-500/40 bg-emerald-700 px-5 text-sm font-semibold text-white transition hover:bg-emerald-600 disabled:cursor-not-allowed disabled:opacity-40";

export default function ShakaMkvLab() {
    const navigate = useNavigate();
    const videoRef = useRef(null);
    const audioRef = useRef(null);
    const activeMediaRef = useRef(null);
    const activeStreamUrlRef = useRef("");
    const externalAudioActiveRef = useRef(false);
    const externalAudioStartTimeRef = useRef(0);
    const suppressAudioPauseRef = useRef(false);
    const externalAudioShouldPlayRef = useRef(false);
    const externalAudioPreparedRef = useRef(false);
    const programmaticVideoPauseRef = useRef(false);
    const audioBufferReadyRef = useRef(false);
    const audioPreparationTimerRef = useRef(null);
    const audioPreparationPollBusyRef = useRef(false);
    const audioPreparationGenerationRef = useRef(0);
    const audioSegmentRequestsRef = useRef(new Set());
    const audioSegmentStatesRef = useRef({});
    const audioMediaSourceRef = useRef(null);
    const audioSourceBufferRef = useRef(null);
    const audioObjectUrlRef = useRef("");
    const audioAppendedSegmentsRef = useRef(new Set());
    const audioAppendPromiseRef = useRef(Promise.resolve());
    const lastAudioPrefetchWindowRef = useRef(-1);
    const audioRestartAtRef = useRef(0);
    const audioSyncRateRef = useRef(1);
    const audioSelectionGenerationRef = useRef(0);
    const playerRef = useRef(null);
    const logAreaRef = useRef(null);
    const logsRef = useRef([]);
    const metricsTimerRef = useRef(null);

    const [fileId, setFileId] = useState("");
    const [mediaKind, setMediaKind] = useState("video");
    const [playbackMode, setPlaybackMode] = useState("");
    const [loading, setLoading] = useState(false);
    const [loaded, setLoaded] = useState(false);
    const [logs, setLogs] = useState([]);
    const [tracks, setTracks] = useState({audio: [], video: [], text: []});
    const [sourceAudioTracks, setSourceAudioTracks] = useState([]);
    const [audioPreparation, setAudioPreparation] = useState({});
    const [audioTimelineWindow, setAudioTimelineWindow] = useState(0);
    const [selectedSourceAudioIndex, setSelectedSourceAudioIndex] = useState("");
    const [externalAudioActive, setExternalAudioActive] = useState(false);
    const [externalAudioPlaying, setExternalAudioPlaying] = useState(false);
    const [audioConversionLoading, setAudioConversionLoading] = useState(false);
    const [audioConversionLabel, setAudioConversionLabel] = useState("");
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

    const setAudioSegmentState = (key, value) => {
        audioSegmentStatesRef.current = {
            ...audioSegmentStatesRef.current,
            [key]: value,
        };
        setAudioPreparation((current) => ({...current, [key]: value}));
    };

    const pollAudioSegmentStatuses = async () => {
        const streamUrl = activeStreamUrlRef.current;
        const generation = audioPreparationGenerationRef.current;
        if (!streamUrl || audioPreparationPollBusyRef.current) return;
        audioPreparationPollBusyRef.current = true;

        try {
            const pendingKeys = [...audioSegmentRequestsRef.current].filter((key) => {
                const state = audioSegmentStatesRef.current[key];
                return !state || !["ready", "failed", "cancelled"].includes(state.status);
            });

            if (!pendingKeys.length) {
                if (audioPreparationTimerRef.current) {
                    window.clearInterval(audioPreparationTimerRef.current);
                    audioPreparationTimerRef.current = null;
                }
                return;
            }

            await Promise.all(pendingKeys.map(async (key) => {
                const [rawTrack, rawSegment] = key.split(":");
                const audioIndex = Number(rawTrack);
                const segmentIndex = Number(rawSegment);
                const baseUrl = streamUrl + "/audio/" + audioIndex + "/segments/" + segmentIndex;
                const response = await fetch(baseUrl + "/status", {cache: "no-store"});
                let result = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(result.detail || "HTTP " + response.status);

                if (result.status === "not_started") {
                    const retry = await fetch(baseUrl + "/prepare", {
                        method: "POST",
                        cache: "no-store",
                    });
                    result = await retry.json().catch(() => ({}));
                    if (!retry.ok) throw new Error(result.detail || "HTTP " + retry.status);
                }

                if (generation !== audioPreparationGenerationRef.current
                    || activeStreamUrlRef.current !== streamUrl) return;
                setAudioSegmentState(key, result);
                if (result.status === "failed") {
                    audioSegmentRequestsRef.current.delete(key);
                }
                if (result.status === "ready" && externalAudioPreparedRef.current) {
                    const selected = sourceAudioTracks.find((track) => track.audioIndex === audioIndex);
                    if (selected) {
                        void appendReadyAudioSegments(selected, videoRef.current?.currentTime || 0).catch((error) => {
                            appendLog("WARN", "Could not append a prepared audio segment.", {
                                audioIndex,
                                error: error?.message || String(error),
                            });
                        });
                    }
                }
            }));
        } catch (error) {
            appendLog("WARN", "Could not refresh live audio segment status.", {
                error: error?.message || String(error),
            });
        } finally {
            audioPreparationPollBusyRef.current = false;
            if (generation !== audioPreparationGenerationRef.current
                || activeStreamUrlRef.current !== streamUrl) {
                if (audioPreparationTimerRef.current) window.clearInterval(audioPreparationTimerRef.current);
                audioPreparationTimerRef.current = null;
            }
        }
    };

    const startAudioSegmentPolling = () => {
        if (audioPreparationTimerRef.current) return;
        audioPreparationTimerRef.current = window.setInterval(() => {
            void pollAudioSegmentStatuses();
        }, 750);
        void pollAudioSegmentStatuses();
    };

    const requestAudioSegment = async (streamUrl, sourceTrack, segmentIndex) => {
        if (!streamUrl || segmentIndex < 0) return;
        const key = String(sourceTrack.audioIndex) + ":" + String(segmentIndex);
        const current = audioSegmentStatesRef.current[key];
        if (current && ["queued", "preparing", "ready"].includes(current.status)) return;
        if (audioSegmentRequestsRef.current.has(key)) return;

        audioSegmentRequestsRef.current.add(key);
        setAudioSegmentState(key, {
            status: "queued",
            segment_start: segmentIndex * AUDIO_SEGMENT_SECONDS,
            segment_end: (segmentIndex + 1) * AUDIO_SEGMENT_SECONDS,
            size: 0,
        });
        startAudioSegmentPolling();

        try {
            const response = await fetch(
                streamUrl + "/audio/" + sourceTrack.audioIndex
                    + "/segments/" + segmentIndex + "/prepare",
                {method: "POST", cache: "no-store"},
            );
            const result = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(result.detail || "HTTP " + response.status);
            if (activeStreamUrlRef.current !== streamUrl) return;
            setAudioSegmentState(key, result);
            startAudioSegmentPolling();
        } catch (error) {
            if (activeStreamUrlRef.current !== streamUrl) return;
            audioSegmentRequestsRef.current.delete(key);
            setAudioSegmentState(key, {
                status: "failed",
                segment_start: segmentIndex * AUDIO_SEGMENT_SECONDS,
                segment_end: (segmentIndex + 1) * AUDIO_SEGMENT_SECONDS,
                size: 0,
                error: error?.message || String(error),
            });
            appendLog("ERROR", "Could not queue a live audio segment.", {
                audioIndex: sourceTrack.audioIndex,
                segmentIndex,
                error: error?.message || String(error),
            });
        }
    };

    const ensureAudioSegmentsAhead = (
        targetTime,
        sourceTracks = sourceAudioTracks,
        streamUrl = activeStreamUrlRef.current,
    ) => {
        if (!streamUrl || !Number.isFinite(Number(targetTime))) return;
        const baseSegment = Math.max(0, Math.floor(Math.max(0, Number(targetTime)) / AUDIO_SEGMENT_SECONDS));
        setAudioTimelineWindow(baseSegment);
        lastAudioPrefetchWindowRef.current = baseSegment;

        const incompatibleTracks = sourceTracks.filter((track) => !track.mseSupported);
        for (const track of incompatibleTracks) {
            for (let offset = 0; offset <= AUDIO_SEGMENTS_AHEAD; offset += 1) {
                void requestAudioSegment(streamUrl, track, baseSegment + offset);
            }
        }
    };

    const startBackgroundAudioPreparation = (streamUrl, sourceTracks) => {
        const incompatibleTracks = sourceTracks.filter((track) => !track.mseSupported);
        audioPreparationGenerationRef.current += 1;
        audioSegmentRequestsRef.current = new Set();
        audioSegmentStatesRef.current = {};
        setAudioPreparation({});
        lastAudioPrefetchWindowRef.current = -1;

        if (audioPreparationTimerRef.current) {
            window.clearInterval(audioPreparationTimerRef.current);
            audioPreparationTimerRef.current = null;
        }
        if (!incompatibleTracks.length) return;

        appendLog("INFO", "Starting live, time-windowed audio demux. Only the current video segment and the next two 10-second segments are requested; future parts are not demuxed until playback approaches them.", {
            tracks: incompatibleTracks.map((track) => ({
                audioIndex: track.audioIndex,
                language: track.language,
                codec: track.codecId,
            })),
            segmentSeconds: AUDIO_SEGMENT_SECONDS,
            lookAheadSegments: AUDIO_SEGMENTS_AHEAD,
            maxConcurrentFfmpegJobs: 1,
        });

        ensureAudioSegmentsAhead(0, incompatibleTracks, streamUrl);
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
        appendLog("INFO", "Inspecting stream response headers with HEAD.");
        let headResponse = null;
        try {
            headResponse = await fetch(streamUrl, {
                method: "HEAD",
                cache: "no-store",
                credentials: "omit",
            });
        } catch (error) {
            appendLog("WARN", "HEAD metadata request failed; the range response will be used for MIME detection.", {
                error: error?.message || String(error),
            });
        }

        if (headResponse && !headResponse.ok) {
            appendLog("WARN", "HEAD metadata request returned a non-success status.", {
                status: headResponse.status,
            });
        }

        let contentType = getResponseHeader(headResponse?.headers, "content-type").split(";")[0].trim().toLowerCase();
        const contentLength = getResponseHeader(headResponse?.headers, "content-length");
        const acceptRanges = getResponseHeader(headResponse?.headers, "accept-ranges");
        const filename = filenameFromHeaders(headResponse?.headers);

        appendLog("INFO", "Stream metadata discovered.", {
            headStatus: headResponse?.status ?? null,
            contentType: contentType || "not provided",
            contentLength: contentLength || "not provided",
            acceptRanges: acceptRanges || "not provided",
            filename: filename || "not exposed",
        });

        appendLog("INFO", "Checking HTTP byte-range support.");
        const response = await fetch(streamUrl, {
            method: "GET",
            headers: {Range: "bytes=0-1"},
            cache: "no-store",
            credentials: "omit",
        });
        const contentRange = response.headers.get("content-range") || "";
        const rangeContentType = (response.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
        const rangeContentLength = response.headers.get("content-length") || "";
        const rangeFilename = filenameFromHeaders(response.headers);
        await response.body?.cancel().catch(() => {});

        if (!contentType) contentType = rangeContentType;
        const detectedFilename = filename || rangeFilename;

        if (response.status === 206 && /^bytes 0-1\/\d+$/i.test(contentRange)) {
            setRangeStatus("Pass · HTTP 206");
            appendLog("SUCCESS", "Byte-range request passed.", {
                status: response.status,
                contentRange,
                contentLength: rangeContentLength || contentLength || "not provided",
            });
        } else {
            setRangeStatus("Failed · HTTP " + response.status);
            appendLog(response.ok ? "WARN" : "ERROR", "Byte-range response was not the expected HTTP 206.", {
                status: response.status,
                contentRange: contentRange || "missing",
                contentLength: rangeContentLength || "not provided",
            });
            if (!response.ok) throw new Error("The stream endpoint returned HTTP " + response.status + " to the byte-range request.");
        }

        return {
            contentType: contentType || "application/octet-stream",
            contentLength: contentLength || "",
            acceptRanges: acceptRanges || "",
            filename: detectedFilename || "",
            rangeSupported: response.status === 206 && /^bytes 0-1\/\d+$/i.test(contentRange),
        };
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
            const sourceMimeType = track.mimeType || "";
            if (/matroska/i.test(sourceMimeType)) {
                appendLog("INFO", "Skipping MediaCapabilities with the Matroska input MIME; the exact browser MSE output type was checked by the Matroska parser.", {
                    trackId: track.id,
                    codecs: track.codecs || "",
                });
                continue;
            }
            const mimeType = sourceMimeType || (candidate.kind === "video" ? "video/mp4" : "audio/mp4");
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
        const video = activeMediaRef.current;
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
        setSourceAudioTracks([]);
        setAudioPreparation({});
        audioSegmentRequestsRef.current = new Set();
        audioSegmentStatesRef.current = {};
        audioAppendedSegmentsRef.current = new Set();
        lastAudioPrefetchWindowRef.current = -1;
        audioPreparationGenerationRef.current += 1;
        if (audioPreparationTimerRef.current) {
            window.clearInterval(audioPreparationTimerRef.current);
            audioPreparationTimerRef.current = null;
        }
        setSelectedSourceAudioIndex("");
        externalAudioPreparedRef.current = false;
        audioSelectionGenerationRef.current += 1;
        externalAudioShouldPlayRef.current = false;
        programmaticVideoPauseRef.current = false;
        suppressAudioPauseRef.current = true;
        externalAudioStartTimeRef.current = 0;
        audioBufferReadyRef.current = false;
        clearExternalAudioSource();
        setExternalAudioActive(false);
        setExternalAudioPlaying(false);
        externalAudioActiveRef.current = false;
        setAudioConversionLoading(false);
        setAudioConversionLabel("");
        setSelectedTracks({audio: "", video: "", text: ""});
        setRangeStatus("Checking…");
        setDecodedFrames(null);
        setDroppedFrames(null);

        setPlaybackMode("");
        appendLog("INFO", "StoreLimitless media compatibility test started.", {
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
            for (const element of [videoRef.current, audioRef.current]) {
                if (!element) continue;
                element.pause();
                element.removeAttribute("src");
                element.load();
            }
            activeMediaRef.current = null;
            activeStreamUrlRef.current = "";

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
            activeStreamUrlRef.current = streamUrl;

            const streamInfo = await checkByteRanges(streamUrl);
            const classification = classifyMediaStream(streamInfo.contentType, streamInfo.filename);
            if (!classification.isMedia) {
                throw new Error("This file is not recognized as a supported audio/video media type. Detected MIME type: " + classification.mimeType);
            }

            setMediaKind(classification.mediaKind);
            setPlaybackMode(classification.strategy);
            activeMediaRef.current = classification.mediaKind === "audio" ? audioRef.current : videoRef.current;
            const mediaElement = activeMediaRef.current;
            if (!mediaElement) throw new Error("The selected audio/video element is not mounted.");

            appendLog("INFO", "Media source classified.", {
                filename: classification.filename || "not exposed",
                mimeType: classification.mimeType,
                extension: classification.extension || "unknown",
                mediaKind: classification.mediaKind,
                playbackStrategy: classification.strategy,
                format: classification.isMatroska ? "Matroska" : classification.isManifest ? "adaptive manifest" : "progressive media",
                byteRanges: streamInfo.rangeSupported,
            });

            await runBrowserCodecPreflight(appendLog);
            const sourceAudio = classification.isMatroska
                ? await inspectMatroskaAudioTracks(streamUrl, appendLog)
                : [];
            setSourceAudioTracks(sourceAudio);
            setAudioPreparation({});
            if (classification.isMatroska && sourceAudio.some((track) => !track.mseSupported)) {
                void startBackgroundAudioPreparation(streamUrl, sourceAudio);
            }

            let shakaPlaybackActive = classification.strategy === "shaka";
            if (shakaPlaybackActive) {
                appendLog("INFO", "Loading Shaka Player " + SHAKA_VERSION + " for " + (classification.isMatroska ? "Matroska" : "adaptive manifest") + " playback.");
                let player = null;
                let shakaLoaded = false;
                try {
                    const shaka = await loadShaka();
                    shaka.polyfill.installAll();
                    appendLog("SUCCESS", "Shaka experimental bundle loaded.");

                    if (classification.isMatroska) {
                        await inspectMkvTracks(shaka, streamUrl, appendLog);
                    }

                    player = new shaka.Player();
                    playerRef.current = player;
                    await player.attach(mediaElement);
                    appendLog("SUCCESS", "Shaka attached to the selected browser media element.");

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
                    player.addEventListener("loading", () => appendLog("INFO", "Shaka started loading the media source."));
                    player.addEventListener("streaming", () => appendLog("INFO", "Shaka entered streaming state."));

                    appendLog("INFO", "Calling Shaka load() for the detected media source. The signed URL is not logged.");
                    await player.load(streamUrl);
                    shakaLoaded = true;
                } catch (error) {
                    const nativeCanPlay = mediaElement.canPlayType?.(classification.mimeType) || "";
                    if (!classification.isMatroska && classification.isManifest && nativeCanPlay) {
                        appendLog("WARN", "Shaka could not load this manifest; retrying through native browser playback.", {
                            nativeCanPlay,
                            mimeType: classification.mimeType,
                            error: shakaErrorDetails(error, window.shaka),
                        });
                        if (playerRef.current) {
                            const failedPlayer = playerRef.current;
                            playerRef.current = null;
                            await failedPlayer.destroy().catch(() => {});
                        }
                        shakaPlaybackActive = false;
                        setPlaybackMode("native");
                    } else {
                        throw error;
                    }
                }

                if (shakaLoaded) {
                    setLoaded(true);
                    appendLog("SUCCESS", "Shaka load() completed successfully.", {
                        durationSeconds: Number.isFinite(mediaElement.duration) ? Math.round(mediaElement.duration) : null,
                        readyState: mediaElement.readyState,
                    });
                    const discovered = refreshTracks(player, true);
                    await runMediaCapabilities(discovered);
                    if (sourceAudio.length) {
                        const activeTrack = discovered.audio.find((track) => track.active);
                        const matchingSource = activeTrack
                            ? sourceAudio.find((sourceTrack) =>
                                matchSourceAudioTrack(sourceTrack, [activeTrack]) !== null)
                            : null;
                        const initialSource = matchingSource
                            || sourceAudio.find((track) => track.isDefault && track.mseSupported)
                            || sourceAudio.find((track) => track.mseSupported)
                            || sourceAudio[0];
                        if (initialSource) {
                            setSelectedSourceAudioIndex(String(initialSource.audioIndex));
                        }
                    }
                }
            }

            if (!shakaPlaybackActive) {
                const nativeCanPlay = mediaElement.canPlayType?.(classification.mimeType) || "";
                appendLog(nativeCanPlay ? "SUCCESS" : "WARN", "Native browser playback capability.", {
                    mimeType: classification.mimeType,
                    canPlayType: nativeCanPlay || "no",
                    note: "canPlayType is a hint; actual playback and decoding must still be tested.",
                });

                const metadataPromise = waitForMediaMetadata(mediaElement);
                mediaElement.preload = "metadata";
                mediaElement.src = streamUrl;
                mediaElement.load();
                const metadataReady = await metadataPromise;
                setLoaded(true);
                if (metadataReady) {
                    appendLog("SUCCESS", "Native browser media metadata loaded.", {
                        durationSeconds: Number.isFinite(mediaElement.duration) ? Math.round(mediaElement.duration) : null,
                        readyState: mediaElement.readyState,
                        videoWidth: mediaElement.videoWidth || null,
                        videoHeight: mediaElement.videoHeight || null,
                    });
                } else {
                    appendLog("WARN", "Native playback metadata did not arrive before the diagnostic timeout. Press Play to test the stream; any browser media error will be logged.");
                }
            } else {
                appendLog("INFO", "Shaka track selectors are available below. Press Play and listen to verify audio.");
            }

            await runSeekTest();
            appendLog("INFO", "Automatic checks completed. Browser APIs can report track discovery and media events, but cannot confirm that sound reaches your speakers or measure perceived A/V sync.");

            metricsTimerRef.current = window.setInterval(() => {
                const media = activeMediaRef.current;
                const currentPlayer = playerRef.current;
                if (!media) return;
                const quality = classification.mediaKind === "video" && media.getVideoPlaybackQuality
                    ? media.getVideoPlaybackQuality()
                    : null;
                const stats = currentPlayer?.getStats ? currentPlayer.getStats() : {};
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

    const pauseVideoForAudioBuffer = () => {
        const video = videoRef.current;
        if (!video || video.paused) return;
        programmaticVideoPauseRef.current = true;
        video.pause();
    };

    const clearExternalAudioSource = () => {
        const audio = audioRef.current;
        if (!audio) return;
        suppressAudioPauseRef.current = true;
        audioBufferReadyRef.current = false;
        setExternalAudioPlaying(false);
        audio.pause();

        const mediaSource = audioMediaSourceRef.current;
        const sourceBuffer = audioSourceBufferRef.current;
        if (sourceBuffer?.updating) {
            try {
                sourceBuffer.abort();
            } catch {
                // The source may already be detached by a concurrent seek.
            }
        }
        if (mediaSource && mediaSource.readyState === "open") {
            try {
                mediaSource.endOfStream();
            } catch {
                // It may already be closing after a media-element source reset.
            }
        }
        if (audioObjectUrlRef.current) {
            URL.revokeObjectURL(audioObjectUrlRef.current);
        }
        audioMediaSourceRef.current = null;
        audioSourceBufferRef.current = null;
        audioObjectUrlRef.current = "";
        audioAppendedSegmentsRef.current = new Set();
        audioAppendPromiseRef.current = Promise.resolve();

        audio.removeAttribute("src");
        audio.load();
        audioSyncRateRef.current = 1;
    };

    const stopExternalAudio = () => {
        const audio = audioRef.current;
        const video = videoRef.current;
        audioSelectionGenerationRef.current += 1;
        externalAudioShouldPlayRef.current = false;
        externalAudioPreparedRef.current = false;
        externalAudioStartTimeRef.current = 0;
        audioBufferReadyRef.current = false;
        clearExternalAudioSource();
        externalAudioActiveRef.current = false;
        setExternalAudioActive(false);
        setExternalAudioPlaying(false);
        setAudioConversionLoading(false);
        setAudioConversionLabel("");
        if (video) video.muted = false;
    };

    const waitForAudioSegmentReady = async (sourceTrack, segmentIndex, streamUrl, generation) => {
        const key = String(sourceTrack.audioIndex) + ":" + String(segmentIndex);
        ensureAudioSegmentsAhead(segmentIndex * AUDIO_SEGMENT_SECONDS, [sourceTrack], streamUrl);
        const deadline = Date.now() + 90000;

        while (Date.now() < deadline) {
            if (generation !== audioSelectionGenerationRef.current) return false;
            const state = audioSegmentStatesRef.current[key];
            if (state?.status === "ready") return true;
            if (state?.status === "failed") {
                throw new Error(state.error || "Audio segment " + segmentIndex + " failed to demux.");
            }
            await new Promise((resolve) => window.setTimeout(resolve, 250));
        }
        throw new Error("Timed out waiting for audio segment " + segmentIndex + ".");
    };

    const appendAudioSegment = async (sourceTrack, segmentIndex, generation) => {
        const key = String(sourceTrack.audioIndex) + ":" + String(segmentIndex);
        if (audioAppendedSegmentsRef.current.has(key)) return true;

        const streamUrl = activeStreamUrlRef.current;
        const sourceBuffer = audioSourceBufferRef.current;
        if (!streamUrl || !sourceBuffer) return false;
        const ready = await waitForAudioSegmentReady(sourceTrack, segmentIndex, streamUrl, generation);
        if (!ready || generation !== audioSelectionGenerationRef.current) return false;

        const appendOperation = audioAppendPromiseRef.current.then(async () => {
            if (generation !== audioSelectionGenerationRef.current) return false;
            if (audioAppendedSegmentsRef.current.has(key)) return true;

            const response = await fetch(
                streamUrl + "/audio/" + sourceTrack.audioIndex + "/segments/" + segmentIndex,
                {cache: "no-store"},
            );
            if (!response.ok) {
                const failure = await response.json().catch(() => ({}));
                throw new Error(failure.detail || "Could not fetch audio segment " + segmentIndex + " (HTTP " + response.status + ").");
            }
            const bytes = await response.arrayBuffer();
            if (generation !== audioSelectionGenerationRef.current) return false;

            if (sourceBuffer.updating) {
                await new Promise((resolve, reject) => {
                    const timer = window.setTimeout(() => reject(new Error("Audio SourceBuffer remained busy.")), 15000);
                    sourceBuffer.addEventListener("updateend", () => {
                        window.clearTimeout(timer);
                        resolve();
                    }, {once: true});
                    sourceBuffer.addEventListener("error", () => {
                        window.clearTimeout(timer);
                        reject(new Error("Audio SourceBuffer failed while waiting for its previous segment."));
                    }, {once: true});
                });
            }

            if (generation !== audioSelectionGenerationRef.current
                || audioSourceBufferRef.current !== sourceBuffer) {
                return false;
            }

            // Each cached fMP4 segment has its own init section and a local zero-based
            // timeline. timestampOffset maps its media fragments onto the video clock.
            sourceBuffer.timestampOffset = segmentIndex * AUDIO_SEGMENT_SECONDS;
            await new Promise((resolve, reject) => {
                const onUpdateEnd = () => {
                    cleanup();
                    resolve();
                };
                const onError = () => {
                    cleanup();
                    reject(new Error("The browser rejected an AAC audio segment."));
                };
                const cleanup = () => {
                    sourceBuffer.removeEventListener("updateend", onUpdateEnd);
                    sourceBuffer.removeEventListener("error", onError);
                };
                sourceBuffer.addEventListener("updateend", onUpdateEnd, {once: true});
                sourceBuffer.addEventListener("error", onError, {once: true});
                try {
                    sourceBuffer.appendBuffer(bytes);
                } catch (error) {
                    cleanup();
                    reject(error);
                }
            });

            if (generation !== audioSelectionGenerationRef.current) return false;
            audioAppendedSegmentsRef.current.add(key);
            appendLog("INFO", "Appended one prepared live audio segment to the browser buffer.", {
                audioIndex: sourceTrack.audioIndex,
                segmentIndex,
                startSeconds: segmentIndex * AUDIO_SEGMENT_SECONDS,
                endSeconds: (segmentIndex + 1) * AUDIO_SEGMENT_SECONDS,
                bytes: bytes.byteLength,
            });
            return true;
        });

        audioAppendPromiseRef.current = appendOperation.catch(() => false);
        return appendOperation;
    };

    const appendReadyAudioSegments = async (sourceTrack, targetTime) => {
        if (!externalAudioPreparedRef.current || !audioSourceBufferRef.current) return;
        const generation = audioSelectionGenerationRef.current;
        const baseSegment = Math.max(0, Math.floor(Math.max(0, targetTime) / AUDIO_SEGMENT_SECONDS));
        ensureAudioSegmentsAhead(targetTime, [sourceTrack]);

        for (let offset = 0; offset <= AUDIO_SEGMENTS_AHEAD; offset += 1) {
            const segmentIndex = baseSegment + offset;
            const key = String(sourceTrack.audioIndex) + ":" + String(segmentIndex);
            if (audioAppendedSegmentsRef.current.has(key)) continue;
            if (audioSegmentStatesRef.current[key]?.status !== "ready") break;
            await appendAudioSegment(sourceTrack, segmentIndex, generation);
            if (generation !== audioSelectionGenerationRef.current) return;
        }
    };

    const createAudioMediaSource = async (audio) => {
        if (!window.MediaSource?.isTypeSupported?.(AUDIO_MSE_MIME)) {
            throw new Error("This browser does not support AAC-LC audio through MediaSource Extensions.");
        }

        const mediaSource = new MediaSource();
        const objectUrl = URL.createObjectURL(mediaSource);
        audioMediaSourceRef.current = mediaSource;
        audioObjectUrlRef.current = objectUrl;

        const sourceOpen = new Promise((resolve, reject) => {
            const timer = window.setTimeout(() => reject(new Error("Timed out opening the browser audio buffer.")), 15000);
            mediaSource.addEventListener("sourceopen", () => {
                window.clearTimeout(timer);
                try {
                    const sourceBuffer = mediaSource.addSourceBuffer(AUDIO_MSE_MIME);
                    sourceBuffer.mode = "segments";
                    audioSourceBufferRef.current = sourceBuffer;
                    resolve();
                } catch (error) {
                    reject(error);
                }
            }, {once: true});
            mediaSource.addEventListener("error", () => {
                window.clearTimeout(timer);
                reject(new Error("The browser could not open the AAC MediaSource buffer."));
            }, {once: true});
        });

        audio.preload = "auto";
        audio.src = objectUrl;
        audio.load();
        await sourceOpen;
    };

    const playPreparedSourceAudio = async (sourceTrack) => {
        const video = videoRef.current;
        const audio = audioRef.current;
        const streamUrl = activeStreamUrlRef.current;
        if (!video || !audio || !streamUrl) {
            throw new Error("The segmented audio player is not available.");
        }

        const generation = ++audioSelectionGenerationRef.current;
        const shouldPlay = !video.paused;
        const targetTime = Math.max(0, video.currentTime || 0);
        const baseSegment = Math.floor(targetTime / AUDIO_SEGMENT_SECONDS);
        const label = sourceTrack.name || matroskaLanguageLabel(sourceTrack.language);

        externalAudioShouldPlayRef.current = shouldPlay;
        externalAudioPreparedRef.current = true;
        externalAudioActiveRef.current = true;
        audioBufferReadyRef.current = false;
        externalAudioStartTimeRef.current = 0;
        setExternalAudioActive(true);
        setExternalAudioPlaying(false);
        setSelectedSourceAudioIndex(String(sourceTrack.audioIndex));
        setAudioConversionLoading(true);
        setAudioConversionLabel(label);

        video.muted = true;
        audio.muted = true;
        audio.volume = video.volume;
        audio.playbackRate = video.playbackRate;
        if (shouldPlay) pauseVideoForAudioBuffer();

        clearExternalAudioSource();
        externalAudioPreparedRef.current = true;
        externalAudioActiveRef.current = true;
        externalAudioShouldPlayRef.current = shouldPlay;
        audio.muted = true;

        ensureAudioSegmentsAhead(targetTime, [sourceTrack], streamUrl);
        appendLog("INFO", "Switching to live-demuxed Hindi audio. Waiting only for the current 10-second segment; future segments continue to demux as playback approaches them.", {
            audioIndex: sourceTrack.audioIndex,
            language: sourceTrack.language,
            codecId: sourceTrack.codecId,
            currentSegment: baseSegment,
            targetTimeSeconds: Number(targetTime.toFixed(2)),
        });

        await createAudioMediaSource(audio);
        const currentReady = await waitForAudioSegmentReady(sourceTrack, baseSegment, streamUrl, generation);
        if (!currentReady || generation !== audioSelectionGenerationRef.current) return false;
        await appendAudioSegment(sourceTrack, baseSegment, generation);
        if (generation !== audioSelectionGenerationRef.current) return false;

        // When the user switches near the end of the current window, also wait
        // for the next segment so the first audible buffer does not end immediately.
        const hasFollowingSegment = !Number.isFinite(video.duration)
            || (baseSegment + 1) * AUDIO_SEGMENT_SECONDS < video.duration - 0.1;
        if (hasFollowingSegment && (baseSegment + 1) * AUDIO_SEGMENT_SECONDS - targetTime < 0.35) {
            const nextReady = await waitForAudioSegmentReady(sourceTrack, baseSegment + 1, streamUrl, generation);
            if (nextReady && generation === audioSelectionGenerationRef.current) {
                await appendAudioSegment(sourceTrack, baseSegment + 1, generation);
            }
        } else {
            void appendReadyAudioSegments(sourceTrack, targetTime).catch((error) => {
            appendLog("WARN", "Could not append upcoming audio windows.", {
                audioIndex: sourceTrack.audioIndex,
                error: error?.message || String(error),
            });
        });
        }

        try {
            audio.currentTime = targetTime;
        } catch {
            throw new Error("The audio buffer could not seek to the current video timestamp.");
        }
        const buffered = await waitForBufferedRange(audio, targetTime, 0.2, 30000);
        if (generation !== audioSelectionGenerationRef.current) return false;
        if (!buffered) throw new Error("The current audio segment did not create a playable browser buffer.");

        audioBufferReadyRef.current = true;
        audio.muted = false;
        if (externalAudioShouldPlayRef.current) {
            await audio.play().catch((error) => {
                throw new Error("Chrome could not start the current AAC segment: " + (error?.message || String(error)));
            });
            if (generation !== audioSelectionGenerationRef.current) return false;
            if (video.paused) {
                await video.play().catch((error) => {
                    throw new Error("Chrome could not resume video with segmented Hindi audio: " + (error?.message || String(error)));
                });
            }
        }

        setAudioConversionLoading(false);
        setAudioConversionLabel("");
        appendLog("SUCCESS", "Live-demuxed audio segment is playing. Only the current and nearby requested windows have been prepared.", {
            audioIndex: sourceTrack.audioIndex,
            segmentIndex: baseSegment,
            outputCodec: "AAC-LC",
            outputContainer: "fragmented MP4",
            sourceTimeSeconds: Number(targetTime.toFixed(2)),
            playbackRequested: shouldPlay,
        });
        void appendReadyAudioSegments(sourceTrack, targetTime).catch((error) => {
            appendLog("WARN", "Could not append upcoming audio windows.", {
                audioIndex: sourceTrack.audioIndex,
                error: error?.message || String(error),
            });
        });
        return true;
    };

    const selectSourceAudioTrack = async (value) => {
        const sourceTrack = sourceAudioTracks.find((item) => String(item.audioIndex) === String(value));
        const player = playerRef.current;
        if (!sourceTrack || !player) return;

        const available = player.getAudioTracks ? player.getAudioTracks() : [];
        const shakaTrack = sourceTrack.mseSupported
            ? matchSourceAudioTrack(sourceTrack, available)
            : null;

        if (shakaTrack) {
            stopExternalAudio();
            try {
                if (!shakaTrack.active) player.selectAudioTrack(shakaTrack, 3);
                setSelectedSourceAudioIndex(String(sourceTrack.audioIndex));
                appendLog("SUCCESS", "Selected the original browser-compatible Matroska audio track.", {
                    trackNumber: sourceTrack.number,
                    audioIndex: sourceTrack.audioIndex,
                    name: sourceTrack.name,
                    language: sourceTrack.language,
                    codec: sourceTrack.codecId,
                    shakaTrackId: shakaTrack.id,
                });
            } catch (error) {
                appendLog("ERROR", "Could not select the compatible audio track.", error.message || String(error));
            }
            return;
        }

        try {
            await playPreparedSourceAudio(sourceTrack);
        } catch (error) {
            externalAudioPreparedRef.current = false;
            externalAudioShouldPlayRef.current = false;
            externalAudioActiveRef.current = false;
            audioBufferReadyRef.current = false;
            setExternalAudioActive(false);
            setExternalAudioPlaying(false);
            setAudioConversionLoading(false);
            setAudioConversionLabel("");
            clearExternalAudioSource();
            const videoElement = videoRef.current;
            if (videoElement) {
                videoElement.muted = false;
                videoElement.play().catch(() => {});
            }
            appendLog("ERROR", "Could not start live-demuxed audio.", {
                name: error?.name || "Error",
                message: error?.message || String(error),
            });
        }
    };

    const seekPreparedAudioAt = async (targetTime, shouldPlay = externalAudioShouldPlayRef.current) => {
        const audio = audioRef.current;
        const video = videoRef.current;
        const sourceTrack = sourceAudioTracks.find(
            (item) => String(item.audioIndex) === String(selectedSourceAudioIndex),
        );
        const streamUrl = activeStreamUrlRef.current;
        if (!audio || !video || !sourceTrack || !externalAudioPreparedRef.current
            || !streamUrl || !audioMediaSourceRef.current) return;

        const generation = ++audioSelectionGenerationRef.current;
        const target = Math.max(0, Number(targetTime) || 0);
        const targetSegment = Math.floor(target / AUDIO_SEGMENT_SECONDS);

        externalAudioShouldPlayRef.current = Boolean(shouldPlay);
        if (shouldPlay) pauseVideoForAudioBuffer();
        setExternalAudioPlaying(false);
        setAudioConversionLoading(true);
        setAudioConversionLabel(sourceTrack.name || matroskaLanguageLabel(sourceTrack.language));

        // A discontinuous seek must not reuse the old MSE parser state or ranges.
        // Reset only the browser audio buffer; the server-side 10-second segment
        // cache remains intact. This prevents stale append queues, old buffered
        // ranges and timestampOffset state from blocking the new window.
        clearExternalAudioSource();
        externalAudioPreparedRef.current = true;
        externalAudioActiveRef.current = true;
        audio.muted = true;
        audio.volume = video.volume;
        audio.playbackRate = video.playbackRate;
        await createAudioMediaSource(audio);
        if (generation !== audioSelectionGenerationRef.current) return;

        ensureAudioSegmentsAhead(target, [sourceTrack], streamUrl);
        appendLog("INFO", "Hindi seek started with a fresh MediaSource buffer. Only the destination audio window and nearby windows are appended; previously buffered ranges are discarded, but completed server-side segments are reused.", {
            audioIndex: sourceTrack.audioIndex,
            targetSeconds: Number(target.toFixed(3)),
            destinationSegment: targetSegment,
            resumeRequested: externalAudioShouldPlayRef.current,
        });

        const segmentReady = await waitForAudioSegmentReady(
            sourceTrack,
            targetSegment,
            streamUrl,
            generation,
        );
        if (!segmentReady || generation !== audioSelectionGenerationRef.current) return;

        await appendAudioSegment(sourceTrack, targetSegment, generation);
        if (generation !== audioSelectionGenerationRef.current) return;

        // At the end of a window, have its successor ready before starting so
        // the player cannot immediately run off the end of the first segment.
        const hasFollowingSegment = !Number.isFinite(video.duration)
            || (targetSegment + 1) * AUDIO_SEGMENT_SECONDS < video.duration - 0.1;
        if (hasFollowingSegment && (targetSegment + 1) * AUDIO_SEGMENT_SECONDS - target < 0.35) {
            const nextReady = await waitForAudioSegmentReady(
                sourceTrack,
                targetSegment + 1,
                streamUrl,
                generation,
            );
            if (!nextReady || generation !== audioSelectionGenerationRef.current) return;
            await appendAudioSegment(sourceTrack, targetSegment + 1, generation);
        } else {
            void appendReadyAudioSegments(sourceTrack, target).catch((error) => {
                appendLog("WARN", "Could not append upcoming audio windows after seeking.", {
                    audioIndex: sourceTrack.audioIndex,
                    error: error?.message || String(error),
                });
            });
        }

        if (generation !== audioSelectionGenerationRef.current) return;
        try {
            audio.currentTime = target;
        } catch (error) {
            throw new Error("The audio buffer could not seek to the requested video timestamp: "
                + (error?.message || String(error)));
        }

        const buffered = await waitForBufferedRange(audio, target, 0.2, 30000);
        if (generation !== audioSelectionGenerationRef.current) return;
        if (!buffered) {
            throw new Error("The destination audio segment did not produce a playable buffered range at "
                + target.toFixed(2) + " seconds.");
        }

        audioBufferReadyRef.current = true;
        audio.muted = false;

        // Read the latest play/pause intent. It may change while demuxing.
        const resumePlayback = externalAudioShouldPlayRef.current;
        if (resumePlayback) {
            await audio.play().catch((error) => {
                throw new Error("Chrome could not start the destination Hindi segment: "
                    + (error?.message || String(error)));
            });
            if (generation !== audioSelectionGenerationRef.current) return;
            if (video.paused && externalAudioShouldPlayRef.current) {
                await video.play().catch((error) => {
                    throw new Error("Chrome could not resume video after the Hindi seek: "
                        + (error?.message || String(error)));
                });
            }
        }

        setAudioConversionLoading(false);
        setAudioConversionLabel("");
        appendLog("SUCCESS", "Hindi audio seek completed using a fresh browser buffer and the requested destination segment.", {
            audioIndex: sourceTrack.audioIndex,
            segmentIndex: targetSegment,
            sourceTimeSeconds: Number(target.toFixed(3)),
            playbackResumed: resumePlayback,
            reusedCachedSegments: true,
        });

        void appendReadyAudioSegments(sourceTrack, target).catch((error) => {
            appendLog("WARN", "Could not append upcoming audio windows after the Hindi seek.", {
                audioIndex: sourceTrack.audioIndex,
                error: error?.message || String(error),
            });
        });
    };

    const restartExternalAudioAt = (targetTime) => {
        if (!externalAudioActiveRef.current) return;
        if (!externalAudioPreparedRef.current) {
            appendLog("ERROR", "The selected audio has no completed background cache. It will not start a new FFmpeg job during seeking.");
            return;
        }

        void seekPreparedAudioAt(targetTime, externalAudioShouldPlayRef.current).catch((error) => {
            setAudioConversionLoading(false);
            setAudioConversionLabel("");
            setExternalAudioPlaying(false);
            audioBufferReadyRef.current = false;
            appendLog("ERROR", "Could not seek the live-demuxed audio segment. The Hindi track remains selected and Play can retry the destination window.", {
                message: error?.message || String(error),
                targetTimeSeconds: Number(Math.max(0, targetTime).toFixed(3)),
            });
        });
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
                player.setTextTrackVisibility?.(false);
                setSelectedTracks((current) => ({...current, text: ""}));
                appendLog("SUCCESS", "Subtitles turned off.");
                return;
            }

            const staleTrack = (tracks[kind] || []).find((item) => String(item.id) === String(value));
            let track = collection.find((item) => String(item.id) === String(value));
            if (!track && staleTrack) {
                const matches = collection.filter((item) =>
                    item.language === staleTrack.language
                    && item.codecs === staleTrack.codecs
                    && item.label === staleTrack.label
                    && (item.width || 0) === (staleTrack.width || 0)
                    && (item.height || 0) === (staleTrack.height || 0)
                    && (item.channelsCount || 0) === (staleTrack.channelsCount || 0));
                if (matches.length === 1) track = matches[0];
            }
            if (!track && collection.length === 1) track = collection[0];

            if (!track) {
                refreshTracks(player, false);
                appendLog("WARN", "The selected track changed while Shaka refreshed its track list. The current track list has been reloaded; select again.", {
                    kind,
                    requestedTrackId: value,
                    availableTrackIds: collection.map((item) => item.id),
                });
                return;
            }

            if (track.active) {
                setSelectedTracks((current) => ({...current, [kind]: String(track.id)}));
                appendLog("INFO", "The selected " + kind + " track is already active; no redundant Shaka selection was issued.", {
                    trackId: track.id,
                    label: track.label || "",
                    language: track.language || "",
                });
                return;
            }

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
        if (audioPreparationTimerRef.current) window.clearInterval(audioPreparationTimerRef.current);
        audioPreparationGenerationRef.current += 1;
        const player = playerRef.current;
        playerRef.current = null;
        if (player) void player.destroy();
    }, []);

    const onMediaPlay = (event) => {
        if (event.currentTarget !== videoRef.current || !externalAudioActiveRef.current) return;
        const video = videoRef.current;
        const audio = audioRef.current;
        if (!video || !audio) return;

        externalAudioShouldPlayRef.current = true;
        if (externalAudioPreparedRef.current && !audioBufferReadyRef.current) {
            // A previous seek may have been cancelled by a Pause event while its
            // segment was still arriving. Restart the destination-window operation
            // on Play instead of waiting for a cancelled promise to resume itself.
            pauseVideoForAudioBuffer();
            restartExternalAudioAt(Math.max(0, video.currentTime || 0));
            return;
        }

        if (!externalAudioPreparedRef.current || !audio.getAttribute("src")) {
            externalAudioShouldPlayRef.current = false;
            pauseVideoForAudioBuffer();
            appendLog("WARN", "The prepared audio cache is not attached yet. Wait for background preparation and select the ready track again.");
            return;
        }

        if (audio.paused) {
            audio.play().catch((error) => {
                externalAudioShouldPlayRef.current = false;
                pauseVideoForAudioBuffer();
                appendLog("ERROR", "Could not resume the prepared audio cache.", error?.message || String(error));
            });
        }
    };

    const onMediaPlaying = (event) => {
        const media = event.currentTarget;
        if (media === audioRef.current && externalAudioActiveRef.current) {
            suppressAudioPauseRef.current = false;
            if (!audioBufferReadyRef.current) {
                // It is intentionally muted during this phase. Let it keep reading
                // and filling the browser buffer instead of pausing the download.
                audioRef.current.muted = true;
                return;
            }
            if (externalAudioShouldPlayRef.current && videoRef.current?.paused) {
                videoRef.current.play().catch((error) => appendLog("WARN", "Could not resume video alongside the selected audio.", error.message || String(error)));
            }
            const synchronized = Boolean(videoRef.current && !videoRef.current.paused && !audioRef.current.paused);
            setExternalAudioPlaying(synchronized);
            setPlaying(synchronized);
            if (synchronized) {
                setAudioConversionLoading(false);
                setAudioConversionLabel("");
            }
            return;
        }

        if (media === videoRef.current && externalAudioActiveRef.current) {
            if (audioRef.current?.paused) {
                if (!audioBufferReadyRef.current) pauseVideoForAudioBuffer();
                audioRef.current.play().catch((error) => appendLog("WARN", "Selected audio did not resume automatically.", error.message || String(error)));
                return;
            }
            const synchronized = Boolean(audioBufferReadyRef.current && audioRef.current && !audioRef.current.paused);
            setExternalAudioPlaying(synchronized);
            setPlaying(synchronized);
            if (synchronized) {
                setAudioConversionLoading(false);
                setAudioConversionLabel("");
            }
            return;
        }

        setPlaying(true);
        appendLog("SUCCESS", "Media playback started.", {
            mediaKind,
            currentTimeSeconds: Number((media.currentTime || 0).toFixed(2)),
            muted: Boolean(media.muted),
            volume: media.volume ?? null,
        });
    };

    const onMediaPause = (event) => {
        const media = event.currentTarget;
        if (media === videoRef.current) {
            if (programmaticVideoPauseRef.current) {
                programmaticVideoPauseRef.current = false;
                setPlaying(false);
                return;
            }

            if (externalAudioActiveRef.current) {
                setExternalAudioPlaying(false);
                setAudioConversionLoading(false);
                setAudioConversionLabel("");
                externalAudioShouldPlayRef.current = false;
                audioSelectionGenerationRef.current += 1;
                if (externalAudioPreparedRef.current) {
                    // Keep the fully prepared file loaded. Resume is an in-cache
                    // seek/play operation and must not start another conversion.
                    suppressAudioPauseRef.current = true;
                    audioRef.current?.pause();
                } else {
                    clearExternalAudioSource();
                }
            }
            setPlaying(false);
            appendLog("INFO", "Media playback paused.");
            return;
        }

        if (media === audioRef.current) {
            if (suppressAudioPauseRef.current) {
                suppressAudioPauseRef.current = false;
                return;
            }
            if (externalAudioActiveRef.current && externalAudioShouldPlayRef.current && videoRef.current && !videoRef.current.paused) {
                pauseVideoForAudioBuffer();
            }
        }
    };

    const onMediaSeeking = (event) => {
        if (event.currentTarget !== videoRef.current) return;
        const video = videoRef.current;
        // Do not enqueue every intermediate position while the user drags the
        // seek bar. onMediaSeeked requests only the final destination window.

        if (!externalAudioActiveRef.current) {
            ensureAudioSegmentsAhead(Math.max(0, video.currentTime || 0));
            return;
        }
        externalAudioShouldPlayRef.current = externalAudioShouldPlayRef.current || !video.paused;
        setExternalAudioPlaying(false);
        if (externalAudioShouldPlayRef.current) pauseVideoForAudioBuffer();
        audioSelectionGenerationRef.current += 1;

        if (externalAudioPreparedRef.current) {
            // Keep the MSE audio timeline alive. The target segment is requested
            // independently, so a long seek never demuxes all skipped time windows.
            suppressAudioPauseRef.current = true;
            audioRef.current?.pause();
            return;
        }

        clearExternalAudioSource();
    };

    const onMediaSeeked = (event) => {
        if (event.currentTarget !== videoRef.current) return;
        const video = videoRef.current;
        if (!video) return;
        ensureAudioSegmentsAhead(Math.max(0, video.currentTime || 0));
        if (externalAudioActiveRef.current) {
            restartExternalAudioAt(Math.max(0, video.currentTime || 0));
        }
    };

    const onMediaTimeUpdate = (event) => {
        if (event.currentTarget !== videoRef.current) return;
        const video = videoRef.current;
        if (!video) return;

        const currentWindow = Math.max(0, Math.floor(Math.max(0, video.currentTime || 0) / AUDIO_SEGMENT_SECONDS));
        setAudioTimelineWindow((current) => current === currentWindow ? current : currentWindow);
        if (currentWindow !== lastAudioPrefetchWindowRef.current) {
            ensureAudioSegmentsAhead(video.currentTime || 0);
        }

        if (!externalAudioActiveRef.current) return;
        const audio = audioRef.current;
        if (!audio) return;
        const sourceTrack = sourceAudioTracks.find(
            (item) => String(item.audioIndex) === String(selectedSourceAudioIndex),
        );
        if (externalAudioPreparedRef.current && sourceTrack && !video.seeking) {
            void appendReadyAudioSegments(sourceTrack, video.currentTime || 0).catch((error) => {
                appendLog("WARN", "Could not append the next live audio segment.", {
                    audioIndex: sourceTrack.audioIndex,
                    error: error?.message || String(error),
                });
            });
        }
        if (!audioBufferReadyRef.current || audio.paused || video.seeking) return;

        const expectedAudioTime = Math.max(0, video.currentTime - externalAudioStartTimeRef.current);
        const drift = expectedAudioTime - audio.currentTime;
        const baseRate = video.playbackRate || 1;

        if (Math.abs(drift) > 2.5 && Date.now() - audioRestartAtRef.current > 8000) {
            audioRestartAtRef.current = Date.now();
            restartExternalAudioAt(video.currentTime);
            return;
        }

        const correction = Math.max(-0.025, Math.min(0.025, drift * 0.012));
        const desiredRate = baseRate * (1 + correction);
        if (Math.abs(audio.playbackRate - desiredRate) > 0.005) {
            audioSyncRateRef.current = desiredRate;
            audio.playbackRate = desiredRate;
        }
    };

    const onMediaRateChange = (event) => {
        if (!externalAudioActiveRef.current || event.currentTarget !== videoRef.current) return;
        const video = videoRef.current;
        const audio = audioRef.current;
        if (!video || !audio) return;
        audioSyncRateRef.current = video.playbackRate;
        audio.playbackRate = video.playbackRate;
    };

    const onMediaVolumeChange = (event) => {
        if (event.currentTarget === videoRef.current && externalAudioActiveRef.current) {
            const video = videoRef.current;
            const audio = audioRef.current;
            if (!video || !audio) return;
            audio.volume = video.volume;
            if (!video.muted) video.muted = true;
        }
    };

    const onMediaWaiting = (event) => {
        appendLog("WARN", "Browser media element is waiting for media data.", {
            element: event.currentTarget === audioRef.current ? "audio" : "video",
        });

        if (!externalAudioActiveRef.current) return;
        setExternalAudioPlaying(false);
        setAudioConversionLoading(true);
        const media = event.currentTarget;
        if (media === audioRef.current) {
            setAudioConversionLabel(sourceAudioTracks.find(
                (item) => String(item.audioIndex) === String(selectedSourceAudioIndex),
            )?.name || "selected");
            pauseVideoForAudioBuffer();
        } else if (media === videoRef.current && !audioRef.current?.paused) {
            suppressAudioPauseRef.current = true;
            audioRef.current.pause();
        }
    };

    const onMediaError = (event) => {
        const mediaError = event.currentTarget?.error;
        const isExternalAudio = event.currentTarget === audioRef.current && externalAudioActiveRef.current;
        const errorNames = {
            1: "MEDIA_ERR_ABORTED",
            2: "MEDIA_ERR_NETWORK",
            3: "MEDIA_ERR_DECODE",
            4: "MEDIA_ERR_SRC_NOT_SUPPORTED",
        };
        if (isExternalAudio && mediaError?.code !== 1) {
            externalAudioShouldPlayRef.current = false;
            externalAudioPreparedRef.current = false;
            audioSelectionGenerationRef.current += 1;
            clearExternalAudioSource();
            externalAudioActiveRef.current = false;
            audioBufferReadyRef.current = false;
            setExternalAudioActive(false);
            setExternalAudioPlaying(false);
            setAudioConversionLoading(false);
            setAudioConversionLabel("");
            if (videoRef.current) {
                videoRef.current.muted = false;
                videoRef.current.play().catch(() => {});
            }
        }
        appendLog("ERROR", "Browser media element reported an error.", {
            mediaKind,
            element: event.currentTarget === audioRef.current ? "audio" : "video",
            code: mediaError?.code ?? null,
            codeName: errorNames[mediaError?.code] || "UNKNOWN",
            message: mediaError?.message || "The browser did not provide a media error message. Check codec/container support and the network log.",
        });
    };


    const onMediaCanPlay = () => appendLog("SUCCESS", "Browser media element reports canplay.");
    const onMediaLoadedMetadata = (event) => {
        const media = event.currentTarget;
        appendLog("INFO", "Browser media metadata became available.", {
            mediaKind: event.currentTarget === audioRef.current && mediaKind === "video" ? "external-audio" : mediaKind,
            durationSeconds: Number.isFinite(media.duration) ? Math.round(media.duration) : null,
            videoWidth: media.videoWidth || null,
            videoHeight: media.videoHeight || null,
            audioTracksExposed: media.audioTracks?.length ?? "not exposed by browser",
        });
    };

    return <main className="min-h-screen bg-[#090d0a] px-4 py-5 text-white sm:px-6">
        <div className="mx-auto flex max-w-5xl flex-col gap-4">
            <header className="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <div className="flex items-center gap-2 text-[11px] tracking-wide text-emerald-300">
                        <span className="h-2 w-2 rounded-full bg-emerald-400"/>
                        ISOLATED TEST · PRODUCTION PLAYER UNCHANGED
                    </div>
                    <h1 className="mt-2 text-2xl font-semibold tracking-tight">Media playback compatibility lab</h1>
                    <p className="mt-1 text-sm text-white/55">Test Matroska, adaptive manifests, video files and audio-only files using the best available browser playback path.</p>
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
                    className={mediaKind === "video" ? "aspect-video max-h-[65vh] w-full bg-black" : "hidden"}
                    controls
                    playsInline
                    preload="metadata"
                    muted={externalAudioActive}
                    onPlay={onMediaPlay}
                    onPlaying={onMediaPlaying}
                    onPause={onMediaPause}
                    onSeeking={onMediaSeeking}
                    onSeeked={onMediaSeeked}
                    onTimeUpdate={onMediaTimeUpdate}
                    onRateChange={onMediaRateChange}
                    onVolumeChange={onMediaVolumeChange}
                    onError={onMediaError}
                    onWaiting={onMediaWaiting}
                    onCanPlay={onMediaCanPlay}
                    onLoadedMetadata={onMediaLoadedMetadata}
                />
                <audio
                    ref={audioRef}
                    className={mediaKind === "audio" ? "w-full bg-black p-4" : "hidden"}
                    controls={mediaKind === "audio"}
                    preload="auto"
                    onPlay={onMediaPlay}
                    onPlaying={onMediaPlaying}
                    onPause={onMediaPause}
                    onSeeking={onMediaSeeking}
                    onTimeUpdate={onMediaTimeUpdate}
                    onRateChange={onMediaRateChange}
                    onError={onMediaError}
                    onWaiting={onMediaWaiting}
                    onCanPlay={onMediaCanPlay}
                    onLoadedMetadata={onMediaLoadedMetadata}
                />
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/10 bg-[#111713] px-4 py-3 text-xs text-white/60">
                    <span>{loaded ? (playing ? "Playing" : "Stream loaded") : loading ? "Test in progress" : "No test loaded"}</span>
                    <span>Range: {rangeStatus}</span>
                    <span>{mediaKind === "video" ? "Frames: " + (decodedFrames ?? "—") + " decoded · " + (droppedFrames ?? "—") + " dropped" : "Audio stream"}</span>
                </div>
            </section>

            {loaded && playbackMode === "shaka" && <section className="rounded-xl border border-white/10 bg-[#111713] p-4">
                <h2 className="mb-3 text-sm font-semibold">Tracks discovered in the media</h2>
                <div className="grid gap-3 sm:grid-cols-3">
                    <label className="block text-xs text-white/60">
                        Audio · {sourceAudioTracks.length || tracks.audio.length} found
                        <select
                            className="mt-1 h-10 w-full rounded-lg border border-white/10 bg-[#0b100d] px-2 text-sm text-white outline-none focus:border-emerald-500/60"
                            value={sourceAudioTracks.length ? selectedSourceAudioIndex : selectedTracks.audio}
                            disabled={audioConversionLoading}
                            onChange={(event) => {
                                if (sourceAudioTracks.length) void selectSourceAudioTrack(event.target.value);
                                else selectTrack("audio", event.target.value);
                            }}
                        >
                            <option value="">Choose audio track…</option>
                            {sourceAudioTracks.length
                                ? sourceAudioTracks.map((track, index) => {
                                    const segmentKey = String(track.audioIndex) + ":" + String(audioTimelineWindow);
                                    const preparation = audioPreparation[segmentKey];
                                    const preparationLabel = track.mseSupported
                                        ? "Original"
                                        : preparation?.status === "ready"
                                            ? "Current segment ready"
                                            : preparation?.status === "preparing"
                                                ? "Current segment demuxing"
                                                : preparation?.status === "failed"
                                                    ? "Current segment failed"
                                                    : "Current segment queued";
                                    return (
                                        <option
                                            key={"source-audio-" + track.number}
                                            value={String(track.audioIndex)}

                                        >
                                            {(track.name || ("Audio track " + (index + 1)))
                                                + " · " + matroskaLanguageLabel(track.language)
                                                + " · " + matroskaCodecLabel(track.codecId)
                                                + " · " + (track.channels || 2) + " ch"
                                                + " · " + preparationLabel}
                                        </option>
                                    );
                                })
                                : tracks.audio.map((track, index) => (
                                    <option key={"shaka-audio-" + track.id} value={String(track.id)}>
                                        {trackLabel(track, "Audio", index)}
                                    </option>
                                ))}
                        </select>
                    </label>
                    {[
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
                                {item.kind === "text" ? <option value="">Off</option> : <option value="">Choose track…</option>}
                                {item.options.map((track, index) => (
                                    <option key={item.kind + "-" + track.id} value={String(track.id)}>
                                        {trackLabel(track, item.title, index)}
                                    </option>
                                ))}
                            </select>
                        </label>
                    ))}
                </div>
                {sourceAudioTracks.filter((track) => !track.mseSupported).map((track) => {
                    const currentKey = String(track.audioIndex) + ":" + String(audioTimelineWindow);
                    const nextKey = String(track.audioIndex) + ":" + String(audioTimelineWindow + 1);
                    const current = audioPreparation[currentKey] || {};
                    const next = audioPreparation[nextKey] || {};
                    const statusLabel = current.status === "ready"
                        ? "Current 10-second window ready"
                        : current.status === "preparing"
                            ? "Demuxing current window"
                            : current.status === "failed"
                                ? "Segment failed: " + (current.error || "check server logs")
                                : "Current window queued";
                    const nextLabel = next.status === "ready"
                        ? "Next window ready"
                        : next.status === "preparing"
                            ? "Next window demuxing"
                            : next.status === "failed"
                                ? "Next window failed"
                                : "Next window queued";
                    return <p key={"audio-prep-" + track.audioIndex} className={"mt-2 text-xs " + (current.status === "ready" ? "text-emerald-300" : current.status === "failed" ? "text-red-300" : "text-amber-300")}>
                        {matroskaLanguageLabel(track.language)} · {matroskaCodecLabel(track.codecId)}: {statusLabel} · {nextLabel}
                    </p>;
                })}
                {audioConversionLoading && <p className="mt-3 text-xs text-amber-300">Waiting for the current {audioConversionLabel || "selected"} 10-second audio window. Only nearby requested segments are demuxed.</p>}
                {externalAudioActive && externalAudioPlaying && !audioConversionLoading && <p className="mt-3 text-xs text-emerald-300">Playing live-demuxed audio segments. The next windows are prepared as video playback advances.</p>}
                {externalAudioActive && !externalAudioPlaying && !audioConversionLoading && <p className="mt-3 text-xs text-white/60">Segmented audio selected. Press Play to resume from the current video position.</p>}
                <p className="mt-3 text-xs leading-5 text-white/40">Unsupported audio is demuxed in 10-second windows only. While English or Hindi plays, the lab requests the current window and two windows ahead. Seeking to a later time requests that time window directly; skipped parts are not demuxed. Hindi uses browser AAC through MediaSource, with the original MKV video left untouched.</p>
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

            <p className="text-center text-[11px] leading-5 text-white/30">Shaka Player {SHAKA_VERSION} experimental build for Matroska and adaptive manifests; native HTML media playback for progressive audio/video files. This lab does not transcode unsupported formats or change the production player, backend streaming, or Android Media3.</p>
        </div>
    </main>;
}
