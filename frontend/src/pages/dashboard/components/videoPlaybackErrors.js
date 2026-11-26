/** HTMLMediaElement errors describe the media failure, not the OS. */
export function describeVideoError(code, {androidWebView = false, matroska = false, failure = null} = {}) {
    const player = androidWebView ? "This Android WebView" : "This browser";
    if (code === 1) return "Video playback was interrupted before it finished loading.";
    if (code === 2) return "The video stream could not be downloaded. Check the connection and try again.";
    if (code !== 3 && code !== 4) return "The video could not be played. Retry playback.";
    if (matroska && failure) {
        const unsupported = (failure.tracks || [])
            .filter(track => ["audio", "video"].includes(track.kind))
            .filter(track => !track.mseSupported || !track.codecs || track.unsupportedEncoding)
            .map(track => [track.name, track.codecs || track.codecId || "unknown codec"].filter(Boolean).join(" "));
        if (failure.code === 4032) {
            return player + " cannot play this MKV with its available codecs. "
                + (unsupported.length ? "Unsupported MediaSource tracks: " + unsupported.slice(0, 4).join(", ") + ". " : "")
                + "Try a compatible browser or play the original stream in VLC.";
        }
        return "The browser MKV engine could not load"
            + (failure.code ? " (Shaka error " + failure.code + ")" : "")
            + ", and native playback also failed. Retry to reload the MKV engine. If the file remains unsupported, use a compatible browser or VLC.";
    }
    return player + (code === 3 ? " could not decode this video." : " could not load this video's container or codec.")
        + " Check the stream connection and browser codec support. Try a compatible browser or VLC.";
}

/** Check one tiny range of the same signed stream, without logging the URL. */
export async function checkMatroskaStream(url, signal) {
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (signal?.aborted) abort();
    else signal?.addEventListener("abort", abort, {once: true});
    const timer = setTimeout(abort, 15000);
    let response, reader;
    try {
        response = await fetch(url, {
            headers: {Range: "bytes=0-3"},
            cache: "no-store", credentials: "omit", signal: controller.signal,
        });
        if (response.status !== 206) {
            return "Stream check: HTTP " + response.status + " instead of 206 Partial Content. Check the local backend, authorization or range handling.";
        }
        const range = response.headers.get("content-range") || "";
        if (!/^bytes 0-3\/[1-9]\d*$/i.test(range)) {
            return "Stream check: HTTP 206, but Content-Range is missing or incorrect.";
        }
        if (!response.body) return "Stream check: HTTP 206, but no response body.";
        reader = response.body.getReader();
        const bytes = [];
        while (bytes.length < 4) {
            const {value, done} = await reader.read();
            if (done) break;
            if (value.length > 4 - bytes.length) return "Stream check: backend returned more bytes than requested.";
            bytes.push(...value);
        }
        if (bytes.length !== 4 || bytes.some((value, index) => value !== [0x1a, 0x45, 0xdf, 0xa3][index])) {
            return "Stream check: the first four bytes are not a valid Matroska/EBML signature. Check the stored file and stream data.";
        }
        return "Stream check: HTTP 206 and MKV header verified. Later ranges or player initialization may still be failing."
            + (globalThis.isSecureContext === false ? " On the server PC, compare playback at http://localhost:5173." : "");
    } catch {
        return controller.signal.aborted
            ? "Stream check: cancelled or timed out."
            : "Stream check: the browser could not reach the stream. Check the local backend and CORS.";
    } finally {
        clearTimeout(timer);
        signal?.removeEventListener("abort", abort);
        if (reader) void reader.cancel().catch(() => {});
        else if (response?.body) void response.body.cancel().catch(() => {});
    }
}
