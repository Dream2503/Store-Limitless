/** Keep guest drift corrections from repeatedly flushing the media buffer. */
export const GUEST_DELAY_SECONDS = 2;
const START_BUFFER_SECONDS = 8;
const MIN_CORRECTION_BUFFER_SECONDS = 5;
const HOST_STALL_GRACE_MS = 3000;
const SEEK_RETRY_MS = 2000;
const CORRECTION_COOLDOWN_MS = 15000;

export function createGuestSyncState() {
    return {initialized:false, seekId:null, lastCorrection:-Infinity, pausedTarget:null,
        stallSince:null, pendingSeekUntil:0};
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
    if (!state || !history) return false;
    const rate = Number.isFinite(state.rate) ? state.rate : 1;
    if (age > 12 || (!connected && age > 6)) {
        if (!video.paused) video.pause();
        setRate(video, rate);
        return false;
    }
    const duration = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : Infinity;
    const hostPosition = Math.min(duration, Math.max(0, state.position + (state.playing ? age * rate : 0)));
    const target = Math.max(0, hostPosition - (state.playing ? GUEST_DELAY_SECONDS : 0));
    const seekId = state.seek_id ?? null;
    const explicitSeek = !history.initialized || seekId !== history.seekId;
    // Explicit pause always takes precedence over a pending local seek.
    if (!state.playing && !state.buffering && !video.paused) video.pause();
    if (video.readyState < 1 || video.seeking) return false;
    const seek = (force = false) => {
        if (!force && now < history.pendingSeekUntil) return false;
        try {
            video.currentTime = target;
            history.lastCorrection = now;
            history.pendingSeekUntil = now + SEEK_RETRY_MS;
            return true;
        } catch { return false; }
    };
    // Explicit host seeks are the only normal reason to request unbuffered
    // media. Initial alignment is also allowed; never seek on a host stall.
    if (explicitSeek) {
        if (Math.abs(video.currentTime - target) > 0.5 && !seek(true)) return false;
        history.initialized = true;
        history.seekId = seekId;
        history.pausedTarget = state.playing || state.buffering ? null : target;
        history.stallSince = null;
        setRate(video, rate);
        if (!state.playing && !state.buffering && !video.paused) video.pause();
        return false;
    }
    if (state.buffering) {
        // Brief host stalls must not repeatedly stop a healthy guest. Once a
        // stall persists, pause without seeking or throwing away buffered data.
        history.stallSince ??= now;
        if (now - history.stallSince >= HOST_STALL_GRACE_MS && !video.paused) video.pause();
        setRate(video, rate);
        return false;
    }
    history.stallSince = null;
    if (!state.playing) {
        if (!video.paused) video.pause();
        setRate(video, rate);
        // Deliberate pause: align at most once and only within existing media.
        if (history.pausedTarget === null) {
            if (Math.abs(video.currentTime - target) <= 0.5 ||
                (bufferedAhead(video, target) > 0 && seek())) history.pausedTarget = target;
        }
        return false;
    }
    history.pausedTarget = null;
    const ahead = bufferedAhead(video, video.currentTime);
    const remaining = Math.max(0, duration - video.currentTime);
    const unknownBuffer = !video.buffered?.length && video.readyState === 4;
    // A larger resume reserve prevents play/pause/rebuffer oscillations.
    // Let the media engine handle active playback; do not pause to build buffer.
    const enoughData = video.readyState >= 3 && (ahead >= Math.min(START_BUFFER_SECONDS, remaining) || unknownBuffer);
    if (video.paused && !enoughData) {
        setRate(video, rate);
        return false;
    }
    if (now < history.pendingSeekUntil || video.readyState < 3) return false;
    const drift = target - video.currentTime;
    if (Math.abs(drift) > 5 && now - history.lastCorrection >= CORRECTION_COOLDOWN_MS
        && bufferedAhead(video, target) >= Math.min(MIN_CORRECTION_BUFFER_SECONDS, duration - target)
        && ahead >= Math.min(MIN_CORRECTION_BUFFER_SECONDS, remaining)) {
        if (seek()) { setRate(video, rate); return false; }
    }
    // Leave low-buffer clients at normal speed; accelerating them makes the
    // starvation worse. Keep the correction small and use a wider deadband.
    const adjustment = Math.abs(drift) < 0.75 || ahead < MIN_CORRECTION_BUFFER_SECONDS
        ? 0 : Math.max(-0.03, Math.min(0.03, drift * 0.01));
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
