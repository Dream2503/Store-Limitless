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
