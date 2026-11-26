/** Keep guest drift corrections from repeatedly flushing the media buffer. */
export const GUEST_DELAY_SECONDS = 2;
const START_BUFFER_SECONDS = 3;
const CORRECTION_COOLDOWN_MS = 15000;

export function createGuestSyncState() {
    return {initialized:false, seekId:null, lastCorrection:-Infinity, pausedTarget:null};
}

function bufferedAhead(video, position) {
    const ranges = video.buffered;
    if (!ranges) return 0;
    for (let i = 0; i < ranges.length; i++) {
        if (position >= ranges.start(i) - 0.05 && position < ranges.end(i)) {
            return Math.max(0, ranges.end(i) - position);
        }
    }
    return 0;
}

function setRate(video, rate) {
    const value = Math.max(0.25, Math.min(2, rate));
    if (Math.abs(video.playbackRate - value) > 0.005) video.playbackRate = value;
}

/** Returns true when a paused guest has sufficient data to attempt play(). */
export function synchronizeGuest(video, state, age, connected, history, now) {
    if (!state) return false;
    const rate = state.rate;
    if (age > 12 || (!connected && age > 6)) {
        if (!video.paused) video.pause();
        setRate(video, rate);
        return false;
    }
    if (!state.playing && !video.paused) video.pause();
    if (video.readyState < 1 || video.seeking) return false;
    const duration = Number.isFinite(video.duration) ? video.duration : Infinity;
    const hostPosition = Math.min(duration, Math.max(0, state.position + (state.playing ? age * rate : 0)));
    const target = Math.max(0, hostPosition - (state.playing ? GUEST_DELAY_SECONDS : 0));
    const seekId = state.seek_id ?? null;
    const seek = () => {
        try {
            video.currentTime = target;
            history.lastCorrection = now;
            return true;
        } catch { return false; }
    };
    // A new host seek is distinct from ordinary periodic timeline updates.
    // Initial alignment and explicit seeks may fetch an unbuffered range.
    if (!history.initialized || seekId !== history.seekId) {
        if (Math.abs(video.currentTime - target) > 0.25 && !seek()) return false;
        history.initialized = true;
        history.seekId = seekId;
        history.pausedTarget = state.playing ? null : target;
        setRate(video, rate);
        return false;
    }
    if (!state.playing) {
        setRate(video, rate);
        // A stalled host is not a deliberate pause or seek. Preserve the guest buffer.
        if (state.buffering) return false;
        // Align once to a genuinely paused host, not on every heartbeat.
        if (history.pausedTarget === null || Math.abs(history.pausedTarget - target) > 0.5) {
            if (Math.abs(video.currentTime - target) <= 0.25 || seek()) history.pausedTarget = target;
        }
        return false;
    }
    history.pausedTarget = null;
    const ahead = bufferedAhead(video, video.currentTime);
    const remaining = Math.max(0, duration - video.currentTime);
    const enoughData = video.readyState >= 3 && (ahead >= Math.min(START_BUFFER_SECONDS, remaining)
        || (!video.buffered?.length && video.readyState === 4));
    if (!enoughData) {
        setRate(video, rate);
        return false;
    }
    const drift = target - video.currentTime;
    // Only seek during ordinary drift if BOTH the destination and a useful
    // run of following media are already buffered. Never chase a moving host
    // into unbuffered ranges after a guest stalls.
    if (Math.abs(drift) > 5 && now - history.lastCorrection >= CORRECTION_COOLDOWN_MS
        && bufferedAhead(video, target) >= Math.min(START_BUFFER_SECONDS, duration - target)) {
        if (seek()) { setRate(video, rate); return false; }
    }
    const adjustment = Math.abs(drift) < 0.4 ? 0 : Math.max(-0.05, Math.min(0.05, drift * 0.02));
    setRate(video, rate * (1 + adjustment));
    return video.paused && !video.ended && video.currentTime < duration;
}

/** Stable source IDs first; engine IDs only when the track inventory agrees. */
export function describePartyTracks(groups) {
    const result = {};
    for (const kind of ["audio","video","text"]) {
        const track = groups[kind]?.find(item => item.selected && item.supported);
        if (track) {
            result[kind] = {
                id: String(track.id),
                engine_id: track.playerTrack?.id == null ? null : String(track.playerTrack.id),
                language: String(track.language || ""),
                codec: String(track.codec || ""),
                label: String(track.label || ""),
            };
        } else if (kind === "text") result.text = null;
    }
    return result;
}

export function matchPartyTrack(tracks, wanted) {
    if (!wanted) return null;
    const supported = tracks.filter(track => track.supported);
    const sameSource = supported.find(track => String(track.id) === wanted.id
        && (String(track.id).startsWith("source-") || (String(track.language || "") === wanted.language && String(track.label || "") === wanted.label)));
    if (sameSource) return sameSource;
    const engine = wanted.engine_id != null && supported.find(track => track.playerTrack?.id != null
        && String(track.playerTrack.id) === wanted.engine_id && String(track.language || "") === wanted.language
        && String(track.codec || "") === wanted.codec);
    if (engine) return engine;
    const exact = supported.filter(track => String(track.language || "") === wanted.language
        && String(track.codec || "") === wanted.codec && String(track.label || "") === wanted.label);
    return exact.length === 1 ? exact[0] : null;
}
